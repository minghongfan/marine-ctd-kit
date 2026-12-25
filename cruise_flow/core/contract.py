import sys; sys.dont_write_bytecode = True
"""Harbor environment discovery, dual-mode output contracts, and convergence logic."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.io_safety import (
    PathSafetyError,
    atomic_write_json,
    atomic_write_text,
    ensure_no_symlink,
    load_json_file,
    load_yaml_file,
    read_text_multi_encoding,
    safe_resolve_within,
    sha256_file,
)


SUPPORTED_DATA_EXTS = (".csv", ".tsv", ".json", ".sqlite", ".db", ".sqlite3")


class ContractValidationError(ValueError):
    """Raised when finalize contract validation fails."""


def discover_resources_yaml(
    input_dir: Path,
    work_dir: Path,
    extra_dirs: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Check all 3 canonical resources.yaml paths plus custom relative directories."""
    candidates = [
        Path("/app/environment/resources.yaml"),
        Path("/input/environment/resources.yaml"),
        Path("inbox/environment/resources.yaml"),
        work_dir / "environment" / "resources.yaml",
        work_dir.parent / "environment" / "resources.yaml",
        input_dir / "environment" / "resources.yaml",
        input_dir / "inbox" / "environment" / "resources.yaml",
        work_dir / "inbox" / "environment" / "resources.yaml",
    ]
    if extra_dirs:
        for d in extra_dirs:
            dp = Path(d)
            candidates.append(dp / "resources.yaml")
            candidates.append(dp / "environment" / "resources.yaml")
            candidates.append(dp / "inbox" / "environment" / "resources.yaml")

    checked = []
    seen = set()
    found = []
    merged_resources = {}
    yaml_backends = []

    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        checked.append(key)
        try:
            if not cand.exists() or not cand.is_file():
                continue
            ensure_no_symlink(cand)
            parsed, backend = load_yaml_file(cand)
            found.append(str(cand.resolve()))
            yaml_backends.append(backend)
            if isinstance(parsed, dict):
                merged_resources.update(parsed)
            else:
                merged_resources[str(cand.name)] = parsed
        except (OSError, PathSafetyError, ValueError):
            continue

    return {
        "checked_paths": checked,
        "found_paths": found,
        "resources": merged_resources,
        "yaml_backend": yaml_backends[0] if yaml_backends else "none",
    }


def load_case_context(input_dir: Path) -> Dict[str, Any]:
    """Read optional case.json and task.md from input_dir safely."""
    context = {
        "case_path": None,
        "case": {},
        "case_id": None,
        "task_path": None,
        "task_excerpt": "",
        "output_contract": {},
        "warnings": [],
    }
    if not input_dir.exists():
        context["warnings"].append("Input directory does not exist: %s" % input_dir)
        return context

    case_path = input_dir / "case.json"
    if case_path.exists():
        try:
            resolved = safe_resolve_within(input_dir, "case.json", allow_missing=False)
            case_obj = load_json_file(resolved)
            if isinstance(case_obj, dict):
                context["case_path"] = str(resolved)
                context["case"] = case_obj
                context["case_id"] = case_obj.get("case_id")
                oc = case_obj.get("output_contract")
                if isinstance(oc, dict):
                    context["output_contract"] = oc
        except (OSError, ValueError, PathSafetyError) as exc:
            context["warnings"].append("Unable to parse case.json: %s" % exc)

    task_path = input_dir / "task.md"
    if task_path.exists():
        try:
            resolved_task = safe_resolve_within(input_dir, "task.md", allow_missing=False)
            text, _ = read_text_multi_encoding(resolved_task)
            context["task_path"] = str(resolved_task)
            context["task_excerpt"] = text[:1200].strip()
        except (OSError, ValueError, PathSafetyError) as exc:
            context["warnings"].append("Unable to read task.md: %s" % exc)

    return context


def discover_attachments(input_dir: Path) -> List[Dict[str, Any]]:
    """Discover CSV/TSV/JSON/SQLite attachments inside input_dir without following symlinks."""
    attachments = []
    if not input_dir.exists():
        return attachments

    root = input_dir.resolve()
    skip_names = {"case.json", "resources.yaml", "flow_spec.json"}

    for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
        dirnames.sort()
        # Drop any symlinked subdirectories before descending.
        clean_dirs = []
        for dn in dirnames:
            sub = Path(dirpath) / dn
            if not os.path.islink(str(sub)):
                clean_dirs.append(dn)
        dirnames[:] = clean_dirs

        for fn in sorted(filenames):
            if fn.lower() in skip_names:
                continue
            fp = Path(dirpath) / fn
            if os.path.islink(str(fp)):
                continue
            ext = fp.suffix.lower()
            if ext not in SUPPORTED_DATA_EXTS:
                continue
            try:
                rel = fp.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            attachments.append({
                "name": fp.stem,
                "filename": fn,
                "relative_path": rel,
                "path": str(fp.resolve()),
                "ext": ext,
                "size_bytes": fp.stat().st_size,
            })
    return attachments


