import sys; sys.dont_write_bytecode = True
"""Zero-drift SHA-256 audit, incremental version snapshots, change log, reproduce.py, and read-back verification."""

import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core import (
    SKILL_NAME,
    SKILL_VERSION,
    atomic_write_bytes,
    atomic_write_text,
    cleanup_tempdir,
    make_safe_tempdir,
    normalize_value_str,
    probe_optional_libraries,
)
from core.chart_sync import REL_NS, parse_cell_ref, parse_excel_range, values_match
from core.contract import (
    ContractSecurityError,
    assert_not_symlink,
    assert_safe_path,
    atomic_write_json,
)
from core.ooxml_edit import (
    OoxmlEditError,
    PptxPackage,
    compute_part_hashes,
    inspect_pptx,
)

STRUCTURAL_OPS = ("reorder_slides", "delete_slide", "add_slide")


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file on disk."""
    assert_not_symlink(path)
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _resolve_rel_target(rels_member: str, target: str) -> str:
    """Resolve an internal OOXML relationship target relative to its owning part."""
    if target.startswith("/"):
        return target.lstrip("/")
    if rels_member == "_rels/.rels":
        return posixpath.normpath(target).lstrip("/")
    rels_dir = posixpath.dirname(rels_member)
    owner_dir = posixpath.dirname(rels_dir) if posixpath.basename(rels_dir) == "_rels" else rels_dir
    return posixpath.normpath(posixpath.join(owner_dir, target)).lstrip("/")


def check_archive_xml_integrity(pptx_path: Path) -> Dict[str, Any]:
    """Validate XML well-formedness and internal relationship integrity for PPTX and embedded .xlsx parts."""
    assert_not_symlink(pptx_path)
    errors: List[str] = []
    xml_checked = 0
    xlsx_checked = 0

    try:
        with zipfile.ZipFile(str(pptx_path), "r") as zf:
            members = set(zf.namelist())
            for required in ("[Content_Types].xml", "ppt/presentation.xml", "_rels/.rels"):
                if required not in members:
                    errors.append("Missing required OOXML part: " + required)

            for name in sorted(members):
                lower = name.lower()
                if lower.endswith(".xml") or lower.endswith(".rels"):
                    raw = zf.read(name)
                    try:
                        root = ET.fromstring(raw)
                        xml_checked += 1
                    except ET.ParseError as exc:
                        errors.append("Malformed XML in " + name + ": " + str(exc))
                        continue

                    if lower.endswith(".rels"):
                        for rel in root.findall("{" + REL_NS + "}Relationship"):
                            if rel.attrib.get("TargetMode", "") == "External":
                                continue
                            target = rel.attrib.get("Target", "")
                            if not target or target.startswith("#"):
                                continue
                            resolved = _resolve_rel_target(name, target)
                            if resolved not in members:
                                errors.append(
                                    "Dangling internal relationship in "
                                    + name
                                    + " -> "
                                    + target
                                    + " (resolved: "
                                    + resolved
                                    + ")"
                                )
                elif lower.endswith(".xlsx"):
                    xlsx_checked += 1
                    xlsx_bytes = zf.read(name)
                    try:
                        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as xzf:
                            x_members = set(xzf.namelist())
                            for xname in sorted(x_members):
                                xl = xname.lower()
                                if xl.endswith(".xml") or xl.endswith(".rels"):
                                    try:
                                        ET.fromstring(xzf.read(xname))
                                        xml_checked += 1
                                    except ET.ParseError as exc:
                                        errors.append(
                                            "Malformed XML in embedded workbook "
                                            + name
                                            + "::"
                                            + xname
                                            + ": "
                                            + str(exc)
                                        )
                    except zipfile.BadZipFile as exc:
                        errors.append("Corrupt embedded .xlsx " + name + ": " + str(exc))
    except zipfile.BadZipFile as exc:
        errors.append("Corrupt PPTX archive: " + str(exc))

    return {
        "valid": len(errors) == 0,
        "xml_parts_checked": xml_checked,
        "xlsx_parts_checked": xlsx_checked,
        "errors": errors,
    }


def audit_zero_drift(
    baseline_pptx: Path,
    patched_pptx: Path,
    modified_slide_parts: Set[str],
    added_slide_parts: Set[str],
    deleted_slide_parts: Set[str],
) -> Dict[str, Any]:
    """Verify strict SHA-256 zero-drift on all untouched slides, slideMasters, slideLayouts, and themes."""
    base_h = compute_part_hashes(baseline_pptx)
    new_h = compute_part_hashes(patched_pptx)
    drift_violations: List[Dict[str, Any]] = []

    untouched_slides = sorted(
        set(base_h["slides"].keys()) - set(modified_slide_parts) - set(deleted_slide_parts)
    )
    for part in untouched_slides:
        expected = base_h["slides"][part]
        actual = new_h["slides"].get(part)
        if actual != expected:
            drift_violations.append(
                {
                    "category": "untouched_slide",
                    "part": part,
                    "expected_sha256": expected,
                    "actual_sha256": actual,
                }
            )

    # Reject unexpected extra slides not declared in added_slide_parts
    unexpected_slides = sorted(
        set(new_h["slides"].keys()) - set(base_h["slides"].keys()) - set(added_slide_parts)
    )
    for part in unexpected_slides:
        drift_violations.append(
            {
                "category": "unexpected_slide",
                "part": part,
                "expected_sha256": None,
                "actual_sha256": new_h["slides"].get(part),
            }
        )

    for category in ("slideMasters", "slideLayouts", "themes"):
        base_map = base_h[category]
        new_map = new_h[category]
        all_keys = sorted(set(base_map.keys()) | set(new_map.keys()))
        for part in all_keys:
            if base_map.get(part) != new_map.get(part):
                drift_violations.append(
                    {
                        "category": category,
                        "part": part,
                        "expected_sha256": base_map.get(part),
                        "actual_sha256": new_map.get(part),
                    }
                )

    return {
        "passed": len(drift_violations) == 0,
        "untouched_slides_checked": len(untouched_slides),
        "slide_masters_checked": len(base_h["slideMasters"]),
        "slide_layouts_checked": len(base_h["slideLayouts"]),
        "themes_checked": len(base_h["themes"]),
        "drift_violations": drift_violations,
        "baseline_hashes": {
            "slides": base_h["slides"],
            "slideMasters": base_h["slideMasters"],
            "slideLayouts": base_h["slideLayouts"],
            "themes": base_h["themes"],
        },
        "patched_hashes": {
            "slides": new_h["slides"],
            "slideMasters": new_h["slideMasters"],
            "slideLayouts": new_h["slideLayouts"],
            "themes": new_h["themes"],
        },
    }


def _slide_key_for_op(op: Dict[str, Any]) -> str:
    """Build a canonical key identifying a slide target within a non-structural segment."""
    if op.get("slide_part"):
        return "part:" + str(op["slide_part"]).lstrip("/")
    return "idx:" + str(op.get("slide_index", ""))


def coalesce_operations(operations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Group chart edits targeting the same (slide, shape_id) within each structural segment.

    This ensures multiple point edits on the same chart shape_id are applied and validated
    atomically against the final workbook & chart cache state while preserving exact
    execution ordering around structural slide operations (add/delete/reorder).
    """
    coalesced: List[Dict[str, Any]] = []
    segment: List[Dict[str, Any]] = []

    def _flush_segment() -> None:
        if not segment:
            return
        chart_batches: Dict[Tuple[str, str], Dict[str, Any]] = {}
        ordered_out: List[Dict[str, Any]] = []
        for op in segment:
            op_name = str(op.get("op", "")).strip()
            if op_name in ("update_chart", "update_chart_batch"):
                key = (_slide_key_for_op(op), str(op.get("shape_id", "")))
                if op_name == "update_chart_batch":
                    raw_edits = op.get("edits", [])
                    edits_list = list(raw_edits) if isinstance(raw_edits, list) else []
                else:
                    edit_item = {
                        k: v
                        for k, v in op.items()
                        if k not in ("op", "slide_index", "slide_part", "shape_id")
                    }
                    edits_list = [edit_item]
                if key not in chart_batches:
                    batch_op: Dict[str, Any] = {
                        "op": "update_chart_batch",
                        "shape_id": str(op.get("shape_id", "")),
                        "edits": list(edits_list),
                    }
                    if op.get("slide_part"):
                        batch_op["slide_part"] = op["slide_part"]
                    if "slide_index" in op:
                        batch_op["slide_index"] = op["slide_index"]
                    chart_batches[key] = batch_op
                    ordered_out.append(batch_op)
                else:
                    chart_batches[key]["edits"].extend(edits_list)
            else:
                ordered_out.append(op)
        coalesced.extend(ordered_out)
        segment.clear()

    for op in operations:
        op_name = str(op.get("op", "")).strip()
        if op_name in STRUCTURAL_OPS:
            _flush_segment()
            coalesced.append(op)
        else:
            segment.append(op)
    _flush_segment()
    return coalesced


