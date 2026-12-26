import sys; sys.dont_write_bytecode = True
"""Deterministic pure-Python publication SVG chart builder with canonical SHA-256 data_hash metadata."""

import hashlib
import json
import math
import statistics
from html import escape
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.stat_methods import quantile_linear


PALETTE = (
    "#0B4F6C",  # Deep Pacific Blue
    "#147D8C",  # Pelagic Teal
    "#D96B27",  # Buoy Coral
    "#2B8A3E",  # Chlorophyll Green
    "#6B4C9A",  # Bathypelagic Violet
    "#A63446",  # Thermocline Crimson
)


def canonical_data_hash(payload: Any) -> str:
    """Compute canonical deterministic SHA-256 hash of exact plotted data payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _nice_ticks(vmin: float, vmax: float, count: int = 5) -> List[float]:
    if not math.isfinite(vmin) or not math.isfinite(vmax):
        return [0.0, 1.0]
    if abs(vmax - vmin) < 1e-12:
        pad = max(1.0, abs(vmin) * 0.1)
        vmin -= pad
        vmax += pad
    span = vmax - vmin
    raw_step = span / max(1, count - 1)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.5:
        step = 1.0 * mag
    elif norm <= 3.0:
        step = 2.0 * mag
    elif norm <= 7.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    start = math.floor(vmin / step) * step
    ticks: List[float] = []
    cur = start
    for _ in range(25):
        ticks.append(round(cur, 8))
        if cur >= vmax - 1e-12:
            break
        cur += step
    if len(ticks) < 2:
        ticks = [vmin, vmax]
    return ticks


def _svg_wrapper(
    width: int,
    height: int,
    title: str,
    subtitle: str,
    data_hash: str,
    body_elements: Sequence[str],
) -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" data-hash="%s">'
        % (width, height, width, height, data_hash),
        "  <metadata>",
        "    <generator>ctd-stat-verify</generator>",
        "    <data_hash>%s</data_hash>" % data_hash,
        "  </metadata>",
        '  <rect x="0" y="0" width="%d" height="%d" fill="#FAFBFD"/>' % (width, height),
        '  <text x="24" y="30" font-family="DejaVu Sans, Arial, sans-serif" font-size="16" font-weight="bold" fill="#0F2942">%s</text>'
        % escape(title),
        '  <text x="24" y="49" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#4A607A">%s</text>'
        % escape(subtitle),
    ]
    lines.extend(body_elements)
    lines.append(
        '  <text x="%d" y="%d" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="9" fill="#6B7C93">data_hash: %s</text>'
        % (width - 16, height - 10, data_hash[:16])
    )
    lines.append("</svg>\n")
    return "\n".join(lines)


def build_group_boxplot_svg(
    title: str,
    y_label: str,
    group_order: Sequence[str],
    groups: Dict[str, List[float]],
    subtitle: str = "",
) -> Tuple[str, str]:
    """Generate a deterministic box-and-strip comparison SVG and its SHA-256 data_hash."""
    canonical_payload = {
        "chart_type": "group_boxplot",
        "y_label": y_label,
        "groups": [
            {"label": g, "values": [round(float(v), 8) for v in groups.get(g, [])]}
            for g in group_order
        ],
    }
    dhash = canonical_data_hash(canonical_payload)
    width, height = 760, 440
    left, right, top, bottom = 78, 30, 72, 74
    plot_w = width - left - right
    plot_h = height - top - bottom

    all_vals = [v for g in group_order for v in groups.get(g, [])]
    if not all_vals:
        body = ['  <text x="380" y="220" text-anchor="middle" font-size="13" fill="#4A607A">No numeric observations available.</text>']
        return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash

    ticks = _nice_ticks(min(all_vals), max(all_vals), count=6)
    ymin, ymax = ticks[0], ticks[-1]
    span = max(1e-12, ymax - ymin)

    def _y(v: float) -> float:
        return top + plot_h - ((v - ymin) / span) * plot_h

    body: List[str] = []
    # Grid lines and Y axis
    for tk in ticks:
        yy = _y(tk)
        body.append('  <line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#E2E8F0" stroke-width="1"/>' % (left, yy, width - right, yy))
        body.append(
            '  <text x="%d" y="%.2f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#334E68">%.4g</text>'
            % (left - 8, yy + 3.5, tk)
        )
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top, left, top + plot_h))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top + plot_h, width - right, top + plot_h))
    body.append(
        '  <text x="20" y="%.2f" transform="rotate(-90 20 %.2f)" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s</text>'
        % (top + plot_h / 2.0, top + plot_h / 2.0, escape(y_label))
    )

    k = max(1, len(group_order))
    slot_w = plot_w / float(k)
    box_w = min(56.0, slot_w * 0.42)

    for idx, g in enumerate(group_order):
        vals = sorted(groups.get(g, []))
        cx = left + (idx + 0.5) * slot_w
        color = PALETTE[idx % len(PALETTE)]
        if vals:
            q1 = quantile_linear(vals, 0.25)
            med = quantile_linear(vals, 0.50)
            q3 = quantile_linear(vals, 0.75)
            iqr = q3 - q1
            w_lo = min([v for v in vals if v >= q1 - 1.5 * iqr] or [vals[0]])
            w_hi = max([v for v in vals if v <= q3 + 1.5 * iqr] or [vals[-1]])
            body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="1.6"/>' % (cx, _y(w_lo), cx, _y(w_hi), color))
            body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="1.6"/>' % (cx - box_w * 0.3, _y(w_lo), cx + box_w * 0.3, _y(w_lo), color))
            body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="1.6"/>' % (cx - box_w * 0.3, _y(w_hi), cx + box_w * 0.3, _y(w_hi), color))
            y_q3, y_q1 = _y(q3), _y(q1)
            body.append(
                '  <rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s" fill-opacity="0.22" stroke="%s" stroke-width="1.8" rx="2"/>'
                % (cx - box_w / 2.0, y_q3, box_w, max(1.0, y_q1 - y_q3), color, color)
            )
            body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#0F2942" stroke-width="2.2"/>' % (cx - box_w / 2.0, _y(med), cx + box_w / 2.0, _y(med)))
            # Deterministic jittered strip points
            for p_idx, v in enumerate(vals):
                offset = (((p_idx % 5) - 2.0) / 2.5) * (box_w * 0.32)
                body.append('  <circle cx="%.2f" cy="%.2f" r="2.8" fill="%s" fill-opacity="0.72"/>' % (cx + offset, _y(v), color))
        body.append(
            '  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s (n=%d)</text>'
            % (cx, top + plot_h + 22, escape(str(g)), len(vals))
        )

    return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash


def build_scatter_regression_svg(
    title: str,
    x_label: str,
    y_label: str,
    xs: Sequence[float],
    ys: Sequence[float],
    slope: Optional[float] = None,
    intercept: Optional[float] = None,
    subtitle: str = "",
) -> Tuple[str, str]:
    """Generate a deterministic scatter plot (with optional OLS regression line) and SHA-256 data_hash."""
    canonical_payload = {
        "chart_type": "scatter_regression",
        "x_label": x_label,
        "y_label": y_label,
        "points": [[round(float(a), 8), round(float(b), 8)] for a, b in zip(xs, ys)],
        "slope": round(float(slope), 8) if slope is not None else None,
        "intercept": round(float(intercept), 8) if intercept is not None else None,
    }
    dhash = canonical_data_hash(canonical_payload)
    width, height = 760, 440
    left, right, top, bottom = 78, 30, 72, 74
    plot_w = width - left - right
    plot_h = height - top - bottom

    if not xs or not ys:
        body = ['  <text x="380" y="220" text-anchor="middle" font-size="13" fill="#4A607A">No paired observations available.</text>']
        return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash

    x_ticks = _nice_ticks(min(xs), max(xs), count=6)
    y_ticks = _nice_ticks(min(ys), max(ys), count=6)
    xmin, xmax = x_ticks[0], x_ticks[-1]
    ymin, ymax = y_ticks[0], y_ticks[-1]
    xspan = max(1e-12, xmax - xmin)
    yspan = max(1e-12, ymax - ymin)

    def _x(v: float) -> float:
        return left + ((v - xmin) / xspan) * plot_w

    def _y(v: float) -> float:
        return top + plot_h - ((v - ymin) / yspan) * plot_h

    body: List[str] = []
    for tk in y_ticks:
        yy = _y(tk)
        body.append('  <line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#E2E8F0" stroke-width="1"/>' % (left, yy, width - right, yy))
        body.append('  <text x="%d" y="%.2f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#334E68">%.4g</text>' % (left - 8, yy + 3.5, tk))
    for tk in x_ticks:
        xx = _x(tk)
        body.append('  <line x1="%.2f" y1="%d" x2="%.2f" y2="%d" stroke="#EEF2F6" stroke-width="1"/>' % (xx, top, xx, top + plot_h))
        body.append('  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#334E68">%.4g</text>' % (xx, top + plot_h + 18, tk))

    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top, left, top + plot_h))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top + plot_h, width - right, top + plot_h))
    body.append('  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s</text>' % (left + plot_w / 2.0, top + plot_h + 40, escape(x_label)))
    body.append('  <text x="20" y="%.2f" transform="rotate(-90 20 %.2f)" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s</text>' % (top + plot_h / 2.0, top + plot_h / 2.0, escape(y_label)))

    for xv, yv in zip(xs, ys):
        body.append('  <circle cx="%.2f" cy="%.2f" r="3.4" fill="#0B4F6C" fill-opacity="0.72" stroke="#FFFFFF" stroke-width="0.6"/>' % (_x(xv), _y(yv)))

    if slope is not None and intercept is not None:
        x0, x1 = min(xs), max(xs)
        y0, y1 = intercept + slope * x0, intercept + slope * x1
        y0_c = max(ymin, min(ymax, y0))
        y1_c = max(ymin, min(ymax, y1))
        body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#D96B27" stroke-width="2.4"/>' % (_x(x0), _y(y0_c), _x(x1), _y(y1_c)))

    return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash


def build_contingency_bar_svg(
    title: str,
    row_label: str,
    col_label: str,
    row_levels: Sequence[str],
    col_levels: Sequence[str],
    observed: Sequence[Sequence[int]],
    subtitle: str = "",
) -> Tuple[str, str]:
    """Generate a deterministic grouped bar chart for contingency tables with SHA-256 data_hash."""
    canonical_payload = {
        "chart_type": "contingency_grouped_bar",
        "row_label": row_label,
        "col_label": col_label,
        "row_levels": list(row_levels),
        "col_levels": list(col_levels),
        "observed": [list(map(int, r)) for r in observed],
    }
    dhash = canonical_data_hash(canonical_payload)
    width, height = 760, 440
    left, right, top, bottom = 78, 30, 82, 74
    plot_w = width - left - right
    plot_h = height - top - bottom

    max_count = max([v for row in observed for v in row] or [1])
    ticks = _nice_ticks(0.0, float(max_count), count=5)
    ymax = max(1.0, ticks[-1])

    def _y(v: float) -> float:
        return top + plot_h - (v / ymax) * plot_h

    body: List[str] = []
    for tk in ticks:
        yy = _y(tk)
        body.append('  <line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#E2E8F0" stroke-width="1"/>' % (left, yy, width - right, yy))
        body.append('  <text x="%d" y="%.2f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#334E68">%.4g</text>' % (left - 8, yy + 3.5, tk))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top, left, top + plot_h))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top + plot_h, width - right, top + plot_h))

    # Legend
    leg_x = left
    for c_idx, c_lvl in enumerate(col_levels):
        col = PALETTE[c_idx % len(PALETTE)]
        body.append('  <rect x="%.1f" y="58" width="11" height="11" fill="%s" rx="2"/>' % (leg_x, col))
        body.append('  <text x="%.1f" y="67" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#102A43">%s: %s</text>' % (leg_x + 15, escape(col_label), escape(str(c_lvl))))
        leg_x += max(110.0, 28.0 + 6.5 * (len(col_label) + len(str(c_lvl))))

    n_rows = max(1, len(row_levels))
    n_cols = max(1, len(col_levels))
    group_w = plot_w / float(n_rows)
    bar_w = min(44.0, (group_w * 0.72) / float(n_cols))

    for r_idx, r_lvl in enumerate(row_levels):
        gx = left + r_idx * group_w + (group_w - bar_w * n_cols) / 2.0
        for c_idx in range(len(col_levels)):
            cnt = observed[r_idx][c_idx]
            bx = gx + c_idx * bar_w
            by = _y(float(cnt))
            bh = (top + plot_h) - by
            color = PALETTE[c_idx % len(PALETTE)]
            body.append('  <rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s" fill-opacity="0.86"/>' % (bx, by, max(2.0, bar_w - 3.0), max(0.0, bh), color))
            body.append('  <text x="%.2f" y="%.2f" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="9" fill="#102A43">%d</text>' % (bx + (bar_w - 3.0) / 2.0, by - 4.0, cnt))
        body.append(
            '  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s</text>'
            % (left + (r_idx + 0.5) * group_w, top + plot_h + 22, escape(str(r_lvl)))
        )

    return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash


def build_paired_slope_svg(
    title: str,
    col_a: str,
    col_b: str,
    xa: Sequence[float],
    xb: Sequence[float],
    subtitle: str = "",
) -> Tuple[str, str]:
    """Generate a deterministic paired slope/difference SVG and SHA-256 data_hash."""
    canonical_payload = {
        "chart_type": "paired_slope",
        "col_a": col_a,
        "col_b": col_b,
        "pairs": [[round(float(a), 8), round(float(b), 8)] for a, b in zip(xa, xb)],
    }
    dhash = canonical_data_hash(canonical_payload)
    width, height = 760, 440
    left, right, top, bottom = 78, 30, 72, 74
    plot_w = width - left - right
    plot_h = height - top - bottom

    all_vals = list(xa) + list(xb)
    if not all_vals:
        body = ['  <text x="380" y="220" text-anchor="middle" font-size="13" fill="#4A607A">No complete pairs available.</text>']
        return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash

    ticks = _nice_ticks(min(all_vals), max(all_vals), count=6)
    ymin, ymax = ticks[0], ticks[-1]
    span = max(1e-12, ymax - ymin)

    def _y(v: float) -> float:
        return top + plot_h - ((v - ymin) / span) * plot_h

    x_left = left + plot_w * 0.25
    x_right = left + plot_w * 0.75
    body: List[str] = []
    for tk in ticks:
        yy = _y(tk)
        body.append('  <line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#E2E8F0" stroke-width="1"/>' % (left, yy, width - right, yy))
        body.append('  <text x="%d" y="%.2f" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#334E68">%.4g</text>' % (left - 8, yy + 3.5, tk))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top, left, top + plot_h))
    body.append('  <line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#334E68" stroke-width="1.2"/>' % (left, top + plot_h, width - right, top + plot_h))

    for a, b in zip(xa, xb):
        color = "#147D8C" if b >= a else "#D96B27"
        body.append('  <line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="1.4" stroke-opacity="0.62"/>' % (x_left, _y(a), x_right, _y(b), color))
        body.append('  <circle cx="%.2f" cy="%.2f" r="3.2" fill="#0B4F6C"/>' % (x_left, _y(a)))
        body.append('  <circle cx="%.2f" cy="%.2f" r="3.2" fill="#2B8A3E"/>' % (x_right, _y(b)))

    body.append('  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s (n=%d)</text>' % (x_left, top + plot_h + 22, escape(col_a), len(xa)))
    body.append('  <text x="%.2f" y="%d" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#102A43">%s (n=%d)</text>' % (x_right, top + plot_h + 22, escape(col_b), len(xb)))
    return _svg_wrapper(width, height, title, subtitle, dhash, body), dhash
