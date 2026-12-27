"""One set of coordinates for traceable SVG and optional 320 dpi Matplotlib Agg output."""
import hashlib
import io
import json
import math
import os
import statistics as st
import tempfile
import unicodedata
import warnings
from collections import Counter, OrderedDict
from functools import lru_cache
from importlib.util import find_spec
from xml.sax.saxutils import escape, quoteattr

INK, SUB, GRID, BLUE, ORANGE = "#17334A", "#496479", "#D8E3EB", "#116F8B", "#B54C20"
TINT, WHITE, DPI = "#D1EDF0", "#FFFFFF", 320
_CACHE = OrderedDict()


@lru_cache(maxsize=1)
def _backend():
    """Never require site packages at module load or use a persistent font cache."""
    if find_spec("matplotlib") is None:
        return None
    previous = os.environ.get("MPLCONFIGDIR")
    with tempfile.TemporaryDirectory(prefix="plot-fonts-") as tmp:
        os.environ["MPLCONFIGDIR"] = tmp
        try:
            from matplotlib.backends.backend_agg import RendererAgg
            from matplotlib.font_manager import FontProperties, fontManager
            from matplotlib.path import Path
            from matplotlib.transforms import Affine2D
            from PIL import Image
        except (ImportError, OSError):
            return None
        finally:
            if previous is None:
                os.environ.pop("MPLCONFIGDIR", None)
            else:
                os.environ["MPLCONFIGDIR"] = previous
    names = {font.name for font in fontManager.ttflist}
    families = ["DejaVu Sans"] + [f for f in ("Microsoft YaHei", "Noto Sans CJK SC",
                                               "SimHei", "PingFang SC", "SimSun") if f in names][:1]
    return RendererAgg, FontProperties, Path, Affine2D, Image, families


def available():
    return _backend() is not None


def _units(label):
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in str(label))


def _wrap(label, length):
    lines, line = [], ""
    for c in str(label):
        if line and _units(line+c) > length:
            lines.append(line)
            line = ""
        line += c
    return lines+[line]


def fmt(value):
    return f"{value:.9g}" if value is not None else "undefined"


def _rgb(color):
    return tuple(int(color[i:i+2], 16)/255 for i in (1, 3, 5))


