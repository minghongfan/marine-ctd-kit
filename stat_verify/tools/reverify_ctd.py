import sys; sys.dont_write_bytecode = True
"""Independent raw-source recomputation and full output audit CLI for ctd-stat-verify."""

import argparse
import csv
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_sqlite import ensure_safe_path, load_tabular_source
from core.quality_ledgers import clean_and_build_ledgers
from core.report_contract import (
    build_descriptives_rows,
    build_posthoc_rows,
    generate_figures_for_questions,
    is_file_allowed_in_output,
    parse_output_contract,
)
from core.stat_methods import apply_holm_family_adjustments, execute_question_with_sensitivity


CLASSIC_BENCHMARK_PHRASES = (
    "concrete compressive strength",
    "iris setosa",
    "iris versicolor",
    "iris virginica",
    "boston housing",
    "wine quality dataset",
)


def _locate_artifact(rel_path: str, output_dir: Path, work_dir: Path) -> Optional[Path]:
    for base in (output_dir, work_dir / "artifacts", work_dir):
        cand = base / rel_path
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            return cand
    return None


def _read_csv_rows(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    with open(str(path), "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        cols = list(reader.fieldnames or [])
        rows = [{c: ("" if r.get(c) is None else str(r.get(c))) for c in cols} for r in reader]
    return cols, rows


def _floats_close(a: Any, b: Any, atol: float = 1e-5, rtol: float = 1e-4) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return abs(fa - fb) <= max(atol, rtol * max(abs(fa), abs(fb)))


def _extract_svg_hashes(svg_text: str) -> Tuple[Optional[str], Optional[str]]:
    attr_m = re.search(r'data-hash="([0-9a-fA-F]{64})"', svg_text)
    tag_m = re.search(r"<data_hash>([0-9a-fA-F]{64})</data_hash>", svg_text)
    return (attr_m.group(1) if attr_m else None), (tag_m.group(1) if tag_m else None)


def reverify_run(
    input_dir: Path,
    output_dir: Path,
    work_dir: Path,
    source_override: Optional[Path] = None,
    force_stdlib: bool = False,
) -> Dict[str, Any]:
    """Independently re-read raw source, recompute every statistic/CSV/SVG hash, and audit report.md."""
    checks: List[Dict[str, Any]] = []
    failures: List[str] = []

    def _record(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})
        if not passed:
            failures.append("%s: %s" % (name, detail))

    ev_path = _locate_artifact("analysis_evidence.json", output_dir, work_dir)
    if ev_path is None:
        _record("evidence_exists", False, "analysis_evidence.json not found in output or work/artifacts.")
        return {"status": "fail", "checks": checks, "failures": failures}
    evidence = json.loads(ev_path.read_text(encoding="utf-8"))
    _record("evidence_exists", True, "Loaded %s" % str(ev_path))

    plan = evidence.get("plan") or {}
    source_meta = evidence.get("source_meta") or {}
    src_path = source_override if source_override is not None else Path(str(plan.get("source") or source_meta.get("source_path") or ""))
    if not src_path.exists():
        _record("raw_source_exists", False, "Raw source missing: %s" % str(src_path))
        return {"status": "fail", "checks": checks, "failures": failures}

    raw_cols, raw_rows, _ = load_tabular_source(
        src_path,
        sql_query=plan.get("sql_query"),
        sqlite_table=plan.get("sqlite_table"),
    )
    _record("raw_source_reload", True, "Reloaded %d raw rows x %d cols from %s" % (len(raw_rows), len(raw_cols), str(src_path)))

    # 1. Verify raw_snapshot.csv
    raw_snap_path = _locate_artifact("raw_snapshot.csv", output_dir, work_dir)
    if raw_snap_path is None:
        _record("raw_snapshot_csv", False, "raw_snapshot.csv missing.")
    else:
        scols, srows = _read_csv_rows(raw_snap_path)
        ok_raw = (scols == raw_cols) and (srows == raw_rows)
        _record("raw_snapshot_csv", ok_raw, "Exact match=%s (%d rows)" % (ok_raw, len(srows)))

    # 2. Independent cleaning & quality ledgers recomputation
    cleaned = clean_and_build_ledgers(
        raw_columns=raw_cols,
        raw_rows=raw_rows,
        column_roles=plan.get("column_roles"),
        derive_specs=plan.get("derive"),
    )
    cleaned_path = _locate_artifact("cleaned.csv", output_dir, work_dir)
    if cleaned_path is None:
        _record("cleaned_csv", False, "cleaned.csv missing.")
    else:
        ccols, crows = _read_csv_rows(cleaned_path)
        row_count_ok = len(crows) == len(cleaned["cleaned_rows"])
        col_ok = ccols == cleaned["columns"]
        cell_mismatches = 0
        zero_fill_suspected = 0
        if row_count_ok and col_ok:
            for exp_r, act_r in zip(cleaned["cleaned_rows"], crows):
                for c in ccols:
                    ev = exp_r.get(c, "")
                    av = act_r.get(c, "")
                    if ev != av:
                        cell_mismatches += 1
                        if ev == "" and av in ("0", "0.0", "0.00"):
                            zero_fill_suspected += 1
        ok_clean = row_count_ok and col_ok and cell_mismatches == 0
        _record(
            "cleaned_csv_integrity",
            ok_clean,
            "row_count_ok=%s col_ok=%s cell_mismatches=%d zero_fill_suspected=%d"
            % (row_count_ok, col_ok, cell_mismatches, zero_fill_suspected),
        )

    # 3. Verify row_quality.csv (4 ledgers)
    rq_path = _locate_artifact("row_quality.csv", output_dir, work_dir)
    if rq_path is None:
        _record("row_quality_csv", False, "row_quality.csv missing.")
    else:
        _, rq_rows = _read_csv_rows(rq_path)
        exp_rq = [{k: str(v) for k, v in r.items()} for r in cleaned["ledger_rows"]]
        ok_rq = len(rq_rows) == len(exp_rq) and all(
            (r.get("row_index"), r.get("ledger"), r.get("column")) == (e.get("row_index"), e.get("ledger"), e.get("column"))
            for r, e in zip(rq_rows, exp_rq)
        )
        _record("row_quality_csv", ok_rq, "expected=%d actual=%d" % (len(exp_rq), len(rq_rows)))

    # 4. Recompute every statistical question independently
    alpha = float(plan.get("alpha", 0.05))
    use_scipy = not force_stdlib
    recomputed_qs = [
        execute_question_with_sensitivity(
            qspec=q,
            typed_rows=cleaned["typed_rows"],
            roles=cleaned["roles"],
            duplicate_extra_indices=cleaned["duplicate_extra_indices"],
            outlier_row_indices=cleaned["outlier_row_indices"],
            alpha=alpha,
            use_scipy=use_scipy,
        )
        for q in (plan.get("questions") or [])
    ]
    apply_holm_family_adjustments(recomputed_qs, alpha=alpha)
    recorded_qs = evidence.get("questions") or []
    stat_mismatches: List[str] = []
    if len(recomputed_qs) != len(recorded_qs):
        stat_mismatches.append("question count mismatch: expected %d got %d" % (len(recomputed_qs), len(recorded_qs)))
    else:
        for exp_q, rec_q in zip(recomputed_qs, recorded_qs):
            qid = exp_q.get("id")
            if exp_q.get("method") != rec_q.get("method"):
                stat_mismatches.append("%s method mismatch (%s vs %s)" % (qid, exp_q.get("method"), rec_q.get("method")))
            if not _floats_close(exp_q.get("p_value"), rec_q.get("p_value")):
                stat_mismatches.append("%s p_value mismatch (%s vs %s)" % (qid, exp_q.get("p_value"), rec_q.get("p_value")))
            if not _floats_close(exp_q.get("statistic"), rec_q.get("statistic")):
                stat_mismatches.append("%s statistic mismatch (%s vs %s)" % (qid, exp_q.get("statistic"), rec_q.get("statistic")))
            exp_eff = exp_q.get("effect_size") or {}
            rec_eff = rec_q.get("effect_size") or {}
            for ek, ev in exp_eff.items():
                if not _floats_close(ev, rec_eff.get(ek)):
                    stat_mismatches.append("%s effect %s mismatch (%s vs %s)" % (qid, ek, ev, rec_eff.get(ek)))
    _record(
        "statistical_recomputation",
        len(stat_mismatches) == 0,
        "Verified %d questions cleanly" % len(recomputed_qs) if not stat_mismatches else "; ".join(stat_mismatches),
    )

    # 5. Verify descriptives.csv and posthoc.csv
    desc_path = _locate_artifact("descriptives.csv", output_dir, work_dir)
    exp_desc = build_descriptives_rows(cleaned["typed_rows"], recomputed_qs)
    if desc_path is None:
        _record("descriptives_csv", False, "descriptives.csv missing.")
    else:
        _, act_desc = _read_csv_rows(desc_path)
        ok_desc = len(act_desc) == len(exp_desc) and all(
            _floats_close(a.get("mean") or None, e.get("mean") if e.get("mean") != "" else None)
            for a, e in zip(act_desc, exp_desc)
        )
        _record("descriptives_csv", ok_desc, "rows=%d (expected %d)" % (len(act_desc), len(exp_desc)))

    ph_path = _locate_artifact("posthoc.csv", output_dir, work_dir)
    exp_ph = build_posthoc_rows(recomputed_qs)
    if ph_path is None:
        _record("posthoc_csv", False, "posthoc.csv missing.")
    else:
        _, act_ph = _read_csv_rows(ph_path)
        ok_ph = len(act_ph) == len(exp_ph) and all(
            _floats_close(a.get("p_holm") or None, e.get("p_holm") if e.get("p_holm") != "" else None)
            for a, e in zip(act_ph, exp_ph)
        )
        _record("posthoc_csv", ok_ph, "rows=%d (expected %d)" % (len(act_ph), len(exp_ph)))

    # 6. Verify assumptions.json including explicit row_independence = unverified_from_table_alone
    assump_path = _locate_artifact("assumptions.json", output_dir, work_dir)
    if assump_path is None:
        _record("assumptions_json", False, "assumptions.json missing.")
    else:
        assump = json.loads(assump_path.read_text(encoding="utf-8"))
        top_ind = assump.get("row_independence") == "unverified_from_table_alone"
        by_q = assump.get("by_question") or {}
        per_q_ind = all(
            isinstance(v, dict) and v.get("row_independence") == "unverified_from_table_alone"
            for v in by_q.values()
        )
        _record(
            "assumptions_row_independence",
            top_ind and per_q_ind,
            "top_level=%s per_question=%s" % (top_ind, per_q_ind),
        )

    # 7. Verify SVG data_hash against both analysis_evidence.json and freshly recomputed SVG hashes
    recomp_figs = generate_figures_for_questions(cleaned["typed_rows"], recomputed_qs, cleaned["roles"])
    recomp_hash_map = {f["relative_path"]: f["data_hash"] for f in recomp_figs}
    fig_errors: List[str] = []
    for fmeta in evidence.get("figures") or []:
        rel = fmeta["relative_path"]
        ev_hash = fmeta.get("data_hash")
        f_path = _locate_artifact(rel, output_dir, work_dir)
        if f_path is None:
            fig_errors.append("Missing SVG file: %s" % rel)
            continue
        svg_txt = f_path.read_text(encoding="utf-8")
        attr_h, tag_h = _extract_svg_hashes(svg_txt)
        exp_h = recomp_hash_map.get(rel)
        if not (attr_h and tag_h and attr_h == tag_h == ev_hash == exp_h):
            fig_errors.append(
                "%s hash mismatch (attr=%s, tag=%s, evidence=%s, recomputed=%s)"
                % (rel, attr_h, tag_h, ev_hash, exp_h)
            )
    _record(
        "svg_data_hashes",
        len(fig_errors) == 0,
        "Verified %d SVG figure(s)" % len(recomp_figs) if not fig_errors else "; ".join(fig_errors),
    )

    # 8. Verify report.md numerical consistency and guardrails
    rep_path = _locate_artifact("report.md", output_dir, work_dir)
    if rep_path is None:
        _record("report_md", False, "report.md missing.")
    else:
        rep_txt = rep_path.read_text(encoding="utf-8")
        rep_low = rep_txt.lower()
        contaminated = [ph for ph in CLASSIC_BENCHMARK_PHRASES if ph in rep_low]
        report_mismatches: List[str] = []
        if contaminated:
            report_mismatches.append("Classic memorized dataset phrase detected: %s" % ", ".join(contaminated))
        if "unverified_from_table_alone" not in rep_txt:
            report_mismatches.append("Missing row_independence disclosure in report.md.")
        # Parse primary summary table rows strictly within Section 2 of report.md
        table_rows: Dict[str, str] = {}
        in_primary_section = False
        for line in rep_txt.splitlines():
            stripped = line.strip()
            if stripped.startswith("## 2. Primary Statistical Results"):
                in_primary_section = True
                continue
            if in_primary_section and stripped.startswith("## "):
                in_primary_section = False
                continue
            if in_primary_section:
                m = re.match(r"^\|\s*`([^`]+)`\s*\|[^|]+\|[^|]+\|[^|]+\|\s*([^|]+?)\s*\|", line)
                if m:
                    table_rows[m.group(1).strip()] = m.group(2).strip()
        for q in recomputed_qs:
            qid = str(q.get("id", ""))
            if qid not in table_rows:
                report_mismatches.append("Question '%s' missing from report.md primary summary table." % qid)
                continue
            rep_p_str = table_rows[qid]
            exp_p = q.get("p_value")
            if exp_p is None:
                if rep_p_str != "N/A":
                    report_mismatches.append("Question '%s' report p='%s' expected 'N/A'." % (qid, rep_p_str))
            else:
                try:
                    rep_p_val = float(rep_p_str)
                    if not _floats_close(rep_p_val, exp_p, atol=1e-4, rtol=1e-3):
                        report_mismatches.append(
                            "Question '%s' report p=%s differs from recomputed p=%.6g." % (qid, rep_p_str, exp_p)
                        )
                except ValueError:
                    report_mismatches.append("Question '%s' unparseable p-value '%s' in report.md." % (qid, rep_p_str))
        _record(
            "report_numerical_consistency",
            len(report_mismatches) == 0,
            "All %d report table rows verified" % len(recomputed_qs) if not report_mismatches else "; ".join(report_mismatches),
        )

    # 9. Verify Harbor output_contract compliance on output_dir
    case_path = input_dir / "case.json"
    case_data = json.loads(case_path.read_text(encoding="utf-8")) if case_path.exists() else {}
    contract = parse_output_contract(case_data)
    res_path = output_dir / "result.json"
    if not res_path.exists():
        _record("result_json_contract", False, "result.json missing in output_dir.")
    else:
        res_obj = json.loads(res_path.read_text(encoding="utf-8"))
        disallowed_files: List[str] = []
        if contract["mode"] == "strict_allowlist":
            for p in output_dir.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(output_dir).as_posix()
                    if not is_file_allowed_in_output(rel, contract):
                        disallowed_files.append(rel)
        contract_ok = len(disallowed_files) == 0
        if res_obj.get("status") not in ("completed", "partial", "failed"):
            contract_ok = False
            disallowed_files.append("invalid status enum value: %r" % (res_obj.get("status"),))
        if res_obj.get("status") == "completed":
            missing_req = [k for k in contract["required_keys"] if k not in res_obj or res_obj[k] is None]
            if missing_req and (contract["mode"] == "strict_allowlist" or res_obj.get("contract_valid") is True):
                contract_ok = False
                disallowed_files.append("missing required keys while claiming strict/valid completed: %s" % ",".join(missing_req))
        _record(
            "harbor_output_contract",
            contract_ok,
            "mode=%s ok=%s" % (contract["mode"], contract_ok) if contract_ok else "; ".join(disallowed_files),
        )

    return {
        "status": "pass" if not failures else "fail",
        "n_checks": len(checks),
        "n_passed": sum(1 for c in checks if c["passed"]),
        "n_failed": len(failures),
        "checks": checks,
        "failures": failures,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reverify_ctd.py",
        description="Independent raw-source recomputation and audit for ctd-stat-verify outputs.",
    )
    parser.add_argument("--input-dir", default="/input", help="Input directory containing case.json and raw data.")
    parser.add_argument("--output-dir", default="/app/output", help="Output directory containing result.json and artifacts.")
    parser.add_argument("--work-dir", default="/app/work", help="Work directory (also searched for strict-mode artifacts).")
    parser.add_argument("--source", default=None, help="Optional explicit raw source file override.")
    parser.add_argument("--force-stdlib", action="store_true", help="Recompute using pure-stdlib math engine only.")
    parser.add_argument("--report-json", default=None, help="Optional path to write verification summary JSON.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    summary = reverify_run(
        input_dir=Path(args.input_dir),
        output_dir=Path(args.output_dir),
        work_dir=Path(args.work_dir),
        source_override=Path(args.source) if args.source else None,
        force_stdlib=bool(args.force_stdlib),
    )
    out_text = json.dumps(summary, indent=2)
    print(out_text)
    if args.report_json:
        target = ensure_safe_path(Path(args.report_json))
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(str(target), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(out_text + "\n")
    return 0 if summary["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
