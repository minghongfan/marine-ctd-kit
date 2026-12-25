import sys; sys.dont_write_bytecode = True
"""Source-bound PPTX template adaptation engine for marine observatory decks."""

import csv
import hashlib
import os
import re
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

try:
    from pptx import Presentation as _Presentation  # type: ignore
    from pptx.dml.color import RGBColor as _RGBColor  # type: ignore
    from pptx.enum.text import MSO_ANCHOR as _MSO_ANCHOR  # type: ignore
    from pptx.enum.text import MSO_AUTO_SIZE as _MSO_AUTO_SIZE  # type: ignore
    from pptx.enum.text import PP_ALIGN as _PP_ALIGN  # type: ignore
    from pptx.util import Emu as _Emu  # type: ignore
    from pptx.util import Inches as _Inches  # type: ignore
    from pptx.util import Pt as _Pt  # type: ignore
    _HAS_PPTX = True
except ImportError:
    _Presentation = None
    _RGBColor = None
    _MSO_ANCHOR = None
    _MSO_AUTO_SIZE = None
    _PP_ALIGN = None
    _Emu = None
    _Inches = None
    _Pt = None
    _HAS_PPTX = False

try:
    from lxml import etree as _lxml_etree  # type: ignore
except ImportError:
    _lxml_etree = None

from core.contract import (
    atomic_write_bytes,
    atomic_write_json,
    cleanup_temp_dir,
    make_temp_dir,
    validate_safe_path,
)
from core.template_probe import (
    EMU_PER_INCH,
    EMU_PER_PT,
    compute_template_part_hashes,
    compute_wcag_contrast,
    hex_to_rgb,
    is_dark_background,
    probe_template_pptx,
    read_image_dimensions,
)

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

TITLE_SHRINK_MIN_PT = 14
TITLE_SHRINK_MAX_PT = 28
MAX_IMAGE_ASPECT_DISTORTION = 0.05
WCAG_NORMAL_MIN = 4.5
WCAG_LARGE_MIN = 3.0


class MigrationError(RuntimeError):
    """Raised when deck migration fails a non-negotiable invariant."""


def _require_pptx() -> None:
    if not _HAS_PPTX or _Presentation is None or _lxml_etree is None:
        raise MigrationError(
            "python-pptx and lxml are required to build or generate PPTX decks"
        )


def _is_preserved_template_part(part_name: str) -> bool:
    return (
        part_name.startswith("ppt/slideMasters/")
        or part_name.startswith("ppt/slideLayouts/")
        or part_name.startswith("ppt/theme/")
    ) and part_name.endswith(".xml")


def estimate_wrapped_lines(text: str, font_pt: float, usable_width_pt: float) -> int:
    """Estimate wrapped line count for proportional sans-serif title text."""
    if not text or not text.strip():
        return 0
    char_width_pt = max(1.0, float(font_pt) * 0.56)
    max_chars = max(1, int(usable_width_pt / char_width_pt))
    total_lines = 0
    for paragraph in text.replace("\r\n", "\n").split("\n"):
        words = paragraph.split()
        if not words:
            total_lines += 1
            continue
        current_len = 0
        lines_in_para = 1
        for word in words:
            wlen = len(word)
            if wlen > max_chars:
                if current_len > 0:
                    lines_in_para += 1
                    current_len = 0
                extra = (wlen - 1) // max_chars
                lines_in_para += extra
                current_len = wlen - extra * max_chars
            elif current_len == 0:
                current_len = wlen
            elif current_len + 1 + wlen <= max_chars:
                current_len += 1 + wlen
            else:
                lines_in_para += 1
                current_len = wlen
        total_lines += lines_in_para
    return total_lines


def compute_title_fit(
    title_text: str,
    width_emu: int,
    height_emu: int,
    inherited_font_pt: float,
    margin_x_emu: int = int(0.16 * EMU_PER_INCH),
    margin_y_emu: int = int(0.08 * EMU_PER_INCH),
) -> Dict[str, Any]:
    """Decide whether title keeps inherited template font size or shrinks into 14-28 pt."""
    usable_w_pt = max(48.0, (float(width_emu) - float(margin_x_emu)) / float(EMU_PER_PT))
    usable_h_pt = max(18.0, (float(height_emu) - float(margin_y_emu)) / float(EMU_PER_PT))

    base_pt = float(inherited_font_pt) if inherited_font_pt > 0 else 28.0
    base_lines = estimate_wrapped_lines(title_text, base_pt, usable_w_pt)
    base_req_h_pt = base_lines * base_pt * 1.22

    if base_req_h_pt <= usable_h_pt:
        return {
            "should_shrink": False,
            "inherited_font_pt": base_pt,
            "chosen_font_pt": base_pt,
            "estimated_lines": base_lines,
            "required_height_pt": round(base_req_h_pt, 2),
            "usable_height_pt": round(usable_h_pt, 2),
            "tight_at_min": False,
        }

    upper_pt = min(TITLE_SHRINK_MAX_PT, max(TITLE_SHRINK_MIN_PT, int(base_pt) - 1))
    chosen_pt = TITLE_SHRINK_MIN_PT
    chosen_lines = estimate_wrapped_lines(title_text, float(TITLE_SHRINK_MIN_PT), usable_w_pt)
    chosen_req_h = chosen_lines * float(TITLE_SHRINK_MIN_PT) * 1.22
    fitted = False

    for cand_pt in range(upper_pt, TITLE_SHRINK_MIN_PT - 1, -1):
        lines = estimate_wrapped_lines(title_text, float(cand_pt), usable_w_pt)
        req_h = lines * float(cand_pt) * 1.22
        if req_h <= usable_h_pt:
            chosen_pt = cand_pt
            chosen_lines = lines
            chosen_req_h = req_h
            fitted = True
            break

    return {
        "should_shrink": True,
        "inherited_font_pt": base_pt,
        "chosen_font_pt": float(chosen_pt),
        "estimated_lines": chosen_lines,
        "required_height_pt": round(chosen_req_h, 2),
        "usable_height_pt": round(usable_h_pt, 2),
        "tight_at_min": not fitted,
    }


