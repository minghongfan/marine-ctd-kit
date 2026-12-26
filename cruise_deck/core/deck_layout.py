import sys; sys.dont_write_bytecode = True

"""Evidence-first 16:9 native PPTX deck builder with template preservation and CJK support."""

import fnmatch
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core.contract import (
    PathSecurityError,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    discover_case_config,
    ensure_safe_path,
    make_warning,
    merge_output_contracts,
)
from core.paper_ingest import (
    QUANT_CLAIM_RE,
    discover_input_artifacts,
    extract_evidence_candidates,
    inspect_template_pptx,
    read_image_dimensions,
)

try:
    from pptx import Presentation  # type: ignore
    from pptx.chart.data import CategoryChartData  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.chart import (  # type: ignore
        XL_AXIS_CROSSES,
        XL_CHART_TYPE,
        XL_LEGEND_POSITION,
        XL_TICK_LABEL_POSITION,
    )
    from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    CategoryChartData = None
    RGBColor = None
    XL_AXIS_CROSSES = None
    XL_CHART_TYPE = None
    XL_LEGEND_POSITION = None
    XL_TICK_LABEL_POSITION = None
    MSO_SHAPE = None
    PP_PLACEHOLDER = None
    MSO_ANCHOR = None
    PP_ALIGN = None
    qn = None
    OxmlElement = None
    Inches = None
    Pt = None
    HAS_PPTX = False


SLIDE_WIDTH_IN = 13.333
SLIDE_HEIGHT_IN = 7.5
MARGIN_X = 0.55
MARGIN_TOP = 0.42
MARGIN_BOTTOM = 0.42
CONTENT_WIDTH_IN = SLIDE_WIDTH_IN - 2.0 * MARGIN_X

DEFAULT_EA_FONT = "Noto Sans CJK SC"
CJK_FONT_HINTS = (
    "cjk",
    "yahei",
    "pingfang",
    "source han",
    "noto sans sc",
    "noto serif sc",
    "simhei",
    "simsun",
    "kaiti",
    "fangsong",
    "heiti",
    "songti",
    "meiryo",
    "gothic",
    "malgun",
)
PRESERVED_TEMPLATE_XML_RE = re.compile(
    r"^ppt/(?:slideMasters|slideLayouts|theme)/[^/]+\.xml$"
)

DEFAULT_PALETTE: Dict[str, str] = {
    "navy": "#0B2545",
    "teal": "#136F63",
    "blue": "#1D4E89",
    "coral": "#C84B31",
    "surface": "#F4F7FA",
    "card_bg": "#FFFFFF",
    "ink": "#102A43",
    "muted": "#486581",
    "rule": "#BCCCDC",
    "white": "#FFFFFF",
    "alt_row": "#EEF4F8",
}

DEFAULT_WPM = 135.0
MAX_ASPECT_DISTORTION = 0.05

# Secondary broad numeric pattern for catching numeric table/chart cells.
TABLE_NUM_RE = re.compile(r"(?P<sign>[+\-−]?)(?P<num>\d+(?:,\d{3})*(?:\.\d+)?)")


def parse_hex_color(hex_str: str, fallback: str = "#0B2545") -> Tuple[int, int, int]:
    """Parse #RRGGBB hex string into (r, g, b) integer tuple."""
    candidate = str(hex_str or "").strip().lstrip("#")
    if len(candidate) != 6 or not re.fullmatch(r"[0-9A-Fa-f]{6}", candidate):
        candidate = fallback.lstrip("#")
    return (
        int(candidate[0:2], 16),
        int(candidate[2:4], 16),
        int(candidate[4:6], 16),
    )


def _rgb(hex_str: str, fallback: str = "#0B2545") -> Any:
    r, g, b = parse_hex_color(hex_str, fallback=fallback)
    return RGBColor(r, g, b)


