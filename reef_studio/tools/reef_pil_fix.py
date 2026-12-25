import sys; sys.dont_write_bytecode = True
"""Zero-OpenCV surgical Pillow touch-up CLI for 1 residual deletion ghost or typo."""

import argparse
import io
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import (
    HAS_NUMPY,
    HAS_PIL,
    MIN_WCAG_CONTRAST,
    MissingDependencyError,
    choose_wcag_color,
    require_pil,
    rgb_to_hex,
)
from core.contract import (
    ContractSecurityError,
    atomic_write_bytes,
    atomic_write_json,
)

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore


FONT_FILE_MAP: Dict[str, List[str]] = {
    "dejavu sans": [
        "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
    ],
    "arial": [
        "arial.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/Library/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf",
    ],
    "liberation sans": [
        "LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ],
    "calibri": [
        "calibri.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
    ],
    "segoe ui": [
        "segoeui.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ],
    "helvetica": [
        "Helvetica.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
}


def _load_font_rules(path: Optional[Path]) -> Dict[str, Any]:
    default_path = _SKILL_ROOT / "manuals" / "font_rules_default.json"
    rules: Dict[str, Any] = {
        "family": "DejaVu Sans",
        "preferred_families": ["DejaVu Sans", "Arial", "Liberation Sans", "Calibri", "Segoe UI"],
        "min_font_size_px": 11,
        "max_font_size_px": 42,
        "default_font_size_px": 18,
        "text_color": "#0B1F3A",
        "min_contrast_ratio": MIN_WCAG_CONTRAST,
        "fallback_colors": ["#0B1F3A", "#111827", "#000000", "#FFFFFF", "#F8FAFC"],
        "padding_px": 4,
    }
    if default_path.exists():
        try:
            loaded = json.loads(default_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rules.update(loaded)
        except Exception:
            pass
    if path is not None:
        if path.is_symlink():
            raise ContractSecurityError("Font rules file must not be a symlink: " + str(path))
        loaded_custom = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded_custom, dict):
            rules.update(loaded_custom)
    return rules


def _resolve_font(rules: Dict[str, Any], size_px: int) -> Tuple[Any, str]:
    families: List[str] = []
    if rules.get("family"):
        families.append(str(rules["family"]))
    for fam in rules.get("preferred_families", []):
        if str(fam) not in families:
            families.append(str(fam))

    candidates: List[str] = []
    for fam in families:
        key = fam.strip().lower()
        candidates.extend(FONT_FILE_MAP.get(key, [fam]))
    candidates.extend(
        [
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for cand in candidates:
        try:
            return (ImageFont.truetype(cand, size=max(8, int(size_px))), cand)
        except Exception:
            continue
    try:
        return (ImageFont.load_default(size=max(8, int(size_px))), "PIL.load_default")
    except TypeError:
        return (ImageFont.load_default(), "PIL.load_default")


def _median_rgb_python(pixels: Sequence[Tuple[int, int, int]]) -> Tuple[float, float, float]:
    if not pixels:
        return (255.0, 255.0, 255.0)
    rs = sorted(p[0] for p in pixels)
    gs = sorted(p[1] for p in pixels)
    bs = sorted(p[2] for p in pixels)
    mid = len(pixels) // 2
    return (float(rs[mid]), float(gs[mid]), float(bs[mid]))


def _infill_region_from_border(
    rgb_img: Any,
    box: Tuple[int, int, int, int],
    border_px: int = 6,
) -> Tuple[Any, Tuple[int, int, int]]:
    """Reconstruct patch interior via smooth bilinear edge medians (ghost-free infill)."""
    w, h = rgb_img.size
    x0, y0, x1, y1 = box
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    b = max(2, int(border_px))

    if HAS_NUMPY:
        arr = np.asarray(rgb_img, dtype=np.float32).copy()
        # Sample outer border bands clamped inside canvas
        top_y0, top_y1 = max(0, y0 - b), max(1, y0) if y0 > 0 else min(h, y1 + b)
        bot_y0, bot_y1 = (y1, min(h, y1 + b)) if y1 < h else (max(0, y0 - b), max(1, y0))
        left_x0, left_x1 = max(0, x0 - b), max(1, x0) if x0 > 0 else min(w, x1 + b)
        right_x0, right_x1 = (x1, min(w, x1 + b)) if x1 < w else (max(0, x0 - b), max(1, x0))

        top_strip = arr[top_y0:top_y1, x0:x1, :]
        bot_strip = arr[bot_y0:bot_y1, x0:x1, :]
        left_strip = arr[y0:y1, left_x0:left_x1, :]
        right_strip = arr[y0:y1, right_x0:right_x1, :]

        # Per-column top/bottom medians and per-row left/right medians
        top_med = np.median(top_strip, axis=0) if top_strip.size > 0 else np.full((bw, 3), 255.0, dtype=np.float32)
        bot_med = np.median(bot_strip, axis=0) if bot_strip.size > 0 else top_med
        left_med = np.median(left_strip, axis=1) if left_strip.size > 0 else np.full((bh, 3), 255.0, dtype=np.float32)
        right_med = np.median(right_strip, axis=1) if right_strip.size > 0 else left_med

        ty = np.linspace(0.0, 1.0, bh, dtype=np.float32)[:, None, None]
        tx = np.linspace(0.0, 1.0, bw, dtype=np.float32)[None, :, None]

        vert_interp = top_med[None, :, :] * (1.0 - ty) + bot_med[None, :, :] * ty
        horiz_interp = left_med[:, None, :] * (1.0 - tx) + right_med[:, None, :] * tx
        infill = 0.5 * (vert_interp + horiz_interp)

        # Apply subtle 2px perimeter feather so patch blends seamlessly with surrounding pixels
        if bw >= 6 and bh >= 6:
            xs = np.arange(bw, dtype=np.float32)
            ys = np.arange(bh, dtype=np.float32)
            dx = np.minimum(xs, (bw - 1) - xs)
            dy = np.minimum(ys, (bh - 1) - ys)
            alpha = np.clip(np.minimum(dx[None, :], dy[:, None]) / 2.0, 0.35, 1.0)[:, :, None]
            # Blend perimeter slightly toward local outer edge estimate (not old ghost text)
            edge_ref = np.median(np.concatenate([top_med, bot_med, left_med, right_med], axis=0), axis=0)
            infill = infill * alpha + edge_ref[None, None, :] * (1.0 - alpha)

        patch_mean = np.mean(infill.reshape(-1, 3), axis=0)
        bg_rgb = (int(round(float(patch_mean[0]))), int(round(float(patch_mean[1]))), int(round(float(patch_mean[2]))))
        arr[y0:y1, x0:x1, :] = np.clip(infill, 0.0, 255.0)
        out_img = Image.fromarray(arr.astype(np.uint8), mode="RGB")
        return (out_img, bg_rgb)

    # Pure Pillow fallback
    out_img = rgb_img.copy()
    px = out_img.load()
    top_samples = [px[x, max(0, y0 - k)] for x in range(x0, x1) for k in range(1, min(b + 1, y0 + 1))]
    bot_samples = [px[x, min(h - 1, y1 - 1 + k)] for x in range(x0, x1) for k in range(1, min(b + 1, h - y1 + 1))]
    left_samples = [px[max(0, x0 - k), y] for y in range(y0, y1) for k in range(1, min(b + 1, x0 + 1))]
    right_samples = [px[min(w - 1, x1 - 1 + k), y] for y in range(y0, y1) for k in range(1, min(b + 1, w - x1 + 1))]

    tm = _median_rgb_python(top_samples or bot_samples)
    bm = _median_rgb_python(bot_samples or top_samples)
    lm = _median_rgb_python(left_samples or right_samples)
    rm = _median_rgb_python(right_samples or left_samples)

    sum_r = 0.0
    sum_g = 0.0
    sum_b = 0.0
    count = 0
    for dy_idx in range(bh):
        ty = float(dy_idx) / float(max(1, bh - 1))
        for dx_idx in range(bw):
            tx = float(dx_idx) / float(max(1, bw - 1))
            vr = tm[0] * (1.0 - ty) + bm[0] * ty
            vg = tm[1] * (1.0 - ty) + bm[1] * ty
            vb = tm[2] * (1.0 - ty) + bm[2] * ty
            hr = lm[0] * (1.0 - tx) + rm[0] * tx
            hg = lm[1] * (1.0 - tx) + rm[1] * tx
            hb = lm[2] * (1.0 - tx) + rm[2] * tx
            r = int(round(0.5 * (vr + hr)))
            g = int(round(0.5 * (vg + hg)))
            b_val = int(round(0.5 * (vb + hb)))
            px[x0 + dx_idx, y0 + dy_idx] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b_val)))
            sum_r += r
            sum_g += g
            sum_b += b_val
            count += 1

    bg_rgb = (
        int(round(sum_r / max(1, count))),
        int(round(sum_g / max(1, count))),
        int(round(sum_b / max(1, count))),
    )
    return (out_img, bg_rgb)


def _fit_font_in_box(
    draw: Any,
    text: str,
    box_w: int,
    box_h: int,
    rules: Dict[str, Any],
    explicit_size: Optional[int] = None,
) -> Tuple[Any, int, str, Tuple[int, int]]:
    min_sz = max(8, int(rules.get("min_font_size_px", 11)))
    max_sz = max(min_sz, int(rules.get("max_font_size_px", 42)))
    pad = max(2, int(rules.get("padding_px", 4)))
    avail_w = max(8, box_w - 2 * pad)
    avail_h = max(8, box_h - 2 * pad)

    start_sz = int(explicit_size) if explicit_size is not None else min(max_sz, max(min_sz, int(avail_h * 0.78)))
    start_sz = max(min_sz, min(max_sz, start_sz))

    chosen_font = None
    chosen_name = ""
    chosen_size = min_sz
    chosen_wh = (0, 0)

    for sz in range(start_sz, min_sz - 1, -1):
        font, fname = _resolve_font(rules, sz)
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = int(bbox[2] - bbox[0])
        th = int(bbox[3] - bbox[1])
        chosen_font = font
        chosen_name = fname
        chosen_size = sz
        chosen_wh = (tw, th)
        if tw <= avail_w and th <= avail_h:
            break

    if chosen_font is None:
        chosen_font, chosen_name = _resolve_font(rules, min_sz)
        bbox = draw.textbbox((0, 0), text, font=chosen_font)
        chosen_wh = (int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1]))
        chosen_size = min_sz

    return (chosen_font, chosen_size, chosen_name, chosen_wh)


