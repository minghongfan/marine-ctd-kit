import sys; sys.dont_write_bytecode = True
"""Dual-sync engine for OOXML chart XML caches and embedded .xlsx workbooks."""

import io
import math
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from core import normalize_value_str

try:
    import openpyxl as _openpyxl
except ImportError:
    _openpyxl = None

try:
    import lxml.etree as _lxml_etree
except ImportError:
    _lxml_etree = None

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_NS = "http://www.w3.org/XML/1998/namespace"

CHART_TYPE_TAGS = (
    "barChart",
    "bar3DChart",
    "lineChart",
    "line3DChart",
    "scatterChart",
    "areaChart",
    "area3DChart",
    "pieChart",
    "pie3DChart",
    "doughnutChart",
    "radarChart",
    "bubbleChart",
)


class FormulaCellProtectionError(Exception):
    """Raised when an edit attempts to overwrite an Excel formula cell."""

    def __init__(self, sheet_name: str, cell_ref: str, formula: str) -> None:
        self.sheet_name = sheet_name
        self.cell_ref = cell_ref
        self.formula = formula
        super().__init__(
            "Refusing to overwrite formula cell "
            + sheet_name
            + "!"
            + cell_ref
            + " (formula: ="
            + formula.lstrip("=")
            + ")"
        )


class ChartSyncError(Exception):
    """Raised when chart XML and embedded workbook synchronization fails."""


def extract_ns_map(xml_bytes: bytes) -> Dict[str, str]:
    """Extract (prefix -> uri) declarations from XML bytes without modifying them."""
    ns_map: Dict[str, str] = {}
    try:
        for _, pair in ET.iterparse(io.BytesIO(xml_bytes), events=("start-ns",)):
            prefix, uri = pair
            if prefix not in ns_map:
                ns_map[prefix] = uri
    except ET.ParseError:
        pass
    return ns_map


def serialize_xml_bytes(
    root: ET.Element,
    ns_map: Optional[Dict[str, str]] = None,
    default_ns: Optional[str] = None,
) -> bytes:
    """Serialize an ElementTree root with explicit, collision-free namespace prefixes."""
    merged: Dict[str, str] = {}
    if ns_map:
        for prefix, uri in ns_map.items():
            merged[prefix] = uri
    if default_ns is not None:
        merged[""] = default_ns
    for prefix, uri in merged.items():
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return data.replace(b"\r\n", b"\n")


def col_letters_to_idx(letters: str) -> int:
    """Convert Excel column letters (A, B, ..., AA) to 1-based integer index."""
    idx = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def idx_to_col_letters(idx: int) -> str:
    """Convert 1-based column index to Excel column letters."""
    chars: List[str] = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def parse_cell_ref(cell_ref: str) -> Tuple[str, int, str]:
    """Parse cell coordinate like '$B$3' -> ('B', 3, 'B3')."""
    cleaned = cell_ref.replace("$", "").strip()
    match = re.match(r"^([A-Za-z]+)([0-9]+)$", cleaned)
    if not match:
        raise ChartSyncError("Invalid Excel cell reference: " + cell_ref)
    col = match.group(1).upper()
    row = int(match.group(2))
    return col, row, col + str(row)


def parse_excel_range(formula: str) -> Tuple[str, List[str]]:
    """Parse an Excel range formula such as \"Sheet1!$B$2:$B$5\" into (sheet, [cell_coords])."""
    text = formula.strip()
    if "!" not in text:
        raise ChartSyncError("Excel chart formula missing sheet qualifier: " + formula)
    sheet_part, range_part = text.rsplit("!", 1)
    sheet_name = sheet_part.strip()
    if sheet_name.startswith("'") and sheet_name.endswith("'"):
        sheet_name = sheet_name[1:-1].replace("''", "'")

    range_clean = range_part.strip()
    if ":" in range_clean:
        start_s, end_s = range_clean.split(":", 1)
    else:
        start_s, end_s = range_clean, range_clean

    c1_str, r1, _ = parse_cell_ref(start_s)
    c2_str, r2, _ = parse_cell_ref(end_s)
    c1 = col_letters_to_idx(c1_str)
    c2 = col_letters_to_idx(c2_str)

    coords: List[str] = []
    if c1 == c2:
        step = 1 if r2 >= r1 else -1
        for r in range(r1, r2 + step, step):
            coords.append(idx_to_col_letters(c1) + str(r))
    elif r1 == r2:
        step = 1 if c2 >= c1 else -1
        for c in range(c1, c2 + step, step):
            coords.append(idx_to_col_letters(c) + str(r1))
    else:
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                coords.append(idx_to_col_letters(c) + str(r))
    return sheet_name, coords


def values_match(actual: Any, expected: Any) -> bool:
    """Compare values after str() normalization, tolerating canonical numeric formatting."""
    act_str = normalize_value_str(actual).strip()
    exp_str = normalize_value_str(expected).strip()
    if act_str == exp_str:
        return True
    try:
        a_num = float(act_str)
        e_num = float(exp_str)
        if math.isfinite(a_num) and math.isfinite(e_num):
            return math.isclose(a_num, e_num, rel_tol=1e-9, abs_tol=1e-12)
    except ValueError:
        pass
    return False