def _clean_stale_version_snapshots(versions_dir: Path) -> None:
    """Remove prior vN.pptx snapshots inside versions_dir so reruns are idempotent."""
    assert_not_symlink(versions_dir)
    if not versions_dir.exists():
        return
    pattern = re.compile(r"^v[0-9]+\.pptx$")
    for item in versions_dir.iterdir():
        if item.is_symlink():
            raise ContractSecurityError("Symlink found inside versions directory: " + str(item))
        if item.is_file() and pattern.match(item.name):
            item.unlink()


def render_change_log(
    source_pptx: Path,
    patched_pptx: Path,
    baseline_sha256: str,
    patched_sha256: str,
    applied_steps: List[Dict[str, Any]],
    versions: List[Dict[str, Any]],
    autofit_stripped: Dict[str, int],
    zero_drift: Dict[str, Any],
    warnings: List[str],
) -> str:
    """Render deterministic Markdown change_log.md documenting every version step and SHA-256 check."""
    lines: List[str] = [
        "# Sonar Slide Patch Change Log",
        "",
        "- **Skill**: `" + SKILL_NAME + "` v" + SKILL_VERSION,
        "- **Baseline Deck**: `" + source_pptx.name + "` (`sha256: " + baseline_sha256 + "`)",
        "- **Patched Deck**: `" + patched_pptx.name + "` (`sha256: " + patched_sha256 + "`)",
        "- **Zero-Drift Audit**: `" + ("PASS" if zero_drift.get("passed") else "FAIL") + "`",
        "",
        "## Version Snapshots",
        "",
        "| Version | File | Step | SHA-256 |",
        "| --- | --- | --- | --- |",
    ]
    for ver in versions:
        lines.append(
            "| `"
            + ver["version"]
            + "` | `versions/"
            + ver["filename"]
            + "` | "
            + ver["label"]
            + " | `"
            + ver["sha256"][:16]
            + "...` |"
        )

    lines.extend(["", "## Applied Operations", ""])
    if not applied_steps:
        lines.append("- No surgical operations executed (baseline preserved verbatim).")
    else:
        for step in applied_steps:
            summary = step["summary"]
            lines.append("- **Step " + str(step["step_index"]) + "** (`" + step["op"] + "`): " + summary)

    lines.extend(["", "## Selective Autofit Stripping", ""])
    if not autofit_stripped:
        lines.append("- No modified or added slides required autofit stripping.")
    else:
        for sp, cnt in sorted(autofit_stripped.items()):
            lines.append("- `" + sp + "`: removed `" + str(cnt) + "` autofit tag(s)")

    lines.extend(
        [
            "",
            "## Zero-Drift Integrity Summary",
            "",
            "- Untouched slides verified: `" + str(zero_drift.get("untouched_slides_checked", 0)) + "`",
            "- Slide masters verified: `" + str(zero_drift.get("slide_masters_checked", 0)) + "`",
            "- Slide layouts verified: `" + str(zero_drift.get("slide_layouts_checked", 0)) + "`",
            "- Themes verified: `" + str(zero_drift.get("themes_checked", 0)) + "`",
            "- Drift violations: `" + str(len(zero_drift.get("drift_violations", []))) + "`",
        ]
    )

    if warnings:
        lines.extend(["", "## Advisories (Warnings)", ""])
        for w in warnings:
            lines.append("- " + w)

    lines.append("")
    return "\n".join(lines)


def render_reproduce_script(
    skill_root: Path,
    source_pptx: Path,
    spec_path: Path,
    expected_patched_sha256: str,
) -> str:
    """Render a deterministic, pure-stdlib reproduce.py script that replays the patch and checks SHA-256."""
    skill_root_lit = json.dumps(str(skill_root.resolve()))
    source_lit = json.dumps(str(source_pptx.resolve()))
    spec_lit = json.dumps(str(spec_path.resolve()))
    sha_lit = json.dumps(expected_patched_sha256)

    lines = [
        "import sys; sys.dont_write_bytecode = True",
        '"""Deterministic replay script generated by sonar-slide-patch."""',
        "",
        "import argparse",
        "import json",
        "from pathlib import Path",
        "",
        "DEFAULT_SKILL_ROOT = " + skill_root_lit,
        "DEFAULT_SOURCE_PPTX = " + source_lit,
        "DEFAULT_SPEC_JSON = " + spec_lit,
        "EXPECTED_PATCHED_SHA256 = " + sha_lit,
        "",
        "",
        "def main() -> int:",
        '    parser = argparse.ArgumentParser(description="Deterministically replay sonar-slide-patch.")',
        '    parser.add_argument("--skill-root", default=DEFAULT_SKILL_ROOT, help="Path to sonar-slide-patch skill root.")',
        '    parser.add_argument("--source", default=DEFAULT_SOURCE_PPTX, help="Baseline PPTX file.")',
        '    parser.add_argument("--spec", default=DEFAULT_SPEC_JSON, help="Patch specification JSON file.")',
        '    parser.add_argument("--out", default="", help="Optional output path for reproduced PPTX.")',
        '    parser.add_argument("--no-sha-check", action="store_true", help="Skip strict SHA-256 equality check against original build.")',
        "    args = parser.parse_args()",
        "",
        "    skill_root = Path(args.skill_root).resolve()",
        "    if str(skill_root) not in sys.path:",
        "        sys.path.insert(0, str(skill_root))",
        "",
        "    from core import cleanup_tempdir, make_safe_tempdir",
        "    from core.contract import load_json_file",
        "    from core.version_audit import apply_patch_spec, sha256_file, verify_patched_deck",
        "",
        "    source_path = Path(args.source).resolve()",
        "    spec_path = Path(args.spec).resolve()",
        "    spec_data = load_json_file(spec_path)",
        "    temp_work = make_safe_tempdir(prefix='sonar_repro_')",
        "    try:",
        "        out_path = Path(args.out).resolve() if args.out else (temp_work / 'reproduced.pptx')",
        "        manifest = apply_patch_spec(",
        "            source_pptx=source_path,",
        "            patch_spec=spec_data,",
        "            work_dir=temp_work,",
        "            out_pptx=out_path,",
        "            spec_path=spec_path,",
        "            emit_reproduce=False,",
        "        )",
        "        verify_report = verify_patched_deck(",
        "            baseline_pptx=source_path,",
        "            patched_pptx=out_path,",
        "            patch_spec=spec_data,",
        "            manifest=manifest,",
        "        )",
        "        actual_sha = sha256_file(out_path)",
        "        sha_match = (actual_sha == EXPECTED_PATCHED_SHA256) or args.no_sha_check",
        "        result = {",
        '            "reproduced_sha256": actual_sha,',
        '            "expected_sha256": EXPECTED_PATCHED_SHA256,',
        '            "sha256_match": sha_match,',
        '            "verify_passed": bool(verify_report.get("passed", False)),',
        "        }",
        "        print(json.dumps(result, indent=2))",
        "        return 0 if (verify_report.get('passed', False) and sha_match) else 2",
        "    finally:",
        "        cleanup_tempdir(temp_work)",
        "",
        "",
        'if __name__ == "__main__":',
        "    sys.exit(main())",
        "",
    ]
    return "\n".join(lines)


