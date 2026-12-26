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


class LayoutReadback(unittest.TestCase):
    def test_ghost_and_autofit_are_visible_in_review(self):
        with case_scratch() as folder:
            deck = Path(folder)/"migrated.pptx"
            specimen(deck, content="Flux (LMH)</t></sp><sp><ph/><spAutoFit/><t>")
            result = audit.inspect_deck(deck, Path(folder)/"scratch", render=False)
            self.assertIn("empty placeholder", str(result["findings"]))
            self.assertIn("automatic text sizing", str(result["findings"]))
            self.assertEqual(json.loads((Path(folder)/"scratch"/"slide_review.json").read_bytes()), result)

    def test_pdf_words_are_compared_by_line_and_geometry(self):
        clean = [(4, 15, 49, 26, "Electrode", 0, 0, 0), (55, 15, 94, 26, "Ag-Ni", 1, 0, 0)]
        self.assertEqual(audit.text_checks(clean, 100, 80), [])
        damaged = clean+[(50, 15, 105, 26, "XRD", 2, 0, 0)]
        issues = audit.text_checks(damaged, 100, 80)
        self.assertTrue(any("overlapping" in s for s in issues))
        self.assertTrue(any("boundary" in s for s in issues))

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
                self.assertEqual(kwargs["timeout"], expected_timeout)
                self.assertTrue({"--headless","--norestore","--nolockcheck"} <= set(command))
                folder = Path(command[command.index("--outdir")+1])
                profile = "-env:UserInstallation="+(folder/"profile").as_uri()
                self.assertIn(profile, command)
                self.assertNotIn(profile, profiles)
                profiles.add(profile)
                with pdf.open() as document:
                    page = document.new_page(width=480, height=270)
                    page.insert_text((38,45), "Ni selectivity at 300 K", fontsize=18)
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
