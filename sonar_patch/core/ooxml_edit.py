import sys; sys.dont_write_bytecode = True
"""Surgical OOXML PPTX inspection and zero-drift patching engine (pure stdlib Python 3.9+)."""

import hashlib
import io
import posixpath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    from PIL import Image as _pil_image  # type: ignore
except ImportError:
    _pil_image = None

from core import atomic_write_bytes, normalize_value_str
from core.chart_sync import (
    A_NS,
    C_NS,
    R_NS,
    REL_NS,
    XML_NS,
    apply_chart_edits_batch,
    extract_ns_map,
    find_chart_embedded_xlsx_part,
    inspect_chart_part,
    serialize_xml_bytes,
    values_match,
)

try:
    import pptx as _python_pptx
except ImportError:
    _python_pptx = None

try:
    import lxml.etree as _lxml_etree
except ImportError:
    _lxml_etree = None

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

REL_TYPE_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
REL_TYPE_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
REL_TYPE_NOTES_MASTER = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
)
REL_TYPE_SLIDE_LAYOUT = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
)
REL_TYPE_CHART = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
REL_TYPE_HYPERLINK = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
)
REL_TYPE_IMAGE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
)

CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_NOTES_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
DEFAULT_EA_FONT = "Noto Sans CJK SC"
_RPR_AFTER_EA_LOCAL = ("cs", "sym", "hlinkClick", "hlinkMouseOver", "rtl", "extLst")

_IMAGE_MIME_BY_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "webp": "image/webp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
}


def _read_image_dimensions_and_mime(img_path: Path) -> Tuple[int, int, str, str]:
    """Read (width, height, ext, mime_type) for an image file using pure stdlib with PIL fallback."""
    data = img_path.read_bytes()
    if len(data) < 8:
        raise OoxmlEditError("Image file is empty or too small: " + str(img_path))

    ext = img_path.suffix.lower().lstrip(".")
    width = 0
    height = 0

    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        ext = "png"
    elif len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])
        ext = "gif"
    elif len(data) >= 26 and data[:2] == b"BM":
        bw, bh = struct.unpack("<ii", data[18:26])
        width, height = abs(int(bw)), abs(int(bh))
        ext = "bmp"
    elif data[:2] == b"\xff\xd8":
        ext = "jpg"
        idx = 2
        n = len(data)
        while idx + 4 <= n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if idx + 7 <= n:
                    height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                break
            idx += max(2, seg_len)

    if (width <= 0 or height <= 0) and _pil_image is not None:
        try:
            with _pil_image.open(io.BytesIO(data)) as im:
                width, height = int(im.size[0]), int(im.size[1])
                fmt = str(im.format or ext).lower()
                if fmt == "jpeg":
                    ext = "jpg"
                elif fmt in _IMAGE_MIME_BY_EXT:
                    ext = fmt
        except Exception:
            pass

    if not ext or ext not in _IMAGE_MIME_BY_EXT:
        ext = "png"
    mime = _IMAGE_MIME_BY_EXT[ext]
    return int(width), int(height), ext, mime


def _contains_cjk(text: str) -> bool:
    """Return True if text contains CJK/East Asian ideographs, kana, hangul, or fullwidth forms."""
    for ch in text:
        code = ord(ch)
        if (
            0x2E80 <= code <= 0x2EFF
            or 0x3000 <= code <= 0x312F
            or 0x31C0 <= code <= 0x31EF
            or 0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0xAC00 <= code <= 0xD7AF
            or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF
        ):
            return True
    return False


def _get_run_ea_typeface(r_el: ET.Element) -> Optional[str]:
    """Return existing <a:ea typeface='...'> value on an <a:r> element, if any."""
    rpr = r_el.find("{" + A_NS + "}rPr")
    if rpr is None:
        return None
    ea = rpr.find("{" + A_NS + "}ea")
    if ea is not None:
        tf = ea.attrib.get("typeface", "").strip()
        if tf:
            return tf
    return None


def _find_preferred_ea_font(root_el: Optional[ET.Element], fallback: str = DEFAULT_EA_FONT) -> str:
    """Sniff an existing <a:ea typeface='...'> inside root_el, falling back to DEFAULT_EA_FONT."""
    if root_el is not None:
        for ea in root_el.iter("{" + A_NS + "}ea"):
            tf = ea.attrib.get("typeface", "").strip()
            if tf:
                return tf
    return fallback


def _ensure_ea_font_on_rpr(rpr: ET.Element, ea_typeface: str = DEFAULT_EA_FONT) -> None:
    """Preserve existing <a:ea> on <a:rPr> or insert <a:ea typeface='...'> in OOXML order."""
    existing_ea = rpr.find("{" + A_NS + "}ea")
    if existing_ea is not None:
        if not existing_ea.attrib.get("typeface", "").strip():
            existing_ea.attrib["typeface"] = ea_typeface
        return

    ea_el = ET.Element("{" + A_NS + "}ea", {"typeface": ea_typeface})
    children = list(rpr)
    latin_idx: Optional[int] = None
    first_after_idx: Optional[int] = None
    for idx, ch in enumerate(children):
        local = ch.tag.split("}", 1)[-1]
        if local == "latin":
            latin_idx = idx
        elif local in _RPR_AFTER_EA_LOCAL and first_after_idx is None:
            first_after_idx = idx

    if latin_idx is not None:
        rpr.insert(latin_idx + 1, ea_el)
    elif first_after_idx is not None:
        rpr.insert(first_after_idx, ea_el)
    else:
        rpr.append(ea_el)


def _ensure_ea_font_on_run(
    r_el: ET.Element,
    text: str,
    ea_typeface: str = DEFAULT_EA_FONT,
    force: bool = False,
) -> None:
    """Ensure <a:ea typeface='...'> exists on <a:rPr> when CJK text is present or forced."""
    rpr = r_el.find("{" + A_NS + "}rPr")
    if rpr is not None and rpr.find("{" + A_NS + "}ea") is not None:
        _ensure_ea_font_on_rpr(rpr, ea_typeface)
        return
    if not force and not _contains_cjk(text):
        return
    if rpr is None:
        rpr = ET.Element("{" + A_NS + "}rPr", {"lang": "zh-CN" if _contains_cjk(text) else "en-US"})
        r_el.insert(0, rpr)
    _ensure_ea_font_on_rpr(rpr, ea_typeface)


class OoxmlEditError(Exception):
    """Raised when a surgical OOXML slide edit cannot be safely applied."""


