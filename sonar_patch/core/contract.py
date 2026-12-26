import sys; sys.dont_write_bytecode = True
"""Harbor input discovery, symlink/path-escape guards, dual-mode output contract & finalize logic."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core import atomic_write_bytes, atomic_write_text

try:
    import yaml as _pyyaml
except ImportError:
    _pyyaml = None


class ContractSecurityError(Exception):
    """Raised when a path escapes its root or traverses a symlink."""


class ContractValidationError(Exception):
    """Raised when output contract convergence fails a hard gate."""


STANDARD_RESOURCES_YAML_PATHS = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)


def is_symlink_in_chain(path: Path, stop_at: Optional[Path] = None) -> bool:
    """Return True if path itself or any ancestor up to stop_at is a symlink."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    stop_resolved = stop_at.resolve() if stop_at is not None else None
    cur = path
    visited = set()
    while True:
        cur_str = str(cur)
        if cur_str in visited:
            break
        visited.add(cur_str)
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        if stop_resolved is not None:
            try:
                if cur.resolve() == stop_resolved:
                    break
            except OSError:
                break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def assert_safe_path(base_dir: Path, candidate: Path, allow_missing: bool = True) -> Path:
    """Ensure candidate does not traverse symlinks and stays strictly within base_dir."""
    raw_parts = Path(candidate).parts
    if ".." in raw_parts:
        raise ContractSecurityError("Path traversal '..' rejected: " + str(candidate))

    base_abs = base_dir.resolve()
    if is_symlink_in_chain(base_dir):
        raise ContractSecurityError("Base directory traverses a symlink: " + str(base_dir))

    if candidate.is_absolute():
        joined = candidate
    else:
        joined = base_abs / candidate

    if is_symlink_in_chain(joined, stop_at=base_abs):
        raise ContractSecurityError("Symlink path rejected: " + str(joined))

    resolved = joined.resolve()
    try:
        resolved.relative_to(base_abs)
    except ValueError:
        raise ContractSecurityError(
            "Path escapes root boundary (" + str(base_abs) + "): " + str(resolved)
        )

    if not allow_missing and not resolved.exists():
        raise ContractSecurityError("Required path does not exist: " + str(resolved))
    return resolved


def assert_not_symlink(path: Path) -> Path:
    """Reject any explicit file or directory path that is a symlink."""
    if path.exists() and path.is_symlink():
        raise ContractSecurityError("Symlink target rejected: " + str(path))
    if path.is_symlink():
        raise ContractSecurityError("Dangling symlink rejected: " + str(path))
    return path


def _parse_yaml_scalar(raw: str) -> Any:
    """Parse a simple YAML scalar value in pure stdlib Python."""
    text = raw.strip()
    if not text:
        return ""
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        return text[1:-1]
    lower = text.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "none", "~"):
        return None
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",")]
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text


def parse_simple_yaml(content: str) -> Dict[str, Any]:
    """Parse YAML using PyYAML if available, else a deterministic pure-stdlib subset parser."""
    if _pyyaml is not None:
        try:
            loaded = _pyyaml.safe_load(content)
            if isinstance(loaded, dict):
                return loaded
            if loaded is None:
                return {}
            return {"value": loaded}
        except Exception:
            pass

    result: Dict[str, Any] = {}
    stack: List[Tuple[int, Any]] = [(-1, result)]
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]
        if stripped.startswith("- "):
            item_text = stripped[2:].strip()
            if isinstance(container, list):
                if ":" in item_text and not item_text.startswith(("'", '"')):
                    k, v = item_text.split(":", 1)
                    obj: Dict[str, Any] = {k.strip(): _parse_yaml_scalar(v)}
                    container.append(obj)
                    stack.append((indent, obj))
                else:
                    container.append(_parse_yaml_scalar(item_text))
            continue
        if ":" in stripped:
            key, val = stripped.split(":", 1)
            key = key.strip().strip('"').strip("'")
            val_str = val.strip()
            if val_str == "":
                # Peek next non-empty line to decide dict vs list
                next_is_list = False
                for look in lines[idx + 1 :]:
                    ls = look.strip()
                    if not ls or ls.startswith("#"):
                        continue
                    next_is_list = ls.startswith("- ")
                    break
                new_container: Any = [] if next_is_list else {}
                if isinstance(container, dict):
                    container[key] = new_container
                    stack.append((indent, new_container))
            else:
                if isinstance(container, dict):
                    container[key] = _parse_yaml_scalar(val_str)
    return result


