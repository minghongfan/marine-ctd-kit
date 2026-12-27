import sys; sys.dont_write_bytecode = True
import workflow
import cleaning
import statistics as st
from collections import Counter
import csv
import argparse
import shutil
from tempfile import NamedTemporaryFile
import hashlib
import json
import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

NUMBER = re.compile(r"[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?")
EMPTY = {"", "na", "n/a", "null", "none", "nd", "nan", "<lod", "<loq", "<uloq", ">uloq",
         "未检出", "-999", "−999"}


def missing_codes(plan):
    extra = plan.get("missing", [])
    require(isinstance(extra, list) and all(type(v) in (str, int, float) for v in extra),
            "Use a list of scalar missing codes")
    return EMPTY | {str(v).strip().casefold() for v in extra}


def is_missing(value, codes=EMPTY):
    """Treat numeric spellings of -999 identically without rounding nearby values."""
    if value is None:
        return True
    token = str(value).strip().casefold()
    if token in codes or token in EMPTY:
        return True
    if token.startswith(("-", "−")):
        try:
            return Decimal(token.replace("−", "-")) == -999
        except InvalidOperation:
            pass
    return False


def matches(row, rule, codes=EMPTY):
    return cleaning.matches(row, rule, codes)


def funnel(ledger):
    counts = [ledger[0]["before_n"]] if ledger else []
    for step in ledger:
        if step["after_n"] != counts[-1]:
            counts.append(step["after_n"])
    return counts


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read_json(path):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "Repeated JSON key")
        return dict(pairs)
    return json.loads(path.read_text(encoding=encoding_for(path)), object_pairs_hook=unique)


