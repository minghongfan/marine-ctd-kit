import sys; sys.dont_write_bytecode = True
import contextlib
import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from zipfile import ZipFile

try:
    from pptx import Presentation
    with contextlib.redirect_stdout(sys.stderr):
        import pymupdf as pdf
except ImportError as exc:
    raise RuntimeError("Install python-pptx and PyMuPDF to run the deck fixtures") from exc

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "slides.py"


def store(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode())


class Creation(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        tmp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [tmp / name for name in ("inputs", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        store(self.src / "case.json", {"case_id": "OER-023", "mode": "generate", "duration_seconds": 100,
                                       "output_contract": {"talk": "string", "support": "string"}})
        (self.src / "task.md").write_bytes(b"Prepare a short oxygen evolution seminar.")
        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = "Discard this sample"
        deck.save(self.src / "template.pptx")
        (self.src / "paper.md").write_bytes("Ni foam yielded 89.4% at 310 K. Pt yielded 76.2%.".encode())
        self.plan = {"duration": 100, "corpus": ["paper.md"],
                     "bind": {"talk": "presentation.pptx", "support": "content_map.json"},
                     "sequence": [
                         {"layout": 1, "seconds": 30, "reason": "State the question",
                          "fill": {"0": "Oxygen evolution on nickel foam"}},
                         {"layout": 4, "seconds": 70, "reason": "Compare yields",
                          "fill": {"0": "Nickel foam reached 89.4% at 310 K",
                                   "1": {"grid": [["Support", "Yield (%)"], ["Ni", "89.4"], ["Pt", "76.2"]]},
                                   "2": {"plot": {"Yield (%)": [89.4, 76.2]}, "labels": ["Ni", "Pt"]}},
                          "speech": "Compare the supports at the stated temperature."}]}
        self.file = self.out / "presentation.pptx"

    def execute(self, cmd, *opts, good=True):
        store(self.work / "sequence.json", self.plan)
        # Mock office discovery in this CLI child only. Keep the OOXML checks active.
        outcome = subprocess.run([sys.executable, "-B", SCRIPT, cmd, "-i", self.src, "-w", self.work,
                                  "-o", self.out, *opts], capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(outcome.returncode == 0, good, outcome.stderr)
        self.assertFalse(outcome.stdout)
        result = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(result["case_id"], "OER-023")
        self.assertTrue({"talk", "support"} <= result.keys())
        self.assertEqual(result["status"], "completed" if good and cmd in ("build", "verify") else "partial")
        if good and cmd in ("build", "verify"):
            self.assertEqual(json.loads((self.work / "slide_review.json").read_bytes())["mode"], "OOXML")
        return result

    def test_native_deck_and_evidence(self):
        self.execute("inspect")
        catalogue = json.loads((self.work / "catalogue.json").read_bytes())["template.pptx"]
        self.assertEqual(catalogue["layouts"][3]["layout"], 4)
        self.assertEqual([s["slot"] for s in catalogue["layouts"][3]["slots"]], ["0", "1", "2"])
        self.execute("build")
        deck = Presentation(self.file)
        self.assertEqual(len(deck.slides), 2)
        self.assertEqual(len(deck.slides[0].placeholders), 1)
        self.assertEqual(deck.slides[0].shapes.title.text, "Oxygen evolution on nickel foam")
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text, self.plan["sequence"][1]["speech"])
        self.assertEqual(next(s.table for s in deck.slides[1].shapes if s.has_table).cell(1, 1).text, "89.4")
        chart = next(s.chart for s in deck.slides[1].shapes if s.has_chart)
        self.assertEqual(chart.series[0].values, (89.4, 76.2))
        self.assertEqual(chart.value_axis.minimum_scale, 0)
        self.assertIn("310\u00a0K", deck.slides[1].shapes.title.text)
        data = json.loads((self.out / "content_map.json").read_bytes())
        self.assertEqual(data["deck_sha256"], hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.assertEqual(sum(s["seconds"] for s in data["slides"]), 100)
        self.assertIn({"token": "310", "unit": "K", "witness": "paper.md"}, data["slides"][1]["facts"])
        self.execute("verify")
        data["slides"][1]["facts"].clear()
        store(self.out / "content_map.json", data)
        self.execute("verify", good=False)

    def test_no_unsupported_claims_or_identifiers(self):
        title = self.plan["sequence"][0]["fill"]
        for wording in ("OER-023", "Measured 89.4 mV", "Unverified rate 89.41%", "Efficiency −89.4%"):
            with self.subTest(wording=wording):
                title["0"] = wording
                self.execute("build", good=False)
                self.assertFalse(self.file.exists())
        title["0"] = "Catalyst activity"
        self.plan["sequence"][1]["fill"]["2"]["plot"]["Yield (%)"][1] = 99.6
        self.execute("build", good=False)

    def test_bad_timing_or_unbound_contract(self):
        self.plan["sequence"][1]["seconds"] += 1
        self.execute("build", good=False)

        self.plan["duration"] += 1
        self.execute("build", good=False)
        self.plan["duration"] -= 1
        self.plan["sequence"][1]["seconds"] -= 1
        del self.plan["bind"]["talk"]
        self.execute("build", good=False)

    def test_source_revision_invalidates_the_evidence(self):
        self.execute("build")
        (self.src / "paper.md").write_bytes(b"Revised Ni yield was 88.0% at 310 K. Pt yielded 76.2%.")
        result = self.execute("verify", good=False)
        self.assertIn("89.4", result["uncertainty"][0])

    def test_rotated_page_crops_and_native_placement(self):
        with pdf.open() as doc:
            for rotation in (0, 90, 180, 270):
                page = doc.new_page(width=320, height=420)
                page.draw_rect((65, 80, 245, 165), fill=(0.1, 0.3, 0.6))
                page.insert_text((45, 210), "Figure 1. Ni foam at 310 K")
                page.set_rotation(rotation)
            doc.save(str(self.src / "paper.pdf"))
        self.execute("figcrop-all", "-d", "180", good=False)
        self.execute("figcrop-all")
        folder = self.work / "crops"
        index = json.loads((folder / "index.json").read_bytes())
        self.assertEqual([r["page"] for r in index], [1, 2, 3, 4])
        for record in index:
            pix = pdf.Pixmap(str(folder / record["file"]))
            self.assertGreaterEqual(pix.xres, 220)
            self.assertGreater(pix.width * pix.height, 10000)
            self.assertLess(pix.pixel(pix.width // 2, pix.height // 2)[0], 80)
        last = self.plan["sequence"][1]
        last["fill"]["2"] = {"art": "paper.pdf", "page": 2, "box": index[1]["box"]}
        self.plan["corpus"].append("paper.pdf")
        self.execute("build", good=False)
        last["readout"] = [""]
        self.execute("build")
        with ZipFile(self.file) as bundle:
            self.assertTrue(any(n.startswith("ppt/media/") for n in bundle.namelist()))

    def test_help_for_every_command(self):
        for command in ([], ["inspect"], ["figcrop-all"], ["edit"], ["build"], ["diff"], ["verify"]):
            result = subprocess.run([sys.executable, "-B", SCRIPT, *command, "--help"], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"usage:", result.stdout)

    def test_absent_notes_body_and_unsupported_numeric_note(self):
        sys.path.insert(0, str(SCRIPT.parent))
        try:
            import slides
        finally:
            sys.path.pop(0)
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[0])
        notes = slide.notes_slide
        frame = notes.notes_text_frame
        parent = frame._txBody.getparent()
        parent.getparent().remove(parent)
        self.assertIsNone(notes.notes_text_frame)
        slides.set_speech(slide, "Nickel foam at 310 K")
        self.assertEqual(notes.notes_text_frame.text, "Nickel foam at 310 K")
        self.plan["sequence"][1]["speech"] = "At 415 K the yield rose."
        self.execute("build", good=False)

    def test_inspect_mapping_rerun_and_restricted_readback(self):
        def call(*options, expected=0):
            raw = subprocess.run([sys.executable, "-B", *options, "-i", self.src, "-w", self.work, "-o", self.out],
                                 capture_output=True, env=dict(os.environ, PATH=""))
            self.assertEqual(raw.returncode, expected, raw.stderr)
        case = json.loads((self.src/"case.json").read_bytes())
        rules = case["output_contract"]
        rules.update(allowed_files=["result.json","presentation.pptx"], rate={"type":"number"}, metals={"type":"array"},
                     condition={"type":"object"}, conclusion={"type":"string"})
        (self.src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        call(SCRIPT, "--inspect")
        self.assertFalse(self.out.exists())
        self.assertTrue((self.work/"sequence_digest.md").is_file())
        self.assertIn("template.pptx",json.loads((self.work/"catalogue.json").read_bytes()))
        self.assertTrue(json.loads((self.work/"sequence.starter.json").read_bytes()))
        self.plan["bind"].pop("support")
        rules.pop("support")
        (self.src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        store(self.work/"sequence.json", self.plan)
        call(SCRIPT, "build", expected=2)
        result = self.out/"result.json"
        pending = json.loads(result.read_bytes())
        self.assertEqual(set(pending["needs_agent_mapping"]), {"rate","metals","condition","conclusion"})
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json","presentation.pptx"})
        mapping = self.work/"contract_values.json"
        mapping.write_bytes(b'{"rate":true}')
        call(SCRIPT, "--finalize-values", mapping, expected=2)
        self.assertEqual(json.loads(result.read_bytes()), pending)
        values = {"rate":84.6, "metals":["Ni","Cu"], "condition":{"K":320}, "conclusion":"Compare yields"}
        mapping.write_bytes(json.dumps(values, allow_nan=False).encode())
        call(SCRIPT, "--finalize-values", mapping)
        call(SCRIPT, "verify")
        saved = json.loads(result.read_bytes())
        self.assertEqual(saved["status"], "completed")
        self.assertEqual({k:saved[k] for k in values}, values)
        self.assertTrue(saved["all_present"])
        private = self.work/"private-evidence"
        self.assertTrue((private/"evidence_map.json").is_file())
        replayed = self.out.parent/"replayed"
        rerun = subprocess.run([sys.executable, "-B", private/"reproduce.py", "--input", self.src, "--output", replayed,
                                "--finalize-values", mapping], capture_output=True, env=dict(os.environ,PATH=""))
        self.assertEqual(rerun.returncode,0,rerun.stderr)
        self.assertEqual({p.name for p in replayed.iterdir()}, {"result.json","presentation.pptx"})
        second = json.loads((replayed/"result.json").read_bytes())
        self.assertEqual({k:second[k] for k in values},values)
        call(SCRIPT, "build", expected=2)
        call(SCRIPT, "--finalize-values", mapping)
        self.assertTrue(json.loads(result.read_bytes())["all_present"])
