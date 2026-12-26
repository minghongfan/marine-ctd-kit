import sys; sys.dont_write_bytecode = True

"""Unit tests for PDF/Markdown ingestion, rotated-page 300 DPI figures, tables, and template probing."""

import contextlib
import io
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import make_temp_dir
from core.paper_ingest import (
    auto_crop_image_bytes,
    extract_evidence_candidates,
    ingest_markdown,
    ingest_pdf,
    inspect_template_pptx,
    read_image_dimensions,
    run_inspect,
)

try:
    import pymupdf as fitz  # type: ignore
except ImportError:
    import importlib

    try:
        fitz = importlib.import_module("fitz")
    except ImportError:
        fitz = None
HAS_FITZ = fitz is not None

try:
    from PIL import Image, ImageDraw  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
    HAS_PIL = False

try:
    from pptx import Presentation  # type: ignore
    from pptx.util import Inches  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    Inches = None
    HAS_PPTX = False


def _make_figure_png(width: int = 1000, height: int = 600, pad: int = 120) -> bytes:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([pad, pad, width - pad, height - pad], fill=(19, 111, 99), outline=(11, 37, 69), width=4)
    draw.line([(pad + 20, height // 2), (width - pad - 20, height // 2)], fill=(200, 75, 49), width=8)
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300))
    return buf.getvalue()


class TestPaperIngest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_ingest_")

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def test_read_image_dimensions_png_and_jpeg_headers(self) -> None:
        img = Image.new("RGB", (320, 180), (11, 37, 69))
        png_buf, jpg_buf = io.BytesIO(), io.BytesIO()
        img.save(png_buf, format="PNG")
        img.save(jpg_buf, format="JPEG")
        self.assertEqual(read_image_dimensions(png_buf.getvalue()), (320, 180))
        self.assertEqual(read_image_dimensions(jpg_buf.getvalue()), (320, 180))

        # Verify pure-stdlib fallback parser when PIL is toggled off.
        with mock.patch("core.paper_ingest.HAS_PIL", False):
            self.assertEqual(read_image_dimensions(png_buf.getvalue()), (320, 180))
            self.assertEqual(read_image_dimensions(jpg_buf.getvalue()), (320, 180))

    def test_auto_crop_trims_wide_white_margins(self) -> None:
        raw = _make_figure_png(width=1000, height=600, pad=140)
        cropped, cw, ch, was_cropped = auto_crop_image_bytes(raw, white_threshold=248, pad_px=12)
        self.assertTrue(was_cropped)
        self.assertLess(cw, 820)
        self.assertLess(ch, 420)
        self.assertGreater(cw, ch)
        self.assertEqual(read_image_dimensions(cropped), (cw, ch))

    def test_extract_evidence_candidates_marine_units_and_negative_values(self) -> None:
        pages = [
            {
                "page": 1,
                "text": (
                    "Core oxygen dropped to 14.2 umol/kg at 650 dbar with mean salinity 34.48 PSU. "
                    "Aragonite saturation shoaled by -185 m while sediment uptake reached 6.8 mmol/m2/d."
                ),
            }
        ]
        claims = extract_evidence_candidates(pages)
        nums = [c["numeric_value"] for c in claims]
        self.assertIn(14.2, nums)
        self.assertIn(650.0, nums)
        self.assertIn(34.48, nums)
        self.assertIn(-185.0, nums)
        self.assertIn(6.8, nums)

    def test_ingest_markdown_pages_tables_and_figures(self) -> None:
        img_file = self.tmp / "ctd_profile.png"
        img_file.write_bytes(_make_figure_png(900, 500, pad=80))
        md_file = self.tmp / "cruise_paper.md"
        md_file.write_text(
            "# Pacific OMZ Cruise\n\n"
            "Core O2 was 14.2 umol/kg at 650 dbar.\n\n"
            "![Figure 1: CTD section](ctd_profile.png)\n\n"
            "<!-- page: 2 -->\n"
            "Table 1: Station Data\n\n"
            "| Station | Depth (dbar) | O2 Anomaly (umol/kg) |\n"
            "| --- | --- | --- |\n"
            "| ST-01 | 250 | -42.5 |\n"
            "| ST-04 | 650 | +18.3 |\n",
            encoding="utf-8",
        )
        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        res = ingest_markdown(md_file, assets_dir=assets_dir)
        self.assertEqual(len(res["pages"]), 2)
        self.assertEqual(len(res["figures"]), 1)
        self.assertEqual(len(res["tables"]), 1)
        self.assertEqual(res["tables"][0]["rows"][0][2], "-42.5")

    def test_ingest_markdown_rejects_path_escape_image_reference(self) -> None:
        paper_dir = self.tmp / "paper_dir"
        paper_dir.mkdir()
        secret_img = self.tmp / "outside.png"
        secret_img.write_bytes(_make_figure_png(400, 300, pad=20))
        md_file = paper_dir / "paper.md"
        md_file.write_text("# Test\n\n![Escape](../outside.png)\n", encoding="utf-8")
        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        res = ingest_markdown(md_file, assets_dir=assets_dir)
        self.assertEqual(len(res["figures"]), 0)
        self.assertTrue(
            any(w["code"] == "markdown_figure_path_rejected" for w in res["warnings"])
        )

    def test_ingest_pdf_paged_text_and_table_extraction(self) -> None:
        pdf_path = self.tmp / "table_paper.pdf"
        doc = fitz.open()
        try:
            p1 = doc.new_page(width=612, height=792)
            p1.insert_textbox(
                fitz.Rect(50, 50, 562, 110),
                "Table 1: Kuroshio Nutrient Transport Stations",
                fontsize=12,
            )
            rows = [
                ["Station", "Depth (dbar)", "NO3 (umol/kg)"],
                ["ST-01", "200", "18.5"],
                ["ST-02", "650", "38.2"],
            ]
            xs = [50, 210, 380, 560]
            for ri, row in enumerate(rows):
                y0, y1 = 120 + ri * 30, 150 + ri * 30
                for ci, val in enumerate(row):
                    r = fitz.Rect(xs[ci], y0, xs[ci + 1], y1)
                    p1.draw_rect(r, color=(0.1, 0.1, 0.1), width=0.8)
                    p1.insert_textbox(fitz.Rect(r.x0 + 4, r.y0 + 7, r.x1 - 4, r.y1 - 4), val, fontsize=9.5)
            doc.save(str(pdf_path))
        finally:
            doc.close()

        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        res = ingest_pdf(pdf_path, assets_dir=assets_dir, dpi=300)
        self.assertEqual(len(res["pages"]), 1)
        self.assertEqual(len(res["tables"]), 1)
        self.assertEqual(res["tables"][0]["headers"][0], "Station")
        self.assertEqual(len(res["tables"][0]["rows"]), 2)

    def test_ingest_pdf_rotated_90_page_renders_upright_300_dpi_figure(self) -> None:
        pdf_path = self.tmp / "rot90.pdf"
        doc = fitz.open()
        try:
            p = doc.new_page(width=612, height=792)
            p.insert_image(fitz.Rect(110, 45, 565, 745), stream=_make_figure_png(1200, 700, pad=130), rotate=270)
            p.set_rotation(90)
            doc.save(str(pdf_path))
        finally:
            doc.close()

        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        res = ingest_pdf(pdf_path, assets_dir=assets_dir, dpi=300)
        self.assertEqual(len(res["figures"]), 1)
        fig = res["figures"][0]
        self.assertEqual(fig["page_rotation"], 90)
        self.assertEqual(fig["dpi"], 300)
        self.assertTrue(fig["auto_cropped"])
        self.assertGreater(fig["pixel_width"], fig["pixel_height"])

    def test_ingest_pdf_rotated_270_page_renders_upright_300_dpi_figure(self) -> None:
        pdf_path = self.tmp / "rot270.pdf"
        doc = fitz.open()
        try:
            p = doc.new_page(width=612, height=792)
            p.insert_image(fitz.Rect(110, 45, 565, 745), stream=_make_figure_png(1200, 700, pad=130), rotate=90)
            p.set_rotation(270)
            doc.save(str(pdf_path))
        finally:
            doc.close()

        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        res = ingest_pdf(pdf_path, assets_dir=assets_dir, dpi=300)
        self.assertEqual(len(res["figures"]), 1)
        fig = res["figures"][0]
        self.assertEqual(fig["page_rotation"], 270)
        self.assertGreater(fig["pixel_width"], fig["pixel_height"])

    def test_ingest_pdf_suppresses_stdout_chatter(self) -> None:
        pdf_path = self.tmp / "quiet.pdf"
        doc = fitz.open()
        try:
            p = doc.new_page(width=612, height=792)
            p.insert_textbox(fitz.Rect(50, 50, 500, 150), "Salinity averaged 34.5 PSU.", fontsize=11)
            doc.save(str(pdf_path))
        finally:
            doc.close()
        assets_dir = self.tmp / "assets"
        assets_dir.mkdir()
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            ingest_pdf(pdf_path, assets_dir=assets_dir)
        self.assertEqual(captured.getvalue().strip(), "")

    def test_inspect_template_pptx_reads_dimensions_palette_and_layouts(self) -> None:
        tpl_path = self.tmp / "template.pptx"
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        prs.save(str(tpl_path))
        info = inspect_template_pptx(tpl_path)
        self.assertTrue(info["is_16_9"])
        self.assertAlmostEqual(info["width_in"], 13.333, places=2)
        self.assertGreater(len(info["layouts"]), 0)
        self.assertTrue(isinstance(info["palette"], dict))

    def test_run_inspect_writes_digest_and_starter_spec_with_exit_0(self) -> None:
        in_dir = self.tmp / "input"
        work_dir = self.tmp / "work"
        in_dir.mkdir()
        (in_dir / "cruise.md").write_text(
            "# Deep-Sea Lander Fluxes\n\nSediment oxygen uptake averaged 6.8 mmol/m2/d at 2400 m.\n",
            encoding="utf-8",
        )
        res = run_inspect(work_dir=work_dir, input_dir=in_dir)
        self.assertEqual(res["status"], "completed")
        self.assertTrue(Path(res["digest_path"]).exists())
        self.assertTrue(Path(res["starter_spec_path"]).exists())
        starter = json.loads(Path(res["starter_spec_path"]).read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(starter["slides"]), 3)

    def test_run_inspect_missing_paper_degrades_gracefully_with_warning(self) -> None:
        work_dir = self.tmp / "work"
        empty_in = self.tmp / "empty_in"
        empty_in.mkdir()
        res = run_inspect(work_dir=work_dir, input_dir=empty_in)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["page_count"], 0)
        self.assertTrue(any(w["code"] == "paper_not_found" for w in res["warnings"]))

    def test_run_inspect_rejects_symlink_paper_with_advisory_warning(self) -> None:
        work_dir = self.tmp / "work"
        real_md = self.tmp / "real.md"
        real_md.write_text("# Real Paper\n\nO2 was 12.0 umol/kg.\n", encoding="utf-8")
        link_md = self.tmp / "link.md"
        try:
            os.symlink(str(real_md), str(link_md))
            res = run_inspect(work_dir=work_dir, paper_path=link_md)
        except (OSError, NotImplementedError):
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(p_self: Path) -> bool:
                if p_self.name == "link.md":
                    return True
                return orig_is_symlink(p_self)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                res = run_inspect(work_dir=work_dir, paper_path=link_md)
        self.assertEqual(res["status"], "completed")
        self.assertTrue(any(w["code"] == "paper_symlink_rejected" for w in res["warnings"]))


if __name__ == "__main__":
    unittest.main()
