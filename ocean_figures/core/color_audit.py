import sys; sys.dont_write_bytecode = True
"""Colorblind-safe palettes, WCAG 2.1 luminance contrast, monochrome & CVD auditing."""

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

RGB = Tuple[int, int, int]

# Default Okabe-Ito qualitative palette ordered for high WCAG 2.1 contrast (>= 3.0 on white)
# and strong color-vision deficiency (CVD) separation.
OKABE_ITO_ACCESSIBLE: List[str] = [
    "#0072B2",  # Blue (WCAG 5.19, L* 46.0)
    "#D55E00",  # Vermillion (WCAG 3.87, L* 54.2)
    "#1A1A1A",  # Abyssal Black (WCAG 17.40, L* 9.3)
    "#009E73",  # Bluish Green (WCAG 3.42, L* 57.7)
    "#CC79A7",  # Reddish Purple (WCAG 3.06, L* 61.0)
    "#B87D00",  # Accessible Deep Amber (WCAG 3.52, L* 56.9)
    "#2B7BBA",  # Pelagic Sky Blue (WCAG 4.62, L* 49.4)
]

# Full classic Okabe-Ito reference set (note: yellow/sky/orange require dark stroke or dark bg).
OKABE_ITO_CLASSIC: List[str] = [
    "#0072B2",
    "#D55E00",
    "#009E73",
    "#CC79A7",
    "#E69F00",
    "#56B4E9",
    "#1A1A1A",
    "#F0E442",
]

VIRIDIS_SEQ: List[str] = [
    "#440154",
    "#414487",
    "#2A788E",
    "#22A884",
    "#5EC962",
    "#B5DE2B",
]

CIVIDIS_SEQ: List[str] = [
    "#00204D",
    "#2C4470",
    "#576A87",
    "#7F7C75",
    "#A69A6C",
    "#D3C060",
]

DIVERGING_OCEAN: List[str] = [
    "#004C7A",
    "#0072B2",
    "#5698C4",
    "#7A7A7A",
    "#D97B48",
    "#D55E00",
    "#8C2D04",
]

PALETTES: Dict[str, List[str]] = {
    "okabe_ito": list(OKABE_ITO_ACCESSIBLE),
    "okabe_ito_classic": list(OKABE_ITO_CLASSIC),
    "viridis": list(VIRIDIS_SEQ),
    "cividis": list(CIVIDIS_SEQ),
    "diverging_ocean": list(DIVERGING_OCEAN),
}

REDUNDANT_MARKERS: List[str] = ["o", "s", "^", "D", "v", "P", "X", "*"]
REDUNDANT_LINESTYLES: List[str] = ["-", "--", "-.", ":", "-", "--"]
REDUNDANT_HATCHES: List[str] = ["", "///", "...", "\\\\\\", "xxx", "+++", "---"]

NAMED_COLORS: Dict[str, str] = {
    "black": "#000000",
    "white": "#FFFFFF",
    "red": "#FF0000",
    "green": "#008000",
    "lime": "#00FF00",
    "blue": "#0000FF",
    "gray": "#808080",
    "grey": "#808080",
    "navy": "#000080",
    "teal": "#008080",
    "orange": "#FFA500",
    "purple": "#800080",
    "yellow": "#FFFF00",
    "cyan": "#00FFFF",
    "magenta": "#FF00FF",
}

# Vienot (1999) / Machado (2009) severe dichromacy simulation matrices in linear sRGB.
CVD_MATRICES: Dict[str, Tuple[Tuple[float, float, float], ...]] = {
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
    "tritanopia": (
        (1.255528, -0.076749, -0.178779),
        (-0.078411, 0.930809, 0.147602),
        (0.004733, 0.691367, 0.303900),
    ),
}

_RGB_RE = re.compile(r"^rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$", re.IGNORECASE)
_RGB_PCT_RE = re.compile(r"^rgb\(\s*([\d.]+)%\s*,\s*([\d.]+)%\s*,\s*([\d.]+)%\s*\)$", re.IGNORECASE)


