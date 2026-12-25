import sys; sys.dont_write_bytecode = True
"""Pure-stdlib OOXML template inspector, WCAG color engine, and workspace prober."""

import csv
import hashlib
import json
import os
import posixpath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

try:
    from PIL import Image as _PILImage  # type: ignore
except ImportError:
    _PILImage = None

from core.contract import (
    STANDARD_RESOURCES_PATHS,
    atomic_write_json,
    atomic_write_text,
    discover_workspace_context,
    validate_safe_path,
)

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

EMU_PER_INCH = 914400
EMU_PER_PT = 12700

DEFAULT_CLR_SCHEME = {
    "dk1": "000000",
    "lt1": "FFFFFF",
    "dk2": "1F497D",
    "lt2": "EEECE1",
    "accent1": "0E6BA8",
    "accent2": "00A6A6",
    "accent3": "4E8098",
    "accent4": "8064A2",
    "accent5": "4BACC6",
    "accent6": "F79646",
    "hlink": "0000FF",
    "folHlink": "800080",
}

DEFAULT_CLR_MAP = {
    "bg1": "lt1",
    "tx1": "dk1",
    "bg2": "lt2",
    "tx2": "dk2",
    "accent1": "accent1",
    "accent2": "accent2",
    "accent3": "accent3",
    "accent4": "accent4",
    "accent5": "accent5",
    "accent6": "accent6",
    "hlink": "hlink",
    "folHlink": "folHlink",
}

PRESET_COLORS = {
    "black": "000000",
    "white": "FFFFFF",
    "navy": "000080",
    "darkblue": "00008B",
    "midnightblue": "191970",
    "teal": "008080",
    "cyan": "00FFFF",
    "aqua": "00FFFF",
    "silver": "C0C0C0",
    "gray": "808080",
    "grey": "808080",
    "darkgray": "A9A9A9",
    "lightgray": "D3D3D3",
    "red": "FF0000",
    "green": "008000",
    "blue": "0000FF",
    "yellow": "FFFF00",
    "orange": "FFA500",
}


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    """Convert RRGGBB or #RRGGBB hex string to (R, G, B) ints."""
    cleaned = hex_color.strip().lstrip("#").upper()
    if len(cleaned) != 6 or not re.match(r"^[0-9A-F]{6}$", cleaned):
        raise ValueError("Invalid hex color: %r" % hex_color)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def rgb_to_hex(rgb: Tuple[int, int, int]) -> str:
    """Convert (R, G, B) ints to uppercase #RRGGBB string."""
    r = max(0, min(255, int(round(rgb[0]))))
    g = max(0, min(255, int(round(rgb[1]))))
    b = max(0, min(255, int(round(rgb[2]))))
    return "#%02X%02X%02X" % (r, g, b)


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0]."""
    r, g, b = hex_to_rgb(hex_color)
    channels = []
    for ch in (r, g, b):
        srgb = ch / 255.0
        if srgb <= 0.03928:
            channels.append(srgb / 12.92)
        else:
            channels.append(((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def compute_wcag_contrast(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def is_dark_background(bg_hex: str) -> bool:
    """Classify background color as dark vs light using WCAG relative luminance."""
    return relative_luminance(bg_hex) < 0.28


def _apply_ooxml_color_transforms(
    rgb: Tuple[int, int, int], color_elem: ET.Element
) -> Tuple[int, int, int]:
    """Apply OOXML tint, shade, lumMod, lumOff color transforms approximately."""
    r, g, b = float(rgb[0]), float(rgb[1]), float(rgb[2])
    for child in list(color_elem):
        tag = child.tag.split("}")[-1]
        raw_val = child.attrib.get("val")
        if raw_val is None:
            continue
        try:
            frac = float(int(raw_val)) / 100000.0
        except ValueError:
            continue
        if tag == "tint":
            r = r + (255.0 - r) * (1.0 - frac)
            g = g + (255.0 - g) * (1.0 - frac)
            b = b + (255.0 - b) * (1.0 - frac)
        elif tag == "shade":
            r = r * frac
            g = g * frac
            b = b * frac
        elif tag == "lumMod":
            r = r * frac
            g = g * frac
            b = b * frac
        elif tag == "lumOff":
            r = r + 255.0 * frac
            g = g + 255.0 * frac
            b = b + 255.0 * frac
    return (
        max(0, min(255, int(round(r)))),
        max(0, min(255, int(round(g)))),
        max(0, min(255, int(round(b)))),
    )


def resolve_ooxml_color(
    container_elem: Optional[ET.Element],
    clr_scheme: Dict[str, str],
    clr_map: Dict[str, str],
) -> Optional[str]:
    """Resolve an OOXML color element (solidFill/bgRef/etc.) to #RRGGBB."""
    if container_elem is None:
        return None
    for child in list(container_elem):
        tag = child.tag.split("}")[-1]
        base_hex: Optional[str] = None
        if tag == "srgbClr":
            val = child.attrib.get("val", "").strip().upper()
            if len(val) == 6:
                base_hex = val
        elif tag == "sysClr":
            val = child.attrib.get("lastClr", "").strip().upper()
            if len(val) == 6:
                base_hex = val
            else:
                sys_name = child.attrib.get("val", "")
                base_hex = "FFFFFF" if "window" == sys_name else "000000"
        elif tag == "schemeClr":
            key = child.attrib.get("val", "")
            mapped = clr_map.get(key, key)
            base_hex = clr_scheme.get(mapped) or clr_scheme.get(key)
        elif tag == "prstClr":
            key = child.attrib.get("val", "").lower()
            base_hex = PRESET_COLORS.get(key)
        if base_hex is not None:
            rgb = hex_to_rgb(base_hex)
            transformed = _apply_ooxml_color_transforms(rgb, child)
            return rgb_to_hex(transformed)
    return None


