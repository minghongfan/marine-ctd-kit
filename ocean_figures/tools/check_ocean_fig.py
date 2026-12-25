import sys; sys.dont_write_bytecode = True
"""Independent publication figure verifier for ocean-fig-craft.

Audits PNG resolution (>= 300 DPI), vector PDF integrity, SVG clipped/overlapping
text bounding boxes, Okabe-Ito/WCAG/CVD/monochrome color safety, zero-baseline bar
compliance, explicit error-bar definition & n disclosure, and raw-data consistency
via SHA-256 data_hash and independently recomputed summary statistics.
"""

import argparse
import json
import math
import re
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.color_audit import audit_palette, parse_color, rgb_to_hex
from core.io_utils import (
    PathSecurityError,
    atomic_write_json,
    compute_canonical_data_hash,
    compute_file_sha256,
    ensure_safe_path,
    load_tabular_data,
    read_png_info_stdlib,
)
from core.plot_spec import VALID_ERROR_TYPES, summarize_panel_data

try:
    from PIL import Image as _PILImage
    HAS_PIL = True
except ImportError:
    _PILImage = None
    HAS_PIL = False

try:
    import pymupdf as _pymupdf
    HAS_PYMUPDF = True
except ImportError:
    _pymupdf = None
    HAS_PYMUPDF = False


_LENGTH_RE = re.compile(r"^\s*([-+]?[\d.]+)\s*(pt|px|in|mm|cm|)?\s*$", re.IGNORECASE)
_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_STYLE_FONT_SIZE_RE = re.compile(r"font-size\s*:\s*([\d.]+)")
_STYLE_FONT_SHORT_RE = re.compile(r"font\s*:\s*(?:[a-zA-Z0-9-]+\s+)*?([\d.]+)\s*(?:px|pt)")
_STYLE_ANCHOR_RE = re.compile(r"text-anchor\s*:\s*([a-zA-Z]+)")
_STYLE_FILL_RE = re.compile(r"(?:^|;)\s*fill\s*:\s*([^;]+)")
_STYLE_STROKE_RE = re.compile(r"(?:^|;)\s*stroke\s*:\s*([^;]+)")
_STYLE_OPACITY_RE = re.compile(r"(?:^|;)\s*(?:fill-opacity|opacity)\s*:\s*([\d.]+)")

_NEUTRAL_COLORS = {
    "#FFFFFF", "#000000", "#1A1A1A", "#333333", "#666666", "#808080",
    "#999999", "#B0B0B0", "#CCCCCC", "#D9D9D9", "#E0E0E0", "#F5F5F5",
}


def _to_points(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = _LENGTH_RE.match(val)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "pt").lower()
    if unit == "in":
        return num * 72.0
    if unit == "cm":
        return num * (72.0 / 2.54)
    if unit == "mm":
        return num * (72.0 / 25.4)
    if unit == "px":
        return num * 0.75
    return num


