import sys; sys.dont_write_bytecode = True
"""Dual-mode output contract, atomic staging, security guards, and temp-dir helper."""

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple, Union


class ContractSecurityError(ValueError):
    """Raised when a symlink or path-escape violation is detected."""


class ContractValidationError(ValueError):
    """Raised when finalize values or mandatory contract requirements fail."""


STANDARD_RESULT_KEYS: Set[str] = {
    "case_id",
    "status",
    "scenario",
    "target_language",
    "figure",
    "figure_path",
    "labels_check",
    "labels_check_path",
    "all_verified",
    "visual_verified",
    "total_labels",
    "verified_count",
    "warnings",
    "pixel_guard",
    "output_files",
    "output_contract_check",
    "fields",
    "report",
    "artifacts",
    "sources",
    "uncertainty",
    "change_record",
    "artifact_sha256",
}

PROTECTED_OVERLAY_KEYS: Set[str] = {
    "status",
    "contract_valid",
    "output_contract_check",
    "file_mapping",
    "file_mappings",
    "manifest_filename",
    "output_contract",
    "hard_blockers",
    "values",
    "sources",
    "change_record",
    "artifact_sha256",
}


def stream_sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest using streaming 64KB chunks."""
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan_input_sources(input_dir: Optional[Path]) -> Dict[str, str]:
    """Scan input_dir for regular non-symlink files and return {rel_posix: sha256}."""
    sources: Dict[str, str] = {}
    if input_dir is None or not input_dir.exists() or not input_dir.is_dir() or input_dir.is_symlink():
        return sources
    root_res = input_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(str(root_res), followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d != "__pycache__" and not os.path.islink(str(Path(dirpath) / d))
        )
        for fname in sorted(filenames):
            if fname.startswith(".tmp_"):
                continue
            fp = Path(dirpath) / fname
            if os.path.islink(str(fp)) or not fp.is_file():
                continue
            rel = fp.resolve().relative_to(root_res).as_posix()
            sources[rel] = stream_sha256_file(fp)
    return sources

CONTRACT_META_KEYS: Set[str] = {
    "allowed_files",
    "required_files",
    "files",
    "fields",
    "required_fields",
    "report",
    "artifacts",
    "mode",
    "description",
    "version",
}


@contextlib.contextmanager
def managed_temp_dir(prefix: str = "reef_label_") -> Iterator[Path]:
    """Create and deterministically remove a uniquely named temp directory."""
    base = Path(tempfile.gettempdir()).resolve()
    tmp_dir = base / (prefix + secrets.token_hex(6))
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


def _has_symlink_component(path: Path, stop_at: Optional[Path] = None) -> bool:
    """Return True if path or any ancestor down to stop_at is a symlink."""
    cur = path
    stop_resolved = stop_at.resolve() if stop_at is not None else None
    visited: Set[str] = set()
    while True:
        key = str(cur)
        if key in visited:
            break
        visited.add(key)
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
                pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def ensure_safe_path(target: Path, boundary: Path, allow_missing: bool = True) -> Path:
    """Verify target contains no symlinks and stays strictly within boundary."""
    if boundary.is_symlink():
        raise ContractSecurityError("Boundary directory must not be a symlink: " + str(boundary))
    boundary_resolved = boundary.resolve()
    raw_str = str(target)
    if "\x00" in raw_str:
        raise ContractSecurityError("Null byte detected in target path.")
    candidate = target if target.is_absolute() else (boundary_resolved / target)
    if _has_symlink_component(candidate, stop_at=boundary_resolved):
        raise ContractSecurityError("Symlink component rejected: " + str(candidate))
    resolved = candidate.resolve()
    try:
        resolved.relative_to(boundary_resolved)
    except ValueError:
        raise ContractSecurityError(
            "Path escape rejected: {} escapes {}".format(str(candidate), str(boundary_resolved))
        )
    if not allow_missing and not resolved.exists():
        raise ContractSecurityError("Required path does not exist: " + str(resolved))
    return resolved


def ensure_safe_relative_name(rel_name: str, boundary: Path) -> str:
    """Validate a contract-declared relative filename against escape and symlinks."""
    cleaned = str(rel_name).strip().replace("\\", "/")
    if not cleaned:
        raise ContractSecurityError("Empty relative path in contract.")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ContractSecurityError("Absolute path rejected in contract: " + cleaned)
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ContractSecurityError("Parent traversal rejected in contract: " + cleaned)
    rel_clean = "/".join(parts)
    ensure_safe_path(boundary / rel_clean, boundary, allow_missing=True)
    return rel_clean


def check_directory_symlinks(directory: Path) -> None:
    """Reject if directory itself or immediate staged entries are symlinks."""
    if directory.is_symlink():
        raise ContractSecurityError("Directory must not be a symlink: " + str(directory))
    if directory.exists():
        for entry in directory.iterdir():
            if entry.is_symlink():
                raise ContractSecurityError("Symlink inside output directory rejected: " + str(entry))


def atomic_write_bytes(target: Path, data: bytes, boundary: Path) -> Path:
    """Atomically write bytes inside boundary via sibling temp file + os.replace."""
    safe_target = ensure_safe_path(target, boundary, allow_missing=True)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    if safe_target.parent.is_symlink():
        raise ContractSecurityError("Parent directory must not be a symlink: " + str(safe_target.parent))
    if safe_target.exists() and safe_target.is_symlink():
        raise ContractSecurityError("Target file must not be a symlink: " + str(safe_target))
    tmp_name = ".{}.tmp.{}".format(safe_target.name, secrets.token_hex(6))
    tmp_path = safe_target.parent / tmp_name
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(safe_target))
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return safe_target


def atomic_write_text(target: Path, text: str, boundary: Path) -> Path:
    """Atomically write UTF-8 LF text inside boundary via temp file + os.replace."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return atomic_write_bytes(target, normalized.encode("utf-8"), boundary)


