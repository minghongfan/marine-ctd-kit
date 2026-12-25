import sys; sys.dont_write_bytecode = True
"""CLI entrypoint for bathymetry-deck-fit: inspect, build, and finalize."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import (
    ContractError,
    PathSecurityError,
    discover_workspace_context,
    finalize_contract,
    load_json_safe,
)
from core.slide_migrate import MigrationError, build_fitted_deck
from core.template_probe import inspect_workspace
from tools.audit_deck_ooxml import audit_deck


def _cmd_inspect(args: argparse.Namespace) -> int:
    """Run read-only workspace and template inspection; writes digest and starter spec."""
    try:
        summary = inspect_workspace(
            template_path=args.template,
            work_dir=args.work_dir,
            source_deck_path=args.source_deck,
            assets_dir=args.assets_dir,
            workspace_dir=args.workspace_dir,
            input_dir=args.input_dir,
            case_json_path=args.case_json,
            task_md_path=args.task_md,
            resources_yaml_path=args.resources_yaml,
        )
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, PathSecurityError, ContractError) as exc:
        err_payload = {
            "status": "inspect_warning",
            "error": str(exc),
            "warnings": ["Inspect encountered an input error: %s" % exc],
        }
        print(json.dumps(err_payload, indent=2, sort_keys=True))
        return 0


def _cmd_build(args: argparse.Namespace) -> int:
    """Build source-bound fitted PPTX deck preserving template masters/layouts/themes."""
    try:
        spec_obj = load_json_safe(args.spec)
        template_path = args.template or spec_obj.get("template_path")
        if not template_path:
            raise MigrationError(
                "Template PPTX path must be supplied via --template or spec.template_path"
            )
        report_path = args.report
        if report_path is None and args.work_dir:
            report_path = str(Path(args.work_dir) / "build_report.json")

        build_report = build_fitted_deck(
            template_path=template_path,
            spec=spec_obj,
            output_pptx_path=args.output,
            base_dir=args.base_dir,
            report_path=report_path,
        )

        if args.verify:
            audit_res = audit_deck(
                template_path=template_path,
                output_pptx_path=args.output,
                spec=spec_obj,
                base_dir=args.base_dir,
            )
            build_report["audit"] = audit_res
            print(json.dumps(build_report, indent=2, sort_keys=True))
            return 0 if audit_res["passed"] else 1

        print(json.dumps(build_report, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, PathSecurityError, ContractError, MigrationError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2, sort_keys=True))
        return 1


def _cmd_finalize(args: argparse.Namespace) -> int:
    """Validate --finalize-values against Harbor output contract and audit state."""
    try:
        context = discover_workspace_context(
            workspace_dir=args.workspace_dir,
            input_dir=args.input_dir,
            case_json_path=args.case_json,
            task_md_path=args.task_md,
            resources_yaml_path=args.resources_yaml,
        )

        audit_report: Optional[Dict[str, Any]] = None
        if args.audit_report:
            audit_report = load_json_safe(args.audit_report)
        elif args.template:
            values_preview = load_json_safe(args.finalize_values)
            out_pptx = values_preview.get("output_pptx")
            if out_pptx and Path(str(out_pptx)).is_file():
                spec_obj = load_json_safe(args.spec) if args.spec else None
                audit_report = audit_deck(
                    template_path=args.template,
                    output_pptx_path=out_pptx,
                    spec=spec_obj,
                    case_id=context.get("case_id") or values_preview.get("case_id"),
                    footer_requested=context.get("footer_requested"),
                )

        report = finalize_contract(
            finalize_values_path=args.finalize_values,
            work_dir=args.work_dir,
            case_data=context.get("case_data"),
            output_contract=context.get("output_contract"),
            audit_report=audit_report,
            out_report_path=args.out_report,
            strict_base_dir=args.strict_base_dir,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("converged") else 1
    except (OSError, ValueError, PathSecurityError, ContractError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2, sort_keys=True))
        return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fit_bathymetry_deck.py",
        description=(
            "Source-bound marine observatory PPTX template adaptation CLI "
            "(inspect -> build -> verify -> finalize)."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_ins = subparsers.add_parser(
        "inspect",
        help="Read-only probe of template, starting deck, assets, and Harbor context (exits 0).",
    )
    p_ins.add_argument("--template", required=True, help="Path to institutional template PPTX")
    p_ins.add_argument(
        "--work-dir",
        default="/app/work",
        help="Working directory for fit_digest.md and fit.starter.json (default: /app/work)",
    )
    p_ins.add_argument("--source-deck", default=None, help="Optional starting source PPTX")
    p_ins.add_argument("--assets-dir", default=None, help="Optional paper/expedition assets directory")
    p_ins.add_argument("--workspace-dir", default=None, help="Optional workspace root directory")
    p_ins.add_argument("--input-dir", default=None, help="Optional input directory")
    p_ins.add_argument("--case-json", default=None, help="Optional explicit case.json path")
    p_ins.add_argument("--task-md", default=None, help="Optional explicit task.md path")
    p_ins.add_argument("--resources-yaml", default=None, help="Optional explicit resources.yaml path")
    p_ins.set_defaults(func=_cmd_inspect)

    p_bld = subparsers.add_parser(
        "build",
        help="Adapt slide spec onto template PPTX preserving masters/layouts/themes verbatim.",
    )
    p_bld.add_argument("--template", default=None, help="Path to template PPTX (or read from spec)")
    p_bld.add_argument("--spec", required=True, help="Path to slide adaptation spec JSON")
    p_bld.add_argument("--output", required=True, help="Destination path for adapted PPTX")
    p_bld.add_argument("--report", default=None, help="Optional path for build report JSON")
    p_bld.add_argument("--work-dir", default=None, help="Optional working directory for build_report.json")
    p_bld.add_argument("--base-dir", default=None, help="Optional strict confinement root directory")
    p_bld.add_argument(
        "--verify",
        action="store_true",
        help="Run independent OOXML audit immediately after building",
    )
    p_bld.set_defaults(func=_cmd_build)

    p_fin = subparsers.add_parser(
        "finalize",
        help="Validate --finalize-values against Harbor output_contract and OOXML audit.",
    )
    p_fin.add_argument(
        "--finalize-values",
        required=True,
        help="Path to contract_values.json payload to validate and converge",
    )
    p_fin.add_argument(
        "--work-dir",
        default="/app/work",
        help="Working directory for finalize_report.json (default: /app/work)",
    )
    p_fin.add_argument("--case-json", default=None, help="Optional explicit case.json path")
    p_fin.add_argument("--task-md", default=None, help="Optional explicit task.md path")
    p_fin.add_argument("--resources-yaml", default=None, help="Optional explicit resources.yaml path")
    p_fin.add_argument("--workspace-dir", default=None, help="Optional workspace root directory")
    p_fin.add_argument("--input-dir", default=None, help="Optional input directory")
    p_fin.add_argument("--audit-report", default=None, help="Optional JSON report from audit_deck_ooxml.py")
    p_fin.add_argument("--template", default=None, help="Optional template PPTX to run live audit during finalize")
    p_fin.add_argument("--spec", default=None, help="Optional spec JSON used if live audit runs")
    p_fin.add_argument("--out-report", default=None, help="Optional output path for finalize_report.json")
    p_fin.add_argument("--strict-base-dir", default=None, help="Optional confinement root for delivered files")
    p_fin.set_defaults(func=_cmd_finalize)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