def _mat_mul(m1: Tuple[float, ...], m2: Tuple[float, ...]) -> Tuple[float, ...]:
    """Multiply two 2D affine matrices (a, b, c, d, e, f)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_mat(mat: Tuple[float, ...], x: float, y: float) -> Tuple[float, float]:
    a, b, c, d, e, f = mat
    return (a * x + c * y + e, b * x + d * y + f)


def _parse_transform(tstr: Optional[str]) -> Tuple[float, ...]:
    """Parse SVG transform attribute into a 2D affine matrix."""
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not tstr:
        return mat
    for name, raw_args in _TRANSFORM_RE.findall(tstr):
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw_args)]
        fn = name.lower()
        cur = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if fn == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            cur = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fn == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            cur = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            co = math.cos(rad)
            si = math.sin(rad)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                t1 = (1.0, 0.0, 0.0, 1.0, cx, cy)
                rot = (co, si, -si, co, 0.0, 0.0)
                t2 = (1.0, 0.0, 0.0, 1.0, -cx, -cy)
                cur = _mat_mul(_mat_mul(t1, rot), t2)
            else:
                cur = (co, si, -si, co, 0.0, 0.0)
        elif fn == "matrix" and len(nums) == 6:
            cur = tuple(nums)
        mat = _mat_mul(mat, cur)
    return mat


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def audit_svg_file(svg_path: Path) -> Dict[str, Any]:
    """Parse SVG XML to audit viewBox, metadata, clipped/overlapping text, and colors."""
    errors: List[str] = []
    warnings: List[str] = []

    raw = svg_path.read_bytes().decode("utf-8-sig")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return {"passed": False, "errors": ["Malformed SVG XML: {}".format(exc)], "warnings": []}

    if _strip_ns(root.tag).lower() != "svg":
        return {"passed": False, "errors": ["Root element is not <svg>."], "warnings": []}

    # Determine viewBox canvas bounds
    vb_attr = root.attrib.get("viewBox")
    if vb_attr:
        vb_nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", vb_attr)]
        if len(vb_nums) == 4:
            vb_x, vb_y, vb_w, vb_h = vb_nums
        else:
            vb_x, vb_y, vb_w, vb_h = 0.0, 0.0, _to_points(root.attrib.get("width")) or 576.0, _to_points(root.attrib.get("height")) or 384.0
    else:
        vb_x, vb_y = 0.0, 0.0
        vb_w = _to_points(root.attrib.get("width")) or 576.0
        vb_h = _to_points(root.attrib.get("height")) or 384.0

    if vb_w <= 10.0 or vb_h <= 10.0:
        errors.append("Degenerate SVG canvas dimensions: {} x {}".format(vb_w, vb_h))

    metadata: Dict[str, str] = {}
    text_boxes: List[Dict[str, Any]] = []
    extracted_colors: List[str] = []
    all_text_strings: List[str] = []

    def _walk(elem: ET.Element, parent_mat: Tuple[float, ...]) -> None:
        tag = _strip_ns(elem.tag).lower()
        local_mat = _mat_mul(parent_mat, _parse_transform(elem.attrib.get("transform")))

        if tag == "metadata":
            for child in elem.iter():
                ctag = _strip_ns(child.tag).lower()
                if ctag == "item" and "key" in child.attrib:
                    metadata[child.attrib["key"]] = (child.text or "").strip()
            return

        if tag in {"defs", "clippath", "style"}:
            return

        # Collect graphical colors (ignoring low-opacity fills like CI ribbons & gridlines)
        if tag in {"rect", "path", "circle", "polyline", "polygon", "line"}:
            style_str = elem.attrib.get("style", "")
            op_m = _STYLE_OPACITY_RE.search(style_str)
            opacity = float(op_m.group(1)) if op_m else float(elem.attrib.get("fill-opacity", elem.attrib.get("opacity", "1.0")))
            if opacity >= 0.4:
                for attr_name, regex in (("fill", _STYLE_FILL_RE), ("stroke", _STYLE_STROKE_RE)):
                    cval = elem.attrib.get(attr_name)
                    if not cval:
                        m_st = regex.search(style_str)
                        if m_st:
                            cval = m_st.group(1).strip()
                    if cval and cval.lower() not in {"none", "transparent", "currentcolor"} and not cval.startswith("url("):
                        try:
                            hx = rgb_to_hex(parse_color(cval))
                            if hx not in _NEUTRAL_COLORS and hx not in extracted_colors:
                                extracted_colors.append(hx)
                        except ValueError:
                            pass

        if tag == "text":
            txt = "".join(elem.itertext()).strip()
            if txt:
                all_text_strings.append(txt)
                style_str = elem.attrib.get("style", "")
                fs = 10.0
                if "font-size" in elem.attrib:
                    m_fs = re.search(r"([\d.]+)", elem.attrib["font-size"])
                    if m_fs:
                        fs = float(m_fs.group(1))
                else:
                    m_fs = _STYLE_FONT_SIZE_RE.search(style_str) or _STYLE_FONT_SHORT_RE.search(style_str)
                    if m_fs:
                        fs = float(m_fs.group(1))
                # Matplotlib emits px inside style while viewBox is in pt (1px = 0.75pt)
                if "px" in style_str and "pt" not in style_str:
                    fs_pt = fs * 0.75
                else:
                    fs_pt = fs

                anchor = elem.attrib.get("text-anchor")
                if not anchor:
                    m_an = _STYLE_ANCHOR_RE.search(style_str)
                    anchor = m_an.group(1).lower() if m_an else "start"
                else:
                    anchor = anchor.lower()

                tx = float(elem.attrib.get("x", "0") or "0")
                ty = float(elem.attrib.get("y", "0") or "0")

                est_w = max(fs_pt * 0.6, len(txt) * fs_pt * 0.52)
                est_h = fs_pt * 0.96
                if anchor == "middle":
                    x0, x1 = tx - est_w * 0.5, tx + est_w * 0.5
                elif anchor == "end":
                    x0, x1 = tx - est_w, tx
                else:
                    x0, x1 = tx, tx + est_w
                y0, y1 = ty - est_h * 0.78, ty + est_h * 0.22

                corners = [
                    _apply_mat(local_mat, x0, y0),
                    _apply_mat(local_mat, x1, y0),
                    _apply_mat(local_mat, x1, y1),
                    _apply_mat(local_mat, x0, y1),
                ]
                bx0 = min(c[0] for c in corners)
                by0 = min(c[1] for c in corners)
                bx1 = max(c[0] for c in corners)
                by1 = max(c[1] for c in corners)
                text_boxes.append({
                    "text": txt,
                    "bbox": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                    "font_size_pt": round(fs_pt, 2),
                })

        for child in elem:
            _walk(child, local_mat)

    _walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0))

    # 1. Check clipped text bounding boxes against viewBox
    tol = 2.5
    clipped: List[Dict[str, Any]] = []
    for tb in text_boxes:
        bx0, by0, bx1, by1 = tb["bbox"]
        if bx0 < (vb_x - tol) or by0 < (vb_y - tol) or bx1 > (vb_x + vb_w + tol) or by1 > (vb_y + vb_h + tol):
            clipped.append(tb)
            errors.append(
                "Clipped SVG text {!r} bbox {} outside viewBox [{}, {}, {}, {}]".format(
                    tb["text"], tb["bbox"], round(vb_x, 1), round(vb_y, 1), round(vb_x + vb_w, 1), round(vb_y + vb_h, 1)
                )
            )

    # 2. Check overlapping text bounding boxes
    overlaps: List[Dict[str, Any]] = []
    for i in range(len(text_boxes)):
        b1 = text_boxes[i]["bbox"]
        area1 = max(1e-6, (b1[2] - b1[0]) * (b1[3] - b1[1]))
        for j in range(i + 1, len(text_boxes)):
            b2 = text_boxes[j]["bbox"]
            ix = min(b1[2], b2[2]) - max(b1[0], b2[0])
            iy = min(b1[3], b2[3]) - max(b1[1], b2[1])
            if ix > 2.0 and iy > 2.0:
                area2 = max(1e-6, (b2[2] - b2[0]) * (b2[3] - b2[1]))
                inter = ix * iy
                ratio = inter / min(area1, area2)
                if ratio >= 0.15:
                    overlaps.append({
                        "text_a": text_boxes[i]["text"],
                        "text_b": text_boxes[j]["text"],
                        "overlap_ratio": round(ratio, 3),
                    })
                    errors.append(
                        "Overlapping SVG text boxes: {!r} and {!r} (overlap ratio {:.2f})".format(
                            text_boxes[i]["text"], text_boxes[j]["text"], ratio
                        )
                    )

    if len(text_boxes) == 0:
        errors.append("SVG contains zero editable <text> elements (possible path-outlined or empty SVG).")

    return {
        "passed": len(errors) == 0,
        "viewBox": [round(vb_x, 2), round(vb_y, 2), round(vb_w, 2), round(vb_h, 2)],
        "text_count": len(text_boxes),
        "clipped_texts": clipped,
        "overlapping_texts": overlaps,
        "metadata": metadata,
        "extracted_colors": extracted_colors,
        "all_text": " ".join(all_text_strings),
        "errors": errors,
        "warnings": warnings,
    }


def audit_png_file(png_path: Path, expected_data_hash: str, min_dpi: float = 300.0) -> Dict[str, Any]:
    """Independently verify PNG integrity, >= 300 DPI resolution, and data_hash metadata."""
    errors: List[str] = []
    warnings: List[str] = []

    info = read_png_info_stdlib(png_path)
    if not info.get("valid_png"):
        return {"passed": False, "errors": ["Invalid PNG file: {}".format(info.get("error"))], "warnings": [], "info": info}

    dpi_x = info.get("dpi_x")
    dpi_y = info.get("dpi_y")
    width = int(info.get("width", 0))
    height = int(info.get("height", 0))

    # Optional cross-check with Pillow if installed
    if HAS_PIL and _PILImage is not None:
        try:
            with _PILImage.open(str(png_path)) as im:
                im_dpi = im.info.get("dpi")
                if dpi_x is None and isinstance(im_dpi, (tuple, list)) and len(im_dpi) == 2:
                    dpi_x = round(float(im_dpi[0]), 2)
                    dpi_y = round(float(im_dpi[1]), 2)
        except Exception as exc:
            warnings.append("PIL cross-check warning: {}".format(exc))

    if dpi_x is None or dpi_y is None:
        errors.append("PNG is missing pHYs resolution metadata; cannot verify >= {} DPI.".format(int(min_dpi)))
    else:
        if dpi_x < (min_dpi - 0.5) or dpi_y < (min_dpi - 0.5):
            errors.append(
                "PNG resolution too low: {:.1f} x {:.1f} DPI < {} DPI required.".format(dpi_x, dpi_y, int(min_dpi))
            )

    if width < 600 or height < 400:
        errors.append("PNG pixel dimensions too small for publication figure: {}x{} px.".format(width, height))

    png_hash = (info.get("metadata") or {}).get("data_hash")
    if not png_hash:
        errors.append("PNG tEXt metadata missing canonical data_hash.")
    elif png_hash != expected_data_hash:
        errors.append("PNG data_hash mismatch: {} != {}".format(png_hash, expected_data_hash))

    return {
        "passed": len(errors) == 0,
        "width": width,
        "height": height,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "png_data_hash": png_hash,
        "errors": errors,
        "warnings": warnings,
    }


def audit_pdf_file(pdf_path: Path, expected_data_hash: str) -> Dict[str, Any]:
    """Independently inspect vector PDF structure, streams, and metadata."""
    errors: List[str] = []
    warnings: List[str] = []
    raw = pdf_path.read_bytes()

    if not raw.startswith(b"%PDF-"):
        return {"passed": False, "errors": ["Invalid PDF header (missing %PDF-)."], "warnings": []}
    if b"%%EOF" not in raw[-1024:]:
        errors.append("PDF missing %%EOF trailer.")
    if b"/Type /Page" not in raw and b"/Type/Page" not in raw:
        errors.append("PDF missing /Type /Page object.")

    # Decompress FlateDecode streams to verify genuine vector operators (m, l, re, BT/ET, etc.)
    vector_ops_found = False
    stream_re = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
    op_pattern = re.compile(rb"\b(?:BT|ET|Tf|Tj|TJ|re|m|l|c|S|f|RG|rg)\b")

    for match in stream_re.finditer(raw):
        chunk = match.group(1)
        decoded = chunk
        try:
            decoded = zlib.decompress(chunk)
        except zlib.error:
            pass
        if op_pattern.search(decoded):
            vector_ops_found = True
            break

    if not vector_ops_found:
        errors.append("PDF contains no detectable vector graphics or text drawing operators.")

    has_font = (b"/Font" in raw) or (b"/TrueType" in raw) or (b"/Type0" in raw)
    if not has_font:
        warnings.append("PDF does not reference standard /Font dictionaries.")

    if expected_data_hash.encode("ascii") not in raw:
        # PyMuPDF or compressed metadata check if needed
        hash_found = False
        if HAS_PYMUPDF and _pymupdf is not None:
            try:
                doc = _pymupdf.open(str(pdf_path))
                meta = doc.metadata or {}
                joined = " ".join(str(v) for v in meta.values())
                if expected_data_hash in joined:
                    hash_found = True
                doc.close()
            except Exception:
                pass
        if not hash_found:
            warnings.append("PDF Info dictionary does not expose raw data_hash in plaintext.")

    page_count = len(re.findall(rb"/Type\s*/Page\b", raw))
    if page_count == 0:
        page_count = 1 if (b"/Type /Page" in raw or b"/Type/Page" in raw) else 0

    return {
        "passed": len(errors) == 0,
        "byte_size": len(raw),
        "page_count": page_count,
        "vector_operators_detected": vector_ops_found,
        "has_font_resources": has_font,
        "errors": errors,
        "warnings": warnings,
    }


def _approx_equal(a: float, b: float, rel_tol: float = 1e-4, abs_tol: float = 1e-5) -> bool:
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def audit_raw_data_consistency(
    manifest: Dict[str, Any],
    source_path: Path,
) -> Dict[str, Any]:
    """Independently re-read raw dataset and verify SHA-256 hash + every plotted numeric value."""
    errors: List[str] = []
    warnings: List[str] = []

    cols, rows = load_tabular_data(source_path)
    actual_data_hash = compute_canonical_data_hash(cols, rows)
    actual_file_sha = compute_file_sha256(source_path)

    manifest_hash = manifest.get("data_hash")
    manifest_file_sha = manifest.get("source_file_sha256")

    if manifest_hash != actual_data_hash:
        errors.append(
            "Raw-data canonical data_hash mismatch: manifest={} vs recomputed={}".format(
                manifest_hash, actual_data_hash
            )
        )
    if manifest_file_sha and manifest_file_sha != actual_file_sha:
        errors.append(
            "Raw source file SHA-256 mismatch: manifest={} vs file={}".format(
                manifest_file_sha, actual_file_sha
            )
        )

    # Independently recompute panel statistics and compare every plotted numeric value
    checked_values = 0
    for p_entry in (manifest.get("panels") or []):
        panel_spec = {
            "chart_type": p_entry["chart_type"],
            "x_col": p_entry["x_col"],
            "y_col": p_entry["y_col"],
            "group_col": p_entry.get("group_col"),
            "error_type": p_entry.get("error_type"),
            "show_error_bars": bool(p_entry.get("show_error_bars", False)),
            "show_trendline": bool((p_entry.get("summary") or {}).get("regressions")),
        }
        try:
            recomputed = summarize_panel_data(panel_spec, rows)
        except Exception as exc:
            errors.append("Failed to recompute panel {} from raw data: {}".format(p_entry.get("panel_index"), exc))
            continue

        recorded = p_entry.get("summary") or {}
        rec_series = recorded.get("series") or {}
        exp_series = recomputed.get("series") or {}

        if sorted(rec_series.keys()) != sorted(exp_series.keys()):
            errors.append(
                "Panel {} group keys differ from raw data: {} vs {}".format(
                    p_entry.get("panel_index"), sorted(rec_series.keys()), sorted(exp_series.keys())
                )
            )
            continue

        for grp, exp_items in exp_series.items():
            rec_items = rec_series.get(grp) or []
            if len(rec_items) != len(exp_items):
                errors.append(
                    "Panel {} group {!r} point count mismatch: {} vs {}".format(
                        p_entry.get("panel_index"), grp, len(rec_items), len(exp_items)
                    )
                )
                continue
            for idx, (rec_pt, exp_pt) in enumerate(zip(rec_items, exp_items)):
                for metric in ("center", "mean", "median", "err_lo", "err_hi", "x", "y", "n"):
                    if metric in exp_pt and metric in rec_pt:
                        ev = exp_pt[metric]
                        rv = rec_pt[metric]
                        if isinstance(ev, (int, float)) and isinstance(rv, (int, float)):
                            checked_values += 1
                            if not _approx_equal(float(rv), float(ev)):
                                errors.append(
                                    "Plotted value drift in panel {} group {!r}[{}].{}: manifest={} vs raw={}".format(
                                        p_entry.get("panel_index"), grp, idx, metric, rv, ev
                                    )
                                )

    return {
        "passed": len(errors) == 0,
        "actual_data_hash": actual_data_hash,
        "actual_file_sha256": actual_file_sha,
        "checked_numeric_values": checked_values,
        "errors": errors,
        "warnings": warnings,
    }


def verify_ocean_figure(
    manifest_path: Union[str, Path],
    source_data_override: Optional[Union[str, Path]] = None,
    min_dpi: float = 300.0,
    require_all_formats: bool = False,
) -> Dict[str, Any]:
    """Run all independent verification checks against figure artifacts and raw source data."""
    safe_manifest = ensure_safe_path(manifest_path, allow_missing=False)
    fig_dir = safe_manifest.parent
    manifest = json.loads(safe_manifest.read_bytes().decode("utf-8-sig"))

    errors: List[str] = []
    warnings: List[str] = []
    checks: Dict[str, Any] = {}

    # Locate raw source dataset
    if source_data_override is not None:
        src_path = ensure_safe_path(source_data_override, allow_missing=False)
    else:
        raw_src = manifest.get("source_data")
        if not raw_src:
            raise ValueError("Manifest missing 'source_data' and no --data override provided.")
        cand = Path(str(raw_src))
        if not cand.is_absolute():
            cand = fig_dir / cand
        src_path = ensure_safe_path(cand, allow_missing=False)

    # 1. Raw-data hash & plotted value numerical consistency
    data_check = audit_raw_data_consistency(manifest, src_path)
    checks["raw_data_consistency"] = data_check
    errors.extend(data_check["errors"])
    warnings.extend(data_check["warnings"])
    actual_data_hash = data_check["actual_data_hash"]

    # 2. SVG integrity + clipped/overlapping text + embedded data_hash
    formats = manifest.get("formats") or {}
    svg_name = formats.get("svg")
    svg_check: Dict[str, Any] = {"passed": False, "errors": ["SVG file missing in manifest."], "warnings": []}
    if svg_name:
        svg_path = ensure_safe_path(fig_dir / svg_name, allowed_root=fig_dir, allow_missing=False)
        svg_check = audit_svg_file(svg_path)
        svg_hash = (svg_check.get("metadata") or {}).get("data_hash")
        if not svg_hash:
            svg_check["errors"].append("SVG <metadata> missing canonical data_hash.")
            svg_check["passed"] = False
        elif svg_hash != actual_data_hash:
            svg_check["errors"].append("SVG data_hash mismatch: {} != {}".format(svg_hash, actual_data_hash))
            svg_check["passed"] = False
    checks["svg_integrity"] = svg_check
    errors.extend(svg_check["errors"])
    warnings.extend(svg_check["warnings"])

    # 3. PNG >= 300 DPI + metadata verification
    is_fallback = bool(manifest.get("matplotlib_fallback", False))
    png_name = formats.get("png")
    if png_name:
        png_path = ensure_safe_path(fig_dir / png_name, allowed_root=fig_dir, allow_missing=False)
        png_check = audit_png_file(png_path, expected_data_hash=actual_data_hash, min_dpi=min_dpi)
        checks["png_resolution"] = png_check
        errors.extend(png_check["errors"])
        warnings.extend(png_check["warnings"])
    elif is_fallback and not require_all_formats:
        checks["png_resolution"] = {"passed": True, "skipped_reason": "stdlib_svg_fallback_disclosed"}
        warnings.append("PNG check skipped under honestly disclosed pure-stdlib SVG fallback.")
    else:
        err_msg = "Missing 300 DPI PNG artifact."
        checks["png_resolution"] = {"passed": False, "errors": [err_msg]}
        errors.append(err_msg)

    # 4. Vector PDF verification
    pdf_name = formats.get("pdf")
    if pdf_name:
        pdf_path = ensure_safe_path(fig_dir / pdf_name, allowed_root=fig_dir, allow_missing=False)
        pdf_check = audit_pdf_file(pdf_path, expected_data_hash=actual_data_hash)
        checks["pdf_vector_integrity"] = pdf_check
        errors.extend(pdf_check["errors"])
        warnings.extend(pdf_check["warnings"])
    elif is_fallback and not require_all_formats:
        checks["pdf_vector_integrity"] = {"passed": True, "skipped_reason": "stdlib_svg_fallback_disclosed"}
        warnings.append("PDF check skipped under honestly disclosed pure-stdlib SVG fallback.")
    else:
        err_msg = "Missing vector PDF artifact."
        checks["pdf_vector_integrity"] = {"passed": False, "errors": [err_msg]}
        errors.append(err_msg)

    # 5. Colorblind (CVD) + WCAG 2.1 + Monochrome Luminance Audit
    # Combine declared series colors and any non-neutral colors detected inside the actual SVG
    colors_to_audit: List[str] = []
    for c in (manifest.get("colors_used") or []):
        hx = rgb_to_hex(parse_color(c))
        if hx not in colors_to_audit:
            colors_to_audit.append(hx)
    for c in (svg_check.get("extracted_colors") or []):
        if c not in colors_to_audit:
            colors_to_audit.append(c)

    color_check = audit_palette(
        series_colors=colors_to_audit,
        background=manifest.get("background", "#FFFFFF"),
        text_colors=(manifest.get("text_color", "#1A1A1A"),),
        redundant_encoding=bool(manifest.get("redundant_encoding", False)),
    )
    checks["color_accessibility"] = color_check
    if not color_check["passed"]:
        errors.extend(color_check["violations"])
    warnings.extend(color_check.get("warnings") or [])

    # 6. Zero-baseline bar compliance
    zb_errors: List[str] = []
    panel_bounds = (manifest.get("axis_bounds") or {}).get("panels") or []
    if not panel_bounds and manifest.get("chart_type") == "bar":
        panel_bounds = [{
            "panel_index": 0,
            "chart_type": "bar",
            "ylim": (manifest.get("axis_bounds") or {}).get("ylim"),
        }]
    for pb in panel_bounds:
        if str(pb.get("chart_type", "")).lower() == "bar":
            ylim = pb.get("ylim")
            if not (isinstance(ylim, (list, tuple)) and len(ylim) == 2):
                zb_errors.append("Bar chart panel {} missing axis_bounds.ylim.".format(pb.get("panel_index")))
            else:
                ymin, ymax = float(ylim[0]), float(ylim[1])
                if ymin > 0.0 or ymax < 0.0:
                    zb_errors.append(
                        "Truncated non-zero bar baseline detected in panel {}: ylim=[{}, {}] excludes 0.0.".format(
                            pb.get("panel_index"), ymin, ymax
                        )
                    )
    checks["zero_baseline_bar"] = {"passed": len(zb_errors) == 0, "errors": zb_errors}
    errors.extend(zb_errors)

    # 7. Error-bar definition & n disclosure compliance
    eb_errors: List[str] = []
    eb_spec = manifest.get("error_bar_spec") or {}
    caption_text = ""
    cap_name = manifest.get("caption_file")
    if cap_name:
        cap_path = ensure_safe_path(fig_dir / cap_name, allowed_root=fig_dir, allow_missing=False)
        caption_text = cap_path.read_bytes().decode("utf-8-sig")
    else:
        eb_errors.append("Missing publication caption file in manifest.")

    svg_all_text = svg_check.get("all_text", "")
    n_by_group = eb_spec.get("n_by_group") or {}
    if not isinstance(n_by_group, dict) or len(n_by_group) == 0:
        eb_errors.append("Missing sample-size n_by_group disclosure in error_bar_spec.")
    else:
        for grp, nv in n_by_group.items():
            if not isinstance(nv, int) or nv < 1:
                eb_errors.append("Invalid sample size n={!r} for group {!r}.".format(nv, grp))

    if bool(eb_spec.get("enabled", False)):
        ets = eb_spec.get("error_types")
        if not ets:
            single = eb_spec.get("error_type")
            ets = [single] if isinstance(single, str) and single else (list(single) if isinstance(single, list) else [])
        if not ets:
            eb_errors.append("Error bars enabled but error_type is missing/ambiguous.")
        else:
            for et in ets:
                if str(et).upper() not in VALID_ERROR_TYPES:
                    eb_errors.append("Unrecognized error_type {!r}; must be in {}.".format(et, sorted(VALID_ERROR_TYPES)))
            # Verify explicit disclosure appears in BOTH SVG text and caption
            disclosure_tokens = {"CI95": ("95% CI", "CI95"), "SD": ("SD",), "SEM": ("SEM",), "IQR": ("IQR",)}
            for et in ets:
                toks = disclosure_tokens.get(str(et).upper(), (str(et),))
                if not any(t.lower() in svg_all_text.lower() for t in toks):
                    eb_errors.append("SVG figure text omits explicit error-bar definition ({}).".format("/".join(toks)))
                if caption_text and not any(t.lower() in caption_text.lower() for t in toks):
                    eb_errors.append("Caption omits explicit error-bar definition ({}).".format("/".join(toks)))

        if "n =" not in svg_all_text.lower() and "n=" not in svg_all_text.lower():
            eb_errors.append("SVG figure text omits explicit sample size 'n' disclosure.")
        if caption_text and ("n =" not in caption_text.lower() and "n=" not in caption_text.lower()):
            eb_errors.append("Caption omits explicit sample size 'n' disclosure.")

    checks["error_bar_disclosure"] = {"passed": len(eb_errors) == 0, "errors": eb_errors}
    errors.extend(eb_errors)

    return {
        "schema_version": "1.0.0",
        "passed": len(errors) == 0,
        "manifest_path": str(safe_manifest),
        "source_data_path": str(src_path),
        "data_hash": actual_data_hash,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_ocean_fig.py",
        description="Independent scientific figure verifier for ocean-fig-craft.",
    )
    parser.add_argument("--manifest", required=True, help="Path to figure_manifest.json.")
    parser.add_argument("--data", default=None, help="Optional override path to raw source dataset.")
    parser.add_argument("--min-dpi", type=float, default=300.0, help="Minimum required PNG DPI (default: 300).")
    parser.add_argument("--require-all-formats", action="store_true", help="Require SVG, vector PDF, and 300 DPI PNG even if fallback is flagged.")
    parser.add_argument("--report-out", default=None, help="Optional path to atomically write JSON verification report.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = verify_ocean_figure(
            manifest_path=args.manifest,
            source_data_override=args.data,
            min_dpi=float(args.min_dpi),
            require_all_formats=bool(args.require_all_formats),
        )
        if args.report_out:
            atomic_write_json(args.report_out, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["passed"] else 1
    except (PathSecurityError, FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        err_report = {"passed": False, "errors": [str(exc)], "warnings": []}
        if args.report_out:
            try:
                atomic_write_json(args.report_out, err_report)
            except Exception:
                pass
        print(json.dumps(err_report, indent=2, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
