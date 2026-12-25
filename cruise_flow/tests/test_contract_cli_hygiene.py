import sys; sys.dont_write_bytecode = True
"""Tests for Harbor contracts, resources.yaml discovery, CLI subcommands, and stdlib safety."""

import ast
import json
import os
import subprocess
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import io_safety
from core.contract import (
    ContractValidationError,
    discover_resources_yaml,
    evaluate_output_contract,
    finalize_contract_outputs,
    get_contract_mode,
)
from core.io_safety import (
    PathSafetyError,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    make_temp_dir,
    safe_resolve_within,
)
from selftest.ocean_probes import _build_synthetic_expedition
from tools import cruise_flow


class TestContractCliAndHygiene(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("cmf_test_cc_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_01_resources_yaml_scans_all_canonical_and_custom_paths(self) -> None:
        in_dir = self.tmp / "input"
        work_dir = self.tmp / "work"
        extra_dir = self.tmp / "custom_env"
        (in_dir / "inbox" / "environment").mkdir(parents=True, exist_ok=True)
        extra_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(in_dir / "inbox" / "environment" / "resources.yaml", "vessel: R/V Challenger\n")
        atomic_write_text(extra_dir / "resources.yaml", "transect: SR03\n")

        info = discover_resources_yaml(in_dir, work_dir, extra_dirs=[extra_dir])
        checked_norm = [p.replace("\\", "/") for p in info["checked_paths"]]
        self.assertIn("/app/environment/resources.yaml", checked_norm)
        self.assertIn("/input/environment/resources.yaml", checked_norm)
        self.assertIn("inbox/environment/resources.yaml", checked_norm)
        self.assertEqual(len(info["found_paths"]), 2)
        self.assertEqual(info["resources"]["vessel"], "R/V Challenger")
        self.assertEqual(info["resources"]["transect"], "SR03")

    def test_02_stdlib_yaml_fallback_parser(self) -> None:
        yml = self.tmp / "res.yaml"
        atomic_write_text(
            yml,
            "# Comment\nvessel: R/V Atlantis\nworkers: 4\nactive: true\nsections:\n  - Kuroshio\n  - SouthernOcean\n",
        )
        orig_has, orig_mod = io_safety.HAS_PYYAML, io_safety._pyyaml
        try:
            io_safety.HAS_PYYAML = False
            io_safety._pyyaml = None
            data, backend = io_safety.load_yaml_file(yml)
        finally:
            io_safety.HAS_PYYAML, io_safety._pyyaml = orig_has, orig_mod

        self.assertEqual(backend, "stdlib")
        self.assertEqual(data["vessel"], "R/V Atlantis")
        self.assertEqual(data["workers"], 4)
        self.assertIs(data["active"], True)
        self.assertEqual(data["sections"], ["Kuroshio", "SouthernOcean"])

    def test_03_contract_mode_detection(self) -> None:
        self.assertEqual(get_contract_mode(None), "open")
        self.assertEqual(get_contract_mode({"mode": "open"}), "open")
        self.assertEqual(get_contract_mode({"allowed_files": ["out.json"]}), "strict")
        self.assertEqual(get_contract_mode({"mode": "strict"}), "strict")

    def test_04_strict_contract_evaluate_flags_needs_agent_mapping(self) -> None:
        out_dir = self.tmp / "strict_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        ev = evaluate_output_contract(out_dir, {"mode": "strict", "allowed_files": ["a.json"]})
        self.assertTrue(ev["needs_agent_mapping"])
        self.assertFalse(ev["contract_valid"])

    def test_05_inspect_always_exits_0_even_on_empty_dir(self) -> None:
        empty_in = self.tmp / "empty_in"
        work = self.tmp / "empty_work"
        empty_in.mkdir(parents=True, exist_ok=True)
        rc = cruise_flow.main(["inspect", "--input-dir", str(empty_in), "--work-dir", str(work)])
        self.assertEqual(rc, 0)
        self.assertTrue((work / "flow_digest.md").exists())
        self.assertTrue((work / "flow.starter.json").exists())

    def test_06_finalize_refuses_without_audit_report(self) -> None:
        in_dir = self.tmp / "in"
        work_dir = self.tmp / "work"
        out_dir = self.tmp / "out"
        spec = _build_synthetic_expedition(in_dir, strict_contract=True)
        self.assertEqual(cruise_flow.main([
            "run", "--input-dir", str(in_dir), "--spec", str(spec),
            "--work-dir", str(work_dir), "--output-dir", str(out_dir),
        ]), 0)
        fv = work_dir / "fv.json"
        atomic_write_json(fv, {"case_id": "OCEAN-Q04-PROBE-001", "reg_slope": -5.0, "cleaned_data_sha256": "x"})
        with self.assertRaises(ContractValidationError):
            finalize_contract_outputs(work_dir, out_dir, fv, in_dir, require_audit=True)

    def test_07_finalize_refuses_disallowed_file_in_strict_files_map(self) -> None:
        in_dir = self.tmp / "in2"
        work_dir = self.tmp / "work2"
        out_dir = self.tmp / "out2"
        spec = _build_synthetic_expedition(in_dir, strict_contract=True)
        self.assertEqual(cruise_flow.main([
            "run", "--input-dir", str(in_dir), "--spec", str(spec),
            "--work-dir", str(work_dir), "--output-dir", str(out_dir),
        ]), 0)
        self.assertEqual(cruise_flow.main(["audit", "--work-dir", str(work_dir), "--output-dir", str(out_dir)]), 0)
        reg = json.loads((work_dir / "artifacts" / "metrics_registry.json").read_text(encoding="utf-8"))
        fv = work_dir / "fv_bad_file.json"
        atomic_write_json(fv, {
            "case_id": "OCEAN-Q04-PROBE-001",
            "reg_slope": reg["metrics"]["reg_slope"]["value"],
            "cleaned_data_sha256": reg["cleaned_data_sha256"],
            "files": {"unauthorized.txt": "nope\n"},
        })
        with self.assertRaises(ContractValidationError):
            finalize_contract_outputs(work_dir, out_dir, fv, in_dir)

    def test_08_finalize_strict_with_explicit_files_map_and_cli_exit_0(self) -> None:
        in_dir = self.tmp / "in3"
        work_dir = self.tmp / "work3"
        out_dir = self.tmp / "out3"
        spec = _build_synthetic_expedition(in_dir, strict_contract=True)
        self.assertEqual(cruise_flow.main([
            "run", "--input-dir", str(in_dir), "--spec", str(spec),
            "--work-dir", str(work_dir), "--output-dir", str(out_dir),
        ]), 0)
        self.assertEqual(cruise_flow.main(["audit", "--work-dir", str(work_dir), "--output-dir", str(out_dir)]), 0)
        reg = json.loads((work_dir / "artifacts" / "metrics_registry.json").read_text(encoding="utf-8"))
        fv = work_dir / "fv_good.json"
        atomic_write_json(fv, {
            "case_id": "OCEAN-Q04-PROBE-001",
            "reg_slope": reg["metrics"]["reg_slope"]["value"],
            "cleaned_data_sha256": reg["cleaned_data_sha256"],
            "files": {
                "deliverable.json": {
                    "case_id": "OCEAN-Q04-PROBE-001",
                    "reg_slope": reg["metrics"]["reg_slope"]["value"],
                    "cleaned_data_sha256": reg["cleaned_data_sha256"],
                },
                "executive_summary.md": "# Summary\nHydrated complete.\n",
            },
        })
        rc = cruise_flow.main([
            "finalize", "--input-dir", str(in_dir), "--work-dir", str(work_dir),
            "--output-dir", str(out_dir), "--finalize-values", str(fv),
        ])
        self.assertEqual(rc, 0)
        fin = json.loads((work_dir / "finalize_report.json").read_text(encoding="utf-8"))
        self.assertEqual(fin["status"], "completed")
        self.assertTrue(fin["output_contract_check"]["contract_valid"])

    def test_09_open_mode_idempotent_rerun_produces_identical_hashes(self) -> None:
        in_dir = self.tmp / "in4"
        work_dir = self.tmp / "work4"
        out_dir = self.tmp / "out4"
        spec = _build_synthetic_expedition(in_dir, strict_contract=False)
        for _ in range(2):
            rc = cruise_flow.main([
                "run", "--input-dir", str(in_dir), "--spec", str(spec),
                "--work-dir", str(work_dir), "--output-dir", str(out_dir),
            ])
            self.assertEqual(rc, 0)
        r1 = (work_dir / "artifacts" / "report.md").read_bytes()
        c1 = (work_dir / "artifacts" / "cleaned.csv").read_bytes()
        rc = cruise_flow.main([
            "run", "--input-dir", str(in_dir), "--spec", str(spec),
            "--work-dir", str(work_dir), "--output-dir", str(out_dir),
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(r1, (work_dir / "artifacts" / "report.md").read_bytes())
        self.assertEqual(c1, (work_dir / "artifacts" / "cleaned.csv").read_bytes())

    def test_10_path_escape_and_null_byte_blocked(self) -> None:
        box = self.tmp / "box"
        box.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(PathSafetyError):
            safe_resolve_within(box, "../../outside.txt")
        with self.assertRaises(PathSafetyError):
            safe_resolve_within(box, "bad\x00name.txt")

    def test_11_cli_help_works_with_optional_libs_import_blocked(self) -> None:
        # Block numpy, scipy, matplotlib, PIL, and yaml at import time via meta_path hook.
        code = (
            "import sys; sys.dont_write_bytecode = True\n"
            "BLOCKED = {'numpy', 'scipy', 'matplotlib', 'PIL', 'yaml'}\n"
            "class Blocker:\n"
            "    def find_spec(self, fullname, path, target=None):\n"
            "        if fullname.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('blocked:' + fullname)\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "import runpy\n"
            "sys.argv = [r'%s', '--help']\n"
            "try:\n"
            "    runpy.run_path(r'%s', run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    raise SystemExit(exc.code)\n"
        ) % (str(SKILL_ROOT / "tools" / "cruise_flow.py"), str(SKILL_ROOT / "tools" / "cruise_flow.py"))
        proc = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cruise_flow.py", proc.stdout)

    def test_12_package_hygiene_extensions_lf_utf8_line1_and_no_forbidden_imports(self) -> None:
        allowed_exts = {".md", ".py", ".json", ".txt", ".csv"}
        forbidden_imports = {"urllib", "winreg", "ctypes", "socket", "http", "ftplib", "requests", "httpx", "cv2"}
        # Construct forbidden tempdir method names via split strings so literals never appear.
        bad_td_1 = "Temporary" + "Directory"
        bad_td_2 = "mkd" + "temp"

        all_files = []
        for dirpath, dirnames, filenames in os.walk(str(SKILL_ROOT), followlinks=False):
            self.assertNotIn("__pycache__", dirnames)
            for fn in filenames:
                fp = Path(dirpath) / fn
                self.assertFalse(os.path.islink(str(fp)))
                all_files.append(fp)

        self.assertLessEqual(len(all_files), 45)
        total_bytes = sum(p.stat().st_size for p in all_files)
        self.assertLess(total_bytes, 1500000)

        for fp in all_files:
            self.assertIn(fp.suffix.lower(), allowed_exts, "Bad extension: %s" % fp)
            raw = fp.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM in %s" % fp)
            self.assertNotIn(b"\r\n", raw, "CRLF line endings in %s" % fp)
            text = raw.decode("utf-8")
            self.assertNotIn(bad_td_1, text, "Forbidden tempdir token in %s" % fp)
            self.assertNotIn(bad_td_2, text, "Forbidden tempdir token in %s" % fp)
            if fp.suffix == ".py":
                first_line = text.splitlines()[0] if text.splitlines() else ""
                self.assertEqual(first_line, "import sys; sys.dont_write_bytecode = True", "Bad line 1 in %s" % fp)
                tree = ast.parse(text, filename=str(fp))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            root_mod = alias.name.split(".")[0]
                            self.assertNotIn(root_mod, forbidden_imports, "Forbidden import %s in %s" % (root_mod, fp))
                    elif isinstance(node, ast.ImportFrom):
                        if node.module:
                            root_mod = node.module.split(".")[0]
                            self.assertNotIn(root_mod, forbidden_imports, "Forbidden import %s in %s" % (root_mod, fp))
                            if node.module == "__future__":
                                for alias in node.names:
                                    self.assertNotEqual(alias.name, "annotations", "from __future__ import annotations in %s" % fp)

    def test_13_skill_md_frontmatter_and_line_budget(self) -> None:
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        lines = skill_text.splitlines()
        self.assertGreaterEqual(len(lines), 50)
        self.assertLessEqual(len(lines), 105)
        self.assertEqual(lines[0], "---")
        self.assertIn("name: cruise-multi-flow", skill_text)
        self.assertIn("description:", skill_text)
        self.assertFalse((SKILL_ROOT / "BENCHMARK.md").exists())
        self.assertFalse((SKILL_ROOT / "benchmarks").exists())
        self.assertTrue((SKILL_ROOT / "LICENSE.txt").exists())
        self.assertFalse((SKILL_ROOT / "LICENSE").exists())

    def test_14_submission_md_has_three_required_sections(self) -> None:
        sub_text = (SKILL_ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
        self.assertIn("## Good Task", sub_text)
        self.assertIn("## Good Artifact", sub_text)
        self.assertIn("## Good Results", sub_text)
        self.assertIn("selftest/ocean_probes.py", sub_text)

    def test_15_full_pipeline_runs_with_optional_libs_blocked(self) -> None:
        in_dir = self.tmp / "stdlib_in"
        work_dir = self.tmp / "stdlib_work"
        out_dir = self.tmp / "stdlib_out"
        spec = _build_synthetic_expedition(in_dir, strict_contract=False)
        code = (
            "import sys; sys.dont_write_bytecode = True\n"
            "BLOCKED = {'numpy', 'scipy', 'matplotlib', 'PIL', 'yaml'}\n"
            "class Blocker:\n"
            "    def find_spec(self, fullname, path, target=None):\n"
            "        if fullname.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('blocked:' + fullname)\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "sys.path.insert(0, r'%s')\n"
            "from tools import cruise_flow\n"
            "assert cruise_flow.main(['inspect', '--input-dir', r'%s', '--work-dir', r'%s']) == 0\n"
            "assert cruise_flow.main(['run', '--input-dir', r'%s', '--spec', r'%s', '--work-dir', r'%s', '--output-dir', r'%s']) == 0\n"
            "assert cruise_flow.main(['audit', '--work-dir', r'%s', '--output-dir', r'%s']) == 0\n"
        ) % (
            str(SKILL_ROOT), str(in_dir), str(work_dir),
            str(in_dir), str(spec), str(work_dir), str(out_dir),
            str(work_dir), str(out_dir),
        )
        proc = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        run_sum = json.loads((work_dir / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(run_sum["status"], "completed")
        self.assertEqual(run_sum["stages"]["stage4_svg_count"], 2)
        self.assertEqual(run_sum["stages"]["stage4_png_count"], 0)
        self.assertTrue(any("matplotlib" in w.lower() for w in run_sum["warnings"]))

    def test_16_open_mode_emits_canonical_result_json_with_overlaid_finalize_values(self) -> None:
        in_dir = self.tmp / "canon_in"
        work_dir = self.tmp / "canon_work"
        out_dir = self.tmp / "canon_out"
        spec = _build_synthetic_expedition(in_dir, strict_contract=False)
        self.assertEqual(
            cruise_flow.main([
                "run", "--input-dir", str(in_dir), "--spec", str(spec),
                "--work-dir", str(work_dir), "--output-dir", str(out_dir),
            ]),
            0,
        )
        self.assertTrue((out_dir / "result.json").exists())
        self.assertEqual(cruise_flow.main(["audit", "--work-dir", str(work_dir), "--output-dir", str(out_dir)]), 0)
        fv = work_dir / "fv_open.json"
        atomic_write_json(fv, {"case_id": "OCEAN-Q04-PROBE-001", "custom_metric": 42.5})
        self.assertEqual(
            cruise_flow.main([
                "finalize", "--input-dir", str(in_dir), "--work-dir", str(work_dir),
                "--output-dir", str(out_dir), "--finalize-values", str(fv),
            ]),
            0,
        )
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["case_id"], "OCEAN-Q04-PROBE-001")
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["contract_valid"])
        self.assertFalse(res["output_contract_check"]["needs_agent_mapping"])
        self.assertEqual(res["custom_metric"], 42.5)
        self.assertIn("report.md", res["artifacts"])
        self.assertIsInstance(res["warnings"], list)
        self.assertTrue((work_dir / "finalize_report.json").exists())

    def test_17_open_mode_unmapped_required_fields_still_delivers_result_json(self) -> None:
        in_dir = self.tmp / "open_rf_in"
        work_dir = self.tmp / "open_rf_work"
        out_dir = self.tmp / "open_rf_out"
        spec = _build_synthetic_expedition(in_dir, strict_contract=False)
        case_p = in_dir / "case.json"
        case_obj = json.loads(case_p.read_text(encoding="utf-8"))
        case_obj["output_contract"] = {"mode": "open", "required_fields": ["unmapped_domain_verdict"]}
        atomic_write_json(case_p, case_obj)
        self.assertEqual(
            cruise_flow.main([
                "run", "--input-dir", str(in_dir), "--spec", str(spec),
                "--work-dir", str(work_dir), "--output-dir", str(out_dir),
            ]),
            0,
        )
        self.assertEqual(cruise_flow.main(["audit", "--work-dir", str(work_dir), "--output-dir", str(out_dir)]), 0)
        self.assertEqual(
            cruise_flow.main([
                "finalize", "--input-dir", str(in_dir), "--work-dir", str(work_dir), "--output-dir", str(out_dir),
            ]),
            0,
        )
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "completed")
        self.assertFalse(res["contract_valid"])
        self.assertTrue(res["output_contract_check"]["needs_agent_mapping"])


if __name__ == "__main__":
    unittest.main()