def parse_color(color: Union[str, RGB]) -> RGB:
    """Parse hex (#RRGGBB / #RGB), rgb(...), or standard color name into (R, G, B)."""
    if isinstance(color, tuple) and len(color) == 3:
        return (int(color[0]), int(color[1]), int(color[2]))
    text = str(color).strip().lower()
    if text in NAMED_COLORS:
        text = NAMED_COLORS[text].lower()
    if text.startswith("#"):
        hex_part = text[1:]
        if len(hex_part) == 3:
            hex_part = "".join(ch * 2 for ch in hex_part)
        if len(hex_part) == 8:
            hex_part = hex_part[:6]
        if len(hex_part) == 6:
            return (int(hex_part[0:2], 16), int(hex_part[2:4], 16), int(hex_part[4:6], 16))
    m_rgb = _RGB_RE.match(text)
    if m_rgb:
        return (int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3)))
    m_pct = _RGB_PCT_RE.match(text)
    if m_pct:
        return (
            int(round(float(m_pct.group(1)) * 2.55)),
            int(round(float(m_pct.group(2)) * 2.55)),
            int(round(float(m_pct.group(3)) * 2.55)),
        )
    raise ValueError("Unsupported color format: {!r}".format(color))


def rgb_to_hex(rgb: RGB) -> str:
    """Convert an (R, G, B) tuple to uppercase #RRGGBB hex."""
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


def srgb_channel_to_linear(channel: int) -> float:
    """Convert 8-bit sRGB channel [0, 255] to linear light [0.0, 1.0]."""
    c = max(0.0, min(1.0, channel / 255.0))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb_channel(linear: float) -> int:
    """Convert linear light [0.0, 1.0] to 8-bit sRGB channel [0, 255]."""
    c = max(0.0, min(1.0, linear))
    if c <= 0.0031308:
        s = 12.92 * c
    else:
        s = 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return int(round(max(0.0, min(1.0, s)) * 255.0))


def relative_luminance(color: Union[str, RGB]) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0]."""
    r, g, b = parse_color(color)
    rl = srgb_channel_to_linear(r)
    gl = srgb_channel_to_linear(g)
    bl = srgb_channel_to_linear(b)
    return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl


def wcag_contrast_ratio(c1: Union[str, RGB], c2: Union[str, RGB]) -> float:
    """Compute WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi = max(l1, l2)
    lo = min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def rgb_to_lab(color: Union[str, RGB]) -> Tuple[float, float, float]:
    """Convert sRGB color to CIE L*a*b* (D65 illuminant)."""
    r, g, b = parse_color(color)
    rl = srgb_channel_to_linear(r)
    gl = srgb_channel_to_linear(g)
    bl = srgb_channel_to_linear(b)

    x = (0.4124564 * rl + 0.3575761 * gl + 0.1804375 * bl) / 0.95047
    y = (0.2126729 * rl + 0.7151522 * gl + 0.0721750 * bl) / 1.00000
    z = (0.0193339 * rl + 0.1191920 * gl + 0.9503041 * bl) / 1.08883

    def _f(t: float) -> float:
        if t > 0.008856:
            return t ** (1.0 / 3.0)
        return 7.787 * t + (16.0 / 116.0)

    fx = _f(x)
    fy = _f(y)
    fz = _f(z)
    l_star = 116.0 * fy - 16.0
    a_star = 500.0 * (fx - fy)
    b_star = 200.0 * (fy - fz)
    return (l_star, a_star, b_star)


def delta_e_lab(c1: Union[str, RGB], c2: Union[str, RGB]) -> float:
    """Compute perceptual CIE76 Euclidean distance in L*a*b*."""
    l1, a1, b1 = rgb_to_lab(c1)
    l2, a2, b2 = rgb_to_lab(c2)
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


def chroma_delta_lab(c1: Union[str, RGB], c2: Union[str, RGB]) -> float:
    """Compute chromatic-only (a*, b*) distance ignoring lightness L*."""
    _, a1, b1 = rgb_to_lab(c1)
    _, a2, b2 = rgb_to_lab(c2)
    return math.sqrt((a1 - a2) ** 2 + (b1 - b2) ** 2)