def _parse_rels(zf: zipfile.ZipFile, part_path: str) -> Dict[str, str]:
    """Parse OOXML .rels file for part_path and return rId -> normalized target path."""
    directory = posixpath.dirname(part_path)
    basename = posixpath.basename(part_path)
    rels_path = posixpath.join(directory, "_rels", basename + ".rels")
    if rels_path not in zf.namelist():
        return {}
    root = ET.fromstring(zf.read(rels_path))
    mapping: Dict[str, str] = {}
    for rel in root.findall("rel:Relationship", NS):
        rid = rel.attrib.get("Id")
        target = rel.attrib.get("Target", "")
        if not rid or not target:
            continue
        if rel.attrib.get("TargetMode") == "External":
            mapping[rid] = target
        else:
            if target.startswith("/"):
                norm = target.lstrip("/")
            else:
                norm = posixpath.normpath(posixpath.join(directory, target))
            mapping[rid] = norm
    return mapping


def _parse_theme_scheme(zf: zipfile.ZipFile, theme_path: str) -> Dict[str, str]:
    """Extract color scheme dictionary from a ppt/theme/*.xml part."""
    scheme = dict(DEFAULT_CLR_SCHEME)
    if theme_path not in zf.namelist():
        return scheme
    root = ET.fromstring(zf.read(theme_path))
    clr_scheme = root.find(".//a:clrScheme", NS)
    if clr_scheme is None:
        return scheme
    for child in list(clr_scheme):
        name = child.tag.split("}")[-1]
        srgb = child.find("a:srgbClr", NS)
        if srgb is not None and len(srgb.attrib.get("val", "")) == 6:
            scheme[name] = srgb.attrib["val"].upper()
            continue
        sysc = child.find("a:sysClr", NS)
        if sysc is not None and len(sysc.attrib.get("lastClr", "")) == 6:
            scheme[name] = sysc.attrib["lastClr"].upper()
    return scheme


def _parse_clr_map(root: ET.Element, fallback: Dict[str, str]) -> Dict[str, str]:
    """Parse p:clrMap or p:clrMapOvr/a:overrideClrMapping."""
    cmap = dict(fallback)
    node = root.find("p:clrMap", NS)
    if node is None:
        ovr = root.find("p:clrMapOvr/a:overrideClrMapping", NS)
        node = ovr
    if node is not None:
        for k, v in node.attrib.items():
            if k in DEFAULT_CLR_MAP:
                cmap[k] = v
    return cmap


def _extract_bg_color(
    root: ET.Element, clr_scheme: Dict[str, str], clr_map: Dict[str, str]
) -> Optional[str]:
    """Extract resolved #RRGGBB background color from a slide/layout/master XML root."""
    bg = root.find("p:cSld/p:bg", NS)
    if bg is None:
        return None
    bg_pr = bg.find("p:bgPr", NS)
    if bg_pr is not None:
        solid = bg_pr.find("a:solidFill", NS)
        if solid is not None:
            return resolve_ooxml_color(solid, clr_scheme, clr_map)
        grad = bg_pr.find("a:gradFill/a:gsLst/a:gs", NS)
        if grad is not None:
            return resolve_ooxml_color(grad, clr_scheme, clr_map)
    bg_ref = bg.find("p:bgRef", NS)
    if bg_ref is not None:
        return resolve_ooxml_color(bg_ref, clr_scheme, clr_map)
    return None


def _extract_xfrm(sp_elem: ET.Element) -> Optional[Dict[str, int]]:
    """Extract {left, top, width, height} in EMU from a shape's p:spPr/a:xfrm."""
    xfrm = sp_elem.find("p:spPr/a:xfrm", NS)
    if xfrm is None:
        xfrm = sp_elem.find("p:xfrm", NS)
    if xfrm is None:
        return None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        return {
            "left": int(off.attrib["x"]),
            "top": int(off.attrib["y"]),
            "width": int(ext.attrib["cx"]),
            "height": int(ext.attrib["cy"]),
        }
    except (KeyError, ValueError):
        return None


def _extract_placeholder_font_pt(
    sp_elem: ET.Element,
    ph_type: str,
    master_tx_styles: Dict[str, float],
) -> float:
    """Resolve inherited font size in points for a placeholder."""
    for xpath in (
        "p:txBody/a:lstStyle/a:lvl1pPr/a:defRPr",
        "p:txBody/a:p/a:pPr/a:defRPr",
        "p:txBody/a:p/a:r/a:rPr",
    ):
        node = sp_elem.find(xpath, NS)
        if node is not None and "sz" in node.attrib:
            try:
                return float(int(node.attrib["sz"])) / 100.0
            except ValueError:
                pass
    norm_type = ph_type.lower()
    if norm_type in ("title", "ctrtitle"):
        return master_tx_styles.get("title", 32.0)
    if norm_type in ("subtitle",):
        return master_tx_styles.get("subtitle", 20.0)
    if norm_type in ("ftr", "dt", "sldnum"):
        return 10.0
    return master_tx_styles.get("body", 18.0)


