import sys; sys.dont_write_bytecode = True
"""Unit tests for core.contract and tools/scrub_buoy.py CLI subcommands."""

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_SKILL_ROOT = Path(__file__).resolve().parent.parent
_CLI = _SKILL_ROOT / "tools" / "scrub_buoy.py"
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.contract import (
    DEFAULT_RESOURCES_PATHS,
    _parse_minimal_yaml,
    discover_harbor_inputs,
    evaluate_output_contract,
    finalize_contract,
)
from core.encoding_sniff import PathSecurityError


class TestContractAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.gettempdir()).resolve() / ("buoy_ut_con_" + secrets.token_hex(6))
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def _run_cli(self, args):
        return subprocess.run(
            [sys.executable, "-B", str(_CLI)] + args,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_yaml_stdlib_fallback_parser_nested_and_lists(self) -> None:
        sample = (
            "# Marine node resources\n"
            "station: North-Pacific-BGC\n"
            "cpu_cores: 4\n"
            "offline: true\n"
            "sensors:\n"
            "  - CTD\n"
            "  - O2_Optode\n"
            "limits:\n"
            "  memory_gb: 8\n"
            "  timeout_sec: 120\n"
        )
        parsed = _parse_minimal_yaml(sample)
        self.assertEqual(parsed["station"], "North-Pacific-BGC")
        self.assertEqual(parsed["cpu_cores"], 4)
        self.assertTrue(parsed["offline"])
        self.assertEqual(parsed["sensors"], ["CTD", "O2_Optode"])
        self.assertEqual(parsed["limits"]["memory_gb"], 8)

    def test_inspect_checks_all_three_resources_paths_and_exits_zero(self) -> None:
        in_dir = self.tmp / "input"
        work_dir = self.tmp / "app" / "work"
        in_dir.mkdir(parents=True, exist_ok=True)
        (in_dir / "environment").mkdir(parents=True, exist_ok=True)
        (in_dir / "environment" / "resources.yaml").write_text("queue: marine\n", encoding="utf-8")

        res = discover_harbor_inputs(input_dir=in_dir, work_dir=work_dir)
        self.assertEqual(res["status"], "completed")
        checked_norm = [os.path.normcase(os.path.abspath(p)) for p in res["resources_checked"]]
        for req_path in DEFAULT_RESOURCES_PATHS:
            self.assertIn(os.path.normcase(os.path.abspath(req_path)), checked_norm)
        self.assertTrue(len(res["resources_found"]) >= 1)

    def test_inspect_writes_digest_and_starter_spec_readonly(self) -> None:
        in_dir = self.tmp / "in"
        work_dir = self.tmp / "work"
        in_dir.mkdir(parents=True, exist_ok=True)
        csv_p = in_dir / "casts.csv"
        csv_p.write_text("cast_id,pressure_dbar\nC1,10.0\nC2,20.0\n", encoding="utf-8")
        (in_dir / "case.json").write_text(json.dumps({"case_id": "CASE-7"}), encoding="utf-8")
        (in_dir / "task.md").write_text("# Task\nScrub CTD table.\n", encoding="utf-8")

        res = discover_harbor_inputs(input_dir=in_dir, work_dir=work_dir)
        self.assertTrue((work_dir / "buoy_digest.md").exists())
        self.assertTrue((work_dir / "scrub.starter.json").exists())
        starter = json.loads((work_dir / "scrub.starter.json").read_text(encoding="utf-8"))
        self.assertEqual(starter["case_id"], "CASE-7")
        self.assertEqual(starter["primary_key"], ["cast_id"])
        self.assertEqual(len(res["datasets"]), 1)

    def test_output_contract_open_mode_valid(self) -> None:
        ev = evaluate_output_contract(
            {"case_id": "OPEN-1", "output_contract": {"mode": "open"}},
            produced_files=["raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "cell_changelog.csv"],
        )
        self.assertEqual(ev["mode"], "open")
        self.assertTrue(ev["contract_valid"])
        self.assertFalse(ev["output_contract_check"]["needs_agent_mapping"])

    def test_output_contract_strict_allowed_files_needs_agent_mapping(self) -> None:
        ev = evaluate_output_contract(
            {
                "case_id": "STRICT-1",
                "output_contract": {
                    "allowed_files": ["final_ctd.csv", "result.json"],
                    "required_files": ["final_ctd.csv", "result.json"],
                },
            },
            produced_files=["raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "cell_changelog.csv"],
        )
        self.assertEqual(ev["mode"], "strict")
        self.assertFalse(ev["contract_valid"])
        self.assertTrue(ev["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("cleaned.csv", ev["output_contract_check"]["unexpected_files"])
        self.assertIn("final_ctd.csv", ev["output_contract_check"]["missing_required_files"])

    def test_finalize_refuses_case_id_mismatch(self) -> None:
        case_p = self.tmp / "case.json"
        case_p.write_text(json.dumps({"case_id": "EXPECTED-99"}), encoding="utf-8")
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(json.dumps({"case_id": "WRONG-00", "status": "completed"}), encoding="utf-8")
        rc, pay = finalize_contract(self.tmp / "out", fv_p, case_json_path=case_p)
        self.assertEqual(rc, 1)
        self.assertEqual(pay["status"], "error")
        self.assertFalse(pay["output_contract"]["output_contract_check"]["case_id_match"])

    def test_finalize_open_mode_unmapped_key_delivers_and_strict_mode_refuses(self) -> None:
        # Open mode: unmapped custom key still materializes result.json (rc=0, completed) with needs_agent_mapping=True
        case_p = self.tmp / "case.json"
        case_p.write_text(
            json.dumps(
                {
                    "case_id": "REQ-1",
                    "output_contract": {"required_keys": ["case_id", "rows_cleaned", "unit_standard"]},
                }
            ),
            encoding="utf-8",
        )
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(json.dumps({"case_id": "REQ-1", "rows_cleaned": 10}), encoding="utf-8")
        out_open = self.tmp / "out_open_req"
        rc, pay = finalize_contract(out_open, fv_p, case_json_path=case_p)
        self.assertEqual(rc, 0)
        self.assertEqual(pay["status"], "completed")
        self.assertFalse(pay["contract_valid"])
        self.assertTrue(pay["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("unit_standard", pay["output_contract_check"]["missing_required_keys"])
        self.assertTrue((out_open / "result.json").exists())

        # Strict mode: missing mandatory key MUST still refuse (rc=1)
        strict_case_p = self.tmp / "case_strict.json"
        strict_case_p.write_text(
            json.dumps(
                {
                    "case_id": "REQ-1",
                    "output_contract": {
                        "mode": "strict",
                        "allowed_files": ["result.json"],
                        "required_keys": ["case_id", "rows_cleaned", "unit_standard"],
                    },
                }
            ),
            encoding="utf-8",
        )
        rc_s, pay_s = finalize_contract(self.tmp / "out_strict_req", fv_p, case_json_path=strict_case_p)
        self.assertEqual(rc_s, 1)
        self.assertIn("unit_standard", pay_s["output_contract"]["output_contract_check"]["missing_required_keys"])

    def test_finalize_strict_mapping_success_and_idempotent_rerun(self) -> None:
        work = self.tmp / "work"
        out = self.tmp / "out"
        work.mkdir(parents=True, exist_ok=True)
        (work / "cleaned.csv").write_text("cast_id,pressure_mpa\nA1,1.003\n", encoding="utf-8")
        case_p = self.tmp / "case.json"
        case_p.write_text(
            json.dumps(
                {
                    "case_id": "MAP-1",
                    "output_contract": {
                        "mode": "strict",
                        "allowed_files": ["ctd_final.csv", "submission.json"],
                        "required_files": ["ctd_final.csv", "submission.json"],
                        "required_keys": ["case_id", "rows_cleaned"],
                    },
                }
            ),
            encoding="utf-8",
        )
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(
            json.dumps(
                {
                    "case_id": "MAP-1",
                    "rows_cleaned": 1,
                    "manifest_filename": "submission.json",
                    "file_mappings": {"ctd_final.csv": "cleaned.csv"},
                }
            ),
            encoding="utf-8",
        )
        rc1, pay1 = finalize_contract(out, fv_p, case_json_path=case_p, work_dir=work)
        rc2, pay2 = finalize_contract(out, fv_p, case_json_path=case_p, work_dir=work)
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(pay1["manifest_sha256"], pay2["manifest_sha256"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["ctd_final.csv", "submission.json"])

    def test_finalize_rejects_path_escape_in_file_mappings(self) -> None:
        work = self.tmp / "work"
        work.mkdir(parents=True, exist_ok=True)
        (work / "cleaned.csv").write_text("a\n1\n", encoding="utf-8")
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(
            json.dumps({"case_id": "ESC-1", "file_mappings": {"../escape.csv": "cleaned.csv"}}),
            encoding="utf-8",
        )
        with self.assertRaises(PathSecurityError):
            finalize_contract(self.tmp / "out", fv_p, work_dir=work)

    def test_finalize_soft_advisories_in_warnings_exit_zero(self) -> None:
        work = self.tmp / "work"
        work.mkdir(parents=True, exist_ok=True)
        (work / "scrub_report.json").write_text(
            json.dumps({"warnings": ["Soft advisory: outlier flagged in salinity_psu."]}),
            encoding="utf-8",
        )
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(json.dumps({"case_id": "ADV-1", "rows_cleaned": 5}), encoding="utf-8")
        rc, pay = finalize_contract(self.tmp / "out", fv_p, work_dir=work)
        self.assertEqual(rc, 0)
        self.assertEqual(pay["status"], "completed")
        self.assertIn("Soft advisory: outlier flagged in salinity_psu.", pay["warnings"])

    def test_cli_inspect_subcommand_always_exit_zero(self) -> None:
        proc = self._run_cli(
            [
                "inspect",
                "--input-dir",
                str(self.tmp / "nonexistent_in"),
                "--work-dir",
                str(self.tmp / "work_ins"),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "completed")
        self.assertTrue(len(data["warnings"]) >= 1)

    def test_cli_scrub_and_verify_end_to_end(self) -> None:
        src = self.tmp / "cli_src.csv"
        src.write_text("cast_id,pressure_dbar\nC1,0.0\nC2,100.3\n", encoding="utf-8")
        out = self.tmp / "cli_out"
        p_sc = self._run_cli(["scrub", "--source", str(src), "--out-dir", str(out), "--pk", "cast_id"])
        self.assertEqual(p_sc.returncode, 0, p_sc.stderr)
        p_ver = self._run_cli(["verify", "--out-dir", str(out)])
        self.assertEqual(p_ver.returncode, 0, p_ver.stderr)
        v_data = json.loads(p_ver.stdout)
        self.assertTrue(v_data["zero_drift"])

    def test_cli_verify_fails_on_tampered_ledger(self) -> None:
        src = self.tmp / "cli_tamper.csv"
        src.write_text("cast_id,pressure_dbar\nC1,10.0\n", encoding="utf-8")
        out = self.tmp / "cli_tout"
        self.assertEqual(self._run_cli(["scrub", "--source", str(src), "--out-dir", str(out)]).returncode, 0)
        (out / "cleaned.csv").write_text("cast_id,pressure_dbar\nC1,999999\n", encoding="utf-8")
        p_ver = self._run_cli(["verify", "--out-dir", str(out)])
        self.assertEqual(p_ver.returncode, 1)
        self.assertFalse(json.loads(p_ver.stdout)["zero_drift"])

    def test_cli_finalize_subcommand_end_to_end(self) -> None:
        case_p = self.tmp / "case.json"
        case_p.write_text(json.dumps({"case_id": "CLI-FIN-1"}), encoding="utf-8")
        fv_p = self.tmp / "fv.json"
        fv_p.write_text(json.dumps({"case_id": "CLI-FIN-1", "rows": 2}), encoding="utf-8")
        out = self.tmp / "cli_fin_out"
        proc = self._run_cli(
            [
                "finalize",
                "--out-dir",
                str(out),
                "--case-json",
                str(case_p),
                "--finalize-values",
                str(fv_p),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "completed")
        res_path = out / "result.json"
        self.assertTrue(res_path.exists())
        res = json.loads(res_path.read_text(encoding="utf-8"))
        self.assertEqual(res["case_id"], "CLI-FIN-1")
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["contract_valid"])
        self.assertFalse(res["output_contract_check"]["needs_agent_mapping"])
        self.assertEqual(res["rows"], 2)
        self.assertIn("result.json", res["artifacts"])
        self.assertIsInstance(res["warnings"], list)

    def test_skill_md_open_mode_workflow_auto_stages_all_csvs_and_result_json_without_finalize_values(self) -> None:
        in_dir = self.tmp / "skill_in"
        work_dir = self.tmp / "skill_work"
        scrub_out = work_dir / "scrub_out"
        final_out = self.tmp / "skill_output"
        in_dir.mkdir(parents=True, exist_ok=True)
        (in_dir / "case.json").write_text(
            json.dumps({"case_id": "SKILL-Q01-OPEN", "output_contract": {"mode": "open"}}),
            encoding="utf-8",
        )
        (in_dir / "observations.csv").write_text(
            "station_id,depth_m,salinity_psu,pressure_dbar\n"
            "S1,10,34.5,10.2\n"
            "S2,50,-999,50.5\n"
            "S3,0,0.0,0.0\n",
            encoding="utf-8",
        )
        # Exact SKILL.md closed loop: inspect -> scrub (--out-dir work/scrub_out) -> verify -> finalize (NO --finalize-values)
        p_ins = self._run_cli(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
        self.assertEqual(p_ins.returncode, 0, p_ins.stderr)
        p_scr = self._run_cli([
            "scrub",
            "--spec", str(work_dir / "scrub.starter.json"),
            "--out-dir", str(scrub_out),
            "--case-json", str(in_dir / "case.json"),
        ])
        self.assertEqual(p_scr.returncode, 0, p_scr.stderr)
        p_ver = self._run_cli(["verify", "--out-dir", str(scrub_out), "--case-json", str(in_dir / "case.json")])
        self.assertEqual(p_ver.returncode, 0, p_ver.stderr)
        p_fin = self._run_cli([
            "finalize",
            "--out-dir", str(final_out),
            "--work-dir", str(scrub_out),
            "--case-json", str(in_dir / "case.json"),
        ])
        self.assertEqual(p_fin.returncode, 0, p_fin.stderr)
        staged_names = sorted(p.name for p in final_out.iterdir() if p.is_file())
        for expected in (
            "cleaned.csv",
            "raw_snapshot.csv",
            "row_quality.csv",
            "cell_changelog.csv",
            "reproduce.py",
            "scrub_report.json",
            "verify_report.json",
            "result.json",
        ):
            self.assertIn(expected, staged_names, "Missing auto-staged deliverable: " + expected)
        res = json.loads((final_out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["case_id"], "SKILL-Q01-OPEN")
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["contract_valid"])
        self.assertIn("cleaned.csv", res["deliverables"])
        self.assertIn("summary", res)
        self.assertIn("cleaning_rules", res)

    def test_open_mode_with_explicit_required_files_skips_unrequested_intermediate_jsons(self) -> None:
        in_dir = self.tmp / "slim_in"
        work_dir = self.tmp / "slim_work"
        scrub_out = work_dir / "scrub_out"
        final_out = self.tmp / "slim_output"
        in_dir.mkdir(parents=True, exist_ok=True)
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "SKILL-Q01-SLIM",
                    "output_contract": {
                        "mode": "open",
                        "required_files": ["cleaned.csv", "reproduce.py"],
                    },
                }
            ),
            encoding="utf-8",
        )
        (in_dir / "obs.csv").write_text("station_id,temp_c\nS1,14.2\nS2,-999\n", encoding="utf-8")
        self.assertEqual(
            self._run_cli(["scrub", "--source", str(in_dir / "obs.csv"), "--out-dir", str(scrub_out), "--pk", "station_id"]).returncode,
            0,
        )
        self.assertEqual(
            self._run_cli(["verify", "--out-dir", str(scrub_out)]).returncode,
            0,
        )
        self.assertTrue((scrub_out / "scrub_report.json").exists())
        self.assertTrue((scrub_out / "verify_report.json").exists())

        p_fin = self._run_cli(
            [
                "finalize",
                "--out-dir", str(final_out),
                "--work-dir", str(scrub_out),
                "--case-json", str(in_dir / "case.json"),
            ]
        )
        self.assertEqual(p_fin.returncode, 0, p_fin.stderr)
        staged = sorted(p.name for p in final_out.iterdir() if p.is_file())
        for req in ("cleaned.csv", "raw_snapshot.csv", "row_quality.csv", "cell_changelog.csv", "reproduce.py", "result.json"):
            self.assertIn(req, staged)
        self.assertNotIn("scrub_report.json", staged)
        self.assertNotIn("verify_report.json", staged)

    def test_cli_finalize_open_contract_gate_flat_nested_values_and_provenance(self) -> None:
        in_dir = self.tmp / "gate_in"
        work_dir = self.tmp / "gate_work"
        scrub_out = work_dir / "scrub_out"
        final_out = self.tmp / "gate_out"
        in_dir.mkdir(parents=True, exist_ok=True)
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "Q01-GATE-01",
                    "output_contract": {"mode": "open", "required_fields": ["unit_standard", "nested_note"]},
                }
            ),
            encoding="utf-8",
        )
        (in_dir / "buoy.csv").write_text("cast_id,temp_c\nB1,12.5\nB2,0.0\n", encoding="utf-8")
        self.assertEqual(
            self._run_cli(["scrub", "--source", str(in_dir / "buoy.csv"), "--out-dir", str(scrub_out), "--pk", "cast_id"]).returncode,
            0,
        )

        # 1. Missing open-mode required_fields -> CLI returns exit 2 + action_required, disk safety net stays completed!
        p_miss = self._run_cli(
            [
                "finalize",
                "--input-dir", str(in_dir),
                "--out-dir", str(final_out),
                "--work-dir", str(scrub_out),
                "--case-json", str(in_dir / "case.json"),
            ]
        )
        self.assertEqual(p_miss.returncode, 2)
        miss_out = json.loads(p_miss.stdout)
        self.assertIn("OPEN_CONTRACT_MAPPING_REQUIRED", miss_out.get("action_required", ""))
        disk_res = json.loads((final_out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(disk_res["status"], "completed")
        self.assertFalse(disk_res["contract_valid"])
        self.assertIsInstance(disk_res["sources"], dict)
        self.assertIn("buoy.csv", disk_res["sources"])
        self.assertIsInstance(disk_res["uncertainty"], str)
        self.assertTrue(len(disk_res["uncertainty"]) > 10)
        self.assertIsInstance(disk_res["change_record"], list)
        self.assertTrue(any(c["path"] == "cleaned.csv" and c["operation"] == "publish" for c in disk_res["change_record"]))
        self.assertIn("cleaned.csv", disk_res["artifact_sha256"])

        # 2. --best-effort exits 0 cleanly even when keys remain unmapped
        p_be = self._run_cli(
            [
                "finalize",
                "--input-dir", str(in_dir),
                "--out-dir", str(final_out),
                "--work-dir", str(scrub_out),
                "--case-json", str(in_dir / "case.json"),
                "--best-effort",
            ]
        )
        self.assertEqual(p_be.returncode, 0)

        # 3. Mixed flat + nested values dict in --finalize-values converges to exit 0 & contract_valid=True
        fv = work_dir / "contract_values.json"
        fv.write_text(
            json.dumps(
                {
                    "case_id": "Q01-GATE-01",
                    "unit_standard": "SI",
                    "values": {"nested_note": "verified"},
                }
            ),
            encoding="utf-8",
        )
        p_ok = self._run_cli(
            [
                "finalize",
                "--input-dir", str(in_dir),
                "--out-dir", str(final_out),
                "--work-dir", str(scrub_out),
                "--case-json", str(in_dir / "case.json"),
                "--finalize-values", str(fv),
            ]
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        final_res = json.loads((final_out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(final_res["status"], "completed")
        self.assertTrue(final_res["contract_valid"])
        self.assertEqual(final_res["unit_standard"], "SI")
        self.assertEqual(final_res["nested_note"], "verified")


if __name__ == "__main__":
    unittest.main()