def get_contract_mode(output_contract: Optional[Dict[str, Any]]) -> str:
    """Return 'strict' when allowed_files is declared or mode=='strict', else 'open'."""
    if not isinstance(output_contract, dict):
        return "open"
    mode = str(output_contract.get("mode", "")).strip().lower()
    allowed = output_contract.get("allowed_files")
    if mode == "strict" or (isinstance(allowed, list) and len(allowed) > 0):
        return "strict"
    return "open"


def evaluate_output_contract(
    output_dir: Path,
    output_contract: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Evaluate output_dir contents against open or strict output_contract rules."""
    mode = get_contract_mode(output_contract)
    oc = output_contract if isinstance(output_contract, dict) else {}
    allowed_files = [str(x) for x in oc.get("allowed_files", [])] if isinstance(oc.get("allowed_files"), list) else []
    required_files = [str(x) for x in oc.get("required_files", allowed_files)] if isinstance(oc.get("required_files", allowed_files), list) else []
    mandatory_keys = [str(x) for x in oc.get("mandatory_keys", oc.get("required_fields", []))]

    present_files = []
    if output_dir.exists():
        root = output_dir.resolve()
        for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
            dirnames.sort()
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if os.path.islink(str(fp)):
                    continue
                present_files.append(fp.resolve().relative_to(root).as_posix())

    if mode == "open":
        return {
            "mode": "open",
            "allowed_files": [],
            "required_files": required_files,
            "mandatory_keys": mandatory_keys,
            "present_files": present_files,
            "disallowed_files": [],
            "missing_files": [f for f in required_files if f not in present_files],
            "needs_agent_mapping": False,
            "contract_valid": all(f in present_files for f in required_files),
            "advisory": "Open output mode active; full workflow artifacts permitted in output_dir.",
        }

    allowed_set = set(allowed_files)
    disallowed = sorted([f for f in present_files if f not in allowed_set])
    missing = sorted([f for f in required_files if f not in present_files])
    valid = (len(disallowed) == 0 and len(missing) == 0 and len(present_files) > 0)
    needs_mapping = not valid

    return {
        "mode": "strict",
        "allowed_files": allowed_files,
        "required_files": required_files,
        "mandatory_keys": mandatory_keys,
        "present_files": present_files,
        "disallowed_files": disallowed,
        "missing_files": missing,
        "needs_agent_mapping": needs_mapping,
        "contract_valid": valid,
        "advisory": (
            "Strict output contract requires agent mapping via `finalize --finalize-values` "
            "before claiming completion."
            if needs_mapping
            else "Strict output contract satisfied."
        ),
    }


def _collect_present_keys(payload: Any) -> Dict[str, Any]:
    """Flatten top-level and nested 'values'/'metrics' keys for mandatory key checks."""
    found = {}
    if isinstance(payload, dict):
        for k, v in payload.items():
            found[k] = v
        for sub_key in ("values", "metrics", "deliverables"):
            sub = payload.get(sub_key)
            if isinstance(sub, dict):
                for k, v in sub.items():
                    if k not in found or found[k] is None:
                        found[k] = v
        files_map = payload.get("files")
        if isinstance(files_map, dict):
            for content in files_map.values():
                if isinstance(content, dict):
                    for k, v in content.items():
                        if k not in found or found[k] is None:
                            found[k] = v
    return found


def finalize_contract_outputs(
    work_dir: Path,
    output_dir: Path,
    finalize_values_path: Optional[Path] = None,
    input_dir: Optional[Path] = None,
    require_audit: bool = True,
) -> Dict[str, Any]:
    """Validate and atomically materialize final contract deliverables into output_dir."""
    ensure_no_symlink(work_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink(output_dir)

    warnings = []
    case_ctx = load_case_context(input_dir) if input_dir is not None else {
        "case": {}, "case_id": None, "output_contract": {}, "warnings": []
    }
    warnings.extend(case_ctx.get("warnings", []))

    run_summary_path = work_dir / "run_summary.json"
    run_summary = load_json_file(run_summary_path) if run_summary_path.exists() else {}
    if not case_ctx.get("output_contract") and isinstance(run_summary.get("output_contract"), dict):
        case_ctx["output_contract"] = run_summary["output_contract"]
    if case_ctx.get("case_id") is None and run_summary.get("case_id") is not None:
        case_ctx["case_id"] = run_summary["case_id"]

    # Carry forward non-fatal advisories from run_summary.
    for w in run_summary.get("warnings", []):
        if w not in warnings:
            warnings.append(w)

    audit_path = work_dir / "audit_report.json"
    if require_audit:
        if not audit_path.exists():
            raise ContractValidationError(
                "Audit report missing (%s); run `audit` before `finalize`." % audit_path
            )
        audit_obj = load_json_file(audit_path)
        if not audit_obj.get("passed", False):
            raise ContractValidationError(
                "Independent 5-stage audit did not pass; refusing to finalize."
            )

    oc = case_ctx.get("output_contract", {})
    mode = get_contract_mode(oc)
    expected_case_id = case_ctx.get("case_id")
    allowed_files = [str(x) for x in oc.get("allowed_files", [])] if isinstance(oc.get("allowed_files"), list) else []
    required_files = [str(x) for x in oc.get("required_files", allowed_files)] if isinstance(oc.get("required_files", allowed_files), list) else []
    mandatory_keys = [str(x) for x in oc.get("mandatory_keys", oc.get("required_fields", []))]

    finalize_data = {}
    fv_loaded = False
    if finalize_values_path is not None:
        ensure_no_symlink(finalize_values_path)
        if not finalize_values_path.exists():
            if mode == "open":
                warnings.append(
                    "Optional --finalize-values path not found in open mode (%s); continuing with workflow outputs."
                    % finalize_values_path
                )
            else:
                raise ContractValidationError(
                    "Finalize values file not found: %s" % finalize_values_path
                )
        else:
            finalize_data = load_json_file(finalize_values_path)
            if not isinstance(finalize_data, dict):
                raise ContractValidationError("contract_values.json must be a JSON object.")
            fv_loaded = True

    # Validate case_id match strictly whenever expected_case_id is known.
    provided_case_id = finalize_data.get("case_id")
    if provided_case_id is None and isinstance(finalize_data.get("values"), dict):
        provided_case_id = finalize_data["values"].get("case_id")
    if expected_case_id is not None:
        if fv_loaded or mode == "strict":
            if provided_case_id != expected_case_id:
                raise ContractValidationError(
                    "case_id mismatch: expected %r, got %r"
                    % (expected_case_id, provided_case_id)
                )

    # Validate mandatory keys (hard error in strict mode; non-blocking advisory in open mode)
    missing_open_keys: List[str] = []
    if mandatory_keys:
        present_map = _collect_present_keys(finalize_data)
        # Also permit metrics from metrics_registry when open mode without finalize_values.
        if mode == "open" and not fv_loaded:
            metrics_path = work_dir / "artifacts" / "metrics_registry.json"
            if metrics_path.exists():
                reg = load_json_file(metrics_path)
                for k, item in reg.get("metrics", {}).items():
                    present_map.setdefault(k, item.get("value"))
                if expected_case_id is not None:
                    present_map.setdefault("case_id", expected_case_id)

        missing_keys = [
            k for k in mandatory_keys
            if k not in present_map or present_map[k] is None or present_map[k] == ""
        ]
        if missing_keys:
            if mode == "strict":
                raise ContractValidationError(
                    "Missing mandatory contract keys: %s" % ", ".join(missing_keys)
                )
            missing_open_keys = list(missing_keys)
            warnings.append(
                "Open-mode unmapped custom contract keys surfaced in output_contract_check.needs_agent_mapping: %s"
                % ", ".join(missing_keys)
            )

    written_files = []
    if mode == "strict":
        if not finalize_data:
            raise ContractValidationError(
                "Strict output contract requires --finalize-values <contract_values.json>."
            )
        files_spec = finalize_data.get("files")
        if isinstance(files_spec, dict) and files_spec:
            for rel_name, content in sorted(files_spec.items()):
                if allowed_files and rel_name not in allowed_files:
                    raise ContractValidationError(
                        "File %r is not in allowed_files (%s)." % (rel_name, allowed_files)
                    )
                dest = safe_resolve_within(output_dir, rel_name, allow_missing=True)
                if isinstance(content, (dict, list)):
                    atomic_write_json(dest, content)
                else:
                    atomic_write_text(dest, str(content))
                written_files.append(rel_name)
        else:
            # Map values/report cleanly into allowed_files by extension.
            artifacts_dir = work_dir / "artifacts"
            report_md = artifacts_dir / "report.md"
            report_text = read_text_multi_encoding(report_md)[0] if report_md.exists() else ""
            payload_obj = dict(finalize_data)
            payload_obj.setdefault("status", "completed")
            if expected_case_id is not None:
                payload_obj["case_id"] = expected_case_id

            for rel_name in allowed_files:
                dest = safe_resolve_within(output_dir, rel_name, allow_missing=True)
                if rel_name.lower().endswith(".json"):
                    atomic_write_json(dest, payload_obj)
                elif rel_name.lower().endswith(".md"):
                    md_body = finalize_data.get("markdown") or finalize_data.get("summary_md") or report_text
                    atomic_write_text(dest, str(md_body))
                else:
                    atomic_write_text(dest, json.dumps(payload_obj, indent=2, sort_keys=True) + "\n")
                written_files.append(rel_name)

        # Ensure no disallowed files exist in output_dir.
        contract_check = evaluate_output_contract(output_dir, oc)
        if not contract_check["contract_valid"]:
            raise ContractValidationError(
                "Strict output contract check failed after finalize: disallowed=%s missing=%s"
                % (contract_check["disallowed_files"], contract_check["missing_files"])
            )
    else:
        # Open mode: mirror finalized files if supplied, and emit canonical /app/output/result.json.
        if finalize_data:
            files_spec = finalize_data.get("files")
            if isinstance(files_spec, dict) and files_spec:
                for rel_name, content in sorted(files_spec.items()):
                    dest = safe_resolve_within(output_dir, rel_name, allow_missing=True)
                    if isinstance(content, (dict, list)):
                        atomic_write_json(dest, content)
                    else:
                        atomic_write_text(dest, str(content))
                    written_files.append(rel_name)
        contract_check = evaluate_output_contract(output_dir, oc)
        if missing_open_keys:
            contract_check["missing_mandatory_keys"] = missing_open_keys
            contract_check["needs_agent_mapping"] = True
            contract_check["contract_valid"] = False
        present_artifacts = sorted(set(contract_check.get("present_files", []) + written_files + ["result.json"]))
        stages_meta = run_summary.get("stages") or {}
        summary_text = (
            "Completed 5-stage workflow (%d deliverable(s); cleaned_rows=%s, metrics=%s, svg=%s)."
            % (
                len(present_artifacts),
                str(stages_meta.get("stage2_cleaned_rows", "n/a")),
                str(stages_meta.get("stage3_metrics_count", "n/a")),
                str(stages_meta.get("stage4_svg_count", "n/a")),
            )
        )
        canonical_result: Dict[str, Any] = {
            "summary": summary_text,
            "deliverables": present_artifacts,
        }
        for k, v in finalize_data.items():
            if k not in ("files", "values", "output_contract_check"):
                canonical_result[k] = v
        if isinstance(finalize_data.get("values"), dict):
            for k, v in finalize_data["values"].items():
                if k not in ("files", "output_contract_check"):
                    canonical_result[k] = v
        canonical_result.update({
            "schema_version": "1.0",
            "case_id": expected_case_id,
            "status": "completed",
            "mode": mode,
            "contract_valid": bool(contract_check["contract_valid"]),
            "output_contract_check": contract_check,
            "artifacts": present_artifacts,
            "deliverables": present_artifacts,
            "cleaned_data_sha256": run_summary.get("cleaned_data_sha256"),
            "warnings": warnings,
            "values": {k: v for k, v in finalize_data.items() if k not in ("files", "warnings")},
        })
        res_dest = safe_resolve_within(output_dir, "result.json", allow_missing=True)
        atomic_write_json(res_dest, canonical_result)
        if "result.json" not in written_files:
            written_files.append("result.json")
        contract_check = evaluate_output_contract(output_dir, oc)
        if missing_open_keys:
            contract_check["missing_mandatory_keys"] = missing_open_keys
            contract_check["needs_agent_mapping"] = True
            contract_check["contract_valid"] = False

    file_hashes = {}
    for rel_name in written_files:
        fp = safe_resolve_within(output_dir, rel_name, allow_missing=False)
        file_hashes[rel_name] = sha256_file(fp)

    result = {
        "status": "completed",
        "mode": mode,
        "case_id": expected_case_id,
        "contract_valid": bool(contract_check["contract_valid"]),
        "output_dir": str(output_dir.resolve()),
        "written_files": sorted(set(written_files)),
        "file_hashes": file_hashes,
        "output_contract_check": contract_check,
        "warnings": warnings,
    }
    if (output_dir / "result.json").exists():
        result["result_json_path"] = str((output_dir / "result.json").resolve())
    atomic_write_json(work_dir / "finalize_report.json", result)
    return result
