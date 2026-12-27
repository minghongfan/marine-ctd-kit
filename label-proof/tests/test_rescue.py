import sys
sys.dont_write_bytecode = True

import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None
try:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTCollection
except ImportError:
    FontBuilder = None

BIN = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(BIN))
try:
    import glyphs
    import measure as m
    import pil_touchup as touch
    from workflow import scratch
finally:
    sys.path.pop(0)


def make_collection(path):
    """Tiny original test outlines. The three faces intentionally lack scientific symbols."""
    collection = TTCollection()
    for index in range(3):
        builder = FontBuilder(1000, isTTF=True)
        mapping = {ord(c):f"u{ord(c):04X}" for c in "转化率 CO10"}
        order = [".notdef"] + list(mapping.values())
        builder.setupGlyphOrder(order)
        builder.setupCharacterMap(mapping)
        shapes = {}
        for name in order:
            pen = TTGlyphPen(None)
            if name != mapping[ord(" ")]:
                pen.moveTo((50, 0))
                pen.lineTo((200, 250 if name == ".notdef" else 500+index*50))
                pen.lineTo((460, 0))
                pen.closePath()
            shapes[name] = pen.glyph()
        builder.setupGlyf(shapes)
        builder.setupHorizontalMetrics({name:(500, 50) for name in order})
        builder.setupHorizontalHeader(ascent=800, descent=-200)
        family = f"Test Face {index}"
        builder.setupNameTable({"familyName":family, "styleName":"Regular",
                                "fullName":family, "psName":f"TestFace{index}"})
        builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
        builder.setupPost()
        collection.fonts.append(builder.font)
    collection.save(path)
    collection.close()