def simulate_cvd(color: Union[str, RGB], deficiency: str) -> RGB:
    """Simulate protanopia, deuteranopia, or tritanopia in linear sRGB space."""
    mode = deficiency.strip().lower()
    if mode not in CVD_MATRICES:
        raise ValueError("Unknown CVD deficiency: {!r}".format(deficiency))
    r, g, b = parse_color(color)
    rl = srgb_channel_to_linear(r)
    gl = srgb_channel_to_linear(g)
    bl = srgb_channel_to_linear(b)
    mat = CVD_MATRICES[mode]
    out_r = linear_to_srgb_channel(mat[0][0] * rl + mat[0][1] * gl + mat[0][2] * bl)
    out_g = linear_to_srgb_channel(mat[1][0] * rl + mat[1][1] * gl + mat[1][2] * bl)
    out_b = linear_to_srgb_channel(mat[2][0] * rl + mat[2][1] * gl + mat[2][2] * bl)
    return (out_r, out_g, out_b)


def get_palette(name: str = "okabe_ito", n: Optional[int] = None) -> List[str]:
    """Return a named built-in colorblind-safe palette."""
    key = name.strip().lower()
    if key not in PALETTES:
        raise ValueError("Unknown palette {!r}; valid options: {}".format(name, sorted(PALETTES.keys())))
    base = list(PALETTES[key])
    if n is None:
        return base
    if n <= len(base):
        return base[:n]
    out: List[str] = []
    for idx in range(n):
        out.append(base[idx % len(base)])
    return out


def get_series_styles(
    n_series: int,
    palette_name: str = "okabe_ito",
    custom_colors: Optional[Sequence[str]] = None,
) -> List[Dict[str, str]]:
    """Return paired color + redundant marker, linestyle, and hatch per series."""
    if custom_colors:
        colors = [rgb_to_hex(parse_color(c)) for c in custom_colors]
    else:
        colors = get_palette(palette_name, n=max(1, n_series))
    styles: List[Dict[str, str]] = []
    for idx in range(max(1, n_series)):
        styles.append({
            "color": colors[idx % len(colors)],
            "marker": REDUNDANT_MARKERS[idx % len(REDUNDANT_MARKERS)],
            "linestyle": REDUNDANT_LINESTYLES[idx % len(REDUNDANT_LINESTYLES)],
            "hatch": REDUNDANT_HATCHES[idx % len(REDUNDANT_HATCHES)],
        })
    return styles