def _is_numeric_value(raw_val: Any, prefer_numeric: bool = False) -> Tuple[bool, str]:
    """Determine if a value should be stored numerically in Excel."""
    if isinstance(raw_val, bool):
        return False, normalize_value_str(raw_val)
    if isinstance(raw_val, (int, float)):
        if math.isfinite(float(raw_val)):
            return True, normalize_value_str(raw_val)
        return False, normalize_value_str(raw_val)
    s = normalize_value_str(raw_val).strip()
    if not s:
        return False, ""
    if prefer_numeric:
        try:
            num = float(s)
            if math.isfinite(num):
                return True, s
        except ValueError:
            return False, s
    return False, s


def _resolve_zip_target(source_part: str, rel_target: str) -> str:
    """Resolve a relative OOXML relationship target from source_part into a zip member path."""
    if rel_target.startswith("/"):
        return rel_target.lstrip("/")
    base_dir = posixpath.dirname(source_part)
    joined = posixpath.normpath(posixpath.join(base_dir, rel_target))
    return joined.lstrip("/")


def _read_shared_strings(zf: zipfile.ZipFile) -> List[str]:
    """Read xl/sharedStrings.xml into a list of strings (empty list if absent)."""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    items: List[str] = []
    for si in root.findall("{" + S_NS + "}si"):
        parts: List[str] = []
        for t_elem in si.iter("{" + S_NS + "}t"):
            if t_elem.text:
                parts.append(t_elem.text)
        items.append("".join(parts))
    return items


def _map_workbook_sheets(zf: zipfile.ZipFile) -> Dict[str, str]:
    """Map worksheet display names to zip member paths inside an embedded .xlsx archive."""
    if "xl/workbook.xml" not in zf.namelist():
        return {}
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rels_map: Dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in zf.namelist():
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rels_root.findall("{" + REL_NS + "}Relationship"):
            rid = rel.attrib.get("Id", "")
            target = rel.attrib.get("Target", "")
            if rid and target:
                rels_map[rid] = _resolve_zip_target("xl/workbook.xml", target)

    sheet_map: Dict[str, str] = {}
    sheets_el = wb_root.find("{" + S_NS + "}sheets")
    if sheets_el is not None:
        for idx, sh in enumerate(sheets_el.findall("{" + S_NS + "}sheet"), start=1):
            name = sh.attrib.get("name", "Sheet" + str(idx))
            rid = sh.attrib.get("{" + R_NS + "}id", "")
            part = rels_map.get(rid, "xl/worksheets/sheet" + str(idx) + ".xml")
            sheet_map[name] = part
    return sheet_map


def inspect_embedded_xlsx(xlsx_bytes: bytes) -> Dict[str, Any]:
    """Inspect an embedded .xlsx archive, cataloging all cell values and flagging formula cells."""
    sheets_info: Dict[str, Dict[str, Any]] = {}
    formula_cells: List[Dict[str, Any]] = []

    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        shared_strings = _read_shared_strings(zf)
        sheet_map = _map_workbook_sheets(zf)
        for sheet_name, sheet_part in sheet_map.items():
            if sheet_part not in zf.namelist():
                continue
            ws_root = ET.fromstring(zf.read(sheet_part))
            cells_data: Dict[str, Dict[str, Any]] = {}
            sheet_data = ws_root.find("{" + S_NS + "}sheetData")
            if sheet_data is not None:
                for row_el in sheet_data.findall("{" + S_NS + "}row"):
                    for c_el in row_el.findall("{" + S_NS + "}c"):
                        coord = c_el.attrib.get("r", "")
                        if not coord:
                            continue
                        cell_type = c_el.attrib.get("t", "n")
                        f_el = c_el.find("{" + S_NS + "}f")
                        v_el = c_el.find("{" + S_NS + "}v")
                        is_el = c_el.find("{" + S_NS + "}is")

                        value_str = ""
                        if cell_type == "s" and v_el is not None and v_el.text is not None:
                            try:
                                ss_idx = int(v_el.text.strip())
                                value_str = (
                                    shared_strings[ss_idx]
                                    if 0 <= ss_idx < len(shared_strings)
                                    else ""
                                )
                            except ValueError:
                                value_str = v_el.text
                        elif cell_type == "inlineStr" and is_el is not None:
                            t_parts = [
                                t.text for t in is_el.iter("{" + S_NS + "}t") if t.text is not None
                            ]
                            value_str = "".join(t_parts)
                        elif v_el is not None and v_el.text is not None:
                            value_str = v_el.text

                        is_formula = False
                        formula_text = ""
                        if f_el is not None:
                            is_formula = True
                            formula_text = (f_el.text or "").strip()
                            if not formula_text:
                                formula_text = f_el.attrib.get("t", "shared")
                        elif value_str.startswith("="):
                            is_formula = True
                            formula_text = value_str

                        cell_rec = {
                            "cell": coord,
                            "type": cell_type,
                            "value": value_str,
                            "is_formula": is_formula,
                            "formula": formula_text,
                        }
                        cells_data[coord] = cell_rec
                        if is_formula:
                            formula_cells.append(
                                {
                                    "sheet": sheet_name,
                                    "cell": coord,
                                    "formula": formula_text,
                                    "cached_value": value_str,
                                }
                            )
            sheets_info[sheet_name] = {
                "part": sheet_part,
                "cells": cells_data,
            }

    return {
        "sheets": sheets_info,
        "formula_cells": formula_cells,
        "formula_count": len(formula_cells),
    }


