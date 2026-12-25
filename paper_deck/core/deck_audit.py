import sys; sys.dont_write_bytecode = True

"""Independent PPTX geometry, overlap, negative-bar, raster audit, and bounded micro-shrink repair."""

import io
import json
import math
import shutil
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from core.contract import (
    PathSecurityError,
    atomic_write_bytes,
    atomic_write_json,
    ensure_safe_path,
    make_temp_dir,
    make_warning,
)
from core.deck_layout import restore_template_xml_parts
from core.paper_ingest import read_image_dimensions

try:
    from pptx import Presentation  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore
    from pptx.util import Pt  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    MSO_SHAPE_TYPE = None
    Pt = None
    HAS_PPTX = False

try:
    import pymupdf as fitz  # type: ignore
except ImportError:
    import importlib

    try:
        fitz = importlib.import_module("fitz")
    except ImportError:
        fitz = None
HAS_FITZ = fitz is not None

try:
    from PIL import Image  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    HAS_PIL = False

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False


EMU_PER_INCH = 914400.0
PT_PER_INCH = 72.0
DEFAULT_MIN_READABLE_FONT_PT = 10.5
DEFAULT_TITLE_MIN_FONT_PT = 15.0
DEFAULT_MAX_SHRINK_STEPS = 4
DEFAULT_SHRINK_STEP_PT = 1.0
MAX_ASPECT_DISTORTION = 0.05


def _emu_to_in(emu: Any) -> float:
    return float(emu or 0) / EMU_PER_INCH


def _emu_to_pt(emu: Any) -> float:
    return (float(emu or 0) / EMU_PER_INCH) * PT_PER_INCH


def _shape_bbox_in(shape: Any) -> Tuple[float, float, float, float]:
    """Return (x0, y0, x1, y1) in inches for a python-pptx shape."""
    x0 = _emu_to_in(shape.left)
    y0 = _emu_to_in(shape.top)
    w = _emu_to_in(shape.width)
    h = _emu_to_in(shape.height)
    return (x0, y0, x0 + w, y0 + h)


