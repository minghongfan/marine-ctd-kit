import sys; sys.dont_write_bytecode = True
"""Stage 4 Okabe-Ito SVG/PNG figures + Stage 5 {{metric_key}} hydration, reproduce.py, and audit."""

import csv
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape

from core.flow_stats import (
    _extract_float,
    correlation_suite_dual_track,
    format_metric_value,
    multi_group_dual_track,
    ols_hc3_regression_with_sensitivity,
    summarize_group,
    two_group_dual_track,
)
from core.io_safety import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    ensure_no_symlink,
    load_json_file,
    read_text_multi_encoding,
    sha256_text,
)

try:
    import matplotlib as _mpl
    _mpl.use("Agg")
    import matplotlib.pyplot as _plt
    HAS_MATPLOTLIB = True
except ImportError:
    _mpl = None
    _plt = None
    HAS_MATPLOTLIB = False


# Colorblind-safe Okabe-Ito palette (2008).
OKABE_ITO = (
    "#0072B2",  # Blue
    "#D55E00",  # Vermilion
    "#009E73",  # Bluish green
    "#E69F00",  # Orange
    "#CC79A7",  # Reddish purple
    "#56B4E9",  # Sky blue
    "#F0E442",  # Yellow
    "#000000",  # Black
)

PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
DEFAULT_REPORT_TEMPLATE = """# Marine Biogeochemistry Multi-Source Workflow Report

**Pipeline**: `cruise-multi-flow` (5-stage verified hydrographic & bottle chemistry workflow)
**Dataset SHA-256 (`cleaned.csv`)**: `{{cleaned_data_sha256}}` (short: `{{cleaned_data_sha256_short}}`)

## 1. Intake, Reconciliation & Join Cardinality Guard

- Joined analysis rows: **{{dataset_total_rows}}** across **{{dataset_join_steps}}** join step(s)
- Verified join cardinality sequence: `{{dataset_join_cardinality}}`
- Outcome variable: `{{outcome_column}}`; primary predictor: `{{primary_predictor}}`; grouping variable: `{{group_column}}`

## 2. Transparent Cleaning & Four Quality Ledgers

Missing values and instrument sentinels remain strictly blank (`""`) in `cleaned.csv` (zero-filling is prohibited), while genuine physical zeros are preserved (**{{qc_true_zero_cells}}** true-zero cell(s)).

| Quality Ledger | Flagged Cells / Groups | Flagged Rows | Policy |
|---|---:|---:|---|
| Missing / Sentinel | {{qc_missing_cells}} | {{qc_missing_rows}} | Kept blank `""`, never zero-filled |
| Invalid Numeric | {{qc_invalid_numeric_cells}} | {{qc_invalid_numeric_rows}} | Kept blank `""`, logged verbatim |
| Exact Duplicate Group | {{qc_duplicate_groups}} group(s) | {{qc_duplicate_extra_rows}} extra row(s) | Retained with sensitivity flag |
| Outlier (Tukey 1.5xIQR + Mod-Z > 3.5) | {{qc_outlier_cells}} | {{qc_outlier_rows}} | Flagged and retained |

## 3. Dual-Track Statistical Inference

### 3.1 Two-Group Comparison (`{{twogroup_a}}` vs `{{twogroup_b}}`)

- Group `{{twogroup_a}}` (`n={{twogroup_a_n}}`, mean `{{twogroup_a_mean}}`) vs `{{twogroup_b}}` (`n={{twogroup_b_n}}`, mean `{{twogroup_b_mean}}`)
- **Parametric (Welch t-test)**: `t={{twogroup_welch_t}}`, `df={{twogroup_welch_df}}`, `p={{twogroup_welch_p}}`, mean diff `{{twogroup_mean_diff}}` (95% CI `[{{twogroup_welch_ci_low}}, {{twogroup_welch_ci_high}}]`), Cohen's `d={{twogroup_cohens_d}}`
- **Non-parametric (Mann-Whitney U)**: `U={{twogroup_mwu_u}}`, `p={{twogroup_mwu_p}}`, Hodges-Lehmann shift `{{twogroup_hl_shift}}`, rank-biserial `r={{twogroup_rank_biserial_r}}`

### 3.2 Multi-Group Comparison (`k={{multigroup_k}}`, `N={{multigroup_n}}`)

- **Parametric (One-way / Welch ANOVA)**: One-way `F={{multigroup_anova_f}}` (`p={{multigroup_anova_p}}`, `eta2={{multigroup_eta2}}`); Welch `F={{multigroup_welch_f}}` (`p={{multigroup_welch_p}}`)
- **Non-parametric (Kruskal-Wallis)**: `H={{multigroup_kw_h}}` (`p={{multigroup_kw_p}}`, `epsilon2={{multigroup_epsilon2}}`) with Holm-Bonferroni pairwise posthoc in `stats_summary.json`

### 3.3 Dual-Track Correlation (`{{corr_primary_pair}}`, `n={{corr_primary_n}}`, family size `{{corr_pair_count}}`)

- **Parametric (Pearson)**: `r={{corr_primary_pearson_r}}` (Fisher-z 95% CI `[{{corr_primary_pearson_ci_low}}, {{corr_primary_pearson_ci_high}}]`), `p_raw={{corr_primary_pearson_p_raw}}`, `p_holm={{corr_primary_pearson_p_holm}}`
- **Non-parametric (Spearman)**: `rho={{corr_primary_spearman_rho}}` (Fisher-z 95% CI `[{{corr_primary_spearman_ci_low}}, {{corr_primary_spearman_ci_high}}]`), `p_raw={{corr_primary_spearman_p_raw}}`, `p_holm={{corr_primary_spearman_p_holm}}`

### 3.4 OLS Regression with HC3 Robust SE/CI & Diagnostics (`n={{reg_n}}`)

- Model fit: `R2={{reg_r2}}`, adjusted `R2={{reg_adj_r2}}`, `RMSE={{reg_rmse}}`, intercept `{{reg_intercept}}`
- Primary predictor (`{{primary_predictor}}`) slope: `{{reg_slope}}`
  - Classical OLS: `SE={{reg_slope_se_classical}}`, `p={{reg_slope_p_classical}}`, 95% CI `[{{reg_slope_ci_classical_low}}, {{reg_slope_ci_classical_high}}]`
  - HC3 Robust: `SE={{reg_slope_se_hc3}}`, `p={{reg_slope_p_hc3}}`, 95% CI `[{{reg_slope_ci_hc3_low}}, {{reg_slope_ci_hc3_high}}]`
- Diagnostics: Residual normality (`{{reg_shapiro_backend}}`) `W={{reg_shapiro_w}}` (`p={{reg_shapiro_p}}`); Breusch-Pagan `LM={{reg_bp_lm}}` (`p={{reg_bp_p}}`); Cook's D threshold `{{reg_cooks_threshold}}`, max `{{reg_cooks_max}}`, influential points `{{reg_cooks_influential_n}}`

## 4. Sensitivity Analyses

- Cook's D `> 4/n` refit: `n={{reg_cooks_refit_n}}`, slope `{{reg_cooks_refit_slope}}` (change `{{reg_cooks_slope_change_pct}}`), `R2={{reg_cooks_refit_r2}}`
- Exact duplicates dropped: `n={{sens_dedup_n}}`, primary slope `{{sens_dedup_slope}}`
- Flagged outliers excluded: `n={{sens_no_outlier_n}}`, primary slope `{{sens_no_outlier_slope}}`

## 5. Publication Figures & Reproducibility

- Figures in `figures/` use the colorblind-safe Okabe-Ito palette, explicit 95% CI error-bar definitions, zero-baseline bar compliance, and embed `data_hash={{cleaned_data_sha256}}`.
- Full deterministic replay script: `reproduce.py`.
"""


