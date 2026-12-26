import sys; sys.dont_write_bytecode = True
"""Auditable artifact writers (5 CSVs, JSONs, SVGs, report.md, reproduce.py) and Harbor output_contract enforcement."""

import fnmatch
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import SKILL_NAME, __version__, runtime_capabilities
from core.io_sqlite import atomic_write_csv, atomic_write_json, atomic_write_text, ensure_safe_path
from core.stat_methods import _clean_float, _extract_groups, _extract_paired
from core.svg_plots import (
    build_contingency_bar_svg,
    build_group_boxplot_svg,
    build_paired_slope_svg,
    build_scatter_regression_svg,
)


_PROTECTED_OVERLAY_KEYS = frozenset(
    {
        "status",
        "contract_valid",
        "output_contract_check",
        "file_mapping",
        "file_mappings",
        "manifest_filename",
        "output_contract",
        "hard_blockers",
        "values",
        "sources",
        "change_record",
        "artifact_sha256",
    }
)


def _stream_sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest using streaming 64KB chunks."""
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _scan_input_sources(input_dir: Optional[Path]) -> Dict[str, str]:
    """Scan input_dir for regular non-symlink files and return {rel_posix: sha256}."""
    sources: Dict[str, str] = {}
    if input_dir is None or not input_dir.exists() or not input_dir.is_dir() or input_dir.is_symlink():
        return sources
    root_res = input_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(str(root_res), followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d != "__pycache__" and not os.path.islink(str(Path(dirpath) / d))
        )
        for fname in sorted(filenames):
            if fname.startswith(".tmp_"):
                continue
            fp = Path(dirpath) / fname
            if os.path.islink(str(fp)) or not fp.is_file():
                continue
            rel = fp.resolve().relative_to(root_res).as_posix()
            sources[rel] = _stream_sha256_file(fp)
    return sources


def _scan_output_change_record(
    output_dir: Path,
    exclude_names: Sequence[str] = ("result.json",),
) -> Tuple[List[Dict[str, str]], Dict[str, str]]:
    """Build Harbor change_record[] and artifact_sha256{} for published outputs in output_dir."""
    exclude_set = {str(x).replace("\\", "/").lstrip("./") for x in exclude_names}
    change_record: List[Dict[str, str]] = []
    artifact_sha256: Dict[str, str] = {}
    if not output_dir.exists() or not output_dir.is_dir():
        return change_record, artifact_sha256
    root_res = output_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(str(root_res), followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d != "__pycache__" and not os.path.islink(str(Path(dirpath) / d))
        )
        for fname in sorted(filenames):
            if fname.startswith(".tmp_"):
                continue
            fp = Path(dirpath) / fname
            if os.path.islink(str(fp)) or not fp.is_file():
                continue
            rel = fp.resolve().relative_to(root_res).as_posix()
            if rel in exclude_set:
                continue
            dig = _stream_sha256_file(fp)
            artifact_sha256[rel] = dig
            change_record.append({"path": rel, "sha256": dig, "operation": "publish"})
    return change_record, artifact_sha256


def _flatten_overlay_values(overlay: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten both flat top-level keys and nested 'values' dict keys cleanly."""
    flat: Dict[str, Any] = {}
    nested = overlay.get("values")
    if isinstance(nested, dict):
        for k, v in nested.items():
            if k not in _PROTECTED_OVERLAY_KEYS:
                flat[k] = v
    for k, v in overlay.items():
        if k not in _PROTECTED_OVERLAY_KEYS:
            flat[k] = v
    return flat


DESCRIPTIVES_FIELDS = (
    "question_id",
    "outcome",
    "group_column",
    "group_level",
    "n",
    "n_missing",
    "mean",
    "sd",
    "se",
    "ci_95_low",
    "ci_95_high",
    "min",
    "q1",
    "median",
    "q3",
    "iqr",
    "max",
    "skewness",
    "kurtosis_excess",
    "shapiro_w",
    "shapiro_p",
)

POSTHOC_FIELDS = (
    "question_id",
    "parent_method",
    "group_1",
    "group_2",
    "test",
    "statistic",
    "estimate",
    "p_raw",
    "p_holm",
    "effect_size",
    "effect_metric",
)

ROW_QUALITY_FIELDS = (
    "row_index",
    "ledger",
    "column",
    "raw_value",
    "detail",
    "duplicate_group_id",
    "tukey_outlier",
    "modified_z_outlier",
    "modified_z_score",
)


