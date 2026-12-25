import sys; sys.dont_write_bytecode = True
"""Harbor contract convergence, path security, and workspace discovery utilities."""

import json
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

try:
    import yaml as _yaml  # type: ignore
except ImportError:
    _yaml = None

STANDARD_RESOURCES_PATHS = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)

MANDATORY_COMPLETED_KEYS = (
    "case_id",
    "status",
    "output_pptx",
    "audit_passed",
)


class PathSecurityError(ValueError):
    """Raised when a path escapes its root or traverses a symbolic link."""


class ContractError(ValueError):
    """Raised when Harbor output contract or finalize validation fails."""


def make_temp_dir(prefix: str = "bathymetry_fit_") -> Path:
    """Create a unique temporary directory using gettempdir and a random hex suffix."""
    clean_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", prefix)
    root = Path(tempfile.gettempdir()).resolve()
    candidate = root / (clean_prefix + secrets.token_hex(6))
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def cleanup_temp_dir(path: Optional[Union[str, Path]]) -> None:
    """Best-effort recursive cleanup of a temporary directory."""
    if path is None:
        return
    shutil.rmtree(str(path), ignore_errors=True)


def _check_no_symlink_components(path: Path) -> None:
    """Reject paths where the target itself or any existing ancestor is a symlink."""
    raw = Path(os.path.abspath(str(path)))
    current = raw
    checked = set()
    while True:
        key = str(current)
        if key in checked:
            break
        checked.add(key)
        if os.path.islink(key):
            raise PathSecurityError("Symlink rejected in path: %s" % key)
        parent = current.parent
        if parent == current:
            break
        current = parent


def validate_safe_path(
    target: Union[str, Path],
    base_dir: Optional[Union[str, Path]] = None,
    allow_missing: bool = True,
) -> Path:
    """Validate that a path has no symlinks and does not escape base_dir when provided."""
    raw_str = str(target)
    if "\x00" in raw_str:
        raise PathSecurityError("Null byte rejected in path")
    raw_path = Path(raw_str)
    if base_dir is not None and not raw_path.is_absolute():
        candidate = Path(base_dir) / raw_path
    else:
        candidate = raw_path

    if os.path.islink(str(candidate)):
        raise PathSecurityError("Symlink target rejected: %s" % candidate)
    _check_no_symlink_components(candidate)

    resolved = candidate.resolve()
    if base_dir is not None:
        base_resolved = Path(base_dir).resolve()
        _check_no_symlink_components(base_resolved)
        try:
            resolved.relative_to(base_resolved)
        except ValueError:
            raise PathSecurityError(
                "Path escape rejected: %s is outside %s" % (resolved, base_resolved)
            )
    if not allow_missing and not resolved.exists():
        raise FileNotFoundError("Required path not found: %s" % resolved)
    return resolved


