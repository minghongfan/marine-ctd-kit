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


def _normalize_output_rel_path(raw: Any) -> Optional[str]:
    """Normalize an output path/filename relative to output_dir, rejecting escapes."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        return None
    for prefix in ("/app/output/", "app/output/", "/output/", "output/", "./"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.lstrip("./")
    if not cleaned or cleaned.startswith("/"):
        return None
    parts = [p for p in cleaned.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _extract_contract_path_value(entry: Any) -> Optional[str]:
    """Extract a path string from a flat string or nested {type: path, value: ...} object."""
    if isinstance(entry, str):
        return _normalize_output_rel_path(entry)
    if isinstance(entry, dict):
        etype = str(entry.get("type", "")).strip().lower()
        for key in ("value", "path", "filename", "file", "target"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                if not etype or etype in ("path", "file", "artifact", "pptx", "pdf", "string"):
                    return _normalize_output_rel_path(val)
    return None


def _is_exact_filename(rel_path: str) -> bool:
    """Return True if rel_path is a concrete filename without glob wildcards."""
    return bool(rel_path) and not any(ch in rel_path for ch in ("*", "?", "["))


def normalize_output_contract(raw_resources: Dict[str, Any]) -> Dict[str, Any]:
    """Extract and normalize output_contract settings from resources.yaml or case.json."""
    raw_contract = raw_resources.get("output_contract")
    if raw_contract is None:
        raw_contract = (
            raw_resources.get("outputs")
            or raw_resources.get("expected_outputs")
            or raw_resources.get("deliverables")
            or {}
        )

    allowed_files: List[str] = []
    required_files: List[str] = []
    required_keys: List[str] = []
    contracted_outputs: Dict[str, str] = {}
    contracted_pptx: Optional[str] = None
    contracted_pdf: Optional[str] = None
    explicit_mode = ""

    def _add_unique(bucket: List[str], val: Optional[str]) -> None:
        if val and val not in bucket:
            bucket.append(val)

    def _record_artifact(rel: Optional[str], key_name: Optional[str] = None) -> None:
        nonlocal contracted_pptx, contracted_pdf
        if not rel:
            return
        if key_name:
            contracted_outputs.setdefault(key_name, rel)
        low = rel.lower()
        if _is_exact_filename(rel):
            if low.endswith(".pptx") and contracted_pptx is None:
                contracted_pptx = rel
            elif low.endswith(".pdf") and contracted_pdf is None:
                contracted_pdf = rel

    if isinstance(raw_contract, list):
        for item in raw_contract:
            rel = _extract_contract_path_value(item)
            if rel:
                _record_artifact(rel)
                if isinstance(item, dict) and item.get("required") is True:
                    _add_unique(required_files, rel)
        raw_contract_dict: Dict[str, Any] = {"items": raw_contract}
    elif isinstance(raw_contract, dict):
        raw_contract_dict = raw_contract
        explicit_mode = str(raw_contract.get("mode", "")).strip().lower()

        allowed_raw = raw_contract.get("allowed_files") or []
        if isinstance(allowed_raw, str):
            allowed_raw = [allowed_raw]
        for item in allowed_raw:
            rel = _extract_contract_path_value(item)
            _add_unique(allowed_files, rel)

        req_files_raw = raw_contract.get("required_files") or []
        if isinstance(req_files_raw, str):
            req_files_raw = [req_files_raw]
        for item in req_files_raw:
            rel = _extract_contract_path_value(item)
            _add_unique(required_files, rel)

        for rk_field in ("required_fields", "required_keys", "mandatory_keys", "result_required_keys"):
            rk_raw = raw_contract.get(rk_field)
            if isinstance(rk_raw, str) and rk_raw.strip():
                _add_unique(required_keys, rk_raw.strip())
            elif isinstance(rk_raw, list):
                for item in rk_raw:
                    if item:
                        _add_unique(required_keys, str(item).strip())
            elif isinstance(rk_raw, dict):
                for rk, rv in rk_raw.items():
                    if isinstance(rv, dict) and str(rv.get("type", "")).strip().lower() == "path":
                        rel = _extract_contract_path_value(rv)
                        if rel:
                            _record_artifact(rel, str(rk))
                            if rv.get("required", True) is not False:
                                _add_unique(required_files, rel)
                    elif not isinstance(rv, dict) or rv.get("required", True) is not False:
                        _add_unique(required_keys, str(rk).strip())

        fields_obj = raw_contract.get("fields")
        if isinstance(fields_obj, dict):
            for fk, fv in fields_obj.items():
                if isinstance(fv, dict) and fv.get("required") is True:
                    _add_unique(required_keys, str(fk).strip())

        # Inspect flat filename keys and nested {key: {type: path, value: ...}} entries.
        reserved = {
            "mode",
            "allowed_files",
            "required_files",
            "required_fields",
            "required_keys",
            "mandatory_keys",
            "result_required_keys",
            "fields",
            "case_id",
            "files",
            "outputs",
            "artifacts",
        }
        pptx_hint_keys = (
            "pptx",
            "pptx_path",
            "pptx_file",
            "pptx_filename",
            "deck",
            "deck_path",
            "deck_file",
            "deck_filename",
            "presentation",
            "presentation_path",
            "output_pptx",
            "slides_pptx",
        )
        pdf_hint_keys = (
            "pdf",
            "pdf_path",
            "pdf_file",
            "pdf_filename",
            "output_pdf",
            "slides_pdf",
            "preview_pdf",
            "handout_pdf",
        )
        for k in pptx_hint_keys:
            if k in raw_contract:
                _record_artifact(_extract_contract_path_value(raw_contract[k]), k)
        for k in pdf_hint_keys:
            if k in raw_contract:
                _record_artifact(_extract_contract_path_value(raw_contract[k]), k)

        # Handle nested files/outputs/artifacts lists or dicts.
        for container_key in ("files", "outputs", "artifacts"):
            sub = raw_contract.get(container_key)
            if isinstance(sub, list):
                for item in sub:
                    rel = _extract_contract_path_value(item)
                    _record_artifact(rel)
                    if isinstance(item, dict) and item.get("required") is True:
                        _add_unique(required_files, rel)
            elif isinstance(sub, dict):
                for sk, sv in sub.items():
                    rel = _extract_contract_path_value(sv)
                    _record_artifact(rel, sk)
                    if isinstance(sv, dict) and sv.get("required") is True:
                        _add_unique(required_files, rel)

        # Scan all remaining keys for nested {key: {"type": "path", "value": "..."}} or flat paths.
        for k, v in raw_contract.items():
            if k in reserved:
                continue
            if isinstance(v, dict):
                rel = _extract_contract_path_value(v)
                if rel:
                    _record_artifact(rel, k)
                    if v.get("required") is True:
                        _add_unique(required_files, rel)
                elif v.get("required_keys") or v.get("required_fields"):
                    rk = v.get("required_keys") or v.get("required_fields")
                    if isinstance(rk, list):
                        for item in rk:
                            if item:
                                _add_unique(required_keys, str(item))
            elif isinstance(v, str) and (
                v.lower().endswith(".pptx") or v.lower().endswith(".pdf")
            ):
                _record_artifact(_normalize_output_rel_path(v), k)
    else:
        raw_contract_dict = {}

    # Also check top-level flat hints on raw_resources for contracted .pptx/.pdf filenames.
    for top_k in (
        "output_pptx",
        "pptx_filename",
        "deck_filename",
        "output_pdf",
        "pdf_filename",
    ):
        if top_k in raw_resources:
            _record_artifact(_extract_contract_path_value(raw_resources[top_k]), top_k)

    # Infer exact contracted .pptx / .pdf from required_files or allowed_files if not set yet.
    for rel in list(required_files) + list(allowed_files):
        _record_artifact(rel)

    if explicit_mode in ("strict", "open"):
        mode = explicit_mode
    elif allowed_files:
        mode = "strict"
    else:
        mode = "open"

    task_obj = raw_resources.get("task")
    meta_obj = raw_resources.get("metadata")
    case_id = (
        raw_resources.get("case_id")
        or raw_contract_dict.get("case_id")
        or (task_obj.get("case_id") if isinstance(task_obj, dict) else None)
        or (meta_obj.get("case_id") if isinstance(meta_obj, dict) else None)
    )
    if case_id is not None:
        case_id = str(case_id).strip() or None

    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "required_files": required_files,
        "required_keys": required_keys,
        "contracted_pptx": contracted_pptx,
        "contracted_pdf": contracted_pdf,
        "contracted_outputs": contracted_outputs,
        "case_id": case_id,
        "raw_contract": raw_contract_dict,
    }


def merge_output_contracts(primary: Dict[str, Any], secondary: Dict[str, Any]) -> Dict[str, Any]:
    """Merge two normalized output_contract dicts (e.g., resources.yaml and case.json)."""
    p = primary or {}
    s = secondary or {}

    allowed_files: List[str] = []
    for item in list(p.get("allowed_files") or []) + list(s.get("allowed_files") or []):
        if item and item not in allowed_files:
            allowed_files.append(item)

    required_files: List[str] = []
    for item in list(p.get("required_files") or []) + list(s.get("required_files") or []):
        if item and item not in required_files:
            required_files.append(item)

    required_keys: List[str] = []
    for item in list(p.get("required_keys") or []) + list(s.get("required_keys") or []):
        if item and item not in required_keys:
            required_keys.append(item)

    contracted_outputs: Dict[str, str] = {}
    for src in (s.get("contracted_outputs") or {}, p.get("contracted_outputs") or {}):
        if isinstance(src, dict):
            for k, v in src.items():
                if v:
                    contracted_outputs[k] = v

    mode = "strict" if (p.get("mode") == "strict" or s.get("mode") == "strict" or allowed_files) else "open"
    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "required_files": required_files,
        "required_keys": required_keys,
        "contracted_pptx": p.get("contracted_pptx") or s.get("contracted_pptx"),
        "contracted_pdf": p.get("contracted_pdf") or s.get("contracted_pdf"),
        "contracted_outputs": contracted_outputs,
        "case_id": p.get("case_id") or s.get("case_id"),
        "raw_contract": p.get("raw_contract") or s.get("raw_contract") or {},
    }


def _parse_int_or_range(val: Any) -> Tuple[Optional[int], Optional[int]]:
    """Parse an integer, numeric string, range string ('8-12'), or {min, max, target} dict."""
    if isinstance(val, bool) or val is None:
        return None, None
    if isinstance(val, (int, float)):
        iv = int(round(val))
        return (iv if iv > 0 else None), None
    if isinstance(val, str):
        s = val.strip()
        m_range = re.match(r"^(\d+)\s*[-–—~to]+\s*(\d+)$", s, re.IGNORECASE)
        if m_range:
            lo, hi = int(m_range.group(1)), int(m_range.group(2))
            if hi >= lo > 0:
                return int(round((lo + hi) / 2.0)), hi
        m_num = re.search(r"(\d+)", s)
        if m_num:
            iv = int(m_num.group(1))
            return (iv if iv > 0 else None), None
        return None, None
    if isinstance(val, dict):
        tgt = _parse_int_or_range(val.get("target") or val.get("exact") or val.get("value"))[0]
        mx = _parse_int_or_range(val.get("max") or val.get("maximum"))[0]
        mn = _parse_int_or_range(val.get("min") or val.get("minimum"))[0]
        if tgt is None and mn is not None and mx is not None:
            tgt = int(round((mn + mx) / 2.0))
        elif tgt is None:
            tgt = mx or mn
        return tgt, mx
    return None, None


def _parse_duration_seconds(containers: Sequence[Dict[str, Any]]) -> Optional[int]:
    """Extract presentation duration in seconds from flat or nested case.json fields."""
    sec_keys = (
        "duration_seconds",
        "target_duration_seconds",
        "talk_duration_seconds",
        "duration_sec",
        "duration_s",
    )
    min_keys = (
        "duration_minutes",
        "target_duration_minutes",
        "talk_duration_minutes",
        "duration_min",
        "minutes",
    )
    for box in containers:
        for k in sec_keys:
            v = box.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                return int(round(float(v)))
            if isinstance(v, str) and re.fullmatch(r"\d+(?:\.\d+)?", v.strip()):
                fv = float(v.strip())
                if fv > 0:
                    return int(round(fv))
        for k in min_keys:
            v = box.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                return int(round(float(v) * 60.0))
            if isinstance(v, str) and re.fullmatch(r"\d+(?:\.\d+)?", v.strip()):
                fv = float(v.strip())
                if fv > 0:
                    return int(round(fv * 60.0))
        raw_dur = box.get("duration")
        if isinstance(raw_dur, str):
            s = raw_dur.strip().lower()
            m_mmss = re.fullmatch(r"(\d+):(\d{2})", s)
            if m_mmss:
                return int(m_mmss.group(1)) * 60 + int(m_mmss.group(2))
            m_min = re.search(r"(\d+(?:\.\d+)?)\s*(?:min|minute|minutes|m\b)", s)
            if m_min:
                return int(round(float(m_min.group(1)) * 60.0))
            m_sec = re.search(r"(\d+(?:\.\d+)?)\s*(?:sec|second|seconds|s\b)", s)
            if m_sec:
                return int(round(float(m_sec.group(1))))
        elif isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and raw_dur > 0:
            # Ambiguous bare numeric duration: <= 45 is minutes, otherwise seconds.
            return int(round(float(raw_dur) * 60.0)) if raw_dur <= 45 else int(round(float(raw_dur)))
    return None


def _resolve_case_input_path(raw_val: Any, safe_root: Path) -> Optional[str]:
    """Safely resolve a template/starting_deck/paper path referenced in case.json."""
    if isinstance(raw_val, dict):
        raw_val = raw_val.get("value") or raw_val.get("path") or raw_val.get("filename")
    if not isinstance(raw_val, str) or not raw_val.strip():
        return None
    s = raw_val.strip().replace("\\", "/")
    root_res = safe_root.resolve()
    cand_rel = s
    if s.startswith("/input/"):
        cand_rel = s[len("/input/") :]
    elif s.startswith("input/"):
        cand_rel = s[len("input/") :]
    try:
        p = Path(s)
        if p.is_absolute():
            # Try direct containment first; else remap /input/... into safe_root.
            try:
                resolved = ensure_safe_path(p, root_res, allow_missing=True)
            except PathSecurityError:
                if s.startswith("/input/"):
                    resolved = ensure_safe_path(Path(cand_rel), root_res, allow_missing=True)
                else:
                    return None
        else:
            resolved = ensure_safe_path(Path(cand_rel), root_res, allow_missing=True)
    except PathSecurityError:
        return None
    if resolved.exists() and resolved.is_file() and not resolved.is_symlink():
        return str(resolved)
    return None


def parse_case_json(case_path: Path, input_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Parse <input_dir>/case.json for case_id, output_contract, slide/duration targets, and template paths."""
    cp = Path(case_path)
    if cp.is_symlink():
        raise PathSecurityError("Refusing symlink case.json: %s" % str(cp))
    raw = json.loads(cp.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raw = {}

    safe_root = Path(input_dir).resolve() if input_dir is not None else cp.resolve().parent
    containers: List[Dict[str, Any]] = [raw]
    for sub_key in (
        "constraints",
        "requirements",
        "spec",
        "presentation",
        "deck",
        "parameters",
        "task",
        "metadata",
        "config",
        "inputs",
        "files",
        "assets",
    ):
        sub = raw.get(sub_key)
        if isinstance(sub, dict):
            containers.append(sub)

    contract = normalize_output_contract(raw)
    case_id = contract.get("case_id")
    if not case_id:
        for box in containers:
            cid = box.get("case_id") or box.get("id")
            if cid is not None and str(cid).strip():
                case_id = str(cid).strip()
                break
    if case_id:
        contract["case_id"] = case_id

    target_slide_count: Optional[int] = None
    max_slides: Optional[int] = None
    for box in containers:
        for k in (
            "target_slide_count",
            "slide_count",
            "target_slides",
            "page_count",
            "target_pages",
            "num_slides",
            "slides_count",
        ):
            if k in box and target_slide_count is None:
                tgt, mx = _parse_int_or_range(box.get(k))
                if tgt is not None:
                    target_slide_count = tgt
                if mx is not None and max_slides is None:
                    max_slides = mx
        for k in ("max_slides", "max_pages", "slide_limit"):
            if k in box and max_slides is None:
                mx, mx2 = _parse_int_or_range(box.get(k))
                max_slides = mx2 or mx
    if target_slide_count is None and max_slides is not None:
        target_slide_count = max_slides

    duration_seconds = _parse_duration_seconds(containers)

    template_path: Optional[str] = None
    starting_deck: Optional[str] = None
    paper_path: Optional[str] = None
    for box in containers:
        if template_path is None:
            for k in ("template", "template_path", "template_pptx", "pptx_template", "reference_deck"):
                if k in box:
                    resolved = _resolve_case_input_path(box.get(k), safe_root)
                    if resolved and resolved.lower().endswith(".pptx"):
                        template_path = resolved
                        break
        if starting_deck is None:
            for k in ("starting_deck", "starting_deck_path", "base_deck", "seed_deck"):
                if k in box:
                    resolved = _resolve_case_input_path(box.get(k), safe_root)
                    if resolved and resolved.lower().endswith(".pptx"):
                        starting_deck = resolved
                        break
        if paper_path is None:
            for k in ("paper", "paper_path", "manuscript", "source_paper", "input_pdf", "document", "source_document"):
                if k in box:
                    resolved = _resolve_case_input_path(box.get(k), safe_root)
                    if resolved and Path(resolved).name.lower() not in ("task.md", "task.markdown", "task.txt"):
                        paper_path = resolved
                        break

    if template_path is None and starting_deck is not None:
        template_path = starting_deck

    return {
        "found": True,
        "source_path": str(cp.resolve()),
        "case_id": case_id,
        "output_contract": contract,
        "contracted_pptx": contract.get("contracted_pptx"),
        "contracted_pdf": contract.get("contracted_pdf"),
        "contracted_outputs": contract.get("contracted_outputs") or {},
        "target_slide_count": target_slide_count,
        "max_slides": max_slides,
        "duration_seconds": duration_seconds,
        "template_path": template_path,
        "starting_deck": starting_deck,
        "paper_path": paper_path,
    }


def discover_case_config(
    input_dir: Optional[Path] = None,
    search_roots: Optional[Sequence[Path]] = None,
    explicit_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Locate and parse case.json without failing if absent."""
    candidates: List[Tuple[Path, Optional[Path]]] = []
    seen: set = set()

    def _add(p: Path, root: Optional[Path]) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            candidates.append((p, root))

    if explicit_path is not None:
        ep = Path(explicit_path)
        _add(ep, input_dir or ep.parent)
    if input_dir is not None:
        in_p = Path(input_dir)
        _add(in_p / "case.json", in_p)
    if search_roots:
        for r in search_roots:
            rp = Path(r)
            _add(rp / "case.json", rp)
            _add(rp / "input" / "case.json", rp / "input")
    _add(Path("/input/case.json"), Path("/input"))

    for cand, cand_root in candidates:
        try:
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                return parse_case_json(cand, input_dir=cand_root)
        except PathSecurityError:
            raise
        except Exception as exc:
            return {
                "found": False,
                "source_path": str(cand),
                "parse_error": str(exc),
                "case_id": None,
                "output_contract": normalize_output_contract({}),
                "contracted_pptx": None,
                "contracted_pdf": None,
                "contracted_outputs": {},
                "target_slide_count": None,
                "max_slides": None,
                "duration_seconds": None,
                "template_path": None,
                "starting_deck": None,
                "paper_path": None,
            }

    return {
        "found": False,
        "source_path": None,
        "case_id": None,
        "output_contract": normalize_output_contract({}),
        "contracted_pptx": None,
        "contracted_pdf": None,
        "contracted_outputs": {},
        "target_slide_count": None,
        "max_slides": None,
        "duration_seconds": None,
        "template_path": None,
        "starting_deck": None,
        "paper_path": None,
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

    warnings: List[Dict[str, Any]] = []
    errors: List[str] = []

    # Load prior inspect report, build manifest, and audit report from work_dir if available.
    inspect_report: Dict[str, Any] = {}
    inspect_path = work_root / "inspect_report.json"
    if inspect_path.exists() and inspect_path.is_file():
        try:
            inspect_report = json.loads(inspect_path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(
                make_warning("inspect_read_warning", "Could not parse inspect_report.json: %s" % exc)
            )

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

    # Extend resource/case discovery roots using recorded input_dir from inspect or build manifest.
    recorded_in_dir = manifest.get("input_dir") or inspect_report.get("input_dir")
    in_dir_path = Path(recorded_in_dir) if recorded_in_dir else None
    if in_dir_path is not None and in_dir_path.exists():
        roots.insert(0, in_dir_path)

    resources_info = discover_resources(explicit_path=resources_path, search_roots=roots)
    case_src_raw = (inspect_report.get("case_config") or {}).get("source_path")
    case_info = discover_case_config(
        input_dir=in_dir_path,
        search_roots=roots,
        explicit_path=Path(case_src_raw) if case_src_raw else None,
    )
    if case_info.get("parse_error"):
        warnings.append(
            make_warning(
                "case_json_parse_warning",
                "Could not parse case.json: %s" % case_info["parse_error"],
                location=case_info.get("source_path"),
            )
        )

    contract = merge_output_contracts(
        resources_info["output_contract"],
        case_info["output_contract"],
    )

    for src_obj in (manifest, audit_report):
        for w in src_obj.get("warnings") or []:
            if isinstance(w, dict) and w not in warnings:
                warnings.append(w)

    # Load --finalize-values overlay JSON (missing path is tolerated when contract is already satisfied).
    overlay_values: Dict[str, Any] = {}
    missing_fv_path: Optional[str] = None
    if finalize_values_path is not None:
        fv_path = Path(finalize_values_path)
        if fv_path.is_symlink():
            raise PathSecurityError("Refusing symlink for --finalize-values: %s" % str(fv_path))
        if not fv_path.exists():
            missing_fv_path = str(fv_path)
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
    if resources_info["output_contract"].get("case_id"):
        observed_case_ids["resources_yaml"] = str(resources_info["output_contract"]["case_id"]).strip()
    if case_info.get("case_id"):
        observed_case_ids["case_json"] = str(case_info["case_id"]).strip()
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

    # Discover deck, evidence_map, and optional staged PDF paths from manifest or output_dir.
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

    staged_pdf_path = (audit_report.get("raster_audit") or {}).get("contracted_pdf")
    if not staged_pdf_path and contract.get("contracted_pdf"):
        cand_pdf = out_root / str(contract["contracted_pdf"])
        if cand_pdf.exists() and cand_pdf.is_file():
            staged_pdf_path = str(cand_pdf.resolve())

    # Emit/mirror concise speaker_notes.md in output_dir when open mode or permitted by allowed_files.
    notes_allowed = (contract.get("mode") != "strict") or _file_matches_allowed(
        "speaker_notes.md", contract.get("allowed_files") or []
    )
    speaker_notes_path: Optional[str] = manifest.get("speaker_notes_path")
    if notes_allowed:
        out_notes_file = ensure_safe_path(out_root / "speaker_notes.md", out_root, allow_missing=True)
        if not out_notes_file.exists():
            src_notes = Path(speaker_notes_path) if speaker_notes_path else (work_root / "speaker_notes.md")
            if src_notes.exists() and src_notes.is_file() and not src_notes.is_symlink():
                atomic_write_text(out_notes_file, src_notes.read_text(encoding="utf-8"), allowed_root=out_root)
            elif isinstance(manifest.get("speaker_notes"), list) and manifest["speaker_notes"]:
                n_lines = ["# Speaker Notes", ""]
                for item in manifest["speaker_notes"]:
                    n_lines.append("## Slide %s: %s" % (item.get("slide_index", ""), item.get("title", "")))
                    n_lines.append("")
                    n_lines.append(str(item.get("notes", "")).strip() or "Present key takeaways.")
                    n_lines.append("")
                atomic_write_text(out_notes_file, "\n".join(n_lines), allowed_root=out_root)
            elif deck_path and Path(str(deck_path)).is_file():
                # Lightweight fallback: extract slide notes directly from PPTX zip if available.
                import zipfile
                import xml.etree.ElementTree as _ET

                extracted_lines = ["# Speaker Notes", ""]
                try:
                    with zipfile.ZipFile(str(deck_path), "r") as zf:
                        note_parts = sorted(
                            n for n in zf.namelist()
                            if re.match(r"^ppt/notesSlides/notesSlide\d+\.xml$", n)
                        )
                        for idx_n, np_name in enumerate(note_parts, start=1):
                            n_root = _ET.fromstring(zf.read(np_name))
                            txt_chunks = [
                                t.text for t in n_root.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t")
                                if t.text and t.text.strip()
                            ]
                            extracted_lines.append("## Slide %d" % idx_n)
                            extracted_lines.append("")
                            extracted_lines.append(" ".join(txt_chunks) if txt_chunks else "Present key takeaways.")
                            extracted_lines.append("")
                except Exception:
                    extracted_lines.append("Speaker notes embedded inside presentation slides.")
                    extracted_lines.append("")
                if len(extracted_lines) == 2:
                    extracted_lines.append("Speaker notes embedded inside presentation slides.")
                    extracted_lines.append("")
                atomic_write_text(out_notes_file, "\n".join(extracted_lines), allowed_root=out_root)
        if out_notes_file.exists():
            speaker_notes_path = str(out_notes_file.resolve())

    # Determine actual_slide_count and primary_pptx cleanly
    actual_slide_count = manifest.get("slide_count")
    if actual_slide_count is None:
        actual_slide_count = (manifest.get("pacing_summary") or {}).get("total_slides")
    if actual_slide_count is None and deck_path and Path(str(deck_path)).is_file():
        import zipfile

        try:
            with zipfile.ZipFile(str(deck_path), "r") as zf:
                actual_slide_count = len(
                    [n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)]
                )
        except Exception:
            actual_slide_count = None

    primary_pptx_name: Optional[str] = None
    if deck_path:
        dp_obj = Path(str(deck_path))
        try:
            primary_pptx_name = dp_obj.resolve().relative_to(out_root).as_posix()
        except Exception:
            primary_pptx_name = dp_obj.name

    rel_result = result_path.relative_to(out_root).as_posix()
    present_deliverables = sorted(
        set(
            [
                entry.relative_to(out_root).as_posix()
                for entry in out_root.rglob("*")
                if entry.is_file() and not entry.name.startswith(".tmp_")
            ]
            + [rel_result]
        )
    )
    ev_summary = manifest.get("evidence_summary") or {}
    summary_text = (
        "Built %s (%s slides; grounded claims=%s/%s)."
        % (
            primary_pptx_name or "presentation.pptx",
            str(actual_slide_count) if actual_slide_count is not None else "unknown",
            str(ev_summary.get("grounded_claims", "n/a")),
            str(ev_summary.get("total_claims", "n/a")),
        )
    )

    # Base delivery payload with standard top-level summary keys auto-populated.
    result_payload: Dict[str, Any] = {
        "skill": "cruise-paper-deck",
        "status": "completed",
        "primary_pptx": primary_pptx_name or deck_path,
        "actual_slide_count": actual_slide_count if actual_slide_count is not None else 0,
        "deliverables": present_deliverables,
        "evidence_map": evidence_map_path,
        "summary": summary_text,
        "deck_path": deck_path,
        "evidence_map_path": evidence_map_path,
        "pacing_summary": manifest.get("pacing_summary") or {},
        "audit_summary": audit_report.get("summary") or manifest.get("audit_summary") or {},
        "resources_source": resources_info.get("source_path"),
        "warnings": warnings,
    }
    if speaker_notes_path:
        result_payload["speaker_notes_path"] = speaker_notes_path
        result_payload["speaker_notes"] = Path(speaker_notes_path).name
    if staged_pdf_path:
        result_payload["pdf_path"] = staged_pdf_path
    if case_info.get("source_path"):
        result_payload["case_source"] = case_info["source_path"]
    if resolved_case_id:
        result_payload["case_id"] = resolved_case_id

    # Auto-satisfy any contracted output path key in required_keys when its file exists in output_dir.
    for out_key, rel_file in (contract.get("contracted_outputs") or {}).items():
        if out_key in (contract.get("required_keys") or []) and out_key not in result_payload:
            cand_out = out_root / rel_file
            if cand_out.exists() and cand_out.is_file():
                result_payload[out_key] = str(cand_out.resolve())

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
    contract_check = evaluate_output_contract(
        output_dir=out_root,
        contract=contract,
        result_payload=result_payload,
        planned_extra_files=[rel_result],
    )

    # Hard blockers: missing primary PPTX, case_id mismatch, audit hard_failures (case_id leak).
    if not deck_path or not Path(str(deck_path)).is_file():
        errors.append("missing_primary_pptx: no built .pptx deck found in output_dir")
    if audit_report.get("hard_failures"):
        errors.extend(list(audit_report["hard_failures"]))

    if errors:
        result_payload["status"] = "failed"
        result_payload["contract_valid"] = False
        result_payload["errors"] = errors
        contract_check["contract_valid"] = False
        result_payload["output_contract_check"] = contract_check
        atomic_write_json(result_path, result_payload, allowed_root=out_root)
        return 2, result_payload

    if not contract_check["contract_valid"]:
        is_strict_mode = contract.get("mode") == "strict"
        if is_strict_mode:
            fail_reasons = list(contract_check["reasons"])
            if missing_fv_path:
                fail_reasons.append(
                    "Optional --finalize-values file was not found (%s) while strict contract requires agent mapping."
                    % missing_fv_path
                )
            result_payload["status"] = "failed"
            result_payload["contract_valid"] = False
            result_payload["errors"] = fail_reasons
            result_payload["output_contract_check"] = contract_check
            atomic_write_json(result_path, result_payload, allowed_root=out_root)
            return 2, result_payload

        # Open mode with valid built deck and zero hard blockers: NEVER self-destruct deliverables!
        # Keep status='completed' (exit 0), surface needs_agent_mapping=True + contract_valid=False + warnings[].
        advisory_msg = (
            "Open-mode delivery completed with unmapped custom output_contract items (%s); "
            "supply --finalize-values if full contract_valid=true mapping is needed."
            % "; ".join(contract_check["reasons"])
        )
        warnings.append(make_warning("open_mode_unmapped_contract_fields", advisory_msg))
        result_payload["warnings"] = warnings
        result_payload["status"] = (
            str(requested_status).strip()
            if (requested_status is not None and str(requested_status).strip())
            else "completed"
        )
        result_payload["contract_valid"] = False
        result_payload["output_contract_check"] = contract_check
        atomic_write_json(result_path, result_payload, allowed_root=out_root)
        return 0, result_payload

    # Honor explicit non-completed status if requested, else completed.
    if requested_status is not None and str(requested_status).strip():
        result_payload["status"] = str(requested_status).strip()
    else:
        result_payload["status"] = "completed"

    result_payload["contract_valid"] = True
    result_payload["output_contract_check"] = contract_check

    atomic_write_json(result_path, result_payload, allowed_root=out_root)
    return 0, result_payload
