import sys; sys.dont_write_bytecode = True
"""Safe file I/O, path containment, resources.yaml discovery, and strict read-only SQLite ingestion."""

import csv
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import yaml as _pyyaml
except ImportError:
    _pyyaml = None


ALLOWED_PRAGMAS = frozenset(
    ("table_info", "table_list", "index_list", "foreign_key_list")
)

ALLOWED_SQLITE_ACTIONS = frozenset(
    (
        getattr(sqlite3, "SQLITE_SELECT", 21),
        getattr(sqlite3, "SQLITE_READ", 20),
        getattr(sqlite3, "SQLITE_FUNCTION", 31),
        getattr(sqlite3, "SQLITE_RECURSIVE", 33),
    )
)

BLOCKED_SQLITE_FUNCTIONS = frozenset(
    ("load_extension", "sqlite_compileoption_used", "fts3_tokenizer")
)

STANDARD_RESOURCES_YAML_CANDIDATES = (
    "/app/environment/resources.yaml",
    "/input/environment/resources.yaml",
    "inbox/environment/resources.yaml",
)


class PathSecurityError(ValueError):
    """Raised when a symlink or path-escape attempt is detected."""


class SqliteSecurityError(ValueError):
    """Raised when a SQLite query violates strict read-only security rules."""


def make_temp_dir(prefix: str = "ctd_stat_") -> Path:
    """Create a secure temporary directory without using forbidden tempfile helpers."""
    base = Path(tempfile.gettempdir()).resolve()
    target = base / (prefix + secrets.token_hex(6))
    target.mkdir(parents=True, exist_ok=True)
    return target


def _check_no_symlink_components(path: Path, stop_at: Optional[Path] = None) -> None:
    """Reject symlinks on the target path and any ancestor within stop_at."""
    candidate = path
    stop_resolved = stop_at.resolve() if stop_at is not None else None
    visited = set()
    while True:
        key = str(candidate)
        if key in visited:
            break
        visited.add(key)
        if candidate.is_symlink():
            raise PathSecurityError("Symlink path rejected: %s" % str(candidate))
        if stop_resolved is not None:
            try:
                if candidate.resolve() == stop_resolved:
                    break
            except OSError:
                pass
        parent = candidate.parent
        if parent == candidate:
            break
        if stop_resolved is not None:
            try:
                candidate.resolve().relative_to(stop_resolved)
            except ValueError:
                break
        candidate = parent


def ensure_safe_path(target: Path, allowed_root: Optional[Path] = None) -> Path:
    """Validate that target is not a symlink and stays strictly inside allowed_root."""
    path_obj = Path(target)
    if path_obj.is_symlink():
        raise PathSecurityError("Symlink target rejected: %s" % str(path_obj))
    if allowed_root is not None:
        root_obj = Path(allowed_root)
        if root_obj.is_symlink():
            raise PathSecurityError("Symlink root rejected: %s" % str(root_obj))
        root_res = root_obj.resolve()
        _check_no_symlink_components(path_obj, stop_at=root_res)
        # Resolve parent if file does not exist yet
        if path_obj.exists():
            resolved = path_obj.resolve()
        else:
            parent_res = path_obj.parent.resolve()
            resolved = parent_res / path_obj.name
        try:
            resolved.relative_to(root_res)
        except ValueError:
            raise PathSecurityError(
                "Path escape detected: %s is outside %s" % (str(path_obj), str(root_res))
            )
        return resolved
    _check_no_symlink_components(path_obj, stop_at=None)
    return path_obj.resolve() if path_obj.exists() else path_obj.parent.resolve() / path_obj.name