class HydrationError(ValueError):
    """Raised when report template hydration encounters missing or unresolved keys."""


def _nice_bounds(lo: float, hi: float, pad_frac: float = 0.08, force_zero_base: bool = False) -> Tuple[float, float]:
    if force_zero_base:
        lo = min(0.0, lo)
        hi = max(0.0, hi)
    span = hi - lo
    if span <= 1e-12:
        span = max(1.0, abs(hi) * 0.2)
    out_lo = lo if (force_zero_base and lo == 0.0) else (lo - span * pad_frac)
    out_hi = hi if (force_zero_base and hi == 0.0) else (hi + span * pad_frac)
    if out_lo == out_hi:
        out_hi = out_lo + 1.0
    return out_lo, out_hi


def _render_group_bar_svg(
    group_summaries: Dict[str, Dict[str, Any]],
    group_col: str,
    outcome_col: str,
    data_hash: str,
) -> Tuple[str, Dict[str, Any]]:
    """Build deterministic Okabe-Ito SVG bar chart with zero baseline and 95% CI error bars."""
    names = sorted(group_summaries.keys())
    means = [float(group_summaries[g]["mean"]) for g in names]
    ci_lows = [float(group_summaries[g]["ci95_low"]) for g in names]
    ci_highs = [float(group_summaries[g]["ci95_high"]) for g in names]
    ns = [int(group_summaries[g]["n"]) for g in names]

    all_y = [0.0] + means + ci_lows + ci_highs
    y_min, y_max = _nice_bounds(min(all_y), max(all_y), pad_frac=0.12, force_zero_base=True)

    width = 760.0
    height = 460.0
    left = 86.0
    right = 40.0
    top = 64.0
    bottom = 96.0
    plot_w = width - left - right
    plot_h = height - top - bottom

    def y_to_px(v: float) -> float:
        return top + plot_h * (1.0 - (v - y_min) / (y_max - y_min))

    y0_px = y_to_px(0.0)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="760" height="460" viewBox="0 0 760 460">',
        '<metadata id="cruise-multi-flow-meta">'
        + xml_escape(
            json.dumps(
                {
                    "figure": "group_means_ci95",
                    "palette": "Okabe-Ito",
                    "error_bar_definition": "95% Student-t CI of group mean",
                    "zero_baseline": True,
                    "y_axis_min": y_min,
                    "data_hash": data_hash,
                },
                sort_keys=True,
            )
        )
        + "</metadata>",
        '<rect x="0" y="0" width="760" height="460" fill="#FFFFFF"/>',
        '<text x="380" y="28" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="16" font-weight="bold" fill="#111111">%s</text>'
        % xml_escape("%s by %s (Mean +/- 95%% CI)" % (outcome_col, group_col)),
        '<text x="380" y="47" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="11" fill="#444444">%s</text>'
        % xml_escape("Error bars: 95% Student-t CI of group mean | Zero-baseline bar chart | Okabe-Ito palette"),
    ]

    # Horizontal gridlines and y-axis ticks.
    n_ticks = 5
    for idx in range(n_ticks + 1):
        val = y_min + (y_max - y_min) * float(idx) / float(n_ticks)
        py = y_to_px(val)
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#E5E7EB" stroke-width="1"/>'
            % (left, py, width - right, py)
        )
        parts.append(
            '<text x="%.1f" y="%.1f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="11" fill="#333333">%.2f</text>' % (left - 8.0, py + 4.0, val)
        )

    # Axes and zero baseline.
    parts.append(
        '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="1.5"/>'
        % (left, top, left, top + plot_h)
    )
    parts.append(
        '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="1.5"/>'
        % (left, y0_px, width - right, y0_px)
    )

    slot = plot_w / float(max(1, len(names)))
    bar_w = min(84.0, slot * 0.56)
    for idx, gname in enumerate(names):
        cx = left + slot * (float(idx) + 0.5)
        bx = cx - bar_w * 0.5
        ym = y_to_px(means[idx])
        bar_top = min(ym, y0_px)
        bar_h = abs(y0_px - ym)
        color = OKABE_ITO[idx % len(OKABE_ITO)]
        parts.append(
            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.88" '
            'stroke="#111111" stroke-width="1"/>'
            % (bx, bar_top, bar_w, max(0.5, bar_h), color)
        )
        # 95% CI whisker.
        y_hi = y_to_px(ci_highs[idx])
        y_lo = y_to_px(ci_lows[idx])
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="2"/>'
            % (cx, y_hi, cx, y_lo)
        )
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="2"/>'
            % (cx - 8.0, y_hi, cx + 8.0, y_hi)
        )
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="2"/>'
            % (cx - 8.0, y_lo, cx + 8.0, y_lo)
        )
        parts.append(
            '<text x="%.1f" y="%.1f" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="11" fill="#111111">%s</text>'
            % (cx, top + plot_h + 22.0, xml_escape(gname))
        )
        parts.append(
            '<text x="%.1f" y="%.1f" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="10" fill="#555555">n=%d</text>'
            % (cx, top + plot_h + 38.0, ns[idx])
        )

    parts.append(
        '<text x="22" y="%.1f" text-anchor="middle" transform="rotate(-90 22 %.1f)" '
        'font-family="DejaVu Sans, Arial, sans-serif" font-size="12" fill="#111111">%s</text>'
        % (top + plot_h * 0.5, top + plot_h * 0.5, xml_escape(outcome_col))
    )
    parts.append(
        '<text x="%.1f" y="%.1f" text-anchor="end" font-family="DejaVu Sans Mono, monospace" '
        'font-size="9.5" fill="#444444">data_hash=%s</text>'
        % (width - right, height - 12.0, xml_escape(data_hash))
    )
    parts.append("</svg>\n")

    meta = {
        "name": "fig1_group_comparison",
        "zero_baseline": True,
        "y_axis_min": y_min,
        "error_bar_definition": "95% Student-t CI of group mean",
        "palette": list(OKABE_ITO[:max(1, len(names))]),
        "data_hash": data_hash,
    }
    return "\n".join(parts), meta


