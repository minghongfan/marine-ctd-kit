import sys; sys.dont_write_bytecode = True
"""CLI entrypoint for the cruise-multi-flow 5-stage marine biogeochemistry workflow."""

import argparse
import csv
import io
import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import (
    ContractValidationError,
    discover_attachments,
    discover_resources_yaml,
    evaluate_output_contract,
    finalize_contract_outputs,
    get_contract_mode,
    load_case_context,
)
from core.flow_stats import run_stage3_dual_track_stats
from core.ingest_join import (
    JoinCardinalityError,
    TableData,
    clean_and_audit_table,
    discover_candidate_joins,
    execute_join_plan,
    infer_column_types,
    list_sqlite_tables,
    load_source_table,
    read_delimited_table,
    read_json_table,
    read_sqlite_table,
)
from core.io_safety import (
    PathSafetyError,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    ensure_no_symlink,
    load_json_file,
    read_text_multi_encoding,
    safe_resolve_within,
)
from core.report_hydrate import (
    HydrationError,
    emit_reproduce_script,
    generate_stage4_figures,
    hydrate_report,
    run_independent_audit,
)


def _inspect_load_all_tables(attachments: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, TableData], List[Dict[str, Any]], List[str]]:
    """Load discovered attachments read-only for schema and cardinality inspection."""
    tables = {}
    sources_meta = []
    warnings = []

    for att in attachments:
        p = Path(att["path"])
        ext = att["ext"]
        try:
            if ext in (".sqlite", ".db", ".sqlite3"):
                sq_tables = list_sqlite_tables(p)
                if not sq_tables:
                    warnings.append("SQLite attachment has no user tables: %s" % att["relative_path"])
                for tbl in sq_tables:
                    alias = tbl if tbl not in tables else ("%s__%s" % (att["name"], tbl))
                    td = read_sqlite_table(p, tbl, alias=alias)
                    tables[alias] = td
                    sources_meta.append({
                        "name": alias,
                        "type": "sqlite",
                        "path": att["relative_path"],
                        "table": tbl,
                        "rows": len(td.rows),
                        "columns": td.columns,
                    })
            elif ext == ".json":
                td = read_json_table(p, alias=att["name"])
                alias = td.name
                tables[alias] = td
                sources_meta.append({
                    "name": alias,
                    "type": "json",
                    "path": att["relative_path"],
                    "rows": len(td.rows),
                    "columns": td.columns,
                })
            else:
                td = read_delimited_table(p, alias=att["name"])
                alias = td.name
                tables[alias] = td
                sources_meta.append({
                    "name": alias,
                    "type": td.source_type,
                    "path": att["relative_path"],
                    "encoding": td.encoding,
                    "rows": len(td.rows),
                    "columns": td.columns,
                })
        except Exception as exc:
            warnings.append("Skipping unreadable attachment %s: %s" % (att["relative_path"], exc))
    return tables, sources_meta, warnings


