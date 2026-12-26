import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, check_fields, _contract, allowed_files
from release import replay, table
from intake import (SPREAD, collect, contains_stat, infer, specifications, suffix, summary_columns)
from workflow import case_data, deliverables, save
import argparse
import csv
import hashlib
import io
import json
import re
import statistics
from collections import Counter, defaultdict
from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from pathlib import Path

FIELDS = "record column field raw key state exact spread display unit classification bound operator disposition selected_record source_file source_table source_record source_unit analyte".split()
CHANGES = "record column action before after source_file source_table source_record".split()
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
READING = re.compile(rf"({NUMBER})(?:\s*±\s*({NUMBER}))?")
RANGE = re.compile(rf"(?:([\[(])\s*({NUMBER})\s*,\s*({NUMBER})\s*([\])])|({NUMBER})\s*(?:–|~|to|\.\.)\s*({NUMBER}))")
MISSING = {"": "blank", "NA": "na", "ND": "nd", "<LOD": "lod", "<LOQ": "loq"}
MISSING.update({">ULOQ": "uloq", "<LLOQ": "lloq", "N/A": "na", "N.D.": "nd", "NULL": "na"})
# Powers are relative to one reference per physical dimension. Never casefold units.
SCALES = [
    {"MW":6, "kW":3, "W":0, "mW":-3, "uW":-6, "nW":-9},
    {"kg":3, "g":0, "mg":-3, "ug":-6, "ng":-9, "pg":-12},
    {"L":0, "mL":-3, "uL":-6, "nL":-9},
    {"m":0, "cm":-2, "mm":-3, "um":-6, "nm":-9},
    {"m²":0, "cm²":-4, "mm²":-6, "um²":-12, "nm²":-18},
    {"m⁻²":0, "cm⁻²":4, "mm⁻²":6, "um⁻²":12, "nm⁻²":18},
    {"mol":0, "mmol":-3, "umol":-6, "nmol":-9},
    {"mol/L":0, "M":0, "mmol/L":-3, "mM":-3, "umol/L":-6, "uM":-6, "nmol/L":-9, "nM":-9},
    {"g/L":0, "mg/mL":0, "mg/L":-3, "ug/mL":-3, "ug/L":-6, "ng/mL":-6, "ng/L":-9},
    {"A":0, "mA":-3, "uA":-6, "nA":-9}, {"V":0, "mV":-3, "uV":-6},
    {"A/m²":0, "A/cm²":4, "mA/cm²":1, "uA/cm²":-2, "mA/m²":-3},
    {"g/m²":0, "g/cm²":4, "mg/cm²":1, "ug/cm²":-2, "mg/m²":-3},
    {"Pa":0, "kPa":3, "MPa":6, "bar":5, "mbar":2}, {"J":0, "kJ":3, "mJ":-3},
    {"J/mol":0, "kJ/mol":3}, {"1":0, "%":-2, "‰":-3, "ppm":-6, "ppb":-9},
]
SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
POWER = re.compile(r"(?<=\d)\s*[×x·]\s*10\s*(?:\^([+-]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))")
CENSOR = re.compile(rf"([<>≤≥])\s*(?:(LOD|LOQ|LLOQ|ULOQ)(?:\s*[=:]?\s*)?)?({NUMBER})?", re.I)
DATES = re.compile(r"^(\d{1,2})([./-])(\d{1,2})\2(\d{2}|\d{4})$")


def unit(name):
    canonical = (name.strip().replace("°C", "C").replace("℃", "C").replace("^-2", "⁻²")
                 .replace("^2", "²").replace("µ", "u").replace("μ", "u"))
    canonical = re.sub(r"\s*/\s*", "/", canonical)
    canonical = re.sub(r"^([um]?[Ag])(?:\s+|·)(c?m)⁻²$", r"\1/\2²", canonical)
    return re.sub(r"^([num]?(?:mol|g))(?:\s+|·)L(?:⁻¹|\^-1)$", r"\1/L", canonical)


def conversion(rule):
    source, target = (unit(rule[k]) for k in ("from", "to"))
    if source == target:
        return Decimal(1), Decimal(0)
    if {source, target} == {"K", "C"}:
        offset = Decimal("273.15") if target == "K" else Decimal("-273.15")
        return Decimal(1), Decimal(0) if rule.get("spread_only") else offset
    for scale in SCALES:
        if source in scale and target in scale:
            return Decimal(1).scaleb(scale[source]-scale[target]), Decimal(0)
    raise ValueError(f"Unsupported or incompatible units: {source} -> {target}")


