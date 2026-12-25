import sys; sys.dont_write_bytecode = True
"""Unit tests covering all 15 statistical methods, CIs, effect sizes, assumptions, and stdlib parity."""

import math
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.stat_methods import (
    brown_forsythe,
    chi2_sf,
    execute_question_with_sensitivity,
    f_sf,
    holm_bonferroni,
    norm_cdf,
    norm_ppf,
    run_anova,
    run_chi_square,
    run_correlation,
    run_describe,
    run_fisher,
    run_kruskal,
    run_mann_whitney,
    run_ols,
    run_paired_t,
    run_student_t,
    run_welch_anova,
    run_welch_t,
    run_wilcoxon,
    shapiro_wilk,
    t_ppf,
    t_two_sided_p,
)


class TestStatMethods(unittest.TestCase):
    def test_pure_python_distributions_accuracy(self) -> None:
        self.assertAlmostEqual(norm_cdf(1.9599639845), 0.975, places=6)
        self.assertAlmostEqual(norm_ppf(0.975), 1.9599639845, places=6)
        self.assertAlmostEqual(t_two_sided_p(2.22813885, 10.0, use_scipy=False), 0.05, places=5)
        self.assertAlmostEqual(t_ppf(0.975, 10.0, use_scipy=False), 2.22813885, places=5)
        self.assertAlmostEqual(f_sf(3.8852938, 2.0, 12.0, use_scipy=False), 0.05, places=5)
        self.assertAlmostEqual(chi2_sf(5.9914645, 2.0, use_scipy=False), 0.05, places=5)

    def test_shapiro_wilk_stdlib_vs_scipy_parity(self) -> None:
        normal_sample = [182.1, 188.4, 191.2, 195.0, 197.8, 200.3, 203.1, 206.5, 210.2, 216.9]
        skewed_sample = [0.05, 0.06, 0.07, 0.08, 0.09, 0.11, 0.14, 0.25, 1.85, 9.40]
        sw_norm_py = shapiro_wilk(normal_sample, use_scipy=False)
        sw_norm_sp = shapiro_wilk(normal_sample, use_scipy=True)
        self.assertGreater(sw_norm_py["p_value"], 0.20)
        self.assertAlmostEqual(sw_norm_py["w"], sw_norm_sp["w"], places=2)
        sw_skew_py = shapiro_wilk(skewed_sample, use_scipy=False)
        self.assertLess(sw_skew_py["p_value"], 0.01)

    def test_brown_forsythe_detects_heteroscedasticity(self) -> None:
        g1 = [199.0, 200.0, 201.0, 199.5, 200.5, 200.2, 199.8, 200.1]
        g2 = [140.0, 175.0, 225.0, 260.0, 150.0, 250.0, 165.0, 235.0]
        bf = brown_forsythe([g1, g2], use_scipy=False)
        self.assertLess(bf["p_value"], 0.01)

    def test_holm_bonferroni_step_down(self) -> None:
        adj = holm_bonferroni([0.005, 0.02, 0.04, 0.20])
        self.assertAlmostEqual(adj[0], 0.02, places=6)
        self.assertAlmostEqual(adj[1], 0.06, places=6)
        self.assertAlmostEqual(adj[2], 0.08, places=6)
        self.assertAlmostEqual(adj[3], 0.20, places=6)

    def test_01_describe(self) -> None:
        rows = [
            {"basin": "Pacific", "o2": 180.0},
            {"basin": "Pacific", "o2": 190.0},
            {"basin": "Pacific", "o2": 200.0},
            {"basin": "Pacific", "o2": None},
            {"basin": "Southern", "o2": 250.0},
            {"basin": "Southern", "o2": 260.0},
            {"basin": "Southern", "o2": 270.0},
        ]
        res = run_describe(rows, "o2", group_col="basin")
        self.assertEqual(res["overall"]["n"], 6)
        self.assertEqual(res["overall"]["n_missing"], 1)
        self.assertAlmostEqual(res["by_group"]["Pacific"]["mean"], 190.0, places=5)
        self.assertEqual(res["assumptions"]["row_independence"], "unverified_from_table_alone")

    def test_02_welch_t(self) -> None:
        x1 = [180.0, 185.0, 190.0, 195.0, 200.0, 188.0, 192.0]
        x2 = [245.0, 252.0, 260.0, 248.0, 255.0, 262.0, 250.0]
        res = run_welch_t(x1, x2, "Pacific", "Southern")
        self.assertLess(res["p_value"], 1e-6)
        self.assertLess(res["ci_95"][1], 0.0)
        self.assertLess(res["effect_size"]["hedges_g"], -5.0)

    def test_03_student_t(self) -> None:
        x1 = [34.10, 34.15, 34.20, 34.18, 34.12, 34.16]
        x2 = [34.65, 34.70, 34.75, 34.72, 34.68, 34.71]
        res = run_student_t(x1, x2, "NP", "SO")
        self.assertEqual(res["df"], 10.0)
        self.assertLess(res["p_value"], 1e-6)
        self.assertIsNotNone(res["effect_size"]["cohens_d"])

    def test_04_mann_whitney_hodges_lehmann_and_rank_biserial(self) -> None:
        x1 = [0.10, 0.12, 0.15, 0.18, 0.21, 0.25, 0.90]
        x2 = [0.60, 0.72, 0.85, 0.95, 1.10, 1.45, 2.20]
        res = run_mann_whitney(x1, x2, "LowChl", "HighChl")
        self.assertLess(res["p_value"], 0.01)
        self.assertLess(res["hodges_lehmann_shift"], 0.0)
        self.assertLess(res["effect_size"]["rank_biserial_r"], -0.5)
        self.assertTrue(any("stochastic dominance" in n for n in res["notes"]))

    def test_05_anova_and_holm_posthoc(self) -> None:
        groups = {
            "Epipelagic": [230.0, 235.0, 228.0, 240.0, 232.0, 236.0],
            "Mesopelagic": [140.0, 145.0, 138.0, 148.0, 142.0, 144.0],
            "Bathypelagic": [175.0, 180.0, 172.0, 178.0, 176.0, 179.0],
        }
        res = run_anova(["Epipelagic", "Mesopelagic", "Bathypelagic"], groups)
        self.assertLess(res["p_value"], 1e-8)
        self.assertGreater(res["effect_size"]["eta_squared"], 0.95)
        self.assertEqual(len(res["posthoc"]), 3)
        self.assertTrue(all(ph["p_holm"] < 0.001 for ph in res["posthoc"]))

    def test_06_welch_anova_heteroscedastic(self) -> None:
        groups = {
            "Z1": [10.0, 10.2, 9.8, 10.1, 9.9, 10.0],
            "Z2": [14.0, 16.5, 11.5, 18.0, 12.0, 15.0],
            "Z3": [22.0, 22.3, 21.8, 22.1, 21.9, 22.2],
        }
        res = run_welch_anova(["Z1", "Z2", "Z3"], groups)
        self.assertLess(res["p_value"], 1e-5)
        self.assertEqual(len(res["posthoc"]), 3)
        self.assertIsNotNone(res["effect_size"]["est_omega_squared"])

    def test_07_kruskal_eta_epsilon_and_posthoc(self) -> None:
        groups = {
            "B1": [0.11, 0.13, 0.14, 0.18, 0.22, 0.95],
            "B2": [0.45, 0.52, 0.58, 0.65, 0.72, 1.80],
            "B3": [1.20, 1.35, 1.50, 1.90, 2.40, 4.10],
        }
        res = run_kruskal(["B1", "B2", "B3"], groups)
        self.assertLess(res["p_value"], 0.005)
        self.assertGreater(res["effect_size"]["eta_squared_h"], 0.5)
        self.assertGreater(res["effect_size"]["epsilon_squared"], 0.5)
        self.assertEqual(len(res["posthoc"]), 3)

    def test_08_paired_t_cohens_dz(self) -> None:
        sensor = [200.0, 210.0, 195.0, 220.0, 205.0, 215.0, 225.0, 190.0]
        winkler = [x + 3.5 + (i % 3) * 0.3 for i, x in enumerate(sensor)]
        res = run_paired_t(winkler, sensor, "winkler", "sensor")
        self.assertEqual(res["df"], 7)
        self.assertLess(res["p_value"], 1e-5)
        self.assertGreater(res["effect_size"]["cohens_dz"], 5.0)

    def test_09_wilcoxon_matched_rank_biserial_and_hl(self) -> None:
        a = [204.0, 213.0, 199.0, 224.0, 209.0, 218.0, 229.0, 194.5, 201.0, 208.0]
        b = [200.0, 210.0, 195.0, 220.0, 205.0, 215.0, 225.0, 190.0, 201.0, 204.0]  # includes 1 zero diff
        res = run_wilcoxon(a, b, "winkler", "ctd")
        self.assertEqual(res["n_nonzero"], 9)
        self.assertLess(res["p_value"], 0.01)
        self.assertAlmostEqual(res["effect_size"]["matched_rank_biserial_r"], 1.0, places=5)
        self.assertGreater(res["hodges_lehmann_pseudomedian"], 3.0)

    def test_10_pearson_fisher_z_and_multi_pair_holm(self) -> None:
        rows = [
            {"o2": 260 - 1.5 * i, "no3": 12 + 0.8 * i + (i % 3) * 0.4, "sal": 34.5 + 0.01 * ((i % 4) - 1.5)}
            for i in range(18)
        ]
        res = run_correlation(rows, [("o2", "no3"), ("o2", "sal")], method="pearson")
        self.assertEqual(res["family_adjustment"], "holm_bonferroni")
        self.assertLess(res["pairs"][0]["r"], -0.95)
        self.assertLess(res["pairs"][0]["p_holm"], 1e-6)
        self.assertIsNotNone(res["pairs"][0]["ci_95"][0])
        self.assertGreaterEqual(res["pairs"][0]["p_holm"], res["pairs"][0]["p_value"])

    def test_11_spearman_fisher_z_and_holm(self) -> None:
        rows = [
            {"depth": float(10 * (i + 1)), "chl": math.exp(-0.18 * i), "omega": 2.4 - 0.08 * i}
            for i in range(15)
        ]
        res = run_correlation(rows, [("depth", "chl"), ("depth", "omega")], method="spearman")
        self.assertAlmostEqual(res["pairs"][0]["r"], -1.0, places=5)
        self.assertLess(res["pairs"][0]["p_holm"], 1e-6)

    def test_12_chi_square_2x2_and_rxc_expected_warning(self) -> None:
        # 2x3 table with strong association
        res_rxc = run_chi_square(["NP", "SO"], ["oxic", "dysoxic", "hypoxic"], [[5, 12, 18], [26, 6, 2]])
        self.assertEqual(res_rxc["shape"], "2x3")
        self.assertEqual(res_rxc["df"], 2)
        self.assertLess(res_rxc["p_value"], 1e-4)
        self.assertGreater(res_rxc["effect_size"]["cramers_v"], 0.4)

        # Sparse 2x2 table triggering expected < 5 warning
        res_sparse = run_chi_square(["Upw", "Strat"], ["Undersat", "Sat"], [[4, 1], [1, 8]])
        self.assertTrue(res_sparse["assumptions"]["expected_cell_counts"]["warning_triggered"])
        self.assertGreater(len(res_sparse["warnings"]), 0)

    def test_13_fisher_exact_conditional_or_and_newcombe_wilson_rd_ci(self) -> None:
        res = run_fisher(["Upwelling", "Stratified"], ["Undersat", "Sat"], [[11, 2], [2, 13]])
        self.assertLess(res["p_value"], 0.001)
        self.assertGreater(res["statistic"], 10.0)
        self.assertGreater(res["conditional_or_ci_95"][0], 2.0)
        rd = res["risk_difference"]
        ci = res["newcombe_wilson_rd_ci_95"]
        self.assertLess(ci[0], rd)
        self.assertGreater(ci[1], rd)
        self.assertGreater(ci[0], 0.0)

    def test_14_ols_hc3_bp_cooks_d_refit_and_reset2(self) -> None:
        rows = []
        for i in range(24):
            x = float(i + 1)
            # Heteroscedastic linear signal
            noise = ((-1) ** i) * (0.2 + 0.18 * x)
            y = 120.0 + 3.2 * x + noise
            rows.append({"nitrate": x, "o2": y, "basin": "A" if i % 2 == 0 else "B"})
        # Inject one extreme influential point to guarantee Cook's D > 4/n
        rows[-1]["nitrate"] = 55.0
        rows[-1]["o2"] = 80.0
        res = run_ols(rows, "o2", ["nitrate", "basin"], {"nitrate": "numeric", "o2": "numeric", "basin": "categorical"})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["coefficients"]), 3)
        self.assertIsNotNone(res["coefficients"][1]["se_hc3"])
        self.assertIsNotNone(res["assumptions"]["breusch_pagan"]["p_value"])
        self.assertTrue(res["influential_refit_sensitivity"]["triggered"])
        self.assertEqual(res["influential_refit_sensitivity"]["status"], "refit_completed")
        self.assertEqual(res["assumptions"]["ramsey_reset_2"]["status"], "ok")

    def test_15_auto_selects_by_assumptions_never_p_hacking(self) -> None:
        # Skewed positive chlorophyll -> Shapiro fails -> auto MUST choose mann_whitney even if welch_t differs
        rows = []
        for v in (0.05, 0.06, 0.07, 0.08, 0.09, 0.10, 0.12, 8.50):
            rows.append({"grp": "NP", "chl": v})
        for v in (0.30, 0.35, 0.40, 0.42, 0.45, 0.48, 0.50, 9.90):
            rows.append({"grp": "SO", "chl": v})
        res = execute_question_with_sensitivity(
            {"id": "q_auto_skew", "method": "auto", "outcome": "chl", "group": "grp"},
            rows,
            {"grp": "categorical", "chl": "numeric"},
            [],
            [],
        )
        self.assertEqual(res["selected_method"], "mann_whitney")
        self.assertEqual(res["selection_policy"], "assumption_driven_never_p_value_driven")
        self.assertIn("welch_t", res["sensitivity"])

    def test_auto_chooses_fisher_for_sparse_2x2(self) -> None:
        rows = (
            [{"upw": "yes", "hyp": "yes"}] * 4
            + [{"upw": "yes", "hyp": "no"}] * 1
            + [{"upw": "no", "hyp": "yes"}] * 1
            + [{"upw": "no", "hyp": "no"}] * 6
        )
        res = execute_question_with_sensitivity(
            {"id": "q_auto_2x2", "method": "auto", "row": "upw", "col": "hyp"},
            rows,
            {"upw": "categorical", "hyp": "categorical"},
            [],
            [],
        )
        self.assertEqual(res["selected_method"], "fisher")
        self.assertIn("chi_square", res["sensitivity"])

    def test_unsupported_model_disclosed_honestly(self) -> None:
        rows = [{"basin": "NP", "o2": 180.0}, {"basin": "SO", "o2": 250.0}]
        res = execute_question_with_sensitivity(
            {"id": "q_lmm", "method": "mixed_effects_lmm", "outcome": "o2", "group": "basin"},
            rows,
            {"basin": "categorical", "o2": "numeric"},
            [],
            [],
        )
        self.assertEqual(res["status"], "unsupported")
        self.assertIn("not implemented", res["disclosure"])

    def test_duplicate_and_outlier_sensitivity_reported(self) -> None:
        rows = [
            {"basin": "NP", "o2": 180.0},
            {"basin": "NP", "o2": 180.0},  # duplicate index 1
            {"basin": "NP", "o2": 185.0},
            {"basin": "NP", "o2": 190.0},
            {"basin": "NP", "o2": 192.0},
            {"basin": "SO", "o2": 245.0},
            {"basin": "SO", "o2": 250.0},
            {"basin": "SO", "o2": 255.0},
            {"basin": "SO", "o2": 260.0},
            {"basin": "SO", "o2": 520.0},  # outlier index 9
        ]
        res = execute_question_with_sensitivity(
            {"id": "q_sens", "method": "welch_t", "outcome": "o2", "group": "basin"},
            rows,
            {"basin": "categorical", "o2": "numeric"},
            duplicate_extra_indices=[1],
            outlier_row_indices=[9],
        )
        self.assertTrue(res["duplicate_sensitivity"]["duplicates_present"])
        self.assertIsNotNone(res["duplicate_sensitivity"]["dedup_p_value"])
        self.assertTrue(res["outlier_sensitivity"]["outliers_present"])
        self.assertIsNotNone(res["outlier_sensitivity"]["no_outlier_p_value"])

    def test_non_significant_guardrail_note_attached(self) -> None:
        rows = [
            {"basin": "NP", "omega": 1.40},
            {"basin": "NP", "omega": 1.50},
            {"basin": "NP", "omega": 1.60},
            {"basin": "NP", "omega": 1.55},
            {"basin": "SO", "omega": 1.42},
            {"basin": "SO", "omega": 1.52},
            {"basin": "SO", "omega": 1.58},
            {"basin": "SO", "omega": 1.49},
        ]
        res = execute_question_with_sensitivity(
            {"id": "q_ns", "method": "welch_t", "outcome": "omega", "group": "basin"},
            rows,
            {"basin": "categorical", "omega": "numeric"},
            [],
            [],
        )
        self.assertGreaterEqual(res["p_value"], 0.05)
        self.assertTrue(any("NOT proof of equivalence" in n for n in res["notes"]))

    def test_pure_stdlib_engine_matches_scipy_on_core_tests(self) -> None:
        x1 = [180.0, 186.0, 191.0, 194.0, 199.0, 187.0]
        x2 = [210.0, 215.0, 222.0, 219.0, 225.0, 214.0]
        w_sp = run_welch_t(x1, x2, use_scipy=True)
        w_py = run_welch_t(x1, x2, use_scipy=False)
        self.assertAlmostEqual(w_sp["p_value"], w_py["p_value"], places=6)
        self.assertAlmostEqual(w_sp["ci_95"][0], w_py["ci_95"][0], places=5)

        mw_sp = run_mann_whitney(x1, x2, use_scipy=True)
        mw_py = run_mann_whitney(x1, x2, use_scipy=False)
        self.assertAlmostEqual(mw_sp["hodges_lehmann_shift"], mw_py["hodges_lehmann_shift"], places=6)
        self.assertLess(mw_py["p_value"], 0.01)


if __name__ == "__main__":
    unittest.main()
