"""Offline integration tests for source reconciliation and ordered selection."""
import csv
import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
try:
    import roster
    import source_tools
    import workflow
finally:
    sys.path.pop(0)


class SelectionUpgrade(unittest.TestCase):
    def setUp(self):
        scope = workflow.scratch()
        base = scope.__enter__().resolve()
        self.addCleanup(scope.__exit__, None, None, None)
        self.src, self.work, self.out = [base/name for name in ("input", "work", "output")]
        for folder in (self.src, self.work, self.out):
            folder.mkdir()
        allowed = ["report.md", "metrics.json", "analysis_evidence.json", "delivery_check.json",
                   "exclusions.csv", "exclusions.json", "cleaned.csv", "row_quality.csv", "raw_snapshot.csv"]
        workflow.save(self.src/"case.json", dict(case_id="select-06", output_contract=dict(allowed_files=allowed)))
        (self.src/"task.md").write_bytes(b"Estimate the mean from observations and verify against the archive.\n")
        self.file = self.src/"observations.csv"
        self.file.write_bytes(b"g,x,y\nA,1,10\nA,1,10\nB,2,13\nB,2,18\nC,3,20\nC,4,25\n")
        self.database = self.src/"mirror.sqlite"
        self.sql("CREATE TABLE t(g TEXT,x REAL,y REAL)",
                 "INSERT INTO t VALUES ('A',1,10),('A',1,10),('B',2,13),('B',2,18),('C',3,20),('C',4,25)")
        self.plan = dict(tables=[dict(tag="data", file=self.file.name)],
                         analyses=[dict(analysis_id="avg", type="describe", outcome="y"),
                                   dict(analysis_id="groups", type="describe", group="g", outcome="y")])

    def sql(self, *queries):
        with closing(sqlite3.connect(self.database)) as db:
            for query in queries:
                db.execute(query)
            db.commit()

    def load(self, name):
        return json.loads((self.out/name).read_bytes())

    def csv(self, name):
        with (self.out/name).open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    def invoke(self, expected=0, script="publish"):
        if script == "publish":
            workflow.save(self.work/"study.json", self.plan)
        before = roster.snapshot(self.src)
        proc = subprocess.run([sys.executable, "-B", ROOT/"scripts"/(script+".py"),
                               "-i", self.src, "-w", self.work, "-o", self.out], capture_output=True)
        self.assertEqual(roster.snapshot(self.src), before)
        result = self.load("result.json")
        self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr, result.get("uncertainty")))
        self.assertEqual(result["status"], "completed" if expected == 0 else "partial")
        self.assertIs(result["contract_valid"], expected == 0)
        if script == "publish":
            self.assertIs(result["metrics_reconciled"], expected == 0)
            for file in ("metrics.json", "analysis_evidence.json"):
                evidence = self.load(file)
                self.assertEqual(evidence["reconciliation_checks"], result["reconciliation_checks"])
                self.assertIs(evidence["metrics_reconciled"], expected == 0)
        return result

    def test_scalar_required_optional_and_tolerance(self):
        check = dict(id="mean", file=self.database.name, sql="SELECT AVG(y) AS m FROM t",
                     compare={"m": "$analyses.avg.groups.All.mean"})
        self.plan["reconcile_checks"] = [check]
        result = self.invoke()
        item, = result["reconciliation_checks"]
        self.assertEqual((item["sql_value"], item["pipeline_value"], item["difference"]), (16, 16, 0))
        self.assertEqual(len(self.csv("cleaned.csv")), 6)
        self.invoke(script="confirm")
        self.sql("UPDATE t SET y=31 WHERE y=25")
        result = self.invoke(2)
        item, = result["reconciliation_checks"]
        self.assertEqual((item["sql_value"], item["pipeline_value"], item["difference"]), (17, 16, 1))
        self.assertEqual(item["status"], "mismatch")
        self.assertTrue(item["required"])
        self.assertFalse(self.load("delivery_check.json")["ok"])
        self.assertEqual(self.load("metrics.json")["analyses"]["groups"]["groups"]["A"]["mean"], 10)
        for output in ((self.out/"report.md").read_text(encoding="utf-8"), " ".join(result["uncertainty"])):
            for fragment in ("mirror.sqlite", "1.0", item["next_step"], item["affected"]):
                self.assertIn(fragment, output)
        check.update(required=False)
        self.assertIn("mirror.sqlite", str(self.invoke()["warnings"]))
        check.update(required=True, rel_tol=0, abs_tol=1.0)
        self.assertEqual(self.invoke()["reconciliation_checks"][0]["status"], "match")

    def test_group_batch_detects_one_deviation_and_missing_group(self):
        check = dict(id="grouped", file=self.database.name, group_column="label",
                     sql="SELECT g AS label, AVG(y) AS m, COUNT(*) AS n FROM t GROUP BY g",
                     compare={"m": "analyses.groups.groups.{group}.mean", "n": "$analyses.groups.groups.{group}.n"})
        self.plan["sql_checks"] = [check]
        checks = self.invoke()["reconciliation_checks"]
        self.assertEqual(len(checks), 6)
        self.assertEqual({c["group"] for c in checks}, {"A", "B", "C"})
        self.sql("UPDATE t SET y=31 WHERE y=25")
        diff, = [c for c in self.invoke(2)["reconciliation_checks"] if c["status"] != "match"]
        self.assertEqual((diff["group"], diff["column"], diff["difference"]), ("C", "m", 3.0))
        self.sql("DELETE FROM t WHERE g='C'")
        missing = [c for c in self.invoke(2)["reconciliation_checks"] if c["status"] != "match"]
        self.assertEqual([(c["group"], c["status"]) for c in missing], [("C", "error")]*2)

    def test_query_failure_preserves_estimates(self):
        check = dict(id="missing", file=self.database.name, sql="SELECT AVG(unknown) AS m FROM t",
                     column="m", target="analyses.avg.groups.All.mean")
        self.plan["reconcile_checks"] = [check]
        result = self.invoke(2)
        self.assertEqual(result["reconciliation_checks"][0]["status"], "error")
        self.assertIn("unknown", str(result["uncertainty"]))
        self.assertEqual(self.load("metrics.json")["analyses"]["avg"]["groups"]["All"]["mean"], 16)
        check["required"] = False
        self.assertIn("unknown", str(self.invoke()["warnings"]))

    def test_no_key_mirror_preserves_multiplicity_even_when_means_match(self):
        mirror = dict(file=self.database.name, table="t")
        self.plan["tables"][0]["mirrors"] = [mirror]
        self.assertEqual(self.invoke()["reconciliation_checks"][0]["status"], "match")
        self.sql("UPDATE t SET g='C' WHERE rowid=1", "UPDATE t SET g='A' WHERE rowid=6")
        diff, = self.invoke(2)["reconciliation_checks"]
        self.assertEqual(diff["pipeline_means"], diff["sql_means"])
        self.assertEqual((diff["missing_rows"], diff["extra_rows"]), (2, 2))
        mirror["required"] = False
        self.assertIn("mirror.sqlite", str(self.invoke()["warnings"]))

    def test_join_qc_funnel_and_wide_table_tamper(self):
        self.file.write_bytes(b"id,qc\n1,ok\n2,ok\n3,ok\n4,ok\n5,fail\n6,ok\n")
        (self.src/"right.tsv").write_bytes(b"id\ty\n1\t10\n2\t20\n3\t30\n4\t40\n5\t50\n")
        self.plan = dict(tables=[dict(tag="left", file=self.file.name, key="id"),
                                 dict(tag="right", file="right.tsv", key="id")],
                         qc=[dict(column="left.qc", accept=["ok"])], derive={"half": "right.y / 2"},
                         analyses=[dict(analysis_id="avg", type="describe", outcome="half")])
        self.invoke()
        self.invoke(script="confirm")
        metrics = self.load("metrics.json")
        exclusions = self.load("exclusions.json")
        self.assertEqual(metrics["funnel"], [6, 5, 4])
        self.assertEqual(exclusions["funnel"], [6, 5, 4])
        self.assertEqual(metrics["cleaning_ledger"], exclusions["cleaning_ledger"])
        self.assertEqual([(s["step"], s["removed_ids"]) for s in metrics["cleaning_ledger"]],
                         [("join", ["6"]), ("qc", ["5"])])
        self.assertIn("6 → 5 → 4", (self.out/"report.md").read_text(encoding="utf-8"))
        self.assertEqual(len(self.csv("raw_snapshot.csv")), 6)
        rows = self.csv("cleaned.csv")
        self.assertEqual(len(rows), 4)
        self.assertEqual(set(rows[0]), {"member_key", "left.id", "left.qc", "right.id", "right.y", "half"})
        self.assertEqual([float(r["half"]) for r in rows], [5, 10, 15, 20])
        path = self.out/"cleaned.csv"
        path.write_bytes(path.read_bytes().replace(b",ok,", b",tampered,", 1))
        self.invoke(2, "confirm")

    def test_ordered_cleaning_and_distributions(self):
        self.file.write_bytes(("g,x,y,z,w,qc\nA,1,1,10,1,ok\nA,1,1,10,1,ok\nB,2,2,20,1,ok\n"
                               "B,3,NA,−999,未检出,ok\nC,4,4,40,1,ok\nC,5,100,50,1,ok\nC,6,200,60,1,reject\n").encode())
        self.plan.update(derive={"double": "x * 2"}, cleaning_steps=[
            dict(type="filter", column="qc", op="in", value=["ok"]),
            dict(type="deduplicate", subset=["x", "y"], keep="last"),
            dict(type="impute", columns=["y"], strategy="median"),
            dict(type="impute", columns=["z"], strategy="mean"),
            dict(type="impute", columns=["w"], strategy="constant", value=0),
            dict(type="winsorize", columns=["y"], method="iqr"),
            dict(type="winsorize", columns=["z"], method="quantile", quantiles=[.25, .75]),
            dict(type="bin", column="y", thresholds=[2, 4], labels=["low", "mid", "high"], output="band")])
        self.invoke()
        self.invoke(script="confirm")
        rows = self.csv("cleaned.csv")
        self.assertEqual([float(r["y"]) for r in rows], [1, 2, 3, 4, 7])
        self.assertEqual([float(r["z"]) for r in rows], [20, 20, 30, 40, 40])
        self.assertEqual([r["band"] for r in rows], ["low", "mid", "mid", "high", "high"])
        self.assertEqual([rows[2]["imputed_"+f] for f in "yzw"], ["1"]*3)
        self.assertEqual(float(rows[2]["w"]), 0)
        self.assertEqual(float(rows[2]["double"]), 6)
        self.assertEqual(rows[0]["member_key"], "row-000000002")
        metrics = self.load("metrics.json")
        self.assertEqual(metrics["funnel"], [7, 6, 5])
        self.assertEqual(metrics["analyses"]["avg"]["groups"]["All"]["mean"], 3.4)
        ledger = metrics["cleaning_ledger"]
        self.assertEqual(ledger, self.load("analysis_evidence.json")["cleaning_ledger"])
        self.assertEqual(ledger, self.load("exclusions.json")["cleaning_ledger"])
        self.assertEqual([json.loads(r["detail"]) for r in self.csv("exclusions.csv")
                          if r["stage"] == "cleaning_ledger"], ledger)
        self.assertEqual((ledger[3]["before"]["y"]["missing"], ledger[3]["after"]["y"]["missing"]), (1, 0))
        self.assertEqual(ledger[6]["details"]["y"]["upper"], 7.0)
        self.assertEqual(len(ledger[7]["modified_ids"]), 2)

    def test_all_predicates_sentinels_and_duplicate_policies(self):
        for op, target in (("==", 3), ("!=", 2), (">", 2), (">=", 3), ("<", 4), ("<=", 3),
                           ("in", [3, 4]), ("not_in", [4]), ("not_missing", None)):
            rule = dict(column="x", op=op, value=target)
            self.assertTrue(roster.matches({"x": "3"}, rule))
            self.assertFalse(roster.matches({"x": "-999.00"}, rule))
        for token in ("", "NA", "n/A", "NULL", "none", "ND", "NaN", "<LOD", "<loq", "<uloq",
                      ">ULOQ", "未检出", "-999.0", "−999", "-9.99e2", "manual"):
            self.assertTrue(roster.is_missing(token, roster.missing_codes({"missing": ["Manual"]})))
        tables, _ = roster.assemble(self.src, self.plan)
        for keep, n, first in (("first", 5, 1), ("last", 5, 2), ("drop_all", 4, 3)):
            step = dict(type="deduplicate", keep=keep)
            plan = dict(self.plan, cleaning_steps=[step])
            joined, _ = roster.population(tables, plan)
            self.assertEqual(len(joined), n)
            self.assertEqual(next(iter(joined)), f"row-{first:09d}")
            self.assertEqual(joined, roster.population(tables, plan, independent=True)[0])