def _render_regression_scatter_svg(
    points: Sequence[Tuple[float, float, str]],
    predictor_col: str,
    outcome_col: str,
    intercept: float,
    slope: float,
    r2: float,
    hc3_p: float,
    data_hash: str,
) -> Tuple[str, Dict[str, Any]]:
    """Build deterministic Okabe-Ito scatter + OLS fit SVG with embedded data_hash."""
    xs = [pt[0] for pt in points]
    ys = [pt[1] for pt in points]
    groups = sorted(set(pt[2] for pt in points))
    group_colors = {g: OKABE_ITO[i % len(OKABE_ITO)] for i, g in enumerate(groups)}

    x_min, x_max = _nice_bounds(min(xs), max(xs), pad_frac=0.08, force_zero_base=False)
    fit_y1 = intercept + slope * x_min
    fit_y2 = intercept + slope * x_max
    y_min, y_max = _nice_bounds(
        min(min(ys), fit_y1, fit_y2),
        max(max(ys), fit_y1, fit_y2),
        pad_frac=0.10,
        force_zero_base=False,
    )

    width = 760.0
    height = 460.0
    left = 86.0
    right = 150.0
    top = 64.0
    bottom = 86.0
    plot_w = width - left - right
    plot_h = height - top - bottom

    def x_to_px(v: float) -> float:
        return left + plot_w * (v - x_min) / (x_max - x_min)

    def y_to_px(v: float) -> float:
        return top + plot_h * (1.0 - (v - y_min) / (y_max - y_min))

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="760" height="460" viewBox="0 0 760 460">',
        '<metadata id="cruise-multi-flow-meta">'
        + xml_escape(
            json.dumps(
                {
                    "figure": "ols_hc3_scatter",
                    "palette": "Okabe-Ito",
                    "error_bar_definition": "OLS trend line annotated with HC3 robust p-value",
                    "data_hash": data_hash,
                },
                sort_keys=True,
            )
        )
        + "</metadata>",
        '<rect x="0" y="0" width="760" height="460" fill="#FFFFFF"/>',
        '<text x="340" y="28" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="16" font-weight="bold" fill="#111111">%s</text>'
        % xml_escape("%s vs %s (OLS + HC3 Robust Inference)" % (outcome_col, predictor_col)),
        '<text x="340" y="47" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="11" fill="#444444">%s</text>'
        % xml_escape(
            "Slope=%.4f | R2=%.4f | HC3 p=%s | Okabe-Ito palette"
            % (slope, r2, format_metric_value(hc3_p, "p"))
        ),
    ]

    for idx in range(6):
        yv = y_min + (y_max - y_min) * float(idx) / 5.0
        py = y_to_px(yv)
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#E5E7EB" stroke-width="1"/>'
            % (left, py, width - right, py)
        )
        parts.append(
            '<text x="%.1f" y="%.1f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="11" fill="#333333">%.2f</text>' % (left - 8.0, py + 4.0, yv)
        )
        xv = x_min + (x_max - x_min) * float(idx) / 5.0
        px = x_to_px(xv)
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#F3F4F6" stroke-width="1"/>'
            % (px, top, px, top + plot_h)
        )
        parts.append(
            '<text x="%.1f" y="%.1f" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="11" fill="#333333">%.2f</text>' % (px, top + plot_h + 20.0, xv)
        )

    parts.append(
        '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="none" stroke="#111111" stroke-width="1.3"/>'
        % (left, top, plot_w, plot_h)
    )

    for xv, yv, grp in points:
        parts.append(
            '<circle cx="%.1f" cy="%.1f" r="4.5" fill="%s" fill-opacity="0.82" '
            'stroke="#111111" stroke-width="0.7"/>'
            % (x_to_px(xv), y_to_px(yv), group_colors[grp])
        )

    parts.append(
        '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#000000" stroke-width="2.2" '
        'stroke-dasharray="6,3"/>'
        % (x_to_px(x_min), y_to_px(fit_y1), x_to_px(x_max), y_to_px(fit_y2))
    )

    # Legend.
    lx = width - right + 16.0
    ly = top + 12.0
    for idx, grp in enumerate(groups):
        cy = ly + float(idx) * 22.0
        parts.append(
            '<circle cx="%.1f" cy="%.1f" r="5" fill="%s" stroke="#111111" stroke-width="0.7"/>'
            % (lx, cy, group_colors[grp])
        )
        parts.append(
            '<text x="%.1f" y="%.1f" font-family="DejaVu Sans, Arial, sans-serif" '
            'font-size="11" fill="#111111">%s</text>' % (lx + 11.0, cy + 4.0, xml_escape(grp))
        )

    parts.append(
        '<text x="%.1f" y="%.1f" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="12" fill="#111111">%s</text>'
        % (left + plot_w * 0.5, top + plot_h + 44.0, xml_escape(predictor_col))
    )
    parts.append(
        '<text x="22" y="%.1f" text-anchor="middle" transform="rotate(-90 22 %.1f)" '
        'font-family="DejaVu Sans, Arial, sans-serif" font-size="12" fill="#111111">%s</text>'
        % (top + plot_h * 0.5, top + plot_h * 0.5, xml_escape(outcome_col))
    )
    parts.append(
        '<text x="%.1f" y="%.1f" text-anchor="end" font-family="DejaVu Sans Mono, monospace" '
        'font-size="9.5" fill="#444444">data_hash=%s</text>'
        % (width - 16.0, height - 12.0, xml_escape(data_hash))
    )
    parts.append("</svg>\n")

    meta = {
        "name": "fig2_regression_scatter",
        "zero_baseline": False,
        "error_bar_definition": "OLS trend line annotated with HC3 robust p-value",
        "palette": [group_colors[g] for g in groups],
        "data_hash": data_hash,
    }
    return "\n".join(parts), meta