def snapshot(folder):
    folder = folder.resolve()
    return {p.resolve().relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def rows_from(folder, spec):
    folder = folder.resolve()
    name = Path(spec["file"])
    require(not name.is_absolute() and not name.drive and ".." not in name.parts and
            ":" not in str(name) and "\\" not in str(spec["file"]), "Invalid source filename")
    candidate = folder
    for part in name.parts:
        candidate = candidate/part
        require(not candidate.is_symlink() and not getattr(candidate, "is_junction", lambda: False)(),
                "Linked sources are not allowed")
    path = candidate.resolve()
    require(not name.is_absolute() and folder in path.parents and path.is_file(), "Invalid source file")
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        require("sql" not in spec and "table" not in spec, "SQL requires a database")
        with path.open(encoding=encoding_for(path), newline="") as f:
            reader = csv.reader(f, delimiter="\t" if suffix == ".tsv" else ",", strict=True)
            head, rows = next(reader, []), list(reader)
    else:
        from source_tools import select_rows
        require(suffix in (".db", ".sqlite", ".sqlite3"), "Use CSV, TSV or SQLite")
        head, values = select_rows(path, table=spec.get("table"), sql=spec.get("sql"))
        rows = [["" if v is None else str(v) for v in r] for r in values]
    require(head and all(h.strip() for h in head) and len(head) == len(set(head)) and
            all(len(row) == len(head) for row in rows), "Missing, duplicate or ragged columns")
    return head, rows


def indexed(folder, spec, keys, codes=EMPTY):
    head, rows = rows_from(folder, spec)
    require(all(k in head for k in keys), "Missing join column")
    output = {}
    for line, row in enumerate(rows, 1):
        record = dict(zip(head, row))
        if not keys:
            output[f"row-{line:09d}"] = record
            continue
        parts = [record[k] for k in keys]
        require(all(not is_missing(v, codes) and v == v.strip() for v in parts), "Blank or padded identifier")
        key = parts[0] if len(parts) == 1 else json.dumps(parts, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        require(key not in output, "Duplicate identifier " + key + " needs a more specific key")
        output[key] = record
    return head, output


def _cell(value, codes):
    if is_missing(value, codes):
        return None
    # Preserve padded identifiers and compare decimal spellings without floating error.
    return Decimal(value) if NUMBER.fullmatch(value) else value


def equivalent(a, b):
    return _cell(a, EMPTY) == _cell(b, EMPTY)


def mirror_check(folder, tag, head, records, keys, other, index, codes):
    required = other.get("required", True)
    require(type(required) is bool, "Mirror required must be a boolean")
    source = other["file"]
    if other.get("table") or other.get("sql"):
        source += " / " + (other.get("table") or other["sql"])
    result = dict(id=other.get("id", f"mirror_{tag}_{index}"), kind="mirror", source=source,
                  target=tag, required=required, affected="All analyses using " + tag,
                  sql_value=None, pipeline_value=len(records), difference=None, status="error",
                  next_step="Check the snapshot, key uniqueness, column names, units and missing codes.")
    try:
        names, mirror = indexed(folder, other, keys, codes)
        common = sorted(set(head) & set(names))
        require(common, "No common mirror columns")
        result.update(sql_value=len(mirror), difference=len(mirror)-len(records), common_columns=common)
        if keys:
            differing = sorted(set(records) ^ set(mirror) | {
                k for k in records.keys() & mirror.keys()
                if any(_cell(records[k][c], codes) != _cell(mirror[k][c], codes) for c in common)})
            valid = not differing and set(names) == set(head)
            result.update(differing_ids=differing, different_columns=sorted(set(names) ^ set(head)))
        else:
            # An unordered bag counts exact repeats. Equal means alone cannot prove agreement.
            def bag(data):
                return Counter(tuple(_cell(row[c], codes) for c in common) for row in data.values())

            def means(data):
                values = {}
                for c in common:
                    numbers = [cleaning.number(r[c]) for r in data.values() if not is_missing(r[c], codes)]
                    if numbers and None not in numbers:
                        values[c] = st.fmean(numbers)
                return values

            source_bag, mirror_bag = bag(records), bag(mirror)
            result.update(pipeline_means=means(records), sql_means=means(mirror),
                          missing_rows=sum((source_bag-mirror_bag).values()),
                          extra_rows=sum((mirror_bag-source_bag).values()))
            result["mean_differences"] = {c: result["sql_means"][c]-value
                                          for c, value in result["pipeline_means"].items()
                                          if c in result["sql_means"]}
            valid = source_bag == mirror_bag
        result["status"] = "match" if valid else "mismatch"
        if valid:
            result["next_step"] = "None"
        else:
            if keys:
                detail = f'{len(differing)} differing identifiers. Column differences: {result["different_columns"]}.'
            else:
                detail = (f'{result["missing_rows"]} missing and {result["extra_rows"]} extra rows. '
                          f'Mirror minus source means: {result["mean_differences"]}.')
            result["error"] = "Mirror differs from " + tag + ". " + detail
    except (ValueError, OSError, csv.Error) as exc:
        result["error"] = str(exc)
    return result


def queries(plan):
    """Keyed queries join the cohort. Unkeyed queries are additional evidence only."""
    raw = plan.get("sql_queries", [])
    if isinstance(raw, dict):
        raw = [dict(spec, tag=tag) for tag, spec in raw.items()]
    require(isinstance(raw, list), "Declare sql_queries as an array or a name-to-query mapping")
    result = {}
    for entry in raw:
        tag = entry.get("tag", entry.get("name", entry.get("id", "")))
        require(re.fullmatch(r"[A-Za-z_]\w*", tag) and tag not in result and entry.get("sql"),
                "Each SQL query needs a distinct name and sql")
        result[tag] = dict(entry, tag=tag)
    return result


def query_tables(folder, plan):
    return {tag: rows_from(folder, spec) for tag, spec in queries(plan).items() if "key" not in spec}


def assemble(folder, plan):
    tables, history, columns, used = {}, {}, set(), set()
    width = None
    codes = missing_codes(plan)
    declared = plan.get("tables", [])
    require(isinstance(declared, list), "Declare tables as an array")
    sources = declared + [q for q in queries(plan).values() if "key" in q]
    for spec in sources:
        require(spec.get("cardinality", "one_to_one") in ("1:1", "one_to_one"),
                "Aggregate repeated observations before a one-to-one join")
        tag, key = spec["tag"], spec.get("key", [])
        keys = [key] if isinstance(key, str) else key
        require(re.fullmatch(r"[A-Za-z_]\w*", tag) and tag not in tables, "Each table needs a distinct tag")
        require(isinstance(keys, list) and (keys or len(sources) == 1) and len(keys) == len(set(keys)) and
                len(keys) == (width or len(keys)), "Declare equally sized join keys")
        width = len(keys)
        head, records = indexed(folder, spec, keys, codes)
        copies = spec.get("mirrors", [])
        require(isinstance(copies, list) and all(isinstance(m, dict) for m in copies),
                "Declare mirrors as a list of source objects")
        for source in [spec, *copies]:
            require(isinstance(source.get("file"), str) and not Path(source["file"]).is_absolute()
                    and ".." not in Path(source["file"]).parts and ":" not in source["file"]
                    and "\\" not in source["file"], "Invalid source filename")
            source_path = (folder/source["file"]).resolve()
            ref = source_path, (source.get("table") or source.get("sql", "")).strip().casefold() if source_path.suffix.lower() not in (".csv", ".tsv") else ""
            require(ref not in used, "A table cannot be its own mirror or appear twice")
            used.add(ref)
        checks = [mirror_check(folder, tag, head, records, keys, other, n, codes)
                  for n, other in enumerate(copies, 1)]
        history[tag] = dict(file=spec["file"], table=spec.get("table"), sql=spec.get("sql"),
                            count=len(records), columns=head, mirrors=copies, mirror_checks=checks)
        tables[tag] = records
        columns.update(tag+"."+h for h in head)
    require(tables, "Declare at least one input table")
    derived = plan.get("derive", {})
    fields = list(derived) if isinstance(derived, dict) else [d["name"] for d in derived]
    require(len(set(fields)) == len(fields) and not set(fields).intersection(columns),
            "Use unique derived names distinct from input fields")
    columns.update(fields)
    if len(tables) == 1:
        columns.update(c.split(".", 1)[1] for c in list(columns) if "." in c)
    steps = plan.get("cleaning_steps", [])
    require(isinstance(steps, list), "cleaning_steps must be an ordered array")
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Cleaning steps must be objects")
        if step.get("output"):
            columns.add(step["output"])
        names = step.get("columns", [])
        for col in ([names] if isinstance(names, str) else names):
            require(isinstance(col, str), "Cleaning columns must be names")
            columns.add("imputed_" + col)
    if primary_plan(plan):
        require(plan["outcome"] in columns and plan["group"] in columns and plan["outcome"] != plan["group"],
                "Select distinct qualified outcome and group columns")
        require(isinstance(plan["unit"], str) and plan["unit"].strip(), "Specify an outcome unit")
    for rule in plan.get("qc", []):
        require(rule["column"] in columns and isinstance(rule["accept"], list) and rule["accept"] and
                all(isinstance(x, str) and x.strip() for x in rule["accept"]), "Invalid quality rule")
    levels = plan.get("levels")
    require(levels is None or (isinstance(levels, list) and levels and len(levels) == len(set(levels)) and
            all(isinstance(x, str) and x.strip() for x in levels)), "Choose unique group names")
    return tables, history


def primary_plan(plan):
    return (not plan.get("analyses") and plan.get("analysis_mode") != "exploratory") or all(
        k in plan for k in ("group", "outcome", "unit"))


def population(tables, plan, ledger=None, *, independent=False):
    """Link records by identity, preserve source order for deduplication and sort final IDs."""
    from source_tools import derive_rows
    codes = missing_codes(plan)
    all_ids = list(dict.fromkeys(k for source in tables.values() for k in source))
    if independent:
        common = set.intersection(*(set(source) for source in tables.values()))
        joined = {key: {} for key in all_ids if key in common}
        for tag, source in tables.items():
            for key in joined:
                joined[key].update({tag+"."+col: value for col, value in source[key].items()})
    else:
        joined = {key: {tag+"."+col: value for tag, source in tables.items()
                        for col, value in source[key].items()}
                  for key in all_ids if all(key in t for t in tables.values())}
    dropped = [dict(id=k, reason="unmatched", detail=",".join(t for t, data in tables.items() if k not in data),
                    stage="primary") for k in all_ids if k not in joined]
    cleaning.record(ledger, "join", {"tables": list(tables), "how": "inner"}, len(all_ids), joined,
                    [r["id"] for r in dropped], before={k: len(v) for k, v in tables.items()},
                    after={"linked": len(joined)})
    aliases = {}
    if joined and len(tables) == 1:
        aliases = {col: col.split(".", 1)[1] for col in next(iter(joined.values()))}
        require(not set(aliases).intersection(aliases.values()), "Ambiguous qualified source names")
    for row in joined.values():
        for field, v in row.items():
            if is_missing(v, codes):
                row[field] = ""
        row.update({short: row[long] for long, short in aliases.items()})
    if plan.get("derive") and joined:
        computed = derive_rows([{k: (v if v else None) for k, v in row.items()}
                                for row in joined.values()], plan["derive"])
        for row, update in zip(joined.values(), computed):
            row.update({k: "" if is_missing(v, codes) else str(v) for k, v in update.items() if k not in row})
    qc = plan.get("qc", [])
    if qc:
        fields = list(dict.fromkeys(r["column"] for r in qc))
        before_n = len(joined)
        before = cleaning.summary(joined, fields)
        removed = []
        for key, row in list(joined.items()):
            failed = [r["column"] for r in qc if row[r["column"]] not in r["accept"]]
            if failed:
                dropped.append(dict(id=key, reason="qc_fail", detail=",".join(failed), stage="primary"))
                removed.append(key)
                del joined[key]
        cleaning.record(ledger, "qc", qc, before_n, joined, removed, before=before,
                        after=cleaning.summary(joined, fields))
    cleaning.execute(joined, plan.get("cleaning_steps", []), aliases, codes, dropped, ledger, independent)
    return dict(sorted(joined.items())), sorted(dropped, key=lambda r: r["id"])


def select(tables, plan, linked=None):
    joined, base = linked or population(tables, plan)
    accepted, dropped = [], list(base)
    absent = missing_codes(plan)
    for key, row in joined.items():
        group, value = row[plan["group"]], row[plan["outcome"]].strip()
        if is_missing(group, absent) or (plan.get("levels") and group not in plan["levels"]):
            reason, detail = "outside_group", plan["group"]
        elif is_missing(value, absent):
            reason, detail = "missing_outcome", plan["outcome"]
        else:
            try:
                number = float(value)
            except ValueError:
                number = math.nan
            if math.isfinite(number):
                accepted.append(dict(id=key, group=group, value=number))
                continue
            reason, detail = "invalid_outcome", plan["outcome"]
        dropped.append(dict(id=key, reason=reason, detail=detail, stage="primary"))
    return accepted, sorted(dropped, key=lambda r: r["id"])


_AUTO = workflow.AUTO
_MEDIA = {".csv", ".tsv", ".xlsx", ".txt", ".md", ".json", ".pptx", ".png",
          ".pdf", ".svg", ".jpg", ".jpeg", ".py", ".sh", ".zip", ".docx", ".html"}
_CONTEXT = {}


def encoding_for(path):
    """Recognize BOMs before decoding. Keep hashing and SQLite access on original bytes."""
    with Path(path).open("rb") as f:
        head = f.read(512)
    if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if b"\0" in head:
        even, odd = head[::2].count(0), head[1::2].count(0)
        if max(even, odd) >= 2 and min(even, odd)*4 < max(even, odd):
            return "utf-16-le" if odd > even else "utf-16-be"
    return "utf-8-sig"


def _read(file):
    return json.loads(file.read_text(encoding=encoding_for(file)))


def _store(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw)
    Path(f.name).replace(path)


def _fingerprints(root):
    result = {}
    root = root.resolve()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Use ordinary files in the case directories")
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(1024*1024), b""):
                    h.update(block)
            result[path.resolve().relative_to(root).as_posix()] = h.hexdigest()
    return result


def _contract(case):
    return workflow.rules(case)


def check_fields(case, bound):
    return workflow.bound(case, bound)


def _present(out, value, desc=None):
    return workflow.valid(out, value, desc)


def attest(case, result):
    if not _CONTEXT:
        return result
    out = _CONTEXT["out"]
    fields = _contract(case)
    if workflow.ACTIVE and result.get("status") == "completed":
        notes = result.setdefault("warnings", [])
        for item in result.get("uncertainty", []):
            if item not in notes:
                notes.append(item)
        result["uncertainty"] = []
        for k in ("allowed_files", "required_files", "required_figures", "required_fields", "required_keys", "properties", "required"):
            if k not in fields and result.get(k) is None:
                result.pop(k, None)
    result["provenance"] = {"input_sha256": _CONTEXT["hashes"]}
    for field in fields:
        result.setdefault(field, None)
    missing = [k for k, rule in fields.items() if k not in _AUTO | workflow.UNBOUND and not _present(out, result[k], rule)]
    result["all_present"] = (not missing and result.get("case_id") == case["case_id"]
                             and (any(p.is_file() and p.stat().st_size for p in out.rglob("*") if p.name != "result.json")
                                  or (isinstance(case.get("output_contract"), dict)
                                      and "allowed_files" in case["output_contract"] and bool(result.get("metrics")))))
    if result.get("status") == "completed" and not result["all_present"]:
        result.update(status="partial", uncertainty=["Missing or invalid delivery: " + ", ".join(missing)])
    return result


def _restore(backup, out, previous_files):
    if not any(backup.iterdir()):
        return
    # Move only new artifacts of the failed revision to scratch. Keep the failure status visible.
    quarantine = backup.parent/("rejected-"+backup.name)
    for name in _fingerprints(out).keys() - previous_files.keys() - {"result.json"}:
        dest = quarantine/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out/name), str(dest))
    for p in backup.rglob("*"):
        if p.is_file():
            dest = out/p.resolve().relative_to(backup.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)


