"""Exercise the simple CLI against generated figures and independent reading formats."""
import sys
sys.dont_write_bytecode = True

import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import glyphs
    import measure as m
    import observations
    from workflow import scratch
finally:
    sys.path.pop(0)


class NativeAudit(unittest.TestCase):
    def setUp(self):
        pool = scratch()
        root = pool.__enter__()
        self.addCleanup(pool.__exit__, None, None, None)
        self.src, self.work, self.out = (root/f for f in ("in", "work", "out"))
        self.src.mkdir()
        self.work.mkdir()

    def release(self, *flags, code=0):
        run = subprocess.run([sys.executable, "-B", SCRIPTS/"proofread.py", "--input", self.src,
                              "--work", self.work, "--output", self.out, *flags],
                             env=dict(os.environ, PATH=""), capture_output=True)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        return m.load(self.out/"result.json")

    def test_svg_object_paths_preserve_editable_scientific_trace(self):
        data = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 90">'
                '<path stroke="#a35422" d="M 25 32 L 123 21"/>'
                '<text x="42" y="20" id="gas">CO2</text></svg>')
        m.save(self.src/"original.svg", data.encode())
        m.save(self.src/"case.json", {"case_id":"oxide", "output_contract":{
            "figure":{"type":"object", "properties":{"path":{"const":"art/oxide.svg"}}, "required":["path"]},
            "labels_check":{"type":"path", "required":True, "value":"audit/oxide.json"}}})
        m.save(self.work/"lettering.json", {"route":"V", "marks":[{"tag":"gas", "was":"CO2", "print":"CO₂"}]})
        result = self.release()
        self.assertEqual(result["figure"], {"path":"art/oxide.svg"})
        self.assertTrue(result["all_present"] and result["contract_valid"])
        self.assertEqual(result["verification_scope"], "editable_svg")
        self.assertFalse(result["visual_verified"])
        tree = ElementTree.parse(self.out/"art/oxide.svg").getroot()
        self.assertEqual(tree[0].attrib, ElementTree.fromstring(data)[0].attrib)
        self.assertEqual(tree[1].text, "CO₂")
        self.assertEqual(m.load(self.out/"audit/oxide.json")["checks"][0]["actual_text_source"], "svg_xml")

    def test_all_readback_containers_and_negative_evidence(self):
        proof = {"edition":"en", "breaks":{"gas":{"lines":["CO₂"]}}}
        spec = {"marks":[{"tag":"gas", "was":"CO2"}]}
        for key in (None, "labels", "rows", "checks", "readings", "observations"):
            rows = [{"observed":"CO₂", "method":"human"}]
            review = rows if key is None else {key:rows}
            result, warnings = observations.normalize(review, proof, spec, "A", "B", "C", "D")
            self.assertEqual(warnings, [])
            self.assertEqual(observations.issues(result[0], proof), {})
            rows[0].update(match=False)
            result, _ = observations.normalize(review, proof, spec, "A", "B", "C", "D")
            self.assertEqual(observations.issues(result[0], proof), {"gas":"REVIEWER_FLAGGED"})
            rows[0].update(figure_sha256="earlier")
            result, warnings = observations.normalize(review, proof, spec, "A", "B", "C", "D")
            self.assertIsNone(result)
            self.assertIn("STALE_READBACK", warnings[0])
        # Verify visual method aliases and clean erasure confirmation vs residual text.
        erase_proof = {"edition":"en", "breaks":{"gas":{"lines":["CO₂"]}, "old":{"lines":[]}}}
        erase_spec = {"marks":[{"tag":"gas", "was":"CO2"}, {"tag":"old", "was":"Threshold"}]}
        review = {"canvas_review":"vision", "observations":[
            {"tag":"gas", "via":"blind_readback", "blind_readback":"CO₂\n"},
            {"tag":"old", "via":"blind_readback", "erased":True}]}
        res, warn = observations.normalize(review, erase_proof, erase_spec, "A", "B", "C", "D")
        self.assertEqual(warn, [])
        self.assertEqual(res[0]["canvas_review"], "vlm")
        self.assertEqual(observations.issues(res[0], erase_proof), {})
        for residual in ("Threshold", "(erased)", "[deleted]"):
            review["observations"][1]["observed_text"] = residual
            res_bad, _ = observations.normalize(review, erase_proof, erase_spec, "A", "B", "C", "D")
            self.assertEqual(observations.issues(res_bad[0], erase_proof), {"old":"UNCONFIRMED_ERASURE"})

    @unittest.skipUnless(Image, "Pillow is required for synthetic raster fixtures")
    def draw(self, path, lines, threshold=False):
        image = Image.new("RGB", (610, 140), "#f9fafb")
        draw = ImageDraw.Draw(image)
        draw.line([(10, 58), (10, 123), (598, 123)], fill="black", width=3)
        draw.line([(18, 101), (156, 68), (268, 87), (550, 53)], fill="#21667b", width=5)
        font = glyphs.installed("DejaVuSans.ttf")
        if any(m.HAN.search(line) for line in lines):
            font = glyphs.installed("NotoSansCJK-Regular.ttc") or glyphs.installed("msyh.ttc")
        face = ImageFont.truetype(str(font), 14) if font else ImageFont.load_default()
        for i, label in enumerate(lines):
            if not font and not label.isascii():
                # Geometry-only fixture. It receives no transcription or visual verdict.
                draw.rectangle((35, 8, 57, 21), fill="#384863")
            else:
                draw.text((35, 6+i*19), label, font=face, fill="black")
        if threshold:
            draw.text((392, 21), "Threshold", fill="black")
        image.save(path)

    @unittest.skipUnless(Image, "Pillow is required for synthetic raster fixtures")
    def test_four_scenarios_use_delivery_pixels_for_audit_and_honor_each_contract(self):
        paths = {"figure":{"type":"path", "value":"panels/main.png", "required":True},
                 "labels_check":{"type":"path", "value":"records/labels.json", "required":True}}
        schemas = [paths, {"required_fields":list(paths), "required_files":["panels/main.png", "records/labels.json"]},
                   {"type":"object", "required":list(paths), "properties":paths}]
        cases = [("targeted_typo", "Rtae", "Rate"), ("formula_fix", "CO2", "CO₂"),
                 ("long_title_and_delete", "Yield", "Catalyst yield at 320 K (n = 6)"),
                 ("glossary_translate", "Rate", "速率")]
        for index, (mode, old, new) in enumerate(cases):
            with self.subTest(mode=mode):
                self.work = self.work.parent/("work-"+mode)
                self.out = self.out.parent/("out-"+mode)
                self.work.mkdir()
                edition = "zh" if mode == "glossary_translate" else "en"
                if edition == "zh":
                    m.save(self.src/"terms.json", {"confirmed_translations":{old:new}})
                m.save(self.src/"case.json", {"case_id":"panel", "requested_language_mode":edition,
                                              "output_contract":schemas[index % len(schemas)]})
                title = mode == "long_title_and_delete"
                mark = {"tag":"label", "was":old, "print":new, "mode":mode}
                marks = [mark] + ([{"tag":"old", "was":"Threshold", "print":None}] if title else [])
                m.save(self.work/"lettering.json", {"marks":marks, "scenario":mode})
                self.draw(self.src/"original.png", [old], threshold=title)
                lines = m.lettering(mark, edition)["lines"]
                self.draw(self.work/"candidate.png", lines)
                result = self.release("--native-edit", "--text-only")
                self.assertEqual(result["status"], "completed")
                self.assertTrue(result["contract_valid"] and result["all_present"])
                self.assertFalse(result["visual_verified"])
                self.assertEqual(result["metrics"]["scenario"], mode)
                self.assertEqual(result["native_edit"]["mode"], "full_translation" if edition == "zh" else "direct")
                self.assertEqual(result["native_edit"]["delivery_sha256"], m.stamp(self.out/"panels/main.png"))
                self.assertEqual(m.load(self.out/"records/labels.json")["scenario"], mode)
                self.assertEqual(len(list((self.work/"audit_tiles").glob("*.png"))), 4)
                with Image.open(next((self.work/"audit_strips").glob("strip-*.png"))) as pair:
                    self.assertEqual(pair.size, (610*3, 140*6+2))
                with Image.open(self.work/"diff_heatmap.png") as heat:
                    self.assertIsNotNone(heat.getbbox())
                if title:
                    self.assertEqual(len(lines), 2)
                    self.assertTrue(any("(n = 6)" in line for line in lines))
                    self.assertTrue(any("320 K" in line for line in lines))

    @unittest.skipUnless(Image, "Pillow is required for synthetic raster fixtures")
    def test_stale_readback_is_advisory_and_a_new_review_replaces_the_warning(self):
        m.save(self.src/"case.json", {"case_id":"rate", "target_language":"en"})
        m.save(self.work/"lettering.json", {"marks":[{"tag":"rate", "was":"Rtae", "print":"Rate"}]})
        self.draw(self.src/"original.png", ["Rtae"])
        self.draw(self.work/"edited.png", ["Rate"])
        fresh = {"canvas_review":"human", "checks":[{"id":"rate", "actual":"Rate"}]}
        m.save(self.work/"readback.json", dict(fresh, image_sha256="stale"))
        m.save(self.work/"labels_check.json", fresh)
        first = self.release()
        self.assertTrue(first["all_present"] and first["contract_valid"])
        self.assertFalse(first["visual_verified"] or first["all_verified"])
        self.assertEqual(first["status"], "needs_review")
        self.assertEqual(first["verified_count"], 0)
        self.assertIn("STALE_READBACK", str(first["warnings"]))
        (self.work/"readback.json").unlink()
        next_result = self.release()
        self.assertTrue(next_result["visual_verified"])
        self.assertNotIn("STALE_READBACK", str(next_result["warnings"]))

    @unittest.skipUnless(Image, "Pillow is required for synthetic raster fixtures")
    def test_failed_rerun_replaces_stale_pixel_audit_and_records_aspect_drift(self):
        m.save(self.src/"case.json", {"case_id":"scale", "target_language":"en"})
        m.save(self.work/"lettering.json", {"marks":[{"tag":"x", "was":"Rtae", "print":"Rate"}]})
        self.draw(self.src/"original.png", ["Rtae"])
        trial = self.work/"candidate.png"
        self.draw(trial, ["Rate"])
        with Image.open(trial) as pixels:
            image = pixels.copy()
        image.resize((640, 140)).save(trial)
        result = self.release("--native-edit", "--text-only")
        self.assertEqual(result["status"], "completed")
        self.assertAlmostEqual(result["metrics"]["aspect_drift"], 30/610)
        self.assertIn("Wide banner aspect drift", str(result["warnings"]))
        self.assertTrue(m.load(self.work/"pixel_audit.json")["ok"])
        for failure in ("distorted", "corrupt", "missing"):
            if failure == "distorted":
                image.resize((641, 140)).save(trial)
            elif failure == "corrupt":
                trial.write_bytes(b"missing PNG trailer")
            else:
                trial.unlink()
            result = self.release("--native-edit", "candidate.png", code=2)
            self.assertEqual(result["status"], "partial")
            check = m.load(self.work/"pixel_audit.json")
            self.assertFalse(check["ok"])
            self.assertTrue(check["issues"])
            if failure == "distorted":
                self.assertGreater(check["metrics"]["aspect_drift"], .05)

    @unittest.skipUnless(Image and glyphs.installed("DejaVuSans.ttf"), "Requires DejaVu Sans")
    def test_standard_library_unicode_cmap_supports_scientific_glyphs(self):
        path = glyphs.installed("DejaVuSans.ttf")
        with patch.object(glyphs, "TTFont", None):
            glyphs.cmap.cache_clear()
            codes = glyphs.coverage(ImageFont.truetype(str(path), 18))
        self.assertTrue(set(map(ord, "CO₂ 10⁻³ μ µ Δ − ≤ ± × °C")) <= codes)
        self.assertNotIn(ord("氧"), codes)
