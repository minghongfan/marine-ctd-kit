"""Offline regressions for independent populations, exact tests and complete model diagnostics."""
import csv
import itertools
import math
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
try:
    import confirm
    import figures_render
    import independent
    import inference
    import publish
    import quality
    import roster
    import source_tools
    import workflow
finally:
    sys.path.pop(0)


class StatisticalReplay(unittest.TestCase):
    def setUp(self):
        scratch = workflow.scratch()
        root = scratch.__enter__()
        self.addCleanup(scratch.__exit__, None, None, None)
        self.args = SimpleNamespace(i=root/"input", w=root/"work", o=root/"output")
        for folder in vars(self.args).values():
            folder.mkdir()
        (self.args.i/"task.md").write_bytes(b"Analyze the declared scientific measurements.\n")
        self.table = dict(file="observations.csv", tag="r")

    def source(self, header, rows):
        (self.args.i/self.table["file"]).write_bytes(quality.csv_text(header, rows).encode())

    def publish_checked(self, questions, extra=(), **settings):
        allowed = ["result.json", "metrics.json", "cleaned.csv", "exclusions.json", *extra]
        case = dict(case_id="independent-populations", output_contract={"allowed_files": allowed})
        self.plan = dict(tables=[self.table], analyses=questions, **settings)
        publish.save(self.args.i/"case.json", case)
        publish.save(self.args.w/"study.json", self.plan)
        self.baseline = roster.snapshot(self.args.i)
        result = publish.produce(self.args, case, self.plan, self.baseline)
        checked, _ = confirm.inspect(self.args, case, self.plan, self.baseline)
        self.assertEqual(result, checked)
        self.assertEqual(checked["status"], "completed")
        self.run_data = roster.read_json(self.args.o/"metrics.json")
        return self.run_data["analyses"]

    def cleaned(self):
        with (self.args.o/"cleaned.csv").open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def test_independent_denominators_with_and_without_top_level_outcome(self):
        self.table["key"] = "id"
        self.source(["id", "x", "y"], zip(range(1, 7), [1, 1, 2, 2, 3, 4], [10, 10, 13, 18, 20, ""]))
        questions = [dict(analysis_id=c, type="describe", outcome=c) for c in ("y", "x")]
        for plan in ({}, {"outcome": "y"}):
            with self.subTest(plan=plan):
                estimates = self.publish_checked(questions, **plan)
                for name, n, mean in (("y", 5, 14.2), ("x", 6, 2.1666666666666665)):
                    answer = estimates[name]
                    self.assertEqual((answer["original_n"], answer["n"], answer["groups"]["All"]["mean"]),
                                     (6, n, mean))
                self.assertEqual(self.cleaned()[-1]["y"], "")

    def test_unkeyed_exact_duplicates_remain_independent(self):
        self.source(["group", "x", "y"], zip("AABBCC", [1, 1, 2, 2, 3, 4], [10, 10, 13, 18, 20, 25]))
        out = self.publish_checked([dict(id="avg", method="Describe", value="y")])["avg"]
        self.assertEqual((out["n"], out["groups"]["All"]["mean"]), (6, 16.0))
        self.assertEqual(len(set(out["member_keys"])), 6)
        self.assertEqual(len(self.cleaned()), 6)
        self.assertEqual(self.run_data["quality"]["exact_duplicate_group"], 2)

    def test_spearman_exact_ties_and_asymptotic_boundary(self):
        self.source(["x", "y", "tied"], [(i, i*i, (i+1)//2 if i != 4 else 3) for i in range(1, 6)])
        q = dict(analysis_id="R", type="Spearman", x_col="x", y_col="y")
        results = self.publish_checked([q, dict(id="tied", method="SPEARMAN", x="tied", y="y")])
        r = results["R"]
        self.assertEqual((r["r"], r["p_value"], r["p_method"]), (1., 2/120, "exact_permutation"))
        self.assertEqual((r["requested_method"], r["applied_method"], r["primary_p_value"]),
                         ("spearman", "spearman", 2/120))
        self.assertEqual(results["tied"]["p_value"], 8/120)
        self.source(["x", "y"], [(i, i*i) for i in range(1, 11)])
        results = self.publish_checked([q, dict(q, analysis_id="nine", where=dict(column="x", op="<=", value=9))])
        self.assertEqual(results["R"]["p_method"], "asymptotic_t")
        self.assertEqual(results["nine"]["p_method"], "exact_permutation")
        self.assertEqual(results["nine"]["p_value"], 2/math.factorial(9))
        results["nine"]["p_value"] = results["nine"]["primary_p_value"] = 0.
        with self.assertRaisesRegex(ValueError, "Independent exact"):
            independent.verify(self.args.i, self.plan, self.run_data, self.baseline)

    def test_where_aliases_and_local_failure_isolation(self):
        self.source(["arm", "x", "y", "c"], [(g, i, i*i, 1) for i, g in enumerate("AAAABBBBCCCC", 1)])
        questions = [
            dict(id="welch", kind="Welch_t", group_col="arm", metric="y", levels=["B", "A"]),
            dict(id="groups", method="ANOVA", by="arm", value="x"),
            dict(id="rank", type="Kruskal", by="arm", outcome="y"),
            dict(id="sparse", method="Pearson", x="x", y="y", where=dict(column="x", op="<", value=3)),
            dict(id="constant", kind="correlation", method="spearman", x="x", y="c"),
            dict(id="subset", type="describe", metric="x", where={"arm": "A"})]
        results = self.publish_checked(questions)
        self.assertEqual(results["welch"]["contrast_direction"], "B - A")
        self.assertEqual(results["welch"]["n"], 8)
        self.assertEqual(results["groups"]["n"], 12)
        self.assertEqual(results["rank"]["applied_method"], "kruskal")
        self.assertEqual(results["subset"]["groups"]["All"]["mean"], 2.5)
        for key, n in (("sparse", 2), ("constant", 12)):
            result = results[key]
            self.assertEqual((result["status"], result["n"]), ("not_estimable", n))
            self.assertTrue(result["reason"] and result["warnings"])
            self.assertIsNone(result["primary_p_value"])
            self.assertNotIn(key, self.run_data["figures"])

    def test_illegal_declarations_and_all_unestimable_still_stop(self):
        self.source(["arm", "x", "event"], zip("AABBCC", [1]*6, "010101"))
        ok = dict(id="ok", type="describe", outcome="x")
        failed = dict(id="bad", method="Spearman", x="x", y="event")
        for questions, reason in [
            ([ok, dict(id="f", method="Fisher", group="arm", outcome="event")], "2 by 2"),
            ([ok, dict(failed, method="unknown")], "prespecified"),
            ([ok, dict(failed, x="absent")], "Unknown analysis column"),
            ([failed, dict(failed, id="also_bad")], "No requested analysis is estimable")]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.publish_checked(questions)

    def test_missing_codes_including_unicode_and_extensions(self):
        missing = ["", "NA", "n/a", "Null", "none", "nd", "NaN", "<LOD", "<LOQ", "<ULOQ", ">ULOQ",
                   "未检出", "-999", "−999", "-999.00", "-9.99e2", "WITHHELD"]
        self.source(["y", "x"], zip([*missing, 0, 4], itertools.count(1)))
        results = self.publish_checked([dict(id="avg", method="describe", outcome="y"),
                                        dict(id="other", type="describe", outcome="x")],
                                       missing=["withheld"], column_roles={"y": "numeric"})
        self.assertEqual(results["avg"]["n"], 2)
        self.assertEqual(results["avg"]["groups"]["All"]["mean"], 2.)
        self.assertEqual(results["other"]["n"], len(missing)+2)
        self.assertEqual([r["y"] for r in self.cleaned()[:-2]], [""]*len(missing))

    def test_collinear_ols_and_independent_diagnostics(self):
        def readings():
            for i in range(1, 221):
                x = i/11
                z = 1.4*x+.01*math.sin(i)
                yield x, z, .3+.2*x+1.4*z+.04*math.cos(i)
        self.source(["x", "z", "y"], readings())
        model = self.publish_checked([dict(id="model", type="OLS", predictors=["x", "z"], outcome="y")])["model"]
        self.assertEqual(model["n"], 220)
        self.assertTrue(all(model[k] is not None for k in (
            "r_squared", "adjusted_r_squared", "rmse", "mae", "f_statistic", "f_p_value",
            "vif", "cooks_d", "refit", "reset_2")))
        self.assertAlmostEqual(model["vif"]["x"], 1307399.69202886, delta=.01)
        self.assertGreater(model["vif"]["z"], 1e6)
        self.assertGreater(model["coefficients"]["x"]["hc3_se"], 0)
        self.assertEqual(model["p_value"], model["coefficients"]["x"]["p_value"])
        self.assertEqual(model["model_p_value"], model["f_p_value"])
        self.assertEqual(len(model["cooks_d"]), 220)
        model["vif"]["x"] /= 2
        with self.assertRaisesRegex(ValueError, "Independent statistic"):
            independent.verify(self.args.i, self.plan, self.run_data, self.baseline)

    def test_full_thirteen_feature_exploration_and_heatmap(self):
        names = ["f"+str(i) for i in range(13)]
        self.source([*names, "arm", "visit", "site"],
                    [([math.sin((j+1)*i/17)+i/(j+2) for j in range(13)]
                      + ["ABC"[i%3], "DE"[i%2], "FGH"[(i//3)%3]]) for i in range(1, 37)])
        svg = "figures/correlation_heatmap.svg"
        png = "figures/correlation_heatmap.png"
        results = self.publish_checked([], extra=[svg, png, "descriptives.csv"], analysis_mode="exploratory")
        describe = [v for v in results.values() if v["type"] == "describe"]
        self.assertEqual({d["source_columns"][0] for d in describe}, {"r."+n for n in names})
        corr = [v for v in results.values() if v["type"] == "correlation"]
        self.assertEqual(len(corr), 78)
        self.assertTrue(all(0 <= r["p_value"] <= r["p_bh"] <= r["p_holm"] <= 1 for r in corr))
        self.assertEqual(len([r for r in results.values() if r["type"] == "group_compare"]), 39)
        with (self.args.o/"descriptives.csv").open(encoding="utf-8", newline="") as f:
            self.assertEqual(sum(row["group"] == "all" for row in csv.DictReader(f)), 13)
        tree = ET.parse(self.args.o/svg)
        self.assertEqual(tree.getroot().get("data-analysis-id"), "correlation_heatmap")
        self.assertIn("78 estimable pairs", "".join(tree.getroot().itertext()))
        if figures_render.available():
            self.assertTrue((self.args.o/png).read_bytes().startswith(b"\x89PNG"))
        else:
            self.assertTrue(any("matplotlib" in w.casefold() for w in self.run_data["warnings"]))
