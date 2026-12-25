import sys; sys.dont_write_bytecode = True
"""Safe file I/O, dataset loading, SHA-256 lineage hashing, and PNG/YAML helpers."""

import csv
import hashlib
import json
import math
import os
import secrets
import shutil
import statistics
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

try:
    import yaml as _yaml
    HAS_YAML = True
except ImportError:
    _yaml = None
    HAS_YAML = False


class PathSecurityError(ValueError):
    """Raised when a path uses symlinks or escapes its allowed workspace root."""


MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "-999", "-9999"}


def make_temp_dir(prefix: str = "ocean_fig_") -> Path:
    """Create a unique temporary directory using gettempdir and random hex."""
    base = Path(tempfile.gettempdir()).resolve()
    target = base / (prefix + secrets.token_hex(6))
    target.mkdir(parents=True, exist_ok=True)
    return target


def cleanup_temp_dir(path: Optional[Union[str, Path]]) -> None:
    """Remove a temporary directory cleanly, ignoring missing paths."""
    if path is None:
        return
    shutil.rmtree(str(path), ignore_errors=True)


def _check_no_symlink_components(path: Path, stop_at: Optional[Path] = None) -> None:
    """Inspect existing path components for symlinks."""
    norm = Path(os.path.abspath(str(path)))
    stop_norm = Path(os.path.abspath(str(stop_at))) if stop_at is not None else None
    cur = norm
    visited = set()
    while str(cur) not in visited:
        visited.add(str(cur))
        if os.path.islink(str(cur)):
            raise PathSecurityError("Symlink path rejected: {}".format(cur))
        if stop_norm is not None and cur == stop_norm:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def ensure_safe_path(
    path: Union[str, Path],
    allowed_root: Optional[Union[str, Path]] = None,
    allow_missing: bool = True,
) -> Path:
    """Validate that path contains no symlinks and stays inside allowed_root."""
    raw_str = str(path)
    if "\x00" in raw_str:
        raise PathSecurityError("Null byte in path rejected.")
    raw_path = Path(raw_str)
    root_path: Optional[Path] = None
    if allowed_root is not None:
        root_candidate = Path(str(allowed_root))
        if os.path.islink(str(root_candidate)):
            raise PathSecurityError("Allowed root itself is a symlink: {}".format(root_candidate))
        root_path = root_candidate.resolve()

    if allowed_root is not None and not raw_path.is_absolute():
        candidate = root_path / raw_path  # type: ignore[operator]
    else:
        candidate = raw_path

    _check_no_symlink_components(candidate, stop_at=root_path)

    resolved = candidate.resolve()
    if root_path is not None:
        try:
            resolved.relative_to(root_path)
        except ValueError as exc:
            raise PathSecurityError(
                "Path escapes allowed root {}: {}".format(root_path, raw_str)
            ) from exc

    if not allow_missing and not resolved.exists():
        raise FileNotFoundError("Required path does not exist: {}".format(resolved))
    return resolved


