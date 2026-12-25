import sys; sys.dont_write_bytecode = True
"""SVG 2D affine geometry engine, nested <g transform> label collision auditor,
viewBox parser, and series-vs-icon classifier.
"""

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.svg_paint import local_tag

_TRANSFORM_CMD_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_LENGTH_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(px|pt|mm|cm|in|pc|em|%)?\s*$", re.IGNORECASE)

_UNIT_TO_PX: Dict[str, float] = {
    "px": 1.0,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
    "in": 96.0,
    "cm": 96.0 / 2.54,
    "mm": 96.0 / 25.4,
    "em": 12.0,
}

GEOM_TAGS = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}
ICON_DIR_HINTS = {"icon", "icons", "symbol", "symbols", "marker", "markers", "glyph", "glyphs", "sprite", "sprites"}
SERIES_DIR_HINTS = {"series", "figures", "figure", "transects", "transect", "panels", "charts", "profiles", "maps"}
ICON_NAME_HINTS = ("icon", "sym_", "_sym", "marker", "glyph", "rov", "rosette", "buoy", "mooring", "glider", "lander", "badge")
SERIES_NAME_HINTS = ("transect", "section", "profile", "fig", "panel", "map", "chart", "omz", "kuroshio", "mariana", "series", "ctd_depth")