class Scene:
    """Vector primitives in logical pixels. Only observations are SVG circles."""

    def __init__(self, aid, w, h, title, subtitle):
        self.aid, self.w, self.h = aid, int(w), int(h)
        self.objects = []
        self.rect(0, 0, self.w, self.h, WHITE)
        self.rect(28, 20, 4, 37, BLUE)
        self.text(45, 35, title, 20, bold=True, limit=w-70)
        self.text(45, 56, subtitle, 13, SUB, limit=w-70)

    def text(self, x, y, label, size=13, color=INK, anchor="start", bold=False, limit=None):
        label = str(label).replace("\n", " ").replace("\r", " ").replace("\t", " ")
        if limit:
            size = min(size, limit/max(1, .62*_units(label)))
        self.objects.append(("text", x, y, label, size, color, anchor, bold))

    def line(self, x, y, x2, y2, color=GRID, weight=1):
        self.objects.append(("line", x, y, x2, y2, color, weight))

    def rect(self, x, y, w, h, color):
        self.objects.append(("rect", x, y, w, h, color))

    def dot(self, x, y, point, r=3.6, color=BLUE):
        member, a, b, sources = point
        self.objects.append(("dot", x, y, r, color, str(member), sources, a, b))

    def xml(self):
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" data-analysis-id={quoteattr(self.aid)} '
               f'viewBox="0 0 {self.w} {self.h}" font-family="Arial, sans-serif">']
        for kind, x, y, *args in self.objects:
            if kind == "dot":
                r, ink, key, sources, a, b = args
                source = quoteattr(json.dumps(sources, ensure_ascii=False, allow_nan=False))
                out.append(f'<circle data-member={quoteattr(key)} data-source-keys={source} '
                           f'cx="{x:.4f}" cy="{y:.4f}" r="{r}" fill="{ink}" opacity=".68">'
                           f'<title>{escape(key)} | {a:.12g}, {b:.12g}</title></circle>')
            elif kind == "text":
                label, size, ink, anchor, bold = args
                weight = "bold" if bold else "normal"
                out.append(f'<text x="{x:.4f}" y="{y:.4f}" text-anchor="{anchor}" '
                           f'font-weight="{weight}" font-size="{size:.3f}" fill="{ink}">{escape(label)}</text>')
            elif kind == "line":
                end, bottom, ink, weight = args
                out.append(f'<path d="M{x:.4f} {y:.4f} L{end:.4f} {bottom:.4f}" '
                           f'stroke="{ink}" stroke-width="{weight}"/>')
            else:
                w, h, ink = args
                out.append(f'<rect x="{x:.4f}" y="{y:.4f}" width="{w:.4f}" height="{h:.4f}" fill="{ink}"/>')
        return "\n".join(out+["</svg>", ""])

    def raster(self):
        if not available():
            return None
        key = hashlib.sha256(self.xml().encode()).digest()
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
        Renderer, Font, Path, Transform, Image, families = _backend()
        # Render directly to Agg. No pyplot state, interactive backend or writable project cache.
        scale = min(DPI/114, 6000/self.w, 5200/self.h)
        width, height = round(self.w*scale), round(self.h*scale)
        canvas = Renderer(width, height, DPI)
        transform = Transform().scale(scale, -scale).translate(0, height)
        gc = canvas.new_gc()
        fonts = {}
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Glyph .* missing from font")
            for kind, x, y, *args in self.objects:
                if kind == "text":
                    label, size, ink, anchor, bold = args
                    pair = size, bold
                    if pair not in fonts:
                        fonts[pair] = Font(family=families, size=size*scale*72/DPI,
                                           weight="bold" if bold else "normal")
                    font = fonts[pair]
                    shift = {"start": 0, "middle": .5, "end": 1}[anchor]
                    length = canvas.get_text_width_height_descent(label, font, False)[0] if shift else 0
                    gc.set_foreground(ink)
                    canvas.draw_text(gc, x*scale-length*shift, y*scale, label, font, 0)
                elif kind == "line":
                    end, bottom, ink, weight = args
                    gc.set_linewidth(weight*scale*72/DPI)
                    gc.set_foreground(ink)
                    canvas.draw_path(gc, Path([(x, y), (end, bottom)]), transform)
                else:
                    gc.set_linewidth(0)
                    if kind == "rect":
                        w, h, ink = args
                        shape = Path.unit_rectangle()
                        local = Transform().scale(w, h)
                        alpha = 1
                    else:
                        r, ink = args[:2]
                        shape = Path.unit_circle()
                        local = Transform().scale(r)
                        alpha = .68
                    canvas.draw_path(gc, shape, local.translate(x, y)+transform, (*_rgb(ink), alpha))
        gc.restore()
        image = Image.frombuffer("RGBA", (width, height), canvas.buffer_rgba(), "raw", "RGBA", 0, 1)
        buf = io.BytesIO()
        image.save(buf, format="PNG", dpi=(DPI, DPI), compress_level=3)
        _CACHE[key] = buf.getvalue()
        while len(_CACHE) > 1 and (len(_CACHE) > 160 or sum(map(len, _CACHE.values())) > 32*1024**2):
            _CACHE.popitem(last=False)
        return _CACHE[key]


