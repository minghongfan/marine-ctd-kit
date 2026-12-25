import sys; sys.dont_write_bytecode = True
"""CLI for ocean-fig-craft: inspect -> craft -> finalize closed scientific workflow."""

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import evaluate_output_contract, finalize_contract, load_case_contract
from core.io_utils import (
    PathSecurityError,
    atomic_write_json,
    atomic_write_text,
    compute_canonical_data_hash,
    compute_file_sha256,
    discover_resources_yaml,
    ensure_safe_path,
    load_tabular_data,
    summarize_dataset,
)
from core.plot_spec import SpecValidationError, craft_figure


def _discover_datasets(input_dir: Path, explicit_data: Optional[str] = None) -> List[Path]:
    """Discover tabular datasets (.csv, .tsv, .json) in read-only inspection."""
    found: List[Path] = []
    if explicit_data:
        p = ensure_safe_path(explicit_data, allow_missing=False)
        found.append(p)
        return found

    if not input_dir.exists():
        return found

    skip_names = {"case.json", "contract_values.json", "figure_manifest.json", "plot.starter.json"}
    for root, dirs, files in os.walk(str(input_dir)):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for fname in sorted(files):
            low = fname.lower()
            if low in skip_names:
                continue
            if not low.endswith((".csv", ".tsv", ".json")):
                continue
            full = Path(root) / fname
            if os.path.islink(str(full)):
                continue
            found.append(full.resolve())
    return found


def _recommend_starter_spec(
    dataset_path: Optional[Path],
    summary: Optional[Dict[str, Any]],
    case_spec: Dict[str, Any],
) -> Dict[str, Any]:
    """Recommend an oceanographic chart archetype, palette, and starter plot_spec."""
    case_id = case_spec.get("case_id")
    default_stem = dataset_path.stem.replace("_", " ").title() if dataset_path is not None else "Scientific Observation Figure"
    title = str(case_spec.get("title") or default_stem)

    if dataset_path is None or summary is None:
        return {
            "case_id": case_id,
            "title": title,
            "chart_type": "bar",
            "x_col": "group",
            "y_col": "value",
            "group_col": None,
            "show_error_bars": True,
            "error_type": "CI95",
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "figure",
            "xlabel": "Group",
            "ylabel": "Value",
        }

    num_cols: List[str] = list(summary.get("numeric_columns") or [])
    cat_cols: List[str] = list(summary.get("categorical_columns") or [])
    col_stats: Dict[str, Any] = summary.get("column_summaries") or {}
    lower_map = {c.lower(): c for c in summary.get("columns") or []}

    # Domain heuristics for Marine Biogeochemistry & CTD Hydrography
    depth_col = None
    for cand in ("depth_m", "depth", "pressure_dbar", "pressure"):
        if cand in lower_map and lower_map[cand] in num_cols:
            depth_col = lower_map[cand]
            break

    non_depth_nums = [c for c in num_cols if c != depth_col and not c.lower().endswith("_id") and c.lower() != "replicate"]

    # Prefer CTD depth profile if depth + another numeric variable exist
    if depth_col is not None and non_depth_nums:
        x_var = non_depth_nums[0]
        group_col = cat_cols[0] if cat_cols else None
        # Check if multiple replicates exist per depth/group to decide error bars
        has_replicates = summary["row_count"] > (col_stats[depth_col]["unique_count"] * max(1, col_stats[group_col]["unique_count"] if group_col else 1))
        return {
            "case_id": case_id,
            "title": title,
            "source_data": str(dataset_path),
            "chart_type": "profile",
            "x_col": x_var,
            "y_col": depth_col,
            "group_col": group_col,
            "invert_y": True,
            "show_error_bars": bool(has_replicates),
            "error_type": "CI95" if has_replicates else None,
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "ctd_profile",
            "xlabel": x_var.replace("_", " ").title(),
            "ylabel": depth_col.replace("_", " ").title(),
        }

    # If categorical station/site + numeric measurement exist -> zero-baseline bar with 95% CI
    if cat_cols and non_depth_nums:
        x_col = cat_cols[0]
        group_col = cat_cols[1] if len(cat_cols) >= 2 else None
        y_col = non_depth_nums[0]
        unique_x = col_stats[x_col]["unique_count"]
        unique_g = col_stats[group_col]["unique_count"] if group_col else 1
        has_replicates = summary["row_count"] >= 2 * max(1, unique_x * unique_g)
        return {
            "case_id": case_id,
            "title": title,
            "source_data": str(dataset_path),
            "chart_type": "bar",
            "x_col": x_col,
            "y_col": y_col,
            "group_col": group_col,
            "show_error_bars": bool(has_replicates),
            "error_type": "CI95" if has_replicates else None,
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "station_comparison",
            "xlabel": x_col.replace("_", " ").title(),
            "ylabel": y_col.replace("_", " ").title(),
        }

    # If >= 2 numeric columns -> scatter with OLS trendline
    if len(num_cols) >= 2:
        return {
            "case_id": case_id,
            "title": title,
            "source_data": str(dataset_path),
            "chart_type": "scatter",
            "x_col": num_cols[0],
            "y_col": num_cols[1],
            "group_col": cat_cols[0] if cat_cols else None,
            "show_trendline": True,
            "show_error_bars": False,
            "error_type": None,
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "biogeochem_scatter",
            "xlabel": num_cols[0].replace("_", " ").title(),
            "ylabel": num_cols[1].replace("_", " ").title(),
        }

    return {
        "case_id": case_id,
        "title": title,
        "source_data": str(dataset_path),
        "chart_type": "bar",
        "x_col": summary["columns"][0] if summary["columns"] else "x",
        "y_col": summary["columns"][-1] if summary["columns"] else "y",
        "show_error_bars": False,
        "error_type": None,
        "palette": "okabe_ito",
        "redundant_encoding": True,
        "direct_labels": True,
        "dpi": 300,
        "output_stem": "ocean_figure",
    }