def _rect_intersection_area(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _rect_area(r: Tuple[float, float, float, float]) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _is_decorative_or_background(shape: Any, slide_w_in: float, slide_h_in: float) -> bool:
    """Identify background canvases, card frames, and thin decorative rules."""
    name = str(getattr(shape, "name", "") or "").lower()
    if name.startswith("bg_"):
        return True

    x0, y0, x1, y1 = _shape_bbox_in(shape)
    w = x1 - x0
    h = y1 - y0
    has_text = bool(getattr(shape, "has_text_frame", False) and (shape.text_frame.text or "").strip())
    is_media = bool(
        getattr(shape, "has_table", False)
        or getattr(shape, "has_chart", False)
        or (MSO_SHAPE_TYPE is not None and shape.shape_type == MSO_SHAPE_TYPE.PICTURE)
    )
    if is_media:
        return False
    # Full-slide backdrop without text.
    if not has_text and w >= slide_w_in * 0.90 and h >= slide_h_in * 0.85:
        return True
    # Thin horizontal/vertical accent lines or stripes without text.
    if not has_text and (h <= 0.16 or w <= 0.16):
        return True
    return False


def _is_cjk_wide(ch: str) -> bool:
    """Return True for CJK / East Asian wide or fullwidth characters (~1.8x-2.0x Latin width)."""
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _char_width_pt(ch: str, base_latin_pt: float) -> float:
    """Estimate single glyph width in points, counting CJK W/F characters at 1.9x Latin width."""
    if _is_cjk_wide(ch):
        return base_latin_pt * 1.9
    if ch.isupper():
        return base_latin_pt * 1.15
    return base_latin_pt


def _tokenize_line_for_wrap(line: str, base_latin_pt: float) -> List[Tuple[str, float, bool]]:
    """Split line into wrappable tokens (ASCII words, single CJK wide chars, and spaces) with pt widths."""
    tokens: List[Tuple[str, float, bool]] = []
    buf: List[str] = []
    buf_w = 0.0

    def _flush() -> None:
        nonlocal buf, buf_w
        if buf:
            tokens.append(("".join(buf), buf_w, False))
            buf = []
            buf_w = 0.0

    for ch in line:
        if ch.isspace():
            _flush()
            if tokens and not tokens[-1][2]:
                tokens.append((" ", base_latin_pt, True))
        elif _is_cjk_wide(ch):
            _flush()
            tokens.append((ch, _char_width_pt(ch, base_latin_pt), False))
        else:
            buf.append(ch)
            buf_w += _char_width_pt(ch, base_latin_pt)
    _flush()
    return tokens


def _estimate_paragraph_lines(text: str, avail_width_pt: float, font_pt: float, is_bold: bool) -> int:
    """Estimate wrapped line count for a paragraph with East Asian W/F 1.9x width accounting."""
    if not text:
        return 1
    if avail_width_pt <= 4.0:
        return max(1, len(text))

    base_latin_pt = max(2.5, font_pt * (0.53 + (0.05 if is_bold else 0.0)))

    total_lines = 0
    for explicit_line in text.split("\n"):
        tokens = _tokenize_line_for_wrap(explicit_line.strip(), base_latin_pt)
        if not tokens:
            total_lines += 1
            continue
        line_count = 1
        cur_w = 0.0
        for tok, tok_w, is_space in tokens:
            if is_space:
                if cur_w > 0.0:
                    cur_w += tok_w
                continue
            if cur_w == 0.0:
                if tok_w > avail_width_pt:
                    extra = int(math.ceil(tok_w / avail_width_pt))
                    line_count += extra - 1
                    rem = tok_w % avail_width_pt
                    cur_w = rem if rem > 0.0 else avail_width_pt
                else:
                    cur_w = tok_w
            elif cur_w + tok_w <= avail_width_pt + 1e-6:
                cur_w += tok_w
            else:
                line_count += 1
                if tok_w > avail_width_pt:
                    extra = int(math.ceil(tok_w / avail_width_pt))
                    line_count += extra - 1
                    rem = tok_w % avail_width_pt
                    cur_w = rem if rem > 0.0 else avail_width_pt
                else:
                    cur_w = tok_w
        total_lines += line_count
    return max(1, total_lines)


def estimate_shape_text_overflow(shape: Any) -> Optional[Dict[str, Any]]:
    """Estimate whether a text-bearing shape overflows its bounding box vertically."""
    if not getattr(shape, "has_text_frame", False):
        return None
    tf = shape.text_frame
    full_text = (tf.text or "").strip()
    if not full_text:
        return None

    box_w_pt = _emu_to_pt(shape.width)
    box_h_pt = _emu_to_pt(shape.height)
    ml_pt = _emu_to_pt(tf.margin_left) if tf.margin_left is not None else 7.2
    mr_pt = _emu_to_pt(tf.margin_right) if tf.margin_right is not None else 7.2
    mt_pt = _emu_to_pt(tf.margin_top) if tf.margin_top is not None else 3.6
    mb_pt = _emu_to_pt(tf.margin_bottom) if tf.margin_bottom is not None else 3.6

    avail_w = max(8.0, box_w_pt - ml_pt - mr_pt)
    avail_h = max(8.0, box_h_pt - mt_pt - mb_pt)

    est_h = 0.0
    min_pt: Optional[float] = None
    max_pt: Optional[float] = None
    paragraphs = list(tf.paragraphs)

    for p_idx, para in enumerate(paragraphs):
        p_text = para.text or ""
        run_pts: List[float] = []
        any_bold = False
        for r in para.runs:
            if r.font.size is not None:
                run_pts.append(float(r.font.size.pt))
            if r.font.bold:
                any_bold = True
        if not run_pts and para.font.size is not None:
            run_pts.append(float(para.font.size.pt))
        if para.font.bold:
            any_bold = True

        eff_pt = max(run_pts) if run_pts else 14.0
        cur_min = min(run_pts) if run_pts else eff_pt
        min_pt = cur_min if min_pt is None else min(min_pt, cur_min)
        max_pt = eff_pt if max_pt is None else max(max_pt, eff_pt)

        lines = _estimate_paragraph_lines(p_text, avail_w, eff_pt, any_bold)
        est_h += lines * (eff_pt * 1.24)
        if para.space_before is not None:
            est_h += float(para.space_before.pt)
        if para.space_after is not None and p_idx < len(paragraphs) - 1:
            est_h += float(para.space_after.pt)
        elif p_idx < len(paragraphs) - 1:
            est_h += 3.0

    overflow_pt = max(0.0, est_h - avail_h)
    ratio = est_h / avail_h if avail_h > 0 else 1.0
    is_overflowing = (overflow_pt > 2.5) and (ratio > 1.04)

    return {
        "estimated_height_pt": round(est_h, 2),
        "available_height_pt": round(avail_h, 2),
        "overflow_pt": round(overflow_pt, 2),
        "overflow_ratio": round(ratio, 3),
        "min_font_pt": round(min_pt or 14.0, 2),
        "max_font_pt": round(max_pt or 14.0, 2),
        "is_overflowing": is_overflowing,
    }


def _inspect_chart_negative_bar_safety(chart_shape: Any, slide_idx: int) -> Optional[Dict[str, Any]]:
    """Inspect a native PPTX chart to verify negative bars do not collide with category labels."""
    chart = chart_shape.chart
    has_negative = False
    for series in chart.series:
        for val in series.values:
            try:
                if val is not None and float(val) < 0.0:
                    has_negative = True
                    break
            except (TypeError, ValueError):
                pass
        if has_negative:
            break

    tick_lbl_pos = "nextTo"
    try:
        xml_bytes = ET.tostring(chart._chartSpace, encoding="utf-8")
        root = ET.fromstring(xml_bytes)
        for elem in root.iter():
            if elem.tag.endswith("catAx"):
                for child in elem:
                    if child.tag.endswith("tickLblPos") and "val" in child.attrib:
                        tick_lbl_pos = child.attrib["val"]
                        break
    except Exception:
        pass

    safe = (not has_negative) or (tick_lbl_pos in ("low", "high"))
    if not safe:
        return {
            "slide_index": slide_idx,
            "shape_name": str(chart_shape.name),
            "issue": "negative_bar_label_collision",
            "tick_label_position": tick_lbl_pos,
            "message": "Chart has negative values with category tickLblPos='%s' (expected 'low')."
            % tick_lbl_pos,
        }
    return None


def _inspect_three_line_table(table_shape: Any, slide_idx: int) -> Dict[str, Any]:
    """Verify academic 3-line table border structure directly from saved DrawingML XML."""
    tbl = table_shape.table
    n_rows = len(tbl.rows)
    n_cols = len(tbl.columns)
    has_top_rule = False
    has_header_rule = False
    has_bottom_rule = False
    vertical_borders_suppressed = True

    def _side_state(cell: Any, side: str) -> str:
        tcPr = cell._tc.find("{http://schemas.openxmlformats.org/drawingml/2006/main}tcPr")
        if tcPr is None:
            return "unset"
        ln = tcPr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}%s" % side)
        if ln is None:
            return "unset"
        if ln.find("{http://schemas.openxmlformats.org/drawingml/2006/main}noFill") is not None:
            return "none"
        if ln.find("{http://schemas.openxmlformats.org/drawingml/2006/main}solidFill") is not None:
            return "solid"
        return "other"

    if n_rows >= 2 and n_cols >= 1:
        has_top_rule = all(_side_state(tbl.cell(0, c), "lnT") == "solid" for c in range(n_cols))
        has_header_rule = all(_side_state(tbl.cell(0, c), "lnB") == "solid" for c in range(n_cols))
        has_bottom_rule = all(
            _side_state(tbl.cell(n_rows - 1, c), "lnB") == "solid" for c in range(n_cols)
        )
        for r in range(n_rows):
            for c in range(n_cols):
                if _side_state(tbl.cell(r, c), "lnL") == "solid" or _side_state(
                    tbl.cell(r, c), "lnR"
                ) == "solid":
                    vertical_borders_suppressed = False
                    break

    return {
        "slide_index": slide_idx,
        "shape_name": str(table_shape.name),
        "rows": n_rows,
        "cols": n_cols,
        "is_three_line_compliant": bool(
            has_top_rule and has_header_rule and has_bottom_rule and vertical_borders_suppressed
        ),
        "has_top_rule": has_top_rule,
        "has_header_rule": has_header_rule,
        "has_bottom_rule": has_bottom_rule,
        "vertical_borders_suppressed": vertical_borders_suppressed,
    }


