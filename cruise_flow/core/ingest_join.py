import sys; sys.dont_write_bytecode = True
"""Stage 1 multi-source intake & join guard + Stage 2 cleaning & 4 quality ledgers."""

import csv
import hashlib
import io
import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.io_safety import (
    PathSafetyError,
    atomic_write_json,
    atomic_write_text,
    ensure_no_symlink,
    load_json_file,
    read_text_multi_encoding,
    safe_resolve_input,
    sha256_text,
)


DEFAULT_MISSING_SENTINELS = (
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "nd",
    "bdl",
    "<lod",
    "-",
    "--",
    ".",
    "-999",
    "-999.0",
    "-999.00",
    "-9999",
    "-9999.0",
    "9999",
    "9999.0",
    "-99",
    "-99.0",
    "missing",
    "unknown",
)

TEXT_MISSING_SENTINELS = (
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "-",
    "--",
    "missing",
    "unknown",
)

SAFE_CARDINALITIES = ("1:1", "1:m", "m:1")

ALLOWED_SQLITE_READ_PRAGMAS = (
    "table_info",
    "table_xinfo",
    "index_list",
    "index_info",
)


class JoinCardinalityError(ValueError):
    """Raised when an accidental m:m Cartesian fan-out or cardinality violation is detected."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.details = details or {}


class TableData(object):
    """In-memory normalized representation of an ingested tabular source."""

    def __init__(
        self,
        name: str,
        source_path: str,
        source_type: str,
        encoding: str,
        delimiter: str,
        columns: List[str],
        rows: List[Dict[str, str]],
        table_name: Optional[str] = None,
    ) -> None:
        self.name = name
        self.source_path = source_path
        self.source_type = source_type
        self.encoding = encoding
        self.delimiter = delimiter
        self.columns = list(columns)
        self.rows = list(rows)
        self.table_name = table_name


def build_sqlite_readonly_uri(db_path: Path) -> str:
    """Build a read-only immutable SQLite file URI without network helper modules."""
    posix = db_path.resolve().as_posix()
    encoded = (
        posix.replace("%", "%25")
        .replace("?", "%3F")
        .replace("#", "%23")
        .replace(" ", "%20")
    )
    if encoded.startswith("/"):
        return "file://" + encoded + "?mode=ro&immutable=1"
    return "file:///" + encoded + "?mode=ro&immutable=1"


def _sqlite_readonly_authorizer(
    action: int,
    arg1: Optional[str],
    arg2: Optional[str],
    db_name: Optional[str],
    trigger_name: Optional[str],
) -> int:
    """Deny all writes, DDL, ATTACH/DETACH, and unsafe PRAGMAs on SQLite connections."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        pragma_name = (arg1 or "").strip().lower()
        if pragma_name in ALLOWED_SQLITE_READ_PRAGMAS and arg2 is None:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def open_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite in strict read-only immutable mode with query_only and authorizer."""
    resolved = safe_resolve_input(db_path)
    if not resolved.exists():
        raise FileNotFoundError("SQLite database not found: %s" % resolved)
    uri = build_sqlite_readonly_uri(resolved)
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_sqlite_readonly_authorizer)
    except Exception:
        conn.close()
        raise
    return conn


def list_sqlite_tables(db_path: Path) -> List[str]:
    """List non-internal tables and views inside a read-only SQLite database."""
    conn = open_sqlite_readonly(db_path)
    try:
        cur = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
        return [str(row[0]) for row in cur.fetchall()]
    finally:
        conn.close()


def _cell_to_raw_string(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        if val == 0.0:
            return "0.0"
        return repr(val)
    return str(val)


def read_sqlite_table(
    db_path: Path,
    table_name: str,
    alias: Optional[str] = None,
) -> TableData:
    """Read a validated table from SQLite strictly in read-only mode."""
    allowed_tables = list_sqlite_tables(db_path)
    if table_name not in allowed_tables:
        raise ValueError(
            "SQLite table %r not found in %s (available: %s)"
            % (table_name, db_path, allowed_tables)
        )
    conn = open_sqlite_readonly(db_path)
    try:
        quoted = '"' + table_name.replace('"', '""') + '"'
        cur = conn.execute("SELECT * FROM " + quoted)
        columns = [str(desc[0]).strip() for desc in cur.description]
        rows = []
        for raw_row in cur.fetchall():
            rec = {}
            for idx, col in enumerate(columns):
                rec[col] = _cell_to_raw_string(raw_row[idx])
            rows.append(rec)
    finally:
        conn.close()

    return TableData(
        name=alias or table_name,
        source_path=str(db_path.resolve()),
        source_type="sqlite",
        encoding="sqlite",
        delimiter="",
        columns=columns,
        rows=rows,
        table_name=table_name,
    )


def _detect_delimiter(text: str, ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    if ext == ".csv":
        return ","
    first_lines = [ln for ln in text.split("\n")[:10] if ln.strip()]
    if not first_lines:
        return ","
    header = first_lines[0]
    candidates = ("\t", ",", ";", "|")
    best_delim = ","
    best_score = -1
    for delim in candidates:
        counts = [ln.count(delim) for ln in first_lines]
        if counts[0] <= 0:
            continue
        consistent = sum(1 for c in counts if c == counts[0])
        score = consistent * 100 + counts[0]
        if score > best_score:
            best_score = score
            best_delim = delim
    return best_delim


def _deduplicate_headers(raw_headers: Sequence[str]) -> List[str]:
    seen = {}
    cleaned = []
    for idx, h in enumerate(raw_headers):
        base = h.strip().lstrip("\ufeff")
        if not base:
            base = "col_%d" % (idx + 1)
        count = seen.get(base, 0)
        seen[base] = count + 1
        cleaned.append(base if count == 0 else ("%s__%d" % (base, count + 1)))
    return cleaned


def read_delimited_table(
    path: Path,
    alias: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> TableData:
    """Read CSV or TSV across utf-8-sig, utf-16, gb18030, and utf-8."""
    resolved = safe_resolve_input(path)
    text, encoding = read_text_multi_encoding(resolved)
    delim = delimiter or _detect_delimiter(text, resolved.suffix.lower())
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    raw_rows = list(reader)
    if not raw_rows:
        return TableData(
            name=alias or resolved.stem,
            source_path=str(resolved),
            source_type="tsv" if delim == "\t" else "csv",
            encoding=encoding,
            delimiter=delim,
            columns=[],
            rows=[],
        )

    columns = _deduplicate_headers(raw_rows[0])
    rows = []
    for raw in raw_rows[1:]:
        if not any(cell.strip() for cell in raw):
            continue
        rec = {}
        for idx, col in enumerate(columns):
            rec[col] = raw[idx] if idx < len(raw) else ""
        rows.append(rec)

    return TableData(
        name=alias or resolved.stem,
        source_path=str(resolved),
        source_type="tsv" if delim == "\t" else "csv",
        encoding=encoding,
        delimiter=delim,
        columns=columns,
        rows=rows,
    )


def read_json_table(path: Path, alias: Optional[str] = None) -> TableData:
    """Read a tabular JSON attachment (list of objects or {rows|records|data})."""
    resolved = safe_resolve_input(path)
    obj = load_json_file(resolved)
    records = None
    if isinstance(obj, list):
        records = obj
    elif isinstance(obj, dict):
        for key in ("rows", "records", "data", "items"):
            if isinstance(obj.get(key), list):
                records = obj[key]
                break
    if records is None:
        raise ValueError("JSON file %s does not contain a tabular record list." % resolved)

    columns = []
    seen_cols = set()
    rows = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        for k in rec.keys():
            ks = str(k).strip()
            if ks not in seen_cols:
                seen_cols.add(ks)
                columns.append(ks)
        rows.append({str(k).strip(): _cell_to_raw_string(v) for k, v in rec.items()})

    for r in rows:
        for c in columns:
            r.setdefault(c, "")

    return TableData(
        name=alias or resolved.stem,
        source_path=str(resolved),
        source_type="json",
        encoding="utf-8",
        delimiter="",
        columns=columns,
        rows=rows,
    )


def load_source_table(source_spec: Dict[str, Any], input_dir: Path) -> TableData:
    """Load one configured table source (csv, tsv, json, or sqlite)."""
    name = str(source_spec["name"])
    raw_path = Path(source_spec["path"])
    full_path = raw_path if raw_path.is_absolute() else (input_dir / raw_path)
    ensure_no_symlink(full_path)
    source_type = str(source_spec.get("type", "")).strip().lower()
    ext = full_path.suffix.lower()

    if source_type == "sqlite" or ext in (".sqlite", ".db", ".sqlite3"):
        tbl = source_spec.get("table")
        if not tbl:
            tables = list_sqlite_tables(full_path)
            if not tables:
                raise ValueError("SQLite database %s contains no readable tables." % full_path)
            tbl = tables[0]
        return read_sqlite_table(full_path, str(tbl), alias=name)
    if source_type == "json" or ext == ".json":
        return read_json_table(full_path, alias=name)
    delim = source_spec.get("delimiter")
    if source_type == "tsv":
        delim = "\t"
    elif source_type == "csv" and not delim:
        delim = ","
    return read_delimited_table(full_path, alias=name, delimiter=delim)


def _normalize_key_tuple(row: Dict[str, str], keys: Sequence[str]) -> Tuple[Tuple[str, ...], bool]:
    parts = []
    has_blank = False
    for k in keys:
        val = str(row.get(k, "")).strip()
        if not val or val.lower() in ("na", "n/a", "null", "none", "nan"):
            has_blank = True
        parts.append(val)
    return tuple(parts), has_blank


def analyze_join_cardinality(
    left: TableData,
    right: TableData,
    keys: Sequence[str],
) -> Dict[str, Any]:
    """Compute observed join key multiplicities on both sides BEFORE joining."""
    key_list = [str(k) for k in keys]
    for k in key_list:
        if k not in left.columns:
            raise ValueError("Join key %r missing from left table %r" % (k, left.name))
        if k not in right.columns:
            raise ValueError("Join key %r missing from right table %r" % (k, right.name))

    left_counts = {}
    left_null_rows = 0
    for row in left.rows:
        kt, is_null = _normalize_key_tuple(row, key_list)
        if is_null:
            left_null_rows += 1
            continue
        left_counts[kt] = left_counts.get(kt, 0) + 1

    right_counts = {}
    right_null_rows = 0
    for row in right.rows:
        kt, is_null = _normalize_key_tuple(row, key_list)
        if is_null:
            right_null_rows += 1
            continue
        right_counts[kt] = right_counts.get(kt, 0) + 1

    left_max = max(left_counts.values()) if left_counts else 0
    right_max = max(right_counts.values()) if right_counts else 0
    left_set = set(left_counts.keys())
    right_set = set(right_counts.keys())
    shared = left_set & right_set
    unmatched_left = sorted(["|".join(k) for k in (left_set - right_set)])
    unmatched_right = sorted(["|".join(k) for k in (right_set - left_set)])

    overlapping_fanout = sorted(
        ["|".join(k) for k in shared if left_counts[k] > 1 and right_counts[k] > 1]
    )

    if left_max <= 1 and right_max <= 1:
        cardinality = "1:1"
    elif left_max <= 1 and right_max > 1:
        cardinality = "1:m"
    elif left_max > 1 and right_max <= 1:
        cardinality = "m:1"
    else:
        cardinality = "m:m"

    matched_product_rows = sum(left_counts[k] * right_counts[k] for k in shared)
    expected_left_rows = matched_product_rows + sum(
        left_counts[k] for k in (left_set - right_set)
    ) + left_null_rows

    return {
        "left_table": left.name,
        "right_table": right.name,
        "keys": key_list,
        "observed_cardinality": cardinality,
        "safe": cardinality in SAFE_CARDINALITIES,
        "left_rows": len(left.rows),
        "right_rows": len(right.rows),
        "left_unique_keys": len(left_counts),
        "right_unique_keys": len(right_counts),
        "left_max_multiplicity": left_max,
        "right_max_multiplicity": right_max,
        "left_null_key_rows": left_null_rows,
        "right_null_key_rows": right_null_rows,
        "matched_keys": len(shared),
        "unmatched_left_count": len(unmatched_left),
        "unmatched_left_sample": unmatched_left[:15],
        "unmatched_right_count": len(unmatched_right),
        "unmatched_right_sample": unmatched_right[:15],
        "overlapping_fanout_keys": overlapping_fanout[:15],
        "expected_left_join_rows": expected_left_rows,
        "expected_inner_join_rows": matched_product_rows,
    }


def discover_candidate_joins(tables: Dict[str, TableData]) -> List[Dict[str, Any]]:
    """Inspect all pairs of tables for shared candidate key columns and cardinalities."""
    names = sorted(tables.keys())
    candidates = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            left = tables[names[i]]
            right = tables[names[j]]
            shared_cols = [c for c in left.columns if c in set(right.columns)]
            # Prioritize explicit key/id columns, then fallback to shared string columns.
            id_cols = [
                c for c in shared_cols
                if c.lower().endswith("_id") or c.lower() in ("id", "station", "cast", "sample", "transect")
            ]
            cols_to_check = id_cols if id_cols else shared_cols[:3]
            for col in cols_to_check:
                prof = analyze_join_cardinality(left, right, [col])
                if prof["matched_keys"] > 0 or col in id_cols:
                    prof["alert"] = (
                        "UNSAFE m:m CARTESIAN FAN-OUT DETECTED"
                        if not prof["safe"]
                        else "OK"
                    )
                    candidates.append(prof)
    return candidates


def join_two_tables(
    left: TableData,
    right: TableData,
    keys: Sequence[str],
    how: str = "left",
    expected_cardinality: Optional[str] = None,
    result_name: Optional[str] = None,
) -> Tuple[TableData, Dict[str, Any]]:
    """Join two tables after strictly enforcing 1:1 / 1:m / m:1 cardinality guard."""
    how_norm = str(how).strip().lower()
    if how_norm not in ("left", "inner", "outer"):
        raise ValueError("Unsupported join mode %r; expected left, inner, or outer." % how)

    profile = analyze_join_cardinality(left, right, keys)
    obs = profile["observed_cardinality"]

    if obs == "m:m":
        raise JoinCardinalityError(
            "Refusing unsafe m:m Cartesian fan-out joining %r and %r on keys=%s "
            "(left_max_mult=%d, right_max_mult=%d, overlapping_fanout_keys=%s)."
            % (
                left.name,
                right.name,
                list(keys),
                profile["left_max_multiplicity"],
                profile["right_max_multiplicity"],
                profile["overlapping_fanout_keys"][:5],
            ),
            details=profile,
        )

    if expected_cardinality and obs != expected_cardinality:
        raise JoinCardinalityError(
            "Observed join cardinality %r violates expected %r for %r x %r on %s."
            % (obs, expected_cardinality, left.name, right.name, list(keys)),
            details=profile,
        )

    key_set = set(keys)
    right_col_map = {}
    out_cols = list(left.columns)
    for col in right.columns:
        if col in key_set:
            continue
        target_col = col if col not in out_cols else ("%s__%s" % (col, right.name))
        right_col_map[col] = target_col
        out_cols.append(target_col)

    right_index = {}
    right_null_rows = []
    for rrow in right.rows:
        kt, is_null = _normalize_key_tuple(rrow, keys)
        if is_null:
            right_null_rows.append(rrow)
            continue
        right_index.setdefault(kt, []).append(rrow)

    matched_right_keys = set()
    joined_rows = []

    for lrow in left.rows:
        kt, is_null = _normalize_key_tuple(lrow, keys)
        matches = [] if is_null else right_index.get(kt, [])
        if matches:
            matched_right_keys.add(kt)
            for rrow in matches:
                out = {c: "" for c in out_cols}
                for lc in left.columns:
                    out[lc] = lrow.get(lc, "")
                for rc, tc in right_col_map.items():
                    out[tc] = rrow.get(rc, "")
                joined_rows.append(out)
        elif how_norm in ("left", "outer"):
            out = {c: "" for c in out_cols}
            for lc in left.columns:
                out[lc] = lrow.get(lc, "")
            joined_rows.append(out)

    if how_norm == "outer":
        for kt, rrows in right_index.items():
            if kt in matched_right_keys:
                continue
            for rrow in rrows:
                out = {c: "" for c in out_cols}
                for k in keys:
                    out[k] = rrow.get(k, "")
                for rc, tc in right_col_map.items():
                    out[tc] = rrow.get(rc, "")
                joined_rows.append(out)
        for rrow in right_null_rows:
            out = {c: "" for c in out_cols}
            for k in keys:
                out[k] = rrow.get(k, "")
            for rc, tc in right_col_map.items():
                out[tc] = rrow.get(rc, "")
            joined_rows.append(out)

    audit_entry = dict(profile)
    audit_entry["how"] = how_norm
    audit_entry["expected_cardinality"] = expected_cardinality
    audit_entry["output_rows"] = len(joined_rows)
    audit_entry["guard_passed"] = True

    merged = TableData(
        name=result_name or ("%s__%s" % (left.name, right.name)),
        source_path="joined",
        source_type="joined",
        encoding="utf-8",
        delimiter=",",
        columns=out_cols,
        rows=joined_rows,
    )
    return merged, audit_entry


def execute_join_plan(
    tables: Dict[str, TableData],
    join_plan: Sequence[Dict[str, Any]],
    base_table: Optional[str] = None,
) -> Tuple[TableData, Dict[str, Any]]:
    """Execute a multi-step join plan with strict cardinality guards and audit trail."""
    if not tables:
        raise ValueError("No tables available for join execution.")

    if not join_plan:
        first_name = base_table or sorted(tables.keys())[0]
        tbl = tables[first_name]
        audit = {
            "base_table": first_name,
            "steps": [],
            "final_rows": len(tbl.rows),
            "final_columns": list(tbl.columns),
            "all_guards_passed": True,
        }
        return tbl, audit

    start_name = base_table or str(join_plan[0]["left"])
    if start_name not in tables:
        raise ValueError("Base table %r not loaded." % start_name)
    current = tables[start_name]
    steps_audit = []

    for idx, step in enumerate(join_plan):
        right_name = str(step["right"])
        if right_name not in tables:
            raise ValueError("Join step %d right table %r not loaded." % (idx + 1, right_name))
        keys = step.get("on") or step.get("keys")
        if isinstance(keys, str):
            keys = [keys]
        if not keys:
            raise ValueError("Join step %d missing 'on'/'keys'." % (idx + 1))
        how = str(step.get("how", "left"))
        expected = step.get("expected_cardinality")
        current, step_report = join_two_tables(
            current,
            tables[right_name],
            keys=keys,
            how=how,
            expected_cardinality=expected,
            result_name="stage1_step_%d" % (idx + 1),
        )
        step_report["step_index"] = idx + 1
        steps_audit.append(step_report)

    audit = {
        "base_table": start_name,
        "steps": steps_audit,
        "final_rows": len(current.rows),
        "final_columns": list(current.columns),
        "all_guards_passed": all(s.get("guard_passed", False) for s in steps_audit),
    }
    return current, audit


def _quantile_linear(sorted_vals: Sequence[float], q: float) -> float:
    """Compute Type-7 linear interpolation quantile matching NumPy/R defaults."""
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _median_sorted(sorted_vals: Sequence[float]) -> float:
    return _quantile_linear(sorted_vals, 0.5)


def infer_column_types(
    columns: Sequence[str],
    rows: Sequence[Dict[str, str]],
    sentinels: Sequence[str],
    declared_numeric: Optional[Sequence[str]] = None,
    declared_categorical: Optional[Sequence[str]] = None,
) -> Tuple[List[str], List[str]]:
    """Classify numeric vs categorical columns without treating IDs as numeric."""
    sentinel_set = set(s.lower() for s in sentinels)
    if declared_numeric is not None:
        num_cols = [c for c in declared_numeric if c in columns]
        cat_cols = (
            [c for c in declared_categorical if c in columns]
            if declared_categorical is not None
            else [c for c in columns if c not in set(num_cols)]
        )
        return num_cols, cat_cols

    num_cols = []
    cat_cols = []
    cat_set = set(declared_categorical or [])
    for col in columns:
        low = col.lower()
        if col in cat_set or low.endswith("_id") or low in (
            "id", "row_id", "station", "transect", "basin", "region", "vessel", "date", "timestamp"
        ):
            cat_cols.append(col)
            continue
        non_empty = 0
        parseable = 0
        for row in rows:
            raw = str(row.get(col, "")).strip()
            if not raw or raw.lower() in sentinel_set:
                continue
            non_empty += 1
            try:
                v = float(raw)
                if math.isfinite(v):
                    parseable += 1
            except ValueError:
                pass
        if non_empty > 0 and (float(parseable) / float(non_empty)) >= 0.6:
            num_cols.append(col)
        else:
            cat_cols.append(col)
    return num_cols, cat_cols


def _format_csv_text(columns: Sequence[str], rows: Sequence[Dict[str, str]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(columns), lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({c: r.get(c, "") for c in columns})
    return buf.getvalue()


def _normalize_numeric_token(raw: str, val: float) -> str:
    """Format finite numeric values cleanly while preserving true zeros faithfully."""
    if val == 0.0:
        return "0.0" if "." in raw else "0"
    return raw


def clean_and_audit_table(
    joined: TableData,
    out_dir: Path,
    numeric_columns: Optional[Sequence[str]] = None,
    categorical_columns: Optional[Sequence[str]] = None,
    extra_sentinels: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Run Stage 2 transparent cleaning and emit raw_snapshot, cleaned, and 4 quality ledgers."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sentinels = list(DEFAULT_MISSING_SENTINELS)
    if extra_sentinels:
        for s in extra_sentinels:
            if str(s).strip().lower() not in set(x.lower() for x in sentinels):
                sentinels.append(str(s).strip())
    sentinel_set = set(s.lower() for s in sentinels)
    text_sentinel_set = set(s.lower() for s in TEXT_MISSING_SENTINELS)

    data_cols = [c for c in joined.columns if c != "row_id"]
    all_cols = ["row_id"] + data_cols
    num_cols, cat_cols = infer_column_types(
        data_cols,
        joined.rows,
        sentinels,
        declared_numeric=numeric_columns,
        declared_categorical=categorical_columns,
    )
    num_set = set(num_cols)

    raw_rows = []
    cleaned_rows = []
    missing_ledger = []
    invalid_numeric_ledger = []
    true_zero_counts = {c: 0 for c in num_cols}
    numeric_values_by_col = {c: [] for c in num_cols}

    for idx, src_row in enumerate(joined.rows):
        row_id = "R%04d" % (idx + 1)
        raw_rec = {"row_id": row_id}
        clean_rec = {"row_id": row_id}
        row_missing_cols = []
        row_missing_reasons = []
        row_invalid_cols = []
        row_invalid_vals = []

        for col in data_cols:
            raw_val = str(src_row.get(col, ""))
            raw_rec[col] = raw_val
            trimmed = raw_val.strip()
            low = trimmed.lower()

            if col in num_set:
                if trimmed == "" or low in sentinel_set:
                    # Strictly blank ""; NEVER zero-fill!
                    clean_rec[col] = ""
                    row_missing_cols.append(col)
                    reason = "blank" if trimmed == "" else ("sentinel:%s" % trimmed)
                    row_missing_reasons.append("%s=%s" % (col, reason))
                else:
                    try:
                        parsed = float(trimmed)
                        if not math.isfinite(parsed):
                            raise ValueError("non-finite")
                        if parsed == 0.0:
                            true_zero_counts[col] += 1
                        clean_rec[col] = _normalize_numeric_token(trimmed, parsed)
                        numeric_values_by_col[col].append((idx, parsed))
                    except ValueError:
                        # Invalid numeric stays strictly blank ""; NEVER zero-filled!
                        clean_rec[col] = ""
                        row_invalid_cols.append(col)
                        row_invalid_vals.append("%s=%s" % (col, trimmed))
            else:
                if trimmed == "" or low in text_sentinel_set:
                    clean_rec[col] = ""
                    row_missing_cols.append(col)
                    reason = "blank" if trimmed == "" else ("sentinel:%s" % trimmed)
                    row_missing_reasons.append("%s=%s" % (col, reason))
                else:
                    clean_rec[col] = trimmed

        raw_rows.append(raw_rec)
        cleaned_rows.append(clean_rec)
        missing_ledger.append((row_missing_cols, row_missing_reasons))
        invalid_numeric_ledger.append((row_invalid_cols, row_invalid_vals))

    # Ledger 3: Exact duplicate groups (retained by default with sensitivity flag).
    sig_to_indices = {}
    for idx, crec in enumerate(cleaned_rows):
        sig = tuple(crec[c] for c in data_cols)
        sig_to_indices.setdefault(sig, []).append(idx)

    dup_group_by_row = ["" for _ in cleaned_rows]
    dup_extra_by_row = ["false" for _ in cleaned_rows]
    dup_counter = 0
    total_duplicate_extra_rows = 0
    for sig, indices in sig_to_indices.items():
        if len(indices) >= 2:
            dup_counter += 1
            gid = "DUP%03d" % dup_counter
            for pos, ridx in enumerate(indices):
                dup_group_by_row[ridx] = gid
                if pos > 0:
                    dup_extra_by_row[ridx] = "true"
                    total_duplicate_extra_rows += 1

    # Ledger 4: Outliers via Tukey 1.5xIQR AND Modified-Z |M| > 3.5 (flagged & retained).
    outlier_cols_by_row = [[] for _ in cleaned_rows]
    outlier_methods_by_row = [[] for _ in cleaned_rows]
    outlier_thresholds = {}

    for col in num_cols:
        pairs = numeric_values_by_col[col]
        if len(pairs) < 4:
            continue
        vals_sorted = sorted(v for _, v in pairs)
        q1 = _quantile_linear(vals_sorted, 0.25)
        q3 = _quantile_linear(vals_sorted, 0.75)
        iqr = q3 - q1
        tukey_lo = q1 - 1.5 * iqr
        tukey_hi = q3 + 1.5 * iqr

        med = _median_sorted(vals_sorted)
        abs_devs = sorted(abs(v - med) for v in vals_sorted)
        mad = _median_sorted(abs_devs)
        mean_ad = sum(abs_devs) / float(len(abs_devs))

        outlier_thresholds[col] = {
            "q1": q1,
            "q3": q3,
            "iqr": iqr,
            "tukey_low": tukey_lo,
            "tukey_high": tukey_hi,
            "median": med,
            "mad": mad,
        }

        for ridx, val in pairs:
            is_tukey = (iqr > 0.0) and (val < tukey_lo or val > tukey_hi)
            mod_z = 0.0
            if mad > 0.0:
                mod_z = 0.67448975 * (val - med) / mad
            elif mean_ad > 0.0:
                mod_z = (val - med) / (1.253314 * mean_ad)
            is_modz = abs(mod_z) > 3.5

            if is_tukey or is_modz:
                outlier_cols_by_row[ridx].append(col)
                if is_tukey and is_modz:
                    tag = "%s:tukey+modified_z(M=%.2f)" % (col, mod_z)
                elif is_tukey:
                    tag = "%s:tukey" % col
                else:
                    tag = "%s:modified_z(M=%.2f)" % (col, mod_z)
                outlier_methods_by_row[ridx].append(tag)

    quality_cols = [
        "row_id",
        "missing_cols",
        "missing_count",
        "missing_reasons",
        "invalid_numeric_cols",
        "invalid_numeric_count",
        "invalid_numeric_values",
        "exact_duplicate_group",
        "is_duplicate_extra",
        "outlier_cols",
        "outlier_methods",
        "outlier_count",
        "any_quality_flag",
    ]
    quality_rows = []
    total_missing_cells = 0
    total_invalid_numeric_cells = 0
    total_outlier_cells = 0
    rows_with_missing = 0
    rows_with_invalid = 0
    rows_with_outliers = 0

    for idx, crec in enumerate(cleaned_rows):
        m_cols, m_reasons = missing_ledger[idx]
        inv_cols, inv_vals = invalid_numeric_ledger[idx]
        out_cols = outlier_cols_by_row[idx]
        out_methods = outlier_methods_by_row[idx]
        dup_grp = dup_group_by_row[idx]
        dup_extra = dup_extra_by_row[idx]

        total_missing_cells += len(m_cols)
        total_invalid_numeric_cells += len(inv_cols)
        total_outlier_cells += len(out_cols)
        if m_cols:
            rows_with_missing += 1
        if inv_cols:
            rows_with_invalid += 1
        if out_cols:
            rows_with_outliers += 1

        any_flag = bool(m_cols or inv_cols or dup_grp or out_cols)
        quality_rows.append({
            "row_id": crec["row_id"],
            "missing_cols": ";".join(m_cols),
            "missing_count": str(len(m_cols)),
            "missing_reasons": ";".join(m_reasons),
            "invalid_numeric_cols": ";".join(inv_cols),
            "invalid_numeric_count": str(len(inv_cols)),
            "invalid_numeric_values": ";".join(inv_vals),
            "exact_duplicate_group": dup_grp,
            "is_duplicate_extra": dup_extra,
            "outlier_cols": ";".join(out_cols),
            "outlier_methods": ";".join(out_methods),
            "outlier_count": str(len(out_cols)),
            "any_quality_flag": "true" if any_flag else "false",
        })

    raw_csv_text = _format_csv_text(all_cols, raw_rows)
    cleaned_csv_text = _format_csv_text(all_cols, cleaned_rows)
    quality_csv_text = _format_csv_text(quality_cols, quality_rows)

    raw_path = atomic_write_text(out_dir / "raw_snapshot.csv", raw_csv_text)
    cleaned_path = atomic_write_text(out_dir / "cleaned.csv", cleaned_csv_text)
    quality_path = atomic_write_text(out_dir / "row_quality.csv", quality_csv_text)
    cleaned_sha256 = sha256_text(cleaned_csv_text)

    summary = {
        "row_count": len(cleaned_rows),
        "columns": all_cols,
        "numeric_columns": num_cols,
        "categorical_columns": cat_cols,
        "sentinels_used": sentinels,
        "zero_fill_policy": "NEVER_ZERO_FILL_BLANK_ONLY",
        "duplicate_policy": "RETAINED_WITH_SENSITIVITY_FLAG",
        "outlier_policy": "FLAGGED_AND_RETAINED_TUKEY_1_5_IQR_AND_MODZ_3_5",
        "ledgers": {
            "missing": {
                "cells": total_missing_cells,
                "rows": rows_with_missing,
            },
            "invalid_numeric": {
                "cells": total_invalid_numeric_cells,
                "rows": rows_with_invalid,
            },
            "exact_duplicate_group": {
                "groups": dup_counter,
                "extra_rows": total_duplicate_extra_rows,
                "total_rows_in_groups": sum(
                    1 for g in dup_group_by_row if g
                ),
            },
            "outlier": {
                "cells": total_outlier_cells,
                "rows": rows_with_outliers,
                "thresholds": outlier_thresholds,
            },
        },
        "true_zero_counts": true_zero_counts,
        "total_true_zero_cells": sum(true_zero_counts.values()),
        "cleaned_csv_sha256": cleaned_sha256,
        "files": {
            "raw_snapshot": str(raw_path),
            "cleaned": str(cleaned_path),
            "row_quality": str(quality_path),
        },
    }
    atomic_write_json(out_dir / "cleaning_summary.json", summary)
    return summary
