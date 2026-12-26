import sys; sys.dont_write_bytecode = True
import json
import independent
import math
import xml.etree.ElementTree as ET
from fractions import Fraction

try:
    import publish
    import roster
    from roster import require, read_json
except ImportError as exc:
    raise RuntimeError("Install the complete cohort package") from exc


def verify_selection(tables, plan, rows, drops):
    eligible = {r["id"]: r for r in rows}
    excluded = {r["id"]: r["reason"] for r in drops}
    ids = set.union(*(set(t) for t in tables.values()))
    require(len(ids) == len(rows)+len(drops) and ids == eligible.keys() | excluded.keys(), "Lost or repeated ID")
    common = set.intersection(*(set(t) for t in tables.values()))
    require(ids-common == {k for k, v in excluded.items() if v == "unmatched"}, "Incomplete join ledger")
    empty = roster.EMPTY | {v.strip().casefold() for v in plan.get("missing", [])}
    derived = {}
    if plan.get("derive") and common:
        from source_tools import derive_rows
        keys = sorted(common)
        raw = [{tag+"."+col: None if value.strip().casefold() in empty else value
                for tag, source in tables.items() for col, value in source[key].items()} for key in keys]
        derived = dict(zip(keys, derive_rows(raw, plan["derive"])))
    for key in common:
        def lookup(field):
            tag, _, column = field.partition(".")
            if not column and len(tables) == 1 and field in next(iter(tables.values()))[key]:
                return next(iter(tables.values()))[key][field]
            if tag in tables and column in tables[tag][key]:
                return tables[tag][key][column]
            value = derived[key][field]
            return "" if value is None else str(value)
        label, raw = lookup(plan["group"]), lookup(plan["outcome"]).strip()
        if any(lookup(r["column"]) not in r["accept"] for r in plan.get("qc", [])):
            reason = "qc_fail"
        elif not label.strip() or label not in (plan.get("levels") or [label]):
            reason = "outside_group"
        elif raw.casefold() in empty:
            reason = "missing_outcome"
        else:
            try:
                number = float(raw)
            except ValueError:
                number = math.nan
            if math.isfinite(number):
                require(eligible.get(key) == dict(id=key, group=label, value=number), "Incorrect linked value")
                continue
            reason = "invalid_outcome"
        require(excluded.get(key) == reason, "Exclusion reason differs")


def close(a, b):
    require(type(a) in (int, float) and math.isclose(a, b, rel_tol=2e-12, abs_tol=1e-14),
            "Independent arithmetic disagrees")


