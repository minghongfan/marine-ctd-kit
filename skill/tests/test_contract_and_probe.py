import sys; sys.dont_write_bytecode = True
"""Unit tests for core.contract and core.template_probe."""

import csv
import os
import struct
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

import core.contract as contract_mod
from core.contract import (
    PathSecurityError,
    STANDARD_RESOURCES_PATHS,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    discover_resources_yaml,
    discover_workspace_context,
    evaluate_output_contract,
    finalize_contract,
    make_temp_dir,
    parse_simple_yaml,
    validate_safe_path,
)
from core.slide_migrate import (
    create_marine_template_pptx,
    create_synthetic_png,
    create_synthetic_source_deck,
)
from core.template_probe import (
    compute_wcag_contrast,
    inspect_workspace,
    probe_template_pptx,
    read_image_dimensions,
    relative_luminance,
)


class TestContractAndProbe(unittest.TestCase):
    """Tests covering Harbor contract rules, path security, and OOXML template probing."""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_contract_probe_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_make_and_cleanup_temp_dir(self) -> None:
        d = make_temp_dir("unit_tmp_")
        self.assertTrue(d.is_dir())
        (d / "marker.txt").write_text("ok\n", encoding="utf-8")
        cleanup_temp_dir(d)
        self.assertFalse(d.exists())

    def test_validate_safe_path_blocks_traversal_escape(self) -> None:
        root = self.tmp / "confined"
        root.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(PathSecurityError):
            validate_safe_path(root / ".." / "outside.txt", base_dir=root)
        safe = validate_safe_path("nested/output.pptx", base_dir=root)
        self.assertTrue(str(safe).startswith(str(root.resolve())))

    def test_validate_safe_path_blocks_null_byte(self) -> None:
        with self.assertRaises(PathSecurityError):
            validate_safe_path(str(self.tmp / "bad\x00name.txt"))

    def test_validate_safe_path_blocks_symlink(self) -> None:
        target = self.tmp / "real_file.txt"
        target.write_text("hello\n", encoding="utf-8")
        link = self.tmp / "sym_link.txt"
        real_created = False
        try:
            os.symlink(str(target), str(link))
            real_created = True
        except OSError:
            real_created = False

        if real_created:
            with self.assertRaises(PathSecurityError):
                validate_safe_path(link, base_dir=self.tmp)
        else:
            with mock.patch("os.path.islink", side_effect=lambda p: str(p).endswith("sym_link.txt")):
                with self.assertRaises(PathSecurityError):
                    validate_safe_path(link, base_dir=self.tmp)

    def test_atomic_write_text_normalizes_crlf_to_lf(self) -> None:
        out = self.tmp / "digest.md"
        atomic_write_text(out, "line1\r\nline2\rline3\n", base_dir=self.tmp)
        raw = out.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw.decode("utf-8"), "line1\nline2\nline3\n")

    def test_atomic_write_json_deterministic_and_idempotent(self) -> None:
        out = self.tmp / "payload.json"
        payload = {"b": 2, "a": 1, "nested": {"z": True, "m": "ctd"}}
        atomic_write_json(out, payload, base_dir=self.tmp)
        first = out.read_bytes()
        atomic_write_json(out, payload, base_dir=self.tmp)
        second = out.read_bytes()
        self.assertEqual(first, second)
        self.assertNotIn(b"\r\n", first)

    def test_parse_simple_yaml_stdlib_fallback(self) -> None:
        sample_yaml = (
            "# Ocean resources config\n"
            "dataset: challenger_deep\n"
            "depth_m: 10890\n"
            "enabled: true\n"
            "output_contract:\n"
            "  mode: strict\n"
            "  allowed_files:\n"
            "    - final_deck.pptx\n"
            "    - summary_deck.pptx\n"
        )
        with mock.patch.object(contract_mod, "_yaml", None):
            parsed = parse_simple_yaml(sample_yaml)
        self.assertEqual(parsed["dataset"], "challenger_deep")
        self.assertEqual(parsed["depth_m"], 10890)
        self.assertIs(parsed["enabled"], True)
        self.assertEqual(parsed["output_contract"]["mode"], "strict")
        self.assertEqual(
            parsed["output_contract"]["allowed_files"],
            ["final_deck.pptx", "summary_deck.pptx"],
        )

    def test_discover_resources_yaml_probes_all_three_standard_paths(self) -> None:
        env_dir = self.tmp / "inbox" / "environment"
        env_dir.mkdir(parents=True, exist_ok=True)
        res_file = env_dir / "resources.yaml"
        atomic_write_text(
            res_file,
            "output_contract:\n  mode: strict\n  allowed_files:\n    - ocean.pptx\n",
        )
        info = discover_resources_yaml(workspace_dir=self.tmp)
        labels = [entry["label"] for entry in info["probed_paths"]]
        for std_path in STANDARD_RESOURCES_PATHS:
            self.assertIn(std_path, labels)
        self.assertTrue(info["found"])
        self.assertEqual(info["data"]["output_contract"]["allowed_files"], ["ocean.pptx"])

    def test_discover_workspace_context_detects_footer_request_positive_and_negative(self) -> None:
        pos_dir = self.tmp / "pos"
        pos_dir.mkdir()
        atomic_write_json(pos_dir / "case.json", {"case_id": "CTD-POS"})
        atomic_write_text(pos_dir / "task.md", "Please include footer on every slide.\n")
        ctx_pos = discover_workspace_context(input_dir=pos_dir)
        self.assertTrue(ctx_pos["footer_requested"])
        self.assertEqual(ctx_pos["case_id"], "CTD-POS")

        neg_dir = self.tmp / "neg"
        neg_dir.mkdir()
        atomic_write_json(neg_dir / "case.json", {"case_id": "CTD-NEG"})
        atomic_write_text(neg_dir / "task.md", "Do not add footer to any slide.\n")
        ctx_neg = discover_workspace_context(input_dir=neg_dir)
        self.assertFalse(ctx_neg["footer_requested"])

    def test_evaluate_output_contract_open_mode(self) -> None:
        res = evaluate_output_contract(
            emitted_outputs=[str(self.tmp / "any_name.pptx")],
            output_contract={"mode": "open", "allowed_files": []},
        )
        self.assertEqual(res["mode"], "open")
        self.assertFalse(res["needs_agent_mapping"])
        self.assertTrue(res["contract_valid"])

    def test_evaluate_output_contract_strict_mode_valid_and_unmapped(self) -> None:
        cfg = {"mode": "strict", "allowed_files": ["expedition_final.pptx"]}
        bad = evaluate_output_contract(
            emitted_outputs=[str(self.tmp / "draft.pptx")],
            output_contract=cfg,
        )
        self.assertTrue(bad["needs_agent_mapping"])
        self.assertFalse(bad["contract_valid"])
        self.assertEqual(bad["missing_allowed_files"], ["expedition_final.pptx"])

        good = evaluate_output_contract(
            emitted_outputs=[str(self.tmp / "expedition_final.pptx")],
            output_contract=cfg,
        )
        self.assertFalse(good["needs_agent_mapping"])
        self.assertTrue(good["contract_valid"])

    def test_finalize_contract_rejects_case_id_mismatch(self) -> None:
        dummy_out = self.tmp / "deck.pptx"
        dummy_out.write_bytes(b"PK")
        vals = self.tmp / "vals.json"
        atomic_write_json(
            vals,
            {
                "case_id": "WRONG-ID",
                "status": "completed",
                "output_pptx": str(dummy_out),
                "audit_passed": True,
            },
        )
        rep = finalize_contract(
            finalize_values_path=vals,
            work_dir=self.tmp / "work",
            case_data={"case_id": "EXPECTED-ID"},
        )
        self.assertFalse(rep["converged"])
        self.assertEqual(rep["status"], "rejected")
        self.assertTrue(any("case_id mismatch" in e for e in rep["errors"]))

    def test_finalize_contract_rejects_missing_mandatory_keys_on_completed(self) -> None:
        vals = self.tmp / "vals_missing.json"
        atomic_write_json(vals, {"case_id": "CTD-01", "status": "completed"})
        rep = finalize_contract(
            finalize_values_path=vals,
            work_dir=self.tmp / "work",
            case_data={"case_id": "CTD-01"},
        )
        self.assertFalse(rep["converged"])
        self.assertTrue(any("Missing mandatory keys" in e for e in rep["errors"]))

    def test_finalize_contract_rejects_failed_audit_and_accepts_warnings(self) -> None:
        dummy_out = self.tmp / "deck.pptx"
        dummy_out.write_bytes(b"PK")
        vals = self.tmp / "vals.json"
        atomic_write_json(
            vals,
            {
                "case_id": "CTD-02",
                "status": "completed",
                "output_pptx": str(dummy_out),
                "audit_passed": True,
                "warnings": ["Soft advisory: dark color adjusted"],
            },
        )
        rep_fail = finalize_contract(
            finalize_values_path=vals,
            work_dir=self.tmp / "work1",
            case_data={"case_id": "CTD-02"},
            audit_report={"passed": False, "violations": [{"check": "autofit_ban"}]},
        )
        self.assertFalse(rep_fail["converged"])

        rep_ok = finalize_contract(
            finalize_values_path=vals,
            work_dir=self.tmp / "work2",
            case_data={"case_id": "CTD-02"},
            audit_report={"passed": True, "violations": [], "warnings": ["Audit note"]},
        )
        self.assertTrue(rep_ok["converged"])
        self.assertEqual(rep_ok["status"], "completed")
        self.assertIn("Soft advisory: dark color adjusted", rep_ok["warnings"])
        self.assertIn("Audit note", rep_ok["warnings"])

    def test_wcag_luminance_and_contrast_math(self) -> None:
        self.assertAlmostEqual(relative_luminance("#000000"), 0.0, places=5)
        self.assertAlmostEqual(relative_luminance("#FFFFFF"), 1.0, places=5)
        self.assertAlmostEqual(compute_wcag_contrast("#000000", "#FFFFFF"), 21.0, places=2)
        self.assertGreater(compute_wcag_contrast("#F4F8FB", "#071A2F"), 14.0)
        self.assertLess(compute_wcag_contrast("#0C2138", "#071A2F"), 1.5)

    def test_read_image_dimensions_png_gif_bmp_jpeg(self) -> None:
        png = create_synthetic_png(self.tmp / "swath.png", width=640, height=320)
        self.assertEqual(read_image_dimensions(png), (640, 320))

        gif_bytes = b"GIF89a" + struct.pack("<HH", 300, 150) + b"\x00" * 20
        self.assertEqual(read_image_dimensions(gif_bytes), (300, 150))

        bmp_bytes = b"BM" + b"\x00" * 16 + struct.pack("<ii", 420, -210) + b"\x00" * 10
        self.assertEqual(read_image_dimensions(bmp_bytes), (420, 210))

        jpeg_bytes = (
            b"\xff\xd8"
            + b"\xff\xe0" + struct.pack(">H", 6) + b"JFIF"
            + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 480, 720) + b"\x00" * 6
            + b"\xff\xd9"
        )
        self.assertEqual(read_image_dimensions(jpeg_bytes), (720, 480))

    def test_probe_template_pptx_detects_light_dark_and_sha256(self) -> None:
        tmpl = create_marine_template_pptx(self.tmp / "template.pptx")
        info = probe_template_pptx(tmpl)
        self.assertGreaterEqual(len(info["layouts"]), 9)
        self.assertEqual(info["layouts"][0]["theme_tone"], "dark")
        self.assertEqual(info["layouts"][1]["theme_tone"], "light")
        self.assertEqual(info["layouts"][2]["theme_tone"], "dark")
        self.assertEqual(info["layouts"][8]["theme_tone"], "light")
        self.assertGreaterEqual(len(info["preserved_part_sha256"]), 13)
        self.assertEqual(info["existing_slide_count"], 1)

    def test_inspect_workspace_writes_digest_and_starter_and_is_read_only(self) -> None:
        tmpl = create_marine_template_pptx(self.tmp / "template.pptx")
        src = create_synthetic_source_deck(self.tmp / "start.pptx")
        assets = self.tmp / "assets"
        assets.mkdir()
        create_synthetic_png(assets / "profile.png", width=500, height=250)
        with open(str(assets / "stations.csv"), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Station", "Depth_m"])
            w.writerow(["S1", "3200"])

        before_tmpl = tmpl.read_bytes()
        before_src = src.read_bytes()
        work = self.tmp / "work"
        summary = inspect_workspace(
            template_path=tmpl,
            work_dir=work,
            source_deck_path=src,
            assets_dir=assets,
            workspace_dir=self.tmp,
        )
        self.assertEqual(summary["status"], "ok")
        self.assertTrue((work / "fit_digest.md").is_file())
        self.assertTrue((work / "fit.starter.json").is_file())
        self.assertEqual(tmpl.read_bytes(), before_tmpl)
        self.assertEqual(src.read_bytes(), before_src)


if __name__ == "__main__":
    unittest.main()
