import sys; sys.dont_write_bytecode = True
import csv
import json
import sqlite3
import subprocess
import unittest
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
try:
    import confirm
    import independent
    import inference
    import publish
    import quality
    import roster
    import source_tools
    import workflow
finally:
    sys.path.pop(0)


class Evidence(unittest.TestCase):
    def setUp(self):
        scratch = workflow.scratch()
        root = scratch.__enter__().resolve()
        self.addCleanup(scratch.__exit__, None, None, None)
        self.src, self.work, self.out = [root/name for name in ("src", "work", "out")]
        for p in (self.src, self.work, self.out):
            p.mkdir()
        self.case = {"case_id":"Ni-12", "output_contract":{}}
        publish.save(self.src/"case.json", self.case)
        (self.src/"task.md").write_bytes(b"Compare initial rates for three catalyst classes.")
        data = ["id,metal,rate,temperature,mass,active,before,after"]
        for i in range(36):
            rate = 5+i*.1+(i%4)**2*.025+(.2 if i%2 else 0)
            success = int(i%12 < 7-i//12)
            data.append(f"R{i:02},{i//12+1},{rate},{310+i},{1+i%5},{success},{i/10},{i/10+.1+i%4/10}")
        (self.src/"catalysts.csv").write_bytes(("\n".join(data)+"\n").encode())
        self.args = SimpleNamespace(i=self.src, w=self.work, o=self.out)
        self.plan = dict(tables=[dict(tag="c", file="catalysts.csv", key="id")],
                         column_roles={"metal":"categorical_coded", "temperature":"numeric", "id":"identifier"},
                         analyses=[])

    def cli(self, script, *flags):
        run = subprocess.run([sys.executable, "-B", ROOT/"scripts"/script, "-i", self.src,
                              "-o", self.out, "-w", self.work, *flags], capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        return roster.read_json(self.out/"result.json")

    def test_one_spec_runs_every_method_and_recomputes(self):
        cases = [dict(type="describe", outcome="rate")]
        for method in ("welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal", "auto"):
            levels = ["1", "2"] if method in ("welch_t", "student_t", "mann_whitney") else ["1", "2", "3"]
            cases.append(dict(type="group_compare", method=method, group="metal", outcome="rate", levels=levels))
        for method in ("paired_t", "wilcoxon", "auto"):
            cases.append(dict(type="paired_compare", method=method, subject="id", before="before", after="after"))
        for method in ("pearson", "spearman", "auto"):
            cases.append(dict(type="correlation", method=method, x="temperature", y="rate"))
        cases += [dict(type="categorical", method="chi_square", group="metal", outcome="active"),
                  dict(type="categorical", method="fisher", group="metal", outcome="active", levels=["1","2"]),
                  dict(type="ols", predictors=["temperature", "mass"], outcome="rate")]
        self.plan["analyses"] = [dict(q, analysis_id="fit"+str(i)) for i,q in enumerate(cases)]
        baseline = roster.snapshot(self.src)
        publish.produce(self.args, self.case, self.plan, baseline)
        confirm.inspect(self.args, self.case, self.plan, baseline)
        run = roster.read_json(self.out/"analysis_evidence.json")
        fits = run["analyses"]
        self.assertEqual(len(fits), len(cases))
        self.assertIn("eta_squared", fits["fit5"])
        self.assertIn("p_holm", fits["fit12"])
        self.assertEqual(fits["fit14"]["df"], 2)
        self.assertTrue(0 < fits["fit14"]["cramers_v"] < 1)
        self.assertIn("breusch_pagan", fits["fit16"]["assumptions"])
        self.assertIn("sensitivity", fits["fit7"])
        for name in ("posthoc.csv", "row_quality.csv", "raw_snapshot.csv", "cleaned.csv",
                     "descriptives.csv", "assumptions.json", "figures/fit14.svg"):
            self.assertTrue((self.out/name).stat().st_size, name)
        fits["fit14"]["cramers_v"] += .1
        with self.assertRaisesRegex(ValueError, "Independent"):
            independent.verify(self.src, self.plan, run, baseline)

    def test_exploratory_runs_without_plan_and_replays(self):
        self.assertEqual(self.cli("publish.py")["status"], "completed")
        run = roster.read_json(self.out/"metrics.json")
        self.assertEqual(run["analysis_mode"], "exploratory")
        self.assertTrue(any("p_holm" in q for q in run["analyses"].values()))
        self.assertIn("Exploratory", (self.out/"report.md").read_text(encoding="utf-8"))
        self.assertEqual(self.cli("confirm.py")["status"], "completed")
        self.src.joinpath("catalysts.csv").write_bytes(b"id,metal\nA,Ni\nB,Co\nC,Ni\n")
        self.assertEqual(self.cli("publish.py")["status"], "completed")
        self.assertTrue((self.out/"figures/availability.svg").is_file())
        self.assertEqual(roster.read_json(self.out/"analysis_evidence.json")["analyses"], {})
        self.assertEqual(self.cli("confirm.py")["status"], "completed")

    def test_undeclared_integer_levels_warn_without_changing_fit(self):
        self.plan["analyses"] = [
            dict(analysis_id="mass_fit", type="ols", predictors=["mass"], outcome="rate"),
            dict(analysis_id="mass_r", type="correlation", method="pearson", x="mass", y="rate")]
        self.case["output_contract"] = {"plot":{"type":"file","value":"figures/mass_fit.svg"}}
        self.plan["delivery"] = {"plot":"figures/mass_fit.svg"}
        publish.save(self.src/"case.json", self.case)
        publish.save(self.work/"study.json", self.plan)
        result = self.cli("publish.py")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual(sum("mass has 5 integer levels" in v for v in result["warnings"]), 2)
        self.assertEqual(self.cli("confirm.py")["status"], "completed")
        recorded = roster.read_json(self.out/"analysis_evidence.json")["analyses"]
        self.plan["column_roles"]["c.mass"] = "numeric"
        tables, _ = roster.assemble(self.src, self.plan)
        updated, _, _, warnings = inference.run(self.plan, roster.population(tables, self.plan))
        self.assertFalse(any("integer levels" in s for s in warnings))
        self.assertEqual(updated["mass_r"]["r"], recorded["mass_r"]["r"])
        self.assertEqual(updated["mass_fit"]["coefficients"], recorded["mass_fit"]["coefficients"])

    def test_four_ledgers_never_drop_or_zero_fill(self):
        (self.src/"catalysts.csv").write_bytes(b"metal,rate\n1,1\n1,2\n1,3\n2,4\n2,5\n2,5\n2,80\n2,NA\n2,bad\n")
        spec = dict(tables=[dict(tag="r",file="catalysts.csv")],analysis_mode="exploratory",
                    column_roles={"rate":"numeric"})
        tables, _ = roster.assemble(self.src, spec)
        files, _, counts = quality.quality(tables, roster.population(tables, spec), spec)
        self.assertEqual(counts, dict(missing_cols=1, invalid_numeric_cols=1, exact_duplicate_group=2, outlier_flags=1))
        self.assertIn("tukey", files["row_quality.csv"])
        self.assertIn("modified_z", files["row_quality.csv"])
        rows = list(csv.reader(files["cleaned.csv"].splitlines()))
        self.assertEqual(len(rows), 10)
        self.assertEqual([r[-1] for r in rows[-2:]], ["", ""])

    def test_read_only_schema_whitelist(self):
        db = self.src/"runs.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, rate REAL)")
            conn.commit()
        before = db.read_bytes()
        for query in ("table_info(runs)", "index_list(runs)", "database_list", "foreign_key_list(runs)", "table_list"):
            self.assertTrue(source_tools.select_rows(db, sql="PRAGMA "+query)[0])
        for query in ("PRAGMA writable_schema=ON", "PRAGMA query_only=OFF", "DROP TABLE runs",
                      "ATTACH ':memory:' AS other", "WITH x AS (SELECT 1) DELETE FROM runs"):
            with self.assertRaises(ValueError):
                source_tools.select_rows(db, sql=query)
        self.assertEqual(db.read_bytes(), before)

    def test_fisher_rejects_three_by_two(self):
        self.plan["analyses"] = [dict(analysis_id="active", type="categorical", method="fisher",
                                      group="metal", outcome="active", event="1")]
        tables, _ = roster.assemble(self.src, self.plan)
        with self.assertRaisesRegex(ValueError, "2 by 2"):
            inference.run(self.plan, roster.population(tables, self.plan))
