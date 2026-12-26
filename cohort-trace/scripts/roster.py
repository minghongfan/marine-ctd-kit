import sys; sys.dont_write_bytecode = True
import workflow
import csv
import argparse
import shutil
from tempfile import NamedTemporaryFile
import hashlib
import json
import math
import re
from decimal import Decimal
from pathlib import Path

NUMBER = re.compile(r"[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?")
EMPTY = {"", "na", "n/a", "null", "nd", "nan", "<lod", "<loq"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read_json(path):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "Repeated JSON key")
        return dict(pairs)
    return json.loads(path.read_text(encoding=encoding_for(path)), object_pairs_hook=unique)


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def rows_from(folder, spec):
    folder = folder.resolve()
    name = Path(spec["file"])
    path = (folder/name).resolve()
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


def indexed(folder, spec, keys):
    head, rows = rows_from(folder, spec)
    require(all(k in head for k in keys), "Missing join column")
    output = {}
    for line, row in enumerate(rows, 1):
        record = dict(zip(head, row))
        if not keys:
            output[f"row-{line:09d}"] = record
            continue
        parts = [record[k] for k in keys]
        require(all(v and v == v.strip() for v in parts), "Blank or padded identifier")
        key = parts[0] if len(parts) == 1 else json.dumps(parts, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        require(key not in output, "Duplicate identifier " + key + " needs a more specific key")
        output[key] = record
    return head, output


def equivalent(a, b):
    return a == b or (NUMBER.fullmatch(a) and NUMBER.fullmatch(b) and Decimal(a) == Decimal(b))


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
    declared = plan.get("tables", [])
    require(isinstance(declared, list), "Declare tables as an array")
    sources = declared + [q for q in queries(plan).values() if "key" in q]
    for spec in sources:
        require(spec.get("cardinality", "one_to_one") in ("1:1", "one_to_one"),
                "Aggregate repeated observations before a one-to-one join")
        tag, key = spec["tag"], spec.get("key", [])
        keys = [key] if isinstance(key, str) else key
        require(re.fullmatch(r"[A-Za-z_]\w*", tag) and tag not in tables, "Each table needs a distinct tag")
        require(isinstance(keys, list) and (keys or (len(sources) == 1 and not spec.get("mirrors"))) and len(keys) == len(set(keys)) and
                len(keys) == (width or len(keys)), "Declare equally sized join keys")
        width = len(keys)
        head, records = indexed(folder, spec, keys)
        copies = spec.get("mirrors", [])
        for source in [spec, *copies]:
            source_path = (folder/source["file"]).resolve()
            ref = source_path, (source.get("table") or source.get("sql", "")).strip().casefold() if source_path.suffix.lower() not in (".csv", ".tsv") else ""
            require(ref not in used, "A table cannot be its own mirror or appear twice")
            used.add(ref)
        for other in copies:
            names, mirror = indexed(folder, other, keys)
            require(set(head) == set(names) and records.keys() == mirror.keys() and
                    all(equivalent(row[col], mirror[i][col]) for i, row in records.items() for col in head),
                    "Mirror differs from " + tag)
        history[tag] = dict(file=spec["file"], table=spec.get("table"), sql=spec.get("sql"), count=len(records), mirrors=copies)
        tables[tag] = records
        columns.update(tag+"."+h for h in head)
    require(len(tables) >= 2 or (tables and (plan.get("analyses") or plan.get("analysis_mode") == "exploratory")), "Declare linked tables or a keyed analysis")
    derived = plan.get("derive", {})
    fields = list(derived) if isinstance(derived, dict) else [d["name"] for d in derived]
    require(len(set(fields)) == len(fields) and not set(fields).intersection(columns),
            "Use unique derived names distinct from input fields")
    columns.update(fields)
    if len(tables) == 1:
        columns.update(c.split(".", 1)[1] for c in list(columns) if "." in c)
    if primary_plan(plan):
        require(plan["outcome"] in columns and plan["group"] in columns and plan["outcome"] != plan["group"],
                "Select distinct qualified outcome and group columns")
        require(isinstance(plan["unit"], str) and plan["unit"].strip(), "Specify an outcome unit")
    for rule in plan.get("qc", []):
        require(rule["column"] in columns and isinstance(rule["accept"], list) and rule["accept"] and
                all(isinstance(x, str) and x.strip() for x in rule["accept"]), "Invalid quality rule")
    missing = plan.get("missing", [])
    levels = plan.get("levels")
    require(isinstance(missing, list) and all(isinstance(x, str) for x in missing), "Use string missing codes")
    require(levels is None or (isinstance(levels, list) and levels and len(levels) == len(set(levels)) and
            all(isinstance(x, str) and x.strip() for x in levels)), "Choose unique group names")
    return tables, history


def primary_plan(plan):
    return (not plan.get("analyses") and plan.get("analysis_mode") != "exploratory") or all(
        k in plan for k in ("group", "outcome", "unit"))


def population(tables, plan):
    from source_tools import derive_rows
    joined, dropped = {}, []
    for key in sorted(set().union(*tables.values())):
        missing = [tag for tag, table in tables.items() if key not in table]
        if missing:
            dropped.append(dict(id=key, reason="unmatched", detail=",".join(missing), stage="primary"))
        else:
            joined[key] = {tag+"."+k: v for tag, records in tables.items() for k, v in records[key].items()}
    if len(tables) == 1:
        for row in joined.values():
            row.update({k.split(".", 1)[1]: v for k, v in row.items()})
    raw = list(joined.values())
    if plan.get("derive"):
        codes = EMPTY.union(s.strip().casefold() for s in plan.get("missing", []))
        clean = [{k: None if v.strip().casefold() in codes else v for k, v in r.items()} for r in raw]
        computed = derive_rows(clean, plan["derive"])
        for row, update in zip(raw, computed):
            row.update({k: str(v) if v is not None else "" for k, v in update.items() if k not in row})
    for key, row in list(joined.items()):
        failed = [r["column"] for r in plan.get("qc", []) if row[r["column"]] not in r["accept"]]
        if failed:
            dropped.append(dict(id=key, reason="qc_fail", detail=",".join(failed), stage="primary"))
            del joined[key]
    return joined, sorted(dropped, key=lambda r: r["id"])


def select(tables, plan, linked=None):
    joined, base = linked or population(tables, plan)
    accepted, dropped = [], list(base)
    absent = EMPTY.union(s.strip().casefold() for s in plan.get("missing", []))
    for key, row in joined.items():
        group, value = row[plan["group"]], row[plan["outcome"]].strip()
        if not group.strip() or (plan.get("levels") and group not in plan["levels"]):
            reason, detail = "outside_group", plan["group"]
        elif value.casefold() in absent:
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
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Use ordinary files in the case directories")
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(1024*1024), b""):
                    h.update(block)
            result[path.relative_to(root).as_posix()] = h.hexdigest()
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
                             and (any(p.is_file() and p.stat().st_size for p in out.iterdir() if p.name != "result.json")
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
            dest = out/p.relative_to(backup)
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