def atomic_write_json(target: Path, payload: Any, boundary: Path) -> Path:
    """Atomically write formatted UTF-8 LF JSON inside boundary."""
    rendered = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    return atomic_write_text(target, rendered, boundary)


def atomic_copy_file(src: Path, dst: Path, boundary: Path) -> Path:
    """Atomically copy src bytes to dst inside boundary using os.replace."""
    if src.is_symlink():
        raise ContractSecurityError("Source file must not be a symlink: " + str(src))
    if not src.exists() or not src.is_file():
        raise FileNotFoundError("Source file not found: " + str(src))
    data = src.read_bytes()
    return atomic_write_bytes(dst, data, boundary)


def _extract_path_value(entry: Any) -> Optional[str]:
    """Extract a filename/path string from a nested contract entry."""
    if isinstance(entry, str) and entry.strip():
        return entry.strip()
    if isinstance(entry, dict):
        for k in ("value", "path", "filename", "file", "default"):
            val = entry.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _is_path_entry(key: str, entry: Any) -> bool:
    """Return True if a contract entry declares a file path deliverable."""
    if key in ("figure", "labels_check", "result"):
        return True
    if isinstance(entry, dict) and str(entry.get("type", "")).lower() in ("path", "file", "artifact"):
        return True
    return False


def parse_output_contract(
    raw_contract: Optional[Dict[str, Any]],
    is_svg: bool = False,
) -> Dict[str, Any]:
    """Parse native nested or flat output_contract into a normalized descriptor."""
    contract = raw_contract if isinstance(raw_contract, dict) else {}
    raw_allowed = contract.get("allowed_files")
    allowed_files: List[str] = []
    if isinstance(raw_allowed, list):
        for item in raw_allowed:
            if isinstance(item, str) and item.strip():
                allowed_files.append(item.strip().replace("\\", "/"))

    mode = "strict" if len(allowed_files) > 0 else "open"

    default_figure = "figure.svg" if is_svg else "figure.png"
    figure_entry = contract.get("figure")
    labels_entry = contract.get("labels_check")
    result_entry = contract.get("result")

    figure_name = _extract_path_value(figure_entry) or default_figure
    if is_svg and figure_entry is None:
        figure_name = "figure.svg"

    labels_check_name = _extract_path_value(labels_entry) or "labels_check.json"
    result_name = _extract_path_value(result_entry) or "result.json"

    has_named_figure_and_check = (figure_entry is not None) or (labels_entry is not None)

    path_specs: Dict[str, Dict[str, Any]] = {
        "figure": {
            "type": "path",
            "required": bool(figure_entry.get("required", True)) if isinstance(figure_entry, dict) else True,
            "value": figure_name,
        },
        "labels_check": {
            "type": "path",
            "required": bool(labels_entry.get("required", True)) if isinstance(labels_entry, dict) else True,
            "value": labels_check_name,
        },
        "result": {
            "type": "path",
            "required": bool(result_entry.get("required", False)) if isinstance(result_entry, dict) else False,
            "value": result_name,
        },
    }

    custom_fields: Dict[str, Dict[str, Any]] = {}
    extra_path_artifacts: Dict[str, Dict[str, Any]] = {}

    # 1. Inspect nested `fields` dictionary if present
    fields_section = contract.get("fields")
    if isinstance(fields_section, dict):
        for fname, fspec in fields_section.items():
            if isinstance(fspec, dict):
                custom_fields[str(fname)] = {
                    "type": str(fspec.get("type", "any")),
                    "required": bool(fspec.get("required", True)),
                    "source": "fields",
                }
            else:
                custom_fields[str(fname)] = {
                    "type": "any",
                    "required": True,
                    "default": fspec,
                    "source": "fields",
                }
    elif isinstance(fields_section, list):
        for fname in fields_section:
            if isinstance(fname, str) and fname.strip():
                custom_fields[fname.strip()] = {
                    "type": "any",
                    "required": True,
                    "source": "fields",
                }

    # 2. Inspect `required_fields` list if present
    req_fields = contract.get("required_fields")
    if isinstance(req_fields, list):
        for fname in req_fields:
            if isinstance(fname, str) and fname.strip():
                key = fname.strip()
                if key not in custom_fields:
                    custom_fields[key] = {"type": "any", "required": True, "source": "required_fields"}
                else:
                    custom_fields[key]["required"] = True

    # 3. Inspect top-level custom keys directly in output_contract
    for key, entry in contract.items():
        if key in CONTRACT_META_KEYS or key in ("figure", "labels_check", "result"):
            continue
        if _is_path_entry(key, entry):
            val = _extract_path_value(entry)
            extra_path_artifacts[key] = {
                "type": "path",
                "required": bool(entry.get("required", True)) if isinstance(entry, dict) else True,
                "value": val or key,
            }
        else:
            if isinstance(entry, dict):
                custom_fields[key] = {
                    "type": str(entry.get("type", "any")),
                    "required": bool(entry.get("required", True)),
                    "source": "top_level",
                }
            else:
                custom_fields[key] = {
                    "type": "any",
                    "required": True,
                    "source": "top_level",
                }

    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "figure_filename": figure_name,
        "labels_check_filename": labels_check_name,
        "result_filename": result_name,
        "named_clean_delivery": has_named_figure_and_check or (mode == "strict"),
        "path_specs": path_specs,
        "extra_path_artifacts": extra_path_artifacts,
        "custom_fields": custom_fields,
        "has_fields_section": "fields" in contract,
        "has_report_section": "report" in contract,
        "has_artifacts_section": "artifacts" in contract,
        "raw_report_spec": contract.get("report"),
        "raw_artifacts_spec": contract.get("artifacts"),
        "raw_contract": contract,
    }


