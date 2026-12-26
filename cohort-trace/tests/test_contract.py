import sys; sys.dont_write_bytecode = True
import hashlib
import importlib.util
import json
import subprocess
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
SPEC = importlib.util.spec_from_file_location("local_delivery", SCRIPTS/"roster.py")
api = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPTS))
try:
    SPEC.loader.exec_module(api)
finally:
    sys.path.pop(0)


class DeliveryBoundary(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        tmp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [tmp/name for name in ("read-only-rate-data", "work", "out")]
        self.src.mkdir()
        self.case = {"case_id": "Ni-electrode-007", "output_contract": {
            "record": {"type": "file", "required": True, "value": "/app/output/evidence.csv"},
            "amount": "number", "all_present": "boolean", "provenance": "object",
            "optional": {"type": "file", "required": False}}}
        self.raw = json.dumps(self.case, ensure_ascii=False, allow_nan=False).encode("utf-16")
        (self.src/"case.json").write_bytes(self.raw)
        (self.src/"task.md").write_bytes("Keep original units and measured zero.".encode("utf-16"))
        self.args = ["check", "-i", str(self.src), "-w", str(self.work), "-o", str(self.out)]

    def export(self, file="evidence.csv", number=0, data=b"Ni,0\n"):
        (self.out/"evidence.csv").write_bytes(data)
        result = dict(case_id=self.case["case_id"], status="completed", uncertainty=[], amount=number, record=file)
        (self.out/"result.json").write_bytes(json.dumps(result, allow_nan=False).encode())

    def test_contract_uses_disk_and_hashes_original_bytes(self):
        with patch.object(sys, "argv", self.args):
            api.protect(self.export, rewrite=True)
            reply = json.loads((self.out/"result.json").read_bytes())
            self.assertTrue(reply["all_present"])
            self.assertTrue(api.check_fields(self.case, {"record": "evidence.csv", "amount": 0}))
            self.assertIsNone(reply["optional"])
            self.assertEqual(reply["amount"], 0)
            self.assertEqual(reply["provenance"]["input_sha256"]["case.json"], hashlib.sha256(self.raw).hexdigest())
            self.assertEqual((self.src/"case.json").read_bytes(), self.raw)
            for path, amount, payload in (("evidence.csv", 0, b""), ("../escape.csv", 2, b"x"),
                                          ("other.csv", 3, b"x"), ("evidence.csv", True, b"x")):
                with self.subTest(path=path, amount=amount):
                    self.assertEqual(api.protect(lambda: self.export(path, amount, payload), rewrite=True), 1)
                result = json.loads((self.out/"result.json").read_bytes())
                self.assertEqual(result["status"], "partial")
                self.assertFalse(result["all_present"])
                self.assertEqual((self.out/"evidence.csv").read_bytes(), b"Ni,0\n")

    def test_read_only_destination_and_disjoint_roots(self):
        with patch.object(sys, "argv", self.args), patch.object(api, "_store", side_effect=PermissionError("read only")):
            with self.assertRaisesRegex(SystemExit, "read only"):
                api.protect(self.export, rewrite=True)
        with patch.object(sys, "argv", self.args[:-1]+[str(self.src/"output")]), self.assertRaises(SystemExit):
            api.protect(self.export, rewrite=True)
        self.assertFalse((self.src/"output").exists())

    def test_entrypoints_without_site_packages_and_incomplete_inputs(self):
        for name in ['confirm.py', 'publish.py']:
            base = [sys.executable, "-B", "-S", str(SCRIPTS/name)]
            with self.subTest(script=name):
                help_run = subprocess.run(base+["--help"], capture_output=True)
                self.assertEqual(help_run.returncode, 0, help_run.stderr)
                self.assertIn(b"usage:", help_run.stdout)
                for option in (b"--input", b"--work", b"--output"):
                    self.assertIn(option, help_run.stdout)
                options = ["--input", str(self.src), "--work", str(self.work), "--output", str(self.out)]
                proc = subprocess.run(base+options, capture_output=True)
                self.assertNotIn(b"Traceback", proc.stderr)
                self.assertNotIn(b"unrecognized arguments", proc.stderr)
                self.assertTrue(self.work.is_dir())
                state = json.loads((self.out/"result.json").read_bytes())
                self.assertEqual(state["case_id"], self.case["case_id"])
                self.assertEqual(state["status"], "partial")
                self.assertFalse(state["all_present"])
                self.assertTrue(state["uncertainty"])


class ContractValues(unittest.TestCase):
    def setUp(self):
        self.files = api.workflow
        _scope = case_scratch()
        scratch = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [scratch/key for key in ("raw", "work", "release")]
        self.src.mkdir()
        self.work.mkdir()
        self.case = {"case_id":"Ni-040", "output_contract":{
            "result_table":{"type":"file", "path":"/app/output/yields.csv"},
            "turnover":{"type":"number","minimum":0}, "catalyst":"string",
            "runs":{"type":"array","items":{"type":"integer"},"minItems":1},
            "quality":{"type":"object","required":["reviewed"],"properties":{"reviewed":{"type":"boolean"}}},
            "allowed_files":["result.json","yields.csv"]}}
        self.files.save(self.src/"case.json", self.case)
        self.files.save(self.work/(self.files.PLAN+".json"), {"unit":"1/s"})
        self.args = ["production.py","-i",str(self.src),"-w",str(self.work),"-o",str(self.out)]
        self.values = {"turnover":0, "catalyst":"Ni", "runs":[1,3], "quality":{"reviewed":False}}

    def execute(self, values=None):
        import contextlib
        import io
        command = self.args[:]
        if values is not None:
            self.files.save(self.work/"values.json", values)
            command += ["--finalize-values",str(self.work/"values.json")]
        def produce(entry, rewrite):
            self.assertIsNone(values, "Mapping should reuse the verified release")
            target = Path(sys.argv[sys.argv.index("-o")+1])
            self.assertTrue(api.check_fields(self.case, {"result_table":"yields.csv"}))
            self.files.save(self.work/"delivery_check.json", {"ok":True, "artifacts":{}})
            self.files.save(target/"yields.csv", b"catalyst,yield\nNi,0\n")
            self.files.save(target/"result.json", {"case_id":"Ni-040", "status":"completed",
                            "result_table":"yields.csv","warnings":["Check the conversion unit"]})
            return 0
        with patch.object(sys,"argv",command), contextlib.redirect_stderr(io.StringIO()):
            return self.files.run(None, produce, True)

    def test_typed_results_are_atomic_and_keep_advisories(self):
        self.assertEqual(self.execute(), 2)
        target = self.out/"result.json"
        self.assertEqual(set(self.files.read(target)["needs_agent_mapping"]), set(self.values))
        self.assertEqual(self.execute({"turnover":0}), 2)
        self.assertEqual(self.execute(self.values), 0)
        result = self.files.read(target)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual({k:result[k] for k in self.values}, self.values)
        self.assertEqual(self.execute(), 0)
        self.assertEqual(self.files.read(target)["turnover"], 0)
        alternative = self.work/"custom.json"
        self.files.save(alternative, {"unit":"1/s"})
        base = self.args[:]
        self.args.extend(["--plan", "custom.json"])
        self.assertEqual(self.execute(), 2)
        self.args = base
        self.assertEqual(self.execute(self.values), 0)
        self.files.save(alternative, {"unit":"1/min"})
        self.assertEqual(self.execute(self.values), 2)
        self.files.save(alternative, {"unit":"1/s"})
        previous = target.read_bytes()
        for invalid in ({"turnover":True},{"turnover":-1},{"quality":{"reviewed":"yes"}},
                        {"quality":{"reviewed":True,"needs_agent_mapping":True}},
                        {"runs":[]},{"runs":[1,False]},{"catalyst":"needs_agent_mapping"},
                        {"unknown":1},{"status":"completed"},{"result_table":"../yields.csv"}):
            with self.subTest(values=invalid):
                self.assertEqual(self.execute(invalid), 2)
                self.assertEqual(target.read_bytes(), previous)
        (self.out/"yields.csv").write_bytes(b"altered")
        self.assertEqual(self.execute(self.values), 2)
        self.assertEqual(target.read_bytes(), previous)

    def test_rebuild_and_mapping_use_the_same_source_and_specification(self):
        self.assertEqual(self.execute(), 2)
        self.assertEqual(self.execute(), 2)
        (self.src/"task.md").write_bytes(b"Measure a second reactor")
        self.assertEqual(self.execute(self.values), 2)
        self.assertEqual(self.execute(), 2)
        self.files.save(self.work/(self.files.PLAN+".json"), {"unit":"1/min"})
        self.assertEqual(self.execute(self.values), 2)
        self.assertEqual(self.execute(), 2)
        self.assertEqual(self.execute(self.values), 0)
        self.assertEqual(set(self.files.snapshot(self.out)), {"yields.csv","result.json"})
        table = self.out/"yields.csv"
        table.write_bytes(b"Ni,5.2")
        self.case["output_contract"]["required_files"] = ["not_emitted.csv"]
        self.files.save(self.src/"case.json", self.case)
        self.assertEqual(self.execute(), 2)
        self.assertEqual(table.read_bytes(), b"Ni,5.2")
        self.case["output_contract"].pop("required_files")
        self.files.save(self.src/"case.json", self.case)
        self.assertEqual(self.execute(), 2)
        self.assertTrue(any(p.read_bytes() == b"Ni,5.2" for p in
                            (self.work/"previous-artifacts").rglob("yields.csv")))
        for name in ("/etc/reagent.csv", "C:/assay.csv", "sub/../assay.csv", "review\\assay.csv"):
            with self.assertRaises(ValueError):
                self.files.filename(name)

    def test_open_schemas_expose_checked_paths_without_claiming_unrelated_files(self):
        fields = {"result_table":{"type":"file","value":"yields.csv"},
                  "turnover":{"type":"number","minimum":0}, "catalyst":{"type":"string"},
                  "runs":{"type":"array","items":{"type":"integer"}},
                  "quality":{"type":"object","required":["reviewed"],"properties":{"reviewed":{"type":"boolean"}}}}
        schemas = [
            {"type":"object", "$schema":"https://json-schema.org/draft/2020-12/schema",
             "properties":dict(fields, optional={"type":"string"}), "required":list(fields),
             "additionalProperties":False},
            dict(fields, optional={"type":"file","required":False}, allowed_files=[]),
            {"required_fields":list(fields), "required_files":["/app/output/yields.csv"]},
        ]
        self.out.mkdir()
        self.files.save(self.out/"yields.csv", b"earlier catalyst draft\n")
        self.files.save(self.out/"local_notes.md", b"operator notes\n")
        for schema in schemas:
            with self.subTest(schema=schema):
                self.case["output_contract"] = schema
                self.files.save(self.src/"case.json", self.case)
                self.assertEqual(self.execute(), 2)
                record = self.files.read(self.out/"result.json")
                self.assertFalse(record["contract_valid"])
                self.assertTrue(record["output_contract_check"]["needs_agent_mapping"])
                self.assertEqual(set(record["output_contract_check"]["missing_fields"]), set(self.values))
                self.assertEqual(self.execute(self.values), 0)
                record = self.files.read(self.out/"result.json")
                self.assertTrue(record["contract_valid"])
                self.assertFalse(record["output_contract_check"]["needs_agent_mapping"])
                self.assertEqual(record["status"],"completed")
                self.assertEqual(record["uncertainty"], [])
                self.assertEqual(record["change_record"][0]["mapped_fields"], sorted(self.values))
                self.assertEqual({row["path"]:row["sha256"] for row in record["sources"]},
                                 self.files.snapshot(self.src))
                self.assertEqual([r["path"] for r in record["artifacts"]], ["yields.csv"])
                self.assertEqual(record["artifacts"][0]["sha256"], self.files.digest(self.out/"yields.csv"))
                self.assertEqual((self.out/"local_notes.md").read_bytes(), b"operator notes\n")
                self.assertEqual(self.execute(), 0)
                self.assertEqual(self.files.read(self.out/"result.json"), record)
        self.assertTrue(any(p.read_bytes() == b"earlier catalyst draft\n" for p in
                            (self.work/"previous-artifacts").rglob("yields.csv")))

    def test_nested_evidence_and_unsafe_contract_paths(self):
        self.out.mkdir()
        self.files.save(self.out/"yields.csv", b"Ni,72\n")
        nested = {"case_id":"Ni-040", "output_contract":{
            "report":{"type":"file","required":True,"value":{"path":"/app/output/yields.csv"}},
            "extra":{"type":"string","required":False}}}
        resolved = self.files.issue(nested, {"case_id":"Ni-040"}, self.out, {})
        self.assertEqual(resolved["report"], "/app/output/yields.csv")
        self.assertEqual(resolved["status"], "completed")
        for name in ("../catalyst.csv", "other/../../bad.csv", "/app/output/../escape.csv"):
            with self.assertRaises(ValueError):
                self.files.restrict({"output_contract":{"required_files":[name]}})
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(ValueError):
            self.files.safe(self.out)
        before = self.files.snapshot(self.out)
        self.args[-1] = str(self.work/".."/"release")
        self.assertEqual(self.execute(), 2)
        self.assertEqual(self.files.snapshot(self.out), before)
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            with case_scratch() as temporary:
                self.files.save(temporary/"trial.csv", b"Ni,72\n")
                raise RuntimeError("simulated analysis error")
        self.assertFalse(temporary.exists())
