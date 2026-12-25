import sys; sys.dont_write_bytecode = True

"""Harbor contract discovery, path security, atomic I/O, and delivery finalization."""

import fnmatch
import json
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import yaml  # type: ignore

    HAS_YAML = True
except ImportError:
    yaml = None
    HAS_YAML = False


CANONICAL_RESOURCE_PATHS = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)

DEFAULT_MANDATORY_RESULT_KEYS = (
    "status",
    "deck_path",
    "evidence_map_path",
)


class PathSecurityError(ValueError):
    """Raised when a target path escapes its allowed root or traverses a symlink."""


def make_temp_dir(prefix: str = "cruise_deck_") -> Path:
    """Create a unique temporary directory directly under tempfile.gettempdir()."""
    base = Path(tempfile.gettempdir()).resolve()
    path = base / (prefix + secrets.token_hex(6))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _is_within_root(resolved_target: Path, resolved_root: Path) -> bool:
    """Python 3.9+ safe containment check."""
    try:
        resolved_target.relative_to(resolved_root)
        return True
    except ValueError:
        return False


def _has_symlink_below_root(target: Path, allowed_root: Path) -> bool:
    """Check whether target or any component below allowed_root is a symlink."""
    root_abs = Path(os.path.abspath(str(allowed_root)))
    target_abs = Path(os.path.abspath(str(target)))

    # Inspect raw target first (catches symlink even when unresolved).
    if target.is_symlink():
        return True

    # Walk parents between root_abs and target_abs.
    try:
        rel_parts = target_abs.relative_to(root_abs).parts
    except ValueError:
        # Also check relative to resolved root in case root itself lies under OS mount symlink.
        root_res = allowed_root.resolve()
        try:
            rel_parts = target_abs.relative_to(root_res).parts
            root_abs = root_res
        except ValueError:
            return False

    cur = root_abs
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def ensure_safe_path(
    target: Path,
    allowed_root: Path,
    allow_missing: bool = True,
) -> Path:
    """Validate that target stays within allowed_root and does not cross symlinks."""
    if not isinstance(target, Path):
        target = Path(target)
    if not isinstance(allowed_root, Path):
        allowed_root = Path(allowed_root)

    # Reject explicit '..' traversal components before resolution if they escape.
    root_resolved = allowed_root.resolve()

    if _has_symlink_below_root(target, allowed_root):
        raise PathSecurityError("Symlink rejected for path: %s" % str(target))

    if target.is_absolute():
        candidate = target
    else:
        candidate = allowed_root / target

    if _has_symlink_below_root(candidate, allowed_root):
        raise PathSecurityError("Symlink rejected for path: %s" % str(candidate))

    resolved = candidate.resolve()
    if not _is_within_root(resolved, root_resolved):
        raise PathSecurityError(
            "Path escapes allowed root (%s): %s" % (str(root_resolved), str(target))
        )

    if not allow_missing and not resolved.exists():
        raise FileNotFoundError("Required path does not exist: %s" % str(resolved))

    return resolved


def assert_no_symlink_tree(root: Path) -> None:
    """Verify no entry inside root is a symlink."""
    if root.is_symlink():
        raise PathSecurityError("Root directory is a symlink: %s" % str(root))
    if not root.exists():
        return
    for entry in root.rglob("*"):
        if entry.is_symlink():
            raise PathSecurityError("Symlink found in directory tree: %s" % str(entry))


