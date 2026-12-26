import sys; sys.dont_write_bytecode = True
import hashlib
import io
import json
import os
import subprocess
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from zipfile import ZipFile

try:
    from openpyxl import load_workbook
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("Install python-pptx and openpyxl to run the editing fixtures") from exc


TOOL = Path(__file__).resolve().parents[1] / "scripts" / "slides.py"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def source_deck(path):
    deck = Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[6])
    first.shapes.add_textbox(0, 0, Inches(6), Inches(1)).text = "Electrolyte at 298 K"
    test = deck.slides.add_slide(deck.slide_layouts[5])
    head = test.shapes.add_textbox(0, 0, Inches(8), Inches(1)).text_frame.paragraphs[0]
    for word, bold in (("Nikel", True), (" oxide", False)):
        run = head.add_run()
        run.text = word
        run.font.bold = bold
        run.font.color.rgb = RGBColor(18, 78, 102)
        east = OxmlElement("a:ea")
        east.set("typeface", "Noto Sans CJK SC")
        run._r.get_or_add_rPr().append(east)
    field = OxmlElement("a:fld")
    field.set("type", "slidenum")
    field.set("id", "{AA436671-66A4-44B3-85F3-8469D8401291}")
    value = OxmlElement("a:t")
    value.text = "2"
    field.append(value)
    test.shapes.add_textbox(Inches(9), 0, Inches(1), Inches(1)).text_frame.paragraphs[0]._p.append(field)
    table = test.shapes.add_table(3, 2, 0, Inches(2), Inches(4), Inches(2)).table
    for i, row in enumerate((("Metal", "FE (%)"), ("Ni", "81.3"), ("Cu", "87.2"))):
        for j, word in enumerate(row):
            table.cell(i, j).text = word
    data = CategoryChartData()
    data.categories = ["Ni", "Cu"]
    data.add_series("FE (%)", [81.3, 87.2])
    test.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5), Inches(2), Inches(4), Inches(3), data)
    last = deck.slides.add_slide(deck.slide_layouts[6])
    last.shapes.add_textbox(0, 0, Inches(5), Inches(1)).text = "Obsolete calibration"
    last.notes_slide.notes_text_frame.text = "Discarded probe"
    deck.save(path)


def store(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode())


