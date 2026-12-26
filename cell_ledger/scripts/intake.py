import sys; sys.dont_write_bytecode = True
"""Read committed assay tables once per pass, retaining physical source coordinates."""
import csv
import io
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from guard import encoding_for

DATABASES = {".db", ".sqlite", ".sqlite3"}
SOURCE_KEYS = ("file", "source", "data")
SUMMARY = {"mean", "avg", "average", "median", "std", "stddev", "sd", "sem", "stderr", "stdev",
           "variance", "q1", "q3", "iqr", "均值", "平均值", "平均数", "中位数", "标准差", "标准误"}
SPREAD = {"std", "stddev", "sd", "sem", "stderr", "stdev", "iqr", "标准差", "标准误"}
COUNTS = {"n", "count", "replicates", "样本量", "重复数", "样本数"}
IDENTITY = {"id", "sample", "sampleid", "specimen", "samplecode", "code", "batch", "batchid", "lot",
            "lotid", "run", "runid", "replicate", "replicateid", "catalyst", "catalystid", "material",
            "group", "treatment", "样品", "样本", "编号", "样品编号", "样本编号", "催化剂", "批号", "批次", "组别"}
ANALYTES = {"analyte", "measurement", "metric", "parameter", "variable", "property", "indicator",
            "species", "component", "element", "分析物", "组分", "指标", "项目", "元素", "检测项目", "测量项目"}
VALUES = {"value", "result", "reading", "measuredvalue", "measurementvalue", "数值", "读数", "值", "测量值", "结果"}
UNITS = {"unit", "units", "uom", "unitcolumn", "单位", "计量单位"}
UNIT_SUFFIX = re.compile(r"(?:\d|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\)|\])\s*((?![Ee][+-]?\d|[xX]\s*10|to\s*[+-]?\d)[a-zA-Zµμ°℃%‰Ω][\wµμ°℃%‰Ω²³⁻⁰¹⁺./·^ -]*)$")
HEADER_UNIT = re.compile(r"[\[(]([^()\[\]]+)[\])]$")
SIMPLE_UNIT = re.compile(r"(?:^|[_ /])((?:[µμnumkMG]?)(?:m²|m⁻²|W|A|V|g|L|mol|M|Pa|J|Hz|s|m|g/L|mol/L)|°C|℃|K|%)$")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def repair(value, row, col, log):
    for name, action in (("BOM", lambda s: s.replace("\ufeff", "")),
                         ("ZWSP", lambda s: s.replace("\u200b", "")),
                         ("fullwidth", lambda s: "".join(chr(ord(c)-65248) if "！" <= c <= "～" else c
                                                        for c in s).replace("\u3000", " ")),
                         ("minus", lambda s: s.replace("−", "-")), ("space", str.strip)):
        updated = action(value)
        if updated != value:
            log.append(dict(record=row, column=col, action=name, before=value, after=updated))
            value = updated
    return value


def token(s):
    return re.sub(r"[\W_]", "", s.casefold())


def contains_stat(s, names):
    return (bool(set(re.findall(r"[a-z0-9]+", s.casefold())) & names) or
            any(name in s for name in names if not name.isascii()))


def summary_columns(header):
    return any(contains_stat(h, SUMMARY) for h in header) or (
        any(token(h) in COUNTS for h in header) and
        any(contains_stat(h, {"min", "max", "sum", "total", "最小值", "最大值", "总计"}) for h in header))


def header_unit(h):
    hit = HEADER_UNIT.search(h) or SIMPLE_UNIT.search(h)
    return hit[1].strip() if hit else ""


def suffix(value):
    """Conservative inference for attached units. Do not read an exponent as a unit."""
    hit = UNIT_SUFFIX.search(value)
    return hit[1].strip() if hit else ""


def specifications(recipe):
    if "sources" in recipe:
        items = recipe["sources"]
        require(isinstance(items, list) and items, "sources must contain at least one table")
    else:
        alias = next((recipe[k] for k in SOURCE_KEYS if k in recipe), None)
        file = recipe.get("table", alias)
        relation = recipe.get("relation")
        if alias and "table" in recipe and Path(str(alias)).suffix.lower() in DATABASES:
            file, relation = alias, recipe.get("relation", recipe["table"])
        items = [{"file":file, "table":relation}]
    specs = []
    for item in items:
        spec = dict(item) if isinstance(item, dict) else {"file":item}
        require(isinstance(spec.get("file"), str) and spec["file"], "Specify a source file")
        for k in ("encoding", "delimiter"):
            if k in recipe:
                spec.setdefault(k, recipe[k])
        specs.append(spec)
    return specs