def choose_wcag_color(
    requested_hex: Optional[str],
    bg_hex: str,
    is_large_text: bool = False,
    muted: bool = False,
) -> Tuple[str, bool, float]:
    """Return (compliant_hex, was_adjusted, contrast_ratio) against bg_hex."""
    dark = is_dark_background(bg_hex)
    min_ratio = WCAG_LARGE_MIN if is_large_text else WCAG_NORMAL_MIN
    if dark:
        preferred = "#D6E8F5" if muted else "#F4F8FB"
        fallback = "#FFFFFF"
    else:
        preferred = "#24435C" if muted else "#0A1F33"
        fallback = "#000000"

    if requested_hex:
        try:
            r, g, b = hex_to_rgb(requested_hex)
            norm_req = "#%02X%02X%02X" % (r, g, b)
            ratio = compute_wcag_contrast(norm_req, bg_hex)
            if ratio >= min_ratio:
                return (norm_req, False, round(ratio, 2))
            pref_ratio = compute_wcag_contrast(preferred, bg_hex)
            if pref_ratio >= min_ratio:
                return (preferred, True, round(pref_ratio, 2))
            return (fallback, True, round(compute_wcag_contrast(fallback, bg_hex), 2))
        except ValueError:
            pass

    pref_ratio = compute_wcag_contrast(preferred, bg_hex)
    if pref_ratio >= min_ratio:
        return (preferred, False, round(pref_ratio, 2))
    return (fallback, False, round(compute_wcag_contrast(fallback, bg_hex), 2))


