import sys; sys.dont_write_bytecode = True
"""Harbor dual-mode output_contract evaluation and finalization convergence."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from core.io_utils import PathSecurityError, atomic_write_json, ensure_safe_path


def load_case_contract(case_path: Optional[Union[str, Path]]) -> Dict[str, Any]:
    """Load case.json safely and normalize its output_contract block."""
    if case_path is None:
        return {
            "case_id": None,
            "output_contract": {
                "mode": "open",
                "allowed_files": [],
                "required_files": [],
                "contracted_paths": {},
                "mandatory_keys": [],
                "summary_file": "result.json",
            },
            "raw": {},
        }
    p = ensure_safe_path(case_path, allow_missing=False)
    raw = json.loads(p.read_bytes().decode("utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("case.json root must be a JSON object")

    oc = raw.get("output_contract")
    if not isinstance(oc, dict):
        oc = {}

    allowed_files = [str(x).replace("\\", "/").lstrip("./") for x in (oc.get("allowed_files") or [])]
    required_files = [str(x).replace("\\", "/").lstrip("./") for x in (oc.get("required_files") or [])]
    contracted_paths: Dict[str, str] = {}
    mandatory_keys: List[str] = []
    for kname in ("mandatory_keys", "required_fields", "required_keys"):
        raw_mk = oc.get(kname)
        if isinstance(raw_mk, list):
            for item in raw_mk:
                sk = str(item).strip()
                if sk and sk not in mandatory_keys:
                    mandatory_keys.append(sk)
        elif isinstance(raw_mk, dict):
            for rk, rv in raw_mk.items():
                if isinstance(rv, dict) and str(rv.get("type", "")).strip().lower() == "path":
                    pval = str(rv.get("value") or rv.get("path") or "").replace("\\", "/").lstrip("./")
                    if pval:
                        contracted_paths[str(rk)] = pval
                        if rv.get("required", True) is not False and pval not in required_files:
                            required_files.append(pval)
                elif not isinstance(rv, dict) or rv.get("required", True) is not False:
                    sk = str(rk).strip()
                    if sk and sk not in mandatory_keys:
                        mandatory_keys.append(sk)

    reserved_oc = {
        "mode", "allowed_files", "required_files", "mandatory_keys",
        "required_fields", "required_keys", "summary_file", "result_file",
    }
    for k, v in oc.items():
        if k in reserved_oc:
            continue
        if isinstance(v, dict) and str(v.get("type", "")).strip().lower() == "path":
            pval = str(v.get("value") or v.get("path") or "").replace("\\", "/").lstrip("./")
            if pval:
                contracted_paths[str(k)] = pval
                if v.get("required", True) is not False and pval not in required_files:
                    required_files.append(pval)

    mode = str(oc.get("mode") or ("strict" if allowed_files else "open")).strip().lower()
    if allowed_files and mode != "strict":
        mode = "strict"
    summary_file = str(oc.get("summary_file") or oc.get("result_file") or "result.json").replace("\\", "/")

    return {
        "case_id": raw.get("case_id"),
        "title": raw.get("title", ""),
        "output_contract": {
            "mode": mode,
            "allowed_files": allowed_files,
            "required_files": required_files,
            "contracted_paths": contracted_paths,
            "mandatory_keys": mandatory_keys,
            "summary_file": summary_file,
        },
        "raw": raw,
    }


def evaluate_output_contract(
    case_spec: Dict[str, Any],
    produced_rel_paths: Sequence[str],
    is_finalized: bool = False,
) -> Dict[str, Any]:
    """Evaluate produced files against open or strict allowed_files output_contract."""
    oc = case_spec.get("output_contract") or {}
    mode = str(oc.get("mode", "open")).lower()
    allowed = [str(x).replace("\\", "/").lstrip("./") for x in (oc.get("allowed_files") or [])]
    required = [str(x).replace("\\", "/").lstrip("./") for x in (oc.get("required_files") or [])]
    produced = sorted(set(str(x).replace("\\", "/").lstrip("./") for x in produced_rel_paths))

    if mode != "strict" or not allowed:
        missing_req = [r for r in required if r not in produced]
        return {
            "mode": "open",
            "allowed_files": allowed,
            "required_files": required,
            "produced_files": produced,
            "unexpected_files": [],
            "missing_required_files": missing_req,
            "needs_agent_mapping": False,
            "contract_valid": len(missing_req) == 0,
        }

    allowed_set = set(allowed)
    unexpected = [p for p in produced if p not in allowed_set]
    missing_req = [r for r in required if r not in produced]

    # Strict allowed_files mode requires explicit agent mapping/finalization whenever
    # unexpected files exist, required files are not yet mapped, or finalization has not run.
    needs_mapping = (not is_finalized) or bool(unexpected) or bool(missing_req)
    contract_valid = (not needs_mapping) and (len(unexpected) == 0) and (len(missing_req) == 0)

    return {
        "mode": "strict",
        "allowed_files": sorted(allowed_set),
        "required_files": required,
        "produced_files": produced,
        "unexpected_files": unexpected,
        "missing_required_files": missing_req,
        "needs_agent_mapping": needs_mapping,
        "contract_valid": contract_valid,
    }


def _collect_relative_files(out_dir: Path) -> List[str]:
    """List relative POSIX paths of all non-hidden files under out_dir."""
    rels: List[str] = []
    for root, dirs, files in os.walk(str(out_dir)):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
        for fname in files:
            if fname.startswith("."):
                continue
            full = Path(root) / fname
            if os.path.islink(str(full)):
                raise PathSecurityError("Symlink found inside output directory: {}".format(full))
            rel = full.relative_to(out_dir).as_posix()
            rels.append(rel)
    return sorted(rels)


def finalize_contract(
    case_path: Optional[Union[str, Path]],
    manifest_path: Union[str, Path],
    verify_report_path: Union[str, Path],
    finalize_values_path: Optional[Union[str, Path]],
    out_dir: Union[str, Path],
) -> Tuple[bool, Dict[str, Any]]:
    """Validate and atomically emit final Harbor contract output."""
    safe_out = ensure_safe_path(out_dir, allow_missing=True)
    safe_out.mkdir(parents=True, exist_ok=True)

    case_spec = load_case_contract(case_path)
    oc = case_spec["output_contract"]
    expected_case_id = case_spec.get("case_id")

    safe_manifest = ensure_safe_path(manifest_path, allow_missing=False)
    safe_verify = ensure_safe_path(verify_report_path, allow_missing=False)

    manifest = json.loads(safe_manifest.read_bytes().decode("utf-8-sig"))
    verify_report = json.loads(safe_verify.read_bytes().decode("utf-8-sig"))

    errors: List[str] = []
    warnings: List[str] = []

    values: Dict[str, Any]
    if finalize_values_path is None:
        values = {
            "case_id": expected_case_id if expected_case_id is not None else manifest.get("case_id"),
            "status": "completed",
        }
    else:
        fv_cand = ensure_safe_path(finalize_values_path, allow_missing=True)
        if not fv_cand.exists():
            if oc.get("mode") == "open":
                values = {
                    "case_id": expected_case_id if expected_case_id is not None else manifest.get("case_id"),
                    "status": "completed",
                }
                warnings.append("Optional finalize-values path not found in open mode; proceeded with manifest defaults.")
            else:
                raise FileNotFoundError("Finalize values file not found: " + str(fv_cand))
        else:
            raw_vals = json.loads(fv_cand.read_bytes().decode("utf-8-sig"))
            if not isinstance(raw_vals, dict):
                errors.append("finalize_values must be a JSON object.")
                values = {}
            else:
                values = raw_vals

    claimed_status = str(values.get("status", "completed")).strip().lower()
    claimed_case_id = values.get("case_id")

    # 1. case_id exact match guard
    if expected_case_id is not None:
        if claimed_case_id != expected_case_id:
            errors.append(
                "case_id mismatch: finalize_values has {!r}, expected {!r}".format(
                    claimed_case_id, expected_case_id
                )
            )
    elif manifest.get("case_id") is not None and claimed_case_id is not None:
        if claimed_case_id != manifest.get("case_id"):
            errors.append(
                "case_id mismatch against manifest: {!r} != {!r}".format(
                    claimed_case_id, manifest.get("case_id")
                )
            )

    # 2. Verification pass guard when claiming completed
    if claimed_status == "completed" and not bool(verify_report.get("passed", False)):
        errors.append("Cannot claim status='completed' when independent figure verification failed.")

    # 3. Mandatory keys guard (hard blocker in strict mode; non-blocking advisory in open mode)
    mandatory_keys: List[str] = list(oc.get("mandatory_keys") or [])
    missing_mandatory_keys: List[str] = []
    if claimed_status == "completed":
        for key in mandatory_keys:
            val = values.get(key)
            if val is None or (isinstance(val, str) and val.strip() == "") or (isinstance(val, (list, dict)) and len(val) == 0):
                missing_mandatory_keys.append(key)
        if missing_mandatory_keys:
            if oc.get("mode") == "strict":
                for key in missing_mandatory_keys:
                    errors.append("Missing or empty mandatory contract key for completed status: {!r}".format(key))
            else:
                warnings.append(
                    "Open-mode unmapped custom contract keys surfaced in output_contract_check.needs_agent_mapping: "
                    + ", ".join(missing_mandatory_keys)
                )

    # 4. File staging: explicit file_mapping OR open-mode auto-staging from manifest directory
    from core.io_utils import atomic_write_bytes

    file_map = values.get("file_mapping")
    mapped_targets: List[str] = []
    manifest_dir = safe_manifest.parent
    format_sources: Dict[str, Path] = {}
    raw_formats = manifest.get("formats") if isinstance(manifest.get("formats"), dict) else {}
    for fmt_k, fmt_name in raw_formats.items():
        if not fmt_name:
            continue
        cand_f = Path(str(fmt_name))
        if not cand_f.is_absolute():
            cand_f = manifest_dir / cand_f
        if cand_f.exists() and cand_f.is_file() and not os.path.islink(str(cand_f)):
            ext_key = cand_f.suffix.lower().lstrip(".") or str(fmt_k).lower()
            format_sources[ext_key] = cand_f.resolve()

    if isinstance(file_map, dict) and len(file_map) > 0:
        for target_rel, source_spec in sorted(file_map.items()):
            rel_clean = str(target_rel).replace("\\", "/").lstrip("./")
            try:
                target_path = ensure_safe_path(safe_out / rel_clean, allowed_root=safe_out, allow_missing=True)
                src_path = ensure_safe_path(source_spec, allow_missing=False)
            except PathSecurityError as exc:
                errors.append("Path security violation during mapping: {}".format(exc))
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if src_path.resolve() != target_path.resolve():
                atomic_write_bytes(target_path, src_path.read_bytes(), allowed_root=safe_out)
            mapped_targets.append(rel_clean)
    elif oc.get("mode") != "strict":
        # Open mode auto-staging: copy rendered .svg/.pdf/.png figures, captions, reproduce.py,
        # figure_manifest.json, and audit_report.json into /app/output alongside result.json!
        stage_pairs: List[Tuple[Path, str]] = []
        seen_dests = set()

        def _queue_stage(src_p: Path, dest_rel: str) -> None:
            rel_c = dest_rel.replace("\\", "/").lstrip("./")
            if rel_c in seen_dests or not src_p.exists() or not src_p.is_file() or os.path.islink(str(src_p)):
                return
            seen_dests.add(rel_c)
            stage_pairs.append((src_p, rel_c))

        # 4a. Manifest-declared figure formats & companion artifacts
        for fmt_p in format_sources.values():
            _queue_stage(fmt_p, fmt_p.name)
        for comp_key in ("caption_file", "spec_file", "reproduce_script"):
            cval = manifest.get(comp_key)
            if cval:
                cp = Path(str(cval))
                if not cp.is_absolute():
                    cp = manifest_dir / cp
                _queue_stage(cp, cp.name)

        # 4b. Any regular rendered .svg / .pdf / .png inside manifest_dir
        if manifest_dir.exists() and manifest_dir.is_dir():
            for child in sorted(manifest_dir.iterdir(), key=lambda x: x.name):
                if child.is_file() and not os.path.islink(str(child)) and child.suffix.lower() in (".svg", ".pdf", ".png"):
                    _queue_stage(child, child.name)
                    ext_k = child.suffix.lower().lstrip(".")
                    format_sources.setdefault(ext_k, child.resolve())

        # 4c. Copy figure_manifest.json & audit_report.json when running from crafted outputs
        if safe_manifest.name == "figure_manifest.json" or bool(format_sources):
            _queue_stage(safe_manifest, "figure_manifest.json")
            _queue_stage(safe_verify, "audit_report.json")

        # 4d. Auto-stage contracted path targets (required_files / nested {type: path, value: ...}) by matching extension
        contracted_targets = list(oc.get("required_files") or [])
        for cp_val in (oc.get("contracted_paths") or {}).values():
            if cp_val and cp_val not in contracted_targets:
                contracted_targets.append(cp_val)
        for req_rel in contracted_targets:
            req_clean = str(req_rel).replace("\\", "/").lstrip("./")
            if req_clean in seen_dests or req_clean == str(oc.get("summary_file") or "result.json").replace("\\", "/").lstrip("./"):
                continue
            ext_req = Path(req_clean).suffix.lower().lstrip(".")
            if ext_req in format_sources:
                _queue_stage(format_sources[ext_req], req_clean)
            elif ext_req == "json" and "manifest" in req_clean.lower():
                _queue_stage(safe_manifest, req_clean)
            elif ext_req == "json" and ("audit" in req_clean.lower() or "verify" in req_clean.lower()):
                _queue_stage(safe_verify, req_clean)

        if len(errors) == 0:
            for src_p, dest_rel in stage_pairs:
                try:
                    target_path = ensure_safe_path(safe_out / dest_rel, allowed_root=safe_out, allow_missing=True)
                except PathSecurityError as exc:
                    errors.append("Path security violation during open-mode staging: {}".format(exc))
                    continue
                target_path.parent.mkdir(parents=True, exist_ok=True)
                if src_p.resolve() != target_path.resolve():
                    atomic_write_bytes(target_path, src_p.read_bytes(), allowed_root=safe_out)
                mapped_targets.append(dest_rel)

    # Collect soft advisories strictly in warnings[]
    for w in (manifest.get("warnings") or []):
        if str(w) not in warnings:
            warnings.append(str(w))
    for w in (verify_report.get("warnings") or []):
        if str(w) not in warnings:
            warnings.append(str(w))
    for w in (values.get("warnings") or []):
        if str(w) not in warnings:
            warnings.append(str(w))

    # Determine summary target path inside safe_out (default canonical result.json)
    summary_rel = str(oc.get("summary_file") or "result.json").replace("\\", "/").lstrip("./")
    try:
        summary_target = ensure_safe_path(safe_out / summary_rel, allowed_root=safe_out, allow_missing=True)
    except PathSecurityError as exc:
        errors.append("Summary file path security violation: {}".format(exc))
        summary_target = safe_out / "result.json"
        summary_rel = "result.json"

    # Evaluate produced files (including summary_rel to be written)
    produced_rels = _collect_relative_files(safe_out)
    if summary_rel not in produced_rels:
        produced_rels = sorted(set(produced_rels + [summary_rel]))

    contract_check = evaluate_output_contract(case_spec, produced_rels, is_finalized=True)
    contract_check["missing_mandatory_keys"] = missing_mandatory_keys
    if missing_mandatory_keys:
        contract_check["needs_agent_mapping"] = True
        contract_check["contract_valid"] = False
    if oc.get("mode") == "strict" and not contract_check["contract_valid"]:
        if contract_check["missing_required_files"]:
            errors.append(
                "Strict output_contract missing required files: {}".format(
                    contract_check["missing_required_files"]
                )
            )
        if contract_check["unexpected_files"]:
            errors.append(
                "Strict output_contract has unexpected unmapped files: {}".format(
                    contract_check["unexpected_files"]
                )
            )

    ok = len(errors) == 0
    final_status = claimed_status if ok else "failed"

    clean_values = {k: v for k, v in values.items() if k not in {"file_mapping", "warnings"}}
    result_payload: Dict[str, Any] = {}
    for k, v in clean_values.items():
        if k not in {"output_contract_check", "values"}:
            result_payload[k] = v
    if isinstance(clean_values.get("values"), dict):
        for k, v in clean_values["values"].items():
            if k not in {"output_contract_check"}:
                result_payload[k] = v
    result_payload.update(
        {
            "schema_version": "1.0.0",
            "case_id": expected_case_id if expected_case_id is not None else claimed_case_id,
            "status": final_status,
            "contract_valid": ok and bool(contract_check["contract_valid"]),
            "summary": "Finalized {} figure ({} artifact(s), verification_passed={}).".format(
                manifest.get("chart_type") or "scientific",
                len(produced_rels),
                bool(verify_report.get("passed", False)),
            ),
            "data_hash": manifest.get("data_hash"),
            "chart_type": manifest.get("chart_type"),
            "verification_passed": bool(verify_report.get("passed", False)),
            "artifacts": produced_rels,
            "deliverables": produced_rels,
            "mapped_files": mapped_targets,
            "output_contract_check": contract_check,
            "values": clean_values,
            "warnings": warnings,
            "errors": errors,
        }
    )

    if ok:
        atomic_write_json(summary_target, result_payload, allowed_root=safe_out)
        result_payload["summary_path"] = str(summary_target)
    return ok, result_payload
