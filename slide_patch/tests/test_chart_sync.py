import sys; sys.dont_write_bytecode = True
"""Unit tests for core/chart_sync.py dual-sync and formula-cell protection."""

import unittest
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import cleanup_tempdir, make_safe_tempdir
from core.chart_sync import (
    ChartSyncError,
    FormulaCellProtectionError,
    apply_chart_edits_batch,
    col_letters_to_idx,
    idx_to_col_letters,
    inspect_embedded_xlsx,
    parse_excel_range,
    values_match,
)
from core.ooxml_edit import PptxPackage, inspect_pptx
from selftest.ocean_fixtures import build_embedded_ctd_xlsx_bytes, build_ocean_expedition_pptx


class TestChartSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_safe_tempdir(prefix="sonar_test_chart_")
        self.src = build_ocean_expedition_pptx(self.tmp / "baseline.pptx")

    def tearDown(self) -> None:
        cleanup_tempdir(self.tmp)

    def _read_chart_and_xlsx(self, pptx_path: Path):
        with zipfile.ZipFile(str(pptx_path), "r") as zf:
            return (
                zf.read("ppt/charts/chart1.xml"),
                zf.read("ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx"),
            )

    def test_column_index_roundtrip_and_excel_range_parsing(self) -> None:
        for idx, letters in ((1, "A"), (26, "Z"), (27, "AA"), (52, "AZ"), (53, "BA")):
            self.assertEqual(col_letters_to_idx(letters), idx)
            self.assertEqual(idx_to_col_letters(idx), letters)

        sh, coords = parse_excel_range("'Trench CTD'!$B$2:$B$4")
        self.assertEqual(sh, "Trench CTD")
        self.assertEqual(coords, ["B2", "B3", "B4"])

        sh2, coords2 = parse_excel_range("TrenchCTD!$A$2:$C$2")
        self.assertEqual(sh2, "TrenchCTD")
        self.assertEqual(coords2, ["A2", "B2", "C2"])

    def test_values_match_normalizes_str_and_numeric_formatting(self) -> None:
        self.assertTrue(values_match(34.7, "34.70"))
        self.assertTrue(values_match("104.10", 104.1))
        self.assertTrue(values_match(150, "150"))
        self.assertTrue(values_match("2000m", "2000m"))
        self.assertFalse(values_match(34.70, 34.71))
        self.assertFalse(values_match("2000m", "4000m"))

    def test_inspect_embedded_xlsx_flags_all_formula_cells(self) -> None:
        xlsx_bytes = build_embedded_ctd_xlsx_bytes()
        info = inspect_embedded_xlsx(xlsx_bytes)
        self.assertEqual(info["formula_count"], 4)
        flagged = {(fc["sheet"], fc["cell"]): fc["formula"] for fc in info["formula_cells"]}
        self.assertEqual(flagged[("TrenchCTD", "C2")], "AVERAGE(B2:B4)")
        self.assertEqual(flagged[("TrenchCTD", "C3")], "B3-B2")
        self.assertEqual(flagged[("TrenchCTD", "C4")], "MAX(B2:B4)")
        self.assertEqual(flagged[("TrenchCTD", "B5")], "SUM(B2:B4)")

    def test_single_value_edit_syncs_chart_xml_and_xlsx(self) -> None:
        pkg = PptxPackage(self.src)
        res = pkg.apply_chart_edits_for_shape(
            "ppt/slides/slide3.xml",
            "6",
            [{"target": "val", "series_index": 0, "point_index": 1, "expected_old": 34.7, "new_value": 34.75}],
        )
        self.assertEqual(res["final_expected_cells"]["TrenchCTD!B3"], "34.75")
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        ch = [sh for sh in info["slides"][2]["shapes"] if sh["shape_id"] == "6"][0]["chart"]
        self.assertEqual(ch["series"][0]["values"]["points"][1]["value"], "34.75")
        self.assertEqual(ch["workbook"]["sheets"]["TrenchCTD"]["cells"]["B3"]["value"], "34.75")

    def test_multipoint_batch_same_shape_validates_against_final_state(self) -> None:
        chart_b, xlsx_b = self._read_chart_and_xlsx(self.src)
        res = apply_chart_edits_batch(
            chart_b,
            xlsx_b,
            [
                {"target": "val", "series_index": 0, "point_index": 0, "expected_old": "34.68", "new_value": 34.69},
                {"target": "val", "series_index": 0, "point_index": 0, "expected_old": 34.69, "new_value": 34.73},
                {"target": "val", "series_index": 0, "point_index": 2, "expected_old": 34.72, "new_value": 34.80},
            ],
        )
        self.assertEqual(res["final_expected_cells"]["TrenchCTD!B2"], "34.73")
        self.assertEqual(res["final_expected_cells"]["TrenchCTD!B4"], "34.8")
        self.assertEqual(res["formula_cells_preserved"], 4)

    def test_shared_category_edit_syncs_all_sibling_series(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_chart_edits_for_shape(
            "ppt/slides/slide3.xml",
            "6",
            [{"target": "cat", "series_index": 0, "point_index": 2, "new_value": "6500m"}],
        )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        ch = [sh for sh in info["slides"][2]["shapes"] if sh["shape_id"] == "6"][0]["chart"]
        # Both series 0 and series 1 reference TrenchCTD!$A$2:$A$4
        self.assertEqual(ch["series"][0]["categories"]["points"][2]["value"], "6500m")
        self.assertEqual(ch["series"][1]["categories"]["points"][2]["value"], "6500m")
        self.assertEqual(ch["workbook"]["sheets"]["TrenchCTD"]["cells"]["A4"]["value"], "6500m")

    def test_series_name_edit_syncs_tx_and_header_cell(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_chart_edits_for_shape(
            "ppt/slides/slide3.xml",
            "6",
            [{"target": "series_name", "series_index": 0, "new_value": "CTD_Salinity_PSS78"}],
        )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        ch = [sh for sh in info["slides"][2]["shapes"] if sh["shape_id"] == "6"][0]["chart"]
        self.assertEqual(ch["series"][0]["name"], "CTD_Salinity_PSS78")
        self.assertEqual(ch["workbook"]["sheets"]["TrenchCTD"]["cells"]["B1"]["value"], "CTD_Salinity_PSS78")

    def test_direct_cell_edit_syncs_referencing_chart_cache(self) -> None:
        pkg = PptxPackage(self.src)
        pkg.apply_chart_edits_for_shape(
            "ppt/slides/slide3.xml",
            "6",
            [{"target": "cell", "cell_ref": "TrenchCTD!B4", "expected_old": "34.72", "new_value": 34.88}],
        )
        out = self.tmp / "out.pptx"
        pkg.save(out)
        info = inspect_pptx(out)
        ch = [sh for sh in info["slides"][2]["shapes"] if sh["shape_id"] == "6"][0]["chart"]
        self.assertEqual(ch["series"][0]["values"]["points"][2]["value"], "34.88")
        self.assertEqual(ch["workbook"]["sheets"]["TrenchCTD"]["cells"]["B4"]["value"], "34.88")

    def test_formula_cell_via_series_val_refused_before_any_mutation(self) -> None:
        chart_b, xlsx_b = self._read_chart_and_xlsx(self.src)
        with self.assertRaises(FormulaCellProtectionError) as ctx:
            apply_chart_edits_batch(
                chart_b,
                xlsx_b,
                [
                    {"target": "val", "series_index": 0, "point_index": 0, "new_value": 34.99},
                    {"target": "val", "series_index": 1, "point_index": 1, "new_value": 0.05},
                ],
            )
        self.assertEqual(ctx.exception.cell_ref, "C3")

    def test_formula_cell_via_direct_cell_refused(self) -> None:
        chart_b, xlsx_b = self._read_chart_and_xlsx(self.src)
        with self.assertRaises(FormulaCellProtectionError) as ctx:
            apply_chart_edits_batch(
                chart_b,
                xlsx_b,
                [{"target": "cell", "cell_ref": "TrenchCTD!B5", "new_value": 120.0}],
            )
        self.assertEqual(ctx.exception.cell_ref, "B5")

    def test_expected_old_mismatch_raises_chart_sync_error(self) -> None:
        chart_b, xlsx_b = self._read_chart_and_xlsx(self.src)
        with self.assertRaises(ChartSyncError):
            apply_chart_edits_batch(
                chart_b,
                xlsx_b,
                [{"target": "val", "series_index": 0, "point_index": 0, "expected_old": "99.99", "new_value": 34.71}],
            )


if __name__ == "__main__":
    unittest.main()