def cmd_inspect(args: argparse.Namespace) -> int:
    """Read-only workspace & dataset inspection; always exits 0."""
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    warnings: List[str] = []

    try:
        safe_work = ensure_safe_path(work_dir, allow_missing=True)
        safe_work.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        print(json.dumps({"status": "inspect_warning", "error": str(exc)}))
        return 0

    case_path = input_dir / "case.json"
    task_path = input_dir / "task.md"

    case_spec: Dict[str, Any] = load_case_contract(None)
    if case_path.exists() and case_path.is_file():
        try:
            case_spec = load_case_contract(case_path)
        except Exception as exc:
            warnings.append("Failed to parse case.json: {}".format(exc))
    else:
        warnings.append("case.json not found at {}; defaulting to open output_contract.".format(case_path))

    task_excerpt = ""
    if task_path.exists() and task_path.is_file():
        try:
            task_text = task_path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
            task_excerpt = task_text[:1200].strip()
        except Exception as exc:
            warnings.append("Could not read task.md: {}".format(exc))
    else:
        warnings.append("task.md not found at {}.".format(task_path))

    extra_res_dirs = list(args.resources_dir or [])
    resources_info = discover_resources_yaml(
        input_dir=input_dir,
        work_dir=safe_work,
        extra_dirs=extra_res_dirs,
    )
    warnings.extend(resources_info.get("warnings") or [])

    datasets: List[Path] = []
    try:
        datasets = _discover_datasets(input_dir, explicit_data=args.data)
    except Exception as exc:
        warnings.append("Dataset discovery issue: {}".format(exc))

    dataset_reports: List[Dict[str, Any]] = []
    primary_ds: Optional[Path] = None
    primary_summary: Optional[Dict[str, Any]] = None

    for ds in datasets:
        try:
            cols, rows = load_tabular_data(ds)
            summary = summarize_dataset(cols, rows)
            dhash = compute_canonical_data_hash(cols, rows)
            fsha = compute_file_sha256(ds)
            entry = {
                "path": str(ds),
                "name": ds.name,
                "data_hash": dhash,
                "source_file_sha256": fsha,
                "summary": summary,
            }
            dataset_reports.append(entry)
            if primary_ds is None:
                primary_ds = ds
                primary_summary = summary
        except Exception as exc:
            warnings.append("Could not parse dataset {}: {}".format(ds, exc))

    starter_spec = _recommend_starter_spec(primary_ds, primary_summary, case_spec)

    # Write plot.starter.json and fig_digest.md atomically
    starter_path = atomic_write_json(safe_work / "plot.starter.json", starter_spec, allowed_root=safe_work)

    md_lines: List[str] = [
        "# Oceanographic Figure Inspection Digest",
        "",
        "## Case & Contract",
        "",
        "- **case_id**: `{}`".format(case_spec.get("case_id")),
        "- **output_contract mode**: `{}`".format(case_spec["output_contract"]["mode"]),
        "- **allowed_files**: `{}`".format(case_spec["output_contract"]["allowed_files"]),
        "- **mandatory_keys**: `{}`".format(case_spec["output_contract"]["mandatory_keys"]),
        "",
        "## Environment Resources (`resources.yaml`)",
        "",
        "- **Checked paths**: {}".format(len(resources_info["checked_paths"])),
        "- **Found files**: {}".format(resources_info["found_count"]),
    ]
    for fobj in resources_info["found"]:
        md_lines.append("  - `{}` (parser: `{}`)".format(fobj["path"], fobj["parser"]))
    md_lines.append("")

    if task_excerpt:
        md_lines.extend(["## Task Brief Excerpt", "", task_excerpt, ""])

    md_lines.append("## Discovered Datasets")
    md_lines.append("")
    if not dataset_reports:
        md_lines.append("- No tabular datasets discovered under `{}`.".format(input_dir))
    else:
        for dr in dataset_reports:
            sm = dr["summary"]
            md_lines.extend([
                "### `{}`".format(dr["name"]),
                "",
                "- **Rows**: {} | **Columns**: {}".format(sm["row_count"], sm["column_count"]),
                "- **Canonical data_hash**: `{}`".format(dr["data_hash"]),
                "- **Numeric columns**: `{}`".format(", ".join(sm["numeric_columns"]) or "none"),
                "- **Categorical columns**: `{}`".format(", ".join(sm["categorical_columns"]) or "none"),
                "",
            ])
            for cname, cinfo in sm["column_summaries"].items():
                if cinfo["dtype"] == "numeric":
                    md_lines.append(
                        "  - `{}` (numeric, n={}, missing={}): min={}, median={}, mean={}, sd={}, max={}".format(
                            cname, cinfo["count"], cinfo["missing"], cinfo["min"], cinfo["median"], cinfo["mean"], cinfo["sd"], cinfo["max"]
                        )
                    )
                else:
                    md_lines.append(
                        "  - `{}` (categorical, n={}, missing={}, unique={}): {}".format(
                            cname, cinfo["count"], cinfo["missing"], cinfo["unique_count"], cinfo["value_counts"]
                        )
                    )
            md_lines.append("")

    md_lines.extend([
        "## Recommended Starter Specification",
        "",
        "- **Recommended chart_type**: `{}`".format(starter_spec["chart_type"]),
        "- **Recommended palette**: `{}` (Okabe-Ito colorblind-safe default)".format(starter_spec["palette"]),
        "- **Starter spec path**: `{}`".format(starter_path),
        "",
    ])
    if warnings:
        md_lines.append("## Advisories")
        md_lines.append("")
        for w in warnings:
            md_lines.append("- {}".format(w))
        md_lines.append("")

    digest_path = atomic_write_text(safe_work / "fig_digest.md", "\n".join(md_lines), allowed_root=safe_work)

    out_summary = {
        "status": "inspected",
        "case_id": case_spec.get("case_id"),
        "output_contract_mode": case_spec["output_contract"]["mode"],
        "resources_checked": resources_info["checked_paths"],
        "resources_found": resources_info["found_count"],
        "datasets_found": len(dataset_reports),
        "recommended_chart_type": starter_spec["chart_type"],
        "recommended_palette": starter_spec["palette"],
        "digest_path": str(digest_path),
        "starter_spec_path": str(starter_path),
        "warnings": warnings,
    }
    print(json.dumps(out_summary, indent=2, sort_keys=True))
    return 0