def _parse_master_tx_styles(master_root: ET.Element) -> Dict[str, float]:
    """Parse master p:txStyles default font sizes (pt) for title, body, other."""
    styles: Dict[str, float] = {"title": 32.0, "body": 18.0, "subtitle": 20.0, "other": 16.0}
    tx_styles = master_root.find("p:txStyles", NS)
    if tx_styles is None:
        return styles
    for style_key, xml_tag in (
        ("title", "p:titleStyle"),
        ("body", "p:bodyStyle"),
        ("other", "p:otherStyle"),
    ):
        node = tx_styles.find("%s/a:lvl1pPr/a:defRPr" % xml_tag, NS)
        if node is not None and "sz" in node.attrib:
            try:
                styles[style_key] = float(int(node.attrib["sz"])) / 100.0
            except ValueError:
                pass
    return styles


def _collect_master_placeholders(master_root: ET.Element) -> Dict[str, Dict[str, int]]:
    """Index master placeholder xfrms by placeholder type and idx."""
    by_key: Dict[str, Dict[str, int]] = {}
    sp_tree = master_root.find("p:cSld/p:spTree", NS)
    if sp_tree is None:
        return by_key
    for sp in sp_tree.findall("p:sp", NS):
        ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is None:
            continue
        geom = _extract_xfrm(sp)
        if geom is None:
            continue
        ph_type = ph.attrib.get("type", "body")
        ph_idx = ph.attrib.get("idx")
        by_key["type:" + ph_type] = geom
        if ph_idx is not None:
            by_key["idx:" + ph_idx] = geom
    return by_key


def read_image_dimensions(
    source: Union[str, Path, bytes]
) -> Optional[Tuple[int, int]]:
    """Read natural (width, height) pixels of PNG/JPEG/GIF/BMP in pure stdlib."""
    if isinstance(source, bytes):
        data = source
    else:
        resolved = validate_safe_path(source, allow_missing=False)
        data = resolved.read_bytes()

    if len(data) < 24:
        return None

    # PNG: signature + IHDR chunk
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return (int(w), int(h))

    # GIF87a / GIF89a
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        if w > 0 and h > 0:
            return (int(w), int(h))

    # BMP
    if data[:2] == b"BM" and len(data) >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        if w > 0 and abs(h) > 0:
            return (int(w), abs(int(h)))

    # JPEG: walk SOF markers
    if data[:2] == b"\xff\xd8":
        pos = 2
        total = len(data)
        sof_markers = (
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        )
        while pos + 4 < total:
            if data[pos] != 0xFF:
                pos += 1
                continue
            while pos < total and data[pos] == 0xFF:
                pos += 1
            if pos >= total:
                break
            marker = data[pos]
            pos += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if pos + 2 > total:
                break
            seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
            if seg_len < 2 or pos + seg_len > total:
                break
            if marker in sof_markers and pos + 7 <= total:
                h, w = struct.unpack(">HH", data[pos + 3 : pos + 7])
                if w > 0 and h > 0:
                    return (int(w), int(h))
            pos += seg_len

    if _PILImage is not None and not isinstance(source, bytes):
        try:
            with _PILImage.open(str(source)) as img:
                w, h = img.size
                if w > 0 and h > 0:
                    return (int(w), int(h))
        except Exception:
            pass
    return None


def compute_template_part_hashes(template_path: Union[str, Path]) -> Dict[str, str]:
    """Compute SHA-256 digests for all slideMasters, slideLayouts, and theme XML parts."""
    resolved = validate_safe_path(template_path, allow_missing=False)
    hashes: Dict[str, str] = {}
    with zipfile.ZipFile(str(resolved), "r") as zf:
        for name in sorted(zf.namelist()):
            if (
                name.startswith("ppt/slideMasters/")
                or name.startswith("ppt/slideLayouts/")
                or name.startswith("ppt/theme/")
            ) and name.endswith(".xml"):
                hashes[name] = hashlib.sha256(zf.read(name)).hexdigest()
    return hashes


