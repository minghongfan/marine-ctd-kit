import sys; sys.dont_write_bytecode = True
"""Workspace inspection, 3-path resources.yaml discovery, explicit --spec precedence,
dual-mode output_contract validation, --finalize-values verification, symlink/path-escape
guards, and atomic idempotent writes.
"""

import json
import os
import re
import secrets
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

try:
    import yaml as _pyyaml  # type: ignore
except ImportError:
    _pyyaml = None

from core.svg_compose import available_backends, canonical_sha256, file_sha256, load_terms_table
from core.svg_geometry import classify_svg_asset
from core.svg_paint import DEFAULT_MARINE_PALETTE, DEFAULT_STROKE_WIDTHS, DEFAULT_TYPOGRAPHY

STANDARD_RESOURCES_YAML_PATHS: Tuple[str, ...] = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)

IGNORED_DIR_NAMES: Set[str] = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "work",
    "out",
    "output",
    "outputs",
}


class ContractError(ValueError):
    """Raised when a hard contract, path security, or finalize validation rule fails."""


def parse_simple_yaml(text: str) -> Any:
    """Parse YAML using PyYAML if available, else a robust pure-stdlib subset parser."""
    if _pyyaml is not None:
        try:
            loaded = _pyyaml.safe_load(text)
            return loaded if loaded is not None else {}
        except Exception:
            pass

    # Pure-stdlib YAML subset parser supporting nested dicts, lists, comments, and scalars
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens: List[Tuple[int, str]] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Strip inline comment outside quotes
        if "#" in raw_line and not (stripped.startswith('"') or stripped.startswith("'")):
            in_q: Optional[str] = None
            cut = len(raw_line)
            for idx, ch in enumerate(raw_line):
                if ch in ('"', "'") and in_q is None:
                    in_q = ch
                elif ch == in_q:
                    in_q = None
                elif ch == "#" and in_q is None and idx > 0 and raw_line[idx - 1].isspace():
                    cut = idx
                    break
            raw_line = raw_line[:cut].rstrip()
        if not raw_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        tokens.append((indent, raw_line.strip()))

    def parse_scalar(raw: str) -> Any:
        s = raw.strip()
        if not s or s.lower() in ("null", "~", "none"):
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
            return [parse_scalar(x) for x in inner.split(",")]
        try:
            if "." in s:
                return float(s)
            return int(s)
        except ValueError:
            return s

    def parse_block(start_idx: int, min_indent: int) -> Tuple[Any, int]:
        if start_idx >= len(tokens):
            return {}, start_idx
        is_list = tokens[start_idx][1].startswith("- ") or tokens[start_idx][1] == "-"
        if is_list:
            out_list: List[Any] = []
            i = start_idx
            while i < len(tokens):
                ind, txt = tokens[i]
                if ind < min_indent:
                    break
                if ind > min_indent:
                    break
                if not (txt.startswith("- ") or txt == "-"):
                    break
                item_body = txt[2:].strip() if txt.startswith("- ") else ""
                if not item_body:
                    val, i = parse_block(i + 1, ind + 1)
                    out_list.append(val)
                elif ":" in item_body and not item_body.startswith(('"', "'")):
                    k_part, v_part = item_body.split(":", 1)
                    obj: Dict[str, Any] = {k_part.strip(): parse_scalar(v_part) if v_part.strip() else None}
                    i += 1
                    if i < len(tokens) and tokens[i][0] > ind:
                        extra, i = parse_block(i, tokens[i][0])
                        if isinstance(extra, dict):
                            obj.update(extra)
                    out_list.append(obj)
                else:
                    out_list.append(parse_scalar(item_body))
                    i += 1
            return out_list, i

        out_dict: Dict[str, Any] = {}
        i = start_idx
        while i < len(tokens):
            ind, txt = tokens[i]
            if ind < min_indent:
                break
            if ind > min_indent:
                i += 1
                continue
            if ":" not in txt:
                i += 1
                continue
            key, rest = txt.split(":", 1)
            k = key.strip().strip('"').strip("'")
            v_str = rest.strip()
            if v_str:
                out_dict[k] = parse_scalar(v_str)
                i += 1
            else:
                if i + 1 < len(tokens) and tokens[i + 1][0] > ind:
                    child_val, i = parse_block(i + 1, tokens[i + 1][0])
                    out_dict[k] = child_val
                else:
                    out_dict[k] = None
                    i += 1
        return out_dict, i

    if not tokens:
        return {}
    parsed, _ = parse_block(0, tokens[0][0])
    return parsed


