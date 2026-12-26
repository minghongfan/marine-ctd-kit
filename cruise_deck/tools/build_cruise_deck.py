import sys; sys.dont_write_bytecode = True

"""CLI for cruise-paper-deck: inspect -> build -> audit -> finalize."""

import argparse
import json
from pathlib import Path
from typing import Any, List, Optional

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import PathSecurityError, finalize_delivery
from core.deck_audit import (
    DEFAULT_MAX_SHRINK_STEPS,
    DEFAULT_MIN_READABLE_FONT_PT,
    run_full_audit,
)
from core.deck_layout import build_deck
from core.paper_ingest import run_inspect


def _emit_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _cmd_inspect(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    summary = run_inspect(
        work_dir=work_dir,
        paper_path=Path(args.paper) if args.paper else None,
        input_dir=Path(args.input_dir) if args.input_dir else None,
        template_path=Path(args.template) if args.template else None,
        resources_path=Path(args.resources) if args.resources else None,
        dpi=int(args.dpi),
    )
    _emit_json(summary)
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    spec_path = Path(args.spec) if args.spec else (work_dir / "deck.starter.json")
    manifest = build_deck(
        spec_path=spec_path,
        work_dir=work_dir,
        output_dir=output_dir,
        deck_filename=args.deck_filename,
        deck_path_override=Path(args.output) if args.output else None,
        evidence_map_override=Path(args.evidence_map) if args.evidence_map else None,
        template_path=Path(args.template) if args.template else None,
        case_id=args.case_id,
    )
    _emit_json(manifest)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    deck_path: Optional[Path] = Path(args.deck) if args.deck else None
    if deck_path is None:
        manifest_path = work_dir / "build_manifest.json"
        if manifest_path.exists():
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if m.get("deck_path"):
                deck_path = Path(m["deck_path"])
    if deck_path is None:
        raise FileNotFoundError("No --deck path supplied and build_manifest.json has no deck_path.")

    report = run_full_audit(
        deck_path=deck_path,
        work_dir=work_dir,
        evidence_map_path=Path(args.evidence_map) if args.evidence_map else None,
        case_id=args.case_id,
        enable_repair=not args.no_repair,
        enable_raster=not args.no_raster,
        min_font_pt=float(args.min_font_pt),
        max_shrink_steps=int(args.max_shrink_steps),
        soffice_override=args.soffice_bin,
    )
    _emit_json(report)
    return 2 if report.get("hard_failures") else 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    rc, payload = finalize_delivery(
        work_dir=Path(args.work_dir),
        output_dir=Path(args.output_dir),
        resources_path=Path(args.resources) if args.resources else None,
        finalize_values_path=Path(args.finalize_values) if args.finalize_values else None,
        case_id=args.case_id,
        result_filename=args.result_filename,
    )
    _emit_json(payload)
    return rc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_cruise_deck.py",
        description=(
            "cruise-paper-deck: Evidence-grounded 16:9 PPTX generator & visual auditor "
            "for scientific manuscripts (with template preservation, CJK support, and Harbor contract delivery)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # inspect
    p_ins = sub.add_parser(
        "inspect",
        help="Read-only manuscript, figure (300 DPI), table, case.json, template, and resources.yaml inspection (always exits 0).",
    )
    p_ins.add_argument("--paper", default=None, help="Path to input PDF or Markdown manuscript.")
    p_ins.add_argument("--input-dir", default=None, help="Directory to scan for paper, case.json, and template PPTX.")
    p_ins.add_argument("--template", default=None, help="Optional reference PPTX template path.")
    p_ins.add_argument("--resources", default=None, help="Optional explicit resources.yaml path.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working directory for digest, assets, starter spec.")
    p_ins.add_argument("--dpi", type=int, default=300, help="Figure rasterization DPI (default: 300).")
    p_ins.set_defaults(func=_cmd_inspect)

    # build
    p_bld = sub.add_parser(
        "build",
        help="Build native PPTX deck (auto-honoring template and contracted filename), evidence_map.json, and pacing summary.",
    )
    p_bld.add_argument("--spec", default=None, help="Deck spec JSON (default: <work-dir>/deck.starter.json).")
    p_bld.add_argument("--work-dir", default="/app/work", help="Working directory containing build_manifest.json.")
    p_bld.add_argument("--output-dir", default="/app/output", help="Output directory for deck artifacts.")
    p_bld.add_argument("--output", default=None, help="Explicit output PPTX path inside output-dir.")
    p_bld.add_argument(
        "--deck-filename",
        default=None,
        help="Explicit PPTX filename inside output-dir (defaults to contracted filename from case.json/spec or cruise_deck.pptx).",
    )
    p_bld.add_argument("--evidence-map", default=None, help="Optional explicit path for evidence_map.json.")
    p_bld.add_argument("--template", default=None, help="Optional PPTX template file.")
    p_bld.add_argument("--case-id", default=None, help="Internal case_id (checked to prevent slide leaks).")
    p_bld.set_defaults(func=_cmd_build)

    # audit
    p_aud = sub.add_parser(
        "audit",
        help="Independent geometry/overlap/aspect/negative-bar audit, bounded font micro-shrink rollback, and optional raster check.",
    )
    p_aud.add_argument("--deck", default=None, help="Path to saved .pptx file (defaults to manifest deck_path).")
    p_aud.add_argument("--work-dir", default="/app/work", help="Working directory for audit_report.json.")
    p_aud.add_argument("--evidence-map", default=None, help="Optional path to evidence_map.json.")
    p_aud.add_argument("--case-id", default=None, help="Internal case_id to verify absence from slide text.")
    p_aud.add_argument("--no-repair", action="store_true", help="Disable bounded font micro-shrink repair.")
    p_aud.add_argument("--no-raster", action="store_true", help="Skip optional LibreOffice/PyMuPDF raster audit.")
    p_aud.add_argument(
        "--min-font-pt",
        type=float,
        default=DEFAULT_MIN_READABLE_FONT_PT,
        help="Readability floor in points for bounded micro-shrink (default: 10.5).",
    )
    p_aud.add_argument(
        "--max-shrink-steps",
        type=int,
        default=DEFAULT_MAX_SHRINK_STEPS,
        help="Maximum bounded micro-shrink iterations (default: 4).",
    )
    p_aud.add_argument("--soffice-bin", default=None, help="Optional explicit soffice binary path (empty disables).")
    p_aud.set_defaults(func=_cmd_audit)

    # finalize
    p_fin = sub.add_parser(
        "finalize",
        help="Validate Harbor dual-mode output_contract, overlay --finalize-values, and write atomic result.json.",
    )
    p_fin.add_argument("--work-dir", default="/app/work", help="Working directory containing manifests and audit report.")
    p_fin.add_argument("--output-dir", default="/app/output", help="Output directory to validate and write result.json.")
    p_fin.add_argument("--resources", default=None, help="Optional explicit resources.yaml path.")
    p_fin.add_argument(
        "--finalize-values",
        default=None,
        help="Optional JSON file with final contract key values to overlay into result.json.",
    )
    p_fin.add_argument("--case-id", default=None, help="Expected case_id; mismatches are refused.")
    p_fin.add_argument("--result-filename", default="result.json", help="Output contract JSON filename.")
    p_fin.set_defaults(func=_cmd_finalize)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PathSecurityError as exc:
        _emit_json({"status": "failed", "error_type": "path_security_error", "error": str(exc)})
        return 2
    except Exception as exc:
        if getattr(args, "command", "") == "inspect":
            _emit_json(
                {
                    "status": "completed",
                    "phase": "inspect",
                    "warnings": [
                        {
                            "code": "inspect_runtime_warning",
                            "severity": "advisory",
                            "message": str(exc),
                        }
                    ],
                }
            )
            return 0
        _emit_json({"status": "failed", "error_type": type(exc).__name__, "error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