def _axis(scene, vals, start, end, left, right, vertical=True, domain=None, ticks=5):
    lo, hi = domain or (min(vals), max(vals))
    if lo == hi:
        span = abs(lo)*.1 or .5
        lo, hi = lo-span, hi+span
    elif not domain:
        margin = .065*(hi-lo)
        lo, hi = lo-margin, hi+margin

    def coord(v):
        return start+(v-lo)/(hi-lo)*(end-start)

    if ticks == 2:
        values = [lo, hi]
    else:
        spacing = (hi-lo)/(ticks-1)
        base = 10**math.floor(math.log10(spacing)) if spacing else 0
        step = min((base*k for k in (1, 2, 2.5, 5, 10)), key=lambda t: abs(t-spacing))
        values = ([i*step for i in range(math.ceil(lo/step), math.floor(hi/step)+1)]
                  if step else [lo, hi])
    for v in values:
        loc = coord(v)
        label = f"{v:.9g}" if abs(v) > (hi-lo)*1e-12 else "0"
        if vertical:
            scene.line(left, loc, right, loc)
            scene.text(left-11, loc+4, label, 12, SUB, "end", limit=left-20)
        else:
            scene.line(loc, left, loc, right)
            scene.text(loc, right+20, label, 12, SUB, "middle", limit=(end-start)/(ticks-1)-3)
    return coord


def _bar(s, x, center, bounds, scale, color=ORANGE):
    if bounds:
        a, b = map(scale, bounds)
        s.line(x, a, x, b, color, 2)
        for end in (a, b):
            s.line(x-6, end, x+6, end, color, 2)
    s.rect(x-4.5, scale(center)-4.5, 9, 9, color)


def _jitter(i):
    return ((i*17) % 29-14)/14


def _caption(result, points):
    method = result["method"].replace("_", " ")
    p = result.get("primary_p_value", result.get("p_value"))
    text = f"{result['analysis_id']}   /   {method}   /   N = {len(points)}"
    if p is not None and result["type"] != "ols":
        text += f"   /   p = {fmt(p)}"
    return text


def _groups(r, pts):
    levels = r["levels"]
    cat = r["type"] == "categorical"
    labels = [_wrap(level, 21) for level in levels]
    span = max(138, min(211, 10*max(map(_units, levels))+35))
    w, h = max(785, 140+span*len(levels)), 459+17*max(map(len, labels))
    if cat:
        event = r.get("event", r["categories"][0])
        note = f"Event = {event}    /    Observed proportions with Wilson 95% CI    /    Dots show individual outcomes"
    else:
        note = "Points show observations    /    Box = IQR, bar = median    /    Orange square = mean with 95% CI when estimable"
    s = Scene(r["analysis_id"], w, h, _caption(r, pts), note)
    left, right, top, floor = 104, w-35, 100, 375
    step = (right-left)/len(levels)
    center = lambda j: left+(j-.5)*step
    values = [p[2] for p in pts]
    if not cat:
        values.extend(x for g in r["groups"].values() for x in g.get("ci95", ()))
    s.text(left, 84, "Event proportion" if cat else r["axes"][1], 14, bold=True, limit=w-150)
    sy = _axis(s, values, floor, top, left, right, domain=(0, 1) if cat else None)
    if cat:
        # Position the observations at the binary outcome, apart from the rate and its interval.
        for j, counts in enumerate(r["table"], 1):
            n, rate, z = sum(counts), counts[0]/sum(counts), 1.959963984540054
            den = 1+z*z/n
            mid = (rate+z*z/(2*n))/den
            radius = z*math.sqrt(rate*(1-rate)/n+z*z/(4*n*n))/den
            x = center(j)
            s.rect(x-27, sy(rate), 54, sy(0)-sy(rate), TINT)
            _bar(s, x, rate, (mid-radius, mid+radius), sy)
            s.text(x+19, sy(rate)+4, f"{rate:.1%}", 12, INK, bold=True)
    else:
        for j, level in enumerate(levels, 1):
            g, x = r["groups"][level], center(j)
            vals = [p[2] for p in pts if p[1] == j]
            q1, median, q3 = st.quantiles(vals, n=4, method="inclusive") if len(vals) > 1 else vals*3
            inside = [v for v in vals if q1-1.5*(q3-q1) <= v <= q3+1.5*(q3-q1)]
            a, b = sy(min(inside)), sy(max(inside))
            s.line(x, a, x, b, SUB, 1.4)
            for y in (a, b):
                s.line(x-8, y, x+8, y, SUB, 1.4)
            s.rect(x-18, sy(q3), 36, sy(q1)-sy(q3), TINT)
            for v in (q1, median, q3):
                s.line(x-18, sy(v), x+18, sy(v), INK if v == median else BLUE, 2 if v == median else 1)
            _bar(s, x+35, g["mean"], g.get("ci95"), sy)
    counts = Counter()
    for point in pts:
        key, j, value, _ = point
        if cat and "event" not in r:
            value = int(value == 1)
        x = center(j)
        counts[j] += 1
        s.dot(x-36+_jitter(counts[j])*13, sy(value), point, 3.45)
    for j, lines in enumerate(labels, 1):
        for k, line in enumerate(lines):
            s.text(center(j), 397+k*17, line, 13, INK, "middle", True, step-8)
        s.text(center(j), 401+17*len(lines), f"n = {counts[j]}", 12, SUB, "middle")
    if r["axes"][0] != "All":
        s.text((left+right)/2, h-19, r["axes"][0], 13, SUB, "middle", limit=w-130)
    return s


