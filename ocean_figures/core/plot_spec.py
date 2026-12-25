import sys; sys.dont_write_bytecode = True
"""Publication-grade oceanographic figure specification, stats, layout, and rendering."""

import hashlib
import html
import json
import math
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from core.color_audit import (
    PALETTES,
    audit_palette,
    get_palette,
    get_series_styles,
    parse_color,
    rgb_to_hex,
)
from core.io_utils import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    compute_canonical_data_hash,
    compute_file_sha256,
    ensure_safe_path,
    load_tabular_data,
    upsert_png_metadata_and_dpi,
)

try:
    import matplotlib as _mpl
    _mpl.use("Agg")
    import matplotlib.pyplot as _plt
    from matplotlib.patches import Rectangle as _MplRectangle
    HAS_MATPLOTLIB = True
except ImportError:
    _mpl = None
    _plt = None
    _MplRectangle = None
    HAS_MATPLOTLIB = False

VALID_CHART_TYPES = {"bar", "line", "profile", "scatter", "box_violin", "strip", "multi_panel"}
VALID_ERROR_TYPES = {"SD", "SEM", "CI95", "IQR"}
ERROR_DISPLAY_NAMES = {
    "SD": "SD",
    "SEM": "SEM",
    "CI95": "95% CI",
    "IQR": "IQR (Q25-Q75)",
}

# Two-tailed 95% Student-t critical values (alpha = 0.05) for df = 1..30
_T95_TABLE: Dict[int, float] = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
    21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595,
    26: 2.0555, 27: 2.0518, 28: 2.0484, 29: 2.0452, 30: 2.0423,
}


class SpecValidationError(ValueError):
    """Raised when a plot specification violates scientific or accessibility rules."""


def t_critical_95(df: int) -> float:
    """Return two-tailed 95% Student-t critical value for degrees of freedom >= 1."""
    if df <= 0:
        return 1.96
    if df in _T95_TABLE:
        return _T95_TABLE[df]
    # Cornish-Fisher expansion around z = 1.959964 for df > 30
    z = 1.959963984540054
    return z + (z ** 3 + z) / (4.0 * df) + (5.0 * z ** 5 + 16.0 * z ** 3 + 3.0 * z) / (96.0 * (df ** 2))


def _to_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return fv if math.isfinite(fv) else None
    text = str(val).strip()
    if text == "" or text.lower() in {"na", "n/a", "nan", "null", "none", "-999", "-9999"}:
        return None
    try:
        fv = float(text)
    except ValueError:
        return None
    return fv if math.isfinite(fv) else None


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo]))


def compute_group_stat(values: Sequence[float], error_type: Optional[str]) -> Dict[str, Any]:
    """Compute central tendency, dispersion, and sample size n from raw numeric values."""
    clean = sorted(float(v) for v in values if math.isfinite(float(v)))
    n = len(clean)
    if n == 0:
        raise SpecValidationError("Cannot summarize an empty numeric group.")
    mean_v = sum(clean) / n
    sd_v = statistics.stdev(clean) if n >= 2 else 0.0
    sem_v = sd_v / math.sqrt(n) if n >= 2 else 0.0
    ci95_v = t_critical_95(n - 1) * sem_v if n >= 2 else 0.0
    med_v = _quantile(clean, 0.5)
    q25_v = _quantile(clean, 0.25)
    q75_v = _quantile(clean, 0.75)

    et = error_type.upper() if isinstance(error_type, str) and error_type else None
    if et == "IQR":
        center = med_v
        err_lo = max(0.0, med_v - q25_v)
        err_hi = max(0.0, q75_v - med_v)
    elif et == "SD":
        center = mean_v
        err_lo = sd_v
        err_hi = sd_v
    elif et == "SEM":
        center = mean_v
        err_lo = sem_v
        err_hi = sem_v
    elif et == "CI95":
        center = mean_v
        err_lo = ci95_v
        err_hi = ci95_v
    else:
        center = mean_v
        err_lo = 0.0
        err_hi = 0.0

    return {
        "n": n,
        "center": round(center, 6),
        "mean": round(mean_v, 6),
        "median": round(med_v, 6),
        "sd": round(sd_v, 6),
        "sem": round(sem_v, 6),
        "ci95": round(ci95_v, 6),
        "q25": round(q25_v, 6),
        "q75": round(q75_v, 6),
        "min": round(clean[0], 6),
        "max": round(clean[-1], 6),
        "err_lo": round(err_lo, 6),
        "err_hi": round(err_hi, 6),
    }


def compute_ols_regression(xs: Sequence[float], ys: Sequence[float]) -> Optional[Dict[str, float]]:
    """Compute exact ordinary least squares linear regression in pure Python."""
    n = min(len(xs), len(ys))
    if n < 2:
        return None
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    sxx = sum((xs[i] - mx) ** 2 for i in range(n))
    syy = sum((ys[i] - my) ** 2 for i in range(n))
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    if sxx <= 1e-15:
        return None
    slope = sxy / sxx
    intercept = my - slope * mx
    r = sxy / math.sqrt(sxx * syy) if syy > 1e-15 else 0.0
    r2 = r * r
    return {
        "n": float(n),
        "slope": round(slope, 6),
        "intercept": round(intercept, 6),
        "r": round(r, 6),
        "r2": round(r2, 6),
    }


def _boxes_overlap(
    b1: Tuple[float, float, float, float],
    b2: Tuple[float, float, float, float],
    pad: float = 2.0,
) -> bool:
    """Return True if two (x0, y0, x1, y1) boxes overlap with padding."""
    return not (
        (b1[2] + pad) <= b2[0]
        or (b2[2] + pad) <= b1[0]
        or (b1[3] + pad) <= b2[1]
        or (b2[3] + pad) <= b1[1]
    )


def resolve_label_collisions(
    candidates: Sequence[Dict[str, Any]],
    canvas_bounds: Tuple[float, float, float, float],
    fixed_boxes: Optional[Sequence[Tuple[float, float, float, float]]] = None,
    padding: float = 3.0,
) -> List[Dict[str, Any]]:
    """Deterministically place text labels inside canvas_bounds with zero overlap.

    Each candidate dict has: text, x, y, width, height, ha ('left'|'center'|'right').
    Coordinates are in figure points with origin at bottom-left.
    """
    xmin, ymin, xmax, ymax = canvas_bounds
    occupied: List[Tuple[float, float, float, float]] = list(fixed_boxes or [])
    placed: List[Dict[str, Any]] = []

    def _make_box(cx: float, cy: float, w: float, h: float, ha: str) -> Tuple[float, float, float, float]:
        if ha == "center":
            x0 = cx - w * 0.5
        elif ha == "right":
            x0 = cx - w
        else:
            x0 = cx
        y0 = cy - h * 0.5
        return (x0, y0, x0 + w, y0 + h)

    def _clamp_pos(cx: float, cy: float, w: float, h: float, ha: str) -> Tuple[float, float]:
        if ha == "center":
            cx = max(xmin + w * 0.5, min(xmax - w * 0.5, cx))
        elif ha == "right":
            cx = max(xmin + w, min(xmax, cx))
        else:
            cx = max(xmin, min(xmax - w, cx))
        cy = max(ymin + h * 0.5, min(ymax - h * 0.5, cy))
        return cx, cy

    offsets: List[Tuple[float, float]] = [(0.0, 0.0)]
    for step in range(1, 14):
        dy = step * 8.5
        dx = step * 10.0
        offsets.extend([
            (0.0, dy),
            (0.0, -dy),
            (dx, 0.0),
            (-dx, 0.0),
            (dx, dy),
            (-dx, dy),
            (dx, -dy),
            (-dx, -dy),
        ])

    for cand in candidates:
        text = str(cand["text"])
        x = float(cand["x"])
        y = float(cand["y"])
        w = float(cand.get("width", max(14.0, len(text) * 5.6)))
        h = float(cand.get("height", 11.0))
        ha = str(cand.get("ha", "center"))

        chosen_x, chosen_y = _clamp_pos(x, y, w, h, ha)
        chosen_box = _make_box(chosen_x, chosen_y, w, h, ha)
        found = False
        for dx, dy in offsets:
            tx, ty = _clamp_pos(x + dx, y + dy, w, h, ha)
            box = _make_box(tx, ty, w, h, ha)
            if not any(_boxes_overlap(box, occ, pad=padding) for occ in occupied):
                chosen_x, chosen_y, chosen_box = tx, ty, box
                found = True
                break

        occupied.append(chosen_box)
        entry = dict(cand)
        entry["x"] = round(chosen_x, 2)
        entry["y"] = round(chosen_y, 2)
        entry["bbox"] = [round(v, 2) for v in chosen_box]
        entry["collision_free"] = found
        placed.append(entry)

    return placed


