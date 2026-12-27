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
    return buf.getvalue().replace("\r\n", "\n").replace("\r", "\n")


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
        relative = file.resolve().relative_to(root.resolve()).as_posix()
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
    if roster.is_missing(raw):
        return None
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
    if not values:
        return "unknown"
    if any(re.fullmatch(r"0\d+", str(v)) for v in values):
        return "categorical_coded"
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


def _labels(tables, fields):
    """Present each business field once, keeping qualification for joins and reserved names."""
    if len(tables) != 1:
        return list(fields)
    tag, source = next(iter(tables.items()))
    names = {tag+"."+c: c for c in next(iter(source.values()), {}) if c != "member_key"}
    return [names.get(f, f) for f in fields]


def _intended_numeric(plan):
    """Numeric analysis variables can be sparse or contain malformed values."""
    targets = {plan.get("outcome")} if roster.primary_plan(plan) else set()
    for spec in plan.get("analyses", []):
        kind = str(spec.get("type", spec.get("kind", spec.get("method", "")))).casefold()
        if kind in ("categorical", "fisher", "chi_square", "chi2", "chisquare"):
            continue
        for name in ("outcome", "y", "y_col", "value", "variable", "column", "metric", "before", "after"):
            if isinstance(spec.get(name), str):
                targets.add(spec[name])
        if kind in ("ols", "correlation", "spearman", "pearson", "paired_compare", "paired_t", "wilcoxon"):
            x = spec.get("predictors", spec.get("x_col", spec.get("x")))
            targets.update(x if isinstance(x, list) else [x])
    return targets


def quality(tables, linked, plan):
    """Profile the original observations. Descriptives and the wide table use the final population."""
    raw = {}
    for tag, records in tables.items():
        for key, row in records.items():
            raw.setdefault(key, {}).update({tag+"."+k: v for k, v in row.items()})
    original = list(dict.fromkeys(c for r in raw.values() for c in r))
    snapshot = csv_text(["member_key", *original], ([k, *[r.get(f, "") for f in original]] for k, r in raw.items()))
    rows = linked[0]
    bare = {f.split(".", 1)[1] for f in original} if len(tables) == 1 else set()
    fields = original + [f for f in next(iter(rows.values()), {}) if f not in original and f not in bare]
    labels = _labels(tables, fields)
    require(len(set(labels)) == len(labels) and "member_key" not in labels,
            "Use unique business fields distinct from member_key")
    qualified = dict(zip(labels, fields))
    declared = {qualified.get(f, f): role for f, role in plan.get("column_roles", {}).items()}
    require(set(declared) <= set(fields), "Unknown column in column_roles")
    codes = roster.missing_codes(plan)
    numeric = {qualified.get(f, f) for f in _intended_numeric(plan)}
    bins = {s["output"] for s in plan.get("cleaning_steps", []) if "output" in s}
    roles, flags, signs, desc = {}, {}, {}, []

    def cell(value):
        return "" if roster.is_missing(value, codes) else value.strip()

    for field in fields:
        observed = raw if field in original else rows
        values = [v for r in observed.values() if (v := cell(r.get(field, "")))]
        forced = "categorical" if field in bins else "categorical_coded" if field.startswith("imputed_") else None
        role = infer(values, field, declared.get(field, forced))
        if (field in numeric and field not in declared and field not in bins and role != "identifier"
                and any(number(v) is None for v in values)):
            role = "numeric"
        roles[field] = role

    for key, row in raw.items():
        flags[key] = dict(missing_cols=[f for f in original if not cell(row.get(f, ""))],
                          invalid_numeric_cols=[], exact_duplicate_group="", outlier_flags=[])
        signs.setdefault(tuple(row.get(f, "") for f in original), []).append(key)
    for i, same in enumerate((s for s in signs.values() if len(s) > 1), 1):
        for key in same:
            flags[key]["exact_duplicate_group"] = f"D{i}"

    clean = {k: {f: cell(row[f]) for f in fields} for k, row in rows.items()}
    groups = [plan.get("group"), *(q.get("group", q.get("group_col", q.get("by", q.get("group_by"))))
                                   for q in plan.get("analyses", []))]
    group_names = list(dict.fromkeys(qualified.get(g, g) for g in groups))
    for field in fields:
        if roles[field] != "numeric":
            continue
        nums = {}
        for key, row in (raw if field in original else rows).items():
            token = cell(row.get(field, ""))
            if token:
                value = number(token)
                if value is None:
                    flags[key]["invalid_numeric_cols"].append(field)
                else:
                    nums[key] = value
        if len(nums) >= 4:
            median, q1, q3, iqr = descriptives(list(nums.values()), len(nums))[4:8]
            mad = st.median(abs(v-median) for v in nums.values())
            for key, value in nums.items():
                if value < q1-1.5*iqr or value > q3+1.5*iqr:
                    flags[key]["outlier_flags"].append(field+":tukey")
                if mad and abs(.6744897501960817*(value-median)/mad) > 3.5:
                    flags[key]["outlier_flags"].append(field+":modified_z")
        final = {}
        for key, row in clean.items():
            value = number(row[field])
            if value is None:
                row[field] = ""
            else:
                final[key] = value
                row[field] = repr(value)
        desc.append([field, "all", "", *descriptives(list(final.values()), len(clean))])
        for group in group_names:
            if group not in fields:
                continue
            for level in sorted({r[group] for r in rows.values()}-{""}):
                members = [k for k, r in rows.items() if r[group] == level]
                desc.append([field, group, level, *descriptives([final[k] for k in members if k in final], len(members))])
    names = ["missing_cols", "invalid_numeric_cols", "exact_duplicate_group", "outlier_flags"]
    tally = {k: sum(bool(flag[k]) for flag in flags.values()) for k in names}
    ledger = csv_text(["member_key", *names], ([key, *["|".join(f[n]) if isinstance(f[n], list) else f[n]
                                                       for n in names]] for key, f in flags.items()))
    cleaned = csv_text(["member_key", *labels], ([k, *[row[f] for f in fields]] for k, row in clean.items()))
    desc_csv = csv_text("column group level n missing mean sd median q1 q3 iqr min max skewness".split(), desc)
    return {"raw_snapshot.csv": snapshot, "cleaned.csv": cleaned, "row_quality.csv": ledger,
            "descriptives.csv": desc_csv}, roles, tally