def audit_palette(
    series_colors: Sequence[str],
    background: str = "#FFFFFF",
    text_colors: Sequence[str] = ("#1A1A1A",),
    large_text_colors: Sequence[str] = (),
    redundant_encoding: bool = False,
    min_graphic_contrast: float = 3.0,
    min_text_contrast: float = 4.5,
    min_large_text_contrast: float = 3.0,
    min_cvd_delta_e: float = 14.0,
    min_mono_delta_l: float = 5.0,
) -> Dict[str, Any]:
    """Audit series and text colors for WCAG 2.1, CVD, and monochrome print safety."""
    bg_rgb = parse_color(background)
    bg_hex = rgb_to_hex(bg_rgb)
    norm_series = [rgb_to_hex(parse_color(c)) for c in series_colors]

    violations: List[str] = []
    warnings: List[str] = []

    # 1. Text vs background WCAG 2.1 contrast
    text_ratios: Dict[str, float] = {}
    for tc in text_colors:
        tc_hex = rgb_to_hex(parse_color(tc))
        ratio = round(wcag_contrast_ratio(tc_hex, bg_hex), 2)
        text_ratios[tc_hex] = ratio
        if ratio < min_text_contrast:
            violations.append(
                "Text color {} vs background {} contrast {:.2f} < {:.1f} (WCAG AA normal text)".format(
                    tc_hex, bg_hex, ratio, min_text_contrast
                )
            )

    for ltc in large_text_colors:
        ltc_hex = rgb_to_hex(parse_color(ltc))
        ratio = round(wcag_contrast_ratio(ltc_hex, bg_hex), 2)
        text_ratios[ltc_hex] = ratio
        if ratio < min_large_text_contrast:
            violations.append(
                "Large text color {} vs background {} contrast {:.2f} < {:.1f} (WCAG AA large text)".format(
                    ltc_hex, bg_hex, ratio, min_large_text_contrast
                )
            )

    # 2. Graphical series vs background WCAG 2.1 contrast
    graphic_ratios: Dict[str, float] = {}
    for sc in norm_series:
        ratio = round(wcag_contrast_ratio(sc, bg_hex), 2)
        graphic_ratios[sc] = ratio
        if ratio < min_graphic_contrast:
            violations.append(
                "Series color {} vs background {} contrast {:.2f} < {:.1f} (WCAG non-text graphics)".format(
                    sc, bg_hex, ratio, min_graphic_contrast
                )
            )

    # 3. Pairwise CVD (deuteranopia, protanopia, tritanopia) and monochrome L* separation
    pair_checks: List[Dict[str, Any]] = []
    min_cvd_found: Optional[float] = None
    min_mono_found: Optional[float] = None

    for i in range(len(norm_series)):
        for j in range(i + 1, len(norm_series)):
            c1 = norm_series[i]
            c2 = norm_series[j]
            if c1 == c2:
                violations.append("Duplicate series color {} at indices {} and {}".format(c1, i, j))
                continue

            lab1 = rgb_to_lab(c1)
            lab2 = rgb_to_lab(c2)
            mono_dl = round(abs(lab1[0] - lab2[0]), 2)
            if min_mono_found is None or mono_dl < min_mono_found:
                min_mono_found = mono_dl

            cvd_scores: Dict[str, float] = {}
            cvd_chroma: Dict[str, float] = {}
            for mode in ("deuteranopia", "protanopia", "tritanopia"):
                s1 = simulate_cvd(c1, mode)
                s2 = simulate_cvd(c2, mode)
                de = round(delta_e_lab(s1, s2), 2)
                ch = round(chroma_delta_lab(s1, s2), 2)
                cvd_scores[mode] = de
                cvd_chroma[mode] = ch
                if min_cvd_found is None or de < min_cvd_found:
                    min_cvd_found = de
                if de < min_cvd_delta_e:
                    violations.append(
                        "CVD {} collision between {} and {} (Delta-E {:.1f} < {:.1f})".format(
                            mode, c1, c2, de, min_cvd_delta_e
                        )
                    )

            # Explicit red-green opposition collapse check (catches #FF0000 vs #00FF00 even when L* differs)
            is_red_green_pair = (lab1[1] > 25.0 and lab2[1] < -25.0) or (lab2[1] > 25.0 and lab1[1] < -25.0)
            if is_red_green_pair and cvd_chroma["deuteranopia"] < 15.0:
                violations.append(
                    "Unsafe red-green CVD chromatic collapse between {} and {} (deuteranopia chroma Delta {:.1f} < 15.0)".format(
                        c1, c2, cvd_chroma["deuteranopia"]
                    )
                )

            if mono_dl < min_mono_delta_l:
                if redundant_encoding:
                    warnings.append(
                        "Monochrome lightness gap between {} and {} is {:.1f} L* (< {:.1f}); mitigated by redundant markers/linestyles/hatches.".format(
                            c1, c2, mono_dl, min_mono_delta_l
                        )
                    )
                else:
                    violations.append(
                        "Monochrome grayscale collision between {} and {} (Delta-L* {:.1f} < {:.1f}) without redundant encoding".format(
                            c1, c2, mono_dl, min_mono_delta_l
                        )
                    )

            pair_checks.append({
                "pair": [c1, c2],
                "monochrome_delta_l": mono_dl,
                "cvd_delta_e": cvd_scores,
                "cvd_chroma_delta": cvd_chroma,
                "red_green_opposition": is_red_green_pair,
            })

    return {
        "passed": len(violations) == 0,
        "background": bg_hex,
        "series_colors": norm_series,
        "redundant_encoding": bool(redundant_encoding),
        "text_contrast_ratios": text_ratios,
        "graphic_contrast_ratios": graphic_ratios,
        "min_text_contrast": min(text_ratios.values()) if text_ratios else None,
        "min_graphic_contrast": min(graphic_ratios.values()) if graphic_ratios else None,
        "min_cvd_delta_e": min_cvd_found,
        "min_monochrome_delta_l": min_mono_found,
        "pair_checks": pair_checks,
        "violations": violations,
        "warnings": warnings,
        "recommended_palette": "okabe_ito",
    }
