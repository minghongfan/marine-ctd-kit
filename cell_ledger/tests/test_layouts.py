import sys; sys.dont_write_bytecode = True
import csv
import json
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from workflow import scratch
finally:
    sys.path.pop(0)


class Layouts(unittest.TestCase):
    def setUp(self):
        context = scratch()
        root = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.src, self.work, self.out = [root/key for key in ("in", "work", "out")]
        self.src.mkdir()
        self.work.mkdir()

    def run_cli(self, *options, tool="normalize", ok=True):
        before = {p.name:p.read_bytes() for p in self.src.iterdir()}
        proc = subprocess.run([sys.executable, "-B", "-S", SCRIPTS/(tool+".py"),
                               "--input", self.src, "--work", self.work, "--output", self.out, *options],
                              capture_output=True)
        self.assertEqual(before, {p.name:p.read_bytes() for p in self.src.iterdir()})
        status = (self.out/"result.json")
        state = json.loads(status.read_bytes()) if status.exists() else {}
        self.assertEqual(proc.returncode, 0 if ok else 2, (proc.stderr, state))
        return state

    def inspect(self):
        self.run_cli("--inspect")
        self.assertFalse(self.out.exists())
        return (json.loads((self.work/"recipe.starter.json").read_bytes()),
                (self.work/"recipe_digest.md").read_text(encoding="utf-8"))

    def build(self, plan, ok=True):
        case = {"case_id":"assay", "output_contract":["cleaned_csv", "row_lineage", "cell_audit", "summary_csv"]}
        (self.src/"case.json").write_bytes(json.dumps(case).encode())
        (self.work/"recipe.json").write_bytes(json.dumps(plan, ensure_ascii=False).encode())
        state = self.run_cli(ok=ok)
        if ok:
            self.assertTrue(state["all_present"] and state["contract_valid"])
            self.assertEqual(self.run_cli(tool="reconcile")["status"], "completed")
        return state

    def rows(self, name="clean"):
        with (self.out/(name+".csv")).open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def test_empty_and_real_wide_starter(self):
        starter, _ = self.inspect()
        self.assertEqual(starter, {})
        (self.src/"sample.tsv").write_bytes(
            "样品编号\t析氧电流 [mA]\t温度 (K)\n0017\t1.200\t300.00\n".encode("gb18030"))
        starter, digest = self.inspect()
        self.assertEqual(starter["identity"], ["样品编号"])
        self.assertEqual(starter["encoding"], "gb18030")
        self.assertEqual({k:v["from"] for k,v in starter["measures"].items()},
                         {"析氧电流 [mA]":"mA", "温度 (K)":"K"})
        self.assertIn("0017", digest)
        self.assertIn("wide", digest)
        self.build(starter)
        self.assertEqual(self.rows()[0]["析氧电流 [mA]"], "1.200")

    def test_long_units_temperatures_bounds_and_zero(self):
        (self.src/"readings.csv").write_bytes((
            "sample_id,analyte,value,unit\n"
            "01,flux,1.20×10⁻³ mW,mW\n01,temp,18.00 ± 0.20 °C,°C\n"
            '02,temp,"(18.00, 20.00] °C",°C\n02,flux,0.0,W\n'
            "03,flux,<LOD,mW\n04,flux,<LOQ,mW\n05,flux,>ULOQ,mW\n06,flux,ND,mW\n"
            "07,flux,1.00 MW,MW\n08,flux,1.00 W,W\n08,flux,1000 mW,mW\n").encode("utf-16"))
        starter, digest = self.inspect()
        self.assertEqual(starter["identity"], ["sample_id"])
        self.assertIn("long", digest)
        self.assertEqual(starter["units"], {"flux":"mW", "temp":"°C"})
        starter["units"] = {"flux":{"to":"W","lod":"20"}, "temp":"K"}
        result = self.build(starter)
        self.assertTrue(result["warnings"])
        self.assertEqual(result["uncertainty"], [])
        data = {(r["sample_id"],r["analyte"]):r for r in self.rows()}
        self.assertEqual(data["01","flux"]["value"], "0.00000120")
        self.assertEqual(data["01","temp"]["value"], "291.15")
        self.assertEqual(data["01","temp"]["value_spread"], "0.20")
        self.assertEqual(data["02","temp"]["value"], "(291.15,293.15]")
        self.assertEqual(data["02","flux"]["value"], "0.0")
        self.assertEqual(data["03","flux"]["value_bound"], "0.020")
        self.assertEqual(data["07","flux"]["value"], "1000000")
        self.assertEqual(len(self.rows("duplicates")), 2)
        self.assertTrue(all(r["unit"] == ("K" if a == "temp" else "W") for (_, a),r in data.items()))
        self.assertTrue(all(not data[i,"flux"]["value"] for i in ("03", "04", "05", "06")))
        self.assertEqual(self.rows("conflicts"), [])

    def test_sample_keys_and_unknown_units_in_starter(self):
        (self.src/"data.csv").write_bytes(
            "sample_id,catalyst,signal,amount\n0001,Ni,0.008,1.20×10⁻³ mW\n".encode())
        plan, digest = self.inspect()
        self.assertEqual(plan["identity"], ["sample_id","catalyst"])
        self.assertEqual(plan["measures"]["signal"]["from"], "unspecified")
        self.assertEqual(plan["measures"]["amount"]["from"], "mW")
        self.assertIn("unspecified", digest)
        self.build(plan)
        self.assertEqual(self.rows()[0]["signal"], "0.008")

    def test_long_without_unit_column_and_dimension_guard(self):
        (self.src/"m.csv").write_bytes("code,property,reading\n007,area,0.40 m²\n008,density,5 cm⁻²\n".encode())
        plan = dict(source="m.csv", id="code", analyte="property", value="reading",
                    to={"area":"cm²", "density":"m⁻²"}, description="retain leading zeros")
        self.build(plan)
        self.assertEqual([(r["reading"], r["reading_unit"]) for r in self.rows()],
                         [("4000", "cm²"), ("50000", "m⁻²")])
        plan["to"]["area"] = "m⁻²"
        self.assertIn("incompatible units", str(self.build(plan, ok=False)["uncertainty"]))

    def test_aggregate_keeps_denominator_and_repeated_group(self):
        (self.src/"summary.csv").write_bytes(
            b"group,n,mean,sd\nNi,12,300.00,0.25\nNi,5,298.15,0.30\n")
        plan, digest = self.inspect()
        self.assertEqual(plan["grain"], "summary")
        self.assertIn("summary", digest)
        del plan["grain"]
        plan["measures"] = {h:{"from":"K","to":"°C"} for h in ("mean","sd")}
        self.build(plan)
        rows = self.rows("summary")
        self.assertEqual([(r["group"], r["n"], r["mean"], r["sd"]) for r in rows],
                         [("Ni","12","26.85","0.25"), ("Ni","5","25.00","0.30")])
        self.assertEqual(self.rows(), rows)
        self.assertFalse(self.rows("duplicates"))
        self.assertEqual(len(self.rows("row_lineage")), 2)
        self.assertEqual(len(self.rows("ledger")), 4)
        plan = {"file":"summary.csv", "grain":"summary"}
        self.build(plan)
        self.assertEqual(len(self.rows("summary")), 2)

    def test_multiple_files_and_sqlite_require_repaired_headers(self):
        (self.src/"a.csv").write_bytes(" Sample_ID ;wattage (mW)\n0001;1.00\n".encode("utf-16"))
        (self.src/"b.tsv").write_bytes("Sample_ID\twattage (mW)\n0002\t2.00\n".encode())
        with closing(sqlite3.connect(self.src/"lab.db")) as db:
            db.execute('CREATE TABLE "run 交接" ("Sample_ID" TEXT, "wattage (mW)" TEXT)')
            db.execute('INSERT INTO "run 交接" VALUES ("0003", "3.00")')
            db.commit()
        plan, digest = self.inspect()
        self.assertIn("run 交接", digest)
        self.assertEqual(plan["sources"][0]["delimiter"], ";")
        self.assertEqual(plan["sources"][2]["table"], "run 交接")
        plan["measures"]["wattage (mW)"]["to"] = "W"
        self.build(plan)
        self.assertEqual([r["wattage (mW)"] for r in self.rows()], ["0.00100","0.00200","0.00300"])
        for name in ("ledger", "row_lineage"):
            self.assertEqual([(r["source_file"], r["source_record"]) for r in self.rows(name)],
                             [("a.csv","2"), ("b.tsv","2"), ("lab.db","2")])
        self.assertEqual(self.rows("repairs")[0]["source_file"], "a.csv")
        (self.src/"b.tsv").write_bytes(b"Sample_ID\twattage (MW)\n0002\t2.00\n")
        self.assertIn("identical", str(self.build(plan, ok=False)["uncertainty"]))

    def test_invalid_numbers_and_open_endpoints_have_distinct_ledgers(self):
        (self.src/"readings.csv").write_bytes((
            'code,signal\n01,"(1,2)"\n02,"[3,2]"\n03,4 ± -1\n04,5 MW\n'
            '05,1.00e-3 mW\n06,NA\n07,50 mW\n08,"[1,2)"\n09,2 mW ± 0.2 mW\n').encode())
        plan = {"data":"readings.csv", "keys":["code"], "measurements":{
            "signal":{"from":"mW","to":"W","max":"0.04"}}, "duplicate_strategy":"exact", "notes":"source units"}
        self.build(plan)
        self.assertEqual([r["raw"] for r in self.rows("invalid_numeric")], ["[3,2]","4 ± -1","5 MW"])
        self.assertEqual([r["raw"] for r in self.rows("outliers")], ["50 mW"])
        self.assertEqual([r["raw"] for r in self.rows("missing")], ["NA"])
        rows = self.rows()
        self.assertEqual(rows[0]["signal"], "(0.001,0.002)")
        self.assertEqual(rows[4]["signal"], "0.00000100")
        self.assertEqual(rows[7]["signal"], "[0.001,0.002)")
        self.assertEqual(rows[8]["signal_spread"], "0.0002")
        ledger = self.out/"ledger.csv"
        ledger.write_bytes(ledger.read_bytes().replace(b"(0.001,0.002)", b"[0.001,0.002]"))
        self.run_cli(tool="reconcile", ok=False)
