import sys; sys.dont_write_bytecode = True
"""Tests for dual-mode output_contract, --finalize-values, security, SVG, text_only, and CLI --help."""

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from typing import Any, List, Tuple
from unittest import mock

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import HAS_PIL
from core.contract import (
    ContractSecurityError,
    check_directory_symlinks,
    ensure_safe_path,
    ensure_safe_relative_name,
    managed_temp_dir,
    parse_output_contract,
)
from tools import reef_labels

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore


def _make_png(path: Path, width: int = 800, height: int = 500) -> None:
    if not HAS_PIL:
        raise RuntimeError("Pillow required for PNG fixtures.")
    img = Image.new("RGB", (width, height), (242, 249, 253))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), format="PNG")


def _cli(argv: List[str]) -> Tuple[int, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = reef_labels.main(argv)
    txt = buf.getvalue().strip()
    return (rc, json.loads(txt) if txt else {})


def _setup_case(root: Path, case_obj: dict, svg: bool = False) -> Tuple[Path, Path, Path, Path]:
    in_dir = root / "input"
    work_dir = root / "work"
    out_dir = root / "output"
    in_dir.mkdir(parents=True, exist_ok=True)
    if svg:
        art = in_dir / "reef.svg"
        art.write_text(
            '<svg xmlns="urn:marine:svg" width="600" height="320">'
            '<text x="30" y="60">Aragonite \u03a9_arag</text>'
            "</svg>\n",
            encoding="utf-8",
        )
        case_obj.setdefault("artwork", "reef.svg")
    else:
        art = in_dir / "reef.png"
        _make_png(art, 800, 500)
        case_obj.setdefault("artwork", "reef.png")
    (in_dir / "case.json").write_text(json.dumps(case_obj), encoding="utf-8")
    rc, _ = _cli(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
    assert rc == 0
    return (in_dir, work_dir, out_dir, art)


class TestContractAndFinalize(unittest.TestCase):
    def test_01_native_nested_output_contract_clean_3_file_delivery(self) -> None:
        with managed_temp_dir("reef_c01_") as root:
            in_dir, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c01-nested",
                    "labels": [{"tag": "L1", "action": "replace", "before": "Salinty", "after": "Salinity"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                    },
                },
            )
            attest = work_dir / "reading.json"
            attest.write_text(json.dumps({"L1": "Salinity"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(sorted(p.name for p in out_dir.iterdir()), ["figure.png", "labels_check.json", "result.json"])
            self.assertTrue((work_dir / "diff_heatmap.png").exists())

    def test_02_default_svg_delivery_and_native_text_verify(self) -> None:
        with managed_temp_dir("reef_c02_") as root:
            in_dir, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c02-svg",
                    "labels": [{"tag": "S1", "action": "formula", "before": "Omega", "after": "Aragonite \u03a9_arag"}],
                },
                svg=True,
            )
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(summary["all_verified"])
            self.assertTrue(summary["visual_verified"])
            self.assertTrue((out_dir / "figure.svg").exists())

    def test_03_open_contract_never_hides_fields_report_artifacts(self) -> None:
        with managed_temp_dir("reef_c03_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c03-open-preserve",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "Aragonite"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "fields": {"case_id": {"type": "string", "required": True}},
                        "report": {"format": "summary"},
                        "artifacts": {"figure": "figure.png"},
                    },
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "Aragonite"}), encoding="utf-8")
            rc, _ = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertIn("fields", res)
            self.assertIn("report", res)
            self.assertIn("artifacts", res)
            self.assertTrue(res["output_contract_check"]["contract_valid"])

    def test_04_open_contract_unmapped_required_custom_key_stays_completed_non_destructive(self) -> None:
        with managed_temp_dir("reef_c04_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c04-unmapped-req",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "Aragonite"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "fields": {"mean_dissolved_co2_uatm": {"type": "number", "required": True}},
                    },
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "Aragonite"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            occ = summary["output_contract_check"]
            self.assertFalse(occ["contract_valid"])
            self.assertIn("mean_dissolved_co2_uatm", occ["needs_agent_mapping"])
            self.assertTrue((out_dir / "figure.png").exists())

    def test_05_open_contract_unmapped_optional_key_sets_contract_valid_false_with_warning(self) -> None:
        with managed_temp_dir("reef_c05_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c05-unmapped-opt",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "Aragonite"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "fields": {"optional_cruise_note": {"type": "string", "required": False}},
                    },
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "Aragonite"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            occ = summary["output_contract_check"]
            self.assertFalse(occ["contract_valid"])
            self.assertIn("optional_cruise_note", occ["needs_agent_mapping"])

    def test_06_strict_allowlist_mode_diverts_extra_files_to_work(self) -> None:
        with managed_temp_dir("reef_c06_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c06-strict",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "Aragonite"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "allowed_files": ["figure.png", "labels_check.json"],
                    },
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "Aragonite"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in out_dir.iterdir()), ["figure.png", "labels_check.json"])
            self.assertEqual(summary["diverted_to_work"], ["result.json"])
            self.assertTrue((work_dir / "diverted_output" / "result.json").exists())

    def test_07_finalize_values_overlays_arbitrary_json_types(self) -> None:
        with managed_temp_dir("reef_c07_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c07-overlay",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "Aragonite"}],
                    "output_contract": {
                        "fields": {
                            "omega_min": {"type": "number", "required": True},
                            "depths": {"type": "array", "required": True},
                            "sensor": {"type": "object", "required": True},
                        }
                    },
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "Aragonite"}), encoding="utf-8")
            vals = work_dir / "vals.json"
            vals.write_text(
                json.dumps(
                    {
                        "case_id": "c07-overlay",
                        "omega_min": 1.84,
                        "depths": [50, 500, 2000],
                        "sensor": {"model": "SBE-911plus", "calibrated": True},
                        "cruise_label": "SCS-2026",
                    }
                ),
                encoding="utf-8",
            )
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--finalize-values", str(vals),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(summary["output_contract_check"]["contract_valid"])
            res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(res["omega_min"], 1.84)
            self.assertEqual(res["depths"], [50, 500, 2000])
            self.assertEqual(res["sensor"]["model"], "SBE-911plus")
            self.assertEqual(res["cruise_label"], "SCS-2026")

    def test_08_finalize_values_refuses_mismatched_case_id(self) -> None:
        with managed_temp_dir("reef_c08_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c08-expected", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "B"}), encoding="utf-8")
            bad_vals = work_dir / "bad.json"
            bad_vals.write_text(json.dumps({"case_id": "c08-OTHER", "omega": 2.1}), encoding="utf-8")
            rc, err = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--finalize-values", str(bad_vals),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 2)
            self.assertIn("CASE_ID_MISMATCH", err["message"])
            self.assertFalse((out_dir / "result.json").exists())

    def test_09_finalize_values_surfaces_unmapped_open_key_and_strict_mode_fails(self) -> None:
        with managed_temp_dir("reef_c09_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {
                    "case_id": "c09-forge",
                    "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}],
                    "output_contract": {"fields": {"required_metric": {"type": "number", "required": True}}},
                },
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "B"}), encoding="utf-8")
            forge_vals = work_dir / "forge.json"
            forge_vals.write_text(json.dumps({"case_id": "c09-forge", "status": "completed"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--finalize-values", str(forge_vals),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertFalse(summary["contract_valid"])
            self.assertIn("required_metric", summary["output_contract_check"]["needs_agent_mapping"])

    def test_10_attestation_mismatched_case_id_refused(self) -> None:
        with managed_temp_dir("reef_c10_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c10-real", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"case_id": "c10-wrong", "labels": {"L1": "B"}}), encoding="utf-8")
            rc, err = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 2)
            self.assertIn("CASE_ID_MISMATCH", err["message"])

    def test_11_idempotent_atomic_rerun_over_existing_output(self) -> None:
        with managed_temp_dir("reef_c11_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c11-idem", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "figure.png").write_bytes(b"stale-figure")
            (out_dir / "labels_check.json").write_text("stale", encoding="utf-8")
            (out_dir / "result.json").write_text("stale", encoding="utf-8")
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "B"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertEqual((out_dir / "figure.png").read_bytes(), art.read_bytes())

    def test_12_path_escape_and_absolute_contract_paths_rejected(self) -> None:
        with managed_temp_dir("reef_c12_") as root:
            with self.assertRaises(ContractSecurityError):
                ensure_safe_relative_name("../escape.png", root)
            with self.assertRaises(ContractSecurityError):
                ensure_safe_relative_name("/etc/passwd", root)
            with self.assertRaises(ContractSecurityError):
                ensure_safe_path(root / ".." / "outside.png", root)

    def test_13_symlink_rejection_guard(self) -> None:
        with managed_temp_dir("reef_c13_") as root:
            out_dir = root / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            target = root / "real.txt"
            target.write_text("real", encoding="utf-8")
            link = out_dir / "link.txt"
            created_real_symlink = False
            try:
                link.symlink_to(target)
                created_real_symlink = True
            except OSError:
                created_real_symlink = False

            if created_real_symlink:
                with self.assertRaises(ContractSecurityError):
                    check_directory_symlinks(out_dir)
                with self.assertRaises(ContractSecurityError):
                    ensure_safe_path(link, out_dir)
            else:
                # Deterministic symlink guard verification on restricted Windows privilege accounts
                fake_file = out_dir / "fake_link.txt"
                fake_file.write_text("x", encoding="utf-8")
                with mock.patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p.name == "fake_link.txt"):
                    with self.assertRaises(ContractSecurityError):
                        check_directory_symlinks(out_dir)
                    with self.assertRaises(ContractSecurityError):
                        ensure_safe_path(fake_file, out_dir)

    def test_14_graceful_text_only_mode_via_flag_and_capability_scope(self) -> None:
        with managed_temp_dir("reef_c14_") as root:
            in_dir, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c14-textonly", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--text-only",
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertFalse(summary["visual_verified"])
            self.assertIn("UNVERIFIABLE_BITMAP_OCR", summary["warnings"])

    def test_15_closed_loop_gate_disk_safety_net_best_effort_and_catastrophic_fail(self) -> None:
        with managed_temp_dir("reef_c15_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c15-gated", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            # 1. Omitting --attest on raster figure returns rc==2 while writing non-destructive disk safety net
            rc, summary = _cli(
                [
                    "finalize",
                    "--native-edit", str(art),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 2)
            self.assertTrue(summary.get("disk_safety_net_written"))
            self.assertIn("MISSING_VLM_ATTESTATION", summary.get("action_required", ""))
            self.assertFalse(summary["visual_verified"])
            disk_res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_res["status"], "completed")

            # 2. Label mismatch returns rc==2, auto-writes repair_prompt_auto.txt, and preserves disk safety net + dual schema
            (work_dir / "reading_final.json").write_text(json.dumps({"L1": "WRONG_TEXT"}), encoding="utf-8")
            rc_m, sum_m = _cli(
                [
                    "finalize",
                    "--native-edit", str(art),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_m, 2)
            self.assertIn("LABELS_NOT_ALL_VERIFIED", sum_m.get("action_required", ""))
            self.assertTrue((work_dir / "repair_prompt_auto.txt").exists())
            disk_res_m = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_res_m["status"], "completed")
            lc = json.loads((out_dir / "labels_check.json").read_text(encoding="utf-8"))
            self.assertEqual(lc["verified_count"], 0)
            self.assertEqual(lc["total_labels"], 1)
            self.assertEqual(lc["labels"], lc["checks"])
            self.assertEqual(lc["labels"][0]["id"], "L1")
            self.assertFalse(lc["labels"][0]["match"])

            # 3. Passing --best-effort exits 0 cleanly after bounded repair rounds
            rc_be, sum_be = _cli(
                [
                    "finalize",
                    "--native-edit", str(art),
                    "--best-effort",
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_be, 0)
            self.assertEqual(sum_be["status"], "completed")

            # 4. Catastrophic >5% aspect ratio drift MUST fail with status='failed' and exit 2 even with --best-effort
            bad_aspect = work_dir / "bad_aspect.png"
            _make_png(bad_aspect, 1200, 400)
            rc_bad, sum_bad = _cli(
                [
                    "finalize",
                    "--native-edit", str(bad_aspect),
                    "--best-effort",
                    "--output-dir", str(root / "out_bad"),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_bad, 2)
            self.assertEqual(sum_bad["status"], "failed")
            bad_disk = json.loads((root / "out_bad" / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(bad_disk["status"], "failed")

    def test_16_labels_check_json_contains_all_required_schema_keys(self) -> None:
        with managed_temp_dir("reef_c16_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c16-schema", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "B"}), encoding="utf-8")
            rc, _ = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            lc = json.loads((out_dir / "labels_check.json").read_text(encoding="utf-8"))
            expected_keys = {
                "case_id",
                "scenario",
                "target_language",
                "all_verified",
                "visual_verified",
                "total_labels",
                "verified_count",
                "pixel_guard",
                "labels",
            }
            self.assertTrue(expected_keys.issubset(set(lc.keys())))

    def test_17_parse_output_contract_open_vs_strict_modes(self) -> None:
        c_open = parse_output_contract({"figure": {"type": "path", "required": True, "value": "reef_out.png"}})
        self.assertEqual(c_open["mode"], "open")
        self.assertEqual(c_open["figure_filename"], "reef_out.png")

        c_svg = parse_output_contract(None, is_svg=True)
        self.assertEqual(c_svg["figure_filename"], "figure.svg")

        c_strict = parse_output_contract({"allowed_files": ["figure.png", "labels_check.json"]})
        self.assertEqual(c_strict["mode"], "strict")
        self.assertEqual(c_strict["allowed_files"], ["figure.png", "labels_check.json"])

    def test_18_pure_stdlib_cli_help_without_pil_numpy_yaml(self) -> None:
        blocker = (
            "import sys\n"
            "sys.dont_write_bytecode = True\n"
            "class _Block:\n"
            "    def find_spec(self, name, *a, **kw):\n"
            "        if name.split('.')[0] in ('PIL', 'numpy', 'yaml'):\n"
            "            raise ImportError('blocked')\n"
            "sys.meta_path.insert(0, _Block())\n"
            "import runpy\n"
            "target = sys.argv[1]\n"
            "sys.argv = [target, '--help']\n"
            "runpy.run_path(target, run_name='__main__')\n"
        )
        for script in ("tools/reef_labels.py", "tools/reef_pil_fix.py"):
            proc = subprocess.run(
                [sys.executable, "-B", "-c", blocker, str(_SKILL_ROOT / script)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, script + " --help failed without PIL/numpy/yaml: " + proc.stderr)
            self.assertIn("usage:", proc.stdout.lower())

    def test_19_absent_finalize_values_open_mode_converges_without_crash(self) -> None:
        with managed_temp_dir("reef_c19_") as root:
            _, work_dir, out_dir, art = _setup_case(
                root,
                {"case_id": "c19-open-absent-fv", "labels": [{"tag": "L1", "action": "replace", "before": "A", "after": "B"}]},
            )
            attest = work_dir / "r.json"
            attest.write_text(json.dumps({"L1": "B"}), encoding="utf-8")
            rc, summary = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--attest", str(attest),
                    "--finalize-values", str(work_dir / "nonexistent_contract_values.json"),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertIn("FINALIZE_VALUES_NOT_FOUND_OPEN_MODE_IGNORED", summary["warnings"])

    def test_20_empty_inspect_plan_subcommand_and_unchanged_image_gates(self) -> None:
        with managed_temp_dir("reef_c20_") as root:
            in_dir = root / "input"
            work_dir = root / "work"
            out_dir = root / "output"
            in_dir.mkdir(parents=True, exist_ok=True)
            art = in_dir / "figure.png"
            _make_png(art, 800, 500)
            from PIL import Image, ImageDraw  # type: ignore
            with Image.open(str(art)) as im:
                dr = ImageDraw.Draw(im)
                dr.rectangle([60, 60, 740, 440], outline=(11, 31, 58), width=3)
                dr.line([(90, 380), (320, 260), (540, 180), (700, 120)], fill=(14, 116, 144), width=5)
                dr.text((100, 90), "Salinty", fill=(11, 31, 58))
                im.save(str(art), format="PNG")
            (in_dir / "case.json").write_text(
                json.dumps({"case_id": "c20-empty-starter", "title": "\u4fee\u6b63\u6d41\u7a0b\u56fe\u4e2d\u7684\u6587\u5b57\u9519\u8bef"}),
                encoding="utf-8",
            )
            (in_dir / "task.md").write_text(
                "\u8bf7\u67e5\u770b\u539f\u56fe\u5e76\u4fee\u6b63\u56fe\u4e2d\u62fc\u5199\u9519\u8bef\uff0c\u4fdd\u6301\u80cc\u666f\u4e0e\u5e03\u5c40\u4e0d\u53d8\u3002\n",
                encoding="utf-8",
            )

            # 1. inspect exits 0 with plan_ready=False and explicit EMPTY_STARTER_PLAN guidance
            rc_i, ins = _cli(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
            self.assertEqual(rc_i, 0)
            self.assertFalse(ins["plan_ready"])
            self.assertIn("EMPTY_STARTER_PLAN", ins.get("action_required", ""))

            # 2. finalize refuses empty starter plan with rc==2
            rc_fe, fe = _cli(
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(art),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_fe, 2)
            self.assertEqual(fe.get("error_code"), "EMPTY_PLAN")

            # 3. plan subcommand refuses empty labels[] (rc==2), then succeeds on non-empty labels[]
            plan_path = work_dir / "plan.json"
            plan_path.write_text(json.dumps({"labels": []}), encoding="utf-8")
            rc_pe, pe = _cli(["plan", "--plan", str(plan_path), "--work-dir", str(work_dir)])
            self.assertEqual(rc_pe, 2)
            self.assertEqual(pe.get("error_code"), "EMPTY_PLAN")

            plan_path.write_text(
                json.dumps({"labels": [{"before": "Salinty", "after": "Salinity"}]}),
                encoding="utf-8",
            )
            rc_pk, pk = _cli(["plan", "--plan", str(plan_path), "--work-dir", str(work_dir)])
            self.assertEqual(rc_pk, 0)
            self.assertTrue(pk["plan_ready"])
            self.assertEqual(pk["label_count"], 1)
            compiled = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(compiled["case_id"], "c20-empty-starter")
            self.assertEqual(compiled["labels"][0]["tag"], "L1")
            self.assertEqual(compiled["labels"][0]["action"], "replace")
            self.assertEqual(compiled["labels"][0]["expected_text"], "Salinity")
            self.assertIn("Salinity", (work_dir / "locked_prompt.txt").read_text(encoding="utf-8"))

            # 4. Pixel-identical distinct candidate copy is rejected with UNCHANGED_IMAGE (rc==2)
            copied_cand = work_dir / "unchanged_copy.png"
            copied_cand.write_bytes(art.read_bytes())
            attest = work_dir / "reading_r1.json"
            attest.write_text(json.dumps({"L1": "Salinity"}), encoding="utf-8")
            rc_u, u_out = _cli(
                [
                    "finalize",
                    "--plan", str(plan_path),
                    "--native-edit", str(copied_cand),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_u, 2)
            self.assertEqual(u_out.get("error_code"), "UNCHANGED_IMAGE")

            # 5. Distinct edited candidate passes with rc==0 and emits dual labels[] + checks[] schema
            edited_cand = work_dir / "edited_cand.png"
            edited_cand.write_bytes(art.read_bytes())
            with Image.open(str(edited_cand)) as im:
                dr = ImageDraw.Draw(im)
                dr.rectangle([95, 85, 220, 115], fill=(242, 249, 253))
                dr.text((100, 90), "Salinity", fill=(11, 31, 58))
                im.save(str(edited_cand), format="PNG")
            rc_ok, ok_out = _cli(
                [
                    "finalize",
                    "--plan", str(plan_path),
                    "--native-edit", str(edited_cand),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_ok, 0)
            self.assertEqual(ok_out["status"], "completed")
            self.assertTrue(ok_out["all_verified"])
            lc = json.loads((out_dir / "labels_check.json").read_text(encoding="utf-8"))
            self.assertEqual(lc["labels"], lc["checks"])
            self.assertEqual(lc["checks"][0]["id"], "L1")
            self.assertTrue(lc["checks"][0]["match"])

            # 6. Verify 5D provenance trio & flat + nested --finalize-values compatibility
            fv_nested = work_dir / "fv_mixed.json"
            fv_nested.write_text(
                json.dumps(
                    {
                        "case_id": "c20-empty-starter",
                        "flat_tag": "ok_flat",
                        "values": {"nested_score": 0.99},
                    }
                ),
                encoding="utf-8",
            )
            rc_fv, _ = _cli(
                [
                    "finalize",
                    "--plan", str(plan_path),
                    "--native-edit", str(edited_cand),
                    "--attest", str(attest),
                    "--finalize-values", str(fv_nested),
                    "--input-dir", str(in_dir),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ]
            )
            self.assertEqual(rc_fv, 0)
            res_p = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(res_p["status"], "completed")
            self.assertEqual(res_p["flat_tag"], "ok_flat")
            self.assertEqual(res_p["nested_score"], 0.99)
            self.assertIn("figure.png", res_p["sources"])
            self.assertIsInstance(res_p["uncertainty"], str)
            self.assertTrue(len(res_p["uncertainty"]) > 10)
            self.assertTrue(any(c["path"] == "figure.png" and c["operation"] == "publish" for c in res_p["change_record"]))
            self.assertIn("figure.png", res_p["artifact_sha256"])
            self.assertIn("labels_check.json", res_p["artifact_sha256"])


if __name__ == "__main__":
    unittest.main()