def sha256_bytes(data: bytes) -> str:
    """Compute hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _resolve_zip_target(source_part: str, rel_target: str) -> str:
    """Resolve relative OOXML target from source_part into normalized zip member path."""
    if rel_target.startswith("/"):
        return rel_target.lstrip("/")
    base_dir = posixpath.dirname(source_part)
    return posixpath.normpath(posixpath.join(base_dir, rel_target)).lstrip("/")


def _rels_path_for(part: str) -> str:
    """Return the .rels zip member path for any OOXML part."""
    d = posixpath.dirname(part)
    b = posixpath.basename(part)
    if d:
        return posixpath.join(d, "_rels", b + ".rels")
    return posixpath.join("_rels", b + ".rels")


def _parse_rels_bytes(rels_bytes: Optional[bytes]) -> Dict[str, Dict[str, str]]:
    """Parse a .rels XML blob into {rId: {id, type, target, target_mode}}."""
    if not rels_bytes:
        return {}
    root = ET.fromstring(rels_bytes)
    out: Dict[str, Dict[str, str]] = {}
    for rel in root.findall("{" + REL_NS + "}Relationship"):
        rid = rel.attrib.get("Id", "")
        if rid:
            out[rid] = {
                "id": rid,
                "type": rel.attrib.get("Type", ""),
                "target": rel.attrib.get("Target", ""),
                "target_mode": rel.attrib.get("TargetMode", ""),
            }
    return out


def _next_rid(rels_map: Dict[str, Dict[str, str]]) -> str:
    """Allocate the next unused rIdN identifier in a relationships table."""
    max_n = 0
    for rid in rels_map.keys():
        m = re.match(r"^rId([0-9]+)$", rid)
        if m:
            val = int(m.group(1))
            if val > max_n:
                max_n = val
    return "rId" + str(max_n + 1)


def _next_numbered_part(existing_names: Set[str], prefix: str, suffix: str = ".xml") -> Tuple[int, str]:
    """Allocate the next unused numbered part path such as ppt/notesSlides/notesSlide2.xml."""
    max_n = 0
    pattern = re.compile("^" + re.escape(prefix) + r"([0-9]+)" + re.escape(suffix) + "$")
    for name in existing_names:
        m = pattern.match(name)
        if m:
            n = int(m.group(1))
            if n > max_n:
                max_n = n
    next_n = max_n + 1
    return next_n, prefix + str(next_n) + suffix


def _set_text_preserve_space(t_elem: ET.Element, text: str) -> None:
    """Set <a:t> text and ensure xml:space='preserve' when leading/trailing whitespace exists."""
    t_elem.text = text
    space_attr = "{" + XML_NS + "}space"
    if text and (text[0].isspace() or text[-1].isspace() or "  " in text):
        t_elem.attrib[space_attr] = "preserve"
    elif space_attr in t_elem.attrib and not text:
        del t_elem.attrib[space_attr]


def _extract_run_style(r_el: ET.Element, rels_map: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    """Extract formatting metadata (bold, italic, font, size, color, hyperlink) from an <a:r>."""
    rpr = r_el.find("{" + A_NS + "}rPr")
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    size: Optional[str] = None
    font: Optional[str] = None
    ea_font: Optional[str] = None
    color: Optional[str] = None
    hlink_rid: Optional[str] = None
    hlink_target: Optional[str] = None

    if rpr is not None:
        if "b" in rpr.attrib:
            bold = rpr.attrib["b"] in ("1", "true", "True")
        if "i" in rpr.attrib:
            italic = rpr.attrib["i"] in ("1", "true", "True")
        if "sz" in rpr.attrib:
            size = rpr.attrib["sz"]
        latin = rpr.find("{" + A_NS + "}latin")
        if latin is not None:
            font = latin.attrib.get("typeface")
        ea = rpr.find("{" + A_NS + "}ea")
        if ea is not None:
            ea_font = ea.attrib.get("typeface")
        solid_fill = rpr.find("{" + A_NS + "}solidFill")
        if solid_fill is not None:
            srgb = solid_fill.find("{" + A_NS + "}srgbClr")
            scheme = solid_fill.find("{" + A_NS + "}schemeClr")
            if srgb is not None:
                color = "#" + srgb.attrib.get("val", "")
            elif scheme is not None:
                color = "scheme:" + scheme.attrib.get("val", "")
        hlink = rpr.find("{" + A_NS + "}hlinkClick")
        if hlink is not None:
            hlink_rid = hlink.attrib.get("{" + R_NS + "}id")
            if hlink_rid and hlink_rid in rels_map:
                hlink_target = rels_map[hlink_rid].get("target")

    t_el = r_el.find("{" + A_NS + "}t")
    text = t_el.text if (t_el is not None and t_el.text is not None) else ""
    return {
        "text": text,
        "bold": bold,
        "italic": italic,
        "size": size,
        "font": font,
        "ea_font": ea_font,
        "color": color,
        "hyperlink_rid": hlink_rid,
        "hyperlink_target": hlink_target,
    }


def _run_has_hyperlink(r_el: ET.Element) -> bool:
    """Return True if an <a:r> carries an <a:hlinkClick> inside <a:rPr>."""
    rpr = r_el.find("{" + A_NS + "}rPr")
    return rpr is not None and rpr.find("{" + A_NS + "}hlinkClick") is not None


def _iter_shapes_in_tree(sp_tree: ET.Element) -> List[ET.Element]:
    """Return all <p:sp>, <p:graphicFrame>, <p:pic> shapes including those nested in <p:grpSp>."""
    shapes: List[ET.Element] = []
    for child in list(sp_tree):
        local = child.tag.split("}", 1)[-1]
        if local in ("sp", "graphicFrame", "pic"):
            shapes.append(child)
        elif local == "grpSp":
            shapes.extend(_iter_shapes_in_tree(child))
    return shapes


def _get_shape_id_and_name(shape_el: ET.Element) -> Tuple[str, str]:
    """Return (shape_id_str, shape_name) for <p:sp>, <p:graphicFrame>, or <p:pic>."""
    local = shape_el.tag.split("}", 1)[-1]
    nv_tag = {
        "sp": "nvSpPr",
        "graphicFrame": "nvGraphicFramePr",
        "pic": "nvPicPr",
    }.get(local, "nvSpPr")
    nv_el = shape_el.find("{" + P_NS + "}" + nv_tag)
    if nv_el is not None:
        cnv = nv_el.find("{" + P_NS + "}cNvPr")
        if cnv is not None:
            return cnv.attrib.get("id", ""), cnv.attrib.get("name", "")
    return "", ""


def compute_part_hashes_from_zip(zf: zipfile.ZipFile) -> Dict[str, Dict[str, str]]:
    """Compute raw-byte SHA-256 digests for all parts, categorized by OOXML role."""
    all_parts: Dict[str, str] = {}
    slides: Dict[str, str] = {}
    slide_masters: Dict[str, str] = {}
    slide_layouts: Dict[str, str] = {}
    themes: Dict[str, str] = {}

    for name in sorted(zf.namelist()):
        digest = sha256_bytes(zf.read(name))
        all_parts[name] = digest
        if re.match(r"^ppt/slides/slide[0-9]+\.xml$", name):
            slides[name] = digest
        elif re.match(r"^ppt/slideMasters/slideMaster[0-9]+\.xml$", name):
            slide_masters[name] = digest
        elif re.match(r"^ppt/slideLayouts/slideLayout[0-9]+\.xml$", name):
            slide_layouts[name] = digest
        elif re.match(r"^ppt/theme/theme[0-9]+\.xml$", name):
            themes[name] = digest

    return {
        "all_parts": all_parts,
        "slides": slides,
        "slideMasters": slide_masters,
        "slideLayouts": slide_layouts,
        "themes": themes,
    }


def compute_part_hashes(pptx_path: Path) -> Dict[str, Dict[str, str]]:
    """Open a .pptx file from disk and compute raw-byte SHA-256 digests."""
    with zipfile.ZipFile(str(pptx_path), "r") as zf:
        return compute_part_hashes_from_zip(zf)


def _get_ordered_slides(zf: zipfile.ZipFile) -> List[Dict[str, Any]]:
    """Read presentation.xml + presentation.xml.rels to return ordered slide descriptors."""
    pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
    pres_rels = _parse_rels_bytes(
        zf.read("ppt/_rels/presentation.xml.rels")
        if "ppt/_rels/presentation.xml.rels" in zf.namelist()
        else None
    )
    sld_id_lst = pres_root.find("{" + P_NS + "}sldIdLst")
    ordered: List[Dict[str, Any]] = []
    if sld_id_lst is not None:
        for idx, sld_id_el in enumerate(sld_id_lst.findall("{" + P_NS + "}sldId"), start=1):
            sid = sld_id_el.attrib.get("id", "")
            rid = sld_id_el.attrib.get("{" + R_NS + "}id", "")
            rel_info = pres_rels.get(rid, {})
            target = rel_info.get("target", "")
            part = _resolve_zip_target("ppt/presentation.xml", target) if target else ""
            ordered.append(
                {
                    "slide_index": idx,
                    "slide_id": sid,
                    "rId": rid,
                    "slide_part": part,
                }
            )
    return ordered


def _extract_notes_text(notes_xml_bytes: bytes) -> str:
    """Extract readable body text from a notesSlide XML blob."""
    root = ET.fromstring(notes_xml_bytes)
    sp_tree = root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
    if sp_tree is None:
        return ""
    body_shape: Optional[ET.Element] = None
    fallback_shapes: List[ET.Element] = []
    for sp in sp_tree.findall("{" + P_NS + "}sp"):
        nv = sp.find("{" + P_NS + "}nvSpPr/{" + P_NS + "}nvPr")
        ph = nv.find("{" + P_NS + "}ph") if nv is not None else None
        if ph is not None and ph.attrib.get("type") == "body":
            body_shape = sp
            break
        fallback_shapes.append(sp)
    if body_shape is None and fallback_shapes:
        body_shape = fallback_shapes[-1]
    if body_shape is None:
        return ""
    tx_body = body_shape.find("{" + P_NS + "}txBody")
    if tx_body is None:
        return ""
    paras: List[str] = []
    for p_el in tx_body.findall("{" + A_NS + "}p"):
        chunks: List[str] = []
        for child in list(p_el):
            local = child.tag.split("}", 1)[-1]
            if local in ("r", "fld"):
                t_el = child.find("{" + A_NS + "}t")
                if t_el is not None and t_el.text:
                    chunks.append(t_el.text)
        paras.append("".join(chunks))
    return "\n".join(paras).strip()


def inspect_pptx(pptx_path: Path) -> Dict[str, Any]:
    """Read-only structural inspection of a PPTX deck: slides, shapes, runs, links, fields, tables, charts, notes, SHA-256."""
    with zipfile.ZipFile(str(pptx_path), "r") as zf:
        hashes = compute_part_hashes_from_zip(zf)
        ordered = _get_ordered_slides(zf)
        slides_catalog: List[Dict[str, Any]] = []
        all_formula_cells: List[Dict[str, Any]] = []

        for s_meta in ordered:
            slide_part = s_meta["slide_part"]
            if slide_part not in zf.namelist():
                continue
            slide_bytes = zf.read(slide_part)
            slide_root = ET.fromstring(slide_bytes)
            rels_part = _rels_path_for(slide_part)
            rels_map = _parse_rels_bytes(
                zf.read(rels_part) if rels_part in zf.namelist() else None
            )

            # Check autofit elements present on this slide
            norm_autofit_count = len(list(slide_root.iter("{" + A_NS + "}normAutofit")))
            sp_autofit_count = len(list(slide_root.iter("{" + A_NS + "}spAutoFit")))

            # Resolve notes slide if present
            notes_part: Optional[str] = None
            notes_text = ""
            for rel_info in rels_map.values():
                if rel_info["type"] == REL_TYPE_NOTES:
                    cand = _resolve_zip_target(slide_part, rel_info["target"])
                    if cand in zf.namelist():
                        notes_part = cand
                        notes_text = _extract_notes_text(zf.read(cand))
                    break

            sp_tree = slide_root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
            shapes_list: List[Dict[str, Any]] = []
            if sp_tree is not None:
                for sh in _iter_shapes_in_tree(sp_tree):
                    shape_id, shape_name = _get_shape_id_and_name(sh)
                    local = sh.tag.split("}", 1)[-1]
                    if local == "sp":
                        tx_body = sh.find("{" + P_NS + "}txBody")
                        paragraphs: List[Dict[str, Any]] = []
                        full_lines: List[str] = []
                        if tx_body is not None:
                            for p_idx, p_el in enumerate(tx_body.findall("{" + A_NS + "}p")):
                                runs_list: List[Dict[str, Any]] = []
                                fields_list: List[Dict[str, Any]] = []
                                p_chunks: List[str] = []
                                r_idx = 0
                                for child in list(p_el):
                                    c_local = child.tag.split("}", 1)[-1]
                                    if c_local == "r":
                                        r_info = _extract_run_style(child, rels_map)
                                        r_info["r_idx"] = r_idx
                                        runs_list.append(r_info)
                                        p_chunks.append(r_info["text"])
                                        r_idx += 1
                                    elif c_local == "fld":
                                        t_el = child.find("{" + A_NS + "}t")
                                        fld_text = (
                                            t_el.text
                                            if (t_el is not None and t_el.text is not None)
                                            else ""
                                        )
                                        fields_list.append(
                                            {
                                                "id": child.attrib.get("id", ""),
                                                "type": child.attrib.get("type", ""),
                                                "text": fld_text,
                                            }
                                        )
                                        p_chunks.append(fld_text)
                                    elif c_local == "br":
                                        p_chunks.append("\n")
                                p_text = "".join(p_chunks)
                                full_lines.append(p_text)
                                paragraphs.append(
                                    {
                                        "p_idx": p_idx,
                                        "text": p_text,
                                        "runs": runs_list,
                                        "fields": fields_list,
                                    }
                                )
                        shapes_list.append(
                            {
                                "shape_id": shape_id,
                                "name": shape_name,
                                "kind": "text",
                                "text": "\n".join(full_lines),
                                "paragraphs": paragraphs,
                            }
                        )
                    elif local == "graphicFrame":
                        tbl_el = sh.find(".//{" + A_NS + "}tbl")
                        chart_ref_el = sh.find(".//{" + C_NS + "}chart")
                        if tbl_el is not None:
                            rows_data: List[List[str]] = []
                            for tr in tbl_el.findall("{" + A_NS + "}tr"):
                                row_cells: List[str] = []
                                for tc in tr.findall("{" + A_NS + "}tc"):
                                    tc_paras: List[str] = []
                                    tx_b = tc.find("{" + A_NS + "}txBody")
                                    if tx_b is not None:
                                        for p_el in tx_b.findall("{" + A_NS + "}p"):
                                            t_parts = [
                                                t.text
                                                for t in p_el.iter("{" + A_NS + "}t")
                                                if t.text is not None
                                            ]
                                            tc_paras.append("".join(t_parts))
                                    row_cells.append("\n".join(tc_paras))
                                rows_data.append(row_cells)
                            shapes_list.append(
                                {
                                    "shape_id": shape_id,
                                    "name": shape_name,
                                    "kind": "table",
                                    "rows": len(rows_data),
                                    "cols": len(rows_data[0]) if rows_data else 0,
                                    "cells": rows_data,
                                }
                            )
                        elif chart_ref_el is not None:
                            c_rid = chart_ref_el.attrib.get("{" + R_NS + "}id", "")
                            c_rel = rels_map.get(c_rid, {})
                            c_part = (
                                _resolve_zip_target(slide_part, c_rel["target"])
                                if c_rel.get("target")
                                else ""
                            )
                            chart_info: Optional[Dict[str, Any]] = None
                            if c_part and c_part in zf.namelist():
                                chart_info = inspect_chart_part(zf, c_part)
                                for fc in chart_info.get("formula_cells", []):
                                    all_formula_cells.append(
                                        {
                                            "slide_index": s_meta["slide_index"],
                                            "slide_part": slide_part,
                                            "shape_id": shape_id,
                                            "chart_part": c_part,
                                            "sheet": fc["sheet"],
                                            "cell": fc["cell"],
                                            "formula": fc["formula"],
                                            "cached_value": fc["cached_value"],
                                        }
                                    )
                            shapes_list.append(
                                {
                                    "shape_id": shape_id,
                                    "name": shape_name,
                                    "kind": "chart",
                                    "chart_rid": c_rid,
                                    "chart_part": c_part,
                                    "chart": chart_info,
                                }
                            )
                        else:
                            shapes_list.append(
                                {
                                    "shape_id": shape_id,
                                    "name": shape_name,
                                    "kind": "graphicFrame",
                                }
                            )
                    elif local == "pic":
                        blip = sh.find(".//{" + A_NS + "}blip")
                        embed_rid = blip.attrib.get("{" + R_NS + "}embed", "") if blip is not None else ""
                        img_rel = rels_map.get(embed_rid, {})
                        media_part = (
                            _resolve_zip_target(slide_part, img_rel["target"])
                            if img_rel.get("target")
                            else ""
                        )
                        sp_pr = sh.find("{" + P_NS + "}spPr")
                        xfrm = sp_pr.find("{" + A_NS + "}xfrm") if sp_pr is not None else None
                        off = xfrm.find("{" + A_NS + "}off") if xfrm is not None else None
                        ext_el = xfrm.find("{" + A_NS + "}ext") if xfrm is not None else None
                        box_emu = {
                            "x": int(off.attrib.get("x", "0")) if off is not None else 0,
                            "y": int(off.attrib.get("y", "0")) if off is not None else 0,
                            "cx": int(ext_el.attrib.get("cx", "0")) if ext_el is not None else 0,
                            "cy": int(ext_el.attrib.get("cy", "0")) if ext_el is not None else 0,
                        }
                        shapes_list.append(
                            {
                                "shape_id": shape_id,
                                "name": shape_name,
                                "kind": "picture",
                                "image_rid": embed_rid,
                                "media_part": media_part,
                                "box_emu": box_emu,
                            }
                        )
                    else:
                        shapes_list.append(
                            {
                                "shape_id": shape_id,
                                "name": shape_name,
                                "kind": local,
                            }
                        )

            slides_catalog.append(
                {
                    "slide_index": s_meta["slide_index"],
                    "slide_id": s_meta["slide_id"],
                    "rId": s_meta["rId"],
                    "slide_part": slide_part,
                    "sha256": hashes["slides"].get(slide_part, ""),
                    "has_notes": notes_part is not None,
                    "notes_part": notes_part,
                    "notes_text": notes_text,
                    "autofit": {
                        "normAutofit": norm_autofit_count,
                        "spAutoFit": sp_autofit_count,
                    },
                    "shapes": shapes_list,
                }
            )

    return {
        "source_path": str(pptx_path),
        "slide_count": len(slides_catalog),
        "slides": slides_catalog,
        "formula_cells": all_formula_cells,
        "baseline_hashes": {
            "slides": hashes["slides"],
            "slideMasters": hashes["slideMasters"],
            "slideLayouts": hashes["slideLayouts"],
            "themes": hashes["themes"],
        },
    }


def _replace_text_in_paragraph_runs(
    p_el: ET.Element,
    old_text: str,
    new_text: str,
    replace_all: bool = False,
    ea_font: Optional[str] = None,
    fallback_ea_font: str = DEFAULT_EA_FONT,
) -> int:
    """
    Replace old_text with new_text across contiguous <a:r> runs inside <a:p>.

    Preserves:
    - <a:fld> elements (including <a:fld type='slidenum'>) untouched as atomic barriers
    - <a:rPr> formatting (bold, italic, font, <a:ea>, size, color)
    - <a:hlinkClick> hyperlink runs (never silently dropped)
    """
    replacements = 0
    # Split children into contiguous segments of <a:r> separated by <a:fld>, <a:br>, etc.
    while True:
        segments: List[List[ET.Element]] = []
        current: List[ET.Element] = []
        for child in list(p_el):
            local = child.tag.split("}", 1)[-1]
            if local == "r":
                current.append(child)
            elif local in ("pPr", "endParaRPr"):
                continue
            else:
                if current:
                    segments.append(current)
                    current = []
        if current:
            segments.append(current)

        matched_this_pass = False
        for seg in segments:
            spans: List[Tuple[ET.Element, str, int, int]] = []
            cursor = 0
            for r_el in seg:
                t_el = r_el.find("{" + A_NS + "}t")
                txt = t_el.text if (t_el is not None and t_el.text is not None) else ""
                spans.append((r_el, txt, cursor, cursor + len(txt)))
                cursor += len(txt)
            seg_text = "".join(item[1] for item in spans)
            pos = seg_text.find(old_text)
            if pos < 0:
                continue

            match_start = pos
            match_end = pos + len(old_text)
            overlap_indices: List[int] = []
            for idx, (_, _, s_off, e_off) in enumerate(spans):
                if e_off > match_start and s_off < match_end:
                    overlap_indices.append(idx)
            if not overlap_indices:
                continue

            first_i = overlap_indices[0]
            last_i = overlap_indices[-1]
            first_r, first_txt, first_s, _ = spans[first_i]
            last_r, last_txt, last_s, _ = spans[last_i]
            prefix = first_txt[: max(0, match_start - first_s)]
            suffix = last_txt[max(0, match_end - last_s) :]

            inherited_ea: Optional[str] = None
            for oi in overlap_indices:
                cand_ea = _get_run_ea_typeface(spans[oi][0])
                if cand_ea:
                    inherited_ea = cand_ea
                    break
            eff_ea = ea_font or inherited_ea or fallback_ea_font

            if first_i == last_i:
                t_el = first_r.find("{" + A_NS + "}t")
                if t_el is None:
                    t_el = ET.SubElement(first_r, "{" + A_NS + "}t")
                updated_txt = prefix + new_text + suffix
                _set_text_preserve_space(t_el, updated_txt)
                _ensure_ea_font_on_run(first_r, updated_txt, ea_typeface=eff_ea, force=bool(ea_font))
            else:
                # Check if an overlapping non-first run has a hyperlink that would be lost
                hyperlink_carrier_i: Optional[int] = None
                if not _run_has_hyperlink(first_r):
                    for oi in overlap_indices[1:]:
                        cand_r = spans[oi][0]
                        if _run_has_hyperlink(cand_r):
                            # Would this run become empty if we put replacement into first_r?
                            if oi < last_i or not suffix:
                                hyperlink_carrier_i = oi
                                break

                if hyperlink_carrier_i is not None:
                    # Keep prefix on first_r (if non-empty), put new_text into hyperlink run!
                    carrier_r = spans[hyperlink_carrier_i][0]
                    if prefix:
                        ft = first_r.find("{" + A_NS + "}t")
                        if ft is None:
                            ft = ET.SubElement(first_r, "{" + A_NS + "}t")
                        _set_text_preserve_space(ft, prefix)
                        _ensure_ea_font_on_run(first_r, prefix, ea_typeface=eff_ea, force=False)
                    else:
                        p_el.remove(first_r)

                    ct = carrier_r.find("{" + A_NS + "}t")
                    if ct is None:
                        ct = ET.SubElement(carrier_r, "{" + A_NS + "}t")
                    carrier_txt = (new_text + suffix) if hyperlink_carrier_i == last_i else new_text
                    _set_text_preserve_space(ct, carrier_txt)
                    _ensure_ea_font_on_run(
                        carrier_r,
                        carrier_txt,
                        ea_typeface=eff_ea,
                        force=bool(ea_font or inherited_ea),
                    )

                    for oi in overlap_indices[1:]:
                        if oi == hyperlink_carrier_i:
                            continue
                        r_obj = spans[oi][0]
                        if oi == last_i and suffix:
                            lt = r_obj.find("{" + A_NS + "}t")
                            if lt is None:
                                lt = ET.SubElement(r_obj, "{" + A_NS + "}t")
                            _set_text_preserve_space(lt, suffix)
                        else:
                            if r_obj in list(p_el):
                                p_el.remove(r_obj)
                else:
                    # Standard cross-run replacement: anchor replacement text on first_r
                    ft = first_r.find("{" + A_NS + "}t")
                    if ft is None:
                        ft = ET.SubElement(first_r, "{" + A_NS + "}t")
                    updated_first = prefix + new_text
                    _set_text_preserve_space(ft, updated_first)
                    _ensure_ea_font_on_run(
                        first_r,
                        updated_first,
                        ea_typeface=eff_ea,
                        force=bool(ea_font or inherited_ea),
                    )

                    for oi in overlap_indices[1:-1]:
                        mid_r = spans[oi][0]
                        if mid_r in list(p_el):
                            p_el.remove(mid_r)

                    if suffix:
                        lt = last_r.find("{" + A_NS + "}t")
                        if lt is None:
                            lt = ET.SubElement(last_r, "{" + A_NS + "}t")
                        _set_text_preserve_space(lt, suffix)
                    else:
                        if last_r in list(p_el):
                            p_el.remove(last_r)

            replacements += 1
            matched_this_pass = True
            break

        if not matched_this_pass or not replace_all:
            break
    return replacements


def strip_autofit_on_slide_bytes(slide_bytes: bytes) -> Tuple[bytes, int]:
    """Strip <a:normAutofit> and <a:spAutoFit> from a modified/added slide XML."""
    ns_map = extract_ns_map(slide_bytes)
    ns_map.setdefault("p", P_NS)
    ns_map.setdefault("a", A_NS)
    ns_map.setdefault("r", R_NS)
    root = ET.fromstring(slide_bytes)
    removed = 0
    for body_pr in root.iter("{" + A_NS + "}bodyPr"):
        children = list(body_pr)
        stripped_here = False
        insert_pos: Optional[int] = None
        for idx, ch in enumerate(children):
            local = ch.tag.split("}", 1)[-1]
            if local in ("normAutofit", "spAutoFit"):
                if insert_pos is None:
                    insert_pos = idx
                body_pr.remove(ch)
                removed += 1
                stripped_here = True
        if stripped_here:
            if body_pr.find("{" + A_NS + "}noAutofit") is None:
                no_af = ET.Element("{" + A_NS + "}noAutofit")
                if insert_pos is not None and insert_pos <= len(body_pr):
                    body_pr.insert(insert_pos, no_af)
                else:
                    body_pr.append(no_af)
    if removed == 0:
        return slide_bytes, 0
    return serialize_xml_bytes(root, ns_map), removed


class PptxPackage:
    """In-memory OOXML PPTX archive preserving untouched ZIP members bit-for-bit."""

    def __init__(self, source_path: Path) -> None:
        self.source_path = source_path
        self.ordered_names: List[str] = []
        self.raw_parts: Dict[str, bytes] = {}
        self.zip_infos: Dict[str, zipfile.ZipInfo] = {}
        self.modified_slide_parts: Set[str] = set()
        self.added_slide_parts: Set[str] = set()
        self.deleted_slide_parts: Set[str] = set()
        with zipfile.ZipFile(str(source_path), "r") as zf:
            for info in zf.infolist():
                self.ordered_names.append(info.filename)
                self.raw_parts[info.filename] = zf.read(info.filename)
                self.zip_infos[info.filename] = info
        self.ever_seen_parts: Set[str] = set(self.raw_parts.keys())

    def _set_part(self, part_name: str, data: bytes) -> None:
        if part_name not in self.raw_parts:
            self.ordered_names.append(part_name)
        self.raw_parts[part_name] = data
        self.ever_seen_parts.add(part_name)

    def _delete_part(self, part_name: str) -> None:
        if part_name in self.raw_parts:
            del self.raw_parts[part_name]
        if part_name in self.ordered_names:
            self.ordered_names.remove(part_name)

    def to_bytes(self) -> bytes:
        """Serialize the package to PPTX ZIP bytes keeping untouched parts verbatim."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out_zf:
            for name in self.ordered_names:
                if name not in self.raw_parts:
                    continue
                orig_info = self.zip_infos.get(name)
                if orig_info is not None:
                    zinfo = zipfile.ZipInfo(filename=name, date_time=orig_info.date_time)
                    zinfo.compress_type = orig_info.compress_type
                    zinfo.external_attr = orig_info.external_attr
                else:
                    zinfo = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
                    zinfo.compress_type = zipfile.ZIP_DEFLATED
                out_zf.writestr(zinfo, self.raw_parts[name])
        return buf.getvalue()

    def save(self, target_path: Path) -> None:
        """Atomically write the PPTX package to target_path."""
        atomic_write_bytes(target_path, self.to_bytes())

    def get_ordered_slides(self) -> List[Dict[str, Any]]:
        """Return current ordered slide list from in-memory presentation.xml."""
        pres_root = ET.fromstring(self.raw_parts["ppt/presentation.xml"])
        pres_rels = _parse_rels_bytes(self.raw_parts.get("ppt/_rels/presentation.xml.rels"))
        sld_id_lst = pres_root.find("{" + P_NS + "}sldIdLst")
        ordered: List[Dict[str, Any]] = []
        if sld_id_lst is not None:
            for idx, el in enumerate(sld_id_lst.findall("{" + P_NS + "}sldId"), start=1):
                rid = el.attrib.get("{" + R_NS + "}id", "")
                rel = pres_rels.get(rid, {})
                target = rel.get("target", "")
                part = _resolve_zip_target("ppt/presentation.xml", target) if target else ""
                ordered.append(
                    {
                        "slide_index": idx,
                        "slide_id": el.attrib.get("id", ""),
                        "rId": rid,
                        "slide_part": part,
                    }
                )
        return ordered

    def resolve_slide_part(self, op: Dict[str, Any]) -> str:
        """Resolve an operation's slide_part or 1-based slide_index to a slide XML member path."""
        if op.get("slide_part"):
            sp = str(op["slide_part"]).lstrip("/")
            if sp not in self.raw_parts:
                raise OoxmlEditError("Slide part not found: " + sp)
            return sp
        if "slide_index" not in op:
            raise OoxmlEditError("Operation missing 'slide_index' or 'slide_part'.")
        idx = int(op["slide_index"])
        ordered = self.get_ordered_slides()
        if idx < 1 or idx > len(ordered):
            raise OoxmlEditError(
                "slide_index " + str(idx) + " out of range (1.." + str(len(ordered)) + ")"
            )
        return ordered[idx - 1]["slide_part"]

    def _ensure_content_type_default(self, extension: str, content_type: str) -> None:
        ext_clean = extension.lower().lstrip(".")
        ct_bytes = self.raw_parts["[Content_Types].xml"]
        ct_ns = extract_ns_map(ct_bytes)
        ct_root = ET.fromstring(ct_bytes)
        for df in ct_root.findall("{" + CT_NS + "}Default"):
            if df.attrib.get("Extension", "").lower() == ext_clean:
                return
        ET.SubElement(
            ct_root,
            "{" + CT_NS + "}Default",
            {"Extension": ext_clean, "ContentType": content_type},
        )
        self._set_part("[Content_Types].xml", serialize_xml_bytes(ct_root, ct_ns, default_ns=CT_NS))

    def _add_content_type_override(self, part_name: str, content_type: str) -> None:
        ct_bytes = self.raw_parts["[Content_Types].xml"]
        ct_ns = extract_ns_map(ct_bytes)
        ct_root = ET.fromstring(ct_bytes)
        norm_part = "/" + part_name.lstrip("/")
        for ov in ct_root.findall("{" + CT_NS + "}Override"):
            if ov.attrib.get("PartName") == norm_part:
                return
        ET.SubElement(
            ct_root,
            "{" + CT_NS + "}Override",
            {"PartName": norm_part, "ContentType": content_type},
        )
        self._set_part("[Content_Types].xml", serialize_xml_bytes(ct_root, ct_ns, default_ns=CT_NS))

    def _remove_content_type_override(self, part_name: str) -> None:
        ct_bytes = self.raw_parts["[Content_Types].xml"]
        ct_ns = extract_ns_map(ct_bytes)
        ct_root = ET.fromstring(ct_bytes)
        norm_part = "/" + part_name.lstrip("/")
        removed = False
        for ov in list(ct_root.findall("{" + CT_NS + "}Override")):
            if ov.attrib.get("PartName") == norm_part:
                ct_root.remove(ov)
                removed = True
        if removed:
            self._set_part(
                "[Content_Types].xml", serialize_xml_bytes(ct_root, ct_ns, default_ns=CT_NS)
            )

    def _add_relationship(self, rels_part: str, rel_type: str, target: str) -> str:
        existing = self.raw_parts.get(rels_part)
        if existing is not None:
            ns_map = extract_ns_map(existing)
            root = ET.fromstring(existing)
        else:
            ns_map = {}
            root = ET.Element("{" + REL_NS + "}Relationships")
        rels_map = _parse_rels_bytes(existing)
        new_rid = _next_rid(rels_map)
        ET.SubElement(
            root,
            "{" + REL_NS + "}Relationship",
            {"Id": new_rid, "Type": rel_type, "Target": target},
        )
        self._set_part(rels_part, serialize_xml_bytes(root, ns_map, default_ns=REL_NS))
        return new_rid

    def _remove_relationship_by_id(self, rels_part: str, rid: str) -> None:
        existing = self.raw_parts.get(rels_part)
        if existing is None:
            return
        ns_map = extract_ns_map(existing)
        root = ET.fromstring(existing)
        for rel in list(root.findall("{" + REL_NS + "}Relationship")):
            if rel.attrib.get("Id") == rid:
                root.remove(rel)
        self._set_part(rels_part, serialize_xml_bytes(root, ns_map, default_ns=REL_NS))

    def apply_replace_text(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Apply an in-place cross-run text replacement on a text shape."""
        slide_part = self.resolve_slide_part(op)
        shape_id = str(op["shape_id"])
        old_text = normalize_value_str(op["old_text"])
        new_text = normalize_value_str(op["new_text"])
        p_filter = op.get("paragraph_index")
        replace_all = str(op.get("occurrence", "first")).lower() == "all"

        slide_bytes = self.raw_parts[slide_part]
        ns_map = extract_ns_map(slide_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        root = ET.fromstring(slide_bytes)
        sp_tree = root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
        if sp_tree is None:
            raise OoxmlEditError("Missing <p:spTree> on " + slide_part)

        target_sp: Optional[ET.Element] = None
        for sh in _iter_shapes_in_tree(sp_tree):
            sid, _ = _get_shape_id_and_name(sh)
            if sid == shape_id and sh.tag.endswith("}sp"):
                target_sp = sh
                break
        if target_sp is None:
            raise OoxmlEditError("Text shape_id=" + shape_id + " not found on " + slide_part)

        tx_body = target_sp.find("{" + P_NS + "}txBody")
        if tx_body is None:
            raise OoxmlEditError("Text shape_id=" + shape_id + " has no <p:txBody>")

        explicit_ea = str(op.get("ea_font", "")).strip() or None
        fallback_ea = _find_preferred_ea_font(target_sp, _find_preferred_ea_font(root, DEFAULT_EA_FONT))
        total_replaced = 0
        for p_idx, p_el in enumerate(tx_body.findall("{" + A_NS + "}p")):
            if p_filter is not None and int(p_filter) != p_idx:
                continue
            count = _replace_text_in_paragraph_runs(
                p_el,
                old_text,
                new_text,
                replace_all=replace_all,
                ea_font=explicit_ea,
                fallback_ea_font=fallback_ea,
            )
            total_replaced += count
            if total_replaced > 0 and not replace_all:
                break

        if total_replaced == 0:
            raise OoxmlEditError(
                "Target text '"
                + old_text
                + "' not found in shape_id="
                + shape_id
                + " on "
                + slide_part
            )

        self._set_part(slide_part, serialize_xml_bytes(root, ns_map))
        self.modified_slide_parts.add(slide_part)
        return {
            "op": "replace_text",
            "slide_part": slide_part,
            "shape_id": shape_id,
            "old_text": old_text,
            "new_text": new_text,
            "replacements": total_replaced,
        }

    def apply_update_table_cell(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Update a single table cell in-place preserving cell, paragraph, and run styling."""
        slide_part = self.resolve_slide_part(op)
        shape_id = str(op["shape_id"])
        row_idx = int(op["row"])
        col_idx = int(op["col"])
        raw_new = op["new_text"] if "new_text" in op else op.get("new_value")
        if raw_new is None:
            raise OoxmlEditError("update_table_cell missing 'new_text' or 'new_value'.")
        new_text = normalize_value_str(raw_new)
        expected_old = op.get("expected_old")

        slide_bytes = self.raw_parts[slide_part]
        ns_map = extract_ns_map(slide_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        root = ET.fromstring(slide_bytes)
        sp_tree = root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
        if sp_tree is None:
            raise OoxmlEditError("Missing <p:spTree> on " + slide_part)

        target_tbl: Optional[ET.Element] = None
        for sh in _iter_shapes_in_tree(sp_tree):
            sid, _ = _get_shape_id_and_name(sh)
            if sid == shape_id:
                tbl = sh.find(".//{" + A_NS + "}tbl")
                if tbl is not None:
                    target_tbl = tbl
                    break
        if target_tbl is None:
            raise OoxmlEditError("Table shape_id=" + shape_id + " not found on " + slide_part)

        rows = target_tbl.findall("{" + A_NS + "}tr")
        if row_idx < 0 or row_idx >= len(rows):
            raise OoxmlEditError("Table row " + str(row_idx) + " out of range.")
        cells = rows[row_idx].findall("{" + A_NS + "}tc")
        if col_idx < 0 or col_idx >= len(cells):
            raise OoxmlEditError("Table col " + str(col_idx) + " out of range.")

        tc = cells[col_idx]
        tx_body = tc.find("{" + A_NS + "}txBody")
        if tx_body is None:
            tx_body = ET.SubElement(tc, "{" + A_NS + "}txBody")
            ET.SubElement(tx_body, "{" + A_NS + "}bodyPr")
            ET.SubElement(tx_body, "{" + A_NS + "}lstStyle")

        paras = tx_body.findall("{" + A_NS + "}p")
        old_text = "\n".join(
            "".join(t.text for t in p.iter("{" + A_NS + "}t") if t.text is not None)
            for p in paras
        )
        if expected_old is not None and not values_match(old_text, expected_old):
            raise OoxmlEditError(
                "Table cell ("
                + str(row_idx)
                + ","
                + str(col_idx)
                + ") expected_old mismatch: expected '"
                + normalize_value_str(expected_old)
                + "', found '"
                + old_text
                + "'"
            )

        if not paras:
            first_p = ET.SubElement(tx_body, "{" + A_NS + "}p")
        else:
            first_p = paras[0]
            for extra_p in paras[1:]:
                tx_body.remove(extra_p)

        explicit_ea = str(op.get("ea_font", "")).strip() or None
        fallback_ea = _find_preferred_ea_font(tc, _find_preferred_ea_font(target_tbl, DEFAULT_EA_FONT))
        runs = first_p.findall("{" + A_NS + "}r")
        if runs:
            first_r = runs[0]
            inherited_ea = None
            for r_cand in runs:
                ea_val = _get_run_ea_typeface(r_cand)
                if ea_val:
                    inherited_ea = ea_val
                    break
            t_el = first_r.find("{" + A_NS + "}t")
            if t_el is None:
                t_el = ET.SubElement(first_r, "{" + A_NS + "}t")
            _set_text_preserve_space(t_el, new_text)
            _ensure_ea_font_on_run(
                first_r,
                new_text,
                ea_typeface=explicit_ea or inherited_ea or fallback_ea,
                force=bool(explicit_ea or inherited_ea),
            )
            for extra_r in runs[1:]:
                first_p.remove(extra_r)
        else:
            new_r = ET.Element("{" + A_NS + "}r")
            end_rpr = first_p.find("{" + A_NS + "}endParaRPr")
            if end_rpr is not None:
                rpr = ET.SubElement(new_r, "{" + A_NS + "}rPr", dict(end_rpr.attrib))
                for ch in list(end_rpr):
                    rpr.append(ET.fromstring(ET.tostring(ch, encoding="utf-8")))
                insert_idx = list(first_p).index(end_rpr)
                first_p.insert(insert_idx, new_r)
            else:
                first_p.append(new_r)
            t_el = ET.SubElement(new_r, "{" + A_NS + "}t")
            _set_text_preserve_space(t_el, new_text)
            _ensure_ea_font_on_run(
                new_r,
                new_text,
                ea_typeface=explicit_ea or fallback_ea,
                force=bool(explicit_ea),
            )

        self._set_part(slide_part, serialize_xml_bytes(root, ns_map))
        self.modified_slide_parts.add(slide_part)
        return {
            "op": "update_table_cell",
            "slide_part": slide_part,
            "shape_id": shape_id,
            "row": row_idx,
            "col": col_idx,
            "old_text": old_text,
            "new_text": new_text,
        }

    def apply_chart_edits_for_shape(
        self, slide_part: str, shape_id: str, edits: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Apply all chart + embedded .xlsx edits for a single (slide_part, shape_id) in lockstep."""
        slide_bytes = self.raw_parts[slide_part]
        slide_root = ET.fromstring(slide_bytes)
        sp_tree = slide_root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
        if sp_tree is None:
            raise OoxmlEditError("Missing <p:spTree> on " + slide_part)

        chart_rid: Optional[str] = None
        for sh in _iter_shapes_in_tree(sp_tree):
            sid, _ = _get_shape_id_and_name(sh)
            if sid == str(shape_id):
                c_el = sh.find(".//{" + C_NS + "}chart")
                if c_el is not None:
                    chart_rid = c_el.attrib.get("{" + R_NS + "}id")
                    break
        if not chart_rid:
            raise OoxmlEditError(
                "Chart shape_id=" + str(shape_id) + " not found on " + slide_part
            )

        rels_part = _rels_path_for(slide_part)
        rels_map = _parse_rels_bytes(self.raw_parts.get(rels_part))
        rel_info = rels_map.get(chart_rid)
        if not rel_info:
            raise OoxmlEditError(
                "Chart relationship " + chart_rid + " missing in " + rels_part
            )
        chart_part = _resolve_zip_target(slide_part, rel_info["target"])
        if chart_part not in self.raw_parts:
            raise OoxmlEditError("Chart XML part missing: " + chart_part)

        # Resolve embedded .xlsx part using an in-memory zipfile view
        with zipfile.ZipFile(io.BytesIO(self.to_bytes()), "r") as zf:
            xlsx_part = find_chart_embedded_xlsx_part(zf, chart_part)

        xlsx_bytes = self.raw_parts[xlsx_part] if (xlsx_part and xlsx_part in self.raw_parts) else None
        result = apply_chart_edits_batch(
            chart_xml_bytes=self.raw_parts[chart_part],
            xlsx_bytes=xlsx_bytes,
            edits=edits,
        )

        self._set_part(chart_part, result["chart_xml_bytes"])
        if xlsx_part and result["xlsx_bytes"] is not None:
            self._set_part(xlsx_part, result["xlsx_bytes"])

        # Chart edits modify chart XML + embedded xlsx, while slide_part itself is marked modified
        # only if caller explicitly touches slide text; wait: let's mark slide_part modified?
        # Wait: chart XML lives in ppt/charts/chartN.xml, NOT ppt/slides/slideM.xml!
        # Leaving slideM.xml untouched unless slideM.xml itself is edited keeps even stronger zero-drift!
        return {
            "op": "update_chart_batch",
            "slide_part": slide_part,
            "shape_id": str(shape_id),
            "chart_part": chart_part,
            "embedded_xlsx_part": xlsx_part,
            "applied": result["applied"],
            "final_expected_cells": result["final_expected_cells"],
            "formula_cells_preserved": result["formula_cells_preserved"],
        }

    def apply_update_notes(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Update existing notesSlide or safely synthesize a valid new notesSlide if missing."""
        slide_part = self.resolve_slide_part(op)
        new_text = normalize_value_str(op.get("text", op.get("new_text", "")))
        mode = str(op.get("mode", "replace")).lower()

        rels_part = _rels_path_for(slide_part)
        rels_map = _parse_rels_bytes(self.raw_parts.get(rels_part))
        notes_part: Optional[str] = None
        for rel_info in rels_map.values():
            if rel_info["type"] == REL_TYPE_NOTES:
                cand = _resolve_zip_target(slide_part, rel_info["target"])
                if cand in self.raw_parts:
                    notes_part = cand
                break

        created = False
        if notes_part is None:
            created = True
            notes_n, notes_part = _next_numbered_part(
                set(self.raw_parts.keys()) | self.ever_seen_parts,
                "ppt/notesSlides/notesSlide",
                ".xml",
            )
            notes_basename = posixpath.basename(notes_part)
            slide_basename = posixpath.basename(slide_part)
            notes_ea_font = str(op.get("ea_font", "")).strip() or DEFAULT_EA_FONT
            notes_xml = self._build_notes_slide_xml(new_text, notes_n, ea_font=notes_ea_font)
            self._set_part(notes_part, notes_xml)

            notes_rels_part = _rels_path_for(notes_part)
            rels_root = ET.Element("{" + REL_NS + "}Relationships")
            ET.SubElement(
                rels_root,
                "{" + REL_NS + "}Relationship",
                {
                    "Id": "rId1",
                    "Type": REL_TYPE_SLIDE,
                    "Target": "../slides/" + slide_basename,
                },
            )
            # Link notesMaster if present in the deck
            notes_masters = sorted(
                n for n in self.raw_parts.keys()
                if re.match(r"^ppt/notesMasters/notesMaster[0-9]+\.xml$", n)
            )
            if notes_masters:
                ET.SubElement(
                    rels_root,
                    "{" + REL_NS + "}Relationship",
                    {
                        "Id": "rId2",
                        "Type": REL_TYPE_NOTES_MASTER,
                        "Target": "../notesMasters/" + posixpath.basename(notes_masters[0]),
                    },
                )
            self._set_part(
                notes_rels_part, serialize_xml_bytes(rels_root, {}, default_ns=REL_NS)
            )
            self._add_relationship(
                rels_part, REL_TYPE_NOTES, "../notesSlides/" + notes_basename
            )
            self._add_content_type_override(notes_part, CT_NOTES_SLIDE)
            final_text = new_text
        else:
            old_bytes = self.raw_parts[notes_part]
            ns_map = extract_ns_map(old_bytes)
            ns_map.setdefault("p", P_NS)
            ns_map.setdefault("a", A_NS)
            ns_map.setdefault("r", R_NS)
            root = ET.fromstring(old_bytes)
            sp_tree = root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
            if sp_tree is None:
                raise OoxmlEditError("Malformed notesSlide missing spTree: " + notes_part)

            body_sp: Optional[ET.Element] = None
            for sp in sp_tree.findall("{" + P_NS + "}sp"):
                nv = sp.find("{" + P_NS + "}nvSpPr/{" + P_NS + "}nvPr")
                ph = nv.find("{" + P_NS + "}ph") if nv is not None else None
                if ph is not None and ph.attrib.get("type") == "body":
                    body_sp = sp
                    break
            if body_sp is None:
                sps = sp_tree.findall("{" + P_NS + "}sp")
                if not sps:
                    raise OoxmlEditError("No text shape found in notesSlide: " + notes_part)
                body_sp = sps[-1]

            tx_body = body_sp.find("{" + P_NS + "}txBody")
            if tx_body is None:
                tx_body = ET.SubElement(body_sp, "{" + P_NS + "}txBody")
                ET.SubElement(tx_body, "{" + A_NS + "}bodyPr")
                ET.SubElement(tx_body, "{" + A_NS + "}lstStyle")

            existing_text = _extract_notes_text(old_bytes)
            existing_ea = str(op.get("ea_font", "")).strip() or _find_preferred_ea_font(tx_body, DEFAULT_EA_FONT)
            final_text = (existing_text + "\n" + new_text).strip() if (mode == "append" and existing_text) else new_text
            for old_p in list(tx_body.findall("{" + A_NS + "}p")):
                tx_body.remove(old_p)
            for line in final_text.split("\n"):
                p_el = ET.SubElement(tx_body, "{" + A_NS + "}p")
                r_el = ET.SubElement(p_el, "{" + A_NS + "}r")
                rpr_el = ET.SubElement(
                    r_el,
                    "{" + A_NS + "}rPr",
                    {"lang": "zh-CN" if _contains_cjk(line) else "en-US", "dirty": "0"},
                )
                _ensure_ea_font_on_rpr(rpr_el, existing_ea)
                t_el = ET.SubElement(r_el, "{" + A_NS + "}t")
                _set_text_preserve_space(t_el, line)
            self._set_part(notes_part, serialize_xml_bytes(root, ns_map))

        return {
            "op": "update_notes",
            "slide_part": slide_part,
            "notes_part": notes_part,
            "created_notes_slide": created,
            "text": final_text,
        }

    def _build_notes_slide_xml(
        self, notes_text: str, notes_num: int, ea_font: str = DEFAULT_EA_FONT
    ) -> bytes:
        """Synthesize a clean, standards-compliant PresentationML notesSlide XML document."""
        root = ET.Element("{" + P_NS + "}notes")
        c_sld = ET.SubElement(root, "{" + P_NS + "}cSld")
        sp_tree = ET.SubElement(c_sld, "{" + P_NS + "}spTree")
        nv_grp = ET.SubElement(sp_tree, "{" + P_NS + "}nvGrpSpPr")
        ET.SubElement(nv_grp, "{" + P_NS + "}cNvPr", {"id": "1", "name": ""})
        ET.SubElement(nv_grp, "{" + P_NS + "}cNvGrpSpPr")
        ET.SubElement(nv_grp, "{" + P_NS + "}nvPr")
        grp_sp_pr = ET.SubElement(sp_tree, "{" + P_NS + "}grpSpPr")
        xfrm = ET.SubElement(grp_sp_pr, "{" + A_NS + "}xfrm")
        ET.SubElement(xfrm, "{" + A_NS + "}off", {"x": "0", "y": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}ext", {"cx": "0", "cy": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}chOff", {"x": "0", "y": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}chExt", {"cx": "0", "cy": "0"})

        # Slide image placeholder
        sp_img = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_img = ET.SubElement(sp_img, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_img, "{" + P_NS + "}cNvPr", {"id": "2", "name": "Slide Image Placeholder 1"})
        cnv_img = ET.SubElement(nv_img, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(cnv_img, "{" + A_NS + "}spLocks", {"noGrp": "1", "noRot": "1", "noChangeAspect": "1"})
        nvpr_img = ET.SubElement(nv_img, "{" + P_NS + "}nvPr")
        ET.SubElement(nvpr_img, "{" + P_NS + "}ph", {"type": "sldImg"})
        ET.SubElement(sp_img, "{" + P_NS + "}spPr")

        # Notes body placeholder
        sp_body = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_body = ET.SubElement(sp_body, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_body, "{" + P_NS + "}cNvPr", {"id": "3", "name": "Notes Placeholder 2"})
        cnv_body = ET.SubElement(nv_body, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(cnv_body, "{" + A_NS + "}spLocks", {"noGrp": "1"})
        nvpr_body = ET.SubElement(nv_body, "{" + P_NS + "}nvPr")
        ET.SubElement(nvpr_body, "{" + P_NS + "}ph", {"type": "body", "idx": "1"})
        ET.SubElement(sp_body, "{" + P_NS + "}spPr")
        tx_body = ET.SubElement(sp_body, "{" + P_NS + "}txBody")
        body_pr = ET.SubElement(tx_body, "{" + A_NS + "}bodyPr")
        ET.SubElement(body_pr, "{" + A_NS + "}noAutofit")
        ET.SubElement(tx_body, "{" + A_NS + "}lstStyle")
        for line in notes_text.split("\n"):
            p_el = ET.SubElement(tx_body, "{" + A_NS + "}p")
            r_el = ET.SubElement(p_el, "{" + A_NS + "}r")
            rpr_el = ET.SubElement(
                r_el,
                "{" + A_NS + "}rPr",
                {"lang": "zh-CN" if _contains_cjk(line) else "en-US", "dirty": "0"},
            )
            _ensure_ea_font_on_rpr(rpr_el, ea_font)
            t_el = ET.SubElement(r_el, "{" + A_NS + "}t")
            _set_text_preserve_space(t_el, line)

        # Slide number placeholder
        sp_num = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_num = ET.SubElement(sp_num, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_num, "{" + P_NS + "}cNvPr", {"id": "4", "name": "Slide Number Placeholder 3"})
        cnv_num = ET.SubElement(nv_num, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(cnv_num, "{" + A_NS + "}spLocks", {"noGrp": "1"})
        nvpr_num = ET.SubElement(nv_num, "{" + P_NS + "}nvPr")
        ET.SubElement(nvpr_num, "{" + P_NS + "}ph", {"type": "sldNum", "sz": "quarter", "idx": "5"})
        ET.SubElement(sp_num, "{" + P_NS + "}spPr")
        tx_num = ET.SubElement(sp_num, "{" + P_NS + "}txBody")
        ET.SubElement(tx_num, "{" + A_NS + "}bodyPr")
        ET.SubElement(tx_num, "{" + A_NS + "}lstStyle")
        p_num = ET.SubElement(tx_num, "{" + A_NS + "}p")
        fld = ET.SubElement(
            p_num,
            "{" + A_NS + "}fld",
            {"id": "{10000000-0000-0000-0000-000000000" + str(notes_num).zfill(3) + "}", "type": "slidenum"},
        )
        ET.SubElement(fld, "{" + A_NS + "}rPr", {"lang": "en-US"})
        t_num = ET.SubElement(fld, "{" + A_NS + "}t")
        t_num.text = str(notes_num)

        clr_map = ET.SubElement(root, "{" + P_NS + "}clrMapOvr")
        ET.SubElement(clr_map, "{" + A_NS + "}masterClrMapping")
        return serialize_xml_bytes(root, {"p": P_NS, "a": A_NS, "r": R_NS})

    def apply_reorder_slides(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Reorder <p:sldId> entries in ppt/presentation.xml without touching any slide XML."""
        new_order = [int(x) for x in op["new_order"]]
        pres_bytes = self.raw_parts["ppt/presentation.xml"]
        ns_map = extract_ns_map(pres_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        pres_root = ET.fromstring(pres_bytes)
        sld_id_lst = pres_root.find("{" + P_NS + "}sldIdLst")
        if sld_id_lst is None:
            raise OoxmlEditError("ppt/presentation.xml missing <p:sldIdLst>.")

        current_nodes = list(sld_id_lst.findall("{" + P_NS + "}sldId"))
        n = len(current_nodes)
        if sorted(new_order) != list(range(1, n + 1)):
            raise OoxmlEditError(
                "reorder_slides 'new_order' must be a permutation of 1.."
                + str(n)
                + ", got "
                + str(new_order)
            )

        reordered_nodes = [current_nodes[i - 1] for i in new_order]
        for node in current_nodes:
            sld_id_lst.remove(node)
        for node in reordered_nodes:
            sld_id_lst.append(node)

        self._set_part("ppt/presentation.xml", serialize_xml_bytes(pres_root, ns_map))
        return {
            "op": "reorder_slides",
            "new_order": new_order,
            "slide_count": n,
        }

    def apply_delete_slide(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Delete a slide cleanly from presentation.xml, rels, and content types."""
        slide_part = self.resolve_slide_part(op)
        ordered = self.get_ordered_slides()
        target_meta = None
        for item in ordered:
            if item["slide_part"] == slide_part:
                target_meta = item
                break
        if target_meta is None:
            raise OoxmlEditError("Slide not registered in presentation.xml: " + slide_part)

        # Remove <p:sldId> from ppt/presentation.xml
        pres_bytes = self.raw_parts["ppt/presentation.xml"]
        ns_map = extract_ns_map(pres_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        pres_root = ET.fromstring(pres_bytes)
        sld_id_lst = pres_root.find("{" + P_NS + "}sldIdLst")
        if sld_id_lst is not None:
            for el in list(sld_id_lst.findall("{" + P_NS + "}sldId")):
                if el.attrib.get("{" + R_NS + "}id") == target_meta["rId"]:
                    sld_id_lst.remove(el)
                    break
        self._set_part("ppt/presentation.xml", serialize_xml_bytes(pres_root, ns_map))
        self._remove_relationship_by_id("ppt/_rels/presentation.xml.rels", target_meta["rId"])

        # Check exclusive notesSlide to avoid dangling references
        slide_rels_part = _rels_path_for(slide_part)
        slide_rels = _parse_rels_bytes(self.raw_parts.get(slide_rels_part))
        for rel_info in slide_rels.values():
            if rel_info["type"] == REL_TYPE_NOTES:
                notes_cand = _resolve_zip_target(slide_part, rel_info["target"])
                if notes_cand in self.raw_parts:
                    self._delete_part(notes_cand)
                    self._delete_part(_rels_path_for(notes_cand))
                    self._remove_content_type_override(notes_cand)

        self._delete_part(slide_part)
        self._delete_part(slide_rels_part)
        self._remove_content_type_override(slide_part)
        self.deleted_slide_parts.add(slide_part)
        return {
            "op": "delete_slide",
            "deleted_slide_part": slide_part,
            "remaining_slide_count": len(self.get_ordered_slides()),
        }

    def apply_add_slide(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Add a new slide using an existing slideLayout with noAutofit and optional notes."""
        title_text = normalize_value_str(op.get("title", "Deep-Sea Observation Update"))
        body_raw = op.get("body", "")
        if isinstance(body_raw, list):
            body_lines = [normalize_value_str(x) for x in body_raw]
        else:
            body_lines = normalize_value_str(body_raw).split("\n") if body_raw else []
        insert_at = op.get("insert_at")
        notes_text = op.get("notes")

        # Choose an existing slideLayout from the deck
        layout_part = op.get("layout_part")
        if not layout_part:
            layouts = sorted(
                n for n in self.raw_parts.keys()
                if re.match(r"^ppt/slideLayouts/slideLayout[0-9]+\.xml$", n)
            )
            if not layouts:
                raise OoxmlEditError("No slideLayout part found in presentation.")
            layout_part = layouts[0]

        slide_n, new_slide_part = _next_numbered_part(
            set(self.raw_parts.keys()) | self.ever_seen_parts,
            "ppt/slides/slide",
            ".xml",
        )
        slide_ea_font = str(op.get("ea_font", "")).strip() or DEFAULT_EA_FONT
        slide_xml = self._build_new_slide_xml(
            title_text, body_lines, slide_n, ea_font=slide_ea_font
        )
        self._set_part(new_slide_part, slide_xml)

        # Create slide .rels pointing to layout
        rels_root = ET.Element("{" + REL_NS + "}Relationships")
        ET.SubElement(
            rels_root,
            "{" + REL_NS + "}Relationship",
            {
                "Id": "rId1",
                "Type": REL_TYPE_SLIDE_LAYOUT,
                "Target": "../slideLayouts/" + posixpath.basename(layout_part),
            },
        )
        self._set_part(
            _rels_path_for(new_slide_part),
            serialize_xml_bytes(rels_root, {}, default_ns=REL_NS),
        )
        self._add_content_type_override(new_slide_part, CT_SLIDE)

        # Register in presentation.xml.rels & presentation.xml
        new_rid = self._add_relationship(
            "ppt/_rels/presentation.xml.rels",
            REL_TYPE_SLIDE,
            "slides/" + posixpath.basename(new_slide_part),
        )
        pres_bytes = self.raw_parts["ppt/presentation.xml"]
        ns_map = extract_ns_map(pres_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        pres_root = ET.fromstring(pres_bytes)
        sld_id_lst = pres_root.find("{" + P_NS + "}sldIdLst")
        if sld_id_lst is None:
            sld_id_lst = ET.SubElement(pres_root, "{" + P_NS + "}sldIdLst")

        max_sid = 255
        for el in sld_id_lst.findall("{" + P_NS + "}sldId"):
            try:
                val = int(el.attrib.get("id", "0"))
                if val > max_sid:
                    max_sid = val
            except ValueError:
                pass
        new_sld_el = ET.Element(
            "{" + P_NS + "}sldId",
            {"id": str(max_sid + 1), "{" + R_NS + "}id": new_rid},
        )
        if insert_at is not None:
            pos = max(0, min(int(insert_at) - 1, len(sld_id_lst)))
            sld_id_lst.insert(pos, new_sld_el)
        else:
            sld_id_lst.append(new_sld_el)
        self._set_part("ppt/presentation.xml", serialize_xml_bytes(pres_root, ns_map))
        self.added_slide_parts.add(new_slide_part)

        notes_part = None
        if notes_text is not None and str(notes_text).strip():
            notes_res = self.apply_update_notes(
                {"slide_part": new_slide_part, "text": str(notes_text)}
            )
            notes_part = notes_res["notes_part"]

        return {
            "op": "add_slide",
            "added_slide_part": new_slide_part,
            "slide_id": str(max_sid + 1),
            "rId": new_rid,
            "title": title_text,
            "notes_part": notes_part,
            "slide_count": len(self.get_ordered_slides()),
        }

    def _build_new_slide_xml(
        self,
        title_text: str,
        body_lines: List[str],
        slide_num: int,
        ea_font: str = DEFAULT_EA_FONT,
    ) -> bytes:
        """Build a clean PresentationML slide XML with title, body, slidenum field, and noAutofit."""
        root = ET.Element("{" + P_NS + "}sld")
        c_sld = ET.SubElement(root, "{" + P_NS + "}cSld")
        sp_tree = ET.SubElement(c_sld, "{" + P_NS + "}spTree")
        nv_grp = ET.SubElement(sp_tree, "{" + P_NS + "}nvGrpSpPr")
        ET.SubElement(nv_grp, "{" + P_NS + "}cNvPr", {"id": "1", "name": ""})
        ET.SubElement(nv_grp, "{" + P_NS + "}cNvGrpSpPr")
        ET.SubElement(nv_grp, "{" + P_NS + "}nvPr")
        grp_sp_pr = ET.SubElement(sp_tree, "{" + P_NS + "}grpSpPr")
        xfrm = ET.SubElement(grp_sp_pr, "{" + A_NS + "}xfrm")
        ET.SubElement(xfrm, "{" + A_NS + "}off", {"x": "0", "y": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}ext", {"cx": "0", "cy": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}chOff", {"x": "0", "y": "0"})
        ET.SubElement(xfrm, "{" + A_NS + "}chExt", {"cx": "0", "cy": "0"})

        # Title shape (id=2)
        sp_title = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_t = ET.SubElement(sp_title, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_t, "{" + P_NS + "}cNvPr", {"id": "2", "name": "Title 1"})
        ET.SubElement(nv_t, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(nv_t, "{" + P_NS + "}nvPr")
        sp_pr_t = ET.SubElement(sp_title, "{" + P_NS + "}spPr")
        xf_t = ET.SubElement(sp_pr_t, "{" + A_NS + "}xfrm")
        ET.SubElement(xf_t, "{" + A_NS + "}off", {"x": "457200", "y": "274638"})
        ET.SubElement(xf_t, "{" + A_NS + "}ext", {"cx": "8229600", "cy": "914400"})
        tx_t = ET.SubElement(sp_title, "{" + P_NS + "}txBody")
        bp_t = ET.SubElement(tx_t, "{" + A_NS + "}bodyPr")
        ET.SubElement(bp_t, "{" + A_NS + "}noAutofit")
        ET.SubElement(tx_t, "{" + A_NS + "}lstStyle")
        p_t = ET.SubElement(tx_t, "{" + A_NS + "}p")
        r_t = ET.SubElement(p_t, "{" + A_NS + "}r")
        rpr_t = ET.SubElement(
            r_t,
            "{" + A_NS + "}rPr",
            {"lang": "zh-CN" if _contains_cjk(title_text) else "en-US", "b": "1", "sz": "2800"},
        )
        _ensure_ea_font_on_rpr(rpr_t, ea_font)
        t_t = ET.SubElement(r_t, "{" + A_NS + "}t")
        _set_text_preserve_space(t_t, title_text)

        # Body shape (id=3)
        sp_body = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_b = ET.SubElement(sp_body, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_b, "{" + P_NS + "}cNvPr", {"id": "3", "name": "Content 2"})
        ET.SubElement(nv_b, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(nv_b, "{" + P_NS + "}nvPr")
        sp_pr_b = ET.SubElement(sp_body, "{" + P_NS + "}spPr")
        xf_b = ET.SubElement(sp_pr_b, "{" + A_NS + "}xfrm")
        ET.SubElement(xf_b, "{" + A_NS + "}off", {"x": "457200", "y": "1371600"})
        ET.SubElement(xf_b, "{" + A_NS + "}ext", {"cx": "8229600", "cy": "4572000"})
        tx_b = ET.SubElement(sp_body, "{" + P_NS + "}txBody")
        bp_b = ET.SubElement(tx_b, "{" + A_NS + "}bodyPr")
        ET.SubElement(bp_b, "{" + A_NS + "}noAutofit")
        ET.SubElement(tx_b, "{" + A_NS + "}lstStyle")
        for line in (body_lines or [""]):
            p_b = ET.SubElement(tx_b, "{" + A_NS + "}p")
            r_b = ET.SubElement(p_b, "{" + A_NS + "}r")
            rpr_b = ET.SubElement(
                r_b,
                "{" + A_NS + "}rPr",
                {"lang": "zh-CN" if _contains_cjk(line) else "en-US", "sz": "1800"},
            )
            _ensure_ea_font_on_rpr(rpr_b, ea_font)
            t_b = ET.SubElement(r_b, "{" + A_NS + "}t")
            _set_text_preserve_space(t_b, line)

        # Slide number footer shape (id=4) with dynamic slidenum field
        sp_num = ET.SubElement(sp_tree, "{" + P_NS + "}sp")
        nv_n = ET.SubElement(sp_num, "{" + P_NS + "}nvSpPr")
        ET.SubElement(nv_n, "{" + P_NS + "}cNvPr", {"id": "4", "name": "Slide Number 3"})
        ET.SubElement(nv_n, "{" + P_NS + "}cNvSpPr")
        ET.SubElement(nv_n, "{" + P_NS + "}nvPr")
        sp_pr_n = ET.SubElement(sp_num, "{" + P_NS + "}spPr")
        xf_n = ET.SubElement(sp_pr_n, "{" + A_NS + "}xfrm")
        ET.SubElement(xf_n, "{" + A_NS + "}off", {"x": "8000000", "y": "6200000"})
        ET.SubElement(xf_n, "{" + A_NS + "}ext", {"cx": "700000", "cy": "350000"})
        tx_n = ET.SubElement(sp_num, "{" + P_NS + "}txBody")
        bp_n = ET.SubElement(tx_n, "{" + A_NS + "}bodyPr")
        ET.SubElement(bp_n, "{" + A_NS + "}noAutofit")
        ET.SubElement(tx_n, "{" + A_NS + "}lstStyle")
        p_n = ET.SubElement(tx_n, "{" + A_NS + "}p")
        fld = ET.SubElement(
            p_n,
            "{" + A_NS + "}fld",
            {"id": "{20000000-0000-0000-0000-000000000" + str(slide_num).zfill(3) + "}", "type": "slidenum"},
        )
        ET.SubElement(fld, "{" + A_NS + "}rPr", {"lang": "en-US", "sz": "1200"})
        t_n = ET.SubElement(fld, "{" + A_NS + "}t")
        t_n.text = str(slide_num)

        clr_map = ET.SubElement(root, "{" + P_NS + "}clrMapOvr")
        ET.SubElement(clr_map, "{" + A_NS + "}masterClrMapping")
        return serialize_xml_bytes(root, {"p": P_NS, "a": A_NS, "r": R_NS})

    def apply_replace_image(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """Replace an existing <p:pic> image in-place with aspect-fit framing inside original bounds."""
        slide_part = self.resolve_slide_part(op)
        raw_img = op.get("image_path") or op.get("new_image") or op.get("path")
        if not raw_img:
            raise OoxmlEditError("replace_image requires 'image_path' (or 'new_image').")
        img_path = Path(str(raw_img))
        if img_path.is_symlink():
            raise OoxmlEditError("Symlink image rejected: " + str(img_path))
        if not img_path.exists() or not img_path.is_file():
            raise OoxmlEditError("Replacement image not found: " + str(img_path))

        img_bytes = img_path.read_bytes()
        img_w, img_h, ext, mime = _read_image_dimensions_and_mime(img_path)
        img_sha = sha256_bytes(img_bytes)

        slide_bytes = self.raw_parts[slide_part]
        ns_map = extract_ns_map(slide_bytes)
        ns_map.setdefault("p", P_NS)
        ns_map.setdefault("a", A_NS)
        ns_map.setdefault("r", R_NS)
        root = ET.fromstring(slide_bytes)
        sp_tree = root.find("{" + P_NS + "}cSld/{" + P_NS + "}spTree")
        if sp_tree is None:
            raise OoxmlEditError("Missing <p:spTree> on " + slide_part)

        req_sid = str(op["shape_id"]) if op.get("shape_id") is not None else None
        req_name = str(op["shape_name"]) if op.get("shape_name") is not None else None
        pics: List[Tuple[str, str, ET.Element]] = []
        for sh in _iter_shapes_in_tree(sp_tree):
            if sh.tag.endswith("}pic"):
                sid, sname = _get_shape_id_and_name(sh)
                pics.append((sid, sname, sh))

        target_pic: Optional[ET.Element] = None
        matched_sid = ""
        for sid, sname, sh in pics:
            if req_sid is not None and sid == req_sid:
                target_pic = sh
                matched_sid = sid
                break
            if req_sid is None and req_name is not None and sname == req_name:
                target_pic = sh
                matched_sid = sid
                break
        if target_pic is None and req_sid is None and req_name is None and len(pics) == 1:
            matched_sid, _, target_pic = pics[0]
        if target_pic is None:
            raise OoxmlEditError(
                "Picture shape (shape_id="
                + str(req_sid)
                + ", shape_name="
                + str(req_name)
                + ") not found on "
                + slide_part
            )

        # Preserve original frame bounds and compute centered aspect-fit box inside them
        sp_pr = target_pic.find("{" + P_NS + "}spPr")
        xfrm = sp_pr.find("{" + A_NS + "}xfrm") if sp_pr is not None else None
        off = xfrm.find("{" + A_NS + "}off") if xfrm is not None else None
        ext_el = xfrm.find("{" + A_NS + "}ext") if xfrm is not None else None
        old_x = int(off.attrib.get("x", "0")) if off is not None else 0
        old_y = int(off.attrib.get("y", "0")) if off is not None else 0
        old_cx = int(ext_el.attrib.get("cx", "0")) if ext_el is not None else 0
        old_cy = int(ext_el.attrib.get("cy", "0")) if ext_el is not None else 0

        new_x, new_y, new_cx, new_cy = old_x, old_y, old_cx, old_cy
        preserve_exact = bool(op.get("preserve_exact_box", False))
        if not preserve_exact and old_cx > 0 and old_cy > 0 and img_w > 0 and img_h > 0:
            img_ratio = float(img_w) / float(img_h)
            box_ratio = float(old_cx) / float(old_cy)
            if img_ratio >= box_ratio:
                new_cx = old_cx
                new_cy = max(1, int(round(float(old_cx) / img_ratio)))
                new_x = old_x
                new_y = old_y + int((old_cy - new_cy) // 2)
            else:
                new_cy = old_cy
                new_cx = max(1, int(round(float(old_cy) * img_ratio)))
                new_x = old_x + int((old_cx - new_cx) // 2)
                new_y = old_y
            if off is not None:
                off.attrib["x"] = str(new_x)
                off.attrib["y"] = str(new_y)
            if ext_el is not None:
                ext_el.attrib["cx"] = str(new_cx)
                ext_el.attrib["cy"] = str(new_cy)

        blip_fill = target_pic.find("{" + P_NS + "}blipFill")
        if blip_fill is None:
            raise OoxmlEditError("Picture shape_id=" + matched_sid + " missing <p:blipFill>.")
        blip = blip_fill.find("{" + A_NS + "}blip")
        if blip is None:
            raise OoxmlEditError("Picture shape_id=" + matched_sid + " missing <a:blip>.")

        # Clear any old crop <a:srcRect> so the replacement image renders cleanly
        old_src_rect = blip_fill.find("{" + A_NS + "}srcRect")
        if old_src_rect is not None:
            blip_fill.remove(old_src_rect)

        _, media_part = _next_numbered_part(
            set(self.raw_parts.keys()) | self.ever_seen_parts,
            "ppt/media/image",
            "." + ext,
        )
        self._set_part(media_part, img_bytes)
        self._ensure_content_type_default(ext, mime)

        new_rid = self._add_relationship(
            _rels_path_for(slide_part),
            REL_TYPE_IMAGE,
            "../media/" + posixpath.basename(media_part),
        )
        blip.attrib["{" + R_NS + "}embed"] = new_rid

        self._set_part(slide_part, serialize_xml_bytes(root, ns_map))
        self.modified_slide_parts.add(slide_part)
        return {
            "op": "replace_image",
            "slide_part": slide_part,
            "shape_id": matched_sid,
            "media_part": media_part,
            "rId": new_rid,
            "image_px": [img_w, img_h],
            "image_sha256": img_sha,
            "old_box_emu": {"x": old_x, "y": old_y, "cx": old_cx, "cy": old_cy},
            "new_box_emu": {"x": new_x, "y": new_y, "cx": new_cx, "cy": new_cy},
        }

    def apply_selective_autofit_strip(self) -> Dict[str, int]:
        """Strip <a:normAutofit> and <a:spAutoFit> ONLY on modified or newly added slides."""
        stripped_per_slide: Dict[str, int] = {}
        targets = sorted(
            (self.modified_slide_parts | self.added_slide_parts) - self.deleted_slide_parts
        )
        for slide_part in targets:
            if slide_part not in self.raw_parts:
                continue
            updated_bytes, count = strip_autofit_on_slide_bytes(self.raw_parts[slide_part])
            if count > 0:
                self._set_part(slide_part, updated_bytes)
            stripped_per_slide[slide_part] = count
        return stripped_per_slide