def probe_template_pptx(template_path: Union[str, Path]) -> Dict[str, Any]:
    """Inspect a template PPTX in pure stdlib and return layouts, placeholders, colors, safe zones."""
    resolved = validate_safe_path(template_path, allow_missing=False)
    part_hashes = compute_template_part_hashes(resolved)

    with zipfile.ZipFile(str(resolved), "r") as zf:
        pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
        pres_rels = _parse_rels(zf, "ppt/presentation.xml")

        sld_sz = pres_root.find("p:sldSz", NS)
        slide_cx = int(sld_sz.attrib.get("cx", 12192000)) if sld_sz is not None else 12192000
        slide_cy = int(sld_sz.attrib.get("cy", 6858000)) if sld_sz is not None else 6858000

        # Resolve slide masters in presentation order
        master_paths: List[str] = []
        for mid in pres_root.findall("p:sldMasterIdLst/p:sldMasterId", NS):
            rid = mid.attrib.get("{%s}id" % NS["r"])
            if rid and rid in pres_rels:
                master_paths.append(pres_rels[rid])
        if not master_paths:
            master_paths = sorted(
                n for n in zf.namelist()
                if n.startswith("ppt/slideMasters/") and n.endswith(".xml")
            )

        layouts_info: List[Dict[str, Any]] = []
        masters_info: List[Dict[str, Any]] = []
        layout_global_idx = 0

        for m_idx, master_path in enumerate(master_paths):
            master_root = ET.fromstring(zf.read(master_path))
            master_rels = _parse_rels(zf, master_path)
            theme_path = ""
            for target in master_rels.values():
                if target.startswith("ppt/theme/") and target.endswith(".xml"):
                    theme_path = target
                    break
            if not theme_path:
                themes = sorted(
                    n for n in zf.namelist()
                    if n.startswith("ppt/theme/") and n.endswith(".xml")
                )
                theme_path = themes[0] if themes else ""

            clr_scheme = _parse_theme_scheme(zf, theme_path)
            master_clr_map = _parse_clr_map(master_root, DEFAULT_CLR_MAP)
            master_bg = _extract_bg_color(master_root, clr_scheme, master_clr_map)
            if master_bg is None:
                bg1_key = master_clr_map.get("bg1", "lt1")
                master_bg = "#" + clr_scheme.get(bg1_key, "FFFFFF")
            master_tx_styles = _parse_master_tx_styles(master_root)
            master_phs = _collect_master_placeholders(master_root)

            masters_info.append(
                {
                    "master_index": m_idx,
                    "part_path": master_path,
                    "theme_path": theme_path,
                    "background_hex": master_bg,
                    "theme_tone": "dark" if is_dark_background(master_bg) else "light",
                    "color_scheme": clr_scheme,
                    "color_map": master_clr_map,
                    "tx_styles_pt": master_tx_styles,
                }
            )

            ordered_layout_paths: List[str] = []
            for lid in master_root.findall("p:sldLayoutIdLst/p:sldLayoutId", NS):
                rid = lid.attrib.get("{%s}id" % NS["r"])
                if rid and rid in master_rels:
                    ordered_layout_paths.append(master_rels[rid])
            if not ordered_layout_paths:
                ordered_layout_paths = sorted(
                    t for t in master_rels.values()
                    if t.startswith("ppt/slideLayouts/") and t.endswith(".xml")
                )

            for lp in ordered_layout_paths:
                if lp not in zf.namelist():
                    continue
                lroot = ET.fromstring(zf.read(lp))
                csld = lroot.find("p:cSld", NS)
                lname = csld.attrib.get("name", posixpath.basename(lp)) if csld is not None else lp
                l_clr_map = _parse_clr_map(lroot, master_clr_map)
                l_bg = _extract_bg_color(lroot, clr_scheme, l_clr_map)
                effective_bg = l_bg if l_bg is not None else master_bg
                bg_lum = relative_luminance(effective_bg)
                tone = "dark" if bg_lum < 0.28 else "light"

                placeholders: List[Dict[str, Any]] = []
                sp_tree = lroot.find("p:cSld/p:spTree", NS)
                if sp_tree is not None:
                    for sp in sp_tree.findall("p:sp", NS):
                        ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                        if ph is None:
                            continue
                        c_nv_pr = sp.find("p:nvSpPr/p:cNvPr", NS)
                        ph_name = c_nv_pr.attrib.get("name", "Placeholder") if c_nv_pr is not None else "Placeholder"
                        ph_type = ph.attrib.get("type", "body")
                        ph_idx_raw = ph.attrib.get("idx")
                        if ph_idx_raw is not None:
                            ph_idx = int(ph_idx_raw)
                        elif ph_type in ("title", "ctrTitle"):
                            ph_idx = 0
                        else:
                            ph_idx = -1

                        geom = _extract_xfrm(sp)
                        geom_source = "layout"
                        if geom is None:
                            if ph_idx_raw is not None and ("idx:" + ph_idx_raw) in master_phs:
                                geom = dict(master_phs["idx:" + ph_idx_raw])
                                geom_source = "master_idx"
                            elif ("type:" + ph_type) in master_phs:
                                geom = dict(master_phs["type:" + ph_type])
                                geom_source = "master_type"
                            elif ph_type in ("title", "ctrTitle") and "type:title" in master_phs:
                                geom = dict(master_phs["type:title"])
                                geom_source = "master_title"
                            else:
                                geom = _fallback_placeholder_geometry(ph_type, slide_cx, slide_cy)
                                geom_source = "fallback"

                        font_pt = _extract_placeholder_font_pt(sp, ph_type, master_tx_styles)
                        placeholders.append(
                            {
                                "idx": ph_idx,
                                "type": ph_type,
                                "name": ph_name,
                                "geometry_source": geom_source,
                                "left": geom["left"],
                                "top": geom["top"],
                                "width": geom["width"],
                                "height": geom["height"],
                                "left_in": round(geom["left"] / float(EMU_PER_INCH), 3),
                                "top_in": round(geom["top"] / float(EMU_PER_INCH), 3),
                                "width_in": round(geom["width"] / float(EMU_PER_INCH), 3),
                                "height_in": round(geom["height"] / float(EMU_PER_INCH), 3),
                                "inherited_font_pt": font_pt,
                            }
                        )

                safe_zones = _compute_safe_zones(placeholders, slide_cx, slide_cy)
                recommended_fg = "#F4F8FB" if tone == "dark" else "#0A1F33"
                recommended_muted = "#C7DCEB" if tone == "dark" else "#2F4E68"

                layouts_info.append(
                    {
                        "layout_index": layout_global_idx,
                        "master_index": m_idx,
                        "name": lname,
                        "part_path": lp,
                        "background_hex": effective_bg,
                        "background_luminance": round(bg_lum, 4),
                        "theme_tone": tone,
                        "recommended_fg_hex": recommended_fg,
                        "recommended_muted_hex": recommended_muted,
                        "placeholders": placeholders,
                        "safe_zones": safe_zones,
                    }
                )
                layout_global_idx += 1

        existing_slide_count = len(
            [
                n for n in zf.namelist()
                if re.match(r"^ppt/slides/slide\d+\.xml$", n)
            ]
        )

    return {
        "template_path": str(resolved),
        "slide_width_emu": slide_cx,
        "slide_height_emu": slide_cy,
        "slide_width_in": round(slide_cx / float(EMU_PER_INCH), 3),
        "slide_height_in": round(slide_cy / float(EMU_PER_INCH), 3),
        "existing_slide_count": existing_slide_count,
        "masters": masters_info,
        "layouts": layouts_info,
        "preserved_part_sha256": part_hashes,
    }