def _summarize_step_result(res: Dict[str, Any]) -> str:
    """Create a concise human-readable summary string for change_log.md."""
    op = res.get("op", "")
    if op == "replace_text":
        return (
            "slide `"
            + str(res.get("slide_part"))
            + "` shape `"
            + str(res.get("shape_id"))
            + "`: `"
            + str(res.get("old_text"))
            + "` -> `"
            + str(res.get("new_text"))
            + "` (x"
            + str(res.get("replacements", 1))
            + ")"
        )
    if op == "update_table_cell":
        return (
            "slide `"
            + str(res.get("slide_part"))
            + "` table shape `"
            + str(res.get("shape_id"))
            + "` cell ("
            + str(res.get("row"))
            + ","
            + str(res.get("col"))
            + "): `"
            + str(res.get("old_text"))
            + "` -> `"
            + str(res.get("new_text"))
            + "`"
        )
    if op == "update_chart_batch":
        return (
            "slide `"
            + str(res.get("slide_part"))
            + "` chart shape `"
            + str(res.get("shape_id"))
            + "`: synced "
            + str(len(res.get("applied", [])))
            + " edit(s) across `"
            + str(res.get("chart_part"))
            + "` & `"
            + str(res.get("embedded_xlsx_part"))
            + "` ("
            + str(res.get("formula_cells_preserved", 0))
            + " formula cell(s) preserved)"
        )
    if op == "update_notes":
        verb = "created" if res.get("created_notes_slide") else "updated"
        return (
            verb
            + " notes `"
            + str(res.get("notes_part"))
            + "` for slide `"
            + str(res.get("slide_part"))
            + "`"
        )
    if op == "reorder_slides":
        return "reordered slides to `" + str(res.get("new_order")) + "`"
    if op == "delete_slide":
        return "deleted slide `" + str(res.get("deleted_slide_part")) + "`"
    if op == "add_slide":
        return (
            "added slide `"
            + str(res.get("added_slide_part"))
            + "` titled `"
            + str(res.get("title"))
            + "`"
        )
    if op == "replace_image":
        return (
            "slide `"
            + str(res.get("slide_part"))
            + "` picture shape `"
            + str(res.get("shape_id"))
            + "` -> `"
            + str(res.get("media_part"))
            + "`"
        )
    if op == "strip_autofit":
        return "stripped " + str(res.get("total_removed", 0)) + " autofit tag(s) on modified/added slides"
    return json.dumps(res, sort_keys=True)