def compute_aspect_fitted_box(
    nat_w: int,
    nat_h: int,
    box_left: int,
    box_top: int,
    box_width: int,
    box_height: int,
    requested_width: Optional[int] = None,
    requested_height: Optional[int] = None,
) -> Tuple[Dict[str, int], float, bool]:
    """Fit image inside box preserving natural aspect ratio within <= 5% distortion."""
    nat_ar = float(nat_w) / float(nat_h)
    was_adjusted = False

    if requested_width and requested_height and requested_width > 0 and requested_height > 0:
        req_ar = float(requested_width) / float(requested_height)
        distortion = abs(req_ar - nat_ar) / nat_ar
        if distortion <= MAX_IMAGE_ASPECT_DISTORTION:
            disp_w = min(int(requested_width), int(box_width))
            disp_h = min(int(requested_height), int(box_height))
            eff_ar = float(disp_w) / float(max(1, disp_h))
            eff_dist = abs(eff_ar - nat_ar) / nat_ar
            if eff_dist <= MAX_IMAGE_ASPECT_DISTORTION:
                left = int(box_left + (box_width - disp_w) // 2)
                top = int(box_top + (box_height - disp_h) // 2)
                return (
                    {"left": left, "top": top, "width": disp_w, "height": disp_h},
                    round(eff_dist, 5),
                    False,
                )
        was_adjusted = True

    box_ar = float(box_width) / float(max(1, box_height))
    if nat_ar >= box_ar:
        disp_w = int(box_width)
        disp_h = max(1, int(round(float(box_width) / nat_ar)))
    else:
        disp_h = int(box_height)
        disp_w = max(1, int(round(float(box_height) * nat_ar)))

    disp_left = int(box_left + (box_width - disp_w) // 2)
    disp_top = int(box_top + (box_height - disp_h) // 2)
    disp_ar = float(disp_w) / float(disp_h)
    distortion = abs(disp_ar - nat_ar) / nat_ar
    return (
        {
            "left": disp_left,
            "top": disp_top,
            "width": disp_w,
            "height": disp_h,
        },
        round(distortion, 5),
        was_adjusted,
    )


def sanitize_cover_text(text: str, case_id: Optional[str]) -> Tuple[str, bool]:
    """Strip any leaked internal case_id from cover slide text cleanly."""
    if not text or not case_id:
        return (text, False)
    token = str(case_id).strip()
    if not token:
        return (text, False)
    pattern = re.compile(
        r"(?:\bcase[_\s-]*id\s*[:=]\s*)?" + re.escape(token),
        flags=re.IGNORECASE,
    )
    if not pattern.search(text):
        return (text, False)
    cleaned = pattern.sub("", text)
    cleaned = re.sub(r"\(\s*\)|\[\s*\]", "", cleaned)
    cleaned = re.sub(r"\s*[\|\-:,;]+\s*$", "", cleaned)
    cleaned = re.sub(r"^\s*[\|\-:,;]+\s*", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return (cleaned, True)


def _normalize_row(row: Sequence[Any]) -> Tuple[str, ...]:
    return tuple(str(cell).strip() for cell in row)


def validate_and_bind_table_rows(
    table_spec: Dict[str, Any],
    base_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Enforce strict 1-to-1 row binding between source rows/CSV and slide table rows."""
    headers: List[str] = [str(h).strip() for h in table_spec.get("headers", [])]
    source_rows_raw: Optional[List[List[str]]] = None

    if table_spec.get("source_csv"):
        csv_path = validate_safe_path(
            table_spec["source_csv"], base_dir=base_dir, allow_missing=False
        )
        with open(str(csv_path), "r", encoding="utf-8", newline="") as fh:
            parsed = list(csv.reader(fh))
        if not parsed:
            raise MigrationError("Source CSV is empty: %s" % csv_path)
        csv_headers = [str(c).strip() for c in parsed[0]]
        if not headers:
            headers = csv_headers
        source_rows_raw = [[str(c).strip() for c in r] for r in parsed[1:]]
    elif "source_rows" in table_spec and table_spec["source_rows"] is not None:
        source_rows_raw = [
            [str(c).strip() for c in r] for r in table_spec["source_rows"]
        ]

    explicit_rows_raw = table_spec.get("rows")
    if explicit_rows_raw is not None:
        explicit_rows = [[str(c).strip() for c in r] for r in explicit_rows_raw]
    elif source_rows_raw is not None:
        explicit_rows = [list(r) for r in source_rows_raw]
    else:
        raise MigrationError("Table specification must provide rows, source_rows, or source_csv")

    if not headers:
        col_count = len(explicit_rows[0]) if explicit_rows else 0
        headers = ["Column %d" % (i + 1) for i in range(col_count)]

    if source_rows_raw is not None:
        if len(explicit_rows) != len(source_rows_raw):
            raise MigrationError(
                "1-to-1 row binding violation: rendered table has %d rows vs %d source rows"
                % (len(explicit_rows), len(source_rows_raw))
            )
        for idx, (rend, src) in enumerate(zip(explicit_rows, source_rows_raw)):
            if _normalize_row(rend) != _normalize_row(src):
                raise MigrationError(
                    "1-to-1 row binding violation at row %d: %r != %r"
                    % (idx + 1, rend, src)
                )

    expected_cols = len(headers)
    for idx, row in enumerate(explicit_rows):
        if len(row) != expected_cols:
            raise MigrationError(
                "Table row %d column count %d != header count %d"
                % (idx + 1, len(row), expected_cols)
            )

    return {
        "headers": headers,
        "rows": explicit_rows,
        "source_row_count": len(source_rows_raw) if source_rows_raw is not None else len(explicit_rows),
        "rendered_row_count": len(explicit_rows),
        "strict_1to1_verified": True,
    }


def validate_and_bind_list_items(slide_spec: Dict[str, Any]) -> List[str]:
    """Enforce strict 1-to-1 binding when source_items is supplied for bullet lists."""
    source_items = slide_spec.get("source_items")
    bullets = slide_spec.get("bullets")
    if source_items is None:
        return [str(b).strip() for b in (bullets or []) if str(b).strip()]

    norm_src = [str(s).strip() for s in source_items if str(s).strip()]
    if bullets is None:
        return norm_src

    norm_bul = [str(b).strip() for b in bullets if str(b).strip()]
    if len(norm_bul) != len(norm_src):
        raise MigrationError(
            "1-to-1 list binding violation: %d bullets vs %d source_items"
            % (len(norm_bul), len(norm_src))
        )
    for idx, (b_txt, s_txt) in enumerate(zip(norm_bul, norm_src)):
        if b_txt != s_txt:
            raise MigrationError(
                "1-to-1 list binding mismatch at item %d: %r != %r"
                % (idx + 1, b_txt, s_txt)
            )
    return norm_bul


def _clear_existing_slides(prs: Any) -> int:
    """Remove any existing template sample slides while preserving masters/layouts/themes."""
    sld_id_lst = prs.slides._sldIdLst
    removed = 0
    for sld_id in list(sld_id_lst):
        rid = sld_id.rId
        prs.part.drop_rel(rid)
        sld_id_lst.remove(sld_id)
        removed += 1
    return removed


def _set_explicit_placeholder_area(shape: Any, area: Dict[str, int]) -> None:
    """Set explicit left/top/width/height so OOXML writes <p:spPr><a:xfrm>."""
    shape.left = _Emu(int(area["left"]))
    shape.top = _Emu(int(area["top"]))
    shape.width = _Emu(int(area["width"]))
    shape.height = _Emu(int(area["height"]))


def _strip_autofit_from_slide(slide: Any) -> int:
    """Remove ALL <a:normAutofit> and <a:spAutoFit> tags across the slide XML."""
    removed = 0
    for tag in (".//{%s}normAutofit" % A_NS, ".//{%s}spAutoFit" % A_NS):
        for node in list(slide._element.findall(tag)):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
                removed += 1
                if parent.find("{%s}noAutofit" % A_NS) is None:
                    _lxml_etree.SubElement(parent, "{%s}noAutofit" % A_NS)
    return removed


def _set_run_color_hex(run: Any, hex_color: str) -> None:
    r, g, b = hex_to_rgb(hex_color)
    run.font.color.rgb = _RGBColor(r, g, b)


def _find_layout_placeholder_meta(
    layout_info: Dict[str, Any],
    ph_idx: int,
    ph_type_candidates: Sequence[str] = (),
) -> Optional[Dict[str, Any]]:
    phs = layout_info.get("placeholders", [])
    for ph in phs:
        if int(ph.get("idx", -999)) == int(ph_idx):
            return ph
    lower_cands = set(t.lower() for t in ph_type_candidates)
    for ph in phs:
        if str(ph.get("type", "")).lower() in lower_cands:
            return ph
    return None


def _find_slide_placeholder(
    slide: Any,
    target_types: Sequence[str],
    exclude_ids: Optional[Set[int]] = None,
) -> Optional[Any]:
    excluded = exclude_ids or set()
    wanted = set(t.lower() for t in target_types)
    for shape in slide.placeholders:
        if shape.shape_id in excluded:
            continue
        ph_elem = shape._element.find(".//{%s}ph" % P_NS)
        ph_type = ph_elem.attrib.get("type", "body").lower() if ph_elem is not None else "body"
        if ph_type in wanted:
            return shape
    return None


def _materialize_footer_placeholder(
    slide: Any,
    layout_info: Dict[str, Any],
    footer_text: str,
    bg_hex: str,
    requested_color: Optional[str] = None,
) -> Tuple[Any, str, bool]:
    """Populate existing ftr placeholder or materialize one from layout metadata."""
    ftr_shape = _find_slide_placeholder(slide, ("ftr",))
    ftr_meta = _find_layout_placeholder_meta(layout_info, 11, ("ftr",))
    if ftr_meta is not None:
        area = {
            "left": int(ftr_meta["left"]),
            "top": int(ftr_meta["top"]),
            "width": int(ftr_meta["width"]),
            "height": int(ftr_meta["height"]),
        }
        ftr_idx = int(ftr_meta["idx"]) if int(ftr_meta.get("idx", -1)) >= 0 else 11
        ftr_name = str(ftr_meta.get("name", "Footer Placeholder"))
    else:
        area = dict(layout_info["safe_zones"]["footer"])
        ftr_idx = 11
        ftr_name = "Footer Placeholder"

    fg_hex, adjusted, _ = choose_wcag_color(
        requested_color, bg_hex, is_large_text=False, muted=True
    )

    if ftr_shape is not None:
        _set_explicit_placeholder_area(ftr_shape, area)
        tf = ftr_shape.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.auto_size = _MSO_AUTO_SIZE.NONE
        p = tf.paragraphs[0]
        run = p.add_run()
        run.text = footer_text
        run.font.size = _Pt(10)
        _set_run_color_hex(run, fg_hex)
        return (ftr_shape, fg_hex, adjusted)

    # Create a real OOXML footer placeholder <p:sp> with explicit <p:spPr><a:xfrm>
    sp_tree = slide._element.find("{%s}cSld/{%s}spTree" % (P_NS, P_NS))
    existing_ids = []
    for cnv in sp_tree.findall(".//{%s}cNvPr" % P_NS):
        try:
            existing_ids.append(int(cnv.attrib.get("id", "0")))
        except ValueError:
            pass
    new_id = (max(existing_ids) + 1) if existing_ids else 900

    sp = _lxml_etree.SubElement(sp_tree, "{%s}sp" % P_NS)
    nv_sp_pr = _lxml_etree.SubElement(sp, "{%s}nvSpPr" % P_NS)
    _lxml_etree.SubElement(
        nv_sp_pr, "{%s}cNvPr" % P_NS, id=str(new_id), name=ftr_name
    )
    c_nv_sp_pr = _lxml_etree.SubElement(nv_sp_pr, "{%s}cNvSpPr" % P_NS)
    _lxml_etree.SubElement(c_nv_sp_pr, "{%s}spLocks" % A_NS, noGrp="1")
    nv_pr = _lxml_etree.SubElement(nv_sp_pr, "{%s}nvPr" % P_NS)
    _lxml_etree.SubElement(nv_pr, "{%s}ph" % P_NS, type="ftr", idx=str(ftr_idx))

    sp_pr = _lxml_etree.SubElement(sp, "{%s}spPr" % P_NS)
    xfrm = _lxml_etree.SubElement(sp_pr, "{%s}xfrm" % A_NS)
    _lxml_etree.SubElement(
        xfrm, "{%s}off" % A_NS, x=str(area["left"]), y=str(area["top"])
    )
    _lxml_etree.SubElement(
        xfrm, "{%s}ext" % A_NS, cx=str(area["width"]), cy=str(area["height"])
    )
    prst_geom = _lxml_etree.SubElement(sp_pr, "{%s}prstGeom" % A_NS, prst="rect")
    _lxml_etree.SubElement(prst_geom, "{%s}avLst" % A_NS)

    tx_body = _lxml_etree.SubElement(sp, "{%s}txBody" % P_NS)
    body_pr = _lxml_etree.SubElement(tx_body, "{%s}bodyPr" % A_NS, wrap="square")
    _lxml_etree.SubElement(body_pr, "{%s}noAutofit" % A_NS)
    _lxml_etree.SubElement(tx_body, "{%s}lstStyle" % A_NS)
    p_elem = _lxml_etree.SubElement(tx_body, "{%s}p" % A_NS)
    r_elem = _lxml_etree.SubElement(p_elem, "{%s}r" % A_NS)
    r_pr = _lxml_etree.SubElement(r_elem, "{%s}rPr" % A_NS, lang="en-US", sz="1000")
    solid = _lxml_etree.SubElement(r_pr, "{%s}solidFill" % A_NS)
    _lxml_etree.SubElement(solid, "{%s}srgbClr" % A_NS, val=fg_hex.lstrip("#"))
    t_elem = _lxml_etree.SubElement(r_elem, "{%s}t" % A_NS)
    t_elem.text = footer_text

    return (new_id, fg_hex, adjusted)


def _remove_unused_placeholders(slide: Any, used_shape_ids: Set[int]) -> List[str]:
    """Delete EVERY unpopulated/empty placeholder shape on slide (including empty Title 1)."""
    removed_names: List[str] = []
    for shape in list(slide.shapes):
        if not shape.is_placeholder:
            continue
        is_used = shape.shape_id in used_shape_ids
        has_text = False
        if shape.has_text_frame:
            has_text = bool((shape.text_frame.text or "").strip())
        has_table = getattr(shape, "has_table", False)
        is_pic = shape._element.tag == ("{%s}pic" % P_NS)
        if (not is_used) or (not has_text and not has_table and not is_pic):
            removed_names.append(str(shape.name))
            parent = shape._element.getparent()
            if parent is not None:
                parent.remove(shape._element)
    return removed_names


def _set_cell_fill_hex(cell: Any, hex_color: str) -> None:
    r, g, b = hex_to_rgb(hex_color)
    cell.fill.solid()
    cell.fill.fore_color.rgb = _RGBColor(r, g, b)


def _restore_verbatim_template_parts(
    raw_pptx_path: Path,
    template_parts: Dict[str, bytes],
    expected_hashes: Dict[str, str],
    dest_pptx_path: Path,
) -> Dict[str, str]:
    """Rewrite output PPTX atomically restoring exact original master/layout/theme XML bytes."""
    buf_path = raw_pptx_path.parent / ("restored_" + raw_pptx_path.name)
    written_parts: Set[str] = set()

    with zipfile.ZipFile(str(raw_pptx_path), "r") as zin:
        with zipfile.ZipFile(
            str(buf_path), "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                name = item.filename
                if name in template_parts:
                    zout.writestr(name, template_parts[name])
                    written_parts.add(name)
                else:
                    zout.writestr(name, zin.read(name))
            for missing_part in sorted(set(template_parts.keys()) - written_parts):
                zout.writestr(missing_part, template_parts[missing_part])

    final_bytes = buf_path.read_bytes()
    atomic_write_bytes(dest_pptx_path, final_bytes)

    actual_hashes = compute_template_part_hashes(dest_pptx_path)
    if actual_hashes != expected_hashes:
        mismatches = []
        for k in sorted(set(expected_hashes.keys()) | set(actual_hashes.keys())):
            if expected_hashes.get(k) != actual_hashes.get(k):
                mismatches.append(k)
        raise MigrationError(
            "Verbatim template SHA-256 verification failed on parts: %s"
            % ", ".join(mismatches)
        )
    return actual_hashes


def build_fitted_deck(
    template_path: Union[str, Path],
    spec: Dict[str, Any],
    output_pptx_path: Union[str, Path],
    base_dir: Optional[Union[str, Path]] = None,
    report_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Adapt source-bound slide spec onto template PPTX enforcing all Q10 invariants."""
    _require_pptx()
    tmpl_resolved = validate_safe_path(template_path, allow_missing=False)
    out_resolved = validate_safe_path(output_pptx_path, base_dir=base_dir, allow_missing=True)

    template_info = probe_template_pptx(tmpl_resolved)
    expected_hashes = dict(template_info["preserved_part_sha256"])

    template_parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(str(tmpl_resolved), "r") as zf:
        for name in sorted(zf.namelist()):
            if _is_preserved_template_part(name):
                template_parts[name] = zf.read(name)

    layouts_meta = template_info["layouts"]
    if not layouts_meta:
        raise MigrationError("Template PPTX exposes zero slide layouts")

    case_id = spec.get("case_id")
    footer_cfg = spec.get("footer") if isinstance(spec.get("footer"), dict) else {}
    footer_enabled = bool(footer_cfg.get("enabled", False))
    global_footer_text = str(footer_cfg.get("text", "")).strip()

    slides_spec = spec.get("slides")
    if not isinstance(slides_spec, list) or len(slides_spec) == 0:
        raise MigrationError("Spec must contain a non-empty 'slides' list")

    prs = _Presentation(str(tmpl_resolved))
    removed_sample_slides = _clear_existing_slides(prs)

    warnings: List[str] = []
    slide_reports: List[Dict[str, Any]] = []
    row_binding_manifest: List[Dict[str, Any]] = []

    for idx, s_spec in enumerate(slides_spec):
        slide_num = idx + 1
        role = str(s_spec.get("role", "cover" if idx == 0 else "content")).lower()
        is_cover = role == "cover" or idx == 0

        layout_idx = int(s_spec.get("layout_index", 0))
        if layout_idx < 0 or layout_idx >= len(prs.slide_layouts):
            raise MigrationError(
                "Slide %d requested invalid layout_index=%d (template has %d layouts)"
                % (slide_num, layout_idx, len(prs.slide_layouts))
            )

        layout = prs.slide_layouts[layout_idx]
        layout_info = layouts_meta[layout_idx]
        bg_hex = layout_info["background_hex"]
        dark_bg = layout_info["theme_tone"] == "dark"

        slide = prs.slides.add_slide(layout)
        used_ids: Set[int] = set()
        slide_rec: Dict[str, Any] = {
            "slide_number": slide_num,
            "role": role,
            "layout_index": layout_idx,
            "layout_name": layout_info["name"],
            "background_hex": bg_hex,
            "theme_tone": layout_info["theme_tone"],
            "title_fit": None,
            "wcag_adjustments": [],
            "removed_unused_placeholders": [],
            "images": [],
            "table_binding": None,
            "footer_populated": False,
        }

        # 1. Title placeholder (only if non-empty title provided; otherwise Title 1 gets removed!)
        raw_title = s_spec.get("title")
        title_text = str(raw_title).strip() if raw_title is not None else ""
        if is_cover and title_text:
            title_text, stripped_cid = sanitize_cover_text(title_text, case_id)
            if stripped_cid:
                warnings.append(
                    "Slide %d cover title contained internal case_id %r; stripped before rendering"
                    % (slide_num, case_id)
                )

        if title_text:
            title_ph = _find_slide_placeholder(slide, ("title", "ctrtitle"))
            if title_ph is not None:
                ph_idx = title_ph.placeholder_format.idx
                ph_meta = _find_layout_placeholder_meta(
                    layout_info, ph_idx, ("title", "ctrtitle")
                )
                area = (
                    {
                        "left": int(ph_meta["left"]),
                        "top": int(ph_meta["top"]),
                        "width": int(ph_meta["width"]),
                        "height": int(ph_meta["height"]),
                    }
                    if ph_meta
                    else dict(layout_info["safe_zones"]["header"])
                )
                inherited_pt = (
                    float(ph_meta["inherited_font_pt"]) if ph_meta else 28.0
                )
                _set_explicit_placeholder_area(title_ph, area)

                fit = compute_title_fit(
                    title_text=title_text,
                    width_emu=area["width"],
                    height_emu=area["height"],
                    inherited_font_pt=inherited_pt,
                )
                slide_rec["title_fit"] = fit

                tf = title_ph.text_frame
                tf.clear()
                tf.word_wrap = True
                tf.auto_size = _MSO_AUTO_SIZE.NONE
                if fit["should_shrink"]:
                    tf.vertical_anchor = _MSO_ANCHOR.MIDDLE

                p = tf.paragraphs[0]
                run = p.add_run()
                run.text = title_text
                if fit["should_shrink"]:
                    run.font.size = _Pt(fit["chosen_font_pt"])
                    if fit["tight_at_min"]:
                        warnings.append(
                            "Slide %d long title reached minimum 14 pt shrink bound"
                            % slide_num
                        )

                req_title_color = s_spec.get("title_color")
                title_fg, title_adj, title_ratio = choose_wcag_color(
                    req_title_color, bg_hex, is_large_text=True, muted=False
                )
                _set_run_color_hex(run, title_fg)
                if title_adj:
                    msg = (
                        "Slide %d title color %s adjusted to %s (contrast %.2f:1 on %s)"
                        % (slide_num, req_title_color, title_fg, title_ratio, bg_hex)
                    )
                    slide_rec["wcag_adjustments"].append(msg)
                    warnings.append(msg)
                used_ids.add(title_ph.shape_id)

        # 2. Subtitle placeholder (typically on cover slides)
        raw_subtitle = s_spec.get("subtitle")
        subtitle_text = str(raw_subtitle).strip() if raw_subtitle is not None else ""
        if is_cover and subtitle_text:
            subtitle_text, stripped_sub = sanitize_cover_text(subtitle_text, case_id)
            if stripped_sub:
                warnings.append(
                    "Slide %d cover subtitle contained internal case_id %r; stripped before rendering"
                    % (slide_num, case_id)
                )

        if subtitle_text:
            sub_ph = _find_slide_placeholder(
                slide, ("subtitle", "body", "obj"), exclude_ids=used_ids
            )
            if sub_ph is not None:
                ph_idx = sub_ph.placeholder_format.idx
                ph_meta = _find_layout_placeholder_meta(
                    layout_info, ph_idx, ("subtitle", "body")
                )
                area = (
                    {
                        "left": int(ph_meta["left"]),
                        "top": int(ph_meta["top"]),
                        "width": int(ph_meta["width"]),
                        "height": int(ph_meta["height"]),
                    }
                    if ph_meta
                    else dict(layout_info["safe_zones"]["body"])
                )
                _set_explicit_placeholder_area(sub_ph, area)
                tf = sub_ph.text_frame
                tf.clear()
                tf.word_wrap = True
                tf.auto_size = _MSO_AUTO_SIZE.NONE
                p = tf.paragraphs[0]
                run = p.add_run()
                run.text = subtitle_text
                run.font.size = _Pt(18)
                sub_fg, sub_adj, sub_ratio = choose_wcag_color(
                    s_spec.get("subtitle_color"), bg_hex, is_large_text=False, muted=True
                )
                _set_run_color_hex(run, sub_fg)
                if sub_adj:
                    msg = (
                        "Slide %d subtitle color adjusted to %s (contrast %.2f:1 on %s)"
                        % (slide_num, sub_fg, sub_ratio, bg_hex)
                    )
                    slide_rec["wcag_adjustments"].append(msg)
                    warnings.append(msg)
                used_ids.add(sub_ph.shape_id)

        # 3. Structured bullets / body placeholder (1-to-1 list binding when source_items given)
        bullets = validate_and_bind_list_items(s_spec)
        if is_cover and bullets:
            sanitized_bullets = []
            for b in bullets:
                cb, stripped_b = sanitize_cover_text(b, case_id)
                if stripped_b:
                    warnings.append(
                        "Slide %d cover bullet contained internal case_id %r; stripped"
                        % (slide_num, case_id)
                    )
                if cb:
                    sanitized_bullets.append(cb)
            bullets = sanitized_bullets

        has_table = isinstance(s_spec.get("table"), dict)
        has_image = isinstance(s_spec.get("image"), dict)

        if bullets and not has_table:
            body_ph = _find_slide_placeholder(
                slide, ("body", "obj"), exclude_ids=used_ids
            )
            if body_ph is not None:
                ph_idx = body_ph.placeholder_format.idx
                ph_meta = _find_layout_placeholder_meta(
                    layout_info, ph_idx, ("body", "obj")
                )
                area = (
                    {
                        "left": int(ph_meta["left"]),
                        "top": int(ph_meta["top"]),
                        "width": int(ph_meta["width"]),
                        "height": int(ph_meta["height"]),
                    }
                    if ph_meta
                    else dict(layout_info["safe_zones"]["body"])
                )
                _set_explicit_placeholder_area(body_ph, area)
                tf = body_ph.text_frame
                tf.clear()
                tf.word_wrap = True
                tf.auto_size = _MSO_AUTO_SIZE.NONE

                body_fg, body_adj, body_ratio = choose_wcag_color(
                    s_spec.get("text_color"), bg_hex, is_large_text=False, muted=False
                )
                if body_adj:
                    msg = (
                        "Slide %d body text color %s adjusted to %s (contrast %.2f:1 on %s)"
                        % (slide_num, s_spec.get("text_color"), body_fg, body_ratio, bg_hex)
                    )
                    slide_rec["wcag_adjustments"].append(msg)
                    warnings.append(msg)

                bullet_pt = 16 if len(bullets) <= 5 else 14
                for b_idx, item in enumerate(bullets):
                    p = tf.paragraphs[0] if b_idx == 0 else tf.add_paragraph()
                    p.space_after = _Pt(8)
                    run = p.add_run()
                    run.text = item
                    run.font.size = _Pt(bullet_pt)
                    _set_run_color_hex(run, body_fg)
                used_ids.add(body_ph.shape_id)

        # 4. Structured table with strict 1-to-1 row binding
        if has_table:
            bound_tbl = validate_and_bind_table_rows(
                s_spec["table"], base_dir=base_dir
            )
            headers = bound_tbl["headers"]
            rows = bound_tbl["rows"]
            row_binding_manifest.append(
                {
                    "slide_number": slide_num,
                    "headers": headers,
                    "row_count": len(rows),
                    "source_row_count": bound_tbl["source_row_count"],
                }
            )
            slide_rec["table_binding"] = {
                "row_count": len(rows),
                "source_row_count": bound_tbl["source_row_count"],
                "strict_1to1_verified": True,
            }

            body_zone = dict(layout_info["safe_zones"]["body"])
            tbl_shape = slide.shapes.add_table(
                len(rows) + 1,
                len(headers),
                _Emu(body_zone["left"]),
                _Emu(body_zone["top"]),
                _Emu(body_zone["width"]),
                _Emu(min(body_zone["height"], int((len(rows) + 1) * 0.58 * EMU_PER_INCH))),
            )
            tbl = tbl_shape.table

            header_bg = "#0B3954" if not dark_bg else "#134B70"
            header_fg = "#FFFFFF"
            row_even_bg = "#FFFFFF" if not dark_bg else "#102A43"
            row_odd_bg = "#EAF2F8" if not dark_bg else "#163652"
            cell_fg = "#0A1F33" if not dark_bg else "#F4F8FB"

            for c_idx, h_text in enumerate(headers):
                cell = tbl.cell(0, c_idx)
                _set_cell_fill_hex(cell, header_bg)
                tf = cell.text_frame
                tf.clear()
                tf.word_wrap = True
                tf.auto_size = _MSO_AUTO_SIZE.NONE
                p = tf.paragraphs[0]
                run = p.add_run()
                run.text = h_text
                run.font.bold = True
                run.font.size = _Pt(13)
                _set_run_color_hex(run, header_fg)

            for r_idx, row_vals in enumerate(rows):
                bg_row = row_even_bg if r_idx % 2 == 0 else row_odd_bg
                for c_idx, val in enumerate(row_vals):
                    cell = tbl.cell(r_idx + 1, c_idx)
                    _set_cell_fill_hex(cell, bg_row)
                    tf = cell.text_frame
                    tf.clear()
                    tf.word_wrap = True
                    tf.auto_size = _MSO_AUTO_SIZE.NONE
                    p = tf.paragraphs[0]
                    run = p.add_run()
                    run.text = val
                    run.font.size = _Pt(12)
                    _set_run_color_hex(run, cell_fg)

        # 5. Image placement with <= 5% aspect distortion guard
        if has_image:
            img_spec = s_spec["image"]
            img_path = validate_safe_path(
                img_spec["path"], base_dir=base_dir, allow_missing=False
            )
            dims = read_image_dimensions(img_path)
            if dims is None:
                raise MigrationError("Could not read image dimensions: %s" % img_path)
            nat_w, nat_h = dims

            pic_meta = _find_layout_placeholder_meta(layout_info, -999, ("pic",))
            if pic_meta is not None:
                img_box = {
                    "left": int(pic_meta["left"]),
                    "top": int(pic_meta["top"]),
                    "width": int(pic_meta["width"]),
                    "height": int(pic_meta["height"]),
                }
            else:
                bz = layout_info["safe_zones"]["body"]
                cap_reserve = int(0.65 * EMU_PER_INCH) if img_spec.get("caption") else 0
                img_box = {
                    "left": int(bz["left"]),
                    "top": int(bz["top"]),
                    "width": int(bz["width"]),
                    "height": max(int(1.5 * EMU_PER_INCH), int(bz["height"]) - cap_reserve),
                }

            req_w_emu = (
                int(float(img_spec["width_in"]) * EMU_PER_INCH)
                if img_spec.get("width_in")
                else None
            )
            req_h_emu = (
                int(float(img_spec["height_in"]) * EMU_PER_INCH)
                if img_spec.get("height_in")
                else None
            )
            fitted_box, distortion, ar_adjusted = compute_aspect_fitted_box(
                nat_w=nat_w,
                nat_h=nat_h,
                box_left=img_box["left"],
                box_top=img_box["top"],
                box_width=img_box["width"],
                box_height=img_box["height"],
                requested_width=req_w_emu,
                requested_height=req_h_emu,
            )
            if ar_adjusted:
                warnings.append(
                    "Slide %d requested distorted image box for %s; auto-refitted to %.2f%% distortion"
                    % (slide_num, img_path.name, distortion * 100.0)
                )

            slide.shapes.add_picture(
                str(img_path),
                _Emu(fitted_box["left"]),
                _Emu(fitted_box["top"]),
                width=_Emu(fitted_box["width"]),
                height=_Emu(fitted_box["height"]),
            )
            slide_rec["images"].append(
                {
                    "path": str(img_path),
                    "natural_px": [nat_w, nat_h],
                    "fitted_emu": fitted_box,
                    "aspect_distortion": distortion,
                    "auto_refitted": ar_adjusted,
                }
            )

            caption_text = str(img_spec.get("caption", "")).strip()
            if caption_text:
                if is_cover:
                    caption_text, _ = sanitize_cover_text(caption_text, case_id)
                cap_ph = _find_slide_placeholder(
                    slide, ("body", "obj"), exclude_ids=used_ids
                )
                if cap_ph is not None:
                    cap_idx = cap_ph.placeholder_format.idx
                    cap_meta = _find_layout_placeholder_meta(
                        layout_info, cap_idx, ("body",)
                    )
                    cap_area = (
                        {
                            "left": int(cap_meta["left"]),
                            "top": int(cap_meta["top"]),
                            "width": int(cap_meta["width"]),
                            "height": int(cap_meta["height"]),
                        }
                        if cap_meta
                        else {
                            "left": img_box["left"],
                            "top": img_box["top"] + img_box["height"] + int(0.1 * EMU_PER_INCH),
                            "width": img_box["width"],
                            "height": int(0.5 * EMU_PER_INCH),
                        }
                    )
                    _set_explicit_placeholder_area(cap_ph, cap_area)
                    tf = cap_ph.text_frame
                    tf.clear()
                    tf.word_wrap = True
                    tf.auto_size = _MSO_AUTO_SIZE.NONE
                    p = tf.paragraphs[0]
                    run = p.add_run()
                    run.text = caption_text
                    run.font.size = _Pt(13)
                    cap_fg, _, _ = choose_wcag_color(
                        None, bg_hex, is_large_text=False, muted=True
                    )
                    _set_run_color_hex(run, cap_fg)
                    used_ids.add(cap_ph.shape_id)

        # 6. Footer placeholder ONLY when explicitly requested
        slide_footer = s_spec.get("footer_text")
        eff_footer = ""
        if footer_enabled:
            eff_footer = str(slide_footer if slide_footer is not None else global_footer_text).strip()
            if is_cover and eff_footer:
                eff_footer, stripped_f = sanitize_cover_text(eff_footer, case_id)
                if stripped_f:
                    warnings.append(
                        "Slide %d cover footer contained internal case_id %r; stripped"
                        % (slide_num, case_id)
                    )

        if footer_enabled and eff_footer:
            ftr_ref, _, ftr_adj = _materialize_footer_placeholder(
                slide=slide,
                layout_info=layout_info,
                footer_text=eff_footer,
                bg_hex=bg_hex,
                requested_color=footer_cfg.get("color"),
            )
            if isinstance(ftr_ref, int):
                used_ids.add(ftr_ref)
            else:
                used_ids.add(ftr_ref.shape_id)
            slide_rec["footer_populated"] = True
            if ftr_adj:
                warnings.append("Slide %d footer color adjusted for WCAG contrast" % slide_num)

        # 7. Remove ALL unused empty placeholders (including empty Title 1 and unrequested footers)
        removed_phs = _remove_unused_placeholders(slide, used_ids)
        slide_rec["removed_unused_placeholders"] = removed_phs

        # 8. Strip ALL <a:normAutofit> and <a:spAutoFit> tags slide-wide
        _strip_autofit_from_slide(slide)
        slide_reports.append(slide_rec)

    tmp_dir = make_temp_dir("bathymetry_build_")
    try:
        raw_out = tmp_dir / "raw_deck.pptx"
        prs.save(str(raw_out))
        verified_hashes = _restore_verbatim_template_parts(
            raw_pptx_path=raw_out,
            template_parts=template_parts,
            expected_hashes=expected_hashes,
            dest_pptx_path=out_resolved,
        )
    finally:
        cleanup_temp_dir(tmp_dir)

    build_report: Dict[str, Any] = {
        "schema_version": "1.0",
        "status": "built",
        "template_path": str(tmpl_resolved),
        "output_pptx": str(out_resolved),
        "case_id": case_id,
        "footer_enabled": footer_enabled,
        "removed_template_sample_slides": removed_sample_slides,
        "slide_count": len(slide_reports),
        "preserved_template_parts": len(verified_hashes),
        "template_sha256_verified": True,
        "row_binding_manifest": row_binding_manifest,
        "slides": slide_reports,
        "warnings": warnings,
    }

    if report_path is not None:
        atomic_write_json(report_path, build_report, base_dir=base_dir)
        build_report["report_path"] = str(Path(report_path).resolve())

    return build_report


def create_synthetic_png(
    dest_path: Union[str, Path],
    width: int = 800,
    height: int = 400,
    top_rgb: Tuple[int, int, int] = (7, 42, 74),
    bottom_rgb: Tuple[int, int, int] = (14, 138, 168),
) -> Path:
    """Write a valid RGB PNG gradient (bathymetric depth swath) in pure stdlib."""
    resolved = validate_safe_path(dest_path, allow_missing=True)
    resolved.parent.mkdir(parents=True, exist_ok=True)

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    denom = max(1, height - 1)
    for y in range(height):
        frac = float(y) / float(denom)
        r = int(round(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * frac))
        g = int(round(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * frac))
        b = int(round(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * frac))
        raw_rows.append(0)
        raw_rows.extend(bytes((r, g, b)) * width)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )
    atomic_write_bytes(resolved, png_bytes)
    return resolved


def _set_layout_bg_and_name(layout: Any, name: str, bg_hex: str) -> None:
    """Customize a slide layout name and solid background color in OOXML."""
    csld = layout._element.find("{%s}cSld" % P_NS)
    if csld is None:
        return
    csld.attrib["name"] = name
    existing_bg = csld.find("{%s}bg" % P_NS)
    if existing_bg is not None:
        csld.remove(existing_bg)
    bg = _lxml_etree.Element("{%s}bg" % P_NS)
    bg_pr = _lxml_etree.SubElement(bg, "{%s}bgPr" % P_NS)
    solid = _lxml_etree.SubElement(bg_pr, "{%s}solidFill" % A_NS)
    _lxml_etree.SubElement(solid, "{%s}srgbClr" % A_NS, val=bg_hex.lstrip("#").upper())
    _lxml_etree.SubElement(bg_pr, "{%s}effectLst" % A_NS)
    csld.insert(0, bg)


def _set_layout_placeholder_geom_and_font(
    layout: Any,
    ph_type_match: Sequence[str],
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    font_pt: Optional[float] = None,
) -> None:
    """Set explicit layout placeholder bounds and inherited default font size."""
    wanted = set(t.lower() for t in ph_type_match)
    sp_tree = layout._element.find("{%s}cSld/{%s}spTree" % (P_NS, P_NS))
    if sp_tree is None:
        return
    for sp in sp_tree.findall("{%s}sp" % P_NS):
        ph = sp.find("{%s}nvSpPr/{%s}nvPr/{%s}ph" % (P_NS, P_NS, P_NS))
        if ph is None:
            continue
        ptype = ph.attrib.get("type", "body").lower()
        if ptype not in wanted:
            continue
        sp_pr = sp.find("{%s}spPr" % P_NS)
        if sp_pr is None:
            sp_pr = _lxml_etree.SubElement(sp, "{%s}spPr" % P_NS)
        xfrm = sp_pr.find("{%s}xfrm" % A_NS)
        if xfrm is None:
            xfrm = _lxml_etree.SubElement(sp_pr, "{%s}xfrm" % A_NS)
        for child in list(xfrm):
            xfrm.remove(child)
        _lxml_etree.SubElement(
            xfrm,
            "{%s}off" % A_NS,
            x=str(int(left_in * EMU_PER_INCH)),
            y=str(int(top_in * EMU_PER_INCH)),
        )
        _lxml_etree.SubElement(
            xfrm,
            "{%s}ext" % A_NS,
            cx=str(int(width_in * EMU_PER_INCH)),
            cy=str(int(height_in * EMU_PER_INCH)),
        )
        if font_pt is not None:
            tx_body = sp.find("{%s}txBody" % P_NS)
            if tx_body is not None:
                lst_style = tx_body.find("{%s}lstStyle" % A_NS)
                if lst_style is None:
                    lst_style = _lxml_etree.SubElement(tx_body, "{%s}lstStyle" % A_NS)
                lvl1 = lst_style.find("{%s}lvl1pPr" % A_NS)
                if lvl1 is None:
                    lvl1 = _lxml_etree.SubElement(lst_style, "{%s}lvl1pPr" % A_NS)
                def_rpr = lvl1.find("{%s}defRPr" % A_NS)
                if def_rpr is None:
                    def_rpr = _lxml_etree.SubElement(lvl1, "{%s}defRPr" % A_NS)
                def_rpr.attrib["sz"] = str(int(round(font_pt * 100)))


def create_marine_template_pptx(dest_path: Union[str, Path]) -> Path:
    """Generate a branded 16:9 light+dark marine bathymetry template PPTX."""
    _require_pptx()
    resolved = validate_safe_path(dest_path, allow_missing=True)
    resolved.parent.mkdir(parents=True, exist_ok=True)

    prs = _Presentation()
    prs.slide_width = _Inches(13.333)
    prs.slide_height = _Inches(7.5)

    # Layout 0: Abyssal Cover Dark (#071A2F)
    lay0 = prs.slide_layouts[0]
    _set_layout_bg_and_name(lay0, "Abyssal Cover Dark", "#071A2F")
    _set_layout_placeholder_geom_and_font(lay0, ("ctrtitle", "title"), 0.8, 1.4, 11.7, 1.8, 36.0)
    _set_layout_placeholder_geom_and_font(lay0, ("subtitle",), 0.8, 3.6, 11.7, 1.2, 20.0)
    _set_layout_placeholder_geom_and_font(lay0, ("ftr",), 0.8, 6.85, 8.5, 0.4, 10.0)

    # Layout 1: Hydrography Light Content (#F7FAFC)
    lay1 = prs.slide_layouts[1]
    _set_layout_bg_and_name(lay1, "Hydrography Light Content", "#F7FAFC")
    _set_layout_placeholder_geom_and_font(lay1, ("title",), 0.7, 0.45, 11.9, 0.95, 28.0)
    _set_layout_placeholder_geom_and_font(lay1, ("body", "obj"), 0.7, 1.65, 11.9, 5.0, 18.0)
    _set_layout_placeholder_geom_and_font(lay1, ("ftr",), 0.7, 6.85, 8.5, 0.4, 10.0)

    # Layout 2: Hadal Highlight Dark (#0B2545)
    lay2 = prs.slide_layouts[2]
    _set_layout_bg_and_name(lay2, "Hadal Highlight Dark", "#0B2545")
    _set_layout_placeholder_geom_and_font(lay2, ("title",), 0.7, 0.45, 11.9, 0.95, 28.0)
    _set_layout_placeholder_geom_and_font(lay2, ("body",), 0.7, 1.65, 11.9, 5.0, 18.0)
    _set_layout_placeholder_geom_and_font(lay2, ("ftr",), 0.7, 6.85, 8.5, 0.4, 10.0)

    # Layout 8: Bathymetry Figure Light (#F7FAFC)
    lay8 = prs.slide_layouts[8]
    _set_layout_bg_and_name(lay8, "Bathymetry Figure Light", "#F7FAFC")
    _set_layout_placeholder_geom_and_font(lay8, ("title",), 0.7, 0.45, 11.9, 0.95, 28.0)
    _set_layout_placeholder_geom_and_font(lay8, ("pic",), 0.7, 1.60, 11.9, 4.35, None)
    _set_layout_placeholder_geom_and_font(lay8, ("body",), 0.7, 6.05, 11.9, 0.65, 13.0)
    _set_layout_placeholder_geom_and_font(lay8, ("ftr",), 0.7, 6.85, 8.5, 0.4, 10.0)

    # Add 1 template sample slide so build verifies clean sample removal
    sample = prs.slides.add_slide(lay0)
    if sample.shapes.title is not None:
        sample.shapes.title.text = "Template Sample Cover"

    tmp_dir = make_temp_dir("bathymetry_tmpl_")
    try:
        tmp_file = tmp_dir / "template.pptx"
        prs.save(str(tmp_file))
        atomic_write_bytes(resolved, tmp_file.read_bytes())
    finally:
        cleanup_temp_dir(tmp_dir)
    return resolved


def create_synthetic_source_deck(dest_path: Union[str, Path]) -> Path:
    """Generate a synthetic marine CTD expedition starting deck for demo and tests."""
    _require_pptx()
    resolved = validate_safe_path(dest_path, allow_missing=True)
    resolved.parent.mkdir(parents=True, exist_ok=True)

    prs = _Presentation()
    prs.slide_width = _Inches(13.333)
    prs.slide_height = _Inches(7.5)

    s0 = prs.slides.add_slide(prs.slide_layouts[0])
    s0.shapes.title.text = "Mariana Trench Bathymetry and Deep CTD Expedition"
    if len(s0.placeholders) > 1:
        s0.placeholders[1].text = "Challenger Deep Multibeam Swath and Biogeochemical Profiles"

    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Hadal Hydrographic Transect Sampling Protocol"
    body = s1.placeholders[1].text_frame
    body.text = "Full-ocean-depth Sea-Bird 911plus CTD rosette deployment to 10,890 m"
    for line in (
        "Continuous dissolved oxygen optode and transmissometer profiling",
        "Winkler titration and discrete silicate calibration on Niskin casts",
        "Multibeam 12 kHz swath coregistration with abyssal mooring transponders",
    ):
        p = body.add_paragraph()
        p.text = line

    tmp_dir = make_temp_dir("bathymetry_src_")
    try:
        tmp_file = tmp_dir / "source.pptx"
        prs.save(str(tmp_file))
        atomic_write_bytes(resolved, tmp_file.read_bytes())
    finally:
        cleanup_temp_dir(tmp_dir)
    return resolved