def _collect_slide_all_text(slide: Any) -> str:
    """Gather all visible slide text, table cell text, chart XML strings, and speaker notes."""
    chunks: List[str] = []
    for sh in slide.shapes:
        if getattr(sh, "has_text_frame", False):
            chunks.append(sh.text_frame.text or "")
        if getattr(sh, "has_table", False):
            for row in sh.table.rows:
                for cell in row.cells:
                    chunks.append(cell.text or "")
        if getattr(sh, "has_chart", False):
            try:
                xml_text = "".join(sh.chart._chartSpace.itertext())
                chunks.append(xml_text)
            except Exception:
                pass
    try:
        if slide.has_notes_slide:
            chunks.append(slide.notes_slide.notes_text_frame.text or "")
    except Exception:
        pass
    return "\n".join(chunks)


def inspect_pptx_geometry(
    deck_path: Path,
    case_id: Optional[str] = None,
    max_aspect_distortion: float = MAX_ASPECT_DISTORTION,
) -> Dict[str, Any]:
    """Independently inspect a saved .pptx file for geometry, overlaps, overflow, charts, tables, and leaks."""
    if not HAS_PPTX or Presentation is None:
        return {
            "status": "degraded",
            "pptx_available": False,
            "slide_count": 0,
            "dimensions_in": [0.0, 0.0],
            "is_16_9": False,
            "overlaps": [],
            "clipping": [],
            "text_overflows": [],
            "aspect_distortions": [],
            "chart_issues": [],
            "table_checks": [],
            "hard_failures": [],
            "warnings": [
                make_warning(
                    "python_pptx_unavailable",
                    "python-pptx is not installed; skipped PPTX geometry inspection.",
                    location=str(deck_path),
                )
            ],
            "summary": {
                "overlap_count": 0,
                "clipping_count": 0,
                "overflow_count": 0,
                "total_overflow_pt": 0.0,
                "aspect_violation_count": 0,
                "chart_issue_count": 0,
                "hard_failure_count": 0,
            },
        }

    p = Path(deck_path)
    if p.is_symlink():
        raise PathSecurityError("Refusing to audit symlink deck: %s" % str(p))

    prs = Presentation(str(p.resolve()))
    slide_w = round(_emu_to_in(prs.slide_width), 3)
    slide_h = round(_emu_to_in(prs.slide_height), 3)
    is_16_9 = abs((slide_w / slide_h) - (16.0 / 9.0)) < 0.03 if slide_h > 0 else False

    overlaps: List[Dict[str, Any]] = []
    clipping: List[Dict[str, Any]] = []
    text_overflows: List[Dict[str, Any]] = []
    aspect_distortions: List[Dict[str, Any]] = []
    chart_issues: List[Dict[str, Any]] = []
    table_checks: List[Dict[str, Any]] = []
    hard_failures: List[str] = []
    warnings: List[Dict[str, Any]] = []

    if not is_16_9:
        warnings.append(
            make_warning(
                "non_widescreen_aspect",
                "Deck dimensions %.3f x %.3f in deviate from 16:9 widescreen." % (slide_w, slide_h),
            )
        )

    cid_clean = str(case_id).strip() if case_id and str(case_id).strip() else None

    for s_idx, slide in enumerate(prs.slides, start=1):
        # 1. Anti-leak case_id scan across visible shapes, tables, charts, and speaker notes.
        if cid_clean:
            all_slide_text = _collect_slide_all_text(slide)
            if cid_clean.lower() in all_slide_text.lower():
                hard_failures.append(
                    "case_id_leak: internal case_id '%s' detected on slide %d" % (cid_clean, s_idx)
                )

        fg_shapes: List[Tuple[int, Any, Tuple[float, float, float, float]]] = []

        for sh_idx, sh in enumerate(slide.shapes):
            bbox = _shape_bbox_in(sh)
            is_bg = _is_decorative_or_background(sh, slide_w, slide_h)

            # 2. Edge-clipping check.
            if (
                bbox[0] < -0.02
                or bbox[1] < -0.02
                or bbox[2] > slide_w + 0.02
                or bbox[3] > slide_h + 0.02
            ):
                clipping.append(
                    {
                        "slide_index": s_idx,
                        "shape_index": sh_idx,
                        "shape_name": str(sh.name),
                        "bbox_in": [round(v, 3) for v in bbox],
                        "slide_dims_in": [slide_w, slide_h],
                    }
                )

            if not is_bg:
                fg_shapes.append((sh_idx, sh, bbox))

            # 3. Text overflow estimation on text-bearing foreground shapes.
            if not is_bg and getattr(sh, "has_text_frame", False):
                ov = estimate_shape_text_overflow(sh)
                if ov is not None and ov["is_overflowing"]:
                    text_overflows.append(
                        {
                            "slide_index": s_idx,
                            "shape_index": sh_idx,
                            "shape_name": str(sh.name),
                            "overflow_pt": ov["overflow_pt"],
                            "overflow_ratio": ov["overflow_ratio"],
                            "min_font_pt": ov["min_font_pt"],
                            "max_font_pt": ov["max_font_pt"],
                            "estimated_height_pt": ov["estimated_height_pt"],
                            "available_height_pt": ov["available_height_pt"],
                        }
                    )

            # 4. Figure aspect ratio fidelity check (<= 5% distortion).
            if MSO_SHAPE_TYPE is not None and sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    nat_w, nat_h = read_image_dimensions(sh.image.blob)
                    placed_w = bbox[2] - bbox[0]
                    placed_h = bbox[3] - bbox[1]
                    if nat_w > 0 and nat_h > 0 and placed_w > 0 and placed_h > 0:
                        nat_ar = float(nat_w) / float(nat_h)
                        placed_ar = placed_w / placed_h
                        dist = abs(placed_ar - nat_ar) / nat_ar
                        if dist > max_aspect_distortion:
                            aspect_distortions.append(
                                {
                                    "slide_index": s_idx,
                                    "shape_index": sh_idx,
                                    "shape_name": str(sh.name),
                                    "natural_aspect": round(nat_ar, 4),
                                    "placed_aspect": round(placed_ar, 4),
                                    "distortion": round(dist, 4),
                                    "limit": max_aspect_distortion,
                                }
                            )
                except Exception as exc:
                    warnings.append(
                        make_warning(
                            "picture_inspection_warning",
                            "Could not inspect embedded image on slide %d: %s" % (s_idx, exc),
                            location="slide:%d" % s_idx,
                        )
                    )

            # 5. Native chart negative-bar safety check.
            if getattr(sh, "has_chart", False):
                c_issue = _inspect_chart_negative_bar_safety(sh, s_idx)
                if c_issue is not None:
                    chart_issues.append(c_issue)

            # 6. Three-line academic table compliance check.
            if getattr(sh, "has_table", False):
                table_checks.append(_inspect_three_line_table(sh, s_idx))

        # 7. Pairwise overlap detection among foreground shapes on the slide.
        for i in range(len(fg_shapes)):
            idx_a, sh_a, box_a = fg_shapes[i]
            area_a = _rect_area(box_a)
            for j in range(i + 1, len(fg_shapes)):
                idx_b, sh_b, box_b = fg_shapes[j]
                area_b = _rect_area(box_b)
                inter = _rect_intersection_area(box_a, box_b)
                if inter <= 0.02:
                    continue

                # Ignore legitimate non-text container box completely enclosing a single child element.
                min_area = min(area_a, area_b)
                a_has_txt = bool(
                    getattr(sh_a, "has_text_frame", False) and (sh_a.text_frame.text or "").strip()
                )
                b_has_txt = bool(
                    getattr(sh_b, "has_text_frame", False) and (sh_b.text_frame.text or "").strip()
                )
                a_is_media = bool(
                    getattr(sh_a, "has_table", False)
                    or getattr(sh_a, "has_chart", False)
                    or (MSO_SHAPE_TYPE is not None and sh_a.shape_type == MSO_SHAPE_TYPE.PICTURE)
                )
                b_is_media = bool(
                    getattr(sh_b, "has_table", False)
                    or getattr(sh_b, "has_chart", False)
                    or (MSO_SHAPE_TYPE is not None and sh_b.shape_type == MSO_SHAPE_TYPE.PICTURE)
                )
                if min_area > 0 and (inter / min_area) >= 0.90:
                    if (not a_has_txt and not a_is_media and area_a > area_b * 1.15) or (
                        not b_has_txt and not b_is_media and area_b > area_a * 1.15
                    ):
                        continue

                overlaps.append(
                    {
                        "slide_index": s_idx,
                        "shape_a_index": idx_a,
                        "shape_a": str(sh_a.name),
                        "shape_b_index": idx_b,
                        "shape_b": str(sh_b.name),
                        "overlap_sq_in": round(inter, 4),
                    }
                )

    total_overflow_pt = round(sum(float(o["overflow_pt"]) for o in text_overflows), 2)

    return {
        "status": "failed" if hard_failures else "completed",
        "pptx_available": True,
        "deck_path": str(p.resolve()),
        "slide_count": len(prs.slides),
        "dimensions_in": [slide_w, slide_h],
        "is_16_9": is_16_9,
        "overlaps": overlaps,
        "clipping": clipping,
        "text_overflows": text_overflows,
        "aspect_distortions": aspect_distortions,
        "chart_issues": chart_issues,
        "table_checks": table_checks,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "summary": {
            "overlap_count": len(overlaps),
            "clipping_count": len(clipping),
            "overflow_count": len(text_overflows),
            "total_overflow_pt": total_overflow_pt,
            "aspect_violation_count": len(aspect_distortions),
            "chart_issue_count": len(chart_issues),
            "hard_failure_count": len(hard_failures),
        },
    }