def validate(rule):
    guard(all(isinstance(rule.get(k), str) and rule[k].strip() for k in ("from", "to")), "Invalid units")
    guard(type(rule.get("allow_zero_as_missing", False)) is bool, "Use a boolean for the zero override")
    guard(isinstance(rule.get("missing_codes", []), list), "Use a list of missing codes")
    guard(type(rule["places"]) is int and 0 <= rule["places"] <= 30, "Invalid decimal places")
    conversion(rule)
    return rule


def rule_for(recipe, name, analyte="", observed="", text=""):
    rule = {k: recipe[k] for k in ("missing_codes", "allow_zero_as_missing") if k in recipe}
    places = recipe.get("places", 6)
    rule["places"] = places.get(analyte or name, 6) if isinstance(places, dict) else places
    if not analyte:
        rule.update(recipe["measures"][name])
        if recipe.get("grain") == "summary" and contains_stat(name, SPREAD):
            rule["spread_only"] = True
    else:
        def mapped(key):
            items = recipe.get(key, {})
            return items.get(analyte) if isinstance(items, dict) else items
        descriptor = mapped("units")
        target = mapped("to")
        if isinstance(descriptor, dict):
            rule.update(descriptor)
        elif descriptor:
            # A bare units map names targets unless paired with a separate to map.
            rule["from" if target else "to"] = descriptor
        if isinstance(target, dict):
            rule.update(target)
        elif target:
            rule["to"] = target
        declared = rule.get("from") or mapped("from")
        if observed and declared:
            guard(unit(observed) == unit(declared), f"Source unit does not match the declaration for {analyte}")
        source = observed or declared or suffix(text) or rule.get("to")
        rule.update({"from": source, "to": rule.get("to") or source})
    return validate(rule)


def notation(text, rule):
    text = POWER.sub(lambda m: "e"+(m[1] or m[2].translate(SUPER)), text)
    # Ignore suffixes only after checking them against the declared source unit.
    def strip(value):
        tail = suffix(value)
        if tail and unit(tail) == unit(rule["from"]):
            return value[:-len(tail)].rstrip()
        return value
    return " ± ".join(strip(part.strip()) for part in text.split("±"))


def endpoints(hit):
    return (hit[1], hit[2], hit[3], hit[4]) if hit[1] else ("[", hit[5], hit[6], "]")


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


def artifact_bytes(data):
    if isinstance(data, bytes):
        return data
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def write(path, data):
    save(path, artifact_bytes(data))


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


def prepare(src, plan):
    recipe = dict(plan)
    for key, aliases in {"identity":("keys", "id"), "dedup":("duplicate_strategy",),
                         "measures":("measurements",)}.items():
        for alias in aliases:
            if alias in plan:
                recipe.setdefault(key, plan[alias])
    sheet = collect(src, specifications(recipe))
    header, rows = sheet.clean[0], sheet.clean[1:]
    guard(rows, "Empty table")
    if recipe.get("grain") in ("summary", "aggregate") or (
            "grain" not in recipe and summary_columns(header)):
        recipe["grain"] = "summary"
    summary = recipe.get("grain") == "summary"
    if summary and ("identity" not in recipe or ("measures" not in recipe and "analyte" not in recipe)):
        guessed = infer(header, rows)
        recipe.setdefault("identity", guessed["identity"])
        if "measures" not in recipe and "analyte" not in recipe:
            recipe.update({k:v for k,v in guessed.items() if k not in ("identity", "grain")})
    keys = recipe.get("identity", [])
    keys = [keys] if isinstance(keys, str) else list(keys)
    if "analyte" in recipe or "value" in recipe:
        a, v, u = recipe["analyte"], recipe["value"], recipe.get("unit_column")
        guard(a in header and v in header and a != v and (not u or (u in header and u not in (a,v))),
              "Check the analyte, value and unit_column headers")
        if a not in keys:
            keys.append(a)
        guard(not u or u not in keys, "Do not group a measurement by its source unit")
        recipe["measures"] = {v:{}}
    measures = recipe.get("measures")
    guard((keys or summary) and len(keys) == len(set(keys)) and isinstance(measures, dict)
          and measures and not set(keys).intersection(measures) and (set(keys) | set(measures)) <= set(header),
          "Declare distinct, present identity and measurement columns")
    batches = {h for h in header if h.casefold() in ("batch", "batch_id", "lot", "lot_id")}
    guard(summary or batches <= set(keys), "Batch and lot columns must participate in identity")
    recipe["identity"] = keys
    if "analyte" not in recipe:
        for field in measures:
            rule_for(recipe, field)
    return recipe, sheet


def row_rule(recipe, header, row, field):
    if "analyte" not in recipe:
        return "", rule_for(recipe, field)
    a = row[header.index(recipe["analyte"])]
    guard(a, "Blank analyte")
    u = row[header.index(recipe["unit_column"])] if recipe.get("unit_column") else ""
    return a, rule_for(recipe, field, a, u, row[header.index(field)])


