import sys; sys.dont_write_bytecode = True
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from PIL import Image, ImageChops, ImageDraw
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import measure as m
    import proofread as p
    from workflow import scratch
finally:
    sys.path.pop(0)


@unittest.skipIf(Image is None, "Pillow is needed for raster fixtures")
class Registration(unittest.TestCase):
    def setUp(self):
        folder = scratch(dir=ROOT, prefix="registration-")
        tmp = folder.__enter__()
        self.addCleanup(folder.__exit__, None, None, None)
        self.args = SimpleNamespace(i=tmp/"source", w=tmp/"work", clean=None, local_composite=True)
        self.args.i.mkdir()
        self.args.w.mkdir()
        self.src = self.args.i/"original.png"
        self.edit = self.args.w/"candidate.png"
        self.paper = (230, 236, 238)
        self.base = Image.new("RGB", (620, 120), self.paper)
        ink = ImageDraw.Draw(self.base)
        ink.line([(15, 110), (160, 60), (364, 94), (585, 56)], fill="#126189", width=4)
        ink.line([(8, 9), (8, 114), (610, 114)], fill="#234875", width=2)
        self.expected = self.base.copy()
        for x in (102, 468):
            ink.rectangle((x, 19, x+27, 34), fill="#24445c")
            ImageDraw.Draw(self.expected).rectangle((x+19, 24, x+39, 34), fill="#153857")
        self.base.save(self.src)
        self.proof = dict(art=self.src.name, inputs={self.src.name: m.stamp(self.src)},
                          canvas=list(self.base.size), scenario="formula_fix", route="G",
                          breaks={"left": {"lines": ["CO₂"]}, "right": {"lines": ["10⁻³ μm"]}})

    def test_two_local_casts_and_shift_are_removed_without_boxes_or_halos(self):
        raw = self.base.copy()
        for x, offset in ((102, (-8, 4, -7)), (468, (7, -6, 3))):
            half = (0, 0, 310, 120) if x < 310 else (310, 0, 620, 120)
            lut = [max(0, min(255, i+d)) for d in offset for i in range(256)]
            raw.paste(raw.crop(half).point(lut), half)
            background = tuple(c+d for c, d in zip(self.paper, offset))
            ImageDraw.Draw(raw).rectangle((x, 19, x+27, 34), fill=background)
            ImageDraw.Draw(raw).rectangle((x+19, 24, x+39, 34), fill="#153857")
        ImageChops.offset(raw, 3, -2).save(self.edit)
        digest = m.stamp(self.edit)
        metrics = {}
        path, info, _, _ = p.review_candidate(self.args, self.proof, self.edit, [], metrics, views=True)
        self.assertEqual(info["shift_px"], [-3, 2])
        self.assertEqual(info["tone_patches"], 2)
        self.assertLess(info["unchanged_mae_after"], info["unchanged_mae_before"])
        self.assertGreater(metrics["grid_corr"], 0.65)
        self.assertEqual(m.stamp(self.edit), digest)
        self.assertEqual(m.stamp(self.src), self.proof["inputs"][self.src.name])
        with Image.open(path) as delivered:
            self.assertIsNone(ImageChops.difference(self.expected, delivered).getbbox())
        with Image.open(self.args.w/"diff_heatmap.png") as heatmap:
            self.assertEqual(heatmap.getbbox(), (102, 19, 508, 35))

    def test_search_endpoints_and_ambiguous_flat_canvas(self):
        for dx, dy in ((-4, 4), (4, -4), (1, 1), (-2, 0)):
            with self.subTest(shift=(dx, dy)):
                trial = ImageChops.offset(self.expected, dx, dy)
                result = p.registration(self.base, trial, [(93, 12, 55, 30), (460, 12, 55, 30)])
                self.assertEqual(result["shift_px"], [-dx, -dy])
                self.assertEqual(result["unchanged_mae_after"], 0)
        flat = Image.new("RGB", (32, 20), "white")
        self.assertEqual(p.registration(flat, flat)["shift_px"], [0, 0])

    def test_exposure_at_threshold_and_one_pixel_past_local_budget(self):
        canvas = self.proof["canvas"]
        source = p.pixels(self.src, canvas)
        for level in (-12, 12):
            lut = [max(0, min(255, i+d)) for d in (level, -level, level) for i in range(256)]
            changed = self.base.point(lut)
            changed.paste((196, 27, 4), (0, 0, 279, 120))  # Exactly 45% of 620 x 120.
            for extra_pixel in (False, True):
                with self.subTest(level=level, extra_pixel=extra_pixel):
                    if extra_pixel:
                        changed.putpixel((280, 67), (196, 27, 4))
                    changed.save(self.edit)
                    path, info = p.native_candidate(self.args, self.proof, self.edit, source,
                                                    p.pixels(self.edit, canvas), m.stamp(self.edit))
                    if extra_pixel:
                        self.assertEqual(info["mode"], "large_change")
                        self.assertEqual(path, self.edit)
                    else:
                        self.assertEqual(info["mode"], "local")
                        self.assertEqual(info["changed_ratio_12"], .45)
                        with Image.open(path) as final:
                            self.assertEqual(ImageChops.difference(self.base, final).getbbox(),
                                             (0, 0, 279, 120))

    def test_clean_plate_bypasses_registration_and_feathering(self):
        self.args.clean = "clean.png"
        self.expected.save(self.edit)
        digest = m.stamp(self.edit)
        m.save(self.args.w/"typesetting.json", {"outside_changed_pixels": 0, "authorized_pixels": 2024})
        path, info = p.native_candidate(self.args, self.proof, self.edit, None, None, digest)
        self.assertEqual((path, info["mode"], info["delivery_sha256"]), (self.edit, "clean", digest))
        self.assertEqual(info["outside_changed_pixels"], 0)
        self.assertNotIn("shift_px", info)
        self.assertEqual(m.stamp(path), digest)

    def test_full_edits_are_resized_without_local_restoration(self):
        canvas = self.proof["canvas"]
        source = p.pixels(self.src, canvas)
        for scenario, mode in (("glossary_translate", "full_translation"), ("formula_fix", "large_change")):
            with self.subTest(scenario=scenario):
                small = self.expected.resize((310, 60))
                if mode == "large_change":
                    small = small.point(lambda x: max(0, x-25))
                small.save(self.edit)
                raw = p.pixels(self.edit, canvas, resize=True)
                path, info = p.native_candidate(self.args, dict(self.proof, scenario=scenario),
                                                self.edit, source, raw, m.stamp(self.edit))
                self.assertEqual(info["mode"], mode)
                self.assertNotIn("shift_px", info)
                with Image.open(path) as delivered:
                    self.assertEqual(delivered.size, self.base.size)
                    self.assertEqual(delivered.tobytes(), b"".join(raw[1]))

    def test_default_direct_mode_skips_local_compositing(self):
        canvas = self.proof["canvas"]
        source = p.pixels(self.src, canvas)
        raw_img = self.expected.point(lambda v: max(0, v-3))
        raw_img.save(self.edit)
        digest = m.stamp(self.edit)
        self.args.local_composite = False
        path, info = p.native_candidate(self.args, self.proof, self.edit, source,
                                        p.pixels(self.edit, canvas), digest)
        self.assertEqual(info["mode"], "direct")
        self.assertEqual(path, self.edit)
        self.assertEqual(info["delivery_sha256"], digest)
        self.assertNotIn("shift_px", info)


if __name__ == "__main__":
    unittest.main()
