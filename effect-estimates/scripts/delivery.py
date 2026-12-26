import sys; sys.dont_write_bytecode = True
"""Release verified fields together and retain private evidence when outputs are restricted."""
import csv
import io
import json
import re
import statistics
from itertools import combinations
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from guard import _contract, _present, check_fields
from methods import TYPES

SOURCES = ("guard.py", "workflow.py", "source_tools.py", "methods.py", "delivery.py", "estimate.py", "recheck.py")
ARTIFACTS = {"findings.json", "interpretation.md", "declaration.json", "columns.json",
             "missing.json", "duplicates.json", "anomalies.json", "mismatches.json",
             "reproduce.py", "audit.csv", "members.csv", "raw_snapshot.csv", "cleaned.csv",
             "row_quality.csv", "descriptives.csv", "posthoc.csv", "assumptions.json", "analysis_evidence.json"}


def evidence_names(plan):
    names = {f"figures/{task['name']}.svg" for task in plan.get("tests", [])}
    return ARTIFACTS | (names or {"figures/availability.svg"})


def allowed_files(case):
    rules = case.get("output_contract", {})
    if not isinstance(rules, dict) or rules.get("allowed_files") in (None, []):
        return None
    files = rules["allowed_files"]
    if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
        raise ValueError("Expected allowed_files as a list of output filenames")
    names = {name.removeprefix("/app/output/") for name in files}
    return names | {"result.json"}


def default_binding(case, plan, allowed):
    bound = plan.get("bind", {})
    if not isinstance(bound, dict):
        raise ValueError("Supply named top-level bindings")
    bound = dict(bound)
    artifacts = evidence_names(plan)
    defaults = {"report": "interpretation.md", "findings": "findings.json",
                "analyses": "$analyses", "holm": "$holm", "categorical_candidates": "$categorical_candidates",
                "duplicate_sensitivity": "$duplicate_sensitivity", "reproduce": "reproduce.py"}
    for field, rule in _contract(case).items():
        if field in bound or (isinstance(rule, dict) and rule.get("required") is False):
            continue
        target = rule.get("path", rule.get("value")) if isinstance(rule, dict) else rule
        if isinstance(target, str) and target.removeprefix("/app/output/") in artifacts:
            bound[field] = target
        elif field in defaults:
            bound[field] = defaults[field]
    if not check_fields(case, bound):
        raise ValueError("Missing or undeclared contract binding")
    for value in bound.values():
        if not isinstance(value, str) or not value:
            raise ValueError("Use an artifact name or a $ path for each binding")
        name = value.removeprefix("/app/output/")
        if not value.startswith("$") and (name not in artifacts or (allowed is not None and name not in allowed)):
            raise ValueError("Unknown or disallowed artifact " + name)
    return bound


def map_result(case, bound, verified, root):
    """Resolve every value against the same verified report before publishing any field."""
    resolved = {}
    fields = _contract(case)
    for field, ref in bound.items():
        value = ref
        if ref.startswith("$"):
            value = verified
            parts = ref[1:].split(".")
            for index, part in enumerate(parts):
                remaining = ".".join(parts[index:])
                if isinstance(value, dict) and remaining in value:
                    value = value[remaining]
                    break
                if isinstance(value, list) and part.isdecimal():
                    value = value[int(part)]
                else:
                    value = value[part]
        if value is None or not _present(root, value, fields[field]):
            raise ValueError("Invalid or unavailable contract value for " + field)
        resolved[field] = value
    return resolved


def audit_tables(folder, profile, report, read):
    audit = io.StringIO()
    writer = csv.writer(audit, lineterminator="\n")
    writer.writerow(["source_row", "field", "issue", "raw", "detail"])
    for file in profile["audit_counts"]:
        for row in read(folder/file):
            detail = row.get("reason", row.get("action", "missing"))
            if "first" in row:
                detail += " (first row " + str(row["first"]) + ")"
            writer.writerow([row["row"], row.get("field", ""), file.split(".")[0], row.get("raw", ""), detail])
    member = io.StringIO()
    writer = csv.writer(member, lineterminator="\n")
    writer.writerow(["analysis", "source_rows", "state", "reason"])
    for name, result in report["analyses"].items():
        for key in result["included"]:
            writer.writerow([name, "+".join(map(str, key)) if isinstance(key, list) else key, "included", ""])
        for index, reason in result["exclusions"]:
            writer.writerow([name, index, "excluded", reason])
        if report["duplicate_sensitivity"]["primary"] == "exact":
            for index in profile["duplicate_rows"]:
                writer.writerow([name, index, "excluded", "exact repeat"])
    return {"audit.csv": audit.getvalue(), "members.csv": member.getvalue()}