def is_path_within_root(target: Path, root: Path) -> bool:
    """Strictly verify target resolves inside root and contains no symlink escapes."""
    root_res = root.resolve()
    # Reject explicit parent traversal components in un-resolved relative checks
    try:
        target_res = target.resolve()
    except OSError:
        return False

    try:
        target_res.relative_to(root_res)
    except ValueError:
        return False

    # Check symlink on target and every intermediate path component inside root
    cur = target
    checked: Set[str] = set()
    while True:
        key = str(cur)
        if key in checked:
            break
        checked.add(key)
        if cur.is_symlink():
            return False
        try:
            if cur.resolve() == root_res:
                break
        except OSError:
            return False
        if cur.parent == cur:
            break
        cur = cur.parent
    return True


def validate_safe_output_path(root: Path, rel_or_abs: str) -> Path:
    """Resolve an output target strictly inside root; reject symlinks and path traversal."""
    raw_str = str(rel_or_abs).strip()
    if not raw_str:
        raise ContractError("Empty output path is forbidden")
    normalized = raw_str.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if ".." in parts:
        raise ContractError("PATH_ESCAPE_REJECTED: parent traversal '..' in {}".format(raw_str))

    cand = Path(raw_str)
    if not cand.is_absolute():
        cand = root / cand
    if cand.is_symlink():
        raise ContractError("SYMLINK_REJECTED: output target is a symlink: {}".format(cand))
    if not is_path_within_root(cand, root):
        raise ContractError("PATH_ESCAPE_REJECTED: {} escapes root {}".format(cand, root))
    return cand


def atomic_write_text(dest: Path, content: str, root: Optional[Path] = None) -> str:
    """Atomically write UTF-8 LF text via sibling temp file + os.replace; reject symlinks."""
    if root is not None:
        validate_safe_output_path(root, str(dest))
    elif dest.is_symlink():
        raise ContractError("SYMLINK_REJECTED: {}".format(dest))

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.is_symlink():
        raise ContractError("SYMLINK_REJECTED: parent directory is a symlink: {}".format(dest.parent))

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    tmp_name = ".{}.tmp.{}".format(dest.name, secrets.token_hex(6))
    tmp_path = dest.parent / tmp_name
    try:
        with tmp_path.open("wb") as fh:
            fh.write(normalized.encode("utf-8"))
        os.replace(str(tmp_path), str(dest))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return file_sha256(dest)


