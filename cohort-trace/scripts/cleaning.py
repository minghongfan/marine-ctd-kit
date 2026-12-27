"""Ordered, auditable changes to the population. Source rows are never mutated."""
import bisect
import math
import operator
import statistics as st
from collections import Counter, defaultdict
from fractions import Fraction

import roster


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def matches(row, rule, codes):
    """Missing values never pass a comparison, including negative predicates."""
    field = rule.get("column")
    op = rule.get("op", "==")
    roster.require(field in row, "Unknown filter column " + str(field))
    roster.require(op in ("==", "!=", ">", ">=", "<", "<=", "in", "not_in", "not_missing"),
                   "Unknown filter operator " + str(op))
    value = row[field]
    if op == "not_missing":
        return not roster.is_missing(value, codes)
    roster.require("value" in rule, "Filter needs a value")
    expected = rule["value"]
    if op in ("in", "not_in"):
        roster.require(isinstance(expected, list), "Use a list for in/not_in")
    if roster.is_missing(value, codes):
        return False

    def equal(other):
        if type(other) in (float, int):
            return number(value) == other
        return str(value) == str(other)

    if op in ("in", "not_in"):
        return any(equal(item) for item in expected) == (op == "in")
    if op in ("==", "!="):
        return equal(expected) == (op == "==")
    left, right = number(value), number(expected)
    roster.require(right is not None, "Use a finite numeric comparison bound")
    return left is not None and {">": operator.gt, ">=": operator.ge, "<": operator.lt,
                                 "<=": operator.le}[op](left, right)


def summary(rows, columns):
    result = {}
    for col in columns:
        values = [row.get(col, "") for row in rows.values()]
        observed = [v for v in values if v != ""]
        numeric = [x for x in map(number, observed) if x is not None]
        item = dict(n=len(observed), missing=len(values)-len(observed), unique=len(set(observed)))
        if numeric:
            item.update(numeric_n=len(numeric), mean=st.fmean(numeric), median=st.median(numeric),
                        minimum=min(numeric), maximum=max(numeric))
        if item["unique"] <= 12:
            item["counts"] = dict(sorted(Counter(observed).items()))
        result[col] = item
    return result


def record(ledger, step, rule, previous_n, rows, removed=(), modified=(), before=None, after=None, details=None):
    if ledger is not None:
        ledger.append(dict(step=step, rule=rule, before_n=previous_n, after_n=len(rows),
                           removed_ids=sorted(removed), modified_ids=sorted(modified),
                           before=before or {}, after=after or {}, details=details or {}))


def quantile(ordered, q, independent):
    """Type 7 interpolation, with exact weights for reproducible decimal cutpoints."""
    position = Fraction(str(q))*(len(ordered)-1)
    i = int(position)
    if i == position:
        return ordered[i]
    a, b = map(Fraction, ordered[i:i+2])
    w = position-i
    return float(a+(b-a)*w if independent else (1-w)*a+w*b)


def limits(values, step, independent):
    method = step.get("method", "iqr")
    roster.require(method in ("iqr", "quantile"), "Choose iqr or quantile winsorization")
    roster.require(values, "Cannot winsorize a column without finite values")
    ordered = sorted(values)
    if method == "iqr":
        k = number(step.get("factor", step.get("k", 1.5)))
        roster.require(k is not None and k >= 0, "Invalid IQR factor")
        q1, q3 = (quantile(ordered, p, independent) for p in (.25, .75))
        return q1-k*(q3-q1), q3+k*(q3-q1)
    bounds = step.get("quantiles", step.get("limits", [
        step.get("lower", step.get("lower_quantile", .05)), step.get("upper", step.get("upper_quantile", .95))]))
    roster.require(isinstance(bounds, list) and len(bounds) == 2, "Supply [lower, upper] quantiles")
    low, high = map(number, bounds)
    roster.require(None not in (low, high) and 0 <= low < high <= 1, "Use ordered quantiles in [0, 1]")
    return tuple(quantile(ordered, p, independent) for p in (low, high))


def duplicates(rows, fields, keep, independent):
    roster.require(keep in ("first", "last", "drop_all"), "Invalid deduplication keep policy")

    def signature(row):
        return tuple(row[c] for c in fields)

    if independent:
        ordered = list(rows)
        if keep == "last":
            ordered.reverse()
        remaining = Counter(signature(row) for row in rows.values())
        removed, seen = set(), set()
        for key in ordered:
            value = signature(rows[key])
            if (remaining[value] > 1 if keep == "drop_all" else value in seen):
                removed.add(key)
            seen.add(value)
        return removed
    buckets = defaultdict(list)
    for key, row in rows.items():
        buckets[signature(row)].append(key)
    return {key for batch in buckets.values() if len(batch) > 1
            for key in (batch[1:] if keep == "first" else batch[:-1] if keep == "last" else batch)}