def _render_matplotlib_pngs(
    figures_dir: Path,
    group_summaries: Dict[str, Dict[str, Any]],
    points: Sequence[Tuple[float, float, str]],
    group_col: str,
    predictor_col: str,
    outcome_col: str,
    intercept: float,
    slope: float,
    r2: float,
    hc3_p: float,
    data_hash: str,
) -> List[str]:
    """Render 300 DPI Okabe-Ito PNG figures with embedded PNG metadata when matplotlib exists."""
    if not HAS_MATPLOTLIB or _plt is None:
        return []

    created = []
    # Figure 1: Zero-baseline bar chart + 95% CI error bars.
    names = sorted(group_summaries.keys())
    means = [float(group_summaries[g]["mean"]) for g in names]
    yerr_lo = [max(0.0, float(group_summaries[g]["mean"]) - float(group_summaries[g]["ci95_low"])) for g in names]
    yerr_hi = [max(0.0, float(group_summaries[g]["ci95_high"]) - float(group_summaries[g]["mean"])) for g in names]
    colors = [OKABE_ITO[i % len(OKABE_ITO)] for i in range(len(names))]

    fig, ax = _plt.subplots(figsize=(7.6, 4.6), dpi=300)
    x_pos = list(range(len(names)))
    ax.bar(x_pos, means, color=colors, edgecolor="#111111", linewidth=0.9, alpha=0.88)
    ax.errorbar(
        x_pos,
        means,
        yerr=[yerr_lo, yerr_hi],
        fmt="none",
        ecolor="#111111",
        elinewidth=1.6,
        capsize=5,
    )
    ax.axhline(0.0, color="#111111", linewidth=1.0)
    low_lim = min(0.0, min(float(group_summaries[g]["ci95_low"]) for g in names))
    high_lim = max(0.0, max(float(group_summaries[g]["ci95_high"]) for g in names))
    pad = max(0.5, (high_lim - low_lim) * 0.14)
    ax.set_ylim(0.0 if low_lim == 0.0 else (low_lim - pad), high_lim + pad)
    ax.set_xticks(x_pos)
    ax.set_xticklabels(["%s\n(n=%d)" % (g, int(group_summaries[g]["n"])) for g in names])
    ax.set_ylabel(outcome_col)
    ax.set_title(
        "%s by %s\nError bars: 95%% Student-t CI of group mean | Zero-baseline | Okabe-Ito"
        % (outcome_col, group_col),
        fontsize=10,
    )
    ax.grid(axis="y", color="#E5E7EB", linestyle="-", linewidth=0.8)
    ax.set_axisbelow(True)
    fig.text(0.99, 0.01, "data_hash=%s" % data_hash, ha="right", va="bottom", fontsize=7, family="monospace")
    fig.tight_layout(rect=[0.0, 0.03, 1.0, 1.0])
    buf1 = io.BytesIO()
    fig.savefig(
        buf1,
        format="png",
        dpi=300,
        metadata={
            "Title": "fig1_group_comparison",
            "Description": "data_hash=%s; error_bar=95pct_CI; zero_baseline=true" % data_hash,
        },
    )
    _plt.close(fig)
    p1 = figures_dir / "fig1_group_comparison.png"
    atomic_write_bytes(p1, buf1.getvalue())
    created.append(p1.name)

    # Figure 2: Scatter + OLS fit.
    fig2, ax2 = _plt.subplots(figsize=(7.6, 4.6), dpi=300)
    groups = sorted(set(pt[2] for pt in points))
    for i, grp in enumerate(groups):
        gx = [pt[0] for pt in points if pt[2] == grp]
        gy = [pt[1] for pt in points if pt[2] == grp]
        ax2.scatter(
            gx,
            gy,
            label=grp,
            color=OKABE_ITO[i % len(OKABE_ITO)],
            edgecolors="#111111",
            linewidths=0.6,
            s=36,
            alpha=0.85,
        )
    xs_all = [pt[0] for pt in points]
    x_lo, x_hi = min(xs_all), max(xs_all)
    ax2.plot(
        [x_lo, x_hi],
        [intercept + slope * x_lo, intercept + slope * x_hi],
        color="#000000",
        linestyle="--",
        linewidth=1.8,
        label="OLS fit",
    )
    ax2.set_xlabel(predictor_col)
    ax2.set_ylabel(outcome_col)
    ax2.set_title(
        "%s vs %s (slope=%.4f, R2=%.4f, HC3 p=%s)"
        % (outcome_col, predictor_col, slope, r2, format_metric_value(hc3_p, "p")),
        fontsize=10,
    )
    ax2.legend(frameon=True, fontsize=8)
    ax2.grid(color="#E5E7EB", linestyle="-", linewidth=0.7)
    ax2.set_axisbelow(True)
    fig2.text(0.99, 0.01, "data_hash=%s" % data_hash, ha="right", va="bottom", fontsize=7, family="monospace")
    fig2.tight_layout(rect=[0.0, 0.03, 1.0, 1.0])
    buf2 = io.BytesIO()
    fig2.savefig(
        buf2,
        format="png",
        dpi=300,
        metadata={
            "Title": "fig2_regression_scatter",
            "Description": "data_hash=%s; palette=Okabe-Ito" % data_hash,
        },
    )
    _plt.close(fig2)
    p2 = figures_dir / "fig2_regression_scatter.png"
    atomic_write_bytes(p2, buf2.getvalue())
    created.append(p2.name)
    return created


