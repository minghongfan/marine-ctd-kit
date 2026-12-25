import sys; sys.dont_write_bytecode = True
"""Six offline adversarial fault-injection probes for ocean-fig-craft.

Runs end-to-end fault injection inside isolated temporary directories and cleans
up all temporary files unconditionally. Exits 0 and prints:
    OCEAN PROBES: 6/6 passed
"""

import json
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import evaluate_output_contract, finalize_contract, load_case_contract
from core.io_utils import (
    PathSecurityError,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    ensure_safe_path,
    make_temp_dir,
    upsert_png_metadata_and_dpi,
)
from core.plot_spec import SpecValidationError, craft_figure
from tools.check_ocean_fig import verify_ocean_figure


def _write_station_chl_csv(path: Path) -> Path:
    """Create a realistic Pacific & Southern Ocean chlorophyll-a replicate CSV."""
    lines = ["station,basin,chlorophyll_a_mg_m3"]
    data = {
        ("Kuroshio_St1", "Pacific"): [0.42, 0.45, 0.39, 0.48, 0.44, 0.41, 0.46, 0.43, 0.47, 0.40, 0.45, 0.44],
        ("Kuroshio_St1", "Southern"): [0.68, 0.72, 0.65, 0.74, 0.70, 0.69, 0.71, 0.67, 0.73, 0.66, 0.71, 0.70],
        ("Equatorial_St2", "Pacific"): [0.88, 0.92, 0.85, 0.94, 0.90, 0.87, 0.91, 0.89, 0.93, 0.86, 0.90, 0.89],
        ("Equatorial_St2", "Southern"): [1.32, 1.38, 1.29, 1.41, 1.35, 1.33, 1.36, 1.31, 1.39, 1.30, 1.37, 1.34],
        ("Subantarctic_St3", "Pacific"): [1.12, 1.18, 1.09, 1.21, 1.15, 1.13, 1.16, 1.11, 1.19, 1.10, 1.17, 1.14],
        ("Subantarctic_St3", "Southern"): [2.15, 2.24, 2.08, 2.28, 2.19, 2.16, 2.21, 2.12, 2.26, 2.10, 2.22, 2.18],
    }
    for (st, bs), vals in data.items():
        for v in vals:
            lines.append("{},{},{:.3f}".format(st, bs, v))
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def _valid_bar_spec(stem: str = "chl_stations") -> Dict[str, Any]:
    return {
        "title": "Surface Chlorophyll-a Across Pacific and Southern Ocean Stations",
        "chart_type": "bar",
        "x_col": "station",
        "y_col": "chlorophyll_a_mg_m3",
        "group_col": "basin",
        "show_error_bars": True,
        "error_type": "CI95",
        "palette": "okabe_ito",
        "redundant_encoding": True,
        "direct_labels": True,
        "dpi": 300,
        "output_stem": stem,
        "xlabel": "Hydrographic Station",
        "ylabel": "Chlorophyll-a (mg m-3)",
    }


def probe_1_unsafe_red_green_cvd(tmp: Path) -> Tuple[bool, str]:
    """Probe 1: Reject unsafe red-green CVD palette both at craft time and verifier time."""
    csv_path = _write_station_chl_csv(tmp / "chl.csv")
    out_good = tmp / "good"
    spec_bad = _valid_bar_spec("bad_palette")
    spec_bad["colors"] = ["#FF0000", "#00FF00"]

    craft_rejected = False
    try:
        craft_figure(spec_bad, csv_path, tmp / "bad_out")
    except SpecValidationError as exc:
        if "Palette accessibility" in str(exc) or "red-green" in str(exc).lower() or "contrast" in str(exc).lower():
            craft_rejected = True
    if not craft_rejected:
        return False, "craft_figure failed to reject unsafe #FF0000/#00FF00 palette"

    # Now craft a valid Okabe-Ito figure and tamper its manifest + SVG colors to red-green
    manifest = craft_figure(_valid_bar_spec("tamper_pal"), csv_path, out_good)
    good_rep = verify_ocean_figure(out_good / "figure_manifest.json", require_all_formats=not manifest["matplotlib_fallback"])
    if not good_rep["passed"]:
        return False, "baseline Okabe-Ito figure unexpectedly failed verification: {}".format(good_rep["errors"])

    tampered = dict(manifest)
    tampered["colors_used"] = ["#D62728", "#2CA02C"]
    atomic_write_json(out_good / "figure_manifest.json", tampered)
    bad_rep = verify_ocean_figure(out_good / "figure_manifest.json")
    if bad_rep["passed"] or bad_rep["checks"]["color_accessibility"]["passed"]:
        return False, "check_ocean_fig failed to catch injected red-green #D62728/#2CA02C CVD collision"
    return True, "rejected unsafe red-green palette at craft and independent verification"


