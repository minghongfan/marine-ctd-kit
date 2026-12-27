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
import re
import workflow
import evidence as audit_data
import figures_render
import source_tools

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
    if isinstance(value, bytes):
        return value
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    return value.replace("\r\n", "\n").replace("\r", "\n").encode()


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
        value = audit_data.lookup(run, item)
        require(value is not None, "Requested metric is undefined")
        return value
    name = workflow.filename(item)
    require(name in run.get("delivery_files", ()) or name == "delivery_check.json",
            "Unverified delivery path " + name)
    return item


def result_for(case, plan, run):
    bindings = plan.get("delivery", {})
    require(isinstance(bindings, dict) and check_fields(case, bindings), "Bind every contract field once")
    result = {k: resolve(v, run) for k, v in bindings.items()}
    result.update(case_id=case["case_id"], status="completed" if run["metrics_reconciled"] else "partial",
                  metrics_reconciled=run["metrics_reconciled"], reconciliation_checks=run["reconciliation_checks"],
                  uncertainty=list(run["uncertainty"]), warnings=run["warnings"])
    workflow.SUMMARY.update(cleaned_rows=run["cleaned_rows"], analyses={
        aid: {k: r.get(k) for k in ("status", "method", "n", "primary_statistic", "p_value")}
        for aid, r in run["analyses"].items()})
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
    return figures_render.comparison(run, rows)


def permitted(case):
    return workflow.restrict(case)[0]