def execute(rows, steps, aliases, codes, dropped, ledger, independent):
    """Apply rules in source order. Keep qualified and bare single-table names synchronized."""
    roster.require(isinstance(steps, list), "cleaning_steps must be an ordered array")
    for i, step in enumerate(steps, 1):
        roster.require(isinstance(step, dict), "Each cleaning step must be an object")
        name = step.get("type", step.get("step", step.get("action", step.get("name", step.get("op")))))
        roster.require(name in ("filter", "deduplicate", "impute", "winsorize", "bin"),
                       "Unknown cleaning step " + str(name))
        roster.require(rows, f"No observations before cleaning step {i}")
        columns = list(next(iter(rows.values())))
        selected = [step.get("column")] if name in ("filter", "bin") else step.get("columns")
        if name == "deduplicate":
            selected = step.get("subset", [col for col in columns if col not in aliases.values()])
        if isinstance(selected, str):
            selected = [selected]
        roster.require(isinstance(selected, list) and selected and all(isinstance(c, str) and c in columns
                       for c in selected), f"Unknown or missing column in cleaning step {i}")
        roster.require(len({aliases.get(c, c) for c in selected}) == len(selected),
                       "Do not modify the same field twice in one step")
        before_n, modified, removed = len(rows), set(), set()
        before = summary(rows, selected)
        after_columns, details = list(selected), {}
        if name == "filter":
            removed = {k for k, row in rows.items() if not matches(row, step, codes)}
        elif name == "deduplicate":
            removed = duplicates(rows, selected, step.get("keep", "first"), independent)
        elif name == "bin":
            field, labels, output = selected[0], step.get("labels"), step.get("output")
            cuts = step.get("thresholds")
            roster.require(isinstance(cuts, list) and cuts and all(number(v) is not None for v in cuts),
                           "Use finite bin thresholds")
            cuts = list(map(float, cuts))
            roster.require(sorted(set(cuts)) == cuts, "Use strictly increasing thresholds")
            roster.require(isinstance(labels, list) and len(labels) == len(cuts)+1 and
                           len(set(map(str, labels))) == len(labels) and
                           all(isinstance(v, (str, int, float)) and not roster.is_missing(v, codes) for v in labels),
                           "Each interval needs a distinct nonmissing label")
            roster.require(isinstance(output, str) and output.strip() and output not in columns
                           and output != "member_key", "Choose a new bin output name")
            for key, row in rows.items():
                value = number(row[field])
                row[output] = ""
                if value is not None:
                    index = sum(c <= value for c in cuts) if independent else bisect.bisect_right(cuts, value)
                    row[output] = str(labels[index])
                    modified.add(key)
            after_columns.append(output)
            details["intervals"] = "left-closed, right-open"
        else:
            for col in selected:
                values = [x for x in (number(row[col]) for row in rows.values()) if x is not None]
                changed = []
                if name == "impute":
                    strategy = step.get("strategy", "median")
                    roster.require(strategy in ("mean", "median", "constant"), "Unknown imputation strategy")
                    marker = "imputed_" + col
                    roster.require(marker not in next(iter(rows.values())), "Imputation marker already exists")
                    if strategy == "constant":
                        fill = step.get("value")
                        roster.require(isinstance(fill, (int, float, str)) and not roster.is_missing(fill, codes)
                                       and (isinstance(fill, str) or number(fill) is not None),
                                       "Use a nonmissing imputation constant")
                    else:
                        roster.require(values, "No finite values for imputation of " + col)
                        if strategy == "mean":
                            fill = math.fsum(values)/len(values) if independent else st.fmean(values)
                        else:
                            fill = quantile(sorted(values), .5, True) if independent else st.median(values)
                    for key, row in rows.items():
                        replace = roster.is_missing(row[col], codes)
                        row[marker] = "1" if replace else "0"
                        if replace:
                            row[col] = str(fill)
                            changed.append(key)
                    details[col] = dict(value=fill, marker=marker, modified_n=len(changed))
                    after_columns.append(marker)
                else:
                    low, high = limits(values, step, independent)
                    for key, row in rows.items():
                        v = number(row[col])
                        if v is not None and not low <= v <= high:
                            row[col] = str((low if v < low else high) if independent else min(max(v, low), high))
                            changed.append(key)
                    details[col] = dict(lower=low, upper=high, modified_n=len(changed))
                modified.update(changed)
                alternate = aliases.get(col) or next((k for k, v in aliases.items() if v == col), None)
                if alternate:
                    for key in changed:
                        rows[key][alternate] = rows[key][col]
        for key in sorted(removed):
            del rows[key]
            dropped.append(dict(id=key, reason=name, detail=",".join(selected), stage=f"cleaning_{i}"))
        if "modified_n" in details:
            details = {"columns": details}
        details["modified_n"] = len(modified)
        record(ledger, name, step, before_n, rows, removed, modified, before, summary(rows, after_columns), details)