def probe_2_truncated_bar_baseline(tmp: Path) -> Tuple[bool, str]:
    """Probe 2: Reject truncated non-zero baseline on bar charts at craft and verify time."""
    csv_path = _write_station_chl_csv(tmp / "chl2.csv")
    spec_trunc = _valid_bar_spec("trunc_bar")
    spec_trunc["ylim"] = [0.35, 2.50]

    craft_rejected = False
    try:
        craft_figure(spec_trunc, csv_path, tmp / "trunc_out")
    except SpecValidationError as exc:
        if "zero" in str(exc).lower() or "baseline" in str(exc).lower():
            craft_rejected = True
    if not craft_rejected:
        return False, "craft_figure failed to reject truncated non-zero bar baseline ylim=[0.35, 2.50]"

    out_dir = tmp / "valid_bar"
    manifest = craft_figure(_valid_bar_spec("valid_bar"), csv_path, out_dir)
    # Tamper axis_bounds.ylim in manifest to non-zero baseline
    tampered = json.loads((out_dir / "figure_manifest.json").read_bytes().decode("utf-8"))
    tampered["axis_bounds"]["ylim"] = [0.4, 2.6]
    tampered["axis_bounds"]["panels"][0]["ylim"] = [0.4, 2.6]
    atomic_write_json(out_dir / "figure_manifest.json", tampered)

    rep = verify_ocean_figure(out_dir / "figure_manifest.json")
    if rep["passed"] or rep["checks"]["zero_baseline_bar"]["passed"]:
        return False, "check_ocean_fig failed to detect tampered non-zero bar baseline"
    return True, "refused truncated bar baseline at craft and detected tampered baseline at verification"


def probe_3_ambiguous_error_bars(tmp: Path) -> Tuple[bool, str]:
    """Probe 3: Reject unlabeled/ambiguous error bars and missing n disclosure."""
    csv_path = _write_station_chl_csv(tmp / "chl3.csv")
    spec_ambig = _valid_bar_spec("ambig_eb")
    spec_ambig["error_type"] = None
    spec_ambig["show_error_bars"] = True

    craft_rejected = False
    try:
        craft_figure(spec_ambig, csv_path, tmp / "ambig_out")
    except SpecValidationError as exc:
        if "error_type" in str(exc):
            craft_rejected = True
    if not craft_rejected:
        return False, "craft_figure failed to reject show_error_bars=True with missing error_type"

    out_dir = tmp / "strip_eb"
    craft_figure(_valid_bar_spec("strip_eb"), csv_path, out_dir)
    tampered = json.loads((out_dir / "figure_manifest.json").read_bytes().decode("utf-8"))
    tampered["error_bar_spec"]["error_type"] = None
    tampered["error_bar_spec"]["error_types"] = []
    atomic_write_json(out_dir / "figure_manifest.json", tampered)

    rep = verify_ocean_figure(out_dir / "figure_manifest.json")
    if rep["passed"] or rep["checks"]["error_bar_disclosure"]["passed"]:
        return False, "check_ocean_fig failed to catch stripped error-bar metric definition"
    return True, "refused ambiguous error_type at craft and caught stripped error-bar disclosure at verify"


