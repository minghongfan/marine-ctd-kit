import sys; sys.dont_write_bytecode = True
"""Offline adversarial fault-injection probes for sonar-slide-patch (6 real probes)."""

import io
import json
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import atomic_write_bytes, cleanup_tempdir, make_safe_tempdir
from core.chart_sync import FormulaCellProtectionError
from core.contract import (
    ContractSecurityError,
    assert_safe_path,
    atomic_write_json,
    load_json_file,
)
from core.ooxml_edit import A_NS, inspect_pptx
from core.version_audit import apply_patch_spec, verify_patched_deck
from selftest.ocean_fixtures import build_ocean_expedition_pptx
from tools.patch_sonar_deck import main as cli_main


def _tamper_zip_member(pptx_path: Path, member_name: str, mutate_fn: Callable[[bytes], bytes]) -> None:
    """Rewrite a single ZIP member inside pptx_path to simulate adversarial post-patch tampering."""
    with zipfile.ZipFile(str(pptx_path), "r") as zf:
        infos = zf.infolist()
        parts = {info.filename: zf.read(info.filename) for info in infos}
    parts[member_name] = mutate_fn(parts[member_name])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out_zf:
        for info in infos:
            ni = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            ni.compress_type = info.compress_type
            ni.external_attr = info.external_attr
            out_zf.writestr(ni, parts[info.filename])
    atomic_write_bytes(pptx_path, buf.getvalue())


def probe_1_formula_cell_overwrite_refusal() -> None:
    """Probe 1: Strictly refuse overwriting Excel formula cells (<f> / =...) with zero partial mutation."""
    tmp = make_safe_tempdir(prefix="sonar_probe1_")
    try:
        src = build_ocean_expedition_pptx(tmp / "ocean_baseline.pptx")
        work = tmp / "work"
        # Batch mixes a valid point edit (B2) with a forbidden formula cell edit (series 1 -> C2 =AVERAGE(B2:B4))
        bad_spec = {
            "case_id": "PROBE-FORMULA-01",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 0,
                    "new_value": 34.91,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 1,
                    "point_index": 0,
                    "new_value": 35.00,
                },
            ],
        }
        refused = False
        try:
            apply_patch_spec(src, bad_spec, work)
        except FormulaCellProtectionError as exc:
            refused = "C2" in str(exc)
        assert refused, "Expected FormulaCellProtectionError on TrenchCTD!C2"

        # Also test direct cell target on B5 (=SUM(B2:B4)) via CLI -> must return non-zero
        bad_cell_spec = {
            "case_id": "PROBE-FORMULA-01B",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "cell",
                    "cell_ref": "TrenchCTD!B5",
                    "new_value": 999.0,
                }
            ],
        }
        spec_path = tmp / "bad_cell_spec.json"
        atomic_write_json(spec_path, bad_cell_spec)
        rc = cli_main(["patch", "--spec", str(spec_path), "--work-dir", str(tmp / "work_cli")])
        assert rc != 0, "CLI patch must fail on formula cell overwrite"
        assert not (tmp / "work_cli" / "patched.pptx").exists(), "Must not write patched.pptx on refusal"
    finally:
        cleanup_tempdir(tmp)


def probe_2_zero_drift_tamper_detection() -> None:
    """Probe 2: Catch stealth post-patch tampering on untouched slides AND theme XML via SHA-256 audit."""
    tmp = make_safe_tempdir(prefix="sonar_probe2_")
    try:
        src = build_ocean_expedition_pptx(tmp / "ocean_baseline.pptx")
        work = tmp / "work"
        spec = {
            "case_id": "PROBE-DRIFT-02",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "replace_text",
                    "slide_index": 1,
                    "shape_id": "3",
                    "old_text": "CTD Cast 04",
                    "new_text": "CTD Cast 08",
                }
            ],
        }
        manifest = apply_patch_spec(src, spec, work)
        patched = Path(manifest["patched_pptx"])
        clean_rep = verify_patched_deck(src, patched, spec, manifest)
        assert clean_rep["passed"], "Baseline clean patch should pass verification"

        # Inject stealth tamper into untouched Slide 4
        tampered_slide = tmp / "tampered_slide4.pptx"
        atomic_write_bytes(tampered_slide, patched.read_bytes())
        _tamper_zip_member(
            tampered_slide,
            "ppt/slides/slide4.xml",
            lambda b: b.replace(b"do not alter.", b"do not alter!"),
        )
        rep_s4 = verify_patched_deck(src, tampered_slide, spec, manifest)
        assert not rep_s4["passed"], "Verify must fail when untouched slide4.xml is tampered"
        assert not rep_s4["zero_drift"]["passed"], "Zero-drift must flag untouched slide4.xml"

        # Inject stealth tamper into ppt/theme/theme1.xml
        tampered_theme = tmp / "tampered_theme.pptx"
        atomic_write_bytes(tampered_theme, patched.read_bytes())
        _tamper_zip_member(
            tampered_theme,
            "ppt/theme/theme1.xml",
            lambda b: b.replace(b"0B2545", b"0B2546"),
        )
        rep_th = verify_patched_deck(src, tampered_theme, spec, manifest)
        assert not rep_th["passed"], "Verify must fail when theme1.xml is tampered"
        assert any(
            v["category"] == "themes" for v in rep_th["zero_drift"]["drift_violations"]
        ), "Drift violations must report themes category"
    finally:
        cleanup_tempdir(tmp)