@contextmanager
def database(path):
    require(not any(Path(str(path)+ext).exists() and Path(str(path)+ext).stat().st_size
                    for ext in ("-wal", "-journal")), "Supply a committed database snapshot")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        require(db.execute("PRAGMA query_only").fetchone() == (1,), "Read-only check failed")
        yield db


def relations(db):
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            if not r[0].startswith("sqlite_")]


def read_source(src, spec):
    path = (src / spec["file"]).resolve()
    require(src.resolve() in path.parents and path.is_file() and not Path(spec["file"]).is_absolute(),
            "Invalid table path")
    fmt = path.suffix.lower()
    if fmt in DATABASES:
        with database(path) as db:
            names = relations(db)
            table = spec.get("table") or spec.get("relation") or (names[0] if len(names) == 1 else None)
            require(table in names, "Specify an existing SQLite table")
            spec["table"] = table
            cursor = db.execute('SELECT * FROM "' + table.replace('"', '""') + '"')
            data = [[d[0] for d in cursor.description]]
            data.extend([str(x) if x is not None else "" for x in row] for row in cursor)
    else:
        require(fmt in (".csv", ".tsv"), "Use CSV, TSV or SQLite")
        blob = path.read_bytes()
        codec = spec.get("encoding") or encoding_for(path)
        try:
            decoded = blob.decode(codec)
        except UnicodeDecodeError:
            if spec.get("encoding") or codec != "utf-8-sig":
                raise
            codec, decoded = "gb18030", blob.decode("gb18030")
        delimiter = spec.get("delimiter")
        if delimiter is None:
            delimiter = "\t" if fmt == ".tsv" else ","
            first = decoded.split("\n", 1)[0]
            if delimiter not in first:
                delimiter = next((d for d in ("\t", ";", "|") if d in first), delimiter)
        delimiter = "\t" if delimiter in ("\\t", "tab") else delimiter
        require(isinstance(delimiter, str) and len(delimiter) == 1, "Expected one delimiter character")
        spec.update(encoding=codec, delimiter=delimiter)
        data = list(csv.reader(io.StringIO(decoded.removeprefix("\ufeff"), newline=""),
                               delimiter=delimiter, strict=True))
        if data and data[0] and (decoded.startswith("\ufeff") or blob.startswith(
                (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff"))):
            data[0][0] = "\ufeff" + data[0][0]
    require(data and data[0] and all(len(row) == len(data[0]) for row in data), "Empty or ragged table")
    return data


@dataclass
class Sheet:
    raw: list
    clean: list
    changes: list
    origins: dict


def collect(src, specs):
    raw, clean, changes, origins = [], [], [], {}
    for spec in specs:
        rows = read_source(src, spec)
        for local, row in enumerate(rows, 1):
            record = 1 if local == 1 else len(raw)+1
            origin = dict(source_file=spec["file"], source_table=spec.get("table") or "", source_record=local)
            start = len(changes)
            repaired = [repair(v, record, j, changes) for j, v in enumerate(row, 1)]
            for change in changes[start:]:
                change.update(origin)
            if local == 1:
                require(all(repaired) and len(set(repaired)) == len(repaired),
                        "Blank or colliding headers after repair")
                if clean:
                    require(repaired == clean[0], "Sources require identical ordered headers after repair")
                    continue
            raw.append(row)
            clean.append(repaired)
            origins[record] = origin
    return Sheet(raw, clean, changes, origins)


def infer(header, rows):
    """Suggest only choices supported by the headers or observed cells."""
    def named(names):
        return next((h for h in header if token(h) in names), None)
    def cells(h):
        j = header.index(h)
        return [r[j] for r in rows if r[j]]
    def observed(h):
        values = cells(h)
        return any(re.match(r"^(?:[<>≤≥[(]?\s*[+-]?(?:\d|\.\d)|ND$|<LO[DQ]|>ULOQ)", s, re.I)
                   for s in values)
    analyte, value, units = named(ANALYTES), named(VALUES), named(UNITS)
    summary = summary_columns(header)
    excluded = {units}
    if analyte and value:
        excluded.update((analyte, value))
    keys = [h for h in header if h not in excluded and (token(h) in IDENTITY or
            re.search(r"(?:^|[_ -])(?:id|code)$|编号$", h, re.I))]
    if not keys:
        keys = [h for h in header if h not in excluded and token(h) not in COUNTS and
                not contains_stat(h, SUMMARY) and not observed(h)][:1]
        if not keys and not summary:
            keys = [h for h in header if h not in excluded][:1]
    plan = {"identity":keys}
    if summary:
        plan["grain"] = "summary"
    if analyte and value:
        plan.update(analyte=analyte, value=value, units={})
        if units:
            plan["unit_column"] = units
        j, k = header.index(analyte), header.index(value)
        for row in rows:
            if row[j]:
                u = (row[header.index(units)] if units else "") or suffix(row[k]) or header_unit(value)
                if u or row[j] not in plan["units"]:
                    if plan["units"].get(row[j]) in (None, "unspecified"):
                        plan["units"][row[j]] = u or "unspecified"
    else:
        plan["measures"] = {}
        for h in header:
            if h in keys or h == units or token(h) in COUNTS or re.search(
                    r"(^|[ _-])(date|timepoint|timestamp)($|[ _-])|日期", h, re.I):
                continue
            if not observed(h) and not contains_stat(h, SUMMARY) and not header_unit(h):
                continue
            u = header_unit(h) or next((suffix(s) for s in cells(h) if suffix(s)), "")
            if not u and units:
                options = set(cells(units))
                if len(options) == 1:
                    u = next(iter(options))
            u = u or "unspecified"
            plan["measures"][h] = {"from":u, "to":u, "places":6}
    return plan


def discover(src, work):
    """Inventory every candidate relation, grouping only matching repaired headers."""
    lines, notes, groups = [], [], {}
    for path in sorted(src.rglob("*")):
        fmt = path.suffix.lower()
        if not path.is_file() or fmt not in DATABASES | {".csv", ".tsv"}:
            continue
        name = path.relative_to(src).as_posix()
        try:
            if fmt in DATABASES:
                with database(path) as db:
                    tables = relations(db)
                lines.append(f"\nSQLite {name} — " + ", ".join(tables))
            else:
                tables = [None]
        except (ValueError, OSError, sqlite3.Error) as exc:
            notes.append(f"{name}: {exc}")
            continue
        for table in tables:
            spec = {"file":name}
            if table is not None:
                spec["table"] = table
            try:
                sheet = collect(src, [spec])
            except (OSError, ValueError, LookupError, csv.Error, sqlite3.Error) as exc:
                notes.append(f"{name} {table or ''}: {exc}")
                continue
            header, rows = sheet.clean[0], sheet.clean[1:]
            plan = infer(header, rows)
            layout = plan.get("grain", "long" if "analyte" in plan else "wide")
            lines.extend(["", "## " + name + (" / " + table if table else ""),
                          f"Layout: {layout} · {len(rows)} records · {spec.get('encoding','SQLite')}",
                          "Columns: " + json.dumps(header, ensure_ascii=False),
                          "Sample IDs: " + json.dumps([[r[header.index(h)] for h in plan["identity"]]
                                                       for r in rows[:5]], ensure_ascii=False),
                          "Units and columns: " + json.dumps(plan, ensure_ascii=False)])
            if plan.get("unit_column"):
                j = header.index(plan["unit_column"])
                lines.append("Observed units: " + json.dumps(sorted({r[j] for r in rows if r[j]}), ensure_ascii=False))
            if rows:
                specs, records = groups.setdefault(tuple(header), ([], []))
                specs.append(spec)
                records.extend(rows)
    if not groups:
        return {}, lines, notes + ["No readable nonempty data tables found."]
    if len(groups) > 1:
        notes.append("Different headers found. Review the selected group before combining sources.")
    header, (specs, records) = max(groups.items(), key=lambda item: len(item[1][1]))
    starter = infer(list(header), records)
    if len(specs) == 1:
        spec = specs[0]
        starter.update(table=spec["file"])
        if spec.get("table"):
            starter["relation"] = spec["table"]
        for k in ("encoding", "delimiter"):
            if k in spec:
                starter[k] = spec[k]
    else:
        starter["sources"] = specs
    if "unspecified" in json.dumps(starter):
        notes.append("Unspecified units have no conversion. Check the source or supply declared units.")
    if not starter.get("identity") and not starter.get("grain"):
        notes.append("Specify meaningful identity columns before deduplication.")
    return starter, lines, notes