def atomic_write_text(
    target: Path,
    content: str,
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write UTF-8 LF text, rejecting symlinks and path escapes."""
    safe_target = ensure_safe_path(target, allowed_root=allowed_root)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    if safe_target.exists() and safe_target.is_symlink():
        raise PathSecurityError("Cannot overwrite symlink: %s" % str(safe_target))
    if safe_target.exists() and safe_target.is_dir():
        raise PathSecurityError("Target path is a directory: %s" % str(safe_target))
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    tmp_name = ".tmp_%s_%s" % (safe_target.name, secrets.token_hex(6))
    tmp_path = safe_target.parent / tmp_name
    try:
        with open(str(tmp_path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(normalized)
        os.replace(str(tmp_path), str(safe_target))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return safe_target


def atomic_write_json(
    target: Path,
    payload: Any,
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write canonical UTF-8 JSON with LF newlines."""
    text = json.dumps(payload, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
    return atomic_write_text(target, text, allowed_root=allowed_root)


def atomic_write_csv(
    target: Path,
    fieldnames: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    allowed_root: Optional[Path] = None,
) -> Path:
    """Atomically write UTF-8 LF CSV preserving exact empty strings without zero-filling."""
    safe_target = ensure_safe_path(target, allowed_root=allowed_root)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ".tmp_%s_%s" % (safe_target.name, secrets.token_hex(6))
    tmp_path = safe_target.parent / tmp_name
    try:
        with open(str(tmp_path), "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(fieldnames),
                lineterminator="\n",
                extrasaction="ignore",
            )
            writer.writeheader()
            for row in rows:
                clean_row: Dict[str, Any] = {}
                for col in fieldnames:
                    val = row.get(col, "")
                    clean_row[col] = "" if val is None else val
                writer.writerow(clean_row)
        os.replace(str(tmp_path), str(safe_target))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return safe_target


def sha256_text(text: str) -> str:
    """Return canonical SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    """Return SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(str(path), "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_yaml_scalar(raw: str) -> Any:
    """Parse a scalar YAML value cleanly without external dependencies."""
    val = raw.strip()
    if not val or val in ("null", "Null", "NULL", "~"):
        return None
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    if val.lower() == "true":
        return True
    if val.lower() == "false":
        return False
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    try:
        if "." in val or "e" in val.lower():
            return float(val)
        return int(val)
    except ValueError:
        return val


def parse_yaml_fallback(text: str) -> Any:
    """Minimal deterministic YAML parser for simple maps/lists when PyYAML is unavailable."""
    lines: List[Tuple[int, str]] = []
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        lines.append((indent, stripped))
    if not lines:
        return {}

    def _parse_block(idx: int, base_indent: int) -> Tuple[Any, int]:
        if lines[idx][1].startswith("- "):
            items: List[Any] = []
            while idx < len(lines) and lines[idx][0] == base_indent and lines[idx][1].startswith("- "):
                item_str = lines[idx][1][2:].strip()
                if ":" in item_str and not item_str.startswith(("'", '"')):
                    k, v = item_str.split(":", 1)
                    entry: Dict[str, Any] = {k.strip(): _parse_yaml_scalar(v) if v.strip() else None}
                    idx += 1
                    while idx < len(lines) and lines[idx][0] > base_indent:
                        sub_line = lines[idx][1]
                        if ":" in sub_line:
                            sk, sv = sub_line.split(":", 1)
                            if sv.strip():
                                entry[sk.strip()] = _parse_yaml_scalar(sv)
                                idx += 1
                            else:
                                idx += 1
                                if idx < len(lines) and lines[idx][0] > base_indent:
                                    sub_val, idx = _parse_block(idx, lines[idx][0])
                                    entry[sk.strip()] = sub_val
                                else:
                                    entry[sk.strip()] = None
                        else:
                            idx += 1
                    items.append(entry)
                else:
                    items.append(_parse_yaml_scalar(item_str))
                    idx += 1
            return items, idx

        mapping: Dict[str, Any] = {}
        while idx < len(lines) and lines[idx][0] == base_indent:
            content = lines[idx][1]
            if content.startswith("- "):
                break
            if ":" not in content:
                idx += 1
                continue
            key, rest = content.split(":", 1)
            key = key.strip().strip('"').strip("'")
            rest = rest.strip()
            if rest:
                mapping[key] = _parse_yaml_scalar(rest)
                idx += 1
            else:
                idx += 1
                if idx < len(lines) and lines[idx][0] > base_indent:
                    child, idx = _parse_block(idx, lines[idx][0])
                    mapping[key] = child
                else:
                    mapping[key] = {}
        return mapping, idx

    parsed, _ = _parse_block(0, lines[0][0])
    return parsed


def load_yaml_file(path: Path) -> Tuple[Any, str]:
    """Load a YAML file using PyYAML if installed, else pure-stdlib fallback."""
    text = path.read_text(encoding="utf-8")
    if _pyyaml is not None:
        data = _pyyaml.safe_load(text)
        return (data if data is not None else {}), "pyyaml"
    return parse_yaml_fallback(text), "stdlib_fallback"


def discover_resources_yaml(
    input_dir: Path,
    app_dir: Optional[Path] = None,
    cwd: Optional[Path] = None,
    extra_candidates: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Check all 3 Harbor resources.yaml locations plus relative custom dirs without failing."""
    base_cwd = Path(cwd).resolve() if cwd is not None else Path.cwd().resolve()
    candidates: List[Path] = []
    if app_dir is not None:
        candidates.append(Path(app_dir) / "environment" / "resources.yaml")
    candidates.append(Path("/app/environment/resources.yaml"))
    candidates.append(Path(input_dir) / "environment" / "resources.yaml")
    candidates.append(Path("/input/environment/resources.yaml"))
    candidates.append(Path(input_dir) / "inbox" / "environment" / "resources.yaml")
    candidates.append(base_cwd / "inbox" / "environment" / "resources.yaml")
    candidates.append(Path("inbox/environment/resources.yaml"))
    if extra_candidates:
        for extra in extra_candidates:
            candidates.append(Path(extra))

    checked: List[str] = []
    found: List[Dict[str, Any]] = []
    seen = set()
    for cand in candidates:
        cand_str = str(cand)
        if cand_str in seen:
            continue
        seen.add(cand_str)
        checked.append(cand_str)
        try:
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                parsed, parser_name = load_yaml_file(cand)
                found.append(
                    {
                        "path": str(cand.resolve()),
                        "parser": parser_name,
                        "content": parsed,
                    }
                )
        except Exception as exc:
            found.append(
                {
                    "path": cand_str,
                    "parser": "error",
                    "error": str(exc),
                }
            )
    return {
        "checked_paths": checked,
        "found": found,
    }


def _strip_sql_comments(sql: str) -> str:
    """Remove SQL line and block comments outside string literals."""
    out: List[str] = []
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if in_single:
            out.append(ch)
            if ch == "'" and nxt == "'":
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            out.append(ch)
            if ch == '"' and nxt == '"':
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
        elif ch == '"':
            in_double = True
            out.append(ch)
            i += 1
        elif ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _has_multiple_statements(sql: str) -> bool:
    """Return True if SQL contains a semicolon separating multiple statements."""
    in_single = False
    in_double = False
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
        elif in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == ";":
                rest = sql[i + 1 :].strip()
                if rest:
                    return True
        i += 1
    return False


def validate_readonly_sql(sql: str) -> str:
    """Validate that a SQL string is strictly a single read-only SELECT/WITH or allowlisted PRAGMA."""
    cleaned = _strip_sql_comments(sql).strip()
    if not cleaned:
        raise SqliteSecurityError("Empty SQL query is not permitted.")
    if _has_multiple_statements(cleaned):
        raise SqliteSecurityError("Multiple stacked SQL statements are strictly forbidden.")
    cleaned_no_semi = cleaned.rstrip(";").strip()
    tokens = re.split(r"\s+", cleaned_no_semi, maxsplit=2)
    head = tokens[0].upper()
    if head in ("SELECT", "WITH"):
        return cleaned_no_semi
    if head == "PRAGMA":
        if "=" in cleaned_no_semi:
            raise SqliteSecurityError("PRAGMA assignment is forbidden in read-only mode.")
        if len(tokens) < 2:
            raise SqliteSecurityError("Malformed PRAGMA statement.")
        pragma_raw = tokens[1]
        pragma_name = pragma_raw.split("(")[0].strip().strip('"').strip("'").lower()
        if pragma_name not in ALLOWED_PRAGMAS:
            raise SqliteSecurityError(
                "PRAGMA '%s' is not in the read-only allowlist %s."
                % (pragma_name, sorted(ALLOWED_PRAGMAS))
            )
        return cleaned_no_semi
    raise SqliteSecurityError(
        "SQL statement starting with '%s' is forbidden; only SELECT, WITH, and allowlisted schema PRAGMA queries are permitted."
        % head
    )


def build_readonly_sqlite_uri(db_path: Path) -> str:
    """Build a file:<path>?mode=ro&immutable=1 SQLite URI without importing forbidden URL libraries."""
    resolved = db_path.resolve()
    posix = resolved.as_posix()
    encoded = (
        posix.replace("%", "%25")
        .replace("?", "%3F")
        .replace("#", "%23")
    )
    if encoded.startswith("/"):
        return "file://%s?mode=ro&immutable=1" % encoded
    return "file:/%s?mode=ro&immutable=1" % encoded


def _readonly_sqlite_authorizer(
    action_code: int,
    arg1: Optional[str],
    arg2: Optional[str],
    db_name: Optional[str],
    trigger_name: Optional[str],
) -> int:
    """Strict SQLite authorizer allowing only SELECT/READ/safe functions and allowlisted schema PRAGMAs."""
    pragma_code = getattr(sqlite3, "SQLITE_PRAGMA", 19)
    func_code = getattr(sqlite3, "SQLITE_FUNCTION", 31)
    if action_code == pragma_code:
        pname = (arg1 or "").strip().lower()
        if pname in ALLOWED_PRAGMAS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action_code == func_code:
        fname = (arg2 or arg1 or "").strip().lower()
        if fname in BLOCKED_SQLITE_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action_code in ALLOWED_SQLITE_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def open_readonly_sqlite(db_path: Path, allowed_root: Optional[Path] = None) -> sqlite3.Connection:
    """Open a SQLite database in strict immutable read-only mode with PRAGMA query_only and authorizer."""
    safe_db = ensure_safe_path(db_path, allowed_root=allowed_root)
    if not safe_db.exists() or not safe_db.is_file():
        raise FileNotFoundError("SQLite database not found: %s" % str(safe_db))
    uri = build_readonly_sqlite_uri(safe_db)
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.set_authorizer(_readonly_sqlite_authorizer)
    return conn


def execute_readonly_sqlite_query(
    db_path: Path,
    sql: str,
    allowed_root: Optional[Path] = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Execute one validated read-only SQL query and return (columns, rows)."""
    validated = validate_readonly_sql(sql)
    conn = open_readonly_sqlite(db_path, allowed_root=allowed_root)
    try:
        try:
            cur = conn.execute(validated)
            desc = cur.description or []
            columns = [str(d[0]) for d in desc]
            raw_rows = cur.fetchall()
        except sqlite3.DatabaseError as exc:
            raise SqliteSecurityError("SQLite read-only execution blocked or failed: %s" % str(exc))
        rows: List[Dict[str, Any]] = []
        for tup in raw_rows:
            rec: Dict[str, Any] = {}
            for col, val in zip(columns, tup):
                rec[col] = "" if val is None else str(val)
            rows.append(rec)
        return columns, rows
    finally:
        conn.close()


def inspect_sqlite_schema(
    db_path: Path,
    allowed_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read SQLite table and column metadata strictly via read-only PRAGMA & SELECT."""
    conn = open_readonly_sqlite(db_path, allowed_root=allowed_root)
    try:
        tables: List[Dict[str, Any]] = []
        cur = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        items = cur.fetchall()
        for tname, ttype in items:
            safe_ident = str(tname).replace('"', '""')
            col_cur = conn.execute('PRAGMA table_info("%s")' % safe_ident)
            cols = [
                {"name": str(r[1]), "type": str(r[2] or ""), "notnull": bool(r[3]), "pk": bool(r[5])}
                for r in col_cur.fetchall()
            ]
            cnt_cur = conn.execute('SELECT COUNT(*) FROM "%s"' % safe_ident)
            row_count = int(cnt_cur.fetchone()[0])
            tables.append(
                {
                    "name": str(tname),
                    "type": str(ttype),
                    "row_count": row_count,
                    "columns": cols,
                }
            )
        return {"database": str(db_path), "tables": tables}
    finally:
        conn.close()


def load_tabular_source(
    source_path: Path,
    sql_query: Optional[str] = None,
    sqlite_table: Optional[str] = None,
    allowed_root: Optional[Path] = None,
) -> Tuple[List[str], List[Dict[str, str]], Dict[str, Any]]:
    """Load raw records from CSV, TSV, JSON, or read-only SQLite preserving raw strings verbatim."""
    safe_src = ensure_safe_path(source_path, allowed_root=allowed_root)
    if not safe_src.exists() or not safe_src.is_file():
        raise FileNotFoundError("Data source not found: %s" % str(safe_src))
    suffix = safe_src.suffix.lower()
    meta: Dict[str, Any] = {
        "source_path": str(safe_src),
        "source_sha256": sha256_file(safe_src),
        "source_format": suffix.lstrip(".") or "csv",
    }
    if suffix in (".sqlite", ".sqlite3", ".db"):
        if sql_query:
            query = sql_query
        elif sqlite_table:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", sqlite_table):
                raise SqliteSecurityError("Invalid SQLite table identifier: %s" % sqlite_table)
            query = 'SELECT * FROM "%s"' % sqlite_table
        else:
            schema = inspect_sqlite_schema(safe_src, allowed_root=allowed_root)
            if not schema["tables"]:
                raise ValueError("SQLite database contains no user tables: %s" % str(safe_src))
            first_table = schema["tables"][0]["name"]
            query = 'SELECT * FROM "%s"' % first_table.replace('"', '""')
        meta["sql_query"] = query
        cols, rows = execute_readonly_sqlite_query(safe_src, query, allowed_root=allowed_root)
        return cols, rows, meta

    if suffix == ".json":
        raw_obj = json.loads(safe_src.read_text(encoding="utf-8"))
        if isinstance(raw_obj, dict):
            if "rows" in raw_obj and isinstance(raw_obj["rows"], list):
                records = raw_obj["rows"]
            elif "data" in raw_obj and isinstance(raw_obj["data"], list):
                records = raw_obj["data"]
            else:
                records = [raw_obj]
        elif isinstance(raw_obj, list):
            records = raw_obj
        else:
            raise ValueError("Unsupported JSON tabular structure in %s" % str(safe_src))
        col_order: List[str] = []
        seen_cols = set()
        rows_out: List[Dict[str, str]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            for k in rec.keys():
                ks = str(k)
                if ks not in seen_cols:
                    seen_cols.add(ks)
                    col_order.append(ks)
            rows_out.append({str(k): ("" if v is None else str(v)) for k, v in rec.items()})
        return col_order, rows_out, meta

    delimiter = "\t" if suffix == ".tsv" else ","
    with open(str(safe_src), "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=delimiter)
        if reader.fieldnames is None:
            return [], [], meta
        cols = [str(c) for c in reader.fieldnames]
        rows_out = []
        for rec in reader:
            row_dict: Dict[str, str] = {}
            for col in cols:
                val = rec.get(col)
                row_dict[col] = "" if val is None else str(val)
            rows_out.append(row_dict)
    return cols, rows_out, meta
