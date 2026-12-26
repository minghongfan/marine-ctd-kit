import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, check_fields, _contract, allowed_files
from release import replay, table
import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import statistics
from contextlib import closing
from collections import Counter, defaultdict
from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from pathlib import Path
from tempfile import NamedTemporaryFile

FIELDS = "record column field raw key state exact spread display unit classification bound operator disposition selected_record".split()
CHANGES = "record column action before after".split()
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
READING = re.compile(rf"({NUMBER})(?:\s*±\s*({NUMBER}))?")
RANGE = re.compile(rf"(?:\[\s*({NUMBER})\s*,\s*({NUMBER})\s*\]|({NUMBER})\s*(?:–|~|to|\.\.)\s*({NUMBER}))")
MISSING = {"": "blank", "NA": "na", "ND": "nd", "<LOD": "lod", "<LOQ": "loq"}
UNITS = {("ug/L", "mg/L"): ("0.001", "0"), ("mol/L", "mmol/L"): ("1000", "0"),
         ("K", "C"): ("1", "-273.15"), ("C", "K"): ("1", "273.15"),
         ("mW", "W"): ("0.001", "0"), ("MW", "W"): ("1000000", "0"),
         ("W", "mW"): ("1000", "0"), ("W", "MW"): ("0.000001", "0"),
         ("µg/L", "mg/L"): ("0.001", "0"), ("μg/L", "mg/L"): ("0.001", "0")}


MISSING.update({">ULOQ": "uloq", "<LLOQ": "lloq", "N/A": "na", "N.D.": "nd", "NULL": "na"})
UNITS.update({("m²", "cm²"): ("10000", "0"), ("cm²", "m²"): ("0.0001", "0"),
              ("cm⁻²", "m⁻²"): ("10000", "0"), ("m⁻²", "cm⁻²"): ("0.0001", "0"),
              ("A cm⁻²", "A m⁻²"): ("10000", "0"), ("mA cm⁻²", "A m⁻²"): ("10", "0"),
              ("mA/cm²", "A/m²"): ("10", "0"), ("mg cm⁻²", "g m⁻²"): ("10", "0")})
SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
POWER = re.compile(r"(?<=\d)\s*[×x·]\s*10\s*(?:\^([+-]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))")
CENSOR = re.compile(rf"([<>≤≥])\s*(?:(LOD|LOQ|LLOQ|ULOQ)(?:\s*[=:]?\s*)?)?({NUMBER})?", re.I)
DATES = re.compile(r"^(\d{1,2})([./-])(\d{1,2})\2(\d{2}|\d{4})$")


def unit(name):
    return name.replace("°C", "C").replace("℃", "C").replace("^-2", "⁻²").replace("^2", "²")


def conversion(rule):
    pair = unit(rule["from"]), unit(rule["to"])
    if pair[0] == pair[1]:
        return Decimal(1), Decimal(0)
    guard(pair in UNITS, "Unsupported or incompatible units")
    return tuple(map(Decimal, UNITS[pair]))


def rule_for(recipe, name):
    rule = {k: recipe[k] for k in ("missing_codes", "allow_zero_as_missing") if k in recipe}
    rule.update(recipe["measures"][name])
    guard(type(rule.get("allow_zero_as_missing", False)) is bool, "Use a boolean for the zero override")
    guard(isinstance(rule.get("missing_codes", []), list), "Use a list of missing codes")
    return rule


def notation(text, rule):
    text = POWER.sub(lambda m: "e"+(m[1] or m[2].translate(SUPER)), text)
    suffix = rule["from"]
    variants = {suffix, unit(suffix)}
    if unit(suffix) == "C":
        variants.update({"°C", "℃"})
    for candidate in sorted(variants, key=len, reverse=True):
        if text.endswith(candidate) and text[:-len(candidate)].rstrip()[-1:].isdigit():
            return text[:-len(candidate)].rstrip()
    return text


