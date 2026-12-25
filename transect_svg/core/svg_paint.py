import sys; sys.dont_write_bytecode = True
"""SVG paint engine: 148 W3C CSS named colors, CSS/var/hsl resolution,
multiplicative alpha, role-locked marine palettes, and fill != stroke guards.
"""

import math
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# Complete 148 W3C CSS Color Module Level 4 named colors (hex #rrggbb)
W3C_NAMED_COLORS: Dict[str, str] = {
    "aliceblue": "#f0f8ff",
    "antiquewhite": "#faebd7",
    "aqua": "#00ffff",
    "aquamarine": "#7fffd4",
    "azure": "#f0ffff",
    "beige": "#f5f5dc",
    "bisque": "#ffe4c4",
    "black": "#000000",
    "blanchedalmond": "#ffebcd",
    "blue": "#0000ff",
    "blueviolet": "#8a2be2",
    "brown": "#a52a2a",
    "burlywood": "#deb887",
    "cadetblue": "#5f9ea0",
    "chartreuse": "#7fff00",
    "chocolate": "#d2691e",
    "coral": "#ff7f50",
    "cornflowerblue": "#6495ed",
    "cornsilk": "#fff8dc",
    "crimson": "#dc143c",
    "cyan": "#00ffff",
    "darkblue": "#00008b",
    "darkcyan": "#008b8b",
    "darkgoldenrod": "#b8860b",
    "darkgray": "#a9a9a9",
    "darkgreen": "#006400",
    "darkgrey": "#a9a9a9",
    "darkkhaki": "#bdb76b",
    "darkmagenta": "#8b008b",
    "darkolivegreen": "#556b2f",
    "darkorange": "#ff8c00",
    "darkorchid": "#9932cc",
    "darkred": "#8b0000",
    "darksalmon": "#e9967a",
    "darkseagreen": "#8fbc8f",
    "darkslateblue": "#483d8b",
    "darkslategray": "#2f4f4f",
    "darkslategrey": "#2f4f4f",
    "darkturquoise": "#00ced1",
    "darkviolet": "#9400d3",
    "deeppink": "#ff1493",
    "deepskyblue": "#00bfff",
    "dimgray": "#696969",
    "dimgrey": "#696969",
    "dodgerblue": "#1e90ff",
    "firebrick": "#b22222",
    "floralwhite": "#fffaf0",
    "forestgreen": "#228b22",
    "fuchsia": "#ff00ff",
    "gainsboro": "#dcdcdc",
    "ghostwhite": "#f8f8ff",
    "gold": "#ffd700",
    "goldenrod": "#daa520",
    "gray": "#808080",
    "green": "#008000",
    "greenyellow": "#adff2f",
    "grey": "#808080",
    "honeydew": "#f0fff0",
    "hotpink": "#ff69b4",
    "indianred": "#cd5c5c",
    "indigo": "#4b0082",
    "ivory": "#fffff0",
    "khaki": "#f0e68c",
    "lavender": "#e6e6fa",
    "lavenderblush": "#fff0f5",
    "lawngreen": "#7cfc00",
    "lemonchiffon": "#fffacd",
    "lightblue": "#add8e6",
    "lightcoral": "#f08080",
    "lightcyan": "#e0ffff",
    "lightgoldenrodyellow": "#fafad2",
    "lightgray": "#d3d3d3",
    "lightgreen": "#90ee90",
    "lightgrey": "#d3d3d3",
    "lightpink": "#ffb6c1",
    "lightsalmon": "#ffa07a",
    "lightseagreen": "#20b2aa",
    "lightskyblue": "#87cefa",
    "lightslategray": "#778899",
    "lightslategrey": "#778899",
    "lightsteelblue": "#b0c4de",
    "lightyellow": "#ffffe0",
    "lime": "#00ff00",
    "limegreen": "#32cd32",
    "linen": "#faf0e6",
    "magenta": "#ff00ff",
    "maroon": "#800000",
    "mediumaquamarine": "#66cdaa",
    "mediumblue": "#0000cd",
    "mediumorchid": "#ba55d3",
    "mediumpurple": "#9370db",
    "mediumseagreen": "#3cb371",
    "mediumslateblue": "#7b68ee",
    "mediumspringgreen": "#00fa9a",
    "mediumturquoise": "#48d1cc",
    "mediumvioletred": "#c71585",
    "midnightblue": "#191970",
    "mintcream": "#f5fffa",
    "mistyrose": "#ffe4e1",
    "moccasin": "#ffe4b5",
    "navajowhite": "#ffdead",
    "navy": "#000080",
    "oldlace": "#fdf5e6",
    "olive": "#808000",
    "olivedrab": "#6b8e23",
    "orange": "#ffa500",
    "orangered": "#ff4500",
    "orchid": "#da70d6",
    "palegoldenrod": "#eee8aa",
    "palegreen": "#98fb98",
    "paleturquoise": "#afeeee",
    "palevioletred": "#db7093",
    "papayawhip": "#ffefd5",
    "peachpuff": "#ffdab9",
    "peru": "#cd853f",
    "pink": "#ffc0cb",
    "plum": "#dda0dd",
    "powderblue": "#b0e0e6",
    "purple": "#800080",
    "rebeccapurple": "#663399",
    "red": "#ff0000",
    "rosybrown": "#bc8f8f",
    "royalblue": "#4169e1",
    "saddlebrown": "#8b4513",
    "salmon": "#fa8072",
    "sandybrown": "#f4a460",
    "seagreen": "#2e8b57",
    "seashell": "#fff5ee",
    "sienna": "#a0522d",
    "silver": "#c0c0c0",
    "skyblue": "#87ceeb",
    "slateblue": "#6a5acd",
    "slategray": "#708090",
    "slategrey": "#708090",
    "snow": "#fffafa",
    "springgreen": "#00ff7f",
    "steelblue": "#4682b4",
    "tan": "#d2b48c",
    "teal": "#008080",
    "thistle": "#d8bfd8",
    "tomato": "#ff6347",
    "turquoise": "#40e0d0",
    "violet": "#ee82ee",
    "wheat": "#f5deb3",
    "white": "#ffffff",
    "whitesmoke": "#f5f5f5",
    "yellow": "#ffff00",
    "yellowgreen": "#9acd32",
}

