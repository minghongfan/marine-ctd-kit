import sys; sys.dont_write_bytecode = True
"""Independent pure-stdlib OOXML auditor for bathymetry-deck-fit output decks."""

import argparse
import csv
import json
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import atomic_write_json, load_json_safe, validate_safe_path
from core.template_probe import (
    DEFAULT_CLR_MAP,
    DEFAULT_CLR_SCHEME,
    EMU_PER_PT,
    NS,
    _extract_bg_color,
    _extract_xfrm,
    _parse_clr_map,
    _parse_rels,
    _parse_theme_scheme,
    compute_template_part_hashes,
    compute_wcag_contrast,
    is_dark_background,
    probe_template_pptx,
    read_image_dimensions,
    resolve_ooxml_color,
)

MAX_IMAGE_ASPECT_DISTORTION = 0.05
WCAG_NORMAL_MIN = 4.5
WCAG_LARGE_MIN = 3.0
TITLE_SHRINK_MIN_PT = 14.0
TITLE_SHRINK_MAX_PT = 28.0


def _estimate_wrapped_lines(text: str, font_pt: float, usable_width_pt: float) -> int:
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
        cur = 0
        lines = 1
        for word in words:
            wlen = len(word)
            if wlen > max_chars:
                if cur > 0:
                    lines += 1
                    cur = 0
                extra = (wlen - 1) // max_chars
                lines += extra
                cur = wlen - extra * max_chars
            elif cur == 0:
                cur = wlen
            elif cur + 1 + wlen <= max_chars:
                cur += 1 + wlen
            else:
                lines += 1
                cur = wlen
        total_lines += lines
    return total_lines


def _ordered_slide_paths(zf: zipfile.ZipFile) -> List[str]:
    pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
    pres_rels = _parse_rels(zf, "ppt/presentation.xml")
    paths: List[str] = []
    for sid in pres_root.findall("p:sldIdLst/p:sldId", NS):
        rid = sid.attrib.get("{%s}id" % NS["r"])
        if rid and rid in pres_rels:
            paths.append(pres_rels[rid])
    if not paths:
        paths = sorted(
            n for n in zf.namelist()
            if re.match(r"^ppt/slides/slide\d+\.xml$", n)
        )
    return paths