def probe_3_cross_run_hyperlink_slidenum_and_selective_autofit() -> None:
    """Probe 3: Preserve bold/italic/color/hyperlink/<a:fld slidenum> and strip autofit ONLY on modified slides."""
    tmp = make_safe_tempdir(prefix="sonar_probe3_")
    try:
        src = build_ocean_expedition_pptx(tmp / "ocean_baseline.pptx")
        work = tmp / "work"
        spec = {
            "case_id": "PROBE-STYLE-03",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "replace_text",
                    "slide_index": 1,
                    "shape_id": "3",
                    "old_text": "CTD Cast 04 BCO-DMO Station Alpha",
                    "new_text": "CTD Cast 09 BCO-DMO Station Challenger",
                }
            ],
        }
        manifest = apply_patch_spec(src, spec, work)
        patched = Path(manifest["patched_pptx"])
        rep = verify_patched_deck(src, patched, spec, manifest)
        assert rep["passed"], "Verification failed: " + json.dumps(rep["blockers"])

        info = inspect_pptx(patched)
        s1 = info["slides"][0]
        s4 = info["slides"][3]

        # Slide 1 was modified: normAutofit and spAutoFit MUST be stripped (0)
        assert s1["autofit"]["normAutofit"] == 0, "Slide 1 normAutofit must be stripped"
        assert s1["autofit"]["spAutoFit"] == 0, "Slide 1 spAutoFit must be stripped"
        # Slide 4 was untouched: normAutofit and spAutoFit MUST remain intact!
        assert s4["autofit"]["normAutofit"] == 1, "Untouched Slide 4 normAutofit must NOT be stripped"
        assert s4["autofit"]["spAutoFit"] == 1, "Untouched Slide 4 spAutoFit must NOT be stripped"

        sh3 = [sh for sh in s1["shapes"] if sh["shape_id"] == "3"][0]
        p0 = sh3["paragraphs"][0]
        # Bold run 0 preserved, hyperlink preserved, slidenum field preserved
        assert p0["runs"][0]["bold"] is True, "Run 0 bold styling must be preserved"
        assert p0["runs"][0]["color"] == "#0B2545", "Run 0 color must be preserved"
        links = [r["hyperlink_target"] for r in p0["runs"] if r.get("hyperlink_rid")]
        assert "https://www.bco-dmo.org/dataset/mariana-ctd-04" in links, "Hyperlink must survive cross-run edit"
        slidenums = [f for f in p0["fields"] if f.get("type") == "slidenum"]
        assert len(slidenums) == 1, "<a:fld type='slidenum'> must survive untouched"
    finally:
        cleanup_tempdir(tmp)


def probe_4_multipoint_chart_dual_sync_and_desync_trap() -> None:
    """Probe 4: Multi-point edits on same shape_id validate against final workbook state and catch cache desync."""
    tmp = make_safe_tempdir(prefix="sonar_probe4_")
    try:
        src = build_ocean_expedition_pptx(tmp / "ocean_baseline.pptx")
        work = tmp / "work"
        # Multiple edits on SAME chart shape_id="6", including overwriting point 0 twice (34.69 -> 34.77)
        spec = {
            "case_id": "PROBE-CHART-04",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 0,
                    "expected_old": "34.68",
                    "new_value": 34.69,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 0,
                    "expected_old": 34.69,
                    "new_value": 34.77,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 2,
                    "expected_old": 34.72,
                    "new_value": 34.81,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "cat",
                    "series_index": 0,
                    "point_index": 0,
                    "new_value": "2100m",
                },
            ],
        }
        manifest = apply_patch_spec(src, spec, work)
        patched = Path(manifest["patched_pptx"])
        rep = verify_patched_deck(src, patched, spec, manifest)
        assert rep["passed"], "Multi-point chart dual-sync failed: " + json.dumps(rep["blockers"])
        assert rep["formula_integrity"]["formula_cells_checked"] == 4, "All 4 formula cells must be verified"

        # Fault injection: desync chart1.xml cache from embedded .xlsx
        desynced = tmp / "desynced_chart.pptx"
        atomic_write_bytes(desynced, patched.read_bytes())
        _tamper_zip_member(
            desynced,
            "ppt/charts/chart1.xml",
            lambda b: b.replace(b">34.77<", b">34.99<"),
        )
        rep_bad = verify_patched_deck(src, desynced, spec, manifest)
        assert not rep_bad["passed"], "Verify must catch chart XML cache desync"
    finally:
        cleanup_tempdir(tmp)