DEFAULT_MARINE_PALETTE: Dict[str, str] = {
    "background": "#f7fafc",
    "land_benthic": "#d6c7b2",
    "primary_data": "#0b4f6c",
    "secondary_data": "#1b9aaa",
    "highlight": "#d95d39",
    "stroke_axis": "#1e293b",
    "text": "#0f172a",
    "grid_subtle": "#cbd5e1",
}

DEFAULT_TYPOGRAPHY: Dict[str, Any] = {
    "font_family": "DejaVu Sans, Arial, Helvetica, sans-serif",
    "title_size": 16.0,
    "axis_size": 11.0,
    "label_size": 10.0,
    "min_readable_size": 8.0,
}

DEFAULT_STROKE_WIDTHS: Dict[str, float] = {
    "axis": 1.4,
    "primary": 2.0,
    "secondary": 1.5,
    "grid": 0.75,
}

PRESENTATION_ATTRS: Set[str] = {
    "fill",
    "stroke",
    "fill-opacity",
    "stroke-opacity",
    "opacity",
    "stroke-width",
    "stroke-dasharray",
    "stroke-dashoffset",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "text-anchor",
    "dominant-baseline",
    "letter-spacing",
    "visibility",
    "display",
    "color",
    "stop-color",
    "stop-opacity",
}

PAINT_ELEMENTS: Set[str] = {
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "text",
    "tspan",
    "use",
}

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FUNC_RE = re.compile(r"^([a-zA-Z]+)\((.*)\)$", re.DOTALL)
_NUM_UNIT_RE = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(%|deg|rad|grad|turn)?$")


