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


def verify_selection(tables, plan, rows, drops, linked=None):
    eligible = {r["id"]: r for r in rows}
    excluded = {r["id"]: r["reason"] for r in drops}
    ids = set.union(*(set(t) for t in tables.values()))
    require(len(ids) == len(rows)+len(drops) and ids == eligible.keys() | excluded.keys(), "Lost or repeated ID")
    common = set.intersection(*(set(t) for t in tables.values()))
    require(ids-common == {k for k, v in excluded.items() if v == "unmatched"}, "Incomplete join ledger")
    kept, removed = linked or roster.population(tables, plan, independent=True)
    require(all(excluded.get(r["id"]) == r["reason"] for r in removed), "Quality or cleaning exclusion differs")
    codes = roster.missing_codes(plan)
    for key, row in kept.items():
        label, raw = row[plan["group"]], row[plan["outcome"]].strip()
        if roster.is_missing(label, codes) or label not in (plan.get("levels") or [label]):
            reason = "outside_group"
        elif roster.is_missing(raw, codes):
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
    ledger = []
    linked = roster.population(tables, plan, ledger, independent=True)
    require(ledger == run["cleaning_ledger"] and roster.funnel(ledger) == run["funnel"],
            "Independent cleaning ledger disagrees")
    require(run["metrics_reconciled"] == all(c["status"] == "match" or not c["required"]
            for c in replay["reconciliation_checks"]), "Reconciliation gate disagrees")
    for name in items:
        if publish.alias_of(name) == "cleaned.csv" and items[name] == items.get("cleaned.csv", items[name]):
            if name == "cohort.csv" and "primary" in run and name not in publish.requested_files(case, plan):
                continue
            publish.quality.verify_cleaned((args.o/name).read_bytes().decode("utf-8"),
                                           tables, linked, plan, run["column_roles"])
    if "primary" in replay:
        verify_selection(tables, plan, rows, drops, linked)
        levels = plan.get("levels") or sorted({r["group"] for r in rows})
        verify_statistics(run, rows, levels, plan.get("fence", 1.5))
    if "primary" in replay and "comparison.svg" in items:
        svg = ET.parse(args.o/"comparison.svg").getroot()
        dots = svg.findall(".//{*}circle")
        require(len(dots) == sum(run[k]["n"] for k in publish.STAGES), "Incorrect number of plotted readings")
        labels = [el.text for el in svg.findall(".//{*}text")]
        for stage in publish.STAGES:
            for group in run[stage]["groups"]:
                require(f"{group['mean']:.12g}  /  n = {group['n']}" in labels, "Figure label differs from metrics")
    for name in items:
        if name.endswith(".svg"):
            aid = ET.parse(args.o/name).getroot().get("data-analysis-id")
            if aid in replay["analyses"]:
                verify_plot(args.o/name, replay["analyses"][aid])
            elif aid == "availability" and "availability" in replay:
                verify_plot(args.o/name, replay["availability"])
    for name, obj in items.items():
        require((args.o/name).read_bytes() == publish.encoded(obj), "Changed artifact " + name)
    return publish.result_for(case, plan, replay), list(items)


if __name__ == "__main__":
    sys.exit(roster.cli(lambda: publish.main(False), rewrite=False))