def csv_text(columns, rows):
    buf = io.StringIO(newline="")
    output = csv.writer(buf, lineterminator="\n")
    output.writerow(columns)
    output.writerows(rows)
    return buf.getvalue()


def clean_tables(original, data, folder, read):
    """Keep row order and preserve true zero, source text and each distinct quality decision."""
    rows = [dict(row) for row in data]
    flags = [{"missing_cols": [], "invalid_numeric_cols": [], "exact_duplicate_group": "",
              "outlier_flags": []} for row in data]
    for item in read(folder/"missing.json"):
        i, field = item["row"]-1, item["field"]
        flags[i]["missing_cols"].append(field)
        rows[i][field] = ""
    for item in read(folder/"anomalies.json"):
        i, field, why = item["row"]-1, item["field"], item["reason"]
        if why in ("declared sentinel", "non-numeric or nonfinite"):
            flags[i]["missing_cols" if why == "declared sentinel" else "invalid_numeric_cols"].append(field)
            rows[i][field] = ""
        else:
            flags[i]["outlier_flags"].append(field + (":tukey" if "Tukey" in why else ":modified_z"))
    for item in read(folder/"duplicates.json"):
        for row in (item["first"], item["row"]):
            flags[row-1]["exact_duplicate_group"] = "D"+str(item["first"])
    def details():
        for index, items in enumerate(flags, 1):
            yield [index, *["|".join(val) if isinstance(val, list) else val for val in items.values()]]
    return {"raw_snapshot.csv":csv_text(original[0], (r.values() for r in original)),
            "cleaned.csv":csv_text(rows[0], (r.values() for r in rows)),
            "row_quality.csv":csv_text(["source_row", *flags[0]], details())}


def observations(task, result, data):
    """Use precisely the fit's selected source coordinates, including ordered long-form pairs."""
    kind = TYPES[task["method"]]
    points = []
    group = kind in ("two", "multi", "binary")
    levels = task.get("levels", []) if group else []
    ylabel = task["y"]
    xlabel = task.get("x", task.get("group", "Source row"))
    if kind == "paired":
        xlabel = "Complete pair"
        ylabel = "Change, first minus second"
    if kind == "binary":
        ylabel += " = " + task["event"]
    elif task.get("unit"):
        ylabel += " (" + task["unit"] + ")"
    for pos, key in enumerate(result["included"], 1):
        positions = key if isinstance(key, list) else [key]
        row = data[positions[0]-1]
        raw = row[task["y"]]
        if kind == "paired":
            x = pos
            if len(positions) == 2:
                y = float(raw)-float(data[positions[1]-1][task["y"]])
            else:
                y = float(row[task["x"]])-float(raw)
        else:
            x = (levels.index(row[task["group"]])+1 if group else
                 float(row[task["x"]]) if kind in ("ols", "correlation") else key)
            y = int(raw.strip() == task["event"]) if kind == "binary" else float(raw)
        points.append((positions, x, y))
    return points, xlabel, ylabel, levels