def local_tag(tag: str) -> str:
    """Return local XML tag name without namespace URI."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def clamp01(val: float) -> float:
    if val < 0.0:
        return 0.0
    if val > 1.0:
        return 1.0
    return val


def clamp255(val: float) -> int:
    iv = int(round(val))
    if iv < 0:
        return 0
    if iv > 255:
        return 255
    return iv


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return "#{:02x}{:02x}{:02x}".format(clamp255(r), clamp255(g), clamp255(b))


def format_opacity(alpha: float) -> str:
    val = clamp01(alpha)
    rounded = round(val, 4)
    text = "{:.4f}".format(rounded).rstrip("0").rstrip(".")
    return text if text else "0"


def combine_alpha(base_alpha: float, factor_alpha: float) -> float:
    """Multiplicative alpha composition clamped to [0.0, 1.0]."""
    return round(clamp01(base_alpha) * clamp01(factor_alpha), 4)


def parse_opacity_value(raw: Optional[str], default: float = 1.0) -> float:
    """Parse an opacity attribute or CSS alpha token into [0.0, 1.0]."""
    if raw is None:
        return default
    s = raw.strip()
    if not s:
        return default
    if s.endswith("%"):
        try:
            return clamp01(float(s[:-1].strip()) / 100.0)
        except ValueError:
            return default
    try:
        return clamp01(float(s))
    except ValueError:
        return default


def resolve_css_vars(
    value: str,
    custom_props: Dict[str, str],
    max_depth: int = 12,
) -> str:
    """Recursively resolve CSS var(--name[, fallback]) expressions safely."""
    current = value.strip()
    for _ in range(max_depth):
        idx = current.find("var(")
        if idx == -1:
            break
        # Find matching closing parenthesis accounting for nested parens
        depth = 0
        end_idx = -1
        for pos in range(idx + 3, len(current)):
            ch = current[pos]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end_idx = pos
                    break
        if end_idx == -1:
            break
        inner = current[idx + 4 : end_idx].strip()
        # Split on top-level comma for optional fallback
        split_at = -1
        pdepth = 0
        for pos, ch in enumerate(inner):
            if ch == "(":
                pdepth += 1
            elif ch == ")":
                pdepth -= 1
            elif ch == "," and pdepth == 0:
                split_at = pos
                break
        if split_at != -1:
            var_name = inner[:split_at].strip()
            fallback = inner[split_at + 1 :].strip()
        else:
            var_name = inner
            fallback = ""
        resolved = custom_props.get(var_name)
        if resolved is not None and resolved.strip():
            replacement = resolved.strip()
        elif fallback:
            replacement = fallback
        else:
            replacement = ""
        current = current[:idx] + replacement + current[end_idx + 1 :]
    return current.strip()


def _parse_angle_degrees(token: str) -> Optional[float]:
    m = _NUM_UNIT_RE.match(token.strip())
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "deg").lower()
    if unit == "deg":
        return val % 360.0
    if unit == "rad":
        return (val * 180.0 / math.pi) % 360.0
    if unit == "grad":
        return (val * 0.9) % 360.0
    if unit == "turn":
        return (val * 360.0) % 360.0
    return None


def _parse_channel_255(token: str) -> Optional[int]:
    m = _NUM_UNIT_RE.match(token.strip())
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "%":
        return clamp255(val * 255.0 / 100.0)
    if unit is None:
        return clamp255(val)
    return None


def _parse_percent_01(token: str) -> Optional[float]:
    m = _NUM_UNIT_RE.match(token.strip())
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "%":
        return clamp01(val / 100.0)
    if unit is None:
        return clamp01(val / 100.0 if val > 1.0 else val)
    return None


def _hsl_to_rgb(h_deg: float, s: float, l_val: float) -> Tuple[int, int, int]:
    """Convert W3C HSL (h in [0, 360), s,l in [0, 1]) to 8-bit RGB."""
    h = (h_deg % 360.0) / 360.0
    s = clamp01(s)
    l_val = clamp01(l_val)
    if s == 0.0:
        v = clamp255(l_val * 255.0)
        return (v, v, v)
    q = l_val * (1.0 + s) if l_val < 0.5 else (l_val + s - l_val * s)
    p = 2.0 * l_val - q

    def hue_to_rgb(t: float) -> float:
        if t < 0.0:
            t += 1.0
        if t > 1.0:
            t -= 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    return (
        clamp255(hue_to_rgb(h + 1.0 / 3.0) * 255.0),
        clamp255(hue_to_rgb(h) * 255.0),
        clamp255(hue_to_rgb(h - 1.0 / 3.0) * 255.0),
    )


def _split_color_args(arg_str: str) -> Tuple[List[str], Optional[str]]:
    """Split CSS Color 3 comma syntax or Color 4 space/slash syntax."""
    s = arg_str.strip()
    alpha_tok: Optional[str] = None
    if "/" in s:
        left, right = s.split("/", 1)
        alpha_tok = right.strip()
        s = left.strip()
    if "," in s:
        parts = [p.strip() for p in s.split(",") if p.strip()]
    else:
        parts = [p.strip() for p in s.split() if p.strip()]
    if alpha_tok is None and len(parts) == 4:
        alpha_tok = parts[3]
        parts = parts[:3]
    return parts, alpha_tok


def parse_color(
    raw: Optional[str],
    custom_props: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Parse any W3C CSS color token into a structured dict.

    Returns dict with keys:
      - kind: 'rgba' | 'none' | 'currentColor' | 'url' | 'invalid'
      - rgb: Optional[Tuple[int, int, int]]
      - hex: Optional[str]
      - alpha: float
      - raw: str
    """
    if raw is None:
        return {"kind": "invalid", "rgb": None, "hex": None, "alpha": 1.0, "raw": ""}
    text = raw.strip()
    if custom_props and "var(" in text:
        text = resolve_css_vars(text, custom_props)
    lower = text.lower().strip()
    if not lower:
        return {"kind": "invalid", "rgb": None, "hex": None, "alpha": 1.0, "raw": text}
    if lower == "none":
        return {"kind": "none", "rgb": None, "hex": None, "alpha": 0.0, "raw": text}
    if lower == "transparent":
        return {"kind": "rgba", "rgb": (0, 0, 0), "hex": "#000000", "alpha": 0.0, "raw": text}
    if lower == "currentcolor":
        return {"kind": "currentColor", "rgb": None, "hex": None, "alpha": 1.0, "raw": text}
    if lower.startswith("url("):
        return {"kind": "url", "rgb": None, "hex": None, "alpha": 1.0, "raw": text}

    # Named W3C color
    if lower in W3C_NAMED_COLORS:
        hx = W3C_NAMED_COLORS[lower]
        r = int(hx[1:3], 16)
        g = int(hx[3:5], 16)
        b = int(hx[5:7], 16)
        return {"kind": "rgba", "rgb": (r, g, b), "hex": hx, "alpha": 1.0, "raw": text}

    # Hex notation (#rgb, #rgba, #rrggbb, #rrggbbaa)
    hm = _HEX_RE.match(lower)
    if hm:
        digits = hm.group(1)
        if len(digits) == 3:
            r = int(digits[0] * 2, 16)
            g = int(digits[1] * 2, 16)
            b = int(digits[2] * 2, 16)
            a = 1.0
        elif len(digits) == 4:
            r = int(digits[0] * 2, 16)
            g = int(digits[1] * 2, 16)
            b = int(digits[2] * 2, 16)
            a = round(int(digits[3] * 2, 16) / 255.0, 4)
        elif len(digits) == 6:
            r = int(digits[0:2], 16)
            g = int(digits[2:4], 16)
            b = int(digits[4:6], 16)
            a = 1.0
        else:
            r = int(digits[0:2], 16)
            g = int(digits[2:4], 16)
            b = int(digits[4:6], 16)
            a = round(int(digits[6:8], 16) / 255.0, 4)
        return {"kind": "rgba", "rgb": (r, g, b), "hex": rgb_to_hex(r, g, b), "alpha": a, "raw": text}

    # Functional notations rgb(), rgba(), hsl(), hsla()
    fm = _FUNC_RE.match(text)
    if fm:
        fname = fm.group(1).lower()
        args_raw = fm.group(2)
        parts, alpha_tok = _split_color_args(args_raw)
        if fname in ("rgb", "rgba") and len(parts) == 3:
            r_opt = _parse_channel_255(parts[0])
            g_opt = _parse_channel_255(parts[1])
            b_opt = _parse_channel_255(parts[2])
            if r_opt is not None and g_opt is not None and b_opt is not None:
                a = parse_opacity_value(alpha_tok, 1.0) if alpha_tok is not None else 1.0
                return {
                    "kind": "rgba",
                    "rgb": (r_opt, g_opt, b_opt),
                    "hex": rgb_to_hex(r_opt, g_opt, b_opt),
                    "alpha": round(a, 4),
                    "raw": text,
                }
        if fname in ("hsl", "hsla") and len(parts) == 3:
            h_opt = _parse_angle_degrees(parts[0])
            s_opt = _parse_percent_01(parts[1])
            l_opt = _parse_percent_01(parts[2])
            if h_opt is not None and s_opt is not None and l_opt is not None:
                r, g, b = _hsl_to_rgb(h_opt, s_opt, l_opt)
                a = parse_opacity_value(alpha_tok, 1.0) if alpha_tok is not None else 1.0
                return {
                    "kind": "rgba",
                    "rgb": (r, g, b),
                    "hex": rgb_to_hex(r, g, b),
                    "alpha": round(a, 4),
                    "raw": text,
                }

    return {"kind": "invalid", "rgb": None, "hex": None, "alpha": 1.0, "raw": text}


