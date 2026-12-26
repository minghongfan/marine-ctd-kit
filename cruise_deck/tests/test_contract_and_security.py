import sys; sys.dont_write_bytecode = True

"""Unit tests for Harbor contract discovery, path security, atomic I/O, and finalize guards."""

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import (
    CANONICAL_RESOURCE_PATHS,
    PathSecurityError,
    _parse_yaml_stdlib,
    atomic_write_json,
    atomic_write_text,
    discover_resources,
    ensure_safe_path,
    evaluate_output_contract,
    finalize_delivery,
    make_temp_dir,
)


class TestContractAndSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_contract_")

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def test_make_temp_dir_creates_and_cleans(self) -> None:
        d = make_temp_dir("cruise_unit_")
        try:
            self.assertTrue(d.exists() and d.is_dir())
            self.assertTrue(d.name.startswith("cruise_unit_"))
        finally:
            shutil.rmtree(str(d), ignore_errors=True)
        self.assertFalse(d.exists())

    def test_ensure_safe_path_allows_nested_child(self) -> None:
        root = self.tmp / "root"
        root.mkdir()
        target = ensure_safe_path(Path("assets/fig_01.png"), root, allow_missing=True)
        self.assertEqual(target, (root / "assets" / "fig_01.png").resolve())

    def test_ensure_safe_path_rejects_parent_traversal(self) -> None:
        root = self.tmp / "root"
        root.mkdir()
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(Path("../escape.txt"), root, allow_missing=True)

    def test_ensure_safe_path_rejects_absolute_escape(self) -> None:
        root = self.tmp / "root"
        outside = self.tmp / "outside.txt"
        root.mkdir()
        outside.write_text("data", encoding="utf-8")
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(outside, root, allow_missing=True)

    def test_ensure_safe_path_rejects_symlink(self) -> None:
        root = self.tmp / "root"
        outside = self.tmp / "outside.txt"
        root.mkdir()
        outside.write_text("data", encoding="utf-8")
        link_path = root / "bad_link.txt"
        try:
            os.symlink(str(outside), str(link_path))
            with self.assertRaises(PathSecurityError):
                ensure_safe_path(link_path, root, allow_missing=True)
        except (OSError, NotImplementedError):
            # When OS privileges forbid creating real symlinks, verify exact symlink guard deterministically.
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(p_self: Path) -> bool:
                if p_self.name == "bad_link.txt":
                    return True
                return orig_is_symlink(p_self)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaises(PathSecurityError):
                    ensure_safe_path(link_path, root, allow_missing=True)

    def test_atomic_write_text_normalizes_lf_no_bom(self) -> None:
        out_file = self.tmp / "digest.md"
        atomic_write_text(out_file, "line1\r\nline2\rline3\n", allowed_root=self.tmp)
        raw = out_file.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw.decode("utf-8"), "line1\nline2\nline3\n")

    def test_atomic_write_json_leaves_zero_tmp_files(self) -> None:
        out_file = self.tmp / "result.json"
        atomic_write_json(out_file, {"status": "completed", "count": 4}, allowed_root=self.tmp)
        data = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(data["count"], 4)
        self.assertEqual(list(self.tmp.glob(".tmp_*")), [])

    def test_stdlib_yaml_fallback_parses_nested_contract(self) -> None:
        sample = (
            "# Cruise resources config\n"
            "case_id: OCEAN-42\n"
            "output_contract:\n"
            "  mode: strict\n"
            "  allowed_files:\n"
            "    - cruise_deck.pptx\n"
            "    - result.json\n"
            "  required_keys:\n"
            "    - cruise_id\n"
            "    - station_count\n"
        )
        parsed = _parse_yaml_stdlib(sample)
        self.assertEqual(parsed["case_id"], "OCEAN-42")
        self.assertEqual(parsed["output_contract"]["mode"], "strict")
        self.assertEqual(
            parsed["output_contract"]["allowed_files"],
            ["cruise_deck.pptx", "result.json"],
        )
        self.assertEqual(
            parsed["output_contract"]["required_keys"],
            ["cruise_id", "station_count"],
        )

    def test_discover_resources_checks_all_three_canonical_paths(self) -> None:
        info = discover_resources(search_roots=[self.tmp])
        checked_norm = [p.replace("\\", "/") for p in info["checked_paths"]]
        for canonical in CANONICAL_RESOURCE_PATHS:
            self.assertIn(canonical, checked_norm)

    def test_dual_mode_open_contract_accepts_default_files(self) -> None:
        out_dir = self.tmp / "output"
        out_dir.mkdir()
        (out_dir / "cruise_deck.pptx").write_bytes(b"PK")
        (out_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        check = evaluate_output_contract(
            output_dir=out_dir,
            contract={"mode": "open", "allowed_files": [], "required_files": [], "required_keys": []},
            result_payload={
                "status": "completed",
                "deck_path": str(out_dir / "cruise_deck.pptx"),
                "evidence_map_path": str(out_dir / "evidence_map.json"),
            },
            planned_extra_files=["result.json"],
        )
        self.assertTrue(check["contract_valid"])
        self.assertFalse(check["needs_agent_mapping"])

    def test_dual_mode_strict_contract_flags_unexpected_files(self) -> None:
        out_dir = self.tmp / "output"
        out_dir.mkdir()
        (out_dir / "cruise_deck.pptx").write_bytes(b"PK")
        (out_dir / "unlisted_notes.txt").write_text("extra", encoding="utf-8")
        check = evaluate_output_contract(
            output_dir=out_dir,
            contract={
                "mode": "strict",
                "allowed_files": ["final_deck.pptx", "result.json"],
                "required_files": ["final_deck.pptx"],
                "required_keys": [],
            },
            result_payload={
                "status": "completed",
                "deck_path": str(out_dir / "cruise_deck.pptx"),
                "evidence_map_path": str(self.tmp / "evidence_map.json"),
            },
            planned_extra_files=["result.json"],
        )
        self.assertFalse(check["contract_valid"])
        self.assertTrue(check["needs_agent_mapping"])
        self.assertIn("cruise_deck.pptx", check["unexpected_files"])
        self.assertIn("final_deck.pptx", check["missing_files"])

    def test_finalize_refuses_case_id_mismatch(self) -> None:
        work_dir = self.tmp / "work"
        out_dir = self.tmp / "output"
        work_dir.mkdir()
        out_dir.mkdir()
        (out_dir / "cruise_deck.pptx").write_bytes(b"PK")
        (out_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        res_yaml = self.tmp / "resources.yaml"
        res_yaml.write_text("case_id: CASE-ALPHA\noutput_contract:\n  mode: open\n", encoding="utf-8")
        fv_path = work_dir / "values.json"
        fv_path.write_text(json.dumps({"case_id": "CASE-BETA", "status": "completed"}), encoding="utf-8")

        rc, payload = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=res_yaml,
            finalize_values_path=fv_path,
        )
        self.assertEqual(rc, 2)
        self.assertEqual(payload["status"], "failed")
        self.assertFalse(payload["contract_valid"])

    def test_finalize_open_mode_missing_custom_key_stays_completed_non_destructive(self) -> None:
        work_dir = self.tmp / "work"
        out_dir = self.tmp / "output"
        work_dir.mkdir()
        out_dir.mkdir()
        (out_dir / "cruise_deck.pptx").write_bytes(b"PK")
        (out_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        res_yaml = self.tmp / "resources.yaml"
        res_yaml.write_text(
            "case_id: CASE-09\n"
            "output_contract:\n"
            "  mode: open\n"
            "  required_keys:\n"
            "    - cruise_vessel\n",
            encoding="utf-8",
        )
        fv_path = work_dir / "values.json"
        fv_path.write_text(json.dumps({"case_id": "CASE-09", "status": "completed"}), encoding="utf-8")

        rc, payload = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=res_yaml,
            finalize_values_path=fv_path,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(payload["status"], "completed")
        self.assertFalse(payload["contract_valid"])
        self.assertTrue(payload["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("cruise_vessel", payload["output_contract_check"]["missing_keys"])
        self.assertIn("primary_pptx", payload)
        self.assertIn("deliverables", payload)
        self.assertTrue((out_dir / "speaker_notes.md").exists())

    def test_finalize_converges_idempotently_with_valid_finalize_values(self) -> None:
        work_dir = self.tmp / "work"
        out_dir = self.tmp / "output"
        work_dir.mkdir()
        out_dir.mkdir()
        (out_dir / "cruise_deck.pptx").write_bytes(b"PK")
        (work_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        res_yaml = self.tmp / "resources.yaml"
        res_yaml.write_text(
            "case_id: CASE-10\n"
            "output_contract:\n"
            "  mode: strict\n"
            "  allowed_files:\n"
            "    - cruise_deck.pptx\n"
            "    - result.json\n"
            "  required_keys:\n"
            "    - cruise_vessel\n",
            encoding="utf-8",
        )
        fv_path = work_dir / "values.json"
        fv_path.write_text(
            json.dumps({"case_id": "CASE-10", "cruise_vessel": "RV Abyssal Horizon", "status": "completed"}),
            encoding="utf-8",
        )
        rc1, p1 = finalize_delivery(work_dir, out_dir, res_yaml, fv_path)
        rc2, p2 = finalize_delivery(work_dir, out_dir, res_yaml, fv_path)
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertTrue(p1["contract_valid"])
        self.assertEqual(p1, p2)

    def test_required_fields_and_dict_valued_path_specs_contract(self) -> None:
        work_dir = self.tmp / "work_rf"
        out_dir = self.tmp / "out_rf"
        work_dir.mkdir()
        out_dir.mkdir()
        (out_dir / "figure.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (out_dir / "deck.pptx").write_bytes(b"PK")
        (work_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        res_yaml = self.tmp / "res_rf.yaml"
        res_yaml.write_text(
            "case_id: CASE-RF-08\n"
            "output_contract:\n"
            "  figure:\n"
            "    type: path\n"
            "    required: true\n"
            "    value: figure.png\n"
            "  required_fields:\n"
            "    - slide_headline\n",
            encoding="utf-8",
        )
        # Open mode missing required_fields -> non-self-destructive completed (exit 0), contract_valid=False, needs_agent_mapping=True
        rc_fail, p_fail = finalize_delivery(work_dir, out_dir, res_yaml, None)
        self.assertEqual(rc_fail, 0)
        self.assertEqual(p_fail["status"], "completed")
        self.assertFalse(p_fail["contract_valid"])
        self.assertTrue(p_fail["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("slide_headline", p_fail["output_contract_check"]["missing_keys"])
        self.assertTrue((out_dir / "speaker_notes.md").exists())

        # Supplying required_fields -> contract_valid True & result.json emitted cleanly
        fv_path = work_dir / "fv_rf.json"
        fv_path.write_text(
            json.dumps({"case_id": "CASE-RF-08", "slide_headline": "Key Result", "status": "completed"}),
            encoding="utf-8",
        )
        rc_ok, p_ok = finalize_delivery(work_dir, out_dir, res_yaml, fv_path)
        self.assertEqual(rc_ok, 0)
        self.assertTrue(p_ok["contract_valid"])
        self.assertFalse(p_ok["output_contract_check"]["needs_agent_mapping"])
        loaded = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(loaded["contract_valid"])
        self.assertEqual(loaded["slide_headline"], "Key Result")


if __name__ == "__main__":
    unittest.main()