def apply_patch_spec(
    source_pptx: Path,
    patch_spec: Dict[str, Any],
    work_dir: Path,
    out_pptx: Optional[Path] = None,
    spec_path: Optional[Path] = None,
    emit_reproduce: bool = True,
) -> Dict[str, Any]:
    """Execute a patch specification cleanly, emitting v0..vK snapshots, change_log.md, and reproduce.py."""
    assert_not_symlink(source_pptx)
    assert_not_symlink(work_dir)
    if out_pptx is not None:
        assert_not_symlink(out_pptx)

    work_dir.mkdir(parents=True, exist_ok=True)
    versions_dir = work_dir / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    _clean_stale_version_snapshots(versions_dir)

    baseline_bytes = source_pptx.read_bytes()
    baseline_sha = hashlib.sha256(baseline_bytes).hexdigest()
    v0_path = assert_safe_path(versions_dir, Path("v0.pptx"), allow_missing=True)
    atomic_write_bytes(v0_path, baseline_bytes)
    backup_path = assert_safe_path(work_dir, Path("starting_deck_backup.pptx"), allow_missing=True)
    atomic_write_bytes(backup_path, baseline_bytes)

    versions_log: List[Dict[str, Any]] = [
        {
            "version": "v0",
            "filename": "v0.pptx",
            "label": "baseline",
            "sha256": baseline_sha,
        }
    ]

    pkg = PptxPackage(source_pptx)
    raw_ops = patch_spec.get("operations", [])
    if not isinstance(raw_ops, list):
        raise OoxmlEditError("patch_spec['operations'] must be a list.")

    coalesced_ops = coalesce_operations(raw_ops)
    applied_steps: List[Dict[str, Any]] = []
    step_num = 0

    for op in coalesced_ops:
        op_name = str(op.get("op", "")).strip()
        if op_name == "replace_text":
            res = pkg.apply_replace_text(op)
        elif op_name == "update_table_cell":
            res = pkg.apply_update_table_cell(op)
        elif op_name == "update_chart_batch":
            slide_part = pkg.resolve_slide_part(op)
            res = pkg.apply_chart_edits_for_shape(
                slide_part=slide_part,
                shape_id=str(op["shape_id"]),
                edits=list(op.get("edits", [])),
            )
        elif op_name == "update_notes":
            res = pkg.apply_update_notes(op)
        elif op_name == "reorder_slides":
            res = pkg.apply_reorder_slides(op)
        elif op_name == "delete_slide":
            res = pkg.apply_delete_slide(op)
        elif op_name == "add_slide":
            res = pkg.apply_add_slide(op)
        elif op_name == "replace_image":
            res = pkg.apply_replace_image(op)
        else:
            raise OoxmlEditError("Unsupported patch operation: '" + op_name + "'")

        step_num += 1
        snap_name = "v" + str(step_num) + ".pptx"
        snap_path = assert_safe_path(versions_dir, Path(snap_name), allow_missing=True)
        snap_bytes = pkg.to_bytes()
        atomic_write_bytes(snap_path, snap_bytes)
        snap_sha = hashlib.sha256(snap_bytes).hexdigest()

        applied_steps.append(
            {
                "step_index": step_num,
                "version": "v" + str(step_num),
                "op": op_name,
                "result": res,
                "summary": _summarize_step_result(res),
            }
        )
        versions_log.append(
            {
                "version": "v" + str(step_num),
                "filename": snap_name,
                "label": op_name,
                "sha256": snap_sha,
            }
        )

    # Selective autofit strip ONLY on modified/added slides
    autofit_stripped = pkg.apply_selective_autofit_strip()
    total_autofit_removed = sum(autofit_stripped.values())
    if total_autofit_removed > 0:
        step_num += 1
        snap_name = "v" + str(step_num) + ".pptx"
        snap_path = assert_safe_path(versions_dir, Path(snap_name), allow_missing=True)
        snap_bytes = pkg.to_bytes()
        atomic_write_bytes(snap_path, snap_bytes)
        snap_sha = hashlib.sha256(snap_bytes).hexdigest()
        af_res = {
            "op": "strip_autofit",
            "removed_by_slide": autofit_stripped,
            "total_removed": total_autofit_removed,
        }
        applied_steps.append(
            {
                "step_index": step_num,
                "version": "v" + str(step_num),
                "op": "strip_autofit",
                "result": af_res,
                "summary": _summarize_step_result(af_res),
            }
        )
        versions_log.append(
            {
                "version": "v" + str(step_num),
                "filename": snap_name,
                "label": "strip_autofit",
                "sha256": snap_sha,
            }
        )

    patched_path = out_pptx if out_pptx is not None else (work_dir / "patched.pptx")
    pkg.save(patched_path)
    patched_sha = sha256_file(patched_path)

    # Persist spec copy in work_dir when spec_path is absent so reproduce.py always has a file
    effective_spec_path = spec_path
    if effective_spec_path is None:
        effective_spec_path = work_dir / "applied_patch_spec.json"
        atomic_write_json(effective_spec_path, patch_spec)

    zero_drift = audit_zero_drift(
        baseline_pptx=source_pptx,
        patched_pptx=patched_path,
        modified_slide_parts=pkg.modified_slide_parts,
        added_slide_parts=pkg.added_slide_parts,
        deleted_slide_parts=pkg.deleted_slide_parts,
    )

    warnings: List[str] = []
    lib_probe = probe_optional_libraries()
    missing_libs = [k for k, v in sorted(lib_probe.items()) if not v]
    if missing_libs:
        warnings.append(
            "Pure-stdlib OOXML mode active (optional libraries not installed: "
            + ", ".join(missing_libs)
            + ")."
        )

    change_log_text = render_change_log(
        source_pptx=source_pptx,
        patched_pptx=patched_path,
        baseline_sha256=baseline_sha,
        patched_sha256=patched_sha,
        applied_steps=applied_steps,
        versions=versions_log,
        autofit_stripped=autofit_stripped,
        zero_drift=zero_drift,
        warnings=warnings,
    )
    change_log_path = work_dir / "change_log.md"
    atomic_write_text(change_log_path, change_log_text)

    reproduce_path = work_dir / "reproduce.py"
    if emit_reproduce:
        skill_root = Path(__file__).resolve().parent.parent
        repro_src = render_reproduce_script(
            skill_root=skill_root,
            source_pptx=source_pptx,
            spec_path=effective_spec_path,
            expected_patched_sha256=patched_sha,
        )
        atomic_write_text(reproduce_path, repro_src)

    manifest: Dict[str, Any] = {
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "case_id": patch_spec.get("case_id"),
        "source_pptx": str(source_pptx.resolve()),
        "starting_deck_backup_path": str(backup_path.resolve()),
        "patched_pptx": str(patched_path.resolve()),
        "spec_path": str(effective_spec_path.resolve()),
        "baseline_sha256": baseline_sha,
        "patched_sha256": patched_sha,
        "modified_slide_parts": sorted(pkg.modified_slide_parts),
        "added_slide_parts": sorted(pkg.added_slide_parts),
        "deleted_slide_parts": sorted(pkg.deleted_slide_parts),
        "autofit_stripped": autofit_stripped,
        "versions": versions_log,
        "applied_steps": applied_steps,
        "change_log_path": str(change_log_path.resolve()),
        "reproduce_path": str(reproduce_path.resolve()) if emit_reproduce else None,
        "warnings": warnings,
    }
    atomic_write_json(work_dir / "patch_manifest.json", manifest)
    return manifest


def _collect_slide_hyperlinks(slide_entry: Dict[str, Any]) -> Dict[str, List[str]]:
    """Collect hyperlink targets keyed by shape_id on a single inspected slide."""
    by_shape: Dict[str, List[str]] = {}
    for sh in slide_entry.get("shapes", []):
        if sh.get("kind") != "text":
            continue
        links: List[str] = []
        for para in sh.get("paragraphs", []):
            for r in para.get("runs", []):
                if r.get("hyperlink_rid"):
                    links.append(str(r.get("hyperlink_target") or r.get("hyperlink_rid")))
        if links:
            by_shape[str(sh.get("shape_id", ""))] = links
    return by_shape


def _count_slidenum_fields(slide_entry: Dict[str, Any]) -> int:
    """Count dynamic <a:fld type='slidenum'> elements on an inspected slide."""
    count = 0
    for sh in slide_entry.get("shapes", []):
        if sh.get("kind") != "text":
            continue
        for para in sh.get("paragraphs", []):
            for fld in para.get("fields", []):
                if str(fld.get("type", "")).lower() == "slidenum":
                    count += 1
    return count


def _find_shape(slide_entry: Dict[str, Any], shape_id: str) -> Optional[Dict[str, Any]]:
    for sh in slide_entry.get("shapes", []):
        if str(sh.get("shape_id", "")) == str(shape_id):
            return sh
    return None