def _apply_bounded_shrink_step(
    pptx_bytes: bytes,
    target_shapes_by_slide: Dict[int, List[int]],
    min_font_pt: float,
    title_min_font_pt: float,
    shrink_step_pt: float,
) -> Tuple[bytes, bool, int]:
    """Shrink font size by shrink_step_pt on targeted shapes; report whether readability floor was hit."""
    prs = Presentation(io.BytesIO(pptx_bytes))
    floor_breached = False
    runs_modified = 0

    for s_idx, slide in enumerate(prs.slides, start=1):
        target_indices = target_shapes_by_slide.get(s_idx)
        if not target_indices:
            continue
        for sh_idx in target_indices:
            if sh_idx < 0 or sh_idx >= len(slide.shapes):
                continue
            sh = slide.shapes[sh_idx]
            if not getattr(sh, "has_text_frame", False):
                continue
            name_low = str(sh.name or "").lower()
            floor_pt = (
                title_min_font_pt
                if ("title" in name_low and "subtitle" not in name_low)
                else min_font_pt
            )
            for para in sh.text_frame.paragraphs:
                for run in para.runs:
                    if not (run.text or "").strip():
                        continue
                    cur_pt = (
                        float(run.font.size.pt)
                        if run.font.size is not None
                        else (float(para.font.size.pt) if para.font.size is not None else 14.0)
                    )
                    if cur_pt <= floor_pt + 0.05:
                        floor_breached = True
                        continue
                    proposed = cur_pt - shrink_step_pt
                    if proposed < floor_pt - 0.01:
                        floor_breached = True
                        proposed = floor_pt
                    if proposed < cur_pt - 0.01:
                        run.font.size = Pt(round(proposed, 2))
                        runs_modified += 1

    out_buf = io.BytesIO()
    prs.save(out_buf)
    rebuilt_bytes, _ = restore_template_xml_parts(pptx_bytes, out_buf.getvalue())
    return rebuilt_bytes, floor_breached, runs_modified


