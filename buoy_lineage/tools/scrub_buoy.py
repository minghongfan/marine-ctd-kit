import sys; sys.dont_write_bytecode = True
"""Command-line interface for buoy-table-scrub (Q01 marine telemetry scrubbing skill).

Subcommands:
  inspect   Read-only Harbor/local discovery; writes buoy_digest.md & scrub.starter.json.
  scrub     Deterministic marine table scrubbing into 4 CSV ledgers + reproduce.py.
  verify    Isolated double-run replay SHA-256 identity check & invariant audit.
  finalize  Atomic idempotent Harbor contract finalization via --finalize-values.
"""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.cell_lineage import (
    LEDGER_FILENAMES,
    SUPPORTED_DEDUP_POLICIES,
    run_scrub_pipeline,
    verify_scrub_outputs,
)
from core.contract import (
    discover_harbor_inputs,
    evaluate_output_contract,
    finalize_contract,
)
from core.encoding_sniff import PathSecurityError, atomic_write_text, ensure_safe_path


def _emit_json(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _load_optional_case(case_json_path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not case_json_path:
        return None
    p = Path(case_json_path)
    if not p.exists():
        return None
    safe_p = ensure_safe_path(p, must_exist=True, allow_dir=False)
    return json.loads(safe_p.read_text(encoding="utf-8"))


def _cmd_inspect(args: argparse.Namespace) -> int:
    try:
        result = discover_harbor_inputs(
            input_dir=args.input_dir,
            work_dir=args.work_dir,
            extra_resources_paths=args.resources_path,
        )
        _emit_json(result)
        return 0
    except Exception as exc:
        # Read-only inspect always exits 0 and surfaces diagnostics as advisories.
        _emit_json(
            {
                "status": "completed",
                "input_dir": args.input_dir,
                "work_dir": args.work_dir,
                "warnings": ["Inspection encountered an advisory condition: " + str(exc)],
            }
        )
        return 0


def _cmd_scrub(args: argparse.Namespace) -> int:
    spec = {}  # type: Dict[str, Any]
    if args.spec:
        safe_spec = ensure_safe_path(args.spec, must_exist=True, allow_dir=False)
        spec = json.loads(safe_spec.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError("--spec file must contain a JSON object.")

    source = args.source or spec.get("source_path")
    if not source:
        raise ValueError("Provide --source or define source_path inside --spec.")

    if args.table is not None:
        spec["table"] = args.table
    if args.delimiter is not None:
        spec["delimiter"] = args.delimiter
    if args.pk is not None:
        spec["primary_key"] = [c.strip() for c in args.pk.split(",") if c.strip()]
    if args.dedup_policy is not None:
        spec["dedup_policy"] = args.dedup_policy

    report = run_scrub_pipeline(
        source_path=source,
        out_dir=args.out_dir,
        spec=spec,
        allowed_input_root=args.allowed_input_root,
        allowed_output_root=args.allowed_output_root,
        emit_reproduce=True,
        run_double_check=(not args.no_double_check),
    )

    case_data = _load_optional_case(args.case_json)
    if case_data is not None:
        produced = list(LEDGER_FILENAMES) + ["reproduce.py", "scrub_report.json"]
        contract_eval = evaluate_output_contract(case_data, produced_files=produced)
        report["output_contract"] = contract_eval
        atomic_write_text(
            Path(args.out_dir) / "scrub_report.json",
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            allowed_root=args.allowed_output_root,
        )

    _emit_json(report)
    replay = report.get("double_run_replay")
    if replay is not None and not replay.get("zero_drift", False):
        return 1
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    result = verify_scrub_outputs(
        out_dir=args.out_dir,
        allowed_output_root=args.allowed_output_root,
    )
    case_data = _load_optional_case(args.case_json)
    contract_eval = None  # type: Optional[Dict[str, Any]]
    if case_data is not None:
        out_root = ensure_safe_path(
            args.out_dir, allowed_root=args.allowed_output_root, must_exist=True, allow_dir=True
        )
        produced = sorted(
            p.relative_to(out_root).as_posix()
            for p in out_root.rglob("*")
            if p.is_file() and not p.name.startswith(".tmp_") and p.name != "verify_report.json"
        )
        contract_eval = evaluate_output_contract(case_data, produced_files=produced)
        result["output_contract"] = contract_eval

    if args.report_out:
        atomic_write_text(
            args.report_out,
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            allowed_root=args.allowed_output_root,
        )
    elif contract_eval is None or contract_eval.get("mode") != "strict":
        atomic_write_text(
            Path(args.out_dir) / "verify_report.json",
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            allowed_root=args.allowed_output_root,
        )

    _emit_json(result)
    if not result.get("verified", False):
        return 1
    if args.require_contract_valid and contract_eval is not None and not contract_eval.get("contract_valid", False):
        return 1
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    rc, payload = finalize_contract(
        out_dir=args.out_dir,
        finalize_values_path=args.finalize_values,
        case_json_path=args.case_json,
        work_dir=args.work_dir,
        allowed_output_root=args.allowed_output_root,
        input_dir=args.input_dir,
    )
    occ = payload.get("output_contract_check") or {}
    needs_mapping = bool(occ.get("needs_agent_mapping")) or (not bool(payload.get("contract_valid", True)))
    if rc == 0 and needs_mapping and not bool(getattr(args, "best_effort", False)):
        missing_keys = list(occ.get("missing_required_keys") or [])
        payload = dict(payload)
        payload["action_required"] = (
            "OPEN_CONTRACT_MAPPING_REQUIRED: derive missing contract keys %s from computed evidence "
            "into /app/work/contract_values.json and re-run finalize --finalize-values /app/work/contract_values.json"
            % json.dumps(missing_keys)
        )
        _emit_json(payload)
        return 2
    _emit_json(payload)
    return rc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrub_buoy.py",
        description=(
            "Deterministic marine telemetry and CTD hydrography table scrubber "
            "(multi-encoding ingest, exact Decimal units, true-zero isolation, "
            "4 auditable CSV ledgers, zero-drift replay, Harbor contract finalize)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only inspection of case inputs, resources.yaml, and tables.")
    p_ins.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, and attachments.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working directory where buoy_digest.md and scrub.starter.json are written.")
    p_ins.add_argument("--resources-path", action="append", default=None, help="Additional resources.yaml path to check.")
    p_ins.set_defaults(func=_cmd_inspect)

    p_sc = sub.add_parser("scrub", help="Scrub a marine telemetry table into 4 CSV ledgers and reproduce.py.")
    p_sc.add_argument("--spec", default=None, help="Path to JSON scrub specification file.")
    p_sc.add_argument("--source", default=None, help="Source table file (CSV, TSV, JSON, or SQLite).")
    p_sc.add_argument("--out-dir", required=True, help="Output directory for ledgers and reproduce.py.")
    p_sc.add_argument("--table", default=None, help="SQLite table name override.")
    p_sc.add_argument("--delimiter", default=None, help="Delimited text separator override.")
    p_sc.add_argument("--pk", default=None, help="Comma-separated primary key column name(s).")
    p_sc.add_argument("--dedup-policy", choices=list(SUPPORTED_DEDUP_POLICIES), default=None, help="Primary-key deduplication policy.")
    p_sc.add_argument("--case-json", default=None, help="Optional case.json path for output_contract check.")
    p_sc.add_argument("--allowed-input-root", default=None, help="Optional root boundary for source files.")
    p_sc.add_argument("--allowed-output-root", default=None, help="Optional root boundary for output writes.")
    p_sc.add_argument("--no-double-check", action="store_true", help="Skip automatic post-scrub replay check.")
    p_sc.set_defaults(func=_cmd_scrub)

    p_ver = sub.add_parser("verify", help="Replay reproduce.py in isolation and verify SHA-256 zero drift.")
    p_ver.add_argument("--out-dir", required=True, help="Directory containing the 4 CSV ledgers and reproduce.py.")
    p_ver.add_argument("--case-json", default=None, help="Optional case.json path for output_contract evaluation.")
    p_ver.add_argument("--report-out", default=None, help="Optional path to write verify_report.json.")
    p_ver.add_argument("--allowed-output-root", default=None, help="Optional root boundary for output directory.")
    p_ver.add_argument("--require-contract-valid", action="store_true", help="Exit non-zero if output_contract is not valid.")
    p_ver.set_defaults(func=_cmd_verify)

    p_fin = sub.add_parser("finalize", help="Finalize deliverables atomically under Harbor output_contract.")
    p_fin.add_argument("--out-dir", default="/app/output", help="Final output directory.")
    p_fin.add_argument("--finalize-values", default=None, help="Path to contract_values.json (flat or nested values dict).")
    p_fin.add_argument("--case-json", default=None, help="Path to case.json for contract & case_id verification.")
    p_fin.add_argument("--input-dir", default=None, help="Optional input directory for streaming source SHA-256 provenance.")
    p_fin.add_argument("--work-dir", default=None, help="Working directory containing scrubbed ledgers for strict file_mappings.")
    p_fin.add_argument("--allowed-output-root", default=None, help="Optional root boundary for finalized writes.")
    p_fin.add_argument("--best-effort", action="store_true", help="Exit 0 even if open-mode custom contract keys remain unmapped.")
    p_fin.set_defaults(func=_cmd_finalize)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (PathSecurityError, ValueError, FileNotFoundError) as exc:
        _emit_json({"status": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
