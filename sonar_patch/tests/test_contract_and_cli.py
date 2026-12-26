import sys; sys.dont_write_bytecode = True
"""Unit and CLI integration tests for core/contract.py and tools/patch_sonar_deck.py."""

import io
import json
import unittest
import zipfile
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import atomic_write_bytes, atomic_write_text, cleanup_tempdir, make_safe_tempdir
from core import contract as contract_mod
from core.contract import (
    STANDARD_RESOURCES_YAML_PATHS,
    ContractSecurityError,
    assert_not_symlink,
    assert_safe_path,
    atomic_write_json,
    discover_resources_yaml,
    evaluate_output_contract,
    load_json_file,
    parse_simple_yaml,
)
from selftest.ocean_fixtures import build_ocean_expedition_pptx
from tools.patch_sonar_deck import build_parser, main as cli_main


class TestContractAndCli(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_safe_tempdir(prefix="sonar_test_cli_")
        self.in_dir = self.tmp / "input"
        self.work_dir = self.tmp / "work"
        self.out_dir = self.tmp / "output"
        self.in_dir.mkdir(parents=True, exist_ok=True)
        self.src = build_ocean_expedition_pptx(self.in_dir / "expedition.pptx")

    def tearDown(self) -> None:
        cleanup_tempdir(self.tmp)

    def test_parse_simple_yaml_stdlib_handles_duplicate_keys_and_lists(self) -> None:
        sample = (
            "sensor_a:\n"
            "  path:\n"
            "    - cast_01.cnv\n"
            "    - cast_02.cnv\n"
            "sensor_b:\n"
            "  path:\n"
            "    primary: /data/em122.all\n"
            "offline: true\n"
            "depth_m: 10912\n"
        )
        with mock.patch.object(contract_mod, "_pyyaml", None):
            parsed = parse_simple_yaml(sample)
        self.assertEqual(parsed["sensor_a"]["path"], ["cast_01.cnv", "cast_02.cnv"])
        self.assertEqual(parsed["sensor_b"]["path"]["primary"], "/data/em122.all")
        self.assertIs(parsed["offline"], True)
        self.assertEqual(parsed["depth_m"], 10912)

    def test_discover_resources_yaml_checks_all_three_standard_paths(self) -> None:
        env_dir = self.in_dir / "environment"
        env_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(env_dir / "resources.yaml", "vessel: R/V Atlantis\nrov: Jason II\n")
        res = discover_resources_yaml(input_dir=self.in_dir, work_dir=self.work_dir)
        checked = set(res["checked_paths"])
        for std_path in STANDARD_RESOURCES_YAML_PATHS:
            self.assertIn(str(Path(std_path)), checked)
        self.assertGreaterEqual(res["found_count"], 1)
        self.assertEqual(res["found"][0]["parsed"]["vessel"], "R/V Atlantis")

    def test_assert_safe_path_rejects_traversal_and_outside_root(self) -> None:
        box = self.tmp / "sandbox"
        box.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ContractSecurityError):
            assert_safe_path(box, Path("../escape.pptx"))
        with self.assertRaises(ContractSecurityError):
            assert_safe_path(box, self.tmp / "other_file.txt")
        safe = assert_safe_path(box, Path("nested/ok.json"), allow_missing=True)
        self.assertTrue(str(safe).startswith(str(box.resolve())))

    def test_symlink_guard_rejects_symlinks(self) -> None:
        target = self.tmp / "real.txt"
        atomic_write_text(target, "hydrography")
        with mock.patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaises(ContractSecurityError):
                assert_not_symlink(target)
            with self.assertRaises(ContractSecurityError):
                assert_safe_path(self.tmp, Path("real.txt"))

    def test_cli_inspect_always_exits_zero_and_writes_digest_and_starter(self) -> None:
        atomic_write_json(self.in_dir / "case.json", {"case_id": "CLI-INS-01", "source_pptx": "expedition.pptx"})
        atomic_write_text(self.in_dir / "task.md", "# Patch CTD Cast 04\nUpdate slide 1.")
        rc = cli_main(["inspect", "--input-dir", str(self.in_dir), "--work-dir", str(self.work_dir)])
        self.assertEqual(rc, 0)
        digest = (self.work_dir / "patch_digest.md").read_text(encoding="utf-8")
        self.assertIn("TrenchCTD!C2", digest)
        self.assertIn("slideMaster1.xml", digest)
        starter = load_json_file(self.work_dir / "patch.starter.json")
        self.assertEqual(starter["case_id"], "CLI-INS-01")
        self.assertEqual(len(starter["formula_protected_cells"]), 4)

    def test_cli_inspect_empty_missing_input_still_exits_zero(self) -> None:
        empty_in = self.tmp / "missing_input"
        empty_work = self.tmp / "empty_work"
        rc = cli_main(["inspect", "--input-dir", str(empty_in), "--work-dir", str(empty_work)])
        self.assertEqual(rc, 0)
        self.assertTrue((empty_work / "patch_digest.md").exists())
        self.assertTrue((empty_work / "patch.starter.json").exists())

    def test_cli_patch_and_verify_pass_on_valid_spec(self) -> None:
        spec = {
            "case_id": "CLI-PV-01",
            "source_pptx": str(self.src),
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 07"},
                {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 0, "new_value": 34.71},
            ],
        }
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(spec_p, spec)
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)
        self.assertEqual(cli_main(["verify", "--work-dir", str(self.work_dir)]), 0)
        vrep = load_json_file(self.work_dir / "verify_report.json")
        self.assertTrue(vrep["passed"])
        self.assertTrue(vrep["zero_drift"]["passed"])

    def test_cli_finalize_open_mode_and_idempotent_rerun(self) -> None:
        atomic_write_json(self.in_dir / "case.json", {"case_id": "OPEN-01", "source_pptx": "expedition.pptx"})
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(
            spec_p,
            {
                "case_id": "OPEN-01",
                "source_pptx": str(self.src),
                "operations": [
                    {"op": "update_notes", "slide_index": 2, "text": "Open-mode acoustic note."}
                ],
            },
        )
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)
        for _ in range(2):
            rc = cli_main(
                ["finalize", "--input-dir", str(self.in_dir), "--work-dir", str(self.work_dir), "--output-dir", str(self.out_dir)]
            )
            self.assertEqual(rc, 0)
        self.assertTrue((self.out_dir / "patched.pptx").exists())
        self.assertTrue((self.out_dir / "change_log.md").exists())
        self.assertTrue((self.out_dir / "reproduce.py").exists())
        self.assertTrue((self.out_dir / "verify_report.json").exists())

    def test_open_mode_mandatory_keys_require_finalize_values_and_case_id_match(self) -> None:
        case_data = {
            "case_id": "OPEN-KEYS-02",
            "output_contract": {"mandatory_keys": ["chief_scientist"]},
        }
        chk_missing = evaluate_output_contract(case_data, finalize_values=None)
        self.assertFalse(chk_missing["contract_valid"])
        self.assertTrue(chk_missing["needs_agent_mapping"])

        chk_bad_id = evaluate_output_contract(
            case_data, finalize_values={"case_id": "WRONG", "values": {"chief_scientist": "Dr. Lin"}}
        )
        self.assertFalse(chk_bad_id["contract_valid"])

        chk_ok = evaluate_output_contract(
            case_data, finalize_values={"case_id": "OPEN-KEYS-02", "values": {"chief_scientist": "Dr. Lin"}}
        )
        self.assertTrue(chk_ok["contract_valid"])

    def test_strict_mode_blocks_without_mapping_and_refuses_disallowed_or_traversal_dest(self) -> None:
        case_data = {
            "case_id": "STRICT-03",
            "output_contract": {
                "allowed_files": ["deliverable.pptx", "summary.json"],
                "mandatory_keys": ["station_id"],
            },
        }
        c1 = evaluate_output_contract(case_data, finalize_values=None)
        self.assertEqual(c1["mode"], "strict")
        self.assertTrue(c1["needs_agent_mapping"])
        self.assertFalse(c1["contract_valid"])

        c2 = evaluate_output_contract(
            case_data,
            finalize_values={
                "case_id": "STRICT-03",
                "values": {"station_id": "MT-01"},
                "file_mapping": {
                    "deliverable.pptx": "patched_pptx",
                    "summary.json": "@contract_values",
                    "rogue_extra.txt": "change_log",
                },
            },
        )
        self.assertFalse(c2["contract_valid"])

        c3 = evaluate_output_contract(
            case_data,
            finalize_values={
                "case_id": "STRICT-03",
                "values": {"station_id": "MT-01"},
                "file_mapping": {
                    "../escape.pptx": "patched_pptx",
                    "summary.json": "@contract_values",
                },
            },
        )
        self.assertFalse(c3["contract_valid"])

    def test_strict_mode_cli_finalize_succeeds_with_valid_values_and_idempotent_rerun(self) -> None:
        atomic_write_json(
            self.in_dir / "case.json",
            {
                "case_id": "STRICT-CLI-04",
                "source_pptx": "expedition.pptx",
                "output_contract": {
                    "allowed_files": ["ctd_final.pptx", "metrics.json"],
                    "mandatory_keys": ["cruise_code"],
                },
            },
        )
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(
            spec_p,
            {
                "case_id": "STRICT-CLI-04",
                "source_pptx": str(self.src),
                "operations": [
                    {"op": "update_table_cell", "slide_index": 2, "shape_id": "4", "row": 1, "col": 3, "new_text": "159.1"}
                ],
            },
        )
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)
        fv_p = self.work_dir / "fv.json"
        atomic_write_json(
            fv_p,
            {
                "case_id": "STRICT-CLI-04",
                "values": {"cruise_code": "KM2607"},
                "file_mapping": {"ctd_final.pptx": "patched_pptx", "metrics.json": "@contract_values"},
            },
        )
        rc = cli_main(
            [
                "finalize",
                "--input-dir", str(self.in_dir),
                "--work-dir", str(self.work_dir),
                "--output-dir", str(self.out_dir),
                "--finalize-values", str(fv_p),
            ]
        )
        self.assertEqual(rc, 0)
        metrics = load_json_file(self.out_dir / "metrics.json")
        self.assertEqual(metrics["case_id"], "STRICT-CLI-04")
        self.assertEqual(metrics["values"]["cruise_code"], "KM2607")

    def test_finalize_refuses_completed_if_patched_deck_tampered_after_patch(self) -> None:
        atomic_write_json(self.in_dir / "case.json", {"case_id": "TAMPER-FIN-05", "source_pptx": "expedition.pptx"})
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(
            spec_p,
            {
                "case_id": "TAMPER-FIN-05",
                "source_pptx": str(self.src),
                "operations": [
                    {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 09"}
                ],
            },
        )
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)

        # Stealth tamper untouched slide4.xml after patch succeeded
        patched = self.work_dir / "patched.pptx"
        with zipfile.ZipFile(str(patched), "r") as zf:
            infos = zf.infolist()
            raw = {i.filename: zf.read(i.filename) for i in infos}
        raw["ppt/slides/slide4.xml"] = raw["ppt/slides/slide4.xml"].replace(b"Locked", b"Hacked")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out_zf:
            for i in infos:
                ni = zipfile.ZipInfo(filename=i.filename, date_time=i.date_time)
                ni.compress_type = i.compress_type
                out_zf.writestr(ni, raw[i.filename])
        atomic_write_bytes(patched, buf.getvalue())

        rc = cli_main(
            ["finalize", "--input-dir", str(self.in_dir), "--work-dir", str(self.work_dir), "--output-dir", str(self.out_dir)]
        )
        self.assertEqual(rc, 2)
        fin_rep = load_json_file(self.work_dir / "finalize_report.json")
        self.assertEqual(fin_rep["status"], "blocked")
        self.assertFalse(fin_rep["contract_valid"])

    def test_cli_defaults_use_harbor_input_work_and_app_output_paths(self) -> None:
        parser = build_parser()
        ins_args = parser.parse_args(["inspect"])
        self.assertEqual(ins_args.input_dir, "/input")
        self.assertEqual(ins_args.work_dir, "/app/work")

        pat_args = parser.parse_args(["patch"])
        self.assertEqual(pat_args.spec, "/app/work/patch_spec.json")
        self.assertEqual(pat_args.work_dir, "/app/work")

        ver_args = parser.parse_args(["verify"])
        self.assertEqual(ver_args.work_dir, "/app/work")

        fin_args = parser.parse_args(["finalize"])
        self.assertEqual(fin_args.input_dir, "/input")
        self.assertEqual(fin_args.work_dir, "/app/work")
        self.assertEqual(fin_args.output_dir, "/app/output")
        self.assertIsNone(fin_args.finalize_values)

    def test_absent_or_nonexistent_finalize_values_converges_in_open_mode_and_refuses_strict_or_mismatch(self) -> None:
        atomic_write_json(self.in_dir / "case.json", {"case_id": "OPEN-ABSENT-01", "source_pptx": "expedition.pptx"})
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(
            spec_p,
            {
                "case_id": "OPEN-ABSENT-01",
                "source_pptx": str(self.src),
                "operations": [{"op": "update_notes", "slide_index": 2, "text": "Open-mode absent fv check."}],
            },
        )
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)

        # Non-existent --finalize-values path in open mode with zero missing mandatory keys -> completed (exit 0)
        missing_fv = self.work_dir / "does_not_exist_contract_values.json"
        rc_open = cli_main(
            [
                "finalize",
                "--input-dir", str(self.in_dir),
                "--work-dir", str(self.work_dir),
                "--output-dir", str(self.out_dir),
                "--finalize-values", str(missing_fv),
            ]
        )
        self.assertEqual(rc_open, 0)
        fin_open = load_json_file(self.work_dir / "finalize_report.json")
        self.assertEqual(fin_open["status"], "completed")
        self.assertTrue(fin_open["contract_valid"])

        # Same non-existent path in open mode when case.json has unmapped custom mandatory_keys:
        # NON-SELF-DESTRUCTIVE: deliverables & result.json are still written (exit 0, completed),
        # while needs_agent_mapping=True and contract_valid=False are surfaced honestly!
        atomic_write_json(
            self.in_dir / "case.json",
            {
                "case_id": "OPEN-ABSENT-01",
                "source_pptx": "expedition.pptx",
                "output_contract": {"mandatory_keys": ["chief_scientist"]},
            },
        )
        rc_missing_key = cli_main(
            [
                "finalize",
                "--input-dir", str(self.in_dir),
                "--work-dir", str(self.work_dir),
                "--output-dir", str(self.out_dir),
                "--finalize-values", str(missing_fv),
            ]
        )
        self.assertEqual(rc_missing_key, 0)
        fin_mk = load_json_file(self.work_dir / "finalize_report.json")
        self.assertEqual(fin_mk["status"], "completed")
        self.assertFalse(fin_mk["contract_valid"])
        self.assertTrue(fin_mk["output_contract_check"]["needs_agent_mapping"])
        self.assertTrue((self.out_dir / "patched.pptx").exists())
        self.assertTrue((self.out_dir / "starting_deck_backup.pptx").exists())
        self.assertTrue((self.out_dir / "result.json").exists())
        res_mk = load_json_file(self.out_dir / "result.json")
        self.assertIn("changes", res_mk)
        self.assertIn("summary", res_mk)
        self.assertIn("verification", res_mk)

        # Existing finalize-values with wrong case_id -> strictly refused (exit 2)
        bad_fv = self.work_dir / "bad_cid_fv.json"
        atomic_write_json(bad_fv, {"case_id": "WRONG-99", "values": {"chief_scientist": "Dr. Lin"}})
        rc_bad = cli_main(
            [
                "finalize",
                "--input-dir", str(self.in_dir),
                "--work-dir", str(self.work_dir),
                "--output-dir", str(self.out_dir),
                "--finalize-values", str(bad_fv),
            ]
        )
        self.assertEqual(rc_bad, 2)

    def test_canonical_result_json_emitted_with_overlaid_values_and_strict_respect(self) -> None:
        atomic_write_json(self.in_dir / "case.json", {"case_id": "CANON-Q09-01", "source_pptx": "expedition.pptx"})
        spec_p = self.work_dir / "spec.json"
        atomic_write_json(
            spec_p,
            {
                "case_id": "CANON-Q09-01",
                "source_pptx": str(self.src),
                "operations": [{"op": "update_notes", "slide_index": 2, "text": "Canonical result note."}],
            },
        )
        self.assertEqual(cli_main(["patch", "--spec", str(spec_p), "--work-dir", str(self.work_dir)]), 0)
        fv_p = self.work_dir / "fv_open.json"
        atomic_write_json(
            fv_p,
            {"case_id": "CANON-Q09-01", "values": {"chief_scientist": "Dr. Sato", "cast_count": 12}},
        )
        rc = cli_main(
            [
                "finalize",
                "--input-dir", str(self.in_dir),
                "--work-dir", str(self.work_dir),
                "--output-dir", str(self.out_dir),
                "--finalize-values", str(fv_p),
            ]
        )
        self.assertEqual(rc, 0)
        res_file = self.out_dir / "result.json"
        self.assertTrue(res_file.exists())
        res = load_json_file(res_file)
        self.assertEqual(res["case_id"], "CANON-Q09-01")
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["contract_valid"])
        self.assertFalse(res["output_contract_check"]["needs_agent_mapping"])
        self.assertEqual(res["chief_scientist"], "Dr. Sato")
        self.assertEqual(res["cast_count"], 12)
        self.assertIn("patched.pptx", res["artifacts"])
        self.assertIn("starting_deck_backup.pptx", res["artifacts"])
        self.assertIsInstance(res["warnings"], list)
        self.assertTrue((self.work_dir / "finalize_report.json").exists())

    def test_replace_image_preserves_frame_bounds_and_zero_drift(self) -> None:
        import struct
        import zlib
        from core.ooxml_edit import PptxPackage, inspect_pptx
        from core.version_audit import apply_patch_spec, verify_patched_deck

        def _make_png_bytes(w: int, h: int, rgb: tuple) -> bytes:
            raw_rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
            def _chunk(tag: bytes, payload: bytes) -> bytes:
                return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw_rows)) + _chunk(b"IEND", b"")

        # Inject a picture shape (id=99, 4000000x3000000 EMU box) onto slide 1 of a baseline copy
        deck_with_pic = self.tmp / "deck_with_pic.pptx"
        pkg = PptxPackage(self.src)
        orig_png = _make_png_bytes(100, 100, (10, 40, 80))
        pkg._set_part("ppt/media/image1.png", orig_png)
        pkg._ensure_content_type_default("png", "image/png")
        pic_rid = pkg._add_relationship(
            "ppt/slides/_rels/slide1.xml.rels",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            "../media/image1.png",
        )
        s1_xml = pkg.raw_parts["ppt/slides/slide1.xml"].decode("utf-8")
        pic_snippet = (
            '<p:pic xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:nvPicPr><p:cNvPr id="99" name="SonarPlot"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
            '<p:blipFill><a:blip r:embed="' + pic_rid + '"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            '<p:spPr><a:xfrm><a:off x="500000" y="1000000"/><a:ext cx="4000000" cy="3000000"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        )
        pkg._set_part("ppt/slides/slide1.xml", s1_xml.replace("</p:spTree>", pic_snippet + "</p:spTree>").encode("utf-8"))
        pkg.save(deck_with_pic)

        # Replace with a 2:1 landscape PNG (200x100)
        new_png = self.tmp / "new_swath.png"
        new_png.write_bytes(_make_png_bytes(200, 100, (20, 140, 160)))
        w_img = self.tmp / "work_img"
        spec = {
            "case_id": "IMG-PATCH-01",
            "source_pptx": str(deck_with_pic),
            "operations": [
                {"op": "replace_image", "slide_index": 1, "shape_id": "99", "image_path": str(new_png)}
            ],
        }
        manifest = apply_patch_spec(deck_with_pic, spec, w_img)
        self.assertTrue(Path(manifest["starting_deck_backup_path"]).exists())
        rep = verify_patched_deck(deck_with_pic, Path(manifest["patched_pptx"]), spec, manifest)
        self.assertTrue(rep["passed"], rep["blockers"])
        self.assertTrue(rep["zero_drift"]["passed"])
        insp = inspect_pptx(Path(manifest["patched_pptx"]))
        pic_shapes = [sh for sh in insp["slides"][0]["shapes"] if sh.get("shape_id") == "99"]
        self.assertEqual(len(pic_shapes), 1)
        # Aspect-fit inside 4000000x3000000 for 2:1 image -> 4000000x2000000 centered vertically
        self.assertEqual(pic_shapes[0]["box_emu"]["cx"], 4000000)
        self.assertEqual(pic_shapes[0]["box_emu"]["cy"], 2000000)
        self.assertEqual(pic_shapes[0]["box_emu"]["y"], 1500000)


if __name__ == "__main__":
    unittest.main()