def report(run, template=None):
    domain = "Catalyst cohort" if run["catalysis"] else "Research cohort"
    if template is not None:
        intro = audit_data.render_template(template, run)
    else:
        title = "Exploratory screen" if run["analysis_mode"] == "exploratory" else "Prespecified analysis"
        intro = f"# {domain} · {title}\n\n"
        if run["analysis_mode"] == "exploratory":
            intro += "Observed patterns generate hypotheses and require independent confirmation.\n"
        flow = " → ".join(map(str, run["funnel"]))
        intro += (f'**Sample flow / 样本漏斗**  {flow}\n\n'
                  f'{run["cleaned_rows"]} observations passed linkage and cleaning. '
                  'Each question uses its own eligible observations.')
        if "primary" in run:
            intro += "\n\n" + primary_report(run)
    lines = [intro, "", *audit_data.audit(run), ""]
    if run["analyses"]:
        lines.extend(audit_data.findings(run))
    if template is not None and "primary" in run:
        lines.extend([primary_report(run), ""])
    lines += ["", "### Source reconciliation", "", "| Source | File / table | Observations | Mirrors |",
             "|---|---|---:|---:|"]
    for name, source in run["tables"].items():
        locator = source["file"] + " " + (source.get("table") or source.get("sql") or "")
        lines.append(f'| {name} | {audit_data.cell(locator)} | {source["count"]} | {len(source["mirrors"])} |')
    lines += ["", "| Source | SHA-256 |", "|---|---|"]
    lines += [f"| {audit_data.cell(file)} | {digest} |" for file, digest in run["inputs"].items()]
    lines += ["", "## Row quality", "", "| Ledger | Rows flagged |", "|---|---:|"]
    lines += [f"| {name} | {count} |" for name, count in run["quality"].items()]
    lines += ["", "Flags alone do not remove observations. Missing and invalid cells remain separate. "
              "Duplicate groups describe identical records. Outlier flags use Tukey fences and modified Z scores."]
    if run["analyses"]:
        lines += ["", "## Analyses", "",
                  "Each analysis uses its own complete records from the quality-screened join. "
                  "Differences use first minus second. Paired estimates use matched subjects. "
                  "Marginal means may include subjects with just one observed condition.",
                  "", "| Analysis | Method | N | Excluded source rows | Primary estimate or statistic | Two-sided or omnibus p |",
                  "|---|---|---:|---:|---:|---:|"]
    for name, result in run["analyses"].items():
        p = format(result["p_value"], ".12g") if "p_value" in result else "—"
        label = result["primary_statistic_label"]
        value = audit_data.cell(result["primary_statistic"])
        if result["status"] == "not_estimable":
            value = "not_estimable — " + audit_data.cell(result["reason"])
        lines.append(f'| {name} | {result["method"]} | {result["n"]} | {result["excluded_rows"]} | {label} = {value} | {p} |')

    def flatten(value, path=""):
        if isinstance(value, dict):
            for k, v in value.items():
                if k not in ("source_keys", "member_keys", "analysis_id", "warnings", "cooks_d", "fitted_values",
                             "paired_values", "differences"):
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

    if run["analyses"]:
        lines.extend(["", "### Assumptions and effect sizes", "",
                      "When applicable, review Shapiro and Brown-Forsythe tests for group comparisons. "
                      "Check Breusch-Pagan, RESET-2, VIF and influence diagnostics for OLS. "
                      "Interpret the direction, effect and interval alongside the primary test."])
    for name, result in run["analyses"].items():
        lines += ["", "### " + name, ""]
        image = run["embedded_figures"].get(name)
        if image:
            caption = " · ".join(map(cell, [name, str(result["method"]), "N = " + str(result["n"]),
                      str(result["primary_statistic_label"]) + " = " + audit_data.format_value(result["primary_statistic"])]))
            lines.extend([f"![{name}](<{image}>)", "", caption, ""])
        lines.extend(["| Statistic | Estimate |", "|---|---:|"])
        lines.extend(f"| {cell(k)} | {cell(v)} |" for k, v in flatten(result))
    lines.extend(["", "### Figure inventory", ""])
    for key, path in run["embedded_figures"].items():
        if key not in run["analyses"]:
            lines.extend([f"![{key}](<{path}>)", ""])
        lines.append(f"- {cell(key)} — {cell(path)}")
    if run["warnings"]:
        lines += ["", "## Warnings", ""] + ["- " + note for note in run["warnings"]]
    lines += ["", "Intervals cover 95% under the stated model. Rank tests compare distributions. "
              "Holm adjustment applies within each omnibus family. Regression uses HC3 standard errors. "
              "The refit excludes observations with Cook's distance above 4/n only for sensitivity. "
              "Row independence cannot be verified from a table alone. Significance does not establish a practical "
              "benefit or causality. A nonsignificant result cannot prove equivalence. A mean interval is not an "
              "individual range. Rank tests assess stochastic ordering and need shape assumptions for median shifts."]
    return "\n".join(lines)+"\n"