def probe_4_low_dpi_and_svg_text_overlap(tmp: Path) -> Tuple[bool, str]:
    """Probe 4: Independently catch < 300 DPI PNG and overlapping/clipped SVG text."""
    csv_path = _write_station_chl_csv(tmp / "chl4.csv")
    out_dir = tmp / "render_fault"
    manifest = craft_figure(_valid_bar_spec("fault_fig"), csv_path, out_dir)

    # Fault A: rewrite PNG pHYs resolution to 72 DPI
    png_name = manifest["formats"].get("png")
    if png_name:
        upsert_png_metadata_and_dpi(
            out_dir / png_name,
            metadata={"data_hash": manifest["data_hash"]},
            dpi=72,
            allowed_root=out_dir,
        )

    # Fault B: inject overlapping and out-of-bounds clipped <text> elements into SVG
    svg_path = out_dir / manifest["formats"]["svg"]
    svg_raw = svg_path.read_bytes().decode("utf-8")
    injected = (
        '\n  <text x="180.0" y="120.0" font-size="11" fill="#1A1A1A">Station_Overlap_Alpha</text>'
        '\n  <text x="181.0" y="121.0" font-size="11" fill="#1A1A1A">Station_Overlap_Beta</text>'
        '\n  <text x="900.0" y="50.0" font-size="11" fill="#1A1A1A">Clipped_Outside_Canvas</text>\n'
    )
    svg_tampered = svg_raw.replace("</svg>", injected + "</svg>")
    atomic_write_text(svg_path, svg_tampered, allowed_root=out_dir)

    rep = verify_ocean_figure(out_dir / "figure_manifest.json")
    svg_chk = rep["checks"]["svg_integrity"]
    png_chk = rep["checks"]["png_resolution"]

    if svg_chk["passed"] or not svg_chk.get("overlapping_texts") or not svg_chk.get("clipped_texts"):
        return False, "SVG auditor failed to catch injected overlapping and clipped <text> boxes"
    if png_name and png_chk["passed"]:
        return False, "PNG auditor failed to catch injected 72 DPI resolution"
    return True, "caught injected 72 DPI PNG resolution and overlapping+clipped SVG text boxes"


def probe_5_raw_data_tamper_and_value_drift(tmp: Path) -> Tuple[bool, str]:
    """Probe 5: Independently catch mutated raw CSV (data_hash) and drifted plotted values."""
    csv_path = _write_station_chl_csv(tmp / "chl5.csv")
    out_dir = tmp / "tamper_data"
    craft_figure(_valid_bar_spec("drift_fig"), csv_path, out_dir)

    # Sub-check A: mutate plotted mean in manifest without touching CSV
    man_orig = (out_dir / "figure_manifest.json").read_bytes()
    man_drift = json.loads(man_orig.decode("utf-8"))
    first_grp = sorted(man_drift["panels"][0]["summary"]["series"].keys())[0]
    man_drift["panels"][0]["summary"]["series"][first_grp][0]["center"] += 0.42
    atomic_write_json(out_dir / "figure_manifest.json", man_drift)
    rep_drift = verify_ocean_figure(out_dir / "figure_manifest.json")
    if rep_drift["passed"] or rep_drift["checks"]["raw_data_consistency"]["passed"]:
        return False, "verifier failed to detect plotted-value numerical drift in manifest"

    # Restore manifest, then Sub-check B: tamper one measurement in raw CSV
    atomic_write_text(out_dir / "figure_manifest.json", man_orig.decode("utf-8"))
    csv_text = csv_path.read_bytes().decode("utf-8")
    csv_tampered = csv_text.replace("0.420", "1.999", 1)
    atomic_write_text(csv_path, csv_tampered)
    rep_hash = verify_ocean_figure(out_dir / "figure_manifest.json")
    if rep_hash["passed"] or rep_hash["checks"]["raw_data_consistency"]["passed"]:
        return False, "verifier failed to detect raw CSV tampering and SHA-256 data_hash drift"
    return True, "detected both plotted-value numerical drift and raw CSV SHA-256 data_hash tampering"


