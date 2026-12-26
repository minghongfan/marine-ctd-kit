import sys; sys.dont_write_bytecode = True
"""Visual audit, pixel guard, grid/crop/composite, WCAG contrast, and label attestation."""

import io
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from core.contract import atomic_write_bytes, atomic_write_json, ensure_safe_path
from core.prompt_engine import ASCII_DEGRADE_MAP, extract_qualifiers

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
    HAS_PIL = True
except ImportError:
    Image = None  # type: ignore
    ImageChops = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFilter = None  # type: ignore
    ImageFont = None  # type: ignore
    HAS_PIL = False

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore
    HAS_NUMPY = False


GRID_CORR_THRESHOLD = 0.88
COLOR_COS_THRESHOLD = 0.92
CATASTROPHIC_GRID_CORR_MIN = 0.65
STRUCTURAL_CHANGED_RATIO_MIN = 0.08
CHANGED_PIXEL_DIFF_THRESHOLD = 25
NON_WHITE_RGB_THRESHOLD = 240
ASPECT_TOLERANCE_PCT = 5.0
MIN_WCAG_CONTRAST = 3.0

SCENARIO_PIXEL_GUARD_THRESHOLDS: Dict[str, Tuple[float, float]] = {
    "glossary_translate": (0.78, 0.85),
    "long_title_and_delete": (0.84, 0.90),
    "targeted_typo": (0.88, 0.92),
    "formula_fix": (0.88, 0.92),
}

_CJK_IDEOGRAPH_CLASS = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
_RE_CJK_ADJ_SPACE_AFTER = re.compile(r"(?<=" + _CJK_IDEOGRAPH_CLASS + r")\s+")
_RE_CJK_ADJ_SPACE_BEFORE = re.compile(r"\s+(?=" + _CJK_IDEOGRAPH_CLASS + r")")
_RE_CJK_PUNCT_SPACE = re.compile(r"(?<=" + _CJK_IDEOGRAPH_CLASS + r")([:,()])\s+")
_RE_SPACE_BEFORE_CJK_PAREN = re.compile(r"\s+\((?=" + _CJK_IDEOGRAPH_CLASS + r")")


def get_pixel_guard_thresholds(scenario: str = "targeted_typo") -> Tuple[float, float]:
    """Return scenario-adaptive (grid_corr_min, color_cos_min) thresholds."""
    key = str(scenario or "targeted_typo").strip().lower()
    return SCENARIO_PIXEL_GUARD_THRESHOLDS.get(key, (GRID_CORR_THRESHOLD, COLOR_COS_THRESHOLD))


class MissingDependencyError(RuntimeError):
    """Raised when Pillow is required for a raster operation but not installed."""


def require_pil(operation: str) -> None:
    """Raise a structured error when Pillow is unavailable."""
    if not HAS_PIL:
        raise MissingDependencyError(
            "MISSING_DEPENDENCY: Pillow (PIL) is required for '{}'. Install pillow or use SVG/text-only mode.".format(
                operation
            )
        )


def normalize_label_text(text: str) -> str:
    """Normalize whitespace and fold ONLY permitted scientific symbols, benign punctuation, and CJK line wraps.

    Strictly preserves subscripts and superscripts so CO\u2082 != CO2, CaCO\u2083 != CaCO3, and HCO\u2083\u207b != HCO3-.
    """
    s = str(text)
    # 1. micro sign (U+00B5) == Greek small letter mu (U+03BC)
    s = s.replace("\u00b5", "\u03bc")
    # 2. degree Celsius (U+2103) == degree sign + C (U+00B0 + C)
    s = s.replace("\u2103", "\u00b0C")
    # 3. mathematical minus sign (U+2212) == ASCII hyphen-minus (U+002D)
    s = s.replace("\u2212", "-")
    # 4. benign full-width punctuation -> half-width ASCII
    s = s.replace("\uff1a", ":")
    s = s.replace("\uff08", "(")
    s = s.replace("\uff09", ")")
    s = s.replace("\uff0c", ",")
    # Collapse all whitespace / line breaks into single spaces
    s = " ".join(s.split())
    # 5. Fold CJK character line-break spacing (leaves pure-English spacing untouched)
    s = _RE_CJK_ADJ_SPACE_AFTER.sub("", s)
    s = _RE_CJK_ADJ_SPACE_BEFORE.sub("", s)
    s = _RE_CJK_PUNCT_SPACE.sub(r"\1", s)
    s = _RE_SPACE_BEFORE_CJK_PAREN.sub("(", s)
    return s


def _degrade_sub_sup(text: str) -> str:
    """Fold Unicode sub/superscripts to ASCII solely for diagnosing degradation."""
    return "".join(ASCII_DEGRADE_MAP.get(ch, ch) for ch in text)


