import sys; sys.dont_write_bytecode = True
import hashlib
import io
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
    from lxml import etree as ET
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt
except ImportError as exc:
    raise RuntimeError("Install python-pptx, lxml and Pillow for the transfer fixtures") from exc

BIN = Path(__file__).resolve().parents[1] / "scripts"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
FORBIDDEN = ("normAutofit", "normAutoFit", "spAutoFit")
SERIAL = "{D965E6D4-F42B-4FBC-A694-08A733F3A42A}"


def luminance(rgb):
    levels = [v / 3294.6 if v <= 10 else ((v/255 + .055)/1.055)**2.4 for v in rgb]
    return sum(v * w for v, w in zip(levels, (.2126, .7152, .0722)))


def snapshot(path):
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def bundle(path, parts):
    with ZipFile(path, "w") as archive:
        for name, body in parts.items():
            archive.writestr(name, body)


def template(path):
    target = Presentation()
    master = target.slide_master._element
    bg = master.find(P + "cSld/" + P + "bg")
    bg.clear()
    paint = ET.SubElement(ET.SubElement(bg, P + "bgPr"), A + "solidFill")
    ET.SubElement(paint, A + "srgbClr", val="0B1C28")
    donor = Presentation()
    canvas = donor.slides.add_slide(donor.slide_layouts[6])
    badge = canvas.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(8), 0, Inches(2), Inches(1))
    badge.name = "Materials laboratory mark"
    badge._element.find(".//" + P + "cNvPr").set("id", "301")
    master.find(P + "cSld/" + P + "spTree").append(badge._element)
    target.save(path)
    parts = snapshot(path)
    for name, raw in parts.items():
        if name.endswith(".xml"):
            node = ET.fromstring(raw)
            for tag in FORBIDDEN:
                for found in list(node.iter(A + tag)):
                    found.getparent().remove(found)
            parts[name] = ET.tostring(node, encoding="UTF-8")
    bundle(path, parts)


def specimen(path):
    deck = Presentation()
    page = deck.slides.add_slide(deck.slide_layouts[6])
    text = page.shapes.add_textbox(Inches(.4), Inches(.2), Inches(9), Inches(.7))
    text.text = "Ni foam at 320 K"
    table = page.shapes.add_table(2, 2, Inches(.5), Inches(2), Inches(4), Inches(1.6)).table
    for r, row in enumerate((("Film", "ΔV (mV)"), ("NiO", "−27.8"))):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.text = value
            cell.fill.background()
    for box in [text, *table.iter_cells()]:
        run = box.text_frame.paragraphs[0].runs[0]
        run.font.color.rgb = RGBColor(0, 0, 0)
        run.font.size = Pt(18)
    raw = io.BytesIO()
    frame = Image.new("RGB", (150, 75), "white")
    ImageDraw.Draw(frame).line([(5, 69), (50, 33), (92, 22), (148, 14)], fill="navy", width=3)
    frame.save(raw, format="PNG")
    raw.seek(0)
    page.shapes.add_picture(raw, Inches(5), Inches(2), Inches(3), Inches(2))
    num = page.shapes.add_textbox(Inches(8.5), Inches(6.4), Inches(.8), Inches(.6))
    field = OxmlElement("a:fld")
    field.set("type", "slidenum")
    field.set("id", SERIAL)
    ET.SubElement(field, A + "t").text = "1"
    num.text_frame.paragraphs[0]._p.append(field)
    deck.save(path)


