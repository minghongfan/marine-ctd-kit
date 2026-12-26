import sys; sys.dont_write_bytecode = True
"""CLI entry point for sonar-slide-patch: inspect -> patch -> verify -> finalize."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import (
    SKILL_NAME,
    SKILL_VERSION,
    atomic_write_text,
    probe_optional_libraries,
)
from core.chart_sync import ChartSyncError, FormulaCellProtectionError
from core.contract import (
    ContractSecurityError,
    ContractValidationError,
    assert_not_symlink,
    assert_safe_path,
    atomic_write_json,
    discover_resources_yaml,
    evaluate_output_contract,
    load_json_file,
    materialize_contract_outputs,
)
from core.ooxml_edit import OoxmlEditError, inspect_pptx
from core.version_audit import apply_patch_spec, sha256_file, verify_patched_deck


def _discover_source_pptx(
    input_dir: Path,
    case_data: Dict[str, Any],
    explicit_source: Optional[str],
    warnings: List[str],
) -> Optional[Path]:
    """Locate the baseline .pptx deck safely without traversing symlinks."""
    if explicit_source:
        cand = Path(explicit_source)
        if cand.is_symlink():
            warnings.append("Explicit source path is a symlink and was skipped: " + str(cand))
            return None
        if cand.exists() and cand.is_file():
            return cand.resolve()
        warnings.append("Explicit source PPTX not found: " + str(cand))
        return None

    for key in ("source_pptx", "input_pptx", "presentation", "deck", "source_deck"):
        val = case_data.get(key)
        if isinstance(val, str) and val.strip():
            raw_p = Path(val.strip())
            cand = raw_p if raw_p.is_absolute() else (input_dir / raw_p)
            try:
                if raw_p.is_absolute():
                    assert_not_symlink(cand)
                else:
                    cand = assert_safe_path(input_dir, raw_p, allow_missing=True)
                if cand.exists() and cand.is_file():
                    return cand.resolve()
            except ContractSecurityError as exc:
                warnings.append("Rejected unsafe source_pptx in case.json: " + str(exc))

    search_dirs = [input_dir]
    att_dir = input_dir / "attachments"
    if att_dir.exists() and att_dir.is_dir() and not att_dir.is_symlink():
        search_dirs.append(att_dir)

    for folder in search_dirs:
        if not folder.exists() or not folder.is_dir() or folder.is_symlink():
            continue
        for item in sorted(folder.iterdir(), key=lambda p: p.name):
            if item.is_symlink():
                warnings.append("Skipped symlink in input directory: " + str(item))
                continue
            if item.is_file() and item.suffix.lower() == ".pptx":
                return item.resolve()
    return None


def _discover_attachments(input_dir: Path, warnings: List[str]) -> List[Dict[str, Any]]:
    """Catalog readable attachments inside input_dir and input_dir/attachments."""
    attachments: List[Dict[str, Any]] = []
    if not input_dir.exists() or not input_dir.is_dir() or input_dir.is_symlink():
        return attachments

    seen = set()
    for base in (input_dir, input_dir / "attachments"):
        if not base.exists() or not base.is_dir() or base.is_symlink():
            continue
        for item in sorted(base.iterdir(), key=lambda p: p.name):
            if item.is_symlink():
                warnings.append("Skipped symlink attachment: " + str(item))
                continue
            if not item.is_file():
                continue
            if item.name in ("case.json", "task.md"):
                continue
            key = str(item.resolve())
            if key in seen:
                continue
            seen.add(key)
            attachments.append(
                {
                    "name": item.name,
                    "path": key,
                    "suffix": item.suffix.lower(),
                    "size_bytes": item.stat().st_size,
                }
            )
    return attachments


def _render_patch_digest(report: Dict[str, Any]) -> str:
    """Render concise Markdown patch_digest.md for agent planning."""
    lines: List[str] = [
        "# Sonar Slide Patch Inspection Digest",
        "",
        "- **Skill**: `" + SKILL_NAME + "` v" + SKILL_VERSION,
        "- **Case ID**: `" + str(report.get("case_id") or "unspecified") + "`",
        "- **Source PPTX**: `" + str(report.get("source_pptx") or "not found") + "`",
        "- **Source SHA-256**: `" + str(report.get("source_sha256") or "n/a") + "`",
        "- **Resources YAML Checked**: `"
        + str(len(report.get("resources_yaml", {}).get("checked_paths", [])))
        + "` path(s), found `"
        + str(report.get("resources_yaml", {}).get("found_count", 0))
        + "`",
        "",
    ]

    contract = report.get("output_contract_check", {})
    lines.extend(
        [
            "## Output Contract",
            "",
            "- **Mode**: `" + str(contract.get("mode", "open")) + "`",
            "- **Needs Agent Mapping**: `" + str(bool(contract.get("needs_agent_mapping", False))) + "`",
            "- **Allowed Files**: `" + json.dumps(contract.get("allowed_files", [])) + "`",
            "- **Mandatory Keys**: `" + json.dumps(contract.get("mandatory_keys", [])) + "`",
            "",
        ]
    )

    task_preview = report.get("task_md_excerpt", "")
    if task_preview:
        lines.extend(["## Task Excerpt (`task.md`)", "", task_preview, ""])

    attachments = report.get("attachments", [])
    lines.append("## Attachments")
    lines.append("")
    if not attachments:
        lines.append("- None discovered.")
    else:
        for att in attachments:
            lines.append(
                "- `" + att["name"] + "` (" + str(att["size_bytes"]) + " bytes)"
            )
    lines.append("")

    deck = report.get("deck")
    if deck:
        lines.append("## Slide & Shape Catalog (`" + str(deck["slide_count"]) + "` slides)")
        lines.append("")
        for sl in deck["slides"]:
            af = sl.get("autofit", {})
            lines.append(
                "### Slide "
                + str(sl["slide_index"])
                + " — `"
                + sl["slide_part"]
                + "` (sha256: `"
                + sl["sha256"][:12]
                + "...`, notes: `"
                + ("yes" if sl["has_notes"] else "no")
                + "`, normAutofit: `"
                + str(af.get("normAutofit", 0))
                + "`, spAutoFit: `"
                + str(af.get("spAutoFit", 0))
                + "`)"
            )
            lines.append("")
            for sh in sl.get("shapes", []):
                kind = sh.get("kind", "unknown")
                header = (
                    "- Shape `id="
                    + str(sh.get("shape_id"))
                    + "` (`"
                    + str(sh.get("name"))
                    + "`, kind=`"
                    + kind
                    + "`)"
                )
                if kind == "text":
                    preview = sh.get("text", "").replace("\n", " | ")[:140]
                    link_count = 0
                    fld_count = 0
                    for p in sh.get("paragraphs", []):
                        for r in p.get("runs", []):
                            if r.get("hyperlink_rid"):
                                link_count += 1
                        for f in p.get("fields", []):
                            if str(f.get("type", "")).lower() == "slidenum":
                                fld_count += 1
                    lines.append(
                        header
                        + ": `"
                        + preview
                        + "` [links="
                        + str(link_count)
                        + ", slidenum_flds="
                        + str(fld_count)
                        + "]"
                    )
                elif kind == "table":
                    lines.append(
                        header
                        + ": "
                        + str(sh.get("rows", 0))
                        + "x"
                        + str(sh.get("cols", 0))
                        + " cells"
                    )
                elif kind == "chart":
                    ch = sh.get("chart") or {}
                    lines.append(
                        header
                        + ": `"
                        + str(ch.get("chart_type", "unknown"))
                        + "` -> `"
                        + str(ch.get("embedded_xlsx_part"))
                        + "` (formula_cells=`"
                        + str(ch.get("formula_count", 0))
                        + "`)"
                    )
                else:
                    lines.append(header)
            lines.append("")

        formula_cells = deck.get("formula_cells", [])
        lines.append("## Formula-Protected Workbook Cells (DO NOT OVERWRITE)")
        lines.append("")
        if not formula_cells:
            lines.append("- None detected.")
        else:
            for fc in formula_cells:
                lines.append(
                    "- Slide "
                    + str(fc["slide_index"])
                    + " shape `id="
                    + str(fc["shape_id"])
                    + "` `"
                    + str(fc["sheet"])
                    + "!"
                    + str(fc["cell"])
                    + "`: `="
                    + str(fc["formula"]).lstrip("=")
                    + "` (cached=`"
                    + str(fc["cached_value"])
                    + "`)"
                )
        lines.append("")

        lines.append("## Baseline Structural SHA-256 Digests")
        lines.append("")
        bh = deck.get("baseline_hashes", {})
        for cat in ("slideMasters", "slideLayouts", "themes"):
            items = bh.get(cat, {})
            for part, dig in sorted(items.items()):
                lines.append("- `" + part + "`: `" + dig + "`")
        lines.append("")

    warnings = report.get("warnings", [])
    if warnings:
        lines.append("## Warnings")
        lines.append("")
        for w in warnings:
            lines.append("- " + w)
        lines.append("")

    return "\n".join(lines)


def _build_patch_starter(report: Dict[str, Any]) -> Dict[str, Any]:
    """Generate patch.starter.json template with baseline metadata and contract mapping scaffold."""
    contract = report.get("output_contract_check", {})
    allowed = contract.get("allowed_files", [])
    mandatory = contract.get("mandatory_keys", [])
    deck = report.get("deck") or {}

    return {
        "case_id": report.get("case_id"),
        "source_pptx": report.get("source_pptx"),
        "source_sha256": report.get("source_sha256"),
        "formula_protected_cells": deck.get("formula_cells", []),
        "baseline_hashes": deck.get("baseline_hashes", {}),
        "operations": [],
        "operation_schemas_reference": [
            {
                "op": "replace_text",
                "slide_index": 1,
                "shape_id": "3",
                "old_text": "CTD Cast 04",
                "new_text": "CTD Cast 07",
            },
            {
                "op": "update_table_cell",
                "slide_index": 2,
                "shape_id": "4",
                "row": 1,
                "col": 3,
                "expected_old": "156.2",
                "new_text": "158.9",
            },
            {
                "op": "update_chart",
                "slide_index": 3,
                "shape_id": "6",
                "target": "val",
                "series_index": 0,
                "point_index": 0,
                "expected_old": "34.68",
                "new_value": 34.71,
            },
            {
                "op": "update_notes",
                "slide_index": 2,
                "mode": "replace",
                "text": "Watchstander note text.",
            },
            {"op": "reorder_slides", "new_order": [1, 2, 3, 4]},
            {"op": "delete_slide", "slide_index": 5},
            {
                "op": "add_slide",
                "title": "New Dive Summary",
                "body": ["Bullet 1", "Bullet 2"],
                "notes": "Briefing note.",
            },
        ],
        "contract_values_template": {
            "case_id": report.get("case_id"),
            "values": {k: "" for k in mandatory},
            "file_mapping": {f: "" for f in allowed},
        },
    }


def cmd_inspect(args: argparse.Namespace) -> int:
    """Read-only reconnaissance command; always exits 0 and writes patch_digest.md + patch.starter.json."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    warnings: List[str] = []

    case_data: Dict[str, Any] = {}
    case_path = Path(args.case_json) if args.case_json else (input_dir / "case.json")
    if case_path.exists():
        if case_path.is_symlink():
            warnings.append("Skipped symlink case.json: " + str(case_path))
        else:
            try:
                case_data = load_json_file(case_path)
            except Exception as exc:
                warnings.append("Could not parse case.json: " + str(exc))
    else:
        warnings.append("case.json not found at " + str(case_path) + "; assuming open contract.")

    task_md_text = ""
    task_path = Path(args.task_md) if args.task_md else (input_dir / "task.md")
    if task_path.exists():
        if task_path.is_symlink():
            warnings.append("Skipped symlink task.md: " + str(task_path))
        else:
            try:
                task_md_text = task_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError as exc:
                warnings.append("Could not read task.md: " + str(exc))

    resources_info = discover_resources_yaml(input_dir=input_dir, work_dir=work_dir)
    attachments = _discover_attachments(input_dir, warnings)
    source_path = _discover_source_pptx(input_dir, case_data, args.source, warnings)

    deck_info: Optional[Dict[str, Any]] = None
    source_sha: Optional[str] = None
    if source_path is not None:
        try:
            deck_info = inspect_pptx(source_path)
            source_sha = sha256_file(source_path)
        except Exception as exc:
            warnings.append("Failed to inspect source PPTX: " + str(exc))
    else:
        warnings.append("No baseline .pptx discovered during inspect.")

    contract_check = evaluate_output_contract(case_data=case_data, finalize_values=None)
    optional_libs = probe_optional_libraries()

    report: Dict[str, Any] = {
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "case_id": case_data.get("case_id"),
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "source_pptx": str(source_path) if source_path is not None else None,
        "source_sha256": source_sha,
        "task_md_present": bool(task_md_text),
        "task_md_excerpt": task_md_text[:1200],
        "attachments": attachments,
        "resources_yaml": resources_info,
        "output_contract_check": contract_check,
        "optional_libraries": optional_libs,
        "deck": deck_info,
        "warnings": warnings,
    }

    if not work_dir.is_symlink():
        work_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(work_dir / "patch_digest.md", _render_patch_digest(report))
        atomic_write_json(work_dir / "patch.starter.json", _build_patch_starter(report))
        atomic_write_json(work_dir / "inspect_report.json", report)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(
            "INSPECT OK: case_id="
            + str(report.get("case_id") or "unspecified")
            + " slides="
            + str(deck_info["slide_count"] if deck_info else 0)
            + " formula_cells="
            + str(len(deck_info.get("formula_cells", [])) if deck_info else 0)
            + " contract_mode="
            + str(contract_check["mode"])
            + " resources_checked="
            + str(len(resources_info["checked_paths"]))
        )
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    """Apply a patch_spec.json surgically, emitting versions/v0..vK, change_log.md, and reproduce.py."""
    try:
        spec_path = Path(args.spec)
        assert_not_symlink(spec_path)
        spec_data = load_json_file(spec_path)

        work_dir = Path(args.work_dir)
        assert_not_symlink(work_dir)

        source_raw = args.source or spec_data.get("source_pptx")
        if not source_raw:
            inspect_path = work_dir / "inspect_report.json"
            if inspect_path.exists() and not inspect_path.is_symlink():
                insp = load_json_file(inspect_path)
                source_raw = insp.get("source_pptx")
        if not source_raw:
            raise OoxmlEditError("No source .pptx provided via --source, spec, or inspect_report.json.")

        source_path = Path(str(source_raw))
        assert_not_symlink(source_path)
        if not source_path.exists() or not source_path.is_file():
            raise OoxmlEditError("Source PPTX does not exist: " + str(source_path))

        out_path = Path(args.out) if args.out else None
        if out_path is not None:
            assert_not_symlink(out_path)

        manifest = apply_patch_spec(
            source_pptx=source_path,
            patch_spec=spec_data,
            work_dir=work_dir,
            out_pptx=out_path,
            spec_path=spec_path,
            emit_reproduce=True,
        )
        verify_report = verify_patched_deck(
            baseline_pptx=source_path,
            patched_pptx=Path(manifest["patched_pptx"]),
            patch_spec=spec_data,
            manifest=manifest,
        )
        atomic_write_json(work_dir / "verify_report.json", verify_report)

        summary = {
            "status": "patched" if verify_report["passed"] else "verification_failed",
            "patched_pptx": manifest["patched_pptx"],
            "patched_sha256": manifest["patched_sha256"],
            "versions_count": len(manifest["versions"]),
            "zero_drift_passed": verify_report["zero_drift"]["passed"],
            "verify_passed": verify_report["passed"],
            "blockers": verify_report["blockers"],
            "warnings": manifest.get("warnings", []) + verify_report.get("warnings", []),
        }
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(
                "PATCH "
                + ("OK" if verify_report["passed"] else "FAILED")
                + ": versions="
                + str(len(manifest["versions"]))
                + " zero_drift="
                + str(verify_report["zero_drift"]["passed"])
                + " out="
                + manifest["patched_pptx"]
            )
        return 0 if verify_report["passed"] else 2
    except (
        FormulaCellProtectionError,
        ChartSyncError,
        OoxmlEditError,
        ContractSecurityError,
        ContractValidationError,
        OSError,
        ValueError,
    ) as exc:
        err_payload = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print("PATCH ERROR [" + type(exc).__name__ + "]: " + str(exc), file=sys.stderr)
        return 2