def apply_surgical_pil_fix(
    input_path: Path,
    output_path: Path,
    mode: str,
    box: Tuple[float, float, float, float],
    normalized: bool = False,
    text: Optional[str] = None,
    font_rules_path: Optional[Path] = None,
    color_override: Optional[str] = None,
    font_size: Optional[int] = None,
    align: str = "center",
    border_sample_px: int = 6,
) -> Dict[str, Any]:
    """Apply zero-OpenCV surgical Pillow ghost-erase or typo-replace patch atomically."""
    require_pil("reef_pil_fix")
    if input_path.is_symlink():
        raise ContractSecurityError("Input PNG must not be a symlink: " + str(input_path))
    if not input_path.exists():
        raise FileNotFoundError("Input PNG not found: " + str(input_path))

    mode_clean = str(mode).strip().lower()
    if mode_clean not in ("erase", "replace"):
        raise ValueError("Mode must be 'erase' or 'replace'.")
    if mode_clean == "replace" and (text is None or str(text) == ""):
        raise ValueError("--text is required when --mode replace is selected.")

    rules = _load_font_rules(font_rules_path)

    with Image.open(str(input_path)) as raw:
        if raw.mode != "RGB":
            rgba = raw.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb_img = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            rgb_img = raw.copy()

    w, h = rgb_img.size
    x0, y0, x1, y1 = box
    if normalized:
        x0 = x0 * w / 1000.0
        x1 = x1 * w / 1000.0
        y0 = y0 * h / 1000.0
        y1 = y1 * h / 1000.0

    ix0, ix1 = sorted((int(round(x0)), int(round(x1))))
    iy0, iy1 = sorted((int(round(y0)), int(round(y1))))
    # Keep patch inside safe margin so replacement never clips within 2px canvas edge
    ix0 = max(2, min(w - 3, ix0)) if mode_clean == "replace" else max(0, min(w - 1, ix0))
    iy0 = max(2, min(h - 3, iy0)) if mode_clean == "replace" else max(0, min(h - 1, iy0))
    ix1 = max(ix0 + 1, min(w - 2 if mode_clean == "replace" else w, ix1))
    iy1 = max(iy0 + 1, min(h - 2 if mode_clean == "replace" else h, iy1))

    patched_img, bg_rgb = _infill_region_from_border(rgb_img, (ix0, iy0, ix1, iy1), border_px=border_sample_px)

    telemetry: Dict[str, Any] = {
        "status": "patched",
        "mode": mode_clean,
        "input_path": str(input_path),
        "output_path": str(output_path),
        "image_size": [w, h],
        "patch_box_px": [ix0, iy0, ix1, iy1],
        "sampled_background_rgb": list(bg_rgb),
        "sampled_background_hex": rgb_to_hex(bg_rgb),
        "wcag_compliant": True,
    }

    if mode_clean == "replace":
        draw = ImageDraw.Draw(patched_img)
        requested_hex = color_override or str(rules.get("text_color", "#0B1F3A"))
        min_contrast = max(MIN_WCAG_CONTRAST, float(rules.get("min_contrast_ratio", MIN_WCAG_CONTRAST)))
        wcag_info = choose_wcag_color(
            requested_hex=requested_hex,
            bg_rgb=bg_rgb,
            min_contrast=min_contrast,
            fallback_colors=rules.get("fallback_colors"),
        )
        font, chosen_sz, font_name, (tw, th) = _fit_font_in_box(
            draw=draw,
            text=str(text),
            box_w=(ix1 - ix0),
            box_h=(iy1 - iy0),
            rules=rules,
            explicit_size=font_size,
        )
        pad = max(2, int(rules.get("padding_px", 4)))
        if align == "left":
            tx = ix0 + pad
        elif align == "right":
            tx = max(ix0 + pad, ix1 - pad - tw)
        else:
            tx = ix0 + max(0, ((ix1 - ix0) - tw) // 2)
        ty = iy0 + max(0, ((iy1 - iy0) - th) // 2)
        # Keep text cleanly inside 2px edge guard
        tx = max(3, min(w - tw - 3, tx))
        ty = max(3, min(h - th - 3, ty))

        bbox_origin = draw.textbbox((tx, ty), str(text), font=font)
        offset_y = ty - bbox_origin[1]
        draw.text((tx, ty + offset_y), str(text), fill=wcag_info["rgb"], font=font)

        telemetry.update(
            {
                "text": str(text),
                "font_used": font_name,
                "font_size_px": chosen_sz,
                "text_color_hex": wcag_info["hex"],
                "requested_color_hex": wcag_info["requested_hex"],
                "wcag_contrast_ratio": wcag_info["contrast_ratio"],
                "wcag_threshold": wcag_info["threshold"],
                "contrast_auto_adjusted": wcag_info["auto_adjusted"],
                "wcag_compliant": wcag_info["contrast_ratio"] >= wcag_info["threshold"],
            }
        )

    if output_path.is_symlink() or output_path.parent.is_symlink():
        raise ContractSecurityError("Output path or parent must not be a symlink: " + str(output_path))
    buf = io.BytesIO()
    patched_img.save(buf, format="PNG")
    out_parent = output_path.parent.resolve()
    out_parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(out_parent / output_path.name, buf.getvalue(), out_parent)
    return telemetry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reef_pil_fix.py",
        description="Zero-OpenCV surgical Pillow touch-up CLI for 1 residual deletion ghost or typo.",
    )
    parser.add_argument("--in", dest="input_path", required=True, help="Existing edited PNG path.")
    parser.add_argument("--out", dest="output_path", required=True, help="Destination patched PNG path.")
    parser.add_argument("--mode", choices=["erase", "replace"], required=True, help="Surgical patch mode.")
    parser.add_argument("--box", required=True, help="Target patch region x0,y0,x1,y1.")
    parser.add_argument("--normalized", action="store_true", help="Interpret box coordinates on 0-1000 scale.")
    parser.add_argument("--text", default=None, help="Replacement text (required for --mode replace).")
    parser.add_argument("--font-rules", default=None, help="Optional font_rules.json path.")
    parser.add_argument("--color", default=None, help="Optional #RRGGBB text color (validated against WCAG >= 3.0).")
    parser.add_argument("--font-size", type=int, default=None, help="Optional font size in px.")
    parser.add_argument("--align", choices=["left", "center", "right"], default="center", help="Horizontal text alignment.")
    parser.add_argument("--border-sample-px", type=int, default=6, help="Border ring width sampled for background infill.")
    parser.add_argument("--report", default=None, help="Optional path to save JSON patch telemetry.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        parts = [float(p.strip()) for p in str(args.box).split(",") if p.strip() != ""]
        if len(parts) != 4:
            raise ValueError("Box must contain exactly 4 comma-separated numbers: x0,y0,x1,y1")
        telemetry = apply_surgical_pil_fix(
            input_path=Path(args.input_path),
            output_path=Path(args.output_path),
            mode=args.mode,
            box=(parts[0], parts[1], parts[2], parts[3]),
            normalized=bool(args.normalized),
            text=args.text,
            font_rules_path=Path(args.font_rules) if args.font_rules else None,
            color_override=args.color,
            font_size=args.font_size,
            align=args.align,
            border_sample_px=int(args.border_sample_px),
        )
        if args.report:
            rp_raw = Path(args.report)
            if rp_raw.is_symlink() or rp_raw.parent.is_symlink():
                raise ContractSecurityError("Report path or parent must not be a symlink: " + str(rp_raw))
            rp_parent = rp_raw.parent.resolve()
            rp_parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(rp_parent / rp_raw.name, telemetry, rp_parent)
        print(json.dumps(telemetry, indent=2, ensure_ascii=False))
        return 0
    except ContractSecurityError as exc:
        print(json.dumps({"status": "error", "error_code": "SECURITY_VIOLATION", "message": str(exc)}, indent=2))
        return 3
    except MissingDependencyError as exc:
        print(json.dumps({"status": "error", "error_code": "MISSING_DEPENDENCY", "message": str(exc)}, indent=2))
        return 4
    except Exception as exc:
        print(json.dumps({"status": "error", "error_code": "PATCH_ERROR", "message": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
