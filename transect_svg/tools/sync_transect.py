import sys; sys.dont_write_bytecode = True
"""CLI entrypoint for transect-svg-sync (Q05): Marine Biogeochemistry & CTD Hydrography SVG Sync.

Subcommands:
  inspect   Read-only discovery of series/icon SVGs, case.json, task.md, terms, and resources.yaml
  sync      Path A lossless XML restyle, terms replacement, icon binding, and optional lock export
  compose   Path B deterministic synthesis of publication-grade marine transect SVGs
  inherit   Immutable downstream synchronization locked to style_lock.json & symbol_registry.json
  audit     Comprehensive paint, affine collision, required_counts, Path C backfill, and contract audit
  finalize  Validate --finalize-values and dual-mode output_contract, writing atomic finalize manifest
"""

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import __version__
from core.contract import (
    ContractError,
    atomic_write_text,
    check_output_contract,
    default_work_dir,
    inspect_workspace,
    merge_spec_with_discovery,
    validate_and_finalize,
    validate_safe_output_path,
)
from core.svg_compose import (
    LockIntegrityError,
    audit_backfill_assets,
    available_backends,
    build_image_model_requests,
    build_symbol_from_icon_svg,
    compose_transect_svg,
    export_lock_artifacts,
    file_sha256,
    load_and_verify_style_lock,
    load_and_verify_symbol_registry,
    load_terms_table,
    serialize_svg,
    sync_svg_tree,
    verify_required_counts,
)
from core.svg_geometry import audit_label_collisions
from core.svg_paint import (
    DEFAULT_MARINE_PALETTE,
    DEFAULT_STROKE_WIDTHS,
    DEFAULT_TYPOGRAPHY,
    audit_paint_hygiene,
)


def _emit_report(report: Dict[str, Any], report_path: Optional[str]) -> None:
    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if report_path:
        dest = Path(report_path)
        atomic_write_text(dest, payload)
    sys.stdout.write(payload)


def _load_json_if_set(path_str: Optional[str]) -> Dict[str, Any]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.exists():
        raise ContractError("Spec file not found: {}".format(p))
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ContractError("Spec JSON root must be an object: {}".format(p))
    return data


def _resolve_input_path(root: Path, item: str) -> Path:
    p = Path(item)
    return p if p.is_absolute() else (root / p)