def _fallback_placeholder_geometry(
    ph_type: str, slide_cx: int, slide_cy: int
) -> Dict[str, int]:
    """Fallback geometry in EMU if neither layout nor master defines xfrm."""
    norm = ph_type.lower()
    margin_x = int(slide_cx * 0.06)
    usable_w = slide_cx - 2 * margin_x
    if norm in ("title", "ctrtitle"):
        return {
            "left": margin_x,
            "top": int(slide_cy * 0.06),
            "width": usable_w,
            "height": int(slide_cy * 0.14),
        }
    if norm == "subtitle":
        return {
            "left": margin_x,
            "top": int(slide_cy * 0.48),
            "width": usable_w,
            "height": int(slide_cy * 0.16),
        }
    if norm in ("ftr", "dt", "sldnum"):
        return {
            "left": margin_x,
            "top": int(slide_cy * 0.91),
            "width": int(usable_w * 0.6),
            "height": int(slide_cy * 0.06),
        }
    return {
        "left": margin_x,
        "top": int(slide_cy * 0.22),
        "width": usable_w,
        "height": int(slide_cy * 0.66),
    }


def _compute_safe_zones(
    placeholders: Sequence[Dict[str, Any]], slide_cx: int, slide_cy: int
) -> Dict[str, Dict[str, int]]:
    """Derive header, body, and footer safe bounding boxes in EMU."""
    header_bottom = int(slide_cy * 0.19)
    footer_top = int(slide_cy * 0.90)
    margin_x = int(slide_cx * 0.05)

    for ph in placeholders:
        ptype = str(ph.get("type", "")).lower()
        if ptype in ("title", "ctrtitle"):
            bottom = int(ph["top"]) + int(ph["height"])
            if bottom < int(slide_cy * 0.45):
                header_bottom = max(header_bottom, bottom + int(slide_cy * 0.02))
        elif ptype in ("ftr", "dt", "sldnum"):
            footer_top = min(footer_top, int(ph["top"]) - int(slide_cy * 0.015))

    body_height = max(int(slide_cy * 0.35), footer_top - header_bottom)
    return {
        "header": {
            "left": margin_x,
            "top": int(slide_cy * 0.04),
            "width": slide_cx - 2 * margin_x,
            "height": max(int(slide_cy * 0.12), header_bottom - int(slide_cy * 0.04)),
        },
        "body": {
            "left": margin_x,
            "top": header_bottom,
            "width": slide_cx - 2 * margin_x,
            "height": body_height,
        },
        "footer": {
            "left": margin_x,
            "top": footer_top,
            "width": slide_cx - 2 * margin_x,
            "height": max(int(slide_cy * 0.05), slide_cy - footer_top - int(slide_cy * 0.02)),
        },
    }