def probe_5_strict_contract_and_case_id_gates() -> None:
    """Probe 5: Enforce dual-mode output_contract, needs_agent_mapping, case_id mismatch & mandatory key refusals."""
    tmp = make_safe_tempdir(prefix="sonar_probe5_")
    try:
        in_dir = tmp / "input"
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        in_dir.mkdir(parents=True, exist_ok=True)

        src = build_ocean_expedition_pptx(in_dir / "expedition.pptx")
        case_data = {
            "case_id": "MARIANA-2026-09",
            "source_pptx": "expedition.pptx",
            "output_contract": {
                "allowed_files": ["final_deck.pptx", "mission_summary.json"],
                "mandatory_keys": ["cruise_vessel", "verified_salinity_psu"],
            },
        }
        atomic_write_json(in_dir / "case.json", case_data)

        spec = {
            "case_id": "MARIANA-2026-09",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "update_table_cell",
                    "slide_index": 2,
                    "shape_id": "4",
                    "row": 1,
                    "col": 3,
                    "expected_old": "156.2",
                    "new_text": "159.4",
                }
            ],
        }
        spec_path = work_dir / "patch_spec.json"
        atomic_write_json(spec_path, spec)
        assert cli_main(["patch", "--spec", str(spec_path), "--work-dir", str(work_dir)]) == 0

        # 5a: Strict mode WITHOUT --finalize-values -> must block with needs_agent_mapping=True, contract_valid=False
        rc_no_fv = cli_main(
            ["finalize", "--input-dir", str(in_dir), "--work-dir", str(work_dir), "--output-dir", str(out_dir)]
        )
        assert rc_no_fv != 0, "Strict finalize without --finalize-values must block"
        fin_rep = load_json_file(work_dir / "finalize_report.json")
        assert fin_rep["contract_valid"] is False
        assert fin_rep["output_contract_check"]["needs_agent_mapping"] is True

        # 5b: Wrong case_id -> must refuse completed
        bad_id_fv = work_dir / "fv_bad_id.json"
        atomic_write_json(
            bad_id_fv,
            {
                "case_id": "WRONG-CASE-99",
                "values": {"cruise_vessel": "R/V Kilo Moana", "verified_salinity_psu": "34.77"},
                "file_mapping": {"final_deck.pptx": "patched_pptx", "mission_summary.json": "@contract_values"},
            },
        )
        rc_bad_id = cli_main(
            [
                "finalize",
                "--input-dir", str(in_dir),
                "--work-dir", str(work_dir),
                "--output-dir", str(out_dir),
                "--finalize-values", str(bad_id_fv),
            ]
        )
        assert rc_bad_id != 0, "Mismatched case_id must be refused"

        # 5c: Missing mandatory key -> must refuse completed
        missing_key_fv = work_dir / "fv_missing_key.json"
        atomic_write_json(
            missing_key_fv,
            {
                "case_id": "MARIANA-2026-09",
                "values": {"cruise_vessel": "R/V Kilo Moana"},
                "file_mapping": {"final_deck.pptx": "patched_pptx", "mission_summary.json": "@contract_values"},
            },
        )
        rc_missing = cli_main(
            [
                "finalize",
                "--input-dir", str(in_dir),
                "--work-dir", str(work_dir),
                "--output-dir", str(out_dir),
                "--finalize-values", str(missing_key_fv),
            ]
        )
        assert rc_missing != 0, "Missing mandatory key must be refused"

        # 5d: Valid finalize-values -> completed + idempotent rerun!
        good_fv = work_dir / "fv_good.json"
        atomic_write_json(
            good_fv,
            {
                "case_id": "MARIANA-2026-09",
                "values": {"cruise_vessel": "R/V Kilo Moana", "verified_salinity_psu": "34.77"},
                "file_mapping": {"final_deck.pptx": "patched_pptx", "mission_summary.json": "@contract_values"},
            },
        )
        for _ in range(2):
            rc_ok = cli_main(
                [
                    "finalize",
                    "--input-dir", str(in_dir),
                    "--work-dir", str(work_dir),
                    "--output-dir", str(out_dir),
                    "--finalize-values", str(good_fv),
                ]
            )
            assert rc_ok == 0, "Valid strict finalize and idempotent rerun must succeed"
        assert sorted(p.name for p in out_dir.iterdir()) == ["final_deck.pptx", "mission_summary.json"]
    finally:
        cleanup_tempdir(tmp)


