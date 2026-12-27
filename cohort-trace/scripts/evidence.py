"""Bind tables, numerical cross-checks and author-supplied prose to the same evidence."""
import json
import math
import re
import hashlib

import source_tools
import workflow
from roster import require


def lookup(run, path, group=None):
    parts = path.removeprefix("$").removeprefix(".").split(".")
    if parts[0] in ("metrics", "analysis_evidence"):
        parts.pop(0)
        if parts and parts[0] == "json":
            parts.pop(0)
    require(parts and all(parts), "Invalid metric path " + path)
    value = run
    while parts:
        key = parts.pop(0)
        if group is not None and key == "{group}":
            key = group
        if isinstance(value, list):
            require(key.isdecimal() and int(key) < len(value), "Invalid list index " + path)
            value = value[int(key)]
        else:
            require(isinstance(value, dict), "Invalid metric path " + path)
            # Literal qualified column names may themselves contain dots.
            while key not in value and parts:
                key += "." + parts.pop(0)
            require(key in value, "Unknown metric path " + path)
            value = value[key]
    return value


def sql_checks(src, plan, run):
    checks = plan.get("reconcile_checks", plan.get("sql_checks", []))
    require(isinstance(checks, list), "Use a list of SQLite checks")
    used = set()
    for spec in checks:
        require(isinstance(spec, dict), "Each SQL check must be an object")
        key, file = spec["id"], spec["file"]
        required = spec.get("required", True)
        require(isinstance(key, str) and key.strip() and key not in used and isinstance(required, bool),
                "Use distinct check IDs and boolean required flags")
        used.add(key)
        group_key = spec.get("group_column")
        compare = spec.get("compare") or {spec.get("column"): spec.get("target")}
        require(isinstance(compare, dict) and all(isinstance(k, str) and k and isinstance(v, str) and v
                for k, v in compare.items()), "Specify a SQL column and pipeline target for each check")
        for target in compare.values():
            require(target.split(".").count("{group}") == int(bool(group_key)), "Invalid {group} template")
        rel, abs_ = spec.get("rel_tol", 1e-9), spec.get("abs_tol", 1e-12)
        require(all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in (rel, abs_)),
                "Use finite nonnegative reconciliation tolerances")
        name = workflow.filename(file)
        path = (src/name).resolve()
        require(not any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                        for p in (src/name, *(src/name).parents)), "Linked reconciliation sources are not allowed")
        require(name == file and src.resolve() in path.parents and path.suffix.lower() in (".sqlite", ".db", ".sqlite3"),
                "Invalid SQLite reconciliation source")
        base = dict(id=key, kind="sql_group" if group_key else "sql", source=file, required=required,
                    sql=spec["sql"], rel_tol=rel, abs_tol=abs_)

        def record(target, column, label=None, error=None, sql=None, pipeline=None):
            delta = None
            status = "error"
            if error is None:
                delta = sql - pipeline
                if math.isfinite(delta):
                    status = "match" if math.isclose(sql, pipeline, rel_tol=rel, abs_tol=abs_) else "mismatch"
                else:
                    delta, error = None, "Nonfinite difference"
            path = target.replace("{group}", str(label)) if label is not None else target
            return dict(base, target=path, group=label, column=column, sql_value=sql, pipeline_value=pipeline,
                        difference=delta, status=status, affected=spec.get("affected", path),
                        error=error, next_step="No action" if status == "match" else
                        "Check snapshot, group labels, units, missing codes and filter conditions. Re-run the SELECT.")
        try:
            head, rows = source_tools.select_rows(path, sql=spec["sql"])
            require(not group_key or group_key in head, "GROUP BY label is missing")
            require(group_key or len(rows) == 1, "Expected a single aggregate row")
            grouped = {}
            for row in rows:
                item = dict(zip(head, row))
                label = str(item[group_key]) if group_key else None
                require(label not in grouped and (not group_key or item[group_key] is not None), "Duplicate or null group")
                grouped[label] = item
        except (OSError, ValueError, TypeError) as exc:
            for col, target in compare.items():
                yield record(target, col, error=str(exc))
            continue
        for col, target in compare.items():
            labels = set(grouped)
            if group_key:
                try:
                    expected = lookup(run, target.split(".{group}")[0])
                    require(isinstance(expected, dict) and expected, "No pipeline groups for check")
                    labels.update(expected)
                except (KeyError, ValueError) as exc:
                    yield record(target, col, error=str(exc))
                    continue
            for label in sorted(labels, key=str):
                left = right = error = None
                try:
                    require(label in grouped, "Missing SQL group " + str(label))
                    require(col in grouped[label], "Missing SQL column " + col)
                    value = grouped[label][col]
                    require(type(value) in (float, int) and math.isfinite(value), "Expected a numeric SQL result")
                    left = float(value)
                    value = lookup(run, target, label)
                    require(type(value) in (float, int) and math.isfinite(value), "Expected a numeric pipeline result")
                    right = float(value)
                except (KeyError, ValueError, TypeError, OverflowError) as exc:
                    error = str(exc)
                    if label not in grouped:
                        try:
                            value = lookup(run, target, label)
                            if type(value) in (float, int) and math.isfinite(value):
                                right = float(value)
                        except (TypeError, ValueError):
                            pass
                yield record(target, col, label, error, left, right)


def reconcile(src, plan, run):
    checks = [check for table in run["tables"].values() for check in table.get("mirror_checks", [])]
    checks.extend(sql_checks(src, plan, run))
    blocked = []
    for row in checks:
        if row["status"] != "match":
            message = (f'{row["id"]} {row["status"]} in {row["source"]} ({row["target"]}). '
                       f'Difference = {row["difference"]}. Affected = {row["affected"]}. '
                       f'{row.get("error") or ""} {row["next_step"]}')
            (blocked if row["required"] else run["warnings"]).append(message)
    run.update(reconciliation_checks=checks, metrics_reconciled=not blocked, uncertainty=blocked,
               reconciliation=dict(metrics_reconciled=not blocked, checks=checks))


