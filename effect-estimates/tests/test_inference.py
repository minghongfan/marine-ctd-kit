import sys; sys.dont_write_bytecode = True
import csv
import hashlib
import json
import math
import sqlite3
import statistics
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def dump(path, data):
    path.write_bytes((json.dumps(data, allow_nan=False) + "\n").encode())


class Inference(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        tmp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [tmp/part for part in ("in", "work", "out")]
        self.src.mkdir()
        self.work.mkdir()
        self.table = self.src/"run.csv"
        self.database = self.src/"run.sqlite"
        self.series = [[71.4, 74.2, 78.8, 82.1, 84.6, 85.3, 83.4, 81.2],
                       [66.1, 69.3, 72.1, 73.4, 76.2, 77.7, 76.1, 73.6],
                       [69.8, 73.6, 75.3, 75.2, 78.7, 79.5, 78.1, 75.6]]
        records = [(g, 295.5 + 4*j + g/10, y, int(j < positives))
                   for g, (group, positives) in enumerate(zip(self.series, [6, 2, 5]), 1)
                   for j, y in enumerate(group)]
        with self.table.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["catalyst_id", "temperature", "yield_pct", "success"])
            writer.writerows(records)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE assays(catalyst_id INTEGER, temperature REAL, yield_pct REAL, success INTEGER)")
            db.executemany("INSERT INTO assays VALUES(?,?,?,?)", records)
            db.commit()
        dump(self.src/"case.json", {"case_id": "FE-Ni-19", "output_contract": {"report": "string"}})
        (self.src/"task.md").write_bytes(b"Compare catalyst yields and examine temperature sensitivity.")
        self.design = dict(primary_source="run.csv", mirror="run.sqlite", table="assays", tests=[
            dict(name="pair", method="two", group="catalyst_id", levels=["1", "2"], y="yield_pct"),
            dict(name="many", method="multi", group="catalyst_id", levels=["1", "2", "3"], y="yield_pct"),
            dict(name="binary", method="binary", group="catalyst_id", levels=["1", "2"], y="success", event="1"),
            dict(name="fit", method="ols", x="temperature", y="yield_pct")], bind={"report": "findings.json"})

    def call(self, command="estimate", success=True):
        if command == "estimate":
            dump(self.work/"design.json", self.design)
        source = self.database if self.database.is_file() else self.table
        before = hashlib.sha256(source.read_bytes()).digest()
        result = subprocess.run([sys.executable, "-B", SCRIPTS/(command+".py"),
                                 "-i", self.src, "-w", self.work, "-o", self.out], capture_output=True)
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), before)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        status = json.loads((self.out/"result.json").read_bytes())
        self.assertEqual(status["case_id"], "FE-Ni-19")
        self.assertIn("report", status)
        self.assertEqual(status["status"], "completed" if success else "partial")
        if success:
            self.assertEqual(status["report"], "findings.json")
            return json.loads((self.out/"findings.json").read_bytes())

    def test_effects_diagnostics_and_single_cohort(self):
        results = self.call()
        profile = json.loads((self.out/"columns.json").read_bytes())
        self.assertEqual(profile["rows"], 24)
        self.assertIn("catalyst_id", profile["categorical_candidates"])
        fits = results["analyses"]
        pair, many, event, ols = (fits[k] for k in ("pair", "many", "binary", "fit"))
        self.assertEqual(pair["n"], 16)
        a, b = self.series[:2]
        wins = sum((u > v) - (u < v) for u in a for v in b)
        self.assertAlmostEqual(pair["rank_biserial"], wins / 64)
        deviation = math.sqrt((statistics.variance(a) + statistics.variance(b))/2)
        raw = (statistics.mean(a) - statistics.mean(b)) / deviation
        self.assertAlmostEqual(pair["g"], raw * (1 - 3/55), delta=.002)
        for key in ("g_ci95", "rank_ci95"):
            lo, hi = pair[key]
            self.assertLess(lo, hi)
        self.assertTrue(0 < many["omega2"] < many["eta2"] < 1)
        self.assertAlmostEqual(event["odds_ratio"], 9)
        self.assertAlmostEqual(event["risk_difference"], .5)
        self.assertAlmostEqual(event["fisher_p"], 2*(1+64+784)/math.comb(16, 8))
        self.assertEqual(len(ols["cooks"]), 24)
        self.assertGreater(ols["hc3_se"], 0)
        self.assertIn("refit", ols)
        for p in (ols["reset_p"], pair["welch_p"], pair["rank_p"], many["anova_p"], many["rank_p"]):
            self.assertTrue(0 <= p <= 1)
        self.assertTrue(results["holm"])
        self.assertEqual(self.call("recheck"), results)

    def test_database_primary_and_mismatched_mirror(self):
        self.design.update(primary_source="run.sqlite", mirror="run.csv")
        self.assertEqual(self.call()["analyses"]["pair"]["n"], 16)
        self.table.write_bytes(self.table.read_bytes().replace(b"71.4", b"71.9"))
        self.call("recheck", False)
        self.call(success=False)
        discrepancies = json.loads((self.work/"mismatches.json").read_bytes())
        self.assertEqual({r["source"] for r in discrepancies}, {"run.csv", "run.sqlite"})
        self.assertEqual([r["row"] for r in discrepancies], [1, 1])
        self.out = self.out.parent/"fresh"
        self.call(success=False)
        self.assertEqual(json.loads((self.out/"mismatches.json").read_bytes()), discrepancies)

    def test_audit_ledgers_have_raw_coordinates_and_no_automatic_deletion(self):
        self.database.unlink()
        self.design.pop("mirror")
        self.design["tests"] = self.design["tests"][:1]
        old = self.table.read_bytes()
        self.table.write_bytes(old + old.splitlines(keepends=True)[1] + b"2,300.4,ND,0\n2,301,bad,0\n")
        result = self.call()["analyses"]["pair"]
        self.assertEqual(result["n"], 17)
        self.assertEqual(result["included"][-1], 25)
        get = lambda name: json.loads((self.out/name).read_bytes())
        self.assertEqual(get("missing.json"), [{"row": 26, "field": "yield_pct", "raw": "ND"}])
        self.assertEqual(get("duplicates.json")[0]["first"], 1)
        self.assertTrue(any(x["row"] == 27 and x["field"] == "yield_pct" for x in get("anomalies.json")))
        self.assertEqual(get("mismatches.json"), [])
        prose = (self.out/"interpretation.md").read_text(encoding="utf-8")
        self.assertIn("| Group | N | Mean |", prose)
        self.assertIn("Levene", prose)
        dump(self.out/"duplicates.json", [])
        self.call("recheck", False)

    def test_descriptions_survive_constant_groups_and_absent_libraries(self):
        self.database.unlink()
        self.design.pop("mirror")
        self.design["tests"] = self.design["tests"][:1]
        self.design["tests"][0].update(group="\u50ac\u5316\u5242 (\u7f16\u53f7)", y="\u9009\u62e9\u7387 / %", unit="%")
        self.table.write_bytes("\u50ac\u5316\u5242 (\u7f16\u53f7),\u9009\u62e9\u7387 / %\n1,71\n1,71\n2,80\n2,87\n".encode("utf-8-sig"))
        dump(self.work/"design.json", self.design)
        for isolated in (False, True):
            out = self.out/str(isolated)
            for tool in ("estimate", "recheck"):
                run = subprocess.run([sys.executable, "-B", *(["-S"] if isolated else []), SCRIPTS/(tool+".py"),
                                      "-i", self.src, "-w", self.work, "-o", out], capture_output=True)
                self.assertEqual(run.returncode, 2, run.stderr)
                case = json.loads((out/"result.json").read_bytes())
                self.assertEqual(case["status"], "partial")
                self.assertIn("unavailable" if isolated else "zero variance", case["uncertainty"][0])
                analysis = json.loads((out/"findings.json").read_bytes())["analyses"]["pair"]
                self.assertEqual(analysis["groups"][0]["sd"], 0)
                self.assertEqual(analysis["descriptive_gap"], -12.5)
                self.assertNotIn("welch_p", analysis)

    def test_detect_saved_effect_and_regression_tampering(self):
        original = self.call()
        for model, field in (("pair", "g"), ("fit", "hc3_se")):
            with self.subTest(field=field):
                row = original["analyses"][model]
                previous = row[field]
                row[field] += .1
                dump(self.out/"findings.json", original)
                self.call("recheck", False)
                row[field] = previous

    def test_invalid_declaration_fails_closed(self):
        self.design["tests"][0]["levels"].append("3")
        self.call(success=False)

    def test_audit_only_precedes_freeze_and_modeling(self):
        early = {"primary_source": "run.csv", "table": "assays"}
        dump(self.work/"design.json", early)
        p = subprocess.run([sys.executable, "-B", SCRIPTS/"estimate.py", "-a", "-i", self.src,
                            "-w", self.work, "-o", self.out], capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse((self.out/"findings.json").exists())
        self.assertEqual(json.loads((self.out/"result.json").read_bytes())["status"], "partial")
        self.assertEqual(json.loads((self.out/"columns.json").read_bytes())["mirror"], "run.sqlite")
        self.call()
        declaration = (self.out/"declaration.json").read_bytes()
        self.design["tests"][0]["levels"].reverse()
        self.call(success=False)
        self.assertEqual((self.out/"declaration.json").read_bytes(), declaration)

    def test_adjustment_and_report_drift(self):
        original = self.call()
        text = self.out/"interpretation.md"
        good = text.read_bytes()
        text.write_bytes(good + b"Population effect confirmed.\n")
        self.call("recheck", False)
        text.write_bytes(good)
        original["holm"]["pair.welch_p"] = 0.0
        dump(self.out/"findings.json", original)
        self.call("recheck", False)

    def test_cli_help(self):
        for name in ("estimate.py", "recheck.py"):
            result = subprocess.run([sys.executable, "-B", SCRIPTS/name, "--help"], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"usage:", result.stdout)