def generate_stage4_figures(
    cleaned_rows: Sequence[Dict[str, str]],
    stats_summary: Dict[str, Any],
    cleaned_data_hash: str,
    out_dir: Path,
) -> Tuple[Dict[str, Any], List[str]]:
    """Generate deterministic Okabe-Ito SVGs and optional 300 DPI matplotlib PNGs."""
    figures_dir = out_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    warnings = []

    spec = stats_summary["analysis_spec"]
    group_col = spec["group_column"]
    outcome_col = spec["outcome_column"]
    predictor_col = spec["regression_predictors"][0]

    # Build group summaries covering all groups present.
    groups_map = {}
    for row in cleaned_rows:
        g = str(row.get(group_col, "")).strip()
        v = _extract_float(row, outcome_col)
        if g and v is not None:
            groups_map.setdefault(g, []).append(v)
    group_summaries = {
        g: summarize_group(vals) for g, vals in sorted(groups_map.items()) if len(vals) >= 2
    }

    svg1_text, meta1 = _render_group_bar_svg(
        group_summaries, group_col, outcome_col, cleaned_data_hash
    )
    svg1_path = atomic_write_text(figures_dir / "fig1_group_comparison.svg", svg1_text)

    points = []
    for row in cleaned_rows:
        xv = _extract_float(row, predictor_col)
        yv = _extract_float(row, outcome_col)
        grp = str(row.get(group_col, "")).strip() or "all"
        if xv is not None and yv is not None:
            points.append((xv, yv, grp))

    reg = stats_summary["regression"]
    intercept = float(reg["coefficients"][0]["estimate"])
    slope = float(reg["coefficients"][1]["estimate"])
    r2 = float(reg["r2"])
    hc3_p = float(reg["coefficients"][1]["p_hc3"])

    svg2_text, meta2 = _render_regression_scatter_svg(
        points, predictor_col, outcome_col, intercept, slope, r2, hc3_p, cleaned_data_hash
    )
    svg2_path = atomic_write_text(figures_dir / "fig2_regression_scatter.svg", svg2_text)

    png_files = []
    if HAS_MATPLOTLIB:
        try:
            png_files = _render_matplotlib_pngs(
                figures_dir,
                group_summaries,
                points,
                group_col,
                predictor_col,
                outcome_col,
                intercept,
                slope,
                r2,
                hc3_p,
                cleaned_data_hash,
            )
        except Exception as exc:
            warnings.append("Matplotlib PNG export failed cleanly (SVG preserved): %s" % exc)
    else:
        warnings.append(
            "Optional matplotlib package not installed; exported deterministic SVG figures only "
            "(300 DPI PNG export skipped gracefully)."
        )

    manifest = {
        "palette": "Okabe-Ito",
        "data_hash": cleaned_data_hash,
        "matplotlib_available": HAS_MATPLOTLIB,
        "dpi": 300 if png_files else None,
        "svg_files": [svg1_path.name, svg2_path.name],
        "png_files": png_files,
        "figures": [meta1, meta2],
    }
    atomic_write_json(figures_dir / "figures_manifest.json", manifest)
    return manifest, warnings


# --- Stage 5: Programmatic {{metric_key}} hydration + reproduce.py + Audit ---

def hydrate_report(
    metrics_registry: Dict[str, Any],
    out_dir: Path,
    template_text: Optional[str] = None,
) -> Tuple[Path, Dict[str, Any]]:
    """Hydrate report.md exclusively from metrics_registry.json and emit hydration_manifest.json."""
    template = template_text if template_text is not None else DEFAULT_REPORT_TEMPLATE
    metrics = metrics_registry.get("metrics", {})

    # Save exact template for deterministic re-hydration audits.
    atomic_write_text(out_dir / "report_template.md", template)

    hydrated_lines = []
    entries = []
    missing_keys = []

    for line_no, raw_line in enumerate(template.replace("\r\n", "\n").split("\n"), start=1):
        out_parts = []
        cursor = 0
        for match in PLACEHOLDER_RE.finditer(raw_line):
            key = match.group(1)
            out_parts.append(raw_line[cursor:match.start()])
            if key not in metrics:
                missing_keys.append((line_no, key))
                out_parts.append(match.group(0))
            else:
                formatted = str(metrics[key]["formatted"])
                out_parts.append(formatted)
                entries.append({
                    "key": key,
                    "placeholder": match.group(0),
                    "formatted": formatted,
                    "raw_value": metrics[key].get("value"),
                    "kind": metrics[key].get("kind"),
                    "line": line_no,
                })
            cursor = match.end()
        out_parts.append(raw_line[cursor:])
        hydrated_lines.append("".join(out_parts))

    if missing_keys:
        desc = ", ".join("L%d:{{%s}}" % (ln, k) for ln, k in missing_keys)
        raise HydrationError("Missing metric keys in metrics_registry.json: %s" % desc)

    report_text = "\n".join(hydrated_lines)
    if not report_text.endswith("\n"):
        report_text += "\n"

    unresolved = PLACEHOLDER_RE.findall(report_text)
    if unresolved:
        raise HydrationError("Unresolved placeholders remain in report.md: %s" % unresolved)

    report_path = atomic_write_text(out_dir / "report.md", report_text)
    manifest = {
        "schema_version": "1.0",
        "cleaned_data_sha256": metrics_registry.get("cleaned_data_sha256", ""),
        "template_sha256": sha256_text(template),
        "report_sha256": sha256_text(report_text),
        "hydrated_count": len(entries),
        "unique_keys_hydrated": sorted(set(e["key"] for e in entries)),
        "entries": entries,
    }
    atomic_write_json(out_dir / "hydration_manifest.json", manifest)
    return report_path, manifest