def load_finalize_values(
    values_path: Path,
    expected_case_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Load and validate --finalize-values JSON overlay (supports both flat and nested 'values' dict)."""
    if values_path.is_symlink():
        raise ContractSecurityError("Finalize values file must not be a symlink: " + str(values_path))
    if not values_path.exists():
        raise ContractValidationError("Finalize values file not found: " + str(values_path))
    try:
        parsed = json.loads(values_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ContractValidationError("Invalid JSON in finalize values file: " + str(exc))
    if not isinstance(parsed, dict):
        raise ContractValidationError("Finalize values JSON must be a top-level object.")
    supplied_case_id = parsed.get("case_id")
    if supplied_case_id is None and isinstance(parsed.get("values"), dict):
        supplied_case_id = parsed["values"].get("case_id")
    if (
        expected_case_id is not None
        and str(expected_case_id).strip() != ""
        and supplied_case_id is not None
        and str(supplied_case_id).strip() != ""
        and str(supplied_case_id).strip() != str(expected_case_id).strip()
    ):
        raise ContractValidationError(
            "CASE_ID_MISMATCH: finalize-values case_id '{}' does not match expected '{}'".format(
                str(supplied_case_id), str(expected_case_id)
            )
        )
    flattened: Dict[str, Any] = {}
    nested = parsed.get("values")
    if isinstance(nested, dict):
        for k, v in nested.items():
            if k not in PROTECTED_OVERLAY_KEYS:
                flattened[k] = v
    for k, v in parsed.items():
        if k not in PROTECTED_OVERLAY_KEYS:
            flattened[k] = v
    return flattened


def evaluate_contract_mapping(
    parsed_contract: Dict[str, Any],
    result_payload: Dict[str, Any],
    overlay_values: Optional[Dict[str, Any]],
    released_files: Sequence[str],
    diverted_files: Sequence[str],
) -> Dict[str, Any]:
    """Evaluate dual-mode contract completeness and unmapped custom keys."""
    overlay = overlay_values if isinstance(overlay_values, dict) else {}
    needs_agent_mapping: List[str] = []
    missing_mandatory_keys: List[str] = []
    mapped_standard_keys: List[str] = []
    mapped_custom_keys: List[str] = []

    custom_fields = parsed_contract.get("custom_fields", {})
    for key in sorted(custom_fields.keys()):
        spec = custom_fields[key]
        required = bool(spec.get("required", True))
        if key in STANDARD_RESULT_KEYS and key in result_payload:
            mapped_standard_keys.append(key)
        elif key in overlay:
            mapped_custom_keys.append(key)
        else:
            needs_agent_mapping.append(key)
            if required:
                missing_mandatory_keys.append(key)

    # Verify required path deliverables are present among released files
    released_set = set(released_files)
    missing_mandatory_files: List[str] = []
    for role, pspec in parsed_contract.get("path_specs", {}).items():
        if bool(pspec.get("required", False)):
            fname = str(pspec.get("value", ""))
            if parsed_contract.get("mode") == "strict":
                allowed_set = set(parsed_contract.get("allowed_files", []))
                if fname in allowed_set and fname not in released_set:
                    missing_mandatory_files.append(fname)
            else:
                if fname and fname not in released_set:
                    missing_mandatory_files.append(fname)

    for key, pspec in parsed_contract.get("extra_path_artifacts", {}).items():
        if bool(pspec.get("required", False)):
            fname = str(pspec.get("value", ""))
            if fname not in released_set and key not in overlay:
                needs_agent_mapping.append(key)
                missing_mandatory_keys.append(key)

    needs_agent_mapping = sorted(set(needs_agent_mapping))
    missing_mandatory_keys = sorted(set(missing_mandatory_keys))
    missing_mandatory_files = sorted(set(missing_mandatory_files))

    contract_valid = (
        len(needs_agent_mapping) == 0
        and len(missing_mandatory_keys) == 0
        and len(missing_mandatory_files) == 0
    )

    return {
        "mode": parsed_contract.get("mode", "open"),
        "contract_valid": contract_valid,
        "needs_agent_mapping": needs_agent_mapping,
        "missing_mandatory_keys": missing_mandatory_keys,
        "missing_mandatory_files": missing_mandatory_files,
        "mapped_standard_keys": sorted(set(mapped_standard_keys)),
        "mapped_custom_keys": sorted(set(mapped_custom_keys)),
        "allowed_files": list(parsed_contract.get("allowed_files", [])),
        "released_files": list(released_files),
        "diverted_to_work": list(diverted_files),
    }


def stage_deliverables(
    deliverables: Dict[str, Union[bytes, Path]],
    output_dir: Path,
    work_dir: Path,
    parsed_contract: Dict[str, Any],
) -> Tuple[List[str], List[str]]:
    """Stage deliverables atomically respecting open vs strict allowlist contract.

    In strict allowlist mode, ONLY files explicitly listed in allowed_files are
    released to output_dir; all others are diverted to work_dir/diverted_output/.
    In open mode, all requested deliverables are released atomically to output_dir.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    check_directory_symlinks(output_dir)
    check_directory_symlinks(work_dir)

    mode = parsed_contract.get("mode", "open")
    allowed_set: Set[str] = set()
    if mode == "strict":
        for rel in parsed_contract.get("allowed_files", []):
            allowed_set.add(ensure_safe_relative_name(rel, output_dir))

    divert_root = work_dir / "diverted_output"
    released: List[str] = []
    diverted: List[str] = []

    for raw_rel, payload in deliverables.items():
        rel_name = ensure_safe_relative_name(raw_rel, output_dir)
        should_release = (mode == "open") or (rel_name in allowed_set)
        if should_release:
            dst = output_dir / rel_name
            if isinstance(payload, Path):
                atomic_copy_file(payload, dst, output_dir)
            else:
                atomic_write_bytes(dst, payload, output_dir)
            released.append(rel_name)
        else:
            divert_root.mkdir(parents=True, exist_ok=True)
            dst = divert_root / rel_name
            if isinstance(payload, Path):
                atomic_copy_file(payload, dst, work_dir)
            else:
                atomic_write_bytes(dst, payload, work_dir)
            diverted.append(rel_name)

    return released, diverted