def _format_n_disclosure(n_by_group: Dict[str, int]) -> str:
    if not n_by_group:
        return "n = 0"
    vals = sorted(set(int(v) for v in n_by_group.values()))
    if len(vals) == 1:
        return "n = {} per group".format(vals[0])
    return "n = {}-{} per group".format(vals[0], vals[-1])


def _normalize_panel_spec(panel: Dict[str, Any], default_palette: str) -> Dict[str, Any]:
    """Validate and normalize a single plot specification (or panel inside multi_panel)."""
    p = dict(panel)
    chart_type = str(p.get("chart_type", "")).strip().lower()
    if chart_type not in VALID_CHART_TYPES or chart_type == "multi_panel":
        raise SpecValidationError("Unsupported panel chart_type: {!r}".format(chart_type))

    if not p.get("x_col") or not p.get("y_col"):
        raise SpecValidationError("Panel spec requires both 'x_col' and 'y_col'.")

    show_err = bool(p.get("show_error_bars", False))
    err_col = p.get("error_col") or p.get("yerr_col")
    raw_err_type = p.get("error_type")

    if show_err or err_col is not None or raw_err_type is not None:
        if raw_err_type is None or str(raw_err_type).strip() == "":
            raise SpecValidationError(
                "Ambiguous error bars refused: 'error_type' must explicitly be one of {} whenever error bars are enabled.".format(
                    sorted(VALID_ERROR_TYPES)
                )
            )
        norm_et = str(raw_err_type).strip().upper()
        if norm_et not in VALID_ERROR_TYPES:
            raise SpecValidationError(
                "Invalid error_type {!r}; must explicitly be one of {}.".format(
                    raw_err_type, sorted(VALID_ERROR_TYPES)
                )
            )
        p["error_type"] = norm_et
        p["show_error_bars"] = True
    else:
        p["error_type"] = None
        p["show_error_bars"] = False

    # Zero-baseline guard strictly enforced on bar charts
    ylim = p.get("ylim")
    if chart_type == "bar":
        if ylim is not None:
            if not (isinstance(ylim, (list, tuple)) and len(ylim) == 2):
                raise SpecValidationError("ylim must be a 2-element [ymin, ymax] list.")
            ymin, ymax = float(ylim[0]), float(ylim[1])
            if ymin > 0.0 or ymax < 0.0:
                raise SpecValidationError(
                    "Truncated non-zero bar baseline refused: bar chart ylim [{}, {}] must include 0.0. Use chart_type='line' or 'scatter' if zooming away from zero.".format(
                        ymin, ymax
                    )
                )
            p["ylim"] = [ymin, ymax]
        p["zero_baseline_enforced"] = True
    else:
        if ylim is not None:
            if not (isinstance(ylim, (list, tuple)) and len(ylim) == 2):
                raise SpecValidationError("ylim must be a 2-element [ymin, ymax] list.")
            p["ylim"] = [float(ylim[0]), float(ylim[1])]
        p["zero_baseline_enforced"] = False

    p["chart_type"] = chart_type
    p["palette"] = str(p.get("palette") or default_palette).strip().lower()
    p["invert_y"] = bool(p.get("invert_y", chart_type == "profile"))
    p["show_trendline"] = bool(p.get("show_trendline", chart_type == "scatter"))
    p["direct_labels"] = bool(p.get("direct_labels", True))
    p["redundant_encoding"] = bool(p.get("redundant_encoding", True))
    p["xlabel"] = str(p.get("xlabel") or p["x_col"])
    p["ylabel"] = str(p.get("ylabel") or p["y_col"])
    p["title"] = str(p.get("title") or "")
    return p


def validate_and_prepare_spec(
    raw_spec: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
    columns: Sequence[str],
) -> Dict[str, Any]:
    """Validate plot_spec against domain, statistical, zero-baseline, and accessibility rules."""
    if not isinstance(raw_spec, dict):
        raise SpecValidationError("Plot spec must be a JSON object.")

    spec = dict(raw_spec)
    chart_type = str(spec.get("chart_type", "")).strip().lower()
    if chart_type not in VALID_CHART_TYPES:
        raise SpecValidationError(
            "Invalid chart_type {!r}; expected one of {}.".format(chart_type, sorted(VALID_CHART_TYPES))
        )

    dpi = int(spec.get("dpi", 300))
    if dpi < 300:
        raise SpecValidationError("Publication DPI must be >= 300 (got {}).".format(dpi))
    spec["dpi"] = dpi

    background = rgb_to_hex(parse_color(spec.get("background", "#FFFFFF")))
    text_color = rgb_to_hex(parse_color(spec.get("text_color", "#1A1A1A")))
    spec["background"] = background
    spec["text_color"] = text_color

    palette_name = str(spec.get("palette", "okabe_ito")).strip().lower()
    custom_colors = spec.get("colors")
    if custom_colors is None and palette_name not in PALETTES:
        raise SpecValidationError("Unknown palette {!r}; valid palettes: {}".format(palette_name, sorted(PALETTES.keys())))
    spec["palette"] = palette_name

    if chart_type == "multi_panel":
        raw_panels = spec.get("panels")
        if not isinstance(raw_panels, list) or len(raw_panels) < 2:
            raise SpecValidationError("multi_panel requires a 'panels' list with at least 2 panels.")
        panels = [_normalize_panel_spec(p, palette_name) for p in raw_panels]
        for idx, panel in enumerate(panels):
            panel["panel_tag"] = str(panel.get("panel_tag") or chr(ord("a") + idx))
    else:
        panels = [_normalize_panel_spec(spec, palette_name)]

    col_set = set(columns)
    for panel in panels:
        for req_key in ("x_col", "y_col"):
            cname = panel[req_key]
            if cname not in col_set:
                raise SpecValidationError("Column {!r} not found in dataset columns {}.".format(cname, list(columns)))
        for opt_key in ("group_col", "error_col", "yerr_col", "n_col"):
            cname = panel.get(opt_key)
            if cname is not None and cname not in col_set:
                raise SpecValidationError("Optional column {!r} not found in dataset.".format(cname))

    # Determine number of distinct series for color audit
    max_series = 1
    for panel in panels:
        gcol = panel.get("group_col")
        if gcol:
            groups = sorted(set(str(r.get(gcol, "")).strip() for r in rows if str(r.get(gcol, "")).strip() != ""))
            max_series = max(max_series, len(groups))
        elif panel["chart_type"] == "bar":
            xvals = sorted(set(str(r.get(panel["x_col"], "")).strip() for r in rows if str(r.get(panel["x_col"], "")).strip() != ""))
            max_series = max(max_series, 1 if len(xvals) > 5 else 1)

    if custom_colors:
        series_colors = [rgb_to_hex(parse_color(c)) for c in custom_colors]
    else:
        series_colors = get_palette(palette_name, n=max_series)

    redundant_encoding = bool(spec.get("redundant_encoding", True))
    color_report = audit_palette(
        series_colors=series_colors,
        background=background,
        text_colors=(text_color,),
        redundant_encoding=redundant_encoding,
    )
    if not color_report["passed"]:
        raise SpecValidationError(
            "Palette accessibility audit failed: " + "; ".join(color_report["violations"])
        )

    spec["panels"] = panels
    spec["series_colors"] = series_colors
    spec["redundant_encoding"] = redundant_encoding
    spec["color_audit"] = color_report
    default_title = "Scientific Observation Figure"
    if panels:
        p0 = panels[0]
        if p0.get("ylabel") and p0.get("xlabel"):
            default_title = "{} vs {}".format(p0["ylabel"], p0["xlabel"])
        elif p0.get("y_col") and p0.get("x_col"):
            default_title = "{} by {}".format(
                str(p0["y_col"]).replace("_", " ").title(),
                str(p0["x_col"]).replace("_", " ").title(),
            )
    spec["title"] = str(spec.get("title") or default_title)
    spec["output_stem"] = str(spec.get("output_stem") or "figure")
    spec["figsize"] = list(spec.get("figsize") or ([11.0, 5.2] if chart_type == "multi_panel" else [7.6, 5.2]))
    return spec