def _find_chart_series_nodes(chart_root: ET.Element) -> Tuple[str, List[ET.Element]]:
    """Locate the primary chart container tag and all its <c:ser> children."""
    plot_area = chart_root.find("{" + C_NS + "}chart/{" + C_NS + "}plotArea")
    if plot_area is None:
        return "unknown", []
    series_list: List[ET.Element] = []
    detected_type = "unknown"
    for child in list(plot_area):
        local = child.tag.split("}", 1)[-1]
        if local in CHART_TYPE_TAGS:
            if detected_type == "unknown":
                detected_type = local
            for ser in child.findall("{" + C_NS + "}ser"):
                series_list.append(ser)
    return detected_type, series_list


def _extract_cache_points(container: Optional[ET.Element]) -> Dict[str, Any]:
    """Extract formula and cached points from a <c:cat>, <c:val>, <c:xVal>, <c:yVal>, or <c:tx>."""
    if container is None:
        return {"formula": None, "cache_kind": None, "points": []}
    for ref_tag, cache_tag in (
        ("numRef", "numCache"),
        ("strRef", "strCache"),
    ):
        ref_el = container.find("{" + C_NS + "}" + ref_tag)
        if ref_el is not None:
            f_el = ref_el.find("{" + C_NS + "}f")
            formula = f_el.text.strip() if (f_el is not None and f_el.text) else None
            cache_el = ref_el.find("{" + C_NS + "}" + cache_tag)
            pts: List[Dict[str, Any]] = []
            if cache_el is not None:
                for pt in cache_el.findall("{" + C_NS + "}pt"):
                    idx_raw = pt.attrib.get("idx", "0")
                    v_el = pt.find("{" + C_NS + "}v")
                    pts.append(
                        {
                            "idx": int(idx_raw),
                            "value": v_el.text if (v_el is not None and v_el.text is not None) else "",
                        }
                    )
                pts.sort(key=lambda item: item["idx"])
            return {"formula": formula, "cache_kind": cache_tag, "points": pts}

    # Literal cache or direct <c:v>
    for lit_tag in ("numLit", "strLit"):
        lit_el = container.find("{" + C_NS + "}" + lit_tag)
        if lit_el is not None:
            pts = []
            for pt in lit_el.findall("{" + C_NS + "}pt"):
                v_el = pt.find("{" + C_NS + "}v")
                pts.append(
                    {
                        "idx": int(pt.attrib.get("idx", "0")),
                        "value": v_el.text if (v_el is not None and v_el.text is not None) else "",
                    }
                )
            pts.sort(key=lambda item: item["idx"])
            return {"formula": None, "cache_kind": lit_tag, "points": pts}

    v_direct = container.find("{" + C_NS + "}v")
    if v_direct is not None:
        return {
            "formula": None,
            "cache_kind": "direct_v",
            "points": [{"idx": 0, "value": v_direct.text or ""}],
        }
    return {"formula": None, "cache_kind": None, "points": []}


def find_chart_embedded_xlsx_part(
    pptx_zf: zipfile.ZipFile, chart_part: str
) -> Optional[str]:
    """Find the embedded .xlsx zip member path referenced by chart_part."""
    chart_dir = posixpath.dirname(chart_part)
    chart_name = posixpath.basename(chart_part)
    rels_part = posixpath.join(chart_dir, "_rels", chart_name + ".rels")
    if rels_part not in pptx_zf.namelist():
        return None
    rels_root = ET.fromstring(pptx_zf.read(rels_part))
    chart_root = ET.fromstring(pptx_zf.read(chart_part))
    ext_el = chart_root.find("{" + C_NS + "}externalData")
    ext_rid = ext_el.attrib.get("{" + R_NS + "}id") if ext_el is not None else None

    fallback_xlsx: Optional[str] = None
    for rel in rels_root.findall("{" + REL_NS + "}Relationship"):
        rid = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        rel_type = rel.attrib.get("Type", "")
        resolved = _resolve_zip_target(chart_part, target)
        if ext_rid and rid == ext_rid and resolved in pptx_zf.namelist():
            return resolved
        if (
            resolved.lower().endswith(".xlsx")
            or "package" in rel_type.lower()
            or "embeddings/" in resolved.lower()
        ) and resolved in pptx_zf.namelist():
            fallback_xlsx = resolved
    return fallback_xlsx


