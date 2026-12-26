"""Exercise the two public CLIs with no hard-coded bindings in the recipe."""
import sys; sys.dont_write_bytecode = True
from pathlib import Path
import subprocess
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from workflow import scratch, snapshot, save, read
finally:
    sys.path.pop(0)


class NoBind(unittest.TestCase):
    def setUp(self):
        scope = scratch()
        tmp = scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.src, self.work, self.out = (tmp/name for name in ("inputs", "work", "release"))
        self.src.mkdir()
        self.work.mkdir()
        save(self.src/"task.md", b"Convert the electrode current. Retain all observed dates.\n")
        save(self.src/"run.csv", b"electrode,current,date\n001,0,03/04/2025\n002,40,2025-03-01\n002,40,2025-03-01\n")
        save(self.work/"recipe.json", {
            "table": "run.csv", "identity": ["electrode"],
            "measures": {"current": {"from": "mW", "to": "W", "places": 3, "max": 0.03}}
        })

    def contract(self, value):
        save(self.src/"case.json", {"case_id":"electrode-scan", "output_contract":value})

    def invoke(self, tool="normalize", *flags, rc=0):
        before = snapshot(self.src)
        proc = subprocess.run([sys.executable, "-B", "-S", SCRIPTS/(tool+".py"),
                               "--input", self.src, "--work", self.work, "--output", self.out,
                               *flags], capture_output=True)
        self.assertEqual(before, snapshot(self.src))
        result = read(self.out/"result.json")
        self.assertEqual(proc.returncode, rc, (result.get("uncertainty"), proc.stderr))
        if not rc:
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["contract_valid"] and result["all_present"])
            self.assertEqual(result["uncertainty"], [])
            self.assertIn("AMBIGUOUS_DATE", str(result["warnings"]))
            self.assertIn("OUT_OF_RANGE", str(result["warnings"]))
        return result

    def test_every_alias_without_bind_under_three_schemas(self):
        groups = {
            "clean.csv": ["cleaned_csv", "clean_csv", "cleaned_table", "data_csv"],
            "report.md": ["report", "report_md"], "summary.json": ["summary", "summary_json"],
            "summary.csv": ["summary_csv"],
            "ledger.csv": ["ledger", "ledger_csv", "cell_audit", "cell_audit_csv"],
            **{key+".csv": [key, key+"_csv"] for key in
               ("row_lineage", "duplicates", "conflicts", "missing", "outliers", "invalid_numeric")}}
        paths = {alias:name for name, aliases in groups.items() for alias in aliases}
        for schema in (
                {"required_fields":list(paths), "required_files":list(groups)},
                {key:{"type":"path", "required":True, "value":value} for key,value in paths.items()},
                {"type":"object", "properties":{key:{"type":"string"} for key in paths},
                 "required":list(paths)}):
            with self.subTest(schema=list(schema)[:2]):
                self.contract(schema)
                for script in ("normalize", "reconcile"):
                    result = self.invoke(script)
                    self.assertEqual({key:result[key] for key in paths}, paths)
                    self.assertTrue(all((self.out/name).stat().st_size for name in groups))
                    self.assertIn("DUPLICATE", str(result["warnings"]).upper())

    def test_nested_custom_paths_allowed_files_and_tamper(self):
        names = ["drafts/plate.csv", "review/audit.csv", "notes.md", "result.json"]
        self.contract({
            "cleaned_table":{"type":"path", "required":True, "value":{"path":"/app/output/"+names[0]}},
            "cell_audit":{"type":"file", "filename":names[1]}, "report_md":names[2],
            "allowed_files":names, "required_files":names})
        first = None
        for script in ("normalize", "reconcile", "normalize", "reconcile"):
            result = self.invoke(script)
            self.assertEqual(set(snapshot(self.out)), set(names))
            first = first or snapshot(self.out)
            self.assertEqual(snapshot(self.out), first)
            self.assertEqual(result["cleaned_table"], "/app/output/"+names[0])
            self.assertEqual(result["cell_audit"], names[1])
            self.assertEqual(result["report_md"], names[2])
            for key, target in zip(("clean.csv", "ledger.csv", "report.md"), names):
                self.assertEqual((self.work/"evidence"/key).read_bytes(), (self.out/target).read_bytes())
        save(self.out/names[1], b"copied with a different column order\n")
        result = self.invoke("reconcile", rc=2)
        self.assertEqual(result["status"], "partial")
        self.assertIn(names[1], str(result["uncertainty"]))

    def test_required_files_rename_and_numeric_summary(self):
        self.contract({"required_keys":["cleaned_csv", "report_md"],
                       "summary":{"type":"object", "required":["coordinates"]},
                       "required_files":["custom.csv", "quality.md"]})
        for script in ("normalize", "reconcile"):
            result = self.invoke(script)
            self.assertEqual(result["cleaned_csv"], "custom.csv")
            self.assertEqual(result["report_md"], "quality.md")
            self.assertEqual(result["summary"]["coordinates"], 3)
            self.assertEqual((self.out/"custom.csv").read_bytes(), (self.out/"clean.csv").read_bytes())

    def test_contract_without_case_id_is_replayable(self):
        empty = {"output_contract":["cleaned_csv", "cell_audit"]}
        save(self.src/"case.json", empty)
        result = self.invoke()
        self.assertTrue(result["case_id"].startswith("local-"))
        self.assertEqual(self.invoke("reconcile"), result)
        self.assertEqual(read(self.src/"case.json"), empty)
        save(self.src/"case.json", dict(empty, id="supplied-id"))
        self.assertEqual(self.invoke()["case_id"], "supplied-id")

    def test_finalize_values_both_commands_and_reverify(self):
        self.contract({"cleaned_csv":"file", "report_md":"string", "owner":"string", "count":"integer"})
        result = self.invoke(rc=2)
        self.assertCountEqual(result["needs_agent_mapping"], ["owner", "count"])
        save(self.work/"values.json", {"owner":"Catalysis lab", "count":3})
        for script in ("normalize", "reconcile"):
            result = self.invoke(script, "--finalize-values", self.work/"values.json")
            self.assertEqual((result["owner"], result["count"]), ("Catalysis lab", 3))
            self.assertEqual(result["cleaned_csv"], "clean.csv")
            self.assertEqual(self.invoke(script), result)
        replayed = self.work.parent/"replayed"
        replay = subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.src,
                                 "--output", replayed, "--finalize-values", self.work/"values.json"],
                                capture_output=True)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(read(replayed/"result.json"), result)
        original = (self.out/"result.json").read_bytes()
        save(self.out/"clean.csv", b"source changed\n")
        self.invoke("reconcile", "--finalize-values", self.work/"values.json", rc=2)
        self.assertEqual((self.out/"result.json").read_bytes(), original)

    def test_reject_unsafe_or_conflicting_custom_paths(self):
        for hint in ("../escape.csv", "result.json", "ledger.csv"):
            with self.subTest(hint=hint):
                self.contract({"cleaned_csv":{"type":"file", "value":hint}})
                result = self.invoke(rc=2)
                self.assertFalse(result["contract_valid"] or result["all_present"])
                self.assertFalse((self.out.parent/"escape.csv").exists())


if __name__ == "__main__":
    unittest.main()
