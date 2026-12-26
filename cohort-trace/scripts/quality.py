import sys; sys.dont_write_bytecode = True
"""Source inventory, four independent quality ledgers and disclosed exploratory screening."""
import csv
import io
import itertools
import json
import math
import re
import statistics as st

import roster
from roster import require


def csv_text(head, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(head)
    writer.writerows(rows)
    return buf.getvalue()


def default_study(root, case):
    from source_tools import select_rows
    supplied = case.get("analysis_plan") or case.get("plan") or {}
    plan = dict(analyses=supplied) if isinstance(supplied, list) else dict(supplied)
    if "questions" in plan:
        plan["analyses"] = plan.pop("questions")
    if not plan.get("analyses"):
        plan["analysis_mode"] = "exploratory"
    if "tables" in plan or "sql_queries" in plan:
        return plan
    candidates = []
    for file in sorted(root.rglob("*")):
        if not file.is_file() or file.is_symlink():
            continue
        relative = file.relative_to(root).as_posix()
        if file.suffix.lower() in (".csv", ".tsv"):
            candidates.append(dict(file=relative))
        elif file.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            _, names = select_rows(file, sql="SELECT name FROM sqlite_schema WHERE type='table' "
                                             "AND name NOT LIKE 'sqlite_%' ORDER BY name")
            candidates.extend(dict(file=relative, table=name) for name, in names)
    require(candidates, "Supply a CSV, TSV or SQLite source for screening")
    plan["tables"] = [dict(tag="data", **candidates[0])]
    if len(candidates) > 1:
        plan["source_note"] = ("Screened the first discovered table. Declare all joins and mirrors in "
                               "study.json before interpreting combined data.")
    return plan


def number(raw):
    try:
        value = float(raw)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def infer(values, field, role):
    require(role in (None, "identifier", "numeric", "categorical", "categorical_coded"),
            "Unknown column role for " + field)
    if role:
        return role
    if re.search(r"(^|[._])(id|identifier|key|subject|sample_id|run_id)$", field, re.I):
        return "identifier"
    nums = [v for v in map(number, values) if v is not None]
    if not nums or len(nums) < .75*len(values):
        return "categorical"
    if all(v.is_integer() for v in nums) and 2 <= len(set(nums)) <= min(10, len(nums)//2):
        return "categorical_coded"
    return "numeric"


def descriptives(values, n):
    x = sorted(values)
    if not x:
        return [0, n] + [None]*9
    mean = st.fmean(x)
    sd = st.stdev(x) if len(x) > 1 else None
    q1, _, q3 = st.quantiles(x, n=4, method="inclusive") if len(x) > 1 else (x[0],)*3
    skew = None
    if len(x) >= 3 and sd:
        skew = len(x)*sum(((v-mean)/sd)**3 for v in x)/((len(x)-1)*(len(x)-2))
    return [len(x), n-len(x), mean, sd, st.median(x), q1, q3, q3-q1, x[0], x[-1], skew]


def quality(tables, linked, plan):
    """Retain every original cell, even for unmatched records and QC exclusions."""
    raw = {}
    for tag, records in tables.items():
        for key, row in records.items():
            raw.setdefault(key, {}).update({tag+"."+k: v for k, v in row.items()})
    keys = list(raw)
    fields = list(dict.fromkeys(c for r in raw.values() for c in r))
    snapshot = csv_text(["member_key", *fields], ([k, *[r.get(f, "") for f in fields]] for k, r in raw.items()))
    derived = plan.get("derive", {})
    derived = set(derived) if isinstance(derived, dict) else {d["name"] for d in derived}
    for key, row in linked[0].items():
        raw[key].update({k: v for k, v in row.items() if k in derived})
    fields = list(dict.fromkeys(c for r in raw.values() for c in r))
    declared = plan.get("column_roles", {})
    if len(tables) == 1:
        tag = next(iter(tables))
        declared = {f if f in fields else tag+"."+f: role for f, role in declared.items()}
    require(set(declared) <= set(fields), "Unknown column in column_roles")
    codes = roster.EMPTY | {s.strip().casefold() for s in plan.get("missing", [])}
    clean, roles, flags, signs, desc = {}, {}, {}, {}, []
    for key, row in raw.items():
        clean[key] = {field: "" if row.get(field, "").strip().casefold() in codes else row[field].strip()
                      for field in fields}
        flags[key] = dict(missing_cols=[f for f in fields if not clean[key][f]], invalid_numeric_cols=[],
                          exact_duplicate_group="", outlier_flags=[])
        signs.setdefault(tuple(row.get(f, "") for f in fields), []).append(key)
    for i, same in enumerate((s for s in signs.values() if len(s) > 1), 1):
        for key in same:
            flags[key]["exact_duplicate_group"] = f"D{i}"
    for field in fields:
        values = [r[field] for r in clean.values() if r[field]]
        role = infer(values, field, declared.get(field))
        roles[field] = role
        if role != "numeric":
            continue
        nums = {}
        for key, row in clean.items():
            if row[field]:
                value = number(row[field])
                if value is None:
                    flags[key]["invalid_numeric_cols"].append(field)
                    row[field] = ""
                else:
                    nums[key] = value
                    row[field] = repr(value)
        summary = descriptives(list(nums.values()), len(clean))
        desc.append([field, "all", "", *summary])
        if len(nums) >= 4:
            median, q1, q3, iqr = summary[4:8]
            mad = st.median(abs(v-median) for v in nums.values())
            for key, value in nums.items():
                if value < q1-1.5*iqr or value > q3+1.5*iqr:
                    flags[key]["outlier_flags"].append(field+":tukey")
                if mad and abs(.6744897501960817*(value-median)/mad) > 3.5:
                    flags[key]["outlier_flags"].append(field+":modified_z")
        group_names = [plan.get("group"), *(a.get("group") for a in plan.get("analyses", []))]
        for group in dict.fromkeys(group_names):
            if group and group not in fields and len(tables) == 1:
                group = tag+"."+group
            if group not in fields:
                continue
            for level in sorted({r[group] for r in clean.values()}-{""}):
                members = [k for k, r in clean.items() if r[group] == level]
                desc.append([field, group, level, *descriptives([nums[k] for k in members if k in nums], len(members))])
    names = ["missing_cols", "invalid_numeric_cols", "exact_duplicate_group", "outlier_flags"]
    tally = {k: sum(bool(flag[k]) for flag in flags.values()) for k in names}
    ledger = csv_text(["member_key", *names], ([key, *["|".join(f[n]) if isinstance(f[n], list) else f[n]
                                                       for n in names]] for key, f in flags.items()))
    cleaned = csv_text(["member_key", *fields], ([k, *[clean[k][f] for f in fields]] for k in keys))
    desc_csv = csv_text("column group level n missing mean sd median q1 q3 iqr min max skewness".split(), desc)
    return {"raw_snapshot.csv": snapshot, "cleaned.csv": cleaned, "row_quality.csv": ledger,
            "descriptives.csv": desc_csv}, roles, tally


def screen(rows, roles):
    numeric = [c for c, role in roles.items() if role == "numeric" and
               len({number(row[c]) for row in rows.values()}-{None}) >= 2]
    grouping = [c for c, role in roles.items() if role in ("categorical", "categorical_coded")
                and 2 <= len({row[c] for row in rows.values()}-{""}) <= 10]
    specs = []
    for y in numeric[:12]:
        specs.append(dict(type="describe", outcome=y))
    for x, y in itertools.product(grouping[:4], numeric[:6]):
        specs.append(dict(type="group_compare", method="auto", group=x, outcome=y))
    for x, y in itertools.combinations(numeric[:8], 2):
        specs.append(dict(type="correlation", method="spearman", x=x, y=y))
    return [dict(analysis_id=f"screen_{i}", **q) for i, q in enumerate(specs, 1)]


def posthoc(analyses):
    rows = []
    for aid, result in analyses.items():
        for entry in result.get("post_hoc", []):
            rows.append([aid, *entry["levels"], entry["method"], entry["p_value"], entry["p_holm"],
                         entry["difference"], *entry.get("ci95", [None, None]),
                         entry.get("hedges_g", entry.get("rank_biserial"))])
    return csv_text("analysis_id first second method p_value p_holm difference ci_low ci_high effect_size".split(), rows)