def repair_deck_with_bounded_shrink(
    deck_path: Path,
    allowed_root: Optional[Path] = None,
    min_font_pt: float = DEFAULT_MIN_READABLE_FONT_PT,
    title_min_font_pt: float = DEFAULT_TITLE_MIN_FONT_PT,
    max_steps: int = DEFAULT_MAX_SHRINK_STEPS,
    shrink_step_pt: float = DEFAULT_SHRINK_STEP_PT,
    case_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run bounded font micro-shrink on overflowing/overlapping shapes with clean byte-for-byte rollback."""
    p = Path(deck_path)
    if p.is_symlink():
        raise PathSecurityError("Refusing to repair symlink deck: %s" % str(p))
    if not HAS_PPTX or Presentation is None:
        return {
            "action": "skipped",
            "reason": "python-pptx unavailable",
            "steps_attempted": 0,
            "history": [],
            "warnings": [],
        }

    original_bytes = p.read_bytes()
    baseline = inspect_pptx_geometry(p, case_id=case_id)
    base_sum = baseline["summary"]
    base_ovlp = int(base_sum["overlap_count"])
    base_ovfl = int(base_sum["overflow_count"])
    base_ovfl_pt = float(base_sum["total_overflow_pt"])
    base_clip = int(base_sum["clipping_count"])

    if base_ovlp == 0 and base_ovfl == 0:
        return {
            "action": "none",
            "reason": "No overlaps or text overflows detected.",
            "steps_attempted": 0,
            "baseline_summary": base_sum,
            "final_summary": base_sum,
            "history": [],
            "warnings": [],
        }

    cur_bytes = original_bytes
    cur_audit = baseline
    best_bytes: Optional[bytes] = None
    best_audit: Dict[str, Any] = baseline
    history: List[Dict[str, Any]] = []
    any_floor_breached = False
    warnings: List[Dict[str, Any]] = []

    tmp_dir = make_temp_dir("cruise_shrink_")
    try:
        for step in range(1, max(1, int(max_steps)) + 1):
            targets: Dict[int, List[int]] = {}
            for ov in cur_audit["text_overflows"]:
                targets.setdefault(int(ov["slide_index"]), []).append(int(ov["shape_index"]))
            for ovp in cur_audit["overlaps"]:
                s_i = int(ovp["slide_index"])
                targets.setdefault(s_i, []).append(int(ovp["shape_a_index"]))
                targets.setdefault(s_i, []).append(int(ovp["shape_b_index"]))
            for k in list(targets.keys()):
                targets[k] = sorted(set(targets[k]))

            if not targets:
                break

            cand_bytes, floor_hit, runs_changed = _apply_bounded_shrink_step(
                pptx_bytes=cur_bytes,
                target_shapes_by_slide=targets,
                min_font_pt=min_font_pt,
                title_min_font_pt=title_min_font_pt,
                shrink_step_pt=shrink_step_pt,
            )
            if floor_hit:
                any_floor_breached = True

            if runs_changed == 0:
                history.append(
                    {
                        "step": step,
                        "runs_modified": 0,
                        "floor_breached": True,
                        "after_summary": cur_audit["summary"],
                        "improved": False,
                    }
                )
                break

            cand_path = tmp_dir / ("cand_step_%d.pptx" % step)
            cand_path.write_bytes(cand_bytes)
            cand_audit = inspect_pptx_geometry(cand_path, case_id=case_id)
            c_sum = cand_audit["summary"]
            b_sum = best_audit["summary"]

            no_regression = (
                int(c_sum["clipping_count"]) <= base_clip
                and int(c_sum["overlap_count"]) <= base_ovlp
            )
            strictly_better = no_regression and (
                int(c_sum["overlap_count"]) < int(b_sum["overlap_count"])
                or int(c_sum["overflow_count"]) < int(b_sum["overflow_count"])
                or (
                    int(c_sum["overflow_count"]) == int(b_sum["overflow_count"])
                    and float(c_sum["total_overflow_pt"]) < float(b_sum["total_overflow_pt"]) - 0.5
                )
            )

            history.append(
                {
                    "step": step,
                    "runs_modified": runs_changed,
                    "floor_breached": floor_hit,
                    "after_summary": c_sum,
                    "improved": strictly_better,
                }
            )

            cur_bytes = cand_bytes
            cur_audit = cand_audit
            if strictly_better:
                best_bytes = cand_bytes
                best_audit = cand_audit

            if int(c_sum["overlap_count"]) == 0 and int(c_sum["overflow_count"]) == 0:
                break
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)

    # Evaluate strict commit vs rollback guardrails.
    best_sum = best_audit["summary"]
    rollback_reason: Optional[str] = None

    if best_bytes is None:
        rollback_reason = (
            "Readability floor (%.1f pt) reached without improving overflow/overlap." % min_font_pt
            if any_floor_breached
            else "Bounded micro-shrink produced no measurable geometry improvement."
        )
    elif base_ovlp > 0 and int(best_sum["overlap_count"]) >= base_ovlp:
        rollback_reason = (
            "Overlap count (%d) did not improve under bounded font micro-shrink; rolled back."
            % base_ovlp
        )
    elif any_floor_breached and int(best_sum["overflow_count"]) > 0:
        rollback_reason = (
            "Readability floor (%.1f pt) breached while %d overflow(s) remained unresolved; rolled back."
            % (min_font_pt, int(best_sum["overflow_count"]))
        )

    if rollback_reason is not None:
        # Ensure byte-for-byte restoration of the original PPTX.
        if p.read_bytes() != original_bytes:
            atomic_write_bytes(p, original_bytes, allowed_root=allowed_root)
        warnings.append(
            make_warning(
                "micro_shrink_rolled_back",
                rollback_reason,
                location=str(p.resolve()),
                details={
                    "min_font_pt": min_font_pt,
                    "baseline_summary": base_sum,
                    "steps_attempted": len(history),
                },
            )
        )
        return {
            "action": "rolled_back",
            "reason": rollback_reason,
            "steps_attempted": len(history),
            "min_font_pt": min_font_pt,
            "floor_breached": any_floor_breached,
            "baseline_summary": base_sum,
            "final_summary": base_sum,
            "history": history,
            "warnings": warnings,
        }

    # Commit strictly improved bounded micro-shrink bytes atomically.
    atomic_write_bytes(p, best_bytes, allowed_root=allowed_root)
    return {
        "action": "applied",
        "reason": "Bounded font micro-shrink improved layout within readability floor.",
        "steps_attempted": len(history),
        "min_font_pt": min_font_pt,
        "floor_breached": any_floor_breached,
        "baseline_summary": base_sum,
        "final_summary": best_sum,
        "history": history,
        "warnings": warnings,
    }


def run_raster_audit(
    deck_path: Path,
    dpi: int = 144,
    soffice_override: Optional[str] = None,
    preview_dir: Optional[Path] = None,
    allowed_preview_root: Optional[Path] = None,
    contracted_pdf_path: Optional[Path] = None,
    allowed_output_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Optional LibreOffice + PyMuPDF visual raster audit persisting PDF/PNG previews with soft fallback."""
    warnings: List[Dict[str, Any]] = []
    if soffice_override is not None:
        soffice_bin = soffice_override.strip() or None
    else:
        soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")

    empty_result: Dict[str, Any] = {
        "available": False,
        "preview_dir": None,
        "preview_pdf": None,
        "preview_pngs": [],
        "contracted_pdf": None,
        "slides": [],
        "warnings": warnings,
    }

    if not soffice_bin:
        warnings.append(
            make_warning(
                "raster_audit_unavailable",
                "LibreOffice (soffice) is not available; skipped raster visual check (geometry audit still ran).",
                location=str(deck_path),
            )
        )
        return empty_result

    if not (HAS_FITZ and fitz is not None and HAS_PIL and Image is not None):
        warnings.append(
            make_warning(
                "raster_audit_unavailable",
                "PyMuPDF or Pillow is not installed; skipped raster visual check.",
                location=str(deck_path),
            )
        )
        return empty_result

    tmp_dir = make_temp_dir("deck_raster_")
    try:
        profile_dir = tmp_dir / "lo_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        profile_uri = profile_dir.resolve().as_uri()
        cmd = [
            soffice_bin,
            "-env:UserInstallation=%s" % profile_uri,
            "--headless",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_dir),
            str(Path(deck_path).resolve()),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
                check=False,
            )
        except Exception as exc:
            warnings.append(
                make_warning(
                    "raster_audit_exec_warning",
                    "LibreOffice headless conversion failed (%s); continuing with geometry audit." % exc,
                    location=str(deck_path),
                )
            )
            return empty_result

        pdf_candidates = sorted(tmp_dir.glob("*.pdf"))
        if proc.returncode != 0 or not pdf_candidates:
            warnings.append(
                make_warning(
                    "raster_audit_conversion_warning",
                    "LibreOffice returned rc=%d without producing PDF; continuing with geometry audit."
                    % proc.returncode,
                    location=str(deck_path),
                )
            )
            return empty_result

        pdf_bytes = pdf_candidates[0].read_bytes()
        persisted_preview_dir: Optional[Path] = None
        persisted_pdf_path: Optional[str] = None
        staged_contracted_pdf: Optional[str] = None
        persisted_pngs: List[str] = []

        if preview_dir is not None:
            persisted_preview_dir = (
                ensure_safe_path(Path(preview_dir), Path(allowed_preview_root), allow_missing=True)
                if allowed_preview_root is not None
                else Path(preview_dir).resolve()
            )
            persisted_preview_dir.mkdir(parents=True, exist_ok=True)
            pdf_out = atomic_write_bytes(
                persisted_preview_dir / "deck_preview.pdf",
                pdf_bytes,
                allowed_root=allowed_preview_root,
            )
            persisted_pdf_path = str(pdf_out.resolve())

        if contracted_pdf_path is not None:
            staged_out = atomic_write_bytes(
                Path(contracted_pdf_path),
                pdf_bytes,
                allowed_root=allowed_output_root,
            )
            staged_contracted_pdf = str(staged_out.resolve())

        slide_reports: List[Dict[str, Any]] = []
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            for idx in range(len(doc)):
                page = doc[idx]
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                png_bytes = pix.tobytes("png")

                slide_png_str: Optional[str] = None
                if persisted_preview_dir is not None:
                    png_out = atomic_write_bytes(
                        persisted_preview_dir / ("slide_%02d.png" % (idx + 1)),
                        png_bytes,
                        allowed_root=allowed_preview_root,
                    )
                    slide_png_str = str(png_out.resolve())
                    persisted_pngs.append(slide_png_str)

                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                w, h = img.size
                if HAS_NUMPY and np is not None:
                    arr = np.asarray(img)
                    # Measure non-white content coverage to spot blank slides.
                    non_white = float(np.mean(np.any(arr < 245, axis=2)))
                else:
                    gray = img.convert("L")
                    hist = gray.histogram()
                    total_px = float(max(1, w * h))
                    non_white = float(sum(hist[:245])) / total_px

                is_near_blank = non_white < 0.015
                if is_near_blank:
                    warnings.append(
                        make_warning(
                            "raster_near_blank_slide",
                            "Rendered slide %d appears nearly blank (ink ratio %.4f)."
                            % (idx + 1, non_white),
                            location="slide:%d" % (idx + 1),
                        )
                    )
                entry: Dict[str, Any] = {
                    "slide_index": idx + 1,
                    "pixel_width": w,
                    "pixel_height": h,
                    "non_white_ratio": round(non_white, 4),
                    "near_blank": is_near_blank,
                }
                if slide_png_str:
                    entry["preview_png"] = slide_png_str
                slide_reports.append(entry)
        finally:
            doc.close()

        return {
            "available": True,
            "preview_dir": str(persisted_preview_dir.resolve()) if persisted_preview_dir else None,
            "preview_pdf": persisted_pdf_path,
            "preview_pngs": persisted_pngs,
            "contracted_pdf": staged_contracted_pdf,
            "slides": slide_reports,
            "warnings": warnings,
        }
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