def _relative_luminance(rgb_tuple: Tuple[int, int, int]) -> float:
    """Compute approximate WCAG relative luminance for dark/light contrast guards."""
    r, g, b = [c / 255.0 for c in rgb_tuple]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def resolve_palette(spec_palette: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Merge inspected template palette tokens onto the default scientific palette with contrast guards."""
    pal = dict(DEFAULT_PALETTE)
    if not isinstance(spec_palette, dict):
        return pal

    mapping = {
        "dk1": "ink",
        "dk2": "navy",
        "accent1": "blue",
        "accent2": "teal",
        "accent3": "coral",
        "lt2": "surface",
    }
    for src_key, dst_key in mapping.items():
        val = spec_palette.get(src_key) or spec_palette.get(dst_key)
        if isinstance(val, str) and re.fullmatch(r"#?[0-9A-Fa-f]{6}", val.strip()):
            norm = "#" + val.strip().lstrip("#").upper()
            lum = _relative_luminance(parse_hex_color(norm))
            # Guard readability: dark slots must remain dark; surface must remain light.
            if dst_key in ("navy", "ink") and lum > 0.35:
                continue
            if dst_key in ("blue", "teal", "coral") and lum > 0.70:
                continue
            if dst_key == "surface" and lum < 0.78:
                continue
            pal[dst_key] = norm

    # Direct overrides when explicit semantic keys are provided.
    for key in ("navy", "teal", "blue", "coral", "surface", "ink", "muted", "rule", "alt_row"):
        val = spec_palette.get(key)
        if isinstance(val, str) and re.fullmatch(r"#?[0-9A-Fa-f]{6}", val.strip()):
            pal[key] = "#" + val.strip().lstrip("#").upper()

    return pal


def compute_aspect_fit(
    natural_w: int,
    natural_h: int,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
) -> Dict[str, float]:
    """Fit an image into (box_x, box_y, box_w, box_h) preserving exact aspect ratio (<= 5% distortion)."""
    if natural_w <= 0 or natural_h <= 0 or box_w <= 0 or box_h <= 0:
        return {
            "x": box_x,
            "y": box_y,
            "w": max(0.5, box_w),
            "h": max(0.5, box_h),
            "natural_aspect": 1.0,
            "placed_aspect": 1.0,
            "distortion": 0.0,
        }

    nat_aspect = float(natural_w) / float(natural_h)
    box_aspect = float(box_w) / float(box_h)

    if nat_aspect >= box_aspect:
        placed_w = box_w
        placed_h = box_w / nat_aspect
    else:
        placed_h = box_h
        placed_w = box_h * nat_aspect

    placed_x = box_x + (box_w - placed_w) / 2.0
    placed_y = box_y + (box_h - placed_h) / 2.0
    placed_aspect = placed_w / placed_h if placed_h > 0 else nat_aspect
    distortion = abs(placed_aspect - nat_aspect) / nat_aspect if nat_aspect > 0 else 0.0

    return {
        "x": round(placed_x, 4),
        "y": round(placed_y, 4),
        "w": round(placed_w, 4),
        "h": round(placed_h, 4),
        "natural_aspect": round(nat_aspect, 4),
        "placed_aspect": round(placed_aspect, 4),
        "distortion": round(distortion, 6),
    }


def sanitize_no_case_id(text: str, case_id: Optional[str]) -> str:
    """Strip any accidental occurrence of internal case_id from slide-visible strings."""
    out = str(text or "")
    if case_id and str(case_id).strip():
        cid = str(case_id).strip()
        pattern = re.compile(re.escape(cid), re.IGNORECASE)
        out = pattern.sub("", out)
        # Clean stray separators left behind if case_id was embedded in metadata.
        out = re.sub(r"\s{2,}", " ", out)
        out = re.sub(r"\|\s*\|", "|", out)
        out = out.strip(" |-:")
    return out


def _set_cell_border(cell: Any, side: str, color_hex: Optional[str], width_pt: float = 1.0) -> None:
    """Configure a single PPTX table cell border side (lnT, lnB, lnL, lnR) via DrawingML XML."""
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    tag = qn("a:%s" % side)
    for existing in list(tcPr.findall(tag)):
        tcPr.remove(existing)

    ln = OxmlElement("a:%s" % side)
    if color_hex is None:
        ln.set("w", "0")
        ln.append(OxmlElement("a:noFill"))
    else:
        # 1 pt = 12700 EMU.
        ln.set("w", str(int(round(width_pt * 12700))))
        ln.set("cap", "flat")
        ln.set("cmpd", "sng")
        ln.set("algn", "ctr")
        solid_fill = OxmlElement("a:solidFill")
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", color_hex.lstrip("#").upper())
        solid_fill.append(srgb)
        ln.append(solid_fill)
        prst = OxmlElement("a:prstDash")
        prst.set("val", "solid")
        ln.append(prst)
    tcPr.append(ln)


def _set_cell_fill(cell: Any, color_hex: Optional[str]) -> None:
    """Apply or clear solid background fill on a table cell."""
    if color_hex is None:
        cell.fill.background()
    else:
        cell.fill.solid()
        cell.fill.fore_color.rgb = _rgb(color_hex)


def _set_shape_no_line(shape: Any) -> None:
    """Suppress border line on an auto-shape cleanly."""
    shape.line.fill.background()


def _configure_text_frame(
    tf: Any,
    margin_l: float = 0.08,
    margin_r: float = 0.08,
    margin_t: float = 0.05,
    margin_b: float = 0.05,
    anchor: Any = None,
) -> None:
    """Apply compact, consistent internal text frame margins and word wrapping."""
    tf.word_wrap = True
    tf.margin_left = Inches(margin_l)
    tf.margin_right = Inches(margin_r)
    tf.margin_top = Inches(margin_t)
    tf.margin_bottom = Inches(margin_b)
    if anchor is not None:
        tf.vertical_anchor = anchor


def _resolve_ea_font(font_name: str, ea_font_hint: str = "") -> str:
    """Choose East Asian (<a:ea>) typeface matching template hint or safe CJK fallback."""
    hint = str(ea_font_hint or "").strip()
    if hint:
        return hint
    low = str(font_name or "").strip().lower()
    if any(tok in low for tok in CJK_FONT_HINTS):
        return str(font_name).strip()
    return DEFAULT_EA_FONT


def _attach_ea_element(rpr_elem: Any, ea_face: str) -> None:
    """Write schema-valid <a:ea typeface='...'/> directly after <a:latin> inside an rPr/defRPr element."""
    if rpr_elem is None or qn is None or OxmlElement is None:
        return
    ea_tag = qn("a:ea")
    existing = rpr_elem.find(ea_tag)
    if existing is not None:
        existing.set("typeface", ea_face)
        return
    ea_el = OxmlElement("a:ea")
    ea_el.set("typeface", ea_face)
    latin_el = rpr_elem.find(qn("a:latin"))
    if latin_el is not None:
        latin_el.addnext(ea_el)
    else:
        cs_el = rpr_elem.find(qn("a:cs"))
        if cs_el is not None:
            cs_el.addprevious(ea_el)
        else:
            rpr_elem.append(ea_el)


def _set_run_font(run: Any, font_name: str, ea_font_name: Optional[str] = None) -> None:
    """Set Latin run font and attach matching <a:ea typeface='...'/> for CJK rendering."""
    run.font.name = font_name
    ea_face = _resolve_ea_font(font_name, ea_font_name or "")
    rPr = run._r.get_or_add_rPr()
    _attach_ea_element(rPr, ea_face)


def _set_chart_font(font_obj: Any, font_name: str, ea_font_name: Optional[str] = None) -> None:
    """Set chart font name and attach <a:ea typeface='...'/> on its XML properties element."""
    font_obj.name = font_name
    ea_face = _resolve_ea_font(font_name, ea_font_name or "")
    elem = getattr(font_obj, "_element", None)
    if elem is not None:
        _attach_ea_element(elem, ea_face)


def restore_template_xml_parts(
    source_pptx_bytes: bytes,
    saved_pptx_bytes: bytes,
) -> Tuple[bytes, Dict[str, Any]]:
    """Restore exact template slideMasters/slideLayouts/theme XML bytes and verify SHA-256 identity."""
    orig_parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(source_pptx_bytes), "r") as src_zf:
        for name in src_zf.namelist():
            if PRESERVED_TEMPLATE_XML_RE.match(name):
                orig_parts[name] = src_zf.read(name)

    if not orig_parts:
        return saved_pptx_bytes, {"verified": True, "preserved_count": 0, "parts": {}}

    orig_themes = sorted(n for n in orig_parts if n.startswith("ppt/theme/"))
    primary_theme_name = Path(orig_themes[0]).name if orig_themes else None

    # Identify any synthetic extra ppt/theme/*.xml (e.g., theme2.xml added by notesMaster default).
    extra_themes: List[str] = []
    with zipfile.ZipFile(io.BytesIO(saved_pptx_bytes), "r") as probe_zf:
        for name in probe_zf.namelist():
            if name.startswith("ppt/theme/") and name.endswith(".xml") and name not in orig_parts:
                extra_themes.append(name)

    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(saved_pptx_bytes), "r") as in_zf:
        with zipfile.ZipFile(out_buf, "w") as out_zf:
            for item in in_zf.infolist():
                fname = item.filename
                if primary_theme_name and fname in extra_themes:
                    continue
                if fname in orig_parts:
                    payload = orig_parts[fname]
                else:
                    payload = in_zf.read(fname)
                    if primary_theme_name and extra_themes:
                        if fname.startswith("ppt/notesMasters/_rels/") and fname.endswith(".rels"):
                            txt = payload.decode("utf-8")
                            for et in extra_themes:
                                txt = txt.replace("../theme/" + Path(et).name, "../theme/" + primary_theme_name)
                            payload = txt.encode("utf-8")
                        elif fname == "[Content_Types].xml":
                            txt = payload.decode("utf-8")
                            for et in extra_themes:
                                txt = re.sub(
                                    r'<Override\s+PartName="/%s"[^>]*/>' % re.escape(et),
                                    "",
                                    txt,
                                )
                            payload = txt.encode("utf-8")
                out_zf.writestr(item, payload, compress_type=item.compress_type)

    rebuilt_bytes = out_buf.getvalue()
    verified_hashes: Dict[str, str] = {}
    all_match = True
    with zipfile.ZipFile(io.BytesIO(rebuilt_bytes), "r") as chk_zf:
        chk_names = set(chk_zf.namelist())
        for name, orig_data in sorted(orig_parts.items()):
            orig_sha = hashlib.sha256(orig_data).hexdigest()
            if name not in chk_names:
                all_match = False
                continue
            new_sha = hashlib.sha256(chk_zf.read(name)).hexdigest()
            verified_hashes[name] = new_sha
            if new_sha != orig_sha:
                all_match = False

    return rebuilt_bytes, {
        "verified": all_match,
        "preserved_count": len(orig_parts),
        "parts": verified_hashes,
    }


def _add_paragraph(
    tf: Any,
    text: str,
    font_size_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
    font_name: str = "Calibri",
    ea_font_name: Optional[str] = None,
    align: Any = None,
    space_after_pt: float = 4.0,
    first: bool = False,
) -> Any:
    """Append or reuse first paragraph in a text frame with explicit Latin + <a:ea> run styling."""
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.text = ""
    if align is not None:
        p.alignment = align
    p.space_after = Pt(space_after_pt)
    run = p.add_run()
    run.text = str(text)
    _set_run_font(run, font_name, ea_font_name)
    run.font.size = Pt(font_size_pt)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = _rgb(color_hex)
    return p


def _pick_template_layout(prs: Any, archetype: str, blank_layout: Any) -> Any:
    """Select an appropriate native slideLayout from a loaded PPTX template."""
    layouts = list(prs.slide_layouts)
    arch = str(archetype or "").lower()
    if arch == "cover":
        for lay in layouts:
            nm = (lay.name or "").strip().lower()
            if "title slide" in nm or "cover" in nm:
                return lay
        for lay in layouts:
            nm = (lay.name or "").strip().lower()
            if "title" in nm and not any(
                bad in nm for bad in ("content", "only", "two", "vertical", "caption", "comparison")
            ):
                return lay
        return blank_layout

    if arch == "closing":
        for lay in layouts:
            nm = (lay.name or "").strip().lower()
            if "title only" in nm:
                return lay
        return blank_layout

    for lay in layouts:
        nm = (lay.name or "").strip().lower()
        if "title only" in nm:
            return lay
    return blank_layout


def _find_placeholder(slide: Any, target_types: Sequence[Any], fallback_idx: Optional[int] = None) -> Any:
    """Locate a placeholder on a slide matching target PP_PLACEHOLDER types or index."""
    for sh in slide.shapes:
        if not getattr(sh, "is_placeholder", False):
            continue
        try:
            ptype = sh.placeholder_format.type
            if ptype in target_types:
                return sh
        except Exception:
            pass
    if fallback_idx is not None:
        for sh in slide.shapes:
            if not getattr(sh, "is_placeholder", False):
                continue
            try:
                if sh.placeholder_format.idx == fallback_idx:
                    return sh
            except Exception:
                pass
    return None


def _remove_unused_placeholders(slide: Any, keep_shape_ids: Set[int]) -> None:
    """Remove unpopulated placeholder shapes from a slide instance without touching slideLayouts."""
    to_remove: List[Any] = []
    for sh in list(slide.shapes):
        if getattr(sh, "is_placeholder", False) and sh.shape_id not in keep_shape_ids:
            to_remove.append(sh)
    for sh in to_remove:
        el = sh._element
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)


def _add_slide_header(
    slide: Any,
    title: str,
    slide_number: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    eyebrow: str = "",
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
) -> None:
    """Render standardized non-overlapping header band and subtle page indicator."""
    title_color = palette["white"] if (using_template and is_dark_bg) else palette["navy"]
    num_color = "#D9E2EC" if (using_template and is_dark_bg) else palette["muted"]
    title_pt = 23.0 if len(title) <= 68 else 19.5

    if not using_template:
        # Top accent bar on non-template canvas.
        bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.0),
            Inches(0.0),
            Inches(SLIDE_WIDTH_IN),
            Inches(0.10),
        )
        bar.fill.solid()
        bar.fill.fore_color.rgb = _rgb(palette["navy"])
        _set_shape_no_line(bar)
        bar.name = "bg_top_bar"

    used_ph: Set[int] = set()
    title_ph = None
    if using_template and PP_PLACEHOLDER is not None:
        title_ph = _find_placeholder(
            slide, (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE), fallback_idx=0
        )

    if title_ph is not None and getattr(title_ph, "has_text_frame", False):
        # Position slide-instance placeholder cleanly in header band without altering slideLayout XML.
        title_ph.left = Inches(MARGIN_X)
        title_ph.top = Inches(0.24)
        title_ph.width = Inches(CONTENT_WIDTH_IN - 0.85)
        title_ph.height = Inches(0.74)
        title_ph.name = "slide_title"
        _configure_text_frame(title_ph.text_frame, margin_l=0.02, margin_r=0.02, margin_t=0.02, margin_b=0.02)
        _add_paragraph(
            title_ph.text_frame,
            title,
            font_size_pt=title_pt,
            color_hex=title_color,
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            space_after_pt=0.0,
            first=True,
        )
        used_ph.add(title_ph.shape_id)
    else:
        tb = slide.shapes.add_textbox(
            Inches(MARGIN_X),
            Inches(0.24),
            Inches(CONTENT_WIDTH_IN - 0.85),
            Inches(0.74),
        )
        tb.name = "slide_title"
        _configure_text_frame(tb.text_frame, margin_l=0.02, margin_r=0.02, margin_t=0.02, margin_b=0.02)
        _add_paragraph(
            tb.text_frame,
            title,
            font_size_pt=title_pt,
            color_hex=title_color,
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            space_after_pt=0.0,
            first=True,
        )

    if using_template:
        _remove_unused_placeholders(slide, used_ph)

    # Slide number badge on top-right (non-overlapping with title).
    num_tb = slide.shapes.add_textbox(
        Inches(SLIDE_WIDTH_IN - MARGIN_X - 0.78),
        Inches(0.28),
        Inches(0.78),
        Inches(0.40),
    )
    num_tb.name = "slide_number"
    _configure_text_frame(num_tb.text_frame, margin_l=0.0, margin_r=0.0, margin_t=0.0, margin_b=0.0)
    _add_paragraph(
        num_tb.text_frame,
        "%02d / %02d" % (slide_number, total_slides),
        font_size_pt=11.0,
        color_hex=num_color,
        bold=True,
        font_name=font_major,
        ea_font_name=ea_major,
        align=PP_ALIGN.RIGHT,
        space_after_pt=0.0,
        first=True,
    )

    # Crisp horizontal rule under header.
    rule = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE,
        Inches(MARGIN_X),
        Inches(1.04),
        Inches(CONTENT_WIDTH_IN),
        Inches(0.025),
    )
    rule.fill.solid()
    rule.fill.fore_color.rgb = _rgb(palette["teal"])
    _set_shape_no_line(rule)
    rule.name = "bg_header_rule"


def _add_slide_footer(
    slide: Any,
    footer_text: str,
    palette: Dict[str, str],
    font_minor: str,
    ea_minor: Optional[str] = None,
    is_dark_bg: bool = False,
) -> None:
    """Render compact footer inside bottom safe margin (y: 7.04..7.36)."""
    if not footer_text:
        return
    fb = slide.shapes.add_textbox(
        Inches(MARGIN_X),
        Inches(7.04),
        Inches(CONTENT_WIDTH_IN),
        Inches(0.32),
    )
    fb.name = "slide_footer"
    _configure_text_frame(fb.text_frame, margin_l=0.02, margin_r=0.02, margin_t=0.01, margin_b=0.01)
    _add_paragraph(
        fb.text_frame,
        footer_text[:150],
        font_size_pt=10.5,
        color_hex="#D9E2EC" if is_dark_bg else palette["muted"],
        italic=True,
        font_name=font_minor,
        ea_font_name=ea_minor,
        space_after_pt=0.0,
        first=True,
    )


def _add_speaker_notes(
    slide: Any,
    notes_text: str,
    target_seconds: int,
    source_pages: Sequence[int],
    case_id: Optional[str],
) -> Dict[str, Any]:
    """Attach structured speaker notes and compute pacing budget metrics for the slide."""
    clean_notes = sanitize_no_case_id(notes_text, case_id)
    if not clean_notes:
        clean_notes = "Present the slide findings concisely and link each figure to source observations."
    target_sec = max(15, int(target_seconds or 60))
    target_words = int(round((target_sec / 60.0) * DEFAULT_WPM))
    pages_str = ", ".join("p. %d" % p for p in sorted(set(int(x) for x in source_pages if int(x) > 0)))
    header = "[Pacing Budget: %ds (%.2f min) | Spoken Target: ~%d words]" % (
        target_sec,
        target_sec / 60.0,
        target_words,
    )
    if pages_str:
        header += " [Sources: %s]" % pages_str

    full_notes = header + "\n" + clean_notes
    notes_slide = slide.notes_slide
    tf = notes_slide.notes_text_frame
    tf.text = full_notes

    word_count = len(clean_notes.split())
    return {
        "target_seconds": target_sec,
        "target_words": target_words,
        "note_word_count": word_count,
        "within_budget": word_count <= int(target_words * 1.25),
    }


def _render_cover_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
    slide_w_in: float = SLIDE_WIDTH_IN,
    slide_h_in: float = SLIDE_HEIGHT_IN,
) -> Tuple[List[Tuple[str, str]], Set[int]]:
    """Render cover slide honoring template layouts/branding when provided (never leaks case_id)."""
    eyebrow = sanitize_no_case_id(
        spec_slide.get("eyebrow", "RESEARCH PRESENTATION"), case_id
    )
    title = sanitize_no_case_id(
        spec_slide.get("title", "Research Presentation"), case_id
    )
    subtitle = sanitize_no_case_id(spec_slide.get("subtitle", ""), case_id)
    metadata = sanitize_no_case_id(spec_slide.get("metadata", ""), case_id)

    native_ids: Set[int] = set()

    if using_template:
        title_clr = palette["white"] if is_dark_bg else palette["navy"]
        sub_clr = "#D9E2EC" if is_dark_bg else palette["ink"]
        meta_clr = "#BCCCDC" if is_dark_bg else palette["muted"]
        eye_clr = "#8EE3D8" if is_dark_bg else palette["teal"]

        used_ph: Set[int] = set()
        title_ph = None
        sub_ph = None
        if PP_PLACEHOLDER is not None:
            title_ph = _find_placeholder(
                slide, (PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.TITLE), fallback_idx=0
            )
            sub_ph = _find_placeholder(
                slide, (PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.BODY), fallback_idx=1
            )

        if title_ph is not None and getattr(title_ph, "has_text_frame", False):
            used_ph.add(title_ph.shape_id)
            native_ids.add(title_ph.shape_id)
            title_ph.name = "cover_title"
            _configure_text_frame(title_ph.text_frame, 0.04, 0.04, 0.04, 0.04)
            t_pt = 34.0 if len(title) <= 65 else 28.0
            _add_paragraph(
                title_ph.text_frame,
                title,
                font_size_pt=t_pt,
                color_hex=title_clr,
                bold=True,
                font_name=font_major,
                ea_font_name=ea_major,
                space_after_pt=4.0,
                first=True,
            )

            t_top = float(title_ph.top) / 914400.0
            t_left = max(0.45, float(title_ph.left) / 914400.0)
            t_width = min(slide_w_in - t_left - 0.45, max(4.0, float(title_ph.width) / 914400.0))
            if eyebrow and t_top >= 0.75:
                eye_tb = slide.shapes.add_textbox(
                    Inches(t_left),
                    Inches(max(0.30, t_top - 0.52)),
                    Inches(t_width),
                    Inches(0.40),
                )
                eye_tb.name = "cover_eyebrow"
                native_ids.add(eye_tb.shape_id)
                _configure_text_frame(eye_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
                _add_paragraph(
                    eye_tb.text_frame,
                    eyebrow.upper(),
                    font_size_pt=12.0,
                    color_hex=eye_clr,
                    bold=True,
                    font_name=font_minor,
                    ea_font_name=ea_minor,
                    space_after_pt=0.0,
                    first=True,
                )

            if sub_ph is not None and getattr(sub_ph, "has_text_frame", False):
                used_ph.add(sub_ph.shape_id)
                native_ids.add(sub_ph.shape_id)
                sub_ph.name = "cover_subtitle"
                _configure_text_frame(sub_ph.text_frame, 0.04, 0.04, 0.04, 0.04)
                first_p = True
                if subtitle:
                    _add_paragraph(
                        sub_ph.text_frame,
                        subtitle,
                        font_size_pt=17.0,
                        color_hex=sub_clr,
                        font_name=font_minor,
                        ea_font_name=ea_minor,
                        space_after_pt=8.0,
                        first=True,
                    )
                    first_p = False
                if metadata:
                    _add_paragraph(
                        sub_ph.text_frame,
                        metadata,
                        font_size_pt=12.5,
                        color_hex=meta_clr,
                        font_name=font_minor,
                        ea_font_name=ea_minor,
                        space_after_pt=0.0,
                        first=first_p,
                    )
            else:
                sub_top = min(slide_h_in - 1.60, (float(title_ph.top + title_ph.height) / 914400.0) + 0.18)
                sub_tb = slide.shapes.add_textbox(
                    Inches(t_left), Inches(sub_top), Inches(t_width), Inches(1.25)
                )
                sub_tb.name = "cover_subtitle"
                native_ids.add(sub_tb.shape_id)
                _configure_text_frame(sub_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
                first_p = True
                if subtitle:
                    _add_paragraph(
                        sub_tb.text_frame,
                        subtitle,
                        font_size_pt=17.0,
                        color_hex=sub_clr,
                        font_name=font_minor,
                        ea_font_name=ea_minor,
                        space_after_pt=6.0,
                        first=True,
                    )
                    first_p = False
                if metadata:
                    _add_paragraph(
                        sub_tb.text_frame,
                        metadata,
                        font_size_pt=12.5,
                        color_hex=meta_clr,
                        font_name=font_minor,
                        ea_font_name=ea_minor,
                        space_after_pt=0.0,
                        first=first_p,
                    )

            _remove_unused_placeholders(slide, used_ph)
            return (
                [
                    ("cover.title", title),
                    ("cover.subtitle", subtitle),
                    ("cover.metadata", metadata),
                ],
                native_ids,
            )

        # Template cover without title placeholder: keep template master background visible.
        _remove_unused_placeholders(slide, set())
        accent_bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.95),
            Inches(5.65),
            Inches(3.2),
            Inches(0.06),
        )
        accent_bar.fill.solid()
        accent_bar.fill.fore_color.rgb = _rgb(palette["teal"])
        _set_shape_no_line(accent_bar)
        accent_bar.name = "bg_cover_rule"
    else:
        title_clr = palette["white"]
        sub_clr = "#D9E2EC"
        meta_clr = "#BCCCDC"
        eye_clr = "#8EE3D8"

        # Default dark cover canvas when no template is supplied.
        bg = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.0),
            Inches(0.0),
            Inches(SLIDE_WIDTH_IN),
            Inches(SLIDE_HEIGHT_IN),
        )
        bg.fill.solid()
        bg.fill.fore_color.rgb = _rgb(palette["navy"])
        _set_shape_no_line(bg)
        bg.name = "bg_cover_canvas"

        band = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.0),
            Inches(0.0),
            Inches(0.32),
            Inches(SLIDE_HEIGHT_IN),
        )
        band.fill.solid()
        band.fill.fore_color.rgb = _rgb(palette["teal"])
        _set_shape_no_line(band)
        band.name = "bg_cover_stripe"

        bot_bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.95),
            Inches(5.65),
            Inches(3.2),
            Inches(0.06),
        )
        bot_bar.fill.solid()
        bot_bar.fill.fore_color.rgb = _rgb(palette["coral"])
        _set_shape_no_line(bot_bar)
        bot_bar.name = "bg_cover_rule"

    eye_tb = slide.shapes.add_textbox(Inches(0.95), Inches(1.10), Inches(11.4), Inches(0.45))
    eye_tb.name = "cover_eyebrow"
    _configure_text_frame(eye_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
    _add_paragraph(
        eye_tb.text_frame,
        eyebrow.upper(),
        font_size_pt=12.5,
        color_hex=eye_clr,
        bold=True,
        font_name=font_minor,
        ea_font_name=ea_minor,
        first=True,
    )

    title_tb = slide.shapes.add_textbox(Inches(0.95), Inches(1.75), Inches(11.4), Inches(2.25))
    title_tb.name = "cover_title"
    _configure_text_frame(title_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
    t_pt = 36.0 if len(title) <= 65 else 30.0
    _add_paragraph(
        title_tb.text_frame,
        title,
        font_size_pt=t_pt,
        color_hex=title_clr,
        bold=True,
        font_name=font_major,
        ea_font_name=ea_major,
        first=True,
    )

    sub_tb = slide.shapes.add_textbox(Inches(0.95), Inches(4.15), Inches(11.2), Inches(1.20))
    sub_tb.name = "cover_subtitle"
    _configure_text_frame(sub_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
    _add_paragraph(
        sub_tb.text_frame,
        subtitle,
        font_size_pt=18.0,
        color_hex=sub_clr,
        font_name=font_minor,
        ea_font_name=ea_minor,
        first=True,
    )

    meta_tb = slide.shapes.add_textbox(Inches(0.95), Inches(5.90), Inches(11.2), Inches(0.65))
    meta_tb.name = "cover_metadata"
    _configure_text_frame(meta_tb.text_frame, 0.02, 0.02, 0.02, 0.02)
    _add_paragraph(
        meta_tb.text_frame,
        metadata,
        font_size_pt=13.0,
        color_hex=meta_clr,
        font_name=font_minor,
        ea_font_name=ea_minor,
        first=True,
    )

    return (
        [
            ("cover.title", title),
            ("cover.subtitle", subtitle),
            ("cover.metadata", metadata),
        ],
        native_ids,
    )


def _render_kpi_bar_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render 2-4 executive KPI cards plus synthesis takeaways band."""
    title = sanitize_no_case_id(spec_slide.get("title", "Quantitative Summary"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("kpi_bar.title", title)]
    kpis = list(spec_slide.get("kpis") or [])[:4]
    if not kpis:
        kpis = [{"label": "Evidence Scope", "value": "100%", "detail": "Verified manuscript metrics", "page": 1}]

    n = len(kpis)
    gap = 0.24
    card_w = (CONTENT_WIDTH_IN - gap * (n - 1)) / float(n)
    card_y = 1.32
    card_h = 2.65
    accent_cycle = [palette["navy"], palette["teal"], palette["blue"], palette["coral"]]

    for idx, kpi in enumerate(kpis):
        x = MARGIN_X + idx * (card_w + gap)
        accent = accent_cycle[idx % len(accent_cycle)]

        # Card surface container (marked bg_card_ so audit treats child text as contained, not overlapping).
        card = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(x),
            Inches(card_y),
            Inches(card_w),
            Inches(card_h),
        )
        card.fill.solid()
        card.fill.fore_color.rgb = _rgb(palette["surface"])
        card.line.color.rgb = _rgb(palette["rule"])
        card.line.width = Pt(1.0)
        card.name = "bg_card_kpi_%d" % idx

        top_strip = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(x),
            Inches(card_y),
            Inches(card_w),
            Inches(0.09),
        )
        top_strip.fill.solid()
        top_strip.fill.fore_color.rgb = _rgb(accent)
        _set_shape_no_line(top_strip)
        top_strip.name = "bg_strip_kpi_%d" % idx

        label = sanitize_no_case_id(str(kpi.get("label", "Metric")), case_id)[:38]
        val = sanitize_no_case_id(str(kpi.get("value", "")), case_id)[:24]
        detail = sanitize_no_case_id(str(kpi.get("detail", "")), case_id)[:95]
        pg = kpi.get("page")
        cite = (" (p. %d)" % int(pg)) if pg else ""

        tb = slide.shapes.add_textbox(
            Inches(x + 0.14),
            Inches(card_y + 0.18),
            Inches(card_w - 0.28),
            Inches(card_h - 0.28),
        )
        tb.name = "kpi_text_%d" % idx
        _configure_text_frame(tb.text_frame, 0.04, 0.04, 0.02, 0.02)
        _add_paragraph(
            tb.text_frame,
            label.upper(),
            font_size_pt=11.0,
            color_hex=palette["muted"],
            bold=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=6.0,
            first=True,
        )
        val_pt = 24.0 if len(val) <= 13 else 19.0
        _add_paragraph(
            tb.text_frame,
            val,
            font_size_pt=val_pt,
            color_hex=accent,
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            space_after_pt=6.0,
        )
        _add_paragraph(
            tb.text_frame,
            (detail + cite).strip(),
            font_size_pt=11.5,
            color_hex=palette["ink"],
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=2.0,
        )
        rendered.append(("kpi_bar.kpi[%d].value" % idx, val))
        rendered.append(("kpi_bar.kpi[%d].detail" % idx, detail))

    # Bottom takeaways panel.
    takeaways = [sanitize_no_case_id(str(t), case_id) for t in (spec_slide.get("takeaways") or [])[:4]]
    if takeaways:
        panel_y = 4.28
        panel_h = 2.48
        panel = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(MARGIN_X),
            Inches(panel_y),
            Inches(CONTENT_WIDTH_IN),
            Inches(panel_h),
        )
        panel.fill.solid()
        panel.fill.fore_color.rgb = _rgb(palette["card_bg"])
        panel.line.color.rgb = _rgb(palette["rule"])
        panel.line.width = Pt(1.0)
        panel.name = "bg_card_takeaways"

        tb = slide.shapes.add_textbox(
            Inches(MARGIN_X + 0.22),
            Inches(panel_y + 0.14),
            Inches(CONTENT_WIDTH_IN - 0.44),
            Inches(panel_h - 0.24),
        )
        tb.name = "kpi_takeaways"
        _configure_text_frame(tb.text_frame, 0.04, 0.04, 0.02, 0.02)
        _add_paragraph(
            tb.text_frame,
            "KEY TAKEAWAYS",
            font_size_pt=12.0,
            color_hex=palette["teal"],
            bold=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=6.0,
            first=True,
        )
        for i, item in enumerate(takeaways):
            _add_paragraph(
                tb.text_frame,
                "•  " + item[:145],
                font_size_pt=13.0,
                color_hex=palette["ink"],
                font_name=font_minor,
                ea_font_name=ea_minor,
                space_after_pt=5.0,
            )
            rendered.append(("kpi_bar.takeaways[%d]" % i, item))

    _add_slide_footer(
        slide,
        sanitize_no_case_id(spec_slide.get("footer", "All values anchored to ingested manuscript pages."), case_id),
        palette,
        font_minor,
        ea_minor=ea_minor,
        is_dark_bg=(using_template and is_dark_bg),
    )
    return rendered