def atomic_write_bytes(
    path: Path,
    payload: bytes,
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write bytes to path using sibling temp file + os.replace."""
    target = Path(path)
    if allowed_root is not None:
        target = ensure_safe_path(target, allowed_root, allow_missing=True)
    else:
        if target.is_symlink():
            raise PathSecurityError("Refusing to overwrite symlink: %s" % str(target))

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ".tmp_%s_%s" % (target.name, secrets.token_hex(6))
    tmp_path = target.parent / tmp_name
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target))
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target


def atomic_write_text(
    path: Path,
    text: str,
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write UTF-8 (no BOM) LF-normalized text."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return atomic_write_bytes(path, normalized.encode("utf-8"), allowed_root=allowed_root)


def atomic_write_json(
    path: Path,
    data: Any,
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write formatted UTF-8 JSON with trailing LF."""
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    return atomic_write_text(path, text, allowed_root=allowed_root)


def _parse_scalar(raw: str) -> Any:
    """Parse a scalar YAML value in pure stdlib fallback mode."""
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    low = val.lower()
    if low in ("null", "none", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(",")]
    if val.startswith("{") and val.endswith("}"):
        try:
            return json.loads(val)
        except Exception:
            return val
    if re.fullmatch(r"-?\d+", val):
        try:
            return int(val)
        except ValueError:
            return val
    if re.fullmatch(r"-?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            return val
    return val


def _strip_yaml_comment(line: str) -> str:
    """Strip unquoted YAML comments starting with #."""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_yaml_stdlib(text: str) -> Dict[str, Any]:
    """Minimal indentation-aware YAML subset parser for pure-stdlib fallback."""
    lines: List[Tuple[int, str]] = []
    for raw_line in text.splitlines():
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    if not lines:
        return {}

    def parse_block(index: int, base_indent: int) -> Tuple[Any, int]:
        if index >= len(lines):
            return {}, index
        first_indent, first_content = lines[index]
        if first_content.startswith("- "):
            result_list: List[Any] = []
            while index < len(lines):
                indent, content = lines[index]
                if indent < base_indent or not content.startswith("- "):
                    break
                if indent > base_indent:
                    break
                item_body = content[2:].strip()
                index += 1
                if not item_body:
                    if index < len(lines) and lines[index][0] > indent:
                        nested, index = parse_block(index, lines[index][0])
                        result_list.append(nested)
                    else:
                        result_list.append(None)
                elif ":" in item_body and not (
                    item_body.startswith('"') or item_body.startswith("'")
                ):
                    k, v = item_body.split(":", 1)
                    entry: Dict[str, Any] = {}
                    v_str = v.strip()
                    if v_str:
                        entry[k.strip()] = _parse_scalar(v_str)
                    elif index < len(lines) and lines[index][0] > indent + 2:
                        nested, index = parse_block(index, lines[index][0])
                        entry[k.strip()] = nested
                    else:
                        entry[k.strip()] = None
                    while index < len(lines) and lines[index][0] > indent:
                        sub_indent, sub_content = lines[index]
                        if sub_content.startswith("- "):
                            break
                        if ":" in sub_content:
                            sk, sv = sub_content.split(":", 1)
                            index += 1
                            sv_str = sv.strip()
                            if sv_str:
                                entry[sk.strip()] = _parse_scalar(sv_str)
                            elif index < len(lines) and lines[index][0] > sub_indent:
                                nested, index = parse_block(index, lines[index][0])
                                entry[sk.strip()] = nested
                            else:
                                entry[sk.strip()] = None
                        else:
                            index += 1
                    result_list.append(entry)
                else:
                    result_list.append(_parse_scalar(item_body))
            return result_list, index

        result_dict: Dict[str, Any] = {}
        while index < len(lines):
            indent, content = lines[index]
            if indent < base_indent:
                break
            if indent > base_indent:
                index += 1
                continue
            if content.startswith("- "):
                break
            if ":" not in content:
                index += 1
                continue
            key, val_part = content.split(":", 1)
            key = key.strip().strip('"').strip("'")
            val_str = val_part.strip()
            index += 1
            if val_str:
                result_dict[key] = _parse_scalar(val_str)
            elif index < len(lines) and lines[index][0] > indent:
                nested, index = parse_block(index, lines[index][0])
                result_dict[key] = nested
            else:
                result_dict[key] = None
        return result_dict, index

    parsed, _ = parse_block(0, lines[0][0])
    if isinstance(parsed, dict):
        return parsed
    return {"items": parsed}


def load_yaml_safe(path: Path) -> Dict[str, Any]:
    """Load a YAML file using PyYAML when installed, or pure-stdlib fallback."""
    text = Path(path).read_text(encoding="utf-8")
    if HAS_YAML and yaml is not None:
        loaded = yaml.safe_load(text)
        if isinstance(loaded, dict):
            return loaded
        if loaded is None:
            return {}
        return {"value": loaded}
    return _parse_yaml_stdlib(text)


def normalize_output_contract(raw_resources: Dict[str, Any]) -> Dict[str, Any]:
    """Extract and normalize output_contract settings from parsed resources.yaml."""
    raw_contract = raw_resources.get("output_contract")
    if not isinstance(raw_contract, dict):
        raw_contract = {}

    allowed_files_raw = raw_contract.get("allowed_files") or []
    if isinstance(allowed_files_raw, str):
        allowed_files_raw = [allowed_files_raw]
    allowed_files = [str(item).replace("\\", "/").lstrip("./") for item in allowed_files_raw if item]

    required_files_raw = raw_contract.get("required_files") or []
    if isinstance(required_files_raw, str):
        required_files_raw = [required_files_raw]
    required_files = [str(item).replace("\\", "/").lstrip("./") for item in required_files_raw if item]

    required_keys_raw = (
        raw_contract.get("required_keys")
        or raw_contract.get("mandatory_keys")
        or raw_contract.get("result_required_keys")
        or []
    )
    if isinstance(required_keys_raw, str):
        required_keys_raw = [required_keys_raw]
    required_keys = [str(item) for item in required_keys_raw if item]

    explicit_mode = str(raw_contract.get("mode", "")).strip().lower()
    if explicit_mode in ("strict", "open"):
        mode = explicit_mode
    elif allowed_files:
        mode = "strict"
    else:
        mode = "open"

    case_id = (
        raw_resources.get("case_id")
        or raw_contract.get("case_id")
        or (raw_resources.get("task", {}) or {}).get("case_id")
        if isinstance(raw_resources.get("task"), dict)
        else (raw_resources.get("case_id") or raw_contract.get("case_id"))
    )
    if case_id is not None:
        case_id = str(case_id).strip() or None

    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "required_files": required_files,
        "required_keys": required_keys,
        "case_id": case_id,
        "raw_contract": raw_contract,
    }


def discover_resources(
    explicit_path: Optional[Path] = None,
    search_roots: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Search canonical and relative paths for resources.yaml without failing."""
    candidates: List[Path] = []
    seen: set = set()

    def add_candidate(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    if explicit_path is not None:
        add_candidate(Path(explicit_path))

    # Always check all 3 canonical Harbor resource locations.
    for canonical in CANONICAL_RESOURCE_PATHS:
        add_candidate(Path(canonical))

    # Also check custom relative directories under provided search roots.
    if search_roots:
        for root in search_roots:
            root_path = Path(root)
            for rel in (
                Path("inbox") / "environment" / "resources.yaml",
                Path("environment") / "resources.yaml",
                Path("resources.yaml"),
            ):
                add_candidate(root_path / rel)

    checked_paths = [str(p) for p in candidates]
    for cand in candidates:
        try:
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                data = load_yaml_safe(cand)
                return {
                    "found": True,
                    "source_path": str(cand.resolve()),
                    "checked_paths": checked_paths,
                    "data": data,
                    "output_contract": normalize_output_contract(data),
                    "yaml_parser": "pyyaml" if HAS_YAML else "stdlib_fallback",
                }
        except Exception as exc:
            return {
                "found": False,
                "source_path": str(cand),
                "checked_paths": checked_paths,
                "data": {},
                "output_contract": normalize_output_contract({}),
                "parse_error": str(exc),
                "yaml_parser": "pyyaml" if HAS_YAML else "stdlib_fallback",
            }

    return {
        "found": False,
        "source_path": None,
        "checked_paths": checked_paths,
        "data": {},
        "output_contract": normalize_output_contract({}),
        "yaml_parser": "pyyaml" if HAS_YAML else "stdlib_fallback",
    }


def _file_matches_allowed(rel_posix: str, allowed_patterns: Sequence[str]) -> bool:
    """Return True if a relative output file path matches any allowed_files pattern."""
    for pattern in allowed_patterns:
        pat = pattern.replace("\\", "/").lstrip("./")
        if rel_posix == pat or fnmatch.fnmatch(rel_posix, pat):
            return True
    return False


def evaluate_output_contract(
    output_dir: Path,
    contract: Dict[str, Any],
    result_payload: Dict[str, Any],
    planned_extra_files: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Evaluate dual-mode output_contract (open vs strict allowed_files) and mandatory keys."""
    mode = str(contract.get("mode", "open"))
    allowed_files: List[str] = list(contract.get("allowed_files") or [])
    required_files: List[str] = list(contract.get("required_files") or [])
    required_keys: List[str] = list(contract.get("required_keys") or [])

    output_root = Path(output_dir).resolve()
    present_files: List[str] = []
    if output_root.exists():
        for entry in sorted(output_root.rglob("*")):
            if entry.is_file() and not entry.name.startswith(".tmp_"):
                rel = entry.relative_to(output_root).as_posix()
                present_files.append(rel)

    if planned_extra_files:
        for planned in planned_extra_files:
            rel_p = str(planned).replace("\\", "/").lstrip("./")
            if rel_p not in present_files:
                present_files.append(rel_p)
    present_files = sorted(set(present_files))

    unexpected_files: List[str] = []
    if mode == "strict" and allowed_files:
        for rel in present_files:
            if not _file_matches_allowed(rel, allowed_files):
                unexpected_files.append(rel)

    missing_files: List[str] = []
    for req in required_files:
        req_norm = req.replace("\\", "/").lstrip("./")
        if not any(
            rel == req_norm or fnmatch.fnmatch(rel, req_norm) for rel in present_files
        ):
            missing_files.append(req_norm)

    mandatory_keys = list(DEFAULT_MANDATORY_RESULT_KEYS)
    for k in required_keys:
        if k not in mandatory_keys:
            mandatory_keys.append(k)

    missing_keys: List[str] = []
    for key in mandatory_keys:
        if key not in result_payload:
            missing_keys.append(key)
        else:
            val = result_payload.get(key)
            if val is None or (isinstance(val, str) and not val.strip()):
                missing_keys.append(key)

    needs_agent_mapping = bool(unexpected_files or missing_files or missing_keys)
    contract_valid = not needs_agent_mapping

    reasons: List[str] = []
    if unexpected_files:
        reasons.append(
            "Strict output_contract disallows files: %s" % ", ".join(unexpected_files)
        )
    if missing_files:
        reasons.append("Required output files missing: %s" % ", ".join(missing_files))
    if missing_keys:
        reasons.append(
            "Mandatory result.json keys missing or empty: %s" % ", ".join(missing_keys)
        )

    return {
        "mode": mode,
        "contract_valid": contract_valid,
        "needs_agent_mapping": needs_agent_mapping,
        "allowed_files": allowed_files,
        "required_files": required_files,
        "required_keys": mandatory_keys,
        "present_files": present_files,
        "unexpected_files": unexpected_files,
        "missing_files": missing_files,
        "missing_keys": missing_keys,
        "reasons": reasons,
    }


def make_warning(
    code: str,
    message: str,
    location: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct a structured non-blocking warning entry for warnings[]."""
    entry: Dict[str, Any] = {
        "code": str(code),
        "severity": "advisory",
        "message": str(message),
    }
    if location is not None:
        entry["location"] = str(location)
    if details is not None:
        entry["details"] = details
    return entry


def finalize_delivery(
    work_dir: Path,
    output_dir: Path,
    resources_path: Optional[Path] = None,
    finalize_values_path: Optional[Path] = None,
    case_id: Optional[str] = None,
    result_filename: str = "result.json",
    search_roots: Optional[Sequence[Path]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Validate Harbor output contract, overlay --finalize-values, and write result.json atomically."""
    raw_work = Path(work_dir)
    raw_out = Path(output_dir)
    if raw_work.is_symlink():
        raise PathSecurityError("Work directory is a symlink: %s" % str(raw_work))
    if raw_out.is_symlink():
        raise PathSecurityError("Output directory is a symlink: %s" % str(raw_out))

    work_root = raw_work.resolve()
    out_root = raw_out.resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    # Reject symlinks anywhere in output tree before writing.
    assert_no_symlink_tree(out_root)
    result_path = ensure_safe_path(out_root / result_filename, out_root, allow_missing=True)

    roots = [work_root, work_root.parent, out_root.parent]
    if search_roots:
        roots.extend([Path(r) for r in search_roots])
    resources_info = discover_resources(explicit_path=resources_path, search_roots=roots)
    contract = resources_info["output_contract"]

    warnings: List[Dict[str, Any]] = []
    errors: List[str] = []

    # Load prior build manifest & audit report from work_dir if available.
    manifest: Dict[str, Any] = {}
    manifest_path = work_root / "build_manifest.json"
    if manifest_path.exists() and manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(
                make_warning("manifest_read_warning", "Could not parse build_manifest.json: %s" % exc)
            )

    audit_report: Dict[str, Any] = {}
    audit_path = work_root / "audit_report.json"
    if audit_path.exists() and audit_path.is_file():
        try:
            audit_report = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(
                make_warning("audit_read_warning", "Could not parse audit_report.json: %s" % exc)
            )

    for src_obj in (manifest, audit_report):
        for w in src_obj.get("warnings") or []:
            if isinstance(w, dict) and w not in warnings:
                warnings.append(w)

    # Load --finalize-values overlay JSON.
    overlay_values: Dict[str, Any] = {}
    if finalize_values_path is not None:
        fv_path = Path(finalize_values_path)
        if fv_path.is_symlink():
            raise PathSecurityError("Refusing symlink for --finalize-values: %s" % str(fv_path))
        if not fv_path.exists():
            errors.append("finalize_values_not_found: %s" % str(fv_path))
        else:
            loaded_fv = json.loads(fv_path.read_text(encoding="utf-8"))
            if not isinstance(loaded_fv, dict):
                errors.append("finalize_values_must_be_json_object")
            else:
                overlay_values = loaded_fv

    # Cross-check case_id across all declared sources; refuse any mismatch.
    observed_case_ids: Dict[str, str] = {}
    if case_id and str(case_id).strip():
        observed_case_ids["cli"] = str(case_id).strip()
    if contract.get("case_id"):
        observed_case_ids["resources_yaml"] = str(contract["case_id"]).strip()
    if manifest.get("case_id"):
        observed_case_ids["build_manifest"] = str(manifest["case_id"]).strip()
    if "case_id" in overlay_values and overlay_values["case_id"] is not None:
        ov_cid = str(overlay_values["case_id"]).strip()
        if ov_cid:
            observed_case_ids["finalize_values"] = ov_cid

    distinct_cids = sorted(set(observed_case_ids.values()))
    resolved_case_id: Optional[str] = distinct_cids[0] if len(distinct_cids) == 1 else None
    if len(distinct_cids) > 1:
        errors.append(
            "case_id_mismatch: conflicting case_id values across sources: %s"
            % json.dumps(observed_case_ids, sort_keys=True)
        )

    # Discover deck and evidence_map paths from manifest or output_dir.
    deck_path = manifest.get("deck_path")
    if not deck_path:
        pptx_candidates = sorted(out_root.glob("*.pptx"))
        if pptx_candidates:
            deck_path = str(pptx_candidates[0].resolve())

    evidence_map_path = manifest.get("evidence_map_path")
    if not evidence_map_path:
        for cand in (out_root / "evidence_map.json", work_root / "evidence_map.json"):
            if cand.exists():
                evidence_map_path = str(cand.resolve())
                break

    # Base delivery payload.
    result_payload: Dict[str, Any] = {
        "skill": "cruise-paper-deck",
        "status": "completed",
        "deck_path": deck_path,
        "evidence_map_path": evidence_map_path,
        "pacing_summary": manifest.get("pacing_summary") or {},
        "audit_summary": audit_report.get("summary") or manifest.get("audit_summary") or {},
        "resources_source": resources_info.get("source_path"),
        "warnings": warnings,
    }
    if resolved_case_id:
        result_payload["case_id"] = resolved_case_id

    # Overlay arbitrary top-level JSON values from --finalize-values.
    requested_status = None
    for k, v in overlay_values.items():
        if k == "status":
            requested_status = v
        elif k == "warnings" and isinstance(v, list):
            for item in v:
                if item not in warnings:
                    warnings.append(item)
        else:
            result_payload[k] = v
    result_payload["warnings"] = warnings

    # Evaluate output contract (including result_filename as planned output).
    rel_result = result_path.relative_to(out_root).as_posix()
    contract_check = evaluate_output_contract(
        output_dir=out_root,
        contract=contract,
        result_payload=result_payload,
        planned_extra_files=[rel_result],
    )

    # Enforce strict refusal when errors exist or contract fails.
    if errors:
        result_payload["status"] = "failed"
        result_payload["contract_valid"] = False
        result_payload["errors"] = errors
        contract_check["contract_valid"] = False
        result_payload["output_contract_check"] = contract_check
        atomic_write_json(result_path, result_payload, allowed_root=out_root)
        return 2, result_payload

    if not contract_check["contract_valid"]:
        result_payload["status"] = "failed"
        result_payload["contract_valid"] = False
        result_payload["errors"] = list(contract_check["reasons"])
        result_payload["output_contract_check"] = contract_check
        atomic_write_json(result_path, result_payload, allowed_root=out_root)
        return 2, result_payload

    # Honor explicit non-completed status if requested, else completed.
    if requested_status is not None and str(requested_status).strip():
        result_payload["status"] = str(requested_status).strip()
    else:
        result_payload["status"] = "completed"

    result_payload["contract_valid"] = True
    result_payload["output_contract_check"] = contract_check

    # Check if audit reported hard errors (such as case_id leak).
    if audit_report.get("hard_failures"):
        result_payload["status"] = "failed"
        result_payload["contract_valid"] = False
        result_payload["errors"] = list(audit_report["hard_failures"])
        atomic_write_json(result_path, result_payload, allowed_root=out_root)
        return 2, result_payload

    atomic_write_json(result_path, result_payload, allowed_root=out_root)
    return 0, result_payload