def sentinel(text, rule):
    codes = [str(x).strip() for x in rule.get("missing_codes", [])] + ["-999", "-9999"]
    if re.fullmatch(NUMBER, text):
        x = Decimal(text)
        if x.is_zero() and rule.get("allow_zero_as_missing") is not True:
            return False
        return any(re.fullmatch(NUMBER, v) and Decimal(v) == x for v in codes)
    return text in codes


def censor(text, rule):
    hit = CENSOR.fullmatch(text)
    if not hit or not (hit[2] or hit[3]):
        return None
    op, token, threshold = hit.groups()
    code = token.lower() if token else "below" if op in ("<", "≤") else "above"
    if token:
        guard((code == "uloq") == (op in (">", "≥")), "Inconsistent censor direction")
    if threshold is None:
        threshold = rule.get(code, rule.get(code.upper()))
    bound = ""
    if threshold is not None:
        value = notation(str(threshold), rule)
        guard(re.fullmatch(NUMBER, value) and abs(Decimal(value).as_tuple().exponent) <= 4096,
              "Invalid censor bound")
        factor, offset = conversion(rule)
        with localcontext() as ctx:
            ctx.prec = 4200+len(value)
            bound = format(Decimal(value)*factor+offset, "f")
    return code, op, bound


def category(state):
    if state in ("number", "interval"):
        return "measured"
    if state in ("lod", "loq", "lloq", "uloq", "below", "above", "nd"):
        return "censored"
    if state == "zero":
        return "zero"
    return "invalid" if state == "malformed" else "missing"


def guard(ok, reason):
    if not ok:
        raise ValueError(reason)