def rgb_distance(c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> float:
    """Weighted perceptual RGB distance (redmean approximation)."""
    rmean = 0.5 * (c1[0] + c2[0])
    dr = c1[0] - c2[0]
    dg = c1[1] - c2[1]
    db = c1[2] - c2[2]
    return math.sqrt(
        (2.0 + rmean / 256.0) * dr * dr
        + 4.0 * dg * dg
        + (2.0 + (255.0 - rmean) / 256.0) * db * db
    )


def relative_luminance(rgb: Tuple[int, int, int]) -> float:
    """WCAG 2.1 relative luminance in [0.0, 1.0]."""
    def lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2])


def contrast_ratio(c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> float:
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi = max(l1, l2)
    lo = min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 3)


def rgb_to_hsl(rgb: Tuple[int, int, int]) -> Tuple[float, float, float]:
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    mx = max(r, g, b)
    mn = min(r, g, b)
    l_val = 0.5 * (mx + mn)
    if mx == mn:
        return (0.0, 0.0, l_val)
    d = mx - mn
    s = d / (2.0 - mx - mn) if l_val > 0.5 else d / (mx + mn)
    if mx == r:
        h = ((g - b) / d + (6.0 if g < b else 0.0)) * 60.0
    elif mx == g:
        h = ((b - r) / d + 2.0) * 60.0
    else:
        h = ((r - g) / d + 4.0) * 60.0
    return (h % 360.0, s, l_val)


def parse_inline_style(style_text: str) -> Dict[str, str]:
    """Parse an inline CSS declaration block 'prop: val; ...'."""
    decls: Dict[str, str] = {}
    cleaned = _CSS_COMMENT_RE.sub("", style_text or "")
    for item in cleaned.split(";"):
        part = item.strip()
        if not part or ":" not in part:
            continue
        key, val = part.split(":", 1)
        k = key.strip()
        v = val.strip()
        if v.lower().endswith("!important"):
            v = v[:-10].strip()
        if k:
            decls[k if k.startswith("--") else k.lower()] = v
    return decls