def atomic_write_bytes(
    target: Union[str, Path],
    data: bytes,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write raw bytes to target via sibling temp file and os.replace."""
    safe_target = ensure_safe_path(target, allowed_root=allowed_root, allow_missing=True)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(safe_target.parent, stop_at=Path(str(allowed_root)).resolve() if allowed_root else None)
    tmp_path = safe_target.parent / (".{}.tmp.{}".format(safe_target.name, secrets.token_hex(6)))
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(safe_target))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return safe_target


def atomic_write_text(
    target: Union[str, Path],
    text: str,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write UTF-8 no-BOM LF text."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return atomic_write_bytes(target, normalized.encode("utf-8"), allowed_root=allowed_root)


def atomic_write_json(
    target: Union[str, Path],
    payload: Any,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write canonical UTF-8 LF JSON with deterministic key ordering."""
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    return atomic_write_text(target, text, allowed_root=allowed_root)


def compute_file_sha256(path: Union[str, Path]) -> str:
    """Compute exact SHA-256 hex digest of raw file bytes."""
    p = ensure_safe_path(path, allow_missing=False)
    hasher = hashlib.sha256()
    with open(str(p), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _parse_number(val: Any) -> Optional[float]:
    """Try parsing a scalar value into a finite float."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    text = str(val).strip()
    if text.lower() in MISSING_TOKENS:
        return None
    try:
        fval = float(text)
    except ValueError:
        return None
    return fval if math.isfinite(fval) else None


def load_tabular_data(path: Union[str, Path]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Load CSV, TSV, or JSON tabular data into (columns, rows)."""
    p = ensure_safe_path(path, allow_missing=False)
    suffix = p.suffix.lower()
    raw_text = p.read_bytes().decode("utf-8-sig")
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    if suffix == ".json":
        obj = json.loads(raw_text)
        records: List[Dict[str, Any]] = []
        if isinstance(obj, list):
            records = [dict(item) for item in obj if isinstance(item, dict)]
        elif isinstance(obj, dict):
            if isinstance(obj.get("data"), list):
                records = [dict(item) for item in obj["data"] if isinstance(item, dict)]
            elif isinstance(obj.get("rows"), list):
                records = [dict(item) for item in obj["rows"] if isinstance(item, dict)]
            else:
                keys = list(obj.keys())
                if keys and all(isinstance(obj[k], list) for k in keys):
                    length = min(len(obj[k]) for k in keys)
                    for idx in range(length):
                        records.append({k: obj[k][idx] for k in keys})
                else:
                    records = [obj]
        cols: List[str] = []
        seen = set()
        for rec in records:
            for k in rec.keys():
                ks = str(k)
                if ks not in seen:
                    seen.add(ks)
                    cols.append(ks)
        return cols, records

    delimiter = "\t" if suffix == ".tsv" else ","
    lines = [ln for ln in raw_text.split("\n") if ln.strip() != ""]
    if not lines:
        return [], []
    reader = csv.DictReader(lines, delimiter=delimiter)
    cols = [c.strip() for c in (reader.fieldnames or []) if c is not None]
    rows: List[Dict[str, Any]] = []
    for raw_row in reader:
        cleaned: Dict[str, Any] = {}
        for k, v in raw_row.items():
            if k is None:
                continue
            key = k.strip()
            cleaned[key] = v.strip() if isinstance(v, str) else v
        rows.append(cleaned)
    return cols, rows


def compute_canonical_data_hash(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
) -> str:
    """Compute a canonical SHA-256 digest over normalized tabular data."""
    sorted_cols = sorted(str(c) for c in columns)
    canonical_rows: List[List[Any]] = []
    for row in rows:
        out_row: List[Any] = []
        for col in sorted_cols:
            raw = row.get(col)
            num = _parse_number(raw)
            if num is not None:
                out_row.append(round(num, 10))
            else:
                text = "" if raw is None else str(raw).strip()
                out_row.append(None if text.lower() in MISSING_TOKENS else text)
        canonical_rows.append(out_row)
    payload = json.dumps(
        {"columns": sorted_cols, "rows": canonical_rows},
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_source_hashes(path: Union[str, Path]) -> Dict[str, str]:
    """Return both canonical tabular data_hash and exact source_file_sha256."""
    p = ensure_safe_path(path, allow_missing=False)
    file_sha = compute_file_sha256(p)
    cols, rows = load_tabular_data(p)
    data_hash = compute_canonical_data_hash(cols, rows)
    return {
        "data_hash": data_hash,
        "source_file_sha256": file_sha,
    }


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    """Compute linear-interpolated quantile on a non-empty sorted float sequence."""
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def summarize_dataset(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compute column types, missingness, numeric distributions, and grouping summary."""
    col_summaries: Dict[str, Dict[str, Any]] = {}
    numeric_cols: List[str] = []
    categorical_cols: List[str] = []

    for col in columns:
        nums: List[float] = []
        cats: List[str] = []
        missing = 0
        for row in rows:
            raw = row.get(col)
            if raw is None or str(raw).strip().lower() in MISSING_TOKENS:
                missing += 1
                continue
            parsed = _parse_number(raw)
            if parsed is not None:
                nums.append(parsed)
            else:
                cats.append(str(raw).strip())

        non_missing = len(nums) + len(cats)
        if non_missing > 0 and len(cats) == 0:
            svals = sorted(nums)
            mean_val = sum(svals) / len(svals)
            sd_val = statistics.stdev(svals) if len(svals) >= 2 else 0.0
            med_val = _quantile(svals, 0.5)
            q25 = _quantile(svals, 0.25)
            q75 = _quantile(svals, 0.75)
            col_summaries[col] = {
                "dtype": "numeric",
                "count": len(svals),
                "missing": missing,
                "min": round(svals[0], 6),
                "max": round(svals[-1], 6),
                "mean": round(mean_val, 6),
                "sd": round(sd_val, 6),
                "median": round(med_val, 6),
                "q25": round(q25, 6),
                "q75": round(q75, 6),
                "iqr": round(q75 - q25, 6),
                "unique_count": len(set(svals)),
            }
            numeric_cols.append(col)
        else:
            all_text = [str(row.get(col, "")).strip() for row in rows if row.get(col) is not None and str(row.get(col)).strip().lower() not in MISSING_TOKENS]
            counts: Dict[str, int] = {}
            for item in all_text:
                counts[item] = counts.get(item, 0) + 1
            col_summaries[col] = {
                "dtype": "categorical",
                "count": len(all_text),
                "missing": missing,
                "unique_count": len(counts),
                "value_counts": dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]),
            }
            categorical_cols.append(col)

    return {
        "row_count": len(rows),
        "column_count": len(columns),
        "columns": list(columns),
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "column_summaries": col_summaries,
    }


def _parse_simple_yaml_scalar(raw: str) -> Any:
    """Parse a scalar value in the stdlib YAML fallback parser."""
    text = raw.strip()
    if text == "" or text.lower() in {"null", "~", "none"}:
        return None
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        return text[1:-1]
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        if "." in text or "e" in low:
            return float(text)
        return int(text)
    except ValueError:
        return text


def parse_yaml_safe(text: str) -> Any:
    """Parse YAML using PyYAML if available, else a clean stdlib subset parser."""
    if HAS_YAML and _yaml is not None:
        return _yaml.safe_load(text)

    lines = text.replace("\r\n", "\n").split("\n")
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Union[Dict[str, Any], List[Any]]]] = [(-1, root)]

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]

        if stripped.startswith("- "):
            item_str = stripped[2:].strip()
            if not isinstance(container, list):
                continue
            if ":" in item_str and not item_str.startswith(("'", '"')):
                k, v = item_str.split(":", 1)
                entry: Dict[str, Any] = {k.strip(): _parse_simple_yaml_scalar(v)}
                container.append(entry)
                stack.append((indent + 2, entry))
            else:
                container.append(_parse_simple_yaml_scalar(item_str))
        elif ":" in stripped:
            k, v = stripped.split(":", 1)
            key = k.strip().strip('"').strip("'")
            val_str = v.strip()
            if not isinstance(container, dict):
                continue
            if val_str == "":
                # Peek ahead is avoided by creating a dict or list lazily via lookahead
                container[key] = {}
                stack.append((indent, container[key]))
            elif val_str.startswith("[") and val_str.endswith("]"):
                inner = val_str[1:-1].strip()
                items = [_parse_simple_yaml_scalar(x) for x in inner.split(",") if x.strip()] if inner else []
                container[key] = items
            else:
                container[key] = _parse_simple_yaml_scalar(val_str)

    # Convert empty dict placeholders followed by list items handled cleanly when needed
    return root


def discover_resources_yaml(
    input_dir: Optional[Union[str, Path]] = None,
    work_dir: Optional[Union[str, Path]] = None,
    extra_dirs: Optional[Sequence[Union[str, Path]]] = None,
) -> Dict[str, Any]:
    """Check all 3 standard resources.yaml locations plus custom relative paths."""
    candidates: List[Path] = [
        Path("/app/environment/resources.yaml"),
        Path("/input/environment/resources.yaml"),
        Path("inbox/environment/resources.yaml"),
    ]
    if input_dir is not None:
        in_p = Path(str(input_dir))
        candidates.append(in_p / "environment" / "resources.yaml")
        candidates.append(in_p.parent / "environment" / "resources.yaml")
        candidates.append(in_p / "inbox" / "environment" / "resources.yaml")
    if work_dir is not None:
        wk_p = Path(str(work_dir))
        candidates.append(wk_p / "environment" / "resources.yaml")
        candidates.append(wk_p.parent / "environment" / "resources.yaml")
    if extra_dirs:
        for extra in extra_dirs:
            ep = Path(str(extra))
            candidates.append(ep / "resources.yaml")
            candidates.append(ep / "environment" / "resources.yaml")

    checked: List[str] = []
    seen_str = set()
    found: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for cand in candidates:
        cand_str = str(cand)
        if cand_str in seen_str:
            continue
        seen_str.add(cand_str)
        checked.append(cand_str)
        try:
            if os.path.islink(cand_str):
                warnings.append("Skipped symlink resources.yaml candidate: {}".format(cand_str))
                continue
            if cand.exists() and cand.is_file():
                raw = cand.read_bytes().decode("utf-8-sig")
                parsed = parse_yaml_safe(raw)
                found.append({
                    "path": str(cand.resolve()),
                    "parsed": parsed,
                    "parser": "pyyaml" if HAS_YAML else "stdlib_subset",
                })
        except Exception as exc:
            warnings.append("Could not read resources.yaml {}: {}".format(cand_str, exc))

    return {
        "checked_paths": checked,
        "found_count": len(found),
        "found": found,
        "warnings": warnings,
    }


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Pack a single PNG chunk with length, type, data, and CRC-32."""
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def read_png_info_stdlib(png_path: Union[str, Path]) -> Dict[str, Any]:
    """Read PNG IHDR, pHYs DPI, and tEXt/iTXt chunks using pure Python stdlib."""
    p = ensure_safe_path(png_path, allow_missing=False)
    data = p.read_bytes()
    sig = b"\x89PNG\r\n\x1a\n"
    if len(data) < 33 or data[:8] != sig:
        return {"valid_png": False, "error": "Invalid PNG signature"}

    pos = 8
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    dpi_x: Optional[float] = None
    dpi_y: Optional[float] = None
    phys_unit: Optional[int] = None
    text_meta: Dict[str, str] = {}
    has_iend = False
    chunk_types: List[str] = []

    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + length
        if cdata_end + 4 > len(data):
            return {"valid_png": False, "error": "Truncated PNG chunk"}
        cdata = data[cdata_start:cdata_end]
        stored_crc = struct.unpack(">I", data[cdata_end:cdata_end + 4])[0]
        calc_crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        if stored_crc != calc_crc:
            return {"valid_png": False, "error": "PNG CRC mismatch in chunk {}".format(ctype.decode("latin1", errors="replace"))}

        cname = ctype.decode("latin1", errors="replace")
        chunk_types.append(cname)
        if ctype == b"IHDR" and len(cdata) == 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", cdata[:10])
        elif ctype == b"pHYs" and len(cdata) == 9:
            ppu_x, ppu_y, unit = struct.unpack(">IIB", cdata)
            phys_unit = unit
            if unit == 1:
                dpi_x = round(ppu_x * 0.0254, 2)
                dpi_y = round(ppu_y * 0.0254, 2)
        elif ctype == b"tEXt" and b"\x00" in cdata:
            k_bytes, v_bytes = cdata.split(b"\x00", 1)
            text_meta[k_bytes.decode("latin1", errors="replace")] = v_bytes.decode("latin1", errors="replace")
        elif ctype == b"iTXt" and b"\x00" in cdata:
            parts = cdata.split(b"\x00", 5)
            if len(parts) >= 6:
                text_meta[parts[0].decode("utf-8", errors="replace")] = parts[5].decode("utf-8", errors="replace")
        elif ctype == b"IEND":
            has_iend = True
            break
        pos = cdata_end + 4

    return {
        "valid_png": has_iend and width > 0 and height > 0,
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "phys_unit": phys_unit,
        "metadata": text_meta,
        "chunks": chunk_types,
    }


def upsert_png_metadata_and_dpi(
    png_path: Union[str, Path],
    metadata: Dict[str, str],
    dpi: Optional[int] = None,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Ensure a PNG file contains exact pHYs DPI and tEXt metadata chunks."""
    p = ensure_safe_path(png_path, allowed_root=allowed_root, allow_missing=False)
    data = p.read_bytes()
    sig = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(sig):
        raise ValueError("Cannot update metadata on invalid PNG: {}".format(p))

    chunks_out: List[bytes] = [sig]
    pos = 8
    meta_keys = set(metadata.keys())
    phys_written = False

    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        cdata = data[pos + 8:pos + 8 + length]
        raw_chunk = data[pos:pos + 12 + length]
        pos = pos + 12 + length

        if ctype == b"pHYs" and dpi is not None:
            ppu = int(round(dpi / 0.0254))
            chunks_out.append(_png_chunk(b"pHYs", struct.pack(">IIB", ppu, ppu, 1)))
            phys_written = True
            continue

        if ctype == b"tEXt" and b"\x00" in cdata:
            k_str = cdata.split(b"\x00", 1)[0].decode("latin1", errors="replace")
            if k_str in meta_keys:
                continue

        if ctype == b"IEND":
            if dpi is not None and not phys_written:
                ppu = int(round(dpi / 0.0254))
                chunks_out.append(_png_chunk(b"pHYs", struct.pack(">IIB", ppu, ppu, 1)))
                phys_written = True
            for k in sorted(metadata.keys()):
                v = str(metadata[k])
                payload = k.encode("latin1", errors="replace") + b"\x00" + v.encode("latin1", errors="replace")
                chunks_out.append(_png_chunk(b"tEXt", payload))
            chunks_out.append(raw_chunk)
            break

        chunks_out.append(raw_chunk)
        if ctype == b"IHDR" and dpi is not None and not phys_written:
            ppu = int(round(dpi / 0.0254))
            chunks_out.append(_png_chunk(b"pHYs", struct.pack(">IIB", ppu, ppu, 1)))
            phys_written = True

    return atomic_write_bytes(p, b"".join(chunks_out), allowed_root=allowed_root)