def probe_source_deck(source_path: Union[str, Path]) -> Dict[str, Any]:
    """Extract slide titles, bullet text, tables, and media references from a starting PPTX."""
    resolved = validate_safe_path(source_path, allow_missing=False)
    slides_out: List[Dict[str, Any]] = []

    with zipfile.ZipFile(str(resolved), "r") as zf:
        pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
        pres_rels = _parse_rels(zf, "ppt/presentation.xml")
        slide_paths: List[str] = []
        for sid in pres_root.findall("p:sldIdLst/p:sldId", NS):
            rid = sid.attrib.get("{%s}id" % NS["r"])
            if rid and rid in pres_rels:
                slide_paths.append(pres_rels[rid])
        if not slide_paths:
            slide_paths = sorted(
                n for n in zf.namelist()
                if re.match(r"^ppt/slides/slide\d+\.xml$", n)
            )

        for idx, spath in enumerate(slide_paths):
            if spath not in zf.namelist():
                continue
            sroot = ET.fromstring(zf.read(spath))
            srels = _parse_rels(zf, spath)
            title_text = ""
            bullets: List[str] = []
            tables: List[Dict[str, Any]] = []
            images: List[str] = []

            sp_tree = sroot.find("p:cSld/p:spTree", NS)
            if sp_tree is not None:
                for sp in sp_tree.findall("p:sp", NS):
                    ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                    ph_type = ph.attrib.get("type", "") if ph is not None else ""
                    paras: List[str] = []
                    for p_elem in sp.findall("p:txBody/a:p", NS):
                        text = "".join(t.text or "" for t in p_elem.findall(".//a:t", NS)).strip()
                        if text:
                            paras.append(text)
                    if not paras:
                        continue
                    if ph_type in ("title", "ctrTitle") and not title_text:
                        title_text = " ".join(paras)
                    else:
                        bullets.extend(paras)

                for gf in sp_tree.findall("p:graphicFrame", NS):
                    tbl = gf.find(".//a:tbl", NS)
                    if tbl is None:
                        continue
                    parsed_rows: List[List[str]] = []
                    for tr in tbl.findall("a:tr", NS):
                        row_vals: List[str] = []
                        for tc in tr.findall("a:tc", NS):
                            cell_text = " ".join(
                                "".join(t.text or "" for t in p.findall(".//a:t", NS)).strip()
                                for p in tc.findall("a:txBody/a:p", NS)
                            ).strip()
                            row_vals.append(cell_text)
                        parsed_rows.append(row_vals)
                    if parsed_rows:
                        tables.append(
                            {
                                "headers": parsed_rows[0],
                                "rows": parsed_rows[1:],
                            }
                        )

                for pic in sp_tree.findall("p:pic", NS):
                    blip = pic.find(".//a:blip", NS)
                    if blip is not None:
                        rid = blip.attrib.get("{%s}embed" % NS["r"])
                        if rid and rid in srels:
                            images.append(srels[rid])

            slides_out.append(
                {
                    "slide_index": idx,
                    "part_path": spath,
                    "title": title_text,
                    "bullets": bullets,
                    "tables": tables,
                    "images": images,
                }
            )

    return {
        "source_deck_path": str(resolved),
        "slide_count": len(slides_out),
        "slides": slides_out,
    }


def probe_assets_dir(assets_dir: Union[str, Path]) -> Dict[str, Any]:
    """Inventory paper/expedition assets (images, CSVs, JSONs, notes) safely."""
    resolved = validate_safe_path(assets_dir, allow_missing=False)
    images: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    documents: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for root_str, dirs, files in os.walk(str(resolved)):
        dirs.sort()
        for fname in sorted(files):
            fpath = Path(root_str) / fname
            if os.path.islink(str(fpath)):
                warnings.append("Skipped symlink asset: %s" % fpath)
                continue
            ext = fpath.suffix.lower()
            rel = str(fpath.relative_to(resolved)).replace("\\", "/")
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp"):
                dims = read_image_dimensions(fpath)
                aspect = round(dims[0] / float(dims[1]), 4) if dims else None
                images.append(
                    {
                        "name": fname,
                        "relative_path": rel,
                        "path": str(fpath.resolve()),
                        "width_px": dims[0] if dims else None,
                        "height_px": dims[1] if dims else None,
                        "aspect_ratio": aspect,
                    }
                )
            elif ext == ".csv":
                try:
                    with open(str(fpath), "r", encoding="utf-8", newline="") as fh:
                        reader = list(csv.reader(fh))
                    headers = reader[0] if reader else []
                    rows = reader[1:] if len(reader) > 1 else []
                    tables.append(
                        {
                            "name": fname,
                            "relative_path": rel,
                            "path": str(fpath.resolve()),
                            "headers": headers,
                            "row_count": len(rows),
                            "rows": rows,
                        }
                    )
                except OSError as exc:
                    warnings.append("Could not read CSV %s: %s" % (rel, exc))
            elif ext in (".md", ".txt", ".json"):
                documents.append(
                    {
                        "name": fname,
                        "relative_path": rel,
                        "path": str(fpath.resolve()),
                        "size_bytes": fpath.stat().st_size,
                    }
                )

    return {
        "assets_dir": str(resolved),
        "images": images,
        "tables": tables,
        "documents": documents,
        "warnings": warnings,
    }


def _pick_layout_index(
    layouts: Sequence[Dict[str, Any]],
    prefer_tone: Optional[str] = None,
    prefer_types: Sequence[str] = (),
    name_hints: Sequence[str] = (),
) -> int:
    """Select the best matching template layout index for a slide role."""
    best_idx = 0
    best_score = -1000
    for lay in layouts:
        score = 0
        lname = str(lay.get("name", "")).lower()
        tone = str(lay.get("theme_tone", "light")).lower()
        ph_types = set(str(p.get("type", "")).lower() for p in lay.get("placeholders", []))
        if prefer_tone and tone == prefer_tone:
            score += 20
        for hint in name_hints:
            if hint in lname:
                score += 15
        for pt in prefer_types:
            if pt in ph_types:
                score += 10
        if score > best_score:
            best_score = score
            best_idx = int(lay["layout_index"])
    return best_idx


