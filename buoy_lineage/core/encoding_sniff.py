import sys; sys.dont_write_bytecode = True
"""Multi-encoding tabular sniffer, read-only SQLite reader, and safe I/O helpers.

Supports marine biogeochemistry and CTD hydrography files in UTF-8-BOM,
UTF-16 (LE/BE with or without BOM), GB18030, UTF-8, CSV/TSV/semicolon/pipe
delimited tables, JSON/NDJSON records, and read-only SQLite archives.
"""

import contextlib
import csv
import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union


class PathSecurityError(ValueError):
    """Raised when a file path is a symlink, contains NUL bytes, or escapes root."""


_SQLITE_MAGIC = b"SQLite format 3\x00"
_SAFE_READONLY_PRAGMAS = frozenset(
    {"query_only", "table_info", "table_xinfo", "table_list"}
)
_DELIMITERS = (",", "\t", ";", "|")
_DEFAULT_TEXT_SENTINELS = frozenset(
    {"na", "n/a", "nan", "null", "none", ".", "--", "---", "n.a.", "missing"}
)
_DEFAULT_NUMERIC_SENTINELS = (
    Decimal("-999"),
    Decimal("-9999"),
    Decimal("9999"),
    Decimal("-99.9"),
    Decimal("99999"),
)
_JSON_CONTAINER_KEYS = (
    "records",
    "rows",
    "data",
    "observations",
    "casts",
    "measurements",
    "samples",
    "profiles",
    "items",
)


def make_isolated_tempdir(prefix: str = "buoy_tmp_") -> Path:
    """Create a fresh isolated temporary directory without forbidden helpers."""
    base = Path(tempfile.gettempdir()).resolve()
    for _ in range(16):
        candidate = base / (prefix + secrets.token_hex(6))
        if not candidate.exists():
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
    raise OSError("Unable to allocate unique isolated temporary directory.")


@contextlib.contextmanager
def isolated_tempdir(prefix: str = "buoy_tmp_") -> Iterator[Path]:
    """Context manager creating and reliably removing an isolated temp directory."""
    tmp_dir = make_isolated_tempdir(prefix=prefix)
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


def _check_no_symlink_components(path_obj: Path, stop_at: Optional[Path] = None) -> None:
    """Reject if path_obj or any ancestor down from stop_at is a symlink."""
    cur = path_obj
    visited = set()
    stop_norm = os.path.normcase(os.path.abspath(str(stop_at))) if stop_at is not None else None
    while True:
        cur_str = os.path.normcase(os.path.abspath(str(cur)))
        if cur_str in visited:
            break
        visited.add(cur_str)
        if os.path.lexists(str(cur)) and os.path.islink(str(cur)):
            raise PathSecurityError("Symlink path rejected: " + str(cur))
        if stop_norm is not None and cur_str == stop_norm:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def ensure_safe_path(
    path: Union[str, Path],
    allowed_root: Optional[Union[str, Path]] = None,
    must_exist: bool = False,
    allow_dir: bool = False,
) -> Path:
    """Validate path against NUL bytes, symlinks, and root boundary escapes."""
    raw_str = str(path)
    if not raw_str or not raw_str.strip():
        raise PathSecurityError("Empty path rejected.")
    if "\x00" in raw_str:
        raise PathSecurityError("NUL byte in path rejected.")

    raw_path = Path(raw_str)
    root_resolved = None  # type: Optional[Path]
    if allowed_root is not None:
        root_raw = Path(str(allowed_root))
        if os.path.lexists(str(root_raw)) and os.path.islink(str(root_raw)):
            raise PathSecurityError("Allowed root cannot be a symlink: " + str(root_raw))
        root_resolved = root_raw.resolve()
        candidate_raw = raw_path if raw_path.is_absolute() else (root_resolved / raw_path)
    else:
        candidate_raw = raw_path if raw_path.is_absolute() else (Path.cwd() / raw_path)

    # Check symlink components on the un-resolved lexical path first.
    lexical = Path(os.path.normpath(str(candidate_raw)))
    _check_no_symlink_components(lexical, stop_at=root_resolved)
    if os.path.lexists(str(candidate_raw)) and os.path.islink(str(candidate_raw)):
        raise PathSecurityError("Symlink path rejected: " + str(candidate_raw))

    resolved = candidate_raw.resolve()
    if root_resolved is not None:
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            raise PathSecurityError(
                "Path escapes allowed root (%s): %s" % (str(root_resolved), raw_str)
            )

    if must_exist and not resolved.exists():
        raise FileNotFoundError("Required path does not exist: " + str(resolved))
    if not allow_dir and resolved.exists() and resolved.is_dir():
        raise PathSecurityError("Expected file but found directory: " + str(resolved))
    return resolved


