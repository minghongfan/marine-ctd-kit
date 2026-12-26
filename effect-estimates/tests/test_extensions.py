import sys; sys.dont_write_bytecode = True
import csv
import itertools
import json
import math
import sqlite3
import subprocess
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing, redirect_stderr
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import estimate as model
    import recheck
    import source_tools
    from scipy import stats
except ImportError as exc:
    raise RuntimeError("Install NumPy and SciPy before running the statistical checks") from exc
finally:
    sys.path.pop(0)


class ExtendedDesign(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        folder = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.root = folder
        self.raw, self.work, self.out = [self.root/s for s in ("in", "work", "out")]
        self.raw.mkdir()
        self.work.mkdir()
        self.inputs = self.raw/"kinetics.csv"
        self.inputs.write_bytes(b"id,batch,rate,initial,area\n"
                                b"1,1,5.4,3.2,2\n2,1,6.1,5.1,1\n3,2,5.8,5.8,3\n"
                                b"4,2,7.4,8.4,3\n5,1,8.6,6.7,4\n6,2,6.3,5.3,2\n7,2,9.6,NA,0\n")
        (self.raw/"task.md").write_bytes(b"Compare the matched rate measurements and specific rates.")
        self.contract = {"report": "file", "coefficient": "number"}
        self.plan = dict(primary_source="kinetics.csv", derive={"specific": "rate / area"},
                         tests=[dict(name=k, method=k, x="rate", y="initial", subject="id")
                                for k in ("paired_t", "wilcoxon", "pearson", "spearman")],
                         bind={"report": "interpretation.md", "coefficient": "$analyses.pearson.r"})

    def run_model(self, create=True, auto=False, code=0):
        if create:
            model.store(self.raw/"case.json", {"case_id": "Ni-rate", "output_contract": self.contract})
            if self.plan is not None:
                model.store(self.work/"design.json", self.plan)
        args = ["estimate" if create else "recheck", "-i", str(self.raw), "-w", str(self.work),
                "-o", str(self.out)] + (["--auto"] if auto else [])
        with patch.object(sys, "argv", args), redirect_stderr(StringIO()):
            actual = model.run(create)
        result = model.read(self.out/"result.json")
        self.assertEqual(actual, code, result)
        self.assertEqual(result["status"], "partial" if code else "completed")
        self.assertEqual(result["all_present"], not code)
        return result

    def test_outlier_screens_preserve_membership_and_audit_rows(self):
        self.inputs.write_bytes(self.inputs.read_bytes().replace(b"9.6,NA", b"87.3,NA"))
        result = self.run_model()
        self.assertTrue(result["warnings"])
        flags = [v for v in model.read(self.out/"anomalies.json") if v["field"] == "rate"]
        self.assertEqual({v["row"] for v in flags}, {7})
        self.assertEqual({v["reason"] for v in flags}, {"outside Tukey fences","absolute Modified-Z above 3.5"})
        for name in ("missing","duplicates","anomalies","mismatches"):
            self.assertIsInstance(model.read(self.out/(name+".json")), list)
        self.assertEqual(model.read(self.out/"columns.json")["rows"], 7)
        self.run_model(False)
        model.store(self.out/"anomalies.json", [])
        self.run_model(False, code=2)

    def test_pair_and_correlation_intervals_and_exact_signed_ranks(self):
        result = self.run_model()
        report = model.read(self.out/"findings.json")
        self.assertEqual(len(report["holm"]), 4)
        a, b = [5.4, 6.1, 5.8, 7.4, 8.6, 6.3], [3.2, 5.1, 5.8, 8.4, 6.7, 5.3]
        values = report["analyses"]
        fit = values["paired_t"]
        self.assertEqual(fit["n"], 6)
        self.assertEqual(fit["exclusions"], [[7, "incomplete pair"]])
        self.assertAlmostEqual(fit["p"], stats.ttest_rel(a, b).pvalue)
        self.assertEqual(values["wilcoxon"]["nonzero"], 5)
        diff = [x-y for x, y in zip(a, b) if x != y]
        ranks = stats.rankdata(list(map(abs, diff)))
        signed = abs(sum(rank*(1 if x > 0 else -1) for rank, x in zip(ranks, diff)))
        all_scores = [abs(sum(k*v for k, v in zip(ranks, signs)))
                      for signs in itertools.product([-1, 1], repeat=len(diff))]
        self.assertAlmostEqual(values["wilcoxon"]["p"], sum(s >= signed for s in all_scores)/len(all_scores))
        for method, fn in (("pearson", stats.pearsonr), ("spearman", stats.spearmanr)):
            r = fn(a, b).statistic
            self.assertAlmostEqual(values[method]["r"], r)
            self.assertAlmostEqual(values[method]["ci95"][1], math.tanh(math.atanh(r)+1.959963984540054/math.sqrt(3)))
        self.assertAlmostEqual(result["coefficient"], values["pearson"]["r"])
        self.assertEqual(self.run_model(False), result)
        self.assertTrue((self.out/"members.csv").read_bytes().startswith(b"analysis,source_rows"))
        self.assertTrue((self.out/"audit.csv").is_file())
        self.assertNotIn("{'", (self.out/"interpretation.md").read_text(encoding="utf8"))
        self.assertEqual(model.read(self.out/"columns.json")["fields"]["specific"]["missing"], 1)
        values["spearman"]["ci95"][0] += .01
        model.store(self.out/"findings.json", report)
        self.run_model(False, code=2)

    def test_review_files_retain_missing_cells_and_reject_alteration(self):
        self.run_model()
        def rows(name):
            with (self.out/name).open(encoding="utf-8", newline="") as stream:
                return list(csv.DictReader(stream))
        self.assertEqual(rows("raw_snapshot.csv")[-1]["initial"], "NA")
        clean = rows("cleaned.csv")[-1]
        self.assertEqual((clean["initial"],clean["area"],clean["specific"]), ("","0",""))
        self.assertIn("initial", rows("row_quality.csv")[-1]["missing_cols"])
        self.assertEqual({int(row["n"]) for row in rows("descriptives.csv")}, {6})
        self.assertEqual(rows("posthoc.csv"), [])
        evidence = model.read(self.out/"analysis_evidence.json")
        self.assertEqual(evidence["case_id"], "Ni-rate")
        self.assertEqual(evidence["analyses"], model.read(self.out/"findings.json")["analyses"])
        for name, target in evidence["figures"].items():
            circles = ET.parse(self.out/target).getroot().findall(".//{*}circle")
            self.assertEqual([json.loads(c.attrib["data-source-rows"])[0] for c in circles],
                             evidence["analyses"][name]["included"])
        for artifact in ("raw_snapshot.csv","cleaned.csv","row_quality.csv","descriptives.csv",
                         "posthoc.csv","assumptions.json","analysis_evidence.json","figures/pearson.svg"):
            with self.subTest(artifact=artifact):
                path = self.out/artifact
                saved = path.read_bytes()
                path.write_bytes(saved+b"altered")
                self.run_model(False, code=2)
                path.write_bytes(saved)
        self.run_model(False)

    def test_low_level_experimental_integers_are_advisory_for_regression_and_correlation(self):
        self.plan["derive"] = {}
        self.plan["tests"] = [dict(name=method, method=method, x="batch", y="rate")
                              for method in ("ols","pearson","spearman")]
        for count in range(2,7):
            self.out = self.root/("fit"+str(count))
            self.inputs.write_bytes(("batch,rate\n"+"".join(
                f"{i%count},{4+(i%count)*.4+(i//count)*.2+(i%3)*.15}\n" for i in range(4*count))).encode())
            result = self.run_model()
            self.assertIn(f"batch has {count} integer levels", str(result["warnings"]))
            self.assertFalse(result["uncertainty"])
            analyses = model.read(self.out/"findings.json")["analyses"]
            self.assertEqual({row["n"] for row in analyses.values()}, {4*count})
            self.assertEqual(result, self.run_model(False))
        self.plan["column_roles"] = {"batch":"numeric"}
        self.out = self.root/"declared"
        self.assertNotIn("batch has", str(self.run_model()["warnings"]))

    def test_three_group_posthoc_holm_and_restricted_svg_delivery(self):
        self.plan = {"primary_source":"kinetics.csv",
                     "tests":[dict(name="batch",method="welch_anova",group="batch",y="rate",levels=list("ABC"))],
                     "bind":{"report":"posthoc.csv","points":"figures/batch.svg"}}
        self.contract = {"report":"file","points":"file",
                         "allowed_files":["result.json","posthoc.csv","figures/batch.svg"]}
        values = {"A":[1.1,2.3,2.9,5.3], "B":[2.2,4.5,4.7,4.9], "C":[6.1,6.3,7.2,8.9]}
        self.inputs.write_bytes(("batch,rate\n"+"".join(
            f"{label},{y}\n" for label, rates in values.items() for y in rates)).encode())
        result = self.run_model()
        self.assertEqual(result, self.run_model(False))
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()},
                         set(self.contract["allowed_files"]))
        with (self.out/"posthoc.csv").open(encoding="utf8", newline="") as stream:
            rows = sorted(csv.DictReader(stream), key=lambda r:float(r["p_value"]))
        self.assertEqual(len(rows),3)
        adjusted = 0.
        for i, record in enumerate(rows):
            a, b = values[record["first"]], values[record["second"]]
            p = stats.ttest_ind(a,b,equal_var=False).pvalue
            adjusted = min(1., max(adjusted,p*(3-i)))
            self.assertAlmostEqual(float(record["p_value"]), p)
            self.assertAlmostEqual(float(record["p_holm"]), adjusted)
        (self.out/"figures/batch.svg").write_bytes(b"<svg/>")
        self.run_model(False, code=2)

    def test_decimal_ties_zero_pairs_and_signed_rank_direction(self):
        fit = model.association(([1.1, 2.1, 3.0, 4.1, 5.0], [1.0, 2.0, 3.1, 4.0, 5.0]), "wilcoxon")
        self.assertEqual(fit["nonzero"], 4)
        self.assertEqual(fit["statistic"], 2.5)
        self.assertEqual(fit["p"], 10/16)
        self.assertAlmostEqual(fit["rank_biserial"], .5)
        zero = model.association(([1., 2., 3.], [1., 2., 3.]), "wilcoxon")
        self.assertNotIn("p", zero)
        self.assertIn("zero", zero["limitation"])

    def test_long_subject_match_and_repeated_phase_guard(self):
        rows = [{"batch": key, "phase": phase, "rate": value}
                for key, phase, value in [("A", "hot", "9.5"), ("B", "cool", "2"), ("B", "hot", "5"),
                                           ("A", "cool", "4"), ("C", "hot", "99")]]
        test = dict(method="paired_t", subject="batch", group="phase", levels=["hot", "cool"], y="rate")
        arrays, selected = model.members(rows, test, [])
        self.assertEqual(selected["included"], [[1, 4], [3, 2]])
        self.assertEqual(selected["exclusions"], [[5, "incomplete pair"]])
        self.assertEqual(model.association(arrays, "paired_t")["difference"], 4.25)
        with self.assertRaisesRegex(ValueError, "Repeated"):
            model.members(rows+[rows[1]], test, [])

    def test_true_duplicate_retention_refit_and_primary_ids(self):
        self.inputs.write_bytes(self.inputs.read_bytes()+b"1,1,5.4,3.2,2\n")
        self.plan.update(tests=self.plan["tests"][2:], duplicate_policy="exact")
        result = self.run_model()
        report = model.read(self.out/"findings.json")
        primary = report["analyses"]["pearson"]
        rerun = report["duplicate_sensitivity"]["analyses"]["pearson"]
        self.assertEqual(primary["included"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(rerun["included"], [1, 2, 3, 4, 5, 6, 8])
        self.assertNotAlmostEqual(primary["r"], rerun["r"])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["uncertainty"], [])

    def test_restricted_allowlist_atomic_bindings_and_tamper(self):
        self.contract = {"allowed_files": ["/app/output/result.json", "interpretation.md"],
                         "required_fields": ["report", "coefficient"]}
        result = self.run_model()
        self.assertNotIn("allowed_files", result)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json", "interpretation.md"})
        self.assertTrue((self.work/"evidence"/"reproduce.py").is_file())
        self.assertEqual(self.run_model(False), result)
        (self.out/"interpretation.md").write_bytes(b"misleading report")
        self.run_model(False, code=2)
        self.work = self.root/"freshwork"
        self.work.mkdir()
        self.out = self.root/"freshout"
        self.plan["bind"]["coefficient"] = "$analyses.pearson.missing"
        result = self.run_model(code=2)
        self.assertIsNone(result["report"])
        self.assertIsNone(result["coefficient"])

    def test_result_only_contract_and_recheck(self):
        self.contract = {"allowed_files": ["result.json"], "properties": {"rho": {"type": "number"}},
                         "required": ["rho"]}
        self.plan["bind"] = {"rho": "$analyses.spearman.r"}
        result = self.run_model()
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json"})
        self.assertEqual(self.run_model(False), result)
        model.store(self.out/"result.json", dict(result, rho=0.))
        self.run_model(False, code=2)

    def test_restricted_replay_proves_adjusted_value_and_embedded_membership(self):
        self.contract = {"allowed_files": ["result.json", "reproduce.py"], "adjusted": "number"}
        self.plan["bind"] = {"adjusted": "$holm.spearman.p"}
        result = self.run_model()
        self.assertEqual(result["adjusted"], result["holm"]["spearman.p"])
        self.assertEqual(self.run_model(False), result)
        fresh = self.root/"reproduced"
        run = subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.raw, "--output", fresh],
                             cwd=self.root, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual({p.name for p in fresh.iterdir()}, {"result.json", "reproduce.py"})
        self.assertEqual(model.read(fresh/"result.json"), result)
        result["analyses"]["paired_t"]["included"].pop()
        model.store(self.out/"result.json", result)
        self.run_model(False, code=2)

    def test_auto_mode_standalone_reproduction_and_no_code_as_measurement(self):
        self.plan = None
        self.contract = {}
        result = self.run_model(auto=True)
        report = model.read(self.out/"findings.json")
        self.assertIn("batch", report["categorical_candidates"])
        self.assertEqual({a["response"] for a in report["analyses"].values()}, {"initial", "rate", "area"})
        self.assertEqual(report["holm"], {})
        self.assertEqual(self.run_model(False), result)
        replay = self.root/"new"
        proc = subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "-i", self.raw, "-o", replay],
                              cwd=self.root, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(model.read(replay/"findings.json"), report)

    def test_sqlite_authorization_aggregate_cte_and_wal_guard(self):
        dbpath = self.raw/"reaction.sqlite"
        with closing(sqlite3.connect(dbpath)) as db:
            db.execute("CREATE TABLE rates(batch TEXT, x REAL)")
            db.executemany("INSERT INTO rates VALUES(?,?)", [("Ni", 2.), ("Ni", 4.), ("Co", 8.)])
            db.commit()
        before = dbpath.read_bytes()
        sql = "WITH runs AS (SELECT * FROM rates) SELECT batch,avg(x) AS mean FROM runs GROUP BY batch ORDER BY batch"
        rows = model.dataset(self.raw, dbpath.name, sql=sql)
        self.assertEqual(rows, [{"batch": "Co", "mean": "8.0"}, {"batch": "Ni", "mean": "3.0"}])
        for query in ("PRAGMA user_version", "DELETE FROM rates", "SELECT random()", "SELECT 1; SELECT 2",
                      "WITH k AS (SELECT x FROM rates) DELETE FROM rates", "SELECT load_extension('x')"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                model.dataset(self.raw, dbpath.name, sql=query)
        self.assertEqual(dbpath.read_bytes(), before)
        Path(str(dbpath)+"-wal").write_bytes(b"pending")
        with self.assertRaisesRegex(ValueError, "WAL"):
            model.dataset(self.raw, dbpath.name, sql=sql)

    def test_derived_bins_and_unsafe_syntax(self):
        rows = [{"rate.x": "4", "area": "2"}, {"rate.x": "1", "area": "0"}]
        result = source_tools.derive_rows(rows, {"rate": "rate.x / area", "tier": "bin(rate, 1, 2, 3)",
                                                 "phase": "'hot' if rate > 1 else 'cool'"})
        self.assertEqual(result[0]["tier"], 2)
        self.assertEqual(result[0]["phase"], "hot")
        self.assertIsNone(result[1]["tier"])
        self.assertNotIn("rate", rows[0])
        for expression in ("area.__class__", "open('x')", "area[0]", "1 if area else sorted([])",
                           "unknown", "(lambda: 1)()"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                source_tools.derive_rows(rows, {"unsafe": expression})

    def test_standard_independent_method_names_and_sparse_guard(self):
        data = [{"group": g, "rate": str(r+offset), "on": str(int(r >= 3))}
                for g, offset in (("A", 0), ("B", 2), ("C", 4)) for r in (1, 2, 3, 5, 9)]
        methods = ["welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal", "chi_square", "fisher"]
        tests = [dict(name=m, method=m, group="group", y="on" if m in ("chi_square", "fisher") else "rate",
                      event="1", levels=list("ABC" if m in ("anova", "welch_anova", "kruskal") else "AB"))
                 for m in methods]
        profile = {"categorical_candidates": [], "fields": {}, "rows": 15, "audit_counts": {"anomalies.json": 0}}
        report = model.infer(data, profile, {"tests": tests})
        self.assertEqual(set(report["holm"]), {m+".p" for m in methods})
        self.assertIn("Sparse", report["analyses"]["chi_square"]["warning"])
        self.assertEqual(report["analyses"]["chi_square"]["p"], report["analyses"]["fisher"]["p"])