def audit_evidence_map(evidence_map_path: Optional[Path]) -> Dict[str, Any]:
    """Verify evidence_map.json structure and check for ungrounded quantitative claims."""
    warnings: List[Dict[str, Any]] = []
    if evidence_map_path is None:
        return {"checked": False, "warnings": warnings}
    p = Path(evidence_map_path)
    if p.is_symlink():
        raise PathSecurityError("Refusing symlink evidence_map: %s" % str(p))
    if not p.exists():
        warnings.append(
            make_warning(
                "evidence_map_missing",
                "evidence_map.json was not found during audit: %s" % str(p),
            )
        )
        return {"checked": False, "warnings": warnings}

    data = json.loads(p.read_text(encoding="utf-8"))
    entries = list(data.get("entries") or [])
    ungrounded = [e for e in entries if not e.get("grounded") or not e.get("source_page") or not e.get("quote")]
    if ungrounded:
        warnings.append(
            make_warning(
                "evidence_ungrounded_entries",
                "%d quantitative claim(s) in evidence_map.json lack page or verbatim quote."
                % len(ungrounded),
                details={"count": len(ungrounded)},
            )
        )
    return {
        "checked": True,
        "total_claims": len(entries),
        "grounded_claims": len(entries) - len(ungrounded),
        "ungrounded_count": len(ungrounded),
        "coverage_ratio": data.get("coverage_ratio", 1.0),
        "warnings": warnings,
    }