def atomic_write_bytes(
    path: Union[str, Path],
    data: bytes,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write bytes to a validated target file using os.replace."""
    target = ensure_safe_path(path, allowed_root=allowed_root, must_exist=False, allow_dir=False)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(parent, stop_at=Path(allowed_root).resolve() if allowed_root else None)

    tmp_name = ".tmp_" + target.name + "_" + secrets.token_hex(6)
    tmp_path = parent / tmp_name
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(data)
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
    path: Union[str, Path],
    text: str,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Atomically write UTF-8 (no BOM) text with strict LF line endings."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return atomic_write_bytes(path, normalized.encode("utf-8"), allowed_root=allowed_root)


def atomic_copy_file(
    src: Union[str, Path],
    dst: Union[str, Path],
    allowed_root: Optional[Union[str, Path]] = None,
    chunk_size: int = 65536,
) -> Path:
    """Stream-copy a file in fixed chunks to a sibling temp file and os.replace atomically."""
    src_safe = ensure_safe_path(src, must_exist=True, allow_dir=False)
    target = ensure_safe_path(dst, allowed_root=allowed_root, must_exist=False, allow_dir=False)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(parent, stop_at=Path(allowed_root).resolve() if allowed_root else None)

    tmp_name = ".tmp_" + target.name + "_" + secrets.token_hex(6)
    tmp_path = parent / tmp_name
    try:
        with open(str(src_safe), "rb") as src_fh, open(str(tmp_path), "wb") as dst_fh:
            while True:
                chunk = src_fh.read(chunk_size)
                if not chunk:
                    break
                dst_fh.write(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.replace(str(tmp_path), str(target))
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target


def atomic_write_csv_stream(
    path: Union[str, Path],
    headers: Sequence[str],
    rows_iter: Any,
    allowed_root: Optional[Union[str, Path]] = None,
) -> Path:
    """Stream-write UTF-8 (no BOM, strict LF) CSV rows directly to disk and os.replace atomically."""
    target = ensure_safe_path(path, allowed_root=allowed_root, must_exist=False, allow_dir=False)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(parent, stop_at=Path(allowed_root).resolve() if allowed_root else None)

    tmp_name = ".tmp_" + target.name + "_" + secrets.token_hex(6)
    tmp_path = parent / tmp_name
    try:
        with open(str(tmp_path), "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(
                fh, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\n"
            )
            writer.writerow(
                [str(c).replace("\r\n", "\n").replace("\r", "\n") for c in headers]
            )
            for row in rows_iter:
                writer.writerow(
                    [str(c).replace("\r\n", "\n").replace("\r", "\n") for c in row]
                )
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


def stream_audit_utf8_lf_sha256(
    path: Union[str, Path],
    chunk_size: int = 65536,
) -> Dict[str, Any]:
    """Stream-scan a file for UTF-8 BOM, CRLF (including across chunk boundaries), and SHA-256."""
    h = hashlib.sha256()
    head_buf = bytearray()
    has_crlf = False
    prev_ended_cr = False
    with open(str(path), "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            if len(head_buf) < 4096:
                need = 4096 - len(head_buf)
                head_buf.extend(chunk[:need])
            if not has_crlf:
                if (prev_ended_cr and chunk.startswith(b"\n")) or (b"\r\n" in chunk):
                    has_crlf = True
                prev_ended_cr = chunk.endswith(b"\r")
            h.update(chunk)
    return {
        "has_bom": bytes(head_buf[:3]) == b"\xef\xbb\xbf",
        "has_crlf": has_crlf,
        "sha256": h.hexdigest(),
    }


def sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest of a byte buffer."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Union[str, Path]) -> str:
    """Compute streaming SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _detect_bomless_utf16(raw_bytes: bytes) -> Optional[str]:
    """Detect BOM-less UTF-16-LE or UTF-16-BE via NUL-byte alternation."""
    sample = raw_bytes[:4096]
    if len(sample) < 4 or (len(sample) % 2) != 0:
        return None
    even_bytes = sample[0::2]
    odd_bytes = sample[1::2]
    half_len = len(even_bytes)
    even_nul = even_bytes.count(0) / float(half_len)
    odd_nul = odd_bytes.count(0) / float(half_len)
    if odd_nul >= 0.30 and even_nul <= 0.05:
        return "utf-16-le"
    if even_nul >= 0.30 and odd_nul <= 0.05:
        return "utf-16-be"
    return None


def sniff_encoding(raw_bytes: bytes) -> Tuple[str, str, List[str]]:
    """Sniff and decode UTF-8-BOM, UTF-16 (LE/BE), UTF-8, or GB18030 text."""
    notes = []  # type: List[str]
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        text = raw_bytes.decode("utf-8-sig")
        notes.append("Detected UTF-8 with BOM (utf-8-sig); stripped BOM on ingest.")
        return "utf-8-sig", text, notes

    if raw_bytes.startswith(b"\xff\xfe") and not raw_bytes.startswith(b"\xff\xfe\x00\x00"):
        text = raw_bytes.decode("utf-16")
        notes.append("Detected UTF-16-LE with BOM (utf-16).")
        return "utf-16", text, notes

    if raw_bytes.startswith(b"\xfe\xff"):
        text = raw_bytes.decode("utf-16")
        notes.append("Detected UTF-16-BE with BOM (utf-16).")
        return "utf-16", text, notes

    bomless = _detect_bomless_utf16(raw_bytes)
    if bomless is not None:
        try:
            text = raw_bytes.decode(bomless)
            notes.append("Detected BOM-less " + bomless + " via NUL-byte cadence.")
            return bomless, text, notes
        except UnicodeDecodeError:
            pass

    try:
        text = raw_bytes.decode("utf-8")
        notes.append("Decoded strictly as UTF-8.")
        return "utf-8", text, notes
    except UnicodeDecodeError:
        pass

    try:
        text = raw_bytes.decode("gb18030")
        notes.append("Strict UTF-8 failed; decoded cleanly as GB18030.")
        return "gb18030", text, notes
    except UnicodeDecodeError as exc:
        raise ValueError(
            "Unable to decode bytes as UTF-8-BOM, UTF-16, UTF-8, or GB18030: " + str(exc)
        )


def detect_delimiter(text: str) -> Tuple[str, Dict[str, Any]]:
    """Deterministically detect delimiter among comma, tab, semicolon, and pipe."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    non_empty_lines = [ln for ln in normalized.split("\n") if ln.strip()][:30]
    if not non_empty_lines:
        return ",", {"scores": {}, "sample_lines": 0}

    sample_text = "\n".join(non_empty_lines)
    scores = {}  # type: Dict[str, float]
    details = {}  # type: Dict[str, Dict[str, Any]]

    for delim in _DELIMITERS:
        try:
            parsed = list(csv.reader(io.StringIO(sample_text), delimiter=delim))
        except csv.Error:
            scores[delim] = -1.0
            continue
        widths = [len(row) for row in parsed if any(cell.strip() for cell in row)]
        if not widths:
            scores[delim] = -1.0
            continue
        header_width = widths[0]
        if header_width < 2:
            scores[delim] = 0.0
            details[delim] = {"header_width": header_width, "consistency": 0.0}
            continue
        matching = sum(1 for w in widths if w == header_width)
        consistency = matching / float(len(widths))
        # Reward consistent multi-column parsing; mild preference for cleaner widths.
        score = consistency * 100.0 + min(header_width, 40) * 0.5
        if len(widths) == 1:
            score *= 0.8
        scores[delim] = round(score, 4)
        details[delim] = {
            "header_width": header_width,
            "consistency": round(consistency, 4),
            "rows_sampled": len(widths),
        }

    best_delim = ","
    best_score = -1.0
    for delim in _DELIMITERS:
        sc = scores.get(delim, -1.0)
        if sc > best_score:
            best_score = sc
            best_delim = delim

    if best_score <= 0.0:
        best_delim = ","
    return best_delim, {"scores": scores, "details": details, "sample_lines": len(non_empty_lines)}


def _encode_sqlite_uri_path(path_obj: Path) -> str:
    """Percent-encode a resolved filesystem path for SQLite URI without urllib."""
    posix = path_obj.resolve().as_posix()
    out_chars = []  # type: List[str]
    for ch in posix:
        if ch == "%":
            out_chars.append("%25")
        elif ch == "?":
            out_chars.append("%3F")
        elif ch == "#":
            out_chars.append("%23")
        elif ch == " ":
            out_chars.append("%20")
        else:
            out_chars.append(ch)
    encoded = "".join(out_chars)
    if encoded.startswith("//"):
        return "file:" + encoded + "?mode=ro&immutable=1"
    if encoded.startswith("/"):
        return "file://" + encoded + "?mode=ro&immutable=1"
    return "file:///" + encoded + "?mode=ro&immutable=1"


def _readonly_sqlite_authorizer(
    action: int,
    arg1: Optional[str],
    arg2: Optional[str],
    db_name: Optional[str],
    trigger_name: Optional[str],
) -> int:
    """SQLite authorizer permitting read-only SELECT/READ/FUNCTION/safe PRAGMA only."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        pragma_name = str(arg1 or "").strip().lower()
        if pragma_name in _SAFE_READONLY_PRAGMAS and not arg2:
            return sqlite3.SQLITE_OK
        if pragma_name == "query_only" and str(arg2 or "").strip().lower() in ("on", "1", "true"):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def open_readonly_sqlite(
    path: Union[str, Path],
    allowed_root: Optional[Union[str, Path]] = None,
) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only with immutable URI, query_only, and authorizer."""
    resolved = ensure_safe_path(path, allowed_root=allowed_root, must_exist=True, allow_dir=False)
    uri = _encode_sqlite_uri_path(resolved)
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON;")
        conn.set_authorizer(_readonly_sqlite_authorizer)
    except Exception:
        conn.close()
        raise
    return conn


def _stringify_json_scalar(value: Any) -> str:
    """Convert a JSON cell value into a lossless raw string representation."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def _records_from_json_payload(payload: Any) -> Tuple[List[Dict[str, Any]], str]:
    """Extract row dicts from array-of-objects, nested envelope, or single object."""
    if isinstance(payload, list):
        if all(isinstance(item, dict) for item in payload):
            return payload, "json_array"
        raise ValueError("JSON array must contain object records.")
    if isinstance(payload, dict):
        for key in _JSON_CONTAINER_KEYS:
            val = payload.get(key)
            if isinstance(val, list) and (not val or all(isinstance(x, dict) for x in val)):
                return val, "json_nested:" + key
        for key in sorted(payload.keys()):
            val = payload[key]
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                return val, "json_nested:" + key
        return [payload], "json_single_object"
    raise ValueError("Unsupported top-level JSON structure for tabular scrubbing.")


def _load_json_table_from_text(
    resolved: Path,
    source_sha256: str,
    encoding: str,
    text: str,
    notes: List[str],
) -> Dict[str, Any]:
    """Parse JSON array, nested JSON records, or NDJSON-in-.json into a unified table."""
    warnings = []  # type: List[str]
    stripped = text.strip()
    records = []  # type: List[Dict[str, Any]]
    json_kind = "json"

    if not stripped:
        return {
            "source_path": str(resolved),
            "source_sha256": source_sha256,
            "format": "json",
            "encoding": encoding,
            "delimiter": None,
            "table_name": None,
            "available_tables": [],
            "headers": [],
            "rows": [],
            "warnings": ["JSON input file is empty."],
            "notes": notes,
        }

    try:
        parsed = json.loads(stripped, parse_float=str)
        records, json_kind = _records_from_json_payload(parsed)
    except (json.JSONDecodeError, ValueError):
        # Fallback to NDJSON-in-.json (one JSON object per non-empty line).
        nd_records = []  # type: List[Dict[str, Any]]
        for idx, line in enumerate(stripped.replace("\r\n", "\n").split("\n"), start=1):
            ln = line.strip()
            if not ln:
                continue
            obj = json.loads(ln, parse_float=str)
            if not isinstance(obj, dict):
                raise ValueError("NDJSON line %d is not a JSON object." % idx)
            nd_records.append(obj)
        records = nd_records
        json_kind = "ndjson"
        notes.append("Parsed newline-delimited JSON objects inside .json file.")

    headers = []  # type: List[str]
    seen = set()
    for rec in records:
        for k in rec.keys():
            ks = str(k)
            if ks not in seen:
                seen.add(ks)
                headers.append(ks)

    rows = []  # type: List[List[str]]
    for rec in records:
        row = []  # type: List[str]
        for h in headers:
            if h not in rec:
                row.append("")
            else:
                row.append(_stringify_json_scalar(rec[h]))
        rows.append(row)

    notes.append("Loaded %d rows from %s." % (len(rows), json_kind))
    return {
        "source_path": str(resolved),
        "source_sha256": source_sha256,
        "format": json_kind,
        "encoding": encoding,
        "delimiter": None,
        "table_name": None,
        "available_tables": [],
        "headers": headers,
        "rows": rows,
        "warnings": warnings,
        "notes": notes,
    }


def _load_sqlite_table(
    resolved: Path,
    source_sha256: str,
    table_name: Optional[str] = None,
    allowed_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read a table from a SQLite archive using strict read-only safeguards."""
    warnings = []  # type: List[str]
    notes = ["Opened SQLite database with mode=ro&immutable=1, PRAGMA query_only=ON, and read-only authorizer."]
    conn = open_readonly_sqlite(resolved, allowed_root=allowed_root)
    try:
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
        )
        tables = [str(row[0]) for row in cur.fetchall()]
        if not tables:
            raise ValueError("SQLite database contains no user tables: " + str(resolved))

        selected = table_name if table_name is not None else tables[0]
        if selected not in tables:
            raise ValueError(
                "Requested SQLite table '%s' not found; available tables: %s"
                % (selected, ", ".join(tables))
            )
        if table_name is None and len(tables) > 1:
            warnings.append(
                "Multiple SQLite tables found (%s); defaulted to first sorted table '%s'."
                % (", ".join(tables), selected)
            )

        quoted_table = '"' + selected.replace('"', '""') + '"'
        data_cur = conn.execute("SELECT * FROM " + quoted_table + ";")
        headers = [str(desc[0]) for desc in (data_cur.description or ())]
        raw_rows = data_cur.fetchall()
    finally:
        conn.close()

    rows = []  # type: List[List[str]]
    for raw_row in raw_rows:
        str_row = []  # type: List[str]
        for cell in raw_row:
            if cell is None:
                str_row.append("")
            elif isinstance(cell, bytes):
                str_row.append(cell.decode("utf-8", errors="replace"))
            else:
                str_row.append(str(cell))
        rows.append(str_row)

    notes.append("Read %d rows from SQLite table '%s'." % (len(rows), selected))
    return {
        "source_path": str(resolved),
        "source_sha256": source_sha256,
        "format": "sqlite",
        "encoding": "sqlite3",
        "delimiter": None,
        "table_name": selected,
        "available_tables": tables,
        "headers": headers,
        "rows": rows,
        "warnings": warnings,
        "notes": notes,
    }


def _load_delimited_table_from_text(
    resolved: Path,
    source_sha256: str,
    encoding: str,
    text: str,
    notes: List[str],
    delimiter_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse CSV/TSV/semicolon/pipe text into headers and uniform-width rows."""
    warnings = []  # type: List[str]
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if delimiter_override is not None:
        delim = delimiter_override
        notes.append("Used explicit delimiter override: " + repr(delim))
    else:
        delim, diag = detect_delimiter(normalized)
        notes.append("Sniffed delimiter %r (sample_lines=%d)." % (delim, diag.get("sample_lines", 0)))

    reader = csv.reader(io.StringIO(normalized), delimiter=delim)
    all_rows = [row for row in reader if row and any(c != "" for c in row)]
    if not all_rows:
        return {
            "source_path": str(resolved),
            "source_sha256": source_sha256,
            "format": "delimited",
            "encoding": encoding,
            "delimiter": delim,
            "table_name": None,
            "available_tables": [],
            "headers": [],
            "rows": [],
            "warnings": ["Delimited input file has no non-empty rows."],
            "notes": notes,
        }

    headers = [str(h) for h in all_rows[0]]
    width = len(headers)
    rows = []  # type: List[List[str]]
    ragged_count = 0
    for idx, row in enumerate(all_rows[1:], start=1):
        if len(row) < width:
            ragged_count += 1
            padded = list(row) + [""] * (width - len(row))
            rows.append(padded)
        elif len(row) > width:
            ragged_count += 1
            # Merge extra trailing columns with delimiter to preserve raw evidence.
            merged = list(row[: width - 1]) + [delim.join(row[width - 1 :])]
            rows.append(merged)
        else:
            rows.append(list(row))

    if ragged_count > 0:
        warnings.append(
            "Detected %d ragged delimited row(s) with column count differing from header width %d."
            % (ragged_count, width)
        )

    fmt_label = "tsv" if delim == "\t" else "csv"
    return {
        "source_path": str(resolved),
        "source_sha256": source_sha256,
        "format": fmt_label,
        "encoding": encoding,
        "delimiter": delim,
        "table_name": None,
        "available_tables": [],
        "headers": headers,
        "rows": rows,
        "warnings": warnings,
        "notes": notes,
    }


def load_table(
    path: Union[str, Path],
    table_name: Optional[str] = None,
    allowed_root: Optional[Union[str, Path]] = None,
    delimiter_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Load CSV, TSV, semicolon/pipe delimited, JSON/NDJSON, or read-only SQLite table."""
    resolved = ensure_safe_path(path, allowed_root=allowed_root, must_exist=True, allow_dir=False)
    source_sha = sha256_file(resolved)
    with open(str(resolved), "rb") as fh:
        head = fh.read(32)

    suffix = resolved.suffix.lower()
    if head.startswith(_SQLITE_MAGIC) or suffix in (".sqlite", ".sqlite3", ".db"):
        return _load_sqlite_table(
            resolved,
            source_sha256=source_sha,
            table_name=table_name,
            allowed_root=Path(allowed_root).resolve() if allowed_root else None,
        )

    raw_bytes = resolved.read_bytes()
    encoding, text, notes = sniff_encoding(raw_bytes)
    stripped = text.lstrip()
    if suffix == ".json" or (delimiter_override is None and (stripped.startswith("{") or stripped.startswith("["))):
        try:
            return _load_json_table_from_text(resolved, source_sha, encoding, text, notes)
        except Exception:
            if suffix == ".json":
                raise
            # Fall through to delimited parsing if not actually JSON.

    return _load_delimited_table_from_text(
        resolved,
        source_sha,
        encoding,
        text,
        notes,
        delimiter_override=delimiter_override,
    )


def _try_decimal(text: str) -> Optional[Decimal]:
    """Parse finite Decimal or return None."""
    s = text.strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def _infer_unit_hint(header: str) -> Optional[str]:
    """Infer scientific unit hint from marine telemetry column header naming."""
    low = header.strip().lower()
    patterns = (
        ("_dbar", "dbar"),
        ("(dbar)", "dbar"),
        ("_mpa", "MPa"),
        ("(mpa)", "MPa"),
        ("_kpa", "kPa"),
        ("_hpa", "hPa"),
        ("_bar", "bar"),
        ("_degc", "degC"),
        ("_c", "degC"),
        ("(degc)", "degC"),
        ("_k", "K"),
        ("_degf", "degF"),
        ("_umol_l", "umol/L"),
        ("_mmol_m3", "mmol/m3"),
        ("_ml_l", "mL/L"),
        ("_mg_l", "mg/L"),
        ("_ug_l", "ug/L"),
        ("_cm_s", "cm/s"),
        ("_m_s", "m/s"),
        ("_km", "km"),
        ("_psu", "PSU"),
    )
    for token, unit in patterns:
        if low.endswith(token) or token in low:
            return unit
    return None


def profile_table(table: Dict[str, Any]) -> Dict[str, Any]:
    """Profile columns for sentinels, true zeros, types, unit hints, and candidate PKs."""
    headers = table.get("headers", [])
    rows = table.get("rows", [])
    row_count = len(rows)

    col_profiles = []  # type: List[Dict[str, Any]]
    detected_sentinels = {}  # type: Dict[str, List[str]]
    numeric_columns = []  # type: List[str]
    id_like_cols = []  # type: List[str]

    for col_idx, header in enumerate(headers):
        blanks = 0
        true_zeros = 0
        numeric_valid = 0
        sentinel_hits = {}  # type: Dict[str, int]
        non_blank_vals = []  # type: List[str]

        for row in rows:
            val = row[col_idx] if col_idx < len(row) else ""
            s = val.strip()
            if s == "":
                blanks += 1
                continue
            non_blank_vals.append(s)
            low = s.lower()
            if low in _DEFAULT_TEXT_SENTINELS:
                sentinel_hits[s] = sentinel_hits.get(s, 0) + 1
                continue
            dec = _try_decimal(s)
            if dec is not None:
                if any(dec == sent for sent in _DEFAULT_NUMERIC_SENTINELS):
                    sentinel_hits[s] = sentinel_hits.get(s, 0) + 1
                else:
                    numeric_valid += 1
                    if dec == Decimal("0"):
                        true_zeros += 1

        unique_count = len(set(non_blank_vals))
        valid_non_sentinel = len(non_blank_vals) - sum(sentinel_hits.values())
        has_num_sentinel = any(_try_decimal(k) is not None for k in sentinel_hits.keys())
        is_numeric = has_num_sentinel or (
            valid_non_sentinel > 0 and (numeric_valid / float(valid_non_sentinel)) >= 0.70
        )

        header_low = header.strip().lower()
        is_id_name = any(
            tok in header_low
            for tok in ("id", "cast", "sample", "obs", "station", "buoy", "mooring", "profile")
        )
        if is_id_name and not is_numeric:
            inferred_type = "identifier"
        elif any(tok in header_low for tok in ("time", "date", "utc", "timestamp")):
            inferred_type = "timestamp"
        elif is_numeric:
            inferred_type = "numeric"
            numeric_columns.append(header)
        else:
            inferred_type = "text"

        if is_id_name or inferred_type in ("identifier", "timestamp"):
            id_like_cols.append(header)

        if sentinel_hits:
            detected_sentinels[header] = sorted(sentinel_hits.keys())

        col_profiles.append(
            {
                "column": header,
                "inferred_type": inferred_type,
                "unit_hint": _infer_unit_hint(header),
                "blank_count": blanks,
                "sentinel_hits": sentinel_hits,
                "true_zero_count": true_zeros,
                "numeric_valid_count": numeric_valid,
                "unique_non_blank": unique_count,
                "uniqueness_ratio": round(unique_count / float(row_count), 4) if row_count else 0.0,
            }
        )

    # Rank candidate primary keys (single columns first, then 2-column composites).
    candidates = []  # type: List[Dict[str, Any]]
    for cp in col_profiles:
        col = cp["column"]
        low = col.lower()
        name_bonus = 0.25 if any(tok in low for tok in ("cast_id", "obs_id", "sample_id", "record_id", "id")) else 0.0
        if cp["blank_count"] == 0 and row_count > 0:
            ratio = cp["uniqueness_ratio"]
            if ratio >= 0.75 or (name_bonus > 0 and ratio >= 0.5):
                candidates.append(
                    {
                        "columns": [col],
                        "uniqueness_ratio": ratio,
                        "duplicate_rows": row_count - cp["unique_non_blank"],
                        "score": round(ratio + name_bonus, 4),
                    }
                )

    # Check 2-column composite keys from identifier/timestamp/depth columns.
    comp_pool = [
        h for h in headers
        if any(tok in h.lower() for tok in ("buoy", "station", "mooring", "cast", "time", "date", "depth", "pressure", "id"))
    ][:6]
    if len(comp_pool) >= 2 and row_count > 0:
        idx_map = {h: i for i, h in enumerate(headers)}
        for i in range(len(comp_pool)):
            for j in range(i + 1, len(comp_pool)):
                c1, c2 = comp_pool[i], comp_pool[j]
                i1, i2 = idx_map[c1], idx_map[c2]
                keys = []
                has_blank = False
                for row in rows:
                    v1 = row[i1].strip() if i1 < len(row) else ""
                    v2 = row[i2].strip() if i2 < len(row) else ""
                    if not v1 or not v2:
                        has_blank = True
                        break
                    keys.append((v1, v2))
                if not has_blank:
                    uniq = len(set(keys))
                    ratio = round(uniq / float(row_count), 4)
                    if ratio >= 0.85:
                        candidates.append(
                            {
                                "columns": [c1, c2],
                                "uniqueness_ratio": ratio,
                                "duplicate_rows": row_count - uniq,
                                "score": round(ratio + 0.10, 4),
                            }
                        )

    candidates.sort(key=lambda item: (-item["score"], len(item["columns"]), item["columns"]))
    return {
        "row_count": row_count,
        "column_count": len(headers),
        "columns": col_profiles,
        "numeric_columns": numeric_columns,
        "detected_sentinels": detected_sentinels,
        "candidate_primary_keys": candidates[:5],
    }
