import sys; sys.dont_write_bytecode = True
from roster import encoding_for, check_fields
import inference
import quality
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape

try:
    import roster
    from roster import require, read_json
    from contrasts import summarize
except ImportError as exc:
    raise RuntimeError("Keep the cohort modules together") from exc

FILES = ("study.json", "metrics.json", "analysis.md", "comparison.svg", "cohort.csv", "exclusions.csv",
         "members.csv", "exclusions.json", "reproduce.py", "delivery_check.json", "analysis_evidence.json",
         "raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "descriptives.csv", "posthoc.csv",
         "assumptions.json", "report.md")
STAGES = ("primary", "sensitivity")


def encoded(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    return value.encode()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(encoded(value))
    Path(f.name).replace(path)


def table(fields, rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fields.split(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def resolve(item, run):
    if isinstance(item, dict):
        require(item, "Empty delivery object")
        return {k: resolve(v, run) for k, v in item.items()}
    if isinstance(item, list):
        require(item, "Empty delivery list")
        return [resolve(v, run) for v in item]
    require(isinstance(item, str), "Use a metric path or a generated filename")
    if item.startswith("$"):
        value = run
        for key in item[1:].split("."):
            if isinstance(value, list):
                require(key.isdigit(), "Use a zero-based group index")
                key = int(key)
            else:
                require(isinstance(value, dict), "Invalid metric path")
            value = value[key]
        require(value is not None, "Requested metric is undefined")
        return value
    name = item.removeprefix("/app/output/")
    figure_paths = {"figures/"+key+".svg" for key in run.get("figures", {})}
    if not figure_paths:
        figure_paths.add("figures/comparison.svg" if "primary" in run else "figures/availability.svg")
    require(name in FILES or name in figure_paths or name in run.get("figures", {}).values()
            or name in run.get("query_files", {}).values(),
            "Unverified delivery path")
    return item


def result_for(case, plan, run):
    bindings = plan.get("delivery", {})
    require(isinstance(bindings, dict) and check_fields(case, bindings), "Bind every contract field once")
    result = {k: resolve(v, run) for k, v in bindings.items()}
    result.update(case_id=case["case_id"], status="completed", uncertainty=[], warnings=run["warnings"])
    if permitted(case) == {"result.json"}:
        result.setdefault("metrics", run)
    return roster.attest(case, result)


def primary_report(run):
    unit = run["unit"]
    lines = ["# " + run["outcome"] + " (" + unit + ")", ""]
    a, b = (run[k] for k in STAGES)
    if a["difference"] is not None:
        first, second = (g["label"] for g in a["groups"])
        lines.append(f"The mean difference ({first} minus {second}) was {a['difference']:.12g} {unit} "
                     f"in the primary analysis and {b['difference']:.12g} {unit} after screening.")
    lines += [f"Of {run['considered']} distinct IDs, {run['excluded']} were excluded before analysis. "
              f"The primary cohort contains {a['n']} observations. Sensitivity retains {b['n']}.", "",
              "| Analysis | Group | N | Mean | Median | Sample SD |", "|---|---|---:|---:|---:|---:|"]
    for stage in STAGES:
        for g in run[stage]["groups"]:
            label = g["label"].replace("|", r"\|")
            sd = "undefined" if g["sd"] is None else format(g["sd"], ".12g")
            lines.append(f"| {stage} | {label} | {g['n']} | {g['mean']:.12g} | {g['median']:.12g} | {sd} |")
    lines += ["", f"The sensitivity analysis removes {len(run['flagged'])} observations strictly outside "
              f"the within-group quartiles expanded by {run['fence']} times the interquartile range. "
              "Groups with fewer than four observations are unchanged.",
              "Estimates display up to 12 significant digits. The full release includes metrics.json at native precision.",
              "The full release lists individual decisions in exclusions.csv. These differences do not establish causation."]
    return "\n".join(lines) + "\n"


def chart(run, rows):
    values = {r["id"]: r["value"] for r in rows}
    low, high = min(values.values()), max(values.values())
    groups = run["primary"]["groups"]
    left = max(170, 20 + max(len(g["label"]) for g in groups)*15)
    right = left + 470
    title = run["outcome"] + " (" + run["unit"] + ")"
    w, h = max(right+380, 50+len(title)*20), 160 + len(groups)*100
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="sans-serif" fill="#21374B">',
           f'<rect width="{w}" height="{h}" fill="#FFFFFF"/>']

    def text(x, y, label, size=14, attr=""):
        out.append(f'<text x="{x}" y="{y}" font-size="{size}" {attr}>{escape(str(label))}</text>')

    text(26, 36, title, 23, 'font-weight="bold"')
    text(26, 64, "Individual observations and group means", 15)
    text(right+25, 64, "Mean  /  sample size", 15)
    ticks = [low] if low == high else [low+(high-low)*k/4 for k in range(5)]
    def xcoord(v):
        return left + (235 if low == high else 470*(v-low)/(high-low))
    for tick in ticks:
        x = xcoord(tick)
        out.append(f'<path d="M{x} 86 V{h-51}" stroke="#D7E0E5"/>')
        text(x, h-25, format(tick, ".5g"), 13, 'text-anchor="middle"')
    for index, group in enumerate(groups):
        y = 110 + 100*index
        text(26, y-7, group["label"], 15, 'font-weight="bold"')
        for offset, stage in enumerate(STAGES):
            g = run[stage]["groups"][index]
            cy, ink = y+offset*31+15, ("#076C9E", "#B84E1E")[offset]
            text(26, cy+5, stage.capitalize(), 14, f'fill="{ink}"')
            for key in g["ids"]:
                out.append(f'<circle cx="{xcoord(values[key])}" cy="{cy}" r="5" fill="{ink}" opacity=".54">'
                           f'<title>{escape(key)} | {values[key]}</title></circle>')
            x = xcoord(g["mean"])
            out.append(f'<path id="{stage}-{index}" d="M{x} {cy-10} v20" stroke="{ink}" stroke-width="4"/>')
            text(right+25, cy+5, f"{g['mean']:.12g}  /  n = {g['n']}", 14, f'fill="{ink}"')
    return "\n".join(out+["</svg>", ""])


def permitted(case):
    contract = case.get("output_contract", {})
    if not isinstance(contract, dict) or not contract.get("allowed_files"):
        return None
    names = contract["allowed_files"]
    require(isinstance(names, list) and all(isinstance(n, str) and n for n in names),
            "Supply allowed_files as a list of names")
    return {name.removeprefix("/app/output/") for name in names} | {"result.json"}


def report(run):
    lines = [primary_report(run) if "primary" in run else "# Prespecified analysis\n",
             "## Source reconciliation", "", "| Source | File | Unique IDs | Mirrors |",
             "|---|---|---:|---:|"]
    if run["analysis_mode"] == "exploratory":
        lines[0] = "# Exploratory screen\n\nThese comparisons generate hypotheses. They were selected from the observed table."
    for name, source in run["tables"].items():
        lines.append(f'| {name} | {source["file"]} | {source["count"]} | {len(source["mirrors"])} |')
    lines += ["", "| Source | SHA-256 |", "|---|---|"]
    lines += [f"| {file} | {digest} |" for file, digest in run["inputs"].items()]
    lines += ["", "## Row quality", "", "| Ledger | Rows flagged |", "|---|---:|"]
    lines += [f"| {name} | {count} |" for name, count in run["quality"].items()]
    lines += ["", "Flags retain the observations. Missing and invalid cells remain separate. "
              "Duplicate groups describe identical records. Outlier flags use Tukey fences and modified Z scores."]
    if run["analyses"]:
        lines += ["", "## Analyses", "",
                  "Each analysis uses its own complete records from the quality-screened join. "
                  "Differences use first minus second. Paired estimates use matched subjects. "
                  "Marginal means may include subjects with just one observed condition.",
                  "", "| Analysis | Method | N | Excluded source rows | Two-sided or omnibus p |",
                  "|---|---|---:|---:|---:|"]
    for name, result in run["analyses"].items():
        p = format(result["p_value"], ".8g") if "p_value" in result else "See estimates"
        lines.append(f'| {name} | {result["method"]} | {result["n"]} | {result["excluded_rows"]} | {p} |')

    def flatten(value, path=""):
        if isinstance(value, dict):
            for k, v in value.items():
                if k not in ("source_keys", "member_keys", "analysis_id", "warnings", "axes"):
                    yield from flatten(v, f"{path} / {k}" if path else k)
        elif isinstance(value, list):
            if all(not isinstance(v, (dict, list)) for v in value):
                yield path, ", ".join(format(v, ".9g") if isinstance(v, float) else str(v) for v in value)
            else:
                for i, v in enumerate(value, 1):
                    yield from flatten(v, f"{path} / {i}")
        else:
            yield path, "undefined" if value is None else format(value, ".9g") if isinstance(value, float) else str(value)

    def cell(value):
        return value.replace("|", r"\|").replace("\n", " ").replace("\r", " ")

    for name, result in run["analyses"].items():
        lines += ["", "### " + name, "", "| Statistic | Estimate |", "|---|---:|"]
        lines.extend(f"| {cell(k)} | {cell(v)} |" for k, v in flatten(result))
    if run["warnings"]:
        lines += ["", "## Warnings", ""] + ["- " + note for note in run["warnings"]]
    lines += ["", "Intervals cover 95% under the stated model. Rank tests compare distributions. "
              "Holm adjustment applies within each omnibus family. Regression uses HC3 standard errors. "
              "The refit excludes observations with Cook's distance above 4/n only for sensitivity. "
              "Row independence cannot be verified from a table alone. Significance does not establish a practical "
              "benefit or causality. A nonsignificant result cannot prove equivalence. A mean interval is not an "
              "individual range. Rank tests assess stochastic ordering and need shape assumptions for median shifts."]
    return "\n".join(lines)+"\n"


def reproduce(plan):
    folder = Path(__file__).resolve().parent
    names = ("publish.py", "roster.py", "confirm.py", "contrasts.py", "inference.py", "source_tools.py",
             "quality.py", "independent.py")
    if (folder/"workflow.py").is_file():
        names += ("workflow.py",)
    sources = {name: (folder/name).read_text(encoding="utf-8") for name in names}
    return """import sys; sys.dont_write_bytecode = True
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

SOURCES = """ + repr(sources) + """
DESIGN = """ + repr(plan) + """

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
    cli = argparse.ArgumentParser(description="Rebuild this design in a fresh destination")
    cli.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
    cli.add_argument("-o", "--output", dest="o", type=Path, default=Path("reproduced"))
    args = cli.parse_args()
    with replay_scratch() as temp:
        root = Path(temp)
        for name, text in SOURCES.items():
            (root/name).write_bytes(text.encode())
        work = root/"work"
        work.mkdir()
        (work/"study.json").write_bytes(json.dumps(DESIGN, ensure_ascii=False).encode())
        for tool in ("publish.py", "confirm.py"):
            status = subprocess.run([sys.executable, "-B", root/tool, "-i", args.i,
                                     "-o", args.o, "-w", work]).returncode
            if status:
                return status
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def figures(plan, analyses):
    targets = {aid: f"plot-{aid}.svg" for aid in analyses}
    seen = set()
    for spec in plan.get("plots", []):
        aid = spec["analysis_id"]
        require(aid in targets and aid not in seen, "Plot requires a distinct, declared analysis_id")
        seen.add(aid)
        name = spec.get("file", targets[aid])
        require(isinstance(name, str) and name.endswith(".svg") and Path(name).name == name and
                "/" not in name and "\\" not in name and ":" not in name and name not in FILES,
                "Use a unique SVG basename")
        targets[aid] = name
    require(len(set(n.casefold() for n in targets.values())) == len(targets), "Repeated plot name")
    return targets


def artifacts(plan, run, rows, dropped, per_analysis, plots, queries):
    evidence = {"metrics.json": run, "study.json": plan, "analysis.md": report(run),
                "reproduce.py": reproduce(plan)}
    flagged = set(run.get("flagged", []))
    other = [dict(id=k, reason="outlier", detail=plan["outcome"], stage="sensitivity") for k in sorted(flagged)]
    if "primary" in run:
        members = [dict(r, outlier=int(r["id"] in flagged)) for r in rows]
        evidence["comparison.svg"] = chart(run, rows)
        evidence["cohort.csv"] = table("id group value outlier", members)
    else:
        evidence["cohort.csv"] = table("id", [dict(id=key) for key in rows])
    selected = []
    for aid, points in plots.items():
        evidence[run["figures"][aid]] = inference.plot(run["analyses"][aid], points)
        for member, x, y, keys in points:
            selected.append(dict(analysis_id=aid, member=member, source_keys=json.dumps(keys, ensure_ascii=False, allow_nan=False),
                                 x=x, y=y))
    if not plots and "primary" in run:
        selected = [dict(analysis_id=stage, member=r["id"], source_keys=json.dumps([r["id"]], allow_nan=False),
                         x=r["group"], y=r["value"]) for stage in STAGES for r in rows
                    if stage == "primary" or r["id"] not in flagged]
    evidence["members.csv"] = table("analysis_id member source_keys x y", selected)
    evidence["exclusions.json"] = dict(primary=dropped, sensitivity=other, analyses=per_analysis)
    evidence["exclusions.csv"] = table("id reason detail stage", dropped+other+[
        r for exclusions in per_analysis.values() for r in exclusions])
    for name, (header, records) in queries.items():
        buf = io.StringIO(newline="")
        csv.writer(buf, lineterminator="\n").writerows([header, *records])
        evidence[run["query_files"][name]] = buf.getvalue()
    for aid, points in plots.items():
        evidence["figures/"+aid+".svg"] = evidence[run["figures"][aid]]
    if not plots and "comparison.svg" in evidence:
        evidence["figures/comparison.svg"] = evidence["comparison.svg"]
    evidence["posthoc.csv"] = quality.posthoc(run["analyses"])
    evidence["report.md"] = evidence["analysis.md"]
    evidence["analysis_evidence.json"] = run
    evidence["assumptions.json"] = dict(row_independence="unverified_from_table_alone",
                                        analyses={k: q.get("assumptions", {}) for k, q in run["analyses"].items()})
    return evidence


def compute(args, case, plan, baseline, verify=False):
    """Re-read original tables and run each analysis from its own eligible records."""
    milestone(args, baseline, plan, 1, "intake", baseline, verify)
    tables, history = roster.assemble(args.i, plan)
    queries = roster.query_tables(args.i, plan)
    milestone(args, baseline, plan, 2, "linked", history, verify)
    linked = roster.population(tables, plan)
    primary = roster.primary_plan(plan)
    rows, dropped = roster.select(tables, plan, linked) if primary else (list(linked[0]), linked[1])
    milestone(args, baseline, plan, 3, "selection", dict(cohort=rows, excluded=dropped), verify)
    allowed = permitted(case)
    if not verify and (allowed is None or "exclusions.csv" in allowed):
        save(args.o/"exclusions.csv", table("id reason detail stage", dropped))
    require(rows, "No eligible observations. Review exclusions and linkage")
    run = {}
    if primary:
        levels = plan.get("levels") or sorted({r["group"] for r in rows})
        factor = plan.get("fence", 1.5)
        run = summarize(rows, levels, factor)
        run.update(unit=plan["unit"], outcome=plan["outcome"], fence=factor)
    quality_files, roles, counts = quality.quality(tables, linked, plan)
    mode = plan.get("analysis_mode", "prespecified")
    require(mode in ("exploratory", "prespecified"), "Unknown analysis mode")
    calculated = plan
    if mode == "exploratory" and not plan.get("analyses"):
        calculated = dict(plan, analyses=quality.screen(linked[0], roles))
        quality_files, roles, counts = quality.quality(tables, linked, calculated)
    analyses, exclusions, plots, notes = inference.run(calculated, linked)
    if mode == "exploratory":
        notes.append("Exploratory screen with Holm adjustment. Validate hypotheses in independent data.")
    if not analyses and not primary:
        notes.append("No estimable contrasts. The availability plot shows nonmissing fields by eligible record.")
    if plan.get("source_note"):
        notes.append(plan["source_note"])
    run.update(column_roles=roles, quality=counts, analysis_mode=mode, questions=calculated.get("analyses", []))
    run.update(case_id=case["case_id"], inputs=baseline, tables=history, considered=len(rows)+len(dropped),
               excluded=len(dropped), analyses=analyses, warnings=notes, figures=figures(plan, analyses),
               query_files={key: "query-"+key+".csv" for key in queries})
    milestone(args, baseline, plan, 4, "estimates", run, verify)
    items = artifacts(plan, run, rows, dropped, exclusions, plots, queries)
    items.update(quality_files)
    if not analyses and not primary:
        # Avoid assigning numeric scores to identifiers or nominal treatment codes.
        clean = {r.pop("member_key"): r for r in csv.DictReader(io.StringIO(items["cleaned.csv"]))}
        points = [(k, i, sum(v != "" for v in clean[k].values()), [k]) for i, k in enumerate(rows, 1)]
        items["figures/availability.svg"] = inference.plot(
            dict(analysis_id="availability", type="inventory", member_keys=rows, method="nonmissing fields",
                 axes=["Eligible row", "Available columns"]), points)
        items["members.csv"] = table("analysis_id member source_keys x y", [
            dict(analysis_id="availability", member=k, source_keys=json.dumps(keys, allow_nan=False), x=x, y=y)
            for k, x, y, keys in points])
    if allowed is not None:
        items = {k: v for k, v in items.items() if k in allowed}
    return run, items, tables, rows, dropped


def produce(args, case, plan, baseline):
    run, items, _, _, _ = compute(args, case, plan, baseline)
    for name, value in items.items():
        save(args.o/name, value)
    return result_for(case, plan, run)


def milestone(args, baseline, plan, step, name, payload, verify=False):
    """Freeze each stage once per source/design pair and compare every subsequent replay."""
    key = hashlib.sha256(encoded([baseline, plan])).hexdigest()
    group = args.w/"checkpoints"/key
    file = group/f"{step}-{name}.json"
    raw = encoded(dict(stage=step, name=name, run=key, payload=payload))
    if not verify and not file.exists():
        group.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as f:
            f.write(raw)
    require(file.read_bytes() == raw, "Changed checkpoint " + name)


def main(build):
    cli = argparse.ArgumentParser(description="Analyze a linked cohort" if build else "Recompute a saved delivery")
    for opt, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        cli.add_argument(opt, alias, dest=opt[1:], type=Path, default=Path(default), help=default)
    cli.add_argument("--plan", type=Path, help="Analysis plan, default study.json in the work directory")
    args = cli.parse_args()
    args.i, args.w, args.o = dirs = [p.resolve() for p in (args.i, args.w, args.o)]
    require(len(set(dirs)) == 3 and not any(x in y.parents for x in dirs for y in dirs), "Use disjoint roots")
    args.o.mkdir(parents=True, exist_ok=True)
    case = read_json(args.i/"case.json")
    partial = dict.fromkeys(roster._contract(case))
    partial.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Awaiting independent checks"])
    allowed = permitted(case)
    audit_target = args.o if allowed is None or "delivery_check.json" in allowed else args.w
    final, audit = args.o/"result.json", audit_target/"delivery_check.json"
    try:
        if allowed is not None:
            require(all(p.relative_to(args.o).as_posix() in allowed for p in args.o.rglob("*") if p.is_file()),
                    "Unexpected files in restricted output")
        saved = None if build else final.read_bytes()
        old_check = None if build else read_json(audit)
        save(final, partial)
        save(audit, dict(ok=False, case_id=case["case_id"], reason="Checks pending"))
        baseline = roster.snapshot(args.i)
        (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))
        design = args.plan or args.w/"study.json"
        if args.plan and not design.is_file() and not design.is_absolute():
            design = args.w/design
        plan = read_json(design) if design.is_file() or args.plan else quality.default_study(args.i, case)
        if not plan.get("analyses") and not all(k in plan for k in ("group", "outcome", "unit")):
            plan.setdefault("analysis_mode", "exploratory")
        if build:
            saved = encoded(produce(args, case, plan, baseline))
        from confirm import inspect
        checked, names = inspect(args, case, plan, baseline)
        require(saved == encoded(checked), "Contract values differ from recomputed delivery")
        hashes = {f: hashlib.sha256((args.o/f).read_bytes()).hexdigest() for f in names}
        hashes["result.json"] = hashlib.sha256(saved).hexdigest()
        check = dict(case_id=case["case_id"], ok=True, artifacts=hashes, inputs=baseline,
                     checks=["membership", "exclusions", "statistics", "figure", "report", "contract"])
        require(build or old_check == check, "Delivery record changed")
        again = read_json(design) if design.is_file() else quality.default_study(args.i, case)
        if not again.get("analyses") and not all(k in again for k in ("group", "outcome", "unit")):
            again.setdefault("analysis_mode", "exploratory")
        require(roster.snapshot(args.i) == baseline and again == plan, "Sources changed")
        milestone(args, baseline, plan, 5, "delivery", check, verify=not build)
        save(audit, check)
        save(final, checked)
        require(final.read_bytes() == saved and read_json(audit) == check, "Incomplete write")
    except Exception as exc:
        reason = str(exc) or type(exc).__name__
        partial["uncertainty"] = [reason]
        save(final, partial)
        save(audit, dict(ok=False, case_id=case["case_id"], reason=reason))
        sys.exit(ascii(reason))


if __name__ == "__main__":
    sys.exit(roster.cli(lambda: main(True), rewrite=True))