def render_pptx_previews(
    pptx_path: Path,
    previews_dir: Path,
    timeout_seconds: int = 120,
    dpi: int = 150,
) -> Dict[str, Any]:
    """
    Optionally render patched PPTX to persistent PDF and per-slide PNGs under previews_dir.

    Strictly non-blocking: missing LibreOffice (soffice/libreoffice) or PyMuPDF (pymupdf/fitz),
    or any render error, records ONLY soft advisories in warnings[] and never raises.
    """
    assert_not_symlink(pptx_path)
    assert_not_symlink(previews_dir)

    warnings: List[str] = []
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_bin:
        warnings.append(
            "Visual preview advisory: LibreOffice (soffice/libreoffice) not available; "
            "skipped PDF/PNG preview rendering."
        )
        return {
            "rendered": False,
            "pdf_path": None,
            "png_paths": [],
            "slide_count": 0,
            "warnings": warnings,
        }

    previews_dir.mkdir(parents=True, exist_ok=True)
    target_pdf = assert_safe_path(previews_dir, Path("patched_preview.pdf"), allow_missing=True)
    profile_dir = make_safe_tempdir(prefix="sonar_lo_prof_")
    try:
        profile_uri = profile_dir.resolve().as_uri()
        cmd = [
            soffice_bin,
            "--headless",
            "--norestore",
            "--nolockcheck",
            "-env:UserInstallation=" + profile_uri,
            "--convert-to",
            "pdf",
            "--outdir",
            str(previews_dir.resolve()),
            str(pptx_path.resolve()),
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        raw_pdf = previews_dir / (pptx_path.stem + ".pdf")
        if proc.returncode != 0 or not raw_pdf.exists():
            detail = (proc.stderr or proc.stdout or "").strip()[:240]
            warnings.append(
                "Visual preview advisory: LibreOffice PDF export failed (rc="
                + str(proc.returncode)
                + (": " + detail if detail else "")
                + ")."
            )
            return {
                "rendered": False,
                "pdf_path": None,
                "png_paths": [],
                "slide_count": 0,
                "warnings": warnings,
            }

        if raw_pdf.resolve() != target_pdf.resolve():
            atomic_write_bytes(target_pdf, raw_pdf.read_bytes())
            try:
                raw_pdf.unlink()
            except OSError:
                pass
    except (OSError, subprocess.SubprocessError) as exc:
        warnings.append("Visual preview advisory: LibreOffice invocation failed: " + str(exc))
        return {
            "rendered": False,
            "pdf_path": None,
            "png_paths": [],
            "slide_count": 0,
            "warnings": warnings,
        }
    finally:
        cleanup_tempdir(profile_dir)

    # Render persisted slide_XX.png images using PyMuPDF if available
    pymupdf_mod: Any = None
    try:
        import pymupdf as _pm  # type: ignore

        pymupdf_mod = _pm
    except ImportError:
        import importlib

        try:
            pymupdf_mod = importlib.import_module("fitz")
        except ImportError:
            pymupdf_mod = None

    if pymupdf_mod is None:
        warnings.append(
            "Visual preview advisory: PDF persisted at "
            + str(target_pdf)
            + "; PyMuPDF (pymupdf/fitz) not installed, skipped slide PNG export."
        )
        return {
            "rendered": True,
            "pdf_path": str(target_pdf.resolve()),
            "png_paths": [],
            "slide_count": 0,
            "warnings": warnings,
        }

    png_paths: List[str] = []
    try:
        # Remove stale slide_*.png from previous runs so reruns stay clean and idempotent
        for stale in previews_dir.iterdir():
            if stale.is_file() and re.match(r"^slide_[0-9]+\.png$", stale.name):
                try:
                    stale.unlink()
                except OSError:
                    pass

        zoom = float(dpi) / 72.0
        matrix = pymupdf_mod.Matrix(zoom, zoom)
        doc = pymupdf_mod.open(str(target_pdf))
        try:
            for page_idx, page in enumerate(doc, start=1):
                png_name = "slide_%02d.png" % page_idx
                png_target = assert_safe_path(previews_dir, Path(png_name), allow_missing=True)
                pix = page.get_pixmap(matrix=matrix)
                pix.save(str(png_target))
                png_paths.append(str(png_target.resolve()))
        finally:
            doc.close()
    except Exception as exc:
        warnings.append("Visual preview advisory: PyMuPDF PNG export failed: " + str(exc))

    return {
        "rendered": True,
        "pdf_path": str(target_pdf.resolve()),
        "png_paths": png_paths,
        "slide_count": len(png_paths),
        "warnings": warnings,
    }


def verify_patched_deck(
    baseline_pptx: Path,
    patched_pptx: Path,
    patch_spec: Dict[str, Any],
    manifest: Optional[Dict[str, Any]] = None,
    previews_dir: Optional[Path] = None,
    render_previews: bool = False,
) -> Dict[str, Any]:
    """
    Perform independent reopened read-back verification and strict SHA-256 zero-drift audit.

    Validates:
    - XML well-formedness & internal relationship integrity (PPTX + embedded .xlsx)
    - Strict SHA-256 zero-drift on all untouched slides, slideMasters, slideLayouts, themes
    - Selective autofit stripping (normAutofit/spAutoFit == 0 on modified/added slides)
    - Hyperlink (<a:hlinkClick>) and dynamic slide-number (<a:fld type="slidenum">) preservation
    - Reopened final-state evidence matching for text, table, multi-point chart+xlsx, notes, reorder/delete/add
    - Embedded .xlsx formula cell survival
    """
    assert_not_symlink(baseline_pptx)
    assert_not_symlink(patched_pptx)

    blockers: List[str] = []
    warnings: List[str] = []
    readback_checks: List[Dict[str, Any]] = []

    xml_integrity = check_archive_xml_integrity(patched_pptx)
    if not xml_integrity["valid"]:
        for err in xml_integrity["errors"]:
            blockers.append("XML integrity error: " + err)

    base_info = inspect_pptx(baseline_pptx)
    patched_info = inspect_pptx(patched_pptx)

    base_by_part: Dict[str, Dict[str, Any]] = {
        s["slide_part"]: s for s in base_info["slides"]
    }
    patched_by_part: Dict[str, Dict[str, Any]] = {
        s["slide_part"]: s for s in patched_info["slides"]
    }

    # Determine expected modified/added/deleted slides
    if manifest is not None:
        modified_slides: Set[str] = set(manifest.get("modified_slide_parts", []))
        added_slides: Set[str] = set(manifest.get("added_slide_parts", []))
        deleted_slides: Set[str] = set(manifest.get("deleted_slide_parts", []))
    else:
        modified_slides = set()
        added_slides = set(patched_by_part.keys()) - set(base_by_part.keys())
        deleted_slides = set(base_by_part.keys()) - set(patched_by_part.keys())
        sim_order = [s["slide_part"] for s in base_info["slides"]]
        for op in patch_spec.get("operations", []):
            op_name = str(op.get("op", ""))
            if op_name in ("replace_text", "update_table_cell", "replace_image"):
                if op.get("slide_part"):
                    modified_slides.add(str(op["slide_part"]).lstrip("/"))
                elif "slide_index" in op:
                    idx = int(op["slide_index"]) - 1
                    if 0 <= idx < len(sim_order):
                        modified_slides.add(sim_order[idx])

    zero_drift = audit_zero_drift(
        baseline_pptx=baseline_pptx,
        patched_pptx=patched_pptx,
        modified_slide_parts=modified_slides,
        added_slide_parts=added_slides,
        deleted_slide_parts=deleted_slides,
    )
    if not zero_drift["passed"]:
        for v in zero_drift["drift_violations"]:
            blockers.append(
                "Zero-drift SHA-256 violation on "
                + v["category"]
                + " '"
                + str(v["part"])
                + "'."
            )

    # Selective autofit verification on surviving modified & added slides
    autofit_checks: Dict[str, Dict[str, int]] = {}
    for sp in sorted((modified_slides | added_slides) - deleted_slides):
        s_entry = patched_by_part.get(sp)
        if s_entry is None:
            continue
        af = s_entry.get("autofit", {"normAutofit": 0, "spAutoFit": 0})
        autofit_checks[sp] = af
        if af.get("normAutofit", 0) > 0 or af.get("spAutoFit", 0) > 0:
            blockers.append(
                "Autofit not stripped on modified/added slide '"
                + sp
                + "' (normAutofit="
                + str(af.get("normAutofit", 0))
                + ", spAutoFit="
                + str(af.get("spAutoFit", 0))
                + ")."
            )

    # Hyperlink and dynamic slidenum preservation checks on surviving baseline slides
    for sp, base_slide in sorted(base_by_part.items()):
        if sp in deleted_slides or sp not in patched_by_part:
            continue
        pat_slide = patched_by_part[sp]
        base_flds = _count_slidenum_fields(base_slide)
        pat_flds = _count_slidenum_fields(pat_slide)
        if pat_flds < base_flds:
            blockers.append(
                "Dynamic <a:fld type='slidenum'> dropped on '"
                + sp
                + "' (baseline="
                + str(base_flds)
                + ", patched="
                + str(pat_flds)
                + ")."
            )

        base_links = _collect_slide_hyperlinks(base_slide)
        pat_links = _collect_slide_hyperlinks(pat_slide)
        for sid, expected_targets in base_links.items():
            actual_targets = pat_links.get(sid, [])
            for target_url in expected_targets:
                if target_url not in actual_targets:
                    blockers.append(
                        "Hyperlink '"
                        + target_url
                        + "' lost on slide '"
                        + sp
                        + "' shape_id="
                        + sid
                        + "."
                    )

    # Simulate operation stream to build FINAL expected read-back state
    sim_order = [s["slide_part"] for s in base_info["slides"]]
    added_parts_from_manifest: List[str] = []
    if manifest is not None:
        for st in manifest.get("applied_steps", []):
            if st.get("op") == "add_slide":
                ap = st.get("result", {}).get("added_slide_part")
                if ap:
                    added_parts_from_manifest.append(ap)
    added_cursor = 0
    extra_added_candidates = sorted(set(patched_by_part.keys()) - set(base_by_part.keys()))

    text_expectations: List[Dict[str, Any]] = []
    table_final: Dict[Tuple[str, str, int, int], str] = {}
    chart_point_final: Dict[Tuple[str, str, int, str, int], str] = {}
    chart_cell_final: Dict[Tuple[str, str, str, str], str] = {}
    notes_final: Dict[str, str] = {}
    image_final: Dict[Tuple[str, str], str] = {}
    deleted_expected: List[str] = []
    added_expected: List[Dict[str, Any]] = []
    reorder_checked = False

    def _sim_resolve_slide(op_item: Dict[str, Any]) -> Optional[str]:
        if op_item.get("slide_part"):
            return str(op_item["slide_part"]).lstrip("/")
        if "slide_index" in op_item:
            idx = int(op_item["slide_index"]) - 1
            if 0 <= idx < len(sim_order):
                return sim_order[idx]
        return None

    for op in patch_spec.get("operations", []):
        op_name = str(op.get("op", "")).strip()
        if op_name == "replace_text":
            sp = _sim_resolve_slide(op)
            if sp:
                sid = str(op["shape_id"])
                old_s = normalize_value_str(op["old_text"])
                new_s = normalize_value_str(op["new_text"])
                # Mark prior expectation superseded if this edit replaces its new_text
                for prev in text_expectations:
                    if prev["slide_part"] == sp and prev["shape_id"] == sid and prev["new_text"] == old_s:
                        prev["superseded"] = True
                text_expectations.append(
                    {
                        "slide_part": sp,
                        "shape_id": sid,
                        "old_text": old_s,
                        "new_text": new_s,
                        "superseded": False,
                    }
                )
        elif op_name == "update_table_cell":
            sp = _sim_resolve_slide(op)
            if sp:
                raw_new = op["new_text"] if "new_text" in op else op.get("new_value")
                table_final[(sp, str(op["shape_id"]), int(op["row"]), int(op["col"]))] = (
                    normalize_value_str(raw_new)
                )
        elif op_name in ("update_chart", "update_chart_batch"):
            sp = _sim_resolve_slide(op)
            if sp:
                sid = str(op["shape_id"])
                edits_seq = (
                    list(op.get("edits", []))
                    if op_name == "update_chart_batch"
                    else [
                        {
                            k: v
                            for k, v in op.items()
                            if k not in ("op", "slide_index", "slide_part", "shape_id")
                        }
                    ]
                )
                base_slide = base_by_part.get(sp)
                base_chart_sh = _find_shape(base_slide, sid) if base_slide else None
                base_chart_meta = base_chart_sh.get("chart") if base_chart_sh else None
                for ed in edits_seq:
                    target = str(ed.get("target", "val")).lower()
                    new_str = normalize_value_str(ed.get("new_value"))
                    s_idx = int(ed.get("series_index", 0))
                    p_idx = int(ed.get("point_index", 0))
                    if target == "series_name":
                        p_idx = 0
                    if target == "cell":
                        raw_ref = str(ed.get("cell_ref", "")).strip()
                        if "!" in raw_ref:
                            sh_name, coords = parse_excel_range(raw_ref)
                            c_coord = coords[0]
                        else:
                            wb_sheets = (
                                base_chart_meta["workbook"]["sheets"]
                                if (base_chart_meta and base_chart_meta.get("workbook"))
                                else {}
                            )
                            sh_name = ed.get("sheet") or (
                                next(iter(wb_sheets.keys())) if wb_sheets else "Sheet1"
                            )
                            _, _, c_coord = parse_cell_ref(raw_ref)
                        chart_cell_final[(sp, sid, sh_name, c_coord)] = new_str
                        # Also update any chart cache point referencing this cell
                        if base_chart_meta:
                            for ser_i, ser_meta in enumerate(base_chart_meta.get("series", [])):
                                for b_key, t_kind in (("values", "val"), ("categories", "cat"), ("tx", "series_name")):
                                    b_formula = ser_meta.get(b_key, {}).get("formula")
                                    if b_formula:
                                        try:
                                            b_sh, b_coords = parse_excel_range(b_formula)
                                            if b_sh == sh_name:
                                                for idx_c, coord_c in enumerate(b_coords):
                                                    if coord_c == c_coord:
                                                        chart_point_final[(sp, sid, ser_i, t_kind, idx_c)] = new_str
                                        except Exception:
                                            pass
                    else:
                        chart_point_final[(sp, sid, s_idx, target, p_idx)] = new_str
                        # Resolve corresponding workbook cell from chart metadata
                        if base_chart_meta and s_idx < len(base_chart_meta.get("series", [])):
                            ser_meta = base_chart_meta["series"][s_idx]
                            bucket_key = (
                                "values"
                                if target == "val"
                                else ("categories" if target == "cat" else "tx")
                            )
                            bucket = ser_meta.get(bucket_key, {})
                            formula = bucket.get("formula")
                            resolved_sh = None
                            resolved_coord = None
                            if ed.get("cell_ref"):
                                raw_ref = str(ed["cell_ref"]).strip()
                                if "!" in raw_ref:
                                    resolved_sh, coords = parse_excel_range(raw_ref)
                                    resolved_coord = coords[0]
                                else:
                                    resolved_sh = bucket.get("sheet") or "Sheet1"
                                    _, _, resolved_coord = parse_cell_ref(raw_ref)
                            elif formula:
                                resolved_sh, coords = parse_excel_range(formula)
                                if 0 <= p_idx < len(coords):
                                    resolved_coord = coords[p_idx]
                            if resolved_sh and resolved_coord:
                                chart_cell_final[(sp, sid, resolved_sh, resolved_coord)] = new_str
                                # Sync sibling series referencing the same Excel cell (e.g., shared category axis)
                                for ser_i, s_m in enumerate(base_chart_meta.get("series", [])):
                                    for b_key, t_kind in (("values", "val"), ("categories", "cat"), ("tx", "series_name")):
                                        b_formula = s_m.get(b_key, {}).get("formula")
                                        if b_formula:
                                            try:
                                                b_sh, b_coords = parse_excel_range(b_formula)
                                                if b_sh == resolved_sh:
                                                    for idx_c, coord_c in enumerate(b_coords):
                                                        if coord_c == resolved_coord:
                                                            chart_point_final[(sp, sid, ser_i, t_kind, idx_c)] = new_str
                                            except Exception:
                                                pass
        elif op_name == "update_notes":
            sp = _sim_resolve_slide(op)
            if sp:
                mode = str(op.get("mode", "replace")).lower()
                text_val = normalize_value_str(op.get("text", op.get("new_text", "")))
                if mode == "append":
                    prev_text = notes_final.get(
                        sp, base_by_part.get(sp, {}).get("notes_text", "")
                    )
                    notes_final[sp] = (prev_text + "\n" + text_val).strip() if prev_text else text_val
                else:
                    notes_final[sp] = text_val
        elif op_name == "reorder_slides":
            new_order = [int(x) for x in op["new_order"]]
            if sorted(new_order) == list(range(1, len(sim_order) + 1)):
                sim_order = [sim_order[i - 1] for i in new_order]
                reorder_checked = True
        elif op_name == "delete_slide":
            sp = _sim_resolve_slide(op)
            if sp and sp in sim_order:
                sim_order.remove(sp)
                deleted_expected.append(sp)
        elif op_name == "add_slide":
            new_sp = None
            if added_cursor < len(added_parts_from_manifest):
                new_sp = added_parts_from_manifest[added_cursor]
            elif added_cursor < len(extra_added_candidates):
                new_sp = extra_added_candidates[added_cursor]
            added_cursor += 1
            if new_sp:
                insert_at = op.get("insert_at")
                if insert_at is not None:
                    pos = max(0, min(int(insert_at) - 1, len(sim_order)))
                    sim_order.insert(pos, new_sp)
                else:
                    sim_order.append(new_sp)
                added_expected.append(
                    {
                        "slide_part": new_sp,
                        "title": normalize_value_str(op.get("title", "Deep-Sea Observation Update")),
                        "notes": op.get("notes"),
                    }
                )
                if op.get("notes") is not None and str(op.get("notes")).strip():
                    notes_final[new_sp] = normalize_value_str(op.get("notes"))
        elif op_name == "replace_image":
            sp = _sim_resolve_slide(op)
            raw_img = op.get("image_path") or op.get("new_image") or op.get("path")
            if sp and raw_img and Path(str(raw_img)).is_file():
                sid_key = str(op.get("shape_id") or "")
                image_final[(sp, sid_key)] = sha256_file(Path(str(raw_img)))

    # Execute read-back checks against reopened patched_info
    # 1. Text expectations
    for exp in text_expectations:
        if exp["superseded"] or exp["slide_part"] in deleted_slides:
            continue
        s_entry = patched_by_part.get(exp["slide_part"])
        sh = _find_shape(s_entry, exp["shape_id"]) if s_entry else None
        actual_text = sh.get("text", "") if sh else ""
        ok = exp["new_text"] in actual_text
        readback_checks.append(
            {
                "kind": "replace_text",
                "slide_part": exp["slide_part"],
                "shape_id": exp["shape_id"],
                "expected": exp["new_text"],
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(
                "Read-back mismatch for replace_text on "
                + exp["slide_part"]
                + " shape_id="
                + exp["shape_id"]
                + ": expected substring '"
                + exp["new_text"]
                + "'."
            )

    # 2. Table cell expectations
    for (sp, sid, row_i, col_i), exp_val in sorted(table_final.items()):
        if sp in deleted_slides:
            continue
        s_entry = patched_by_part.get(sp)
        sh = _find_shape(s_entry, sid) if s_entry else None
        actual_val = None
        if sh and sh.get("kind") == "table":
            cells = sh.get("cells", [])
            if 0 <= row_i < len(cells) and 0 <= col_i < len(cells[row_i]):
                actual_val = cells[row_i][col_i]
        ok = actual_val is not None and values_match(actual_val, exp_val)
        readback_checks.append(
            {
                "kind": "update_table_cell",
                "slide_part": sp,
                "shape_id": sid,
                "row": row_i,
                "col": col_i,
                "expected": exp_val,
                "actual": actual_val,
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(
                "Read-back mismatch for table cell ("
                + str(row_i)
                + ","
                + str(col_i)
                + ") on "
                + sp
                + " shape_id="
                + sid
                + ": expected '"
                + exp_val
                + "', got '"
                + str(actual_val)
                + "'."
            )

    # 3. Chart XML cache final-state expectations
    for (sp, sid, s_idx, target, p_idx), exp_val in sorted(chart_point_final.items()):
        if sp in deleted_slides:
            continue
        s_entry = patched_by_part.get(sp)
        sh = _find_shape(s_entry, sid) if s_entry else None
        chart_meta = sh.get("chart") if (sh and sh.get("kind") == "chart") else None
        actual_val = None
        if chart_meta and s_idx < len(chart_meta.get("series", [])):
            ser_meta = chart_meta["series"][s_idx]
            bucket_key = (
                "values"
                if target == "val"
                else ("categories" if target == "cat" else "tx")
            )
            for pt in ser_meta.get(bucket_key, {}).get("points", []):
                if int(pt["idx"]) == p_idx:
                    actual_val = pt["value"]
                    break
        ok = actual_val is not None and values_match(actual_val, exp_val)
        readback_checks.append(
            {
                "kind": "chart_xml_cache",
                "slide_part": sp,
                "shape_id": sid,
                "series_index": s_idx,
                "target": target,
                "point_index": p_idx,
                "expected": exp_val,
                "actual": actual_val,
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(
                "Read-back mismatch for chart XML cache on "
                + sp
                + " shape_id="
                + sid
                + " series="
                + str(s_idx)
                + " "
                + target
                + "["
                + str(p_idx)
                + "]: expected '"
                + exp_val
                + "', got '"
                + str(actual_val)
                + "'."
            )

    # 4. Embedded .xlsx workbook final-state expectations
    for (sp, sid, sh_name, c_coord), exp_val in sorted(chart_cell_final.items()):
        if sp in deleted_slides:
            continue
        s_entry = patched_by_part.get(sp)
        sh = _find_shape(s_entry, sid) if s_entry else None
        chart_meta = sh.get("chart") if (sh and sh.get("kind") == "chart") else None
        actual_val = None
        if chart_meta and chart_meta.get("workbook"):
            cell_rec = (
                chart_meta["workbook"]
                .get("sheets", {})
                .get(sh_name, {})
                .get("cells", {})
                .get(c_coord)
            )
            if cell_rec is not None:
                actual_val = cell_rec.get("value")
        ok = actual_val is not None and values_match(actual_val, exp_val)
        readback_checks.append(
            {
                "kind": "embedded_xlsx_cell",
                "slide_part": sp,
                "shape_id": sid,
                "sheet": sh_name,
                "cell": c_coord,
                "expected": exp_val,
                "actual": actual_val,
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(
                "Read-back mismatch for embedded .xlsx cell "
                + sh_name
                + "!"
                + c_coord
                + " on "
                + sp
                + " shape_id="
                + sid
                + ": expected '"
                + exp_val
                + "', got '"
                + str(actual_val)
                + "'."
            )

    # 5. Formula cell survival across all non-deleted slides
    base_formulas = {
        (fc["slide_part"], fc["shape_id"], fc["sheet"], fc["cell"]): fc["formula"]
        for fc in base_info.get("formula_cells", [])
        if fc["slide_part"] not in deleted_slides
    }
    patched_formulas = {
        (fc["slide_part"], fc["shape_id"], fc["sheet"], fc["cell"]): fc["formula"]
        for fc in patched_info.get("formula_cells", [])
    }
    formula_violations: List[str] = []
    for fkey, orig_expr in sorted(base_formulas.items()):
        if patched_formulas.get(fkey) != orig_expr:
            msg = (
                "Formula cell modified or lost: "
                + fkey[0]
                + " shape="
                + fkey[1]
                + " "
                + fkey[2]
                + "!"
                + fkey[3]
            )
            formula_violations.append(msg)
            blockers.append(msg)

    # 6. Notes expectations
    for sp, exp_notes in sorted(notes_final.items()):
        if sp in deleted_slides:
            continue
        s_entry = patched_by_part.get(sp)
        has_notes = bool(s_entry and s_entry.get("has_notes"))
        actual_notes = s_entry.get("notes_text", "") if s_entry else ""
        ok = has_notes and (actual_notes.strip() == exp_notes.strip())
        readback_checks.append(
            {
                "kind": "update_notes",
                "slide_part": sp,
                "has_notes": has_notes,
                "expected": exp_notes,
                "actual": actual_notes,
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(
                "Read-back mismatch for notes on "
                + sp
                + ": has_notes="
                + str(has_notes)
                + ", expected '"
                + exp_notes
                + "', got '"
                + actual_notes
                + "'."
            )

    # 7. Deleted slides
    for sp in deleted_expected:
        ok = sp not in patched_by_part
        readback_checks.append({"kind": "delete_slide", "slide_part": sp, "passed": ok})
        if not ok:
            blockers.append("Deleted slide still present in deck: " + sp)

    # 8. Added slides
    for item in added_expected:
        sp = item["slide_part"]
        s_entry = patched_by_part.get(sp)
        found_title = False
        if s_entry:
            for sh in s_entry.get("shapes", []):
                if item["title"] in sh.get("text", ""):
                    found_title = True
                    break
        ok = s_entry is not None and found_title
        readback_checks.append(
            {"kind": "add_slide", "slide_part": sp, "title": item["title"], "passed": ok}
        )
        if not ok:
            blockers.append("Added slide missing or title mismatch: " + sp)

    # 8b. Replaced picture expectations
    if image_final:
        with zipfile.ZipFile(str(patched_pptx), "r") as pzf:
            for (sp, sid_key), exp_sha in sorted(image_final.items()):
                if sp in deleted_slides:
                    continue
                s_entry = patched_by_part.get(sp)
                pic_sh = None
                if s_entry:
                    if sid_key:
                        pic_sh = _find_shape(s_entry, sid_key)
                    else:
                        pics_on_slide = [sh for sh in s_entry.get("shapes", []) if sh.get("kind") == "picture"]
                        if len(pics_on_slide) == 1:
                            pic_sh = pics_on_slide[0]
                media_part = pic_sh.get("media_part", "") if (pic_sh and pic_sh.get("kind") == "picture") else ""
                actual_sha = None
                if media_part and media_part in pzf.namelist():
                    actual_sha = hashlib.sha256(pzf.read(media_part)).hexdigest()
                ok = actual_sha == exp_sha
                readback_checks.append(
                    {
                        "kind": "replace_image",
                        "slide_part": sp,
                        "shape_id": sid_key or (pic_sh.get("shape_id") if pic_sh else ""),
                        "media_part": media_part,
                        "expected_sha256": exp_sha,
                        "actual_sha256": actual_sha,
                        "passed": ok,
                    }
                )
                if not ok:
                    blockers.append(
                        "Read-back mismatch for replace_image on "
                        + sp
                        + " shape_id="
                        + str(sid_key)
                        + " (media_part="
                        + str(media_part)
                        + ")."
                    )

    # 9. Final slide order check when structural operations occurred
    actual_order = [s["slide_part"] for s in patched_info["slides"]]
    if reorder_checked or deleted_expected or added_expected:
        order_ok = actual_order == sim_order
        readback_checks.append(
            {
                "kind": "slide_order",
                "expected": sim_order,
                "actual": actual_order,
                "passed": order_ok,
            }
        )
        if not order_ok:
            blockers.append(
                "Slide order mismatch: expected " + str(sim_order) + ", got " + str(actual_order)
            )

    # Soft advisories go STRICTLY into warnings[]
    for s_entry in patched_info["slides"]:
        total_chars = sum(len(sh.get("text", "")) for sh in s_entry.get("shapes", []))
        if total_chars > 1000:
            warnings.append(
                "Advisory: slide '"
                + s_entry["slide_part"]
                + "' has dense text ("
                + str(total_chars)
                + " chars); consider checking visual overflow."
            )

    preview_result: Optional[Dict[str, Any]] = None
    if render_previews and previews_dir is not None:
        preview_result = render_pptx_previews(patched_pptx, previews_dir)
        for pw in preview_result.get("warnings", []):
            warnings.append(pw)

    return {
        "passed": len(blockers) == 0,
        "baseline_pptx": str(baseline_pptx.resolve()),
        "patched_pptx": str(patched_pptx.resolve()),
        "patched_slide_count": len(patched_info["slides"]),
        "baseline_sha256": sha256_file(baseline_pptx),
        "patched_sha256": sha256_file(patched_pptx),
        "xml_integrity": xml_integrity,
        "zero_drift": zero_drift,
        "autofit_checks": autofit_checks,
        "formula_integrity": {
            "passed": len(formula_violations) == 0,
            "formula_cells_checked": len(base_formulas),
            "violations": formula_violations,
        },
        "readback_checks": readback_checks,
        "previews": preview_result,
        "blockers": blockers,
        "warnings": warnings,
    }


__all__ = [
    "sha256_file",
    "check_archive_xml_integrity",
    "audit_zero_drift",
    "coalesce_operations",
    "render_change_log",
    "render_reproduce_script",
    "render_pptx_previews",
    "apply_patch_spec",
    "verify_patched_deck",
]