def parse_css_stylesheet(
    css_text: str,
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Parse SVG <style> CSS rules into (root_custom_props, rules_list).

    Each rule dict contains:
      - selector: str
      - specificity: Tuple[int, int, int, int]
      - declarations: Dict[str, str]
    """
    cleaned = _CSS_COMMENT_RE.sub("", css_text or "")
    # Strip @keyframes or @font-face blocks conservatively
    cleaned = re.sub(r"@(?:keyframes|font-face)[^{]*\{(?:[^{}]|\{[^{}]*\})*\}", "", cleaned, flags=re.IGNORECASE)
    # Unwrap simple @media blocks if any
    cleaned = re.sub(r"@media[^{]*\{", "", cleaned, flags=re.IGNORECASE)

    custom_props: Dict[str, str] = {}
    rules: List[Dict[str, Any]] = []
    order = 0
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned):
        sel_group = match.group(1).strip()
        body = match.group(2).strip()
        if not sel_group or sel_group.startswith("@"):
            continue
        decls = parse_inline_style(body)
        if not decls:
            continue
        for raw_sel in sel_group.split(","):
            sel = raw_sel.strip()
            if not sel:
                continue
            if sel in (":root", "svg", "*"):
                for k, v in decls.items():
                    if k.startswith("--"):
                        custom_props[k] = v
            spec = _selector_specificity(sel, order)
            rules.append({"selector": sel, "specificity": spec, "declarations": decls})
            order += 1
    return custom_props, rules


def _selector_specificity(selector: str, order: int) -> Tuple[int, int, int, int]:
    ids = len(re.findall(r"#[A-Za-z_][\w-]*", selector))
    classes = len(re.findall(r"\.[A-Za-z_][\w-]*", selector))
    attrs = len(re.findall(r"\[[^\]]+\]", selector))
    # Count tag tokens
    stripped = re.sub(r"#[A-Za-z_][\w-]*|\.[A-Za-z_][\w-]*|\[[^\]]+\]|:[A-Za-z-]+", "", selector)
    tags = len([tok for tok in re.split(r"[\s>+~]+", stripped.strip()) if tok and tok != "*"])
    return (ids, classes + attrs, tags, order)


def _match_simple_selector(elem: ET.Element, simple_sel: str) -> bool:
    sel = simple_sel.strip()
    if not sel or sel in ("*", ":root"):
        return sel == "*" or local_tag(elem.tag) == "svg"

    # Extract optional attribute selector [k="v"] or [k]
    attr_checks: List[Tuple[str, Optional[str]]] = []
    for am in re.finditer(r"\[([A-Za-z0-9_:-]+)(?:=['\"]?([^'\"\]]+)['\"]?)?\]", sel):
        attr_checks.append((am.group(1), am.group(2)))
    sel_no_attr = re.sub(r"\[[^\]]+\]", "", sel)

    # Extract IDs and classes
    req_ids = re.findall(r"#([A-Za-z_][\w-]*)", sel_no_attr)
    req_classes = re.findall(r"\.([A-Za-z_][\w-]*)", sel_no_attr)
    tag_part = re.sub(r"#[A-Za-z_][\w-]*|\.[A-Za-z_][\w-]*|:[A-Za-z-]+", "", sel_no_attr).strip()

    if tag_part and tag_part != "*" and local_tag(elem.tag) != tag_part:
        return False
    if req_ids:
        elem_id = elem.attrib.get("id", "")
        if any(elem_id != rid for rid in req_ids):
            return False
    if req_classes:
        elem_classes = set(elem.attrib.get("class", "").split())
        if any(rc not in elem_classes for rc in req_classes):
            return False
    for ak, av in attr_checks:
        if ak not in elem.attrib:
            return False
        if av is not None and elem.attrib.get(ak) != av:
            return False
    return True


def selector_matches(elem: ET.Element, ancestors: Sequence[ET.Element], selector: str) -> bool:
    """Match a simple or descendant/child CSS selector against an element."""
    sel = selector.strip()
    if sel == ":root":
        return local_tag(elem.tag) == "svg"
    if ">" in sel:
        parts = [p.strip() for p in sel.split(">") if p.strip()]
        if not parts or not _match_simple_selector(elem, parts[-1]):
            return False
        if len(parts) == 1:
            return True
        if len(ancestors) < len(parts) - 1:
            return False
        for offset, part in enumerate(reversed(parts[:-1]), start=1):
            if not _match_simple_selector(ancestors[-offset], part):
                return False
        return True

    tokens = [t for t in sel.split() if t]
    if not tokens:
        return False
    if not _match_simple_selector(elem, tokens[-1]):
        return False
    if len(tokens) == 1:
        return True
    # Match remaining ancestor tokens right-to-left
    anc_idx = len(ancestors) - 1
    for tok in reversed(tokens[:-1]):
        found = False
        while anc_idx >= 0:
            if _match_simple_selector(ancestors[anc_idx], tok):
                found = True
                anc_idx -= 1
                break
            anc_idx -= 1
        if not found:
            return False
    return True


def strip_styles_and_resolve_paint(
    root: ET.Element,
    extra_custom_props: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Strip all <style> elements, resolve CSS rules, inline style='', var(),
    hsl()/hsla(), and multiplicative alpha into explicit SVG presentation attributes.
    """
    custom_props: Dict[str, str] = {}
    all_rules: List[Dict[str, Any]] = []
    style_blocks_removed = 0
    inline_styles_resolved = 0
    vars_resolved = 0
    hsl_converted = 0
    alpha_multiplications = 0

    # 1. Gather CSS from all <style> tags
    parent_map: Dict[ET.Element, ET.Element] = {}
    for parent in root.iter():
        for child in list(parent):
            parent_map[child] = parent
            if local_tag(child.tag) == "style":
                css_text = "".join(child.itertext())
                cprops, rules = parse_css_stylesheet(css_text)
                custom_props.update(cprops)
                all_rules.extend(rules)
                parent.remove(child)
                style_blocks_removed += 1

    if extra_custom_props:
        custom_props.update(extra_custom_props)

    # Also collect custom properties defined directly in root inline style
    if "style" in root.attrib:
        root_decls = parse_inline_style(root.attrib["style"])
        for k, v in root_decls.items():
            if k.startswith("--"):
                custom_props[k] = v

    # 2. Traverse tree top-down so scoped CSS custom properties inherit
    def walk(elem: ET.Element, ancestors: List[ET.Element], inherited_vars: Dict[str, str]) -> None:
        nonlocal inline_styles_resolved, vars_resolved, hsl_converted, alpha_multiplications
        local_vars = dict(inherited_vars)

        # Collect matching stylesheet rules ordered by specificity
        matched_rules = [r for r in all_rules if selector_matches(elem, ancestors, r["selector"])]
        matched_rules.sort(key=lambda r: r["specificity"])

        css_decls: Dict[str, str] = {}
        for rule in matched_rules:
            for k, v in rule["declarations"].items():
                if k.startswith("--"):
                    local_vars[k] = v
                else:
                    css_decls[k] = v

        inline_decls: Dict[str, str] = {}
        if "style" in elem.attrib:
            inline_decls = parse_inline_style(elem.attrib["style"])
            del elem.attrib["style"]
            inline_styles_resolved += 1
            for k, v in inline_decls.items():
                if k.startswith("--"):
                    local_vars[k] = v

        # Build effective presentation properties:
        # existing XML attr < stylesheet CSS < inline style
        effective: Dict[str, str] = {}
        for attr in PRESENTATION_ATTRS:
            if attr in elem.attrib:
                effective[attr] = elem.attrib[attr]
        for k, v in css_decls.items():
            if k in PRESENTATION_ATTRS:
                effective[k] = v
        for k, v in inline_decls.items():
            if k in PRESENTATION_ATTRS:
                effective[k] = v

        # Resolve var(...) in all effective presentation properties
        for k in list(effective.keys()):
            val = effective[k]
            if "var(" in val:
                effective[k] = resolve_css_vars(val, local_vars)
                vars_resolved += 1

        # Normalize color attributes with multiplicative alpha
        elem_opacity = parse_opacity_value(effective.get("opacity"), 1.0)
        for color_attr, op_attr in (("fill", "fill-opacity"), ("stroke", "stroke-opacity"), ("stop-color", "stop-opacity")):
            if color_attr in effective:
                raw_col = effective[color_attr]
                if "hsl" in raw_col.lower():
                    hsl_converted += 1
                parsed = parse_color(raw_col, local_vars)
                if parsed["kind"] == "rgba" and parsed["hex"] is not None:
                    existing_op = parse_opacity_value(effective.get(op_attr), 1.0)
                    color_alpha = float(parsed["alpha"])
                    combined = combine_alpha(color_alpha, existing_op)
                    if color_alpha < 1.0 and op_attr in effective:
                        alpha_multiplications += 1
                    elif color_alpha < 1.0 and elem_opacity < 1.0:
                        alpha_multiplications += 1
                    effective[color_attr] = parsed["hex"]
                    if combined < 1.0:
                        effective[op_attr] = format_opacity(combined)
                    elif op_attr in effective:
                        del effective[op_attr]
                elif parsed["kind"] == "none":
                    effective[color_attr] = "none"
                    if op_attr in effective:
                        del effective[op_attr]

        # Write back explicit attributes cleanly
        for k, v in effective.items():
            if v:
                elem.attrib[k] = v
        for op_attr in ("fill-opacity", "stroke-opacity", "stop-opacity"):
            if op_attr in elem.attrib and op_attr not in effective:
                del elem.attrib[op_attr]

        next_ancestors = ancestors + [elem]
        for child in list(elem):
            walk(child, next_ancestors, local_vars)

    walk(root, [], custom_props)
    return {
        "style_blocks_removed": style_blocks_removed,
        "inline_styles_resolved": inline_styles_resolved,
        "vars_resolved": vars_resolved,
        "hsl_converted": hsl_converted,
        "alpha_multiplications": alpha_multiplications,
        "custom_properties_found": len(custom_props),
    }


def infer_element_role(
    elem: ET.Element,
    color_rgb: Optional[Tuple[int, int, int]],
    channel: str,
    canvas_area: float = 0.0,
) -> str:
    """Classify an SVG element's semantic marine role for role-locked palette mapping."""
    tag = local_tag(elem.tag)
    explicit = elem.attrib.get("data-role", "").strip().lower()
    if explicit in DEFAULT_MARINE_PALETTE:
        return explicit

    ident = (elem.attrib.get("id", "") + " " + elem.attrib.get("class", "") + " " + elem.attrib.get("data-label", "")).lower()
    if any(tok in ident for tok in ("background", "bg", "canvas", "backdrop", "paper")):
        return "background"
    if any(tok in ident for tok in ("benthic", "seafloor", "bathymetry", "land", "shelf", "trench", "sediment", "seamount")):
        return "land_benthic"
    if any(tok in ident for tok in ("omz", "highlight", "anomaly", "vent", "plume", "alert", "station-focus", "accent")):
        return "highlight"
    if any(tok in ident for tok in ("grid", "graticule", "guide")):
        return "grid_subtle"
    if any(tok in ident for tok in ("axis", "axes", "tick", "frame", "border", "spine")):
        return "stroke_axis"
    if any(tok in ident for tok in ("secondary", "salinity", "thermocline", "halocline", "isopycnal", "contour")):
        return "secondary_data"
    if any(tok in ident for tok in ("primary", "kuroshio", "ctd", "profile", "cast", "transect", "current", "data")):
        return "primary_data"

    if tag in ("text", "tspan"):
        return "text"

    # Large background rect heuristic
    if tag == "rect" and channel == "fill" and canvas_area > 0.0:
        try:
            w = float(re.sub(r"[a-zA-Z%]+$", "", elem.attrib.get("width", "0") or "0"))
            h = float(re.sub(r"[a-zA-Z%]+$", "", elem.attrib.get("height", "0") or "0"))
            if w * h >= 0.72 * canvas_area:
                return "background"
        except ValueError:
            pass

    if channel == "stroke" and tag in ("line", "polyline") and elem.attrib.get("fill", "none").lower() == "none":
        if color_rgb is not None:
            h, s, l_val = rgb_to_hsl(color_rgb)
            if s < 0.18:
                return "grid_subtle" if l_val > 0.65 else "stroke_axis"
            if h < 45.0 or h > 330.0:
                return "highlight"
            return "primary_data" if l_val < 0.48 else "secondary_data"
        return "stroke_axis"

    if color_rgb is not None:
        h, s, l_val = rgb_to_hsl(color_rgb)
        if l_val >= 0.91 and s <= 0.25:
            return "background"
        if l_val <= 0.18 and s <= 0.30:
            return "text" if tag in ("text", "tspan") else "stroke_axis"
        if s <= 0.16:
            if l_val >= 0.70:
                return "grid_subtle"
            if l_val >= 0.45:
                return "land_benthic"
            return "stroke_axis"
        # Chromatic classification by hue
        if 25.0 <= h <= 55.0 and s < 0.55 and l_val >= 0.45:
            return "land_benthic"
        if h < 45.0 or h >= 320.0:
            return "highlight"
        if 160.0 <= h <= 205.0:
            return "secondary_data"
        if 205.0 < h <= 265.0:
            return "primary_data" if l_val <= 0.52 else "secondary_data"
        if 55.0 < h < 160.0:
            return "secondary_data"
        return "highlight"

    return "stroke_axis" if channel == "stroke" else "primary_data"


def _choose_contrasting_stroke_role(
    fill_hex: str,
    palette: Dict[str, str],
) -> Tuple[str, str]:
    """Select a contrasting role color from the locked palette so fill != stroke."""
    fill_parsed = parse_color(fill_hex)
    fill_rgb = fill_parsed["rgb"] or (0, 0, 0)
    candidate_order = ("stroke_axis", "text", "highlight", "primary_data", "background", "secondary_data")
    best_role = "stroke_axis"
    best_hex = palette.get("stroke_axis", DEFAULT_MARINE_PALETTE["stroke_axis"])
    best_dist = -1.0
    for role in candidate_order:
        cand_hex = palette.get(role)
        if not cand_hex:
            continue
        cp = parse_color(cand_hex)
        if cp["kind"] != "rgba" or cp["rgb"] is None:
            continue
        dist = rgb_distance(fill_rgb, cp["rgb"])
        if dist >= 90.0 and cp["hex"] != fill_hex.lower():
            return role, cp["hex"]
        if dist > best_dist and cp["hex"] != fill_hex.lower():
            best_dist = dist
            best_role = role
            best_hex = cp["hex"]
    return best_role, best_hex


def apply_role_locked_palette(
    root: ET.Element,
    palette: Dict[str, str],
    canvas_area: float = 0.0,
    typography: Optional[Dict[str, Any]] = None,
    preserve_exact_palette_colors: bool = True,
) -> Dict[str, Any]:
    """Remap element fills and strokes onto the role-locked palette and strictly
    guarantee fill != stroke whenever both fill and stroke are visible.
    """
    merged_palette = dict(DEFAULT_MARINE_PALETTE)
    merged_palette.update(palette or {})
    palette_hex_set = set()
    for role_val in merged_palette.values():
        p = parse_color(role_val)
        if p["hex"]:
            palette_hex_set.add(p["hex"].lower())

    remapped_count = 0
    fill_stroke_separations: List[Dict[str, Any]] = []
    role_histogram: Dict[str, int] = {}

    for elem in root.iter():
        tag = local_tag(elem.tag)
        if tag not in PAINT_ELEMENTS:
            continue

        # Normalize typography on text elements if requested
        if typography and tag == "text":
            ff = typography.get("font_family")
            if ff:
                elem.attrib["font-family"] = str(ff)

        for channel in ("fill", "stroke"):
            raw = elem.attrib.get(channel)
            if raw is None:
                continue
            parsed = parse_color(raw)
            if parsed["kind"] in ("none", "url", "currentColor", "invalid"):
                continue
            if parsed["alpha"] == 0.0:
                continue
            cur_hex = (parsed["hex"] or "").lower()
            if preserve_exact_palette_colors and cur_hex in palette_hex_set and "data-role" not in elem.attrib:
                # Still count role usage
                role = infer_element_role(elem, parsed["rgb"], channel, canvas_area)
                role_histogram[role] = role_histogram.get(role, 0) + 1
                continue
            role = infer_element_role(elem, parsed["rgb"], channel, canvas_area)
            target_raw = merged_palette.get(role, merged_palette["primary_data"])
            target_parsed = parse_color(target_raw)
            target_hex = target_parsed["hex"] or cur_hex
            if target_hex.lower() != cur_hex:
                elem.attrib[channel] = target_hex
                remapped_count += 1
            role_histogram[role] = role_histogram.get(role, 0) + 1

        # Strict fill != stroke separation guard
        fill_raw = elem.attrib.get("fill")
        stroke_raw = elem.attrib.get("stroke")
        if fill_raw and stroke_raw:
            fp = parse_color(fill_raw)
            sp = parse_color(stroke_raw)
            fill_op = parse_opacity_value(elem.attrib.get("fill-opacity"), 1.0) * fp["alpha"]
            stroke_op = parse_opacity_value(elem.attrib.get("stroke-opacity"), 1.0) * sp["alpha"]
            sw_raw = elem.attrib.get("stroke-width", "1")
            try:
                sw_val = float(re.sub(r"[a-zA-Z%]+$", "", sw_raw.strip()) or "1")
            except ValueError:
                sw_val = 1.0
            if (
                fp["kind"] == "rgba"
                and sp["kind"] == "rgba"
                and fp["rgb"] is not None
                and sp["rgb"] is not None
                and fill_op > 0.0
                and stroke_op > 0.0
                and sw_val > 0.0
            ):
                if fp["hex"] == sp["hex"] or rgb_distance(fp["rgb"], sp["rgb"]) < 24.0:
                    sep_role, sep_hex = _choose_contrasting_stroke_role(fp["hex"], merged_palette)
                    old_stroke = sp["hex"]
                    elem.attrib["stroke"] = sep_hex
                    fill_stroke_separations.append(
                        {
                            "element_tag": tag,
                            "element_id": elem.attrib.get("id", ""),
                            "fill": fp["hex"],
                            "old_stroke": old_stroke,
                            "new_stroke": sep_hex,
                            "separated_role": sep_role,
                        }
                    )

    return {
        "remapped_count": remapped_count,
        "fill_stroke_separations": fill_stroke_separations,
        "role_histogram": role_histogram,
    }


def audit_paint_hygiene(root: ET.Element) -> Dict[str, Any]:
    """Audit an SVG tree for remaining <style>, var(), hsl(), and fill == stroke collisions."""
    remaining_style_tags = 0
    remaining_inline_styles = 0
    remaining_css_vars = 0
    remaining_hsl = 0
    fill_stroke_collisions: List[Dict[str, Any]] = []
    stroke_widths: Set[str] = set()
    min_font_size: Optional[float] = None

    for elem in root.iter():
        tag = local_tag(elem.tag)
        if tag == "style":
            remaining_style_tags += 1
        if "style" in elem.attrib:
            remaining_inline_styles += 1
        for k, v in elem.attrib.items():
            if "var(" in v:
                remaining_css_vars += 1
            if "hsl(" in v.lower() or "hsla(" in v.lower():
                remaining_hsl += 1
        if "stroke-width" in elem.attrib:
            stroke_widths.add(elem.attrib["stroke-width"].strip())
        if tag in ("text", "tspan") and "font-size" in elem.attrib:
            try:
                fs = float(re.sub(r"[a-zA-Z%]+$", "", elem.attrib["font-size"].strip()))
                if min_font_size is None or fs < min_font_size:
                    min_font_size = fs
            except ValueError:
                pass
        if tag in PAINT_ELEMENTS:
            fp = parse_color(elem.attrib.get("fill"))
            sp = parse_color(elem.attrib.get("stroke"))
            if (
                fp["kind"] == "rgba"
                and sp["kind"] == "rgba"
                and fp["alpha"] > 0.0
                and sp["alpha"] > 0.0
                and fp["hex"] == sp["hex"]
            ):
                sw_raw = elem.attrib.get("stroke-width", "1")
                try:
                    sw_val = float(re.sub(r"[a-zA-Z%]+$", "", sw_raw.strip()) or "1")
                except ValueError:
                    sw_val = 1.0
                if sw_val > 0.0:
                    fill_stroke_collisions.append(
                        {
                            "element_tag": tag,
                            "element_id": elem.attrib.get("id", ""),
                            "color": fp["hex"],
                        }
                    )

    return {
        "remaining_style_tags": remaining_style_tags,
        "remaining_inline_styles": remaining_inline_styles,
        "remaining_css_vars": remaining_css_vars,
        "remaining_hsl": remaining_hsl,
        "fill_stroke_collisions": fill_stroke_collisions,
        "distinct_stroke_widths": sorted(stroke_widths),
        "min_font_size": min_font_size,
        "clean": (
            remaining_style_tags == 0
            and remaining_inline_styles == 0
            and remaining_css_vars == 0
            and remaining_hsl == 0
            and len(fill_stroke_collisions) == 0
        ),
    }