def _render_multi_card_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render 2-3 balanced vertical analysis cards."""
    title = sanitize_no_case_id(spec_slide.get("title", "Key Findings"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("multi_card.title", title)]
    cards = list(spec_slide.get("cards") or [])[:3]
    if not cards:
        cards = [{"heading": "Summary", "bullets": ["Synthesized manuscript findings."]}]

    n = len(cards)
    gap = 0.28
    card_w = (CONTENT_WIDTH_IN - gap * (n - 1)) / float(n)
    card_y = 1.32
    card_h = 5.45
    accents = [palette["navy"], palette["teal"], palette["blue"]]

    for idx, c in enumerate(cards):
        x = MARGIN_X + idx * (card_w + gap)
        accent = accents[idx % len(accents)]

        box = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(x),
            Inches(card_y),
            Inches(card_w),
            Inches(card_h),
        )
        box.fill.solid()
        box.fill.fore_color.rgb = _rgb(palette["surface"])
        box.line.color.rgb = _rgb(palette["rule"])
        box.line.width = Pt(1.0)
        box.name = "bg_card_col_%d" % idx

        hdr_bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(x),
            Inches(card_y),
            Inches(card_w),
            Inches(0.54),
        )
        hdr_bar.fill.solid()
        hdr_bar.fill.fore_color.rgb = _rgb(accent)
        _set_shape_no_line(hdr_bar)
        hdr_bar.name = "bg_card_hdr_%d" % idx

        heading = sanitize_no_case_id(str(c.get("heading", "Section %d" % (idx + 1))), case_id)[:46]
        htb = slide.shapes.add_textbox(
            Inches(x + 0.14),
            Inches(card_y + 0.08),
            Inches(card_w - 0.28),
            Inches(0.40),
        )
        htb.name = "card_heading_%d" % idx
        _configure_text_frame(htb.text_frame, 0.02, 0.02, 0.02, 0.02)
        _add_paragraph(
            htb.text_frame,
            heading,
            font_size_pt=14.0,
            color_hex=palette["white"],
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            space_after_pt=0.0,
            first=True,
        )

        body_tb = slide.shapes.add_textbox(
            Inches(x + 0.16),
            Inches(card_y + 0.70),
            Inches(card_w - 0.32),
            Inches(card_h - 0.86),
        )
        body_tb.name = "card_body_%d" % idx
        _configure_text_frame(body_tb.text_frame, 0.04, 0.04, 0.02, 0.02)
        bullets = [sanitize_no_case_id(str(b), case_id) for b in (c.get("bullets") or [])[:5]]
        for b_idx, b_txt in enumerate(bullets):
            _add_paragraph(
                body_tb.text_frame,
                "•  " + b_txt[:150],
                font_size_pt=13.0,
                color_hex=palette["ink"],
                font_name=font_minor,
                ea_font_name=ea_minor,
                space_after_pt=8.0,
                first=(b_idx == 0),
            )
            rendered.append(("multi_card.card[%d].bullet[%d]" % (idx, b_idx), b_txt))

    _add_slide_footer(
        slide,
        sanitize_no_case_id(spec_slide.get("footer", ""), case_id),
        palette,
        font_minor,
        ea_minor=ea_minor,
        is_dark_bg=(using_template and is_dark_bg),
    )
    return rendered


def _render_process_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render 3-5 horizontal workflow steps with flow connectors."""
    title = sanitize_no_case_id(spec_slide.get("title", "Methodology Overview"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("process.title", title)]
    steps = list(spec_slide.get("steps") or [])[:5]
    if not steps:
        steps = [{"step": "01", "title": "Overview", "detail": "Core study methodology."}]

    n = len(steps)
    arrow_w = 0.26
    gap = 0.08
    step_w = (CONTENT_WIDTH_IN - (n - 1) * (arrow_w + 2 * gap)) / float(n)
    step_y = 1.65
    step_h = 3.95
    accents = [palette["navy"], palette["blue"], palette["teal"], palette["coral"], palette["navy"]]

    for idx, st in enumerate(steps):
        x = MARGIN_X + idx * (step_w + arrow_w + 2 * gap)
        accent = accents[idx % len(accents)]

        card = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(x),
            Inches(step_y),
            Inches(step_w),
            Inches(step_h),
        )
        card.fill.solid()
        card.fill.fore_color.rgb = _rgb(palette["surface"])
        card.line.color.rgb = _rgb(palette["rule"])
        card.line.width = Pt(1.0)
        card.name = "bg_card_step_%d" % idx

        badge = slide.shapes.add_shape(
            MSO_SHAPE.OVAL,
            Inches(x + 0.16),
            Inches(step_y + 0.18),
            Inches(0.56),
            Inches(0.56),
        )
        badge.fill.solid()
        badge.fill.fore_color.rgb = _rgb(accent)
        _set_shape_no_line(badge)
        badge.name = "step_badge_%d" % idx
        _configure_text_frame(badge.text_frame, 0.0, 0.0, 0.0, 0.0, anchor=MSO_ANCHOR.MIDDLE)
        step_num = sanitize_no_case_id(str(st.get("step", "%02d" % (idx + 1))), case_id)[:4]
        _add_paragraph(
            badge.text_frame,
            step_num,
            font_size_pt=14.0,
            color_hex=palette["white"],
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            align=PP_ALIGN.CENTER,
            space_after_pt=0.0,
            first=True,
        )

        st_title = sanitize_no_case_id(str(st.get("title", "Stage")), case_id)[:42]
        st_detail = sanitize_no_case_id(str(st.get("detail", "")), case_id)[:140]
        tb = slide.shapes.add_textbox(
            Inches(x + 0.14),
            Inches(step_y + 0.90),
            Inches(step_w - 0.28),
            Inches(step_h - 1.05),
        )
        tb.name = "step_text_%d" % idx
        _configure_text_frame(tb.text_frame, 0.03, 0.03, 0.02, 0.02)
        _add_paragraph(
            tb.text_frame,
            st_title,
            font_size_pt=14.5,
            color_hex=palette["navy"],
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            space_after_pt=8.0,
            first=True,
        )
        _add_paragraph(
            tb.text_frame,
            st_detail,
            font_size_pt=12.5,
            color_hex=palette["ink"],
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=2.0,
        )
        rendered.append(("process.step[%d]" % idx, st_title + " " + st_detail))

        if idx < n - 1:
            arr = slide.shapes.add_shape(
                MSO_SHAPE.RIGHT_ARROW,
                Inches(x + step_w + gap),
                Inches(step_y + step_h / 2.0 - 0.16),
                Inches(arrow_w),
                Inches(0.32),
            )
            arr.fill.solid()
            arr.fill.fore_color.rgb = _rgb(palette["teal"])
            _set_shape_no_line(arr)
            arr.name = "bg_arrow_%d" % idx

    note = sanitize_no_case_id(spec_slide.get("footer_note", ""), case_id)
    if note:
        note_bar = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(MARGIN_X),
            Inches(5.90),
            Inches(CONTENT_WIDTH_IN),
            Inches(0.82),
        )
        note_bar.fill.solid()
        note_bar.fill.fore_color.rgb = _rgb(palette["card_bg"])
        note_bar.line.color.rgb = _rgb(palette["teal"])
        note_bar.line.width = Pt(1.0)
        note_bar.name = "bg_card_process_note"

        ntb = slide.shapes.add_textbox(
            Inches(MARGIN_X + 0.18),
            Inches(6.02),
            Inches(CONTENT_WIDTH_IN - 0.36),
            Inches(0.58),
        )
        ntb.name = "process_footer_note"
        _configure_text_frame(ntb.text_frame, 0.02, 0.02, 0.02, 0.02)
        _add_paragraph(
            ntb.text_frame,
            note[:180],
            font_size_pt=12.5,
            color_hex=palette["ink"],
            italic=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            first=True,
        )
        rendered.append(("process.footer_note", note))

    return rendered


