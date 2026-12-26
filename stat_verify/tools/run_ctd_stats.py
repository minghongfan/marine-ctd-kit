import sys; sys.dont_write_bytecode = True
"""CLI entry point for ctd-stat-verify: inspect, run, and finalize subcommands."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import SKILL_NAME, __version__, runtime_capabilities
from core.io_sqlite import (
    atomic_write_json,
    atomic_write_text,
    discover_resources_yaml,
    ensure_safe_path,
    inspect_sqlite_schema,
    load_tabular_source,
)
from core.quality_ledgers import clean_and_build_ledgers
from core.report_contract import (
    apply_finalize_values,
    parse_output_contract,
    write_full_artifact_bundle,
)
from core.stat_methods import (
    apply_holm_family_adjustments,
    build_exploratory_screen_questions,
    execute_question_with_sensitivity,
)

DATA_EXTENSIONS = (".csv", ".tsv", ".json", ".sqlite", ".sqlite3", ".db")


def _load_case_json(input_dir: Path) -> Dict[str, Any]:
    cand = input_dir / "case.json"
    if cand.exists() and cand.is_file() and not cand.is_symlink():
        try:
            obj = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
        except Exception:
            return {"case_id": "invalid_case_json"}
    return {}


def _load_task_md(input_dir: Path) -> str:
    cand = input_dir / "task.md"
    if cand.exists() and cand.is_file() and not cand.is_symlink():
        try:
            return cand.read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _normalize_question_list(raw_questions: Any) -> List[Dict[str, Any]]:
    """Normalize embedded or explicit question specs (filling default id and aliasing test->method)."""
    normalized: List[Dict[str, Any]] = []
    if not isinstance(raw_questions, list):
        return normalized
    for idx, item in enumerate(raw_questions, start=1):
        if not isinstance(item, dict):
            continue
        q = dict(item)
        if not q.get("id"):
            q["id"] = "case_q%02d" % idx
        if not q.get("method") and q.get("test"):
            q["method"] = q["test"]
        if not q.get("title"):
            q["title"] = str(q["id"])
        normalized.append(q)
    return normalized


def _extract_embedded_case_plan(case_data: Dict[str, Any]) -> Dict[str, Any]:
    """Auto-compile an analysis plan embedded in case.json (analysis_plan / questions / derive / column_roles)."""
    if not isinstance(case_data, dict):
        return {}
    raw_ap = case_data.get("analysis_plan")
    plan: Dict[str, Any] = {}

    if isinstance(raw_ap, dict):
        for k in ("case_id", "source", "sqlite_table", "sql_query", "alpha"):
            if raw_ap.get(k) is not None:
                plan[k] = raw_ap[k]
        if isinstance(raw_ap.get("column_roles"), dict):
            plan["column_roles"] = dict(raw_ap["column_roles"])
        if isinstance(raw_ap.get("derive"), list):
            plan["derive"] = list(raw_ap["derive"])
        if isinstance(raw_ap.get("questions"), list):
            plan["questions"] = _normalize_question_list(raw_ap["questions"])
    elif isinstance(raw_ap, list):
        plan["questions"] = _normalize_question_list(raw_ap)

    # Top-level case.json plan blocks (merged if not already specified in analysis_plan)
    if isinstance(case_data.get("column_roles"), dict):
        merged_roles = dict(case_data["column_roles"])
        merged_roles.update(plan.get("column_roles") or {})
        plan["column_roles"] = merged_roles
    if isinstance(case_data.get("derive"), list):
        if not plan.get("derive"):
            plan["derive"] = list(case_data["derive"])
    if isinstance(case_data.get("questions"), list):
        if not plan.get("questions"):
            plan["questions"] = _normalize_question_list(case_data["questions"])
    for k in ("alpha", "sql_query", "sqlite_table"):
        if k not in plan and case_data.get(k) is not None:
            plan[k] = case_data[k]

    return plan


def _discover_data_attachments(input_dir: Path) -> List[Path]:
    found: List[Path] = []
    if not input_dir.exists() or not input_dir.is_dir():
        return found
    for p in sorted(input_dir.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name in ("case.json", "plan.json", "plan.starter.json", "resources.yaml"):
            continue
        if p.suffix.lower() in DATA_EXTENSIONS:
            found.append(p)
    return found


def _select_primary_source(
    input_dir: Path,
    case_data: Dict[str, Any],
    plan_data: Optional[Dict[str, Any]] = None,
    explicit_source: Optional[str] = None,
) -> Optional[Path]:
    if explicit_source:
        p = Path(explicit_source)
        if not p.is_absolute():
            cand = input_dir / p
            if cand.exists():
                return cand
        return p
    if plan_data and plan_data.get("source"):
        p = Path(str(plan_data["source"]))
        if not p.is_absolute():
            cand = input_dir / p
            if cand.exists():
                return cand
        return p
    for key in ("data_file", "dataset", "source", "input_file"):
        if case_data.get(key):
            p = Path(str(case_data[key]))
            if not p.is_absolute():
                cand = input_dir / p
                if cand.exists():
                    return cand
            if p.exists():
                return p
    attachments = _discover_data_attachments(input_dir)
    if attachments:
        # Prefer CSV/TSV over SQLite if both exist unless case specifies sqlite
        for ext in (".csv", ".tsv", ".sqlite", ".sqlite3", ".db", ".json"):
            for a in attachments:
                if a.suffix.lower() == ext:
                    return a
        return attachments[0]
    return None


def cmd_inspect(args: argparse.Namespace) -> int:
    """Read-only inspection of /input, attachments, and all 3 resources.yaml paths; ALWAYS exits 0."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    app_dir = Path(args.app_dir) if args.app_dir else None
    work_dir.mkdir(parents=True, exist_ok=True)

    case_data = _load_case_json(input_dir)
    task_md = _load_task_md(input_dir)
    contract = parse_output_contract(case_data)
    extra_res = [Path(p) for p in (args.extra_resources or [])]
    resources_info = discover_resources_yaml(
        input_dir=input_dir,
        app_dir=app_dir,
        extra_candidates=extra_res,
    )
    attachments = _discover_data_attachments(input_dir)

    profiles: List[Dict[str, Any]] = []
    starter_source: Optional[str] = None
    starter_roles: Dict[str, str] = {}
    starter_questions: List[Dict[str, Any]] = []
    starter_sqlite_table: Optional[str] = None

    for att in attachments:
        prof: Dict[str, Any] = {
            "path": str(att),
            "relative_path": str(att.relative_to(input_dir)) if input_dir in att.parents else att.name,
            "suffix": att.suffix.lower(),
            "size_bytes": att.stat().st_size,
        }
        try:
            if att.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
                schema = inspect_sqlite_schema(att, allowed_root=input_dir)
                prof["sqlite_schema"] = schema
                if schema["tables"]:
                    first_t = schema["tables"][0]["name"]
                    cols, rows, _ = load_tabular_source(att, sqlite_table=first_t, allowed_root=input_dir)
                    cleaned = clean_and_build_ledgers(cols, rows)
                    prof["preview_table"] = first_t
                    prof["n_rows"] = len(rows)
                    prof["columns"] = cols
                    prof["inferred_roles"] = cleaned["roles"]
                    prof["quality_counts"] = cleaned["summary"]["ledger_counts"]
                    if starter_source is None:
                        starter_source = str(att.resolve())
                        starter_sqlite_table = first_t
                        starter_roles = cleaned["roles"]
                        starter_questions = build_exploratory_screen_questions(cols, cleaned["typed_rows"], cleaned["roles"])
            else:
                cols, rows, _ = load_tabular_source(att, allowed_root=input_dir)
                cleaned = clean_and_build_ledgers(cols, rows)
                prof["n_rows"] = len(rows)
                prof["columns"] = cols
                prof["inferred_roles"] = cleaned["roles"]
                prof["quality_counts"] = cleaned["summary"]["ledger_counts"]
                if starter_source is None:
                    starter_source = str(att.resolve())
                    starter_roles = cleaned["roles"]
                    starter_questions = build_exploratory_screen_questions(cols, cleaned["typed_rows"], cleaned["roles"])
        except Exception as exc:
            prof["inspect_error"] = str(exc)
        profiles.append(prof)

    embedded_case_plan = _extract_embedded_case_plan(case_data)
    if embedded_case_plan.get("column_roles"):
        starter_roles = dict(starter_roles)
        starter_roles.update(embedded_case_plan["column_roles"])
    if embedded_case_plan.get("questions"):
        starter_questions = list(embedded_case_plan["questions"])

    starter_plan: Dict[str, Any] = {
        "case_id": str(case_data.get("case_id") or "ctd_case"),
        "source": embedded_case_plan.get("source") or starter_source,
        "sqlite_table": embedded_case_plan.get("sqlite_table") or starter_sqlite_table,
        "sql_query": embedded_case_plan.get("sql_query"),
        "alpha": float(embedded_case_plan.get("alpha", 0.05)),
        "column_roles": starter_roles,
        "derive": list(embedded_case_plan.get("derive") or []),
        "questions": starter_questions,
        "notes": "Pre-filled by ctd-stat-verify inspect. Review column_roles (e.g., integer-coded strata) and specify explicit questions before run.",
    }
    atomic_write_json(work_dir / "plan.starter.json", starter_plan, allowed_root=work_dir)

    digest_lines = [
        "# CTD Hydrography Inspection Digest (`ctd-stat-verify`)",
        "",
        "- **Case ID**: `%s`" % str(case_data.get("case_id") or "unspecified"),
        "- **Input Dir**: `%s`" % str(input_dir),
        "- **Output Contract Mode**: `%s`" % contract["mode"],
        "- **Allowed Output Files**: `%s`" % (", ".join(contract["allowed_files"]) if contract["allowed_files"] else "open (all artifacts allowed)"),
        "- **Required Result Keys**: `%s`" % (", ".join(contract["required_keys"]) if contract["required_keys"] else "standard"),
        "- **Runtime Capabilities**: `%s`" % json.dumps(runtime_capabilities()),
        "",
        "## Resources Discovery (`resources.yaml`)",
        "",
        "- **Checked paths**: %s" % ", ".join("`%s`" % p for p in resources_info["checked_paths"]),
        "- **Found files**: `%d`" % len(resources_info["found"]),
        "",
    ]
    for res_entry in resources_info["found"]:
        digest_lines.append("  - `%s` (parser: `%s`)" % (res_entry.get("path"), res_entry.get("parser")))
    digest_lines.append("")

    if task_md.strip():
        digest_lines.extend(["## Task Summary (`task.md`)", "", task_md.strip()[:1200], ""])

    digest_lines.extend(["## Data Attachments", ""])
    if not profiles:
        digest_lines.append("- No tabular or SQLite attachments discovered in `%s`." % str(input_dir))
    for prof in profiles:
        digest_lines.append("### `%s` (%s bytes)" % (prof["relative_path"], prof["size_bytes"]))
        if "inspect_error" in prof:
            digest_lines.append("- Inspection warning: %s" % prof["inspect_error"])
            continue
        if "sqlite_schema" in prof:
            for tbl in prof["sqlite_schema"]["tables"]:
                digest_lines.append("- SQLite table `%s`: %d rows, columns: %s" % (
                    tbl["name"],
                    tbl["row_count"],
                    ", ".join("`%s`" % c["name"] for c in tbl["columns"]),
                ))
        digest_lines.append("- Rows: `%s` | Columns: %s" % (
            prof.get("n_rows"),
            ", ".join("`%s` (%s)" % (c, prof.get("inferred_roles", {}).get(c, "?")) for c in prof.get("columns", [])),
        ))
        qc = prof.get("quality_counts") or {}
        digest_lines.append(
            "- Quality preview: missing=%s, invalid_numeric=%s, duplicate_rows=%s, outlier_flags=%s"
            % (
                qc.get("missing", 0),
                qc.get("invalid_numeric", 0),
                qc.get("exact_duplicate_group_rows", 0),
                qc.get("outlier_flags", 0),
            )
        )
        digest_lines.append("")

    atomic_write_text(work_dir / "ctd_digest.md", "\n".join(digest_lines), allowed_root=work_dir)
    print(
        json.dumps(
            {
                "status": "inspected",
                "digest": str((work_dir / "ctd_digest.md").resolve()),
                "starter_plan": str((work_dir / "plan.starter.json").resolve()),
                "attachments_found": len(profiles),
                "resources_yaml_found": len(resources_info["found"]),
                "output_contract_mode": contract["mode"],
            },
            indent=2,
        )
    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Execute full cleaning, statistical suite, SVG generation, report, reproduce.py, and Harbor contract."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Validate output_dir is not a symlink
    ensure_safe_path(output_dir)
    ensure_safe_path(work_dir)

    case_data = _load_case_json(input_dir)
    plan_data: Dict[str, Any] = {}
    plan_source_kind = "none"
    if args.plan:
        plan_path = ensure_safe_path(Path(args.plan))
        plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
        plan_source_kind = "explicit_plan_file"
    else:
        default_plan = work_dir / "plan.json"
        if default_plan.exists() and not default_plan.is_symlink():
            plan_data = json.loads(default_plan.read_text(encoding="utf-8"))
            plan_source_kind = "work_plan_json"
        else:
            embedded = _extract_embedded_case_plan(case_data)
            if embedded:
                plan_data = embedded
                plan_source_kind = "case_json_embedded"

    if not case_data.get("case_id") and plan_data.get("case_id"):
        case_data["case_id"] = plan_data["case_id"]

    src_path = _select_primary_source(
        input_dir=input_dir,
        case_data=case_data,
        plan_data=plan_data,
        explicit_source=args.source,
    )
    if src_path is None:
        print(json.dumps({"status": "error", "error": "No input dataset found."}), file=sys.stderr)
        return 2

    raw_cols, raw_rows, source_meta = load_tabular_source(
        src_path,
        sql_query=args.sql_query or plan_data.get("sql_query"),
        sqlite_table=args.sqlite_table or plan_data.get("sqlite_table"),
    )

    cleaned = clean_and_build_ledgers(
        raw_columns=raw_cols,
        raw_rows=raw_rows,
        column_roles=plan_data.get("column_roles"),
        derive_specs=plan_data.get("derive"),
    )

    alpha = float(plan_data.get("alpha", args.alpha))
    questions = list(plan_data.get("questions") or [])
    exploratory_screen = False
    warnings: List[str] = []

    if not questions:
        exploratory_screen = True
        questions = build_exploratory_screen_questions(
            cleaned["columns"], cleaned["typed_rows"], cleaned["roles"]
        )
        warnings.append(
            "No explicit analysis plan questions provided; executed disclosed exploratory screen (%d questions)."
            % len(questions)
        )

    use_scipy = not bool(args.force_stdlib)
    q_results: List[Dict[str, Any]] = []
    for q in questions:
        qres = execute_question_with_sensitivity(
            qspec=q,
            typed_rows=cleaned["typed_rows"],
            roles=cleaned["roles"],
            duplicate_extra_indices=cleaned["duplicate_extra_indices"],
            outlier_row_indices=cleaned["outlier_row_indices"],
            alpha=alpha,
            use_scipy=use_scipy,
        )
        q_results.append(qres)
        for w in qres.get("warnings") or []:
            warnings.append("[%s] %s" % (qres.get("id", "q"), w))

    apply_holm_family_adjustments(q_results, alpha=alpha)
    if plan_source_kind == "case_json_embedded" and not exploratory_screen:
        warnings.append("Auto-compiled analysis plan from embedded case.json specification (%d questions)." % len(questions))

    lc = cleaned["summary"]["ledger_counts"]
    if lc["missing"] > 0:
        warnings.append("Retained %d missing cell(s) as blank without zero-filling." % lc["missing"])
    if lc["invalid_numeric"] > 0:
        warnings.append("Logged %d invalid numeric string(s) in row_quality.csv and coerced to blank." % lc["invalid_numeric"])
    if lc["exact_duplicate_groups"] > 0:
        warnings.append("Retained %d exact duplicate group(s) by default; inspect duplicate_sensitivity." % lc["exact_duplicate_groups"])
    if lc["outlier_flags"] > 0:
        warnings.append("Flagged and retained %d outlier cell(s) via Tukey 1.5xIQR / Modified-Z |M|>3.5." % lc["outlier_flags"])

    executed_plan = {
        "case_id": str(case_data.get("case_id") or "ctd_case"),
        "source": str(src_path.resolve()),
        "sql_query": args.sql_query or plan_data.get("sql_query"),
        "sqlite_table": args.sqlite_table or plan_data.get("sqlite_table"),
        "alpha": alpha,
        "column_roles": plan_data.get("column_roles") or {},
        "derive": plan_data.get("derive") or [],
        "questions": questions,
        "exploratory_screen": exploratory_screen,
    }
    atomic_write_json(work_dir / "executed_plan.json", executed_plan, allowed_root=work_dir)

    result_obj = write_full_artifact_bundle(
        skill_root=SKILL_ROOT,
        case_data=case_data,
        source_meta=source_meta,
        raw_columns=raw_cols,
        raw_rows=raw_rows,
        cleaned_bundle=cleaned,
        question_results=q_results,
        plan_payload=executed_plan,
        exploratory_screen=exploratory_screen,
        output_dir=output_dir,
        work_dir=work_dir,
        warnings=warnings,
        input_dir=input_dir,
    )

    if args.finalize_values:
        ok, finalized, msg = apply_finalize_values(
            output_dir=output_dir,
            case_data=case_data,
            values_path=Path(args.finalize_values),
            input_dir=input_dir,
        )
        if not ok:
            print(json.dumps({"status": "finalize_rejected", "error": msg}, indent=2), file=sys.stderr)
            return 2
        result_obj = finalized

    print(
        json.dumps(
            {
                "status": result_obj["status"],
                "case_id": result_obj["case_id"],
                "output_contract_check": result_obj["output_contract_check"],
                "n_questions": result_obj["n_questions"],
                "n_figures": result_obj["n_figures"],
                "n_warnings": len(result_obj.get("warnings") or []),
            },
            indent=2,
        )
    )
    return 0


def cmd_finalize(args: argparse.Namespace) -> int:
    """Overlay arbitrary JSON values onto result.json while enforcing case_id & mandatory keys."""
    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    case_data = _load_case_json(input_dir)
    ok, merged, msg = apply_finalize_values(
        output_dir=output_dir,
        case_data=case_data,
        values_path=Path(args.finalize_values) if args.finalize_values else None,
        input_dir=input_dir,
    )
    if not ok:
        print(json.dumps({"status": "finalize_rejected", "error": msg}, indent=2), file=sys.stderr)
        return 2
    occ = merged.get("output_contract_check") or {}
    needs_mapping = bool(occ.get("needs_agent_mapping")) or (not bool(merged.get("contract_valid", occ.get("contract_valid", True))))
    out_summary: Dict[str, Any] = {
        "status": merged.get("status"),
        "case_id": merged.get("case_id"),
        "contract_valid": bool(merged.get("contract_valid", occ.get("contract_valid", False))),
        "output_contract_check": occ,
        "message": msg,
    }
    if needs_mapping and not bool(getattr(args, "best_effort", False)):
        missing_keys = list(occ.get("missing_required_keys") or [])
        out_summary["action_required"] = (
            "OPEN_CONTRACT_MAPPING_REQUIRED: derive missing contract keys %s from computed evidence "
            "into /app/work/contract_values.json and re-run finalize --finalize-values /app/work/contract_values.json"
            % json.dumps(missing_keys)
        )
        print(json.dumps(out_summary, indent=2))
        return 2
    print(json.dumps(out_summary, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_ctd_stats.py",
        description="ctd-stat-verify: marine biogeochemistry and CTD hydrography statistical verification CLI.",
    )
    parser.add_argument("--version", action="version", version="%s %s" % (SKILL_NAME, __version__))
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only inspection of /input, attachments, and resources.yaml (always exits 0).")
    p_ins.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, and datasets.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Work directory for ctd_digest.md and plan.starter.json.")
    p_ins.add_argument("--app-dir", default="/app", help="Application root directory for environment/resources.yaml discovery.")
    p_ins.add_argument("--extra-resources", action="append", default=[], help="Additional resources.yaml candidate paths.")
    p_ins.set_defaults(func=cmd_inspect)

    p_run = sub.add_parser("run", help="Execute cleaning ledgers, statistical tests, SVGs, report.md, reproduce.py, and result.json.")
    p_run.add_argument("--input-dir", default="/input", help="Input directory.")
    p_run.add_argument("--work-dir", default="/app/work", help="Work directory.")
    p_run.add_argument("--output-dir", default="/app/output", help="Output directory.")
    p_run.add_argument("--plan", default=None, help="Path to plan.json.")
    p_run.add_argument("--source", default=None, help="Explicit data file path (CSV/TSV/JSON/SQLite).")
    p_run.add_argument("--sql-query", default=None, help="Read-only SELECT/WITH SQL query for SQLite sources.")
    p_run.add_argument("--sqlite-table", default=None, help="Table name for SQLite sources.")
    p_run.add_argument("--alpha", type=float, default=0.05, help="Significance threshold alpha (default 0.05).")
    p_run.add_argument("--force-stdlib", action="store_true", help="Force pure-stdlib math engine without SciPy.")
    p_run.add_argument("--finalize-values", default=None, help="Optional JSON file overlaying top-level keys onto result.json.")
    p_run.set_defaults(func=cmd_run)

    p_fin = sub.add_parser("finalize", help="Overlay custom contract values onto /app/output/result.json and validate contract.")
    p_fin.add_argument("--input-dir", default="/input", help="Input directory containing case.json.")
    p_fin.add_argument("--output-dir", default="/app/output", help="Output directory containing result.json.")
    p_fin.add_argument("--finalize-values", default=None, help="JSON file (flat or nested values dict) overlaying custom contract keys.")
    p_fin.add_argument("--best-effort", action="store_true", help="Exit 0 even if open-mode custom contract keys remain unmapped.")
    p_fin.set_defaults(func=cmd_finalize)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