def probe_6_harbor_contract_and_path_escape(tmp: Path) -> Tuple[bool, str]:
    """Probe 6: Enforce strict allowed_files mapping, case_id/mandatory-key guards, and path safety."""
    csv_path = _write_station_chl_csv(tmp / "chl6.csv")
    stage_dir = tmp / "stage"
    final_dir = tmp / "final_out"
    final_dir.mkdir(parents=True, exist_ok=True)

    case_path = tmp / "case.json"
    case_payload = {
        "case_id": "OCEAN-CTD-2026-03",
        "title": "Strict Contract Southern Ocean Chlorophyll",
        "output_contract": {
            "mode": "strict",
            "allowed_files": ["deliverables/chl.svg", "contract_result.json"],
            "required_files": ["deliverables/chl.svg", "contract_result.json"],
            "mandatory_keys": ["case_id", "figure_title", "data_hash"],
            "summary_file": "contract_result.json",
        },
    }
    atomic_write_json(case_path, case_payload)

    manifest = craft_figure(_valid_bar_spec("chl6"), csv_path, stage_dir, case_id="OCEAN-CTD-2026-03")
    rep = verify_ocean_figure(stage_dir / "figure_manifest.json")
    if not rep["passed"]:
        return False, "staged figure unexpectedly failed verification: {}".format(rep["errors"])
    verify_path = atomic_write_json(tmp / "verify.json", rep)

    # Strict mode before mapping must report needs_agent_mapping=True and contract_valid=False
    case_spec = load_case_contract(case_path)
    pre_check = evaluate_output_contract(case_spec, ["chl6.svg", "figure_manifest.json"], is_finalized=False)
    if not pre_check["needs_agent_mapping"] or pre_check["contract_valid"]:
        return False, "strict output_contract failed to flag needs_agent_mapping=True and contract_valid=False"

    # A. Reject case_id mismatch in finalize_values
    bad_case_vals = atomic_write_json(tmp / "vals_bad_id.json", {
        "case_id": "WRONG-CASE-999",
        "status": "completed",
        "figure_title": manifest["title"],
        "data_hash": manifest["data_hash"],
    })
    ok_bad_id, res_bad_id = finalize_contract(case_path, stage_dir / "figure_manifest.json", verify_path, bad_case_vals, final_dir)
    if ok_bad_id or res_bad_id["contract_valid"]:
        return False, "finalize_contract failed to refuse mismatched case_id"

    # B. Reject missing mandatory key when claiming completed
    bad_key_vals = atomic_write_json(tmp / "vals_missing_key.json", {
        "case_id": "OCEAN-CTD-2026-03",
        "status": "completed",
        "data_hash": manifest["data_hash"],
    })
    ok_bad_key, _ = finalize_contract(case_path, stage_dir / "figure_manifest.json", verify_path, bad_key_vals, final_dir)
    if ok_bad_key:
        return False, "finalize_contract failed to refuse missing mandatory key 'figure_title'"

    # C. Reject path escape traversal
    escaped = False
    try:
        ensure_safe_path(final_dir / ".." / "escape.txt", allowed_root=final_dir)
    except PathSecurityError:
        escaped = True
    if not escaped:
        return False, "ensure_safe_path failed to reject parent traversal escape"

    # D. Succeed cleanly with explicit strict mapping + valid values
    good_vals = atomic_write_json(tmp / "vals_good.json", {
        "case_id": "OCEAN-CTD-2026-03",
        "status": "completed",
        "figure_title": manifest["title"],
        "data_hash": manifest["data_hash"],
        "file_mapping": {
            "deliverables/chl.svg": str(stage_dir / manifest["formats"]["svg"]),
        },
    })
    ok_good, res_good = finalize_contract(case_path, stage_dir / "figure_manifest.json", verify_path, good_vals, final_dir)
    if not ok_good or not res_good["contract_valid"] or res_good["status"] != "completed":
        return False, "valid strict finalization unexpectedly failed: {}".format(res_good.get("errors"))

    return True, "enforced strict allowed_files mapping, case_id/mandatory-key guards, path safety, and convergence"


def run_all_probes() -> int:
    probes: List[Tuple[str, Callable[[Path], Tuple[bool, str]]]] = [
        ("1_cvd_red_green", probe_1_unsafe_red_green_cvd),
        ("2_truncated_bar_baseline", probe_2_truncated_bar_baseline),
        ("3_ambiguous_error_bars", probe_3_ambiguous_error_bars),
        ("4_low_dpi_and_svg_overlap", probe_4_low_dpi_and_svg_text_overlap),
        ("5_raw_data_tamper_drift", probe_5_raw_data_tamper_and_value_drift),
        ("6_harbor_contract_security", probe_6_harbor_contract_and_path_escape),
    ]
    passed = 0
    total = len(probes)
    root_tmp = make_temp_dir("ocean_probes_")
    try:
        for name, fn in probes:
            sub = root_tmp / name
            sub.mkdir(parents=True, exist_ok=True)
            ok, msg = fn(sub)
            status = "PASS" if ok else "FAIL"
            print("[{}] {}: {}".format(status, name, msg))
            if ok:
                passed += 1
    finally:
        cleanup_temp_dir(root_tmp)

    print("OCEAN PROBES: {}/{} passed".format(passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(run_all_probes())