def cmd_craft(args: argparse.Namespace) -> int:
    """Validate spec, craft SVG + vector PDF + 300 DPI PNG, captions, and manifest."""
    try:
        spec_path = ensure_safe_path(args.spec, allow_missing=False)
        raw_spec = json.loads(spec_path.read_bytes().decode("utf-8-sig"))
        if not isinstance(raw_spec, dict):
            raise SpecValidationError("Spec file must contain a JSON object.")

        if args.dpi is not None:
            raw_spec["dpi"] = int(args.dpi)
        if args.bilingual_caption:
            raw_spec["secondary_caption"] = args.bilingual_caption
        if args.secondary_language:
            raw_spec["secondary_language"] = args.secondary_language

        data_arg = args.data or raw_spec.get("source_data")
        if not data_arg:
            raise SpecValidationError("Must provide --data or 'source_data' inside plot spec.")

        case_spec = load_case_contract(args.case_json) if args.case_json else load_case_contract(None)
        out_dir = ensure_safe_path(args.out_dir, allow_missing=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        manifest = craft_figure(
            raw_spec=raw_spec,
            source_data_path=data_arg,
            out_dir=out_dir,
            case_id=case_spec.get("case_id"),
            force_stdlib_fallback=bool(args.stdlib_fallback),
        )

        produced_files = []
        for fname in (
            list((manifest.get("formats") or {}).values())
            + [manifest["caption_file"], manifest["spec_file"], manifest["reproduce_script"], "figure_manifest.json"]
        ):
            if fname:
                produced_files.append(fname)

        contract_check = evaluate_output_contract(case_spec, produced_files, is_finalized=False)
        manifest["output_contract_check"] = contract_check
        atomic_write_json(out_dir / "figure_manifest.json", manifest, allowed_root=out_dir)

        summary = {
            "status": "crafted",
            "case_id": manifest.get("case_id"),
            "chart_type": manifest["chart_type"],
            "renderer": manifest["renderer"],
            "dpi": manifest["dpi"],
            "data_hash": manifest["data_hash"],
            "formats": manifest["formats"],
            "caption_file": manifest["caption_file"],
            "manifest_path": str(out_dir / "figure_manifest.json"),
            "output_contract_check": contract_check,
            "warnings": manifest["warnings"],
        }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    except (SpecValidationError, PathSecurityError, FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 1


def cmd_finalize(args: argparse.Namespace) -> int:
    """Verify contract convergence and emit final Harbor contract output."""
    try:
        ok, result = finalize_contract(
            case_path=args.case_json,
            manifest_path=args.manifest,
            verify_report_path=args.verify_report,
            finalize_values_path=args.finalize_values,
            out_dir=args.out_dir,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if ok else 1
    except (PathSecurityError, FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "failed", "contract_valid": False, "errors": [str(exc)]}, indent=2), file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    """Build pure-stdlib argument parser for ocean-fig-craft."""
    parser = argparse.ArgumentParser(
        prog="craft_ocean_fig.py",
        description="Marine biogeochemistry & CTD hydrography publication figure crafter (inspect -> craft -> finalize).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only inspection of case, resources.yaml, and marine datasets (always exits 0).")
    p_ins.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, and source datasets.")
    p_ins.add_argument("--work-dir", default="/app/work", help="Working directory where fig_digest.md and plot.starter.json are written.")
    p_ins.add_argument("--data", default=None, help="Optional explicit dataset path (.csv, .tsv, .json).")
    p_ins.add_argument("--resources-dir", action="append", default=[], help="Optional extra relative directories to probe for resources.yaml.")
    p_ins.set_defaults(func=cmd_inspect)

    p_cr = sub.add_parser("craft", help="Validate spec and craft simultaneous SVG + vector PDF + 300 DPI PNG + captions + manifest.")
    p_cr.add_argument("--spec", required=True, help="Path to JSON plot specification.")
    p_cr.add_argument("--data", default=None, help="Path to raw source dataset (.csv, .tsv, .json).")
    p_cr.add_argument("--out-dir", required=True, help="Output directory for generated figure artifacts.")
    p_cr.add_argument("--case-json", default=None, help="Optional case.json for output_contract evaluation.")
    p_cr.add_argument("--dpi", type=int, default=None, help="Optional PNG DPI override (must be >= 300).")
    p_cr.add_argument("--bilingual-caption", default=None, help="Optional secondary/bilingual caption text.")
    p_cr.add_argument("--secondary-language", default=None, help="Optional language label for secondary caption.")
    p_cr.add_argument("--stdlib-fallback", action="store_true", help="Force pure-stdlib SVG fallback renderer (for offline testing).")
    p_cr.set_defaults(func=cmd_craft)

    p_fin = sub.add_parser("finalize", help="Validate Harbor contract values and emit converged contract result.")
    p_fin.add_argument("--case-json", default=None, help="Path to case.json containing case_id and output_contract.")
    p_fin.add_argument("--manifest", required=True, help="Path to figure_manifest.json.")
    p_fin.add_argument("--verify-report", required=True, help="Path to JSON verification report from check_ocean_fig.py.")
    p_fin.add_argument("--finalize-values", default=None, help="Optional path to contract_values.json (required when strict mode or mandatory keys need mapping).")
    p_fin.add_argument("--out-dir", default="/app/output", help="Target output directory for finalized artifacts.")
    p_fin.set_defaults(func=cmd_finalize)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