class Affine2D:
    """2D affine transformation matrix [a c e; b d f; 0 0 1]."""

    def __init__(
        self,
        a: float = 1.0,
        b: float = 0.0,
        c: float = 0.0,
        d: float = 1.0,
        e: float = 0.0,
        f: float = 0.0,
    ) -> None:
        self.a = float(a)
        self.b = float(b)
        self.c = float(c)
        self.d = float(d)
        self.e = float(e)
        self.f = float(f)

    @classmethod
    def identity(cls) -> "Affine2D":
        return cls(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    @classmethod
    def translate(cls, tx: float, ty: float = 0.0) -> "Affine2D":
        return cls(1.0, 0.0, 0.0, 1.0, tx, ty)

    @classmethod
    def scale(cls, sx: float, sy: Optional[float] = None) -> "Affine2D":
        sy_val = sx if sy is None else sy
        return cls(sx, 0.0, 0.0, sy_val, 0.0, 0.0)

    @classmethod
    def rotate(cls, angle_deg: float, cx: float = 0.0, cy: float = 0.0) -> "Affine2D":
        rad = math.radians(angle_deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        rot = cls(cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
        if cx != 0.0 or cy != 0.0:
            return cls.translate(cx, cy).compose(rot).compose(cls.translate(-cx, -cy))
        return rot

    @classmethod
    def skew_x(cls, angle_deg: float) -> "Affine2D":
        return cls(1.0, 0.0, math.tan(math.radians(angle_deg)), 1.0, 0.0, 0.0)

    @classmethod
    def skew_y(cls, angle_deg: float) -> "Affine2D":
        return cls(1.0, math.tan(math.radians(angle_deg)), 0.0, 1.0, 0.0, 0.0)

    def compose(self, other: "Affine2D") -> "Affine2D":
        """Matrix multiplication self * other (apply other, then self)."""
        return Affine2D(
            self.a * other.a + self.c * other.b,
            self.b * other.a + self.d * other.b,
            self.a * other.c + self.c * other.d,
            self.b * other.c + self.d * other.d,
            self.a * other.e + self.c * other.f + self.e,
            self.b * other.e + self.d * other.f + self.f,
        )

    def apply_point(self, x: float, y: float) -> Tuple[float, float]:
        return (self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f)

    def as_tuple(self) -> Tuple[float, float, float, float, float, float]:
        return (self.a, self.b, self.c, self.d, self.e, self.f)

    def is_identity(self, tol: float = 1e-9) -> bool:
        return (
            abs(self.a - 1.0) < tol
            and abs(self.b) < tol
            and abs(self.c) < tol
            and abs(self.d - 1.0) < tol
            and abs(self.e) < tol
            and abs(self.f) < tol
        )


def parse_transform(transform_str: Optional[str]) -> Affine2D:
    """Parse an SVG transform attribute into a single composed Affine2D."""
    if not transform_str:
        return Affine2D.identity()
    result = Affine2D.identity()
    for m in _TRANSFORM_CMD_RE.finditer(transform_str):
        cmd = m.group(1).strip().lower()
        nums = [float(x) for x in _NUMBER_RE.findall(m.group(2))]
        step: Optional[Affine2D] = None
        if cmd == "translate" and len(nums) >= 1:
            step = Affine2D.translate(nums[0], nums[1] if len(nums) >= 2 else 0.0)
        elif cmd == "scale" and len(nums) >= 1:
            step = Affine2D.scale(nums[0], nums[1] if len(nums) >= 2 else None)
        elif cmd == "rotate" and len(nums) >= 1:
            if len(nums) >= 3:
                step = Affine2D.rotate(nums[0], nums[1], nums[2])
            else:
                step = Affine2D.rotate(nums[0])
        elif cmd == "skewx" and len(nums) >= 1:
            step = Affine2D.skew_x(nums[0])
        elif cmd == "skewy" and len(nums) >= 1:
            step = Affine2D.skew_y(nums[0])
        elif cmd == "matrix" and len(nums) >= 6:
            step = Affine2D(nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        if step is not None:
            result = result.compose(step)
    return result


def parse_svg_length(raw: Optional[str], default: float = 0.0) -> float:
    """Parse an SVG coordinate or length attribute into pixels."""
    if raw is None:
        return default
    # Handle coordinate lists (first coordinate for x/y on text)
    first = raw.strip().split(",")[0].strip().split()[0] if raw.strip() else ""
    m = _LENGTH_RE.match(first)
    if not m:
        return default
    val = float(m.group(1))
    unit = (m.group(2) or "px").lower()
    if unit == "%":
        return val
    return val * _UNIT_TO_PX.get(unit, 1.0)


def parse_viewbox(root: ET.Element) -> Dict[str, Any]:
    """Extract SVG viewBox and pixel canvas dimensions."""
    vb_raw = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    w_attr = parse_svg_length(root.attrib.get("width"), 0.0)
    h_attr = parse_svg_length(root.attrib.get("height"), 0.0)
    if vb_raw:
        nums = [float(x) for x in _NUMBER_RE.findall(vb_raw)]
        if len(nums) == 4 and nums[2] > 0.0 and nums[3] > 0.0:
            return {
                "min_x": nums[0],
                "min_y": nums[1],
                "width": nums[2],
                "height": nums[3],
                "has_viewbox": True,
                "aspect_ratio": round(nums[2] / nums[3], 4),
                "area": nums[2] * nums[3],
            }
    w = w_attr if w_attr > 0.0 else 800.0
    h = h_attr if h_attr > 0.0 else 500.0
    return {
        "min_x": 0.0,
        "min_y": 0.0,
        "width": w,
        "height": h,
        "has_viewbox": False,
        "aspect_ratio": round(w / h, 4) if h > 0.0 else 1.0,
        "area": w * h,
    }


def _estimate_text_width(text: str, font_size: float, bold: bool = False) -> float:
    """Estimate horizontal advance width of text in SVG user units."""
    width_units = 0.0
    narrow = set("ilI1.,:;|!'`tfrj()[]")
    wide = set("mwMW@#%&")
    for ch in text:
        if ch.isspace():
            width_units += 0.30
        elif ord(ch) > 0x2E80:
            width_units += 1.0
        elif ch in narrow:
            width_units += 0.34
        elif ch in wide:
            width_units += 0.84
        elif ch.isupper():
            width_units += 0.66
        else:
            width_units += 0.56
    factor = 1.08 if bold else 1.0
    return width_units * font_size * factor


def _polygon_axes(poly: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
    axes: List[Tuple[float, float]] = []
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        ex = x2 - x1
        ey = y2 - y1
        length = math.hypot(ex, ey)
        if length > 1e-9:
            axes.append((-ey / length, ex / length))
    return axes


def _project_polygon(
    poly: Sequence[Tuple[float, float]],
    axis: Tuple[float, float],
) -> Tuple[float, float]:
    dots = [p[0] * axis[0] + p[1] * axis[1] for p in poly]
    return min(dots), max(dots)


def polygons_overlap_sat(
    poly_a: Sequence[Tuple[float, float]],
    poly_b: Sequence[Tuple[float, float]],
    margin: float = 0.5,
) -> Tuple[bool, float]:
    """Separating Axis Theorem test for convex quads.

    Returns (overlaps, min_penetration_depth).
    """
    min_overlap = float("inf")
    for axis in _polygon_axes(poly_a) + _polygon_axes(poly_b):
        a_min, a_max = _project_polygon(poly_a, axis)
        b_min, b_max = _project_polygon(poly_b, axis)
        overlap = min(a_max, b_max) - max(a_min, b_min)
        if overlap <= margin:
            return False, 0.0
        if overlap < min_overlap:
            min_overlap = overlap
    return True, round(min_overlap, 3)


def _aabb_from_quad(quad: Sequence[Tuple[float, float]]) -> Tuple[float, float, float, float]:
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    return (round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2))


def _aabb_intersection_area(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy


def extract_world_text_boxes(root: ET.Element) -> List[Dict[str, Any]]:
    """Walk SVG tree evaluating nested <g transform> stacks to collect world-space
    text quads and bounding boxes for every visible <text> label.
    """
    boxes: List[Dict[str, Any]] = []

    def walk(
        elem: ET.Element,
        world_m: Affine2D,
        anc_transforms: List[str],
        inherited_fs: float,
        inherited_anchor: str,
        inherited_weight: str,
        hidden: bool,
    ) -> None:
        tag = local_tag(elem.tag)
        if tag in ("defs", "symbol", "metadata", "title", "desc", "clipPath", "mask"):
            return

        is_hidden = hidden or (
            elem.attrib.get("display", "").strip().lower() == "none"
            or elem.attrib.get("visibility", "").strip().lower() == "hidden"
        )
        if is_hidden:
            return

        t_str = elem.attrib.get("transform", "").strip()
        cur_m = world_m.compose(parse_transform(t_str)) if t_str else world_m
        cur_anc = anc_transforms + ([t_str] if t_str else [])
        cur_fs = parse_svg_length(elem.attrib.get("font-size"), inherited_fs) if "font-size" in elem.attrib else inherited_fs
        cur_anchor = elem.attrib.get("text-anchor", inherited_anchor).strip().lower() or inherited_anchor
        cur_weight = elem.attrib.get("font-weight", inherited_weight).strip().lower() or inherited_weight

        if tag == "text":
            full_text = "".join(elem.itertext()).strip()
            if not full_text:
                return
            base_x = parse_svg_length(elem.attrib.get("x"), 0.0)
            base_y = parse_svg_length(elem.attrib.get("y"), 0.0)
            base_dx = parse_svg_length(elem.attrib.get("dx"), 0.0)
            base_dy = parse_svg_length(elem.attrib.get("dy"), 0.0)
            is_bold = cur_weight in ("bold", "700", "800", "900")

            # Check if multi-line tspans shift y/dy across lines
            lines: List[Tuple[str, float, float, float]] = []
            direct_txt = (elem.text or "").strip()
            tspans = [ch for ch in list(elem) if local_tag(ch.tag) == "tspan"]
            if tspans:
                cur_x = base_x + base_dx
                cur_y = base_y + base_dy
                if direct_txt:
                    lines.append((direct_txt, cur_x, cur_y, cur_fs))
                line_buf: List[str] = []
                line_x = cur_x
                line_y = cur_y
                line_fs = cur_fs
                for sp in tspans:
                    sp_fs = parse_svg_length(sp.attrib.get("font-size"), cur_fs) if "font-size" in sp.attrib else cur_fs
                    sp_text = "".join(sp.itertext())
                    sp_has_new_y = ("y" in sp.attrib) or (
                        "dy" in sp.attrib and abs(parse_svg_length(sp.attrib.get("dy"), 0.0)) >= 0.4 * sp_fs
                    )
                    if sp_has_new_y:
                        if line_buf:
                            lines.append(("".join(line_buf).strip(), line_x, line_y, line_fs))
                            line_buf = []
                        line_x = parse_svg_length(sp.attrib.get("x"), base_x) + parse_svg_length(sp.attrib.get("dx"), 0.0)
                        if "y" in sp.attrib:
                            line_y = parse_svg_length(sp.attrib.get("y"), line_y) + parse_svg_length(sp.attrib.get("dy"), 0.0)
                        else:
                            line_y = line_y + parse_svg_length(sp.attrib.get("dy"), 0.0)
                        line_fs = sp_fs
                    if sp_text:
                        line_buf.append(sp_text)
                    if sp.tail:
                        line_buf.append(sp.tail)
                if line_buf and "".join(line_buf).strip():
                    lines.append(("".join(line_buf).strip(), line_x, line_y, line_fs))
            else:
                lines.append((full_text, base_x + base_dx, base_y + base_dy, cur_fs))

            # Build union local rectangle over lines
            min_lx = float("inf")
            min_ly = float("inf")
            max_lx = float("-inf")
            max_ly = float("-inf")
            for ltxt, lx, ly, lfs in lines:
                w = _estimate_text_width(ltxt, lfs, bold=is_bold)
                if cur_anchor == "middle":
                    x0 = lx - 0.5 * w
                    x1 = lx + 0.5 * w
                elif cur_anchor == "end":
                    x0 = lx - w
                    x1 = lx
                else:
                    x0 = lx
                    x1 = lx + w
                y0 = ly - 0.80 * lfs
                y1 = ly + 0.22 * lfs
                min_lx = min(min_lx, x0)
                min_ly = min(min_ly, y0)
                max_lx = max(max_lx, x1)
                max_ly = max(max_ly, y1)

            local_corners = [
                (min_lx, min_ly),
                (max_lx, min_ly),
                (max_lx, max_ly),
                (min_lx, max_ly),
            ]
            world_quad = [cur_m.apply_point(px, py) for (px, py) in local_corners]
            aabb = _aabb_from_quad(world_quad)
            boxes.append(
                {
                    "text": full_text,
                    "element_id": elem.attrib.get("id", ""),
                    "font_size": round(cur_fs, 2),
                    "text_anchor": cur_anchor,
                    "local_bbox": (round(min_lx, 2), round(min_ly, 2), round(max_lx, 2), round(max_ly, 2)),
                    "world_quad": [(round(x, 2), round(y, 2)) for (x, y) in world_quad],
                    "world_aabb": aabb,
                    "ancestor_transforms": list(cur_anc),
                }
            )
            return

        for child in list(elem):
            walk(child, cur_m, cur_anc, cur_fs, cur_anchor, cur_weight, is_hidden)

    walk(root, Affine2D.identity(), [], 12.0, "start", "normal", False)
    return boxes


def audit_label_collisions(
    root: ET.Element,
    min_penetration_px: float = 1.0,
) -> Dict[str, Any]:
    """Detect pairwise overlaps among world-space transformed text labels."""
    boxes = extract_world_text_boxes(root)
    collisions: List[Dict[str, Any]] = []
    n = len(boxes)
    for i in range(n):
        for j in range(i + 1, n):
            ba = boxes[i]
            bb = boxes[j]
            # Fast AABB reject first
            a_area = _aabb_intersection_area(ba["world_aabb"], bb["world_aabb"])
            if a_area <= 0.0:
                continue
            overlaps, penetration = polygons_overlap_sat(
                ba["world_quad"], bb["world_quad"], margin=min_penetration_px
            )
            if overlaps:
                area_a = max(1.0, (ba["world_aabb"][2] - ba["world_aabb"][0]) * (ba["world_aabb"][3] - ba["world_aabb"][1]))
                area_b = max(1.0, (bb["world_aabb"][2] - bb["world_aabb"][0]) * (bb["world_aabb"][3] - bb["world_aabb"][1]))
                ratio = round(a_area / min(area_a, area_b), 4)
                collisions.append(
                    {
                        "label_a": ba["text"],
                        "label_b": bb["text"],
                        "id_a": ba["element_id"],
                        "id_b": bb["element_id"],
                        "bbox_a": ba["world_aabb"],
                        "bbox_b": bb["world_aabb"],
                        "penetration_px": penetration,
                        "overlap_ratio": min(1.0, ratio),
                        "ancestor_transforms_a": ba["ancestor_transforms"],
                        "ancestor_transforms_b": bb["ancestor_transforms"],
                    }
                )
    return {
        "label_count": n,
        "collision_count": len(collisions),
        "collisions": collisions,
        "boxes": boxes,
    }


def classify_svg_asset(svg_path: Path, root: Optional[ET.Element] = None) -> Dict[str, Any]:
    """Classify an SVG file as 'series' (scientific figure) or 'icon' (reusable symbol)."""
    parsed_root = root
    if parsed_root is None:
        tree = ET.parse(str(svg_path))
        parsed_root = tree.getroot()

    vb = parse_viewbox(parsed_root)
    geom_count = 0
    text_count = 0
    symbol_count = 0
    group_count = 0
    for elem in parsed_root.iter():
        t = local_tag(elem.tag)
        if t in GEOM_TAGS:
            geom_count += 1
        elif t == "text":
            text_count += 1
        elif t == "symbol":
            symbol_count += 1
        elif t == "g":
            group_count += 1

    icon_score = 0
    series_score = 0
    reasons: List[str] = []

    parent_parts = [p.lower() for p in svg_path.parts[:-1]]
    stem = svg_path.stem.lower()

    if any(p in ICON_DIR_HINTS for p in parent_parts):
        icon_score += 5
        reasons.append("icon_directory_hint")
    if any(p in SERIES_DIR_HINTS for p in parent_parts):
        series_score += 5
        reasons.append("series_directory_hint")

    if any(h in stem for h in ICON_NAME_HINTS):
        icon_score += 4
        reasons.append("icon_filename_hint")
    if any(h in stem for h in SERIES_NAME_HINTS):
        series_score += 4
        reasons.append("series_filename_hint")

    max_dim = max(vb["width"], vb["height"])
    aspect = vb["aspect_ratio"]
    if max_dim <= 160.0 and 0.45 <= aspect <= 2.2:
        icon_score += 4
        reasons.append("compact_square_viewbox")
    elif max_dim >= 260.0:
        series_score += 3
        reasons.append("figure_scale_viewbox")

    if text_count >= 2:
        series_score += 4
        reasons.append("multi_text_annotations")
    elif text_count == 0 and geom_count <= 24:
        icon_score += 2
        reasons.append("textless_compact_geometry")

    if geom_count >= 25:
        series_score += 2
        reasons.append("high_primitive_complexity")

    classification = "icon" if icon_score > series_score else "series"
    return {
        "path": str(svg_path),
        "filename": svg_path.name,
        "kind": classification,
        "icon_score": icon_score,
        "series_score": series_score,
        "reasons": reasons,
        "viewBox": vb,
        "stats": {
            "geom_count": geom_count,
            "text_count": text_count,
            "symbol_count": symbol_count,
            "group_count": group_count,
        },
    }