def _pick_starter_spec(
    case_ctx: Dict[str, Any],
    sources_meta: Sequence[Dict[str, Any]],
    tables: Dict[str, TableData],
    candidates: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build a pre-filled flow.starter.json with safe candidate joins and analysis columns."""
    safe_cands = [c for c in candidates if c.get("safe", False) and c.get("matched_keys", 0) > 0]

    # Pick base table with the most rows among tables participating in safe joins (or overall).
    ordered_names = sorted(tables.keys(), key=lambda n: (-len(tables[n].rows), n))
    base_table = ordered_names[0] if ordered_names else None
    join_plan = []
    if base_table and safe_cands:
        # Simulate progressive left-side key multiplicity when chaining joins so expected_cardinality is exact.
        joined_set = {base_table}
        remaining = set(tables.keys()) - joined_set
        progress = True
        while remaining and progress:
            progress = False
            # Prefer candidates directly involving base_table first, then any joined table.
            ordered_cands = sorted(
                safe_cands,
                key=lambda c: (
                    0 if base_table in (c["left_table"], c["right_table"]) else 1,
                    c["left_table"],
                    c["right_table"],
                ),
            )
            for cand in ordered_cands:
                lt, rt = cand["left_table"], cand["right_table"]
                if lt in joined_set and rt in remaining:
                    right_mult = cand["right_max_multiplicity"]
                    # Left side is already at least as granular as base_table; check base multiplicity on key if present.
                    keys = list(cand["keys"])
                    base_tbl = tables[base_table]
                    if all(k in base_tbl.columns for k in keys):
                        from core.ingest_join import analyze_join_cardinality
                        eff = analyze_join_cardinality(base_tbl, tables[rt], keys)
                        exp_card = eff["observed_cardinality"]
                    else:
                        exp_card = cand["observed_cardinality"] if right_mult <= 1 else "1:m"
                    if exp_card == "m:m":
                        continue
                    join_plan.append({
                        "left": base_table if not join_plan else "previous",
                        "right": rt,
                        "on": keys,
                        "how": "left",
                        "expected_cardinality": exp_card,
                    })
                    joined_set.add(rt)
                    remaining.remove(rt)
                    progress = True
                    break
                elif rt in joined_set and lt in remaining:
                    keys = list(cand["keys"])
                    base_tbl = tables[base_table]
                    if all(k in base_tbl.columns for k in keys):
                        from core.ingest_join import analyze_join_cardinality
                        eff = analyze_join_cardinality(base_tbl, tables[lt], keys)
                        exp_card = eff["observed_cardinality"]
                    else:
                        exp_card = {"1:m": "m:1", "m:1": "1:m"}.get(
                            cand["observed_cardinality"], cand["observed_cardinality"]
                        )
                    if exp_card == "m:m":
                        continue
                    join_plan.append({
                        "left": base_table if not join_plan else "previous",
                        "right": lt,
                        "on": keys,
                        "how": "left",
                        "expected_cardinality": exp_card,
                    })
                    joined_set.add(lt)
                    remaining.remove(lt)
                    progress = True
                    break

    # Infer starter group, outcome, and predictors from base/all tables.
    all_cols = []
    all_rows_sample = []
    if base_table:
        all_cols = list(tables[base_table].columns)
        all_rows_sample = list(tables[base_table].rows)
        for step in join_plan:
            rt = tables[step["right"]]
            for c in rt.columns:
                if c not in all_cols:
                    all_cols.append(c)

    num_cols, cat_cols = infer_column_types(all_cols, all_rows_sample, ("", "na", "null", "-999"))
    # Include numeric columns from secondary tables if not sampled on base.
    for tname, td in sorted(tables.items()):
        if tname == base_table:
            continue
        tnum, tcat = infer_column_types(td.columns, td.rows, ("", "na", "null", "-999"))
        for c in tnum:
            if c not in num_cols:
                num_cols.append(c)
        for c in tcat:
            if c not in cat_cols and c not in num_cols:
                cat_cols.append(c)

    group_col = ""
    for c in cat_cols:
        if not c.lower().endswith("_id") and c.lower() not in ("id", "row_id"):
            group_col = c
            break
    if not group_col and cat_cols:
        group_col = cat_cols[0]

    outcome_col = num_cols[0] if num_cols else ""
    predictors = [num_cols[1]] if len(num_cols) >= 2 else (num_cols[:1] if num_cols else [])
    corr_pairs = []
    if len(num_cols) >= 2:
        corr_pairs.append([num_cols[1], num_cols[0]])
    if len(num_cols) >= 3:
        corr_pairs.append([num_cols[2], num_cols[0]])

    return {
        "schema_version": "1.0",
        "case_id": case_ctx.get("case_id"),
        "base_table": base_table,
        "sources": [
            {
                k: v for k, v in s.items()
                if k in ("name", "type", "path", "table", "delimiter")
            }
            for s in sources_meta
        ],
        "joins": join_plan,
        "cleaning": {
            "numeric_columns": num_cols,
            "categorical_columns": cat_cols,
            "extra_sentinels": [],
        },
        "analysis": {
            "group_column": group_col,
            "outcome_column": outcome_col,
            "regression_predictors": predictors,
            "two_group_pair": None,
            "correlation_pairs": corr_pairs,
        },
    }


def _render_flow_digest_md(
    case_ctx: Dict[str, Any],
    resources_info: Dict[str, Any],
    sources_meta: Sequence[Dict[str, Any]],
    candidates: Sequence[Dict[str, Any]],
    contract_mode: str,
    warnings: Sequence[str],
) -> str:
    lines = [
        "# Cruise Multi-Flow Inspection Digest",
        "",
        "- **Case ID**: `%s`" % (case_ctx.get("case_id") or "unspecified"),
        "- **Output Contract Mode**: `%s`" % contract_mode,
        "- **Resources YAML Found**: %d path(s) (backend: `%s`)"
        % (len(resources_info.get("found_paths", [])), resources_info.get("yaml_backend", "none")),
        "",
        "## Discovered Tables & Sources",
        "",
        "| Name | Type | Path | Rows | Columns |",
        "|---|---|---|---:|---|",
    ]
    for s in sources_meta:
        cols_preview = ", ".join(s["columns"][:8]) + (" ..." if len(s["columns"]) > 8 else "")
        lines.append(
            "| `%s` | `%s` | `%s` | %d | %s |"
            % (s["name"], s["type"], s["path"], s["rows"], cols_preview)
        )

    lines.extend([
        "",
        "## Candidate Join Cardinality Audit",
        "",
        "| Left | Right | Key(s) | Observed Cardinality | Matched Keys | Status |",
        "|---|---|---|---|---:|---|",
    ])
    for c in candidates:
        lines.append(
            "| `%s` | `%s` | `%s` | `%s` | %d | %s |"
            % (
                c["left_table"],
                c["right_table"],
                ",".join(c["keys"]),
                c["observed_cardinality"],
                c["matched_keys"],
                c.get("alert", "OK"),
            )
        )

    if not candidates:
        lines.append("| _none_ | _none_ | _none_ | _none_ | 0 | Single-table or no shared key |")

    lines.extend([
        "",
        "## Checked `resources.yaml` Locations",
        "",
    ])
    for p in resources_info.get("checked_paths", []):
        marker = "FOUND" if p in set(resources_info.get("found_paths", [])) else "absent"
        lines.append("- `[%s]` `%s`" % (marker, p))

    if warnings:
        lines.extend(["", "## Advisories", ""])
        for w in warnings:
            lines.append("- %s" % w)
    lines.append("")
    return "\n".join(lines)


def cmd_inspect(args: argparse.Namespace) -> int:
    """Read-only Phase 0 inspection: always exits 0, writes flow_digest.md and flow.starter.json."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink(work_dir)

    extra_dirs = [Path(p) for p in (args.extra_env_dir or [])]
    case_ctx = load_case_context(input_dir)
    resources_info = discover_resources_yaml(input_dir, work_dir, extra_dirs=extra_dirs)
    attachments = discover_attachments(input_dir)
    tables, sources_meta, load_warnings = _inspect_load_all_tables(attachments)
    candidates = discover_candidate_joins(tables)

    warnings = list(case_ctx.get("warnings", [])) + list(load_warnings)
    unsafe_joins = [c for c in candidates if not c.get("safe", True)]
    for uj in unsafe_joins:
        warnings.append(
            "Unsafe m:m join detected between %s and %s on %s (left_max=%d, right_max=%d)."
            % (
                uj["left_table"],
                uj["right_table"],
                uj["keys"],
                uj["left_max_multiplicity"],
                uj["right_max_multiplicity"],
            )
        )

    contract_mode = get_contract_mode(case_ctx.get("output_contract"))
    starter_spec = _pick_starter_spec(case_ctx, sources_meta, tables, candidates)
    digest_md = _render_flow_digest_md(
        case_ctx, resources_info, sources_meta, candidates, contract_mode, warnings
    )

    digest_path = atomic_write_text(work_dir / "flow_digest.md", digest_md)
    starter_path = atomic_write_json(work_dir / "flow.starter.json", starter_spec)

    summary = {
        "status": "inspected",
        "case_id": case_ctx.get("case_id"),
        "output_contract_mode": contract_mode,
        "resources_checked": len(resources_info["checked_paths"]),
        "resources_found": resources_info["found_paths"],
        "tables_discovered": len(tables),
        "candidate_joins": len(candidates),
        "unsafe_mm_alerts": len(unsafe_joins),
        "flow_digest": str(digest_path),
        "starter_spec": str(starter_path),
        "warnings": warnings,
    }
    atomic_write_json(work_dir / "inspect_summary.json", summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _mirror_artifacts_to_output(artifacts_dir: Path, output_dir: Path) -> List[str]:
    """Atomically mirror open-mode workflow artifacts into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink(output_dir)
    mirrored = []
    root = artifacts_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
        dirnames.sort()
        for fn in sorted(filenames):
            src = Path(dirpath) / fn
            if os.path.islink(str(src)):
                continue
            rel = src.resolve().relative_to(root).as_posix()
            dst = safe_resolve_within(output_dir, rel, allow_missing=True)
            atomic_write_bytes(dst, src.read_bytes())
            mirrored.append(rel)
    return mirrored


def cmd_run(args: argparse.Namespace) -> int:
    """Execute full 5-stage pipeline (Intake/Join -> Clean -> Stats -> Figures -> Hydrate)."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    spec_path = Path(args.spec)

    ensure_no_symlink(input_dir)
    ensure_no_symlink(spec_path)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink(work_dir)
    ensure_no_symlink(output_dir)

    artifacts_dir = work_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    case_ctx = load_case_context(input_dir)
    spec = load_json_file(spec_path)
    if not isinstance(spec, dict):
        raise ValueError("Workflow spec must be a JSON object: %s" % spec_path)

    warnings = list(case_ctx.get("warnings", []))

    # Stage 1: Load multi-source tables and execute strict cardinality-guarded join plan.
    tables = {}
    for src in spec.get("sources", []):
        td = load_source_table(src, input_dir)
        tables[td.name] = td

    joined, join_audit = execute_join_plan(
        tables,
        spec.get("joins", []),
        base_table=spec.get("base_table"),
    )
    atomic_write_json(artifacts_dir / "join_audit.json", join_audit)

    # Stage 2: Transparent cleaning + 4 quality ledgers.
    clean_cfg = spec.get("cleaning", {})
    cleaning_summary = clean_and_audit_table(
        joined,
        artifacts_dir,
        numeric_columns=clean_cfg.get("numeric_columns"),
        categorical_columns=clean_cfg.get("categorical_columns"),
        extra_sentinels=clean_cfg.get("extra_sentinels"),
    )

    # Reload cleaned.csv and row_quality.csv as single source of truth for Stages 3-5.
    cleaned_text, _ = read_text_multi_encoding(artifacts_dir / "cleaned.csv")
    cleaned_rows = list(csv.DictReader(io.StringIO(cleaned_text)))
    quality_text, _ = read_text_multi_encoding(artifacts_dir / "row_quality.csv")
    quality_rows = list(csv.DictReader(io.StringIO(quality_text)))

    # Stage 3: Dual-track statistics + metrics_registry.json.
    analysis_spec = spec.get("analysis", {})
    stats_summary, metrics_registry = run_stage3_dual_track_stats(
        cleaned_rows=cleaned_rows,
        quality_rows=quality_rows,
        analysis_spec=analysis_spec,
        cleaning_summary=cleaning_summary,
        join_audit=join_audit,
        out_dir=artifacts_dir,
    )

    # Stage 4: Publication Okabe-Ito SVG/PNG figures with embedded data_hash.
    fig_manifest, fig_warnings = generate_stage4_figures(
        cleaned_rows=cleaned_rows,
        stats_summary=stats_summary,
        cleaned_data_hash=cleaning_summary["cleaned_csv_sha256"],
        out_dir=artifacts_dir,
    )
    warnings.extend(fig_warnings)

    # Stage 5: Programmatic {{metric_key}} report hydration + reproduce.py.
    template_text = None
    if args.report_template:
        tpl_path = Path(args.report_template)
        ensure_no_symlink(tpl_path)
        template_text, _ = read_text_multi_encoding(tpl_path)

    report_path, hydration_manifest = hydrate_report(
        metrics_registry=metrics_registry,
        out_dir=artifacts_dir,
        template_text=template_text,
    )
    repro_path = emit_reproduce_script(
        skill_root=SKILL_ROOT,
        input_dir=input_dir,
        spec_path=spec_path,
        work_dir=work_dir,
        output_dir=output_dir,
        artifacts_dir=artifacts_dir,
    )

    # Evaluate output contract: open mode mirrors artifacts; strict mode keeps output_dir clean for finalize.
    oc = case_ctx.get("output_contract", {})
    contract_mode = get_contract_mode(oc)
    mirrored_files = []
    if contract_mode == "open":
        mirrored_files = _mirror_artifacts_to_output(artifacts_dir, output_dir)
    else:
        warnings.append(
            "Strict output_contract detected; workflow artifacts staged in work/artifacts/ only. "
            "Run `audit` then `finalize --finalize-values <contract_values.json>` to populate output_dir."
        )

    contract_check = evaluate_output_contract(output_dir, oc)
    run_status = "completed" if contract_mode == "open" else "staged_for_finalize"

    run_summary = {
        "status": run_status,
        "case_id": case_ctx.get("case_id") or spec.get("case_id"),
        "contract_valid": bool(contract_check["contract_valid"]),
        "output_contract": oc,
        "output_contract_check": contract_check,
        "cleaned_data_sha256": cleaning_summary["cleaned_csv_sha256"],
        "stages": {
            "stage1_join_rows": join_audit["final_rows"],
            "stage2_cleaned_rows": cleaning_summary["row_count"],
            "stage3_metrics_count": metrics_registry["metric_count"],
            "stage4_svg_count": len(fig_manifest["svg_files"]),
            "stage4_png_count": len(fig_manifest["png_files"]),
            "stage5_hydrated_placeholders": hydration_manifest["hydrated_count"],
        },
        "paths": {
            "artifacts_dir": str(artifacts_dir.resolve()),
            "report_md": str(report_path.resolve()),
            "reproduce_py": str(repro_path.resolve()),
        },
        "mirrored_open_files": mirrored_files,
        "warnings": warnings,
    }
    if contract_mode == "open":
        open_artifacts = sorted(set(mirrored_files + ["result.json"]))
        open_result_payload = {
            "schema_version": "1.0",
            "case_id": run_summary["case_id"],
            "status": "completed",
            "contract_valid": bool(contract_check["contract_valid"]),
            "summary": (
                "Completed 5-stage workflow (%d deliverable(s); cleaned_rows=%d, metrics=%d, svg=%d)."
                % (
                    len(open_artifacts),
                    cleaning_summary["row_count"],
                    metrics_registry["metric_count"],
                    len(fig_manifest["svg_files"]),
                )
            ),
            "output_contract_check": contract_check,
            "artifacts": open_artifacts,
            "deliverables": open_artifacts,
            "cleaned_data_sha256": cleaning_summary["cleaned_csv_sha256"],
            "stages": run_summary["stages"],
            "warnings": warnings,
        }
        atomic_write_json(safe_resolve_within(output_dir, "result.json", allow_missing=True), open_result_payload)
        if "result.json" not in mirrored_files:
            mirrored_files.append("result.json")
            run_summary["mirrored_open_files"] = sorted(set(mirrored_files))
    atomic_write_json(work_dir / "run_summary.json", run_summary)
    print(json.dumps(run_summary, indent=2, sort_keys=True))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    """Run independent 5-stage verification audit."""
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir) if args.output_dir else None
    report = run_independent_audit(work_dir=work_dir, output_dir=output_dir)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("passed", False) else 1


def cmd_finalize(args: argparse.Namespace) -> int:
    """Validate audit & contract values and atomically converge final outputs."""
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    input_dir = Path(args.input_dir) if args.input_dir else None
    fv_path = Path(args.finalize_values) if args.finalize_values else None

    result = finalize_contract_outputs(
        work_dir=work_dir,
        output_dir=output_dir,
        finalize_values_path=fv_path,
        input_dir=input_dir,
        require_audit=not bool(args.skip_audit_check),
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cruise_flow.py",
        description=(
            "cruise-multi-flow: 5-stage marine biogeochemistry, CTD hydrography, "
            "and deep-sea observation scientific workflow CLI."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only discovery of inputs, resources, and join cardinalities.")
    p_ins.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, and data files.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working directory for flow_digest.md and flow.starter.json.")
    p_ins.add_argument("--extra-env-dir", action="append", default=[], help="Optional extra directory to scan for resources.yaml.")
    p_ins.set_defaults(func=cmd_inspect)

    p_run = sub.add_parser("run", help="Execute Stages 1-5 (intake/join, cleaning, dual-track stats, figures, hydration).")
    p_run.add_argument("--input-dir", default="/input", help="Input directory containing data files and case.json.")
    p_run.add_argument("--spec", required=True, help="Path to workflow specification JSON (e.g., flow.starter.json).")
    p_run.add_argument("--work-dir", default="/app/work", help="Working directory for staged artifacts.")
    p_run.add_argument("--output-dir", default="/app/output", help="Output directory (mirrored in open mode; converged via finalize in strict mode).")
    p_run.add_argument("--report-template", default=None, help="Optional custom Markdown report template using {{metric_key}} placeholders.")
    p_run.set_defaults(func=cmd_run)

    p_aud = sub.add_parser("audit", help="Independently verify all 5 stages, figure hashes, placeholders, and zero report drift.")
    p_aud.add_argument("--work-dir", default="/app/work", help="Working directory containing artifacts/.")
    p_aud.add_argument("--output-dir", default=None, help="Optional output directory to record alongside audit results.")
    p_aud.set_defaults(func=cmd_audit)

    p_fin = sub.add_parser("finalize", help="Validate contract_values.json and atomically materialize final deliverables.")
    p_fin.add_argument("--input-dir", default="/input", help="Input directory containing case.json.")
    p_fin.add_argument("--work-dir", default="/app/work", help="Working directory containing audit_report.json and artifacts/.")
    p_fin.add_argument("--output-dir", default="/app/output", help="Destination output directory.")
    p_fin.add_argument("--finalize-values", default=None, help="Path to contract_values.json for strict output contract mapping.")
    p_fin.add_argument("--skip-audit-check", action="store_true", help="Diagnostic override only; omit during normal runs.")
    p_fin.set_defaults(func=cmd_finalize)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (JoinCardinalityError, ContractValidationError, HydrationError, PathSafetyError, ValueError, FileNotFoundError) as exc:
        err_payload = {
            "status": "error",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        sys.stderr.write(json.dumps(err_payload, indent=2, sort_keys=True) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