def run_full_audit(
    deck_path: Path,
    work_dir: Path,
    evidence_map_path: Optional[Path] = None,
    case_id: Optional[str] = None,
    enable_repair: bool = True,
    enable_raster: bool = True,
    min_font_pt: float = DEFAULT_MIN_READABLE_FONT_PT,
    max_shrink_steps: int = DEFAULT_MAX_SHRINK_STEPS,
    soffice_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Run complete independent audit, optional bounded micro-shrink with rollback, and optional raster check."""
    raw_deck = Path(deck_path)
    raw_work = Path(work_dir)
    if raw_deck.is_symlink():
        raise PathSecurityError("Refusing symlink deck: %s" % str(raw_deck))
    if raw_work.is_symlink():
        raise PathSecurityError("Refusing symlink work_dir: %s" % str(raw_work))

    work_root = raw_work.resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    deck_resolved = raw_deck.resolve()

    # Load case_id, evidence_map_path, and contracted_pdf from build_manifest / inspect_report if present.
    resolved_case_id = case_id
    contracted_pdf_rel: Optional[str] = None
    output_dir_root: Path = deck_resolved.parent
    manifest_path = work_root / "build_manifest.json"
    if manifest_path.exists() and not manifest_path.is_symlink():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not resolved_case_id and m.get("case_id"):
                resolved_case_id = str(m["case_id"])
            if evidence_map_path is None and m.get("evidence_map_path"):
                evidence_map_path = Path(m["evidence_map_path"])
            if m.get("contracted_pdf"):
                contracted_pdf_rel = str(m["contracted_pdf"])
            if m.get("output_dir"):
                output_dir_root = Path(m["output_dir"]).resolve()
        except Exception:
            pass

    inspect_path = work_root / "inspect_report.json"
    if inspect_path.exists() and not inspect_path.is_symlink():
        try:
            ins_rep = json.loads(inspect_path.read_text(encoding="utf-8"))
            if not resolved_case_id and ins_rep.get("case_id"):
                resolved_case_id = str(ins_rep["case_id"])
            if not contracted_pdf_rel and ins_rep.get("contracted_pdf"):
                contracted_pdf_rel = str(ins_rep["contracted_pdf"])
        except Exception:
            pass

    warnings: List[Dict[str, Any]] = []
    repair_result: Dict[str, Any] = {
        "action": "disabled",
        "steps_attempted": 0,
        "history": [],
        "warnings": [],
    }

    if enable_repair:
        repair_result = repair_deck_with_bounded_shrink(
            deck_path=deck_resolved,
            allowed_root=deck_resolved.parent,
            min_font_pt=min_font_pt,
            max_steps=max_shrink_steps,
            case_id=resolved_case_id,
        )
        warnings.extend(repair_result.get("warnings") or [])

    # Independent post-repair geometry audit directly on saved PPTX.
    geom = inspect_pptx_geometry(deck_resolved, case_id=resolved_case_id)
    warnings.extend(geom.get("warnings") or [])

    # Surface non-zero geometry issues as advisory warnings (never hard-crashing).
    if geom["overlaps"]:
        warnings.append(
            make_warning(
                "slide_shape_overlap",
                "%d foreground shape overlap(s) detected on saved deck." % len(geom["overlaps"]),
                details={"overlaps": geom["overlaps"][:10]},
            )
        )
    if geom["clipping"]:
        warnings.append(
            make_warning(
                "slide_edge_clipping",
                "%d shape(s) extend outside slide canvas bounds." % len(geom["clipping"]),
                details={"clipping": geom["clipping"][:10]},
            )
        )
    if geom["text_overflows"]:
        warnings.append(
            make_warning(
                "slide_text_overflow",
                "%d text box(es) exceed estimated vertical height." % len(geom["text_overflows"]),
                details={"text_overflows": geom["text_overflows"][:10]},
            )
        )
    if geom["aspect_distortions"]:
        warnings.append(
            make_warning(
                "figure_aspect_distortion",
                "%d figure(s) exceed 5%% aspect distortion threshold." % len(geom["aspect_distortions"]),
                details={"aspect_distortions": geom["aspect_distortions"]},
            )
        )
    if geom["chart_issues"]:
        warnings.append(
            make_warning(
                "chart_negative_bar_collision",
                "%d chart(s) risk negative-bar label collisions." % len(geom["chart_issues"]),
                details={"chart_issues": geom["chart_issues"]},
            )
        )

    ev_audit = audit_evidence_map(evidence_map_path)
    warnings.extend(ev_audit.get("warnings") or [])

    raster_result: Dict[str, Any] = {
        "available": False,
        "preview_dir": None,
        "preview_pdf": None,
        "preview_pngs": [],
        "contracted_pdf": None,
        "slides": [],
        "warnings": [],
    }
    if enable_raster:
        preview_dir = ensure_safe_path(work_root / "previews", work_root, allow_missing=True)
        contracted_pdf_target: Optional[Path] = None
        if contracted_pdf_rel:
            contracted_pdf_target = ensure_safe_path(
                output_dir_root / contracted_pdf_rel,
                output_dir_root,
                allow_missing=True,
            )
        raster_result = run_raster_audit(
            deck_resolved,
            soffice_override=soffice_override,
            preview_dir=preview_dir,
            allowed_preview_root=work_root,
            contracted_pdf_path=contracted_pdf_target,
            allowed_output_root=output_dir_root if contracted_pdf_target is not None else None,
        )
        warnings.extend(raster_result.get("warnings") or [])

    hard_failures = list(geom.get("hard_failures") or [])
    report: Dict[str, Any] = {
        "status": "failed" if hard_failures else "completed",
        "phase": "audit",
        "deck_path": str(deck_resolved),
        "slide_count": geom["slide_count"],
        "dimensions_in": geom["dimensions_in"],
        "is_16_9": geom["is_16_9"],
        "geometry": {
            "overlaps": geom["overlaps"],
            "clipping": geom["clipping"],
            "text_overflows": geom["text_overflows"],
            "aspect_distortions": geom["aspect_distortions"],
            "chart_issues": geom["chart_issues"],
            "table_checks": geom["table_checks"],
        },
        "repair": {
            "action": repair_result.get("action"),
            "reason": repair_result.get("reason", ""),
            "steps_attempted": repair_result.get("steps_attempted", 0),
            "min_font_pt": repair_result.get("min_font_pt", min_font_pt),
            "floor_breached": repair_result.get("floor_breached", False),
            "history": repair_result.get("history", []),
        },
        "evidence_audit": {
            k: v for k, v in ev_audit.items() if k != "warnings"
        },
        "raster_audit": {
            "available": raster_result.get("available", False),
            "preview_dir": raster_result.get("preview_dir"),
            "preview_pdf": raster_result.get("preview_pdf"),
            "preview_pngs": raster_result.get("preview_pngs") or [],
            "contracted_pdf": raster_result.get("contracted_pdf"),
            "slide_count": len(raster_result.get("slides") or []),
            "slides": raster_result.get("slides") or [],
        },
        "summary": geom["summary"],
        "hard_failures": hard_failures,
        "warnings": warnings,
    }

    report_path = ensure_safe_path(work_root / "audit_report.json", work_root, allow_missing=True)
    atomic_write_json(report_path, report, allowed_root=work_root)
    return report