def load_template(work, plan):
    if "report_template" not in plan:
        return None
    name = workflow.filename(plan["report_template"])
    require(name not in ("study.json", "delivery_check.json"), "Use a separate Markdown template")
    path = work/name
    require(name == plan["report_template"] and work.resolve() in path.resolve().parents and
            not any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (path, *path.parents))
            and path.is_file(), "Supply a regular workspace-relative report template")
    return path.read_text(encoding="utf-8-sig")


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest() if text is not None else None


def format_value(value, fmt=None):
    if fmt:
        require(type(value) in (int, float) and re.fullmatch(r"(?:\.\d{1,2})?[fFgGeE%]|d", fmt),
                "Invalid numeric template format")
        text = format(value, fmt)
        if value and float(text.rstrip("%")) == 0:
            return format(value, ".6g")
        return text
    if isinstance(value, float):
        return format(value, ".12g")
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def render_template(text, run):
    token = re.compile(r"\{\{([^{}:]+?)(?::([^{}:]+))?\}\}")
    require(not re.search(r"[{}]", token.sub("", text)), "Unclosed or stray template braces")
    def replace(match):
        value = lookup(run, match[1].strip())
        return format_value(value, match[2])
    return token.sub(replace, text)


def cell(value):
    return format_value(value).replace("|", r"\|").replace("\n", " ").replace("\r", " ")


def findings(run):
    """Present the quantity of interest before the full machine-readable estimates."""
    lines = ["", "## Findings", "",
             "| Question | Estimate and direction | 95% interval | Effect or fit | Primary p |",
             "|---|---|---|---|---:|"]
    for name, r in run["analyses"].items():
        if r["status"] == "not_estimable":
            lines.append(f'| {name} | Unavailable — {cell(r["reason"])} | — | — | — |')
            continue
        method = r["method"]
        if method == "describe":
            for group, info in r["groups"].items():
                ci = info.get("ci95")
                interval = " to ".join(map(format_value, ci)) if ci else "—"
                lines.append(f'| {name} | {cell(group)} mean = {cell(info["mean"])} '
                             f'(n = {info["n"]}) | {interval} | SD = {cell(info["sd"])} | — |')
            continue
        label = r["primary_statistic_label"]
        estimate = r["primary_statistic"]
        ci = r.get("ci95")
        if method == "ols":
            predictor = r["primary_predictor"]
            term = r["coefficients"][predictor]
            label, estimate, ci = "Slope of " + predictor, term["estimate"], term["ci95"]
        elif method == "mann_whitney":
            label, estimate = "Hodges-Lehmann shift", r["hodges_lehmann"]
        elif "risk_difference" in r:
            label, estimate, ci = "Risk difference", r["risk_difference"], r["risk_difference_ci95"]
        elif "difference" in r:
            label, estimate = "Mean difference", r["difference"]
            if method == "wilcoxon":
                ci = r["difference_summary"].get("ci95")
        direction = " (" + cell(r["contrast_direction"]) + ")" if r["contrast_direction"] else ""
        interval = " to ".join(map(format_value, ci)) if ci else "—"
        effects = [f"{k} = {cell(r[k])}" for k in ("hedges_g", "rank_biserial", "cohens_dz",
                   "matched_rank_biserial", "eta_squared", "epsilon_squared", "cramers_v", "r_squared", "rmse")
                   if k in r]
        effect = ", ".join(effects) if effects else "—"
        lines.append(f'| {name} · {method} | {cell(label)}{direction} = {cell(estimate)} | {interval} | '
                     f'{effect} | {cell(r["primary_p_value"])} |')
    lines.extend(["", "Each p value refers to the named test. A signed-rank test evaluates paired ranks. "
                  "Its descriptive mean change and interval summarize the observed differences."])
    return lines


def audit(run):
    funnel = " → ".join(map(str, run["funnel"]))
    lines = ["## Machine audit / 机器审计附录", "", "**Sample flow / 样本漏斗**  " + funnel, "",
             "| Step | Before | After | Removed IDs | Modified IDs | Rule and distribution summaries |",
             "|---|---:|---:|---|---|---|"]
    for entry in run["cleaning_ledger"]:
        details = {k: entry.get(k) for k in ("rule", "details", "before", "after")}
        lines.append("| " + " | ".join(cell(v) for v in (entry["step"], entry["before_n"], entry["after_n"],
                     entry["removed_ids"], entry["modified_ids"], details)) + " |")
    lines.extend(["", "### Cross-source reconciliation / 跨源对账", "",
                  "metrics_reconciled = " + cell(run["metrics_reconciled"]), "",
                  "| reconciliation_checks | Source | Target | SQL | Pipeline | Difference | Required | Status | Affected | Next step |",
                  "|---|---|---|---:|---:|---:|---|---|---|---|"])
    for row in run["reconciliation_checks"]:
        fields = [row[k] for k in ("id", "source", "target", "sql_value", "pipeline_value")]
        fields += [str(row["difference"]), row["required"], row["status"], row["affected"],
                   (row.get("error") or "") + " " + row["next_step"]]
        lines.append("| " + " | ".join(map(cell, fields)) + " |")
    lines.extend(["", *("- " + cell(msg) for msg in run["uncertainty"]), "",
                  "### Source columns and units", "", "| Source | Fields | Recorded units |",
                  "|---|---|---|"])
    for tag, fields in run["source_columns"].items():
        lines.append(f'| {cell(tag)} | {cell(", ".join(fields))} | {cell(run["units"].get(tag) or "—")} |')
    return lines
