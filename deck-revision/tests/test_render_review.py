import sys; sys.dont_write_bytecode = True
import json
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    import render_check as audit
except ImportError as exc:
    raise RuntimeError("The slide audit module is required") from exc
finally:
    sys.path.pop(0)


def specimen(path, master=b"<design/>", content="Ni selectivity at 300 K"):
    with ZipFile(path, "w") as deck:
        deck.writestr("ppt/slideMasters/slideMaster1.xml", master)
        deck.writestr("ppt/slideLayouts/slideLayout1.xml", b"<layout/>")
        deck.writestr("ppt/theme/theme1.xml", b"<palette/>")
        deck.writestr("ppt/slides/slide1.xml", "<sld><sp><t>"+content+"</t></sp></sld>")


class SavedDesign(unittest.TestCase):
    def test_editable_slide_disables_autofit_without_flattening_runs(self):
        import xml.etree.ElementTree as ET
        slide = (b'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                 b'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                 b'<p:sp><p:ph/><a:bodyPr><a:spAutoFit/></a:bodyPr><a:r><a:rPr b="1"/>'
                 b'<a:t>Cu foil</a:t></a:r></p:sp><p:sp><p:ph type="body"/></p:sp>'
                 b'<p:sp><p:ph type="sldNum"/><a:fld id="slide-number"/></p:sp></p:sld>')
        output = audit.fixed_slide(slide, tidy=True)
        root = ET.fromstring(output)
        self.assertEqual(len(root.findall(".//{*}sp")), 2)
        self.assertIsNotNone(root.find(".//{*}noAutofit"))
        self.assertIsNone(root.find(".//{*}spAutoFit"))
        self.assertEqual(root.find(".//{*}rPr").get("b"), "1")
        self.assertEqual(root.find(".//{*}fld").get("id"), "slide-number")
        self.assertEqual(audit.fixed_slide(output, tidy=True), output)
        for spelling in (b"normAutofit", b"normAutoFit"):
            fixed = audit.fixed_slide(slide.replace(b"spAutoFit", spelling), tidy=True)
            self.assertNotIn(spelling, fixed)
            self.assertIn(b"noAutofit", fixed)

    def test_text_only_edit_preserves_template_bytes(self):
        with case_scratch() as folder:
            base, edited = (Path(folder)/n for n in ("starting.pptx", "revised.pptx"))
            specimen(base)
            specimen(edited, content="Ag selectivity at 300 K")
            with patch.object(audit.shutil, "which", return_value=None):
                result = audit.inspect_deck(edited, Path(folder)/"scratch", template=base)
            self.assertEqual(result["mode"], "OOXML")
            self.assertEqual(len(result["protected"]), 3)
            self.assertEqual(result["slide_parts"], 1)
            self.assertEqual(json.loads((Path(folder)/"scratch"/"slide_review.json").read_bytes()), result)
            specimen(edited, master=b"<design />")
            with self.assertRaisesRegex(ValueError, "Protected"):
                audit.structural(edited, base)

    def test_renderer_launch_error_retains_deck(self):
        with case_scratch() as folder:
            deck = Path(folder)/"capacity.pptx"
            specimen(deck, content="Capacity retention at 100 cycles")
            before = deck.read_bytes()
            with patch.object(audit.shutil, "which", return_value="soffice"), \
                    patch.object(audit.subprocess, "run", side_effect=OSError("renderer unavailable")):
                result = audit.inspect_deck(deck, Path(folder)/"scratch")
            self.assertEqual(deck.read_bytes(), before)
            self.assertIn("Renderer unavailable", str(result["findings"]))
            self.assertEqual(result["pages"], [])

    def test_isolated_render_export_and_preview_integrity(self):
        import contextlib
        from types import SimpleNamespace
        try:
            with contextlib.redirect_stdout(sys.stderr):
                import pymupdf as pdf
        except ImportError as exc:
            raise RuntimeError("Install PyMuPDF for the PDF fixtures") from exc
        with case_scratch() as root:
            work, deck = root/"work", root/"out"/"nickel.pptx"
            deck.parent.mkdir()
            specimen(deck)
            profiles = set()
            def generate(command, **kwargs):
                self.assertTrue({"--headless","--norestore","--nolockcheck"} <= set(command))
                self.assertEqual(kwargs["timeout"], expected_timeout)
                folder = Path(command[command.index("--outdir")+1])
                profile = "-env:UserInstallation="+(folder/"profile").as_uri()
                self.assertIn(profile, command)
                self.assertNotIn(profile, profiles)
                profiles.add(profile)
                with pdf.open() as document:
                    page = document.new_page(width=480, height=270)
                    page.insert_text((38,45), "Ni selectivity at 300 K", fontsize=18)
                    page.draw_rect((20,80,440,120), color=None, fill=(0,0,0))
                    page.insert_text((38,105), "Cu reference", fontsize=18, color=(1,1,1))
                    page.insert_text((38,155), "Weak label", fontsize=18, color=(.75,.75,.75))
                    (folder/"nickel.pdf").write_bytes(document.tobytes())
                return SimpleNamespace(returncode=0)
            with patch.object(audit.shutil, "which", return_value="soffice"), \
                    patch.object(audit.subprocess, "run", side_effect=generate):
                with patch.dict(audit.os.environ):
                    audit.os.environ.pop("SOFFICE_TIMEOUT", None)
                    expected_timeout = 90
                    saved = audit.review_delivery(deck, work, {}, None, True)
                    audit.os.environ["SOFFICE_TIMEOUT"] = "47"
                    expected_timeout = 47
                    saved = audit.review_delivery(deck, work, {}, None, True)
                expected_timeout = int(audit.os.environ.get("SOFFICE_TIMEOUT", "90"))
                self.assertEqual(len(profiles), 2)
                scan = saved["pages"][0]["contrast"]
                self.assertEqual((scan["checked"], scan["failed"]), (3,1))
                self.assertEqual(scan["runs"][1]["ratio"], 21)
                self.assertIn("WCAG contrast", str(saved["findings"]))
                self.assertEqual(saved["mode"], "LibreOffice/PyMuPDF")
                self.assertTrue((deck.parent/"nickel.pdf").read_bytes().startswith(b"%PDF"))
                image = deck.parent/"previews/slide-001.png"
                self.assertTrue(image.read_bytes().startswith(b"\x89PNG"))
                self.assertEqual(audit.review_delivery(deck, work, {}, None, False), saved)
                image.write_bytes(b"substituted image")
                with self.assertRaisesRegex(ValueError, "artifact changed"):
                    audit.review_delivery(deck, work, {}, None, False)
                required = {"output_contract":{"required_files":["/app/output/print.pdf"]}}
                saved = audit.review_delivery(deck, work, required, None, True)
                self.assertEqual(saved["pdf_file"],"print.pdf")
                self.assertFalse((deck.parent/"nickel.pdf").exists())
                with patch.dict(sys.modules, {"pymupdf":None,"fitz":None}):
                    with self.assertRaisesRegex(ValueError,"Required PDF"):
                        audit.review_delivery(deck, work, required, None, False)
                    result = audit.review_delivery(deck, work, {}, None, True)
                    self.assertIn("PyMuPDF unavailable", str(result["findings"]))
                    self.assertEqual(result["mode"], "OOXML")
                    self.assertFalse(image.exists())
                    self.assertFalse((deck.parent/"print.pdf").exists())
            with patch.object(audit.shutil,"which",return_value=None):
                self.assertTrue(audit.review_delivery(deck, work, {}, None, True)["findings"])
                with self.assertRaisesRegex(ValueError, "Required PDF"):
                    audit.review_delivery(deck, work, required, None, True)


    def test_wcag_srgb_threshold_inheritance_and_advisory(self):
        try:
            from pptx import Presentation
            from pptx.dml.color import RGBColor
            from pptx.util import Inches
        except ImportError as exc:
            raise RuntimeError("Install python-pptx to create the contrast fixture") from exc
        self.assertAlmostEqual(audit.contrast_ratio("#000000", "#ffffff"), 21)
        self.assertAlmostEqual(audit.contrast_ratio("777777", "FFFFFF"), 4.478089, places=5)
        self.assertGreater(audit.contrast_ratio("767676","FFFFFF"), 4.5)
        with case_scratch() as folder:
            deck = Presentation()
            slide = deck.slides.add_slide(deck.slide_layouts[5])
            slide.shapes.title.text = "Nickel control"
            shape = slide.shapes.add_textbox(0, Inches(2), Inches(8), Inches(1))
            for label, value in (("Cu",119), ("Ni",118)):
                run = shape.text_frame.paragraphs[0].add_run()
                run.text = label
                run.font.color.rgb = RGBColor(value,value,value)
            dark = slide.shapes.add_textbox(0, Inches(3), Inches(8), Inches(1))
            dark.fill.solid()
            dark.fill.fore_color.rgb = RGBColor(0,0,0)
            dark.text = "Platinum"
            dark.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(255,255,255)
            gradient = slide.shapes.add_textbox(0, Inches(4), Inches(8), Inches(1))
            gradient.fill.gradient()
            gradient.text = "Mixed background"
            path = folder/"sample.pptx"
            deck.save(path)
            before = path.read_bytes()
            result = audit.inspect_deck(path, folder/"work", render=False)
            counts = result["contrast"]
            self.assertEqual((counts["checked"],counts["failed"],counts["unresolved"]), (4,1,1))
            runs = {r["text"]:r for r in counts["runs"]}
            self.assertEqual(runs["Nickel control"]["background"],"ffffff")
            self.assertEqual(runs["Platinum"]["ratio"], 21)
            self.assertFalse(runs["Cu"]["passed"])
            self.assertTrue(runs["Ni"]["passed"])
            self.assertIsNone(runs["Mixed background"]["passed"])
            self.assertIn("below 4.5:1",str(result["findings"]))
            self.assertEqual(path.read_bytes(), before)

    def test_renderer_timeout_is_advisory_for_optional_preview(self):
        with case_scratch() as folder:
            deck = folder/"controls.pptx"
            specimen(deck)
            with patch.dict(audit.os.environ, SOFFICE_TIMEOUT="23"), \
                    patch.object(audit.shutil, "which", return_value="soffice"), \
                    patch.object(audit.subprocess, "run", side_effect=audit.subprocess.TimeoutExpired("soffice",23)) as task:
                record = audit.review_delivery(deck, folder/"work", {}, None, True)
            self.assertEqual(task.call_args.kwargs["timeout"],23)
            self.assertEqual(record["mode"], "OOXML")
            self.assertIn("TimeoutExpired", str(record["findings"]))
            self.assertEqual([p.name for p in (folder/"work").iterdir()], ["slide_review.json"])