def _resolve_slide_context(
    zf: zipfile.ZipFile,
    slide_path: str,
    sroot: ET.Element,
    layout_by_part: Dict[str, Dict[str, Any]],
    master_by_part: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Resolve slide background hex, theme color scheme/map, and layout metadata."""
    srels = _parse_rels(zf, slide_path)
    layout_part = ""
    for target in srels.values():
        if target.startswith("ppt/slideLayouts/") and target.endswith(".xml"):
            layout_part = target
            break

    layout_info = layout_by_part.get(layout_part, {})
    master_part = ""
    if layout_part:
        lrels = _parse_rels(zf, layout_part)
        for target in lrels.values():
            if target.startswith("ppt/slideMasters/") and target.endswith(".xml"):
                master_part = target
                break

    master_info = master_by_part.get(master_part, {})
    clr_scheme = dict(master_info.get("color_scheme", DEFAULT_CLR_SCHEME))
    clr_map = dict(master_info.get("color_map", DEFAULT_CLR_MAP))
    if layout_part and layout_part in zf.namelist():
        lroot = ET.fromstring(zf.read(layout_part))
        clr_map = _parse_clr_map(lroot, clr_map)
    clr_map = _parse_clr_map(sroot, clr_map)

    slide_bg = _extract_bg_color(sroot, clr_scheme, clr_map)
    if slide_bg is None:
        slide_bg = layout_info.get("background_hex") or master_info.get("background_hex") or "#FFFFFF"

    return {
        "layout_part": layout_part,
        "layout_info": layout_info,
        "background_hex": slide_bg,
        "theme_tone": "dark" if is_dark_background(slide_bg) else "light",
        "clr_scheme": clr_scheme,
        "clr_map": clr_map,
        "srels": srels,
    }


def _extract_run_color_and_size(
    run_elem: ET.Element,
    p_elem: ET.Element,
    clr_scheme: Dict[str, str],
    clr_map: Dict[str, str],
    inherited_pt: float,
) -> Tuple[str, float, bool, bool]:
    """Return (fg_hex, font_pt, is_bold, has_explicit_sz)."""
    rpr = run_elem.find("a:rPr", NS)
    ppr_def = p_elem.find("a:pPr/a:defRPr", NS)

    fg_hex: Optional[str] = None
    for node in (rpr, ppr_def):
        if node is None:
            continue
        solid = node.find("a:solidFill", NS)
        if solid is not None:
            fg_hex = resolve_ooxml_color(solid, clr_scheme, clr_map)
            if fg_hex is not None:
                break
    if fg_hex is None:
        tx1_key = clr_map.get("tx1", "dk1")
        fg_hex = "#" + clr_scheme.get(tx1_key, "000000")

    has_explicit_sz = False
    font_pt = float(inherited_pt)
    if rpr is not None and "sz" in rpr.attrib:
        try:
            font_pt = float(int(rpr.attrib["sz"])) / 100.0
            has_explicit_sz = True
        except ValueError:
            pass
    elif ppr_def is not None and "sz" in ppr_def.attrib:
        try:
            font_pt = float(int(ppr_def.attrib["sz"])) / 100.0
        except ValueError:
            pass

    is_bold = False
    if rpr is not None and rpr.attrib.get("b") in ("1", "true"):
        is_bold = True
    return (fg_hex, font_pt, is_bold, has_explicit_sz)


def _extract_tables_from_slide(sroot: ET.Element) -> List[Dict[str, Any]]:
    tables: List[Dict[str, Any]] = []
    sp_tree = sroot.find("p:cSld/p:spTree", NS)
    if sp_tree is None:
        return tables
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
            tables.append({"headers": parsed_rows[0], "rows": parsed_rows[1:]})
    return tables


def _extract_body_paragraphs(sroot: ET.Element) -> List[str]:
    paras: List[str] = []
    sp_tree = sroot.find("p:cSld/p:spTree", NS)
    if sp_tree is None:
        return paras
    for sp in sp_tree.findall("p:sp", NS):
        ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
        ph_type = ph.attrib.get("type", "").lower() if ph is not None else ""
        if ph_type in ("title", "ctrtitle", "ftr", "dt", "sldnum"):
            continue
        for p_elem in sp.findall("p:txBody/a:p", NS):
            txt = "".join(t.text or "" for t in p_elem.findall(".//a:t", NS)).strip()
            if txt:
                paras.append(txt)
    return paras


def _load_expected_table_rows(
    table_spec: Dict[str, Any], base_dir: Optional[Path] = None
) -> Optional[List[List[str]]]:
    if table_spec.get("source_csv"):
        csv_path = validate_safe_path(
            table_spec["source_csv"], base_dir=base_dir, allow_missing=False
        )
        with open(str(csv_path), "r", encoding="utf-8", newline="") as fh:
            parsed = list(csv.reader(fh))
        return [[str(c).strip() for c in r] for r in parsed[1:]]
    if table_spec.get("source_rows") is not None:
        return [[str(c).strip() for c in r] for r in table_spec["source_rows"]]
    if table_spec.get("rows") is not None:
        return [[str(c).strip() for c in r] for r in table_spec["rows"]]
    return None


def audit_deck(
    template_path: Union[str, Path],
    output_pptx_path: Union[str, Path],
    spec: Optional[Dict[str, Any]] = None,
    case_id: Optional[str] = None,
    footer_requested: Optional[bool] = None,
    base_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Run all independent OOXML structural, visual, and source-binding audits."""
    tmpl_resolved = validate_safe_path(template_path, allow_missing=False)
    out_resolved = validate_safe_path(output_pptx_path, allow_missing=False)

    tmpl_info = probe_template_pptx(tmpl_resolved)
    tmpl_hashes = dict(tmpl_info["preserved_part_sha256"])
    out_hashes = compute_template_part_hashes(out_resolved)

    layout_by_part = {
        lay["part_path"]: lay for lay in tmpl_info.get("layouts", [])
    }
    master_by_part = {
        m["part_path"]: m for m in tmpl_info.get("masters", [])
    }

    eff_case_id = case_id
    if eff_case_id is None and isinstance(spec, dict):
        eff_case_id = spec.get("case_id")

    eff_footer_req = footer_requested
    if eff_footer_req is None:
        if isinstance(spec, dict) and isinstance(spec.get("footer"), dict):
            eff_footer_req = bool(spec["footer"].get("enabled", False))
        else:
            eff_footer_req = False

    violations: List[Dict[str, Any]] = []
    warnings: List[str] = []
    checks: Dict[str, Dict[str, Any]] = {
        "master_layout_theme_sha256": {"passed": True, "details": {}},
        "placeholder_xfrm": {"passed": True, "checked": 0},
        "unused_empty_placeholders": {"passed": True, "empty_found": 0},
        "autofit_ban": {"passed": True, "autofit_tags_found": 0},
        "title_wrap_and_shrink": {"passed": True, "titles_checked": 0},
        "wcag_contrast": {
            "passed": True,
            "runs_checked": 0,
            "light_slides": 0,
            "dark_slides": 0,
        },
        "image_aspect_ratio": {"passed": True, "images_checked": 0},
        "cover_case_id_leak": {"passed": True, "cover_slides_checked": 0},
        "row_binding": {"passed": True, "tables_checked": 0, "lists_checked": 0},
        "footer_policy": {"passed": True, "footer_requested": bool(eff_footer_req)},
    }

    def _fail(check_name: str, slide_num: Optional[int], message: str, **extra: Any) -> None:
        checks[check_name]["passed"] = False
        entry: Dict[str, Any] = {
            "check": check_name,
            "slide_number": slide_num,
            "message": message,
        }
        entry.update(extra)
        violations.append(entry)

    # Check 1: Exact SHA-256 byte identity of masters, layouts, and themes
    missing_parts = sorted(set(tmpl_hashes.keys()) - set(out_hashes.keys()))
    extra_parts = sorted(set(out_hashes.keys()) - set(tmpl_hashes.keys()))
    modified_parts = sorted(
        k for k in set(tmpl_hashes.keys()) & set(out_hashes.keys())
        if tmpl_hashes[k] != out_hashes[k]
    )
    checks["master_layout_theme_sha256"]["details"] = {
        "template_parts": len(tmpl_hashes),
        "output_parts": len(out_hashes),
        "missing": missing_parts,
        "extra": extra_parts,
        "modified": modified_parts,
    }
    if missing_parts or extra_parts or modified_parts:
        _fail(
            "master_layout_theme_sha256",
            None,
            "Template master/layout/theme SHA-256 mismatch (missing=%s, extra=%s, modified=%s)"
            % (missing_parts, extra_parts, modified_parts),
        )

    slides_spec = spec.get("slides", []) if isinstance(spec, dict) else []
    spec_base = Path(base_dir) if base_dir is not None else None

    with zipfile.ZipFile(str(out_resolved), "r") as zf:
        slide_paths = _ordered_slide_paths(zf)
        if not slide_paths:
            _fail("placeholder_xfrm", None, "Output PPTX contains zero slides")

        for s_idx, spath in enumerate(slide_paths):
            slide_num = s_idx + 1
            if spath not in zf.namelist():
                _fail("placeholder_xfrm", slide_num, "Missing slide XML part: %s" % spath)
                continue

            sroot = ET.fromstring(zf.read(spath))
            ctx = _resolve_slide_context(
                zf, spath, sroot, layout_by_part, master_by_part
            )
            slide_bg = ctx["background_hex"]
            if ctx["theme_tone"] == "dark":
                checks["wcag_contrast"]["dark_slides"] += 1
            else:
                checks["wcag_contrast"]["light_slides"] += 1

            s_spec = slides_spec[s_idx] if s_idx < len(slides_spec) else {}
            is_cover = (
                s_idx == 0
                or str(s_spec.get("role", "")).lower() == "cover"
                or "cover" in str(ctx["layout_info"].get("name", "")).lower()
            )

            # Check 4: Zero autofit tags anywhere on slide
            norm_autofits = sroot.findall(".//a:normAutofit", NS)
            sp_autofits = sroot.findall(".//a:spAutoFit", NS)
            af_count = len(norm_autofits) + len(sp_autofits)
            if af_count > 0:
                checks["autofit_ban"]["autofit_tags_found"] += af_count
                _fail(
                    "autofit_ban",
                    slide_num,
                    "Forbidden autofit tags detected on slide %d (normAutofit=%d, spAutoFit=%d)"
                    % (slide_num, len(norm_autofits), len(sp_autofits)),
                )

            sp_tree = sroot.find("p:cSld/p:spTree", NS)
            layout_phs = ctx["layout_info"].get("placeholders", [])

            if sp_tree is not None:
                # Inspect all <p:sp> shapes (placeholders + text shapes)
                for sp in sp_tree.findall("p:sp", NS):
                    c_nv = sp.find("p:nvSpPr/p:cNvPr", NS)
                    sp_name = c_nv.attrib.get("name", "Shape") if c_nv is not None else "Shape"
                    ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
                    is_ph = ph is not None
                    ph_type = ph.attrib.get("type", "body").lower() if is_ph else ""
                    ph_idx = ph.attrib.get("idx") if is_ph else None

                    all_text = "".join(
                        (t.text or "") for t in sp.findall(".//a:t", NS)
                    ).strip()

                    # Check 10: Footer policy
                    if is_ph and ph_type in ("ftr", "dt", "sldnum"):
                        if not eff_footer_req:
                            _fail(
                                "footer_policy",
                                slide_num,
                                "Unrequested footer/header placeholder %r (type=%s) present on slide %d"
                                % (sp_name, ph_type, slide_num),
                                placeholder_name=sp_name,
                                placeholder_type=ph_type,
                            )

                    # Check 3: Unused empty placeholders (explicitly including empty Title 1)
                    if is_ph and not all_text:
                        checks["unused_empty_placeholders"]["empty_found"] += 1
                        _fail(
                            "unused_empty_placeholders",
                            slide_num,
                            "Unused empty placeholder %r (type=%s) left on slide %d"
                            % (sp_name, ph_type, slide_num),
                            placeholder_name=sp_name,
                            placeholder_type=ph_type,
                        )
                        continue

                    # Check 2: Explicit <p:spPr><a:xfrm> on every populated placeholder
                    geom = _extract_xfrm(sp)
                    if is_ph:
                        checks["placeholder_xfrm"]["checked"] += 1
                        if geom is None or geom["width"] <= 0 or geom["height"] <= 0:
                            _fail(
                                "placeholder_xfrm",
                                slide_num,
                                "Populated placeholder %r (type=%s) lacks explicit <p:spPr><a:xfrm>"
                                % (sp_name, ph_type),
                                placeholder_name=sp_name,
                            )

                    # Find matching layout placeholder metadata for inherited font pt
                    inherited_pt = 18.0
                    if is_ph:
                        for lph in layout_phs:
                            if ph_idx is not None and str(lph.get("idx")) == str(ph_idx):
                                inherited_pt = float(lph.get("inherited_font_pt", 18.0))
                                break
                            if str(lph.get("type", "")).lower() == ph_type:
                                inherited_pt = float(lph.get("inherited_font_pt", 18.0))
                                break
                        else:
                            if ph_type in ("title", "ctrtitle"):
                                inherited_pt = 28.0

                    # Check 5: Smart title wrapping & conditional shrink
                    if is_ph and ph_type in ("title", "ctrtitle") and all_text:
                        checks["title_wrap_and_shrink"]["titles_checked"] += 1
                        body_pr = sp.find("p:txBody/a:bodyPr", NS)
                        wrap_attr = body_pr.attrib.get("wrap", "square") if body_pr is not None else "square"
                        anchor_attr = body_pr.attrib.get("anchor", "t") if body_pr is not None else "t"
                        if wrap_attr == "none":
                            _fail(
                                "title_wrap_and_shrink",
                                slide_num,
                                "Title placeholder %r has word_wrap disabled (wrap='none')"
                                % sp_name,
                            )

                        explicit_sizes: List[float] = []
                        for r_elem in sp.findall("p:txBody/a:p/a:r", NS):
                            rpr = r_elem.find("a:rPr", NS)
                            if rpr is not None and "sz" in rpr.attrib:
                                try:
                                    explicit_sizes.append(float(int(rpr.attrib["sz"])) / 100.0)
                                except ValueError:
                                    pass

                        was_shrunk = False
                        min_sz = inherited_pt
                        max_sz = inherited_pt
                        if explicit_sizes:
                            min_sz = min(explicit_sizes)
                            max_sz = max(explicit_sizes)
                            was_shrunk = min_sz < (inherited_pt - 0.5)

                        if was_shrunk:
                            if min_sz < TITLE_SHRINK_MIN_PT or max_sz > TITLE_SHRINK_MAX_PT:
                                _fail(
                                    "title_wrap_and_shrink",
                                    slide_num,
                                    "Shrunk title font %.1f pt is outside required 14-28 pt band"
                                    % min_sz,
                                )
                            if anchor_attr != "ctr":
                                _fail(
                                    "title_wrap_and_shrink",
                                    slide_num,
                                    "Shrunk title on slide %d must use MSO_ANCHOR.MIDDLE (anchor='ctr', got %r)"
                                    % (slide_num, anchor_attr),
                                )
                            if geom is not None:
                                usable_w = max(48.0, (geom["width"] - 0.16 * 914400) / float(EMU_PER_PT))
                                usable_h = max(18.0, (geom["height"] - 0.08 * 914400) / float(EMU_PER_PT))
                                base_lines = _estimate_wrapped_lines(all_text, inherited_pt, usable_w)
                                base_req_h = base_lines * inherited_pt * 1.22
                                if base_req_h <= usable_h * 0.90:
                                    _fail(
                                        "title_wrap_and_shrink",
                                        slide_num,
                                        "Short title %r was unnecessarily shrunk from inherited %.1f pt to %.1f pt"
                                        % (all_text[:48], inherited_pt, min_sz),
                                    )
                        elif geom is not None:
                            usable_w = max(48.0, (geom["width"] - 0.16 * 914400) / float(EMU_PER_PT))
                            usable_h = max(18.0, (geom["height"] - 0.08 * 914400) / float(EMU_PER_PT))
                            base_lines = _estimate_wrapped_lines(all_text, inherited_pt, usable_w)
                            base_req_h = base_lines * inherited_pt * 1.22
                            if base_req_h > usable_h * 1.08:
                                _fail(
                                    "title_wrap_and_shrink",
                                    slide_num,
                                    "Overflowing title on slide %d was not shrunk into 14-28 pt with MSO_ANCHOR.MIDDLE"
                                    % slide_num,
                                )

                    # Check 6: WCAG contrast on shape text runs
                    sp_solid = sp.find("p:spPr/a:solidFill", NS)
                    eff_bg = resolve_ooxml_color(
                        sp_solid, ctx["clr_scheme"], ctx["clr_map"]
                    ) or slide_bg
                    for p_elem in sp.findall("p:txBody/a:p", NS):
                        for r_elem in p_elem.findall("a:r", NS):
                            r_txt = "".join(
                                (t.text or "") for t in r_elem.findall("a:t", NS)
                            ).strip()
                            if not r_txt:
                                continue
                            fg_hex, font_pt, is_bold, _ = _extract_run_color_and_size(
                                r_elem, p_elem, ctx["clr_scheme"], ctx["clr_map"], inherited_pt
                            )
                            ratio = compute_wcag_contrast(fg_hex, eff_bg)
                            is_large = font_pt >= 18.0 or (is_bold and font_pt >= 14.0)
                            min_req = WCAG_LARGE_MIN if is_large else WCAG_NORMAL_MIN
                            checks["wcag_contrast"]["runs_checked"] += 1
                            if ratio < min_req:
                                _fail(
                                    "wcag_contrast",
                                    slide_num,
                                    "WCAG contrast failure on %s slide %d shape %r: fg=%s bg=%s ratio=%.2f < %.1f"
                                    % (ctx["theme_tone"], slide_num, sp_name, fg_hex, eff_bg, ratio, min_req),
                                    fg=fg_hex,
                                    bg=eff_bg,
                                    ratio=round(ratio, 2),
                                )

                # Check 6 (continued): WCAG contrast on table cells
                for gf in sp_tree.findall("p:graphicFrame", NS):
                    tbl = gf.find(".//a:tbl", NS)
                    if tbl is None:
                        continue
                    col_counts = []
                    for tr in tbl.findall("a:tr", NS):
                        tcs = tr.findall("a:tc", NS)
                        col_counts.append(len(tcs))
                        for tc in tcs:
                            tc_solid = tc.find("a:tcPr/a:solidFill", NS)
                            cell_bg = resolve_ooxml_color(
                                tc_solid, ctx["clr_scheme"], ctx["clr_map"]
                            ) or slide_bg
                            for p_elem in tc.findall("a:txBody/a:p", NS):
                                for r_elem in p_elem.findall("a:r", NS):
                                    r_txt = "".join(
                                        (t.text or "") for t in r_elem.findall("a:t", NS)
                                    ).strip()
                                    if not r_txt:
                                        continue
                                    fg_hex, font_pt, is_bold, _ = _extract_run_color_and_size(
                                        r_elem, p_elem, ctx["clr_scheme"], ctx["clr_map"], 12.0
                                    )
                                    ratio = compute_wcag_contrast(fg_hex, cell_bg)
                                    is_large = font_pt >= 18.0 or (is_bold and font_pt >= 14.0)
                                    min_req = WCAG_LARGE_MIN if is_large else WCAG_NORMAL_MIN
                                    checks["wcag_contrast"]["runs_checked"] += 1
                                    if ratio < min_req:
                                        _fail(
                                            "wcag_contrast",
                                            slide_num,
                                            "WCAG table cell contrast failure on slide %d: fg=%s bg=%s ratio=%.2f < %.1f"
                                            % (slide_num, fg_hex, cell_bg, ratio, min_req),
                                        )
                    if col_counts and len(set(col_counts)) > 1:
                        _fail(
                            "row_binding",
                            slide_num,
                            "Inconsistent table column counts on slide %d: %s"
                            % (slide_num, col_counts),
                        )

                # Check 7: Image aspect distortion <= 5%
                for pic in sp_tree.findall("p:pic", NS):
                    c_nv = pic.find("p:nvPicPr/p:cNvPr", NS)
                    pic_name = c_nv.attrib.get("name", "Picture") if c_nv is not None else "Picture"
                    geom = _extract_xfrm(pic)
                    ph = pic.find("p:nvPicPr/p:nvPr/p:ph", NS)
                    if ph is not None:
                        checks["placeholder_xfrm"]["checked"] += 1
                    if geom is None or geom["width"] <= 0 or geom["height"] <= 0:
                        _fail(
                            "image_aspect_ratio",
                            slide_num,
                            "Picture %r lacks valid <p:spPr><a:xfrm>" % pic_name,
                        )
                        continue
                    blip = pic.find(".//a:blip", NS)
                    if blip is None:
                        continue
                    rid = blip.attrib.get("{%s}embed" % NS["r"])
                    if not rid or rid not in ctx["srels"]:
                        _fail(
                            "image_aspect_ratio",
                            slide_num,
                            "Picture %r references unresolved media rId %r" % (pic_name, rid),
                        )
                        continue
                    media_part = ctx["srels"][rid]
                    if media_part not in zf.namelist():
                        _fail(
                            "image_aspect_ratio",
                            slide_num,
                            "Embedded image part missing in PPTX: %s" % media_part,
                        )
                        continue
                    dims = read_image_dimensions(zf.read(media_part))
                    if dims is None:
                        warnings.append(
                            "Slide %d image %s format not decoded for aspect check"
                            % (slide_num, media_part)
                        )
                        continue
                    nat_w, nat_h = float(dims[0]), float(dims[1])
                    src_rect = pic.find("p:blipFill/a:srcRect", NS)
                    if src_rect is not None:
                        crop_l = float(int(src_rect.attrib.get("l", "0"))) / 100000.0
                        crop_r = float(int(src_rect.attrib.get("r", "0"))) / 100000.0
                        crop_t = float(int(src_rect.attrib.get("t", "0"))) / 100000.0
                        crop_b = float(int(src_rect.attrib.get("b", "0"))) / 100000.0
                        nat_w = max(1.0, nat_w * max(0.01, 1.0 - crop_l - crop_r))
                        nat_h = max(1.0, nat_h * max(0.01, 1.0 - crop_t - crop_b))
                    nat_ar = nat_w / nat_h
                    disp_ar = float(geom["width"]) / float(geom["height"])
                    distortion = abs(disp_ar - nat_ar) / nat_ar
                    checks["image_aspect_ratio"]["images_checked"] += 1
                    if distortion > MAX_IMAGE_ASPECT_DISTORTION:
                        _fail(
                            "image_aspect_ratio",
                            slide_num,
                            "Image %r aspect distortion %.2f%% exceeds 5.0%% limit (nat_ar=%.3f, disp_ar=%.3f)"
                            % (pic_name, distortion * 100.0, nat_ar, disp_ar),
                            distortion=round(distortion, 4),
                        )

            # Check 8: Cover slide case_id leak prohibition
            if is_cover:
                checks["cover_case_id_leak"]["cover_slides_checked"] += 1
                cover_all_text = " ".join(
                    (t.text or "").strip() for t in sroot.findall(".//a:t", NS) if (t.text or "").strip()
                )
                if eff_case_id and str(eff_case_id).strip():
                    if str(eff_case_id).strip().lower() in cover_all_text.lower():
                        _fail(
                            "cover_case_id_leak",
                            slide_num,
                            "Internal case_id %r leaked onto cover slide %d"
                            % (eff_case_id, slide_num),
                        )
                if re.search(r"\bcase_id\s*[:=]", cover_all_text, flags=re.IGNORECASE):
                    _fail(
                        "cover_case_id_leak",
                        slide_num,
                        "Literal 'case_id' label leaked onto cover slide %d" % slide_num,
                    )

            # Check 9: 1-to-1 row & list binding against spec/source CSV
            if isinstance(s_spec.get("table"), dict):
                expected_rows = _load_expected_table_rows(
                    s_spec["table"], base_dir=spec_base
                )
                actual_tables = _extract_tables_from_slide(sroot)
                checks["row_binding"]["tables_checked"] += 1
                if not actual_tables:
                    _fail(
                        "row_binding",
                        slide_num,
                        "Expected bound table on slide %d but none found" % slide_num,
                    )
                elif expected_rows is not None:
                    actual_rows = actual_tables[0]["rows"]
                    if len(actual_rows) != len(expected_rows):
                        _fail(
                            "row_binding",
                            slide_num,
                            "1-to-1 table row count mismatch on slide %d: rendered=%d vs source=%d"
                            % (slide_num, len(actual_rows), len(expected_rows)),
                        )
                    else:
                        for r_i, (act, exp) in enumerate(zip(actual_rows, expected_rows)):
                            if [c.strip() for c in act] != [c.strip() for c in exp]:
                                _fail(
                                    "row_binding",
                                    slide_num,
                                    "1-to-1 table row %d mismatch on slide %d: %r != %r"
                                    % (r_i + 1, slide_num, act, exp),
                                )
            if isinstance(s_spec.get("source_items"), list):
                expected_items = [str(x).strip() for x in s_spec["source_items"] if str(x).strip()]
                actual_paras = _extract_body_paragraphs(sroot)
                checks["row_binding"]["lists_checked"] += 1
                if len(actual_paras) != len(expected_items):
                    _fail(
                        "row_binding",
                        slide_num,
                        "1-to-1 list item count mismatch on slide %d: rendered=%d vs source=%d"
                        % (slide_num, len(actual_paras), len(expected_items)),
                    )
                else:
                    for l_i, (act_p, exp_p) in enumerate(zip(actual_paras, expected_items)):
                        if act_p != exp_p:
                            _fail(
                                "row_binding",
                                slide_num,
                                "1-to-1 list item %d mismatch on slide %d: %r != %r"
                                % (l_i + 1, slide_num, act_p, exp_p),
                            )

    passed = len(violations) == 0
    return {
        "schema_version": "1.0",
        "passed": passed,
        "template_path": str(tmpl_resolved),
        "output_pptx": str(out_resolved),
        "violation_count": len(violations),
        "violations": violations,
        "checks": checks,
        "warnings": warnings,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audit_deck_ooxml.py",
        description=(
            "Independent pure-stdlib OOXML auditor verifying template SHA-256 "
            "identity, placeholder xfrm, empty placeholder removal, autofit ban, "
            "title shrink rules, WCAG contrast, image aspect ratio, cover case_id "
            "leakage, footer policy, and 1-to-1 row binding."
        ),
    )
    parser.add_argument("--template", required=True, help="Path to original template PPTX")
    parser.add_argument("--output", required=True, help="Path to adapted output PPTX")
    parser.add_argument("--spec", default=None, help="Optional build spec JSON for 1-to-1 row binding")
    parser.add_argument("--case-id", default=None, help="Internal case_id forbidden on cover slides")
    parser.add_argument("--case-json", default=None, help="Optional case.json to read case_id/footer policy")
    parser.add_argument(
        "--footer-requested",
        action="store_true",
        default=None,
        help="Allow populated footer placeholders (default: forbid unless spec/case enables footer)",
    )
    parser.add_argument("--report", default=None, help="Optional JSON output path for audit report")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    spec_obj: Optional[Dict[str, Any]] = None
    if args.spec:
        spec_obj = load_json_safe(args.spec)

    eff_case_id = args.case_id
    eff_footer = args.footer_requested
    if args.case_json:
        case_obj = load_json_safe(args.case_json)
        if eff_case_id is None:
            eff_case_id = case_obj.get("case_id")
        if eff_footer is None and case_obj.get("footer_requested") is True:
            eff_footer = True

    result = audit_deck(
        template_path=args.template,
        output_pptx_path=args.output,
        spec=spec_obj,
        case_id=eff_case_id,
        footer_requested=eff_footer,
    )
    if args.report:
        atomic_write_json(args.report, result)

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
