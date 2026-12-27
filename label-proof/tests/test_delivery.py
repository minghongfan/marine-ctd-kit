import sys; sys.dont_write_bytecode = True
import hashlib
import json
import struct
import subprocess
import unittest
import zlib
try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise RuntimeError('Pillow is needed for image format tests') from exc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import proofread
finally:
    sys.path.pop(0)


def panel(edited=False, width=96, guide=True, transform=None):
    """An RGB electrode trace with a movable subscript and a removable guide."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    def pixel(x, y):
        if x == 5 or y == 27 or y == 22 - (x // 7) % 12:
            return b"\x06\x5e\x86"
        if (guide and not edited and y == 15) or (20 <= x < 24 and y == (8 if edited else 5)):
            return b"\x40\x40\x40"
        return b"\xff\xff\xff"

    def sample(x, y):
        rgb = pixel(x, y)
        return transform(x, y, rgb) if transform else rgb

    rows = b"".join(b"\0" + b"".join(sample(x, y) for x in range(width)) for y in range(32))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 32, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def put(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False) + "\n").encode())


class ExteriorMetrics(unittest.TestCase):
    def compare(self, change):
        # Overlapping boxes mask four pixels. Exactly 100 pixels remain for the jump ratio.
        boxes = [(0, 0, 3, 1), (2, 0, 2, 1)]
        levels = [0]*50 + [192]*50
        source = b"\0"*12 + b"".join(bytes([v]*3) for v in levels)
        edited = b"\xff"*12 + b"".join(bytes(change(i, v)) for i, v in enumerate(levels))
        return proofread.model_fidelity((3, [source]), (3, [edited]), boxes)

    def test_padded_mask_and_antialiasing(self):
        self.assertIsNone(self.compare(lambda i, v: [v]*3))
        self.assertIsNone(self.compare(lambda i, v: [v+33]*3 if i < 20 else [v]*3))
        self.assertIn("within tolerance", self.compare(lambda i, v: [v+3]*3))

    def test_color_cast_is_independent_of_structure(self):
        note = self.compare(lambda i, v: [v+50, v, v])
        self.assertIn("advisory", note)
        self.assertIn("grid_corr=1.00000", note)
        self.assertIn("color_cos=", note)

    def test_moved_thin_line_fails_despite_matching_histograms(self):
        def line(x):
            return (1, [b"\xff"*x + b"\x00"*2 + b"\xff"*(398-x)])

        with self.assertRaisesRegex(ValueError, "grid_corr=.*color_cos=1.0000"):
            proofread.model_fidelity(line(60), line(160), [(0, 0, 10, 1)])

    def test_flat_exterior_accepts_alpha_noise_but_rejects_lost_opacity(self):
        source = (3, [bytes([64, 64, 64])*100])
        boxes = [(0, 0, 4, 1)]
        noisy = (4, [b"".join(bytes([64, 64, 64, 252+i%4]) for i in range(100))])
        self.assertIn("within tolerance", proofread.model_fidelity(source, noisy, boxes))
        with self.assertRaisesRegex(ValueError, "Non-target structure"):
            proofread.model_fidelity(source, (4, [bytes([64, 64, 64, 0])*100]), boxes)


class Delivery(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = (temp / k for k in ("in", "draft", "final"))
        (self.src / "environment").mkdir(parents=True)
        (self.src / "environment/resources.yaml").write_bytes(b"editor_env: CELL_EDITOR\n")
        (self.src / "task.md").write_bytes("\u4fdd\u7559\u82f1\u6587\uff0c\u4fee\u6b63\u4e8c\u6c27\u5316\u78b3\u4e0b\u6807\uff0c\u79fb\u9664\u954d\u9608\u503c\u7ebf\u3002".encode())
        (self.src / "original.png").write_bytes(panel())
        put(self.src / "case.json", {"case_id": "Ni-007", "output_contract":
                                    {"panel": "string", "evidence": "string"}})
        put(self.src / "capability_scope.json", {"target_language": "en"})
        put(self.src / "font_rules.json", {})
        put(self.src / "terms.json", {"Ni threshold": "\u954d\u9608\u503c"})
        self.bind = {"panel": "figure.png", "evidence": "labels_check.json"}
        self.checks = self.out / "labels_check.json"

    def cli(self, script, *options, passes=True):
        run = subprocess.run([sys.executable, "-B", SCRIPTS / script, "-i", self.src,
                              "-w", self.work, "-o", self.out, *options], capture_output=True)
        self.assertEqual(run.returncode == 0, passes, run.stdout + run.stderr)
        return json.loads((self.out / "result.json").read_bytes())

    def prepare(self):
        self.cli("measure.py")
        put(self.work / "lettering.json", {"route": "G", "bind": self.bind, "marks": [
            {"tag": "gas", "was": "CO2 at 320 K", "print": "CO₂ at 320 K", "limit": 20},
            {"tag": "old", "was": "Ni threshold", "print": None}]})
        self.cli("measure.py", "-p")
        self.assertTrue((self.work / "proof.json").is_file())
        (self.out / "figure.png").write_bytes(panel(True))
        self.cli("proofread.py", "-z")
        zoom = hashlib.sha256((self.work/"review-3x/index.json").read_bytes()).hexdigest()
        return {"digest": hashlib.sha256(panel(True)).hexdigest(), "edition": "en",
                "zoom_digest": zoom,
                "canvas_review": "human", "readings": [
                    {"tag": "gas", "observed_text": "CO₂ at 320 K", "via": "ocr"},
                    {"tag": "old", "erased": True, "via": "human"}]}

    def reject(self, evidence):
        put(self.checks, evidence)
        result = self.cli("proofread.py", passes=False)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["uncertainty"])

    def boxed_edit(self, transform, *, local=False, passes=True):
        evidence = self.prepare()
        plan = self.work / "lettering.json"
        spec = json.loads(plan.read_bytes())
        spec["marks"][0]["box"] = [18, 3, 10, 9]
        spec["marks"][1]["box"] = [0, 15, 96, 1]
        if local:
            spec.update(route="P", repair="gas", hand_picked=True, window=[19, 4, 6, 6])
            (self.work / "before.png").write_bytes(panel(guide=False))
        put(plan, spec)
        self.cli("measure.py", "-p")
        image = panel(True, transform=transform)
        (self.out / "figure.png").write_bytes(image)
        self.cli("proofread.py", "-z")
        manifest = self.work / "review-3x/index.json"
        evidence.update(digest=hashlib.sha256(image).hexdigest(),
                        zoom_digest=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                        warnings=["Slight optical variation in letter spacing"])
        put(self.checks, evidence)
        return self.cli("proofread.py", passes=passes)

    def test_model_noise_is_advisory(self):
        def jitter(x, y, rgb):
            return bytes(max(0, min(255, v + (3 if (x+y+c) % 2 else -3)))
                         for c, v in enumerate(rgb))

        result = self.boxed_edit(jitter)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual(result["warnings"][0], "Slight optical variation in letter spacing")
        self.assertIn("within tolerance", result["warnings"][1])

    def test_moderate_trace_loss_is_recorded_and_redraw_is_blocked(self):
        def erase(x, y, rgb):
            return b"\xff\xff\xff" if y == 22 - (x // 7) % 12 else rgb

        result = self.boxed_edit(erase)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("EXTERIOR_DRIFT", result["blocking_defects"])
        self.assertGreaterEqual(result["metrics"]["grid_corr"], .65)
        self.assertLess(result["metrics"]["grid_corr"], .88)
        self.assertIn("advisory", str(result["warnings"]))
        def redraw(x, y, rgb):
            return b"\x08\x54\x73" if (x+2*y)%9 < 3 else b"\xff\xff\xff"
        result = self.boxed_edit(redraw, passes=False)
        self.assertEqual(result["status"], "partial")
        self.assertIn("Non-target structure", str(result["uncertainty"]))

    def test_local_repair_rejects_one_level_of_exterior_drift(self):
        def drift(x, y, rgb):
            return b"\xfe\xff\xff" if (x, y) == (0, 0) else rgb

        result = self.boxed_edit(drift, local=True, passes=False)
        self.assertEqual(result["status"], "partial")
        self.assertIn("Non-target pixel drift", str(result["uncertainty"]))

    def test_help(self):
        for script in ("measure.py", "proofread.py"):
            subprocess.run([sys.executable, "-B", SCRIPTS / script, "--help"],
                           check=True, capture_output=True)

    def test_checkpoint_and_degradation(self):
        checkpoint = self.cli("measure.py")
        self.assertEqual(checkpoint["case_id"], "Ni-007")
        self.assertEqual(checkpoint["status"], "partial")
        for key in self.bind:
            self.assertIsNone(checkpoint[key])
        reason = "Subscript obscured by the electrode trace"
        result = self.cli("proofread.py", "-d", reason, passes=False)
        self.assertEqual(result["status"], "partial")
        self.assertIn(reason, str(result["uncertainty"]))

    def test_promotion_and_reaudit(self):
        self.boxed_edit(None)
        evidence = json.loads(self.checks.read_bytes())
        result = self.cli("proofread.py")
        self.assertEqual(result["case_id"], "Ni-007")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual({k: result[k] for k in self.bind}, self.bind)
        self.assertEqual({p.name for p in self.out.iterdir()}, {*self.bind.values(), "result.json"})
        for extra in ("report.md", "audit.csv", "reproduce.py"):
            self.assertTrue((self.work / "evidence" / extra).is_file())
        (self.out / "figure-zh.png").write_bytes(panel(True))
        self.reject(evidence)

    def test_replay_and_source_crop_integrity(self):
        self.boxed_edit(None)
        target = self.work.parent/"replayed"
        subprocess.run([sys.executable, "-B", self.work/"evidence/reproduce.py", "-i", self.src,
                        "-o", target, "--evidence", self.out],
                       capture_output=True, check=True)
        self.assertEqual({p.name for p in target.iterdir()}, {"figure.png", "labels_check.json", "result.json"})
        self.assertEqual(json.loads((target/"result.json").read_bytes())["status"], "completed")
        # Explicitly declared extras in output_contract are still published to output.
        case = json.loads((self.src/"case.json").read_bytes())
        case["output_contract"]["required_files"] = ["report.md", "reproduce.py"]
        put(self.src/"case.json", case)
        self.assertEqual(self.boxed_edit(None)["status"], "completed")
        self.assertTrue((self.out/"report.md").is_file() and (self.out/"reproduce.py").is_file())
        self.assertFalse((self.out/"audit.csv").exists())
        (self.work/"review-3x/source-001.png").write_bytes(panel(True))
        self.reject(json.loads(self.checks.read_bytes()))

    def test_explicit_allowlist_keeps_other_evidence_in_work(self):
        case = json.loads((self.src/"case.json").read_bytes())
        case["output_contract"]["allowed_files"] = ["figure.png", "/app/output/labels_check.json", "result.json"]
        put(self.src/"case.json", case)
        self.assertEqual(self.boxed_edit(None)["status"], "completed")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"figure.png","labels_check.json","result.json"})
        self.assertTrue((self.work/"evidence/report.md").is_file())
        self.assertEqual(self.cli("proofread.py")["status"], "completed")

    def test_full_canvas_still_requires_threefold_readback(self):
        evidence = self.prepare()
        evidence.pop("zoom_digest")
        self.reject(evidence)
        self.assertIn("threefold", str(json.loads((self.out/"result.json").read_bytes())["uncertainty"]))

    def test_incomplete_or_ambiguous_evidence(self):
        evidence = self.prepare()
        gas, old = evidence["readings"]
        for rows in ([], [gas], [gas, gas, old], [gas, old, dict(gas, tag="extra")],
                     [dict(gas, via=" "), old], [gas, {"tag": "old", "erased": True}],
                     [gas, dict(old, erased=1)], [gas, dict(old, observed_text="Ni")],
                     [dict(gas, erased=True), old], [dict(gas, all_ok=True), old]):
            with self.subTest(rows=rows):
                self.reject(dict(evidence, readings=rows))
        self.reject({"all_ok": True})
        self.reject(dict(evidence, all_ok=True))

    def test_science_and_edition(self):
        evidence = self.prepare()
        gas, old = evidence["readings"]
        for text in ("CO2 at 320 K", "CO₂", "CO₂ at 32 K", "\u4e8c\u6c27\u5316\u78b3 at 320 K"):
            with self.subTest(text=text):
                put(self.checks, dict(evidence, readings=[dict(gas, observed_text=text), old]))
                result = self.cli("proofread.py")
                self.assertEqual(result["status"], "needs_review")
                self.assertIn("OCR_READBACK_DISCREPANCY", str(result["uncertainty"]))
                self.assertTrue(result["contract_valid"] and result["all_present"])
        self.reject(dict(evidence, edition="zh"))

    def test_ocr_cannot_confirm_erasure_on_a_human_canvas(self):
        evidence = self.prepare()
        evidence["readings"][1]["via"] = "ocr"
        put(self.checks, evidence)
        result = self.cli("proofread.py")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("UNCONFIRMED_ERASURE", str(result["uncertainty"]))

    def test_stale_or_resized_image(self):
        evidence = self.prepare()
        self.reject(dict(evidence, digest=hashlib.sha256(panel()).hexdigest()))
        wide = panel(True, width=108)
        (self.out / "figure.png").write_bytes(wide)
        self.reject(dict(evidence, digest=hashlib.sha256(wide).hexdigest()))

    def test_locked_inputs_and_real_files(self):
        evidence = self.prepare()
        plan = self.work / "lettering.json"
        spec = json.loads(plan.read_bytes())
        spec["bind"]["panel"] = "missing.png"
        put(plan, spec)
        self.reject(evidence)
        self.cli("measure.py", "-p")
        self.reject(evidence)
        spec["bind"] = self.bind
        put(plan, spec)
        self.cli("measure.py", "-p")
        (self.src / "task.md").write_bytes(b"Keep the Ni guide.")
        self.reject(evidence)

    def test_single_repair_uses_latest_render(self):
        evidence = self.prepare()
        plan = self.work / "lettering.json"
        spec = json.loads(plan.read_bytes())
        spec.update(route="P", repair="gas", hand_picked=True, window=[19, 4, 6, 6])
        put(plan, spec)
        prior = self.work / "before.png"
        prior.write_bytes(panel(guide=False))
        put(self.checks, evidence)
        self.cli("measure.py", "-p")
        self.assertEqual(self.cli("proofread.py")["status"], "completed")
        for zone in ([20, 4, 2, 6], [0, 0, 96, 32], [-1, 4, 6, 6]):
            with self.subTest(zone=zone):
                put(plan, dict(spec, window=zone))
                self.cli("measure.py", "-p")
                self.reject(evidence)
        put(plan, spec)
        prior.write_bytes(panel())
        self.cli("measure.py", "-p")
        self.reject(evidence)
        put(plan, dict(spec, hand_picked=False))
        self.cli("measure.py", "-p", passes=False)

    def test_bad_pixels_even_with_matching_fingerprint(self):
        evidence = self.prepare()
        for bad in (panel(), panel(True)[:-8], panel(True) + b"junk"):
            (self.out / "figure.png").write_bytes(bad)
            self.reject(dict(evidence, digest=hashlib.sha256(bad).hexdigest()))

    def test_zoom_evidence_cosmetic_notes_and_locality(self):
        evidence = self.prepare()
        plan = self.work/"lettering.json"
        spec = json.loads(plan.read_bytes())
        spec["marks"][0]["box"] = [18, 3, 10, 9]
        spec["marks"][1]["box"] = [0, 15, 96, 1]
        put(plan, spec)
        self.cli("measure.py", "-p")
        request = json.loads((self.work/"edit_request.json").read_bytes())
        self.assertEqual(request["replacements"][0]["lines"], ["CO₂ at 320 K"])
        self.assertEqual(self.cli("proofread.py", "-z")["status"], "partial")
        manifest = self.work/"review-3x/index.json"
        index = json.loads(manifest.read_bytes())
        crop = manifest.parent/index["views"]["gas"]["file"]
        self.assertEqual(struct.unpack(">II", crop.read_bytes()[16:24]), (30, 27))
        self.reject(evidence)
        evidence.update(zoom_digest=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                        warnings=["Slight optical variation in letter spacing"])
        put(self.checks, evidence)
        result = self.cli("proofread.py")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["warnings"], evidence["warnings"])
        crop.write_bytes(panel())
        self.reject(evidence)
        # Unmask the erased guide to exercise a moderate structural discrepancy.
        spec["marks"][1]["box"] = [0, 15, 20, 1]
        put(plan, spec)
        self.cli("measure.py", "-p")
        self.cli("proofread.py", "-z")
        evidence["zoom_digest"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        put(self.checks, evidence)
        result = self.cli("proofread.py")
        self.assertIn("advisory", str(result["warnings"]))
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("EXTERIOR_DRIFT", str(result["uncertainty"]))
        self.assertEqual(result["metrics"], json.loads(self.checks.read_bytes())["pixel_audit"])

    def test_invalid_or_incomplete_review_boxes(self):
        self.prepare()
        plan = self.work/"lettering.json"
        spec = json.loads(plan.read_bytes())
        for box in ([0, 0, 97, 6], [0, 1, 0, 4], [1, 1, 8, 4]):
            spec["marks"][0]["box"] = box
            put(plan, spec)
            self.cli("measure.py", "-p", passes=False)

    def test_inventory_and_checkpoint_survive_missing_font_policy(self):
        self.cli("measure.py")
        scan = json.loads((self.work / "inventory.json").read_bytes())
        self.assertEqual(scan["edition"], "en")
        self.assertEqual(scan["G"], [96, 32])
        self.assertEqual(scan["environment_names"], ["CELL_EDITOR"])
        self.assertEqual(len(scan["inputs"]), 7)
        (self.src / "font_rules.json").unlink()
        self.assertEqual(self.cli("measure.py")["status"], "partial")
        scan = json.loads((self.work / "inventory.json").read_bytes())
        self.assertNotIn("font_rules.json", scan["inputs"])
        self.assertIsNone(scan["font_rules_sha256"])
        self.assertEqual(scan["edition"], "en")

    def test_aligned_high_contrast_trace_and_a_locked_prompt(self):
        evidence = self.prepare()
        source = Image.new("RGBA", (400, 200), (255,255,255,0))
        ink = ImageDraw.Draw(source)
        ink.line([(15,160), (150,100), (355,80)], fill="#125372", width=8)
        ink.text((12,10), "CO2 at 320 K", fill="black")
        ink.text((180,10), "Ni threshold", fill="black")
        source.save(self.src/"original.png")
        aligned = Image.new("RGB", source.size, "white")
        aligned.paste(source, mask=source.getchannel("A"))
        ink = ImageDraw.Draw(aligned)
        ink.rectangle((0,0,399,38), fill="white")
        ink.text((12,10), "CO", fill="black")
        ink.text((28,14), "2", fill="black")
        ink.text((38,10), " at 320 K", fill="black")
        image = self.out/"figure.png"
        aligned.resize((420,210)).save(image)
        plan = self.work/"lettering.json"
        sheet = json.loads(plan.read_bytes())
        for mark, box in zip(sheet["marks"], ([8,6,110,25], [177,6,120,25])):
            mark["box"] = box
        put(plan, sheet)
        self.cli("measure.py", "-p")
        self.cli("proofread.py", "-z")
        evidence.update(digest=hashlib.sha256(image.read_bytes()).hexdigest(),
                        zoom_digest=hashlib.sha256((self.work/"review-3x/index.json").read_bytes()).hexdigest())
        put(self.checks, evidence)
        result = self.cli("proofread.py")
        # Resampling a hard-edged trace adds a long run of high-contrast intermediate shades.
        self.assertGreater(result["metrics"]["grid_corr"], .99)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("EXTERIOR_DRIFT", result["blocking_defects"])
        self.assertTrue(result["all_present"] and result["contract_valid"])
        self.assertIn("bilinear", str(result["warnings"]))
        self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), evidence["digest"])
        put(self.work/"edit_request.json", {"edition":"zh"})
        self.reject(evidence)
        self.assertIn("Edit request changed", str(json.loads((self.out/"result.json").read_bytes())["uncertainty"]))