def decode(text, rule):
    text = notation(text, rule)
    limit = censor(text, rule)
    if limit:
        return limit[0], "", "", ""
    interval = RANGE.fullmatch(text)
    if interval:
        left, low, high, right = endpoints(interval)
        a, b = [decode(v, rule) for v in (low, high)]
        if a[0] not in ("number", "zero") or b[0] not in ("number", "zero") or Decimal(a[1]) > Decimal(b[1]):
            return "malformed", "", "", ""
        return "interval", f"{left}{a[1]},{b[1]}{right}", "", f"{left}{a[3]},{b[3]}{right}"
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
        return "interval", row["exact"][0], row["exact"][-1], tuple(map(Decimal, row["exact"][1:-1].split(",")))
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


def expand(sheet, recipe):
    raw, clean, changes = sheet.raw, sheet.clean, sheet.changes
    header = clean[0]
    groups, ledger, warnings = defaultdict(dict), [], []
    targets = {}
    aggregate = recipe.get("grain") == "summary"
    for record, row in enumerate(clean[1:], 2):
        key = tuple(row[header.index(k)] for k in recipe["identity"])
        guard(all(key), "Blank identifier at record " + str(record))
        # Group statistics describe one published row. Repeated group labels are not replicates.
        members = groups[(record,) if aggregate else key][record] = []
        for col, text in enumerate(row):
            date = DATES.fullmatch(text)
            if date and 1 <= int(date[1]) <= 12 and 1 <= int(date[3]) <= 12:
                warnings.append(f"AMBIGUOUS_DATE record {record}, {header[col]} retained verbatim")
        for field in recipe["measures"]:
            analyte, rule = row_rule(recipe, header, row, field)
            guard(targets.setdefault(analyte or field, unit(rule["to"])) == unit(rule["to"]),
                  "Mixed target units. Specify one target per analyte")
            origin = sheet.origins[record]
            j = header.index(field)
            text = notation(row[j], rule)
            if text != row[j]:
                changes.append(dict(record=record, column=j+1, action="notation", before=row[j], after=text, **origin))
            state, exact, spread, display = decode(text, rule)
            limit = censor(text, rule)
            op, bound = limit[1:] if limit else ("", "")
            if exact and state != "interval":
                lower, upper = rule.get("range", [rule.get("min"), rule.get("max")])
                if ((lower is not None and Decimal(exact) < Decimal(str(lower))) or
                        (upper is not None and Decimal(exact) > Decimal(str(upper)))):
                    warnings.append(f"OUT_OF_RANGE record {record}, {field} kept for review")
            entry = dict(record=record, column=j+1, field=field, raw=raw[record-1][j],
                         source_unit=rule["from"], analyte=analyte, **origin,
                         key=json.dumps(key, ensure_ascii=False), state=state, exact=exact, spread=spread,
                         display=display, unit=rule["to"], classification=category(state), operator=op, bound=bound)
            members.append(entry)
            ledger.append(entry)
    repeats = sum(len(g) > 1 for g in groups.values())
    if repeats:
        warnings.append(f"DUPLICATE_IDENTITY {repeats} repeated keys. See duplicates.csv for selection.")
    assign(groups, header, clean, raw, recipe)
    return ledger, changes, warnings, raw, clean, groups


def totals(ledger, originals, recipe, warnings):
    return dict(inputs=originals, coordinates=len(ledger), records=len({row["record"] for row in ledger}),
                grain=recipe.get("grain", "long" if "analyte" in recipe else "wide"),
                states=dict(Counter(row["state"] for row in ledger)),
                classes=dict(Counter(row["classification"] for row in ledger)),
                destinations=dict(Counter(row["disposition"] for row in ledger)),
                identity=recipe["identity"], dedup=policy(recipe)[0], warnings=warnings,
                scope="Cell accounting only. No population estimates or imputation.")