def parse_output_contract(case_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract normalized Harbor output_contract settings (including required_fields & dict path specs)."""
    contract = case_data.get("output_contract")
    if not isinstance(contract, dict):
        contract = {}
    allowed_raw = contract.get("allowed_files")
    if isinstance(allowed_raw, list) and len(allowed_raw) > 0:
        allowed_files = [str(x).replace("\\", "/").lstrip("./") for x in allowed_raw]
        mode = "strict_allowlist"
    else:
        allowed_files = []
        mode = "open"

    req_keys_raw: List[str] = []
    required_files: List[str] = []
    contracted_paths: Dict[str, str] = {}

    def _add_req_key(key_name: str) -> None:
        clean = str(key_name).strip()
        if clean and clean not in req_keys_raw:
            req_keys_raw.append(clean)

    def _add_req_file(rel_val: str, key_name: Optional[str] = None) -> None:
        clean = str(rel_val).replace("\\", "/").lstrip("./").strip()
        if clean:
            if key_name:
                contracted_paths[str(key_name)] = clean
            if clean not in required_files:
                required_files.append(clean)

    for item in (contract.get("required_files") or []):
        if isinstance(item, dict):
            pval = item.get("value") or item.get("path") or ""
            if pval:
                _add_req_file(str(pval))
        elif item:
            _add_req_file(str(item))

    for kname in ("required_fields", "required_keys", "mandatory_keys", "required_result_keys"):
        val = contract.get(kname)
        if isinstance(val, list):
            for item in val:
                _add_req_key(str(item))
        elif isinstance(val, dict):
            for rk, rv in val.items():
                if isinstance(rv, dict) and str(rv.get("type", "")).strip().lower() == "path":
                    pval = rv.get("value") or rv.get("path") or ""
                    if pval and rv.get("required", True) is not False:
                        _add_req_file(str(pval), key_name=str(rk))
                elif not isinstance(rv, dict) or rv.get("required", True) is not False:
                    _add_req_key(str(rk))

    fields_obj = contract.get("fields")
    if isinstance(fields_obj, dict):
        for fk, fv in fields_obj.items():
            if isinstance(fv, dict) and fv.get("required") is True:
                _add_req_key(str(fk))

    result_schema = contract.get("result_schema")
    if isinstance(result_schema, dict) and isinstance(result_schema.get("required"), list):
        for item in result_schema["required"]:
            _add_req_key(str(item))

    reserved = {
        "mode",
        "allowed_files",
        "required_files",
        "required_fields",
        "required_keys",
        "mandatory_keys",
        "required_result_keys",
        "fields",
        "result_schema",
        "case_id",
    }
    for k, v in contract.items():
        if k in reserved:
            continue
        if isinstance(v, dict) and str(v.get("type", "")).strip().lower() == "path":
            pval = v.get("value") or v.get("path") or ""
            if pval:
                contracted_paths[str(k)] = str(pval).replace("\\", "/").lstrip("./")
                if v.get("required", True) is not False:
                    _add_req_file(str(pval), key_name=str(k))

    return {
        "mode": mode,
        "allowed_files": allowed_files,
        "required_files": required_files,
        "required_keys": req_keys_raw,
        "required_fields": list(req_keys_raw),
        "contracted_paths": contracted_paths,
        "raw": contract,
    }


def is_file_allowed_in_output(rel_path: str, contract: Dict[str, Any]) -> bool:
    """Return True if rel_path is permitted inside /app/output under the active contract."""
    if contract.get("mode") != "strict_allowlist":
        return True
    norm = rel_path.replace("\\", "/").lstrip("./")
    for pattern in contract.get("allowed_files", []):
        if norm == pattern or fnmatch.fnmatch(norm, pattern):
            return True
    return False


def _resolve_artifact_target(
    rel_path: str,
    output_dir: Path,
    work_artifacts_dir: Path,
    contract: Dict[str, Any],
) -> Tuple[Path, Path, str]:
    """Choose /app/output or /app/work/artifacts depending on strict_allowlist contract."""
    if is_file_allowed_in_output(rel_path, contract):
        return output_dir / rel_path, output_dir, "output"
    return work_artifacts_dir / rel_path, work_artifacts_dir, "work_artifacts"


def build_descriptives_rows(
    typed_rows: Sequence[Dict[str, Any]],
    question_results: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Collect structured descriptive rows across describe and group-based questions."""
    from core.stat_methods import _describe_vector

    rows: List[Dict[str, Any]] = []
    seen_keys = set()

    def _add_desc(qid: str, outcome: str, group_col: str, group_lvl: str, d: Dict[str, Any]) -> None:
        key = (qid, outcome, group_col, group_lvl)
        if key in seen_keys:
            return
        seen_keys.add(key)
        sw = d.get("shapiro") or {}
        rows.append(
            {
                "question_id": qid,
                "outcome": outcome,
                "group_column": group_col,
                "group_level": group_lvl,
                "n": d.get("n", ""),
                "n_missing": d.get("n_missing", ""),
                "mean": d.get("mean", ""),
                "sd": d.get("sd", ""),
                "se": d.get("se", ""),
                "ci_95_low": d.get("ci_low", ""),
                "ci_95_high": d.get("ci_high", ""),
                "min": d.get("min", ""),
                "q1": d.get("q1", ""),
                "median": d.get("median", ""),
                "q3": d.get("q3", ""),
                "iqr": d.get("iqr", ""),
                "max": d.get("max", ""),
                "skewness": d.get("skewness", ""),
                "kurtosis_excess": d.get("kurtosis_excess", ""),
                "shapiro_w": sw.get("w", ""),
                "shapiro_p": sw.get("p_value", ""),
            }
        )

    for qres in question_results:
        if qres.get("status") in ("estimation_stopped", "unsupported", "ambiguous_spec"):
            continue
        qid = str(qres.get("id", ""))
        spec = qres.get("spec") or {}
        method = str(qres.get("method", ""))
        if method == "describe":
            outcome = str(qres.get("outcome", ""))
            gcol = str(qres.get("group") or "")
            if qres.get("overall"):
                _add_desc(qid, outcome, gcol, "__overall__", qres["overall"])
            for glvl, gdesc in (qres.get("by_group") or {}).items():
                _add_desc(qid, outcome, gcol, str(glvl), gdesc)
        elif spec.get("outcome") and spec.get("group"):
            outcome = str(spec["outcome"])
            gcol = str(spec["group"])
            order, groups, miss_map = _extract_groups(typed_rows, outcome, gcol, group_order=spec.get("group_order"))
            for glvl in order:
                _add_desc(qid, outcome, gcol, glvl, _describe_vector(groups[glvl], n_missing=miss_map[glvl]))
        elif spec.get("col_a") and spec.get("col_b"):
            for col in (str(spec["col_a"]), str(spec["col_b"])):
                vals = [_clean_float(r.get(col)) for r in typed_rows]
                non_m = [v for v in vals if v is not None]
                _add_desc(qid, col, "", "__paired_series__", _describe_vector(non_m, n_missing=len(vals) - len(non_m)))
        elif spec.get("outcome"):
            outcome = str(spec["outcome"])
            vals = [_clean_float(r.get(outcome)) for r in typed_rows]
            non_m = [v for v in vals if v is not None]
            _add_desc(qid, outcome, "", "__overall__", _describe_vector(non_m, n_missing=len(vals) - len(non_m)))
    return rows


def build_posthoc_rows(question_results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collect all Holm-Bonferroni pairwise posthoc rows from k>=3 questions."""
    rows: List[Dict[str, Any]] = []
    for qres in question_results:
        if qres.get("status") in ("estimation_stopped", "unsupported", "ambiguous_spec"):
            continue
        qid = str(qres.get("id", ""))
        method = str(qres.get("method", ""))
        for ph in qres.get("posthoc") or []:
            rows.append(
                {
                    "question_id": qid,
                    "parent_method": method,
                    "group_1": ph.get("group_1", ""),
                    "group_2": ph.get("group_2", ""),
                    "test": ph.get("test", ""),
                    "statistic": ph.get("statistic", ""),
                    "estimate": ph.get("estimate", ""),
                    "p_raw": ph.get("p_raw", ""),
                    "p_holm": ph.get("p_holm", ""),
                    "effect_size": ph.get("effect_size", ""),
                    "effect_metric": ph.get("effect_metric", ""),
                }
            )
    return rows


def generate_figures_for_questions(
    typed_rows: Sequence[Dict[str, Any]],
    question_results: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
) -> List[Dict[str, Any]]:
    """Build deterministic publication SVGs with SHA-256 data_hash for every visualizable question."""
    figures: List[Dict[str, Any]] = []
    for qres in question_results:
        if qres.get("status") == "estimation_stopped":
            continue
        if qres.get("status") not in ("ok", None) and qres.get("method") != "describe":
            continue
        qid = str(qres.get("id", "q"))
        title = str(qres.get("title") or qid)
        method = str(qres.get("method", ""))
        spec = qres.get("spec") or {}
        p_val = qres.get("p_value")
        sub = "Method: %s | p = %s" % (method, ("%.4g" % p_val) if p_val is not None else "N/A")

        if method in ("welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal") or (
            method == "describe" and spec.get("group")
        ):
            outcome = str(spec.get("outcome") or qres.get("outcome") or "")
            gcol = str(spec.get("group") or qres.get("group") or "")
            order, groups, _ = _extract_groups(typed_rows, outcome, gcol, group_order=spec.get("group_order"))
            if order:
                svg_text, dhash = build_group_boxplot_svg(
                    title=title,
                    y_label=outcome,
                    group_order=order,
                    groups=groups,
                    subtitle=sub,
                )
                fname = "%s_group_boxplot.svg" % qid
                figures.append(
                    {
                        "question_id": qid,
                        "chart_type": "group_boxplot",
                        "filename": fname,
                        "relative_path": "figures/%s" % fname,
                        "data_hash": dhash,
                        "svg_text": svg_text,
                    }
                )
        elif method in ("paired_t", "wilcoxon"):
            ca = str(spec.get("col_a") or spec.get("before") or spec.get("x") or "")
            cb = str(spec.get("col_b") or spec.get("after") or spec.get("y") or "")
            xa, xb, _ = _extract_paired(typed_rows, ca, cb)
            if xa:
                svg_text, dhash = build_paired_slope_svg(
                    title=title,
                    col_a=ca,
                    col_b=cb,
                    xa=xa,
                    xb=xb,
                    subtitle=sub,
                )
                fname = "%s_paired_slope.svg" % qid
                figures.append(
                    {
                        "question_id": qid,
                        "chart_type": "paired_slope",
                        "filename": fname,
                        "relative_path": "figures/%s" % fname,
                        "data_hash": dhash,
                        "svg_text": svg_text,
                    }
                )
        elif method in ("pearson", "spearman"):
            pairs = qres.get("pairs") or []
            if pairs:
                p0 = pairs[0]
                cx, cy = str(p0["x"]), str(p0["y"])
                xs: List[float] = []
                ys: List[float] = []
                for r in typed_rows:
                    vx, vy = _clean_float(r.get(cx)), _clean_float(r.get(cy))
                    if vx is not None and vy is not None:
                        xs.append(vx)
                        ys.append(vy)
                if xs:
                    svg_text, dhash = build_scatter_regression_svg(
                        title=title,
                        x_label=cx,
                        y_label=cy,
                        xs=xs,
                        ys=ys,
                        subtitle=sub,
                    )
                    fname = "%s_scatter.svg" % qid
                    figures.append(
                        {
                            "question_id": qid,
                            "chart_type": "scatter_regression",
                            "filename": fname,
                            "relative_path": "figures/%s" % fname,
                            "data_hash": dhash,
                            "svg_text": svg_text,
                        }
                    )
        elif method == "ols":
            outcome = str(spec.get("outcome") or qres.get("outcome") or "")
            preds = [str(p) for p in (qres.get("predictors") or [])]
            num_preds = [p for p in preds if roles.get(p) == "numeric"]
            if num_preds:
                px = num_preds[0]
                xs, ys = [], []
                for r in typed_rows:
                    vx, vy = _clean_float(r.get(px)), _clean_float(r.get(outcome))
                    if vx is not None and vy is not None:
                        xs.append(vx)
                        ys.append(vy)
                slope_val = None
                int_val = None
                if len(preds) == 1:
                    for c in qres.get("coefficients") or []:
                        if c.get("term") == "(Intercept)":
                            int_val = c.get("estimate")
                        elif c.get("term") == px:
                            slope_val = c.get("estimate")
                if xs:
                    svg_text, dhash = build_scatter_regression_svg(
                        title=title,
                        x_label=px,
                        y_label=outcome,
                        xs=xs,
                        ys=ys,
                        slope=slope_val,
                        intercept=int_val,
                        subtitle="Method: OLS/HC3 | R2 = %s | p = %s" % (qres.get("r_squared"), p_val),
                    )
                    fname = "%s_ols_scatter.svg" % qid
                    figures.append(
                        {
                            "question_id": qid,
                            "chart_type": "scatter_regression",
                            "filename": fname,
                            "relative_path": "figures/%s" % fname,
                            "data_hash": dhash,
                            "svg_text": svg_text,
                        }
                    )
        elif method in ("chi_square", "fisher"):
            r_lvls = qres.get("row_levels") or []
            c_lvls = qres.get("col_levels") or []
            obs = qres.get("observed") or []
            if r_lvls and c_lvls and obs:
                svg_text, dhash = build_contingency_bar_svg(
                    title=title,
                    row_label=str(spec.get("row") or spec.get("x") or "Row"),
                    col_label=str(spec.get("col") or spec.get("y") or "Col"),
                    row_levels=r_lvls,
                    col_levels=c_lvls,
                    observed=obs,
                    subtitle=sub,
                )
                fname = "%s_contingency.svg" % qid
                figures.append(
                    {
                        "question_id": qid,
                        "chart_type": "contingency_grouped_bar",
                        "filename": fname,
                        "relative_path": "figures/%s" % fname,
                        "data_hash": dhash,
                        "svg_text": svg_text,
                    }
                )
    return figures


def _fmt_num(val: Any, digits: int = 6) -> str:
    if val is None or val == "":
        return "N/A"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return ("%." + str(digits) + "g") % val
    return str(val)


def render_report_markdown(
    case_id: str,
    source_meta: Dict[str, Any],
    quality_summary: Dict[str, Any],
    question_results: Sequence[Dict[str, Any]],
    descriptives_rows: Sequence[Dict[str, Any]],
    posthoc_rows: Sequence[Dict[str, Any]],
    figure_manifest: Sequence[Dict[str, Any]],
    exploratory_screen: bool,
    warnings: Sequence[str],
) -> str:
    """Render a clean, guarded Markdown scientific verification report."""
    src_label = Path(str(source_meta.get("source_path") or "Dataset")).name
    lines: List[str] = [
        "# Statistical Verification Report — %s" % src_label,
        "",
        "- **Case ID**: `%s`" % case_id,
        "- **Skill**: `%s` v%s" % (SKILL_NAME, __version__),
        "- **Source**: `%s` (`sha256`: `%s`)" % (
            source_meta.get("source_path", "unknown"),
            str(source_meta.get("source_sha256", ""))[:16],
        ),
        "- **Plan Mode**: `%s`" % ("disclosed_exploratory_screen" if exploratory_screen else "explicit_plan"),
        "",
    ]

    if exploratory_screen:
        lines.extend(
            [
                "> **Exploratory Screen Disclosure**: No explicit `plan.json` questions were supplied; "
                "the analyses below represent an automated exploratory screen and should be treated as hypothesis-generating until confirmed.",
                "",
            ]
        )

    lc = quality_summary.get("ledger_counts") or {}
    lines.extend(
        [
            "## 1. Data Integrity & Row-Quality Ledgers",
            "",
            "| Quality Metric | Count | Policy Applied |",
            "| --- | ---: | --- |",
            "| Raw rows ingested | %d | Verbatim snapshot saved to `raw_snapshot.csv` |" % quality_summary.get("n_rows_raw", 0),
            "| Cleaned rows retained | %d | No rows silently dropped |" % quality_summary.get("n_rows_cleaned", 0),
            "| Missing cells (`missing` ledger) | %d | Retained blank (`\"\"`), NEVER zero-filled |" % lc.get("missing", 0),
            "| Invalid numeric strings (`invalid_numeric` ledger) | %d | Coerced to blank (`\"\"`) and logged |" % lc.get("invalid_numeric", 0),
            "| Exact duplicate rows (`exact_duplicate_group` ledger) | %d (%d groups) | Retained by default with `duplicate_sensitivity` |" % (
                lc.get("exact_duplicate_group_rows", 0),
                lc.get("exact_duplicate_groups", 0),
            ),
            "| Outlier cell flags (`outlier` ledger) | %d (%d rows) | Flagged via Tukey 1.5xIQR & Modified-Z |M|>3.5; retained |" % (
                lc.get("outlier_flags", 0),
                lc.get("outlier_unique_rows", 0),
            ),
            "",
        ]
    )

    if quality_summary.get("derived_columns"):
        lines.extend(["### Derived Columns (AST-Safe)", "", "| Column | Kind | Role | Non-Missing | Missing |", "| --- | --- | --- | ---: | ---: |"])
        for d in quality_summary["derived_columns"]:
            lines.append(
                "| `%s` | `%s` | `%s` | %d | %d |"
                % (d["name"], d["kind"], d["role"], d["non_missing_count"], d["missing_count"])
            )
        lines.append("")

    lines.extend(
        [
            "## 2. Primary Statistical Results",
            "",
            "| ID | Question | Method | Statistic | p-value | Effect Size | Status |",
            "| --- | --- | --- | --- | ---: | --- | --- |",
        ]
    )
    for qres in question_results:
        qid = qres.get("id", "")
        title = qres.get("title", "")
        method = qres.get("method", "")
        if qres.get("requested_method") == "auto":
            method = "auto -> %s" % qres.get("selected_method")
        stat_str = (
            "%s = %s" % (qres.get("statistic_name", "stat"), _fmt_num(qres.get("statistic"), 6))
            if qres.get("statistic") is not None
            else "N/A"
        )
        p_str = _fmt_num(qres.get("p_value"), 6)
        eff_dict = qres.get("effect_size") or {}
        eff_parts = ["%s=%s" % (k, _fmt_num(v, 4)) for k, v in eff_dict.items() if v is not None]
        eff_str = ", ".join(eff_parts) if eff_parts else "N/A"
        lines.append(
            "| `%s` | %s | `%s` | %s | %s | %s | `%s` |"
            % (qid, title, method, stat_str, p_str, eff_str, qres.get("status", "ok"))
        )
    lines.append("")

    lines.append("## 3. Question-Level Diagnostics, Confidence Intervals & Sensitivity")
    lines.append("")
    for qres in question_results:
        lines.append("### `%s`: %s" % (qres.get("id", ""), qres.get("title", "")))
        lines.append("")
        if qres.get("status") == "unsupported":
            lines.append("- **Unsupported Model Disclosure**: %s" % qres.get("disclosure", ""))
            lines.append("")
            continue
        if qres.get("status") == "estimation_stopped":
            lines.append("- **Estimation Stopped (Isolated Question Error)**: %s" % qres.get("error", "Invalid or unsupported specification."))
            lines.append("")
            continue
        if qres.get("requested_method") == "auto":
            lines.append("- **Assumption-Driven Selection**: `%s` (policy: `assumption_driven_never_p_value_driven`, basis: `%s`)" % (
                qres.get("selected_method"),
                qres.get("selection_basis"),
            ))
        if qres.get("p_holm_family") is not None and int(qres.get("holm_family_size") or 0) > 1:
            lines.append("- **Holm Family Adjustment**: family=`%s` (m=%d), `p_holm_family = %s`" % (
                qres.get("holm_family"),
                int(qres.get("holm_family_size")),
                _fmt_num(qres.get("p_holm_family"), 6),
            ))
        if qres.get("ci_95") is not None:
            lines.append("- **95%% CI**: `[%s, %s]`" % (_fmt_num(qres["ci_95"][0], 6), _fmt_num(qres["ci_95"][1], 6)))
        if qres.get("hodges_lehmann_shift") is not None:
            ci = qres.get("hodges_lehmann_ci_95") or [None, None]
            lines.append("- **Hodges-Lehmann Shift**: `%s` (95%% CI: `[%s, %s]`)" % (
                _fmt_num(qres["hodges_lehmann_shift"], 6),
                _fmt_num(ci[0], 6),
                _fmt_num(ci[1], 6),
            ))
        if qres.get("hodges_lehmann_pseudomedian") is not None:
            ci = qres.get("hodges_lehmann_ci_95") or [None, None]
            lines.append("- **Hodges-Lehmann Pseudomedian**: `%s` (95%% CI: `[%s, %s]`)" % (
                _fmt_num(qres["hodges_lehmann_pseudomedian"], 6),
                _fmt_num(ci[0], 6),
                _fmt_num(ci[1], 6),
            ))
        if qres.get("newcombe_wilson_rd_ci_95") is not None:
            rd_ci = qres["newcombe_wilson_rd_ci_95"]
            or_ci = qres.get("conditional_or_ci_95") or [None, None]
            lines.append(
                "- **Exact Fisher Intervals**: Conditional OR = `%s` (95%% CI `[%s, %s]`); Risk Difference = `%s` (Newcombe Wilson 95%% CI `[%s, %s]`)"
                % (
                    _fmt_num(qres.get("statistic"), 6),
                    _fmt_num(or_ci[0], 6),
                    "unbounded" if qres.get("conditional_or_ci_upper_unbounded") else _fmt_num(or_ci[1], 6),
                    _fmt_num(qres.get("risk_difference"), 6),
                    _fmt_num(rd_ci[0], 6),
                    _fmt_num(rd_ci[1], 6),
                )
            )
        if qres.get("method") == "ols" and qres.get("coefficients"):
            lines.extend(
                [
                    "",
                    "| Term | Estimate | OLS SE | OLS p | HC3 SE | HC3 p | HC3 95% CI |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            for c in qres["coefficients"]:
                ci_h = c.get("ci_95_hc3") or [None, None]
                lines.append(
                    "| `%s` | %s | %s | %s | %s | %s | [%s, %s] |"
                    % (
                        c["term"],
                        _fmt_num(c["estimate"], 6),
                        _fmt_num(c["se_ols"], 6),
                        _fmt_num(c["p_ols"], 6),
                        _fmt_num(c["se_hc3"], 6),
                        _fmt_num(c["p_hc3"], 6),
                        _fmt_num(ci_h[0], 6),
                        _fmt_num(ci_h[1], 6),
                    )
                )
            lines.append("")
            assump = qres.get("assumptions") or {}
            bp = assump.get("breusch_pagan") or {}
            rst = assump.get("ramsey_reset_2") or {}
            ck = assump.get("cooks_d") or {}
            lines.append(
                "- **OLS Diagnostics**: R2 = `%s`, adj-R2 = `%s`, Breusch-Pagan p = `%s`, Ramsey RESET-2 p = `%s`, Cook's D > 4/n flagged = `%s`."
                % (
                    _fmt_num(qres.get("r_squared"), 6),
                    _fmt_num(qres.get("adj_r_squared"), 6),
                    _fmt_num(bp.get("p_value"), 6),
                    _fmt_num(rst.get("p_value"), 6),
                    ck.get("n_flagged", 0),
                )
            )
            refit = qres.get("influential_refit_sensitivity") or {}
            if refit.get("triggered"):
                lines.append(
                    "- **Influential-Point Refit Sensitivity**: Excluded `%d` row(s) with Cook's D > `%s`; refit R2 = `%s`, refit F p = `%s`."
                    % (
                        refit.get("n_influential", 0),
                        _fmt_num(refit.get("cooks_threshold"), 4),
                        _fmt_num(refit.get("r_squared_refit"), 6),
                        _fmt_num(refit.get("f_p_value_refit"), 6),
                    )
                )

        if qres.get("method") in ("pearson", "spearman") and len(qres.get("pairs") or []) > 1:
            lines.extend(["", "| X | Y | n | Corr | Raw p | Holm p | Fisher-z 95% CI |", "| --- | --- | ---: | ---: | ---: | ---: | --- |"])
            for p_item in qres["pairs"]:
                ci = p_item.get("ci_95") or [None, None]
                lines.append(
                    "| `%s` | `%s` | %s | %s | %s | %s | [%s, %s] |"
                    % (
                        p_item["x"],
                        p_item["y"],
                        p_item.get("n", ""),
                        _fmt_num(p_item.get("r"), 6),
                        _fmt_num(p_item.get("p_value"), 6),
                        _fmt_num(p_item.get("p_holm"), 6),
                        _fmt_num(ci[0], 6),
                        _fmt_num(ci[1], 6),
                    )
                )
            lines.append("")

        dup_s = qres.get("duplicate_sensitivity") or {}
        if dup_s.get("duplicates_present") and dup_s.get("dedup_p_value") is not None:
            lines.append(
                "- **Duplicate Sensitivity**: Full p = `%s` vs Deduplicated p = `%s` (removed %d duplicate row(s); conclusion changed = `%s`)."
                % (
                    _fmt_num(dup_s.get("full_p_value"), 6),
                    _fmt_num(dup_s.get("dedup_p_value"), 6),
                    dup_s.get("n_extra_duplicate_rows_removed", 0),
                    dup_s.get("conclusion_changed_at_alpha"),
                )
            )
        out_s = qres.get("outlier_sensitivity") or {}
        if out_s.get("outliers_present") and out_s.get("no_outlier_p_value") is not None:
            lines.append(
                "- **Outlier Sensitivity**: Full p = `%s` vs Outlier-excluded p = `%s` (excluded %d flagged row(s); conclusion changed = `%s`)."
                % (
                    _fmt_num(out_s.get("full_p_value"), 6),
                    _fmt_num(out_s.get("no_outlier_p_value"), 6),
                    out_s.get("n_outlier_rows_excluded", 0),
                    out_s.get("conclusion_changed_at_alpha"),
                )
            )
        for note in qres.get("notes") or []:
            lines.append("- **Note**: %s" % note)
        lines.append("")

    if descriptives_rows:
        lines.extend(
            [
                "## 4. Descriptive Statistics (`descriptives.csv`)",
                "",
                "| Question | Outcome | Group | n | Missing | Mean | SD | Mean 95% CI | Median | IQR |",
                "| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |",
            ]
        )
        for dr in descriptives_rows[:30]:
            lines.append(
                "| `%s` | `%s` | `%s` | %s | %s | %s | %s | [%s, %s] | %s | %s |"
                % (
                    dr["question_id"],
                    dr["outcome"],
                    dr["group_level"],
                    dr["n"],
                    dr["n_missing"],
                    _fmt_num(dr["mean"], 5),
                    _fmt_num(dr["sd"], 5),
                    _fmt_num(dr["ci_95_low"], 5),
                    _fmt_num(dr["ci_95_high"], 5),
                    _fmt_num(dr["median"], 5),
                    _fmt_num(dr["iqr"], 5),
                )
            )
        lines.append("")

    if posthoc_rows:
        lines.extend(
            [
                "## 5. Pairwise Post-Hoc Comparisons (`posthoc.csv`, Holm-Bonferroni)",
                "",
                "| Question | Group 1 | Group 2 | Test | Estimate | Raw p | Holm p | Effect |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for pr in posthoc_rows:
            lines.append(
                "| `%s` | `%s` | `%s` | `%s` | %s | %s | %s | %s (%s) |"
                % (
                    pr["question_id"],
                    pr["group_1"],
                    pr["group_2"],
                    pr["test"],
                    _fmt_num(pr["estimate"], 5),
                    _fmt_num(pr["p_raw"], 6),
                    _fmt_num(pr["p_holm"], 6),
                    _fmt_num(pr["effect_size"], 4),
                    pr["effect_metric"],
                )
            )
        lines.append("")

    if figure_manifest:
        lines.extend(["## 6. Figures & Integrity Hashes", "", "| Figure | Question | Chart Type | SHA-256 `data_hash` |", "| --- | --- | --- | --- |"])
        for fig in figure_manifest:
            lines.append(
                "| `%s` | `%s` | `%s` | `%s` |"
                % (fig["relative_path"], fig["question_id"], fig["chart_type"], fig["data_hash"])
            )
        lines.append("")

    if warnings:
        lines.extend(["## 7. Soft Advisories & Warnings", ""])
        for w in warnings:
            lines.append("- %s" % w)
        lines.append("")

    lines.extend(
        [
            "## 8. Scientific Interpretation Guardrails",
            "",
            "1. **Source Grounding**: Every numeric value in this report was computed directly from the ingested observation table; no external or remembered dataset values were substituted.",
            "2. **Non-Significance vs Equivalence**: `p >= alpha` reflects insufficient evidence to reject the null hypothesis and MUST NOT be interpreted as proof of equivalence or zero physical difference.",
            "3. **Confidence Interval Scope**: A 95% confidence interval for the mean characterizes precision of the population mean estimate, not the prediction range of individual CTD bottle casts.",
            "4. **Rank-Based Tests**: Mann-Whitney U, Kruskal-Wallis, and Wilcoxon signed-rank evaluate stochastic dominance or symmetry around a location shift, not strictly sample medians unless distribution shapes match.",
            "5. **Association vs Causation**: Correlations and OLS regressions quantify statistical association; causal biogeochemical mechanisms require experimental or physical transport identification.",
            "6. **Independence Assumption**: `row_independence` is explicitly recorded as `unverified_from_table_alone`; repeated bottle depths from the same rosette cast or clustered hydrographic stations require design-level review.",
            "",
        ]
    )
    return "\n".join(lines)


def build_reproduce_script(
    skill_root: Path,
    source_path: Path,
    plan_payload: Dict[str, Any],
    expected_evidence_sha256: str,
    expected_fig_hashes: Dict[str, str],
) -> str:
    """Generate a standalone deterministic replay script with zero forbidden imports or temp helpers."""
    plan_json_literal = json.dumps(plan_payload, indent=2, sort_keys=True, ensure_ascii=True)
    fig_json_literal = json.dumps(expected_fig_hashes, indent=2, sort_keys=True, ensure_ascii=True)
    lines = [
        "import sys; sys.dont_write_bytecode = True",
        '"""Standalone deterministic replay script generated by ctd-stat-verify."""',
        "",
        "import argparse",
        "import json",
        "import secrets",
        "import shutil",
        "import tempfile",
        "from pathlib import Path",
        "",
        "SKILL_ROOT = Path(%r)" % str(skill_root.resolve()),
        "if str(SKILL_ROOT) not in sys.path:",
        "    sys.path.insert(0, str(SKILL_ROOT))",
        "",
        "from core.io_sqlite import load_tabular_source, make_temp_dir",
        "from core.quality_ledgers import clean_and_build_ledgers",
        "from core.stat_methods import execute_question_with_sensitivity",
        "from core.report_contract import generate_figures_for_questions",
        "",
        "DEFAULT_SOURCE = Path(%r)" % str(source_path.resolve()),
        "EXPECTED_FIG_HASHES = json.loads(%r)" % fig_json_literal,
        "EMBEDDED_PLAN = json.loads(%r)" % plan_json_literal,
        "",
        "",
        "def main() -> int:",
        '    parser = argparse.ArgumentParser(description="Deterministic replay verification for ctd-stat-verify.")',
        '    parser.add_argument("--source", type=str, default=str(DEFAULT_SOURCE))',
        "    args = parser.parse_args()",
        "    src = Path(args.source)",
        "    raw_cols, raw_rows, _ = load_tabular_source(",
        "        src,",
        '        sql_query=EMBEDDED_PLAN.get("sql_query"),',
        '        sqlite_table=EMBEDDED_PLAN.get("sqlite_table"),',
        "    )",
        "    cleaned = clean_and_build_ledgers(",
        "        raw_cols,",
        "        raw_rows,",
        '        column_roles=EMBEDDED_PLAN.get("column_roles"),',
        '        derive_specs=EMBEDDED_PLAN.get("derive"),',
        "    )",
        '    alpha = float(EMBEDDED_PLAN.get("alpha", 0.05))',
        "    q_results = [",
        "        execute_question_with_sensitivity(",
        "            q,",
        '            cleaned["typed_rows"],',
        '            cleaned["roles"],',
        '            cleaned["duplicate_extra_indices"],',
        '            cleaned["outlier_row_indices"],',
        "            alpha=alpha,",
        "        )",
        '        for q in EMBEDDED_PLAN.get("questions", [])',
        "    ]",
        '    figs = generate_figures_for_questions(cleaned["typed_rows"], q_results, cleaned["roles"])',
        '    recomputed = {f["relative_path"]: f["data_hash"] for f in figs}',
        "    mismatches = []",
        "    for k, expected_h in EXPECTED_FIG_HASHES.items():",
        "        if recomputed.get(k) != expected_h:",
        '            mismatches.append({"figure": k, "expected": expected_h, "actual": recomputed.get(k)})',
        "    summary = {",
        '        "status": "pass" if not mismatches else "fail",',
        '        "n_rows": len(raw_rows),',
        '        "n_questions": len(q_results),',
        '        "n_figures_verified": len(EXPECTED_FIG_HASHES),',
        '        "mismatches": mismatches,',
        "    }",
        "    print(json.dumps(summary, indent=2))",
        "    return 0 if not mismatches else 1",
        "",
        "",
        'if __name__ == "__main__":',
        "    sys.exit(main())",
        "",
    ]
    return "\n".join(lines)


def write_full_artifact_bundle(
    skill_root: Path,
    case_data: Dict[str, Any],
    source_meta: Dict[str, Any],
    raw_columns: Sequence[str],
    raw_rows: Sequence[Dict[str, str]],
    cleaned_bundle: Dict[str, Any],
    question_results: Sequence[Dict[str, Any]],
    plan_payload: Dict[str, Any],
    exploratory_screen: bool,
    output_dir: Path,
    work_dir: Path,
    warnings: List[str],
    input_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Write all 5 CSVs, JSONs, SVGs, report.md, reproduce.py, and result.json obeying output_contract."""
    contract = parse_output_contract(case_data)
    case_id = str(case_data.get("case_id") or "ctd_case_unnamed")
    work_artifacts_dir = work_dir / "artifacts"
    output_dir.mkdir(parents=True, exist_ok=True)
    work_artifacts_dir.mkdir(parents=True, exist_ok=True)

    artifact_locations: Dict[str, str] = {}

    def _place_csv(rel: str, fields: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Path:
        target, root, bucket = _resolve_artifact_target(rel, output_dir, work_artifacts_dir, contract)
        written = atomic_write_csv(target, fields, rows, allowed_root=root)
        artifact_locations[rel] = "%s:%s" % (bucket, str(written))
        return written

    def _place_json(rel: str, obj: Any) -> Path:
        target, root, bucket = _resolve_artifact_target(rel, output_dir, work_artifacts_dir, contract)
        written = atomic_write_json(target, obj, allowed_root=root)
        artifact_locations[rel] = "%s:%s" % (bucket, str(written))
        return written

    def _place_text(rel: str, txt: str) -> Path:
        target, root, bucket = _resolve_artifact_target(rel, output_dir, work_artifacts_dir, contract)
        written = atomic_write_text(target, txt, allowed_root=root)
        artifact_locations[rel] = "%s:%s" % (bucket, str(written))
        return written

    # 1-5: All 5 auditable CSVs
    _place_csv("raw_snapshot.csv", raw_columns, raw_rows)
    _place_csv("cleaned.csv", cleaned_bundle["columns"], cleaned_bundle["cleaned_rows"])
    _place_csv("row_quality.csv", ROW_QUALITY_FIELDS, cleaned_bundle["ledger_rows"])
    descriptives_rows = build_descriptives_rows(cleaned_bundle["typed_rows"], question_results)
    _place_csv("descriptives.csv", DESCRIPTIVES_FIELDS, descriptives_rows)
    posthoc_rows = build_posthoc_rows(question_results)
    _place_csv("posthoc.csv", POSTHOC_FIELDS, posthoc_rows)

    # Figures (deterministic SVGs with canonical SHA-256 data_hash)
    figures_full = generate_figures_for_questions(
        cleaned_bundle["typed_rows"], question_results, cleaned_bundle["roles"]
    )
    figure_manifest: List[Dict[str, Any]] = []
    fig_hash_map: Dict[str, str] = {}
    for fig in figures_full:
        rel = fig["relative_path"]
        _place_text(rel, fig["svg_text"])
        fig_hash_map[rel] = fig["data_hash"]
        figure_manifest.append(
            {
                "question_id": fig["question_id"],
                "chart_type": fig["chart_type"],
                "filename": fig["filename"],
                "relative_path": rel,
                "data_hash": fig["data_hash"],
            }
        )

    # assumptions.json (explicit row_independence = unverified_from_table_alone)
    assumptions_payload = {
        "case_id": case_id,
        "row_independence": "unverified_from_table_alone",
        "independence_note": (
            "Tabular records alone cannot verify statistical independence across repeated measurements, "
            "clusters, or spatial/temporal groupings."
        ),
        "by_question": {
            str(q.get("id", "q")): dict(
                q.get("assumptions") or {},
                row_independence="unverified_from_table_alone",
            )
            for q in question_results
        },
    }
    _place_json("assumptions.json", assumptions_payload)

    # analysis_evidence.json
    evidence_payload = {
        "skill": SKILL_NAME,
        "version": __version__,
        "case_id": case_id,
        "source_meta": source_meta,
        "exploratory_screen": exploratory_screen,
        "plan": plan_payload,
        "runtime_capabilities": runtime_capabilities(),
        "quality_summary": cleaned_bundle["summary"],
        "questions": list(question_results),
        "figures": figure_manifest,
        "warnings": list(warnings),
    }
    _place_json("analysis_evidence.json", evidence_payload)

    # report.md
    report_md = render_report_markdown(
        case_id=case_id,
        source_meta=source_meta,
        quality_summary=cleaned_bundle["summary"],
        question_results=question_results,
        descriptives_rows=descriptives_rows,
        posthoc_rows=posthoc_rows,
        figure_manifest=figure_manifest,
        exploratory_screen=exploratory_screen,
        warnings=warnings,
    )
    _place_text("report.md", report_md)

    # reproduce.py
    repro_code = build_reproduce_script(
        skill_root=skill_root,
        source_path=Path(source_meta["source_path"]),
        plan_payload=plan_payload,
        expected_evidence_sha256="",
        expected_fig_hashes=fig_hash_map,
    )
    _place_text("reproduce.py", repro_code)

    # Build canonical top-level summary fields so standard Q02 required_fields converge immediately
    statistical_results: List[Dict[str, Any]] = []
    interpretations: List[Dict[str, Any]] = []
    uncertainty_by_q: Dict[str, Any] = {}
    for q in question_results:
        qid = str(q.get("id") or "q")
        q_entry: Dict[str, Any] = {
            "id": qid,
            "title": q.get("title", qid),
            "method": q.get("selected_method") or q.get("method"),
            "status": q.get("status", "ok"),
            "statistic_name": q.get("statistic_name"),
            "statistic": q.get("statistic"),
            "p_value": q.get("p_value"),
            "p_holm_family": q.get("p_holm_family"),
            "effect_size": q.get("effect_size") or {},
            "ci_95": q.get("ci_95"),
            "assumptions": q.get("assumptions") or {"row_independence": "unverified_from_table_alone"},
            "duplicate_sensitivity": q.get("duplicate_sensitivity") or {},
            "outlier_sensitivity": q.get("outlier_sensitivity") or {},
        }
        if q.get("error"):
            q_entry["error"] = q.get("error")
        statistical_results.append(q_entry)

        q_notes = list(q.get("notes") or [])
        if not q_notes:
            if q.get("status") == "estimation_stopped":
                q_notes.append(str(q.get("error") or "Estimation stopped for this question."))
            elif q.get("p_value") is not None:
                q_notes.append(
                    "Observed %s p = %s (observational tabular evidence; association does not establish causation; row_independence=unverified_from_table_alone)."
                    % (q_entry["method"], _fmt_num(q.get("p_value"), 6))
                )
            else:
                q_notes.append("Descriptive/summary output generated from cleaned dataset.")
        interpretations.append(
            {
                "id": qid,
                "title": q.get("title", qid),
                "status": q.get("status", "ok"),
                "notes": q_notes,
            }
        )
        uncertainty_by_q[qid] = {
            "ci_95": q.get("ci_95"),
            "hodges_lehmann_ci_95": q.get("hodges_lehmann_ci_95"),
            "newcombe_wilson_rd_ci_95": q.get("newcombe_wilson_rd_ci_95"),
            "conditional_or_ci_95": q.get("conditional_or_ci_95"),
            "duplicate_sensitivity": q.get("duplicate_sensitivity") or {},
            "outlier_sensitivity": q.get("outlier_sensitivity") or {},
        }

    cleaning_rules_summary: Dict[str, Any] = {
        "missing_policy": "retain_blank_never_zero_fill",
        "invalid_numeric_policy": "coerce_to_blank_and_log",
        "duplicate_policy": "retain_by_default_with_duplicate_sensitivity",
        "outlier_policy": "flag_tukey_1.5iqr_and_modified_z_3.5_retain_with_sensitivity",
        "ledger_counts": cleaned_bundle["summary"].get("ledger_counts") or {},
        "column_roles": cleaned_bundle["summary"].get("column_roles") or {},
        "derived_columns": cleaned_bundle["summary"].get("derived_columns") or [],
    }
    uncertainty_detail: Dict[str, Any] = {
        "alpha": float(plan_payload.get("alpha", 0.05)),
        "row_independence": "unverified_from_table_alone",
        "by_question": uncertainty_by_q,
    }
    warn_brief = ("; ".join(str(w) for w in warnings[:4])) if warnings else "none"
    uncertainty_text = (
        "Alpha=%.3f; row_independence=unverified_from_table_alone (tabular records alone cannot confirm "
        "observation independence or causal direction); 95%% CIs, Holm multiplicity adjustments, duplicate "
        "and outlier sensitivity refits are reported across %d question(s); warnings: %s."
        % (float(plan_payload.get("alpha", 0.05)), len(question_results), warn_brief)
    )
    eff_input_dir = input_dir
    if eff_input_dir is None and source_meta.get("source_path"):
        cand_parent = Path(str(source_meta["source_path"])).parent
        if cand_parent.is_dir():
            eff_input_dir = cand_parent
    sources_map = _scan_input_sources(eff_input_dir)
    change_record, artifact_sha256 = _scan_output_change_record(output_dir, exclude_names=("result.json",))

    src_basename = Path(str(source_meta.get("source_path") or "dataset")).name
    summary_text = (
        "Analyzed %s (%d raw rows, %d cleaned rows) across %d statistical question(s) and %d figure(s) (%s)."
        % (
            src_basename,
            cleaned_bundle["summary"]["n_rows_raw"],
            cleaned_bundle["summary"]["n_rows_cleaned"],
            len(question_results),
            len(figure_manifest),
            "exploratory screen" if exploratory_screen else "explicit plan",
        )
    )
    deliverables_list = sorted(set(list(artifact_locations.keys()) + ["result.json"]))

    # Evaluate Harbor output_contract for result.json (strictly valid status_enum: completed/partial/failed)
    result_warnings = list(warnings)
    base_result: Dict[str, Any] = {
        "case_id": case_id,
        "skill": SKILL_NAME,
        "status": "completed",
        "summary": summary_text,
        "statistical_results": statistical_results,
        "interpretations": interpretations,
        "cleaning_rules": cleaning_rules_summary,
        "uncertainty": uncertainty_text,
        "uncertainty_detail": uncertainty_detail,
        "sources": sources_map,
        "change_record": change_record,
        "artifact_sha256": artifact_sha256,
        "deliverables": deliverables_list,
        "exploratory_screen": exploratory_screen,
        "n_rows_raw": cleaned_bundle["summary"]["n_rows_raw"],
        "n_rows_cleaned": cleaned_bundle["summary"]["n_rows_cleaned"],
        "n_questions": len(question_results),
        "n_figures": len(figure_manifest),
        "row_independence": "unverified_from_table_alone",
        "warnings": result_warnings,
        "artifacts": artifact_locations,
        "question_summary": [
            {
                "id": q.get("id"),
                "method": q.get("selected_method") or q.get("method"),
                "status": q.get("status", "ok"),
                "statistic": q.get("statistic"),
                "p_value": q.get("p_value"),
            }
            for q in question_results
        ],
    }

    missing_required = [k for k in contract["required_keys"] if k not in base_result or base_result[k] is None]
    needs_mapping = len(missing_required) > 0
    contract_valid = not needs_mapping
    if needs_mapping:
        advisory = (
            "Unmapped custom output_contract key(s) surfaced in output_contract_check.needs_agent_mapping: %s"
            % ", ".join(missing_required)
        )
        if advisory not in result_warnings:
            result_warnings.append(advisory)
    base_result["warnings"] = result_warnings
    base_result["contract_valid"] = contract_valid
    base_result["output_contract_check"] = {
        "mode": contract["mode"],
        "allowed_files": contract["allowed_files"],
        "required_files": contract["required_files"],
        "required_keys": contract["required_keys"],
        "required_fields": contract["required_fields"],
        "contracted_paths": contract["contracted_paths"],
        "missing_required_keys": missing_required,
        "needs_agent_mapping": needs_mapping,
        "contract_valid": contract_valid,
    }

    result_path = atomic_write_json(output_dir / "result.json", base_result, allowed_root=output_dir)
    artifact_locations["result.json"] = "output:%s" % str(result_path)
    return base_result


def apply_finalize_values(
    output_dir: Path,
    case_data: Dict[str, Any],
    values_path: Optional[Path] = None,
    input_dir: Optional[Path] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    """Overlay contract_values.json onto result.json with strict case_id and dual-mode contract validation."""
    result_file = ensure_safe_path(output_dir / "result.json", allowed_root=output_dir)
    if not result_file.exists():
        return False, {}, "Cannot finalize: result.json does not exist at %s" % str(result_file)

    current = json.loads(result_file.read_text(encoding="utf-8"))
    contract = parse_output_contract(case_data)
    overlay: Dict[str, Any] = {}
    overlay_absent = False
    if values_path is None:
        overlay_absent = True
    else:
        overlay_file = ensure_safe_path(values_path)
        if not overlay_file.exists():
            overlay_absent = True
        else:
            parsed = json.loads(overlay_file.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                return False, current, "Finalize values JSON must be a top-level JSON object."
            overlay = parsed

    expected_case_id = str(case_data.get("case_id") or current.get("case_id") or "")
    provided_cid = overlay.get("case_id")
    if provided_cid is None and isinstance(overlay.get("values"), dict):
        provided_cid = overlay["values"].get("case_id")
    if provided_cid is not None and expected_case_id and str(provided_cid) != expected_case_id:
        return (
            False,
            current,
            "Refusing finalize: case_id mismatch (expected '%s', got '%s')."
            % (expected_case_id, str(provided_cid)),
        )

    flat_overlay = _flatten_overlay_values(overlay)
    merged = dict(current)
    for k, v in flat_overlay.items():
        merged[k] = v
    raw_oc = contract.get("raw") if isinstance(contract.get("raw"), dict) else {}
    if contract["mode"] == "open" and isinstance(raw_oc.get("fields"), dict):
        fields_sub: Dict[str, Any] = dict(merged.get("fields") or {}) if isinstance(merged.get("fields"), dict) else {}
        for fk in sorted(raw_oc["fields"].keys()):
            if fk in flat_overlay:
                fields_sub[fk] = flat_overlay[fk]
            elif fk in merged:
                fields_sub[fk] = merged[fk]
        merged["fields"] = fields_sub
    if expected_case_id:
        merged["case_id"] = expected_case_id

    raw_status = str(overlay.get("status", current.get("status", "completed"))).strip().lower()
    target_status = raw_status if raw_status in ("completed", "partial", "failed") else "completed"
    merged["status"] = target_status

    # Ensure 5D provenance trio (sources, uncertainty string, change_record, artifact_sha256)
    if input_dir is not None and input_dir.is_dir():
        merged["sources"] = _scan_input_sources(input_dir)
    elif not isinstance(merged.get("sources"), dict):
        merged["sources"] = {}
    if not isinstance(merged.get("uncertainty"), str) or not str(merged.get("uncertainty")).strip():
        merged["uncertainty"] = (
            "Statistical verification is bounded by observational tabular evidence; "
            "row_independence=unverified_from_table_alone; see uncertainty_detail and warnings."
        )
    cr, asha = _scan_output_change_record(output_dir, exclude_names=("result.json",))
    merged["change_record"] = cr
    merged["artifact_sha256"] = asha

    missing_required = [
        k for k in contract["required_keys"]
        if k not in merged or merged[k] is None
    ]

    if overlay_absent and values_path is not None and contract["mode"] != "open":
        return False, current, "Finalize values file not found: %s" % str(values_path)

    if contract["mode"] == "strict_allowlist" and target_status == "completed" and missing_required:
        return (
            False,
            current,
            "Refusing to mark status='completed' in strict mode: missing mandatory contract key(s): %s"
            % ", ".join(missing_required),
        )

    merged_warnings = list(merged.get("warnings") or [])
    if missing_required:
        advisory = (
            "Open-mode unmapped custom contract key(s) surfaced in output_contract_check.needs_agent_mapping: %s"
            % ", ".join(missing_required)
        )
        if advisory not in merged_warnings:
            merged_warnings.append(advisory)
    merged["warnings"] = merged_warnings
    merged["contract_valid"] = len(missing_required) == 0
    merged["output_contract_check"] = {
        "mode": contract["mode"],
        "allowed_files": contract["allowed_files"],
        "required_files": contract["required_files"],
        "required_keys": contract["required_keys"],
        "required_fields": contract["required_fields"],
        "contracted_paths": contract["contracted_paths"],
        "missing_required_keys": missing_required,
        "needs_agent_mapping": len(missing_required) > 0,
        "contract_valid": len(missing_required) == 0,
    }
    atomic_write_json(result_file, merged, allowed_root=output_dir)
    return True, merged, "Finalize succeeded; status=%s; contract_valid=%s." % (
        merged["status"],
        str(len(missing_required) == 0).lower(),
    )