class Transfer(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        scratch = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [scratch / s for s in ("src", "work", "out")]
        self.src.mkdir()
        self.work.mkdir()
        self.source = self.src / "starting.pptx"
        self.target = self.src / "target_template.pptx"
        self.final = self.out / "adapted.pptx"
        specimen(self.source)
        template(self.target)
        self.case = {"case_id": "FOAM-B", "output_contract": {"slides_file": "string", "audit_file": "string"}}
        self.bind = {"slides_file": "adapted.pptx", "audit_file": "preflight.json"}
        (self.src / "task.md").write_bytes(b"Retain the measured potential difference and temperature.")
        (self.work / "fit.json").write_bytes(json.dumps(dict(layout=7, floor=12, bind=self.bind), allow_nan=False).encode())

    def command(self, script="migrate", valid=True):
        (self.src / "case.json").write_bytes(json.dumps(self.case, allow_nan=False).encode())
        # Mock office discovery in this CLI child only. Keep the OOXML checks active.
        run = subprocess.run([sys.executable, "-B", BIN / (script + ".py"), "-i", self.src,
                              "-w", self.work, "-o", self.out], capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(run.returncode == 0, valid, run.stdout + run.stderr)
        status = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(status["case_id"], self.case["case_id"])
        self.assertTrue(self.bind.keys() <= status.keys())
        self.assertEqual(status["status"], "completed" if valid else "partial")
        if valid:
            self.assertEqual(json.loads((self.work / "slide_review.json").read_bytes())["mode"], "OOXML")
            self.assertEqual({k: status[k] for k in self.bind}, self.bind)
            self.assertTrue((self.out / "preflight.json").is_file())

    def test_native_shapes_and_template_bytes(self):
        before = [p.read_bytes() for p in (self.source, self.target)]
        self.command()
        self.command("preflight")
        self.assertEqual(before, [p.read_bytes() for p in (self.source, self.target)])
        output = snapshot(self.final)
        for name, payload in snapshot(self.target).items():
            if name.startswith(("ppt/slideLayouts/", "ppt/slideMasters/", "ppt/theme/")) and name.endswith(".xml"):
                self.assertEqual(hashlib.sha256(output[name]).digest(), hashlib.sha256(payload).digest())
        for name, raw in output.items():
            if name.endswith(".xml"):
                self.assertFalse(any(el.tag in {A+t for t in FORBIDDEN} for el in ET.fromstring(raw).iter()), name)
        page = Presentation(self.final).slides[0]
        self.assertEqual(page.slide_layout.name, "Blank")
        title = next(s for s in page.shapes if s.has_text_frame and "320 K" in s.text)
        self.assertTrue(title.left + title.width <= Inches(8) or title.top >= Inches(1))
        table = next(s.table for s in page.shapes if s.has_table)
        self.assertEqual(table.cell(1, 1).text, "−27.8")
        for obj in [title, *table.iter_cells()]:
            run = obj.text_frame.paragraphs[0].runs[0]
            light = luminance(run.font.color.rgb)
            self.assertGreaterEqual((light + .05) / (.05 + luminance((11, 28, 40))), 4.5)
            self.assertGreaterEqual(run.font.size.pt, 12)
        image = next(s for s in page.shapes if s._element.tag == P + "pic")
        self.assertLessEqual(abs(image.width / image.height / 2 - 1), .02)
        self.assertIn(SERIAL, [f.get("id") for f in page._element.iter(A + "fld") if f.get("type") == "slidenum"])

    def test_postsave_damage_is_detected(self):
        self.command()
        parts = snapshot(self.final)
        slide = "ppt/slides/slide1.xml"
        for defect in ("master", "lost-number", "low-contrast", "autofit", "stretched"):
            with self.subTest(defect=defect):
                root = ET.fromstring(parts[slide])
                changed = parts.copy()
                if defect == "master":
                    changed["ppt/slideMasters/slideMaster1.xml"] += b"\n"
                elif defect == "lost-number":
                    next(n for n in root.iter(A + "t") if n.text == "−27.8").text = "27.8"
                elif defect == "low-contrast":
                    cell = next(root.iter(A + "tc"))
                    next(cell.iter(A + "srgbClr")).set("val", "0B1C28")
                elif defect == "autofit":
                    ET.SubElement(next(root.iter(A + "bodyPr")), A + "spAutoFit")
                else:
                    next(root.iter(P + "pic")).find(".//" + A + "ext").set("cx", str(Inches(1)))
                if defect != "master":
                    changed[slide] = ET.tostring(root, encoding="UTF-8")
                bundle(self.final, changed)
                self.command("preflight", valid=False)

    def test_light_master_corrects_white_ink(self):
        for path, member, old, new in (
            (self.target, "ppt/slideMasters/slideMaster1.xml", b"0B1C28", b"FFFFFF"),
            (self.source, "ppt/slides/slide1.xml", b'val="000000"', b'val="FFFFFF"'),
        ):
            values = snapshot(path)
            self.assertIn(old, values[member])
            values[member] = values[member].replace(old, new)
            bundle(path, values)
        self.command()
        table = next(s.table for s in Presentation(self.final).slides[0].shapes if s.has_table)
        for cell in table.iter_cells():
            ink = cell.text_frame.paragraphs[0].runs[0].font.color.rgb
            self.assertGreaterEqual(1.05 / (luminance(ink) + .05), 4.5)

    def test_unavailable_input_and_identifier_on_cover(self):
        self.case["case_id"] = "Ni foam"
        self.command(valid=False)
        self.source.unlink()
        self.command(valid=False)

    def test_incompatible_protected_autofit(self):
        Presentation().save(self.target)
        # Default mode preserves immutable template parts and warns rather than blocking real PowerPoint templates.
        self.command(valid=True)
        receipt = json.loads((self.out / "result.json").read_bytes())
        self.assertTrue(any("AutoFit" in str(w) for w in receipt.get("warnings", [])))
        # Explicit strict_autofit=True still rejects templates carrying master/layout AutoFit.
        (self.work / "fit.json").write_bytes(json.dumps(dict(layout=1, floor=12, strict_autofit=True, bind=self.bind), allow_nan=False).encode())
        self.command(valid=False)

    def test_cli_help(self):
        for tool in ("migrate.py", "preflight.py"):
            result = subprocess.run([sys.executable, "-B", BIN / tool, "--help"], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_inspect_mapping_rerun_and_restricted_readback(self):
        def call(*options, expected=0):
            raw = subprocess.run([sys.executable, "-B", *options, "-i", self.src, "-w", self.work, "-o", self.out],
                                 capture_output=True, env=dict(os.environ, PATH=""))
            self.assertEqual(raw.returncode, expected, raw.stderr)
        case = self.case
        rules = case["output_contract"]
        rules.update(allowed_files=["result.json","adapted.pptx"], rate={"type":"number"}, metals={"type":"array"},
                     condition={"type":"object"}, conclusion={"type":"string"})
        (self.src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        call(BIN/"migrate.py", "--inspect")
        self.assertFalse(self.out.exists())
        self.assertTrue((self.work/"fit_digest.md").is_file())
        self.assertTrue(json.loads((self.work/"fit.starter.json").read_bytes()))
        self.bind.pop("audit_file")
        rules.pop("audit_file")
        (self.src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        (self.work/"fit.json").write_bytes(json.dumps(dict(layout=7, floor=12, bind=self.bind), allow_nan=False).encode())
        call(BIN/"migrate.py", expected=2)
        result = self.out/"result.json"
        pending = json.loads(result.read_bytes())
        self.assertEqual(set(pending["needs_agent_mapping"]), {"rate","metals","condition","conclusion"})
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json","adapted.pptx"})
        mapping = self.work/"contract_values.json"
        mapping.write_bytes(b'{"rate":true}')
        call(BIN/"migrate.py", "--finalize-values", mapping, expected=2)
        self.assertEqual(json.loads(result.read_bytes()), pending)
        values = {"rate":84.6, "metals":["Ni","Cu"], "condition":{"K":320}, "conclusion":"Compare yields"}
        mapping.write_bytes(json.dumps(values, allow_nan=False).encode())
        call(BIN/"migrate.py", "--finalize-values", mapping)
        call(BIN/"preflight.py")
        saved = json.loads(result.read_bytes())
        self.assertEqual(saved["status"], "completed")
        self.assertEqual({k:saved[k] for k in values}, values)
        self.assertTrue(saved["all_present"])
        call(BIN/"migrate.py", expected=2)
        call(BIN/"migrate.py", "--finalize-values", mapping)
        self.assertTrue(json.loads(result.read_bytes())["all_present"])
        private = self.work/"private-evidence"
        self.assertTrue(all((private/name).is_file() for name in
                            ("speaker_notes.md", "evidence_map.json", "reproduce.py")))
        replayed = self.out.parent/"mapped-copy"
        run = subprocess.run([sys.executable, "-B", private/"reproduce.py", "--input", self.src, "--output", replayed,
                              "--finalize-values", mapping], capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual({p.name for p in replayed.iterdir()}, {"result.json", "adapted.pptx"})
        self.assertEqual(json.loads((replayed/"result.json").read_bytes())["rate"], values["rate"])

    def test_discovery_prefers_named_design_and_real_potx_over_drafts(self):
        self.source=self.source.rename(self.src/"draft_reaction.pptx")
        self.target=self.target.rename(self.src/"Ni_Theme.pptx")
        (self.src/"reference.pptx").write_bytes(self.source.read_bytes())
        self.command()
        self.command("preflight")
        self.target = self.target.rename(self.src/"catalyst.potx")
        parts = snapshot(self.target)
        old = b"presentationml.presentation.main+xml"
        self.assertIn(old, parts["[Content_Types].xml"])
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(old,b"presentationml.template.main+xml")
        bundle(self.target, parts)
        before = self.target.read_bytes()
        self.command()
        self.command("preflight")
        self.assertEqual(self.target.read_bytes(), before)
        self.assertIn(old, snapshot(self.final)["[Content_Types].xml"])
        self.assertEqual(Presentation(self.final).slides[0].slide_layout.name, "Blank")

    def test_explicit_deck_pair_overrides_discovery_and_rejects_escape(self):
        plan = json.loads((self.work/"fit.json").read_bytes())
        alternate = self.src/"named.pptx"
        alternate.write_bytes(self.target.read_bytes())
        self.target.write_bytes(b"invalid default template")
        plan.update(template="named.pptx",source="starting.pptx")
        (self.work/"fit.json").write_bytes(json.dumps(plan, allow_nan=False).encode())
        self.command()
        self.command("preflight")
        plan["template"]="../src/named.pptx"
        (self.work/"fit.json").write_bytes(json.dumps(plan, allow_nan=False).encode())
        self.command(valid=False)

    def test_three_rule_table_geometry_and_signed_cells(self):
        source = Presentation(self.source)
        table = next(s.table for s in source.slides[0].shapes if s.has_table)
        table.columns[0].width = Inches(1.5)
        table.columns[1].width = Inches(2.5)
        source.save(self.source)
        self.command()
        self.command("preflight")
        table = next(s.table for s in Presentation(self.final).slides[0].shapes if s.has_table)
        self.assertAlmostEqual(table.columns[0].width / table.columns[1].width, 0.6, places=5)
        for row in range(2):
            for col in range(2):
                cell = table.cell(row, col)._tc
                for edge in ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr"):
                    line = cell.find(A+"tcPr/"+A+edge)
                    visible = edge == "lnB" or (row == 0 and edge == "lnT")
                    self.assertEqual(line.find(A+"solidFill") is not None, visible)
                    self.assertEqual(line.find(A+"noFill") is not None, not visible)
        ledger = json.loads((self.out/"evidence_map.json").read_bytes())
        self.assertEqual(ledger["slides"][0]["tables"][0]["cells"][1][1], ["−27.8"])
        parts = snapshot(self.final)
        key = "ppt/slides/slide1.xml"
        page = ET.fromstring(parts[key])
        page.find(".//"+A+"tcPr/"+A+"lnB").set("w", "0")
        bundle(self.final, {**parts,key:ET.tostring(page)})
        self.command("preflight", valid=False)
        self.assertIn("three-line table", str(json.loads((self.out/"result.json").read_bytes())["uncertainty"]))
