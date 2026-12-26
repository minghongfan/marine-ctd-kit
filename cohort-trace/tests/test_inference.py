import sys; sys.dont_write_bytecode = True
import csv
import json
import math
import sqlite3
import subprocess
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"scripts"), str(ROOT/"samples")]
try:
    import confirm
    import inference
    import publish
    import roster
    import source_tools
    from run_sample import fixture
    from scipy import stats
    import numpy as np
except ImportError as exc:
    raise RuntimeError("Keep local modules together and install NumPy and SciPy") from exc
finally:
    del sys.path[:2]


class Sources(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, _, _ = fixture(temp)
        self.db = self.src/"rates.db"

    def test_sqlite_aggregate_cte_and_immutable_snapshot(self):
        raw = self.db.read_bytes()
        head, rows = source_tools.select_rows(self.db, sql=(
            "WITH r AS (SELECT rate FROM readings WHERE temperature >= 330) "
            "SELECT count(*) AS n, round(avg(rate), 3) AS mean_rate FROM r"))
        self.assertEqual(head, ["n", "mean_rate"])
        self.assertEqual(rows[0][0], 16)
        self.assertEqual(self.db.read_bytes(), raw)
        Path(str(self.db)+"-wal").write_bytes(b"pending")
        with self.assertRaisesRegex(ValueError, "WAL"):
            source_tools.select_rows(self.db, "readings")

    def test_authorizer_denies_mutations_disallowed_functions_and_nested_pragmas(self):
        before = self.db.read_bytes()
        for statement in ("DELETE FROM readings", "PRAGMA user_version=4", "SELECT 1; SELECT 2",
                          "WITH d AS (SELECT 1) DELETE FROM readings", "SELECT randomblob(10)",
                          "SELECT * FROM pragma_table_info('readings')"):
            with self.subTest(sql=statement), self.assertRaises(ValueError):
                source_tools.select_rows(self.db, sql=statement)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(source_tools.authorize(sqlite3.SQLITE_ATTACH, None, None, None, None), sqlite3.SQLITE_DENY)

    def test_arithmetic_binning_zero_divisor_and_ast_boundaries(self):
        rows = [{"run.a": "6", "run.b": "2"}, {"run.a": "3", "run.b": "0"}]
        result = source_tools.derive_rows(rows, {"ratio": "run.a/run.b", "delta": "run.a-run.b",
                                                 "bin_id": "bin(delta, 3, 4)"})
        self.assertEqual([r["ratio"] for r in result], [3, None])
        self.assertEqual([r["bin_id"] for r in result], [2, 1])
        self.assertNotIn("delta", rows[0])
        for formula in ("a[0]", "run.a.__class__", "open('x')", "(lambda x: x)(1)", "sum([1])"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                source_tools.derive_rows(rows, {"test": formula})

    def test_read_only_query_cannot_multiply_specimens(self):
        query = dict(tag="bad", key="id", file="rates.db", sql=(
            "SELECT a.id, b.rate FROM readings a CROSS JOIN readings b"))
        with self.assertRaisesRegex(ValueError, "Duplicate identifier"):
            roster.assemble(self.src, {"sql_queries": [query], "analyses": [{"type": "describe"}]})


class Prespecified(unittest.TestCase):
    def setUp(self):
        self.rows = {}
        for i in range(36):
            self.rows[f"C{i:02d}"] = dict(
                metal=["Ni", "Cu", "Fe"][i//12], mass=str(1+i%5),
                rate=str(4+.3*i+.03*(i%5)**2+(.5 if i%2 else 0)), temperature=str(310+i),
                active="yes" if i%12 < 7-(i//12) else "no")

    def analyze(self, **spec):
        plan = {"analyses": [dict(analysis_id="estimate", **spec)]}
        results, drops, plots, warnings = inference.run(plan, (self.rows, []))
        return results["estimate"], drops["estimate"], plots["estimate"], warnings

    def test_two_group_methods_and_interval_directions(self):
        a, b = [[float(r["rate"]) for r in self.rows.values() if r["metal"] == metal] for metal in ("Cu", "Ni")]
        for method in ("student_t", "welch_t", "mann_whitney"):
            with self.subTest(method=method):
                out, dropped, points, _ = self.analyze(type="group_compare", method=method, outcome="rate",
                                                       group="metal", levels=["Cu", "Ni"])
                ref = (stats.mannwhitneyu(a, b, alternative="two-sided") if method == "mann_whitney"
                       else stats.ttest_ind(a, b, equal_var=method == "student_t"))
                self.assertAlmostEqual(out["p_value"], ref.pvalue)
                self.assertAlmostEqual(out["difference"], np.mean(a)-np.mean(b))
                self.assertEqual((out["n"], len(dropped), len(points)), (24, 12, 24))
                if method != "mann_whitney":
                    self.assertAlmostEqual(out["ci95"][1], out["difference"]+out["ci_half_width"])

    def test_omnibus_holm_families(self):
        for method in ("anova", "welch_anova", "kruskal"):
            with self.subTest(method=method):
                out, _, _, _ = self.analyze(type="group_compare", method=method, group="metal", outcome="rate")
                pairs = sorted(out["post_hoc"], key=lambda r: r["p_value"])
                self.assertEqual(len(pairs), 3)
                self.assertTrue(0 <= out["p_value"] < .001)
                self.assertAlmostEqual(pairs[0]["p_holm"], min(1, 3*pairs[0]["p_value"]))
                self.assertEqual([r["p_holm"] for r in pairs], sorted(r["p_holm"] for r in pairs))
                self.assertTrue(all(r["p_holm"] >= r["p_value"] for r in pairs))

    def test_subject_matching_order_and_marginal_mean(self):
        self.rows = {}
        for i in range(8):
            self.rows[f"b{i}"] = dict(subject=str(i), phase="before", rate=str(10+i))
        for i in reversed(range(7)):
            self.rows[f"a{i}"] = dict(subject=str(i), phase="after", rate=str(12+2*i))
        for method in ("paired_t", "wilcoxon"):
            out, dropped, points, _ = self.analyze(type="paired_compare", method=method, subject="subject",
                                                  group="phase", outcome="rate", levels=["after", "before"])
            self.assertEqual(out["n"], 7)
            self.assertEqual(out["complete_pair_difference"], 5)
            self.assertEqual(out["marginal"]["before"]["n"], 8)
            self.assertEqual([r["id"] for r in dropped], ["b7"])
            self.assertEqual(len(points), 7)
            self.assertEqual(len(out["source_keys"]), 14)
        self.rows["extra"] = dict(self.rows["b3"])
        with self.assertRaisesRegex(ValueError, "Duplicate subject"):
            self.analyze(type="paired_compare", method="paired_t", subject="subject",
                         condition="phase", outcome="rate", levels=["before", "after"])

    def test_wide_pairs_require_a_subject(self):
        for key, row in self.rows.items():
            row["subject"] = key
        self.rows["C00"]["rate"] = ""
        out, dropped, _, _ = self.analyze(type="paired_compare", method="paired_t", subject="subject",
                                          before="rate", after="mass")
        self.assertEqual((out["n"], out["marginal"]["mass"]["n"]), (35, 36))
        self.assertEqual(dropped[0]["reason"], "incomplete_pair")
        with self.assertRaisesRegex(ValueError, "pairing subject"):
            self.analyze(type="paired_compare", method="paired_t", before="rate", after="mass")

    def test_correlation_uses_own_complete_records(self):
        self.rows["C23"]["temperature"] = ""
        for method in ("pearson", "spearman"):
            out, dropped, points, _ = self.analyze(type="correlation", method=method, x="temperature", y="rate")
            self.assertEqual((out["n"], len(points), len(dropped)), (35, 35, 1))
            self.assertNotIn("C23", out["member_keys"])
            self.assertTrue(.9 < out["r"] < 1)
            self.assertLess(out["ci95"][0], out["r"])
        out, _, _, _ = self.analyze(type="describe", outcome="rate")
        self.assertEqual(out["n"], 36)

    def test_hc3_matches_sandwich_and_refit_uses_declared_cutoff(self):
        self.rows["C35"]["rate"] = "40"
        for predictors in (["temperature"], ["temperature", "mass"]):
            result, _, _, _ = self.analyze(type="ols", predictors=predictors, outcome="rate")
            x = np.array([[1, *[float(r[k]) for k in predictors]] for r in self.rows.values()])
            y = np.array([float(r["rate"]) for r in self.rows.values()])
            inv = np.linalg.inv(x.T @ x)
            beta = inv @ x.T @ y
            h = np.diag(x @ inv @ x.T)
            cov = inv @ x.T @ np.diag(((y-x@beta)/(1-h))**2) @ x @ inv
            self.assertAlmostEqual(result["coefficients"]["temperature"]["estimate"], beta[1], places=9)
            self.assertAlmostEqual(result["coefficients"]["temperature"]["se"], math.sqrt(cov[1, 1]), places=9)
            self.assertIn("C35", result["flagged"])
            self.assertEqual(result["refit"]["member_keys"], [k for k,v in result["cooks_d"].items() if v <= 4/36])
            self.assertTrue(0 <= result["reset_2"]["p_value"] <= 1)

    def test_categorical_effects_and_sparse_fallback(self):
        def run(method):
            return self.analyze(type="categorical", method=method, group="metal", levels=["Ni", "Cu"],
                                outcome="active", event="yes")
        out, _, _, _ = run("chi_square")
        self.assertEqual(out["method"], "chi_square")
        self.assertAlmostEqual(out["odds_ratio"], 7*6/(5*6))
        self.assertAlmostEqual(out["risk_difference"], 1/12)
        self.assertAlmostEqual(run("fisher")[0]["p_value"], stats.fisher_exact([[7, 5], [6, 6]])[1])
        for i in range(1, 24):
            self.rows[f"C{i:02d}"]["active"] = "no"
        out, _, _, notes = run("chi_square")
        self.assertEqual(out["method"], "fisher")
        self.assertTrue(out["sparse"])
        self.assertTrue(notes)


class Replay(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.root = temp
        self.src, self.work, self.out = fixture(self.root)
        self.args = SimpleNamespace(i=self.src.resolve(), w=self.work.resolve(), o=self.out.resolve())
        self.case = roster.read_json(self.src/"case.json")
        self.plan = roster.read_json(self.work/"study.json")
        self.plan["sql_queries"].append(dict(name="summary", file="rates.db",
                                            sql="SELECT count(*) AS n FROM readings"))
        self.plan["plots"] = [dict(analysis_id="thermal", file="temperature.svg")]
        self.argv = ["cohort", "-i", str(self.src), "-w", str(self.work), "-o", str(self.out)]

    def invoke(self, build=True, success=True):
        if build:
            publish.save(self.src/"case.json", self.case)
            publish.save(self.work/"study.json", self.plan)
        with patch.object(sys, "argv", self.argv):
            status = roster.cli(lambda: publish.main(build), rewrite=build)
        result = roster.read_json(self.out/"result.json")
        self.assertEqual(status, 0 if success else 2, result)
        self.assertEqual(result["status"], "completed" if success else "partial")
        return result

    def test_default_artifacts_and_standalone_reproduction(self):
        original = self.invoke()
        self.assertEqual(self.invoke(False), original)
        self.assertIn("16", (self.out/"query-summary.csv").read_text(encoding="utf-8"))
        self.assertEqual(len(roster.read_json(self.out/"exclusions.json")["analyses"]["rate"]), 1)
        report = (self.out/"analysis.md").read_text(encoding="utf-8")
        self.assertIn("| Statistic | Estimate |", report)
        self.assertNotIn("{'", report)
        with (self.out/"members.csv").open(encoding="utf-8", newline="") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 30)
        destination = self.root/"replayed"
        subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.src, "--output", destination],
                       check=True, cwd=self.root)
        self.assertEqual((destination/"metrics.json").read_bytes(), (self.out/"metrics.json").read_bytes())

    def test_replay_catches_numbers_and_plot_members_without_audit_file(self):
        self.invoke()
        (self.out/"delivery_check.json").unlink()
        baseline = roster.snapshot(self.src)
        path = self.out/"metrics.json"
        original = path.read_bytes()
        for key in ("p_value", "ci_half_width", "n"):
            changed = json.loads(original)
            changed["analyses"]["rate"][key] += 1
            publish.save(path, changed)
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, key):
                confirm.inspect(self.args, self.case, self.plan, baseline)
        path.write_bytes(original)
        figure = self.out/"temperature.svg"
        tree = ET.parse(figure)
        tree.find(".//{*}circle").set("data-member", "R15")
        tree.write(figure, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Plot membership"):
            confirm.inspect(self.args, self.case, self.plan, baseline)

    def test_allowed_files_only_and_no_primary_design(self):
        for key in ("group", "outcome", "unit"):
            del self.plan[key]
        self.plan["analyses"][0].update(group="run.metal", outcome="specific_rate")
        self.case["output_contract"]["allowed_files"] = ["/app/output/analysis.md", "result.json"]
        result = self.invoke()
        self.assertEqual({p.name for p in self.out.iterdir()}, {"analysis.md", "result.json"})
        self.assertTrue(result["all_present"])
        self.assertEqual(self.invoke(False), result)

    def test_result_only_embeds_auditable_numbers(self):
        self.plan["delivery"] = {}
        self.case["output_contract"] = {"allowed_files": ["result.json"]}
        result = self.invoke()
        self.assertEqual(result["metrics"]["analyses"]["rate"]["n"], 15)
        self.assertEqual([p.name for p in self.out.iterdir()], ["result.json"])
        self.assertEqual(self.invoke(False), result)

    def test_incomplete_contract_exits_two(self):
        self.case["output_contract"]["allowed_files"] = ["result.json"]
        self.invoke(success=False)

    def test_warning_preserves_completion(self):
        self.plan["derive"]["active"] = "1 if test.rate >= 39 else 0"
        self.plan["analyses"].append(dict(analysis_id="binary", type="categorical", method="chi_square",
                                          group="run.metal", outcome="active", event="1.0"))
        result = self.invoke()
        self.assertIn("Fisher", str(result["warnings"]))
        self.assertTrue(result["all_present"])
        self.assertEqual(result["uncertainty"], [])