def atomic_write_bytes(
    dest: Union[str, Path],
    data: bytes,
    base_dir: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write bytes to dest using a sibling temporary file and os.replace."""
    resolved = validate_safe_path(dest, base_dir=base_dir, allow_missing=True)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = resolved.parent / (".%s.%s.tmp" % (resolved.name, secrets.token_hex(6)))
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(resolved))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return resolved


def atomic_write_text(
    dest: Union[str, Path],
    text: str,
    base_dir: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write UTF-8 no-BOM LF text to dest."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return atomic_write_bytes(dest, normalized.encode("utf-8"), base_dir=base_dir)


def atomic_write_json(
    dest: Union[str, Path],
    payload: Any,
    base_dir: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write deterministic formatted JSON (UTF-8, LF)."""
    rendered = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    return atomic_write_text(dest, rendered, base_dir=base_dir)


def _parse_scalar_yaml(token: str) -> Any:
    """Parse a scalar YAML value in pure stdlib fallback mode."""
    val = token.strip()
    if not val or val in ("null", "Null", "NULL", "~"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar_yaml(part) for part in inner.split(",")]
    if re.match(r"^-?\d+$", val):
        return int(val)
    if re.match(r"^-?\d+\.\d+$", val):
        return float(val)
    return val


def parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Parse YAML using PyYAML if available, else a pure-stdlib indentation parser."""
    if _yaml is not None:
        loaded = _yaml.safe_load(text)
        if isinstance(loaded, dict):
            return loaded
        return {"items": loaded} if loaded is not None else {}

    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Any]] = [(-1, root)]
    lines = text.replace("\r\n", "\n").split("\n")
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        idx += 1
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]

        if stripped.startswith("- "):
            item_str = stripped[2:].strip()
            if isinstance(container, list):
                if ":" in item_str and not item_str.startswith(('"', "'")):
                    k, v = item_str.split(":", 1)
                    obj: Dict[str, Any] = {k.strip(): _parse_scalar_yaml(v)}
                    container.append(obj)
                    stack.append((indent + 1, obj))
                else:
                    container.append(_parse_scalar_yaml(item_str))
            continue

        if ":" in stripped:
            key, rest = stripped.split(":", 1)
            key = key.strip().strip('"').strip("'")
            val_str = rest.strip()
            if "#" in val_str and not val_str.startswith(('"', "'")):
                val_str = val_str.split("#", 1)[0].strip()
            if val_str == "":
                next_is_list = False
                for look_idx in range(idx, len(lines)):
                    nxt = lines[look_idx].strip()
                    if not nxt or nxt.startswith("#"):
                        continue
                    next_is_list = nxt.startswith("- ")
                    break
                new_node: Any = [] if next_is_list else {}
                if isinstance(container, dict):
                    container[key] = new_node
                    stack.append((indent, new_node))
            else:
                if isinstance(container, dict):
                    container[key] = _parse_scalar_yaml(val_str)
    return root


def load_json_safe(
    path: Union[str, Path], base_dir: Optional[Union[str, Path]] = None
) -> Dict[str, Any]:
    """Read and parse a JSON object after symlink/path-escape validation."""
    resolved = validate_safe_path(path, base_dir=base_dir, allow_missing=False)
    with open(str(resolved), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ContractError("Expected JSON object in %s" % resolved)
    return data


def discover_resources_yaml(
    workspace_dir: Optional[Union[str, Path]] = None,
    input_dir: Optional[Union[str, Path]] = None,
    explicit_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Probe all 3 standard resources.yaml locations plus workspace/custom paths."""
    candidates: List[Tuple[str, Path]] = []
    if explicit_path is not None:
        candidates.append(("explicit", Path(explicit_path)))

    for label in STANDARD_RESOURCES_PATHS:
        if label.startswith("/"):
            candidates.append((label, Path(label)))
        else:
            candidates.append((label, Path(label)))
            if workspace_dir is not None:
                candidates.append(
                    ("workspace:" + label, Path(workspace_dir) / label)
                )
            if input_dir is not None:
                candidates.append(("input:" + label, Path(input_dir) / label))

    if workspace_dir is not None:
        ws = Path(workspace_dir)
        for rel in ("environment/resources.yaml", "resources.yaml"):
            candidates.append(("workspace:" + rel, ws / rel))
    if input_dir is not None:
        inp = Path(input_dir)
        for rel in ("environment/resources.yaml", "resources.yaml"):
            candidates.append(("input:" + rel, inp / rel))

    probed: List[Dict[str, Any]] = []
    found_path: Optional[str] = None
    parsed_data: Dict[str, Any] = {}
    seen_paths = set()

    for label, cand in candidates:
        cand_key = os.path.abspath(str(cand))
        exists = False
        is_link = os.path.islink(str(cand))
        if not is_link and cand.is_file():
            exists = True
        probed.append(
            {
                "label": label,
                "path": str(cand),
                "exists": exists,
                "symlink": is_link,
            }
        )
        if exists and found_path is None and cand_key not in seen_paths:
            seen_paths.add(cand_key)
            try:
                resolved = validate_safe_path(cand, allow_missing=False)
                raw = resolved.read_text(encoding="utf-8")
                parsed_data = parse_simple_yaml(raw)
                found_path = str(resolved)
            except (OSError, PathSecurityError, ValueError):
                pass

    return {
        "found": found_path is not None,
        "path": found_path,
        "probed_paths": probed,
        "data": parsed_data,
        "yaml_parser": "pyyaml" if _yaml is not None else "stdlib_fallback",
    }


def discover_workspace_context(
    workspace_dir: Optional[Union[str, Path]] = None,
    input_dir: Optional[Union[str, Path]] = None,
    case_json_path: Optional[Union[str, Path]] = None,
    task_md_path: Optional[Union[str, Path]] = None,
    resources_yaml_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Discover case.json, task.md, and resources.yaml safely without mutating inputs."""
    warnings: List[str] = []
    roots: List[Path] = []
    for candidate_root in (input_dir, workspace_dir):
        if candidate_root is not None:
            p = Path(candidate_root)
            if p.exists() and not os.path.islink(str(p)):
                roots.append(p.resolve())

    def _find_file(
        explicit: Optional[Union[str, Path]], names: Sequence[str]
    ) -> Optional[Path]:
        if explicit is not None:
            p = Path(explicit)
            if p.is_file() and not os.path.islink(str(p)):
                return validate_safe_path(p, allow_missing=False)
            warnings.append("Explicit context file missing: %s" % explicit)
            return None
        for root in roots:
            for name in names:
                cand = root / name
                if cand.is_file() and not os.path.islink(str(cand)):
                    try:
                        return validate_safe_path(cand, base_dir=root, allow_missing=False)
                    except PathSecurityError:
                        warnings.append("Rejected unsafe context path: %s" % cand)
        return None

    case_file = _find_file(case_json_path, ("case.json", "inbox/case.json"))
    task_file = _find_file(task_md_path, ("task.md", "inbox/task.md"))

    case_data: Dict[str, Any] = {}
    if case_file is not None:
        try:
            case_data = load_json_safe(case_file)
        except (OSError, ValueError, ContractError) as exc:
            warnings.append("Failed reading case.json: %s" % exc)
    else:
        warnings.append("case.json not found in workspace/input context")

    task_text = ""
    if task_file is not None:
        try:
            task_text = task_file.read_text(encoding="utf-8")
        except OSError as exc:
            warnings.append("Failed reading task.md: %s" % exc)
    else:
        warnings.append("task.md not found in workspace/input context")

    resources_info = discover_resources_yaml(
        workspace_dir=workspace_dir,
        input_dir=input_dir,
        explicit_path=resources_yaml_path,
    )
    if not resources_info["found"]:
        warnings.append(
            "resources.yaml not found across standard paths (%s)"
            % ", ".join(STANDARD_RESOURCES_PATHS)
        )

    footer_requested = _detect_footer_request(task_text, case_data)

    return {
        "case_json_path": str(case_file) if case_file else None,
        "case_data": case_data,
        "case_id": case_data.get("case_id") if isinstance(case_data, dict) else None,
        "task_md_path": str(task_file) if task_file else None,
        "task_excerpt": task_text[:1200],
        "task_text": task_text,
        "resources": resources_info,
        "output_contract": _extract_output_contract(case_data, resources_info["data"]),
        "footer_requested": footer_requested,
        "warnings": warnings,
    }


def _detect_footer_request(task_text: str, case_data: Dict[str, Any]) -> bool:
    """Detect whether task.md or case.json explicitly asks for slide footers."""
    if isinstance(case_data, dict):
        if case_data.get("footer_requested") is True:
            return True
        footer_cfg = case_data.get("footer")
        if isinstance(footer_cfg, dict) and footer_cfg.get("enabled") is True:
            return True
    if task_text:
        lowered = task_text.lower()
        negative_patterns = (
            "no footer",
            "without footer",
            "omit footer",
            "do not fill footer",
            "do not add footer",
            "remove empty footer",
        )
        if any(pat in lowered for pat in negative_patterns):
            return False
        positive_patterns = (
            "add footer",
            "include footer",
            "fill footer",
            "populate footer",
            "footer text:",
            "slide footer:",
        )
        if any(pat in lowered for pat in positive_patterns):
            return True
    return False


def _extract_output_contract(
    case_data: Dict[str, Any], resources_data: Dict[str, Any]
) -> Dict[str, Any]:
    """Extract dual-mode output_contract definition from case.json or resources.yaml."""
    contract: Dict[str, Any] = {}
    if isinstance(resources_data, dict) and isinstance(
        resources_data.get("output_contract"), dict
    ):
        contract.update(resources_data["output_contract"])
    if isinstance(case_data, dict) and isinstance(
        case_data.get("output_contract"), dict
    ):
        contract.update(case_data["output_contract"])

    allowed_files = contract.get("allowed_files")
    if isinstance(allowed_files, list) and len(allowed_files) > 0:
        mode = "strict"
        normalized_allowed = [str(item).replace("\\", "/") for item in allowed_files]
    else:
        mode = str(contract.get("mode", "open")).lower()
        if mode not in ("open", "strict"):
            mode = "open"
        normalized_allowed = []

    required_keys = contract.get("required_keys")
    if not isinstance(required_keys, list):
        required_keys = list(MANDATORY_COMPLETED_KEYS)
    else:
        required_keys = [str(k) for k in required_keys]
        for mk in MANDATORY_COMPLETED_KEYS:
            if mk not in required_keys:
                required_keys.append(mk)

    return {
        "mode": mode,
        "allowed_files": normalized_allowed,
        "required_keys": required_keys,
        "strict_case_id": bool(contract.get("strict_case_id", True)),
    }


def _normalize_rel_or_name(path_str: str, base_dir: Optional[Path] = None) -> List[str]:
    """Return normalized comparison forms for an output path."""
    norm = path_str.replace("\\", "/")
    forms = [norm]
    p = Path(path_str)
    forms.append(p.name)
    if base_dir is not None:
        try:
            rel = p.resolve().relative_to(base_dir.resolve())
            forms.append(str(rel).replace("\\", "/"))
        except (ValueError, OSError):
            pass
    return forms


def evaluate_output_contract(
    emitted_outputs: Sequence[str],
    output_contract: Dict[str, Any],
    base_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Evaluate dual-mode open vs strict allowed_files output contract."""
    mode = str(output_contract.get("mode", "open")).lower()
    allowed = [
        str(x).replace("\\", "/")
        for x in output_contract.get("allowed_files", [])
        if str(x).strip()
    ]
    base_path = Path(base_dir).resolve() if base_dir is not None else None

    if mode != "strict" and not allowed:
        return {
            "mode": "open",
            "allowed_files": [],
            "emitted_outputs": [str(x).replace("\\", "/") for x in emitted_outputs],
            "unmapped_outputs": [],
            "missing_allowed_files": [],
            "needs_agent_mapping": False,
            "contract_valid": True,
        }

    unmapped: List[str] = []
    matched_allowed = set()
    for out_path in emitted_outputs:
        forms = _normalize_rel_or_name(str(out_path), base_dir=base_path)
        matched = False
        for allow_entry in allowed:
            allow_clean = allow_entry.lstrip("./")
            for form in forms:
                form_clean = form.lstrip("./")
                if form_clean == allow_clean or form_clean.endswith("/" + allow_clean):
                    matched = True
                    matched_allowed.add(allow_entry)
                    break
            if matched:
                break
        if not matched:
            unmapped.append(str(out_path).replace("\\", "/"))

    missing_allowed = [a for a in allowed if a not in matched_allowed]
    needs_mapping = bool(unmapped) or (len(emitted_outputs) == 0 and bool(allowed))
    contract_valid = (not needs_mapping) and (len(missing_allowed) == 0)

    return {
        "mode": "strict",
        "allowed_files": allowed,
        "emitted_outputs": [str(x).replace("\\", "/") for x in emitted_outputs],
        "unmapped_outputs": unmapped,
        "missing_allowed_files": missing_allowed,
        "needs_agent_mapping": needs_mapping,
        "contract_valid": contract_valid,
    }


def finalize_contract(
    finalize_values_path: Union[str, Path],
    work_dir: Union[str, Path],
    case_data: Optional[Dict[str, Any]] = None,
    output_contract: Optional[Dict[str, Any]] = None,
    audit_report: Optional[Dict[str, Any]] = None,
    out_report_path: Optional[Union[str, Path]] = None,
    strict_base_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Validate --finalize-values, enforce Harbor contract rules, and emit idempotent report."""
    work_resolved = validate_safe_path(work_dir, allow_missing=True)
    work_resolved.mkdir(parents=True, exist_ok=True)

    values = load_json_safe(finalize_values_path)
    case_obj = case_data if isinstance(case_data, dict) else {}
    contract_cfg = (
        output_contract
        if isinstance(output_contract, dict)
        else _extract_output_contract(case_obj, {})
    )

    errors: List[str] = []
    warnings: List[str] = []

    expected_case_id = case_obj.get("case_id")
    provided_case_id = values.get("case_id")
    if expected_case_id is not None:
        if provided_case_id is None or str(provided_case_id) != str(expected_case_id):
            errors.append(
                "case_id mismatch: expected %r from case.json, got %r"
                % (expected_case_id, provided_case_id)
            )

    claimed_status = str(values.get("status", "")).strip().lower()
    required_keys = list(contract_cfg.get("required_keys", MANDATORY_COMPLETED_KEYS))
    if claimed_status == "completed":
        missing_keys = [
            key
            for key in required_keys
            if key not in values or values.get(key) in (None, "")
        ]
        if missing_keys:
            errors.append(
                "Missing mandatory keys for completed status: %s"
                % ", ".join(missing_keys)
            )

    emitted: List[str] = []
    if values.get("output_pptx"):
        out_pptx = str(values["output_pptx"])
        try:
            resolved_out = validate_safe_path(
                out_pptx, base_dir=strict_base_dir, allow_missing=False
            )
            emitted.append(str(resolved_out))
        except (PathSecurityError, FileNotFoundError) as exc:
            errors.append("Invalid output_pptx: %s" % exc)
    extra_outputs = values.get("delivered_files")
    if isinstance(extra_outputs, list):
        for item in extra_outputs:
            try:
                resolved_item = validate_safe_path(
                    str(item), base_dir=strict_base_dir, allow_missing=False
                )
                if str(resolved_item) not in emitted:
                    emitted.append(str(resolved_item))
            except (PathSecurityError, FileNotFoundError) as exc:
                errors.append("Invalid delivered file %s: %s" % (item, exc))

    contract_check = evaluate_output_contract(
        emitted_outputs=emitted,
        output_contract=contract_cfg,
        base_dir=strict_base_dir,
    )
    if claimed_status == "completed" and not contract_check["contract_valid"]:
        errors.append(
            "Output contract violation (mode=%s, needs_agent_mapping=%s, unmapped=%s, missing=%s)"
            % (
                contract_check["mode"],
                contract_check["needs_agent_mapping"],
                contract_check["unmapped_outputs"],
                contract_check["missing_allowed_files"],
            )
        )

    audit_passed = values.get("audit_passed")
    if audit_report is not None:
        report_passed = bool(audit_report.get("passed", False))
        audit_warnings = audit_report.get("warnings", [])
        if isinstance(audit_warnings, list):
            for w in audit_warnings:
                if str(w) not in warnings:
                    warnings.append(str(w))
        if claimed_status == "completed" and not report_passed:
            errors.append(
                "Cannot finalize as completed when OOXML audit failed (%d violations)"
                % len(audit_report.get("violations", []))
            )
        audit_passed = report_passed
    elif claimed_status == "completed" and audit_passed is not True:
        errors.append("Cannot finalize as completed without audit_passed=true")

    user_warnings = values.get("warnings", [])
    if isinstance(user_warnings, list):
        for w in user_warnings:
            if str(w) not in warnings:
                warnings.append(str(w))

    converged = len(errors) == 0
    final_status = claimed_status if converged else "rejected"

    report: Dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": provided_case_id,
        "status": final_status,
        "converged": converged,
        "audit_passed": bool(audit_passed) if audit_passed is not None else False,
        "output_pptx": values.get("output_pptx"),
        "output_contract_check": contract_check,
        "errors": errors,
        "warnings": warnings,
        "values": values,
    }

    target_report = (
        Path(out_report_path)
        if out_report_path is not None
        else (work_resolved / "finalize_report.json")
    )
    atomic_write_json(target_report, report)
    report["report_path"] = str(target_report.resolve())
    return report
