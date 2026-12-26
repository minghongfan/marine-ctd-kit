import sys; sys.dont_write_bytecode = True
"""Unit tests for core/version_audit.py zero-drift SHA-256 auditing, snapshots & reproduce.py."""

import io
import json
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import atomic_write_bytes, cleanup_tempdir, make_safe_tempdir
from core.version_audit import (
    apply_patch_spec,
    audit_zero_drift,
    check_archive_xml_integrity,
    coalesce_operations,
    render_pptx_previews,
    sha256_file,
    verify_patched_deck,
)
from selftest.ocean_fixtures import build_ocean_expedition_pptx


def _mutate_zip_part(path: Path, part: str, fn) -> None:
    with zipfile.ZipFile(str(path), "r") as zf:
        infos = zf.infolist()
        raw = {i.filename: zf.read(i.filename) for i in infos}
    raw[part] = fn(raw[part])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out_zf:
        for i in infos:
            ni = zipfile.ZipInfo(filename=i.filename, date_time=i.date_time)
            ni.compress_type = i.compress_type
            ni.external_attr = i.external_attr
            out_zf.writestr(ni, raw[i.filename])
    atomic_write_bytes(path, buf.getvalue())


class TestVersionAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_safe_tempdir(prefix="sonar_test_audit_")
        self.src = build_ocean_expedition_pptx(self.tmp / "baseline.pptx")
        self.work = self.tmp / "work"

    def tearDown(self) -> None:
        cleanup_tempdir(self.tmp)

    def test_snapshots_v0_to_vk_and_change_log_emitted(self) -> None:
        spec = {
            "case_id": "AUDIT-01",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 05"},
                {"op": "update_table_cell", "slide_index": 2, "shape_id": "4", "row": 1, "col": 2, "new_text": "-67.0"},
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        self.assertEqual(sha256_file(self.work / "versions" / "v0.pptx"), sha256_file(self.src))
        last_ver = manifest["versions"][-1]["filename"]
        self.assertEqual(sha256_file(self.work / "versions" / last_ver), manifest["patched_sha256"])
        log_text = (self.work / "change_log.md").read_text(encoding="utf-8")
        self.assertIn("Zero-Drift Audit", log_text)
        self.assertIn("v0.pptx", log_text)

    def test_coalesce_operations_groups_chart_edits_within_segments(self) -> None:
        ops = [
            {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 0, "new_value": 34.71},
            {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "A", "new_text": "B"},
            {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 1, "new_value": 34.75},
            {"op": "delete_slide", "slide_index": 5},
            {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 2, "new_value": 34.80},
        ]
        grouped = coalesce_operations(ops)
        self.assertEqual(len(grouped), 4)
        self.assertEqual(grouped[0]["op"], "update_chart_batch")
        self.assertEqual(len(grouped[0]["edits"]), 2)
        self.assertEqual(grouped[1]["op"], "replace_text")
        self.assertEqual(grouped[2]["op"], "delete_slide")
        self.assertEqual(grouped[3]["op"], "update_chart_batch")
        self.assertEqual(len(grouped[3]["edits"]), 1)

    def test_reproduce_script_is_bit_for_bit_deterministic(self) -> None:
        spec = {
            "case_id": "AUDIT-REPRO",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 06"},
                {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 0, "new_value": 34.71},
                {"op": "update_notes", "slide_index": 2, "text": "Deterministic marine watch note."},
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        repro_script = Path(manifest["reproduce_path"])
        proc = subprocess.run(
            [sys.executable, "-B", str(repro_script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["sha256_match"])
        self.assertTrue(payload["verify_passed"])
        self.assertEqual(payload["reproduced_sha256"], manifest["patched_sha256"])

    def test_idempotent_rerun_cleans_stale_version_snapshots(self) -> None:
        spec_long = {
            "case_id": "AUDIT-IDEM",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 05"},
                {"op": "update_table_cell", "slide_index": 2, "shape_id": "4", "row": 1, "col": 2, "new_text": "-67.0"},
                {"op": "update_notes", "slide_index": 2, "text": "Long run"},
            ],
        }
        m1 = apply_patch_spec(self.src, spec_long, self.work)
        self.assertGreaterEqual(len(m1["versions"]), 4)

        spec_short = {
            "case_id": "AUDIT-IDEM",
            "operations": [
                {"op": "update_notes", "slide_index": 2, "text": "Short run"},
            ],
        }
        m2 = apply_patch_spec(self.src, spec_short, self.work)
        self.assertEqual(len(m2["versions"]), 2)
        actual_files = sorted(p.name for p in (self.work / "versions").iterdir())
        self.assertEqual(actual_files, ["v0.pptx", "v1.pptx"])

    def test_audit_zero_drift_catches_untouched_slide_tamper(self) -> None:
        spec = {
            "case_id": "AUDIT-S4",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 07"}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        patched = Path(manifest["patched_pptx"])
        _mutate_zip_part(patched, "ppt/slides/slide4.xml", lambda b: b.replace(b"Locked", b"Edited"))
        zd = audit_zero_drift(self.src, patched, set(manifest["modified_slide_parts"]), set(), set())
        self.assertFalse(zd["passed"])
        self.assertEqual(zd["drift_violations"][0]["category"], "untouched_slide")

    def test_audit_zero_drift_catches_master_layout_and_theme_tamper(self) -> None:
        spec = {"case_id": "AUDIT-STRUCT", "operations": []}
        manifest = apply_patch_spec(self.src, spec, self.work)
        patched = Path(manifest["patched_pptx"])
        for part, expected_cat, old_b, new_b in (
            ("ppt/slideMasters/slideMaster1.xml", "slideMasters", b"accent1", b"accent9"),
            ("ppt/slideLayouts/slideLayout1.xml", "slideLayouts", b"OceanContent", b"AlteredLayout"),
            ("ppt/theme/theme1.xml", "themes", b"AbyssalMarine", b"AlteredTheme"),
        ):
            copy_p = self.tmp / (expected_cat + ".pptx")
            atomic_write_bytes(copy_p, patched.read_bytes())
            _mutate_zip_part(copy_p, part, lambda b, o=old_b, n=new_b: b.replace(o, n))
            zd = audit_zero_drift(self.src, copy_p, set(), set(), set())
            self.assertFalse(zd["passed"])
            self.assertEqual(zd["drift_violations"][0]["category"], expected_cat)

    def test_check_archive_xml_integrity_catches_malformed_xml_and_dangling_rel(self) -> None:
        bad_xml = self.tmp / "bad_xml.pptx"
        atomic_write_bytes(bad_xml, self.src.read_bytes())
        _mutate_zip_part(bad_xml, "ppt/slides/slide1.xml", lambda b: b + b"<unclosed>")
        rep1 = check_archive_xml_integrity(bad_xml)
        self.assertFalse(rep1["valid"])

        dangling = self.tmp / "dangling.pptx"
        atomic_write_bytes(dangling, self.src.read_bytes())
        _mutate_zip_part(
            dangling,
            "ppt/slides/_rels/slide1.xml.rels",
            lambda b: b.replace(b"notesSlide1.xml", b"missingNotes99.xml"),
        )
        rep2 = check_archive_xml_integrity(dangling)
        self.assertFalse(rep2["valid"])
        self.assertTrue(any("Dangling internal relationship" in e for e in rep2["errors"]))

    def test_verify_catches_chart_cache_desync_and_formula_destruction(self) -> None:
        spec = {
            "case_id": "AUDIT-DESYNC",
            "operations": [
                {"op": "update_chart", "slide_index": 3, "shape_id": "6", "target": "val", "series_index": 0, "point_index": 0, "new_value": 34.71}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        patched = Path(manifest["patched_pptx"])
        _mutate_zip_part(patched, "ppt/charts/chart1.xml", lambda b: b.replace(b">34.71<", b">39.99<"))
        rep = verify_patched_deck(self.src, patched, spec, manifest)
        self.assertFalse(rep["passed"])
        self.assertTrue(any("chart XML cache" in blk for blk in rep["blockers"]))

    def test_verify_catches_dropped_slidenum_and_hyperlink(self) -> None:
        spec = {
            "case_id": "AUDIT-FLDLINK",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 08"}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        patched = Path(manifest["patched_pptx"])
        _mutate_zip_part(patched, "ppt/slides/slide1.xml", lambda b: b.replace(b'type="slidenum"', b'type="datetime"'))
        rep = verify_patched_deck(self.src, patched, spec, manifest)
        self.assertFalse(rep["passed"])
        self.assertTrue(any("slidenum" in blk for blk in rep["blockers"]))

    def test_soft_advisory_goes_strictly_into_warnings_not_blockers(self) -> None:
        long_text = "Abyssal conductivity profile calibration sample. " * 26
        spec = {
            "case_id": "AUDIT-WARN",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": long_text}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        rep = verify_patched_deck(self.src, Path(manifest["patched_pptx"]), spec, manifest)
        self.assertTrue(rep["passed"])
        self.assertEqual(rep["blockers"], [])
        self.assertTrue(any("dense text" in w for w in rep["warnings"]))

    def test_verify_preview_soft_warning_fallback_when_soffice_absent(self) -> None:
        spec = {
            "case_id": "AUDIT-PREV-NO-SOFFICE",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 10"}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        previews_dir = self.work / "previews"
        with mock.patch.object(shutil, "which", return_value=None):
            rep = verify_patched_deck(
                self.src,
                Path(manifest["patched_pptx"]),
                spec,
                manifest,
                previews_dir=previews_dir,
                render_previews=True,
            )
        self.assertTrue(rep["passed"])
        self.assertEqual(rep["blockers"], [])
        self.assertIsNotNone(rep["previews"])
        self.assertFalse(rep["previews"]["rendered"])
        self.assertTrue(any("LibreOffice" in w for w in rep["warnings"]))

    def test_preview_persistence_keeps_pdf_and_pngs_and_preserves_deck_sha256(self) -> None:
        spec = {
            "case_id": "AUDIT-PREV-PERSIST",
            "operations": [
                {"op": "replace_text", "slide_index": 1, "shape_id": "3", "old_text": "CTD Cast 04", "new_text": "CTD Cast 12"}
            ],
        }
        manifest = apply_patch_spec(self.src, spec, self.work)
        patched = Path(manifest["patched_pptx"])
        before_sha = sha256_file(patched)
        previews_dir = self.work / "previews"

        if shutil.which("soffice") or shutil.which("libreoffice"):
            rep = verify_patched_deck(
                self.src,
                patched,
                spec,
                manifest,
                previews_dir=previews_dir,
                render_previews=True,
            )
            self.assertTrue(rep["passed"])
            self.assertEqual(sha256_file(patched), before_sha)
            self.assertTrue(rep["zero_drift"]["passed"])
            self.assertTrue(rep["previews"]["rendered"])
            pdf_p = Path(rep["previews"]["pdf_path"])
            self.assertTrue(pdf_p.is_file())
            self.assertEqual(pdf_p.name, "patched_preview.pdf")
            if rep["previews"]["png_paths"]:
                self.assertEqual(len(rep["previews"]["png_paths"]), 5)
                for png_str in rep["previews"]["png_paths"]:
                    self.assertTrue(Path(png_str).is_file())
        else:
            def _fake_soffice(cmd, **kwargs):
                outdir = Path(cmd[cmd.index("--outdir") + 1])
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / (patched.stem + ".pdf")).write_bytes(b"%PDF-1.4\n%%EOF\n")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(shutil, "which", return_value="/usr/bin/soffice"):
                with mock.patch.object(subprocess, "run", side_effect=_fake_soffice):
                    prev = render_pptx_previews(patched, previews_dir)
            self.assertTrue(prev["rendered"])
            self.assertTrue((previews_dir / "patched_preview.pdf").is_file())
            self.assertEqual(sha256_file(patched), before_sha)


if __name__ == "__main__":
    unittest.main()