class SurgicalRevision(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = (temp / d for d in ("in", "draft", "delivery"))
        self.src.mkdir()
        self.work.mkdir()
        self.start = self.src / "starting.pptx"
        self.final = self.out / "presentation.pptx"
        source_deck(self.start)
        self.original = self.start.read_bytes()
        self.bind = {"deck_file": "presentation.pptx", "audit_file": "content_map.json"}
        store(self.src / "case.json", {"case_id": "LAB-NI", "duration_seconds": 90,
                                      "output_contract": dict.fromkeys(self.bind, "string")})
        (self.src / "task.md").write_bytes(b"Lead with corrected Faradaic efficiencies. Remove calibration.")
        (self.src / "paper.md").write_bytes(b"Nickel oxide at 298 K. FE for Ni was 84.6 % and Cu was 87.2 %.")
        self.change = dict(origin=2, seconds=40, reason="Correct nickel and update FE",
                           revise=[dict(find="Nikel oxide", write="Nickel oxide")],
                           cells=[dict(table=1, row=2, column=2, write="84.6")],
                           points=[dict(chart=1, series=1, point=1, value="84.6")])
        self.plan = dict(duration=90, corpus=["paper.md"], bind=self.bind, drop={"3": "Retired probe"},
                         sequence=[self.change, dict(origin=1, seconds=50, reason="Keep electrolyte details")])

    def invoke(self, command, success=True):
        store(self.work / "sequence.json", self.plan)
        # Mock office discovery in this CLI child only. Keep the OOXML checks active.
        run = subprocess.run([sys.executable, "-B", TOOL, command, "-i", self.src, "-w", self.work,
                              "-o", self.out], capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(run.returncode == 0, success, run.stdout + run.stderr)
        result = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(result["case_id"], "LAB-NI")
        self.assertTrue(self.bind.keys() <= result.keys())
        self.assertEqual(result["status"], "completed" if success and command != "inspect" else "partial")
        if success and command != "inspect":
            self.assertEqual(json.loads((self.work / "slide_review.json").read_bytes())["mode"], "OOXML")
        self.assertEqual(self.start.read_bytes(), self.original)
        return result

    def test_reorder_drop_and_styled_runs(self):
        self.invoke("inspect")
        result = self.invoke("edit")
        self.assertEqual({k: result[k] for k in self.bind}, self.bind)
        with ZipFile(self.start) as old, ZipFile(self.final) as new:
            static = "ppt/slides/slide1.xml"
            self.assertEqual(hashlib.sha256(new.read(static)).digest(), hashlib.sha256(old.read(static)).digest())
            self.assertNotIn("ppt/slides/slide3.xml", new.namelist())
            self.assertFalse(any(b"Discarded probe" in new.read(n) for n in new.namelist()))
            root = ET.fromstring(new.read("ppt/slides/slide2.xml"))
            field, = root.iter(A + "fld")
            self.assertEqual((field.get("type"), field.findtext(A + "t")), ("slidenum", "2"))
            styled = [r for r in root.iter(A + "rPr") if r.find(A + "ea") is not None]
            self.assertEqual([r.get("b") for r in styled], ["1", "0"])
            self.assertEqual([r.findtext(A + "t") for r in root.iter(A + "r")
                              if r.find(A + "rPr/" + A + "ea") is not None], ["Nickel", " oxide"])
            for run in styled:
                self.assertEqual(run.find(A + "ea").get("typeface"), "Noto Sans CJK SC")
                self.assertEqual(run.find(".//" + A + "srgbClr").get("val"), "124E66")
        deck = Presentation(self.final)
        self.assertEqual(len(deck.slides), 2)
        self.assertEqual(len(deck.slides[0].placeholders), 0)
        self.assertEqual(deck.slides[0].shapes[0].text, "Nickel oxide")
        self.assertEqual(deck.slides[1].shapes[0].text, "Electrolyte at 298 K")

    def test_workbook_chart_and_table_agree(self):
        self.invoke("edit")
        shapes = Presentation(self.final).slides[0].shapes
        table = next(s.table for s in shapes if s.has_table)
        chart = next(s.chart for s in shapes if s.has_chart)
        self.assertEqual(table.cell(1, 1).text, "84.6")
        self.assertEqual(chart.series[0].values, (84.6, 87.2))
        with ZipFile(self.final) as z:
            book, = [n for n in z.namelist() if n.endswith(".xlsx")]
            workbook = load_workbook(io.BytesIO(z.read(book)), data_only=True)
            self.assertEqual(list(workbook.active.values)[1:], [("Ni", 84.6), ("Cu", 87.2)])
            workbook.close()
        evidence = (self.out / "content_map.json").read_text(encoding="utf-8")
        self.assertIn("84.6", evidence)
        self.assertIn("paper.md", evidence)

    def test_history_and_independent_disk_check(self):
        self.invoke("edit")
        versions = self.out / "versions"
        self.assertEqual((versions / "v0_start.pptx").read_bytes(), self.original)
        first = self.final.read_bytes()
        self.change["revise"][0]["write"] = "Nickel oxide electrode"
        self.invoke("edit")
        self.assertEqual((versions / "v1.pptx").read_bytes(), first)
        self.assertEqual((versions / "v2.pptx").read_bytes(), self.final.read_bytes())
        self.assertNotEqual(self.final.read_bytes(), first)
        for name in ("change_log.md", "content_map.json", "reproduce.sh"):
            self.assertGreater((self.out / name).stat().st_size, 0)
        self.invoke("verify")
        self.invoke("diff")
        with ZipFile(self.final) as z:
            members = {n: z.read(n) for n in z.namelist()}
        members["ppt/slides/slide1.xml"] += b"\n"
        with ZipFile(self.final, "w") as z:
            for name, content in members.items():
                z.writestr(name, content)
        self.invoke("diff", False)
        self.invoke("verify", False)

    def test_wrong_mode_and_invalid_edits(self):
        self.invoke("build", False)
        for changes in (dict(seconds=39), dict(origin=1), dict(revise=[dict(find="2", write="5")]),
                        dict(revise=[dict(find="Nikel oxide", write="LAB-NI")]),
                        dict(cells=[dict(table=1, row=2, column=2, write="99.7")]),
                        dict(points=[dict(chart=1, series=1, point=3, value="84.6")])):
            with self.subTest(changes=changes):
                self.plan["sequence"][0] = dict(self.change, **changes)
                self.invoke("edit", False)
        self.assertFalse(self.final.exists())

    def test_one_value_updates_three_locations(self):
        del self.change["cells"]
        self.change["points"][0]["mirror"] = [1, 2, 2]
        self.invoke("edit")
        saved = Presentation(self.final).slides[0]
        self.assertEqual(next(s.table for s in saved.shapes if s.has_table).cell(1, 1).text, "84.6")
        self.assertEqual(next(s.chart for s in saved.shapes if s.has_chart).series[0].values[0], 84.6)
        self.invoke("verify")
        self.change["cells"] = [dict(table=1, row=2, column=2, write="87.2")]
        self.invoke("edit", False)

    def test_unexplained_deletions_are_rejected(self):
        for dropped in ({}, {"3": None}, {"3": "  "}, {"2": "not retained"}):
            self.plan["drop"] = dropped
            self.invoke("edit", False)

    def test_cache_and_workbook_must_match(self):
        self.invoke("edit")
        with ZipFile(self.final) as z:
            parts = {name: z.read(name) for name in z.namelist()}
        name, = [k for k in parts if k.endswith(".xlsx")]
        bio = io.BytesIO()
        with ZipFile(io.BytesIO(parts[name])) as book, ZipFile(bio, "w") as changed:
            for member in book.namelist():
                data = book.read(member)
                if member.endswith("/sheet1.xml"):
                    self.assertIn(b">84.6<", data)
                    data = data.replace(b">84.6<", b">87.2<")
                changed.writestr(member, data)
        parts[name] = bio.getvalue()
        with ZipFile(self.final, "w") as deck:
            for member, data in parts.items():
                deck.writestr(member, data)
        result = self.invoke("verify", False)
        self.assertIn("workbook", result["uncertainty"][0])

    def test_archived_plan_and_baseline_are_locked(self):
        self.invoke("edit")
        for name in ("plan1.json", "v0_start.pptx", "v1.pptx"):
            file = self.out / "versions" / name
            good = file.read_bytes()
            file.write_bytes(good + b"\n")
            self.invoke("verify", False)
            file.write_bytes(good)
        self.invoke("verify")

    def test_two_updates_one_chart_and_final_workbook(self):
        self.change.pop("cells")
        self.change["points"] = [dict(chart=1, series=1, point=1, value=84.6, mirror=[1,2,2]),
                                 dict(chart=1, series=1, point=2, value=86.9, mirror=[1,3,2])]
        (self.src/"paper.md").write_bytes(b"Revised FE values are 84.6 % and 86.9 %.")
        result = self.invoke("edit")
        self.assertEqual(result["uncertainty"], [])
        self.assertTrue(result["warnings"])
        self.invoke("verify")
        shapes = Presentation(self.final).slides[0].shapes
        self.assertEqual(next(s.chart for s in shapes if s.has_chart).series[0].values, (84.6, 86.9))
        table = next(s.table for s in shapes if s.has_table)
        self.assertEqual([table.cell(i, 1).text for i in (1,2)], ["84.6","86.9"])
        with ZipFile(self.final) as saved:
            book = next(name for name in saved.namelist() if name.endswith(".xlsx"))
            workbook = load_workbook(io.BytesIO(saved.read(book)), data_only=True)
            self.assertEqual(list(workbook.active.values)[1:], [("Ni",84.6), ("Cu",86.9)])
            workbook.close()

    def test_numeric_replacement_and_modified_only_autofit(self):
        self.plan["sequence"][1]["revise"] = [{"find":"298","new":310}]
        (self.src/"paper.md").write_bytes(b"Revised FE 84.6 % at 310 K.")
        self.invoke("edit")
        self.assertEqual(Presentation(self.final).slides[1].shapes[0].text, "Electrolyte at 310 K")
        self.plan["sequence"][1].pop("revise")
        self.change.pop("cells")
        self.change.pop("revise")
        self.invoke("edit")
        with ZipFile(self.start) as original, ZipFile(self.final) as saved:
            self.assertEqual(saved.read("ppt/slides/slide1.xml"), original.read("ppt/slides/slide1.xml"))
            second = saved.read("ppt/slides/slide2.xml")
            self.assertNotIn(b"spAutoFit", second)
            self.assertNotIn(b"normAutofit", second)

    def test_encoded_relationship_escape_and_unicode(self):
        sys.path.insert(0, str(TOOL.parent))
        try:
            import slides
        finally:
            sys.path.pop(0)
        self.assertEqual(slides.part_name("ppt/slides","../media/Ni%20oxide-%CE%94.png"),
                         "ppt/media/Ni oxide-Δ.png")
        for path in ("../../../outside", "/%2e%2e/unknown", "bad%2", "C:/outside", "%5cother"):
            with self.assertRaises(ValueError):
                slides.part_name("ppt/slides",path)

    def test_evidence_coordinates_contrast_and_replay_are_verified(self):
        self.change.pop("cells")
        self.change["points"][0]["mirror"] = [1,2,2]
        self.bind["audit_file"] = "evidence_map.json"
        self.invoke("edit")
        path = self.out/"evidence_map.json"
        report = json.loads(path.read_bytes())
        self.assertEqual(report["deck_sha256"], hashlib.sha256(self.final.read_bytes()).hexdigest())
        self.assertEqual(report["contrast"]["threshold"], 4.5)
        self.assertGreater(report["contrast"]["checked"], 0)
        first, second = report["slides"]
        self.assertEqual((first["position"],first["source_slide"]), (1,2))
        self.assertTrue(second["preserved"])
        update, = first["chart_updates"]
        self.assertEqual(update["address"], "B2")
        self.assertEqual(update["mirror"], [1,2,2])
        claim = next(row for row in first["claims"] if row["token"]=="84.6")
        self.assertEqual(claim["source"], "paper.md")
        self.assertEqual(claim["source_sha256"], hashlib.sha256((self.src/"paper.md").read_bytes()).hexdigest())
        self.assertEqual(second["claims"][0]["source_slide"], 1)
        for name in ("evidence_map.json","reproduce.py"):
            target = self.out/name
            original = target.read_bytes()
            target.write_bytes(original+b" ")
            result = self.invoke("verify", False)
            self.assertIn(name, str(result["uncertainty"]))
            target.write_bytes(original)
        self.invoke("verify")

    def test_two_archived_edits_replay_in_order(self):
        self.invoke("edit")
        self.change["revise"][0]["write"] = "Nickel oxide catalyst"
        self.invoke("edit")
        target = self.out.parent/"replay"
        cmd = [sys.executable, "-B", self.out/"reproduce.py", "--input", self.src, "--output", target]
        replayed = subprocess.run(cmd, capture_output=True, env=dict(os.environ,PATH=""))
        self.assertEqual(replayed.returncode, 0, replayed.stderr)
        for name in ("presentation.pptx", "versions/v1.pptx", "versions/v2.pptx", "evidence_map.json"):
            self.assertEqual((target/name).read_bytes(), (self.out/name).read_bytes())
        (self.src/"paper.md").write_bytes(b"New catalyst measurements")
        result = subprocess.run(cmd, capture_output=True, env=dict(os.environ,PATH=""))
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"Source changed",result.stderr)
