import sys; sys.dont_write_bytecode = True
import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
import subprocess
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


TOOLS = Path(__file__).resolve().parents[1] / "scripts"


def write_rows(path, rows):
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    path.write_bytes(buffer.getvalue().encode("utf-8"))


class AssayLedger(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        scratch = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [scratch / k for k in ("raw", "work", "delivery")]
        self.src.mkdir()
        self.work.mkdir()
        self.table = self.src / "samples.csv"
        self.header = ["batch", "code", "nickel", "temperature", "salt"]
        self.case = {"case_id": "Ni-film-007", "output_contract": {"clean": "string", "conflict": "string"}}
        self.recipe = {
            "table": "samples.csv", "identity": ["batch", "code"],
            "measures": {
                "nickel": {"from": "ug/L", "to": "mg/L", "places": 3},
                "temperature": {"from": "K", "to": "C", "places": 2},
                "salt": {"from": "mol/L", "to": "mmol/L", "places": 2}},
            "bind": {"clean": "values.csv", "conflict": "conflicts.csv"}}
        (self.src / "case.json").write_bytes(json.dumps(self.case).encode())
        (self.src / "task.md").write_bytes(b"Normalize published electrolyte measurements by batch and film.")
        (self.work / "recipe.json").write_bytes(json.dumps(self.recipe).encode())
        write_rows(self.table, [self.header, ["run-A", "0007", "1234.56 ± 1.2", "298.15 ± 0.25", "0.0123451"]])

    def invoke(self, name="normalize", success=True):
        before = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in self.src.iterdir()}
        run = subprocess.run([sys.executable, "-B", TOOLS / (name + ".py"), "-i", self.src,
                              "-w", self.work, "-o", self.out], capture_output=True)
        self.assertEqual(run.returncode == 0, success, run.stderr + run.stdout)
        self.assertEqual(before, {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in self.src.iterdir()})
        result = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(result["case_id"], self.case["case_id"])
        self.assertEqual(result["status"], "completed" if success else "partial")
        self.assertTrue(self.case["output_contract"].keys() <= result.keys())
        if success:
            self.assertEqual({k: result[k] for k in self.recipe["bind"]}, self.recipe["bind"])

    def rows(self, name):
        with (self.out / name).open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_four_quality_ledgers_and_extreme_value_review(self):
        rows = [["run-A", str(i), str(x), "300", "0.01"] for i, x in enumerate((10,11,12,13,14,15,99))]
        rows.extend([["run-A","7","NA","300","0.01"],["run-A","7","9","300","0.01"]])
        write_rows(self.table, [self.header, *rows])
        self.invoke()
        self.assertEqual(self.rows("missing.csv")[0]["record"], "9")
        self.assertEqual(len(self.rows("duplicates.csv")), 6)
        self.assertEqual(len(self.rows("mismatches.csv")), 2)
        flags = self.rows("anomalies.csv")
        self.assertEqual({row["record"] for row in flags}, {"8"})
        self.assertEqual({row["reason"] for row in flags}, {"outside Tukey fences","absolute Modified-Z above 3.5"})
        self.assertEqual(len(self.rows("row_quality.csv")), 11)
        self.invoke("reconcile")
        (self.out/"anomalies.csv").write_bytes(b"omitted extreme value")
        self.invoke("reconcile", success=False)

    def test_help(self):
        for name in ("normalize.py", "reconcile.py"):
            run = subprocess.run([sys.executable, "-B", TOOLS / name, "--help"], capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn(b"usage:", run.stdout)

    def test_exact_conversions_before_rounding(self):
        self.invoke()
        self.invoke("reconcile")
        values = {r["field"]: r for r in self.rows("values.csv")}
        self.assertEqual(set(values), set(self.header[2:]))
        for field, exact, display, unit in (("nickel", "1.23456", "1.235", "mg/L"),
                                            ("temperature", "25.00", "25.00", "C"),
                                            ("salt", "12.3451", "12.35", "mmol/L")):
            row = values[field]
            self.assertEqual(json.loads(row["key"]), ["run-A", "0007"])
            self.assertEqual(row["record"], "2")
            self.assertEqual(Decimal(row["exact"]), Decimal(exact))
            self.assertEqual((row["display"], row["unit"]), (display, unit))
        self.assertEqual(Decimal(values["nickel"]["spread"]), Decimal("0.0012"))
        self.assertEqual(Decimal(values["temperature"]["spread"]), Decimal("0.25"))
        self.assertEqual(values["salt"]["spread"], "")
        self.assertFalse(self.rows("conflicts.csv"))
        self.assertTrue(json.loads((self.out / "summary.json").read_bytes()))

    def test_zero_and_every_exclusion_remain_distinct(self):
        readings = [("0", "zero"), ("0.0", "zero"), ("ND", "nd"), ("<LOD", "lod"), ("<LOQ", "loq"),
                    ("NA", "na"), ("", "blank"), ("-999", "sentinel"), ("-9999", "sentinel"),
                    ("12..7", "malformed"), ("NaN", "malformed"), ("3 ± -1", "malformed")]
        write_rows(self.table, [self.header] + [["B", f"{i:04d}", raw, "300", "0.1"]
                                               for i, (raw, _) in enumerate(readings)])
        self.invoke()
        ledger = self.rows("ledger.csv")
        self.assertEqual(len(ledger), 3 * len(readings))
        self.assertEqual(len({(r["record"], r["field"]) for r in ledger}), len(ledger))
        actual = {int(r["record"]): r for r in ledger if r["field"] == "nickel"}
        for n, (raw, state) in enumerate(readings, 2):
            row = actual[n]
            self.assertEqual((row["raw"], row["state"]), (raw, state))
            if state == "zero":
                self.assertEqual(Decimal(row["exact"]), 0)
                self.assertEqual(row["disposition"], "keep")
            else:
                self.assertEqual((row["exact"], row["spread"], row["display"]), ("", "", ""))
                self.assertEqual(row["disposition"], "exclude")
        self.assertEqual(sum(r["field"] == "nickel" for r in self.rows("values.csv")), 2)

    def test_original_unicode_and_repair_trail(self):
        write_rows(self.table, [self.header, ["A", "００\u200b１７", "３２１．５", "293.15", "0.12"]])
        self.table.write_bytes(b"\xef\xbb\xbf" + self.table.read_bytes().replace(b"batch,", b'"batch",'))
        self.invoke()
        row, = [r for r in self.rows("ledger.csv") if r["field"] == "nickel"]
        self.assertEqual((json.loads(row["key"]), row["raw"]), (["A", "0017"], "３２１．５"))
        self.assertEqual(Decimal(row["exact"]), Decimal("0.3215"))
        trail = (self.out / "repairs.csv").read_text(encoding="utf-8").lower()
        for kind in ("bom", "zwsp", "fullwidth"):
            self.assertIn(kind, trail)

    def test_batch_safe_dedup_and_subprecision_conflict(self):
        write_rows(self.table, [self.header, ["P", "004", "1000.1", "300", "0.02"],
                               ["P", "004", "1000.2", "300", "0.02"],
                               ["Q", "004", "1000.1", "300", "0.02"],
                               ["Q", "004", "1000.1", "300", "0.02"]])
        self.invoke()
        conflicts = self.rows("conflicts.csv")
        self.assertEqual({r["record"] for r in conflicts}, {"2", "3"})
        self.assertEqual({r["field"] for r in conflicts}, {"nickel"})
        self.assertEqual({Decimal(r["exact"]) for r in conflicts}, {Decimal("1.0001"), Decimal("1.0002")})
        kept, = [r for r in self.rows("values.csv") if r["field"] == "nickel"]
        self.assertEqual(json.loads(kept["key"]), ["Q", "004"])
        outcomes = [r["disposition"] for r in self.rows("ledger.csv") if r["field"] == "nickel"]
        self.assertCountEqual(outcomes, ["conflict", "conflict", "keep", "duplicate"])

    def test_reconciliation_rejects_tampering(self):
        self.invoke()
        for name in ("values.csv", "ledger.csv"):
            with self.subTest(file=name):
                path = self.out / name
                original = path.read_bytes()
                self.assertIn(b"1.23456", original)
                path.write_bytes(original.replace(b"1.23456", b"1.23457"))
                self.invoke("reconcile", False)
                path.write_bytes(original)
        self.invoke("reconcile")
        with (self.src / "task.md").open("ab") as task:
            task.write(b"\nNew batch policy.")
        self.invoke("reconcile", False)

    def test_invalid_width_retains_partial_checkpoint(self):
        write_rows(self.table, [self.header, ["A", "0001", "789", "300"]])
        self.invoke(success=False)

    def test_uncertainty_only_conflict_and_excluded_pair(self):
        write_rows(self.table, [self.header, ["B", "007", "1 ± 0.1", "298.15", "ND"],
                                ["B", "007", "1 ± 0.2", "298.150", "0"]])
        self.invoke()
        self.assertEqual(len(self.rows("conflicts.csv")), 4)
        self.assertEqual([r["field"] for r in self.rows("values.csv")], ["temperature"])
        (self.out/"conflicts.csv").write_bytes(b"")
        self.invoke("reconcile", False)

    def test_tsv_precision_and_batch_guard(self):
        self.table = self.src/"measurements.tsv"
        self.table.write_bytes(("\t".join(self.header) + "\nA\t0003\t1.2345678901234567890123456789012"
                                "\t273.15 ± 0.005\t0.000005\n").encode())
        self.recipe["table"] = self.table.name
        plan = self.work/"recipe.json"
        plan.write_bytes(json.dumps(self.recipe).encode())
        self.invoke()
        rows = self.rows("ledger.csv")
        self.assertEqual(rows[0]["exact"], "0.0012345678901234567890123456789012")
        self.assertEqual(rows[1]["spread"], "0.005")
        self.assertEqual(rows[2]["display"], "0.00")
        self.assertEqual(rows[2]["state"], "number")
        self.recipe["identity"] = ["code"]
        plan.write_bytes(json.dumps(self.recipe).encode())
        self.invoke(success=False)

    def test_reject_configuration_and_repair_log_drift(self):
        self.invoke()
        repair = self.out/"repairs.csv"
        repair.write_bytes(repair.read_bytes() + b"unaccounted\n")
        self.invoke("reconcile", False)
        self.recipe["measures"]["salt"]["to"] = "mg/L"
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe).encode())
        self.invoke(success=False)

    def test_utf16_power_prefixes_and_interval_recomputation(self):
        self.recipe["measures"] = {
            "\u7535\u6d41\u6e90，\u7532": dict(places=4, **{"from":"mW", "to":"W"}),
            "power (MW)": dict(places=1, **{"from":"MW", "to":"W"}),
            "\u6e29\u5ea6": dict(places=2, **{"from":"K", "to":"C"})}
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe, ensure_ascii=False).encode("utf-16"))
        data = 'batch,code,\u7535\u6d41\u6e90，\u7532,power (MW),\u6e29\u5ea6\nA,007,5 ± 1,2.01,"[270.15,300.15]"\n'
        self.table.write_bytes(data.encode("utf-16"))
        # Fullwidth punctuation is intentionally repaired in the declared column name too.
        self.recipe["measures"]["\u7535\u6d41\u6e90,\u7532"] = self.recipe["measures"].pop("\u7535\u6d41\u6e90，\u7532")
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe, ensure_ascii=False).encode("utf-16"))
        self.invoke()
        self.invoke("reconcile")
        kept = {r["field"]:r for r in self.rows("values.csv")}
        self.assertEqual(kept["\u6e29\u5ea6"]["exact"], "[-3.00,27.00]")
        self.assertEqual(kept["\u6e29\u5ea6"]["state"], "interval")
        self.assertEqual(Decimal(kept["power (MW)"]["exact"]), 2010000)
        self.assertEqual(kept["\u7535\u6d41\u6e90,\u7532"]["spread"], "0.001")
        self.assertEqual(kept["\u7535\u6d41\u6e90,\u7532"]["exact"], "0.005")
        self.assertIn("BOM", {r["action"] for r in self.rows("repairs.csv")})
        path = self.out/"ledger.csv"
        path.write_bytes(path.read_bytes().replace(b"-3.00", b"-3.10"))
        self.invoke("reconcile", False)

    def test_immutable_sqlite_and_identifier_validation(self):
        db = self.src/"coatings.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE alloys(batch TEXT, code TEXT, nickel TEXT, temperature TEXT, salt TEXT)")
            conn.execute("INSERT INTO alloys VALUES ('A','007','0','280–300',NULL)")
            conn.commit()
        self.recipe.update(table=db.name, relation="alloys")
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe).encode())
        self.invoke()
        self.invoke("reconcile")
        self.assertEqual([r["state"] for r in self.rows("ledger.csv")], ["zero","interval","blank"])
        self.assertEqual(json.loads(self.rows("values.csv")[0]["key"]), ["A", "007"])
        self.recipe.update(relation='alloys"; DELETE FROM alloys')
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe).encode())
        self.invoke(success=False)

    def test_stable_repeat_selection_and_failed_revision_restore(self):
        records = [["A","001","1000.0","300","0"], ["A","001","1000","300.0","0.0"]]
        for rows in (records, records[::-1]):
            write_rows(self.table, [self.header]+rows)
            self.invoke()
            self.assertEqual({r["field"]:r["raw"] for r in self.rows("values.csv")},
                             dict(nickel="1000", temperature="300", salt="0"))
        saved = (self.out/"values.csv").read_bytes()
        self.recipe["bind"]["clean"] = "unproduced.csv"
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe).encode())
        write_rows(self.table, [self.header, ["A","002","42","300","0.1"]])
        self.invoke(success=False)
        self.assertEqual((self.out/"values.csv").read_bytes(), saved)
        status = json.loads((self.out/"result.json").read_bytes())
        self.assertFalse(status["all_present"])
        self.assertIn("values.csv", status["restored"])

    def update_plan(self):
        (self.work/"recipe.json").write_bytes(json.dumps(self.recipe).encode())

    def test_configured_zero_requires_explicit_override(self):
        self.recipe.update(missing_codes=[0, "MISSING"])
        write_rows(self.table, [self.header, ["A", "1", "0", "298", "MISSING"], ["A", "2", "0.0", "310", "0"]])
        self.update_plan()
        self.invoke()
        self.assertEqual([r["state"] for r in self.rows("ledger.csv")],
                         ["zero", "number", "sentinel", "zero", "number", "zero"])
        self.recipe["allow_zero_as_missing"] = True
        self.update_plan()
        self.invoke()
        self.assertEqual([r["state"] for r in self.rows("ledger.csv")].count("sentinel"), 4)
        self.recipe["allow_zero_as_missing"] = "yes"
        self.update_plan()
        self.invoke(success=False)

    def test_left_and_right_censoring_keep_converted_bounds_only(self):
        self.recipe["measures"]["nickel"].update(lod="25", uloq="2500")
        self.update_plan()
        write_rows(self.table, [self.header, ["A", "1", "<LOD", "298", "0"],
                                ["A", "2", ">ULOQ", "bad", ""], ["A", "3", "<15 ug/L", "298", "ND"]])
        self.invoke()
        self.invoke("reconcile")
        clean = self.rows("clean.csv")
        self.assertEqual([Decimal(r["nickel_bound"]) for r in clean], list(map(Decimal, ["0.025","2.5","0.015"])))
        self.assertEqual([r["nickel_operator"] for r in clean], ["<",">","<"])
        self.assertTrue(all(r["nickel"] == "" for r in clean))
        self.assertEqual({r["classification"] for r in self.rows("ledger.csv")},
                         {"zero","measured","missing","invalid","censored"})
        file = self.out/"clean.csv"
        file.write_bytes(file.read_bytes().replace(b"0.025", b"0.050"))
        self.invoke("reconcile", False)

    def test_scientific_glyphs_unit_powers_and_affine_spread(self):
        self.recipe["measures"] = {field:{"from":u, "to":v, "places":8} for field,u,v in
                                   [("heat","mW","W"), ("area","m²","cm²"), ("density","cm⁻²","m⁻²"),
                                    ("temperature","°C","K")]}
        self.update_plan()
        write_rows(self.table, [["batch","code","heat","area","density","temperature"],
                                ["Z","03","1.20×10⁻³ mW","0.25 m²","3 cm⁻²","18 ± 0.2 °C"]])
        self.invoke()
        self.invoke("reconcile")
        row, = self.rows("clean.csv")
        self.assertEqual([Decimal(row[k]) for k in ("heat","area","density","temperature","temperature_spread")],
                         list(map(Decimal,("0.0000012","2500","30000","291.15","0.2"))))
        self.assertIn("notation", {r["action"] for r in self.rows("repairs.csv")})

    def test_ambiguous_dates_and_range_flags_are_advisory(self):
        self.recipe["measures"]["temperature"]["range"] = [0, 20]
        self.update_plan()
        write_rows(self.table, [self.header+["date"], ["A","007","0","310","0.1"," 04/05/2025 "]])
        self.invoke()
        self.assertEqual(self.rows("clean.csv")[0]["date"], " 04/05/2025 ")
        result = json.loads((self.out/"result.json").read_bytes())
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual({s.split()[0] for s in result["warnings"]}, {"AMBIGUOUS_DATE","OUT_OF_RANGE"})

    def test_most_complete_selects_a_whole_row_independent_of_order(self):
        self.recipe.update(dedup="most_complete")
        self.update_plan()
        records = [["A","01","4","298",""], ["A","01","3","301","0.1"], ["A","01","2","299","0.2"]]
        for order in (records, records[::-1]):
            write_rows(self.table, [self.header]+order)
            self.invoke()
            self.assertEqual(len(self.rows("row_lineage.csv")), 3)
            self.assertEqual([row["raw"] for row in self.rows("values.csv")], ["2","299","0.2"])
            self.assertEqual(len({r["selected_record"] for r in self.rows("ledger.csv")}), 1)

    def test_authority_and_hold_never_merge_discordant_cells(self):
        write_rows(self.table, [self.header+["origin"], ["A","01","4","298","","draft"],
                                ["A","01","3","301","0.1","signed"], ["B","02","7","280","0.3","draft"]])
        self.recipe["dedup"] = {"policy":"authority","column":"origin","order":["signed","draft"]}
        self.update_plan()
        self.invoke()
        self.assertEqual([row["record"] for row in self.rows("values.csv")], ["3"]*3+["4"]*3)
        self.recipe["dedup"] = "hold"
        self.update_plan()
        self.invoke()
        self.assertEqual(len(self.rows("conflicts.csv")), 6)
        self.assertEqual([r["record"] for r in self.rows("values.csv")], ["4"]*3)
        self.recipe["dedup"] = "exact"
        self.update_plan()
        self.invoke()
        self.assertEqual(len(self.rows("conflicts.csv")), 6)

    def test_allowlist_reconciliation_and_standalone_replay(self):
        self.invoke()
        target = self.work.parent/"replayed"
        subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.src, "--output", target],
                       capture_output=True, check=True)
        self.assertEqual((target/"clean.csv").read_bytes(), (self.out/"clean.csv").read_bytes())
        self.case["output_contract"]["allowed_files"] = ["result.json","values.csv","/app/output/conflicts.csv"]
        (self.src/"case.json").write_bytes(json.dumps(self.case).encode())
        self.case["output_contract"].pop("allowed_files")
        self.invoke()
        self.invoke("reconcile")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"values.csv","conflicts.csv","result.json"})
        self.assertTrue((self.work/"evidence/report.md").is_file())
        (self.work/"evidence/row_lineage.csv").write_bytes(b"tamper")
        self.invoke("reconcile", False)

    def test_no_valid_measurements_returns_partial(self):
        write_rows(self.table, [self.header, ["A", "01", "bad", "oops", ""]])
        self.invoke(success=False)

    def test_result_only_summary_and_required_file_conflict(self):
        self.recipe["bind"] = {}
        self.update_plan()
        case = {"case_id":self.case["case_id"], "output_contract":{"allowed_files":["result.json"]}}
        (self.src/"case.json").write_bytes(json.dumps(case).encode())
        self.case["output_contract"] = {}
        self.invoke()
        self.invoke("reconcile")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json"})
        self.assertEqual(json.loads((self.out/"result.json").read_bytes())["summary"]["coordinates"], 3)
        case["output_contract"]["required_files"] = ["values.csv"]
        (self.src/"case.json").write_bytes(json.dumps(case).encode())
        self.invoke(success=False)