def parse_attestation_observations(raw_attest: Any) -> Dict[str, Dict[str, Any]]:
    """Parse BOTH dict and list observation shapes into a uniform tag map."""
    obs_map: Dict[str, Dict[str, Any]] = {}
    if raw_attest is None:
        return obs_map

    def _record(tag: str, val: Any) -> None:
        t = str(tag).strip()
        if not t:
            return
        if isinstance(val, dict):
            obs_text: Optional[str] = None
            for k in ("observed", "observed_text", "text", "value", "reading", "actual"):
                if k in val and val[k] is not None:
                    obs_text = str(val[k])
                    break
            erased_flag: Optional[bool] = None
            if "erased" in val:
                erased_flag = bool(val["erased"])
            elif "deleted" in val:
                erased_flag = bool(val["deleted"])
            obs_map[t] = {
                "present": True,
                "observed": obs_text,
                "erased": erased_flag,
                "raw": val,
            }
        elif isinstance(val, bool):
            obs_map[t] = {
                "present": True,
                "observed": "" if val else None,
                "erased": val,
                "raw": val,
            }
        elif val is None:
            obs_map[t] = {
                "present": True,
                "observed": "",
                "erased": None,
                "raw": None,
            }
        else:
            obs_map[t] = {
                "present": True,
                "observed": str(val),
                "erased": None,
                "raw": val,
            }

    if isinstance(raw_attest, list):
        for idx, item in enumerate(raw_attest, start=1):
            if isinstance(item, dict):
                tag = None
                for tk in ("tag", "id", "label_id", "key", "name"):
                    if tk in item and str(item[tk]).strip():
                        tag = str(item[tk]).strip()
                        break
                if tag is None:
                    tag = "L{}".format(idx)
                _record(tag, item)
            else:
                _record("L{}".format(idx), item)
        return obs_map

    if isinstance(raw_attest, dict):
        container = None
        for ck in ("labels", "observations", "readings", "items"):
            if ck in raw_attest and isinstance(raw_attest[ck], (dict, list)):
                container = raw_attest[ck]
                break
        if container is not None:
            return parse_attestation_observations(container)

        reserved = {"case_id", "scenario", "target_language", "notes", "warnings", "meta", "round"}
        for key, val in raw_attest.items():
            if key in reserved:
                continue
            _record(str(key), val)

    return obs_map


def extract_svg_text_nodes(svg_path: Path) -> List[str]:
    """Extract visible text strings from SVG <text> and <tspan> nodes using pure stdlib."""
    raw = svg_path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    collected: List[str] = []
    for elem in root.iter():
        tag_name = elem.tag.split("}")[-1].lower()
        if tag_name == "text":
            joined = "".join(elem.itertext()).strip()
            if joined:
                collected.append(" ".join(joined.split()))
    return collected