def _render_figure_split_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    warnings: List[Dict[str, Any]],
    figure_metrics: List[Dict[str, Any]],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
    sx: float = 1.0,
    sy: float = 1.0,
) -> Tuple[List[Tuple[str, str]], Set[int]]:
    """Render aspect-aware figure split slide preserving natural aspect ratio (<= 5% distortion)."""
    title = sanitize_no_case_id(spec_slide.get("title", "Key Figure"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("figure_split.title", title)]
    skip_scale_ids: Set[int] = set()
    img_path_raw = spec_slide.get("image_path")
    img_box_x = MARGIN_X
    img_box_y = 1.28
    img_box_w = 7.25
    img_box_h = 4.95

    # Clean figure frame container.
    frame = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE,
        Inches(img_box_x),
        Inches(img_box_y),
        Inches(img_box_w),
        Inches(img_box_h),
    )
    frame.fill.solid()
    frame.fill.fore_color.rgb = _rgb(palette["white"])
    frame.line.color.rgb = _rgb(palette["rule"])
    frame.line.width = Pt(1.0)
    frame.name = "bg_card_figure_frame"

    placed_picture = False
    if img_path_raw:
        img_path = Path(str(img_path_raw))
        if img_path.is_symlink():
            raise PathSecurityError("Refusing symlink figure image: %s" % str(img_path))
        if img_path.exists() and img_path.is_file():
            nat_w, nat_h = read_image_dimensions(img_path)
            # Fit directly inside final scaled bounding box so aspect ratio stays distortion-free.
            fit = compute_aspect_fit(
                natural_w=nat_w,
                natural_h=nat_h,
                box_x=(img_box_x + 0.10) * sx,
                box_y=(img_box_y + 0.10) * sy,
                box_w=(img_box_w - 0.20) * sx,
                box_h=(img_box_h - 0.20) * sy,
            )
            pic = slide.shapes.add_picture(
                str(img_path),
                Inches(fit["x"]),
                Inches(fit["y"]),
                width=Inches(fit["w"]),
                height=Inches(fit["h"]),
            )
            pic.name = "figure_image_slide_%d" % slide_idx
            skip_scale_ids.add(pic.shape_id)
            placed_picture = True
            figure_metrics.append(
                {
                    "slide_index": slide_idx,
                    "image_path": str(img_path.resolve()),
                    "natural_px": [nat_w, nat_h],
                    "natural_aspect": fit["natural_aspect"],
                    "placed_aspect": fit["placed_aspect"],
                    "distortion": fit["distortion"],
                }
            )
        else:
            warnings.append(
                make_warning(
                    "figure_image_missing",
                    "Figure image not found on disk: %s" % str(img_path),
                    location="slide:%d" % slide_idx,
                )
            )

    if not placed_picture:
        placeholder = slide.shapes.add_textbox(
            Inches(img_box_x + 0.4),
            Inches(img_box_y + 2.1),
            Inches(img_box_w - 0.8),
            Inches(0.8),
        )
        placeholder.name = "figure_placeholder"
        _configure_text_frame(placeholder.text_frame, 0.04, 0.04, 0.04, 0.04)
        _add_paragraph(
            placeholder.text_frame,
            "[Figure asset unavailable — verify inspect assets/ extraction]",
            font_size_pt=13.0,
            color_hex=palette["muted"],
            italic=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            align=PP_ALIGN.CENTER,
            first=True,
        )

    # Caption strictly below figure box (no overlap).
    caption = sanitize_no_case_id(str(spec_slide.get("caption", "")), case_id)
    if caption:
        cap_tb = slide.shapes.add_textbox(
            Inches(img_box_x),
            Inches(img_box_y + img_box_h + 0.10),
            Inches(img_box_w),
            Inches(0.68),
        )
        cap_tb.name = "figure_caption"
        _configure_text_frame(cap_tb.text_frame, 0.02, 0.02, 0.01, 0.01)
        _add_paragraph(
            cap_tb.text_frame,
            caption[:165],
            font_size_pt=11.0,
            color_hex="#D9E2EC" if (using_template and is_dark_bg) else palette["muted"],
            italic=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=0.0,
            first=True,
        )
        rendered.append(("figure_split.caption", caption))

    # Right analytical panel (separated by 0.30 in gutter).
    panel_x = img_box_x + img_box_w + 0.30
    panel_w = CONTENT_WIDTH_IN - img_box_w - 0.30
    panel_h = 5.60
    panel = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(panel_x),
        Inches(img_box_y),
        Inches(panel_w),
        Inches(panel_h),
    )
    panel.fill.solid()
    panel.fill.fore_color.rgb = _rgb(palette["surface"])
    panel.line.color.rgb = _rgb(palette["rule"])
    panel.line.width = Pt(1.0)
    panel.name = "bg_card_figure_notes"

    tb = slide.shapes.add_textbox(
        Inches(panel_x + 0.18),
        Inches(img_box_y + 0.16),
        Inches(panel_w - 0.36),
        Inches(panel_h - 0.30),
    )
    tb.name = "figure_bullets"
    _configure_text_frame(tb.text_frame, 0.04, 0.04, 0.02, 0.02)
    _add_paragraph(
        tb.text_frame,
        "KEY OBSERVATIONS",
        font_size_pt=12.0,
        color_hex=palette["teal"],
        bold=True,
        font_name=font_minor,
        ea_font_name=ea_minor,
        space_after_pt=8.0,
        first=True,
    )
    bullets = [sanitize_no_case_id(str(b), case_id) for b in (spec_slide.get("bullets") or [])[:5]]
    for b_idx, b_txt in enumerate(bullets):
        _add_paragraph(
            tb.text_frame,
            "•  " + b_txt[:155],
            font_size_pt=12.5,
            color_hex=palette["ink"],
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=9.0,
        )
        rendered.append(("figure_split.bullet[%d]" % b_idx, b_txt))

    return rendered, skip_scale_ids