def discover_resources_yaml(
    root: Path,
    extra_paths: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Inspect all 3 canonical Harbor resources.yaml paths plus relative workspace paths."""
    candidates: List[Path] = []
    seen: Set[str] = set()

    def add_cand(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    # All 3 standard Harbor/Bench paths (absolute + root-relative virtual mapping)
    for sp in STANDARD_RESOURCES_YAML_PATHS:
        if sp.startswith("/"):
            add_cand(Path(sp))
            add_cand(root / sp.lstrip("/"))
        else:
            add_cand(root / sp)

    add_cand(root / "environment" / "resources.yaml")
    add_cand(root / "resources.yaml")
    for ep in extra_paths or []:
        ep_obj = Path(ep)
        add_cand(ep_obj if ep_obj.is_absolute() else (root / ep_obj))

    found: List[Dict[str, Any]] = []
    for cand in candidates:
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            try:
                parsed = parse_simple_yaml(cand.read_text(encoding="utf-8"))
                found.append({"path": str(cand), "parsed": parsed})
            except Exception as exc:
                found.append({"path": str(cand), "error": str(exc), "parsed": {}})
    return found


def default_work_dir(root: Path, requested_work_dir: Optional[str] = None) -> Path:
    """Resolve work directory, honoring explicit --work-dir or /app/work when available."""
    if requested_work_dir:
        return Path(requested_work_dir)
    app_dir = Path("/app")
    if app_dir.exists() and app_dir.is_dir() and os.access(str(app_dir), os.W_OK):
        return app_dir / "work"
    return root / "work"


def inspect_workspace(
    root: Path,
    work_dir: Optional[Path] = None,
    extra_resources_paths: Optional[Sequence[str]] = None,
    write_artifacts: bool = True,
) -> Dict[str, Any]:
    """Read-only discovery of series SVGs, icon SVGs, case.json, task.md, terms, and resources.yaml.

    Writes series_digest.md and series.starter.json to work_dir (default /app/work or <root>/work).
    """
    root_res = root.resolve()
    wdir = work_dir if work_dir is not None else default_work_dir(root_res)

    series_svgs: List[Dict[str, Any]] = []
    icon_svgs: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    case_path: Optional[Path] = None
    case_data: Dict[str, Any] = {}
    task_path: Optional[Path] = None
    task_text: str = ""
    terms_path: Optional[Path] = None
    terms_preview: Dict[str, str] = {}

    # Locate metadata files
    for cand in (root_res / "case.json", root_res / "inbox" / "case.json", root_res / "input" / "case.json"):
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            case_path = cand
            try:
                case_data = json.loads(cand.read_text(encoding="utf-8"))
            except Exception as exc:
                warnings.append({"code": "CASE_JSON_PARSE_WARN", "severity": "warning", "message": str(exc)})
            break

    for cand in (root_res / "task.md", root_res / "inbox" / "task.md", root_res / "input" / "task.md"):
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            task_path = cand
            task_text = cand.read_text(encoding="utf-8")
            break

    for cand in (
        root_res / "terms.csv",
        root_res / "terms.json",
        root_res / "inbox" / "terms.csv",
        root_res / "inbox" / "terms.json",
    ):
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            terms_path = cand
            terms_preview = load_terms_table(cand)
            break

    resources_found = discover_resources_yaml(root_res, extra_resources_paths)

    # Walk for SVG inputs (skip work/output/ignored dirs and reject symlink escapes)
    for dirpath, dirnames, filenames in os.walk(str(root_res)):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in IGNORED_DIR_NAMES and not d.startswith("."))
        for fname in sorted(filenames):
            if not fname.lower().endswith(".svg"):
                continue
            fpath = Path(dirpath) / fname
            if fpath.is_symlink() or not is_path_within_root(fpath, root_res):
                warnings.append(
                    {
                        "code": "SYMLINK_SKIPPED",
                        "severity": "warning",
                        "message": "Skipped symlink or external path: {}".format(fpath),
                    }
                )
                continue
            try:
                info = classify_svg_asset(fpath)
                info["rel_path"] = fpath.resolve().relative_to(root_res).as_posix()
                if info["kind"] == "icon":
                    icon_svgs.append(info)
                else:
                    series_svgs.append(info)
            except ET.ParseError as exc:
                warnings.append(
                    {
                        "code": "SVG_PARSE_WARNING",
                        "severity": "warning",
                        "message": "Could not parse {}: {}".format(fname, exc),
                    }
                )

    # Recommend channel
    if series_svgs:
        recommended_channel = "sync"
    else:
        recommended_channel = "compose"

    starter_spec: Dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": case_data.get("case_id") or "svg-series-001",
        "channel": recommended_channel,
        "series_svgs": [s["rel_path"] for s in series_svgs],
        "icon_svgs": [i["rel_path"] for i in icon_svgs],
        "terms_path": str(terms_path.resolve().relative_to(root_res).as_posix()) if terms_path else None,
        "palette": dict(DEFAULT_MARINE_PALETTE),
        "typography": dict(DEFAULT_TYPOGRAPHY),
        "stroke_widths": dict(DEFAULT_STROKE_WIDTHS),
        "icon_bindings": [],
        "required_counts": case_data.get("required_counts", {}),
        "output_dir": "out",
        "output_contract": case_data.get("output_contract", {"mode": "open", "allowed_files": []}),
    }

    # Build human-readable series_digest.md
    digest_lines: List[str] = [
        "# Transect SVG Series Digest",
        "",
        "- Workspace root: `{}`".format(root_res.as_posix()),
        "- Case ID: `{}`".format(starter_spec["case_id"]),
        "- Recommended channel: `{}`".format(recommended_channel),
        "- Series SVGs discovered: {}".format(len(series_svgs)),
        "- Icon SVGs discovered: {}".format(len(icon_svgs)),
        "- Terms file: `{}` ({} entries)".format(starter_spec["terms_path"] or "none", len(terms_preview)),
        "- Resources YAML files found: {}".format(len(resources_found)),
        "",
        "## Series SVGs",
    ]
    if series_svgs:
        for s in series_svgs:
            vb = s["viewBox"]
            digest_lines.append(
                "- `{}` (viewBox {}x{}, texts={}, geoms={}, reasons={})".format(
                    s["rel_path"],
                    int(round(vb["width"])),
                    int(round(vb["height"])),
                    s["stats"]["text_count"],
                    s["stats"]["geom_count"],
                    ",".join(s["reasons"]),
                )
            )
    else:
        digest_lines.append("- None discovered (Path B `compose` recommended).")

    digest_lines.append("")
    digest_lines.append("## Icon SVGs")
    if icon_svgs:
        for ic in icon_svgs:
            vb = ic["viewBox"]
            digest_lines.append(
                "- `{}` (viewBox {}x{}, geoms={}, reasons={})".format(
                    ic["rel_path"],
                    int(round(vb["width"])),
                    int(round(vb["height"])),
                    ic["stats"]["geom_count"],
                    ",".join(ic["reasons"]),
                )
            )
    else:
        digest_lines.append("- None discovered.")

    digest_lines.append("")
    digest_lines.append("## Resources & Metadata")
    if resources_found:
        for rf in resources_found:
            digest_lines.append("- `{}`".format(rf["path"]))
    else:
        digest_lines.append("- No `resources.yaml` found across standard paths.")
    if task_path:
        first_line = task_text.strip().splitlines()[0] if task_text.strip() else ""
        digest_lines.append("- `task.md`: {}".format(first_line[:120]))

    digest_md = "\n".join(digest_lines) + "\n"
    digest_path = wdir / "series_digest.md"
    starter_path = wdir / "series.starter.json"

    if write_artifacts:
        wdir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(digest_path, digest_md)
        atomic_write_text(starter_path, json.dumps(starter_spec, indent=2, sort_keys=True) + "\n")

    return {
        "status": "completed",
        "root": str(root_res),
        "work_dir": str(wdir),
        "series_digest_path": str(digest_path),
        "starter_spec_path": str(starter_path),
        "series_svgs": series_svgs,
        "icon_svgs": icon_svgs,
        "case_path": str(case_path) if case_path else None,
        "case_data": case_data,
        "task_path": str(task_path) if task_path else None,
        "terms_path": str(terms_path) if terms_path else None,
        "terms_count": len(terms_preview),
        "resources_yaml": resources_found,
        "recommended_channel": recommended_channel,
        "backends": available_backends(),
        "warnings": warnings,
    }


def merge_spec_with_discovery(
    explicit_spec: Dict[str, Any],
    discovered_defaults: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Merge discovered defaults under explicit --spec without EVER overwriting explicit keys."""
    merged: Dict[str, Any] = {}
    trace: Dict[str, str] = {}

    all_keys = sorted(set(discovered_defaults.keys()) | set(explicit_spec.keys()))
    for k in all_keys:
        if k in explicit_spec:
            exp_val = explicit_spec[k]
            disc_val = discovered_defaults.get(k)
            if isinstance(exp_val, dict) and isinstance(disc_val, dict) and k in ("palette", "typography", "stroke_widths"):
                # Fill only unspecified subkeys; explicit subkeys always win
                sub = dict(disc_val)
                sub.update(exp_val)
                merged[k] = sub
                trace[k] = "explicit_spec_merged_subkeys"
            else:
                merged[k] = exp_val
                trace[k] = "explicit_spec"
        else:
            merged[k] = discovered_defaults[k]
            trace[k] = "auto_discovered"
    return merged, trace


def parse_output_contract(output_contract: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalize open vs strict output_contract, required_fields, and dict-valued path specs."""
    contract = output_contract if isinstance(output_contract, dict) else {}
    raw_allowed = contract.get("allowed_files") or []
    allowed_norm = sorted(
        set(str(x).replace("\\", "/").lstrip("./") for x in raw_allowed if str(x).strip())
    )
    explicit_mode = str(contract.get("mode", "")).strip().lower()
    if allowed_norm or explicit_mode == "strict_allowlist" or explicit_mode == "strict":
        mode = "strict_allowlist"
    else:
        mode = "open"

    required_files: List[str] = []
    required_fields: List[str] = []
    contracted_paths: Dict[str, str] = {}

    def _add_unique(lst: List[str], val: str) -> None:
        if val and val not in lst:
            lst.append(val)

    for item in (contract.get("required_files") or []):
        if isinstance(item, dict):
            pval = str(item.get("value") or item.get("path") or "").replace("\\", "/").lstrip("./")
            _add_unique(required_files, pval)
        else:
            _add_unique(required_files, str(item).replace("\\", "/").lstrip("./"))

    for key_name in ("required_fields", "required_keys", "mandatory_keys"):
        raw_rf = contract.get(key_name)
        if isinstance(raw_rf, list):
            for item in raw_rf:
                if str(item).strip():
                    _add_unique(required_fields, str(item).strip())
        elif isinstance(raw_rf, dict):
            for rk, rv in raw_rf.items():
                if isinstance(rv, dict) and str(rv.get("type", "")).strip().lower() == "path":
                    pval = str(rv.get("value") or rv.get("path") or "").replace("\\", "/").lstrip("./")
                    if pval:
                        contracted_paths[str(rk)] = pval
                        if rv.get("required", True) is not False:
                            _add_unique(required_files, pval)
                elif not isinstance(rv, dict) or rv.get("required", True) is not False:
                    _add_unique(required_fields, str(rk).strip())

    fields_obj = contract.get("fields")
    if isinstance(fields_obj, dict):
        for fk, fv in fields_obj.items():
            if isinstance(fv, dict) and fv.get("required") is True:
                _add_unique(required_fields, str(fk).strip())

    reserved = {
        "mode",
        "allowed_files",
        "required_files",
        "required_fields",
        "required_keys",
        "mandatory_keys",
        "fields",
        "case_id",
        "result_schema",
    }
    for k, v in contract.items():
        if k in reserved:
            continue
        if isinstance(v, dict) and str(v.get("type", "")).strip().lower() == "path":
            pval = str(v.get("value") or v.get("path") or "").replace("\\", "/").lstrip("./")
            if pval:
                contracted_paths[str(k)] = pval
                if v.get("required", True) is not False:
                    _add_unique(required_files, pval)

    return {
        "mode": mode,
        "allowed_files": allowed_norm,
        "required_files": sorted(set(required_files)),
        "required_fields": required_fields,
        "contracted_paths": contracted_paths,
        "raw": contract,
    }


def check_output_contract(
    output_dir: Path,
    produced_files: Sequence[Path],
    output_contract: Optional[Dict[str, Any]],
    values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate dual-mode output_contract (open mode vs strict allowed_files allowlist & required_fields)."""
    parsed = parse_output_contract(output_contract)
    mode = parsed["mode"]
    allowed_norm = parsed["allowed_files"]
    required_files = parsed["required_files"]
    required_fields = parsed["required_fields"]

    out_res = output_dir.resolve()
    produced_rel: List[str] = []
    for pf in produced_files:
        try:
            rel = pf.resolve().relative_to(out_res).as_posix()
        except ValueError:
            rel = pf.name
        produced_rel.append(rel)
    produced_set = set(produced_rel)

    missing_fields: List[str] = []
    if required_fields:
        if values is None:
            missing_fields = list(required_fields)
        else:
            flat_vals = dict(values)
            if isinstance(values.get("values"), dict):
                for nk, nv in values["values"].items():
                    flat_vals.setdefault(nk, nv)
            for rf in required_fields:
                v = flat_vals.get(rf)
                if v is None or (isinstance(v, str) and not v.strip()):
                    missing_fields.append(rf)

    if mode != "strict_allowlist" or not allowed_norm:
        req_set = set(required_files)
        missing_open_files = sorted(req_set - produced_set) if req_set else []
        needs_mapping = (len(missing_open_files) > 0) or (len(missing_fields) > 0)
        return {
            "mode": "open",
            "contract_valid": not needs_mapping,
            "needs_agent_mapping": needs_mapping,
            "allowed_files": [],
            "required_files": required_files,
            "required_fields": required_fields,
            "contracted_paths": parsed["contracted_paths"],
            "produced_files": sorted(produced_set),
            "unexpected_files": [],
            "missing_files": missing_open_files,
            "missing_required_fields": missing_fields,
        }

    allowed_set = set(allowed_norm)
    unexpected = sorted(produced_set - allowed_set)
    req_set = set(required_files) if required_files else allowed_set
    missing = sorted(req_set - produced_set)

    needs_mapping = (len(unexpected) > 0) or (len(missing) > 0) or (len(missing_fields) > 0)
    return {
        "mode": "strict_allowlist",
        "contract_valid": not needs_mapping,
        "needs_agent_mapping": needs_mapping,
        "allowed_files": allowed_norm,
        "required_files": sorted(req_set),
        "required_fields": required_fields,
        "contracted_paths": parsed["contracted_paths"],
        "produced_files": sorted(produced_set),
        "unexpected_files": unexpected,
        "missing_files": missing,
        "missing_required_fields": missing_fields,
    }


def validate_and_finalize(
    root: Path,
    output_dir: Path,
    finalize_values_path: Optional[Path] = None,
    expected_case_id: Optional[str] = None,
    output_contract: Optional[Dict[str, Any]] = None,
    mandatory_keys: Optional[Sequence[str]] = None,
    manifest_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate --finalize-values JSON (or open-mode defaults), check output_contract, and emit result.json."""
    parsed_oc = parse_output_contract(output_contract)
    if finalize_values_path is None:
        discovered_outputs = sorted(
            p.resolve().relative_to(output_dir.resolve()).as_posix()
            for p in output_dir.rglob("*")
            if p.is_file() and not p.is_symlink() and p.name not in ("result.json", "finalize_manifest.json")
        ) if output_dir.exists() else []
        values: Dict[str, Any] = {
            "case_id": str(expected_case_id or "svg-series-001"),
            "status": "completed",
            "outputs": discovered_outputs,
        }
    else:
        if not finalize_values_path.exists():
            raise ContractError("MISSING_FINALIZE_VALUES: {}".format(finalize_values_path))
        try:
            values = json.loads(finalize_values_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ContractError("INVALID_FINALIZE_JSON: {}".format(exc))
        if not isinstance(values, dict):
            raise ContractError("INVALID_FINALIZE_JSON: root must be a JSON object")

    req_keys = list(mandatory_keys or ("case_id", "status", "outputs"))
    missing_keys = [k for k in req_keys if k not in values or values[k] is None or values[k] == ""]
    if missing_keys:
        raise ContractError("MISSING_MANDATORY_KEY: {}".format(", ".join(missing_keys)))

    if expected_case_id and str(values.get("case_id")) != str(expected_case_id):
        raise ContractError(
            "CASE_ID_MISMATCH: expected '{}', got '{}'".format(expected_case_id, values.get("case_id"))
        )

    outputs_list = values.get("outputs")
    if not isinstance(outputs_list, list) or len(outputs_list) == 0:
        raise ContractError("MISSING_MANDATORY_KEY: 'outputs' must be a non-empty list")

    verified_outputs: List[Dict[str, Any]] = []
    produced_paths: List[Path] = []
    for item in outputs_list:
        rel_str = item["path"] if isinstance(item, dict) and "path" in item else str(item)
        safe_path = validate_safe_output_path(output_dir, rel_str)
        if not safe_path.exists():
            raise ContractError("MISSING_OUTPUT_FILE: {}".format(safe_path))
        produced_paths.append(safe_path)
        verified_outputs.append(
            {
                "path": safe_path.resolve().relative_to(output_dir.resolve()).as_posix(),
                "bytes": safe_path.stat().st_size,
                "sha256": file_sha256(safe_path),
            }
        )

    allow_result_json = (parsed_oc["mode"] != "strict_allowlist") or (
        "result.json" in set(parsed_oc["allowed_files"])
    ) or ("result.json" in set(parsed_oc["required_files"]))

    eval_paths = list(produced_paths)
    if allow_result_json and parsed_oc["mode"] == "strict_allowlist":
        res_cand = output_dir / "result.json"
        if res_cand not in eval_paths:
            eval_paths.append(res_cand)

    contract_check = check_output_contract(output_dir, eval_paths, output_contract, values=values)
    if not contract_check["contract_valid"]:
        return {
            "status": "failed_contract",
            "case_id": str(values["case_id"]),
            "contract_valid": False,
            "output_contract_check": contract_check,
            "verified_outputs": verified_outputs,
        }

    warnings_list = list(values.get("warnings") or []) if isinstance(values.get("warnings"), list) else []
    sorted_verified = sorted(verified_outputs, key=lambda r: r["path"])
    artifact_rels = [r["path"] for r in sorted_verified]
    if allow_result_json and "result.json" not in artifact_rels:
        artifact_rels = sorted(artifact_rels + ["result.json"])

    manifest_payload = {
        "schema_version": "1.0",
        "case_id": str(values["case_id"]),
        "status": "completed",
        "contract_valid": True,
        "output_contract_check": contract_check,
        "artifacts": artifact_rels,
        "verified_outputs": sorted_verified,
        "warnings": warnings_list,
        "values": values,
    }
    manifest_payload["manifest_sha256"] = canonical_sha256(manifest_payload)

    # Write canonical /app/output/result.json in open mode or when permitted by allowed_files/contract.
    result_json_path: Optional[Path] = None
    if allow_result_json:
        canonical_result: Dict[str, Any] = {}
        for k, v in values.items():
            if k not in ("output_contract_check", "values"):
                canonical_result[k] = v
        if isinstance(values.get("values"), dict):
            for k, v in values["values"].items():
                if k not in ("output_contract_check",):
                    canonical_result[k] = v
        canonical_result.update(
            {
                "schema_version": "1.0",
                "case_id": str(values["case_id"]),
                "status": "completed",
                "contract_valid": True,
                "output_contract_check": contract_check,
                "artifacts": artifact_rels,
                "verified_outputs": sorted_verified,
                "warnings": warnings_list,
                "values": values,
            }
        )
        result_json_path = validate_safe_output_path(output_dir, "result.json")
        atomic_write_text(
            result_json_path,
            json.dumps(canonical_result, indent=2, sort_keys=True) + "\n",
            root=output_dir,
        )

    # Keep finalize_manifest.json in manifest_dir / work_dir so strict allowlist stays clean.
    if manifest_dir is not None:
        m_root = manifest_dir
    elif contract_check["mode"] == "strict_allowlist":
        m_root = root / "work"
    else:
        m_root = root / "work"

    m_root.mkdir(parents=True, exist_ok=True)
    manifest_path = validate_safe_output_path(m_root, "finalize_manifest.json")
    atomic_write_text(manifest_path, json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n", root=m_root)

    ret: Dict[str, Any] = {
        "status": "completed",
        "case_id": str(values["case_id"]),
        "contract_valid": True,
        "output_contract_check": contract_check,
        "artifacts": artifact_rels,
        "verified_outputs": sorted_verified,
        "warnings": warnings_list,
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_payload["manifest_sha256"],
    }
    if result_json_path is not None:
        ret["result_json_path"] = str(result_json_path)
    return ret