def inspect_chart_part(
    pptx_zf: zipfile.ZipFile, chart_part: str
) -> Dict[str, Any]:
    """Catalog a chart XML part and its linked embedded .xlsx workbook, flagging formula cells."""
    chart_bytes = pptx_zf.read(chart_part)
    chart_root = ET.fromstring(chart_bytes)
    chart_type, series_nodes = _find_chart_series_nodes(chart_root)
    xlsx_part = find_chart_embedded_xlsx_part(pptx_zf, chart_part)
    xlsx_info: Optional[Dict[str, Any]] = None
    if xlsx_part is not None:
        xlsx_info = inspect_embedded_xlsx(pptx_zf.read(xlsx_part))

    def _annotate_points(extracted: Dict[str, Any]) -> Dict[str, Any]:
        formula = extracted.get("formula")
        sheet_name: Optional[str] = None
        coords: List[str] = []
        if formula:
            try:
                sheet_name, coords = parse_excel_range(formula)
            except ChartSyncError:
                sheet_name, coords = None, []
        annotated_pts: List[Dict[str, Any]] = []
        for pt in extracted.get("points", []):
            idx = int(pt["idx"])
            cell_ref = coords[idx] if idx < len(coords) else None
            is_formula = False
            xlsx_val = None
            formula_expr = ""
            if xlsx_info and sheet_name and cell_ref:
                sh = xlsx_info["sheets"].get(sheet_name)
                if sh and cell_ref in sh["cells"]:
                    c_rec = sh["cells"][cell_ref]
                    is_formula = bool(c_rec["is_formula"])
                    xlsx_val = c_rec["value"]
                    formula_expr = c_rec["formula"]
            annotated_pts.append(
                {
                    "idx": idx,
                    "value": pt["value"],
                    "sheet": sheet_name,
                    "cell": cell_ref,
                    "xlsx_value": xlsx_val,
                    "is_formula": is_formula,
                    "formula": formula_expr,
                }
            )
        return {
            "formula": formula,
            "sheet": sheet_name,
            "cache_kind": extracted.get("cache_kind"),
            "points": annotated_pts,
        }

    series_catalog: List[Dict[str, Any]] = []
    for s_idx, ser in enumerate(series_nodes):
        tx_data = _annotate_points(_extract_cache_points(ser.find("{" + C_NS + "}tx")))
        cat_node = ser.find("{" + C_NS + "}cat")
        if cat_node is None:
            cat_node = ser.find("{" + C_NS + "}xVal")
        val_node = ser.find("{" + C_NS + "}val")
        if val_node is None:
            val_node = ser.find("{" + C_NS + "}yVal")
        cat_data = _annotate_points(_extract_cache_points(cat_node))
        val_data = _annotate_points(_extract_cache_points(val_node))
        series_name = ""
        if tx_data["points"]:
            series_name = str(tx_data["points"][0]["value"])
        series_catalog.append(
            {
                "series_index": s_idx,
                "name": series_name,
                "tx": tx_data,
                "categories": cat_data,
                "values": val_data,
            }
        )

    return {
        "chart_part": chart_part,
        "chart_type": chart_type,
        "embedded_xlsx_part": xlsx_part,
        "series": series_catalog,
        "formula_cells": xlsx_info["formula_cells"] if xlsx_info else [],
        "formula_count": xlsx_info["formula_count"] if xlsx_info else 0,
        "workbook": xlsx_info,
    }


def _set_cache_point(
    container: ET.Element, point_idx: int, new_str: str
) -> Tuple[Optional[str], str]:
    """Update a cached point inside a chart <c:cat>/<c:val>/<c:tx> element; return (old_val, formula)."""
    for ref_tag, cache_tag in (("numRef", "numCache"), ("strRef", "strCache")):
        ref_el = container.find("{" + C_NS + "}" + ref_tag)
        if ref_el is not None:
            f_el = ref_el.find("{" + C_NS + "}f")
            formula = f_el.text.strip() if (f_el is not None and f_el.text) else ""
            cache_el = ref_el.find("{" + C_NS + "}" + cache_tag)
            if cache_el is None:
                cache_el = ET.SubElement(ref_el, "{" + C_NS + "}" + cache_tag)
            old_val: Optional[str] = None
            target_pt: Optional[ET.Element] = None
            pts = cache_el.findall("{" + C_NS + "}pt")
            for pt in pts:
                if int(pt.attrib.get("idx", "-1")) == point_idx:
                    target_pt = pt
                    v_el = pt.find("{" + C_NS + "}v")
                    old_val = v_el.text if (v_el is not None and v_el.text is not None) else ""
                    break
            if target_pt is None:
                target_pt = ET.SubElement(
                    cache_el, "{" + C_NS + "}pt", {"idx": str(point_idx)}
                )
                v_el = ET.SubElement(target_pt, "{" + C_NS + "}v")
            else:
                v_el = target_pt.find("{" + C_NS + "}v")
                if v_el is None:
                    v_el = ET.SubElement(target_pt, "{" + C_NS + "}v")
            v_el.text = new_str
            # Update ptCount
            all_pts = cache_el.findall("{" + C_NS + "}pt")
            pt_count_el = cache_el.find("{" + C_NS + "}ptCount")
            if pt_count_el is None:
                pt_count_el = ET.Element("{" + C_NS + "}ptCount", {"val": str(len(all_pts))})
                cache_el.insert(0, pt_count_el)
            else:
                pt_count_el.attrib["val"] = str(max(len(all_pts), point_idx + 1))
            return old_val, formula

    v_direct = container.find("{" + C_NS + "}v")
    if v_direct is not None and point_idx == 0:
        old_val = v_direct.text or ""
        v_direct.text = new_str
        return old_val, ""

    raise ChartSyncError("Unsupported or empty chart cache container.")