def summarize_panel_data(
    panel: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Deterministically compute exact plotted statistics for a panel from raw rows."""
    chart_type = panel["chart_type"]
    x_col = panel["x_col"]
    y_col = panel["y_col"]
    g_col = panel.get("group_col")
    err_col = panel.get("error_col") or panel.get("yerr_col")
    n_col = panel.get("n_col")
    error_type = panel.get("error_type")
    show_err = bool(panel.get("show_error_bars", False))

    if chart_type in {"bar", "box_violin", "strip"}:
        # Categorical X, numeric Y, optional group
        x_order: List[str] = []
        g_order: List[str] = []
        buckets: Dict[Tuple[str, str], List[float]] = {}
        explicit_err: Dict[Tuple[str, str], List[float]] = {}
        explicit_n: Dict[Tuple[str, str], List[int]] = {}

        for row in rows:
            xv = str(row.get(x_col, "")).strip()
            yv = _to_float(row.get(y_col))
            if xv == "" or yv is None:
                continue
            gv = str(row.get(g_col, "All")).strip() if g_col else "All"
            if gv == "":
                gv = "All"
            if xv not in x_order:
                x_order.append(xv)
            if gv not in g_order:
                g_order.append(gv)
            key = (xv, gv)
            buckets.setdefault(key, []).append(yv)
            if err_col:
                ev = _to_float(row.get(err_col))
                if ev is not None:
                    explicit_err.setdefault(key, []).append(abs(ev))
            if n_col:
                nv = _to_float(row.get(n_col))
                if nv is not None and nv >= 1:
                    explicit_n.setdefault(key, []).append(int(round(nv)))

        if not x_order:
            raise SpecValidationError("No valid observations found for panel ({}, {}).".format(x_col, y_col))

        series_data: Dict[str, List[Dict[str, Any]]] = {}
        n_by_group: Dict[str, int] = {}
        all_y_lo: List[float] = []
        all_y_hi: List[float] = []

        for gv in g_order:
            entries: List[Dict[str, Any]] = []
            for xv in x_order:
                vals = buckets.get((xv, gv), [])
                if not vals:
                    continue
                stat = compute_group_stat(vals, error_type if show_err else None)
                if explicit_n.get((xv, gv)):
                    stat["n"] = int(explicit_n[(xv, gv)][0])
                if explicit_err.get((xv, gv)):
                    ev = explicit_err[(xv, gv)][0]
                    stat["err_lo"] = round(ev, 6)
                    stat["err_hi"] = round(ev, 6)
                elif show_err and error_type in {"SD", "SEM", "CI95"} and stat["n"] < 2:
                    raise SpecValidationError(
                        "Group ({}, {}) has n={} < 2; cannot compute {} error bar without explicit error_col.".format(
                            xv, gv, stat["n"], error_type
                        )
                    )
                label_key = "{}:{}".format(xv, gv) if g_col else xv
                n_by_group[label_key] = int(stat["n"])
                entry = dict(stat)
                entry["x"] = xv
                entry["group"] = gv
                entry["raw_values"] = [round(v, 6) for v in vals]
                entries.append(entry)
                if chart_type in {"box_violin", "strip"}:
                    all_y_lo.append(min(vals))
                    all_y_hi.append(max(vals))
                else:
                    all_y_lo.append(entry["center"] - (entry["err_lo"] if show_err else 0.0))
                    all_y_hi.append(entry["center"] + (entry["err_hi"] if show_err else 0.0))
            series_data[gv] = entries

        min_val = min(all_y_lo) if all_y_lo else 0.0
        max_val = max(all_y_hi) if all_y_hi else 1.0
        span = max(max_val - min_val, abs(max_val) * 0.1, 1e-6)
        if panel.get("ylim") is not None:
            ylim = [float(panel["ylim"][0]), float(panel["ylim"][1])]
        elif chart_type == "bar":
            ylo = 0.0 if min_val >= 0.0 else min_val - 0.15 * span
            yhi = 0.0 if max_val <= 0.0 else max_val + 0.24 * span
            ylim = [round(ylo, 6), round(yhi, 6)]
        else:
            ylim = [round(min_val - 0.14 * span, 6), round(max_val + 0.22 * span, 6)]

        return {
            "kind": chart_type,
            "x_categories": x_order,
            "groups": g_order,
            "series": series_data,
            "n_by_group": n_by_group,
            "ylim": ylim,
            "xlim": [-0.6, len(x_order) - 0.4],
            "zero_baseline_enforced": chart_type == "bar",
        }

    # Numeric X and numeric Y: line, profile, scatter
    g_order = []
    grouped_pts: Dict[str, List[Tuple[float, float]]] = {}
    for row in rows:
        xv = _to_float(row.get(x_col))
        yv = _to_float(row.get(y_col))
        if xv is None or yv is None:
            continue
        gv = str(row.get(g_col, "All")).strip() if g_col else "All"
        if gv == "":
            gv = "All"
        if gv not in g_order:
            g_order.append(gv)
        grouped_pts.setdefault(gv, []).append((xv, yv))

    if not g_order:
        raise SpecValidationError("No numeric (x, y) pairs found for ({}, {}).".format(x_col, y_col))

    series_out: Dict[str, List[Dict[str, Any]]] = {}
    regressions: Dict[str, Optional[Dict[str, float]]] = {}
    n_by_group = {}
    all_x: List[float] = []
    all_y: List[float] = []

    for gv in g_order:
        pts = grouped_pts[gv]
        n_by_group[gv] = len(pts)
        if chart_type == "scatter":
            entries = [{"x": round(px, 6), "y": round(py, 6), "n": 1} for px, py in pts]
            series_out[gv] = entries
            all_x.extend(px for px, _ in pts)
            all_y.extend(py for _, py in pts)
            if panel.get("show_trendline"):
                regressions[gv] = compute_ols_regression([p[0] for p in pts], [p[1] for p in pts])
        else:
            # Aggregate replicates at each depth/x bin cleanly
            if chart_type == "profile":
                # For depth profiles, Y is depth (vertical axis) and X is oceanographic variable
                by_y: Dict[float, List[float]] = {}
                for px, py in pts:
                    by_y.setdefault(round(py, 6), []).append(px)
                entries = []
                for ybin in sorted(by_y.keys()):
                    vals = by_y[ybin]
                    stat = compute_group_stat(vals, error_type if show_err else None)
                    entries.append({
                        "x": stat["center"],
                        "y": ybin,
                        "n": stat["n"],
                        "mean": stat["mean"],
                        "sd": stat["sd"],
                        "sem": stat["sem"],
                        "ci95": stat["ci95"],
                        "err_lo": stat["err_lo"] if show_err else 0.0,
                        "err_hi": stat["err_hi"] if show_err else 0.0,
                    })
                    all_x.extend([stat["center"] - (stat["err_lo"] if show_err else 0.0), stat["center"] + (stat["err_hi"] if show_err else 0.0)])
                    all_y.append(ybin)
                series_out[gv] = entries
            else:
                by_x: Dict[float, List[float]] = {}
                for px, py in pts:
                    by_x.setdefault(round(px, 6), []).append(py)
                entries = []
                for xbin in sorted(by_x.keys()):
                    vals = by_x[xbin]
                    stat = compute_group_stat(vals, error_type if show_err else None)
                    entries.append({
                        "x": xbin,
                        "y": stat["center"],
                        "n": stat["n"],
                        "mean": stat["mean"],
                        "sd": stat["sd"],
                        "sem": stat["sem"],
                        "ci95": stat["ci95"],
                        "err_lo": stat["err_lo"] if show_err else 0.0,
                        "err_hi": stat["err_hi"] if show_err else 0.0,
                    })
                    all_x.append(xbin)
                    all_y.extend([stat["center"] - (stat["err_lo"] if show_err else 0.0), stat["center"] + (stat["err_hi"] if show_err else 0.0)])
                series_out[gv] = entries

    xspan = max(max(all_x) - min(all_x), 1e-6)
    yspan = max(max(all_y) - min(all_y), 1e-6)
    xlim = [round(min(all_x) - 0.08 * xspan, 6), round(max(all_x) + 0.16 * xspan, 6)]
    if panel.get("ylim") is not None:
        ylim = [float(panel["ylim"][0]), float(panel["ylim"][1])]
    else:
        ylim = [round(min(all_y) - 0.08 * yspan, 6), round(max(all_y) + 0.14 * yspan, 6)]

    return {
        "kind": chart_type,
        "groups": g_order,
        "series": series_out,
        "regressions": regressions,
        "n_by_group": n_by_group,
        "xlim": xlim,
        "ylim": ylim,
        "invert_y": bool(panel.get("invert_y", chart_type == "profile")),
        "zero_baseline_enforced": False,
    }


def _inject_svg_metadata(svg_text: str, meta: Dict[str, str]) -> str:
    """Embed canonical lineage metadata inside an SVG <metadata> block."""
    lines = ["  <metadata id=\"ocean-fig-craft-metadata\">"]
    lines.append("    <ocean_fig_meta xmlns=\"https://ocean-fig-craft.local/ns/1.0\">")
    for k in sorted(meta.keys()):
        val = html.escape(str(meta[k]))
        lines.append("      <item key=\"{}\">{}</item>".format(html.escape(k), val))
    lines.append("    </ocean_fig_meta>")
    lines.append("  </metadata>")
    block = "\n".join(lines) + "\n"
    idx = svg_text.find(">")
    if idx == -1:
        return svg_text
    # Find the closing '>' of the opening <svg ...> tag
    svg_open = svg_text.find("<svg")
    if svg_open == -1:
        return svg_text
    close_open = svg_text.find(">", svg_open)
    if close_open == -1:
        return svg_text
    return svg_text[:close_open + 1] + "\n" + block + svg_text[close_open + 1:]


def _build_disclosure_line(panels: Sequence[Dict[str, Any]], summaries: Sequence[Dict[str, Any]]) -> str:
    """Build explicit error-bar and sample-size disclosure line."""
    parts: List[str] = []
    for idx, (panel, summary) in enumerate(zip(panels, summaries)):
        n_desc = _format_n_disclosure(summary.get("n_by_group") or {})
        prefix = "Panel {}: ".format(panel.get("panel_tag")) if len(panels) > 1 else ""
        if panel.get("show_error_bars") and panel.get("error_type"):
            et_label = ERROR_DISPLAY_NAMES.get(panel["error_type"], panel["error_type"])
            parts.append("{}Error bars: {} ({})".format(prefix, et_label, n_desc))
        else:
            parts.append("{}Sample size: {}".format(prefix, n_desc))
    return " | ".join(parts)


def _deterministic_jitter(seed_key: str, scale: float = 0.14) -> float:
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
    return (val * 2.0 - 1.0) * scale


def _render_matplotlib(
    spec: Dict[str, Any],
    summaries: Sequence[Dict[str, Any]],
    out_dir: Path,
    stem: str,
    data_hash: str,
    source_file_sha256: str,
    disclosure_text: str,
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Render SVG, vector PDF, and 300+ DPI PNG in one deterministic matplotlib pass."""
    _mpl.rcParams["svg.fonttype"] = "none"
    _mpl.rcParams["pdf.fonttype"] = 42
    _mpl.rcParams["ps.fonttype"] = 42
    _mpl.rcParams["font.family"] = "DejaVu Sans"
    _mpl.rcParams["axes.spines.top"] = False
    _mpl.rcParams["axes.spines.right"] = False
    _mpl.rcParams["axes.edgecolor"] = "#333333"
    _mpl.rcParams["axes.linewidth"] = 0.9
    _mpl.rcParams["xtick.color"] = "#1A1A1A"
    _mpl.rcParams["ytick.color"] = "#1A1A1A"
    _mpl.rcParams["text.color"] = spec["text_color"]

    panels = spec["panels"]
    n_panels = len(panels)
    fig_w, fig_h = float(spec["figsize"][0]), float(spec["figsize"][1])
    dpi = int(spec["dpi"])

    fig, axes = _plt.subplots(1, n_panels, figsize=(fig_w, fig_h), dpi=dpi, squeeze=False)
    fig.patch.set_facecolor(spec["background"])
    axes_flat = list(axes[0])

    # Reserve generous margins so titles, axis labels, and footer disclosure never clip or overlap
    if n_panels == 1:
        fig.subplots_adjust(left=0.14, right=0.95, top=0.82, bottom=0.20)
    else:
        fig.subplots_adjust(left=0.09, right=0.96, top=0.80, bottom=0.21, wspace=0.34)

    fig.suptitle(spec["title"], fontsize=12.5, fontweight="bold", y=0.95, color=spec["text_color"])
    fig.text(
        0.5,
        0.045,
        "{} | Palette: {} | data_hash: {}".format(disclosure_text, spec["palette"], data_hash[:12]),
        ha="center",
        va="center",
        fontsize=8.2,
        color="#333333",
    )

    placed_labels_all: List[Dict[str, Any]] = []
    styles = get_series_styles(
        max(len(s.get("groups", [])) for s in summaries),
        palette_name=spec["palette"],
        custom_colors=spec.get("colors"),
    )

    for p_idx, (ax, panel, summary) in enumerate(zip(axes_flat, panels, summaries)):
        ax.set_facecolor(spec["background"])
        ax.grid(True, linestyle=":", linewidth=0.6, alpha=0.45, color="#B0B0B0", zorder=0)
        ax.set_axisbelow(True)
        chart_type = panel["chart_type"]
        groups = summary["groups"]
        show_err = bool(panel.get("show_error_bars", False))

        if n_panels > 1:
            tag = panel.get("panel_tag") or chr(ord("a") + p_idx)
            ax.text(
                -0.14,
                1.08,
                tag,
                transform=ax.transAxes,
                fontsize=12.5,
                fontweight="bold",
                ha="left",
                va="bottom",
                color=spec["text_color"],
            )
            if panel.get("title"):
                ax.set_title(panel["title"], fontsize=10.5, pad=10, color=spec["text_color"])

        ax.set_xlabel(panel["xlabel"], fontsize=9.8, labelpad=6, color=spec["text_color"])
        ax.set_ylabel(panel["ylabel"], fontsize=9.8, labelpad=6, color=spec["text_color"])

        # Collect annotation candidates in data coordinates, then resolve collisions in axes-point space
        pos_bbox = ax.get_position()
        ax_w_pt = pos_bbox.width * fig_w * 72.0
        ax_h_pt = pos_bbox.height * fig_h * 72.0
        ann_candidates: List[Dict[str, Any]] = []

        if chart_type == "bar":
            cats = summary["x_categories"]
            n_g = max(1, len(groups))
            total_w = 0.72
            bar_w = total_w / n_g
            x_positions = list(range(len(cats)))

            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                entries = summary["series"][gv]
                by_cat = {e["x"]: e for e in entries}
                offset = (g_idx - (n_g - 1) / 2.0) * bar_w
                xs = []
                ys = []
                yerrs_lo = []
                yerrs_hi = []
                ns = []
                for c_idx, cat in enumerate(cats):
                    if cat not in by_cat:
                        continue
                    e = by_cat[cat]
                    xs.append(c_idx + offset)
                    ys.append(e["center"])
                    yerrs_lo.append(e["err_lo"] if show_err else 0.0)
                    yerrs_hi.append(e["err_hi"] if show_err else 0.0)
                    ns.append(e["n"])

                hatch_val = st["hatch"] if spec["redundant_encoding"] and n_g > 1 else ""
                ax.bar(
                    xs,
                    ys,
                    width=bar_w * 0.90,
                    color=st["color"],
                    edgecolor="#1A1A1A",
                    linewidth=0.8,
                    hatch=hatch_val,
                    label=gv if n_g > 1 else None,
                    zorder=3,
                )
                if show_err:
                    ax.errorbar(
                        xs,
                        ys,
                        yerr=[yerrs_lo, yerrs_hi],
                        fmt="none",
                        ecolor="#1A1A1A",
                        elinewidth=1.1,
                        capsize=3.5,
                        capthick=1.0,
                        zorder=4,
                    )

                if panel.get("direct_labels"):
                    ylo, yhi = summary["ylim"]
                    xlo, xhi = summary["xlim"]
                    for bx, by, ehi, bn in zip(xs, ys, yerrs_hi, ns):
                        top_y = by + ehi
                        px = ((bx - xlo) / max(xhi - xlo, 1e-6)) * ax_w_pt
                        py = ((top_y - ylo) / max(yhi - ylo, 1e-6)) * ax_h_pt + 10.0
                        txt = "{:.2f}".format(by) if n_g > 1 else "{:.2f} (n={})".format(by, bn)
                        ann_candidates.append({
                            "text": txt,
                            "x": px,
                            "y": py,
                            "width": max(24.0, len(txt) * 5.0),
                            "height": 10.0,
                            "ha": "center",
                            "color": "#1A1A1A",
                        })

            ax.axhline(0.0, color="#1A1A1A", linewidth=0.9, zorder=2)
            ax.set_xticks(x_positions)
            ax.set_xticklabels(cats, fontsize=8.8)
            ax.set_xlim(summary["xlim"][0], summary["xlim"][1])
            ax.set_ylim(summary["ylim"][0], summary["ylim"][1])
            if n_g > 1:
                ax.legend(
                    frameon=True,
                    facecolor="#FFFFFF",
                    edgecolor="#CCCCCC",
                    fontsize=8.3,
                    loc="upper right",
                )

        elif chart_type in {"line", "profile"}:
            xlo, xhi = summary["xlim"]
            ylo, yhi = summary["ylim"]
            inv_y = bool(summary.get("invert_y", False))
            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                entries = summary["series"][gv]
                xs = [e["x"] for e in entries]
                ys = [e["y"] for e in entries]
                elo = [e["err_lo"] for e in entries]
                ehi = [e["err_hi"] for e in entries]

                ls = st["linestyle"] if spec["redundant_encoding"] else "-"
                mk = st["marker"] if spec["redundant_encoding"] else "o"
                ax.plot(
                    xs,
                    ys,
                    color=st["color"],
                    linestyle=ls,
                    marker=mk,
                    markersize=5.0,
                    linewidth=1.8,
                    label=gv,
                    zorder=4,
                )
                if show_err:
                    if chart_type == "profile":
                        ax.fill_betweenx(
                            ys,
                            [x - lo for x, lo in zip(xs, elo)],
                            [x + hi for x, hi in zip(xs, ehi)],
                            color=st["color"],
                            alpha=0.18,
                            zorder=2,
                        )
                    else:
                        ax.fill_between(
                            xs,
                            [y - lo for y, lo in zip(ys, elo)],
                            [y + hi for y, hi in zip(ys, ehi)],
                            color=st["color"],
                            alpha=0.18,
                            zorder=2,
                        )

                if panel.get("direct_labels") and entries:
                    end = entries[-1]
                    px = ((end["x"] - xlo) / max(xhi - xlo, 1e-6)) * ax_w_pt + 8.0
                    y_frac = (end["y"] - ylo) / max(yhi - ylo, 1e-6)
                    if inv_y:
                        y_frac = 1.0 - y_frac
                    py = y_frac * ax_h_pt
                    lbl = "{} (n={})".format(gv, summary["n_by_group"][gv])
                    ann_candidates.append({
                        "text": lbl,
                        "x": px,
                        "y": py,
                        "width": max(34.0, len(lbl) * 5.2),
                        "height": 10.5,
                        "ha": "left",
                        "color": st["color"],
                    })

            ax.set_xlim(xlo, xhi)
            if inv_y:
                ax.set_ylim(yhi, ylo)
            else:
                ax.set_ylim(ylo, yhi)
            if len(groups) > 1 and not panel.get("direct_labels"):
                ax.legend(frameon=True, facecolor="#FFFFFF", edgecolor="#CCCCCC", fontsize=8.3)

        elif chart_type == "scatter":
            xlo, xhi = summary["xlim"]
            ylo, yhi = summary["ylim"]
            inv_y = bool(summary.get("invert_y", False))
            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                entries = summary["series"][gv]
                xs = [e["x"] for e in entries]
                ys = [e["y"] for e in entries]
                mk = st["marker"] if spec["redundant_encoding"] else "o"
                ax.scatter(
                    xs,
                    ys,
                    color=st["color"],
                    marker=mk,
                    s=36,
                    alpha=0.85,
                    edgecolors="#1A1A1A",
                    linewidths=0.5,
                    label="{} (n={})".format(gv, len(entries)),
                    zorder=4,
                )
                reg = (summary.get("regressions") or {}).get(gv)
                if reg is not None:
                    rx = [min(xs), max(xs)]
                    ry = [reg["slope"] * x + reg["intercept"] for x in rx]
                    ax.plot(
                        rx,
                        ry,
                        color=st["color"],
                        linestyle=st["linestyle"] if spec["redundant_encoding"] else "--",
                        linewidth=1.4,
                        zorder=3,
                    )
                    if panel.get("direct_labels"):
                        tx_val = rx[1]
                        ty_val = ry[1]
                        px = ((tx_val - xlo) / max(xhi - xlo, 1e-6)) * ax_w_pt
                        y_frac = (ty_val - ylo) / max(yhi - ylo, 1e-6)
                        if inv_y:
                            y_frac = 1.0 - y_frac
                        py = y_frac * ax_h_pt + 10.0
                        txt = "{}: R2={:.2f}".format(gv, reg["r2"])
                        ann_candidates.append({
                            "text": txt,
                            "x": px,
                            "y": py,
                            "width": max(34.0, len(txt) * 5.2),
                            "height": 10.5,
                            "ha": "right",
                            "color": st["color"],
                        })
            ax.set_xlim(xlo, xhi)
            if inv_y:
                ax.set_ylim(yhi, ylo)
            else:
                ax.set_ylim(ylo, yhi)
            ax.legend(frameon=True, facecolor="#FFFFFF", edgecolor="#CCCCCC", fontsize=8.1, loc="best")

        elif chart_type in {"box_violin", "strip"}:
            cats = summary["x_categories"]
            ylo, yhi = summary["ylim"]
            xlo, xhi = summary["xlim"]
            n_g = max(1, len(groups))
            spread = 0.28 / n_g
            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                entries = summary["series"][gv]
                by_cat = {e["x"]: e for e in entries}
                offset = (g_idx - (n_g - 1) / 2.0) * (0.55 / n_g)
                for c_idx, cat in enumerate(cats):
                    if cat not in by_cat:
                        continue
                    e = by_cat[cat]
                    cx = c_idx + offset
                    # Raw points strip
                    raw_xs = [cx + _deterministic_jitter("{}:{}:{}".format(cat, gv, k), spread) for k in range(len(e["raw_values"]))]
                    ax.scatter(
                        raw_xs,
                        e["raw_values"],
                        color=st["color"],
                        marker=st["marker"] if spec["redundant_encoding"] else "o",
                        s=22,
                        alpha=0.55,
                        zorder=3,
                    )
                    # Summary IQR box + median line
                    box_w = 0.24 / n_g
                    rect = _MplRectangle(
                        (cx - box_w * 0.5, e["q25"]),
                        box_w,
                        max(e["q75"] - e["q25"], 1e-6),
                        facecolor=st["color"],
                        alpha=0.25,
                        edgecolor=st["color"],
                        linewidth=1.2,
                        zorder=4,
                    )
                    ax.add_patch(rect)
                    ax.plot([cx - box_w * 0.5, cx + box_w * 0.5], [e["median"], e["median"]], color="#1A1A1A", linewidth=1.8, zorder=5)
                    if show_err:
                        ax.errorbar(
                            [cx],
                            [e["center"]],
                            yerr=[[e["err_lo"]], [e["err_hi"]]],
                            fmt="none",
                            ecolor="#1A1A1A",
                            elinewidth=1.2,
                            capsize=3.5,
                            zorder=6,
                        )
                    if panel.get("direct_labels"):
                        px = ((cx - xlo) / max(xhi - xlo, 1e-6)) * ax_w_pt
                        top_y = max(e["max"], e["center"] + e["err_hi"])
                        py = ((top_y - ylo) / max(yhi - ylo, 1e-6)) * ax_h_pt + 9.0
                        txt = "n={}".format(e["n"])
                        ann_candidates.append({
                            "text": txt,
                            "x": px,
                            "y": py,
                            "width": max(20.0, len(txt) * 5.2),
                            "height": 10.0,
                            "ha": "center",
                            "color": "#1A1A1A",
                        })
            ax.set_xticks(list(range(len(cats))))
            ax.set_xticklabels(cats, fontsize=8.8)
            ax.set_xlim(xlo, xhi)
            ax.set_ylim(ylo, yhi)

        # Resolve all direct-label bounding boxes cleanly inside axes area
        if ann_candidates:
            resolved = resolve_label_collisions(
                ann_candidates,
                canvas_bounds=(4.0, 6.0, ax_w_pt - 4.0, ax_h_pt - 6.0),
                padding=3.0,
            )
            for lbl in resolved:
                fx = lbl["x"] / max(ax_w_pt, 1e-6)
                fy = lbl["y"] / max(ax_h_pt, 1e-6)
                ax.text(
                    fx,
                    fy,
                    lbl["text"],
                    transform=ax.transAxes,
                    fontsize=7.8,
                    ha=lbl["ha"],
                    va="center",
                    color=lbl.get("color", "#1A1A1A"),
                    zorder=7,
                )
                placed_labels_all.append({"panel": p_idx, **lbl})

    # Write SVG, PDF, PNG atomically via in-memory / temp buffers
    import io

    svg_buf = io.BytesIO()
    fig.savefig(svg_buf, format="svg", dpi=dpi)
    svg_text = svg_buf.getvalue().decode("utf-8")
    svg_meta = {
        "data_hash": data_hash,
        "source_file_sha256": source_file_sha256,
        "chart_type": spec["chart_type"],
        "palette": spec["palette"],
        "disclosure": disclosure_text,
    }
    svg_text = _inject_svg_metadata(svg_text, svg_meta)
    svg_path = atomic_write_text(out_dir / "{}.svg".format(stem), svg_text, allowed_root=out_dir)

    pdf_buf = io.BytesIO()
    fig.savefig(
        pdf_buf,
        format="pdf",
        dpi=dpi,
        metadata={
            "Title": spec["title"],
            "Subject": "data_hash={}".format(data_hash),
            "Keywords": "ocean-fig-craft,data_hash={},palette={}".format(data_hash, spec["palette"]),
        },
    )
    pdf_path = atomic_write_bytes(out_dir / "{}.pdf".format(stem), pdf_buf.getvalue(), allowed_root=out_dir)

    png_buf = io.BytesIO()
    fig.savefig(png_buf, format="png", dpi=dpi)
    png_path = atomic_write_bytes(out_dir / "{}.png".format(stem), png_buf.getvalue(), allowed_root=out_dir)
    upsert_png_metadata_and_dpi(
        png_path,
        metadata={
            "data_hash": data_hash,
            "source_file_sha256": source_file_sha256,
            "chart_type": spec["chart_type"],
            "palette": spec["palette"],
        },
        dpi=dpi,
        allowed_root=out_dir,
    )

    _plt.close(fig)
    return (
        {
            "svg": svg_path.name,
            "pdf": pdf_path.name,
            "png": png_path.name,
        },
        placed_labels_all,
    )


def _render_stdlib_svg(
    spec: Dict[str, Any],
    summaries: Sequence[Dict[str, Any]],
    out_dir: Path,
    stem: str,
    data_hash: str,
    source_file_sha256: str,
    disclosure_text: str,
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Pure-stdlib deterministic SVG fallback renderer when matplotlib is absent."""
    panels = spec["panels"]
    n_panels = len(panels)
    width = 792.0 if n_panels > 1 else 576.0
    height = 384.0
    bg = spec["background"]
    fg = spec["text_color"]

    styles = get_series_styles(
        max(len(s.get("groups", [])) for s in summaries),
        palette_name=spec["palette"],
        custom_colors=spec.get("colors"),
    )

    elems: List[str] = []
    elems.append('<?xml version="1.0" encoding="utf-8"?>')
    elems.append(
        '<svg xmlns="http://www.w3.org/2000/svg" width="{w:.1f}pt" height="{h:.1f}pt" viewBox="0 0 {w:.1f} {h:.1f}">'.format(
            w=width, h=height
        )
    )
    elems.append('  <rect x="0" y="0" width="{w:.1f}" height="{h:.1f}" fill="{bg}"/>'.format(w=width, h=height, bg=bg))
    # Title (top) and footer disclosure (bottom)
    elems.append(
        '  <text x="{cx:.1f}" y="26.0" font-family="DejaVu Sans" font-size="13" font-weight="bold" text-anchor="middle" fill="{fg}">{txt}</text>'.format(
            cx=width * 0.5, fg=fg, txt=html.escape(spec["title"])
        )
    )
    footer = "{} | Palette: {} | data_hash: {}".format(disclosure_text, spec["palette"], data_hash[:12])
    elems.append(
        '  <text x="{cx:.1f}" y="{fy:.1f}" font-family="DejaVu Sans" font-size="8.2" text-anchor="middle" fill="#333333">{txt}</text>'.format(
            cx=width * 0.5, fy=height - 12.0, txt=html.escape(footer)
        )
    )

    placed_labels_all: List[Dict[str, Any]] = []
    margin_l = 68.0
    margin_r = 28.0
    margin_t = 54.0
    margin_b = 64.0
    gap = 48.0 if n_panels > 1 else 0.0
    panel_w = (width - margin_l - margin_r - gap * (n_panels - 1)) / n_panels
    panel_h = height - margin_t - margin_b

    for p_idx, (panel, summary) in enumerate(zip(panels, summaries)):
        px0 = margin_l + p_idx * (panel_w + gap)
        py0 = margin_t
        px1 = px0 + panel_w
        py1 = py0 + panel_h
        chart_type = panel["chart_type"]
        groups = summary["groups"]
        show_err = bool(panel.get("show_error_bars", False))
        ylo, yhi = summary["ylim"]
        xlo, xhi = summary["xlim"]
        inv_y = bool(summary.get("invert_y", False))

        def _map_y(yv: float) -> float:
            frac = (yv - ylo) / max(yhi - ylo, 1e-6)
            return py0 + frac * panel_h if inv_y else py1 - frac * panel_h

        def _map_x(xv: float) -> float:
            frac = (xv - xlo) / max(xhi - xlo, 1e-6)
            return px0 + frac * panel_w

        # Axes lines
        elems.append('  <line x1="{x0:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="#333333" stroke-width="1"/>'.format(x0=px0, x1=px1, y1=py1))
        elems.append('  <line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x0:.1f}" y2="{y1:.1f}" stroke="#333333" stroke-width="1"/>'.format(x0=px0, y0=py0, y1=py1))

        # Y ticks (5 ticks)
        for ti in range(5):
            tv = ylo + (yhi - ylo) * (ti / 4.0)
            ty = _map_y(tv)
            elems.append('  <line x1="{x0:.1f}" y1="{y:.1f}" x2="{x1:.1f}" y2="{y:.1f}" stroke="#E0E0E0" stroke-width="0.6"/>'.format(x0=px0, x1=px1, y=ty))
            elems.append(
                '  <text x="{tx:.1f}" y="{ty:.1f}" font-family="DejaVu Sans" font-size="8.0" text-anchor="end" fill="{fg}">{lbl}</text>'.format(
                    tx=px0 - 6.0, ty=ty + 2.8, fg=fg, lbl=html.escape("{:.2g}".format(tv))
                )
            )

        # Axis labels
        elems.append(
            '  <text x="{cx:.1f}" y="{cy:.1f}" font-family="DejaVu Sans" font-size="9.2" text-anchor="middle" fill="{fg}">{lbl}</text>'.format(
                cx=(px0 + px1) * 0.5, cy=py1 + 32.0, fg=fg, lbl=html.escape(panel["xlabel"])
            )
        )
        elems.append(
            '  <text x="{lx:.1f}" y="{ly:.1f}" font-family="DejaVu Sans" font-size="9.2" text-anchor="middle" fill="{fg}" transform="rotate(-90 {lx:.1f} {ly:.1f})">{lbl}</text>'.format(
                lx=px0 - 44.0, ly=(py0 + py1) * 0.5, fg=fg, lbl=html.escape(panel["ylabel"])
            )
        )

        if n_panels > 1:
            tag = panel.get("panel_tag") or chr(ord("a") + p_idx)
            elems.append(
                '  <text x="{tx:.1f}" y="{ty:.1f}" font-family="DejaVu Sans" font-size="12" font-weight="bold" text-anchor="start" fill="{fg}">{tag}</text>'.format(
                    tx=px0 - 16.0, ty=py0 - 10.0, fg=fg, tag=html.escape(tag)
                )
            )

        ann_cands: List[Dict[str, Any]] = []
        if chart_type == "bar":
            cats = summary["x_categories"]
            n_g = max(1, len(groups))
            bar_w_data = 0.70 / n_g
            y0_px = _map_y(0.0)
            for c_idx, cat in enumerate(cats):
                cx_px = _map_x(float(c_idx))
                elems.append(
                    '  <text x="{cx:.1f}" y="{cy:.1f}" font-family="DejaVu Sans" font-size="8.0" text-anchor="middle" fill="{fg}">{lbl}</text>'.format(
                        cx=cx_px, cy=py1 + 14.0, fg=fg, lbl=html.escape(cat)
                    )
                )
            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                by_cat = {e["x"]: e for e in summary["series"][gv]}
                offset = (g_idx - (n_g - 1) / 2.0) * bar_w_data
                for c_idx, cat in enumerate(cats):
                    if cat not in by_cat:
                        continue
                    e = by_cat[cat]
                    bx0 = _map_x(c_idx + offset - bar_w_data * 0.44)
                    bx1 = _map_x(c_idx + offset + bar_w_data * 0.44)
                    by_px = _map_y(e["center"])
                    ry = min(y0_px, by_px)
                    rh = abs(y0_px - by_px)
                    elems.append(
                        '  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{col}" stroke="#1A1A1A" stroke-width="0.7"/>'.format(
                            x=bx0, y=ry, w=max(1.0, bx1 - bx0), h=max(1.0, rh), col=st["color"]
                        )
                    )
                    if show_err:
                        ecx = (bx0 + bx1) * 0.5
                        ey_hi = _map_y(e["center"] + e["err_hi"])
                        ey_lo = _map_y(e["center"] - e["err_lo"])
                        elems.append('  <line x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y2:.1f}" stroke="#1A1A1A" stroke-width="1.0"/>'.format(x=ecx, y1=ey_hi, y2=ey_lo))
                        elems.append('  <line x1="{x1:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y:.1f}" stroke="#1A1A1A" stroke-width="1.0"/>'.format(x1=ecx - 3.5, x2=ecx + 3.5, y=ey_hi))
                        elems.append('  <line x1="{x1:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y:.1f}" stroke="#1A1A1A" stroke-width="1.0"/>'.format(x1=ecx - 3.5, x2=ecx + 3.5, y=ey_lo))
                    if panel.get("direct_labels"):
                        top_px = _map_y(e["center"] + (e["err_hi"] if show_err else 0.0))
                        txt = "{:.2f}".format(e["center"]) if n_g > 1 else "{:.2f} (n={})".format(e["center"], e["n"])
                        ann_cands.append({
                            "text": txt,
                            "x": (bx0 + bx1) * 0.5,
                            "y": height - (top_px - 10.0),
                            "width": max(24.0, len(txt) * 5.0),
                            "height": 10.0,
                            "ha": "center",
                            "color": "#1A1A1A",
                        })
        else:
            for g_idx, gv in enumerate(groups):
                st = styles[g_idx % len(styles)]
                entries = summary["series"][gv]
                pts_svg = []
                for e in entries:
                    if chart_type in {"box_violin", "strip"}:
                        continue
                    sx = _map_x(e["x"])
                    sy = _map_y(e["y"])
                    pts_svg.append("{:.1f},{:.1f}".format(sx, sy))
                    elems.append('  <circle cx="{x:.1f}" cy="{y:.1f}" r="3.2" fill="{col}" stroke="#1A1A1A" stroke-width="0.5"/>'.format(x=sx, y=sy, col=st["color"]))
                if pts_svg and chart_type in {"line", "profile"}:
                    dash = ' stroke-dasharray="5,3"' if (g_idx % 2 == 1 and spec["redundant_encoding"]) else ""
                    elems.append('  <polyline fill="none" stroke="{col}" stroke-width="1.8"{dash} points="{pts}"/>'.format(col=st["color"], dash=dash, pts=" ".join(pts_svg)))
                if entries and panel.get("direct_labels") and chart_type in {"line", "profile"}:
                    end = entries[-1]
                    lbl = "{} (n={})".format(gv, summary["n_by_group"][gv])
                    ann_cands.append({
                        "text": lbl,
                        "x": _map_x(end["x"]) + 6.0,
                        "y": height - _map_y(end["y"]),
                        "width": max(34.0, len(lbl) * 5.2),
                        "height": 10.0,
                        "ha": "left",
                        "color": st["color"],
                    })

        if ann_cands:
            resolved = resolve_label_collisions(
                ann_cands,
                canvas_bounds=(px0 + 2.0, height - py1 + 4.0, px1 - 2.0, height - py0 - 4.0),
                padding=3.0,
            )
            for lbl in resolved:
                svg_y = height - lbl["y"]
                anchor = "middle" if lbl["ha"] == "center" else ("end" if lbl["ha"] == "right" else "start")
                elems.append(
                    '  <text x="{x:.1f}" y="{y:.1f}" font-family="DejaVu Sans" font-size="7.8" text-anchor="{a}" fill="{c}">{t}</text>'.format(
                        x=lbl["x"], y=svg_y, a=anchor, c=lbl.get("color", fg), t=html.escape(lbl["text"])
                    )
                )
                placed_labels_all.append({"panel": p_idx, **lbl})

    elems.append("</svg>\n")
    svg_text = _inject_svg_metadata(
        "\n".join(elems),
        {
            "data_hash": data_hash,
            "source_file_sha256": source_file_sha256,
            "chart_type": spec["chart_type"],
            "palette": spec["palette"],
            "disclosure": disclosure_text,
        },
    )
    svg_path = atomic_write_text(out_dir / "{}.svg".format(stem), svg_text, allowed_root=out_dir)
    return {"svg": svg_path.name}, placed_labels_all


def _build_caption_markdown(
    spec: Dict[str, Any],
    summaries: Sequence[Dict[str, Any]],
    disclosure_text: str,
    data_hash: str,
    source_name: str,
) -> Tuple[str, Dict[str, Any]]:
    """Build publication-ready English caption (plus optional bilingual secondary caption)."""
    panels = spec["panels"]
    panel_bits: List[str] = []
    for panel, summary in zip(panels, summaries):
        tag = "Panel ({}): ".format(panel["panel_tag"]) if len(panels) > 1 else ""
        axis_desc = "{} vs {}".format(panel["ylabel"], panel["xlabel"])
        if panel.get("invert_y"):
            axis_desc += " (inverted depth axis, surface at top)"
        if panel.get("zero_baseline_enforced"):
            axis_desc += " with zero baseline enforced"
        panel_bits.append("{}{} ({})".format(tag, axis_desc, panel["chart_type"]))

    caption_en = (
        "Figure. {}. {}. {}. Colors follow the colorblind-safe {} palette with redundant visual encodings "
        "verified for WCAG 2.1 contrast, deuteranopia/protanopia/tritanopia separation, and monochrome print legibility. "
        "Source dataset: {} (canonical SHA-256 data_hash: {})."
    ).format(
        spec["title"],
        "; ".join(panel_bits),
        disclosure_text,
        spec["palette"],
        source_name,
        data_hash,
    )

    secondary_caption = spec.get("secondary_caption") or spec.get("bilingual_caption")
    secondary_lang = str(spec.get("secondary_language") or "secondary")
    md_lines = [
        "# Publication Figure Caption",
        "",
        "## English Caption",
        "",
        caption_en,
        "",
    ]
    if secondary_caption:
        md_lines.extend([
            "## Secondary / Bilingual Caption ({})".format(secondary_lang),
            "",
            str(secondary_caption).strip(),
            "",
        ])

    md_lines.extend([
        "## Lineage & Provenance",
        "",
        "- **Source file**: `{}`".format(source_name),
        "- **Canonical data_hash (SHA-256)**: `{}`".format(data_hash),
        "- **Error-bar & sample-size disclosure**: {}".format(disclosure_text),
        "- **Palette**: `{}` (redundant encoding: `{}`)".format(spec["palette"], spec["redundant_encoding"]),
        "",
    ])
    captions_obj = {
        "en": caption_en,
        "secondary": str(secondary_caption).strip() if secondary_caption else None,
        "secondary_language": secondary_lang if secondary_caption else None,
    }
    return "\n".join(md_lines), captions_obj


def _build_reproduce_script(spec_filename: str, data_rel: str, out_stem: str) -> str:
    """Emit a deterministic reproduction script honoring all runtime hygiene rules."""
    lines = [
        "import sys; sys.dont_write_bytecode = True",
        '"""Deterministic reproduction script emitted by ocean-fig-craft."""',
        "",
        "import subprocess",
        "from pathlib import Path",
        "",
        "HERE = Path(__file__).resolve().parent",
        'SPEC_PATH = HERE / "{}"'.format(spec_filename),
        'DATA_PATH = Path("{}")'.format(data_rel.replace("\\", "/")),
        'OUT_STEM = "{}"'.format(out_stem),
        "",
        "",
        "def main() -> int:",
        "    if not DATA_PATH.is_absolute():",
        "        data_arg = (HERE / DATA_PATH).resolve()",
        "    else:",
        "        data_arg = DATA_PATH",
        "    craft_cli = Path(__file__).resolve().parents[1] / 'tools' / 'craft_ocean_fig.py'",
        "    if not craft_cli.exists():",
        "        raise FileNotFoundError('Locate tools/craft_ocean_fig.py before reproducing: ' + str(craft_cli))",
        "    cmd = [sys.executable, '-B', str(craft_cli), 'craft', '--spec', str(SPEC_PATH), '--data', str(data_arg), '--out-dir', str(HERE)]",
        "    return subprocess.call(cmd)",
        "",
        "",
        'if __name__ == "__main__":',
        "    raise SystemExit(main())",
        "",
    ]
    return "\n".join(lines)


def craft_figure(
    raw_spec: Dict[str, Any],
    source_data_path: Union[str, Path],
    out_dir: Union[str, Path],
    case_id: Optional[str] = None,
    force_stdlib_fallback: bool = False,
) -> Dict[str, Any]:
    """End-to-end figure crafting pipeline: validate, compute stats, render, emit manifest."""
    safe_data = ensure_safe_path(source_data_path, allow_missing=False)
    safe_out = ensure_safe_path(out_dir, allow_missing=True)
    safe_out.mkdir(parents=True, exist_ok=True)

    columns, rows = load_tabular_data(safe_data)
    if not rows:
        raise SpecValidationError("Source dataset contains zero rows: {}".format(safe_data))

    spec = validate_and_prepare_spec(raw_spec, rows, columns)
    data_hash = compute_canonical_data_hash(columns, rows)
    source_file_sha256 = compute_file_sha256(safe_data)

    summaries = [summarize_panel_data(panel, rows) for panel in spec["panels"]]
    disclosure_text = _build_disclosure_line(spec["panels"], summaries)
    stem = spec["output_stem"]

    warnings: List[str] = list(spec["color_audit"].get("warnings") or [])
    used_fallback = False

    if HAS_MATPLOTLIB and not force_stdlib_fallback:
        formats_map, placed_labels = _render_matplotlib(
            spec=spec,
            summaries=summaries,
            out_dir=safe_out,
            stem=stem,
            data_hash=data_hash,
            source_file_sha256=source_file_sha256,
            disclosure_text=disclosure_text,
        )
        renderer_name = "matplotlib_agg"
    else:
        used_fallback = True
        formats_map, placed_labels = _render_stdlib_svg(
            spec=spec,
            summaries=summaries,
            out_dir=safe_out,
            stem=stem,
            data_hash=data_hash,
            source_file_sha256=source_file_sha256,
            disclosure_text=disclosure_text,
        )
        renderer_name = "stdlib_svg_fallback"
        warnings.append(
            "matplotlib unavailable: emitted pure-stdlib SVG fallback only; vector PDF and 300 DPI PNG skipped."
        )

    caption_md, captions_obj = _build_caption_markdown(
        spec=spec,
        summaries=summaries,
        disclosure_text=disclosure_text,
        data_hash=data_hash,
        source_name=safe_data.name,
    )
    caption_path = atomic_write_text(
        safe_out / "{}_caption.md".format(stem),
        caption_md,
        allowed_root=safe_out,
    )

    spec_snapshot_name = "{}_spec.json".format(stem)
    atomic_write_json(safe_out / spec_snapshot_name, raw_spec, allowed_root=safe_out)

    try:
        rel_data = safe_data.relative_to(safe_out).as_posix()
    except ValueError:
        rel_data = str(safe_data)

    repro_path = atomic_write_text(
        safe_out / "reproduce.py",
        _build_reproduce_script(spec_snapshot_name, rel_data, stem),
        allowed_root=safe_out,
    )

    # Aggregate error_bar_spec & axis_bounds cleanly across single or multi-panel
    all_n_by_group: Dict[str, int] = {}
    any_error_bars = False
    error_types_used: List[str] = []
    any_zero_bar = False
    panel_axis_bounds: List[Dict[str, Any]] = []

    for idx, (panel, summary) in enumerate(zip(spec["panels"], summaries)):
        if panel.get("show_error_bars"):
            any_error_bars = True
            if panel.get("error_type") and panel["error_type"] not in error_types_used:
                error_types_used.append(panel["error_type"])
        if panel["chart_type"] == "bar":
            any_zero_bar = True
        prefix = "p{}:".format(idx) if len(spec["panels"]) > 1 else ""
        for k, v in (summary.get("n_by_group") or {}).items():
            all_n_by_group[prefix + k] = int(v)
        panel_axis_bounds.append({
            "panel_index": idx,
            "chart_type": panel["chart_type"],
            "xlim": summary["xlim"],
            "ylim": summary["ylim"],
            "invert_y": bool(summary.get("invert_y", False)),
            "zero_baseline_enforced": bool(summary.get("zero_baseline_enforced", False)),
        })

    manifest: Dict[str, Any] = {
        "schema_version": "1.0.0",
        "case_id": case_id if case_id is not None else spec.get("case_id"),
        "title": spec["title"],
        "chart_type": spec["chart_type"],
        "output_stem": stem,
        "renderer": renderer_name,
        "matplotlib_fallback": used_fallback,
        "dpi": spec["dpi"],
        "source_data": rel_data,
        "source_data_name": safe_data.name,
        "data_hash": data_hash,
        "source_file_sha256": source_file_sha256,
        "formats": formats_map,
        "caption_file": caption_path.name,
        "spec_file": spec_snapshot_name,
        "reproduce_script": repro_path.name,
        "palette_name": spec["palette"],
        "background": spec["background"],
        "text_color": spec["text_color"],
        "colors_used": spec["series_colors"],
        "redundant_encoding": spec["redundant_encoding"],
        "color_audit": spec["color_audit"],
        "error_bar_spec": {
            "enabled": any_error_bars,
            "error_type": error_types_used[0] if len(error_types_used) == 1 else (error_types_used if error_types_used else None),
            "error_types": error_types_used,
            "n_by_group": all_n_by_group,
            "disclosure_text": disclosure_text,
        },
        "axis_bounds": {
            "ylim": panel_axis_bounds[0]["ylim"],
            "xlim": panel_axis_bounds[0]["xlim"],
            "zero_baseline_enforced": any_zero_bar,
            "panels": panel_axis_bounds,
        },
        "panels": [
            {
                "panel_index": idx,
                "chart_type": panel["chart_type"],
                "x_col": panel["x_col"],
                "y_col": panel["y_col"],
                "group_col": panel.get("group_col"),
                "error_type": panel.get("error_type"),
                "show_error_bars": bool(panel.get("show_error_bars", False)),
                "summary": summary,
            }
            for idx, (panel, summary) in enumerate(zip(spec["panels"], summaries))
        ],
        "labels": placed_labels,
        "captions": captions_obj,
        "warnings": warnings,
    }

    manifest_path = atomic_write_json(
        safe_out / "figure_manifest.json",
        manifest,
        allowed_root=safe_out,
    )
    manifest["manifest_path"] = str(manifest_path)
    return manifest
