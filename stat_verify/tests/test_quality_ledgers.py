import sys; sys.dont_write_bytecode = True
"""Unit tests for column_roles, AST-safe derive engine, and the 4 separate row-quality ledgers."""

import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.quality_ledgers import (
    DeriveSecurityError,
    clean_and_build_ledgers,
    infer_column_roles,
    validate_ast_expression,
)


class TestQualityLedgers(unittest.TestCase):
    def test_missing_values_kept_blank_never_zero_filled(self) -> None:
        cols = ["cast_id", "oxygen_umol_kg", "nitrate_umol_kg"]
        rows = [
            {"cast_id": "C1", "oxygen_umol_kg": "210.5", "nitrate_umol_kg": ""},
            {"cast_id": "C2", "oxygen_umol_kg": "NA", "nitrate_umol_kg": "22.1"},
            {"cast_id": "C3", "oxygen_umol_kg": "-999", "nitrate_umol_kg": "null"},
        ]
        res = clean_and_build_ledgers(cols, rows)
        self.assertEqual(res["cleaned_rows"][0]["nitrate_umol_kg"], "")
        self.assertEqual(res["cleaned_rows"][1]["oxygen_umol_kg"], "")
        self.assertEqual(res["cleaned_rows"][2]["oxygen_umol_kg"], "")
        self.assertEqual(res["cleaned_rows"][2]["nitrate_umol_kg"], "")
        self.assertIsNone(res["typed_rows"][1]["oxygen_umol_kg"])
        missing_entries = [r for r in res["ledger_rows"] if r["ledger"] == "missing"]
        self.assertEqual(len(missing_entries), 4)

    def test_invalid_numeric_strings_logged_separately(self) -> None:
        cols = ["salinity_psu"]
        rows = [
            {"salinity_psu": "34.5"},
            {"salinity_psu": "34.6"},
            {"salinity_psu": "34.7"},
            {"salinity_psu": "34.8"},
            {"salinity_psu": "fault_code_E7"},
        ]
        res = clean_and_build_ledgers(cols, rows)
        self.assertEqual(res["roles"]["salinity_psu"], "numeric")
        self.assertEqual(res["cleaned_rows"][4]["salinity_psu"], "")
        inv_entries = [r for r in res["ledger_rows"] if r["ledger"] == "invalid_numeric"]
        self.assertEqual(len(inv_entries), 1)
        self.assertEqual(inv_entries[0]["raw_value"], "fault_code_E7")
        self.assertEqual(inv_entries[0]["row_index"], 5)

    def test_exact_duplicates_retained_and_grouped(self) -> None:
        cols = ["basin", "oxygen_umol_kg"]
        rows = [
            {"basin": "Pacific", "oxygen_umol_kg": "200.0"},
            {"basin": "Pacific", "oxygen_umol_kg": "200.0"},
            {"basin": "Southern", "oxygen_umol_kg": "255.0"},
        ]
        res = clean_and_build_ledgers(cols, rows)
        self.assertEqual(len(res["cleaned_rows"]), 3)
        self.assertEqual(res["duplicate_extra_indices"], [1])
        dup_entries = [r for r in res["ledger_rows"] if r["ledger"] == "exact_duplicate_group"]
        self.assertEqual(len(dup_entries), 2)
        self.assertEqual(dup_entries[0]["duplicate_group_id"], dup_entries[1]["duplicate_group_id"])

    def test_outliers_flagged_via_tukey_and_modified_z_and_retained(self) -> None:
        cols = ["chlorophyll_ug_l"]
        vals = ["0.31", "0.33", "0.34", "0.35", "0.36", "0.37", "0.38", "0.39", "0.40", "18.50"]
        rows = [{"chlorophyll_ug_l": v} for v in vals]
        res = clean_and_build_ledgers(cols, rows)
        self.assertEqual(len(res["cleaned_rows"]), 10)
        self.assertEqual(res["cleaned_rows"][-1]["chlorophyll_ug_l"], "18.5")
        out_entries = [r for r in res["ledger_rows"] if r["ledger"] == "outlier"]
        self.assertEqual(len(out_entries), 1)
        self.assertEqual(out_entries[0]["row_index"], 10)
        self.assertEqual(out_entries[0]["tukey_outlier"], "true")
        self.assertEqual(out_entries[0]["modified_z_outlier"], "true")
        self.assertGreater(abs(float(out_entries[0]["modified_z_score"])), 3.5)

    def test_column_roles_forces_integer_coded_strata_to_categorical(self) -> None:
        cols = ["basin_code", "oxygen_umol_kg"]
        rows = [
            {"basin_code": "1", "oxygen_umol_kg": "190"},
            {"basin_code": "2", "oxygen_umol_kg": "240"},
            {"basin_code": "3", "oxygen_umol_kg": "140"},
        ]
        default_roles = infer_column_roles(cols, rows)
        self.assertEqual(default_roles["basin_code"], "numeric")
        overridden = clean_and_build_ledgers(cols, rows, column_roles={"basin_code": "categorical"})
        self.assertEqual(overridden["roles"]["basin_code"], "categorical")
        self.assertIsInstance(overridden["typed_rows"][0]["basin_code"], str)
        self.assertEqual(overridden["typed_rows"][0]["basin_code"], "1")

    def test_derive_expr_arithmetic_and_math_funcs(self) -> None:
        cols = ["oxygen_umol_kg", "salinity_psu"]
        rows = [
            {"oxygen_umol_kg": "200", "salinity_psu": "35"},
            {"oxygen_umol_kg": "", "salinity_psu": "35"},
        ]
        res = clean_and_build_ledgers(
            cols,
            rows,
            derive_specs=[
                {"name": "log_o2", "kind": "expr", "expr": "log1p(oxygen_umol_kg) + sqrt(salinity_psu)"}
            ],
        )
        self.assertAlmostEqual(res["typed_rows"][0]["log_o2"], 5.303304908 + (35.0 ** 0.5), places=5)
        self.assertIsNone(res["typed_rows"][1]["log_o2"])
        self.assertEqual(res["cleaned_rows"][1]["log_o2"], "")

    def test_derive_ratio_handles_zero_denominator_as_blank(self) -> None:
        cols = ["nitrate_umol_kg", "phosphate_umol_kg"]
        rows = [
            {"nitrate_umol_kg": "32.0", "phosphate_umol_kg": "2.0"},
            {"nitrate_umol_kg": "16.0", "phosphate_umol_kg": "0.0"},
        ]
        res = clean_and_build_ledgers(
            cols,
            rows,
            derive_specs=[{"name": "n_p_ratio", "kind": "ratio", "numerator": "nitrate_umol_kg", "denominator": "phosphate_umol_kg"}],
        )
        self.assertAlmostEqual(res["typed_rows"][0]["n_p_ratio"], 16.0, places=6)
        self.assertIsNone(res["typed_rows"][1]["n_p_ratio"])
        self.assertEqual(res["cleaned_rows"][1]["n_p_ratio"], "")

    def test_derive_bins_ocean_depth_zones(self) -> None:
        cols = ["depth_m"]
        rows = [{"depth_m": "50"}, {"depth_m": "450"}, {"depth_m": "2500"}, {"depth_m": ""}]
        res = clean_and_build_ledgers(
            cols,
            rows,
            derive_specs=[
                {
                    "name": "depth_zone",
                    "kind": "bins",
                    "source": "depth_m",
                    "edges": [0, 200, 1000, 4000],
                    "labels": ["epipelagic", "mesopelagic", "bathypelagic"],
                }
            ],
        )
        self.assertEqual(res["roles"]["depth_zone"], "categorical")
        self.assertEqual([r["depth_zone"] for r in res["cleaned_rows"]], ["epipelagic", "mesopelagic", "bathypelagic", ""])

    def test_ast_derive_rejects_imports_and_dunders(self) -> None:
        for bad in (
            "__import__('os').listdir('.')",
            "eval('1+1')",
            "exec('x=1')",
            "__builtins__",
            "oxygen.__class__",
        ):
            with self.assertRaises(DeriveSecurityError):
                validate_ast_expression(bad, {"oxygen"})

    def test_ast_derive_rejects_lambdas_comprehensions_and_unknown_vars(self) -> None:
        for bad in (
            "(lambda a: a + 1)(oxygen)",
            "[x for x in [1, 2, 3]]",
            "unknown_col + 1",
            "abs(x=oxygen)",
        ):
            with self.assertRaises(DeriveSecurityError):
                validate_ast_expression(bad, {"oxygen"})

    def test_ast_derive_rejects_huge_exponent_dos(self) -> None:
        cols = ["oxygen"]
        rows = [{"oxygen": "2.0"}]
        with self.assertRaises(DeriveSecurityError):
            clean_and_build_ledgers(cols, rows, derive_specs=[{"name": "boom", "kind": "expr", "expr": "oxygen ** 999999"}])

    def test_all_four_ledgers_coexist_cleanly(self) -> None:
        cols = ["o2"]
        rows = [{"o2": "200.0"}, {"o2": "200.0"}, {"o2": "201.0"}, {"o2": "199.0"}, {"o2": "202.0"}, {"o2": "198.0"}, {"o2": ""}, {"o2": "err"}, {"o2": "950.0"}]
        res = clean_and_build_ledgers(cols, rows)
        ledgers = {r["ledger"] for r in res["ledger_rows"]}
        self.assertEqual(ledgers, {"missing", "invalid_numeric", "exact_duplicate_group", "outlier"})


if __name__ == "__main__":
    unittest.main()