def _find_or_create_xlsx_cell(
    ws_root: ET.Element, cell_coord: str
) -> ET.Element:
    """Locate <c r="COORD"> in worksheet XML, creating row/cell in sorted order if absent."""
    col_str, row_num, canonical = parse_cell_ref(cell_coord)
    col_idx = col_letters_to_idx(col_str)
    sheet_data = ws_root.find("{" + S_NS + "}sheetData")
    if sheet_data is None:
        sheet_data = ET.SubElement(ws_root, "{" + S_NS + "}sheetData")

    target_row: Optional[ET.Element] = None
    insert_row_pos = len(sheet_data)
    for idx, r_el in enumerate(list(sheet_data)):
        if r_el.tag != "{" + S_NS + "}row":
            continue
        r_val = int(r_el.attrib.get("r", "0"))
        if r_val == row_num:
            target_row = r_el
            break
        if r_val > row_num:
            insert_row_pos = idx
            break
    if target_row is None:
        target_row = ET.Element("{" + S_NS + "}row", {"r": str(row_num)})
        sheet_data.insert(insert_row_pos, target_row)

    insert_c_pos = len(target_row)
    for idx, c_el in enumerate(list(target_row)):
        if c_el.tag != "{" + S_NS + "}c":
            continue
        r_attr = c_el.attrib.get("r", "")
        if r_attr.upper() == canonical:
            return c_el
        try:
            other_col, _, _ = parse_cell_ref(r_attr)
            if col_letters_to_idx(other_col) > col_idx:
                insert_c_pos = idx
                break
        except ChartSyncError:
            continue

    new_c = ET.Element("{" + S_NS + "}c", {"r": canonical})
    target_row.insert(insert_c_pos, new_c)
    return new_c


