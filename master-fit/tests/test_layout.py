import sys; sys.dont_write_bytecode = True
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

try:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_TICK_LABEL_POSITION
    from pptx.enum.text import MSO_ANCHOR
    from pptx.util import Inches, Pt
    from lxml import etree as ET
except ImportError as exc:
    raise RuntimeError("Install lxml and python-pptx") from exc
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import test_transfer as fixture
finally:
    sys.path.pop(0)


class Layout(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        tmp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [tmp/name for name in ("in", "workspace", "published")]
        self.src.mkdir()
        self.work.mkdir()
        self.file = self.src/"starting.pptx"
        self.final = self.out/"adapted.pptx"
        self.target = self.src/"target_template.pptx"
        fixture.template(self.target)
        (self.src/"case.json").write_bytes(b'{"case_id":"membrane-N4","output_contract":{}}')
        (self.src/"task.md").write_bytes(b"Retain flux and feed pressure.")
        self.plan = {"layouts": [1, 6], "floor": 12}
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[0])
        page.shapes.title.text = "Membrane selectivity"
        page.placeholders[1].text = "NaCl rejection at 8 bar"
        page = deck.slides.add_slide(deck.slide_layouts[5])
        page.shapes.title.text = "Flux retention at 8 bar"
        data = CategoryChartData()
        data.categories = ["PES", "PVDF"]
        data.add_series("Flux (LMH)", [21.1, 17.8])
        page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(7), Inches(4), data)
        page.notes_slide.notes_text_frame.text = "Keep the 8 bar pressure condition."
        deck.save(self.file)

    def run_tool(self, name="migrate", ok=True):
        (self.work/"fit.json").write_bytes(json.dumps(self.plan, allow_nan=False).encode())
        # Mock office discovery in this CLI child only. Keep the OOXML checks active.
        p = subprocess.run([sys.executable, "-B", fixture.BIN/(name+".py"), "-i", self.src, "-w", self.work,
                            "-o", self.out], capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        result = json.loads((self.out/"result.json").read_bytes())
        self.assertEqual(result["status"], "completed" if ok else "partial")
        if ok:
            self.assertEqual(json.loads((self.work / "slide_review.json").read_bytes())["mode"], "OOXML")
        return result["uncertainty"]

    def test_native_chart_notes_and_generated_number(self):
        self.run_tool()
        self.run_tool("preflight")
        deck = Presentation(self.final)
        self.assertEqual([s.slide_layout.name for s in deck.slides], ["Title Slide", "Title Only"])
        for s in deck.slides:
            self.assertTrue(any(f.get("type") == "slidenum" for f in s._element.iter(fixture.A+"fld")))
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text, "Keep the 8 bar pressure condition.")
        self.assertEqual(next(s.chart for s in deck.slides[1].shapes if s.has_chart).series[0].values, (21.1, 17.8))
        parts = fixture.snapshot(self.final)
        key = next(k for k in parts if k.endswith(".xlsx"))
        parts[key] += b"modified"
        fixture.bundle(self.final, parts)
        self.assertIn("workbook", self.run_tool("preflight", False)[0])

    def test_fit_is_bounded(self):
        deck = Presentation()
        s = deck.slides.add_slide(deck.slide_layouts[6])
        label = s.shapes.add_textbox(Inches(.4), Inches(2), Inches(5), Inches(.38))
        label.text = "XPS binding energy"
        label.text_frame.paragraphs[0].runs[0].font.size = Pt(22)
        self.plan = {"layout": 7, "floor": 17}
        deck.save(self.file)
        self.run_tool()
        final = Presentation(self.final)
        shape = next(s for s in final.slides[0].shapes if s.has_text_frame and "XPS" in s.text)
        size = shape.text_frame.paragraphs[0].runs[0].font.size.pt
        self.assertGreaterEqual(size, 18)
        self.assertLess(size, 22)
        label.text = "XPS binding energy at 285.0 eV " * 20
        deck.save(self.file)
        self.assertIn("frame", self.run_tool(ok=False)[0])

    def test_reject_bad_layout_selection(self):
        for selection in ([1], [1, 200], [0, 1], [True, 2]):
            self.plan["layouts"] = selection
            self.run_tool(ok=False)

    def test_chart_label_contrast_and_cache_readback(self):
        self.run_tool()
        original = fixture.snapshot(self.final)
        key = next(k for k in original if k.startswith("ppt/charts/chart") and k.endswith(".xml"))
        for contrast in (True, False):
            chart = ET.fromstring(original[key])
            if contrast:
                ink = next(chart.iter(fixture.A+"defRPr")).find(".//"+fixture.A+"srgbClr")
                ink.set("val", "FFFFFF")
            else:
                next(e for e in chart.iter() if e.text == "21.1").text = "21.7"
            fixture.bundle(self.final, {**original, key: ET.tostring(chart)})
            message = self.run_tool("preflight", False)[0]
            self.assertIn("contrast" if contrast else "data", message)

    def test_detect_collision_and_missing_number(self):
        self.run_tool()
        clean = fixture.snapshot(self.final)
        key = "ppt/slides/slide1.xml"
        for defect in ("collision", "missing-field"):
            page = ET.fromstring(clean[key])
            if defect == "collision":
                start = next(page.iter(fixture.A+"off"))
                start.set("x", str(Inches(8)))
                start.set("y", "0")
            else:
                field = next(page.iter(fixture.A+"fld"))
                field.getparent().remove(field)
            fixture.bundle(self.final, {**clean, key: ET.tostring(page)})
            self.run_tool("preflight", False)

    def test_long_rate_title_and_all_populated_frames(self):
        text = ("Nickel catalysis under wet feed conditions at 320 K retains initial selectivity "
                "through repeated carbon dioxide reduction cycles over a supported oxide film")
        deck = Presentation(self.file)
        deck.slides[1].shapes.title.text = text
        deck.slides[1].shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(44)
        deck.save(self.file)
        self.run_tool()
        self.run_tool("preflight")
        saved = Presentation(self.final)
        title = saved.slides[1].shapes.title
        self.assertEqual(title.text, text)
        self.assertIs(title.text_frame.word_wrap, True)
        self.assertEqual(title.text_frame.vertical_anchor, MSO_ANCHOR.MIDDLE)
        size = title.text_frame.paragraphs[0].runs[0].font.size.pt
        self.assertGreaterEqual(size, 14)
        self.assertLess(size, 28)
        for slide in saved.slides:
            for frame in slide.placeholders:
                if frame.has_text_frame and frame.text.strip():
                    self.assertIsNotNone(frame._element.find(fixture.P+"spPr/"+fixture.A+"xfrm"))
        parts = fixture.snapshot(self.final)
        changed = ET.fromstring(parts["ppt/slides/slide2.xml"])
        body = next(s for s in changed.iter(fixture.P+"sp") if text in "".join(s.itertext()))
        body.find(".//"+fixture.A+"bodyPr").set("wrap", "none")
        parts["ppt/slides/slide2.xml"] = ET.tostring(changed)
        fixture.bundle(self.final, parts)
        self.assertIn("wrapping", self.run_tool("preflight", False)[0])

    def test_empty_title_and_ghost_are_removed(self):
        deck = Presentation(self.file)
        deck.slides[1].shapes.title.text = ""
        extra = deck.slides[1].shapes.add_textbox(0, 0, Inches(1), Inches(.5))
        extra.name = "Title 1"
        deck.save(self.file)
        self.run_tool()
        for shape in Presentation(self.final).slides[1].shapes:
            self.assertFalse(shape.name == "Title 1" and not shape.text.strip())

    def test_preflight_rejects_changed_report(self):
        self.run_tool()
        (self.out/"report.md").write_bytes(b"Different catalyst")
        self.assertIn("report.md", self.run_tool("preflight", False)[0])

    def test_negative_chart_low_labels_and_source_workbook(self):
        deck = Presentation(self.file)
        shape = next(s for s in deck.slides[1].shapes if s.has_chart)
        data = CategoryChartData()
        data.categories = ["NiO", "Ni foam"]
        data.add_series("ΔE (mV)", [2.5, -13.7])
        data.add_series("Wet feed (mV)", [0.0, -2.1])
        shape.chart.replace_data(data)
        deck.save(self.file)
        self.run_tool()
        self.run_tool("preflight")
        chart = next(s.chart for s in Presentation(self.final).slides[1].shapes if s.has_chart)
        self.assertEqual(chart.category_axis.tick_label_position, XL_TICK_LABEL_POSITION.LOW)
        self.assertEqual([s.values for s in chart.series], [(2.5,-13.7), (0.0,-2.1)])
        self.assertEqual(shape.chart.part.chart_workbook.xlsx_part.blob, chart.part.chart_workbook.xlsx_part.blob)
        mapping = json.loads((self.out/"evidence_map.json").read_bytes())
        item = mapping["slides"][1]["charts"][0]
        self.assertEqual(item["low_axes"], 1)
        self.assertEqual(item["series"][0]["val"]["values"], ["2.5", "-13.7"])
        self.assertEqual(len(item["workbooks"]), 1)
        parts = fixture.snapshot(self.final)
        key = item["part"]
        doc = ET.fromstring(parts[key])
        doc.find(".//{*}catAx/{*}tickLblPos").set("val", "nextTo")
        fixture.bundle(self.final, {**parts, key: ET.tostring(doc)})
        self.assertIn("low axis labels", self.run_tool("preflight", False)[0])

    def test_speaker_notes_and_slide_evidence_are_verified(self):
        self.plan["bind"] = {"notes":"speaker_notes.md", "evidence":"evidence_map.json", "run":"reproduce.py"}
        case = {"case_id":"nickel-02", "output_contract":dict.fromkeys(self.plan["bind"], "file")}
        (self.src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        self.run_tool()
        self.run_tool("preflight")
        notes = (self.out/"speaker_notes.md").read_text(encoding="utf-8")
        self.assertIn("## Slide 1", notes)
        self.assertIn("Keep the 8 bar pressure condition.", notes)
        report = json.loads((self.out/"evidence_map.json").read_bytes())
        self.assertEqual(report["slides"][1]["source_part"], "ppt/slides/slide2.xml")
        self.assertEqual(report["slides"][1]["notes"], ["Keep the 8 bar pressure condition."])
        for name, forged in [("speaker_notes.md", b"Discard 8 bar."), ("evidence_map.json", b"{}"),
                             ("reproduce.py", b"print(42)")]:
            with self.subTest(artifact=name):
                path = self.out/name
                data = path.read_bytes()
                path.write_bytes(forged)
                self.assertIn(name, self.run_tool("preflight", False)[0])
                path.write_bytes(data)