def probe_6_missing_notes_path_escape_and_pure_stdlib_help() -> None:
    """Probe 6: Synthesize missing notesSlide safely, reject path escapes, and verify pure-stdlib CLI --help."""
    tmp = make_safe_tempdir(prefix="sonar_probe6_")
    try:
        src = build_ocean_expedition_pptx(tmp / "ocean_baseline.pptx")
        work = tmp / "work"
        # Slide 2 has NO notesSlide initially -> must synthesize valid notesSlide2.xml cleanly
        spec = {
            "case_id": "PROBE-NOTES-06",
            "source_pptx": str(src),
            "operations": [
                {
                    "op": "update_notes",
                    "slide_index": 2,
                    "mode": "replace",
                    "text": "Verified Kongsberg EM122 acoustic backscatter calibration at 12 kHz.",
                }
            ],
        }
        manifest = apply_patch_spec(src, spec, work)
        patched = Path(manifest["patched_pptx"])
        rep = verify_patched_deck(src, patched, spec, manifest)
        assert rep["passed"], "Missing notesSlide synthesis failed: " + json.dumps(rep["blockers"])
        assert rep["xml_integrity"]["valid"], "Synthesized notesSlide XML/rels must be valid"
        assert rep["zero_drift"]["passed"], "Notes synthesis must keep slide XMLs zero-drift"

        # Path escape rejection ('..')
        escape_blocked = False
        try:
            assert_safe_path(tmp / "root_box", Path("../outside.pptx"))
        except ContractSecurityError:
            escape_blocked = True
        assert escape_blocked, "Path traversal '..' must raise ContractSecurityError"

        # Pure-stdlib --help check with optional third-party modules import-blocked
        blocker_code = (
            "import sys; sys.dont_write_bytecode = True\n"
            "BLOCKED = {'pptx', 'openpyxl', 'lxml', 'yaml'}\n"
            "class _Blocker:\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('Blocked for pure-stdlib probe: ' + name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _Blocker())\n"
            "import runpy\n"
            "target_script = sys.argv[1]\n"
            "sys.argv = [target_script, '--help']\n"
            "try:\n"
            "    runpy.run_path(target_script, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    sys.exit(exc.code)\n"
        )
        cli_script = str(SKILL_ROOT / "tools" / "patch_sonar_deck.py")
        proc = subprocess.run(
            [sys.executable, "-B", "-c", blocker_code, cli_script],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, "Pure-stdlib --help failed: " + proc.stderr
        assert "inspect" in proc.stdout and "finalize" in proc.stdout
    finally:
        cleanup_tempdir(tmp)


def main() -> int:
    probes: List[Tuple[str, Callable[[], None]]] = [
        ("1_formula_cell_overwrite_refusal", probe_1_formula_cell_overwrite_refusal),
        ("2_zero_drift_tamper_detection", probe_2_zero_drift_tamper_detection),
        ("3_cross_run_hyperlink_slidenum_and_selective_autofit", probe_3_cross_run_hyperlink_slidenum_and_selective_autofit),
        ("4_multipoint_chart_dual_sync_and_desync_trap", probe_4_multipoint_chart_dual_sync_and_desync_trap),
        ("5_strict_contract_and_case_id_gates", probe_5_strict_contract_and_case_id_gates),
        ("6_missing_notes_path_escape_and_pure_stdlib_help", probe_6_missing_notes_path_escape_and_pure_stdlib_help),
    ]
    passed = 0
    for name, fn in probes:
        try:
            fn()
            passed += 1
            print("[PASS] " + name)
        except Exception as exc:
            print("[FAIL] " + name + ": " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
    print("OCEAN PROBES: " + str(passed) + "/" + str(len(probes)) + " passed")
    return 0 if passed == len(probes) else 1


if __name__ == "__main__":
    sys.exit(main())