def _scatter(r, pts):
    x, y = zip(*[(p[1], p[2]) for p in pts])
    correlation = r["type"] == "correlation"
    if correlation:
        name = "rho" if r["method"] == "spearman" else "r"
        method = r.get("p_method", "two-sided").replace("_", " ")
        note = f"{name} = {fmt(r['r'])}    /    {method}    /    Line shows a linear fit in the original units"
    else:
        note = "One point per eligible observation"
    s = Scene(r["analysis_id"], 800, 465, _caption(r, pts), note)
    s.text(106, 85, r["axes"][1], 14, bold=True, limit=648)
    s.text(432, 435, r["axes"][0], 14, INK, "middle", True, 670)
    sx = _axis(s, x, 106, 756, 102, 377, False)
    sy = _axis(s, y, 377, 102, 106, 756)
    if correlation and len(set(x)) > 1:
        xbar, ybar = st.fmean(x), st.fmean(y)
        slope = math.fsum((a-xbar)*(b-ybar) for a, b in zip(x, y))/math.fsum((a-xbar)**2 for a in x)
        intercept = ybar-slope*xbar
        # Clip the illustrative line at the visible response limits.
        low, high = min(x), max(x)
        if slope:
            a, b = sorted([(v-intercept)/slope for v in (min(y), max(y))])
            low, high = max(low, a), min(high, b)
        s.line(sx(low), sy(slope*low+intercept), sx(high), sy(slope*high+intercept), ORANGE, 2.5)
    for p in pts:
        s.dot(sx(p[1]), sy(p[2]), p, 4)
    return s


def _paired(r, pts):
    first, second = r["levels"]
    pairs = r["paired_values"]
    summary = r["difference_summary"]
    note = f"Complete pairs    /    First minus second = {fmt(summary['mean'])}"
    if "ci95" in summary:
        note += "    /    95% CI ["+", ".join(map(fmt, summary["ci95"]))+"]"
    s = Scene(r["analysis_id"], 845, 458, _caption(r, pts), note)
    left, right, floor, top = 102, 432, 381, 104
    s.text(left, 85, "Paired observations", 14, bold=True)
    s.text(581, 85, "Change and mean with 95% CI", 14, bold=True)
    sy = _axis(s, [v for pair in pairs.values() for v in pair], floor, top, left, right)
    dy = _axis(s, [0, *[p[2] for p in pts], *summary.get("ci95", [])], floor, top, 580, 812)
    s.line(580, dy(0), 812, dy(0), SUB, 1.4)
    for i, p in enumerate(pts):
        a, b = pairs[p[0]]
        ink = BLUE if b >= a else ORANGE
        s.line(155, sy(a), 378, sy(b), ink, 1.35)
        for x, y in ((155, sy(a)), (378, sy(b))):
            s.rect(x-3, y-3, 6, 6, ink)
        s.dot(667+_jitter(i)*20, dy(p[2]), p)
    _bar(s, 732, summary["mean"], summary.get("ci95"), dy)
    for x, label in ((155, first), (378, second), (697, "First minus second")):
        s.text(x, 412, label, 13, INK, "middle", True, 198)
    return s