def wide_rows(raw, clean, groups, recipe):
    header = clean[0]
    columns = list(header)
    origin = ["source_file", "source_table", "source_record"]
    unit_column = recipe.get("unit_column")
    if "analyte" in recipe and not unit_column:
        unit_column = recipe["value"]+"_unit"
        columns.append(unit_column)
    for name in recipe["measures"]:
        columns.extend(name+s for s in ("_bound", "_operator", "_state", "_spread"))
    guard(len(set(columns)) == len(columns), "Generated bound or state column collides with an input")
    rows, lineage = [], []
    for _, records in sorted(groups.items()):
        included = {cell["selected_record"] for cells in records.values() for cell in cells if cell["selected_record"]}
        for i, cells in records.items():
            lineage.append(dict(record=i, key=cells[0]["key"], policy=policy(recipe)[0],
                                **{k:cells[0][k] for k in origin},
                                selected_fields="|".join(c["field"] for c in cells if c["selected_record"] == i),
                                conflict_fields="|".join(c["field"] for c in cells if c["disposition"] == "conflict"),
                                source_records="|".join(map(str, sorted(records)))))
        if not included:
            continue
        data = {name:clean[min(included)-1][header.index(name)] for name in recipe["identity"]}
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
                if selected["analyte"]:
                    data[unit_column] = selected["unit"]
                data.update({field: selected["exact"], field+"_bound":selected["bound"],
                             field+"_operator":selected["operator"], field+"_spread":selected["spread"]})
        rows.append(data)
    return csv_bytes(columns, rows), csv_bytes(
        ["record", "key", "policy", "selected_fields", "conflict_fields", "source_records", *origin], lineage)


def quality_ledgers(ledger, groups, recipe):
    """Classify original coordinates separately from selection and exclusion decisions."""
    buckets = {name: [] for name in ("missing", "duplicates", "anomalies", "mismatches")}
    columns = ["record", "column", "key", "field", "raw", "state", "disposition",
               "source_file", "source_table", "source_record", "analyte", "reason"]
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
            rule = rule_for(recipe, c["field"], c["analyte"], c["source_unit"])
            lo, hi = rule.get("range", [rule.get("min"), rule.get("max")])
            if ((lo is not None and x < Decimal(str(lo))) or (hi is not None and x > Decimal(str(hi)))):
                flag(c, "anomalies", "outside declared range")
            if c["disposition"] == "keep" and recipe.get("grain") != "summary":
                samples[c["analyte"] or c["field"]].append((x, c))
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
    for name, malformed in (("invalid_numeric", True), ("outliers", False)):
        buckets[name] = [row for row in buckets["anomalies"] if (row["state"] == "malformed") == malformed]
        files[name+".csv"] = csv_bytes(columns, buckets[name])
    return files, {name:len(rows) for name, rows in buckets.items()}, flagged


def artifacts(src, plan, baseline):
    recipe, sheet = prepare(src, plan)
    ledger, repairs, warnings, raw, clean, groups = expand(sheet, recipe)
    guard(any(cell["classification"] in ("measured", "zero", "censored") for cell in ledger),
          "No valid measurements or censor records")
    summary = totals(ledger, baseline, recipe, warnings)
    quality, summary["quality_counts"], flagged = quality_ledgers(ledger, groups, recipe)
    if flagged:
        warnings.append("Inspect anomalies.csv. Distribution flags do not remove readings.")
    clean_csv, lineage = wide_rows(raw, clean, groups, recipe)
    mappings = sorted({(c["analyte"] or c["field"], c["source_unit"], c["unit"]) for c in ledger})
    stats = summary["grain"] == "summary"
    summary["quality_counts"]["conflicts"] = summary["destinations"].get("conflict", 0)
    report = ("# Measurement reconciliation\n\n"
              f"Reviewed {summary['coordinates']} cells in {summary['records']} records. "
              f"Duplicate policy **{summary['dedup']}**. Values use the target units below.\n\n"
              + ("Aggregate inputs remain at the supplied grain in summary.csv. No raw replicates inferred.\n\n"
                 if stats else "")
              + table(["Field or analyte", "Source", "Target"], mappings)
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
             "recipe.json":plan, "summary.json":summary, "report.md":report.encode(),
             "summary.csv":clean_csv if stats else csv_bytes(["state", "cells"],
                  (dict(state=k, cells=v) for k,v in sorted(summary["states"].items()))),
             "reproduce.py":replay(plan, "recipe.json", baseline)}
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
    case = case_data(args.i)
    result = dict.fromkeys(_contract(case))
    result.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Awaiting cell reconciliation"])
    write(args.o/"result.json", result)
    try:
        before = hashes(args.i)
        plan = load(args.w/"recipe.json")
        allowed = allowed_files(case)
        if generate:
            files = artifacts(args.i, plan, before)
            if allowed is not None:
                (args.w/"evidence").mkdir(exist_ok=True)
                for path in args.o.rglob("*"):
                    if not path.is_file():
                        continue
                    name = path.relative_to(args.o).as_posix()
                    if name not in allowed:
                        guard(name in files, "Separate unrelated output files")
                        path.replace(args.w/"evidence"/name)
            for name, data in files.items():
                write(destination(args, allowed, name), data)
        from reconcile import review
        summary, names = review(args, plan, before, allowed)
        bind, names = deliverables(args, case, plan, summary, names, allowed, generate)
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