def verify_statistics(run, rows, levels, factor):
    flagged = set()
    for label, saved in zip(levels, run["fences"]):
        data = sorted(r["value"] for r in rows if r["group"] == label)
        require(saved["label"] == label, "Wrong group in screening rule")
        if len(data) < 4:
            require(saved["low"] is None and saved["high"] is None, "Small group was screened")
            continue

        def quartile(k):
            j, r = divmod((len(data)-1)*k, 4)
            return (data[j]*(4-r) + data[j+1]*r)/4

        q1, q3 = quartile(1), quartile(3)
        lo, hi = q1 - factor*(q3-q1), q3 + factor*(q3-q1)
        close(saved["low"], lo)
        close(saved["high"], hi)
        flagged.update(r["id"] for r in rows if r["group"] == label and not lo <= r["value"] <= hi)
    require(sorted(flagged) == run["flagged"] and len(run["fences"]) == len(levels), "Screen membership drift")
    for stage in publish.STAGES:
        saved = run[stage]
        kept = [r for r in rows if stage == "primary" or r["id"] not in flagged]
        require(saved["n"] == len(kept) and [g["label"] for g in saved["groups"]] == levels, "Group totals differ")
        means = []
        for g in saved["groups"]:
            members = {r["id"]: Fraction(r["value"]) for r in kept if r["group"] == g["label"]}
            xs = sorted(members.values())
            n = len(xs)
            require(n and g["ids"] == sorted(members) and n == g["n"], "Missing group member")
            mean = sum(xs)/n
            means.append(float(mean))
            close(g["mean"], float(mean))
            close(g["median"], float((xs[n//2]+xs[(n-1)//2])/2))
            if n > 1:
                close(g["sd"], math.sqrt(sum((x-mean)**2 for x in xs)/(n-1)))
            else:
                require(g["sd"] is None, "Singleton SD must be undefined")
        if len(means) == 2:
            close(saved["difference"], means[0]-means[1])
        else:
            require(saved["difference"] is None, "Undefined contrast")


def verify_estimates(saved, expected, path="analyses"):
    """Compare numerical and membership evidence before examining any saved digest."""
    if isinstance(expected, dict):
        require(isinstance(saved, dict) and saved.keys() == expected.keys(), "Changed fields under " + path)
        for field, value in expected.items():
            verify_estimates(saved[field], value, path+"."+field)
        if "ci_half_width" in saved:
            lo, hi = saved["ci95"]
            # Subtracting two large endpoints can lose precision in a narrow interval.
            require(math.isclose(saved["ci_half_width"], (hi-lo)/2, rel_tol=2e-12,
                                 abs_tol=max(math.ulp(lo), math.ulp(hi))), "Interval endpoints disagree")
        if "member_keys" in saved:
            require(len(set(saved["member_keys"])) == saved["n"], "Invalid denominator under " + path)
    elif isinstance(expected, list):
        require(isinstance(saved, list) and len(saved) == len(expected), "Changed list under " + path)
        for i, (a, b) in enumerate(zip(saved, expected)):
            verify_estimates(a, b, f"{path}[{i}]")
    else:
        require(type(saved) == type(expected) and saved == expected, "Raw replay mismatch at " + path)


def verify_plot(path, expected):
    root = ET.parse(path).getroot()
    require(root.get("data-analysis-id") == expected["analysis_id"], "Wrong figure analysis")
    dots = root.findall(".//{*}circle")
    keys = [dot.get("data-member") for dot in dots]
    source = [k for dot in dots for k in json.loads(dot.attrib["data-source-keys"])]
    require(keys == expected["member_keys"] and source == expected["source_keys"]
            and len(dots) == expected["n"], "Plot membership differs from raw records")


def inspect(args, case, plan, baseline):
    replay, items, tables, rows, drops = publish.compute(args, case, plan, baseline, verify=True)
    run = read_json(args.o/"metrics.json") if "metrics.json" in items else replay
    if "analysis_evidence.json" in items:
        verify_estimates(read_json(args.o/"analysis_evidence.json")["analyses"], replay["analyses"])
    verify_estimates(run["analyses"], replay["analyses"])
    independent.verify(args.i, plan, run, baseline)
    if "primary" in replay:
        verify_selection(tables, plan, rows, drops)
        levels = plan.get("levels") or sorted({r["group"] for r in rows})
        verify_statistics(run, rows, levels, plan.get("fence", 1.5))
    if "comparison.svg" in items:
        svg = ET.parse(args.o/"comparison.svg").getroot()
        dots = svg.findall(".//{*}circle")
        require(len(dots) == sum(run[k]["n"] for k in publish.STAGES), "Incorrect number of plotted readings")
        labels = [el.text for el in svg.findall(".//{*}text")]
        for stage in publish.STAGES:
            for group in run[stage]["groups"]:
                require(f"{group['mean']:.12g}  /  n = {group['n']}" in labels, "Figure label differs from metrics")
    for aid, name in replay["figures"].items():
        for target in (name, "figures/"+aid+".svg"):
            if target in items:
                verify_plot(args.o/target, replay["analyses"][aid])
    for name, obj in items.items():
        require((args.o/name).read_bytes() == publish.encoded(obj), "Changed artifact " + name)
    return publish.result_for(case, plan, replay), list(items)


if __name__ == "__main__":
    sys.exit(roster.cli(lambda: publish.main(False), rewrite=False))