def _ols(r, pts):
    fit = [r["fitted_values"][p[0]] for p in pts]
    obs = [p[2] for p in pts]
    residual = [v-a for v, a in zip(obs, fit)]
    cooks = [r["cooks_d"][p[0]] for p in pts]
    cutoff = r["cook_threshold"]
    note = (f"R² = {fmt(r['r_squared'])}    /    Adj R² = {fmt(r['adjusted_r_squared'])}    /    "
            f"RMSE = {fmt(r['rmse'])}    /    Orange indicates Cook's D > 4/N")
    s = Scene(r["analysis_id"], 1090, 553, _caption(r, pts), note)
    s.text(100, 85, "Observed   /   "+r["axes"][1], 14, bold=True, limit=435)
    s.text(321, 526, "Predicted   /   1:1 reference", 14, INK, "middle", True)
    joint = fit+obs
    sx = _axis(s, joint, 100, 542, 107, 475, False)
    sy = _axis(s, joint, 475, 107, 100, 542)
    s.line(sx(min(joint)), sy(min(joint)), sx(max(joint)), sy(max(joint)), SUB, 1.7)
    s.text(665, 85, "Residuals vs predicted", 14, bold=True)
    s.text(665, 316, f"Cook's D by observation   /   4/N = {fmt(cutoff)}", 14, bold=True, limit=392)
    fx = _axis(s, fit, 665, 1054, 107, 245, False)
    ry = _axis(s, residual+[0], 245, 107, 665, 1054, ticks=4)
    s.line(665, ry(0), 1054, ry(0), SUB, 1.3)
    idx = _axis(s, [1, len(pts)], 665, 1054, 338, 475, False, domain=(1, len(pts)), ticks=2)
    cy = _axis(s, cooks+[cutoff, 0], 475, 338, 665, 1054, domain=(0, 1.08*max(cooks+[cutoff])), ticks=4)
    s.line(665, cy(cutoff), 1054, cy(cutoff), ORANGE, 1.4)
    for i, p in enumerate(pts):
        ink = ORANGE if cooks[i] > cutoff else BLUE
        s.dot(sx(fit[i]), sy(obs[i]), p, 3.25, ink)
        s.rect(fx(fit[i])-1.8, ry(residual[i])-1.8, 3.6, 3.6, ink)
        s.line(idx(i+1), cy(0), idx(i+1), cy(cooks[i]), ink, 1.6)
    return s


def _plot(r, points):
    if [p[0] for p in points] != r["member_keys"]:
        raise ValueError("Plot members do not match analysis")
    if not points:
        return Scene(r["analysis_id"], 800, 155, r["analysis_id"], "No eligible observations")
    kind = r["type"]
    if kind in ("describe", "group_compare", "categorical"):
        return _groups(r, points)
    if kind == "paired_compare":
        return _paired(r, points)
    if kind == "ols":
        return _ols(r, points)
    return _scatter(r, points)


def svg(result, points):
    return _plot(result, points).xml()


def png(result, points):
    return _plot(result, points).raster()