def _cmd_inspect(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    wdir = default_work_dir(root, args.work_dir)
    report = inspect_workspace(
        root=root,
        work_dir=wdir,
        extra_resources_paths=args.resources_yaml or [],
        write_artifacts=not args.no_write,
    )
    _emit_report(report, args.report)
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    wdir = default_work_dir(root, args.work_dir)
    explicit_spec = _load_json_if_set(args.spec)

    # Run read-only discovery to populate defaults without overwriting explicit --spec keys
    disc = inspect_workspace(root=root, work_dir=wdir, write_artifacts=False)
    discovered_defaults: Dict[str, Any] = {
        "case_id": disc["case_data"].get("case_id", "marine-transect-001"),
        "channel": "sync",
        "series_svgs": [s["rel_path"] for s in disc["series_svgs"]],
        "icon_svgs": [i["rel_path"] for i in disc["icon_svgs"]],
        "terms_path": disc["terms_path"],
        "palette": dict(DEFAULT_MARINE_PALETTE),
        "typography": dict(DEFAULT_TYPOGRAPHY),
        "stroke_widths": dict(DEFAULT_STROKE_WIDTHS),
        "icon_bindings": [],
        "required_counts": disc["case_data"].get("required_counts", {}),
        "output_dir": "out",
        "output_contract": disc["case_data"].get("output_contract", {"mode": "open", "allowed_files": []}),
        "output_map": {},
        "illustrated_slots": [],
    }
    effective_spec, precedence_trace = merge_spec_with_discovery(explicit_spec, discovered_defaults)

    out_dir = Path(args.out_dir).resolve() if args.out_dir else validate_safe_output_path(
        root, str(effective_spec.get("output_dir", "out"))
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    palette = dict(DEFAULT_MARINE_PALETTE)
    palette.update(effective_spec.get("palette") or {})
    typography = dict(DEFAULT_TYPOGRAPHY)
    typography.update(effective_spec.get("typography") or {})
    stroke_widths = dict(DEFAULT_STROKE_WIDTHS)
    stroke_widths.update(effective_spec.get("stroke_widths") or {})

    # Load terms
    terms_map: Dict[str, str] = {}
    t_path_raw = effective_spec.get("terms_path")
    if t_path_raw:
        tp = _resolve_input_path(root, str(t_path_raw))
        if tp.exists():
            terms_map = load_terms_table(tp)
    if isinstance(effective_spec.get("terms_inline"), dict):
        terms_map.update({str(k): str(v) for k, v in effective_spec["terms_inline"].items()})

    # Load icon SVGs into symbols_map
    symbols_map: Dict[str, Dict[str, Any]] = {}
    for ic_item in effective_spec.get("icon_svgs") or []:
        ic_path = _resolve_input_path(root, str(ic_item))
        if ic_path.exists():
            sym_rec = build_symbol_from_icon_svg(ic_path, palette=palette)
            symbols_map[sym_rec["symbol_id"]] = sym_rec

    icon_bindings = effective_spec.get("icon_bindings") or []
    required_counts = effective_spec.get("required_counts") or {}
    output_map = effective_spec.get("output_map") or {}

    per_file_reports: List[Dict[str, Any]] = []
    produced_paths: List[Path] = []
    all_warnings: List[Dict[str, Any]] = list(disc.get("warnings") or [])
    counts_all_ok = True

    backends = available_backends()
    if not backends["pillow"]:
        all_warnings.append(
            {
                "code": "OPTIONAL_RASTER_BACKEND_MISSING",
                "severity": "warning",
                "message": "Optional Pillow backend unavailable; vector XML pipeline completed in stdlib mode.",
            }
        )

    for s_item in effective_spec.get("series_svgs") or []:
        src_path = _resolve_input_path(root, str(s_item))
        if not src_path.exists():
            raise ContractError("Series SVG not found: {}".format(src_path))
        tree = ET.parse(str(src_path))
        svg_root = tree.getroot()
        sync_res = sync_svg_tree(
            root=svg_root,
            palette=palette,
            terms=terms_map,
            symbols_map=symbols_map,
            icon_bindings=icon_bindings,
            required_counts=required_counts,
            typography=typography,
        )
        out_name = str(output_map.get(str(s_item), output_map.get(src_path.name, src_path.name)))
        dest_path = validate_safe_output_path(out_dir, out_name)
        xml_str = serialize_svg(svg_root)
        digest = atomic_write_text(dest_path, xml_str, root=out_dir)
        produced_paths.append(dest_path)

        if not sync_res["required_counts_check"]["ok"]:
            counts_all_ok = False
        for w in sync_res.get("warnings", []):
            w_copy = dict(w)
            w_copy["target"] = out_name
            all_warnings.append(w_copy)

        per_file_reports.append(
            {
                "source": str(s_item),
                "output": str(dest_path),
                "output_rel": dest_path.resolve().relative_to(out_dir.resolve()).as_posix(),
                "sha256": digest,
                "result": sync_res,
            }
        )

    # Optionally export immutable lock artifacts
    locks_report: Optional[Dict[str, Any]] = None
    if args.emit_locks or args.style_lock_out or args.symbol_registry_out:
        sl_path = Path(args.style_lock_out) if args.style_lock_out else (wdir / "style_lock.json")
        sr_path = Path(args.symbol_registry_out) if args.symbol_registry_out else (wdir / "symbol_registry.json")
        locks_report = export_lock_artifacts(
            palette=palette,
            symbols_map=symbols_map,
            style_lock_path=sl_path,
            symbol_registry_path=sr_path,
            typography=typography,
            stroke_widths=stroke_widths,
            source_id=str(effective_spec.get("case_id", "master_series")),
        )

    # Optionally emit Path C image_model_requests.json
    image_req_path: Optional[str] = None
    slots = effective_spec.get("illustrated_slots") or []
    if args.emit_image_requests or slots:
        req_doc = build_image_model_requests(effective_spec, palette)
        dest_req = Path(args.emit_image_requests) if args.emit_image_requests else (wdir / "image_model_requests.json")
        atomic_write_text(dest_req, json.dumps(req_doc, indent=2, sort_keys=True) + "\n")
        image_req_path = str(dest_req)

    contract_check = check_output_contract(out_dir, produced_paths, effective_spec.get("output_contract"))

    status = "completed"
    rc = 0
    if args.strict_counts and not counts_all_ok:
        status = "failed_required_counts"
        rc = 2

    report: Dict[str, Any] = {
        "status": status,
        "channel": "sync",
        "case_id": effective_spec.get("case_id"),
        "precedence_trace": precedence_trace,
        "output_dir": str(out_dir),
        "files_processed": len(per_file_reports),
        "files": per_file_reports,
        "required_counts_ok": counts_all_ok,
        "locks": locks_report,
        "image_model_requests_path": image_req_path,
        "contract_valid": contract_check["contract_valid"],
        "output_contract_check": contract_check,
        "warnings": all_warnings,
    }
    _emit_report(report, args.report)
    return rc


def _cmd_compose(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    wdir = default_work_dir(root, args.work_dir)
    spec = _load_json_if_set(args.spec)

    palette = dict(DEFAULT_MARINE_PALETTE)
    typography = dict(DEFAULT_TYPOGRAPHY)
    stroke_widths = dict(DEFAULT_STROKE_WIDTHS)
    symbols_map: Dict[str, Dict[str, Any]] = {}

    # Optional immutable lock inputs
    if args.style_lock:
        lock_doc = load_and_verify_style_lock(Path(args.style_lock))
        palette.update(lock_doc.get("palette") or {})
        typography.update(lock_doc.get("typography") or {})
        stroke_widths.update(lock_doc.get("stroke_widths") or {})
    else:
        palette.update(spec.get("palette") or {})
        typography.update(spec.get("typography") or {})
        stroke_widths.update(spec.get("stroke_widths") or {})

    if args.symbol_registry:
        reg_doc = load_and_verify_symbol_registry(Path(args.symbol_registry))
        symbols_map.update(reg_doc.get("symbols") or {})

    svg_root, meta = compose_transect_svg(
        spec=spec,
        palette=palette,
        symbols_map=symbols_map,
        typography=typography,
    )

    out_dir = Path(args.out_dir).resolve() if args.out_dir else (root / str(spec.get("output_dir", "out"))).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_name = args.out or str(spec.get("output_filename", "composed_transect.svg"))
    dest_path = validate_safe_output_path(out_dir, out_name)
    digest = atomic_write_text(dest_path, serialize_svg(svg_root), root=out_dir)

    locks_report: Optional[Dict[str, Any]] = None
    if args.emit_locks:
        sl_path = wdir / "style_lock.json"
        sr_path = wdir / "symbol_registry.json"
        locks_report = export_lock_artifacts(
            palette=palette,
            symbols_map=symbols_map,
            style_lock_path=sl_path,
            symbol_registry_path=sr_path,
            typography=typography,
            stroke_widths=stroke_widths,
            source_id=str(spec.get("case_id", "composed_transect")),
        )

    image_req_path: Optional[str] = None
    if args.emit_image_requests or spec.get("illustrated_slots"):
        req_doc = build_image_model_requests(spec, palette)
        dest_req = Path(args.emit_image_requests) if args.emit_image_requests else (wdir / "image_model_requests.json")
        atomic_write_text(dest_req, json.dumps(req_doc, indent=2, sort_keys=True) + "\n")
        image_req_path = str(dest_req)

    contract_check = check_output_contract(out_dir, [dest_path], spec.get("output_contract"))
    report = {
        "status": "completed",
        "channel": "compose",
        "case_id": spec.get("case_id", "composed-transect-001"),
        "output": str(dest_path),
        "sha256": digest,
        "meta": meta,
        "locks": locks_report,
        "image_model_requests_path": image_req_path,
        "contract_valid": contract_check["contract_valid"],
        "output_contract_check": contract_check,
        "warnings": [],
    }
    _emit_report(report, args.report)
    return 0


def _cmd_inherit(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    wdir = default_work_dir(root, args.work_dir)
    style_lock_path = Path(args.style_lock).resolve()
    symbol_reg_path = Path(args.symbol_registry).resolve()

    # Strictly read-only load & SHA-256 verification
    pre_lock_hash = file_sha256(style_lock_path) if style_lock_path.exists() else ""
    pre_reg_hash = file_sha256(symbol_reg_path) if symbol_reg_path.exists() else ""
    lock_doc = load_and_verify_style_lock(style_lock_path)
    reg_doc = load_and_verify_symbol_registry(symbol_reg_path)

    explicit_spec = _load_json_if_set(args.spec)
    disc = inspect_workspace(root=root, work_dir=wdir, write_artifacts=False)
    discovered_defaults: Dict[str, Any] = {
        "case_id": disc["case_data"].get("case_id", "inherit-series-001"),
        "series_svgs": [s["rel_path"] for s in disc["series_svgs"]],
        "terms_path": disc["terms_path"],
        "icon_bindings": [],
        "required_counts": disc["case_data"].get("required_counts", {}),
        "output_dir": "out",
        "output_contract": disc["case_data"].get("output_contract", {"mode": "open", "allowed_files": []}),
        "output_map": {},
    }
    effective_spec, precedence_trace = merge_spec_with_discovery(explicit_spec, discovered_defaults)

    # Lock palette, typography, and symbols override everything immutably
    locked_palette = dict(lock_doc["palette"])
    locked_typography = dict(lock_doc.get("typography") or DEFAULT_TYPOGRAPHY)
    locked_symbols = dict(reg_doc["symbols"])

    out_dir = Path(args.out_dir).resolve() if args.out_dir else validate_safe_output_path(
        root, str(effective_spec.get("output_dir", "out"))
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    terms_map: Dict[str, str] = {}
    t_path_raw = effective_spec.get("terms_path")
    if t_path_raw:
        tp = _resolve_input_path(root, str(t_path_raw))
        if tp.exists():
            terms_map = load_terms_table(tp)

    icon_bindings = effective_spec.get("icon_bindings") or []
    required_counts = effective_spec.get("required_counts") or {}
    output_map = effective_spec.get("output_map") or {}

    files_out: List[Dict[str, Any]] = []
    produced_paths: List[Path] = []
    all_warnings: List[Dict[str, Any]] = []
    counts_all_ok = True

    for s_item in effective_spec.get("series_svgs") or []:
        src_path = _resolve_input_path(root, str(s_item))
        if not src_path.exists():
            raise ContractError("Series SVG not found: {}".format(src_path))
        tree = ET.parse(str(src_path))
        svg_root = tree.getroot()
        sync_res = sync_svg_tree(
            root=svg_root,
            palette=locked_palette,
            terms=terms_map,
            symbols_map=locked_symbols,
            icon_bindings=icon_bindings,
            required_counts=required_counts,
            typography=locked_typography,
        )
        out_name = str(output_map.get(str(s_item), output_map.get(src_path.name, src_path.name)))
        dest_path = validate_safe_output_path(out_dir, out_name)
        digest = atomic_write_text(dest_path, serialize_svg(svg_root), root=out_dir)
        produced_paths.append(dest_path)
        if not sync_res["required_counts_check"]["ok"]:
            counts_all_ok = False
        all_warnings.extend(sync_res.get("warnings", []))
        files_out.append(
            {
                "source": str(s_item),
                "output": str(dest_path),
                "sha256": digest,
                "result": sync_res,
            }
        )

    # Verify lock files were strictly unmutated
    post_lock_hash = file_sha256(style_lock_path)
    post_reg_hash = file_sha256(symbol_reg_path)
    if post_lock_hash != pre_lock_hash or post_reg_hash != pre_reg_hash:
        raise LockIntegrityError("Immutable lock file was mutated during inherit!")

    contract_check = check_output_contract(out_dir, produced_paths, effective_spec.get("output_contract"))
    status = "completed"
    rc = 0
    if args.strict_counts and not counts_all_ok:
        status = "failed_required_counts"
        rc = 2

    report = {
        "status": status,
        "channel": "inherit",
        "case_id": effective_spec.get("case_id"),
        "precedence_trace": precedence_trace,
        "style_lock_verified": True,
        "style_lock_sha256": lock_doc["lock_sha256"],
        "symbol_registry_verified": True,
        "symbol_registry_sha256": reg_doc["registry_sha256"],
        "lock_files_immutable": True,
        "files_processed": len(files_out),
        "files": files_out,
        "required_counts_ok": counts_all_ok,
        "contract_valid": contract_check["contract_valid"],
        "output_contract_check": contract_check,
        "warnings": all_warnings,
    }
    _emit_report(report, args.report)
    return rc


def _cmd_audit(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    spec = _load_json_if_set(args.spec)
    target_dir = Path(args.target_dir).resolve() if args.target_dir else (root / str(spec.get("output_dir", "out"))).resolve()

    svg_files = sorted(target_dir.rglob("*.svg")) if target_dir.exists() else []
    required_counts = spec.get("required_counts") or {}
    palette = dict(DEFAULT_MARINE_PALETTE)
    palette.update(spec.get("palette") or {})

    lock_checks: Dict[str, Any] = {}
    if args.style_lock:
        ldoc = load_and_verify_style_lock(Path(args.style_lock))
        palette.update(ldoc.get("palette") or {})
        lock_checks["style_lock_ok"] = True
        lock_checks["style_lock_sha256"] = ldoc["lock_sha256"]
    if args.symbol_registry:
        rdoc = load_and_verify_symbol_registry(Path(args.symbol_registry))
        lock_checks["symbol_registry_ok"] = True
        lock_checks["symbol_registry_sha256"] = rdoc["registry_sha256"]

    file_audits: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    all_paint_clean = True
    all_counts_ok = True
    total_collisions = 0

    for sf in svg_files:
        tree = ET.parse(str(sf))
        svg_root = tree.getroot()
        p_aud = audit_paint_hygiene(svg_root)
        c_aud = audit_label_collisions(svg_root)
        cnt_aud = verify_required_counts(svg_root, required_counts)
        if not p_aud["clean"]:
            all_paint_clean = False
        if not cnt_aud["ok"]:
            all_counts_ok = False
        total_collisions += c_aud["collision_count"]
        if c_aud["collision_count"] > 0:
            warnings.append(
                {
                    "code": "LABEL_COLLISION_DETECTED",
                    "severity": "warning",
                    "target": sf.name,
                    "message": "{} label collision(s) detected.".format(c_aud["collision_count"]),
                }
            )
        file_audits.append(
            {
                "file": sf.resolve().relative_to(target_dir.resolve()).as_posix(),
                "paint_audit": p_aud,
                "label_collision_audit": {
                    "label_count": c_aud["label_count"],
                    "collision_count": c_aud["collision_count"],
                    "collisions": c_aud["collisions"],
                },
                "required_counts_check": cnt_aud,
            }
        )

    backfill_audit: Optional[Dict[str, Any]] = None
    if args.image_requests:
        req_doc = json.loads(Path(args.image_requests).read_text(encoding="utf-8"))
        assets_dir = Path(args.assets_dir).resolve() if args.assets_dir else target_dir
        backfill_audit = audit_backfill_assets(req_doc, assets_dir, palette)
        warnings.extend(backfill_audit.get("warnings", []))

    contract_check = check_output_contract(target_dir, svg_files, spec.get("output_contract"))

    rc = 0
    status = "completed"
    if not all_paint_clean:
        status = "failed_paint_audit"
        rc = 2
    if args.strict_counts and not all_counts_ok:
        status = "failed_required_counts"
        rc = 2
    if args.strict_collisions and total_collisions > 0:
        status = "failed_collisions"
        rc = 2
    if backfill_audit is not None and not backfill_audit["ok"]:
        status = "failed_backfill"
        rc = 2

    report = {
        "status": status,
        "audited_svg_count": len(file_audits),
        "all_paint_clean": all_paint_clean,
        "required_counts_ok": all_counts_ok,
        "total_label_collisions": total_collisions,
        "locks": lock_checks,
        "backfill_audit": backfill_audit,
        "contract_valid": contract_check["contract_valid"],
        "output_contract_check": contract_check,
        "files": file_audits,
        "warnings": warnings,
    }
    _emit_report(report, args.report)
    return rc


def _cmd_finalize(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    wdir = default_work_dir(root, args.work_dir)
    spec = _load_json_if_set(args.spec)
    disc = inspect_workspace(root=root, work_dir=wdir, write_artifacts=False)

    expected_case_id = args.case_id or spec.get("case_id") or disc["case_data"].get("case_id")
    output_contract = spec.get("output_contract") or disc["case_data"].get("output_contract")
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (root / str(spec.get("output_dir", "out"))).resolve()
    manifest_dir = Path(args.manifest_dir).resolve() if args.manifest_dir else (wdir if args.work_dir else None)
    fv_path = Path(args.finalize_values) if args.finalize_values else None

    result = validate_and_finalize(
        root=root,
        output_dir=out_dir,
        finalize_values_path=fv_path,
        expected_case_id=expected_case_id,
        output_contract=output_contract,
        manifest_dir=manifest_dir,
    )
    _emit_report(result, args.report)
    return 0 if result.get("contract_valid") else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sync_transect.py",
        description="transect-svg-sync ({}): Marine Biogeochemistry & CTD Hydrography SVG Synchronization CLI".format(
            __version__
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only workspace & SVG series/icon discovery")
    p_ins.add_argument("--root", default=".", help="Workspace root directory")
    p_ins.add_argument("--work-dir", default=None, help="Directory for series_digest.md & series.starter.json")
    p_ins.add_argument("--resources-yaml", action="append", default=[], help="Extra resources.yaml paths to scan")
    p_ins.add_argument("--no-write", action="store_true", help="Do not write starter/digest files")
    p_ins.add_argument("--report", default=None, help="Optional JSON report output file")
    p_ins.set_defaults(func=_cmd_inspect)

    p_sync = sub.add_parser("sync", help="Path A: Lossless XML restyle, terms replacement, icon binding")
    p_sync.add_argument("--root", default=".", help="Workspace root directory")
    p_sync.add_argument("--spec", default=None, help="Explicit JSON spec (never overwritten by auto-discovery)")
    p_sync.add_argument("--out-dir", default=None, help="Output directory for synchronized SVGs")
    p_sync.add_argument("--work-dir", default=None, help="Work directory for lock and request artifacts")
    p_sync.add_argument("--emit-locks", action="store_true", help="Emit immutable style_lock.json & symbol_registry.json")
    p_sync.add_argument("--style-lock-out", default=None, help="Explicit output path for style_lock.json")
    p_sync.add_argument("--symbol-registry-out", default=None, help="Explicit output path for symbol_registry.json")
    p_sync.add_argument("--emit-image-requests", default=None, help="Output path for image_model_requests.json")
    p_sync.add_argument("--strict-counts", action="store_true", help="Return non-zero on required_counts mismatch")
    p_sync.add_argument("--report", default=None, help="Optional JSON report output file")
    p_sync.set_defaults(func=_cmd_sync)

    p_comp = sub.add_parser("compose", help="Path B: Deterministic marine transect SVG synthesis")
    p_comp.add_argument("--root", default=".", help="Workspace root directory")
    p_comp.add_argument("--spec", required=True, help="Structured JSON compose specification")
    p_comp.add_argument("--out", default=None, help="Output SVG filename inside --out-dir")
    p_comp.add_argument("--out-dir", default=None, help="Output directory")
    p_comp.add_argument("--work-dir", default=None, help="Work directory")
    p_comp.add_argument("--style-lock", default=None, help="Optional immutable style_lock.json")
    p_comp.add_argument("--symbol-registry", default=None, help="Optional immutable symbol_registry.json")
    p_comp.add_argument("--emit-locks", action="store_true", help="Emit immutable lock artifacts")
    p_comp.add_argument("--emit-image-requests", default=None, help="Output path for image_model_requests.json")
    p_comp.add_argument("--report", default=None, help="Optional JSON report output file")
    p_comp.set_defaults(func=_cmd_compose)

    p_inh = sub.add_parser("inherit", help="Immutable downstream sync using style_lock.json & symbol_registry.json")
    p_inh.add_argument("--root", default=".", help="Workspace root directory")
    p_inh.add_argument("--spec", default=None, help="Explicit downstream JSON spec")
    p_inh.add_argument("--style-lock", required=True, help="Immutable style_lock.json path")
    p_inh.add_argument("--symbol-registry", required=True, help="Immutable symbol_registry.json path")
    p_inh.add_argument("--out-dir", default=None, help="Output directory")
    p_inh.add_argument("--work-dir", default=None, help="Work directory")
    p_inh.add_argument("--strict-counts", action="store_true", help="Return non-zero on required_counts mismatch")
    p_inh.add_argument("--report", default=None, help="Optional JSON report output file")
    p_inh.set_defaults(func=_cmd_inherit)

    p_aud = sub.add_parser("audit", help="Audit SVG hygiene, affine collisions, counts, backfill, and contracts")
    p_aud.add_argument("--root", default=".", help="Workspace root directory")
    p_aud.add_argument("--target-dir", default=None, help="Directory of SVGs to audit")
    p_aud.add_argument("--spec", default=None, help="Optional JSON spec for contract & required_counts")
    p_aud.add_argument("--style-lock", default=None, help="Optional style_lock.json to verify")
    p_aud.add_argument("--symbol-registry", default=None, help="Optional symbol_registry.json to verify")
    p_aud.add_argument("--image-requests", default=None, help="Path C image_model_requests.json to verify backfill")
    p_aud.add_argument("--assets-dir", default=None, help="Directory containing returned backfill assets")
    p_aud.add_argument("--strict-counts", action="store_true", help="Fail non-zero on required_counts mismatch")
    p_aud.add_argument("--strict-collisions", action="store_true", help="Fail non-zero on text label collisions")
    p_aud.add_argument("--report", default=None, help="Optional JSON report output file")
    p_aud.set_defaults(func=_cmd_audit)

    p_fin = sub.add_parser("finalize", help="Validate --finalize-values and dual-mode output_contract")
    p_fin.add_argument("--root", default=".", help="Workspace root directory")
    p_fin.add_argument("--out-dir", default=None, help="Output directory containing produced artifacts")
    p_fin.add_argument("--work-dir", default=None, help="Work directory")
    p_fin.add_argument("--manifest-dir", default=None, help="Optional directory for finalize_manifest.json")
    p_fin.add_argument("--spec", default=None, help="Optional JSON spec")
    p_fin.add_argument("--case-id", default=None, help="Expected case_id override")
    p_fin.add_argument("--finalize-values", default=None, help="Path to contract_values.json (optional in open mode with zero required_fields)")
    p_fin.add_argument("--report", default=None, help="Optional JSON report output file")
    p_fin.set_defaults(func=_cmd_finalize)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ContractError, LockIntegrityError) as exc:
        err_doc = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        sys.stderr.write(json.dumps(err_doc, sort_keys=True) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