def _extract_unit_hint(label: str) -> str:
    """Extract a parenthesized scientific unit from a table header or axis title."""
    text = str(label or "").strip()
    m = re.search(r"\(([^()]{1,24})\)", text)
    if m:
        return m.group(1).strip()
    return ""


def _render_academic_table_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render a publication-grade 3-line academic table (top, header-bottom, table-bottom rules only)."""
    title = sanitize_no_case_id(spec_slide.get("title", "Quantitative Summary"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("academic_table.title", title)]
    headers = [sanitize_no_case_id(str(h), case_id) for h in (spec_slide.get("headers") or [])[:8]]
    rows = [
        [sanitize_no_case_id(str(c), case_id) for c in row[: len(headers)]]
        for row in (spec_slide.get("rows") or [])[:9]
    ]
    if not headers:
        headers = ["Item", "Metric", "Value"]
        rows = [["Entry 1", "Baseline", "—"]]

    caption = sanitize_no_case_id(str(spec_slide.get("caption", "")), case_id)
    tbl_top = 1.24
    if caption:
        cap_tb = slide.shapes.add_textbox(
            Inches(MARGIN_X),
            Inches(1.18),
            Inches(CONTENT_WIDTH_IN),
            Inches(0.42),
        )
        cap_tb.name = "table_caption"
        _configure_text_frame(cap_tb.text_frame, 0.02, 0.02, 0.01, 0.01)
        _add_paragraph(
            cap_tb.text_frame,
            caption[:135],
            font_size_pt=12.0,
            color_hex="#D9E2EC" if (using_template and is_dark_bg) else palette["muted"],
            bold=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            first=True,
        )
        tbl_top = 1.66
        rendered.append(("academic_table.caption", caption))

    n_rows = 1 + len(rows)
    n_cols = len(headers)
    max_tbl_h = 4.95
    row_h = min(0.54, max_tbl_h / float(max(2, n_rows)))
    tbl_h = row_h * n_rows

    tbl_shape = slide.shapes.add_table(
        n_rows,
        n_cols,
        Inches(MARGIN_X),
        Inches(tbl_top),
        Inches(CONTENT_WIDTH_IN),
        Inches(tbl_h),
    )
    tbl_shape.name = "academic_three_line_table"
    table = tbl_shape.table

    # Disable PowerPoint's built-in banded/default gridlines via table properties so 3-line XML rules govern.
    tblPr = table._tbl.tblPr
    for attr in ("bandRow", "bandCol", "firstRow", "lastRow", "firstCol", "lastCol"):
        tblPr.set(attr, "0")

    # Compute column widths: give first label column slightly more room.
    if n_cols >= 2:
        first_w = CONTENT_WIDTH_IN * 0.25
        other_w = (CONTENT_WIDTH_IN - first_w) / float(n_cols - 1)
        table.columns[0].width = Inches(first_w)
        for ci in range(1, n_cols):
            table.columns[ci].width = Inches(other_w)

    # Header row styling: thick top rule (1.75 pt) + medium bottom rule (1.0 pt), zero vertical borders.
    for ci, h_text in enumerate(headers):
        cell = table.cell(0, ci)
        _set_cell_fill(cell, palette["surface"])
        _set_cell_border(cell, "lnT", palette["navy"], width_pt=1.75)
        _set_cell_border(cell, "lnB", palette["navy"], width_pt=1.0)
        _set_cell_border(cell, "lnL", None)
        _set_cell_border(cell, "lnR", None)
        _configure_text_frame(cell.text_frame, 0.08, 0.08, 0.04, 0.04, anchor=MSO_ANCHOR.MIDDLE)
        align = PP_ALIGN.LEFT if ci == 0 else PP_ALIGN.RIGHT
        _add_paragraph(
            cell.text_frame,
            h_text[:34],
            font_size_pt=12.0,
            color_hex=palette["navy"],
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            align=align,
            space_after_pt=0.0,
            first=True,
        )

    # Data rows: zero internal gridlines, zero vertical borders; final row gets thick bottom rule (1.75 pt).
    for ri, row in enumerate(rows):
        is_last = ri == len(rows) - 1
        row_bg = palette["alt_row"] if (ri % 2 == 1) else palette["white"]
        for ci in range(n_cols):
            val = row[ci] if ci < len(row) else ""
            cell = table.cell(ri + 1, ci)
            _set_cell_fill(cell, row_bg)
            _set_cell_border(cell, "lnT", None)
            _set_cell_border(cell, "lnB", palette["navy"] if is_last else None, width_pt=1.75)
            _set_cell_border(cell, "lnL", None)
            _set_cell_border(cell, "lnR", None)
            _configure_text_frame(cell.text_frame, 0.08, 0.08, 0.03, 0.03, anchor=MSO_ANCHOR.MIDDLE)
            is_num = bool(re.fullmatch(r"[+\-−]?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[±]\s*\d+(?:\.\d+)?)?\s*%?", val.strip()))
            align = PP_ALIGN.RIGHT if (ci > 0 and is_num) else (PP_ALIGN.LEFT if ci == 0 else PP_ALIGN.CENTER)
            _add_paragraph(
                cell.text_frame,
                val[:34],
                font_size_pt=11.5,
                color_hex=palette["ink"],
                font_name=font_minor,
                ea_font_name=ea_minor,
                align=align,
                space_after_pt=0.0,
                first=True,
            )
            if val.strip():
                unit_hint = _extract_unit_hint(headers[ci])
                if unit_hint and TABLE_NUM_RE.search(val):
                    rendered.append(
                        ("academic_table.cell[%d,%d]" % (ri, ci), "%s %s (%s)" % (val, unit_hint, headers[ci]))
                    )
                else:
                    rendered.append(("academic_table.cell[%d,%d]" % (ri, ci), "%s %s" % (headers[ci], val)))

    footnote = sanitize_no_case_id(
        str(spec_slide.get("footnote", "Three-line academic table: top/header/bottom rules only.")),
        case_id,
    )
    _add_slide_footer(
        slide,
        footnote,
        palette,
        font_minor,
        ea_minor=ea_minor,
        is_dark_bg=(using_template and is_dark_bg),
    )
    return rendered


def _render_chart_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    slide_idx: int,
    total_slides: int,
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render a negative-bar-safe native PPTX chart with category labels anchored at axis LOW."""
    title = sanitize_no_case_id(spec_slide.get("title", "Quantitative Comparison"), case_id)
    _add_slide_header(
        slide,
        title,
        slide_idx,
        total_slides,
        palette,
        font_major,
        using_template=using_template,
        is_dark_bg=is_dark_bg,
        ea_major=ea_major,
    )

    rendered: List[Tuple[str, str]] = [("chart.title", title)]
    chart_cfg = spec_slide.get("chart") or {}
    categories = [sanitize_no_case_id(str(c), case_id)[:26] for c in (chart_cfg.get("categories") or [])]
    series_list = list(chart_cfg.get("series") or [])
    if not categories or not series_list:
        categories = ["Group A", "Group B", "Group C"]
        series_list = [{"name": "Delta", "values": [-12.0, 5.5, 18.0]}]

    chart_data = CategoryChartData()
    chart_data.categories = categories
    has_negative = False
    val_title_raw = sanitize_no_case_id(str(chart_cfg.get("value_axis_title", "")), case_id)
    axis_unit_hint = _extract_unit_hint(val_title_raw) or val_title_raw
    for s_idx, s in enumerate(series_list):
        s_name = sanitize_no_case_id(str(s.get("name", "Series %d" % (s_idx + 1))), case_id)[:32]
        vals = [float(v) for v in (s.get("values") or [])[: len(categories)]]
        while len(vals) < len(categories):
            vals.append(0.0)
        if any(v < 0 for v in vals):
            has_negative = True
        chart_data.add_series(s_name, vals)
        unit_tok = _extract_unit_hint(s_name) or axis_unit_hint
        for c_i, v in enumerate(vals):
            rendered.append(
                (
                    "chart.series[%d].point[%d]" % (s_idx, c_i),
                    "%g %s (%s %s)" % (v, unit_tok, categories[c_i], s_name),
                )
            )

    chart_type_name = str(chart_cfg.get("chart_type", "COLUMN_CLUSTERED")).upper()
    chart_type = getattr(XL_CHART_TYPE, chart_type_name, XL_CHART_TYPE.COLUMN_CLUSTERED)

    takeaways = [sanitize_no_case_id(str(t), case_id) for t in (spec_slide.get("takeaways") or [])[:4]]
    chart_w = 8.15 if takeaways else CONTENT_WIDTH_IN
    chart_x = MARGIN_X
    chart_y = 1.32
    chart_h = 5.45

    chart_shape = slide.shapes.add_chart(
        chart_type,
        Inches(chart_x),
        Inches(chart_y),
        Inches(chart_w),
        Inches(chart_h),
        chart_data,
    )
    chart_shape.name = "native_data_chart"
    chart = chart_shape.chart
    chart.has_title = False

    if len(series_list) > 1:
        chart.has_legend = True
        chart.legend.position = XL_LEGEND_POSITION.TOP
        chart.legend.include_in_layout = False
        chart.legend.font.size = Pt(11)
        _set_chart_font(chart.legend.font, font_minor, ea_minor)
    else:
        chart.has_legend = False

    # Critical negative-bar safety: anchor category tick labels at LOW (outside plot bottom/left),
    # never NEXT_TO_AXIS where negative bars overwrite labels!
    cat_axis = chart.category_axis
    cat_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    cat_axis.tick_labels.font.size = Pt(11)
    _set_chart_font(cat_axis.tick_labels.font, font_minor, ea_minor)
    cat_axis.tick_labels.font.color.rgb = _rgb(palette["ink"])

    val_axis = chart.value_axis
    val_axis.has_major_gridlines = True
    val_axis.major_gridlines.format.line.color.rgb = _rgb(palette["rule"])
    val_axis.tick_labels.font.size = Pt(11)
    _set_chart_font(val_axis.tick_labels.font, font_minor, ea_minor)
    val_axis.tick_labels.font.color.rgb = _rgb(palette["muted"])
    val_axis.crosses = XL_AXIS_CROSSES.AUTOMATIC

    val_title = sanitize_no_case_id(str(chart_cfg.get("value_axis_title", "")), case_id)
    if val_title:
        val_axis.has_title = True
        val_axis.axis_title.text_frame.text = val_title[:36]
        for p in val_axis.axis_title.text_frame.paragraphs:
            for r in p.runs:
                r.font.size = Pt(11)
                _set_run_font(r, font_minor, ea_minor)
                r.font.color.rgb = _rgb(palette["navy"])

    # Color series cleanly; for single series with negative values, color negative bars coral and positive bars teal.
    series_colors = [palette["teal"], palette["blue"], palette["navy"], palette["coral"]]
    for s_idx, plot_series in enumerate(chart.series):
        base_hex = series_colors[s_idx % len(series_colors)]
        plot_series.format.fill.solid()
        plot_series.format.fill.fore_color.rgb = _rgb(base_hex)
        if len(series_list) == 1 and has_negative:
            vals = [float(v) for v in (series_list[0].get("values") or [])[: len(categories)]]
            for p_idx, val in enumerate(vals):
                pt_obj = plot_series.points[p_idx]
                pt_obj.format.fill.solid()
                pt_obj.format.fill.fore_color.rgb = _rgb(
                    palette["coral"] if val < 0 else palette["teal"]
                )

    if takeaways:
        panel_x = chart_x + chart_w + 0.28
        panel_w = CONTENT_WIDTH_IN - chart_w - 0.28
        panel = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(panel_x),
            Inches(chart_y),
            Inches(panel_w),
            Inches(chart_h),
        )
        panel.fill.solid()
        panel.fill.fore_color.rgb = _rgb(palette["surface"])
        panel.line.color.rgb = _rgb(palette["rule"])
        panel.line.width = Pt(1.0)
        panel.name = "bg_card_chart_notes"

        tb = slide.shapes.add_textbox(
            Inches(panel_x + 0.18),
            Inches(chart_y + 0.16),
            Inches(panel_w - 0.36),
            Inches(chart_h - 0.32),
        )
        tb.name = "chart_takeaways"
        _configure_text_frame(tb.text_frame, 0.04, 0.04, 0.02, 0.02)
        _add_paragraph(
            tb.text_frame,
            "KEY INSIGHTS",
            font_size_pt=12.0,
            color_hex=palette["coral"] if has_negative else palette["teal"],
            bold=True,
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=8.0,
            first=True,
        )
        for i, item in enumerate(takeaways):
            _add_paragraph(
                tb.text_frame,
                "•  " + item[:145],
                font_size_pt=12.5,
                color_hex=palette["ink"],
                font_name=font_minor,
                ea_font_name=ea_minor,
                space_after_pt=8.0,
            )
            rendered.append(("chart.takeaway[%d]" % i, item))

    _add_slide_footer(
        slide,
        "Native PPTX chart | Category labels anchored LOW (negative-bar collision-free).",
        palette,
        font_minor,
        ea_minor=ea_minor,
        is_dark_bg=(using_template and is_dark_bg),
    )
    return rendered


