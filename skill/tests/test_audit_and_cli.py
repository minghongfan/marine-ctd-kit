import sys; sys.dont_write_bytecode = True
"""Integration tests for tools/audit_deck_ooxml.py, CLI workflows, stdlib isolation, and hygiene."""

import ast
import json
import re
import subprocess
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, List

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import atomic_write_json, atomic_write_text, cleanup_temp_dir, make_temp_dir
from core.slide_migrate import (
    build_fitted_deck,
    create_marine_template_pptx,
    create_synthetic_png,
)
from core.template_probe import NS
from tools.audit_deck_ooxml import audit_deck

ALLOWED_EXTENSIONS = {".md", ".py", ".json", ".txt", ".csv"}
FORBIDDEN_MODULES = {
    "urllib",
    "winreg",
    "ctypes",
    "socket",
    "http",
    "ftplib",
    "requests",
    "httpx",
    "cv2",
}


def _tamper_zip(src: Path, dest: Path, part: str, fn: Callable[[bytes], bytes]) -> None:
    with zipfile.ZipFile(str(src), "r") as zin:
        with zipfile.ZipFile(str(dest), "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == part:
                    data = fn(data)
                zout.writestr(item.filename, data)


class TestAuditAndCLI(unittest.TestCase):
    """Tests for independent OOXML auditor, CLI subcommands, pure-stdlib help, and hygiene."""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_audit_cli_")
        self.template = create_marine_template_pptx(self.tmp / "template.pptx")
        self.png = create_synthetic_png(self.tmp / "bathymetry.png", width=800, height=400)
        self.base_spec = {
            "case_id": "AUD-2026-07",
            "footer": {"enabled": False, "text": ""},
            "slides": [
                {
                    "role": "cover",
                    "layout_index": 0,
                    "title": "Deep Trench Observatory",
                    "subtitle": "CTD Hydrography Summary",
                },
                {
                    "role": "content",
                    "layout_index": 2,
                    "title": "Abyssal Sensor Array",
                    "source_items": ["Optode sensor", "Salinity profiler"],
                    "bullets": ["Optode sensor", "Salinity profiler"],
                },
                {
                    "role": "figure",
                    "layout_index": 8,
                    "title": "Swath Depth Profile",
                    "image": {"path": str(self.png), "caption": "2:1 synthetic bathymetry"},
                },
                {
                    "role": "table",
                    "layout_index": 1,
                    "title": "CTD Station Table",
                    "table": {
                        "headers": ["Station", "Depth_m"],
                        "source_rows": [["MT-1", "4200"], ["MT-2", "10890"]],
                    },
                },
            ],
        }
        self.clean_pptx = self.tmp / "clean.pptx"
        build_fitted_deck(self.template, self.base_spec, self.clean_pptx)

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def _failed_checks(self, res: dict) -> List[str]:
        return [v["check"] for v in res["violations"]]

    def test_audit_passes_clean_light_and_dark_deck(self) -> None:
        res = audit_deck(self.template, self.clean_pptx, spec=self.base_spec)
        self.assertTrue(res["passed"])
        self.assertEqual(res["violation_count"], 0)
        self.assertEqual(res["checks"]["wcag_contrast"]["dark_slides"], 2)
        self.assertEqual(res["checks"]["wcag_contrast"]["light_slides"], 2)

    def test_audit_detects_master_layout_theme_sha256_mutation(self) -> None:
        bad = self.tmp / "bad_layout.pptx"
        _tamper_zip(self.clean_pptx, bad, "ppt/slideLayouts/slideLayout1.xml", lambda b: b + b" ")
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("master_layout_theme_sha256", self._failed_checks(res))

    def test_audit_detects_missing_placeholder_xfrm(self) -> None:
        bad = self.tmp / "bad_xfrm.pptx"

        def _drop_xfrm(raw: bytes) -> bytes:
            ET.register_namespace("p", NS["p"])
            ET.register_namespace("a", NS["a"])
            ET.register_namespace("r", NS["r"])
            root = ET.fromstring(raw)
            sp = root.find(".//p:sp", NS)
            sp_pr = sp.find("p:spPr", NS)
            sp_pr.remove(sp_pr.find("a:xfrm", NS))
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide1.xml", _drop_xfrm)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("placeholder_xfrm", self._failed_checks(res))

    def test_audit_detects_unused_empty_title1_placeholder(self) -> None:
        bad = self.tmp / "bad_empty_t1.pptx"

        def _add_empty(raw: bytes) -> bytes:
            empty = (
                '<p:sp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<p:nvSpPr><p:cNvPr id="777" name="Title 1"/><p:cNvSpPr/>'
                '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr/>'
                "<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>"
            )
            return raw.decode("utf-8").replace("</p:spTree>", empty + "</p:spTree>").encode("utf-8")

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide2.xml", _add_empty)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("unused_empty_placeholders", self._failed_checks(res))

    def test_audit_detects_normAutofit_and_spAutoFit_tags(self) -> None:
        bad = self.tmp / "bad_autofit.pptx"

        def _add_sp_autofit(raw: bytes) -> bytes:
            ET.register_namespace("p", NS["p"])
            ET.register_namespace("a", NS["a"])
            ET.register_namespace("r", NS["r"])
            root = ET.fromstring(raw)
            body_pr = root.find(".//a:bodyPr", NS)
            ET.SubElement(body_pr, "{%s}spAutoFit" % NS["a"])
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide2.xml", _add_sp_autofit)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("autofit_ban", self._failed_checks(res))

    def test_audit_detects_unnecessary_short_title_shrink_and_wrong_anchor(self) -> None:
        bad = self.tmp / "bad_shrink.pptx"

        def _shrink_short(raw: bytes) -> bytes:
            ET.register_namespace("p", NS["p"])
            ET.register_namespace("a", NS["a"])
            ET.register_namespace("r", NS["r"])
            root = ET.fromstring(raw)
            sp = root.find(".//p:sp", NS)
            rpr = sp.find("p:txBody/a:p/a:r/a:rPr", NS)
            rpr.attrib["sz"] = "1800"
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide1.xml", _shrink_short)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("title_wrap_and_shrink", self._failed_checks(res))

    def test_audit_detects_unshrunk_overflowing_title(self) -> None:
        bad = self.tmp / "bad_overflow.pptx"

        def _make_unshrunk_overflow(raw: bytes) -> bytes:
            ET.register_namespace("p", NS["p"])
            ET.register_namespace("a", NS["a"])
            ET.register_namespace("r", NS["r"])
            root = ET.fromstring(raw)
            for sp in root.findall(".//p:sp", NS):
                ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                if ph is not None and ph.attrib.get("type", "").lower() == "title":
                    t = sp.find("p:txBody/a:p/a:r/a:t", NS)
                    t.text = " ".join(["Biogeochemical Hydrography"] * 12)
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide2.xml", _make_unshrunk_overflow)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("title_wrap_and_shrink", self._failed_checks(res))

    def test_audit_detects_wcag_contrast_failure_on_light_and_dark_slides(self) -> None:
        bad_dark = self.tmp / "bad_wcag_dark.pptx"

        def _set_color(hex_val: str) -> Callable[[bytes], bytes]:
            def _mut(raw: bytes) -> bytes:
                ET.register_namespace("p", NS["p"])
                ET.register_namespace("a", NS["a"])
                ET.register_namespace("r", NS["r"])
                root = ET.fromstring(raw)
                for srgb in root.findall(".//a:rPr/a:solidFill/a:srgbClr", NS):
                    srgb.attrib["val"] = hex_val
                return ET.tostring(root, encoding="utf-8", xml_declaration=True)
            return _mut

        _tamper_zip(self.clean_pptx, bad_dark, "ppt/slides/slide2.xml", _set_color("0C223B"))
        res_d = audit_deck(self.template, bad_dark, spec=self.base_spec)
        self.assertIn("wcag_contrast", self._failed_checks(res_d))

        bad_light = self.tmp / "bad_wcag_light.pptx"
        _tamper_zip(self.clean_pptx, bad_light, "ppt/slides/slide3.xml", _set_color("EDF2F7"))
        res_l = audit_deck(self.template, bad_light, spec=self.base_spec)
        self.assertIn("wcag_contrast", self._failed_checks(res_l))

    def test_audit_detects_image_aspect_distortion_over_5pct(self) -> None:
        bad = self.tmp / "bad_img.pptx"

        def _stretch(raw: bytes) -> bytes:
            ET.register_namespace("p", NS["p"])
            ET.register_namespace("a", NS["a"])
            ET.register_namespace("r", NS["r"])
            root = ET.fromstring(raw)
            ext = root.find(".//p:pic/p:spPr/a:xfrm/a:ext", NS)
            ext.attrib["cy"] = str(int(int(ext.attrib["cy"]) * 1.4))
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        _tamper_zip(self.clean_pptx, bad, "ppt/slides/slide3.xml", _stretch)
        res = audit_deck(self.template, bad, spec=self.base_spec)
        self.assertFalse(res["passed"])
        self.assertIn("image_aspect_ratio", self._failed_checks(res))

    def test_audit_detects_cover_case_id_leak(self) -> None:
        bad = self.tmp / "bad_cid.pptx"
        _tamper_zip(
            self.clean_pptx,
            bad,
            "ppt/slides/slide1.xml",
            lambda b: b.replace(b"Deep Trench Observatory", b"Deep Trench AUD-2026-07"),
        )
        res = audit_deck(self.template, bad, spec=self.base_spec, case_id="AUD-2026-07")
        self.assertFalse(res["passed"])
        self.assertIn("cover_case_id_leak", self._failed_checks(res))

    def test_audit_detects_1to1_table_and_list_row_binding_drift(self) -> None:
        bad_tbl = self.tmp / "bad_tbl.pptx"
        _tamper_zip(
            self.clean_pptx,
            bad_tbl,
            "ppt/slides/slide4.xml",
            lambda b: b.replace(b"10890", b"99999"),
        )
        res_t = audit_deck(self.template, bad_tbl, spec=self.base_spec)
        self.assertIn("row_binding", self._failed_checks(res_t))

        bad_lst = self.tmp / "bad_lst.pptx"
        _tamper_zip(
            self.clean_pptx,
            bad_lst,
            "ppt/slides/slide2.xml",
            lambda b: b.replace(b"Optode sensor", b"Fabricated metric"),
        )
        res_l = audit_deck(self.template, bad_lst, spec=self.base_spec)
        self.assertIn("row_binding", self._failed_checks(res_l))

    def test_audit_enforces_footer_policy_both_disabled_and_enabled(self) -> None:
        spec_ftr = dict(self.base_spec)
        spec_ftr["footer"] = {"enabled": True, "text": "Approved Observatory Footer"}
        ftr_pptx = self.tmp / "with_ftr.pptx"
        build_fitted_deck(self.template, spec_ftr, ftr_pptx)
        self.assertTrue(audit_deck(self.template, ftr_pptx, spec=spec_ftr, footer_requested=True)["passed"])
        res_disallowed = audit_deck(self.template, ftr_pptx, spec=self.base_spec, footer_requested=False)
        self.assertFalse(res_disallowed["passed"])
        self.assertIn("footer_policy", self._failed_checks(res_disallowed))

    def test_cli_inspect_always_exits_zero_and_creates_work_artifacts(self) -> None:
        work = self.tmp / "cli_work"
        proc = subprocess.run(
            [
                sys.executable, "-B",
                str(SKILL_ROOT / "tools" / "fit_bathymetry_deck.py"),
                "inspect",
                "--template", str(self.template),
                "--work-dir", str(work),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertTrue((work / "fit_digest.md").is_file())
        self.assertTrue((work / "fit.starter.json").is_file())

    def test_cli_build_with_verify_flag_passes(self) -> None:
        spec_file = self.tmp / "spec.json"
        atomic_write_json(spec_file, self.base_spec)
        out_file = self.tmp / "cli_built.pptx"
        proc = subprocess.run(
            [
                sys.executable, "-B",
                str(SKILL_ROOT / "tools" / "fit_bathymetry_deck.py"),
                "build",
                "--template", str(self.template),
                "--spec", str(spec_file),
                "--output", str(out_file),
                "--verify",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertTrue(parsed["audit"]["passed"])

    def test_cli_audit_deck_ooxml_pass_and_fail_exit_codes(self) -> None:
        spec_file = self.tmp / "spec.json"
        atomic_write_json(spec_file, self.base_spec)
        ok = subprocess.run(
            [
                sys.executable, "-B",
                str(SKILL_ROOT / "tools" / "audit_deck_ooxml.py"),
                "--template", str(self.template),
                "--output", str(self.clean_pptx),
                "--spec", str(spec_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0)

        bad = self.tmp / "tampered_cli.pptx"
        _tamper_zip(self.clean_pptx, bad, "ppt/theme/theme1.xml", lambda b: b + b" ")
        fail = subprocess.run(
            [
                sys.executable, "-B",
                str(SKILL_ROOT / "tools" / "audit_deck_ooxml.py"),
                "--template", str(self.template),
                "--output", str(bad),
                "--spec", str(spec_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(fail.returncode, 1)

    def test_cli_finalize_converges_and_rejects_bad_contract(self) -> None:
        case_file = self.tmp / "case.json"
        atomic_write_json(
            case_file,
            {
                "case_id": "AUD-2026-07",
                "output_contract": {"mode": "strict", "allowed_files": ["clean.pptx"]},
            },
        )
        vals = self.tmp / "vals.json"
        atomic_write_json(
            vals,
            {
                "case_id": "AUD-2026-07",
                "status": "completed",
                "output_pptx": str(self.clean_pptx),
                "audit_passed": True,
            },
        )
        spec_file = self.tmp / "spec.json"
        atomic_write_json(spec_file, self.base_spec)
        ok = subprocess.run(
            [
                sys.executable, "-B",
                str(SKILL_ROOT / "tools" / "fit_bathymetry_deck.py"),
                "finalize",
                "--finalize-values", str(vals),
                "--work-dir", str(self.tmp / "fin_work"),
                "--case-json", str(case_file),
                "--template", str(self.template),
                "--spec", str(spec_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertTrue(json.loads(ok.stdout)["converged"])

    def test_pure_stdlib_cli_help_with_third_party_modules_blocked(self) -> None:
        blocker_code = (
            "import sys, runpy\n"
            "BLOCKED = {'pptx', 'PIL', 'fitz', 'lxml', 'yaml', 'numpy'}\n"
            "class Blocker:\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        if fullname.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('Blocked for pure-stdlib test: ' + fullname)\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "script = sys.argv[1]\n"
            "sys.argv = [script, '--help']\n"
            "try:\n"
            "    runpy.run_path(script, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    raise SystemExit(exc.code)\n"
        )
        for rel in ("tools/fit_bathymetry_deck.py", "tools/audit_deck_ooxml.py"):
            proc = subprocess.run(
                [sys.executable, "-B", "-c", blocker_code, str(SKILL_ROOT / rel)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, rel + " failed pure-stdlib --help: " + proc.stderr)
            self.assertIn("usage:", proc.stdout.lower())

    def test_package_hygiene_invariants(self) -> None:
        files = [p for p in SKILL_ROOT.rglob("*") if p.is_file()]
        self.assertLessEqual(len(files), 45)
        total_bytes = sum(p.stat().st_size for p in files)
        self.assertLess(total_bytes, 1_500_000)

        skill_md_lines = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(skill_md_lines), 85)
        self.assertLessEqual(len(skill_md_lines), 110)
        self.assertFalse((SKILL_ROOT / "BENCHMARK.md").exists())
        self.assertFalse((SKILL_ROOT / "benchmarks").exists())
        self.assertFalse((SKILL_ROOT / "LICENSE").exists())
        self.assertTrue((SKILL_ROOT / "LICENSE.txt").is_file())

        for p in files:
            self.assertNotIn("__pycache__", p.parts)
            self.assertFalse(p.is_symlink())
            self.assertIn(p.suffix.lower(), ALLOWED_EXTENSIONS, "Forbidden extension: %s" % p)
            raw = p.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM in %s" % p)
            self.assertNotIn(b"\r\n", raw, "CRLF line endings in %s" % p)
            if p.suffix.lower() == ".py":
                text = raw.decode("utf-8")
                first_line = text.splitlines()[0]
                self.assertEqual(
                    first_line,
                    "import sys; sys.dont_write_bytecode = True",
                    "Line 1 mismatch in %s" % p,
                )
                banned_future = "from __future__" + " import annotations"
                banned_td = "Temporary" + "Directory"
                banned_mkd = "mkd" + "temp"
                self.assertNotIn(banned_future, text, "Future annotations in %s" % p)
                self.assertNotIn(banned_td, text, "Forbidden tempdir class in %s" % p)
                self.assertNotIn(banned_mkd, text, "Forbidden tempdir fn in %s" % p)
                tree = ast.parse(text, filename=str(p))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, FORBIDDEN_MODULES, "Forbidden import %s in %s" % (top, p))
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, FORBIDDEN_MODULES, "Forbidden import %s in %s" % (top, p))


if __name__ == "__main__":
    unittest.main()