def cmd_verify(args: argparse.Namespace) -> int:
    """Reopen baseline and patched .pptx from disk and audit SHA-256 zero-drift + read-back evidence."""
    try:
        work_dir = Path(args.work_dir)
        assert_not_symlink(work_dir)

        manifest: Optional[Dict[str, Any]] = None
        manifest_path = Path(args.manifest) if args.manifest else (work_dir / "patch_manifest.json")
        if manifest_path.exists():
            assert_not_symlink(manifest_path)
            manifest = load_json_file(manifest_path)

        source_raw = args.source or (manifest.get("source_pptx") if manifest else None)
        patched_raw = args.patched or (
            manifest.get("patched_pptx") if manifest else str(work_dir / "patched.pptx")
        )
        spec_raw = args.spec or (manifest.get("spec_path") if manifest else None)

        if not source_raw or not patched_raw or not spec_raw:
            raise OoxmlEditError(
                "verify requires --source, --patched, and --spec (or an existing patch_manifest.json)."
            )

        source_path = Path(str(source_raw))
        patched_path = Path(str(patched_raw))
        spec_path = Path(str(spec_raw))
        assert_not_symlink(source_path)
        assert_not_symlink(patched_path)
        assert_not_symlink(spec_path)

        spec_data = load_json_file(spec_path)
        work_dir.mkdir(parents=True, exist_ok=True)
        previews_dir = work_dir / "previews"
        report = verify_patched_deck(
            baseline_pptx=source_path,
            patched_pptx=patched_path,
            patch_spec=spec_data,
            manifest=manifest,
            previews_dir=previews_dir,
            render_previews=not bool(getattr(args, "skip_previews", False)),
        )
        atomic_write_json(work_dir / "verify_report.json", report)

        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(
                "VERIFY "
                + ("PASS" if report["passed"] else "FAIL")
                + ": zero_drift="
                + str(report["zero_drift"]["passed"])
                + " readback_checks="
                + str(len(report["readback_checks"]))
                + " blockers="
                + str(len(report["blockers"]))
            )
        return 0 if report["passed"] else 2
    except (
        ContractSecurityError,
        ContractValidationError,
        OoxmlEditError,
        ChartSyncError,
        OSError,
        ValueError,
    ) as exc:
        err_payload = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print("VERIFY ERROR [" + type(exc).__name__ + "]: " + str(exc), file=sys.stderr)
        return 2