def emit_reproduce_script(
    skill_root: Path,
    input_dir: Path,
    spec_path: Path,
    work_dir: Path,
    output_dir: Path,
    artifacts_dir: Path,
) -> Path:
    """Emit standalone deterministic reproduce.py starting with bytecode-off line 1."""
    script = """import sys; sys.dont_write_bytecode = True
\"\"\"Standalone deterministic replay script generated by cruise-multi-flow.\"\"\"

import json
import subprocess
from pathlib import Path

SKILL_ROOT = Path(%r)
INPUT_DIR = Path(%r)
SPEC_PATH = Path(%r)
WORK_DIR = Path(%r)
OUTPUT_DIR = Path(%r)


def main() -> int:
    cli = SKILL_ROOT / "tools" / "cruise_flow.py"
    cmd_run = [
        sys.executable, "-B", str(cli), "run",
        "--input-dir", str(INPUT_DIR),
        "--spec", str(SPEC_PATH),
        "--work-dir", str(WORK_DIR),
        "--output-dir", str(OUTPUT_DIR),
    ]
    res_run = subprocess.run(cmd_run, check=False)
    if res_run.returncode != 0:
        return int(res_run.returncode)

    cmd_audit = [
        sys.executable, "-B", str(cli), "audit",
        "--work-dir", str(WORK_DIR),
        "--output-dir", str(OUTPUT_DIR),
    ]
    res_audit = subprocess.run(cmd_audit, check=False)
    if res_audit.returncode != 0:
        return int(res_audit.returncode)

    audit_path = WORK_DIR / "audit_report.json"
    if audit_path.exists():
        data = json.loads(audit_path.read_text(encoding="utf-8"))
        if not data.get("passed", False):
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
""" % (
        str(skill_root.resolve()),
        str(input_dir.resolve()),
        str(spec_path.resolve()),
        str(work_dir.resolve()),
        str(output_dir.resolve()),
    )
    return atomic_write_text(artifacts_dir / "reproduce.py", script)


def _read_csv_dicts(path: Path) -> Tuple[List[str], List[Dict[str, str]], str]:
    text, _ = read_text_multi_encoding(path)
    reader = csv.DictReader(io.StringIO(text))
    cols = list(reader.fieldnames or [])
    rows = [dict(r) for r in reader]
    return cols, rows, text


