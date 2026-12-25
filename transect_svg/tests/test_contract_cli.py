import sys; sys.dont_write_bytecode = True
"""Unit tests for core.contract and tools.sync_transect CLI."""

import io
import json
import secrets
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import List, Tuple
from unittest.mock import patch

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import (
    ContractError,
    atomic_write_text,
    check_output_contract,
    discover_resources_yaml,
    inspect_workspace,
    merge_spec_with_discovery,
    parse_simple_yaml,
    validate_and_finalize,
    validate_safe_output_path,
)
from core.svg_compose import file_sha256
from tools.sync_transect import main as cli_main


def _tmp_dir(prefix: str) -> Path:
    d = Path(tempfile.gettempdir()).resolve() / (prefix + secrets.token_hex(6))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run_cli(argv: List[str]) -> Tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class TestContractAndCli(unittest.TestCase):
    def test_parse_simple_yaml_nested_dicts_lists_comments(self) -> None:
        yaml_txt = (
            "# Cruise config\n"
            "cruise:\n"
            "  name: Kuroshio-26  # inline comment\n"
            "  depth_limit: 6000\n"
            "  active: true\n"
            "  instruments:\n"
            "    - CTD-SBE911\n"
            "    - ROV-Jason\n"
        )
        parsed = parse_simple_yaml(yaml_txt)
        self.assertEqual(parsed["cruise"]["name"], "Kuroshio-26")
        self.assertEqual(parsed["cruise"]["depth_limit"], 6000)
        self.assertIs(parsed["cruise"]["active"], True)
        self.assertEqual(parsed["cruise"]["instruments"], ["CTD-SBE911", "ROV-Jason"])

    def test_inspect_discovers_all_three_canonical_resources_yaml_paths(self) -> None:
        tmp = _tmp_dir("test_res3_")
        try:
            for rel in (
                "app/environment/resources.yaml",
                "input/environment/resources.yaml",
                "inbox/environment/resources.yaml",
            ):
                p = tmp / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("source: {}\n".format(rel), encoding="utf-8")
            found = discover_resources_yaml(tmp)
            found_sources = [f["parsed"].get("source") for f in found]
            self.assertIn("app/environment/resources.yaml", found_sources)
            self.assertIn("input/environment/resources.yaml", found_sources)
            self.assertIn("inbox/environment/resources.yaml", found_sources)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_inspect_writes_digest_and_starter_json_and_exits_zero(self) -> None:
        tmp = _tmp_dir("test_inspect_")
        try:
            (tmp / "series").mkdir()
            (tmp / "icons").mkdir()
            (tmp / "series" / "transect_1.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400">'
                '<text x="10" y="20">Kuroshio</text><text x="10" y="50">Depth</text></svg>',
                encoding="utf-8",
            )
            (tmp / "icons" / "rov_icon.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="20" height="10"/></svg>',
                encoding="utf-8",
            )
            wdir = tmp / "work"
            rc, out_txt, _ = _run_cli(["inspect", "--root", str(tmp), "--work-dir", str(wdir)])
            self.assertEqual(rc, 0)
            rep = json.loads(out_txt)
            self.assertEqual(len(rep["series_svgs"]), 1)
            self.assertEqual(len(rep["icon_svgs"]), 1)
            self.assertTrue((wdir / "series_digest.md").exists())
            self.assertTrue((wdir / "series.starter.json").exists())
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_spec_precedence_never_overwritten_by_discovery(self) -> None:
        explicit = {
            "case_id": "custom-case",
            "series_svgs": ["only_one.svg"],
            "palette": {"primary_data": "#010203"},
        }
        discovered = {
            "case_id": "auto-case",
            "series_svgs": ["a.svg", "b.svg"],
            "icon_svgs": ["icon.svg"],
            "palette": {"primary_data": "#0b4f6c", "highlight": "#d95d39"},
        }
        merged, trace = merge_spec_with_discovery(explicit, discovered)
        self.assertEqual(merged["case_id"], "custom-case")
        self.assertEqual(merged["series_svgs"], ["only_one.svg"])
        self.assertEqual(merged["icon_svgs"], ["icon.svg"])
        self.assertEqual(merged["palette"]["primary_data"], "#010203")
        self.assertEqual(merged["palette"]["highlight"], "#d95d39")
        self.assertEqual(trace["series_svgs"], "explicit_spec")
        self.assertEqual(trace["icon_svgs"], "auto_discovered")

    def test_dual_output_contract_open_mode_vs_strict_allowlist(self) -> None:
        tmp = _tmp_dir("test_contract_")
        try:
            f1 = tmp / "fig1.svg"
            f1.write_text("<svg/>", encoding="utf-8")
            open_res = check_output_contract(tmp, [f1], {"mode": "open", "allowed_files": []})
            self.assertTrue(open_res["contract_valid"])
            self.assertFalse(open_res["needs_agent_mapping"])

            strict_ok = check_output_contract(tmp, [f1], {"mode": "strict_allowlist", "allowed_files": ["fig1.svg"]})
            self.assertTrue(strict_ok["contract_valid"])
            self.assertFalse(strict_ok["needs_agent_mapping"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_strict_allowlist_needs_agent_mapping_when_unmapped(self) -> None:
        tmp = _tmp_dir("test_strict_map_")
        try:
            f1 = tmp / "raw_name.svg"
            f1.write_text("<svg/>", encoding="utf-8")
            res = check_output_contract(tmp, [f1], {"mode": "strict_allowlist", "allowed_files": ["expected_fig.svg"]})
            self.assertFalse(res["contract_valid"])
            self.assertTrue(res["needs_agent_mapping"])
            self.assertEqual(res["unexpected_files"], ["raw_name.svg"])
            self.assertEqual(res["missing_files"], ["expected_fig.svg"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_validate_safe_output_path_rejects_traversal_and_absolute_escape(self) -> None:
        tmp = _tmp_dir("test_escape_")
        try:
            with self.assertRaises(ContractError):
                validate_safe_output_path(tmp, "../outside.svg")
            outside = tmp.parent / "sibling_escape.svg"
            with self.assertRaises(ContractError):
                validate_safe_output_path(tmp, str(outside))
            safe = validate_safe_output_path(tmp, "sub/fig1.svg")
            self.assertEqual(safe, tmp / "sub" / "fig1.svg")
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_validate_safe_output_path_rejects_symlink(self) -> None:
        tmp = _tmp_dir("test_symlink_")
        try:
            target = tmp / "linked.svg"
            with patch.object(Path, "is_symlink", return_value=True):
                with self.assertRaises(ContractError) as ctx:
                    validate_safe_output_path(tmp, str(target))
                self.assertIn("SYMLINK_REJECTED", str(ctx.exception))
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_atomic_write_text_utf8_lf_and_idempotent(self) -> None:
        tmp = _tmp_dir("test_atomic_")
        try:
            dest = tmp / "out.svg"
            h1 = atomic_write_text(dest, "line1\r\nline2\r\n", root=tmp)
            raw = dest.read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            h2 = atomic_write_text(dest, "line1\nline2\n", root=tmp)
            self.assertEqual(h1, h2)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_finalize_rejects_case_id_mismatch_and_missing_keys(self) -> None:
        tmp = _tmp_dir("test_fin_rej_")
        try:
            out_dir = tmp / "out"
            out_dir.mkdir()
            (out_dir / "fig1.svg").write_text("<svg/>", encoding="utf-8")

            bad_cid = tmp / "bad_cid.json"
            bad_cid.write_text(json.dumps({"case_id": "wrong", "status": "completed", "outputs": ["fig1.svg"]}), encoding="utf-8")
            with self.assertRaises(ContractError) as c1:
                validate_and_finalize(tmp, out_dir, bad_cid, expected_case_id="right")
            self.assertIn("CASE_ID_MISMATCH", str(c1.exception))

            no_out = tmp / "no_out.json"
            no_out.write_text(json.dumps({"case_id": "right", "status": "completed"}), encoding="utf-8")
            with self.assertRaises(ContractError) as c2:
                validate_and_finalize(tmp, out_dir, no_out, expected_case_id="right")
            self.assertIn("MISSING_MANDATORY_KEY", str(c2.exception))
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_finalize_strict_mode_keeps_output_dir_clean(self) -> None:
        tmp = _tmp_dir("test_fin_strict_")
        try:
            out_dir = tmp / "out"
            out_dir.mkdir()
            (out_dir / "fig1.svg").write_text("<svg/>", encoding="utf-8")
            vals = tmp / "values.json"
            vals.write_text(json.dumps({"case_id": "c1", "status": "completed", "outputs": ["fig1.svg"]}), encoding="utf-8")
            res = validate_and_finalize(
                tmp,
                out_dir,
                vals,
                expected_case_id="c1",
                output_contract={"mode": "strict_allowlist", "allowed_files": ["fig1.svg"]},
            )
            self.assertTrue(res["contract_valid"])
            self.assertEqual([p.name for p in out_dir.iterdir()], ["fig1.svg"])
            self.assertTrue(Path(res["manifest_path"]).exists())
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cli_sync_non_blocking_warnings_exit_zero(self) -> None:
        tmp = _tmp_dir("test_warn_")
        try:
            (tmp / "series").mkdir()
            # Overlapping text labels -> soft warning in non-strict mode, still exit 0 & status completed
            (tmp / "series" / "overlap.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 300">'
                '<text x="40" y="40" font-size="6">Tiny A</text>'
                '<text x="42" y="40" font-size="6">Tiny B</text>'
                "</svg>",
                encoding="utf-8",
            )
            rc, out_txt, _ = _run_cli(["sync", "--root", str(tmp), "--out-dir", str(tmp / "out"), "--work-dir", str(tmp / "work")])
            self.assertEqual(rc, 0)
            rep = json.loads(out_txt)
            self.assertEqual(rep["status"], "completed")
            codes = {w["code"] for w in rep["warnings"]}
            self.assertIn("LABEL_COLLISION_DETECTED", codes)
            self.assertIn("SMALL_FONT_ADVISORY", codes)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cli_sync_strict_counts_failure_exit_nonzero(self) -> None:
        tmp = _tmp_dir("test_scount_")
        try:
            (tmp / "series").mkdir()
            (tmp / "series" / "fig.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 300">'
                '<text x="20" y="30">No Icons Here</text><text x="20" y="60">Depth</text></svg>',
                encoding="utf-8",
            )
            spec = tmp / "spec.json"
            spec.write_text(json.dumps({"series_svgs": ["series/fig.svg"], "required_counts": {"icon-rov": 2}}), encoding="utf-8")
            rc, out_txt, _ = _run_cli(
                ["sync", "--root", str(tmp), "--spec", str(spec), "--out-dir", str(tmp / "out"), "--work-dir", str(tmp / "work"), "--strict-counts"]
            )
            self.assertEqual(rc, 2)
            rep = json.loads(out_txt)
            self.assertFalse(rep["required_counts_ok"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cli_compose_and_inherit_end_to_end(self) -> None:
        tmp = _tmp_dir("test_ci_")
        try:
            spec = tmp / "comp.json"
            spec.write_text(json.dumps({"case_id": "ci-01", "title": "Mariana Profile"}), encoding="utf-8")
            work_dir = tmp / "work"
            out_dir = tmp / "out"
            rc, out_txt, _ = _run_cli(
                ["compose", "--root", str(tmp), "--spec", str(spec), "--out", "master.svg", "--out-dir", str(out_dir), "--work-dir", str(work_dir), "--emit-locks"]
            )
            self.assertEqual(rc, 0)
            rep = json.loads(out_txt)
            self.assertEqual(rep["status"], "completed")
            self.assertTrue((work_dir / "style_lock.json").exists())
            self.assertTrue((work_dir / "symbol_registry.json").exists())

            # Inherit downstream
            ds_dir = tmp / "ds"
            ds_dir.mkdir()
            (ds_dir / "child.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 300">'
                '<path d="M10 10 L200 100" fill="none" stroke="magenta" stroke-width="2"/>'
                '<text x="20" y="30">Child A</text><text x="20" y="80">Child B</text></svg>',
                encoding="utf-8",
            )
            rc2, out2, _ = _run_cli(
                [
                    "inherit",
                    "--root",
                    str(ds_dir),
                    "--style-lock",
                    str(work_dir / "style_lock.json"),
                    "--symbol-registry",
                    str(work_dir / "symbol_registry.json"),
                    "--out-dir",
                    str(tmp / "ds_out"),
                ]
            )
            self.assertEqual(rc2, 0)
            rep2 = json.loads(out2)
            self.assertTrue(rep2["style_lock_verified"])
            self.assertTrue(rep2["lock_files_immutable"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cli_audit_strict_collisions_and_backfill_failure(self) -> None:
        tmp = _tmp_dir("test_aud_")
        try:
            out_dir = tmp / "out"
            out_dir.mkdir()
            (out_dir / "bad.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200">'
                '<text x="50" y="50" font-size="12" fill="#0f172a">Overlap One</text>'
                '<text x="55" y="50" font-size="12" fill="#0f172a">Overlap Two</text>'
                "</svg>",
                encoding="utf-8",
            )
            rc, out_txt, _ = _run_cli(["audit", "--root", str(tmp), "--target-dir", str(out_dir), "--strict-collisions"])
            self.assertEqual(rc, 2)
            rep = json.loads(out_txt)
            self.assertEqual(rep["total_label_collisions"], 1)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cli_help_and_version_clean(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cli_main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("transect-svg-sync", buf.getvalue())

    def test_canonical_result_json_required_fields_dict_paths_and_neutral_inset(self) -> None:
        from core.svg_compose import build_image_model_requests
        from core.svg_paint import DEFAULT_MARINE_PALETTE

        req_doc = build_image_model_requests({"illustrated_slots": [{"id": "s1", "title": "Schematic"}]}, DEFAULT_MARINE_PALETTE)
        self.assertEqual(req_doc["requests"][0]["style_notes"], "Publication-grade scientific diagram inset.")

        tmp = _tmp_dir("test_q05_canon_")
        try:
            out_dir = tmp / "out"
            out_dir.mkdir()
            (out_dir / "fig1.svg").write_text("<svg/>", encoding="utf-8")
            oc = {
                "figure": {"type": "path", "required": True, "value": "fig1.svg"},
                "required_fields": ["series_count"],
            }
            # Missing required_fields -> contract_valid False & needs_agent_mapping True
            vals_missing = tmp / "v_missing.json"
            vals_missing.write_text(json.dumps({"case_id": "Q05-RF", "status": "completed", "outputs": ["fig1.svg"]}), encoding="utf-8")
            r_miss = validate_and_finalize(tmp, out_dir, vals_missing, expected_case_id="Q05-RF", output_contract=oc)
            self.assertFalse(r_miss["contract_valid"])
            self.assertTrue(r_miss["output_contract_check"]["needs_agent_mapping"])
            self.assertIn("series_count", r_miss["output_contract_check"]["missing_required_fields"])

            # Providing required_fields writes canonical output_dir/result.json with overlaid fields
            vals_ok = tmp / "v_ok.json"
            vals_ok.write_text(
                json.dumps({"case_id": "Q05-RF", "status": "completed", "outputs": ["fig1.svg"], "series_count": 3}),
                encoding="utf-8",
            )
            r_ok = validate_and_finalize(tmp, out_dir, vals_ok, expected_case_id="Q05-RF", output_contract=oc)
            self.assertTrue(r_ok["contract_valid"])
            res_path = out_dir / "result.json"
            self.assertTrue(res_path.exists())
            loaded = json.loads(res_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["case_id"], "Q05-RF")
            self.assertEqual(loaded["status"], "completed")
            self.assertTrue(loaded["contract_valid"])
            self.assertFalse(loaded["output_contract_check"]["needs_agent_mapping"])
            self.assertEqual(loaded["series_count"], 3)
            self.assertIn("fig1.svg", loaded["artifacts"])
            self.assertIsInstance(loaded["warnings"], list)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