def cmd_finalize(args: argparse.Namespace) -> int:
    """Enforce dual-mode output_contract and atomically materialize deliverables into output_dir."""
    try:
        input_dir = Path(args.input_dir)
        work_dir = Path(args.work_dir)
        output_dir = Path(args.output_dir)
        assert_not_symlink(input_dir)
        assert_not_symlink(work_dir)
        assert_not_symlink(output_dir)

        case_path = Path(args.case_json) if args.case_json else (input_dir / "case.json")
        case_data: Dict[str, Any] = {}
        if case_path.exists():
            assert_not_symlink(case_path)
            case_data = load_json_file(case_path)

        finalize_values: Optional[Dict[str, Any]] = None
        fv_warnings: List[str] = []
        if args.finalize_values:
            fv_path = Path(args.finalize_values)
            assert_not_symlink(fv_path)
            if fv_path.exists():
                finalize_values = load_json_file(fv_path)
            else:
                fv_warnings.append(
                    "Finalize values file not found at "
                    + str(fv_path)
                    + "; evaluating contract without --finalize-values."
                )

        manifest_path = work_dir / "patch_manifest.json"
        if not manifest_path.exists():
            raise ContractValidationError("Missing patch_manifest.json in " + str(work_dir))
        manifest = load_json_file(manifest_path)

        source_path = Path(manifest["source_pptx"])
        patched_path = Path(manifest["patched_pptx"])
        spec_path = Path(manifest["spec_path"])
        spec_data = load_json_file(spec_path)

        # Fresh reopened verification gate before finalizing!
        verify_report = verify_patched_deck(
            baseline_pptx=source_path,
            patched_pptx=patched_path,
            patch_spec=spec_data,
            manifest=manifest,
        )
        verify_report_path = work_dir / "verify_report.json"
        atomic_write_json(verify_report_path, verify_report)

        backup_raw = manifest.get("starting_deck_backup_path")
        backup_path = Path(backup_raw) if backup_raw else (work_dir / "starting_deck_backup.pptx")
        if not backup_path.exists() and source_path.exists():
            atomic_write_bytes(backup_path, source_path.read_bytes())

        default_artifacts: Dict[str, Path] = {
            "patched_pptx": patched_path,
            "starting_deck_backup": backup_path,
            "change_log": Path(manifest["change_log_path"]),
            "verify_report": verify_report_path,
        }
        if manifest.get("reproduce_path"):
            default_artifacts["reproduce"] = Path(manifest["reproduce_path"])

        extra_warnings = (
            list(manifest.get("warnings", []))
            + list(verify_report.get("warnings", []))
            + fv_warnings
        )
        result = materialize_contract_outputs(
            output_dir=output_dir,
            work_dir=work_dir,
            case_data=case_data,
            finalize_values=finalize_values,
            verification_report=verify_report,
            default_artifacts=default_artifacts,
            extra_warnings=extra_warnings,
            manifest=manifest,
        )
        result["case_id"] = case_data.get("case_id")
        result["patched_sha256"] = verify_report.get("patched_sha256")
        result["verify_passed"] = verify_report.get("passed", False)
        atomic_write_json(work_dir / "finalize_report.json", result)

        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(
                "FINALIZE "
                + result["status"].upper()
                + ": contract_valid="
                + str(result["contract_valid"])
                + " written="
                + str(len(result["written_files"]))
                + " blockers="
                + str(len(result["blockers"]))
            )
        return 0 if result["status"] == "completed" else 2
    except (
        ContractSecurityError,
        ContractValidationError,
        OoxmlEditError,
        ChartSyncError,
        OSError,
        ValueError,
    ) as exc:
        err_payload = {
            "status": "blocked",
            "contract_valid": False,
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        if args.json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print("FINALIZE ERROR [" + type(exc).__name__ + "]: " + str(exc), file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    """Build pure-stdlib argparse CLI for sonar-slide-patch."""
    parser = argparse.ArgumentParser(
        prog="patch_sonar_deck.py",
        description=(
            "sonar-slide-patch: Zero-drift surgical OOXML patcher for Marine Biogeochemistry, "
            "CTD Hydrography & Deep-Sea Observation PPTX presentations."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only inspection of deck, task, attachments & resources.yaml (always exits 0).")
    p_ins.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, source .pptx.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working directory for patch_digest.md & patch.starter.json.")
    p_ins.add_argument("--source", default=None, help="Optional explicit path to source .pptx.")
    p_ins.add_argument("--case-json", default=None, help="Optional explicit path to case.json.")
    p_ins.add_argument("--task-md", default=None, help="Optional explicit path to task.md.")
    p_ins.add_argument("--json", action="store_true", help="Emit machine-readable JSON inspection report.")
    p_ins.set_defaults(func=cmd_inspect)

    p_pat = sub.add_parser("patch", help="Execute surgical OOXML edits, emit v0..vK snapshots, change_log.md & reproduce.py.")
    p_pat.add_argument("--spec", default="/app/work/patch_spec.json", help="Path to patch_spec.json (default: /app/work/patch_spec.json).")
    p_pat.add_argument("--source", default=None, help="Optional explicit source .pptx override.")
    p_pat.add_argument("--work-dir", default="/app/work", help="Working directory for snapshots and artifacts.")
    p_pat.add_argument("--out", default=None, help="Optional explicit output path for patched .pptx.")
    p_pat.add_argument("--json", action="store_true", help="Emit JSON patch summary.")
    p_pat.set_defaults(func=cmd_patch)

    p_ver = sub.add_parser("verify", help="Reopen patched PPTX and verify SHA-256 zero-drift, XML, formulas & read-back evidence.")
    p_ver.add_argument("--source", default=None, help="Path to baseline .pptx.")
    p_ver.add_argument("--patched", default=None, help="Path to patched .pptx.")
    p_ver.add_argument("--spec", default=None, help="Path to patch_spec.json.")
    p_ver.add_argument("--manifest", default=None, help="Optional path to patch_manifest.json.")
    p_ver.add_argument("--work-dir", default="/app/work", help="Working directory for verify_report.json and previews/.")
    p_ver.add_argument("--skip-previews", action="store_true", help="Skip optional LibreOffice/PyMuPDF visual preview export.")
    p_ver.add_argument("--json", action="store_true", help="Emit full JSON verification report.")
    p_ver.set_defaults(func=cmd_verify)

    p_fin = sub.add_parser("finalize", help="Validate output_contract & atomically materialize deliverables into output_dir.")
    p_fin.add_argument("--input-dir", default="/input", help="Input directory containing case.json.")
    p_fin.add_argument("--work-dir", default="/app/work", help="Working directory containing patched outputs.")
    p_fin.add_argument("--output-dir", default="/app/output", help="Destination output directory (default: /app/output).")
    p_fin.add_argument("--case-json", default=None, help="Optional explicit path to case.json.")
    p_fin.add_argument("--finalize-values", default=None, help="Path to contract_values.json (required only when needs_agent_mapping is true).")
    p_fin.add_argument("--json", action="store_true", help="Emit JSON finalize report.")
    p_fin.set_defaults(func=cmd_finalize)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