def _render_closing_slide(
    slide: Any,
    spec_slide: Dict[str, Any],
    palette: Dict[str, str],
    font_major: str,
    font_minor: str,
    case_id: Optional[str],
    using_template: bool = False,
    is_dark_bg: bool = False,
    ea_major: Optional[str] = None,
    ea_minor: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Render clean closing slide honoring template branding when supplied (never leaks case_id)."""
    title = sanitize_no_case_id(spec_slide.get("title", "Conclusions & Next Steps"), case_id)
    bullets = [sanitize_no_case_id(str(b), case_id) for b in (spec_slide.get("bullets") or [])[:5]]
    footer = sanitize_no_case_id(
        str(spec_slide.get("footer", "Thank you — Questions & Discussion")), case_id
    )

    if using_template:
        title_clr = palette["white"] if is_dark_bg else palette["navy"]
        body_clr = "#E2ECF5" if is_dark_bg else palette["ink"]
        footer_clr = "#8EE3D8" if is_dark_bg else palette["teal"]

        used_ph: Set[int] = set()
        title_ph = None
        if PP_PLACEHOLDER is not None:
            title_ph = _find_placeholder(
                slide, (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE), fallback_idx=0
            )
        if title_ph is not None and getattr(title_ph, "has_text_frame", False):
            title_ph.left = Inches(0.95)
            title_ph.top = Inches(0.85)
            title_ph.width = Inches(11.4)
            title_ph.height = Inches(1.05)
            title_ph.name = "closing_title"
            _configure_text_frame(title_ph.text_frame, 0.02, 0.02, 0.02, 0.02)
            _add_paragraph(
                title_ph.text_frame,
                title,
                font_size_pt=30.0,
                color_hex=title_clr,
                bold=True,
                font_name=font_major,
                ea_font_name=ea_major,
                first=True,
            )
            used_ph.add(title_ph.shape_id)
        else:
            tb_t = slide.shapes.add_textbox(Inches(0.95), Inches(0.95), Inches(11.4), Inches(1.10))
            tb_t.name = "closing_title"
            _configure_text_frame(tb_t.text_frame, 0.02, 0.02, 0.02, 0.02)
            _add_paragraph(
                tb_t.text_frame,
                title,
                font_size_pt=30.0,
                color_hex=title_clr,
                bold=True,
                font_name=font_major,
                ea_font_name=ea_major,
                first=True,
            )
        _remove_unused_placeholders(slide, used_ph)
    else:
        title_clr = palette["white"]
        body_clr = "#E2ECF5"
        footer_clr = "#8EE3D8"

        bg = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.0),
            Inches(0.0),
            Inches(SLIDE_WIDTH_IN),
            Inches(SLIDE_HEIGHT_IN),
        )
        bg.fill.solid()
        bg.fill.fore_color.rgb = _rgb(palette["navy"])
        _set_shape_no_line(bg)
        bg.name = "bg_closing_canvas"

        accent = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.0),
            Inches(SLIDE_HEIGHT_IN - 0.22),
            Inches(SLIDE_WIDTH_IN),
            Inches(0.22),
        )
        accent.fill.solid()
        accent.fill.fore_color.rgb = _rgb(palette["teal"])
        _set_shape_no_line(accent)
        accent.name = "bg_closing_bar"

        tb_t = slide.shapes.add_textbox(Inches(0.95), Inches(0.95), Inches(11.4), Inches(1.10))
        tb_t.name = "closing_title"
        _configure_text_frame(tb_t.text_frame, 0.02, 0.02, 0.02, 0.02)
        _add_paragraph(
            tb_t.text_frame,
            title,
            font_size_pt=32.0,
            color_hex=title_clr,
            bold=True,
            font_name=font_major,
            ea_font_name=ea_major,
            first=True,
        )

    tb_b = slide.shapes.add_textbox(Inches(0.95), Inches(2.25), Inches(11.2), Inches(3.60))
    tb_b.name = "closing_bullets"
    _configure_text_frame(tb_b.text_frame, 0.04, 0.04, 0.02, 0.02)
    rendered: List[Tuple[str, str]] = [("closing.title", title)]
    for i, b in enumerate(bullets):
        _add_paragraph(
            tb_b.text_frame,
            "▸  " + b[:155],
            font_size_pt=17.0,
            color_hex=body_clr,
            font_name=font_minor,
            ea_font_name=ea_minor,
            space_after_pt=14.0,
            first=(i == 0),
        )
        rendered.append(("closing.bullet[%d]" % i, b))

    tb_f = slide.shapes.add_textbox(Inches(0.95), Inches(6.25), Inches(11.2), Inches(0.55))
    tb_f.name = "closing_footer"
    _configure_text_frame(tb_f.text_frame, 0.02, 0.02, 0.02, 0.02)
    _add_paragraph(
        tb_f.text_frame,
        footer,
        font_size_pt=14.0,
        color_hex=footer_clr,
        bold=True,
        font_name=font_minor,
        ea_font_name=ea_minor,
        first=True,
    )
    rendered.append(("closing.footer", footer))
    return rendered


def _rescale_slide_shapes(
    slide: Any,
    sx: float,
    sy: float,
    skip_shape_ids: Optional[Set[int]] = None,
) -> None:
    """Rescale shape coordinates cleanly when a template uses non-13.333x7.5 slide dimensions."""
    if abs(sx - 1.0) <= 0.005 and abs(sy - 1.0) <= 0.005:
        return
    skip = skip_shape_ids or set()
    font_scale = min(sx, sy)
    for sh in slide.shapes:
        if sh.shape_id in skip:
            continue
        sh.left = int(round(float(sh.left) * sx))
        sh.top = int(round(float(sh.top) * sy))
        sh.width = int(round(float(sh.width) * sx))
        sh.height = int(round(float(sh.height) * sy))
        if font_scale < 0.98 and getattr(sh, "has_text_frame", False):
            for para in sh.text_frame.paragraphs:
                for run in para.runs:
                    if run.font.size is not None:
                        new_pt = max(10.5, round(float(run.font.size.pt) * font_scale, 1))
                        run.font.size = Pt(new_pt)
        if getattr(sh, "has_table", False) and abs(sx - 1.0) > 0.005:
            for col in sh.table.columns:
                col.width = int(round(float(col.width) * sx))


def _find_quote_for_number(
    num_val: float,
    raw_num_token: str,
    unit: str,
    pages: Sequence[Dict[str, Any]],
    preferred_page: Optional[int] = None,
) -> Optional[Tuple[int, str]]:
    """Locate exact page and verbatim sentence quote containing a numeric claim."""
    if not pages:
        return None

    ordered_pages = list(pages)
    if preferred_page is not None:
        ordered_pages.sort(key=lambda p: 0 if int(p.get("page", 0)) == int(preferred_page) else 1)

    token_variants = {raw_num_token, raw_num_token.replace(",", "")}
    if abs(num_val - round(num_val)) < 1e-6:
        token_variants.add(str(int(round(num_val))))
    else:
        token_variants.add(("%g" % num_val))

    unit_low = unit.strip().lower()
    # First pass: match both number token and unit (if unit provided).
    for pg in ordered_pages:
        pno = int(pg.get("page", 1))
        text = str(pg.get("text", ""))
        for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
            quote = sent.strip()
            if not quote:
                continue
            q_low = quote.lower()
            if any(tok in quote for tok in token_variants):
                if not unit_low or unit_low in q_low or unit_low.replace("µ", "u") in q_low:
                    return pno, quote[:260]

    # Second pass: match numeric value anywhere across pages.
    for pg in ordered_pages:
        pno = int(pg.get("page", 1))
        text = str(pg.get("text", ""))
        for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
            quote = sent.strip()
            if not quote:
                continue
            for m in TABLE_NUM_RE.finditer(quote):
                sign = "-" if m.group("sign") in ("-", "\u2212") else ""
                try:
                    cand_val = float(sign + m.group("num").replace(",", ""))
                except ValueError:
                    continue
                if abs(cand_val - num_val) <= max(1e-6, abs(num_val) * 1e-4):
                    return pno, quote[:260]

    return None


def build_evidence_map(
    deck_path: Path,
    source_path: str,
    pages: Sequence[Dict[str, Any]],
    slide_records: Sequence[Dict[str, Any]],
    pacing_summary: Dict[str, Any],
) -> Dict[str, Any]:
    """Build evidence_map.json linking every quantitative claim on slides to page + verbatim quote."""
    paper_candidates = extract_evidence_candidates(pages)
    entries: List[Dict[str, Any]] = []
    ungrounded: List[Dict[str, Any]] = []
    seen_keys: set = set()
    claim_counter = 1

    for rec in slide_records:
        slide_idx = int(rec["slide_index"])
        slide_title = str(rec["slide_title"])
        preferred_page = rec.get("source_page")
        explicit_evidence = list(rec.get("explicit_evidence") or [])

        # First ingest explicit structured evidence entries provided on the slide spec.
        for ev in explicit_evidence:
            val_str = str(ev.get("value", "")).strip()
            quote = str(ev.get("quote", "")).strip()
            pg = ev.get("page")
            if not val_str:
                continue
            m = QUANT_CLAIM_RE.search(val_str)
            if m:
                sign = "-" if m.group("sign") in ("-", "\u2212") else ""
                num_val = float(sign + m.group("number").replace(",", ""))
                unit = m.group("unit").strip()
                qualifier = str(ev.get("qualifier") or m.group("qualifier") or "").strip()
            else:
                tm = TABLE_NUM_RE.search(val_str)
                if not tm:
                    continue
                sign = "-" if tm.group("sign") in ("-", "\u2212") else ""
                num_val = float(sign + tm.group("num").replace(",", ""))
                unit = str(ev.get("unit", "")).strip()
                qualifier = str(ev.get("qualifier", "")).strip()

            if not quote or not pg:
                found = _find_quote_for_number(num_val, str(num_val), unit, pages, preferred_page)
                if found is not None:
                    pg, quote = found

            key = (slide_idx, round(num_val, 4), unit.lower())
            if key in seen_keys:
                continue
            seen_keys.add(key)
            grounded = bool(pg and quote)
            entry = {
                "claim_id": "E%03d" % claim_counter,
                "slide_index": slide_idx,
                "slide_title": slide_title,
                "location": "slide.evidence",
                "number": num_val,
                "raw_value": val_str,
                "unit": unit,
                "qualifier": qualifier,
                "source_page": int(pg) if pg else None,
                "quote": quote,
                "grounded": grounded,
            }
            claim_counter += 1
            entries.append(entry)
            if not grounded:
                ungrounded.append(entry)

        # Next scan all rendered slide text chunks for quantitative claims with units.
        for loc, text_chunk in rec.get("rendered_texts") or []:
            for m in QUANT_CLAIM_RE.finditer(str(text_chunk)):
                sign = "-" if m.group("sign") in ("-", "\u2212") else ""
                num_tok = m.group("number")
                try:
                    num_val = float(sign + num_tok.replace(",", ""))
                except ValueError:
                    continue
                unit = m.group("unit").strip()
                qualifier = (m.group("qualifier") or "").strip()
                raw_val = (sign + num_tok + " " + unit).strip()

                key = (slide_idx, round(num_val, 4), unit.lower())
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                matched_page: Optional[int] = None
                matched_quote = ""
                for cand in paper_candidates:
                    if abs(cand["numeric_value"] - num_val) <= max(1e-6, abs(num_val) * 1e-4) and (
                        cand["unit"].lower() == unit.lower()
                    ):
                        matched_page = int(cand["page"])
                        matched_quote = cand["quote"]
                        break

                if matched_page is None:
                    found = _find_quote_for_number(
                        num_val, sign + num_tok, unit, pages, preferred_page=preferred_page
                    )
                    if found is not None:
                        matched_page, matched_quote = found

                grounded = bool(matched_page and matched_quote)
                entry = {
                    "claim_id": "E%03d" % claim_counter,
                    "slide_index": slide_idx,
                    "slide_title": slide_title,
                    "location": str(loc),
                    "number": num_val,
                    "raw_value": raw_val,
                    "unit": unit,
                    "qualifier": qualifier,
                    "source_page": matched_page,
                    "quote": matched_quote,
                    "grounded": grounded,
                }
                claim_counter += 1
                entries.append(entry)
                if not grounded:
                    ungrounded.append(entry)

    total = len(entries)
    grounded_count = sum(1 for e in entries if e["grounded"])
    coverage = round(float(grounded_count) / float(total), 4) if total > 0 else 1.0

    return {
        "schema_version": "1.0",
        "deck_path": str(deck_path.resolve()),
        "source_path": source_path,
        "total_claims": total,
        "grounded_claims": grounded_count,
        "ungrounded_claims": ungrounded,
        "coverage_ratio": coverage,
        "pacing_summary": pacing_summary,
        "entries": entries,
    }


def build_deck(
    spec_path: Path,
    work_dir: Path,
    output_dir: Path,
    deck_filename: Optional[str] = None,
    deck_path_override: Optional[Path] = None,
    evidence_map_override: Optional[Path] = None,
    template_path: Optional[Path] = None,
    case_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a native PPTX presentation, evidence_map.json, and build_manifest.json atomically."""
    if not HAS_PPTX or Presentation is None:
        raise RuntimeError(
            "python-pptx is required to build .pptx decks; install python-pptx and retry."
        )

    raw_spec = Path(spec_path)
    raw_work = Path(work_dir)
    raw_out = Path(output_dir)
    for label, p in (("spec_path", raw_spec), ("work_dir", raw_work), ("output_dir", raw_out)):
        if p.is_symlink():
            raise PathSecurityError("Refusing symlink for %s: %s" % (label, str(p)))

    work_root = raw_work.resolve()
    out_root = raw_out.resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)

    spec = json.loads(raw_spec.resolve().read_text(encoding="utf-8"))
    pages = list(spec.get("pages") or [])
    slides_spec = list(spec.get("slides") or [])
    if not slides_spec:
        raise ValueError("Deck spec contains no slides in 'slides[]'.")

    # Load inspect_report.json when available to inherit case.json contract, template, and input_dir.
    inspect_report: Dict[str, Any] = {}
    inspect_path = work_root / "inspect_report.json"
    if inspect_path.exists() and inspect_path.is_file() and not inspect_path.is_symlink():
        try:
            inspect_report = json.loads(inspect_path.read_text(encoding="utf-8"))
        except Exception:
            inspect_report = {}

    recorded_in_dir = inspect_report.get("input_dir")
    in_dir_path = Path(recorded_in_dir) if recorded_in_dir else (Path("/input") if Path("/input").is_dir() else None)

    # Merge output_contract from spec, inspect_report, and <input_dir>/case.json if present.
    spec_contract = spec.get("output_contract") if isinstance(spec.get("output_contract"), dict) else {}
    ins_contract = (inspect_report.get("resources") or {}).get("output_contract") or {}
    case_contract = (inspect_report.get("case_config") or {}).get("output_contract") or {}
    merged_contract = merge_output_contracts(spec_contract, merge_output_contracts(ins_contract, case_contract))

    case_info: Dict[str, Any] = {}
    if in_dir_path is not None and in_dir_path.exists():
        case_info = discover_case_config(input_dir=in_dir_path, search_roots=[])
        if case_info.get("found"):
            merged_contract = merge_output_contracts(merged_contract, case_info.get("output_contract") or {})

    # Resolve case_id cleanly for anti-leak enforcement.
    resolved_case_id = (
        (str(case_id).strip() if case_id and str(case_id).strip() else None)
        or (str(spec.get("case_id")).strip() if spec.get("case_id") else None)
        or (str(inspect_report.get("case_id")).strip() if inspect_report.get("case_id") else None)
        or (str(case_info.get("case_id")).strip() if case_info.get("case_id") else None)
    )

    contracted_pptx = (
        spec.get("contracted_pptx")
        or merged_contract.get("contracted_pptx")
        or inspect_report.get("contracted_pptx")
        or case_info.get("contracted_pptx")
    )
    contracted_pdf = (
        spec.get("contracted_pdf")
        or merged_contract.get("contracted_pdf")
        or inspect_report.get("contracted_pdf")
        or case_info.get("contracted_pdf")
    )

    effective_filename = (
        (str(deck_filename).strip() if deck_filename and str(deck_filename).strip() else None)
        or (str(contracted_pptx).strip() if contracted_pptx else None)
        or "cruise_deck.pptx"
    )

    deck_target = (
        ensure_safe_path(Path(deck_path_override), out_root, allow_missing=True)
        if deck_path_override is not None
        else ensure_safe_path(out_root / effective_filename, out_root, allow_missing=True)
    )

    if evidence_map_override is not None:
        ev_candidate = Path(evidence_map_override)
        # Allow evidence_map inside either out_root or work_root (useful under strict output_contract).
        try:
            ev_target = ensure_safe_path(ev_candidate, out_root, allow_missing=True)
            ev_root = out_root
        except PathSecurityError:
            ev_target = ensure_safe_path(ev_candidate, work_root, allow_missing=True)
            ev_root = work_root
    else:
        strict_allowed = list(merged_contract.get("allowed_files") or [])
        ev_allowed_in_out = True
        if merged_contract.get("mode") == "strict" and strict_allowed:
            ev_allowed_in_out = any(
                "evidence_map.json" == pat.replace("\\", "/").lstrip("./")
                or fnmatch.fnmatch("evidence_map.json", pat.replace("\\", "/").lstrip("./"))
                for pat in strict_allowed
            )
        if ev_allowed_in_out:
            ev_target = ensure_safe_path(out_root / "evidence_map.json", out_root, allow_missing=True)
            ev_root = out_root
        else:
            ev_target = ensure_safe_path(work_root / "evidence_map.json", work_root, allow_missing=True)
            ev_root = work_root

    strict_allowed_notes = list(merged_contract.get("allowed_files") or [])
    notes_allowed_in_out = (ev_root == out_root)
    if notes_allowed_in_out and merged_contract.get("mode") == "strict" and strict_allowed_notes:
        notes_allowed_in_out = any(
            "speaker_notes.md" == pat.replace("\\", "/").lstrip("./")
            or fnmatch.fnmatch("speaker_notes.md", pat.replace("\\", "/").lstrip("./"))
            for pat in strict_allowed_notes
        )
    if notes_allowed_in_out:
        notes_target = ensure_safe_path(out_root / "speaker_notes.md", out_root, allow_missing=True)
        notes_root = out_root
    else:
        notes_target = ensure_safe_path(work_root / "speaker_notes.md", work_root, allow_missing=True)
        notes_root = work_root

    # Resolve template_path: CLI -> spec -> inspect_report -> auto-discover in input_dir.
    resolved_tpl_candidate: Optional[Path] = None
    if template_path is not None:
        resolved_tpl_candidate = Path(template_path)
    else:
        for cand_str in (
            spec.get("template_path"),
            spec.get("starting_deck"),
            (spec.get("template_info") or {}).get("template_path"),
            inspect_report.get("template_path"),
            inspect_report.get("starting_deck"),
            (inspect_report.get("template_info") or {}).get("template_path"),
            case_info.get("template_path"),
            case_info.get("starting_deck"),
        ):
            if cand_str and str(cand_str).strip():
                resolved_tpl_candidate = Path(str(cand_str).strip())
                break
        if resolved_tpl_candidate is None and in_dir_path is not None and in_dir_path.exists():
            disc = discover_input_artifacts(in_dir_path)
            if disc.get("template"):
                resolved_tpl_candidate = Path(disc["template"])

    using_template = False
    template_bytes: Optional[bytes] = None
    resolved_tpl_str: Optional[str] = None
    inspected_tpl_info: Dict[str, Any] = dict(spec.get("template_info") or {})

    if resolved_tpl_candidate is not None:
        if resolved_tpl_candidate.is_symlink():
            raise PathSecurityError("Refusing symlink template: %s" % str(resolved_tpl_candidate))
        if resolved_tpl_candidate.exists() and resolved_tpl_candidate.is_file():
            tpl_res = resolved_tpl_candidate.resolve()
            resolved_tpl_str = str(tpl_res)
            template_bytes = tpl_res.read_bytes()
            inspected_tpl_info = inspect_template_pptx(tpl_res)
            prs = Presentation(io.BytesIO(template_bytes))
            using_template = True
            # Remove any pre-existing sample slides from template while keeping masters/layouts/theme intact.
            while len(prs.slides) > 0:
                rId = prs.slides._sldIdLst[0].rId
                prs.part.drop_rel(rId)
                del prs.slides._sldIdLst[0]
        else:
            prs = Presentation()
    else:
        prs = Presentation()

    if not using_template:
        prs.slide_width = Inches(SLIDE_WIDTH_IN)
        prs.slide_height = Inches(SLIDE_HEIGHT_IN)

    actual_w_in = round(float(prs.slide_width) / 914400.0, 3)
    actual_h_in = round(float(prs.slide_height) / 914400.0, 3)
    sx = actual_w_in / SLIDE_WIDTH_IN
    sy = actual_h_in / SLIDE_HEIGHT_IN

    # Pick blank slide layout as fallback.
    blank_layout = prs.slide_layouts[-1]
    for layout in prs.slide_layouts:
        if "blank" in (layout.name or "").lower():
            blank_layout = layout
            break

    palette_input = dict(inspected_tpl_info.get("palette") or {})
    if isinstance(spec.get("palette"), dict):
        palette_input.update(spec["palette"])
    palette = resolve_palette(palette_input)

    fonts = inspected_tpl_info.get("fonts") or (spec.get("template_info") or {}).get("fonts") or {}
    font_major = str(fonts.get("major") or "Calibri")
    font_minor = str(fonts.get("minor") or "Calibri")
    ea_major = _resolve_ea_font(font_major, str(fonts.get("ea_major") or ""))
    ea_minor = _resolve_ea_font(font_minor, str(fonts.get("ea_minor") or ""))
    is_dark_master = bool(inspected_tpl_info.get("is_dark_master", False))

    warnings: List[Dict[str, Any]] = []
    figure_metrics: List[Dict[str, Any]] = []
    slide_records: List[Dict[str, Any]] = []
    pacing_per_slide: List[Dict[str, Any]] = []
    total_slides = len(slides_spec)

    for idx, s_spec in enumerate(slides_spec):
        slide_num = idx + 1
        archetype = str(s_spec.get("archetype", "multi_card")).strip().lower()
        slide_layout = _pick_template_layout(prs, archetype, blank_layout) if using_template else blank_layout
        slide = prs.slides.add_slide(slide_layout)
        skip_scale_ids: Set[int] = set()

        if archetype == "cover":
            rendered, skip_scale_ids = _render_cover_slide(
                slide,
                s_spec,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
                slide_w_in=actual_w_in,
                slide_h_in=actual_h_in,
            )
        elif archetype == "kpi_bar":
            rendered = _render_kpi_bar_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        elif archetype == "multi_card":
            rendered = _render_multi_card_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        elif archetype == "process":
            rendered = _render_process_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        elif archetype == "figure_split":
            rendered, skip_scale_ids = _render_figure_split_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                warnings,
                figure_metrics,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
                sx=sx,
                sy=sy,
            )
        elif archetype == "academic_table":
            rendered = _render_academic_table_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        elif archetype == "chart":
            rendered = _render_chart_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        elif archetype == "closing":
            rendered = _render_closing_slide(
                slide,
                s_spec,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )
        else:
            warnings.append(
                make_warning(
                    "unknown_archetype_fallback",
                    "Unknown slide archetype '%s'; rendered with multi_card layout." % archetype,
                    location="slide:%d" % slide_num,
                )
            )
            rendered = _render_multi_card_slide(
                slide,
                s_spec,
                slide_num,
                total_slides,
                palette,
                font_major,
                font_minor,
                resolved_case_id,
                using_template=using_template,
                is_dark_bg=is_dark_master,
                ea_major=ea_major,
                ea_minor=ea_minor,
            )

        _rescale_slide_shapes(slide, sx, sy, skip_shape_ids=skip_scale_ids)

        src_pages: List[int] = []
        if s_spec.get("source_page"):
            src_pages.append(int(s_spec["source_page"]))
        for ev in s_spec.get("evidence") or []:
            if ev.get("page"):
                src_pages.append(int(ev["page"]))

        pacing = _add_speaker_notes(
            slide=slide,
            notes_text=str(s_spec.get("speaker_notes", "")),
            target_seconds=int(s_spec.get("target_seconds", 60)),
            source_pages=src_pages,
            case_id=resolved_case_id,
        )
        pacing_entry = {
            "slide_index": slide_num,
            "archetype": archetype,
            "target_seconds": pacing["target_seconds"],
            "target_words": pacing["target_words"],
            "note_word_count": pacing["note_word_count"],
            "within_budget": pacing["within_budget"],
        }
        pacing_per_slide.append(pacing_entry)

        slide_title_clean = sanitize_no_case_id(str(s_spec.get("title", "")), resolved_case_id)
        slide_notes_clean = sanitize_no_case_id(str(s_spec.get("speaker_notes", "")), resolved_case_id)
        slide_records.append(
            {
                "slide_index": slide_num,
                "archetype": archetype,
                "slide_title": slide_title_clean,
                "source_page": s_spec.get("source_page"),
                "explicit_evidence": list(s_spec.get("evidence") or []),
                "rendered_texts": rendered,
                "speaker_notes": slide_notes_clean,
                "target_seconds": pacing["target_seconds"],
            }
        )

    total_sec = sum(p["target_seconds"] for p in pacing_per_slide)
    pacing_summary = {
        "total_slides": total_slides,
        "total_target_seconds": total_sec,
        "total_target_minutes": round(total_sec / 60.0, 2),
        "words_per_minute_assumed": DEFAULT_WPM,
        "all_within_budget": all(p["within_budget"] for p in pacing_per_slide),
        "per_slide": pacing_per_slide,
    }

    # Atomically serialize PPTX to disk, preserving template XML parts byte-for-byte when a template was used.
    buf = io.BytesIO()
    prs.save(buf)
    saved_bytes = buf.getvalue()
    template_preservation: Dict[str, Any] = {
        "used_template": using_template,
        "template_path": resolved_tpl_str,
        "verified": True,
        "preserved_count": 0,
    }
    if using_template and template_bytes is not None:
        saved_bytes, pres_meta = restore_template_xml_parts(template_bytes, saved_bytes)
        template_preservation.update(pres_meta)
        if not pres_meta.get("verified"):
            warnings.append(
                make_warning(
                    "template_xml_verification_warning",
                    "Template XML byte-for-byte SHA-256 verification reported a mismatch.",
                )
            )
    atomic_write_bytes(deck_target, saved_bytes, allowed_root=out_root)

    # Build and atomically write evidence_map.json.
    evidence_map = build_evidence_map(
        deck_path=deck_target,
        source_path=str(spec.get("source_path", "")),
        pages=pages,
        slide_records=slide_records,
        pacing_summary=pacing_summary,
    )
    if evidence_map["ungrounded_claims"]:
        warnings.append(
            make_warning(
                "ungrounded_slide_claims",
                "%d quantitative slide claim(s) lacked a verbatim quote match in ingested pages."
                % len(evidence_map["ungrounded_claims"]),
                details={"count": len(evidence_map["ungrounded_claims"])},
            )
        )
    atomic_write_json(ev_target, evidence_map, allowed_root=ev_root)

    # Emit concise speaker_notes.md summarizing per-slide notes and pacing.
    notes_lines: List[str] = [
        "# Speaker Notes — %s" % sanitize_no_case_id(str(spec.get("deck_title") or effective_filename), resolved_case_id),
        "",
        "- Slides: `%d` | Target duration: `%ds` (`%.1f min`)"
        % (total_slides, total_sec, total_sec / 60.0),
        "",
    ]
    speaker_notes_summary: List[Dict[str, Any]] = []
    for rec in slide_records:
        s_idx = int(rec["slide_index"])
        s_title = str(rec.get("slide_title") or ("Slide %d" % s_idx))
        s_note = str(rec.get("speaker_notes") or "").strip() or "Present key evidence and quantitative takeaways for this slide."
        s_sec = int(rec.get("target_seconds", 60))
        notes_lines.append("## Slide %d: %s (%ds)" % (s_idx, s_title, s_sec))
        notes_lines.append("")
        notes_lines.append(s_note)
        notes_lines.append("")
        speaker_notes_summary.append(
            {
                "slide_index": s_idx,
                "title": s_title,
                "archetype": rec.get("archetype"),
                "target_seconds": s_sec,
                "notes": s_note,
            }
        )
    atomic_write_text(notes_target, "\n".join(notes_lines), allowed_root=notes_root)

    manifest: Dict[str, Any] = {
        "status": "completed",
        "phase": "build",
        "deck_path": str(deck_target.resolve()),
        "evidence_map_path": str(ev_target.resolve()),
        "speaker_notes_path": str(notes_target.resolve()),
        "speaker_notes": speaker_notes_summary,
        "output_dir": str(out_root),
        "input_dir": str(in_dir_path.resolve()) if (in_dir_path is not None and in_dir_path.exists()) else None,
        "template_path": resolved_tpl_str,
        "template_preservation": template_preservation,
        "contracted_pptx": contracted_pptx,
        "contracted_pdf": contracted_pdf,
        "slide_count": total_slides,
        "dimensions_in": [actual_w_in, actual_h_in],
        "palette": palette,
        "fonts": {
            "major": font_major,
            "minor": font_minor,
            "ea_major": ea_major,
            "ea_minor": ea_minor,
        },
        "figure_metrics": figure_metrics,
        "pacing_summary": pacing_summary,
        "evidence_summary": {
            "total_claims": evidence_map["total_claims"],
            "grounded_claims": evidence_map["grounded_claims"],
            "coverage_ratio": evidence_map["coverage_ratio"],
        },
        "warnings": warnings,
    }
    if resolved_case_id:
        manifest["case_id"] = resolved_case_id

    atomic_write_json(work_root / "build_manifest.json", manifest, allowed_root=work_root)
    return manifest