@unittest.skipUnless(Image, "Pillow is required for image tests")
class Rescue(unittest.TestCase):
    def setUp(self):
        temp = scratch()
        folder = temp.__enter__()
        self.addCleanup(temp.__exit__, None, None, None)
        self.src, self.work, self.out = [folder/p for p in ("input", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        self.orig = self.src/"original.png"
        original = Image.new("RGBA", (640, 220), (245, 246, 247, 255))
        draw = ImageDraw.Draw(original)
        draw.line([(12, 200), (200, 160), (450, 75), (601, 66)], width=8, fill="#05669a")
        draw.text((30, 15), "CO2", fill="black")
        draw.rectangle((400, 10, 540, 44), fill=(100, 110, 120, 75))
        original.save(self.orig)
        self.plate = Image.new("RGB", original.size, "white")
        self.plate.save(self.work/"clean.png")

    def cli(self, *args):
        cmd = [sys.executable, "-B", BIN/"proofread.py", "--input", self.src, "--work", self.work,
               "--output", self.out, *args]
        run = subprocess.run(cmd, capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))

    def test_mask_union_preserves_transparent_exterior_and_holes(self):
        mask = Image.new("L", self.plate.size)
        draw = ImageDraw.Draw(mask)
        draw.rectangle((20, 10, 70, 38), fill=255)
        draw.rectangle((27, 12, 38, 18), fill=0)
        draw.point((501, 19), fill=255)  # The box narrows a full-size mask.
        mask.save(self.work/"mask.png")
        marks = [{"tag":"delete", "print":None, "mask":"mask.png", "erase":[18, 9, 70, 32]},
                 {"tag":"another", "print":None, "erase":[600, 30, 9, 8]}]
        actual, _, lock = touch.locked_plate(self.orig, self.plate, marks, self.work, {})
        self.assertEqual(lock, {"authorized_pixels":51*29 - 12*7 + 9*8, "outside_changed_pixels":0})
        with Image.open(self.orig) as original:
            expected = original.copy()
            draw.point((501, 19), fill=0)
            draw.rectangle((600, 30, 608, 37), fill=255)
            expected.paste(actual, (0,0), mask)
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertNotEqual(actual.tobytes(), original.tobytes())

    def test_mask_alone_and_local_mask(self):
        mask = Image.new("L", self.plate.size)
        ImageDraw.Draw(mask).ellipse((25, 15, 89, 51), fill=255)
        mask.save(self.work/"erase.png")
        item = {"tag":"erase", "print":None, "erase":"erase.png"}
        actual, rows, lock = touch.locked_plate(self.orig, self.plate, [item], self.work, {})
        self.assertEqual(lock["authorized_pixels"], mask.histogram()[255])
        self.assertEqual(rows[0]["box"], [25, 15, 90, 52])
        mask.crop((25, 15, 90, 52)).save(self.work/"local.png")
        revised = dict(item, erase=[25,15,65,37], mask="local.png")
        alternate, _, _ = touch.locked_plate(self.orig, self.plate, [revised], self.work, {})
        self.assertEqual(actual.tobytes(), alternate.tobytes())

    @unittest.skipUnless(FontBuilder and glyphs.installed("DejaVuSans.ttf"),
                         "Generating a three-face fixture requires fontTools and DejaVu Sans")
    def test_clean_cli_cmap_falls_back_per_character_and_preserves_exterior(self):
        name = "NotoSansCJK-Regular.ttc"
        make_collection(self.work/name)
        label = "转化率 CO₂ 10⁻³ μ µ Δ ± ≤"
        mark = {"tag":"rate", "was":"转化率 CO2", "print":label, "font":name, "size":23,
                "erase":[14, 5, 345, 47], "box":[20, 9, 330, 39]}
        m.save(self.src/"case.json", {"case_id":"rescue", "requested_language_mode":"zh", "output_contract":{
            "figure":{"value":"out.png"}, "labels_check":{"value":"checked.json"}}})
        m.save(self.work/"lettering.json", {"route":"G", "scenario":"formula_fix", "marks":[mark]})
        self.cli("--grid", "--step", "50")
        with Image.open(self.work/"grid.png") as grid:
            self.assertNotEqual(grid.getpixel((50, 81)), grid.getpixel((51, 81)))
        self.cli("--clean", "clean.png", "--text-only")
        sheet = m.load(self.work/"typesetting.json")
        self.assertEqual(sheet["outside_changed_pixels"], 0)
        self.assertEqual(sheet["authorized_pixels"], 345*47)
        result = m.load(self.out/"result.json")
        self.assertEqual(result["native_edit"]["outside_changed_pixels"], 0)
        self.assertEqual(result["native_edit"]["mode"], "clean")
        self.assertEqual(result["status"], "completed")
        with Image.open(self.orig) as original, Image.open(self.out/"out.png") as actual:
            self.assertEqual(actual.size, original.size)
            expected = original.copy()
            expected.paste(actual.crop((14, 5, 359, 52)), (14, 5))
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertNotEqual(actual.tobytes(), original.tobytes())
        placement = sheet["placements"][0]
        self.assertEqual(placement["font_index"], 2)
        self.assertEqual("".join(r["text"] for r in placement["runs"]), label)
        fallback = "".join(r["text"] for r in placement["runs"] if r["font"] == "DejaVu Sans")
        self.assertEqual(fallback, "₂⁻³μµΔ±≤")
        # The collection in the work folder is also selected for a formula-only run.
        formula = {"text":"CO₂ 10⁻³ μ", "size":24, "box":[20, 9, 330, 39]}
        _, rows = touch.clean_plate(self.plate, [formula], self.work, {})
        self.assertEqual(rows[0]["font_index"], 2)
        self.assertEqual(rows[0]["runs"][1]["font"], "DejaVu Sans")
        # A separate path exercises FreeType coverage probes when fontTools is unavailable.
        with patch.object(glyphs, "TTFont", None):
            _, rows = touch.clean_plate(self.plate, [dict(mark, font_index=0)], self.work, {})
            self.assertEqual(rows[0]["font_index"], 0)
            self.assertEqual([r["text"] for r in rows[0]["runs"]], [r["text"] for r in placement["runs"]])

    def test_grid_uses_pixels_and_leaves_source_unchanged(self):
        original = self.plate.tobytes()
        overlay = touch.overlay_grid(self.plate, 50)
        self.assertNotEqual(overlay.getpixel((100, 47)), self.plate.getpixel((100, 47)))
        self.assertEqual(overlay.getpixel((99, 47)), self.plate.getpixel((99, 47)))
        self.assertEqual(self.plate.tobytes(), original)
        with self.assertRaisesRegex(ValueError, "grid step"):
            touch.overlay_grid(self.plate, 0)

    def test_resized_plate_and_clipped_ink_are_measured_separately(self):
        item = {"tag":"rate", "text":"Yield 85%", "size":25,
                "box":[20, 10, 175, 42], "erase":[20, 10, 77, 42]}
        for dimensions, drift in (((320, 110), 0), ((336, 110), .05)):
            result, rows, lock = touch.locked_plate(
                self.orig, self.plate.resize(dimensions), [item], self.work, {})
            self.assertEqual(lock["outside_changed_pixels"], 0)
            self.assertEqual(lock["plate_original_size"], list(dimensions))
            self.assertEqual(lock["plate_aspect_drift"], drift)
            self.assertEqual(result.size, self.plate.size)
            self.assertGreater(rows[0]["clipped_ink_pixels"], 0)
            with Image.open(self.orig) as original:
                self.assertEqual(result.crop((97, 0, 640, 220)).tobytes(), original.crop((97, 0, 640, 220)).tobytes())
        with self.assertRaisesRegex(ValueError, "aspect drift"):
            touch.locked_plate(self.orig, self.plate.resize((337, 110)), [item], self.work, {})
