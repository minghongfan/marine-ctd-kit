import sys; sys.dont_write_bytecode = True
"""Unit tests for core/ooxml_edit.py surgical PresentationML inspection & editing."""

import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import cleanup_tempdir, make_safe_tempdir
from core.ooxml_edit import OoxmlEditError, PptxPackage, compute_part_hashes, inspect_pptx
from core.version_audit import check_archive_xml_integrity
from selftest.ocean_fixtures import build_ocean_expedition_pptx


class TestOoxmlEdit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_safe_tempdir(prefix="sonar_test_ooxml_")
        self.src = build_ocean_expedition_pptx(self.tmp / "baseline.pptx")

    def tearDown(self) -> None:
        cleanup_tempdir(self.tmp)

    def test_inspect_catalogs_slides_styles_links_fields_tables_charts_notes_hashes(self) -> None:
        info = inspect_pptx(self.src)
        self.assertEqual(info["slide_count"], 5)
        self.assertEqual(len(info["formula_cells"]), 4)
        self.assertIn("ppt/slideMasters/slideMaster1.xml", info["baseline_hashes"]["slideMasters"])
        self.assertIn("ppt/slideLayouts/slideLayout1.xml", info["baseline_hashes"]["slideLayouts"])
        self.assertIn("ppt/theme/theme1.xml", info["baseline_hashes"]["themes"])

        s1 = info["slides"][0]
        self.assertTrue(s1["has_notes"])
        self.assertIn("watchstander", s1["notes_text"])
        self.assertEqual(s1["autofit"]["normAutofit"], 1)
        self.assertEqual(s1["autofit"]["spAutoFit"], 1)
        sh3 = [sh for sh in s1["shapes"] if sh["shape_id"] == "3"][0]
        p0 = sh3["paragraphs"][0]
        self.assertTrue(p0["runs"][0]["bold"])
        self.assertTrue(p0["runs"][1]["italic"])
        self.assertEqual(p0["runs"][2]["hyperlink_target"], "https://www.bco-dmo.org/dataset/mariana-ctd-04")
        self.assertEqual(p0["fields"][0]["type"], "slidenum")

        s2 = info["slides"][1]
        self.assertFalse(s2["has_notes"])
        tbl = [sh for sh in s2["shapes"] if sh["kind"] == "table"][0]
        self.assertEqual(tbl["rows"], 4)
        self.assertEqual(tbl["cols"], 4)
        self.assertEqual(tbl["cells"][1][2], "-68.4")

    def test_single_run_replace_text_preserves_style_and_space(self) -> None:
        pkg = PptxPackage(self.src)
        res = pkg.apply_replace_text(
            {"slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 11"}
        )
        self.assertEqual(res["replacements"], 1)
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        sh3 = [sh for sh in info["slides"][0]["shapes"] if sh["shape_id"] == "3"][0]
        r1 = sh3["paragraphs"][0]["runs"][1]
        self.assertIn("CTD Cast 11", r1["text"])
        self.assertTrue(r1["italic"])
        self.assertEqual(r1["color"], "#136F63")

    def test_cross_run_replace_text_spans_bold_and_italic_runs(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_replace_text(
            {
                "slide_index": 1,
                "shape_id": "3",
                "old_text": "Kilo Moana — CTD Cast 04",
                "new_text": "Roger Revelle — CTD Cast 12",
            }
        )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        sh3 = [sh for sh in info["slides"][0]["shapes"] if sh["shape_id"] == "3"][0]
        self.assertIn("Roger Revelle — CTD Cast 12", sh3["text"])
        self.assertTrue(sh3["paragraphs"][0]["runs"][0]["bold"])
        self.assertEqual(sh3["paragraphs"][0]["fields"][0]["type"], "slidenum")

    def test_cross_run_replace_into_hyperlink_preserves_hlink_click(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_replace_text(
            {
                "slide_index": 1,
                "shape_id": "3",
                "old_text": "CTD Cast 04 BCO-DMO Station Alpha",
                "new_text": "CTD Cast 09 BCO-DMO Challenger Deep",
            }
        )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        sh3 = [sh for sh in info["slides"][0]["shapes"] if sh["shape_id"] == "3"][0]
        links = [r["hyperlink_target"] for r in sh3["paragraphs"][0]["runs"] if r.get("hyperlink_rid")]
        self.assertIn("https://www.bco-dmo.org/dataset/mariana-ctd-04", links)
        self.assertIn("CTD Cast 09 BCO-DMO Challenger Deep", sh3["text"])
        self.assertEqual(len(sh3["paragraphs"][0]["fields"]), 1)

    def test_replace_text_missing_substring_raises(self) -> None:
        pkg = PptxPackage(self.src)
        with self.assertRaises(OoxmlEditError):
            pkg.apply_replace_text(
                {"slide_index": 1, "shape_id": "3", "old_text": "NONEXISTENT_TOKEN", "new_text": "X"}
            )

    def test_replace_text_missing_shape_raises(self) -> None:
        pkg = PptxPackage(self.src)
        with self.assertRaises(OoxmlEditError):
            pkg.apply_replace_text(
                {"slide_index": 1, "shape_id": "999", "old_text": "CTD", "new_text": "X"}
            )

    def test_update_table_cell_in_place_and_expected_old_guard(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_update_table_cell(
            {
                "slide_index": 2,
                "shape_id": "4",
                "row": 2,
                "col": 3,
                "expected_old": 151.8,
                "new_text": 153.4,
            }
        )
        with self.assertRaises(OoxmlEditError):
            pkg.apply_update_table_cell(
                {
                    "slide_index": 2,
                    "shape_id": "4",
                    "row": 2,
                    "col": 3,
                    "expected_old": "WRONG",
                    "new_text": "160.0",
                }
            )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        tbl = [sh for sh in info["slides"][1]["shapes"] if sh["kind"] == "table"][0]
        self.assertEqual(tbl["cells"][2][3], "153.4")
        self.assertEqual(tbl["cells"][0][0], "Station")

    def test_update_notes_creates_missing_notes_slide_and_appends_existing(self) -> None:
        pkg = PptxPackage(self.src)
        res_new = pkg.apply_update_notes(
            {"slide_index": 2, "mode": "replace", "text": "Synthesized EM122 acoustic note."}
        )
        self.assertTrue(res_new["created_notes_slide"])
        res_app = pkg.apply_update_notes(
            {"slide_index": 1, "mode": "append", "text": "Second watchstander line."}
        )
        self.assertFalse(res_app["created_notes_slide"])
        out = self.tmp / "out.pptx"
        pkg.save(out)

        xml_ok = check_archive_xml_integrity(out)
        self.assertTrue(xml_ok["valid"], xml_ok["errors"])
        info = inspect_pptx(out)
        self.assertTrue(info["slides"][1]["has_notes"])
        self.assertEqual(info["slides"][1]["notes_text"], "Synthesized EM122 acoustic note.")
        self.assertIn("Initial shipboard", info["slides"][0]["notes_text"])
        self.assertIn("Second watchstander line.", info["slides"][0]["notes_text"])

    def test_reorder_slides_preserves_all_slide_hashes_and_rejects_bad_perm(self) -> None:
        base_h = compute_part_hashes(self.src)
        pkg = PptxPackage(self.src)
        with self.assertRaises(OoxmlEditError):
            pkg.apply_reorder_slides({"new_order": [1, 2, 2, 4, 5]})
        pkg.apply_reorder_slides({"new_order": [1, 3, 2, 4, 5]})
        out = self.tmp / "out.pptx"
        pkg.save(out)
        new_h = compute_part_hashes(out)
        self.assertEqual(base_h["slides"], new_h["slides"])
        info = inspect_pptx(out)
        self.assertEqual(
            [s["slide_part"] for s in info["slides"]],
            [
                "ppt/slides/slide1.xml",
                "ppt/slides/slide3.xml",
                "ppt/slides/slide2.xml",
                "ppt/slides/slide4.xml",
                "ppt/slides/slide5.xml",
            ],
        )

    def test_delete_slide_removes_part_and_keeps_archive_consistent(self) -> None:
        pkg = PptxPackage(self.src)
        res = pkg.apply_delete_slide({"slide_index": 5})
        self.assertEqual(res["deleted_slide_part"], "ppt/slides/slide5.xml")
        self.assertEqual(res["remaining_slide_count"], 4)
        out = self.tmp / "out.pptx"
        pkg.save(out)
        xml_ok = check_archive_xml_integrity(out)
        self.assertTrue(xml_ok["valid"], xml_ok["errors"])
        info = inspect_pptx(out)
        self.assertEqual(info["slide_count"], 4)

    def test_add_slide_after_delete_does_not_reuse_deleted_part_name(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_delete_slide({"slide_index": 5})
        res = pkg.apply_add_slide(
            {
                "title": "Hadal Benthic Lander Deployment",
                "body": ["Depth: 10912 m", "Temp: 1.54 C"],
                "insert_at": 2,
                "notes": "Lander acoustic release verified.",
            }
        )
        self.assertEqual(res["added_slide_part"], "ppt/slides/slide6.xml")
        out = self.tmp / "out.pptx"
        pkg.save(out)
        xml_ok = check_archive_xml_integrity(out)
        self.assertTrue(xml_ok["valid"], xml_ok["errors"])
        info = inspect_pptx(out)
        self.assertEqual(info["slides"][1]["slide_part"], "ppt/slides/slide6.xml")
        self.assertTrue(info["slides"][1]["has_notes"])
        self.assertEqual(info["slides"][1]["autofit"]["normAutofit"], 0)
        self.assertEqual(info["slides"][1]["autofit"]["spAutoFit"], 0)

    def test_selective_autofit_strip_touches_only_modified_slides(self) -> None:
        base_h = compute_part_hashes(self.src)
        pkg = PptxPackage(self.src)
        pkg.apply_replace_text(
            {"slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 15"}
        )
        stripped = pkg.apply_selective_autofit_strip()
        self.assertEqual(stripped.get("ppt/slides/slide1.xml"), 2)
        self.assertNotIn("ppt/slides/slide4.xml", stripped)
        out = self.tmp / "out.pptx"
        pkg.save(out)
        new_h = compute_part_hashes(out)
        self.assertEqual(new_h["slides"]["ppt/slides/slide4.xml"], base_h["slides"]["ppt/slides/slide4.xml"])
        info = inspect_pptx(out)
        self.assertEqual(info["slides"][0]["autofit"]["normAutofit"], 0)
        self.assertEqual(info["slides"][0]["autofit"]["spAutoFit"], 0)
        self.assertEqual(info["slides"][3]["autofit"]["normAutofit"], 1)
        self.assertEqual(info["slides"][3]["autofit"]["spAutoFit"], 1)


if __name__ == "__main__":
    unittest.main()