def plot(name, points, xlabel, ylabel, levels):
    """Map each measured value to a labeled axis, with source-row metadata on every marker."""
    width = max(780, 170+135*len(levels))
    left, right, top, bottom = 112, width-54, 73, 370
    xs, ys = [[row[i] for row in points] for i in (1, 2)]
    xmin, xmax = (.5, len(levels)+.5) if levels else (min(xs), max(xs))
    ymin, ymax = min(ys), max(ys)
    def scale(v, a, b, start, end):
        return (start+end)/2 if a == b else start+(v-a)*(end-start)/(b-a)
    def ticks(a, b):
        return [a] if a == b else [a+(b-a)*i/4 for i in range(5)]
    def label(x, y, text, anchor="middle"):
        return f'<text x="{x:.4f}" y="{y:.4f}" text-anchor="{anchor}">{escape(str(text))}</text>'
    body = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 466" '
            f'data-analysis-id={quoteattr(name)} font-family="sans-serif" font-size="14" fill="#183344">',
            '<rect width="100%" height="100%" fill="white"/>',
            label(left, 30, f"{name}    n = {len(points)}", "start"), label(left, 55, ylabel, "start"),
            label((left+right)/2, 443, xlabel)]
    for v in ticks(ymin, ymax):
        yy = scale(v, ymin, ymax, bottom, top)
        body += [f'<path d="M{left} {yy:.4f} H{right}" stroke="#d6e1e7"/>',
                 label(left-10, yy+4, f"{v:.5g}", "end")]
    xticks = enumerate(levels, 1) if levels else ((x, f"{x:.5g}") for x in ticks(xmin, xmax))
    for v, text in xticks:
        body.append(label(scale(v, xmin, xmax, left, right), 400, text))
    for i, (positions, x, y) in enumerate(points):
        xx = scale(x, xmin, xmax, left, right) + (((i*5) % 15)-5 if levels else 0)
        yy = scale(y, ymin, ymax, bottom, top)
        body.append(f'<circle cx="{xx:.4f}" cy="{yy:.4f}" r="4.4" fill="#0072B2" fill-opacity=".73" '
                    f'data-source-rows="{json.dumps(positions, allow_nan=False)}" data-x="{x}" data-y="{y}">'
                    f'<title>Source rows {positions}, x = {x}, y = {y}</title></circle>')
    return "\n".join([*body, "</svg>", ""])


def pairwise(name, task, result, groups, stats):
    """Apply Holm within each omnibus analysis, separate from the primary family."""
    if TYPES[task["method"]] != "multi" or "limitation" in result:
        return []
    comparisons = []
    for first, second in combinations(task["levels"], 2):
        a, b = groups[first], groups[second]
        method = "mann_whitney" if task["method"] == "kruskal" else "welch_t"
        if method == "mann_whitney":
            test = stats.mannwhitneyu(a, b, method="asymptotic", alternative="two-sided")
            lo, hi = None, None
        else:
            test = stats.ttest_ind(a, b, equal_var=False)
            lo, hi = map(float, test.confidence_interval())
        comparisons.append(dict(analysis_id=name, first=first, second=second, method=method,
                                n_first=len(a), n_second=len(b), p_value=float(test.pvalue), p_holm=None,
                                mean_difference=statistics.fmean(a)-statistics.fmean(b), ci_low=lo, ci_high=hi))
    high = 0.
    for j, item in enumerate(sorted(comparisons, key=lambda v:v["p_value"])):
        high = max(high, (len(comparisons)-j)*item["p_value"])
        item["p_holm"] = min(1., high)
    return comparisons