def protect(entry, rewrite=False):
    return workflow.run(entry, _protect, rewrite)


def _protect(entry, rewrite=False):
    """Keep verified artifacts in scratch during a rebuild. Leave failures explicit."""
    if "-h" in sys.argv or "--help" in sys.argv:
        return entry()
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        parser.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(default))
    cfg, _ = parser.parse_known_args()
    src, work, out = [p.resolve() for p in (cfg.i, cfg.w, cfg.o)]
    roots = (src, work, out)
    if len(set(roots)) != 3 or any(a in b.parents for a in roots for b in roots):
        raise SystemExit("Choose disjoint input, work and delivery directories")
    final = out/"result.json"
    try:
        case = _read(src/"case.json")
        partial = dict.fromkeys(_contract(case))
        partial.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Verification pending"],
                       provenance={})
        out.mkdir(parents=True, exist_ok=True)
        if any(p.is_symlink() for p in out.rglob("*")):
            raise ValueError("Refusing linked output paths")
        if rewrite or not final.exists():
            _store(final, partial)
        work.mkdir(parents=True, exist_ok=True)
        hashes = _fingerprints(src)
        _CONTEXT.update(out=out, hashes=hashes)
        receipt = work/(".verified-"+hashlib.sha256(str(out).encode()).hexdigest()[:16]+".json")
        with workflow.scratch(dir=work, prefix="safekeep-") as tmp:
            backup = Path(tmp)
            previous, current = {}, {}
            if rewrite and receipt.is_file():
                previous = _read(receipt)
                current = _fingerprints(out)
                if previous.get("case_id") == case["case_id"] and previous.get("files") and all(
                        current.get(k) == v for k, v in previous["files"].items()):
                    for name in previous["files"]:
                        dest = backup/name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(out/name, dest)
            failure = None
            try:
                code = entry()
            except (SystemExit, Exception) as exc:
                failure = exc
                code = exc.code if isinstance(exc, SystemExit) else 1
            try:
                data = _read(final)
                if data.get("case_id") != case["case_id"] or _fingerprints(src) != hashes:
                    raise ValueError("Input contents or case identifier changed")
                if code and data.get("status") == "completed":
                    data = dict(partial)
                if failure and data.get("uncertainty") == partial["uncertainty"]:
                    data["uncertainty"] = [str(failure) or type(failure).__name__]
                if any(backup.iterdir()) and data.get("status") == "completed":
                    severe = ("blank or nearly uniform page", "text crosses the page boundary", "possible overlapping text")
                    findings = [s for s in data.get("uncertainty", []) if any(w in s for w in severe)]
                    if set(findings) - set(previous.get("findings", [])):
                        data.update(status="partial", uncertainty=["New layout regression"] + findings)
                        code = 1
                complete = data.get("status") == "completed"
                attest(case, data)
                if (complete and data["status"] != "completed") or (data.get("uncertainty") and
                        str(data["uncertainty"][0]).startswith("Missing or invalid delivery:")):
                    code = 1
                if not workflow.ACTIVE and not code and data["status"] == "completed":
                    files = _fingerprints(out)
                    files.pop("result.json", None)
                    _store(receipt, dict(case_id=case["case_id"], files=files, findings=data.get("uncertainty", [])))
                elif any(backup.iterdir()):
                    _restore(backup, out, current)
                    data["restored"] = sorted(previous["files"])
                    data["all_present"] = False
                    if "delivery_check.json" in previous["files"]:
                        _store(out/"delivery_check.json", dict(ok=False, case_id=case["case_id"],
                                                               reason="Restored an earlier verified run"))
                _store(final, data)
            except Exception:
                _restore(backup, out, current)
                raise
            if failure:
                raise SystemExit(code if isinstance(failure, SystemExit) else ascii(str(failure)))
            return code
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if "partial" in locals() and out.is_dir() and not final.is_symlink():
            partial["uncertainty"] = [str(exc) or type(exc).__name__]
            try:
                _store(final, partial)
            except OSError as err:
                raise SystemExit(ascii(str(err))) from err
        raise SystemExit(ascii(str(exc))) from exc
    finally:
        _CONTEXT.clear()


def cli(entry, rewrite):
    """Use exit 2 for an incomplete analysis while preserving library return codes."""
    try:
        code = protect(entry, rewrite)
    except SystemExit as exc:
        if exc.code in (None, 0):
            return 0
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
        return 2
    return 2 if code else 0
