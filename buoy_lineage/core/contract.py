import sys; sys.dont_write_bytecode = True
"""Harbor environment discovery, dual-mode output contract validation, and atomic finalize.

Checks all 3 standard resources.yaml locations, falls back to pure-stdlib YAML parsing
when PyYAML is unavailable, enforces open vs strict allowed_files contracts, validates
case_id and mandatory finalize keys, and rejects symlinks or path escapes.
"""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from core.encoding_sniff import (
    PathSecurityError,
    atomic_copy_file,
    atomic_write_bytes,
    atomic_write_text,
    ensure_safe_path,
    load_table,
    profile_table,
    sha256_file,
)

try:
    import yaml as _PY_YAML  # type: ignore
except ImportError:
    _PY_YAML = None


DEFAULT_RESOURCES_PATHS = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)

_DATA_EXTENSIONS = frozenset({".csv", ".tsv", ".txt", ".json", ".sqlite", ".sqlite3", ".db"})
_IGNORED_INPUT_FILES = frozenset({"case.json", "task.md", "resources.yaml"})
_CORE_LEDGER_FILES = frozenset({"raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "cell_changelog.csv"})
_PROTECTED_OVERLAY_KEYS = frozenset(
    {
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
)


def _flatten_finalize_values(finalize_values: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Flatten both flat top-level keys and nested 'values' dict keys for dual-format compatibility."""
    if not isinstance(finalize_values, dict):
        return {}
    merged = {}  # type: Dict[str, Any]
    nested = finalize_values.get("values")
    if isinstance(nested, dict):
        for k, v in nested.items():
            if k not in _PROTECTED_OVERLAY_KEYS:
                merged[k] = v
    for k, v in finalize_values.items():
        if k not in _PROTECTED_OVERLAY_KEYS:
            merged[k] = v
    return merged


def _scan_input_sources(
    input_dir: Optional[Union[str, Path]],
    exclude_dirs: Sequence[Optional[Path]] = (),
) -> Dict[str, str]:
    """Stream-hash all regular non-symlink files inside input_dir as {rel_posix: sha256}."""
    sources = {}  # type: Dict[str, str]
    if input_dir is None:
        return sources
    root_p = Path(str(input_dir))
    if not root_p.exists() or not root_p.is_dir() or os.path.islink(str(root_p)):
        return sources
    root_res = root_p.resolve()
    excluded = set()  # type: set
    for ed in exclude_dirs:
        if ed is not None:
            try:
                ed_res = Path(str(ed)).resolve()
                if ed_res != root_res:
                    excluded.add(os.path.normcase(str(ed_res)))
            except OSError:
                pass
    for dirpath, dirnames, filenames in os.walk(str(root_res), followlinks=False):
        kept_dirs = []
        for d in sorted(dirnames):
            if d.startswith(".") or d == "__pycache__":
                continue
            dp = Path(dirpath) / d
            if os.path.islink(str(dp)):
                continue
            if os.path.normcase(str(dp.resolve())) in excluded:
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if fname.startswith(".tmp_"):
                continue
            fpath = Path(dirpath) / fname
            if os.path.islink(str(fpath)) or not fpath.is_file():
                continue
            rel = fpath.resolve().relative_to(root_res).as_posix()
            sources[rel] = sha256_file(fpath)
    return sources


def _scan_output_change_record(
    output_dir: Path,
    exclude_names: Sequence[str] = ("result.json",),
) -> Tuple[List[Dict[str, str]], Dict[str, str]]:
    """Build Harbor change_record[] and artifact_sha256{} for all published files in output_dir."""
    exclude_set = {str(x).replace("\\", "/").lstrip("./") for x in exclude_names}
    change_record = []  # type: List[Dict[str, str]]
    artifact_sha256 = {}  # type: Dict[str, str]
    if not output_dir.exists() or not output_dir.is_dir():
        return change_record, artifact_sha256
    root_res = output_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(str(root_res), followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d != "__pycache__" and not os.path.islink(str(Path(dirpath) / d))
        )
        for fname in sorted(filenames):
            if fname.startswith(".tmp_"):
                continue
            fpath = Path(dirpath) / fname
            if os.path.islink(str(fpath)) or not fpath.is_file():
                continue
            rel = fpath.resolve().relative_to(root_res).as_posix()
            if rel in exclude_set:
                continue
            digest = sha256_file(fpath)
            artifact_sha256[rel] = digest
            change_record.append({"path": rel, "sha256": digest, "operation": "publish"})
    return change_record, artifact_sha256


def _parse_yaml_scalar(token: str) -> Any:
    """Parse a scalar YAML value cleanly in pure Python stdlib."""
    s = token.strip()
    if s == "" or s.lower() in ("null", "~"):
        return None
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def _parse_minimal_yaml(text: str) -> Any:
    """Pure-stdlib YAML subset parser for resources.yaml fallback."""
    lines = []  # type: List[Tuple[int, str]]
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Remove trailing inline comments outside quotes.
        cleaned = raw_line
        in_quote = None  # type: Optional[str]
        for idx, ch in enumerate(raw_line):
            if ch in ('"', "'"):
                if in_quote is None:
                    in_quote = ch
                elif in_quote == ch:
                    in_quote = None
            elif ch == "#" and in_quote is None and (idx == 0 or raw_line[idx - 1].isspace()):
                cleaned = raw_line[:idx]
                break
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    if not lines:
        return {}

    def _parse_block(start: int, base_indent: int) -> Tuple[Any, int]:
        if start >= len(lines):
            return {}, start
        is_list = lines[start][1].startswith("- ") or lines[start][1] == "-"
        if is_list:
            arr = []  # type: List[Any]
            i = start
            while i < len(lines):
                ind, content = lines[i]
                if ind < base_indent:
                    break
                if ind > base_indent:
                    break
                if not (content.startswith("- ") or content == "-"):
                    break
                rest = content[2:].strip() if content.startswith("- ") else ""
                if rest:
                    if ":" in rest and not rest.startswith(('"', "'")):
                        k, v = rest.split(":", 1)
                        item = {k.strip(): _parse_yaml_scalar(v)}
                        i += 1
                        if i < len(lines) and lines[i][0] > ind:
                            sub, i = _parse_block(i, lines[i][0])
                            if isinstance(sub, dict):
                                item.update(sub)
                        arr.append(item)
                    else:
                        arr.append(_parse_yaml_scalar(rest))
                        i += 1
                else:
                    i += 1
                    if i < len(lines) and lines[i][0] > ind:
                        sub, i = _parse_block(i, lines[i][0])
                        arr.append(sub)
                    else:
                        arr.append(None)
            return arr, i

        mapping = {}  # type: Dict[str, Any]
        i = start
        while i < len(lines):
            ind, content = lines[i]
            if ind < base_indent:
                break
            if ind > base_indent:
                break
            if ":" not in content:
                i += 1
                continue
            key_part, val_part = content.split(":", 1)
            key = key_part.strip().strip('"').strip("'")
            val_str = val_part.strip()
            i += 1
            if val_str != "":
                mapping[key] = _parse_yaml_scalar(val_str)
            else:
                if i < len(lines) and lines[i][0] > ind:
                    sub, i = _parse_block(i, lines[i][0])
                    mapping[key] = sub
                else:
                    mapping[key] = None
        return mapping, i

    parsed, _ = _parse_block(0, lines[0][0])
    return parsed


def parse_yaml_with_fallback(text: str) -> Tuple[Any, str]:
    """Parse YAML using PyYAML if available, else deterministic pure-stdlib fallback."""
    if _PY_YAML is not None:
        data = _PY_YAML.safe_load(text)
        return (data if data is not None else {}), "pyyaml"
    return _parse_minimal_yaml(text), "stdlib_fallback"


def _candidate_resources_paths(
    input_dir: Path,
    work_dir: Path,
    extra_resources_paths: Optional[Sequence[str]] = None,
) -> List[Path]:
    """Return ordered deduplicated list covering all 3 Harbor resources.yaml locations + relative dirs."""
    raw_candidates = list(DEFAULT_RESOURCES_PATHS)
    # Relative equivalents around custom input/work directories for local & test execution.
    raw_candidates.extend(
        [
            str(work_dir.parent / "environment" / "resources.yaml"),
            str(input_dir / "environment" / "resources.yaml"),
            str(input_dir.parent / "inbox" / "environment" / "resources.yaml"),
            str(input_dir / "inbox" / "environment" / "resources.yaml"),
        ]
    )
    if extra_resources_paths:
        raw_candidates.extend(list(extra_resources_paths))

    seen = set()
    ordered = []  # type: List[Path]
    for item in raw_candidates:
        p = Path(item)
        norm = os.path.normcase(os.path.abspath(str(p)))
        if norm not in seen:
            seen.add(norm)
            ordered.append(p)
    return ordered


def discover_harbor_inputs(
    input_dir: Union[str, Path] = "/input",
    work_dir: Union[str, Path] = "/app/work",
    extra_resources_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Read-only Harbor/local workspace inspection; never mutates inputs and always succeeds."""
    in_path = Path(str(input_dir))
    work_path = Path(str(work_dir))
    warnings = []  # type: List[str]

    case_data = {}  # type: Dict[str, Any]
    case_file = in_path / "case.json"
    if case_file.exists():
        try:
            safe_case = ensure_safe_path(case_file, allowed_root=in_path, must_exist=True)
            case_data = json.loads(safe_case.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append("Failed to parse case.json cleanly: " + str(exc))
    else:
        warnings.append("No case.json found at " + str(case_file))

    task_text = ""
    task_file = in_path / "task.md"
    if task_file.exists():
        try:
            safe_task = ensure_safe_path(task_file, allowed_root=in_path, must_exist=True)
            task_text = safe_task.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            warnings.append("Failed to read task.md cleanly: " + str(exc))
    else:
        warnings.append("No task.md found at " + str(task_file))

    # Inspect all 3 standard resources.yaml locations plus relative workspace locations.
    resources_checked = []  # type: List[Dict[str, Any]]
    resources_found = []  # type: List[Dict[str, Any]]
    for rp in _candidate_resources_paths(in_path, work_path, extra_resources_paths):
        entry = {"path": str(rp), "exists": False, "parser": None, "data": None}  # type: Dict[str, Any]
        try:
            if os.path.lexists(str(rp)) and os.path.islink(str(rp)):
                warnings.append("Skipped symlink resources.yaml path: " + str(rp))
            elif rp.exists() and rp.is_file():
                entry["exists"] = True
                parsed, parser_used = parse_yaml_with_fallback(rp.read_text(encoding="utf-8", errors="replace"))
                entry["parser"] = parser_used
                entry["data"] = parsed
                resources_found.append(entry)
        except Exception as exc:
            warnings.append("Advisory reading resources.yaml (%s): %s" % (str(rp), str(exc)))
        resources_checked.append(entry)

    if not resources_found:
        warnings.append(
            "No resources.yaml found across checked locations (%s)."
            % ", ".join(DEFAULT_RESOURCES_PATHS)
        )

    # Discover tabular attachments under input_dir and input_dir/attachments.
    discovered_files = []  # type: List[Path]
    if in_path.exists() and in_path.is_dir():
        search_dirs = [in_path]
        att_dir = in_path / "attachments"
        if att_dir.exists() and att_dir.is_dir() and not os.path.islink(str(att_dir)):
            search_dirs.append(att_dir)
        for sdir in search_dirs:
            for child in sorted(sdir.iterdir(), key=lambda p: p.name):
                if child.name in _IGNORED_INPUT_FILES:
                    continue
                if os.path.islink(str(child)):
                    warnings.append("Skipped symlink attachment: " + str(child))
                    continue
                if child.is_file() and child.suffix.lower() in _DATA_EXTENSIONS:
                    discovered_files.append(child)

    datasets = []  # type: List[Dict[str, Any]]
    for df in discovered_files:
        try:
            tbl = load_table(df, allowed_root=in_path)
            prof = profile_table(tbl)
            datasets.append(
                {
                    "path": str(df.resolve()),
                    "filename": df.name,
                    "source_sha256": tbl["source_sha256"],
                    "format": tbl["format"],
                    "encoding": tbl["encoding"],
                    "delimiter": tbl["delimiter"],
                    "table_name": tbl["table_name"],
                    "available_tables": tbl["available_tables"],
                    "headers": tbl["headers"],
                    "profile": prof,
                    "warnings": tbl["warnings"],
                }
            )
        except Exception as exc:
            warnings.append("Skipped unreadable attachment %s: %s" % (df.name, str(exc)))

    default_deliverables = [
        "raw_snapshot.csv",
        "cleaned.csv",
        "row_quality.csv",
        "cell_changelog.csv",
        "reproduce.py",
        "scrub_report.json",
    ]
    contract_preview = evaluate_output_contract(case_data, produced_files=default_deliverables)
    starter_spec = _build_starter_spec(case_data, datasets)

    # Write buoy_digest.md and scrub.starter.json into work_dir (never mutating input_dir).
    safe_work = ensure_safe_path(work_path, must_exist=False, allow_dir=True)
    safe_work.mkdir(parents=True, exist_ok=True)

    digest_md = _render_digest_markdown(
        case_data=case_data,
        task_text=task_text,
        resources_checked=resources_checked,
        datasets=datasets,
        contract_preview=contract_preview,
        warnings=warnings,
    )
    digest_path = atomic_write_text(safe_work / "buoy_digest.md", digest_md, allowed_root=safe_work)
    starter_path = atomic_write_text(
        safe_work / "scrub.starter.json",
        json.dumps(starter_spec, indent=2, sort_keys=True) + "\n",
        allowed_root=safe_work,
    )

    return {
        "status": "completed",
        "case_id": case_data.get("case_id"),
        "input_dir": str(in_path),
        "work_dir": str(safe_work),
        "digest_path": str(digest_path),
        "starter_spec_path": str(starter_path),
        "resources_checked": [r["path"] for r in resources_checked],
        "resources_found": [r["path"] for r in resources_found],
        "datasets": datasets,
        "output_contract_preview": contract_preview,
        "warnings": warnings,
    }


def _build_starter_spec(case_data: Dict[str, Any], datasets: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Generate a ready-to-edit scrub.starter.json from inspected datasets."""
    primary = datasets[0] if datasets else None
    pk_cols = []  # type: List[str]
    num_cols = []  # type: List[str]
    source_path = ""
    table_name = None  # type: Optional[str]
    if primary is not None:
        source_path = primary["path"]
        table_name = primary["table_name"]
        prof = primary["profile"]
        num_cols = list(prof.get("numeric_columns", []))
        cands = prof.get("candidate_primary_keys", [])
        if cands:
            pk_cols = list(cands[0]["columns"])

    return {
        "case_id": case_data.get("case_id", ""),
        "source_path": source_path,
        "table": table_name,
        "primary_key": pk_cols,
        "dedup_policy": "retain_with_flag",
        "numeric_columns": num_cols,
        "global_sentinels": [],
        "column_sentinels": {},
        "unit_conversions": {},
        "column_renames": {},
        "bounds": {},
    }


def _render_digest_markdown(
    case_data: Dict[str, Any],
    task_text: str,
    resources_checked: Sequence[Dict[str, Any]],
    datasets: Sequence[Dict[str, Any]],
    contract_preview: Dict[str, Any],
    warnings: Sequence[str],
) -> str:
    """Render concise marine inspection digest markdown."""
    lines = [
        "# Buoy Telemetry Inspection Digest",
        "",
        "## Case & Contract Summary",
        "- `case_id`: `%s`" % str(case_data.get("case_id", "(unspecified)")),
        "- `output_contract.mode`: `%s`" % contract_preview["mode"],
        "- `needs_agent_mapping`: `%s`" % str(contract_preview["output_contract_check"]["needs_agent_mapping"]).lower(),
        "- `allowed_files`: `%s`" % json.dumps(contract_preview["output_contract_check"]["allowed_files"]),
        "",
        "## Resources Checked",
    ]
    for res in resources_checked:
        state = "FOUND (" + str(res["parser"]) + ")" if res["exists"] else "absent"
        lines.append("- `%s`: %s" % (res["path"], state))

    lines.extend(["", "## Discovered Datasets"])
    if not datasets:
        lines.append("- None found under input directory.")
    else:
        for ds in datasets:
            prof = ds["profile"]
            lines.append(
                "- `%s` (`%s`, encoding=`%s`, rows=%d, cols=%d, sha256=`%s`)"
                % (
                    ds["filename"],
                    ds["format"],
                    ds["encoding"],
                    prof["row_count"],
                    prof["column_count"],
                    ds["source_sha256"][:16],
                )
            )
            if ds["available_tables"]:
                lines.append("  - SQLite tables: `%s` (selected: `%s`)" % (", ".join(ds["available_tables"]), ds["table_name"]))
            if prof["candidate_primary_keys"]:
                top_pk = prof["candidate_primary_keys"][0]
                lines.append("  - Top candidate PK: `%s` (uniqueness=%.4f)" % (top_pk["columns"], top_pk["uniqueness_ratio"]))
            if prof["detected_sentinels"]:
                lines.append("  - Detected sentinels: `%s`" % json.dumps(prof["detected_sentinels"], sort_keys=True))

    if task_text.strip():
        preview = task_text.strip().replace("\r\n", "\n").split("\n")[:6]
        lines.extend(["", "## Task Excerpt"] + ["> " + ln for ln in preview])

    if warnings:
        lines.extend(["", "## Advisories"])
        for w in warnings:
            lines.append("- " + w)

    lines.append("")
    return "\n".join(lines)


def evaluate_output_contract(
    case_data: Optional[Dict[str, Any]],
    produced_files: Sequence[str],
    finalize_values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate dual-mode Harbor output contract (open vs strict allowed_files)."""
    case_obj = case_data or {}
    contract = case_obj.get("output_contract") or {}
    allowed_files = [str(f) for f in (contract.get("allowed_files") or [])]
    required_files = [str(f) for f in (contract.get("required_files") or [])]
    required_keys = []  # type: List[str]
    for kf in ("required_keys", "required_fields", "mandatory_keys"):
        raw_rk = contract.get(kf)
        if isinstance(raw_rk, list):
            for k in raw_rk:
                sk = str(k).strip()
                if sk and sk not in required_keys:
                    required_keys.append(sk)
        elif isinstance(raw_rk, dict):
            for k, v in raw_rk.items():
                if not isinstance(v, dict) or v.get("required", True) is not False:
                    sk = str(k).strip()
                    if sk and sk not in required_keys:
                        required_keys.append(sk)
    fields_def = contract.get("fields")
    if isinstance(fields_def, dict):
        for k, v in fields_def.items():
            if not isinstance(v, dict) or v.get("required", True) is not False:
                sk = str(k).strip()
                if sk and sk not in required_keys:
                    required_keys.append(sk)

    explicit_mode = str(contract.get("mode", "")).strip().lower()
    if explicit_mode == "strict" or len(allowed_files) > 0:
        mode = "strict"
    else:
        mode = "open"

    produced_set = sorted({str(p).replace("\\", "/") for p in produced_files})
    allowed_set = set(allowed_files)
    required_set = set(required_files)

    unexpected_files = sorted([f for f in produced_set if mode == "strict" and allowed_set and f not in allowed_set])
    missing_required_files = sorted([f for f in required_set if f not in set(produced_set)])

    errors = []  # type: List[str]
    warnings = []  # type: List[str]

    needs_agent_mapping = False
    if mode == "strict":
        if unexpected_files:
            needs_agent_mapping = True
            errors.append(
                "Strict output_contract violation: unexpected files not in allowed_files: "
                + ", ".join(unexpected_files)
            )
        if missing_required_files:
            needs_agent_mapping = True
            errors.append(
                "Strict output_contract violation: missing required_files: "
                + ", ".join(missing_required_files)
            )
    else:
        if missing_required_files:
            errors.append("Missing required_files: " + ", ".join(missing_required_files))

    expected_case_id = case_obj.get("case_id")
    flat_fv = _flatten_finalize_values(finalize_values)
    provided_case_id = None
    if isinstance(finalize_values, dict):
        provided_case_id = finalize_values.get("case_id")
        if provided_case_id is None and isinstance(finalize_values.get("values"), dict):
            provided_case_id = finalize_values["values"].get("case_id")
    case_id_match = None  # type: Optional[bool]
    missing_required_keys = []  # type: List[str]

    if finalize_values is not None:
        if expected_case_id is not None and str(expected_case_id).strip() != "":
            case_id_match = (provided_case_id == expected_case_id)
            if not case_id_match:
                errors.append(
                    "case_id mismatch: expected %r from case.json, received %r."
                    % (expected_case_id, provided_case_id)
                )
        claimed_status = str(finalize_values.get("status", "completed")).strip().lower()
        lookup_bag = dict(flat_fv)
        if isinstance(finalize_values, dict):
            for sys_k in ("case_id", "status", "deliverables", "summary", "cleaning_rules"):
                if sys_k in finalize_values and finalize_values[sys_k] is not None:
                    lookup_bag.setdefault(sys_k, finalize_values[sys_k])
        if claimed_status == "completed":
            for req_key in required_keys:
                if req_key not in lookup_bag or lookup_bag[req_key] is None or lookup_bag[req_key] == "":
                    missing_required_keys.append(req_key)
            if missing_required_keys:
                if mode == "strict":
                    errors.append(
                        "Cannot claim status='completed' with missing mandatory keys: "
                        + ", ".join(missing_required_keys)
                    )
                else:
                    needs_agent_mapping = True
                    warnings.append(
                        "Open-mode unmapped custom contract keys surfaced in output_contract_check.needs_agent_mapping: "
                        + ", ".join(missing_required_keys)
                    )

    contract_valid = (len(errors) == 0) and (not needs_agent_mapping)
    return {
        "mode": mode,
        "contract_valid": contract_valid,
        "output_contract_check": {
            "needs_agent_mapping": needs_agent_mapping,
            "allowed_files": allowed_files,
            "required_files": required_files,
            "unexpected_files": unexpected_files,
            "missing_required_files": missing_required_files,
            "missing_required_keys": missing_required_keys,
            "case_id_expected": expected_case_id,
            "case_id_provided": provided_case_id,
            "case_id_match": case_id_match,
        },
        "errors": errors,
        "warnings": warnings,
    }


def finalize_contract(
    out_dir: Union[str, Path],
    finalize_values_path: Optional[Union[str, Path]] = None,
    case_json_path: Optional[Union[str, Path]] = None,
    work_dir: Optional[Union[str, Path]] = None,
    allowed_output_root: Optional[Union[str, Path]] = None,
    input_dir: Optional[Union[str, Path]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Atomically and idempotently finalize deliverables under Harbor output_contract."""
    out_root = ensure_safe_path(
        out_dir, allowed_root=allowed_output_root, must_exist=False, allow_dir=True
    )
    out_root.mkdir(parents=True, exist_ok=True)

    case_data = {}  # type: Dict[str, Any]
    warnings = []  # type: List[str]
    if case_json_path is not None:
        cp = Path(str(case_json_path))
        if cp.exists():
            safe_cp = ensure_safe_path(cp, must_exist=True, allow_dir=False)
            case_data = json.loads(safe_cp.read_text(encoding="utf-8"))
        else:
            warnings.append("Optional case.json not found at " + str(cp))

    contract = case_data.get("output_contract") or {}
    allowed_files = [str(f) for f in (contract.get("allowed_files") or [])]
    explicit_mode = str(contract.get("mode", "")).strip().lower()
    is_strict = explicit_mode == "strict" or len(allowed_files) > 0

    if finalize_values_path is None:
        finalize_values = {"case_id": case_data.get("case_id"), "status": "completed"}  # type: Dict[str, Any]
    else:
        fv_cand = ensure_safe_path(finalize_values_path, must_exist=False, allow_dir=False)
        if not fv_cand.exists():
            if not is_strict:
                finalize_values = {"case_id": case_data.get("case_id"), "status": "completed"}
                warnings.append("Optional --finalize-values path not found in open mode; proceeded with default contract values.")
            else:
                raise FileNotFoundError("Path does not exist: " + str(fv_cand))
        else:
            parsed_fv = json.loads(fv_cand.read_text(encoding="utf-8"))
            if not isinstance(parsed_fv, dict):
                raise ValueError("--finalize-values file must contain a JSON object.")
            finalize_values = parsed_fv

    # Collect soft advisories and metadata from prior scrub/verify reports if present.
    source_work = ensure_safe_path(work_dir, must_exist=True, allow_dir=True) if work_dir else out_root
    scrub_meta = {}  # type: Dict[str, Any]
    verify_meta = {}  # type: Dict[str, Any]
    for rep_name in ("scrub_report.json", "verify_report.json"):
        rp = source_work / rep_name
        if rp.exists() and not os.path.islink(str(rp)):
            try:
                rep_obj = json.loads(rp.read_text(encoding="utf-8"))
                if rep_name == "scrub_report.json" and isinstance(rep_obj, dict):
                    scrub_meta = rep_obj
                elif rep_name == "verify_report.json" and isinstance(rep_obj, dict):
                    verify_meta = rep_obj
                for w in rep_obj.get("warnings", []):
                    if w not in warnings:
                        warnings.append(str(w))
            except Exception:
                pass

    # Determine manifest filename (default canonical result.json) and optional strict-mode file mappings.
    manifest_name = str(finalize_values.get("manifest_filename") or "result.json")
    raw_fm = finalize_values.get("file_mappings")
    if raw_fm is None:
        raw_fm = finalize_values.get("file_mapping")
    file_mappings = raw_fm or {}
    if not isinstance(file_mappings, dict):
        raise ValueError("finalize_values.file_mappings must be an object mapping target->source.")

    # Pre-validate paths and planned files BEFORE writing anything (atomic refusal on failure).
    planned_copies = []  # type: List[Tuple[Path, Path, str]]
    mapped_targets_set = set()  # type: set
    for target_rel, src_rel in sorted(file_mappings.items()):
        if Path(str(target_rel)).is_absolute() or ".." in Path(str(target_rel)).parts:
            raise PathSecurityError("Target file_mapping escapes output directory: " + str(target_rel))
        norm_rel = str(target_rel).replace("\\", "/").lstrip("./")
        dst_path = ensure_safe_path(out_root / norm_rel, allowed_root=out_root, must_exist=False)
        src_candidate = Path(str(src_rel))
        if not src_candidate.is_absolute():
            src_path = ensure_safe_path(source_work / src_candidate, allowed_root=source_work, must_exist=True)
        else:
            src_path = ensure_safe_path(src_candidate, must_exist=True)
        planned_copies.append((src_path, dst_path, norm_rel))
        mapped_targets_set.add(norm_rel)

    # Open mode auto-staging: copy produced deliverables from source_work into out_root.
    # When output_contract.required_files is explicitly declared, stage ONLY required_files,
    # explicit file_mappings targets, and the 4 core CSV ledgers (avoiding unrequested bulky JSONs).
    # When required_files is absent/empty, stage all regular produced deliverables as before.
    required_files_raw = contract.get("required_files") or []
    required_files_norm = {
        str(f).replace("\\", "/").lstrip("./")
        for f in required_files_raw
        if str(f).strip()
    }
    open_allow_set = (required_files_norm | _CORE_LEDGER_FILES) if required_files_norm else None

    if (not is_strict) and work_dir is not None and source_work.resolve() != out_root.resolve():
        skip_names = {"finalize_report.json", manifest_name.replace("\\", "/")}
        for dirpath, dirnames, filenames in os.walk(str(source_work), followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d != "__pycache__" and not os.path.islink(str(Path(dirpath) / d))
            )
            for fname in sorted(filenames):
                if fname.startswith(".tmp_") or fname.startswith("."):
                    continue
                src_f = Path(dirpath) / fname
                if os.path.islink(str(src_f)) or not src_f.is_file():
                    continue
                rel_posix = src_f.resolve().relative_to(source_work.resolve()).as_posix()
                if rel_posix in skip_names or rel_posix in mapped_targets_set:
                    continue
                if open_allow_set is not None and rel_posix not in open_allow_set:
                    continue
                dst_f = ensure_safe_path(out_root / rel_posix, allowed_root=out_root, must_exist=False)
                planned_copies.append((src_f, dst_f, rel_posix))
                mapped_targets_set.add(rel_posix)

    manifest_target = ensure_safe_path(out_root / manifest_name, allowed_root=out_root, must_exist=False)
    existing_rel = []  # type: List[str]
    for p in sorted(out_root.rglob("*")):
        if os.path.islink(str(p)):
            raise PathSecurityError("Symlink detected inside output directory: " + str(p))
        if p.is_file() and not p.name.startswith(".tmp_"):
            existing_rel.append(p.relative_to(out_root).as_posix())

    planned_rel = sorted(set(existing_rel + [item[2] for item in planned_copies] + [manifest_name.replace("\\", "/")]))

    # Pre-populate standard summary fields so common open-mode keys converge automatically.
    cleaning_rules_obj = {
        "dedup_policy": scrub_meta.get("dedup_policy", "retain_with_flag"),
        "missing_policy": "retain_blank_never_zero_fill",
        "true_zero_policy": "preserve_physical_zeros",
        "unit_conversions": scrub_meta.get("unit_conversions", {}),
        "rows_in": scrub_meta.get("rows_in"),
        "rows_out": scrub_meta.get("rows_out"),
        "ledger_counts": scrub_meta.get("ledger_counts", {}),
    }
    summary_str = (
        "Finalized %d deliverable(s) in %s mode (rows_in=%s, rows_out=%s, verified=%s)."
        % (
            len(planned_rel),
            "strict" if is_strict else "open",
            str(scrub_meta.get("rows_in", "n/a")),
            str(scrub_meta.get("rows_out", "n/a")),
            str(verify_meta.get("verified", scrub_meta.get("double_run_replay", {}).get("zero_drift", "n/a"))),
        )
    )
    eval_values = dict(finalize_values)
    eval_values.setdefault("deliverables", planned_rel)
    eval_values.setdefault("summary", summary_str)
    eval_values.setdefault("cleaning_rules", cleaning_rules_obj)

    contract_eval = evaluate_output_contract(case_data, produced_files=planned_rel, finalize_values=eval_values)

    for w in contract_eval.get("warnings", []):
        if str(w) not in warnings:
            warnings.append(str(w))

    hard_fail = bool(contract_eval["errors"]) or (is_strict and not contract_eval["contract_valid"])
    if hard_fail:
        error_payload = {
            "status": "error",
            "case_id": finalize_values.get("case_id"),
            "contract_valid": False,
            "output_contract": contract_eval,
            "output_contract_check": contract_eval["output_contract_check"],
            "errors": contract_eval["errors"],
            "warnings": warnings,
        }
        return 1, error_payload

    # Execute verified streaming atomic copies & canonical result.json / manifest write (idempotent across reruns).
    mapped_hashes = {}  # type: Dict[str, str]
    for src_path, dst_path, rel_name in planned_copies:
        if src_path.resolve() != dst_path.resolve():
            atomic_copy_file(src_path, dst_path, allowed_root=out_root)
        mapped_hashes[rel_name] = sha256_file(dst_path)

    for w in finalize_values.get("warnings", []):
        if str(w) not in warnings:
            warnings.append(str(w))

    # Resolve input_dir for streaming 5D provenance sources{} scan.
    eff_input_dir = None  # type: Optional[Path]
    if input_dir is not None and Path(str(input_dir)).is_dir():
        eff_input_dir = Path(str(input_dir))
    elif case_json_path is not None and Path(str(case_json_path)).parent.is_dir():
        eff_input_dir = Path(str(case_json_path)).parent
    elif scrub_meta.get("source_path") and Path(str(scrub_meta["source_path"])).parent.is_dir():
        eff_input_dir = Path(str(scrub_meta["source_path"])).parent
    elif Path("/input").is_dir():
        eff_input_dir = Path("/input")

    sources_map = _scan_input_sources(eff_input_dir, exclude_dirs=(out_root, source_work))
    change_record, artifact_sha256 = _scan_output_change_record(
        out_root, exclude_names=(manifest_name, "result.json")
    )

    overlay_fields = _flatten_finalize_values(finalize_values)
    user_uncertainty = overlay_fields.get("uncertainty")
    if isinstance(user_uncertainty, str) and user_uncertainty.strip():
        uncertainty_str = user_uncertainty.strip()
    else:
        warn_summary = ("; ".join(warnings[:4])) if warnings else "none"
        uncertainty_str = (
            "Tabular scrubbing preserves physical zeros and blanks missing/sentinel cells without imputation; "
            "statistical/sensor calibration uncertainty beyond recorded table values is not inferred "
            "(dedup_policy=%s, rows_in=%s, rows_cleaned=%s, warnings=%s)."
            % (
                str(scrub_meta.get("dedup_policy", "retain_with_flag")),
                str(scrub_meta.get("rows_in", "n/a")),
                str(scrub_meta.get("rows_cleaned", scrub_meta.get("rows_out", "n/a"))),
                warn_summary,
            )
        )

    manifest_payload = {
        "summary": summary_str,
        "cleaning_rules": cleaning_rules_obj,
        "deliverables": planned_rel,
    }  # type: Dict[str, Any]
    manifest_payload.update(overlay_fields)
    if (not is_strict) and isinstance(contract.get("fields"), dict):
        fields_sub = {}  # type: Dict[str, Any]
        for fk in sorted(contract["fields"].keys()):
            if fk in overlay_fields:
                fields_sub[fk] = overlay_fields[fk]
            elif fk in manifest_payload:
                fields_sub[fk] = manifest_payload[fk]
        manifest_payload["fields"] = fields_sub

    resolved_case_id = (
        finalize_values.get("case_id")
        if finalize_values.get("case_id") is not None
        else (
            finalize_values.get("values", {}).get("case_id")
            if isinstance(finalize_values.get("values"), dict) and finalize_values["values"].get("case_id") is not None
            else case_data.get("case_id")
        )
    )
    manifest_payload.update(
        {
            "status": "completed",
            "case_id": resolved_case_id,
            "contract_valid": bool(contract_eval["contract_valid"]),
            "sources": sources_map,
            "uncertainty": uncertainty_str,
            "change_record": change_record,
            "artifact_sha256": artifact_sha256,
            "artifacts": planned_rel,
            "deliverables": planned_rel,
            "values": overlay_fields,
            "mapped_files_sha256": mapped_hashes,
            "output_contract": contract_eval,
            "output_contract_check": contract_eval["output_contract_check"],
            "warnings": warnings,
        }
    )
    atomic_write_text(
        manifest_target,
        json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n",
        allowed_root=out_root,
    )
    manifest_payload["manifest_path"] = str(manifest_target)
    manifest_payload["manifest_sha256"] = sha256_file(manifest_target)
    if work_dir is not None and source_work.resolve() != out_root.resolve():
        atomic_write_text(
            source_work / "finalize_report.json",
            json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n",
            allowed_root=source_work,
        )
    return 0, manifest_payload
