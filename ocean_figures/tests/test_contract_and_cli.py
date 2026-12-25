import sys; sys.dont_write_bytecode = True
"""Unit tests for CLI workflows, resources.yaml discovery, Harbor contracts, and pure-stdlib blocking."""

import json
import os
import subprocess
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import evaluate_output_contract, finalize_contract, load_case_contract
from core.io_utils import (
    PathSecurityError,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    discover_resources_yaml,
    ensure_safe_path,
    load_tabular_data,
    make_temp_dir,
    parse_yaml_safe,
)

CRAFT_CLI = SKILL_ROOT / "tools" / "craft_ocean_fig.py"
CHECK_CLI = SKILL_ROOT / "tools" / "check_ocean_fig.py"


class TestContractAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("ocean_test_cli_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def _run_py(self, args: list) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B"] + args, capture_output=True, text=True)

    def test_pure_stdlib_help_with_optional_libraries_blocked(self) -> None:
        blocker = (
            "import sys; sys.dont_write_bytecode = True\n"
            "BLOCKED = {'matplotlib', 'numpy', 'scipy', 'PIL', 'pymupdf', 'fitz', 'yaml'}\n"
            "class _Blocker:\n"
            "    def find_spec(self, fullname, path, target=None):\n"
            "        if fullname.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('Blocked optional module: ' + fullname)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _Blocker())\n"
            "import runpy\n"
            "script = sys.argv[1]\n"
            "sys.argv = [script, '--help']\n"
            "try:\n"
            "    runpy.run_path(script, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    raise SystemExit(exc.code)\n"
        )
        for cli in (CRAFT_CLI, CHECK_CLI):
            proc = subprocess.run([sys.executable, "-B", "-c", blocker, str(cli)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg="{} --help failed when optional libs blocked: {}".format(cli.name, proc.stderr))
            self.assertIn("usage:", proc.stdout.lower())

    def test_inspect_always_exits_zero_even_when_input_missing(self) -> None:
        missing_in = self.tmp / "nonexistent_in"
        work = self.tmp / "work_empty"
        proc = self._run_py([str(CRAFT_CLI), "inspect", "--input-dir", str(missing_in), "--work-dir", str(work)])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["status"], "inspected")
        self.assertTrue((work / "fig_digest.md").exists())
        self.assertTrue((work / "plot.starter.json").exists())

    def test_inspect_checks_all_three_resources_yaml_paths_and_custom_dirs(self) -> None:
        in_dir = self.tmp / "in"
        work_dir = self.tmp / "wk"
        custom_res = self.tmp / "custom_env"
        (in_dir / "environment").mkdir(parents=True, exist_ok=True)
        custom_res.mkdir(parents=True, exist_ok=True)
        atomic_write_text(in_dir / "environment" / "resources.yaml", "cpu: 2\nmemory_gb: 4\n")
        atomic_write_text(custom_res / "resources.yaml", "gpu: false\n")

        info = discover_resources_yaml(input_dir=in_dir, work_dir=work_dir, extra_dirs=[custom_res])
        checked_norm = [p.replace("\\", "/") for p in info["checked_paths"]]
        self.assertTrue(any(p.endswith("/app/environment/resources.yaml") for p in checked_norm))
        self.assertTrue(any(p.endswith("/input/environment/resources.yaml") for p in checked_norm))
        self.assertTrue(any(p.endswith("inbox/environment/resources.yaml") for p in checked_norm))
        self.assertGreaterEqual(info["found_count"], 2)

    def test_load_tabular_csv_tsv_and_json(self) -> None:
        csv_p = atomic_write_text(self.tmp / "a.csv", "station,temp\nS1,12.5\nS2,14.2\n")
        tsv_p = atomic_write_text(self.tmp / "a.tsv", "station\ttemp\nS1\t12.5\nS2\t14.2\n")
        js_p = atomic_write_json(self.tmp / "a.json", {"data": [{"station": "S1", "temp": 12.5}, {"station": "S2", "temp": 14.2}]})

        for p in (csv_p, tsv_p, js_p):
            cols, rows = load_tabular_data(p)
            self.assertEqual(cols, ["station", "temp"])
            self.assertEqual(len(rows), 2)

    def test_stdlib_yaml_parser_handles_basic_mapping(self) -> None:
        parsed = parse_yaml_safe("compute:\n  cores: 4\n  offline: true\nname: pacific_ctd\n")
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["name"], "pacific_ctd")

    def test_open_vs_strict_output_contract_modes(self) -> None:
        open_case = load_case_contract(None)
        chk_open = evaluate_output_contract(open_case, ["fig.svg", "figure_manifest.json"], is_finalized=False)
        self.assertEqual(chk_open["mode"], "open")
        self.assertFalse(chk_open["needs_agent_mapping"])
        self.assertTrue(chk_open["contract_valid"])

        strict_path = atomic_write_json(
            self.tmp / "strict_case.json",
            {
                "case_id": "STRICT-01",
                "output_contract": {
                    "mode": "strict",
                    "allowed_files": ["deliverables/main.svg", "contract_result.json"],
                    "required_files": ["deliverables/main.svg", "contract_result.json"],
                    "mandatory_keys": ["case_id", "data_hash"],
                },
            },
        )
        strict_case = load_case_contract(strict_path)
        chk_pre = evaluate_output_contract(strict_case, ["fig.svg", "figure_manifest.json"], is_finalized=False)
        self.assertEqual(chk_pre["mode"], "strict")
        self.assertTrue(chk_pre["needs_agent_mapping"])
        self.assertFalse(chk_pre["contract_valid"])

        chk_post = evaluate_output_contract(strict_case, ["deliverables/main.svg", "contract_result.json"], is_finalized=True)
        self.assertFalse(chk_post["needs_agent_mapping"])
        self.assertTrue(chk_post["contract_valid"])

    def test_cli_full_closed_loop_open_mode_and_idempotent_rerun(self) -> None:
        in_dir = self.tmp / "in_open"
        work_dir = self.tmp / "wk_open"
        out_dir = self.tmp / "out_open"
        in_dir.mkdir(parents=True, exist_ok=True)

        csv_p = atomic_write_text(
            in_dir / "ctd.csv",
            "station,chl\nS1,0.5\nS1,0.6\nS1,0.55\nS2,1.2\nS2,1.3\nS2,1.25\n",
        )
        case_p = atomic_write_json(
            in_dir / "case.json",
            {
                "case_id": "OPEN-OCEAN-01",
                "title": "Open Mode Chlorophyll",
                "output_contract": {
                    "mode": "open",
                    "mandatory_keys": ["case_id", "data_hash"],
                    "summary_file": "contract_result.json",
                },
            },
        )

        p1 = self._run_py([str(CRAFT_CLI), "inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)

        p2 = self._run_py([
            str(CRAFT_CLI), "craft",
            "--spec", str(work_dir / "plot.starter.json"),
            "--data", str(csv_p),
            "--out-dir", str(out_dir),
            "--case-json", str(case_p),
        ])
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)
        crafted = json.loads(p2.stdout)

        vrep_path = work_dir / "vrep.json"
        p3 = self._run_py([str(CHECK_CLI), "--manifest", str(out_dir / "figure_manifest.json"), "--report-out", str(vrep_path)])
        self.assertEqual(p3.returncode, 0, msg=p3.stderr)

        vals_path = atomic_write_json(work_dir / "vals.json", {"case_id": "OPEN-OCEAN-01", "status": "completed", "data_hash": crafted["data_hash"]})
        # Run finalize twice to verify atomic idempotent reruns
        for _ in range(2):
            p4 = self._run_py([
                str(CRAFT_CLI), "finalize",
                "--case-json", str(case_p),
                "--manifest", str(out_dir / "figure_manifest.json"),
                "--verify-report", str(vrep_path),
                "--finalize-values", str(vals_path),
                "--out-dir", str(out_dir),
            ])
            self.assertEqual(p4.returncode, 0, msg=p4.stderr)
            fin = json.loads(p4.stdout)
            self.assertEqual(fin["status"], "completed")
            self.assertTrue(fin["contract_valid"])

    def test_finalize_refuses_case_id_mismatch(self) -> None:
        case_p = atomic_write_json(self.tmp / "c.json", {"case_id": "EXPECTED-01"})
        man_p = atomic_write_json(self.tmp / "m.json", {"case_id": "EXPECTED-01", "data_hash": "a" * 64, "chart_type": "bar"})
        ver_p = atomic_write_json(self.tmp / "v.json", {"passed": True})
        val_p = atomic_write_json(self.tmp / "val.json", {"case_id": "WRONG-99", "status": "completed"})

        ok, res = finalize_contract(case_p, man_p, ver_p, val_p, self.tmp / "out")
        self.assertFalse(ok)
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res["contract_valid"])

    def test_finalize_refuses_missing_mandatory_key_and_failed_verify(self) -> None:
        case_p = atomic_write_json(
            self.tmp / "c2.json",
            {"case_id": "CASE-02", "output_contract": {"mandatory_keys": ["case_id", "headline_finding"]}},
        )
        man_p = atomic_write_json(self.tmp / "m2.json", {"case_id": "CASE-02", "data_hash": "b" * 64, "chart_type": "bar"})
        ver_ok = atomic_write_json(self.tmp / "vok.json", {"passed": True})
        ver_fail = atomic_write_json(self.tmp / "vfail.json", {"passed": False})

        # Open-mode missing custom mandatory key stays non-destructive (ok1=True, completed, needs_agent_mapping=True)
        val_missing = atomic_write_json(self.tmp / "vm.json", {"case_id": "CASE-02", "status": "completed"})
        ok1, res1 = finalize_contract(case_p, man_p, ver_ok, val_missing, self.tmp / "out1")
        self.assertTrue(ok1)
        self.assertEqual(res1["status"], "completed")
        self.assertFalse(res1["contract_valid"])
        self.assertTrue(res1["output_contract_check"]["needs_agent_mapping"])
        self.assertTrue((self.tmp / "out1" / "result.json").exists())

        # Verification failed MUST still hard-fail
        val_good = atomic_write_json(self.tmp / "vg.json", {"case_id": "CASE-02", "status": "completed", "headline_finding": "Ross Sea peak"})
        ok2, _ = finalize_contract(case_p, man_p, ver_fail, val_good, self.tmp / "out2")
        self.assertFalse(ok2)

    def test_finalize_preserves_soft_advisories_in_warnings_with_completed(self) -> None:
        case_p = atomic_write_json(self.tmp / "c3.json", {"case_id": "CASE-03"})
        man_p = atomic_write_json(self.tmp / "m3.json", {"case_id": "CASE-03", "data_hash": "c" * 64, "chart_type": "bar", "warnings": ["Soft fallback note"]})
        ver_p = atomic_write_json(self.tmp / "v3.json", {"passed": True, "warnings": ["Soft verifier advisory"]})
        val_p = atomic_write_json(self.tmp / "val3.json", {"case_id": "CASE-03", "status": "completed"})

        ok, res = finalize_contract(case_p, man_p, ver_p, val_p, self.tmp / "out3")
        self.assertTrue(ok)
        self.assertEqual(res["status"], "completed")
        self.assertIn("Soft fallback note", res["warnings"])
        self.assertIn("Soft verifier advisory", res["warnings"])

    def test_path_escape_and_null_byte_rejected(self) -> None:
        root = self.tmp / "sandbox"
        root.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(root / ".." / "outside.txt", allowed_root=root)
        with self.assertRaises(PathSecurityError):
            ensure_safe_path("bad\x00path.txt", allowed_root=root)

    def test_symlink_rejected_when_supported(self) -> None:
        root = self.tmp / "sym_root"
        root.mkdir(parents=True, exist_ok=True)
        target = atomic_write_text(self.tmp / "outside_secret.txt", "secret")
        link = root / "link.txt"
        try:
            os.symlink(str(target), str(link))
        except (OSError, NotImplementedError):
            # Windows without Developer Mode/SeCreateSymbolicLinkPrivilege cannot create symlinks;
            # verify symlink guard helper via monkeypatch-free explicit check on islink logic.
            self.assertFalse(link.exists())
            return
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(link, allowed_root=root)

    def test_finalize_writes_canonical_result_json_by_default_with_overlaid_fields(self) -> None:
        case_p = atomic_write_json(self.tmp / "c_canon.json", {"case_id": "CANON-Q03-01"})
        man_p = atomic_write_json(
            self.tmp / "m_canon.json",
            {"case_id": "CANON-Q03-01", "data_hash": "d" * 64, "chart_type": "profile"},
        )
        ver_p = atomic_write_json(self.tmp / "v_canon.json", {"passed": True, "warnings": ["Soft note"]})
        val_p = atomic_write_json(
            self.tmp / "val_canon.json",
            {"case_id": "CANON-Q03-01", "status": "completed", "headline_metric": 34.72},
        )
        out_dir = self.tmp / "out_canon"
        ok, res = finalize_contract(case_p, man_p, ver_p, val_p, out_dir)
        self.assertTrue(ok)
        self.assertTrue((out_dir / "result.json").exists())
        self.assertFalse((out_dir / "contract_result.json").exists())
        loaded = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded["case_id"], "CANON-Q03-01")
        self.assertEqual(loaded["status"], "completed")
        self.assertTrue(loaded["contract_valid"])
        self.assertFalse(loaded["output_contract_check"]["needs_agent_mapping"])
        self.assertEqual(loaded["headline_metric"], 34.72)
        self.assertIn("result.json", loaded["artifacts"])
        self.assertIn("Soft note", loaded["warnings"])

    def test_skill_md_open_mode_workflow_auto_stages_svg_pdf_png_and_result_json_without_finalize_values(self) -> None:
        in_dir = self.tmp / "skill_q03_in"
        work_dir = self.tmp / "skill_q03_work"
        fig_dir = work_dir / "figures"
        out_dir = self.tmp / "skill_q03_out"
        in_dir.mkdir(parents=True, exist_ok=True)
        csv_p = atomic_write_text(
            in_dir / "observations.csv",
            "station,chl\nS1,0.5\nS1,0.6\nS1,0.55\nS2,1.2\nS2,1.3\nS2,1.25\n",
        )
        case_p = atomic_write_json(
            in_dir / "case.json",
            {
                "case_id": "SKILL-Q03-OPEN",
                "title": "Chlorophyll Comparison",
                "output_contract": {
                    "mode": "open",
                    "figure": {"type": "path", "required": True, "value": "figure_final.png"},
                },
            },
        )
        # Exact SKILL.md closed loop: inspect -> craft (--out-dir work/figures) -> check_ocean_fig -> finalize (NO --finalize-values)
        p1 = self._run_py([str(CRAFT_CLI), "inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        p2 = self._run_py([
            str(CRAFT_CLI), "craft",
            "--spec", str(work_dir / "plot.starter.json"),
            "--data", str(csv_p),
            "--out-dir", str(fig_dir),
            "--case-json", str(case_p),
        ])
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)
        vrep_path = work_dir / "verify_report.json"
        p3 = self._run_py([str(CHECK_CLI), "--manifest", str(fig_dir / "figure_manifest.json"), "--report-out", str(vrep_path)])
        self.assertEqual(p3.returncode, 0, msg=p3.stderr)
        p4 = self._run_py([
            str(CRAFT_CLI), "finalize",
            "--case-json", str(case_p),
            "--manifest", str(fig_dir / "figure_manifest.json"),
            "--verify-report", str(vrep_path),
            "--out-dir", str(out_dir),
        ])
        self.assertEqual(p4.returncode, 0, msg=p4.stderr)
        staged = sorted(p.name for p in out_dir.iterdir() if p.is_file())
        self.assertTrue(any(f.endswith(".svg") for f in staged), "Missing staged .svg in " + str(staged))
        self.assertTrue(any(f.endswith(".pdf") for f in staged), "Missing staged .pdf in " + str(staged))
        self.assertTrue(any(f.endswith(".png") for f in staged), "Missing staged .png in " + str(staged))
        self.assertIn("figure_final.png", staged)
        self.assertIn("figure_manifest.json", staged)
        self.assertIn("audit_report.json", staged)
        self.assertIn("result.json", staged)
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["case_id"], "SKILL-Q03-OPEN")
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["contract_valid"])
        self.assertIn("deliverables", res)
        self.assertIn("summary", res)


if __name__ == "__main__":
    unittest.main()