def comparison(run, rows, as_png=False):
    """Preserve the historical two-cohort plot and both sets of traceable readings."""
    values = {r["id"]: r["value"] for r in rows}
    groups = run["primary"]["groups"]
    left = max(165, 32+11*max(_units(g["label"]) for g in groups))
    right = left+462
    title = run["outcome"]+" ("+run["unit"]+")"
    width, height = max(right+270, 60+13*_units(title)), 146+97*len(groups)
    s = Scene("comparison", width, height, title, "Individual observations and group means")
    s.text(right+30, 84, "Mean  /  sample size", 13, SUB)
    sx = _axis(s, list(values.values()), left, right, 83, height-57, False)
    for i, group in enumerate(groups):
        y = 98+97*i
        s.text(29, y, group["label"], 14, bold=True)
        for offset, stage in enumerate(("primary", "sensitivity")):
            g = run[stage]["groups"][i]
            row, ink = y+21+29*offset, (BLUE, ORANGE)[offset]
            s.text(29, row+5, stage.capitalize(), 13, ink)
            for j, key in enumerate(g["ids"]):
                value = values[key]
                s.dot(sx(value), row+_jitter(j)*4.7, (key, i, value, [key]), 4, ink)
            x = sx(g["mean"])
            s.line(x, row-10, x, row+10, ink, 3)
            s.text(right+30, row+5, f"{g['mean']:.12g}  /  n = {g['n']}", 14, ink)
    return s.raster() if as_png else s.xml()


def _swatch(v):
    if v is None:
        return "#E6EBF0"
    target = (163, 57, 16) if v < 0 else (13, 94, 128)
    return "#"+"".join(f"{round(250+(c-250)*abs(v)):02x}" for c in target)


def heatmap(analyses, as_png=False):
    """Pairwise Spearman grid with a row-level coverage strip for auditability."""
    names, matrix, coverage, methods = [], {}, Counter(), set()
    for r in analyses.values():
        if r.get("type") != "correlation":
            continue
        columns = r.get("source_columns") or r.get("axes", [])
        if len(columns) < 2:
            continue
        x, y = columns[0], columns[-1]
        for name in (x, y):
            if name not in names:
                names.append(name)
        if "r" in r:
            matrix[x, y] = matrix[y, x] = r["r"]
            methods.add(r["method"])
            coverage.update(r["member_keys"])
    if len(names) < 2 or not matrix:
        return None
    n = len(names)
    size = 47 if n <= 16 else 37
    left, top = max(132, (760-n*size)//2, 51+9*max(map(_units, names))), 114
    end, floor = left+n*size, top+n*size
    width = max(760, end+38)
    note = f"{', '.join(sorted(methods))}    /    {n} variables    /    {len(matrix)//2} estimable pairs    /    Gray = unavailable"
    s = Scene("correlation_heatmap", width, floor+148, "Pairwise correlations", note)
    for j, name in enumerate(names):
        cy = top+(j+.5)*size
        s.text(left-12, cy+4.5, f"{j+1}   {name}", 13, INK, "end", limit=left-24)
        s.text(left+(j+.5)*size, top-12, str(j+1), 12, SUB, "middle", True)
        for k, other in enumerate(names):
            v = 1.0 if j == k else matrix.get((name, other))
            x = left+k*size
            s.rect(x+1, top+j*size+1, size-2, size-2, _swatch(v))
            if v is not None:
                label = f"{v:.2f}" if abs(v) >= .005 or v == 0 else f"{v:.2g}"
                s.text(x+size/2, cy+4, label, 12, WHITE if abs(v) > .62 else INK, "middle", limit=size-5)
    for i in range(101):
        s.rect(52+i*2.5, floor+25, 2.7, 12, _swatch(i/50-1))
    for x, label in ((52, "-1"), (178, "0"), (303, "+1")):
        s.text(x, floor+54, label, 12, SUB, "middle")
    s.text(332, floor+36, "Cell values are unadjusted coefficients", 13, SUB)
    s.text(45, floor+83, "Pairs containing each observation", 13, bold=True)
    start, stop = 52, width-52
    s.line(start, floor+105, stop, floor+105)
    for j, (member, count) in enumerate(sorted(coverage.items())):
        loc = start+(stop-start)*count/(len(matrix)//2)
        s.dot(loc, floor+105+_jitter(j)*6, (member, j+1, count, [member]), 3)
    s.text(start, floor+130, "0", 12, SUB, "middle")
    s.text(stop, floor+130, str(len(matrix)//2), 12, SUB, "middle")
    return s.raster() if as_png else s.xml()