def reproduce(plan, template=None, inputs=None, expected=None):
    folder = Path(__file__).resolve().parent
    names = ("publish.py", "roster.py", "confirm.py", "contrasts.py", "inference.py", "source_tools.py",
             "quality.py", "independent.py", "figures_render.py", "cleaning.py", "inventory.py", "evidence.py")
    if (folder/"workflow.py").is_file():
        names += ("workflow.py",)
    sources = {name: (folder/name).read_text(encoding="utf-8") for name in names}
    return """import sys; sys.dont_write_bytecode = True
import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

SOURCES = """ + repr(sources) + """
DESIGN = """ + repr(plan) + """
TEMPLATE = """ + repr(template) + """
TEMPLATE_SHA256 = """ + repr(audit_data.fingerprint(template)) + """
INPUTS = """ + repr(inputs) + """
EXPECTED = """ + repr(expected or {}) + """

import secrets, shutil
from contextlib import contextmanager

@contextmanager
def replay_scratch():
    folder = Path(tempfile.gettempdir()) / f"cat_{secrets.token_hex(6)}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)

def main():
    cli = argparse.ArgumentParser(description="Rebuild this design in a fresh destination")
    cli.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
    cli.add_argument("-o", "--output", dest="o", type=Path, default=Path("reproduced"))
    args = cli.parse_args()
    if INPUTS is not None:
        folder = args.i.resolve()
        if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (args.i, *args.i.absolute().parents)):
            return 2
        seen = {}
        for path in sorted(folder.rglob("*")):
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                return 2
            if path.is_file():
                seen[path.resolve().relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        if seen != INPUTS:
            print("Replay input SHA-256 mismatch", file=sys.stderr)
            return 2
    with replay_scratch() as temp:
        root = Path(temp)
        for name, text in SOURCES.items():
            (root/name).write_bytes(text.encode())
        work = root/"work"
        work.mkdir()
        (work/"study.json").write_bytes(json.dumps(DESIGN, ensure_ascii=False).encode())
        if TEMPLATE is not None:
            target = work/DESIGN["report_template"]
            if work.resolve() not in target.resolve().parents:
                raise ValueError("Invalid template path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(TEMPLATE.encode())
            if hashlib.sha256(target.read_bytes()).hexdigest() != TEMPLATE_SHA256:
                print("Replay template SHA-256 mismatch", file=sys.stderr)
                return 2
        for tool in ("publish.py", "confirm.py"):
            status = subprocess.run([sys.executable, "-B", root/tool, "-i", args.i,
                                     "-o", args.o, "-w", work]).returncode
            if status:
                return status
        for name, expected in EXPECTED.items():
            path = args.o/name
            if (args.o.resolve() not in path.resolve().parents or not path.is_file()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
                print("Replay artifact mismatch " + name, file=sys.stderr)
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def figures(plan, analyses):
    targets = {aid: f"plot-{aid}.svg" for aid, q in analyses.items() if q.get("status") != "not_estimable"}
    seen = set()
    for spec in plan.get("plots", []):
        aid = spec["analysis_id"]
        if aid in analyses and aid not in targets:
            continue
        require(aid in targets and aid not in seen, "Plot requires a distinct, declared analysis_id")
        seen.add(aid)
        name = spec.get("file", targets[aid])
        require(isinstance(name, str) and name.endswith((".svg", ".png")) and Path(name).name == name and
                "/" not in name and "\\" not in name and ":" not in name and name not in FILES,
                "Use a unique SVG or PNG basename")
        targets[aid] = name
    require(len(set(n.casefold() for n in targets.values())) == len(targets), "Repeated plot name")
    return targets


def requested_files(case, plan):
    allowed, required = workflow.restrict(case)
    names = set(required) | {n for n in (allowed or ()) if "*" not in n}
    for rule in workflow.rules(case).values():
        hint = workflow.declared_path(rule)
        if hint:
            names.add(workflow.filename(hint))

    def paths(item):
        if isinstance(item, (list, dict)):
            for value in (item.values() if isinstance(item, dict) else item):
                yield from paths(value)
        elif isinstance(item, str) and not item.startswith("$"):
            yield workflow.filename(item)
    names.update(paths(plan.get("delivery", {})))
    return {n for n in names if workflow.allows(allowed, n)}


def alias_of(name):
    path = Path(name)
    for extension, stems, options in workflow._ALIAS_GROUPS:
        if path.suffix.lower() == extension and path.stem.lower() in stems:
            return options[0]
    return None


def draw(case, run, rows, plots, requested):
    allowed = permitted(case)
    files, images = {}, {}
    primary = "primary" in run
    jobs = dict(plots)
    if primary:
        jobs[None] = rows
    if run["analysis_mode"] == "exploratory" and any("r" in r for r in run["analyses"].values()):
        jobs["correlation_heatmap"] = None
    for aid, points in jobs.items():
        key = aid or "comparison"
        for ext in (".svg", ".png"):
            names = [f"figures/{key}{ext}"]
            if aid in run["figures"] and run["figures"][aid].endswith(ext):
                names.append(run["figures"][aid])
            if aid is None or (not primary and aid == next(iter(plots), None)):
                names.append("comparison" + ext)
                names.extend(sorted(n for n in requested if alias_of(n) == "comparison"+ext))
            names.extend(sorted(n for n in requested if Path(n).name == key+ext))
            names = [n for n in dict.fromkeys(names) if workflow.allows(allowed, n)]
            if not names:
                continue
            png = ext == ".png"
            if png and not figures_render.available():
                warning = "Matplotlib unavailable. Use the traceable SVG figures."
                if warning not in run["warnings"]:
                    run["warnings"].append(warning)
                continue
            if aid is None:
                graphic = figures_render.comparison(run, rows, png)
            elif points is None:
                graphic = figures_render.heatmap(run["analyses"], png)
            else:
                result = run["analyses"].get(aid, run.get("availability"))
                graphic = figures_render.png(result, points) if png else inference.plot(result, points)
            if graphic is None:
                continue
            for name in names:
                require(name not in files or files[name] == graphic, "Conflicting figure " + name)
                files[name] = graphic
            images.setdefault(key, names[0])
    run["embedded_figures"] = images
    return files


def artifacts(case, plan, run, rows, dropped, per_analysis, plots, queries, quality_files, template):
    requested = requested_files(case, plan)
    evidence = {"metrics.json": run, "study.json": plan, "reproduce.py": None,
                **quality_files}
    flagged = set(run.get("flagged", []))
    other = [dict(id=k, reason="outlier", detail=plan["outcome"], stage="sensitivity") for k in sorted(flagged)]
    if "primary" in run and "cohort.csv" not in requested:
        members = [dict(r, outlier=int(r["id"] in flagged)) for r in rows]
        evidence["cohort.csv"] = table("id group value outlier", members)
    else:
        evidence["cohort.csv"] = evidence["cleaned.csv"]
    if not plots and "primary" not in run:
        clean = {r.pop("member_key"): r for r in csv.DictReader(io.StringIO(evidence["cleaned.csv"]))}
        points = [(k, i, sum(v != "" for v in clean[k].values()), [k]) for i, k in enumerate(rows, 1)]
        run["availability"] = dict(analysis_id="availability", type="inventory", member_keys=rows,
                                   source_keys=rows, n=len(rows), method="nonmissing fields",
                                   axes=["Eligible row", "Available columns"])
        plots = dict(availability=points)
    selected = []
    for aid, points in plots.items():
        for member, x, y, keys in points:
            selected.append(dict(analysis_id=aid, member=member, source_keys=json.dumps(keys, ensure_ascii=False,
                                 allow_nan=False), x=x, y=y))
    if not plots and "primary" in run:
        selected = [dict(analysis_id=stage, member=r["id"], source_keys=json.dumps([r["id"]], allow_nan=False),
                         x=r["group"], y=r["value"]) for stage in STAGES for r in rows
                    if stage == "primary" or r["id"] not in flagged]
    evidence["members.csv"] = table("analysis_id member source_keys x y", selected)
    ledger = run["cleaning_ledger"]
    evidence["exclusions.json"] = dict(primary=dropped, sensitivity=other, analyses=per_analysis,
                                       cleaning_ledger=ledger, funnel=run["funnel"])
    decisions = dropped+other+[r for exclusions in per_analysis.values() for r in exclusions]
    if plan.get("cleaning_steps"):
        decisions.extend(dict(id="", stage="cleaning_ledger", reason=e["step"],
                              detail=json.dumps(e, ensure_ascii=False, allow_nan=False)) for e in ledger)
    if not plan.get("cleaning_steps") and decisions:
        # Preserve the legacy exclusion count while carrying the join and QC audit.
        decisions[0] = dict(decisions[0], cleaning_ledger=json.dumps(ledger, ensure_ascii=False, allow_nan=False))
        evidence["exclusions.csv"] = table("id reason detail stage cleaning_ledger", decisions)
    else:
        evidence["exclusions.csv"] = table("id reason detail stage", decisions)
    for name, (header, records) in queries.items():
        buf = io.StringIO(newline="")
        csv.writer(buf, lineterminator="\n").writerows([header, *records])
        evidence[run["query_files"][name]] = buf.getvalue()
    evidence.update(draw(case, run, rows, plots, requested))
    evidence["posthoc.csv"] = quality.posthoc(run["analyses"])
    evidence["analysis_evidence.json"] = run
    evidence["assumptions.json"] = dict(row_independence="unverified_from_table_alone",
                                        analyses={k: q.get("assumptions", {}) for k, q in run["analyses"].items()})
    evidence["report.md"] = evidence["analysis.md"] = ""
    aliases = {name: alias_of(name) for name in sorted(requested) if name not in evidence and alias_of(name) in evidence}
    allowed = permitted(case)
    run["delivery_files"] = sorted(n for n in set(evidence) | set(aliases) if workflow.allows(allowed, n))
    require(len({n.casefold() for n in run["delivery_files"]}) == len(run["delivery_files"]),
            "Case-insensitive output name collision")
    evidence["report.md"] = evidence["analysis.md"] = report(run, template)
    items = {name: evidence[aliases.get(name, name)] for name in run["delivery_files"]}
    if "reproduce.py" in items:
        hashes = {name: hashlib.sha256(encoded(item)).hexdigest()
                  for name, item in items.items() if name != "reproduce.py"}
        items["reproduce.py"] = reproduce(plan, template, run["inputs"], hashes)
    return items


def compute(args, case, plan, baseline, verify=False):
    """Re-read original tables and run each analysis from its own eligible records."""
    template = audit_data.load_template(args.w, plan)
    args.template_hash = audit_data.fingerprint(template)
    milestone(args, baseline, plan, 1, "intake", dict(inputs=baseline, template_sha256=args.template_hash), verify)
    tables, history = roster.assemble(args.i, plan)
    queries = roster.query_tables(args.i, plan)
    milestone(args, baseline, plan, 2, "linked", history, verify)
    ledger = []
    linked = roster.population(tables, plan, ledger)
    primary = roster.primary_plan(plan)
    rows, dropped = roster.select(tables, plan, linked) if primary else (list(linked[0]), linked[1])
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
    milestone(args, baseline, plan, 3, "selection", dict(cohort=rows, excluded=dropped,
              cleaned_csv=quality_files["cleaned.csv"], cleaning_ledger=ledger, funnel=roster.funnel(ledger)), verify)
    analyses, exclusions, plots, notes = inference.run(calculated, linked)
    if mode == "exploratory":
        notes.append("Exploratory screen with Holm and Benjamini-Hochberg adjustments. Validate hypotheses in independent data.")
    if not analyses and not primary:
        notes.append("No estimable contrasts. The availability plot shows nonmissing fields by eligible record.")
    if any(q.get("f_p_value") == 0. for q in analyses.values()):
        notes.append("The overall F tail probability underflows double precision. A stored 0 is a numerical limit.")
    if plan.get("source_note"):
        notes.append(plan["source_note"])
    run.update(column_roles=roles, quality=counts, analysis_mode=mode, questions=calculated.get("analyses", []))
    run.update(case_id=case["case_id"], inputs=baseline, tables=history, considered=len(rows)+len(dropped),
               excluded=len(dropped), analyses=analyses, warnings=notes, figures=figures(plan, analyses),
               query_files={key: "query-"+key+".csv" for key in queries})
    columns = {name: detail["columns"] for name, detail in history.items()}
    units = {name: sorted({v for row in table.values() for col, v in row.items()
                           if col.strip().casefold() in ("unit", "units", "单位") and v})
             for name, table in tables.items()}
    domain = re.search(r"cataly|reactor|催化|反应器", " ".join([*baseline.keys(),
                       *(f for names in columns.values() for f in names),
                       (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))]), re.I)
    run.update(cleaning_ledger=ledger, funnel=roster.funnel(ledger), cleaned_rows=len(linked[0]),
               source_columns=columns, units=units, catalysis=bool(domain), template_sha256=args.template_hash)
    audit_data.reconcile(args.i, plan, run)
    items = artifacts(case, plan, run, rows, dropped, exclusions, plots, queries, quality_files, template)
    milestone(args, baseline, plan, 4, "estimates", run, verify)
    return run, items, tables, rows, dropped


def produce(args, case, plan, baseline):
    run, items, _, _, _ = compute(args, case, plan, baseline)
    for name, value in items.items():
        save(args.o/name, value)
    return result_for(case, plan, run)


def milestone(args, baseline, plan, step, name, payload, verify=False):
    """Freeze each stage once per source/design pair and compare every subsequent replay."""
    key = hashlib.sha256(encoded([baseline, plan, getattr(args, 'template_hash', None)])).hexdigest()
    group = args.w/"checkpoints"/key
    file = group/f"{step}-{name}.json"
    raw = encoded(dict(stage=step, name=name, run=key, payload=payload))
    if not verify and not file.exists():
        group.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as f:
            f.write(raw)
    require(file.read_bytes() == raw, "Changed checkpoint " + name)


def prepare_plan(args, design, case, build):
    plan = read_json(design) if design.is_file() or args.plan else quality.default_study(args.i, case)
    if not plan.get("analyses") and not all(k in plan for k in ("group", "outcome", "unit")):
        plan.setdefault("analysis_mode", "exploratory")
    binding = args.w/(".report-" + hashlib.sha256(encoded(plan)).hexdigest() + ".json")
    if args.report_template:
        path = args.report_template
        if not path.is_absolute() and not path.is_file():
            path = args.w/path
        require(".." not in path.parts and path.is_file() and not any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (path, *path.absolute().parents)), "Supply a regular report template")
        text = path.read_text(encoding="utf-8-sig")
        name = "templates/" + audit_data.fingerprint(text) + ".md"
        target = args.w/name
        if build and not target.exists():
            save(target, text)
        require(target.read_bytes() == encoded(text), "Locked report template changed")
        if build:
            save(binding, {"file": name})
        plan["report_template"] = name
    elif binding.is_file():
        plan["report_template"] = read_json(binding)["file"]
    return plan


def main(build):
    cli = argparse.ArgumentParser(description="Analyze a linked cohort" if build else "Recompute a saved delivery")
    for opt, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        cli.add_argument(opt, alias, dest=opt[1:], type=Path, default=Path(default), help=default)
    cli.add_argument("--plan", type=Path, help="Analysis plan, default study.json in the work directory")
    cli.add_argument("--report-template", type=Path, help="Copy a Markdown template into the locked study")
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
            require(all(workflow.allows(allowed, p.resolve().relative_to(args.o.resolve()).as_posix()) for p in args.o.rglob("*") if p.is_file()),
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
        plan = prepare_plan(args, design, case, build)
        if build:
            saved = encoded(produce(args, case, plan, baseline))
        from confirm import inspect
        checked, names = inspect(args, case, plan, baseline)
        require(saved == encoded(checked), "Contract values differ from recomputed delivery")
        hashes = {f: hashlib.sha256((args.o/f).read_bytes()).hexdigest() for f in names}
        hashes["result.json"] = hashlib.sha256(saved).hexdigest()
        check = dict(case_id=case["case_id"], ok=checked["metrics_reconciled"], artifacts=hashes, inputs=baseline,
                     report_template=plan.get("report_template"), template_sha256=args.template_hash,
                     checks=["membership", "exclusions", "statistics", "figure", "report", "contract"])
        require(build or old_check == check, "Delivery record changed")
        again = prepare_plan(args, design, case, False)
        require(roster.snapshot(args.i) == baseline and again == plan and
                audit_data.fingerprint(audit_data.load_template(args.w, again)) == args.template_hash, "Sources changed")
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
