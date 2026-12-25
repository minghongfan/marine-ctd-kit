import sys; sys.dont_write_bytecode = True
"""Unit tests for core.slide_migrate template adaptation engine."""

import csv
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import cleanup_temp_dir, make_temp_dir
from core.slide_migrate import (
    MigrationError,
    build_fitted_deck,
    choose_wcag_color,
    compute_aspect_fitted_box,
    compute_title_fit,
    create_marine_template_pptx,
    create_synthetic_png,
    sanitize_cover_text,
    validate_and_bind_list_items,
    validate_and_bind_table_rows,
)
from core.template_probe import (
    EMU_PER_INCH,
    NS,
    compute_template_part_hashes,
)
from tools.audit_deck_ooxml import audit_deck


class TestSlideMigrate(unittest.TestCase):
    """Tests covering all source-bound PPTX migration and OOXML layout invariants."""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_slide_migrate_")
        self.template = create_marine_template_pptx(self.tmp / "marine_template.pptx")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_build_preserves_master_layout_theme_sha256_verbatim(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-01",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Hadal Survey", "subtitle": "CTD"}
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertTrue(rep["template_sha256_verified"])
        self.assertEqual(
            compute_template_part_hashes(self.template),
            compute_template_part_hashes(out),
        )

    def test_build_removes_template_sample_slides(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-02",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Only Real Slide", "subtitle": "Sub"}
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertEqual(rep["removed_template_sample_slides"], 1)
        self.assertEqual(rep["slide_count"], 1)

    def test_build_sets_explicit_placeholder_xfrm_on_all_populated_placeholders(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-03",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Cover Title", "subtitle": "Sub"},
                {"role": "content", "layout_index": 1, "title": "Hydrography", "bullets": ["Item 1"]},
            ],
        }
        build_fitted_deck(self.template, spec, out)
        with zipfile.ZipFile(str(out), "r") as zf:
            for sname in ("ppt/slides/slide1.xml", "ppt/slides/slide2.xml"):
                root = ET.fromstring(zf.read(sname))
                for sp in root.findall(".//p:sp", NS):
                    if sp.find("p:nvSpPr/p:nvPr/p:ph", NS) is not None:
                        xfrm = sp.find("p:spPr/a:xfrm", NS)
                        self.assertIsNotNone(xfrm, "Missing xfrm on %s" % sname)
                        self.assertIsNotNone(xfrm.find("a:off", NS))
                        self.assertIsNotNone(xfrm.find("a:ext", NS))

    def test_build_removes_unused_empty_placeholders_including_title1(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-04",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Cover", "subtitle": ""},
                {"role": "content", "layout_index": 1, "title": "", "bullets": ["Body without title"]},
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertIn("Subtitle 2", rep["slides"][0]["removed_unused_placeholders"])
        self.assertIn("Title 1", rep["slides"][1]["removed_unused_placeholders"])
        self.assertTrue(audit_deck(self.template, out, spec=spec)["passed"])

    def test_short_title_preserves_inherited_template_font_size(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-05",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Mariana Trench", "subtitle": "Survey"}
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertFalse(rep["slides"][0]["title_fit"]["should_shrink"])
        with zipfile.ZipFile(str(out), "r") as zf:
            root = ET.fromstring(zf.read("ppt/slides/slide1.xml"))
            for sp in root.findall(".//p:sp", NS):
                ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                if ph is not None and ph.attrib.get("type", "").lower() in ("title", "ctrtitle"):
                    for rpr in sp.findall("p:txBody/a:p/a:r/a:rPr", NS):
                        self.assertNotIn("sz", rpr.attrib)

    def test_long_overflowing_title_shrinks_14_to_28_pt_with_middle_anchor(self) -> None:
        out = self.tmp / "out.pptx"
        long_title = (
            "Interannual Deep-Sea Multibeam Bathymetry Calibration and "
            "Abyssal Biogeochemical Dissolved Oxygen Profiling Across "
            "the Southern Mariana Forearc and Challenger Deep Basin"
        )
        spec = {
            "case_id": "M-06",
            "footer": {"enabled": False},
            "slides": [
                {"role": "content", "layout_index": 1, "title": long_title, "bullets": ["Row 1"]}
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        fit = rep["slides"][0]["title_fit"]
        self.assertTrue(fit["should_shrink"])
        self.assertGreaterEqual(fit["chosen_font_pt"], 14.0)
        self.assertLessEqual(fit["chosen_font_pt"], 28.0)

        with zipfile.ZipFile(str(out), "r") as zf:
            root = ET.fromstring(zf.read("ppt/slides/slide1.xml"))
            for sp in root.findall(".//p:sp", NS):
                ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                if ph is not None and ph.attrib.get("type", "").lower() == "title":
                    body_pr = sp.find("p:txBody/a:bodyPr", NS)
                    self.assertEqual(body_pr.attrib.get("anchor"), "ctr")
                    self.assertEqual(body_pr.attrib.get("wrap"), "square")
                    rpr = sp.find("p:txBody/a:p/a:r/a:rPr", NS)
                    sz_pt = int(rpr.attrib["sz"]) / 100.0
                    self.assertGreaterEqual(sz_pt, 14.0)
                    self.assertLessEqual(sz_pt, 28.0)

    def test_compute_title_fit_clamps_extreme_title_at_14_pt_with_tight_flag(self) -> None:
        huge = " ".join(["Bathymetry"] * 45)
        fit = compute_title_fit(
            huge,
            width_emu=int(8.0 * EMU_PER_INCH),
            height_emu=int(0.65 * EMU_PER_INCH),
            inherited_font_pt=32.0,
        )
        self.assertTrue(fit["should_shrink"])
        self.assertEqual(fit["chosen_font_pt"], 14.0)
        self.assertTrue(fit["tight_at_min"])

    def test_zero_autofit_tags_emitted_across_all_slides_and_tables(self) -> None:
        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "M-08",
            "footer": {"enabled": True, "text": "Ocean Observatory Brief"},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Autofit Zero Check", "subtitle": "Sub"},
                {
                    "role": "table",
                    "layout_index": 1,
                    "title": "CTD Casts",
                    "table": {
                        "headers": ["Station", "Depth_m"],
                        "source_rows": [["S1", "4500"], ["S2", "9000"]],
                    },
                },
            ],
        }
        build_fitted_deck(self.template, spec, out)
        with zipfile.ZipFile(str(out), "r") as zf:
            for name in zf.namelist():
                if name.startswith("ppt/slides/slide") and name.endswith(".xml"):
                    root = ET.fromstring(zf.read(name))
                    self.assertEqual(len(root.findall(".//a:normAutofit", NS)), 0)
                    self.assertEqual(len(root.findall(".//a:spAutoFit", NS)), 0)

    def test_wcag_auto_remediates_dark_on_dark_and_light_on_light_colors(self) -> None:
        fg_dark, adj_d, ratio_d = choose_wcag_color("#0A1D33", "#0B2545", is_large_text=False)
        self.assertTrue(adj_d)
        self.assertGreaterEqual(ratio_d, 4.5)
        self.assertEqual(fg_dark, "#F4F8FB")

        fg_light, adj_l, ratio_l = choose_wcag_color("#F0F4F8", "#F7FAFC", is_large_text=False)
        self.assertTrue(adj_l)
        self.assertGreaterEqual(ratio_l, 4.5)
        self.assertEqual(fg_light, "#0A1F33")

    def test_image_aspect_ratio_guard_auto_refits_distorted_request_within_5pct(self) -> None:
        box, dist, adjusted = compute_aspect_fitted_box(
            nat_w=1000,
            nat_h=500,
            box_left=0,
            box_top=0,
            box_width=int(10.0 * EMU_PER_INCH),
            box_height=int(4.0 * EMU_PER_INCH),
            requested_width=int(3.0 * EMU_PER_INCH),
            requested_height=int(4.0 * EMU_PER_INCH),
        )
        self.assertTrue(adjusted)
        self.assertLessEqual(dist, 0.05)
        self.assertAlmostEqual(box["width"] / float(box["height"]), 2.0, places=2)

    def test_cover_slide_strips_leaked_case_id_from_title_subtitle_and_footer(self) -> None:
        cleaned, stripped = sanitize_cover_text("Expedition Brief (case_id: OCEAN-99)", "OCEAN-99")
        self.assertTrue(stripped)
        self.assertNotIn("OCEAN-99", cleaned)

        out = self.tmp / "out.pptx"
        spec = {
            "case_id": "OCEAN-99",
            "footer": {"enabled": True, "text": "Observatory OCEAN-99 Footer"},
            "slides": [
                {
                    "role": "cover",
                    "layout_index": 0,
                    "title": "Mariana Brief - OCEAN-99",
                    "subtitle": "case_id: OCEAN-99 Deep Sea",
                }
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertGreaterEqual(len(rep["warnings"]), 3)
        self.assertTrue(
            audit_deck(self.template, out, spec=spec, case_id="OCEAN-99", footer_requested=True)["passed"]
        )

    def test_table_1to1_row_binding_succeeds_from_csv_and_source_rows(self) -> None:
        csv_file = self.tmp / "ctd.csv"
        with open(str(csv_file), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Cast", "Depth_m"])
            w.writerow(["MT1", "3000"])
            w.writerow(["MT2", "7500"])
        res = validate_and_bind_table_rows({"source_csv": str(csv_file)})
        self.assertEqual(res["rendered_row_count"], 2)
        self.assertTrue(res["strict_1to1_verified"])

    def test_table_1to1_row_binding_rejects_dropped_or_extra_or_mutated_rows(self) -> None:
        src_rows = [["MT1", "3000"], ["MT2", "7500"]]
        with self.assertRaises(MigrationError):
            validate_and_bind_table_rows(
                {"headers": ["Cast", "Depth_m"], "source_rows": src_rows, "rows": [["MT1", "3000"]]}
            )
        with self.assertRaises(MigrationError):
            validate_and_bind_table_rows(
                {
                    "headers": ["Cast", "Depth_m"],
                    "source_rows": src_rows,
                    "rows": [["MT1", "3000"], ["MT2", "9999"]],
                }
            )

    def test_list_1to1_binding_succeeds_and_rejects_mismatch(self) -> None:
        items = ["Optode calibration", "Winkler titration"]
        self.assertEqual(
            validate_and_bind_list_items({"source_items": items, "bullets": list(items)}),
            items,
        )
        with self.assertRaises(MigrationError):
            validate_and_bind_list_items({"source_items": items, "bullets": ["Optode calibration"]})

    def test_footer_omitted_when_not_requested(self) -> None:
        out = self.tmp / "no_footer.pptx"
        spec = {
            "case_id": "M-15",
            "footer": {"enabled": False, "text": "Ignored"},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "No Footer Slide", "subtitle": "Sub"}
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertFalse(rep["slides"][0]["footer_populated"])
        self.assertTrue(audit_deck(self.template, out, spec=spec, footer_requested=False)["passed"])

    def test_footer_populated_with_xfrm_and_contrast_when_explicitly_requested(self) -> None:
        out = self.tmp / "with_footer.pptx"
        spec = {
            "case_id": "M-16",
            "footer": {"enabled": True, "text": "Deep-Sea Observatory 2026"},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Dark Cover", "subtitle": "Sub"},
                {"role": "content", "layout_index": 1, "title": "Light Content", "bullets": ["Point A"]},
            ],
        }
        rep = build_fitted_deck(self.template, spec, out)
        self.assertTrue(rep["slides"][0]["footer_populated"])
        self.assertTrue(rep["slides"][1]["footer_populated"])
        self.assertTrue(audit_deck(self.template, out, spec=spec, footer_requested=True)["passed"])

    def test_build_idempotent_rerun_overwrites_atomically_cleanly(self) -> None:
        out = self.tmp / "idempotent.pptx"
        img = create_synthetic_png(self.tmp / "fig.png", width=600, height=300)
        spec = {
            "case_id": "M-17",
            "footer": {"enabled": False},
            "slides": [
                {"role": "cover", "layout_index": 0, "title": "Rerun Safe", "subtitle": "Run"},
                {"role": "figure", "layout_index": 8, "title": "Swath", "image": {"path": str(img)}},
            ],
        }
        r1 = build_fitted_deck(self.template, spec, out)
        r2 = build_fitted_deck(self.template, spec, out)
        self.assertEqual(r1["slide_count"], r2["slide_count"])
        self.assertTrue(audit_deck(self.template, out, spec=spec)["passed"])

    def test_build_rejects_invalid_layout_index_and_empty_slides(self) -> None:
        with self.assertRaises(MigrationError):
            build_fitted_deck(self.template, {"slides": []}, self.tmp / "fail1.pptx")
        with self.assertRaises(MigrationError):
            build_fitted_deck(
                self.template,
                {"slides": [{"layout_index": 99, "title": "Bad Layout"}]},
                self.tmp / "fail2.pptx",
            )


if __name__ == "__main__":
    unittest.main()