def run_independent_audit(
    work_dir: Path,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Independently verify all 5 stages, figure hashes, placeholders, and zero report drift."""
    ensure_no_symlink(work_dir)
    artifacts_dir = work_dir / "artifacts"
    checks = []

    def add_check(stage: str, name: str, passed: bool, detail: str) -> None:
        checks.append({
            "stage": stage,
            "check": name,
            "passed": bool(passed),
            "detail": detail,
        })

    # Stage 1: Join cardinality audit.
    join_audit_path = artifacts_dir / "join_audit.json"
    if not join_audit_path.exists():
        add_check("stage1", "join_audit_exists", False, "join_audit.json missing")
        join_audit = {}
    else:
        join_audit = load_json_file(join_audit_path)
        steps = join_audit.get("steps", [])
        unsafe = [
            s for s in steps
            if s.get("observed_cardinality") not in ("1:1", "1:m", "m:1")
            or not s.get("guard_passed", False)
        ]
        add_check(
            "stage1",
            "join_cardinality_guard",
            len(unsafe) == 0 and join_audit.get("all_guards_passed", False),
            "steps=%d unsafe=%d" % (len(steps), len(unsafe)),
        )

    # Stage 2: Cleaning no-zero-fill + 4 quality ledgers + hash verification.
    raw_path = artifacts_dir / "raw_snapshot.csv"
    cleaned_path = artifacts_dir / "cleaned.csv"
    quality_path = artifacts_dir / "row_quality.csv"
    cleaning_summary_path = artifacts_dir / "cleaning_summary.json"

    cleaned_rows = []
    cleaned_hash = ""
    if not (raw_path.exists() and cleaned_path.exists() and quality_path.exists() and cleaning_summary_path.exists()):
        add_check("stage2", "stage2_files_present", False, "Missing Stage 2 CSV/JSON artifacts")
        cleaning_summary = {}
        quality_rows = []
    else:
        _, raw_rows, _ = _read_csv_dicts(raw_path)
        _, cleaned_rows, cleaned_text = _read_csv_dicts(cleaned_path)
        q_cols, quality_rows, _ = _read_csv_dicts(quality_path)
        cleaning_summary = load_json_file(cleaning_summary_path)
        cleaned_hash = sha256_text(cleaned_text)

        req_q_cols = {
            "row_id", "missing_cols", "invalid_numeric_cols",
            "exact_duplicate_group", "outlier_cols",
        }
        has_4_ledgers = req_q_cols.issubset(set(q_cols)) and len(quality_rows) == len(cleaned_rows)
        add_check(
            "stage2",
            "four_quality_ledgers",
            has_4_ledgers,
            "quality_rows=%d cleaned_rows=%d" % (len(quality_rows), len(cleaned_rows)),
        )

        # Verify zero-fill violation NEVER occurred on missing or invalid_numeric cells.
        zero_fill_violations = []
        cleaned_by_id = {r["row_id"]: r for r in cleaned_rows}
        for qrow in quality_rows:
            rid = qrow["row_id"]
            crow = cleaned_by_id.get(rid, {})
            for field in ("missing_cols", "invalid_numeric_cols"):
                cols_str = qrow.get(field, "").strip()
                if not cols_str:
                    continue
                for col in cols_str.split(";"):
                    if col and crow.get(col, "") != "":
                        zero_fill_violations.append("%s.%s=%r" % (rid, col, crow.get(col)))
        add_check(
            "stage2",
            "no_zero_fill_on_missing_or_invalid",
            len(zero_fill_violations) == 0,
            "violations=%d (%s)" % (len(zero_fill_violations), ", ".join(zero_fill_violations[:5])),
        )
        add_check(
            "stage2",
            "cleaned_sha256_consistent",
            cleaned_hash == cleaning_summary.get("cleaned_csv_sha256"),
            "computed=%s recorded=%s" % (cleaned_hash[:16], str(cleaning_summary.get("cleaned_csv_sha256", ""))[:16]),
        )
        add_check(
            "stage2",
            "raw_and_cleaned_row_retention",
            len(raw_rows) == len(cleaned_rows),
            "raw_rows=%d cleaned_rows=%d" % (len(raw_rows), len(cleaned_rows)),
        )

    # Stage 3: Independent stats recomputation vs stats_summary & metrics_registry.
    stats_path = artifacts_dir / "stats_summary.json"
    registry_path = artifacts_dir / "metrics_registry.json"
    metrics_registry = {}
    if not (stats_path.exists() and registry_path.exists()):
        add_check("stage3", "stage3_files_present", False, "Missing stats_summary.json or metrics_registry.json")
    else:
        stats_summary = load_json_file(stats_path)
        metrics_registry = load_json_file(registry_path)
        spec = stats_summary.get("analysis_spec", {})
        group_col = spec.get("group_column")
        outcome_col = spec.get("outcome_column")
        predictors = spec.get("regression_predictors", [])
        two_pair = spec.get("two_group_pair", [])

        recomp_ok = True
        recomp_notes = []
        if cleaned_rows and group_col and outcome_col and len(two_pair) == 2 and predictors:
            gmap = {}
            for r in cleaned_rows:
                g = str(r.get(group_col, "")).strip()
                v = _extract_float(r, outcome_col)
                if g and v is not None:
                    gmap.setdefault(g, []).append(v)

            tg = two_group_dual_track(two_pair[0], gmap[two_pair[0]], two_pair[1], gmap[two_pair[1]])
            recorded_t = float(stats_summary["two_group"]["parametric"]["t_stat"])
            if abs(tg["parametric"]["t_stat"] - recorded_t) > 1e-6:
                recomp_ok = False
                recomp_notes.append("Welch t drift")

            recorded_u = float(stats_summary["two_group"]["nonparametric"]["u_stat"])
            if abs(tg["nonparametric"]["u_stat"] - recorded_u) > 1e-6:
                recomp_ok = False
                recomp_notes.append("Mann-Whitney U drift")

            # Recompute OLS + HC3.
            rx, ry, rids = [], [], []
            for r in cleaned_rows:
                yv = _extract_float(r, outcome_col)
                if yv is None:
                    continue
                xvals = [_extract_float(r, p) for p in predictors]
                if any(v is None for v in xvals):
                    continue
                rx.append([float(v) for v in xvals])
                ry.append(yv)
                rids.append(r["row_id"])

            reg_check = ols_hc3_regression_with_sensitivity(rx, ry, predictors, outcome_col, rids)
            rec_slope = float(stats_summary["regression"]["coefficients"][1]["estimate"])
            rec_hc3 = float(stats_summary["regression"]["coefficients"][1]["se_hc3"])
            if abs(reg_check["coefficients"][1]["estimate"] - rec_slope) > 1e-6:
                recomp_ok = False
                recomp_notes.append("OLS slope drift")
            if abs(reg_check["coefficients"][1]["se_hc3"] - rec_hc3) > 1e-6:
                recomp_ok = False
                recomp_notes.append("HC3 SE drift")

            # Verify multi-group if present.
            if stats_summary.get("multi_group") is not None:
                mg_groups = {g: vals for g, vals in gmap.items() if len(vals) >= 2}
                mg_check = multi_group_dual_track(mg_groups)
                rec_h = float(stats_summary["multi_group"]["nonparametric"]["kruskal_wallis"]["h_stat"])
                if abs(mg_check["nonparametric"]["kruskal_wallis"]["h_stat"] - rec_h) > 1e-6:
                    recomp_ok = False
                    recomp_notes.append("Kruskal-Wallis H drift")

            # Verify primary correlation if present.
            corrs = stats_summary.get("correlations", [])
            if corrs:
                cpairs = []
                for c in corrs:
                    cxs, cys = [], []
                    for r in cleaned_rows:
                        xv = _extract_float(r, c["x"])
                        yv = _extract_float(r, c["y"])
                        if xv is not None and yv is not None:
                            cxs.append(xv)
                            cys.append(yv)
                    cpairs.append((c["x"], c["y"], cxs, cys))
                ccheck = correlation_suite_dual_track(cpairs)
                if abs(ccheck[0]["spearman"]["rho"] - float(corrs[0]["spearman"]["rho"])) > 1e-6:
                    recomp_ok = False
                    recomp_notes.append("Spearman rho drift")

            # Cross-check key metrics in metrics_registry against stats_summary.
            mreg = metrics_registry.get("metrics", {})
            reg_slope_fmt = mreg.get("reg_slope", {}).get("formatted")
            if reg_slope_fmt != format_metric_value(rec_slope, "float"):
                recomp_ok = False
                recomp_notes.append("metrics_registry reg_slope mismatch")
        else:
            recomp_ok = False
            recomp_notes.append("Insufficient data for Stage 3 recomputation")

        add_check(
            "stage3",
            "dual_track_stats_recomputation",
            recomp_ok,
            "ok" if recomp_ok else "; ".join(recomp_notes),
        )
        add_check(
            "stage3",
            "registry_hash_matches_cleaned",
            metrics_registry.get("cleaned_data_sha256") == cleaned_hash,
            "registry=%s" % str(metrics_registry.get("cleaned_data_sha256", ""))[:16],
        )

    # Stage 4: SVG/PNG figure data_hash + zero-baseline check.
    figures_dir = artifacts_dir / "figures"
    fig_manifest_path = figures_dir / "figures_manifest.json"
    if not fig_manifest_path.exists():
        add_check("stage4", "figures_manifest_exists", False, "figures_manifest.json missing")
    else:
        fman = load_json_file(fig_manifest_path)
        svg_files = fman.get("svg_files", [])
        png_files = fman.get("png_files", [])
        svg_hash_ok = len(svg_files) >= 2
        svg_details = []
        for fn in svg_files:
            sp = figures_dir / fn
            if not sp.exists():
                svg_hash_ok = False
                svg_details.append("missing:%s" % fn)
                continue
            svg_text, _ = read_text_multi_encoding(sp)
            if cleaned_hash not in svg_text:
                svg_hash_ok = False
                svg_details.append("hash_missing:%s" % fn)
        png_ok = True
        for fn in png_files:
            pp = figures_dir / fn
            if not pp.exists():
                png_ok = False
                svg_details.append("missing_png:%s" % fn)
                continue
            raw_png = pp.read_bytes()
            if not raw_png.startswith(b"\x89PNG\r\n\x1a\n") or cleaned_hash.encode("ascii") not in raw_png:
                png_ok = False
                svg_details.append("png_hash_missing:%s" % fn)

        zero_base_ok = False
        for fig_meta in fman.get("figures", []):
            if fig_meta.get("name") == "fig1_group_comparison":
                zero_base_ok = bool(fig_meta.get("zero_baseline", False)) and float(fig_meta.get("y_axis_min", 1.0)) <= 0.0

        add_check(
            "stage4",
            "figures_data_hash_and_format",
            svg_hash_ok and png_ok,
            "svgs=%d pngs=%d issues=%s" % (len(svg_files), len(png_files), svg_details),
        )
        add_check(
            "stage4",
            "bar_chart_zero_baseline",
            zero_base_ok,
            "fig1 zero_baseline verified" if zero_base_ok else "fig1 zero_baseline failed",
        )

    # Stage 5: Zero unresolved placeholders + zero numeric/content drift vs metrics_registry.
    report_path = artifacts_dir / "report.md"
    template_path = artifacts_dir / "report_template.md"
    h_manifest_path = artifacts_dir / "hydration_manifest.json"
    reproduce_path = artifacts_dir / "reproduce.py"

    if not (report_path.exists() and h_manifest_path.exists() and template_path.exists()):
        add_check("stage5", "stage5_files_present", False, "Missing report.md, report_template.md, or hydration_manifest.json")
    else:
        report_text, _ = read_text_multi_encoding(report_path)
        template_text, _ = read_text_multi_encoding(template_path)
        h_manifest = load_json_file(h_manifest_path)

        unresolved = PLACEHOLDER_RE.findall(report_text)
        add_check(
            "stage5",
            "zero_unresolved_placeholders",
            len(unresolved) == 0,
            "unresolved=%s" % unresolved,
        )

        # Re-hydrate template deterministically from metrics_registry and compare exact lines & numbers!
        metrics = metrics_registry.get("metrics", {})
        drift_issues = []
        expected_lines = []
        for lno, tline in enumerate(template_text.split("\n"), start=1):
            parts = []
            cur = 0
            for m in PLACEHOLDER_RE.finditer(tline):
                key = m.group(1)
                parts.append(tline[cur:m.start()])
                if key not in metrics:
                    drift_issues.append("L%d:missing_registry_key:%s" % (lno, key))
                    parts.append(m.group(0))
                else:
                    parts.append(str(metrics[key]["formatted"]))
                cur = m.end()
            parts.append(tline[cur:])
            expected_lines.append("".join(parts))

        expected_report = "\n".join(expected_lines)
        if not expected_report.endswith("\n"):
            expected_report += "\n"
        actual_report = report_text if report_text.endswith("\n") else (report_text + "\n")

        if actual_report != expected_report:
            act_lines = actual_report.split("\n")
            exp_lines = expected_report.split("\n")
            max_l = max(len(act_lines), len(exp_lines))
            for idx in range(max_l):
                al = act_lines[idx] if idx < len(act_lines) else "<EOF>"
                el = exp_lines[idx] if idx < len(exp_lines) else "<EOF>"
                if al != el:
                    drift_issues.append("L%d_drift: expected=%r actual=%r" % (idx + 1, el[:120], al[:120]))
                    if len(drift_issues) >= 5:
                        break

        # Also check every hydration_manifest entry matches metrics_registry and appears on its line.
        actual_lines_list = actual_report.split("\n")
        for entry in h_manifest.get("entries", []):
            key = entry.get("key")
            lno = int(entry.get("line", 0))
            if key not in metrics:
                drift_issues.append("manifest_unknown_key:%s" % key)
                continue
            expected_val = str(metrics[key]["formatted"])
            if str(entry.get("formatted")) != expected_val:
                drift_issues.append("manifest_value_drift:%s" % key)
            if 1 <= lno <= len(actual_lines_list):
                if expected_val not in actual_lines_list[lno - 1]:
                    drift_issues.append("line_%d_missing_value:%s=%s" % (lno, key, expected_val))
            else:
                drift_issues.append("line_out_of_bounds:%d" % lno)

        if h_manifest.get("report_sha256") != sha256_text(actual_report):
            drift_issues.append("report_sha256_mismatch")

        add_check(
            "stage5",
            "zero_report_vs_registry_drift",
            len(drift_issues) == 0,
            "ok" if not drift_issues else "; ".join(drift_issues[:5]),
        )

    repro_ok = False
    repro_detail = "reproduce.py missing"
    if reproduce_path.exists():
        rtext, _ = read_text_multi_encoding(reproduce_path)
        first_line = rtext.split("\n")[0] if rtext else ""
        repro_ok = first_line == "import sys; sys.dont_write_bytecode = True"
        repro_detail = "line1_ok" if repro_ok else ("bad_line1=%r" % first_line)
    add_check("stage5", "reproduce_script_valid", repro_ok, repro_detail)

    passed_all = all(c["passed"] for c in checks)
    report = {
        "passed": passed_all,
        "total_checks": len(checks),
        "passed_checks": sum(1 for c in checks if c["passed"]),
        "failed_checks": [c for c in checks if not c["passed"]],
        "checks": checks,
        "work_dir": str(work_dir.resolve()),
        "output_dir": str(output_dir.resolve()) if output_dir is not None else None,
    }
    atomic_write_json(work_dir / "audit_report.json", report)
    return report