def build_starter_spec(
    template_info: Dict[str, Any],
    context_info: Dict[str, Any],
    source_info: Optional[Dict[str, Any]] = None,
    assets_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Pre-fill a source-bound fit.starter.json specification from inspect outputs."""
    layouts = template_info.get("layouts", [])
    case_id = context_info.get("case_id")
    footer_requested = bool(context_info.get("footer_requested", False))

    cover_idx = _pick_layout_index(
        layouts,
        prefer_tone="dark",
        prefer_types=("ctrtitle", "title", "subtitle"),
        name_hints=("cover", "title", "hero", "dark"),
    )
    content_idx = _pick_layout_index(
        layouts,
        prefer_tone="light",
        prefer_types=("title", "body"),
        name_hints=("content", "data", "body", "standard", "light"),
    )
    figure_idx = _pick_layout_index(
        layouts,
        prefer_tone="light",
        prefer_types=("title", "pic", "body"),
        name_hints=("figure", "picture", "visual", "media", "two"),
    )
    dark_idx = _pick_layout_index(
        layouts,
        prefer_tone="dark",
        prefer_types=("title", "body"),
        name_hints=("dark", "abyssal", "section", "highlight"),
    )

    slides: List[Dict[str, Any]] = []

    if source_info and source_info.get("slides"):
        for s_idx, src_slide in enumerate(source_info["slides"]):
            is_cover = s_idx == 0
            has_table = bool(src_slide.get("tables"))
            chosen_layout = cover_idx if is_cover else content_idx
            slide_entry: Dict[str, Any] = {
                "slide_number": s_idx + 1,
                "role": "cover" if is_cover else ("table" if has_table else "content"),
                "layout_index": chosen_layout,
                "title": src_slide.get("title") or ("Expedition Brief Slide %d" % (s_idx + 1)),
            }
            if is_cover and src_slide.get("bullets"):
                slide_entry["subtitle"] = " | ".join(src_slide["bullets"][:2])
            elif src_slide.get("bullets"):
                slide_entry["bullets"] = list(src_slide["bullets"])
            if has_table:
                tbl = src_slide["tables"][0]
                slide_entry["table"] = {
                    "headers": tbl["headers"],
                    "rows": tbl["rows"],
                    "source_rows": tbl["rows"],
                }
            slides.append(slide_entry)
    else:
        slides.append(
            {
                "slide_number": 1,
                "role": "cover",
                "layout_index": cover_idx,
                "title": "Deep-Sea Bathymetry and CTD Hydrography Expedition Brief",
                "subtitle": "Hadal Trench Multibeam Mapping and Biogeochemical Water-Column Profiling",
            }
        )
        slides.append(
            {
                "slide_number": 2,
                "role": "content",
                "layout_index": dark_idx,
                "title": "Observatory Transect Objectives and Abyssal Sensor Array",
                "bullets": [
                    "Full-ocean-depth CTD rosette hydrography across 1,000 m to 10,900 m isobaths",
                    "Dissolved oxygen, salinity, and benthic nutrient flux calibration",
                    "High-resolution multibeam bathymetric swath alignment for ROV deployment",
                ],
            }
        )

    if assets_info:
        for img in assets_info.get("images", []):
            slides.append(
                {
                    "slide_number": len(slides) + 1,
                    "role": "figure",
                    "layout_index": figure_idx,
                    "title": "Bathymetric Profile: %s" % Path(img["name"]).stem.replace("_", " ").title(),
                    "image": {
                        "path": img["path"],
                        "caption": "Natural aspect %s x %s px"
                        % (img.get("width_px"), img.get("height_px")),
                    },
                }
            )
        for tbl in assets_info.get("tables", []):
            slides.append(
                {
                    "slide_number": len(slides) + 1,
                    "role": "table",
                    "layout_index": content_idx,
                    "title": "CTD Station Hydrography Summary (%s)" % tbl["name"],
                    "table": {
                        "source_csv": tbl["path"],
                        "headers": tbl["headers"],
                        "rows": tbl["rows"],
                        "source_rows": tbl["rows"],
                    },
                }
            )

    return {
        "schema_version": "1.0",
        "case_id": case_id,
        "template_path": template_info["template_path"],
        "footer": {
            "enabled": footer_requested,
            "text": "Deep-Sea Ocean Observatory Brief" if footer_requested else "",
        },
        "output_contract": context_info.get("output_contract", {"mode": "open"}),
        "slides": slides,
    }


def render_fit_digest_markdown(
    template_info: Dict[str, Any],
    context_info: Dict[str, Any],
    source_info: Optional[Dict[str, Any]],
    assets_info: Optional[Dict[str, Any]],
    warnings: Sequence[str],
) -> str:
    """Render concise human- and agent-readable fit_digest.md."""
    lines: List[str] = [
        "# Bathymetry Deck Fit Inspect Digest",
        "",
        "## Template Summary",
        "- Template: `%s`" % template_info["template_path"],
        "- Slide canvas: %.3f in x %.3f in (%d x %d EMU)"
        % (
            template_info["slide_width_in"],
            template_info["slide_height_in"],
            template_info["slide_width_emu"],
            template_info["slide_height_emu"],
        ),
        "- Preserved master/layout/theme XML parts: %d"
        % len(template_info.get("preserved_part_sha256", {})),
        "- Existing sample slides in template: %d"
        % template_info.get("existing_slide_count", 0),
        "",
        "## Layouts and Placeholders",
    ]

    for lay in template_info.get("layouts", []):
        lines.append(
            "- Layout %d (`%s`): bg `%s` (%s, lum=%.4f), recommended fg `%s`"
            % (
                lay["layout_index"],
                lay["name"],
                lay["background_hex"],
                lay["theme_tone"],
                lay["background_luminance"],
                lay["recommended_fg_hex"],
            )
        )
        for ph in lay.get("placeholders", []):
            lines.append(
                "  - Placeholder idx=%s type=`%s` name=`%s`: (%.2f, %.2f, %.2f, %.2f) in, inherited=%.1f pt"
                % (
                    ph["idx"],
                    ph["type"],
                    ph["name"],
                    ph["left_in"],
                    ph["top_in"],
                    ph["width_in"],
                    ph["height_in"],
                    ph["inherited_font_pt"],
                )
            )

    lines.extend(
        [
            "",
            "## Context and Harbor Contract",
            "- case.json: `%s` (case_id=`%s`)"
            % (context_info.get("case_json_path"), context_info.get("case_id")),
            "- task.md: `%s`" % context_info.get("task_md_path"),
            "- resources.yaml found: %s (`%s`)"
            % (
                context_info["resources"]["found"],
                context_info["resources"]["path"],
            ),
            "- Standard resources.yaml paths checked: %s"
            % ", ".join(STANDARD_RESOURCES_PATHS),
            "- Footer explicitly requested: %s" % context_info.get("footer_requested"),
            "- Output contract mode: `%s` (allowed_files=%s)"
            % (
                context_info["output_contract"]["mode"],
                context_info["output_contract"]["allowed_files"],
            ),
            "",
            "## Source Deck and Assets",
        ]
    )

    if source_info:
        lines.append(
            "- Starting deck: `%s` (%d slides)"
            % (source_info["source_deck_path"], source_info["slide_count"])
        )
    else:
        lines.append("- Starting deck: none provided")

    if assets_info:
        lines.append(
            "- Assets dir: `%s` (%d images, %d CSV tables, %d docs)"
            % (
                assets_info["assets_dir"],
                len(assets_info["images"]),
                len(assets_info["tables"]),
                len(assets_info["documents"]),
            )
        )
        for img in assets_info["images"]:
            lines.append(
                "  - Image `%s`: %sx%s px (aspect=%s)"
                % (img["relative_path"], img["width_px"], img["height_px"], img["aspect_ratio"])
            )
        for tbl in assets_info["tables"]:
            lines.append(
                "  - CSV `%s`: %d data rows, columns=%s"
                % (tbl["relative_path"], tbl["row_count"], tbl["headers"])
            )
    else:
        lines.append("- Assets dir: none provided")

    lines.extend(["", "## Warnings and Advisories"])
    if warnings:
        for w in warnings:
            lines.append("- %s" % w)
    else:
        lines.append("- None")

    lines.append("")
    return "\n".join(lines)


def inspect_workspace(
    template_path: Union[str, Path],
    work_dir: Union[str, Path],
    source_deck_path: Optional[Union[str, Path]] = None,
    assets_dir: Optional[Union[str, Path]] = None,
    workspace_dir: Optional[Union[str, Path]] = None,
    input_dir: Optional[Union[str, Path]] = None,
    case_json_path: Optional[Union[str, Path]] = None,
    task_md_path: Optional[Union[str, Path]] = None,
    resources_yaml_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Run read-only inspect, writing fit_digest.md and fit.starter.json to work_dir."""
    warnings: List[str] = []
    work_resolved = validate_safe_path(work_dir, allow_missing=True)
    work_resolved.mkdir(parents=True, exist_ok=True)

    template_info = probe_template_pptx(template_path)
    context_info = discover_workspace_context(
        workspace_dir=workspace_dir,
        input_dir=input_dir,
        case_json_path=case_json_path,
        task_md_path=task_md_path,
        resources_yaml_path=resources_yaml_path,
    )
    warnings.extend(context_info.get("warnings", []))

    source_info: Optional[Dict[str, Any]] = None
    if source_deck_path is not None:
        if Path(source_deck_path).is_file():
            source_info = probe_source_deck(source_deck_path)
        else:
            warnings.append("Starting deck not found: %s" % source_deck_path)

    assets_info: Optional[Dict[str, Any]] = None
    if assets_dir is not None:
        if Path(assets_dir).is_dir():
            assets_info = probe_assets_dir(assets_dir)
            warnings.extend(assets_info.get("warnings", []))
        else:
            warnings.append("Assets directory not found: %s" % assets_dir)

    starter_spec = build_starter_spec(
        template_info=template_info,
        context_info=context_info,
        source_info=source_info,
        assets_info=assets_info,
    )
    digest_md = render_fit_digest_markdown(
        template_info=template_info,
        context_info=context_info,
        source_info=source_info,
        assets_info=assets_info,
        warnings=warnings,
    )

    digest_path = work_resolved / "fit_digest.md"
    starter_path = work_resolved / "fit.starter.json"
    atomic_write_text(digest_path, digest_md)
    atomic_write_json(starter_path, starter_spec)

    return {
        "status": "ok",
        "digest_path": str(digest_path),
        "starter_spec_path": str(starter_path),
        "template": template_info,
        "context": {
            "case_json_path": context_info["case_json_path"],
            "case_id": context_info["case_id"],
            "task_md_path": context_info["task_md_path"],
            "resources_found": context_info["resources"]["found"],
            "resources_path": context_info["resources"]["path"],
            "resources_probed": context_info["resources"]["probed_paths"],
            "footer_requested": context_info["footer_requested"],
            "output_contract": context_info["output_contract"],
        },
        "source_deck": source_info,
        "assets": assets_info,
        "warnings": warnings,
    }
