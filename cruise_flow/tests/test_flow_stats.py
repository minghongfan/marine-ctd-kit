import sys; sys.dont_write_bytecode = True
"""Tests for Stage 3 dual-track statistics, HC3, Cook's D, and pure-stdlib fallbacks."""

import math
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import flow_stats as fs
from core.io_safety import cleanup_temp_dir, make_temp_dir


class TestFlowStats(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("cmf_test_stats_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_01_holm_bonferroni_monotonicity_and_bounds(self) -> None:
        raw = [0.04, 0.005, 0.02, 0.25]
        adj = fs.holm_bonferroni(raw)
        self.assertAlmostEqual(adj[1], 0.02, places=6)
        self.assertAlmostEqual(adj[2], 0.06, places=6)
        self.assertAlmostEqual(adj[0], 0.08, places=6)
        self.assertAlmostEqual(adj[3], 0.25, places=6)

    def test_02_two_group_dual_track_fields_and_direction(self) -> None:
        kuroshio = [201.0, 205.2, 209.6, 214.1, 198.4, 203.0]
        southern = [328.4, 336.1, 345.0, 354.2, 322.0, 339.5]
        res = fs.two_group_dual_track("Kuroshio", kuroshio, "SouthernOcean", southern)
        self.assertLess(res["parametric"]["mean_diff"], -100.0)
        self.assertLess(res["parametric"]["p_value"], 1e-4)
        self.assertLess(res["parametric"]["cohens_d"], -5.0)
        self.assertLess(res["nonparametric"]["p_value"], 0.01)
        self.assertAlmostEqual(res["nonparametric"]["rank_biserial_r"], -1.0, places=5)
        self.assertLess(res["nonparametric"]["hodges_lehmann_shift"], -100.0)

    def test_03_two_group_stdlib_matches_scipy_within_tolerance(self) -> None:
        a = [10.2, 11.4, 12.1, 12.1, 13.0, 14.2, 15.1, 16.0]
        b = [18.5, 19.2, 20.1, 21.0, 21.0, 22.4, 23.1, 24.5]
        res_default = fs.two_group_dual_track("A", a, "B", b)

        orig_has = fs.HAS_SCIPY
        orig_mod = fs._scipy_stats
        try:
            fs.HAS_SCIPY = False
            fs._scipy_stats = None
            res_stdlib = fs.two_group_dual_track("A", a, "B", b)
        finally:
            fs.HAS_SCIPY = orig_has
            fs._scipy_stats = orig_mod

        self.assertAlmostEqual(res_default["parametric"]["t_stat"], res_stdlib["parametric"]["t_stat"], places=8)
        self.assertAlmostEqual(res_default["parametric"]["p_value"], res_stdlib["parametric"]["p_value"], places=6)
        self.assertAlmostEqual(res_default["parametric"]["welch_ci95_low"], res_stdlib["parametric"]["welch_ci95_low"], places=5)
        self.assertAlmostEqual(res_default["nonparametric"]["u_a"], res_stdlib["nonparametric"]["u_a"], places=8)
        self.assertLess(abs(res_default["nonparametric"]["p_value"] - res_stdlib["nonparametric"]["p_value"]), 0.01)

    def test_04_multi_group_anova_welch_kruskal_and_holm_posthoc(self) -> None:
        groups = {
            "Kuroshio": [200.0, 204.0, 208.0, 202.0, 206.0],
            "NorthPacific": [260.0, 266.0, 272.0, 264.0, 268.0],
            "SouthernOcean": [330.0, 338.0, 344.0, 334.0, 342.0],
        }
        res = fs.multi_group_dual_track(groups)
        self.assertEqual(res["k_groups"], 3)
        self.assertGreater(res["parametric"]["oneway_anova"]["eta2"], 0.95)
        self.assertLess(res["parametric"]["welch_anova"]["p_value"], 1e-4)
        self.assertLess(res["nonparametric"]["kruskal_wallis"]["p_value"], 0.005)
        self.assertGreater(res["nonparametric"]["kruskal_wallis"]["epsilon2"], 0.7)
        self.assertEqual(len(res["nonparametric"]["pairwise_posthoc_holm"]), 3)
        for pair in res["nonparametric"]["pairwise_posthoc_holm"]:
            self.assertIn("mwu_p_holm", pair)
            self.assertIn("welch_p_holm", pair)

    def test_05_multi_group_stdlib_matches_scipy(self) -> None:
        groups = {
            "G1": [10.0, 12.0, 11.5, 13.0, 10.5],
            "G2": [14.0, 15.5, 16.0, 14.5, 15.0],
            "G3": [21.0, 22.5, 20.5, 23.0, 21.5],
        }
        res_default = fs.multi_group_dual_track(groups)
        orig_has, orig_mod = fs.HAS_SCIPY, fs._scipy_stats
        try:
            fs.HAS_SCIPY = False
            fs._scipy_stats = None
            res_stdlib = fs.multi_group_dual_track(groups)
        finally:
            fs.HAS_SCIPY, fs._scipy_stats = orig_has, orig_mod

        self.assertAlmostEqual(
            res_default["parametric"]["oneway_anova"]["p_value"],
            res_stdlib["parametric"]["oneway_anova"]["p_value"],
            places=6,
        )
        self.assertAlmostEqual(
            res_default["nonparametric"]["kruskal_wallis"]["p_value"],
            res_stdlib["nonparametric"]["kruskal_wallis"]["p_value"],
            places=6,
        )

    def test_06_correlation_dual_track_fisher_z_and_holm(self) -> None:
        xs = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        ys_strong = [2.1, 3.9, 6.2, 8.0, 9.8, 12.1, 14.2, 15.8, 18.1, 20.0]
        ys_noise = [5.0, 2.0, 8.0, 1.0, 9.0, 3.0, 7.0, 4.0, 6.0, 5.5]
        res = fs.correlation_suite_dual_track([
            ("temp", "o2", xs, ys_strong),
            ("temp", "noise", xs, ys_noise),
        ])
        self.assertEqual(len(res), 2)
        self.assertGreater(res[0]["pearson"]["r"], 0.99)
        self.assertGreater(res[0]["spearman"]["rho"], 0.99)
        self.assertLess(res[0]["pearson"]["ci95_low"], res[0]["pearson"]["r"])
        self.assertGreater(res[0]["pearson"]["ci95_high"], res[0]["pearson"]["r"])
        self.assertGreaterEqual(res[0]["pearson"]["p_holm"], res[0]["pearson"]["p_raw"])

    def test_07_ols_hc3_and_breusch_pagan_on_heteroscedastic_data(self) -> None:
        # Exact linear signal + increasing variance with x to inflate HC3 SE relative to classical SE.
        xs = [[float(i)] for i in range(1, 25)]
        errs = [((-1) ** i) * (0.05 * (i ** 2)) for i in range(1, 25)]
        ys = [50.0 - 2.0 * xs[i][0] + errs[i] for i in range(24)]
        ids = ["R%04d" % (i + 1) for i in range(24)]
        res = fs.ols_hc3_regression_with_sensitivity(xs, ys, ["temp_c"], "o2", ids)
        slope_obj = res["coefficients"][1]
        self.assertAlmostEqual(slope_obj["estimate"], -2.0, delta=0.5)
        self.assertGreater(slope_obj["se_hc3"], slope_obj["se_classical"])
        self.assertLess(res["diagnostics"]["breusch_pagan"]["p_value"], 0.05)
        self.assertTrue(res["diagnostics"]["breusch_pagan"]["heteroscedastic_at_0_05"])

    def test_08_cooks_d_detects_influential_point_and_refits(self) -> None:
        xs = [[float(i)] for i in range(1, 16)]
        ys = [100.0 + 3.0 * float(i) + (0.2 if i % 2 else -0.2) for i in range(1, 16)]
        # Inject strong high-leverage influential point at last row.
        xs.append([35.0])
        ys.append(80.0)
        ids = ["R%04d" % (i + 1) for i in range(16)]
        res = fs.ols_hc3_regression_with_sensitivity(xs, ys, ["salinity"], "alkalinity", ids)
        cd = res["diagnostics"]["cooks_distance"]
        self.assertGreater(cd["influential_count"], 0)
        self.assertIn("R0016", res["cooks_d_sensitivity_refit"]["excluded_row_ids"])
        self.assertTrue(res["cooks_d_sensitivity_refit"]["performed"])
        self.assertAlmostEqual(res["cooks_d_sensitivity_refit"]["refit_primary_slope"], 3.0, delta=0.1)

    def test_09_shapiro_stdlib_fallback_runs_cleanly(self) -> None:
        residuals = [-1.4, -0.9, -0.5, -0.2, 0.0, 0.1, 0.4, 0.7, 1.0, 1.3]
        orig_has, orig_mod = fs.HAS_SCIPY, fs._scipy_stats
        try:
            fs.HAS_SCIPY = False
            fs._scipy_stats = None
            sh = fs._shapiro_residual_check(residuals)
        finally:
            fs.HAS_SCIPY, fs._scipy_stats = orig_has, orig_mod
        self.assertEqual(sh["backend"], "stdlib_shapiro_francia")
        self.assertGreater(sh["w_stat"], 0.9)
        self.assertGreater(sh["p_value"], 0.05)

    def test_10_t_ppf_and_f_sf_and_chi2_sf_stdlib_accuracy(self) -> None:
        orig_has, orig_mod = fs.HAS_SCIPY, fs._scipy_stats
        try:
            fs.HAS_SCIPY = False
            fs._scipy_stats = None
            t975_10 = fs.t_ppf(0.975, 10.0)
            p_t = fs.t_two_sided_p(t975_10, 10.0)
            p_f = fs.f_sf(4.0, 2.0, 20.0)
            p_c = fs.chi2_sf(5.99146, 2.0)
        finally:
            fs.HAS_SCIPY, fs._scipy_stats = orig_has, orig_mod
        self.assertAlmostEqual(t975_10, 2.228139, places=4)
        self.assertAlmostEqual(p_t, 0.05, places=5)
        self.assertAlmostEqual(p_f, 0.03454, places=3)
        self.assertAlmostEqual(p_c, 0.05, places=4)

    def test_11_format_metric_value_formats(self) -> None:
        self.assertEqual(fs.format_metric_value(12, "int"), "12")
        self.assertEqual(fs.format_metric_value(1.23456, "float"), "1.2346")
        self.assertEqual(fs.format_metric_value(0.000012, "p"), "1.200e-05")
        self.assertEqual(fs.format_metric_value(0.0421, "p"), "0.0421")
        self.assertEqual(fs.format_metric_value(12.345, "pct"), "12.35%")
        self.assertEqual(fs.format_metric_value(None, "float"), "NA")

    def test_12_stage3_orchestrator_emits_registry_and_sensitivity(self) -> None:
        cleaned = []
        quality = []
        basins = ["Kuroshio", "NorthPacific", "SouthernOcean"]
        base_o2 = {"Kuroshio": 200.0, "NorthPacific": 265.0, "SouthernOcean": 335.0}
        base_t = {"Kuroshio": 21.0, "NorthPacific": 10.0, "SouthernOcean": 2.0}
        rid = 1
        for b in basins:
            for k in range(6):
                temp = base_t[b] - 0.4 * k
                o2 = base_o2[b] + 2.5 * k
                cleaned.append({
                    "row_id": "R%04d" % rid,
                    "basin": b,
                    "temp_c": "%.2f" % temp,
                    "o2": "%.2f" % o2,
                })
                quality.append({
                    "row_id": "R%04d" % rid,
                    "is_duplicate_extra": "true" if rid == 2 else "false",
                    "outlier_cols": "o2" if rid == 18 else "",
                })
                rid += 1

        stats_sum, reg = fs.run_stage3_dual_track_stats(
            cleaned_rows=cleaned,
            quality_rows=quality,
            analysis_spec={
                "group_column": "basin",
                "outcome_column": "o2",
                "regression_predictors": ["temp_c"],
                "two_group_pair": ["Kuroshio", "SouthernOcean"],
                "correlation_pairs": [["temp_c", "o2"]],
            },
            cleaning_summary={
                "cleaned_csv_sha256": "a" * 64,
                "ledgers": {
                    "missing": {"cells": 0, "rows": 0},
                    "invalid_numeric": {"cells": 0, "rows": 0},
                    "exact_duplicate_group": {"groups": 1, "extra_rows": 1},
                    "outlier": {"cells": 1, "rows": 1},
                },
                "total_true_zero_cells": 0,
            },
            join_audit={"steps": [{"observed_cardinality": "m:1"}]},
            out_dir=self.tmp / "s3",
        )
        self.assertTrue((self.tmp / "s3" / "stats_summary.json").exists())
        self.assertTrue((self.tmp / "s3" / "metrics_registry.json").exists())
        self.assertIn("reg_slope_se_hc3", reg["metrics"])
        self.assertIn("twogroup_rank_biserial_r", reg["metrics"])
        self.assertIn("multigroup_kw_h", reg["metrics"])
        self.assertIn("dedup_exact", stats_sum["sensitivity"])
        self.assertIn("no_outliers", stats_sum["sensitivity"])


if __name__ == "__main__":
    unittest.main()