def _update_xlsx_workbook_cells(
    xlsx_bytes: bytes,
    cell_updates: List[Dict[str, Any]],
) -> bytes:
    """Apply validated non-formula cell updates to an embedded .xlsx archive in memory."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        sheet_map = _map_workbook_sheets(zf)
        orig_names = zf.namelist()
        raw_parts: Dict[str, bytes] = {name: zf.read(name) for name in orig_names}
        infos: Dict[str, zipfile.ZipInfo] = {info.filename: info for info in zf.infolist()}

    # Parse sharedStrings if present
    has_shared = "xl/sharedStrings.xml" in raw_parts
    shared_root: Optional[ET.Element] = None
    shared_ns: Dict[str, str] = {}
    shared_list: List[str] = []
    if has_shared:
        shared_ns = extract_ns_map(raw_parts["xl/sharedStrings.xml"])
        shared_root = ET.fromstring(raw_parts["xl/sharedStrings.xml"])
        for si in shared_root.findall("{" + S_NS + "}si"):
            t_parts = [t.text for t in si.iter("{" + S_NS + "}t") if t.text is not None]
            shared_list.append("".join(t_parts))

    # Group updates by sheet part
    parsed_sheets: Dict[str, Tuple[ET.Element, Dict[str, str]]] = {}
    modified_parts = set()

    for upd in cell_updates:
        sheet_name = upd["sheet"]
        cell_coord = upd["cell"]
        raw_val = upd["raw_value"]
        prefer_numeric = bool(upd.get("prefer_numeric", False))

        if sheet_name not in sheet_map:
            raise ChartSyncError("Worksheet '" + sheet_name + "' not found in embedded .xlsx")
        sheet_part = sheet_map[sheet_name]
        if sheet_part not in parsed_sheets:
            sheet_bytes = raw_parts[sheet_part]
            parsed_sheets[sheet_part] = (
                ET.fromstring(sheet_bytes),
                extract_ns_map(sheet_bytes),
            )
        ws_root, _ = parsed_sheets[sheet_part]
        c_el = _find_or_create_xlsx_cell(ws_root, cell_coord)

        # Double-check formula protection right before mutation
        f_el = c_el.find("{" + S_NS + "}f")
        if f_el is not None:
            raise FormulaCellProtectionError(sheet_name, cell_coord, (f_el.text or "shared"))

        is_num, val_str = _is_numeric_value(raw_val, prefer_numeric=prefer_numeric)

        # Remove existing <v> and <is> while keeping style attribute 's'
        for tag_name in ("v", "is"):
            old_child = c_el.find("{" + S_NS + "}" + tag_name)
            if old_child is not None:
                c_el.remove(old_child)

        if is_num:
            if "t" in c_el.attrib:
                del c_el.attrib["t"]
            v_el = ET.SubElement(c_el, "{" + S_NS + "}v")
            v_el.text = val_str
        else:
            if has_shared and shared_root is not None:
                if val_str in shared_list:
                    ss_idx = shared_list.index(val_str)
                else:
                    ss_idx = len(shared_list)
                    shared_list.append(val_str)
                    si_el = ET.SubElement(shared_root, "{" + S_NS + "}si")
                    t_el = ET.SubElement(si_el, "{" + S_NS + "}t")
                    if val_str != val_str.strip():
                        t_el.attrib["{" + XML_NS + "}space"] = "preserve"
                    t_el.text = val_str
                    shared_root.attrib["uniqueCount"] = str(len(shared_list))
                    prev_count = int(shared_root.attrib.get("count", str(len(shared_list) - 1)))
                    shared_root.attrib["count"] = str(max(prev_count + 1, len(shared_list)))
                    modified_parts.add("xl/sharedStrings.xml")
                c_el.attrib["t"] = "s"
                v_el = ET.SubElement(c_el, "{" + S_NS + "}v")
                v_el.text = str(ss_idx)
            else:
                c_el.attrib["t"] = "inlineStr"
                is_el = ET.SubElement(c_el, "{" + S_NS + "}is")
                t_el = ET.SubElement(is_el, "{" + S_NS + "}t")
                if val_str != val_str.strip():
                    t_el.attrib["{" + XML_NS + "}space"] = "preserve"
                t_el.text = val_str

        modified_parts.add(sheet_part)

    # Re-serialize ONLY modified parts inside the .xlsx zip
    for sheet_part, (ws_root, ws_ns) in parsed_sheets.items():
        if sheet_part in modified_parts:
            ws_ns_clean = dict(ws_ns)
            ws_ns_clean["r"] = R_NS
            raw_parts[sheet_part] = serialize_xml_bytes(ws_root, ws_ns_clean, default_ns=S_NS)

    if "xl/sharedStrings.xml" in modified_parts and shared_root is not None:
        raw_parts["xl/sharedStrings.xml"] = serialize_xml_bytes(
            shared_root, shared_ns, default_ns=S_NS
        )

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w") as out_zf:
        for name in orig_names:
            orig_info = infos[name]
            new_info = zipfile.ZipInfo(filename=name, date_time=orig_info.date_time)
            new_info.compress_type = orig_info.compress_type
            new_info.external_attr = orig_info.external_attr
            out_zf.writestr(new_info, raw_parts[name])
    return out_buf.getvalue()


def apply_chart_edits_batch(
    chart_xml_bytes: bytes,
    xlsx_bytes: Optional[bytes],
    edits: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Apply a batch of chart + embedded .xlsx edits on the SAME chart shape_id in lockstep.

    Guarantees:
    - Strict refusal before mutation if ANY target cell is a formula cell (<f>).
    - All edits on the same shape_id are validated against the FINAL workbook & chart cache state.
    - Converts str(new) before cache writes and before final read-back verification.
    """
    chart_ns = extract_ns_map(chart_xml_bytes)
    chart_ns.setdefault("c", C_NS)
    chart_ns.setdefault("a", A_NS)
    chart_ns.setdefault("r", R_NS)

    chart_root = ET.fromstring(chart_xml_bytes)
    _, series_nodes = _find_chart_series_nodes(chart_root)
    if not series_nodes:
        raise ChartSyncError("Chart contains no <c:ser> series elements.")

    pre_xlsx_info = inspect_embedded_xlsx(xlsx_bytes) if xlsx_bytes is not None else None
    pre_formulas: Dict[Tuple[str, str], str] = {}
    if pre_xlsx_info:
        for fc in pre_xlsx_info["formula_cells"]:
            pre_formulas[(fc["sheet"], fc["cell"])] = fc["formula"]

    # Map every cell coordinate referenced by any series so direct cell edits also sync caches
    cell_to_chart_refs: Dict[Tuple[str, str], List[Tuple[ET.Element, int, str]]] = {}
    for ser in series_nodes:
        cat_node = ser.find("{" + C_NS + "}cat")
        if cat_node is None:
            cat_node = ser.find("{" + C_NS + "}xVal")
        val_node = ser.find("{" + C_NS + "}val")
        if val_node is None:
            val_node = ser.find("{" + C_NS + "}yVal")
        for kind, node in (
            ("tx", ser.find("{" + C_NS + "}tx")),
            ("cat", cat_node),
            ("val", val_node),
        ):
            if node is None:
                continue
            extracted = _extract_cache_points(node)
            formula = extracted.get("formula")
            if formula:
                try:
                    sh_name, coords = parse_excel_range(formula)
                    for p_idx, coord in enumerate(coords):
                        cell_to_chart_refs.setdefault((sh_name, coord), []).append(
                            (node, p_idx, kind)
                        )
                except ChartSyncError:
                    pass

    # Phase 1: Resolve all edits & enforce formula cell protection BEFORE any mutation
    resolved_plan: List[Dict[str, Any]] = []
    for edit in edits:
        target = str(edit.get("target", "val")).lower()
        new_raw = edit.get("new_value")
        if new_raw is None:
            raise ChartSyncError("Chart edit missing 'new_value'.")
        new_str = normalize_value_str(new_raw)
        expected_old = edit.get("expected_old")

        sheet_name: Optional[str] = None
        cell_coord: Optional[str] = None
        container_node: Optional[ET.Element] = None
        point_idx = int(edit.get("point_index", 0))
        series_idx = int(edit.get("series_index", 0))
        prefer_numeric = target == "val"

        if target == "cell":
            raw_ref = str(edit.get("cell_ref", "")).strip()
            if not raw_ref:
                raise ChartSyncError("Direct cell chart edit requires 'cell_ref'.")
            if "!" in raw_ref:
                sheet_name, coords = parse_excel_range(raw_ref)
                cell_coord = coords[0]
            else:
                if pre_xlsx_info and pre_xlsx_info["sheets"]:
                    sheet_name = edit.get("sheet") or next(iter(pre_xlsx_info["sheets"].keys()))
                else:
                    sheet_name = edit.get("sheet") or "Sheet1"
                _, _, cell_coord = parse_cell_ref(raw_ref)
            prefer_numeric = isinstance(new_raw, (int, float)) and not isinstance(new_raw, bool)
        else:
            if series_idx < 0 or series_idx >= len(series_nodes):
                raise ChartSyncError(
                    "series_index " + str(series_idx) + " out of range (count=" + str(len(series_nodes)) + ")"
                )
            ser = series_nodes[series_idx]
            if target == "val":
                container_node = ser.find("{" + C_NS + "}val")
                if container_node is None:
                    container_node = ser.find("{" + C_NS + "}yVal")
                prefer_numeric = True
            elif target == "cat":
                container_node = ser.find("{" + C_NS + "}cat")
                if container_node is None:
                    container_node = ser.find("{" + C_NS + "}xVal")
                prefer_numeric = isinstance(new_raw, (int, float)) and not isinstance(new_raw, bool)
            elif target == "series_name":
                container_node = ser.find("{" + C_NS + "}tx")
                point_idx = 0
                prefer_numeric = False
            else:
                raise ChartSyncError("Unsupported chart edit target: " + target)

            if container_node is None:
                raise ChartSyncError(
                    "Chart series " + str(series_idx) + " has no '" + target + "' container."
                )

            extracted = _extract_cache_points(container_node)
            formula = extracted.get("formula")
            if edit.get("cell_ref"):
                raw_ref = str(edit["cell_ref"]).strip()
                if "!" in raw_ref:
                    sheet_name, coords = parse_excel_range(raw_ref)
                    cell_coord = coords[0]
                else:
                    if formula:
                        sheet_name, _ = parse_excel_range(formula)
                    elif pre_xlsx_info and pre_xlsx_info["sheets"]:
                        sheet_name = next(iter(pre_xlsx_info["sheets"].keys()))
                    else:
                        sheet_name = "Sheet1"
                    _, _, cell_coord = parse_cell_ref(raw_ref)
            elif formula:
                sheet_name, coords = parse_excel_range(formula)
                if point_idx < 0 or point_idx >= len(coords):
                    raise ChartSyncError(
                        "point_index "
                        + str(point_idx)
                        + " out of range for formula "
                        + formula
                        + " (len="
                        + str(len(coords))
                        + ")"
                    )
                cell_coord = coords[point_idx]

        # Enforce strict formula cell refusal BEFORE any mutation!
        if sheet_name and cell_coord and (sheet_name, cell_coord) in pre_formulas:
            raise FormulaCellProtectionError(
                sheet_name, cell_coord, pre_formulas[(sheet_name, cell_coord)]
            )

        resolved_plan.append(
            {
                "target": target,
                "series_index": series_idx,
                "point_index": point_idx,
                "container_node": container_node,
                "sheet": sheet_name,
                "cell": cell_coord,
                "raw_value": new_raw,
                "new_str": new_str,
                "expected_old": expected_old,
                "prefer_numeric": prefer_numeric,
            }
        )

    # Phase 2: Apply all edits in sequence to in-memory chart XML & collect xlsx updates
    applied_records: List[Dict[str, Any]] = []
    xlsx_updates: List[Dict[str, Any]] = []
    final_expected_cells: Dict[Tuple[str, str], str] = {}
    final_expected_chart: Dict[Tuple[int, str, int], str] = {}

    # Track live workbook cell values during sequential application (for chained expected_old checks)
    live_cell_vals: Dict[Tuple[str, str], str] = {}
    if pre_xlsx_info:
        for sh_name, sh_data in pre_xlsx_info["sheets"].items():
            for c_coord, c_rec in sh_data["cells"].items():
                live_cell_vals[(sh_name, c_coord)] = c_rec["value"]

    for item in resolved_plan:
        target = item["target"]
        new_str = item["new_str"]
        expected_old = item["expected_old"]
        sheet_name = item["sheet"]
        cell_coord = item["cell"]
        old_val: Optional[str] = None

        if target == "cell":
            assert sheet_name is not None and cell_coord is not None
            old_val = live_cell_vals.get((sheet_name, cell_coord), "")
            if expected_old is not None and not values_match(old_val, expected_old):
                raise ChartSyncError(
                    "expected_old mismatch on "
                    + sheet_name
                    + "!"
                    + cell_coord
                    + ": expected '"
                    + normalize_value_str(expected_old)
                    + "', found '"
                    + normalize_value_str(old_val)
                    + "'"
                )
            # Also sync any chart cache referencing this cell!
            for ref_node, ref_p_idx, ref_kind in cell_to_chart_refs.get(
                (sheet_name, cell_coord), []
            ):
                _set_cache_point(ref_node, ref_p_idx, new_str)
                # Find series index for ref_node to record final expectation
                for s_i, s_el in enumerate(series_nodes):
                    if ref_node in list(s_el):
                        final_expected_chart[(s_i, ref_kind, ref_p_idx)] = new_str
        else:
            container_node = item["container_node"]
            assert container_node is not None
            # Check current cache value before overwriting
            cur_pts = _extract_cache_points(container_node)["points"]
            cur_val = ""
            for pt in cur_pts:
                if int(pt["idx"]) == item["point_index"]:
                    cur_val = str(pt["value"])
                    break
            if expected_old is not None and not values_match(cur_val, expected_old):
                raise ChartSyncError(
                    "expected_old mismatch on chart series="
                    + str(item["series_index"])
                    + " target="
                    + target
                    + " point="
                    + str(item["point_index"])
                    + ": expected '"
                    + normalize_value_str(expected_old)
                    + "', found '"
                    + cur_val
                    + "'"
                )
            old_val, _ = _set_cache_point(container_node, item["point_index"], new_str)
            final_expected_chart[(item["series_index"], target, item["point_index"])] = new_str

            # If this cell is shared across multiple series (e.g., category axis shared by all series),
            # sync all sibling chart caches referencing the same Excel cell!
            if sheet_name and cell_coord:
                for ref_node, ref_p_idx, ref_kind in cell_to_chart_refs.get(
                    (sheet_name, cell_coord), []
                ):
                    if ref_node is not container_node or ref_p_idx != item["point_index"]:
                        _set_cache_point(ref_node, ref_p_idx, new_str)
                        for s_i, s_el in enumerate(series_nodes):
                            if ref_node in list(s_el):
                                final_expected_chart[(s_i, ref_kind, ref_p_idx)] = new_str

        if sheet_name and cell_coord and xlsx_bytes is not None:
            xlsx_updates.append(
                {
                    "sheet": sheet_name,
                    "cell": cell_coord,
                    "raw_value": item["raw_value"],
                    "prefer_numeric": item["prefer_numeric"],
                }
            )
            live_cell_vals[(sheet_name, cell_coord)] = new_str
            final_expected_cells[(sheet_name, cell_coord)] = new_str

        applied_records.append(
            {
                "target": target,
                "series_index": item["series_index"],
                "point_index": item["point_index"],
                "sheet": sheet_name,
                "cell": cell_coord,
                "old_value": old_val,
                "new_value_str": new_str,
            }
        )

    new_chart_bytes = serialize_xml_bytes(chart_root, chart_ns)
    new_xlsx_bytes = (
        _update_xlsx_workbook_cells(xlsx_bytes, xlsx_updates)
        if (xlsx_bytes is not None and xlsx_updates)
        else xlsx_bytes
    )

    # Phase 3: Final-state validation against BOTH final chart XML AND final embedded .xlsx
    verify_root = ET.fromstring(new_chart_bytes)
    _, verify_series = _find_chart_series_nodes(verify_root)
    for (s_idx, kind, p_idx), exp_str in final_expected_chart.items():
        ser = verify_series[s_idx]
        if kind == "val":
            node = ser.find("{" + C_NS + "}val")
            if node is None:
                node = ser.find("{" + C_NS + "}yVal")
        elif kind == "cat":
            node = ser.find("{" + C_NS + "}cat")
            if node is None:
                node = ser.find("{" + C_NS + "}xVal")
        else:
            node = ser.find("{" + C_NS + "}tx")
        pts = _extract_cache_points(node)["points"]
        found = None
        for pt in pts:
            if int(pt["idx"]) == p_idx:
                found = pt["value"]
                break
        if found is None or not values_match(found, exp_str):
            raise ChartSyncError(
                "Final chart XML verification failed for series="
                + str(s_idx)
                + " kind="
                + kind
                + " point="
                + str(p_idx)
                + ": expected '"
                + exp_str
                + "', got '"
                + str(found)
                + "'"
            )

    if new_xlsx_bytes is not None:
        post_xlsx_info = inspect_embedded_xlsx(new_xlsx_bytes)
        for (sh_name, c_coord), exp_str in final_expected_cells.items():
            sh_data = post_xlsx_info["sheets"].get(sh_name, {})
            cell_rec = sh_data.get("cells", {}).get(c_coord)
            actual_val = cell_rec["value"] if cell_rec else None
            if actual_val is None or not values_match(actual_val, exp_str):
                raise ChartSyncError(
                    "Final embedded .xlsx verification failed for "
                    + sh_name
                    + "!"
                    + c_coord
                    + ": expected '"
                    + exp_str
                    + "', got '"
                    + str(actual_val)
                    + "'"
                )
        # Verify ALL pre-existing formula cells survived completely intact
        post_formulas = {
            (fc["sheet"], fc["cell"]): fc["formula"]
            for fc in post_xlsx_info["formula_cells"]
        }
        for key, orig_formula in pre_formulas.items():
            if post_formulas.get(key) != orig_formula:
                raise ChartSyncError(
                    "Formula cell integrity check failed for " + key[0] + "!" + key[1]
                )

    return {
        "chart_xml_bytes": new_chart_bytes,
        "xlsx_bytes": new_xlsx_bytes,
        "applied": applied_records,
        "final_expected_cells": {
            k[0] + "!" + k[1]: v for k, v in final_expected_cells.items()
        },
        "final_expected_chart_count": len(final_expected_chart),
        "formula_cells_preserved": len(pre_formulas),
    }