def verify_cleaned(text, tables, linked, plan, roles):
    """Parse the released CSV independently and compare every source key and cell."""
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    header = next(reader, [])
    fields = list(roles)
    require(header == ["member_key", *_labels(tables, fields)], "Changed cleaned.csv header")
    codes = roster.missing_codes(plan)
    for key, row in linked[0].items():
        actual = next(reader, [])
        require(len(actual) == len(header) and actual[0] == key, "Changed cleaned.csv membership")
        for field, value in zip(fields, actual[1:]):
            expected = row[field].strip().replace("\r\n", "\n").replace("\r", "\n")
            if roster.is_missing(expected, codes):
                expected = ""
            elif roles[field] == "numeric":
                try:
                    x = float(expected)
                    expected = repr(x) if math.isfinite(x) else ""
                except (ValueError, OverflowError):
                    expected = ""
            require(value == expected, f"Changed cleaned.csv cell {key} / {field}")
    require(next(reader, None) is None, "Unexpected cleaned.csv record")


def screen(rows, roles):
    numeric = [c for c, role in roles.items() if role == "numeric" and
               any(number(row[c]) is not None for row in rows.values())]
    grouping = [c for c, role in roles.items() if role in ("categorical", "categorical_coded")
                and 2 <= len({row[c] for row in rows.values()}-{""}) <= 10]
    require(len(numeric) <= 30, "More than 30 numeric fields. Prespecify analyses to limit pairwise screening.")
    require(len(grouping)*len(numeric) <= 900, "Prespecify a smaller set of group comparisons.")
    specs = [dict(type="describe", outcome=y) for y in numeric]
    for x, y in itertools.product(grouping, numeric):
        specs.append(dict(type="group_compare", method="auto", group=x, outcome=y))
    for x, y in itertools.combinations(numeric, 2):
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