def study_evidence(case_id, hashes, plan, original, data, report, folder, read, stats):
    files = clean_tables(original, data, folder, read)
    descriptions, comparisons, figures, diagnostics = [], [], {}, {}
    for task in plan["tests"]:
        name = task["name"]
        result = report["analyses"][name]
        points, xlabel, ylabel, levels = observations(task, result, data)
        if len(points) != result["n"] or not points:
            raise ValueError("Figure membership differs from analysis " + name)
        figures[name] = f"figures/{name}.svg"
        files[figures[name]] = plot(name, points, xlabel, ylabel, levels)
        grouped = {level:[] for level in levels} if levels else {"all":[]}
        for _, x, y in points:
            grouped[levels[x-1] if levels else "all"].append(y)
        for level, values in grouped.items():
            n = len(values)
            q1, median, q3 = statistics.quantiles(values, method="inclusive") if n > 1 else values*3
            descriptions.append([name, ylabel, level, n, statistics.fmean(values),
                                 statistics.stdev(values) if n > 1 else None,
                                 median, q1, q3, q3-q1, min(values), max(values)])
        comparisons.extend(pairwise(name, task, result, grouped, stats))
        diagnostics[name] = {k:result[k] for k in ("method","n","levene_p","diagnostic_reading","hc3_se",
                            "influential","reset_p","reset_reason","interval_method","limitation","warning") if k in result}
        if "groups" in result:
            diagnostics[name]["shapiro_p"] = [g.get("shapiro_p") for g in result["groups"]]
    if not figures:
        # A codes-only exploratory profile still has a verifiable availability figure.
        points = [([i], i, sum(bool(str(v).strip()) for v in row.values())) for i, row in enumerate(original, 1)]
        figures["availability"] = "figures/availability.svg"
        files[figures["availability"]] = plot("availability", points, "Source row", "Nonblank source cells", [])
    files["descriptives.csv"] = csv_text("analysis_id response level n mean sd median q1 q3 iqr min max".split(),
                                         descriptions)
    files["posthoc.csv"] = csv_text(("analysis_id first second method n_first n_second p_value p_holm "
                                      "mean_difference ci_low ci_high").split(), (q.values() for q in comparisons))
    def encoded(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+"\n"
    files["assumptions.json"] = encoded(dict(case_id=case_id, independence="Requires design review",
                                        column_roles=plan.get("column_roles", {}), analyses=diagnostics,
                                        warnings=report["warnings"]))
    files["analysis_evidence.json"] = encoded(dict(report, case_id=case_id, inputs=hashes, figures=figures,
                                                   post_hoc=comparisons))
    return files


def reproduce(plan, hashes):
    """Package plain-text sources and an immutable design in a single offline script."""
    scripts = Path(__file__).resolve().parent
    modules = {name: (scripts/name).read_text(encoding="utf-8") for name in SOURCES}
    return ("import sys; sys.dont_write_bytecode = True\n"
            "import argparse, hashlib, json, subprocess, tempfile\n"
            "from pathlib import Path\n"
            "SOURCES = " + repr(modules) + "\n"
            "PLAN = " + repr(plan) + "\n"
            "HASHES = " + repr(hashes) + "\n" + '''
import secrets, shutil
from contextlib import contextmanager

@contextmanager
def replay_scratch():
    folder = Path(tempfile.gettempdir()) / f"cat_{secrets.token_hex(6)}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)

def main():
    cli = argparse.ArgumentParser(description="Replay the archived catalyst analyses on the original input directory")
    cli.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
    cli.add_argument("-o", "--output", dest="o", type=Path, default=Path("reproduced"))
    args = cli.parse_args()
    raw = args.i.resolve()
    evidence = {p.relative_to(raw).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in raw.rglob("*") if p.is_file()}
    if evidence != HASHES:
        print("Input files differ from the declaration", file=sys.stderr)
        return 2
    with replay_scratch() as scratch:
        folder = Path(scratch)
        for name, source in SOURCES.items():
            (folder/name).write_bytes(source.encode())
        work = folder/"work"
        work.mkdir()
        (work/"design.json").write_bytes(json.dumps(PLAN, ensure_ascii=False).encode())
        return subprocess.run([sys.executable, "-B", folder/"estimate.py", "-i", raw,
                               "-o", args.o.resolve(), "-w", work]).returncode


if __name__ == "__main__":
    sys.exit(main())
''')


def auto_plan(root):
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in
                   (".csv", ".tsv", ".db", ".sqlite", ".sqlite3"))
    if len(files) != 1:
        raise ValueError("Declare the primary source and any mirror for this exploratory run")
    path = files[0]
    plan = {"primary_source": path.relative_to(root).as_posix(), "mode": "exploratory"}
    if path.suffix.lower() not in (".csv", ".tsv"):
        from source_tools import select_rows
        _, rows = select_rows(path, sql="SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        if len(rows) != 1:
            raise ValueError("Declare the exploratory table or SQL projection")
        plan["table"] = rows[0][0]
    return plan


def exploratory_tests(profile):
    tests = []
    for name, data in profile["fields"].items():
        if not data["numeric"] or data["nonnumeric"] or name in profile["categorical_candidates"]:
            continue
        if re.search(r"(^id$|_id$|code$)", name, re.I):
            continue
        tests.append({"name": "summary_" + str(len(tests)+1), "method": "describe", "y": name})
    return tests