def write(path, data):
    if not isinstance(data, bytes):
        data = (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(data)
    Path(handle.name).replace(path)


def load(path):
    def unique(pairs):
        guard(len(dict(pairs)) == len(pairs), "Duplicate configuration key")
        return dict(pairs)
    return json.loads(path.read_text(encoding=encoding_for(path)), object_pairs_hook=unique)


def hashes(base):
    return {p.relative_to(base).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(base.rglob("*")) if p.is_file()}


def csv_bytes(fields, rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode()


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


def raw_table(src, recipe):
    path = (src / recipe["table"]).resolve()
    guard(src in path.parents and path.is_file() and not Path(recipe["table"]).is_absolute(), "Invalid table")
    suffix, bom = path.suffix.lower(), False
    if suffix in (".sqlite", ".sqlite3", ".db"):
        name = recipe["relation"]
        guard(re.fullmatch(r"[A-Za-z_]\w*", name), "Expected a table identifier")
        guard(not any(Path(str(path)+ext).exists() and Path(str(path)+ext).stat().st_size
                      for ext in ("-wal", "-journal")), "Supply a committed database snapshot")
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            guard(db.execute("PRAGMA query_only").fetchone() == (1,), "Read-only check failed")
            cursor = db.execute('SELECT * FROM "'+name+'"')
            data = [[d[0] for d in cursor.description]]
            data.extend([str(x) if x is not None else "" for x in row] for row in cursor)
    else:
        guard(suffix in (".csv", ".tsv"), "Use CSV, TSV or SQLite")
        delimiter = "\t" if suffix == ".tsv" else ","
        with path.open("rb") as raw:
            bom = raw.read(4).startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff"))
        with path.open(encoding=encoding_for(path), newline="") as f:
            data = list(csv.reader(f, delimiter=delimiter, strict=True))
    guard(len(data) > 1 and data[0] and all(len(r) == len(data[0]) for r in data), "Empty or ragged table")
    if bom:
        data[0][0] = "\ufeff" + data[0][0]
    changes = []
    normalized = [[repair(v, i, j, changes) for j, v in enumerate(row, 1)] for i, row in enumerate(data, 1)]
    header = normalized[0]
    guard(all(header) and len(set(header)) == len(header), "Blank or colliding headers after repair")
    keys, measures = recipe["identity"], recipe["measures"]
    guard(isinstance(keys, list) and keys and len(keys) == len(set(keys)) and isinstance(measures, dict)
          and measures and not set(keys).intersection(measures) and (set(keys) | set(measures)) <= set(header),
          "Declare distinct, present identity and measurement columns")
    batches = {h for h in header if h.casefold() in ("batch", "batch_id", "lot", "lot_id")}
    guard(batches <= set(keys), "Batch and lot columns must participate in identity")
    for rule in measures.values():
        pair = (rule["from"], rule["to"])
        guard(all(isinstance(u, str) and u.strip() for u in pair), "Invalid units")
        conversion(rule)
        guard(type(rule["places"]) is int and 0 <= rule["places"] <= 30, "Invalid decimal places")
    return data, normalized, changes


def decode(text, rule):
    text = notation(text, rule)
    limit = censor(text, rule)
    if limit:
        return limit[0], "", "", ""
    interval = RANGE.fullmatch(text)
    if interval:
        endpoints = [v for v in interval.groups() if v is not None]
        a, b = [decode(v, rule) for v in endpoints]
        if a[0] not in ("number", "zero") or b[0] not in ("number", "zero") or Decimal(a[1]) > Decimal(b[1]):
            return "malformed", "", "", ""
        return "interval", f"[{a[1]},{b[1]}]", "", f"[{a[3]},{b[3]}]"
    code = MISSING.get(text.upper().replace("< ", "<"))
    if code:
        return code, "", "", ""
    if sentinel(text, rule):
        return "sentinel", "", "", ""
    match = READING.fullmatch(text)
    if not match:
        return "malformed", "", "", ""
    x = Decimal(match[1])
    uncertainty = Decimal(match[2]) if match[2] else None
    if sentinel(match[1], rule):
        return "sentinel", "", "", ""
    if uncertainty is not None and uncertainty < 0:
        return "malformed", "", "", ""
    guard(all(abs(d.as_tuple().exponent) <= 4096 for d in (x, uncertainty) if d is not None),
          "Measurement exponent exceeds the supported range")
    factor, offset = conversion(rule)
    with localcontext() as ctx:
        ctx.prec = len(text) + 4200
        value = x * factor + offset
        spread = "" if uncertainty is None else format(uncertainty * factor, "f")
        shown = value.quantize(Decimal(1).scaleb(-rule["places"]), rounding=ROUND_HALF_EVEN)
        return ("zero" if x == 0 else "number"), format(value, "f"), spread, format(shown, "f")


def signature(row):
    if row["state"] == "interval":
        return "interval", tuple(map(Decimal, row["exact"][1:-1].split(",")))
    if row["exact"]:
        return Decimal(row["exact"]), Decimal(row["spread"]) if row["spread"] else None
    return (row["state"], row["operator"], Decimal(row["bound"]) if row["bound"] else None,
            row["raw"] if row["state"] in ("sentinel", "malformed") else None)


def policy(recipe):
    raw = recipe.get("dedup", recipe.get("dedup_policy", "exact"))
    option = raw if isinstance(raw, dict) else {"policy": raw}
    name = option["policy"]
    guard(name in ("exact", "most_complete", "authority", "hold"), "Unknown dedup policy")
    return name, option


def assign(groups, header, clean, raw, recipe):
    name, option = policy(recipe)
    if name == "authority":
        field = option.get("column", recipe.get("authority_column"))
        order = option.get("order", recipe.get("authority_order"))
        guard(field in header and isinstance(order, list) and order and len(set(order)) == len(order),
              "Specify a priority column and ordered authority levels")
        rank = {value:i for i, value in enumerate(order)}
    for records in groups.values():
        def stable(i):
            return tuple(clean[i-1]), tuple(raw[i-1]), i
        def completeness(i):
            return sum(bool(r["exact"]) for r in records[i])
        candidates = list(records)
        chosen = None
        if len(records) == 1:
            chosen = candidates[0]
        elif name == "most_complete":
            chosen = min(candidates, key=lambda i: (-completeness(i), stable(i)))
        elif name == "authority":
            ranked = [(rank.get(clean[i-1][header.index(field)], len(rank)), i) for i in records]
            best = min(level for level, _ in ranked)
            leaders = [i for level, i in ranked if level == best]
            if best < len(rank) and len({tuple(map(signature, records[i])) for i in leaders}) == 1:
                chosen = min(leaders, key=stable)
        for items in zip(*records.values()):
            selected = chosen
            if name == "exact" and len({signature(c) for c in items}) == 1:
                selected = min(items, key=lambda c: (c["raw"], stable(c["record"])))["record"]
            for cell in items:
                cell["selected_record"] = selected or ""
                if not selected:
                    decision = "conflict"
                elif cell["record"] != selected:
                    decision = "duplicate" if name == "exact" else "superseded"
                else:
                    decision = "keep" if cell["exact"] else "exclude"
                cell["disposition"] = decision


def expand(src, recipe):
    raw, clean, changes = raw_table(src, recipe)
    header = clean[0]
    groups, ledger, warnings = defaultdict(dict), [], []
    measure_rules = {name:rule_for(recipe, name) for name in recipe["measures"]}
    for record, row in enumerate(clean[1:], 2):
        key = tuple(row[header.index(k)] for k in recipe["identity"])
        guard(all(key), "Blank identifier at record " + str(record))
        members = groups[key][record] = []
        for col, text in enumerate(row):
            date = DATES.fullmatch(text)
            if date and 1 <= int(date[1]) <= 12 and 1 <= int(date[3]) <= 12:
                warnings.append(f"AMBIGUOUS_DATE record {record}, {header[col]} retained verbatim")
        for field, rule in measure_rules.items():
            j = header.index(field)
            text = notation(row[j], rule)
            if text != row[j]:
                changes.append(dict(record=record, column=j+1, action="notation", before=row[j], after=text))
            state, exact, spread, display = decode(text, rule)
            limit = censor(text, rule)
            op, bound = limit[1:] if limit else ("", "")
            if exact and state != "interval":
                lower, upper = rule.get("range", [rule.get("min"), rule.get("max")])
                if ((lower is not None and Decimal(exact) < Decimal(str(lower))) or
                        (upper is not None and Decimal(exact) > Decimal(str(upper)))):
                    warnings.append(f"OUT_OF_RANGE record {record}, {field} kept for review")
            entry = dict(record=record, column=j+1, field=field, raw=raw[record-1][j],
                         key=json.dumps(key, ensure_ascii=False), state=state, exact=exact, spread=spread,
                         display=display, unit=rule["to"], classification=category(state), operator=op, bound=bound)
            members.append(entry)
            ledger.append(entry)
    assign(groups, header, clean, raw, recipe)
    return ledger, changes, warnings, raw, clean, groups


def totals(ledger, originals, recipe, warnings):
    return dict(inputs=originals, coordinates=len(ledger), records=len({row["record"] for row in ledger}),
                states=dict(Counter(row["state"] for row in ledger)),
                classes=dict(Counter(row["classification"] for row in ledger)),
                destinations=dict(Counter(row["disposition"] for row in ledger)),
                identity=recipe["identity"], dedup=policy(recipe)[0], warnings=warnings,
                scope="Cell accounting only. No population estimates or imputation.")


def wide_rows(raw, clean, groups, recipe):
    header = clean[0]
    columns = list(header)
    for name in recipe["measures"]:
        columns.extend(name+s for s in ("_bound", "_operator", "_state", "_spread"))
    guard(len(set(columns)) == len(columns), "Generated bound or state column collides with an input")
    rows, lineage = [], []
    for key, records in sorted(groups.items()):
        included = {cell["selected_record"] for cells in records.values() for cell in cells if cell["selected_record"]}
        for i, cells in records.items():
            lineage.append(dict(record=i, key=cells[0]["key"], policy=policy(recipe)[0],
                                selected_fields="|".join(c["field"] for c in cells if c["selected_record"] == i),
                                conflict_fields="|".join(c["field"] for c in cells if c["disposition"] == "conflict"),
                                source_records="|".join(map(str, sorted(records)))))
        if not included:
            continue
        data = dict(zip(recipe["identity"], key))
        for j, field in enumerate(header):
            if field in recipe["measures"] or field in data:
                continue
            choices = {raw[i-1][j] for i in included}
            data[field] = next(iter(choices)) if len(choices) == 1 else ""
        for cells in zip(*records.values()):
            field = cells[0]["field"]
            selected = next((c for c in cells if c["selected_record"] == c["record"]), None)
            data[field+"_state"] = selected["state"] if selected else "conflict"
            if selected:
                data.update({field: selected["exact"], field+"_bound":selected["bound"],
                             field+"_operator":selected["operator"], field+"_spread":selected["spread"]})
        rows.append(data)
    return csv_bytes(columns, rows), csv_bytes(
        ["record", "key", "policy", "selected_fields", "conflict_fields", "source_records"], lineage)


def quality_ledgers(ledger, groups, recipe):
    """Classify original coordinates separately from selection and exclusion decisions."""
    buckets = {name: [] for name in ("missing", "duplicates", "anomalies", "mismatches")}
    columns = ["record", "column", "key", "field", "raw", "state", "disposition", "reason"]
    def flag(cell, name, reason):
        buckets[name].append(dict({k:cell[k] for k in columns[:-1]}, reason=reason))
    samples = defaultdict(list)
    for records in groups.values():
        if len(records) > 1:
            for cells in zip(*records.values()):
                unequal = len({signature(c) for c in cells}) > 1
                for c in cells:
                    flag(c, "duplicates", "repeated identity")
                    if unequal:
                        flag(c, "mismatches", "different unrounded readings or states")
    for c in ledger:
        if c["classification"] == "missing":
            flag(c, "missing", c["state"])
        elif c["classification"] == "invalid":
            flag(c, "anomalies", "invalid numeric reading")
        elif c["state"] in ("number", "zero"):
            x = Decimal(c["exact"])
            rule = rule_for(recipe, c["field"])
            lo, hi = rule.get("range", [rule.get("min"), rule.get("max")])
            if ((lo is not None and x < Decimal(str(lo))) or (hi is not None and x > Decimal(str(hi)))):
                flag(c, "anomalies", "outside declared range")
            if c["disposition"] == "keep":
                samples[c["field"]].append((x, c))
    for rows in samples.values():
        if len(rows) < 4:
            continue
        values = [x for x, _ in rows]
        q1, median, q3 = statistics.quantiles(values, method="inclusive")
        mad = statistics.median(abs(x-median) for x in values)
        margin = Decimal("1.5")*(q3-q1)
        for x, c in rows:
            if x < q1-margin or x > q3+margin:
                flag(c, "anomalies", "outside Tukey fences")
            if mad and Decimal("0.67448975")*abs(x-median) > Decimal("3.5")*mad:
                flag(c, "anomalies", "absolute Modified-Z above 3.5")
    files = {name+".csv": csv_bytes(columns, rows) for name, rows in buckets.items()}
    files["row_quality.csv"] = csv_bytes(columns+["ledger"],
        (dict(row, ledger=name) for name, rows in buckets.items() for row in rows))
    flagged = any(r["reason"] in ("absolute Modified-Z above 3.5", "outside Tukey fences")
                  for r in buckets["anomalies"])
    return files, {name:len(rows) for name, rows in buckets.items()}, flagged


def artifacts(src, recipe, baseline):
    ledger, repairs, warnings, raw, clean, groups = expand(src, recipe)
    guard(any(cell["classification"] in ("measured", "zero", "censored") for cell in ledger),
          "No valid measurements or censor records")
    summary = totals(ledger, baseline, recipe, warnings)
    quality, summary["quality_counts"], flagged = quality_ledgers(ledger, groups, recipe)
    if flagged:
        warnings.append("Inspect anomalies.csv. Distribution flags do not remove readings.")
    clean_csv, lineage = wide_rows(raw, clean, groups, recipe)
    report = ("# Measurement reconciliation\n\n"
              f"Reviewed {summary['coordinates']} cells in {summary['records']} records. "
              f"Duplicate policy **{summary['dedup']}**. Values use the target units below.\n\n"
              + table(["Field", "Source", "Target", "Display decimals"],
                      [(k, v["from"], v["to"], v["places"]) for k,v in recipe["measures"].items()])
              + "\n## Cell states\n\n" + table(["State", "Cells"], sorted(summary["states"].items()))
              + "\n## Decisions\n\n" + table(["Disposition", "Cells"], sorted(summary["destinations"].items()))
              + "\nEmpty numeric fields carry no estimate. Check bound and operator together. "
                "Consult ledger.csv for coordinates and row_lineage.csv for record selection.\n")
    report += "\n## Quality flags by coordinate\n\n" + table(
        ["Ledger", "Flags"], summary["quality_counts"].items())
    report += ("\nTukey fences use 1.5 times the inclusive interquartile range. "
               "Absolute Modified-Z above 3.5 requires a nonzero median absolute deviation. "
               "Both screens use at least four selected point readings per measurement.\n")
    if warnings:
        report += "\n## Review notes\n\n" + "".join("- "+note+"\n" for note in warnings)
    files = {"clean.csv":clean_csv, "row_lineage.csv":lineage, "repairs.csv":csv_bytes(CHANGES, repairs),
             "recipe.json":recipe, "summary.json":summary, "report.md":report.encode(),
             "reproduce.py":replay(recipe, "recipe.json", baseline)}
    files.update(quality)
    for name, kind in (("ledger", None), ("values", "keep"), ("conflicts", "conflict")):
        files[name+".csv"] = csv_bytes(FIELDS, (r for r in ledger if kind is None or r["disposition"] == kind))
    return files


def destination(args, allowed, name):
    return (args.o if allowed is None or name in allowed else args.w/"evidence")/name


def entry(generate):
    cli = argparse.ArgumentParser(description="Normalize a measurement table" if generate else "Reconcile delivered cells")
    for flag, alias, directory in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        cli.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(directory), help=directory)
    args = cli.parse_args()
    args.i, args.w, args.o = [p.resolve() for p in (args.i, args.w, args.o)]
    case = load(args.i/"case.json")
    result = dict.fromkeys(_contract(case))
    result.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Awaiting cell reconciliation"])
    write(args.o/"result.json", result)
    try:
        before = hashes(args.i)
        (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))
        plan = load(args.w/"recipe.json")
        allowed = allowed_files(case)
        if generate:
            files = artifacts(args.i, plan, before)
            if allowed is not None:
                (args.w/"evidence").mkdir(exist_ok=True)
                for path in args.o.iterdir():
                    if path.name not in allowed:
                        guard(path.is_file() and path.name in files, "Separate unrelated output files")
                        path.replace(args.w/"evidence"/path.name)
            for name, data in files.items():
                write(destination(args, allowed, name), data)
        from reconcile import review
        summary, names = review(args, plan, before, allowed)
        bind = plan.get("bind", {})
        guard(check_fields(case, bind), "Bind every requested field")
        for field, value in bind.items():
            if isinstance(value, str) and value.startswith("$"):
                value = summary[value[1:]]
            if isinstance(value, str) and value.lower().endswith((".csv", ".json", ".tsv", ".md", ".py")):
                artifact = value.removeprefix("/app/output/")
                guard(artifact in names and (args.o/artifact).is_file(), "Unverified artifact")
            guard(value is not None and value != "", "Empty contract value")
            result[field] = value
        guard(hashes(args.i) == before, "Inputs changed during checking")
        result.update(status="completed", uncertainty=[], warnings=summary["warnings"])
        if allowed == {"result.json"}:
            result.setdefault("summary", summary)
        write(args.o/"result.json", result)
    except Exception as exc:
        result.update(status="partial", uncertainty=[str(exc) or type(exc).__name__])
        write(args.o/"result.json", result)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(2 if protect(lambda: entry(True), rewrite=True) else 0)
