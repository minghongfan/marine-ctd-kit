import sys; sys.dont_write_bytecode = True
"""Main CLI for reef-label-studio: inspect, grid, crop, composite, audit-only, repair-prompt, finalize."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure package root is importable when invoked as `python -B tools/reef_labels.py`
_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import (
    HAS_PIL,
    MissingDependencyError,
    extract_padded_square_crop,
    extract_svg_text_nodes,
    feathered_composite,
    generate_reference_grid,
    run_audit_only,
    verify_labels_against_plan,
)
from core.contract import (
    ContractSecurityError,
    ContractValidationError,
    atomic_write_json,
    atomic_write_text,
    check_directory_symlinks,
    ensure_safe_relative_name,
    evaluate_contract_mapping,
    load_finalize_values,
    parse_output_contract,
    stage_deliverables,
)
from core.intake import run_inspect
from core.prompt_engine import build_repair_prompt


def _parse_box(raw_box: str) -> Tuple[float, float, float, float]:
    parts = [p.strip() for p in str(raw_box).split(",") if p.strip() != ""]
    if len(parts) != 4:
        raise ValueError("Box must contain exactly 4 comma-separated numbers: x0,y0,x1,y1")
    vals = [float(p) for p in parts]
    return (vals[0], vals[1], vals[2], vals[3])


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _cmd_inspect(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir) if args.output_dir else None
    explicit_res = Path(args.resources) if args.resources else None
    explicit_cap = Path(args.capability_scope) if args.capability_scope else None
    try:
        summary = run_inspect(
            input_dir=input_dir,
            work_dir=work_dir,
            output_dir=output_dir,
            explicit_resources=explicit_res,
            explicit_capability=explicit_cap,
        )
    except Exception as exc:
        # Zero-box inspect ALWAYS returns exit 0 with diagnostic warning
        work_dir.mkdir(parents=True, exist_ok=True)
        summary = {
            "status": "inspected_with_warnings",
            "exit_code": 0,
            "warnings": ["INSPECT_RECOVERED_ERROR: " + str(exc)],
            "output_dir_untouched": True,
        }
    _print_json(summary)
    return 0


def _cmd_grid(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    out_path = Path(args.out) if args.out else None
    result = generate_reference_grid(Path(args.image), work_dir=work_dir, out_path=out_path)
    _print_json(result)
    return 0


def _cmd_crop(args: argparse.Namespace) -> int:
    box = _parse_box(args.box)
    result = extract_padded_square_crop(
        image_path=Path(args.image),
        box=box,
        work_dir=Path(args.work_dir),
        normalized=bool(args.normalized),
        pad_ratio=float(args.pad),
        tag=str(args.tag),
    )
    _print_json(result)
    return 0


def _cmd_composite(args: argparse.Namespace) -> int:
    result = feathered_composite(
        original_path=Path(args.original),
        edited_crop_path=Path(args.edited_crop),
        meta_path=Path(args.meta),
        out_path=Path(args.out),
        work_dir=Path(args.work_dir),
        feather_px=args.feather,
    )
    _print_json(result)
    return 0


def _cmd_audit_only(args: argparse.Namespace) -> int:
    report = run_audit_only(
        original_path=Path(args.original),
        edited_path=Path(args.edited),
        work_dir=Path(args.work_dir),
        scenario=str(args.scenario),
    )
    _print_json(report)
    return 0


def _cmd_repair_prompt(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan)
    attest_path = Path(args.attest)
    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    raw_attest = json.loads(attest_path.read_text(encoding="utf-8"))
    verification = verify_labels_against_plan(plan, raw_attest)
    repair = build_repair_prompt(
        plan=plan,
        verification=verification,
        round_num=int(args.round),
        max_rounds=int(args.max_rounds),
    )

    round_tag = "r{}".format(int(args.round))
    prompt_path = work_dir / "repair_prompt_{}.txt".format(round_tag)
    status_path = work_dir / "repair_status_{}.json".format(round_tag)
    atomic_write_text(prompt_path, repair["prompt"], work_dir)
    status_payload = {
        "round": repair["round"],
        "max_rounds": repair["max_rounds"],
        "locked_tags": repair["locked_tags"],
        "failed_tags": repair["failed_tags"],
        "all_passed": repair["all_passed"],
        "recommend_pil_fix": repair["recommend_pil_fix"],
        "warnings": repair["warnings"],
        "prompt_path": str(prompt_path),
        "verification": verification,
    }
    atomic_write_json(status_path, status_payload, work_dir)
    _print_json(status_payload)
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    native_edit_path = Path(args.native_edit)
    output_dir = Path(args.output_dir)
    work_dir = Path(args.work_dir)

    # Security and non-empty figure checks before reading or staging
    if native_edit_path.is_symlink():
        raise ContractSecurityError("Native edit artifact must not be a symlink: " + str(native_edit_path))
    if not native_edit_path.exists() or not native_edit_path.is_file():
        raise FileNotFoundError("Native edit artifact not found: " + str(native_edit_path))
    if native_edit_path.stat().st_size == 0:
        raise ContractValidationError("EMPTY_FIGURE_FILE: native-edit artifact is 0 bytes: " + str(native_edit_path))

    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    check_directory_symlinks(output_dir)
    check_directory_symlinks(work_dir)

    # Smart auto-discovery for --plan when omitted
    plan_path: Optional[Path] = Path(args.plan) if args.plan else None
    if plan_path is None:
        for cand in (work_dir / "plan.json", work_dir / "plan.starter.json"):
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                plan_path = cand
                break
    elif plan_path.is_symlink():
        raise ContractSecurityError("Plan file must not be a symlink: " + str(plan_path))

    if plan_path is not None and plan_path.exists():
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    else:
        plan = {
            "case_id": str(args.case_id or output_dir.parent.name or "figure_case"),
            "scenario": "targeted_typo",
            "target_language": "en",
            "labels": [],
            "warnings": ["PLAN_AUTO_SYNTHESIZED"],
        }

    case_id = str(args.case_id or plan.get("case_id") or "figure_case")
    scenario = str(plan.get("scenario", "targeted_typo"))
    target_language = str(plan.get("target_language", "en"))
    is_svg = native_edit_path.suffix.lower() == ".svg"

    raw_contract_from_plan = plan.get("output_contract", {})
    if isinstance(raw_contract_from_plan, dict) and "raw_contract" in raw_contract_from_plan:
        parsed_contract = parse_output_contract(raw_contract_from_plan.get("raw_contract"), is_svg=is_svg)
    elif isinstance(raw_contract_from_plan, dict):
        parsed_contract = parse_output_contract(raw_contract_from_plan, is_svg=is_svg)
    else:
        parsed_contract = parse_output_contract(None, is_svg=is_svg)

    # Validate relative contract paths early to catch path-escape attempts
    figure_filename = ensure_safe_relative_name(parsed_contract["figure_filename"], output_dir)
    labels_check_filename = ensure_safe_relative_name(parsed_contract["labels_check_filename"], output_dir)
    result_filename = ensure_safe_relative_name(parsed_contract["result_filename"], output_dir)

    # Validate --finalize-values early (strictly refuse mismatched case_id; allow absent path in open mode)
    overlay_values: Dict[str, Any] = {}
    fv_missing_warning: Optional[str] = None
    if args.finalize_values:
        fv_path = Path(args.finalize_values)
        if fv_path.is_symlink():
            raise ContractSecurityError("Finalize values file must not be a symlink: " + str(fv_path))
        if not fv_path.exists():
            if parsed_contract.get("mode") == "open":
                fv_missing_warning = "FINALIZE_VALUES_NOT_FOUND_OPEN_MODE_IGNORED"
            else:
                raise ContractValidationError("Finalize values file not found: " + str(fv_path))
        else:
            overlay_values = load_finalize_values(fv_path, expected_case_id=case_id)

    text_only_mode = bool(args.text_only) or bool(plan.get("allow_text_only", False)) or bool(plan.get("text_only", False))

    # Load --attest if provided, or auto-discover work_dir/reading_final.json / reading.json when not text_only
    raw_attest: Any = None
    attest_path: Optional[Path] = Path(args.attest) if args.attest else None
    if attest_path is None and not text_only_mode and not is_svg:
        for cand in (work_dir / "reading_final.json", work_dir / "reading.json"):
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                attest_path = cand
                break
    if attest_path is not None:
        if attest_path.is_symlink():
            raise ContractSecurityError("Attestation file must not be a symlink: " + str(attest_path))
        raw_attest = json.loads(attest_path.read_text(encoding="utf-8"))
        if isinstance(raw_attest, dict) and raw_attest.get("case_id"):
            if str(raw_attest["case_id"]).strip() != case_id:
                raise ContractValidationError(
                    "CASE_ID_MISMATCH: attestation case_id '{}' does not match expected '{}'".format(
                        str(raw_attest["case_id"]), case_id
                    )
                )

    warnings: List[str] = list(plan.get("warnings", []))
    if fv_missing_warning:
        warnings.append(fv_missing_warning)
    hard_blockers: List[str] = []

    # 1. Visual pixel guard (writes audit artifacts strictly to work_dir)
    # Only catastrophic redraw (grid_corr < 0.65) or aspect drift (> 5.0%) triggers hard failure;
    # milder structural or color advisories are recorded truthfully in pixel_guard + warnings[].
    orig_path_str = args.original or (plan.get("artwork", {}) or {}).get("path")
    pixel_guard: Dict[str, Any]
    if is_svg:
        pixel_guard = {
            "applicable": False,
            "format": "SVG",
            "pixel_guard_pass": True,
            "skipped_reason": "VECTOR_SVG_OUTPUT",
        }
    elif orig_path_str and Path(orig_path_str).exists() and HAS_PIL:
        audit_report = run_audit_only(
            Path(orig_path_str),
            native_edit_path,
            work_dir=work_dir,
            scenario=scenario,
        )
        pixel_guard = {
            "applicable": True,
            "scenario": audit_report["scenario"],
            "grid_corr": audit_report["grid_corr"],
            "grid_corr_threshold": audit_report["grid_corr_threshold"],
            "grid_corr_ok": audit_report["grid_corr_ok"],
            "color_cos": audit_report["color_cos"],
            "color_cos_threshold": audit_report["color_cos_threshold"],
            "color_cos_ok": audit_report["color_cos_ok"],
            "changed_ratio": audit_report["changed_ratio"],
            "aspect_diff_pct": audit_report["aspect_diff_pct"],
            "aspect_ok": audit_report["aspect_ok"],
            "edge_clipping": audit_report["edge_clipping"],
            "edge_clip_ok": audit_report["edge_clip_ok"],
            "clipped_edges": audit_report["edge_clipping"]["clipped_edges"],
            "pixel_guard_pass": audit_report["pixel_guard_pass"],
            "failures": audit_report["failures"],
            "warnings": audit_report["warnings"],
        }
        if audit_report.get("warnings"):
            warnings.extend(audit_report["warnings"])
        if float(audit_report.get("aspect_diff_pct", 0.0)) > 5.0 or not audit_report.get("aspect_ok", True):
            hard_blockers.append(
                "ASPECT_RATIO_DRIFT_CATASTROPHIC ({:.2f}% > 5.0%)".format(
                    float(audit_report.get("aspect_diff_pct", 0.0))
                )
            )
        if float(audit_report.get("grid_corr", 1.0)) < 0.65:
            hard_blockers.append(
                "STRUCTURAL_REDRAW_CATASTROPHIC (grid_corr={:.4f} < 0.65)".format(
                    float(audit_report.get("grid_corr", 0.0))
                )
            )
        if not audit_report["pixel_guard_pass"] and not hard_blockers:
            for pf in audit_report.get("failures", []):
                warnings.append("PIXEL_GUARD_ADVISORY:" + str(pf))
    else:
        reason = "PILLOW_UNAVAILABLE" if not HAS_PIL else "ORIGINAL_ARTWORK_NOT_FOUND"
        pixel_guard = {
            "applicable": False,
            "pixel_guard_pass": True,
            "skipped_reason": reason,
        }
        warnings.append("PIXEL_GUARD_SKIPPED:" + reason)

    # 2. Label verification (100% truthful reporting; non-self-destructive on valid figures)
    planned_labels = list(plan.get("labels", []))
    if raw_attest is not None:
        verification = verify_labels_against_plan(plan, raw_attest)
        visual_verified = True
        all_verified = bool(verification["all_verified"])
        total_labels = int(verification["total_labels"])
        verified_count = int(verification["verified_count"])
        labels_entries = list(verification["labels"])
        if not all_verified:
            failed_tags = [str(e.get("tag", "")) for e in labels_entries if e.get("passed") is False]
            warnings.append(
                "LABEL_MISMATCH_ADVISORY:{}/{}:{}".format(
                    verified_count, total_labels, ",".join(failed_tags)
                )
            )
    elif is_svg:
        svg_texts = extract_svg_text_nodes(native_edit_path)
        verification = verify_labels_against_plan(plan, None, svg_texts=svg_texts)
        visual_verified = True
        all_verified = bool(verification["all_verified"])
        total_labels = int(verification["total_labels"])
        verified_count = int(verification["verified_count"])
        labels_entries = list(verification["labels"])
        if not all_verified:
            failed_tags = [str(e.get("tag", "")) for e in labels_entries if e.get("passed") is False]
            warnings.append(
                "SVG_LABEL_MISMATCH_ADVISORY:{}/{}:{}".format(
                    verified_count, total_labels, ",".join(failed_tags)
                )
            )
    elif text_only_mode:
        visual_verified = False
        all_verified = False
        total_labels = len(planned_labels)
        verified_count = 0
        warnings.append("UNVERIFIABLE_BITMAP_OCR")
        labels_entries = [
            {
                "tag": str(item.get("tag", "L{}".format(idx))),
                "action": str(item.get("action", "replace")),
                "before": str(item.get("before", "")),
                "expected": "" if item.get("action") == "delete" else str(item.get("expected_text", item.get("after", ""))),
                "observed": "",
                "erased": None,
                "passed": None,
                "reason": "UNVERIFIABLE_BITMAP_OCR",
            }
            for idx, item in enumerate(planned_labels, start=1)
        ]
    else:
        visual_verified = False
        all_verified = False
        total_labels = len(planned_labels)
        verified_count = 0
        warnings.append("ATTESTATION_OMITTED_ADVISORY")
        labels_entries = [
            {
                "tag": str(item.get("tag", "L{}".format(idx))),
                "action": str(item.get("action", "replace")),
                "before": str(item.get("before", "")),
                "expected": "" if item.get("action") == "delete" else str(item.get("expected_text", item.get("after", ""))),
                "observed": "",
                "erased": None,
                "passed": None,
                "reason": "MISSING_OBSERVATION",
            }
            for idx, item in enumerate(planned_labels, start=1)
        ]

    warnings = sorted(set(warnings))

    # 3. Construct rich labels_check.json payload
    labels_check_payload: Dict[str, Any] = {
        "case_id": case_id,
        "scenario": scenario,
        "target_language": target_language,
        "all_verified": all_verified,
        "visual_verified": visual_verified,
        "total_labels": total_labels,
        "verified_count": verified_count,
        "pixel_guard": pixel_guard,
        "labels": labels_entries,
        "warnings": warnings,
    }
    labels_check_bytes = (json.dumps(labels_check_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    # 4. Determine released vs diverted files for dual-mode output contract
    mode = parsed_contract.get("mode", "open")
    allowed_set = set(parsed_contract.get("allowed_files", [])) if mode == "strict" else set()
    planned_names = [figure_filename, labels_check_filename, result_filename]
    preview_released = [f for f in planned_names if (mode == "open" or f in allowed_set)]
    preview_diverted = [f for f in planned_names if f not in preview_released]

    # 5. Construct result.json payload (never hide fields/report/artifacts in open contracts)
    result_payload: Dict[str, Any] = {
        "case_id": case_id,
        "status": "completed",
        "scenario": scenario,
        "target_language": target_language,
        "figure": figure_filename,
        "figure_path": figure_filename,
        "labels_check": labels_check_filename,
        "labels_check_path": labels_check_filename,
        "all_verified": all_verified,
        "visual_verified": visual_verified,
        "total_labels": total_labels,
        "verified_count": verified_count,
        "pixel_guard": pixel_guard,
        "warnings": list(warnings),
        "output_files": list(preview_released),
    }

    if mode == "open":
        if parsed_contract.get("has_fields_section") or parsed_contract.get("custom_fields"):
            fields_obj: Dict[str, Any] = {}
            for k in sorted(parsed_contract.get("custom_fields", {}).keys()):
                if k in overlay_values:
                    fields_obj[k] = overlay_values[k]
                elif k in result_payload:
                    fields_obj[k] = result_payload[k]
            result_payload["fields"] = fields_obj
        if parsed_contract.get("has_report_section"):
            result_payload["report"] = {
                "summary": "Figure label delivery for case '{}' ({})".format(case_id, scenario),
                "spec": parsed_contract.get("raw_report_spec"),
                "verified_labels": "{}/{}".format(verified_count, total_labels),
                "visual_verified": visual_verified,
            }
        if parsed_contract.get("has_artifacts_section"):
            result_payload["artifacts"] = {
                "figure": figure_filename,
                "labels_check": labels_check_filename,
                "spec": parsed_contract.get("raw_artifacts_spec"),
            }

    # Overlay arbitrary computed JSON values onto top-level result.json
    protected_overlay_keys = {"status", "output_contract_check", "hard_blockers"}
    for k, v in overlay_values.items():
        if k in protected_overlay_keys:
            continue
        result_payload[k] = v
        if isinstance(result_payload.get("fields"), dict) and k in parsed_contract.get("custom_fields", {}):
            result_payload["fields"][k] = v

    # Evaluate contract mapping and detect unmapped custom keys
    contract_check = evaluate_contract_mapping(
        parsed_contract=parsed_contract,
        result_payload=result_payload,
        overlay_values=overlay_values,
        released_files=preview_released,
        diverted_files=preview_diverted,
    )
    if contract_check["missing_mandatory_files"]:
        hard_blockers.append(
            "MISSING_MANDATORY_CONTRACT_FILES: " + ", ".join(contract_check["missing_mandatory_files"])
        )
    if contract_check["missing_mandatory_keys"]:
        if mode == "strict":
            hard_blockers.append(
                "MISSING_MANDATORY_CONTRACT_KEYS: " + ", ".join(contract_check["missing_mandatory_keys"])
            )
        else:
            warnings.append(
                "UNMAPPED_MANDATORY_CONTRACT_KEYS: " + ", ".join(contract_check["missing_mandatory_keys"])
            )
    if contract_check["needs_agent_mapping"]:
        warnings.append("UNMAPPED_CONTRACT_KEYS: " + ", ".join(contract_check["needs_agent_mapping"]))
    warnings = sorted(set(warnings))
    result_payload["warnings"] = warnings
    result_payload["contract_valid"] = bool(contract_check.get("contract_valid", False))
    result_payload["output_contract_check"] = contract_check

    if hard_blockers:
        result_payload["status"] = "failed"
        result_payload["hard_blockers"] = hard_blockers
        exit_code = 2
    else:
        result_payload["status"] = "completed"
        exit_code = 0

    result_bytes = (json.dumps(result_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    # 6. Atomically stage deliverables (clean 3-file output or strict allowlist subset)
    deliverables = {
        figure_filename: native_edit_path,
        labels_check_filename: labels_check_bytes,
        result_filename: result_bytes,
    }
    released, diverted = stage_deliverables(
        deliverables=deliverables,
        output_dir=output_dir,
        work_dir=work_dir,
        parsed_contract=parsed_contract,
    )

    summary = {
        "case_id": case_id,
        "status": result_payload["status"],
        "exit_code": exit_code,
        "released_files": released,
        "diverted_to_work": diverted,
        "all_verified": all_verified,
        "visual_verified": visual_verified,
        "contract_valid": result_payload["contract_valid"],
        "output_contract_check": contract_check,
        "warnings": warnings,
        "hard_blockers": hard_blockers,
    }
    _print_json(summary)
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reef_labels.py",
        description="Reef Label Studio CLI for marine biogeochemistry and CTD hydrography figure labels.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Zero-box discovery, 4-scenario classifier, and starter plan generator.")
    p_ins.add_argument("--input-dir", default="/input", help="Input case directory.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working scratch directory.")
    p_ins.add_argument("--output-dir", default="/app/output", help="Target output directory (untouched by inspect).")
    p_ins.add_argument("--resources", default=None, help="Optional explicit path to resources.yaml.")
    p_ins.add_argument("--capability-scope", default=None, help="Optional explicit path to capability_scope.json.")
    p_ins.set_defaults(func=_cmd_inspect)

    p_grid = sub.add_parser("grid", help="Render 0-1000 normalized + pixel reference grid in work-dir (never send to model).")
    p_grid.add_argument("--image", required=True, help="Source raster figure path.")
    p_grid.add_argument("--work-dir", default="/app/work", help="Working directory for grid image.")
    p_grid.add_argument("--out", default=None, help="Optional output path inside work-dir.")
    p_grid.set_defaults(func=_cmd_grid)

    p_crop = sub.add_parser("crop", help="Extract padded square crop for localized fixes or wide-banner formulas.")
    p_crop.add_argument("--image", required=True, help="Source raster figure path.")
    p_crop.add_argument("--box", required=True, help="Region box x0,y0,x1,y1.")
    p_crop.add_argument("--normalized", action="store_true", help="Interpret box coordinates on 0-1000 scale.")
    p_crop.add_argument("--pad", type=float, default=0.15, help="Padding fraction around target box.")
    p_crop.add_argument("--tag", default="region", help="Short label tag for crop filenames.")
    p_crop.add_argument("--work-dir", default="/app/work", help="Working directory for crop and metadata.")
    p_crop.set_defaults(func=_cmd_crop)

    p_comp = sub.add_parser("composite", help="Feathered composite of an edited crop onto the full original canvas.")
    p_comp.add_argument("--original", required=True, help="Original full-resolution figure.")
    p_comp.add_argument("--edited-crop", required=True, help="Edited cropped PNG.")
    p_comp.add_argument("--meta", required=True, help="Metadata JSON emitted by crop subcommand.")
    p_comp.add_argument("--out", required=True, help="Composited output PNG inside work-dir.")
    p_comp.add_argument("--work-dir", default="/app/work", help="Working directory boundary.")
    p_comp.add_argument("--feather", type=int, default=None, help="Optional feather border width in pixels.")
    p_comp.set_defaults(func=_cmd_composite)

    p_aud = sub.add_parser("audit-only", help="Non-destructive pixel guard + diff heatmap, 2x2 tiles, 3x comparison strip in work-dir.")
    p_aud.add_argument("--original", required=True, help="Original figure PNG/JPG.")
    p_aud.add_argument("--edited", required=True, help="Candidate edited figure PNG/JPG.")
    p_aud.add_argument("--work-dir", default="/app/work", help="Working directory for audit artifacts.")
    p_aud.add_argument(
        "--scenario",
        default="targeted_typo",
        help="Scenario for adaptive pixel-guard thresholds (targeted_typo, formula_fix, glossary_translate, long_title_and_delete).",
    )
    p_aud.set_defaults(func=_cmd_audit_only)

    p_rep = sub.add_parser("repair-prompt", help="Lock passed labels verbatim and target only failed tags across bounded rounds.")
    p_rep.add_argument("--plan", required=True, help="Path to plan.starter.json.")
    p_rep.add_argument("--attest", required=True, help="Path to observation reading JSON (dict or list).")
    p_rep.add_argument("--work-dir", default="/app/work", help="Working directory for repair prompt outputs.")
    p_rep.add_argument("--round", type=int, default=1, help="Current repair round index (1-3).")
    p_rep.add_argument("--max-rounds", type=int, default=3, help="Maximum bounded repair rounds (2-3).")
    p_rep.set_defaults(func=_cmd_repair_prompt)

    p_fin = sub.add_parser("finalize", help="Single-pass verification, contract mapping, and atomic delivery to output-dir.")
    p_fin.add_argument("--plan", default=None, help="Path to plan.json or plan.starter.json (auto-discovered in --work-dir if omitted).")
    p_fin.add_argument("--native-edit", required=True, help="Best edited figure (.png, .jpg, or .svg).")
    p_fin.add_argument("--output-dir", default="/app/output", help="Clean final output directory.")
    p_fin.add_argument("--work-dir", default="/app/work", help="Working directory for audit artifacts and diverted files.")
    p_fin.add_argument("--attest", default=None, help="Observation reading JSON (auto-discovered from reading_final.json / reading.json in --work-dir if omitted).")
    p_fin.add_argument("--finalize-values", default=None, help="Optional JSON values overlaid onto top-level result.json.")
    p_fin.add_argument("--original", default=None, help="Optional override path for original figure.")
    p_fin.add_argument("--text-only", action="store_true", help="Explicitly finalize under text_only capability mode.")
    p_fin.add_argument("--case-id", default=None, help="Optional expected case_id override.")
    p_fin.set_defaults(func=_cmd_finalize)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ContractSecurityError as exc:
        _print_json({"status": "error", "error_code": "SECURITY_VIOLATION", "message": str(exc)})
        return 3
    except ContractValidationError as exc:
        _print_json({"status": "error", "error_code": "CONTRACT_VALIDATION_ERROR", "message": str(exc)})
        return 2
    except MissingDependencyError as exc:
        _print_json({"status": "error", "error_code": "MISSING_DEPENDENCY", "message": str(exc)})
        return 4
    except Exception as exc:
        _print_json({"status": "error", "error_code": "RUNTIME_ERROR", "message": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