def discover_resources_yaml(
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    extra_dirs: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    """Check all 3 standard resources.yaml locations plus custom relative directories."""
    checked_paths: List[str] = []
    found_files: List[Dict[str, Any]] = []
    candidates: List[Path] = []

    for std_rel in STANDARD_RESOURCES_YAML_PATHS:
        candidates.append(Path(std_rel))

    if input_dir is not None:
        candidates.append(input_dir / "environment" / "resources.yaml")
        candidates.append(input_dir / "resources.yaml")
        candidates.append(input_dir.parent / "environment" / "resources.yaml")
        candidates.append(input_dir.parent / "inbox" / "environment" / "resources.yaml")

    if work_dir is not None:
        candidates.append(work_dir / "environment" / "resources.yaml")
        candidates.append(work_dir.parent / "environment" / "resources.yaml")

    if extra_dirs:
        for d in extra_dirs:
            candidates.append(d / "resources.yaml")
            candidates.append(d / "environment" / "resources.yaml")

    seen = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        checked_paths.append(key)
        try:
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                raw_text = cand.read_text(encoding="utf-8", errors="replace")
                parsed = parse_simple_yaml(raw_text)
                found_files.append(
                    {
                        "path": str(cand),
                        "parsed": parsed,
                        "size_bytes": len(raw_text.encode("utf-8")),
                    }
                )
        except OSError:
            continue

    return {
        "checked_paths": checked_paths,
        "found_count": len(found_files),
        "found": found_files,
    }


def load_json_file(path: Path) -> Dict[str, Any]:
    """Load a JSON object safely, rejecting symlinks."""
    assert_not_symlink(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ContractValidationError("Expected JSON object in " + str(path))
    return data


def atomic_write_json(target: Path, payload: Any) -> None:
    """Serialize JSON deterministically with LF endings and write atomically."""
    text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    atomic_write_text(target, text)


def evaluate_output_contract(
    case_data: Dict[str, Any],
    finalize_values: Optional[Dict[str, Any]] = None,
    candidate_artifacts: Optional[Dict[str, Path]] = None,
    auto_values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate open vs strict output_contract rules and finalize_values compliance."""
    contract = case_data.get("output_contract")
    if not isinstance(contract, dict):
        contract = {}

    allowed_files_raw = contract.get("allowed_files")
    if isinstance(allowed_files_raw, list) and len(allowed_files_raw) > 0:
        mode = "strict"
        allowed_files = [str(item).replace("\\", "/") for item in allowed_files_raw]
    else:
        mode = "open"
        allowed_files = []

    mandatory_keys: List[str] = []
    for kfield in ("mandatory_keys", "required_keys", "required_fields"):
        raw_mk = contract.get(kfield)
        if isinstance(raw_mk, list):
            for k in raw_mk:
                sk = str(k).strip()
                if sk and sk not in mandatory_keys:
                    mandatory_keys.append(sk)
        elif isinstance(raw_mk, dict):
            for k, v in raw_mk.items():
                if not isinstance(v, dict) or v.get("required", True) is not False:
                    sk = str(k).strip()
                    if sk and sk not in mandatory_keys:
                        mandatory_keys.append(sk)

    expected_case_id = case_data.get("case_id")
    blockers: List[str] = []
    warnings: List[str] = []
    missing_mandatory_keys: List[str] = []
    needs_agent_mapping = False

    def _build_values_lookup(fv: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        bag: Dict[str, Any] = dict(auto_values or {})
        if isinstance(fv, dict):
            for k, v in fv.items():
                if k not in ("file_mapping", "values"):
                    bag[k] = v
            nested = fv.get("values")
            if isinstance(nested, dict):
                for k, v in nested.items():
                    bag[k] = v
        return bag

    if mode == "strict":
        if finalize_values is None:
            needs_agent_mapping = True
            blockers.append(
                "Strict output_contract requires explicit --finalize-values mapping to allowed_files."
            )
        else:
            # Verify case_id match
            provided_case_id = finalize_values.get("case_id")
            if expected_case_id is not None and str(provided_case_id) != str(expected_case_id):
                blockers.append(
                    "case_id mismatch: expected '"
                    + str(expected_case_id)
                    + "', got '"
                    + str(provided_case_id)
                    + "'."
                )

            # Verify mandatory keys
            values_bag = _build_values_lookup(finalize_values)
            for req_key in mandatory_keys:
                val = values_bag.get(req_key)
                if val is None or (isinstance(val, str) and not val.strip()):
                    missing_mandatory_keys.append(req_key)
                    blockers.append("Missing mandatory contract key: '" + req_key + "'.")

            # Verify file_mapping covers allowed_files and never escapes allowed_files
            file_mapping = finalize_values.get("file_mapping")
            if not isinstance(file_mapping, dict) or len(file_mapping) == 0:
                needs_agent_mapping = True
                blockers.append(
                    "Strict output_contract requires non-empty file_mapping in finalize_values."
                )
            else:
                allowed_set = set(allowed_files)
                for dest_rel in file_mapping.keys():
                    norm_dest = str(dest_rel).replace("\\", "/")
                    if norm_dest not in allowed_set:
                        blockers.append(
                            "Mapped destination '"
                            + norm_dest
                            + "' is not permitted by allowed_files."
                        )
                    if ".." in Path(norm_dest).parts or Path(norm_dest).is_absolute():
                        blockers.append(
                            "Illegal destination path in file_mapping: '" + norm_dest + "'."
                        )

                required_files_raw = contract.get("required_files")
                required_files = (
                    [str(x).replace("\\", "/") for x in required_files_raw]
                    if isinstance(required_files_raw, list)
                    else allowed_files
                )
                mapped_norm = set(str(k).replace("\\", "/") for k in file_mapping.keys())
                missing_files = [rf for rf in required_files if rf not in mapped_norm]
                if missing_files:
                    needs_agent_mapping = True
                    blockers.append(
                        "Unmapped required allowed_files: " + ", ".join(missing_files)
                    )
    else:
        # Open mode: case_id mismatch is always a hard blocker, while unmapped custom keys
        # are surfaced honestly via needs_agent_mapping + warnings[] WITHOUT blocking delivery!
        if finalize_values is not None:
            provided_case_id = finalize_values.get("case_id")
            if (
                expected_case_id is not None
                and provided_case_id is not None
                and str(provided_case_id) != str(expected_case_id)
            ):
                blockers.append(
                    "case_id mismatch: expected '"
                    + str(expected_case_id)
                    + "', got '"
                    + str(provided_case_id)
                    + "'."
                )
        values_bag = _build_values_lookup(finalize_values)
        for req_key in mandatory_keys:
            val = values_bag.get(req_key)
            if val is None or (isinstance(val, str) and not val.strip()):
                missing_mandatory_keys.append(req_key)
        if missing_mandatory_keys:
            needs_agent_mapping = True
            warnings.append(
                "Open-mode unmapped contract keys surfaced in output_contract_check.needs_agent_mapping: "
                + ", ".join(missing_mandatory_keys)
            )

    if candidate_artifacts is not None:
        for label, art_path in candidate_artifacts.items():
            if art_path.is_symlink():
                blockers.append("Artifact symlink rejected for " + label + ": " + str(art_path))

    contract_valid = len(blockers) == 0 and not needs_agent_mapping
    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "mandatory_keys": mandatory_keys,
        "missing_mandatory_keys": missing_mandatory_keys,
        "expected_case_id": expected_case_id,
        "needs_agent_mapping": needs_agent_mapping,
        "contract_valid": contract_valid,
        "blockers": blockers,
        "warnings": warnings,
    }


def materialize_contract_outputs(
    output_dir: Path,
    work_dir: Path,
    case_data: Dict[str, Any],
    finalize_values: Optional[Dict[str, Any]],
    verification_report: Dict[str, Any],
    default_artifacts: Dict[str, Path],
    extra_warnings: Optional[List[str]] = None,
    manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate and atomically materialize outputs into output_dir according to output_contract."""
    assert_not_symlink(output_dir)
    assert_not_symlink(work_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Pre-populate standard summary keys from verified manifest/report so common open-mode fields converge automatically.
    applied_steps = list((manifest or {}).get("applied_steps", []))
    changes_list = [
        {
            "step": s.get("step_index"),
            "op": s.get("op"),
            "summary": s.get("summary"),
        }
        for s in applied_steps
    ]
    zd_info = verification_report.get("zero_drift") or {}
    slide_count = verification_report.get("patched_slide_count")
    if slide_count is None:
        patched_slides = (zd_info.get("patched_hashes") or {}).get("slides")
        if isinstance(patched_slides, dict):
            slide_count = len(patched_slides)
    auto_summary_fields: Dict[str, Any] = {
        "case_id": case_data.get("case_id") or (manifest or {}).get("case_id"),
        "status": "completed",
        "changes": changes_list,
        "summary": (
            "Applied %d surgical OOXML operation(s); slide_count=%s; zero_drift=%s; readback_checks=%d."
            % (
                len(changes_list),
                str(slide_count) if slide_count is not None else "unknown",
                "PASS" if zd_info.get("passed", False) else "FAIL",
                len(verification_report.get("readback_checks", [])),
            )
        ),
        "slide_count": slide_count,
        "patched_pptx": default_artifacts["patched_pptx"].name if "patched_pptx" in default_artifacts else "patched.pptx",
        "change_log": default_artifacts["change_log"].name if "change_log" in default_artifacts else "change_log.md",
        "verification": {
            "passed": bool(verification_report.get("passed", False)),
            "zero_drift_passed": bool(zd_info.get("passed", False)),
            "readback_checks": len(verification_report.get("readback_checks", [])),
        },
        "patched_sha256": verification_report.get("patched_sha256"),
    }
    if "starting_deck_backup" in default_artifacts:
        auto_summary_fields["starting_deck_backup"] = default_artifacts["starting_deck_backup"].name

    check = evaluate_output_contract(
        case_data=case_data,
        finalize_values=finalize_values,
        candidate_artifacts=default_artifacts,
        auto_values=auto_summary_fields,
    )
    warnings: List[str] = list(check.get("warnings", []))
    if extra_warnings:
        for w in extra_warnings:
            if w not in warnings:
                warnings.append(w)

    blockers: List[str] = list(check.get("blockers", []))
    if not verification_report.get("passed", False):
        blockers.append("Patched presentation failed reopened verification gate.")

    written_files: List[str] = []
    if blockers:
        check["contract_valid"] = False
        check["blockers"] = blockers
        return {
            "status": "blocked",
            "contract_valid": False,
            "output_contract_check": check,
            "written_files": written_files,
            "warnings": warnings,
            "blockers": blockers,
        }

    def _build_canonical_result(
        files_written: List[str],
        include_self_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        all_files = sorted(set(files_written + ([include_self_name] if include_self_name else [])))
        payload: Dict[str, Any] = dict(auto_summary_fields)
        fv_dict = finalize_values if isinstance(finalize_values, dict) else {}
        for k, v in fv_dict.items():
            if k not in ("file_mapping", "values", "output_contract_check"):
                payload[k] = v
        fv_nested = fv_dict.get("values")
        if isinstance(fv_nested, dict):
            for k, v in fv_nested.items():
                if k not in ("file_mapping", "output_contract_check"):
                    payload[k] = v
        payload["schema_version"] = "1.0"
        payload["case_id"] = case_data.get("case_id") or fv_dict.get("case_id")
        payload["status"] = "completed"
        payload["contract_valid"] = bool(check["contract_valid"])
        payload["output_contract_check"] = check
        payload["artifacts"] = all_files
        payload["written_files"] = all_files
        payload["verification_passed"] = True
        payload["patched_sha256"] = verification_report.get("patched_sha256")
        payload["warnings"] = warnings
        if isinstance(fv_nested, dict):
            payload["values"] = dict(fv_nested)
        elif fv_dict:
            payload["values"] = {
                k: v for k, v in fv_dict.items() if k not in ("file_mapping", "values")
            }
        else:
            payload["values"] = {}
        return payload

    if check["mode"] == "strict":
        file_mapping = finalize_values["file_mapping"]  # type: ignore[index]
        for dest_rel, source_spec in file_mapping.items():
            norm_dest = str(dest_rel).replace("\\", "/")
            dest_path = assert_safe_path(output_dir, Path(norm_dest), allow_missing=True)
            if isinstance(source_spec, str) and source_spec in default_artifacts:
                src_path = default_artifacts[source_spec]
            elif isinstance(source_spec, str) and source_spec == "@contract_values":
                payload = _build_canonical_result(
                    sorted(str(k).replace("\\", "/") for k in file_mapping.keys()),
                    include_self_name=norm_dest,
                )
                atomic_write_json(dest_path, payload)
                written_files.append(norm_dest)
                continue
            elif isinstance(source_spec, str):
                src_candidate = Path(source_spec)
                if not src_candidate.is_absolute():
                    src_path = assert_safe_path(work_dir, src_candidate, allow_missing=False)
                else:
                    assert_not_symlink(src_candidate)
                    src_path = src_candidate
            else:
                raise ContractValidationError("Invalid source mapping for " + norm_dest)

            assert_not_symlink(src_path)
            if not src_path.exists() or not src_path.is_file():
                blockers.append("Mapped source file missing: " + str(src_path))
                continue
            atomic_write_bytes(dest_path, src_path.read_bytes())
            written_files.append(norm_dest)

        if blockers:
            check["contract_valid"] = False
            check["blockers"] = blockers
            return {
                "status": "blocked",
                "contract_valid": False,
                "output_contract_check": check,
                "written_files": written_files,
                "warnings": warnings,
                "blockers": blockers,
            }

        allowed_norm = {str(x).replace("\\", "/").lstrip("./") for x in check.get("allowed_files", [])}
        if "result.json" in allowed_norm and "result.json" not in set(written_files):
            res_dest = assert_safe_path(output_dir, Path("result.json"), allow_missing=True)
            atomic_write_json(res_dest, _build_canonical_result(written_files, include_self_name="result.json"))
            written_files.append("result.json")
    else:
        for label, src_path in default_artifacts.items():
            if not src_path.exists() or not src_path.is_file():
                continue
            assert_not_symlink(src_path)
            dest_path = assert_safe_path(output_dir, Path(src_path.name), allow_missing=True)
            if src_path.resolve() != dest_path.resolve():
                atomic_write_bytes(dest_path, src_path.read_bytes())
            written_files.append(src_path.name)

        res_dest = assert_safe_path(output_dir, Path("result.json"), allow_missing=True)
        atomic_write_json(res_dest, _build_canonical_result(written_files, include_self_name="result.json"))
        written_files.append("result.json")

    return {
        "status": "completed",
        "contract_valid": bool(check["contract_valid"]),
        "output_contract_check": check,
        "written_files": sorted(set(written_files)),
        "warnings": warnings,
        "blockers": [],
    }