def verify_labels_against_plan(
    plan: Dict[str, Any],
    raw_attest: Any = None,
    svg_texts: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Verify every planned label against attestation observations or SVG text nodes."""
    scenario = str(plan.get("scenario", "targeted_typo"))
    target_lang = str(plan.get("target_language", "en"))
    planned_labels: List[Dict[str, Any]] = list(plan.get("labels", []))
    obs_map = parse_attestation_observations(raw_attest)
    norm_svg_pool = [normalize_label_text(t) for t in (svg_texts or [])]

    results: List[Dict[str, Any]] = []
    verified_count = 0

    for idx, spec in enumerate(planned_labels, start=1):
        tag = str(spec.get("tag", "L{}".format(idx)))
        action = str(spec.get("action", "replace"))
        before = str(spec.get("before", ""))
        expected_raw = str(spec.get("expected_text", spec.get("after", "")))
        is_delete = (action == "delete") or bool(spec.get("must_erase", False)) or (expected_raw == "" and action == "delete")

        entry = obs_map.get(tag)
        observed_raw: Optional[str] = None
        erased_flag: Optional[bool] = None

        if entry is not None:
            observed_raw = entry.get("observed")
            erased_flag = entry.get("erased")
        elif svg_texts is not None:
            # Direct native SVG verification fallback when no external attestation JSON was supplied
            if is_delete:
                norm_before = normalize_label_text(before)
                still_present = bool(norm_before) and any(norm_before in t for t in norm_svg_pool)
                erased_flag = not still_present
                observed_raw = before if still_present else ""
            else:
                norm_exp = normalize_label_text(expected_raw)
                matched = None
                for orig_t, norm_t in zip(svg_texts, norm_svg_pool):
                    if norm_t == norm_exp:
                        matched = orig_t
                        break
                observed_raw = matched if matched is not None else ""

        passed = False
        reason = "OK"

        if is_delete:
            obs_clean = "" if observed_raw is None else str(observed_raw).strip()
            if obs_clean == "" and (erased_flag is True or (entry is not None and observed_raw is not None) or svg_texts is not None):
                passed = True
                reason = "ERASED_CLEAN"
            elif entry is None and svg_texts is None:
                passed = False
                reason = "MISSING_OBSERVATION"
            else:
                passed = False
                reason = "DELETION_GHOST_DETECTED"
        else:
            if entry is None and svg_texts is None:
                passed = False
                reason = "MISSING_OBSERVATION"
            else:
                norm_expected = normalize_label_text(expected_raw)
                norm_observed = normalize_label_text(observed_raw or "")
                if norm_observed == norm_expected:
                    passed = True
                    reason = "EXACT_FOLDED_MATCH"
                elif _degrade_sub_sup(norm_observed) == _degrade_sub_sup(norm_expected) and norm_observed != norm_expected:
                    passed = False
                    reason = "SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION"
                else:
                    # Diagnose qualifier drop ONLY for long_title_and_delete (never false-fail EN->ZH glossary)
                    if scenario == "long_title_and_delete":
                        exp_quals = extract_qualifiers(norm_expected)
                        missing_q = [q for q in exp_quals if normalize_label_text(q) not in norm_observed]
                        if missing_q:
                            reason = "QUALIFIER_DROPPED: " + ", ".join(missing_q)
                        else:
                            reason = "TEXT_MISMATCH"
                    else:
                        reason = "TEXT_MISMATCH"
                    passed = False

        if passed:
            verified_count += 1

        results.append(
            {
                "id": tag,
                "tag": tag,
                "action": action,
                "before": before,
                "expected": "" if is_delete else expected_raw,
                "observed": "" if observed_raw is None else str(observed_raw),
                "erased": erased_flag if is_delete else None,
                "match": passed,
                "passed": passed,
                "reason": reason,
            }
        )

    total = len(results)
    all_verified = (verified_count == total)
    return {
        "scenario": scenario,
        "target_language": target_lang,
        "total_labels": total,
        "verified_count": verified_count,
        "all_verified": all_verified,
        "labels": results,
    }


# ---------------- WCAG 2.1 Luminance & Contrast ----------------

def parse_hex_color(color_str: str) -> Tuple[int, int, int]:
    """Parse '#RRGGBB' or '#RGB' into an (R, G, B) tuple."""
    s = str(color_str or "").strip()
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return (11, 31, 58)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def rgb_to_hex(rgb: Tuple[int, int, int]) -> str:
    """Format an (R, G, B) tuple as '#RRGGBB'."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


def _linearize_channel(val_8bit: int) -> float:
    c = max(0, min(255, int(val_8bit))) / 255.0
    if c <= 0.03928:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: Tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 relative luminance for sRGB."""
    r, g, b = rgb
    return 0.2126 * _linearize_channel(r) + 0.7152 * _linearize_channel(g) + 0.0722 * _linearize_channel(b)


def wcag_contrast_ratio(rgb1: Tuple[int, int, int], rgb2: Tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def choose_wcag_color(
    requested_hex: str,
    bg_rgb: Tuple[int, int, int],
    min_contrast: float = MIN_WCAG_CONTRAST,
    fallback_colors: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Ensure selected text color satisfies WCAG contrast >= max(3.0, min_contrast)."""
    threshold = max(MIN_WCAG_CONTRAST, float(min_contrast))
    req_rgb = parse_hex_color(requested_hex)
    req_ratio = wcag_contrast_ratio(req_rgb, bg_rgb)
    if req_ratio >= threshold:
        return {
            "rgb": req_rgb,
            "hex": rgb_to_hex(req_rgb),
            "contrast_ratio": round(req_ratio, 3),
            "threshold": threshold,
            "auto_adjusted": False,
            "requested_hex": rgb_to_hex(req_rgb),
            "requested_contrast": round(req_ratio, 3),
        }

    candidates = list(fallback_colors or []) + ["#0B1F3A", "#000000", "#FFFFFF", "#F8FAFC"]
    best_rgb = req_rgb
    best_ratio = req_ratio
    for cand in candidates:
        c_rgb = parse_hex_color(cand)
        c_ratio = wcag_contrast_ratio(c_rgb, bg_rgb)
        if c_ratio > best_ratio:
            best_ratio = c_ratio
            best_rgb = c_rgb

    return {
        "rgb": best_rgb,
        "hex": rgb_to_hex(best_rgb),
        "contrast_ratio": round(best_ratio, 3),
        "threshold": threshold,
        "auto_adjusted": True,
        "requested_hex": rgb_to_hex(req_rgb),
        "requested_contrast": round(req_ratio, 3),
    }


# ---------------- Raster Helpers & Pixel Guard ----------------

def _composite_on_white_rgb(img: Any) -> Any:
    """Composite any PIL image onto opaque pure white RGB (255, 255, 255)."""
    if img.mode == "RGB":
        return img.copy()
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    composited = Image.alpha_composite(bg, rgba)
    return composited.convert("RGB")


def _pil_to_bytes(img: Any, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _load_default_font(size: int = 14) -> Any:
    """Load a crisp TrueType font if available, falling back cleanly to PIL default."""
    candidates = [
        "DejaVuSans.ttf",
        "arial.ttf",
        "LiberationSans-Regular.ttf",
        "calibri.ttf",
        "segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path_or_name in candidates:
        try:
            return ImageFont.truetype(path_or_name, size=max(8, int(size)))
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=max(8, int(size)))
    except TypeError:
        return ImageFont.load_default()


def _rgb_64x64_grid_images(orig_rgb: Any, cand_rgb: Any, gaussian_blur: bool = False) -> Tuple[Any, Any]:
    """Resize both white-RGB images to 64x64 via comparison-only bilinear alignment."""
    resample = getattr(Image, "Resampling", Image).BILINEAR
    src_a = orig_rgb.filter(ImageFilter.GaussianBlur(1.0)) if gaussian_blur else orig_rgb
    src_b = cand_rgb.filter(ImageFilter.GaussianBlur(1.0)) if gaussian_blur else cand_rgb
    a_img = src_a.resize((64, 64), resample=resample)
    b_img = src_b.resize((64, 64), resample=resample)
    return (a_img, b_img)


def _soft_rgb_hist_cosine_numpy(a_px: Any, b_px: Any, n_bins: int = 8) -> float:
    """Compute soft-binned per-channel RGB histogram cosine on non-white foreground cells."""
    am = a_px[np.min(a_px, axis=1) < float(NON_WHITE_RGB_THRESHOLD)]
    bm = b_px[np.min(b_px, axis=1) < float(NON_WHITE_RGB_THRESHOLD)]
    if len(am) == 0 or len(bm) == 0:
        am = a_px
        bm = b_px

    def _hist_vec(arr: Any) -> Any:
        parts = []
        scale = float(n_bins - 1) / 255.0
        for ch in range(3):
            pos = np.clip(arr[:, ch] * scale, 0.0, float(n_bins - 1))
            lo = np.floor(pos).astype(np.int32)
            hi = np.minimum(lo + 1, n_bins - 1)
            frac = pos - lo
            h = np.zeros(n_bins, dtype=np.float64)
            np.add.at(h, lo, 1.0 - frac)
            np.add.at(h, hi, frac)
            parts.append(h)
        return np.concatenate(parts)

    ha = _hist_vec(am)
    hb = _hist_vec(bm)
    na = float(np.sqrt(np.sum(ha * ha)))
    nb = float(np.sqrt(np.sum(hb * hb)))
    if na < 1e-12 and nb < 1e-12:
        return 1.0
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return float(np.sum(ha * hb) / (na * nb))


def _soft_rgb_hist_cosine_pure(a_pixels: Sequence[Tuple[int, int, int]], b_pixels: Sequence[Tuple[int, int, int]], n_bins: int = 8) -> float:
    """Pure-Python equivalent of soft-binned per-channel RGB histogram cosine on non-white cells."""
    am = [p for p in a_pixels if min(p[0], p[1], p[2]) < NON_WHITE_RGB_THRESHOLD]
    bm = [p for p in b_pixels if min(p[0], p[1], p[2]) < NON_WHITE_RGB_THRESHOLD]
    if not am or not bm:
        am = list(a_pixels)
        bm = list(b_pixels)

    def _hist_vec(pixels: Sequence[Tuple[int, int, int]]) -> List[float]:
        vec = [0.0] * (3 * n_bins)
        scale = float(n_bins - 1) / 255.0
        for px in pixels:
            for ch in range(3):
                pos = max(0.0, min(float(n_bins - 1), float(px[ch]) * scale))
                lo = int(math.floor(pos))
                hi = min(lo + 1, n_bins - 1)
                frac = pos - lo
                base_idx = ch * n_bins
                vec[base_idx + lo] += 1.0 - frac
                vec[base_idx + hi] += frac
        return vec

    ha = _hist_vec(am)
    hb = _hist_vec(bm)
    na = math.sqrt(sum(x * x for x in ha))
    nb = math.sqrt(sum(y * y for y in hb))
    if na < 1e-12 and nb < 1e-12:
        return 1.0
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return sum(x * y for x, y in zip(ha, hb)) / (na * nb)


def _compute_pearson_and_cosine(orig_rgb: Any, cand_rgb: Any) -> Tuple[float, float]:
    """Compute Gaussian-smoothed 64x64 grid_corr and non-white foreground color_cos."""
    # Mild Gaussian low-pass smoothing before 64x64 structural grid_corr
    a_blur, b_blur = _rgb_64x64_grid_images(orig_rgb, cand_rgb, gaussian_blur=True)
    # 64x64 grid for foreground color_cos (min(r, g, b) < 240, fallback to all cells)
    a_col, b_col = _rgb_64x64_grid_images(orig_rgb, cand_rgb, gaussian_blur=False)

    if HAS_NUMPY:
        a = np.asarray(a_blur, dtype=np.float64).reshape(-1)
        b = np.asarray(b_blur, dtype=np.float64).reshape(-1)
        a_mean = float(np.mean(a))
        b_mean = float(np.mean(b))
        da = a - a_mean
        db = b - b_mean
        denom_corr = float(np.sqrt(np.sum(da * da) * np.sum(db * db)))
        if denom_corr < 1e-12:
            max_diff = float(np.max(np.abs(a - b)))
            grid_corr = 1.0 if max_diff < 1e-6 else 0.0
        else:
            grid_corr = float(np.sum(da * db) / denom_corr)

        ac_px = np.asarray(a_col, dtype=np.float64).reshape(-1, 3)
        bc_px = np.asarray(b_col, dtype=np.float64).reshape(-1, 3)
        color_cos = _soft_rgb_hist_cosine_numpy(ac_px, bc_px, n_bins=8)
        return (round(max(-1.0, min(1.0, grid_corr)), 6), round(max(0.0, min(1.0, color_cos)), 6))

    a_fn = getattr(a_blur, "get_flattened_data", None)
    b_fn = getattr(b_blur, "get_flattened_data", None)
    a_pixels = a_fn() if callable(a_fn) else a_blur.getdata()
    b_pixels = b_fn() if callable(b_fn) else b_blur.getdata()
    a_list = [float(ch) for px in a_pixels for ch in px]
    b_list = [float(ch) for px in b_pixels for ch in px]

    n = len(a_list)
    a_mean = sum(a_list) / float(n)
    b_mean = sum(b_list) / float(n)
    num = sum((x - a_mean) * (y - b_mean) for x, y in zip(a_list, b_list))
    sa = sum((x - a_mean) ** 2 for x in a_list)
    sb = sum((y - b_mean) ** 2 for y in b_list)
    denom = math.sqrt(sa * sb)
    if denom < 1e-12:
        max_diff = max(abs(x - y) for x, y in zip(a_list, b_list))
        grid_corr = 1.0 if max_diff < 1e-6 else 0.0
    else:
        grid_corr = num / denom

    ac_fn = getattr(a_col, "get_flattened_data", None)
    bc_fn = getattr(b_col, "get_flattened_data", None)
    ac_pixels = list(ac_fn() if callable(ac_fn) else a_col.getdata())
    bc_pixels = list(bc_fn() if callable(bc_fn) else b_col.getdata())
    color_cos = _soft_rgb_hist_cosine_pure(ac_pixels, bc_pixels, n_bins=8)
    return (round(max(-1.0, min(1.0, grid_corr)), 6), round(max(0.0, min(1.0, color_cos)), 6))


def _compute_changed_ratio(orig_rgb: Any, cand_aligned: Any) -> float:
    """Compute fraction of pixels where max RGB channel diff exceeds 25."""
    w, h = orig_rgb.size
    total_px = max(1, w * h)
    if HAS_NUMPY:
        o_arr = np.asarray(orig_rgb, dtype=np.int16)
        c_arr = np.asarray(cand_aligned, dtype=np.int16)
        max_diff = np.max(np.abs(c_arr - o_arr), axis=2)
        return round(float(np.mean(max_diff > CHANGED_PIXEL_DIFF_THRESHOLD)), 6)
    diff = ImageChops.difference(orig_rgb, cand_aligned)
    d_fn = getattr(diff, "get_flattened_data", None)
    d_pixels = d_fn() if callable(d_fn) else diff.getdata()
    changed = sum(1 for px in d_pixels if max(px[0], px[1], px[2]) > CHANGED_PIXEL_DIFF_THRESHOLD)
    return round(float(changed) / float(total_px), 6)


def _check_2px_edge_clipping(orig_rgb: Any, cand_rgb: Any) -> Dict[str, Any]:
    """Detect newly introduced foreground ink touching the outermost 2px frame."""
    resample = getattr(Image, "Resampling", Image).BILINEAR
    cand_aligned = cand_rgb if cand_rgb.size == orig_rgb.size else cand_rgb.resize(orig_rgb.size, resample=resample)
    w, h = orig_rgb.size
    clipped_edges: List[str] = []
    edge_counts: Dict[str, int] = {"top": 0, "bottom": 0, "left": 0, "right": 0}

    if w < 6 or h < 6:
        return {"detected": False, "clipped_edges": [], "edge_changed_ink_px": edge_counts}

    if HAS_NUMPY:
        o_arr = np.asarray(orig_rgb, dtype=np.int16)
        c_arr = np.asarray(cand_aligned, dtype=np.int16)
        strips = {
            "top": (o_arr[:2, :, :], c_arr[:2, :, :]),
            "bottom": (o_arr[h - 2 :, :, :], c_arr[h - 2 :, :, :]),
            "left": (o_arr[:, :2, :], c_arr[:, :2, :]),
            "right": (o_arr[:, w - 2 :, :], c_arr[:, w - 2 :, :]),
        }
        for edge, (os_, cs_) in strips.items():
            # Background median of original edge strip
            med_bg = np.median(os_.reshape(-1, 3), axis=0)
            delta_from_orig = np.max(np.abs(cs_ - os_), axis=2)
            delta_from_bg = np.max(np.abs(cs_ - med_bg), axis=2)
            new_ink_mask = (delta_from_orig > 40) & (delta_from_bg > 45)
            count = int(np.sum(new_ink_mask))
            edge_counts[edge] = count
            total_px = int(new_ink_mask.size)
            if count >= 4 and (count / float(max(1, total_px))) >= 0.002:
                clipped_edges.append(edge)
    else:
        o_px = orig_rgb.load()
        c_px = cand_aligned.load()
        coords_by_edge = {
            "top": [(x, y) for y in range(2) for x in range(w)],
            "bottom": [(x, y) for y in range(h - 2, h) for x in range(w)],
            "left": [(x, y) for x in range(2) for y in range(h)],
            "right": [(x, y) for x in range(w - 2, w) for y in range(h)],
        }
        for edge, coords in coords_by_edge.items():
            rs = sorted(o_px[x, y][0] for x, y in coords)
            gs = sorted(o_px[x, y][1] for x, y in coords)
            bs = sorted(o_px[x, y][2] for x, y in coords)
            mid = len(coords) // 2
            med = (rs[mid], gs[mid], bs[mid])
            count = 0
            for x, y in coords:
                oc = o_px[x, y]
                cc = c_px[x, y]
                d_orig = max(abs(cc[0] - oc[0]), abs(cc[1] - oc[1]), abs(cc[2] - oc[2]))
                d_bg = max(abs(cc[0] - med[0]), abs(cc[1] - med[1]), abs(cc[2] - med[2]))
                if d_orig > 40 and d_bg > 45:
                    count += 1
            edge_counts[edge] = count
            if count >= 4 and (count / float(max(1, len(coords)))) >= 0.002:
                clipped_edges.append(edge)

    return {
        "detected": len(clipped_edges) > 0,
        "clipped_edges": clipped_edges,
        "edge_changed_ink_px": edge_counts,
    }


def _build_diff_heatmap(orig_rgb: Any, cand_aligned: Any) -> Any:
    """Create an amplified thermal/coral diff heatmap over muted grayscale context."""
    diff = ImageChops.difference(orig_rgb, cand_aligned)
    if HAS_NUMPY:
        gray = np.asarray(orig_rgb.convert("L"), dtype=np.float32)
        d_arr = np.asarray(diff, dtype=np.float32)
        mag = np.max(d_arr, axis=2)
        amp = np.clip(mag * 4.0, 0.0, 255.0)
        alpha = np.clip(amp / 255.0, 0.0, 1.0)
        # Base muted marine slate grayscale, hot coral/amber overlay for changed pixels
        base_r = gray * 0.45 + 120.0
        base_g = gray * 0.45 + 125.0
        base_b = gray * 0.45 + 132.0
        heat_r = np.full_like(gray, 235.0)
        heat_g = np.clip(220.0 - amp * 0.75, 35.0, 220.0)
        heat_b = np.clip(80.0 - amp * 0.25, 20.0, 80.0)
        out_r = np.clip(base_r * (1.0 - alpha) + heat_r * alpha, 0.0, 255.0)
        out_g = np.clip(base_g * (1.0 - alpha) + heat_g * alpha, 0.0, 255.0)
        out_b = np.clip(base_b * (1.0 - alpha) + heat_b * alpha, 0.0, 255.0)
        stacked = np.stack([out_r, out_g, out_b], axis=2).astype(np.uint8)
        return Image.fromarray(stacked, mode="RGB")

    # Pure Pillow fallback
    gray_rgb = orig_rgb.convert("L").convert("RGB")
    amplified = diff.point(lambda p: min(255, p * 4))
    r_ch, g_ch, b_ch = amplified.split()
    zero = Image.new("L", orig_rgb.size, 0)
    red_overlay = Image.merge("RGB", (r_ch, zero, zero))
    return ImageChops.lighter(ImageChops.blend(gray_rgb, Image.new("RGB", orig_rgb.size, (220, 225, 230)), 0.35), red_overlay)


def _build_3x_comparison_strip(orig_rgb: Any, cand_aligned: Any, heatmap_rgb: Any) -> Any:
    """Build a 3-panel BEFORE | AFTER | DIFF side-by-side comparison strip."""
    w, h = orig_rgb.size
    header_h = max(28, min(44, int(h * 0.06)))
    gap = 6
    canvas = Image.new("RGB", (w * 3 + gap * 2, h + header_h), (242, 246, 250))
    draw = ImageDraw.Draw(canvas)
    font = _load_default_font(size=max(12, header_h // 2))

    panels = [
        (0, "BEFORE (ORIGINAL)", orig_rgb),
        (w + gap, "AFTER (CANDIDATE)", cand_aligned),
        ((w + gap) * 2, "DIFF (AMPLIFIED)", heatmap_rgb),
    ]
    for x0, title, img in panels:
        draw.rectangle([x0, 0, x0 + w - 1, header_h - 1], fill=(11, 31, 58))
        draw.text((x0 + 10, max(4, (header_h - 16) // 2)), title, fill=(248, 250, 252), font=font)
        canvas.paste(img, (x0, header_h))
    return canvas


def _build_2x2_overlapping_tiles(cand_rgb: Any, work_dir: Path, overlap_ratio: float = 0.15) -> Dict[str, Any]:
    """Slice candidate image into 2x2 overlapping tiles + a combined overview sheet."""
    w, h = cand_rgb.size
    mid_x = w // 2
    mid_y = h // 2
    ov_x = max(8, int(w * overlap_ratio * 0.5))
    ov_y = max(8, int(h * overlap_ratio * 0.5))

    boxes = {
        "tile_0_0": (0, 0, min(w, mid_x + ov_x), min(h, mid_y + ov_y)),
        "tile_0_1": (max(0, mid_x - ov_x), 0, w, min(h, mid_y + ov_y)),
        "tile_1_0": (0, max(0, mid_y - ov_y), min(w, mid_x + ov_x), h),
        "tile_1_1": (max(0, mid_x - ov_x), max(0, mid_y - ov_y), w, h),
    }

    tiles_dir = work_dir / "tiles_2x2"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: Dict[str, str] = {}
    cropped_imgs: Dict[str, Any] = {}
    max_tw = 0
    max_th = 0
    for name, box in boxes.items():
        tile = cand_rgb.crop(box)
        cropped_imgs[name] = tile
        max_tw = max(max_tw, tile.size[0])
        max_th = max(max_th, tile.size[1])
        out_tile = tiles_dir / (name + ".png")
        atomic_write_bytes(out_tile, _pil_to_bytes(tile), work_dir)
        saved_paths[name] = str(out_tile)

    pad = 8
    sheet = Image.new("RGB", (max_tw * 2 + pad * 3, max_th * 2 + pad * 3), (232, 238, 245))
    positions = {
        "tile_0_0": (pad, pad),
        "tile_0_1": (max_tw + pad * 2, pad),
        "tile_1_0": (pad, max_th + pad * 2),
        "tile_1_1": (max_tw + pad * 2, max_th + pad * 2),
    }
    for name, pos in positions.items():
        sheet.paste(cropped_imgs[name], pos)
    sheet_path = work_dir / "tiles_2x2_sheet.png"
    atomic_write_bytes(sheet_path, _pil_to_bytes(sheet), work_dir)
    return {
        "tiles": saved_paths,
        "sheet": str(sheet_path),
        "overlap_ratio": overlap_ratio,
    }


def run_audit_only(
    original_path: Path,
    edited_path: Path,
    work_dir: Path,
    scenario: str = "targeted_typo",
) -> Dict[str, Any]:
    """Run non-destructive visual pixel-guard audit writing artifacts ONLY to work_dir."""
    require_pil("audit-only")
    work_dir.mkdir(parents=True, exist_ok=True)
    scenario_key = str(scenario or "targeted_typo").strip().lower()
    grid_corr_threshold, color_cos_threshold = get_pixel_guard_thresholds(scenario_key)

    with Image.open(str(original_path)) as orig_raw:
        orig_rgb = _composite_on_white_rgb(orig_raw)
    with Image.open(str(edited_path)) as cand_raw:
        cand_rgb = _composite_on_white_rgb(cand_raw)

    ow, oh = orig_rgb.size
    cw, ch = cand_rgb.size
    orig_ar = float(ow) / float(max(1, oh))
    cand_ar = float(cw) / float(max(1, ch))
    aspect_diff_pct = round(abs(cand_ar - orig_ar) / max(1e-9, orig_ar) * 100.0, 4)
    aspect_ok = aspect_diff_pct <= ASPECT_TOLERANCE_PCT

    resample = getattr(Image, "Resampling", Image).BILINEAR
    cand_aligned = cand_rgb if cand_rgb.size == orig_rgb.size else cand_rgb.resize(orig_rgb.size, resample=resample)

    grid_corr, color_cos = _compute_pearson_and_cosine(orig_rgb, cand_rgb)
    changed_ratio = _compute_changed_ratio(orig_rgb, cand_aligned)
    grid_corr_ok = grid_corr >= grid_corr_threshold
    color_cos_ok = color_cos >= color_cos_threshold

    edge_clip = _check_2px_edge_clipping(orig_rgb, cand_rgb)
    edge_clip_ok = not bool(edge_clip["detected"])

    heatmap_img = _build_diff_heatmap(orig_rgb, cand_aligned)
    heatmap_path = work_dir / "diff_heatmap.png"
    atomic_write_bytes(heatmap_path, _pil_to_bytes(heatmap_img), work_dir)

    strip_img = _build_3x_comparison_strip(orig_rgb, cand_aligned, heatmap_img)
    strip_path = work_dir / "strip_3x_compare.png"
    atomic_write_bytes(strip_path, _pil_to_bytes(strip_img), work_dir)

    tiles_info = _build_2x2_overlapping_tiles(cand_rgb, work_dir, overlap_ratio=0.15)

    failures: List[str] = []
    warnings: List[str] = []

    # Hard-fail structural drift ONLY for catastrophic redraw (<0.65) OR (grid_corr < scenario_min AND changed_ratio > 0.08)
    if grid_corr < CATASTROPHIC_GRID_CORR_MIN:
        failures.append(
            "CATASTROPHIC_STRUCTURAL_DRIFT (grid_corr={:.4f} < {:.2f}, changed_ratio={:.4f})".format(
                grid_corr, CATASTROPHIC_GRID_CORR_MIN, changed_ratio
            )
        )
    elif (not grid_corr_ok) and (changed_ratio > STRUCTURAL_CHANGED_RATIO_MIN):
        failures.append(
            "GRID_CORR_BELOW_{:.2f} (grid_corr={:.4f}, changed_ratio={:.4f} > {:.2f})".format(
                grid_corr_threshold, grid_corr, changed_ratio, STRUCTURAL_CHANGED_RATIO_MIN
            )
        )
    elif not grid_corr_ok:
        warnings.append(
            "MILD_STRUCTURAL_DRIFT (scenario={}, grid_corr={:.4f} < {:.2f}, changed_ratio={:.4f} <= {:.2f})".format(
                scenario_key, grid_corr, grid_corr_threshold, changed_ratio, STRUCTURAL_CHANGED_RATIO_MIN
            )
        )

    if not color_cos_ok:
        failures.append("COLOR_COS_BELOW_{:.2f} ({:.4f})".format(color_cos_threshold, color_cos))
    if not aspect_ok:
        failures.append("ASPECT_DRIFT_ABOVE_5PCT ({:.2f}%)".format(aspect_diff_pct))
    # 2px edge clipping is strictly a NON-BLOCKING soft warning (never fails pixel_guard)
    if not edge_clip_ok:
        warnings.append("EDGE_CLIPPING_2PX ({})".format(",".join(edge_clip["clipped_edges"])))

    pixel_guard_pass = len(failures) == 0

    report: Dict[str, Any] = {
        "non_destructive": True,
        "output_dir_touched": False,
        "scenario": scenario_key,
        "original_size": [ow, oh],
        "candidate_size": [cw, ch],
        "aspect_ratio_original": round(orig_ar, 4),
        "aspect_ratio_candidate": round(cand_ar, 4),
        "aspect_diff_pct": aspect_diff_pct,
        "aspect_ok": aspect_ok,
        "grid_corr": grid_corr,
        "grid_corr_threshold": grid_corr_threshold,
        "grid_corr_ok": grid_corr_ok,
        "color_cos": color_cos,
        "color_cos_threshold": color_cos_threshold,
        "color_cos_ok": color_cos_ok,
        "changed_ratio": changed_ratio,
        "edge_clipping": edge_clip,
        "edge_clip_ok": edge_clip_ok,
        "pixel_guard_pass": pixel_guard_pass,
        "failures": failures,
        "warnings": warnings,
        "artifacts": {
            "diff_heatmap": str(heatmap_path),
            "strip_3x_compare": str(strip_path),
            "tiles_2x2_sheet": tiles_info["sheet"],
            "tiles_2x2": tiles_info["tiles"],
        },
    }

    report_path = work_dir / "audit_report.json"
    atomic_write_json(report_path, report, work_dir)
    report["audit_report_path"] = str(report_path)
    return report


def generate_reference_grid(
    image_path: Path,
    work_dir: Path,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Render 0-1000 normalized + pixel reference grid strictly in work_dir."""
    require_pil("grid")
    work_dir.mkdir(parents=True, exist_ok=True)
    target_path = out_path if out_path is not None else (work_dir / "grid_ref.png")
    ensure_safe_path(target_path, work_dir, allow_missing=True)

    with Image.open(str(image_path)) as raw:
        rgb = _composite_on_white_rgb(raw)
    w, h = rgb.size
    banner_h = 34
    margin_left = 56
    margin_top = banner_h + 26

    canvas = Image.new("RGB", (w + margin_left + 12, h + margin_top + 12), (248, 250, 252))
    canvas.paste(rgb, (margin_left, margin_top))
    draw = ImageDraw.Draw(canvas)
    font_sm = _load_default_font(size=11)
    font_hdr = _load_default_font(size=13)

    # Warning header banner
    draw.rectangle([0, 0, canvas.size[0] - 1, banner_h - 1], fill=(153, 27, 27))
    draw.text(
        (10, 9),
        "INTERNAL COORDINATE REFERENCE GRID (0-1000 + PX) — NEVER SEND TO IMAGE MODEL",
        fill=(255, 255, 255),
        font=font_hdr,
    )

    # Draw 0-1000 grid lines every 100 normalized units
    for norm in range(0, 1001, 100):
        px_x = int(round(norm * w / 1000.0))
        gx = margin_left + min(w - 1, px_x)
        color = (14, 116, 144) if norm % 200 == 0 else (148, 163, 184)
        draw.line([(gx, margin_top), (gx, margin_top + h - 1)], fill=color, width=1)
        draw.text((max(margin_left, gx - 12), banner_h + 3), "{}/{}p".format(norm, px_x), fill=(15, 23, 42), font=font_sm)

        px_y = int(round(norm * h / 1000.0))
        gy = margin_top + min(h - 1, px_y)
        draw.line([(margin_left, gy), (margin_left + w - 1, gy)], fill=color, width=1)
        draw.text((3, max(margin_top, gy - 6)), "{}/{}p".format(norm, px_y), fill=(15, 23, 42), font=font_sm)

    atomic_write_bytes(target_path, _pil_to_bytes(canvas), work_dir)
    return {
        "image_width": w,
        "image_height": h,
        "grid_path": str(target_path),
        "send_to_model": False,
        "coordinate_scale": "0-1000 normalized + pixel",
    }


def extract_padded_square_crop(
    image_path: Path,
    box: Tuple[float, float, float, float],
    work_dir: Path,
    normalized: bool = False,
    pad_ratio: float = 0.15,
    tag: str = "region",
) -> Dict[str, Any]:
    """Extract a padded square crop for localized formula/typo editing."""
    require_pil("crop")
    work_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(str(image_path)) as raw:
        rgb = _composite_on_white_rgb(raw)
    w, h = rgb.size
    x0, y0, x1, y1 = box
    if normalized:
        x0 = x0 * w / 1000.0
        x1 = x1 * w / 1000.0
        y0 = y0 * h / 1000.0
        y1 = y1 * h / 1000.0

    ix0, ix1 = sorted((int(round(x0)), int(round(x1))))
    iy0, iy1 = sorted((int(round(y0)), int(round(y1))))
    ix0 = max(0, min(w - 1, ix0))
    ix1 = max(ix0 + 1, min(w, ix1))
    iy0 = max(0, min(h - 1, iy0))
    iy1 = max(iy0 + 1, min(h, iy1))

    bw = ix1 - ix0
    bh = iy1 - iy0
    pad_px = max(24, int(round(max(bw, bh) * max(0.05, float(pad_ratio)))))
    desired_side = max(bw, bh) + 2 * pad_px
    crop_w = min(w, desired_side)
    crop_h = min(h, desired_side)
    cx = (ix0 + ix1) // 2
    cy = (iy0 + iy1) // 2
    sx0 = max(0, min(w - crop_w, cx - crop_w // 2))
    sy0 = max(0, min(h - crop_h, cy - crop_h // 2))
    sx1 = min(w, sx0 + crop_w)
    sy1 = min(h, sy0 + crop_h)

    crop_img = rgb.crop((sx0, sy0, sx1, sy1))
    safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "_", str(tag or "region")).strip("_") or "region"
    crop_path = work_dir / "crop_{}.png".format(safe_tag)
    meta_path = work_dir / "crop_{}_meta.json".format(safe_tag)
    atomic_write_bytes(crop_path, _pil_to_bytes(crop_img), work_dir)

    feather_px = max(6, min(24, min(crop_img.size[0], crop_img.size[1]) // 14))
    meta = {
        "tag": safe_tag,
        "source_image": str(image_path),
        "source_size": [w, h],
        "requested_box_px": [ix0, iy0, ix1, iy1],
        "crop_box_px": [sx0, sy0, sx1, sy1],
        "crop_size": [crop_img.size[0], crop_img.size[1]],
        "pad_px": pad_px,
        "recommended_feather_px": feather_px,
        "crop_path": str(crop_path),
        "meta_path": str(meta_path),
    }
    atomic_write_json(meta_path, meta, work_dir)
    return meta


def feathered_composite(
    original_path: Path,
    edited_crop_path: Path,
    meta_path: Path,
    out_path: Path,
    work_dir: Path,
    feather_px: Optional[int] = None,
) -> Dict[str, Any]:
    """Composite an edited padded square crop back onto the full original canvas."""
    require_pil("composite")
    work_dir.mkdir(parents=True, exist_ok=True)
    ensure_safe_path(out_path, work_dir, allow_missing=True)

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    sx0, sy0, sx1, sy1 = [int(v) for v in meta["crop_box_px"]]
    target_w = max(1, sx1 - sx0)
    target_h = max(1, sy1 - sy0)
    f_px = int(feather_px) if feather_px is not None else int(meta.get("recommended_feather_px", 12))
    f_px = max(1, min(f_px, target_w // 3, target_h // 3))

    with Image.open(str(original_path)) as orig_raw:
        orig_rgb = _composite_on_white_rgb(orig_raw)
    with Image.open(str(edited_crop_path)) as crop_raw:
        crop_rgb = _composite_on_white_rgb(crop_raw)

    if crop_rgb.size != (target_w, target_h):
        resample = getattr(Image, "Resampling", Image).LANCZOS
        crop_rgb = crop_rgb.resize((target_w, target_h), resample=resample)

    # Cosine-tapered alpha feather mask
    if HAS_NUMPY:
        xs = np.arange(target_w, dtype=np.float32)
        ys = np.arange(target_h, dtype=np.float32)
        dx = np.minimum(xs, (target_w - 1) - xs)
        dy = np.minimum(ys, (target_h - 1) - ys)
        wx = np.clip(dx / float(max(1, f_px)), 0.0, 1.0)
        wy = np.clip(dy / float(max(1, f_px)), 0.0, 1.0)
        # Smooth cosine ramp 0.5*(1 - cos(pi * t))
        wx = 0.5 * (1.0 - np.cos(math.pi * wx))
        wy = 0.5 * (1.0 - np.cos(math.pi * wy))
        mask_arr = (np.outer(wy, wx) * 255.0).astype(np.uint8)
        mask = Image.fromarray(mask_arr, mode="L")
    else:
        mask = Image.new("L", (target_w, target_h), 255)
        mpx = mask.load()
        for y in range(target_h):
            dy = min(y, (target_h - 1) - y)
            ty = min(1.0, dy / float(max(1, f_px)))
            sy = 0.5 * (1.0 - math.cos(math.pi * ty))
            for x in range(target_w):
                dx = min(x, (target_w - 1) - x)
                tx = min(1.0, dx / float(max(1, f_px)))
                sx = 0.5 * (1.0 - math.cos(math.pi * tx))
                mpx[x, y] = int(round(255.0 * sx * sy))

    composed = orig_rgb.copy()
    composed.paste(crop_rgb, (sx0, sy0), mask)
    atomic_write_bytes(out_path, _pil_to_bytes(composed), work_dir)
    return {
        "out_path": str(out_path),
        "crop_box_px": [sx0, sy0, sx1, sy1],
        "feather_px": f_px,
        "output_size": [composed.size[0], composed.size[1]],
    }
