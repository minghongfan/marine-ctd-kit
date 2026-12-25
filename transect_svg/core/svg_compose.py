import sys; sys.dont_write_bytecode = True
"""SVG composition, Path A lossless restyle/sync, Path B deterministic synthesis,
Path C image-model requests & backfill audit, and Immutable inherit mode.
"""

import csv
import hashlib
import json
import math
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

try:
    from lxml import etree as _lxml_etree  # type: ignore
except ImportError:
    _lxml_etree = None

try:
    from PIL import Image as _pil_image  # type: ignore
except ImportError:
    _pil_image = None

from core import SVG_NS, XLINK_NS
from core.svg_geometry import audit_label_collisions, parse_svg_length, parse_viewbox
from core.svg_paint import (
    DEFAULT_MARINE_PALETTE,
    DEFAULT_STROKE_WIDTHS,
    DEFAULT_TYPOGRAPHY,
    apply_role_locked_palette,
    audit_paint_hygiene,
    local_tag,
    parse_color,
    rgb_distance,
    rgb_to_hex,
    strip_styles_and_resolve_paint,
)

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


class LockIntegrityError(ValueError):
    """Raised when an immutable style_lock.json or symbol_registry.json fails verification."""


def available_backends() -> Dict[str, bool]:
    """Report optional third-party backends detected at runtime."""
    return {
        "stdlib_elementtree": True,
        "lxml": _lxml_etree is not None,
        "pillow": _pil_image is not None,
    }


def canonical_sha256(payload: Any) -> str:
    """Deterministic SHA-256 digest of a JSON-serializable object."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def slugify_symbol_id(name: str) -> str:
    stem = Path(name).stem.lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")
    if cleaned.endswith("-icon"):
        cleaned = cleaned[:-5]
    if cleaned.startswith("icon-"):
        return cleaned
    return "icon-" + (cleaned or "symbol")


def normalize_symbol_id(raw_id: str) -> str:
    s = raw_id.strip().lstrip("#")
    if s.startswith("icon-"):
        return s
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    if cleaned.endswith("-icon"):
        cleaned = cleaned[:-5]
    return "icon-" + cleaned if cleaned else "icon-symbol"


def serialize_svg(root: ET.Element) -> str:
    """Serialize an SVG ElementTree root cleanly with LF newlines and XML declaration."""
    # Ensure xmlns on root is clean
    if root.tag == "svg":
        root.tag = "{" + SVG_NS + "}svg"
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    text = xml_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return text


def load_terms_table(terms_path: Path) -> Dict[str, str]:
    """Load terminology replacements from CSV or JSON into {source: target}."""
    if not terms_path.exists():
        return {}
    suffix = terms_path.suffix.lower()
    mapping: Dict[str, str] = {}
    if suffix == ".json":
        data = json.loads(terms_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, str) and k.strip():
                    mapping[k.strip()] = v.strip()
        elif isinstance(data, list):
            for row in data:
                if isinstance(row, dict):
                    src = str(row.get("source") or row.get("old") or row.get("from") or row.get("term") or "").strip()
                    dst = str(row.get("target") or row.get("new") or row.get("to") or row.get("replacement") or "").strip()
                    if src:
                        mapping[src] = dst
        return mapping

    # CSV parsing with flexible header names
    with terms_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames:
            fields_lower = {f.strip().lower(): f for f in reader.fieldnames if f}
            src_col = None
            dst_col = None
            for cand in ("source", "old", "from", "original", "term", "raw", "abbr"):
                if cand in fields_lower:
                    src_col = fields_lower[cand]
                    break
            for cand in ("target", "new", "to", "canonical", "replacement", "normalized", "expanded"):
                if cand in fields_lower:
                    dst_col = fields_lower[cand]
                    break
            if src_col and dst_col:
                for row in reader:
                    src = (row.get(src_col) or "").strip()
                    dst = (row.get(dst_col) or "").strip()
                    if src:
                        mapping[src] = dst
                return mapping

    # Headerless 2-column CSV fallback
    with terms_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.reader(fh):
            if len(row) >= 2 and row[0].strip():
                mapping[row[0].strip()] = row[1].strip()
    return mapping


def _build_prefix_safe_pattern(terms: Dict[str, str]) -> Optional[re.Pattern]:
    """Compile a single-pass longest-first regex avoiding prefix/substring corruption."""
    valid_keys = [k for k in terms.keys() if k]
    if not valid_keys:
        return None
    # Longest first, then deterministic lexicographic tie-breaker
    ordered = sorted(valid_keys, key=lambda s: (-len(s), s))
    branches: List[str] = []
    for key in ordered:
        esc = re.escape(key)
        prefix_guard = "(?<![A-Za-z0-9_-])" if (key[0].isalnum() or key[0] == "_") else ""
        suffix_guard = "(?![A-Za-z0-9_-])" if (key[-1].isalnum() or key[-1] == "_") else ""
        branches.append(prefix_guard + esc + suffix_guard)
    return re.compile("|".join(branches))


def _collect_text_slots(elem: ET.Element, include_tail: bool = False) -> List[Tuple[ET.Element, str]]:
    """Collect document-order text slots across nested <tspan> elements."""
    slots: List[Tuple[ET.Element, str]] = []
    if elem.text:
        slots.append((elem, "text"))
    for child in list(elem):
        slots.extend(_collect_text_slots(child, include_tail=True))
    if include_tail and elem.tail:
        slots.append((elem, "tail"))
    return slots


def replace_terms_cross_tspan(
    root: ET.Element,
    terms: Dict[str, str],
) -> Dict[str, Any]:
    """Perform prefix-safe single-pass terminology replacement across split <tspan> elements."""
    pattern = _build_prefix_safe_pattern(terms)
    if pattern is None:
        return {"replacements_applied": 0, "matched_terms": {}, "text_nodes_touched": 0}

    total_replacements = 0
    matched_terms: Dict[str, int] = {}
    text_nodes_touched = 0

    for elem in root.iter():
        if local_tag(elem.tag) != "text":
            continue
        slots = _collect_text_slots(elem, include_tail=False)
        if not slots:
            continue

        # Build flat string and exact segment index ranges
        segments: List[Tuple[ET.Element, str, int, int]] = []
        chunks: List[str] = []
        cursor = 0
        for node, field in slots:
            val = getattr(node, field) or ""
            if not val:
                continue
            start = cursor
            end = cursor + len(val)
            segments.append((node, field, start, end))
            chunks.append(val)
            cursor = end

        full_text = "".join(chunks)
        matches = list(pattern.finditer(full_text))
        if not matches:
            continue

        edits: List[Tuple[int, int, str, str]] = []
        for m in matches:
            src = m.group(0)
            dst = terms.get(src, src)
            if dst != src:
                edits.append((m.start(), m.end(), src, dst))
        if not edits:
            continue

        text_nodes_touched += 1
        for _, _, src, _ in edits:
            total_replacements += 1
            matched_terms[src] = matched_terms.get(src, 0) + 1

        # Map non-overlapping single-pass edits back onto each segment cleanly
        for node, field, s_start, s_end in segments:
            pos = s_start
            out_parts: List[str] = []
            for m_start, m_end, _, dst in edits:
                if m_end <= s_start:
                    continue
                if m_start >= s_end:
                    break
                if m_start > pos:
                    out_parts.append(full_text[pos:m_start])
                if s_start <= m_start < s_end:
                    out_parts.append(dst)
                pos = min(s_end, m_end)
            if pos < s_end:
                out_parts.append(full_text[pos:s_end])
            setattr(node, field, "".join(out_parts))

    return {
        "replacements_applied": total_replacements,
        "matched_terms": matched_terms,
        "text_nodes_touched": text_nodes_touched,
    }


def _strip_ns_deep(elem: ET.Element, target_ns: str = SVG_NS) -> ET.Element:
    """Normalize element tags into the SVG namespace."""
    new_tag = "{" + target_ns + "}" + local_tag(elem.tag)
    cloned = ET.Element(new_tag, dict(elem.attrib))
    cloned.text = elem.text
    cloned.tail = elem.tail
    for ch in list(elem):
        cloned.append(_strip_ns_deep(ch, target_ns))
    return cloned


def build_symbol_from_icon_svg(
    icon_path: Path,
    palette: Dict[str, str],
    symbol_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse an icon SVG, restyle with locked palette, and wrap as a <symbol> entry."""
    tree = ET.parse(str(icon_path))
    icon_root = tree.getroot()
    vb = parse_viewbox(icon_root)
    strip_styles_and_resolve_paint(icon_root)
    apply_role_locked_palette(icon_root, palette, canvas_area=vb["area"])

    sid = normalize_symbol_id(symbol_id) if symbol_id else slugify_symbol_id(icon_path.name)
    vb_str = "{} {} {} {}".format(
        round(vb["min_x"], 3),
        round(vb["min_y"], 3),
        round(vb["width"], 3),
        round(vb["height"], 3),
    )

    sym_el = ET.Element("{" + SVG_NS + "}symbol", {"id": sid, "viewBox": vb_str})
    for ch in list(icon_root):
        t = local_tag(ch.tag)
        if t in ("defs", "metadata", "title", "desc", "style"):
            continue
        sym_el.append(_strip_ns_deep(ch))

    inner_chunks = [ET.tostring(ch, encoding="unicode") for ch in list(sym_el)]
    inner_xml = "".join(inner_chunks)
    return {
        "symbol_id": sid,
        "viewBox": vb_str,
        "source_name": icon_path.name,
        "inner_xml": inner_xml,
        "content_sha256": hashlib.sha256((vb_str + "|" + inner_xml).encode("utf-8")).hexdigest(),
        "element": sym_el,
    }


def _symbol_element_from_record(rec: Dict[str, Any]) -> ET.Element:
    """Reconstruct a <symbol> Element from a symbol_registry record."""
    if "element" in rec and isinstance(rec["element"], ET.Element):
        return _strip_ns_deep(rec["element"])
    sid = rec["symbol_id"]
    vb = rec.get("viewBox", "0 0 32 32")
    wrapper_xml = '<svg xmlns="{}"><symbol id="{}" viewBox="{}">{}</symbol></svg>'.format(
        SVG_NS, sid, vb, rec.get("inner_xml", "")
    )
    wrapper = ET.fromstring(wrapper_xml)
    sym = list(wrapper)[0]
    return _strip_ns_deep(sym)


def builtin_marine_symbols(palette: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    """Deterministic built-in vector symbol library for Path B compose."""
    p = dict(DEFAULT_MARINE_PALETTE)
    p.update(palette or {})
    specs = {
        "icon-ctd-rosette": (
            "0 0 32 32",
            '<circle cx="16" cy="16" r="11" fill="{sec}" stroke="{axis}" stroke-width="1.6"/>'
            '<rect x="12" y="8" width="8" height="16" rx="2" fill="{pri}" stroke="{axis}" stroke-width="1.2"/>'
            '<line x1="16" y1="2" x2="16" y2="8" stroke="{axis}" stroke-width="1.6"/>'
            '<circle cx="16" cy="16" r="2.2" fill="{hi}" stroke="{axis}" stroke-width="0.8"/>'.format(
                sec=p["secondary_data"], axis=p["stroke_axis"], pri=p["primary_data"], hi=p["highlight"]
            ),
        ),
        "icon-rov": (
            "0 0 32 32",
            '<rect x="6" y="10" width="20" height="10" rx="3" fill="{hi}" stroke="{axis}" stroke-width="1.5"/>'
            '<rect x="9" y="20" width="14" height="5" rx="1.5" fill="{pri}" stroke="{axis}" stroke-width="1.2"/>'
            '<circle cx="11" cy="15" r="2" fill="{bg}" stroke="{axis}" stroke-width="1"/>'
            '<circle cx="21" cy="15" r="2" fill="{bg}" stroke="{axis}" stroke-width="1"/>'
            '<line x1="16" y1="3" x2="16" y2="10" stroke="{axis}" stroke-width="1.4"/>'.format(
                hi=p["highlight"], axis=p["stroke_axis"], pri=p["primary_data"], bg=p["background"]
            ),
        ),
        "icon-moored-buoy": (
            "0 0 32 32",
            '<polygon points="16,4 23,16 9,16" fill="{hi}" stroke="{axis}" stroke-width="1.4"/>'
            '<rect x="10" y="16" width="12" height="5" fill="{pri}" stroke="{axis}" stroke-width="1.2"/>'
            '<line x1="16" y1="21" x2="16" y2="29" stroke="{axis}" stroke-width="1.5" stroke-dasharray="2,2"/>'.format(
                hi=p["highlight"], axis=p["stroke_axis"], pri=p["primary_data"]
            ),
        ),
    }
    out: Dict[str, Dict[str, Any]] = {}
    for sid, (vb_str, inner_xml) in specs.items():
        out[sid] = {
            "symbol_id": sid,
            "viewBox": vb_str,
            "source_name": sid + ".builtin",
            "inner_xml": inner_xml,
            "content_sha256": hashlib.sha256((vb_str + "|" + inner_xml).encode("utf-8")).hexdigest(),
        }
    return out


def _ensure_defs(root: ET.Element) -> ET.Element:
    for ch in list(root):
        if local_tag(ch.tag) == "defs":
            return ch
    defs = ET.Element("{" + SVG_NS + "}defs")
    root.insert(0, defs)
    return defs


def inject_symbols_and_bind_uses(
    root: ET.Element,
    symbols_map: Dict[str, Dict[str, Any]],
    icon_bindings: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Inject <defs><symbol> entries and bind <use href="#..."> into label ancestors.

    Idempotently strips previously injected data-transect-injected='true' <use> nodes
    before binding so repeated runs yield exact counts and byte-identical XML.
    """
    # 1. Remove prior injected <use> nodes for strict idempotency
    for parent in root.iter():
        for ch in list(parent):
            if local_tag(ch.tag) == "use" and ch.attrib.get("data-transect-injected") == "true":
                parent.remove(ch)

    if not symbols_map:
        return {"symbols_injected": [], "uses_bound": []}

    defs = _ensure_defs(root)
    existing_ids: Dict[str, ET.Element] = {}
    for ch in list(defs):
        if local_tag(ch.tag) == "symbol" and "id" in ch.attrib:
            existing_ids[ch.attrib["id"]] = ch

    symbols_injected: List[str] = []
    for sid in sorted(symbols_map.keys()):
        sym_el = _symbol_element_from_record(symbols_map[sid])
        if sid in existing_ids:
            defs.remove(existing_ids[sid])
        defs.append(sym_el)
        symbols_injected.append(sid)

    # Build parent map for label-ancestor lookup
    parent_map: Dict[ET.Element, ET.Element] = {}
    for parent in root.iter():
        for ch in list(parent):
            parent_map[ch] = parent

    def nearest_group_ancestor(node: ET.Element) -> ET.Element:
        cur = parent_map.get(node)
        while cur is not None:
            if local_tag(cur.tag) == "g":
                return cur
            cur = parent_map.get(cur)
        return root

    uses_bound: List[Dict[str, Any]] = []
    bound_pairs: Set[Tuple[int, str]] = set()

    # 2a. Explicit slot attributes on <g data-icon-slot="...">
    for elem in root.iter():
        slot_val = elem.attrib.get("data-icon-slot") or elem.attrib.get("data-symbol")
        if slot_val:
            sid = normalize_symbol_id(slot_val)
            if sid in symbols_map and (id(elem), sid) not in bound_pairs:
                size = parse_svg_length(elem.attrib.get("data-icon-size"), 20.0)
                ux = parse_svg_length(elem.attrib.get("data-icon-x"), 0.0)
                uy = parse_svg_length(elem.attrib.get("data-icon-y"), 0.0)
                use_el = ET.Element(
                    "{" + SVG_NS + "}use",
                    {
                        "href": "#" + sid,
                        "x": "{:.2f}".format(ux).rstrip("0").rstrip("."),
                        "y": "{:.2f}".format(uy).rstrip("0").rstrip("."),
                        "width": "{:.2f}".format(size).rstrip("0").rstrip("."),
                        "height": "{:.2f}".format(size).rstrip("0").rstrip("."),
                        "data-transect-injected": "true",
                        "data-bound-label": elem.attrib.get("id", slot_val),
                    },
                )
                elem.append(use_el)
                bound_pairs.add((id(elem), sid))
                uses_bound.append({"symbol_id": sid, "ancestor_id": elem.attrib.get("id", ""), "mode": "slot"})

    # 2b. Label-ancestor bindings from spec
    bindings = icon_bindings or []
    for rule in bindings:
        raw_sid = str(rule.get("symbol_id") or rule.get("icon") or "")
        sid = normalize_symbol_id(raw_sid)
        if sid not in symbols_map:
            continue
        label_pat = str(rule.get("match_label") or rule.get("label") or "").strip()
        target_group_id = str(rule.get("target_group_id") or "").strip()
        size = float(rule.get("size", 20.0))
        offset_x = float(rule.get("offset_x", -size - 4.0))
        offset_y = float(rule.get("offset_y", -0.8 * size))
        max_matches = int(rule.get("max_matches", 0))
        matched_here = 0

        if target_group_id:
            for elem in root.iter():
                if elem.attrib.get("id") == target_group_id and (id(elem), sid) not in bound_pairs:
                    ux = float(rule.get("x", 0.0))
                    uy = float(rule.get("y", 0.0))
                    use_el = ET.Element(
                        "{" + SVG_NS + "}use",
                        {
                            "href": "#" + sid,
                            "x": "{:.2f}".format(ux).rstrip("0").rstrip("."),
                            "y": "{:.2f}".format(uy).rstrip("0").rstrip("."),
                            "width": "{:.2f}".format(size).rstrip("0").rstrip("."),
                            "height": "{:.2f}".format(size).rstrip("0").rstrip("."),
                            "data-transect-injected": "true",
                            "data-bound-label": target_group_id,
                        },
                    )
                    elem.append(use_el)
                    bound_pairs.add((id(elem), sid))
                    uses_bound.append({"symbol_id": sid, "ancestor_id": target_group_id, "mode": "group_id"})
                    matched_here += 1
            continue

        if not label_pat:
            continue

        pat_lower = label_pat.lower()
        for elem in root.iter():
            if local_tag(elem.tag) != "text":
                continue
            txt = "".join(elem.itertext()).strip()
            if pat_lower not in txt.lower():
                continue
            anc = nearest_group_ancestor(elem)
            if (id(anc), sid) in bound_pairs:
                continue
            tx = parse_svg_length(elem.attrib.get("x"), 0.0)
            ty = parse_svg_length(elem.attrib.get("y"), 0.0)
            ux = tx + offset_x
            uy = ty + offset_y
            use_el = ET.Element(
                "{" + SVG_NS + "}use",
                {
                    "href": "#" + sid,
                    "x": "{:.2f}".format(ux).rstrip("0").rstrip("."),
                    "y": "{:.2f}".format(uy).rstrip("0").rstrip("."),
                    "width": "{:.2f}".format(size).rstrip("0").rstrip("."),
                    "height": "{:.2f}".format(size).rstrip("0").rstrip("."),
                    "data-transect-injected": "true",
                    "data-bound-label": txt,
                },
            )
            anc.append(use_el)
            bound_pairs.add((id(anc), sid))
            uses_bound.append(
                {
                    "symbol_id": sid,
                    "ancestor_id": anc.attrib.get("id", ""),
                    "ancestor_tag": local_tag(anc.tag),
                    "bound_label": txt,
                    "mode": "label_ancestor",
                }
            )
            matched_here += 1
            if max_matches > 0 and matched_here >= max_matches:
                break

    return {
        "symbols_injected": symbols_injected,
        "uses_bound": uses_bound,
    }


def verify_required_counts(
    root: ET.Element,
    required_counts: Optional[Dict[str, int]],
) -> Dict[str, Any]:
    """Verify exact <use href="#..."> counts and <defs><symbol> presence."""
    defined_symbols: Set[str] = set()
    for elem in root.iter():
        if local_tag(elem.tag) == "symbol" and "id" in elem.attrib:
            defined_symbols.add(elem.attrib["id"].strip())

    actual_counts: Dict[str, int] = {}
    dangling_uses: List[str] = []
    for elem in root.iter():
        if local_tag(elem.tag) != "use":
            continue
        href = elem.attrib.get("href") or elem.attrib.get("{" + XLINK_NS + "}href") or ""
        if href.startswith("#"):
            ref_id = href[1:].strip()
            actual_counts[ref_id] = actual_counts.get(ref_id, 0) + 1
            if ref_id not in defined_symbols:
                dangling_uses.append(ref_id)

    expected_norm: Dict[str, int] = {}
    mismatches: List[Dict[str, Any]] = []
    missing_symbols: List[str] = []
    for raw_k, exp_count in (required_counts or {}).items():
        sid = normalize_symbol_id(raw_k)
        exp_int = int(exp_count)
        expected_norm[sid] = exp_int
        act_int = actual_counts.get(sid, 0)
        if sid not in defined_symbols and exp_int > 0:
            missing_symbols.append(sid)
        if act_int != exp_int:
            mismatches.append({"symbol_id": sid, "expected": exp_int, "actual": act_int})

    ok = (len(mismatches) == 0) and (len(missing_symbols) == 0) and (len(dangling_uses) == 0)
    return {
        "ok": ok,
        "defined_symbols": sorted(defined_symbols),
        "expected": expected_norm,
        "actual": actual_counts,
        "missing_symbols": sorted(set(missing_symbols)),
        "dangling_uses": sorted(set(dangling_uses)),
        "mismatches": mismatches,
    }


def sync_svg_tree(
    root: ET.Element,
    palette: Dict[str, str],
    terms: Optional[Dict[str, str]] = None,
    symbols_map: Optional[Dict[str, Dict[str, Any]]] = None,
    icon_bindings: Optional[List[Dict[str, Any]]] = None,
    required_counts: Optional[Dict[str, int]] = None,
    typography: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run full Path A lossless XML restyle + terms + icon binding + audits on an SVG root."""
    vb = parse_viewbox(root)
    style_report = strip_styles_and_resolve_paint(root)
    palette_report = apply_role_locked_palette(
        root,
        palette=palette,
        canvas_area=vb["area"],
        typography=typography or DEFAULT_TYPOGRAPHY,
    )
    terms_report = replace_terms_cross_tspan(root, terms or {})
    inject_report = inject_symbols_and_bind_uses(root, symbols_map or {}, icon_bindings or [])
    counts_report = verify_required_counts(root, required_counts)
    paint_audit = audit_paint_hygiene(root)
    collision_audit = audit_label_collisions(root)

    warnings: List[Dict[str, Any]] = []
    if collision_audit["collision_count"] > 0:
        warnings.append(
            {
                "code": "LABEL_COLLISION_DETECTED",
                "severity": "warning",
                "message": "Detected {} overlapping world-space text label pair(s).".format(
                    collision_audit["collision_count"]
                ),
            }
        )
    if len(paint_audit["distinct_stroke_widths"]) > 6:
        warnings.append(
            {
                "code": "MULTI_STROKE_WIDTH_ADVISORY",
                "severity": "warning",
                "message": "Detected {} distinct stroke widths; consider normalizing stroke hierarchy.".format(
                    len(paint_audit["distinct_stroke_widths"])
                ),
            }
        )
    min_fs = paint_audit.get("min_font_size")
    min_readable = float((typography or DEFAULT_TYPOGRAPHY).get("min_readable_size", 8.0))
    if min_fs is not None and min_fs < min_readable:
        warnings.append(
            {
                "code": "SMALL_FONT_ADVISORY",
                "severity": "warning",
                "message": "Minimum text font-size {:.1f}px is below recommended {:.1f}px.".format(min_fs, min_readable),
            }
        )

    return {
        "viewBox": vb,
        "style_resolution": style_report,
        "palette_mapping": palette_report,
        "terminology": terms_report,
        "icon_injection": inject_report,
        "required_counts_check": counts_report,
        "paint_audit": paint_audit,
        "label_collision_audit": {
            "label_count": collision_audit["label_count"],
            "collision_count": collision_audit["collision_count"],
            "collisions": collision_audit["collisions"],
        },
        "warnings": warnings,
    }


def export_lock_artifacts(
    palette: Dict[str, str],
    symbols_map: Dict[str, Dict[str, Any]],
    style_lock_path: Path,
    symbol_registry_path: Path,
    typography: Optional[Dict[str, Any]] = None,
    stroke_widths: Optional[Dict[str, float]] = None,
    source_id: str = "master_series",
) -> Dict[str, Any]:
    """Write immutable style_lock.json and symbol_registry.json with SHA-256 digests."""
    merged_palette = dict(DEFAULT_MARINE_PALETTE)
    merged_palette.update(palette or {})
    merged_typo = dict(DEFAULT_TYPOGRAPHY)
    merged_typo.update(typography or {})
    merged_sw = dict(DEFAULT_STROKE_WIDTHS)
    merged_sw.update(stroke_widths or {})

    lock_payload = {
        "schema_version": "1.0",
        "lock_mode": "immutable",
        "source_id": source_id,
        "palette": merged_palette,
        "typography": merged_typo,
        "stroke_widths": merged_sw,
    }
    lock_doc = dict(lock_payload)
    lock_doc["lock_sha256"] = canonical_sha256(lock_payload)

    clean_symbols: Dict[str, Dict[str, Any]] = {}
    for sid in sorted(symbols_map.keys()):
        rec = symbols_map[sid]
        clean_symbols[sid] = {
            "symbol_id": sid,
            "viewBox": rec.get("viewBox", "0 0 32 32"),
            "source_name": rec.get("source_name", sid),
            "inner_xml": rec.get("inner_xml", ""),
            "content_sha256": rec.get("content_sha256", ""),
        }
    reg_payload = {
        "schema_version": "1.0",
        "lock_mode": "immutable",
        "source_id": source_id,
        "symbols": clean_symbols,
    }
    reg_doc = dict(reg_payload)
    reg_doc["registry_sha256"] = canonical_sha256(reg_payload)

    style_lock_path.parent.mkdir(parents=True, exist_ok=True)
    symbol_registry_path.parent.mkdir(parents=True, exist_ok=True)
    style_lock_path.write_bytes((json.dumps(lock_doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    symbol_registry_path.write_bytes((json.dumps(reg_doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    return {
        "style_lock_path": str(style_lock_path),
        "style_lock_sha256": lock_doc["lock_sha256"],
        "symbol_registry_path": str(symbol_registry_path),
        "symbol_registry_sha256": reg_doc["registry_sha256"],
        "symbol_count": len(clean_symbols),
    }


def load_and_verify_style_lock(style_lock_path: Path) -> Dict[str, Any]:
    """Read and verify immutable style_lock.json integrity without mutating it."""
    if not style_lock_path.exists():
        raise LockIntegrityError("Missing style_lock.json: {}".format(style_lock_path))
    try:
        doc = json.loads(style_lock_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise LockIntegrityError("Malformed style_lock.json: {}".format(exc))
    if not isinstance(doc, dict) or "lock_sha256" not in doc or "palette" not in doc:
        raise LockIntegrityError("Invalid style_lock.json schema")
    claimed = str(doc["lock_sha256"])
    payload = {k: v for k, v in doc.items() if k != "lock_sha256"}
    actual = canonical_sha256(payload)
    if claimed != actual:
        raise LockIntegrityError(
            "LOCK_INTEGRITY_ERROR: style_lock.json digest mismatch (claimed {}, actual {})".format(claimed, actual)
        )
    return doc


def load_and_verify_symbol_registry(symbol_registry_path: Path) -> Dict[str, Any]:
    """Read and verify immutable symbol_registry.json integrity without mutating it."""
    if not symbol_registry_path.exists():
        raise LockIntegrityError("Missing symbol_registry.json: {}".format(symbol_registry_path))
    try:
        doc = json.loads(symbol_registry_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise LockIntegrityError("Malformed symbol_registry.json: {}".format(exc))
    if not isinstance(doc, dict) or "registry_sha256" not in doc or "symbols" not in doc:
        raise LockIntegrityError("Invalid symbol_registry.json schema")
    claimed = str(doc["registry_sha256"])
    payload = {k: v for k, v in doc.items() if k != "registry_sha256"}
    actual = canonical_sha256(payload)
    if claimed != actual:
        raise LockIntegrityError(
            "LOCK_INTEGRITY_ERROR: symbol_registry.json digest mismatch (claimed {}, actual {})".format(claimed, actual)
        )
    return doc


def compose_transect_svg(
    spec: Dict[str, Any],
    palette: Optional[Dict[str, str]] = None,
    symbols_map: Optional[Dict[str, Dict[str, Any]]] = None,
    typography: Optional[Dict[str, Any]] = None,
) -> Tuple[ET.Element, Dict[str, Any]]:
    """Path B: Deterministically synthesize a publication-grade marine hydrographic SVG."""
    p = dict(DEFAULT_MARINE_PALETTE)
    p.update(palette or {})
    typo = dict(DEFAULT_TYPOGRAPHY)
    typo.update(typography or {})
    ff = str(typo.get("font_family", DEFAULT_TYPOGRAPHY["font_family"]))

    width = float(spec.get("width", 920))
    height = float(spec.get("height", 560))
    title = str(spec.get("title", "Kuroshio-Mariana Hydrographic Transect (CTD-O2)"))
    subtitle = str(spec.get("subtitle", "Dissolved Oxygen Minimum Zone & Deep-Sea Bathymetry"))
    max_depth = float(spec.get("max_depth_m", 6000.0))
    stations = spec.get("stations") or [
        {"name": "Stn K1", "distance_km": 0.0, "bottom_m": 1800.0, "omz_top_m": 450.0, "omz_bot_m": 1150.0, "symbol": "icon-moored-buoy"},
        {"name": "Stn K3", "distance_km": 180.0, "bottom_m": 3900.0, "omz_top_m": 520.0, "omz_bot_m": 1320.0, "symbol": "icon-ctd-rosette"},
        {"name": "Stn M5", "distance_km": 360.0, "bottom_m": 5400.0, "omz_top_m": 600.0, "omz_bot_m": 1480.0, "symbol": "icon-ctd-rosette"},
        {"name": "Stn M8", "distance_km": 540.0, "bottom_m": 5900.0, "omz_top_m": 620.0, "omz_bot_m": 1520.0, "symbol": "icon-rov"},
    ]

    active_symbols = dict(builtin_marine_symbols(p))
    if symbols_map:
        active_symbols.update(symbols_map)

    svg = ET.Element(
        "{" + SVG_NS + "}svg",
        {
            "viewBox": "0 0 {} {}".format(int(width), int(height)),
            "width": str(int(width)),
            "height": str(int(height)),
            "version": "1.1",
        },
    )

    defs = ET.SubElement(svg, "{" + SVG_NS + "}defs")
    used_sids = sorted(set(normalize_symbol_id(str(s.get("symbol", "icon-ctd-rosette"))) for s in stations))
    for sid in used_sids:
        if sid in active_symbols:
            defs.append(_symbol_element_from_record(active_symbols[sid]))

    # Canvas background
    ET.SubElement(
        svg,
        "{" + SVG_NS + "}rect",
        {
            "id": "canvas-bg",
            "data-role": "background",
            "x": "0",
            "y": "0",
            "width": str(int(width)),
            "height": str(int(height)),
            "fill": p["background"],
        },
    )

    # Header title & subtitle (well-separated vertical bands to prevent collisions)
    t_el = ET.SubElement(
        svg,
        "{" + SVG_NS + "}text",
        {
            "id": "fig-title",
            "x": "90",
            "y": "34",
            "font-family": ff,
            "font-size": "16",
            "font-weight": "bold",
            "fill": p["text"],
        },
    )
    t_el.text = title
    sub_el = ET.SubElement(
        svg,
        "{" + SVG_NS + "}text",
        {
            "id": "fig-subtitle",
            "x": "90",
            "y": "56",
            "font-family": ff,
            "font-size": "11",
            "fill": p["stroke_axis"],
        },
    )
    sub_el.text = subtitle

    # Plot frame geometry
    px0, py0 = 90.0, 110.0
    pw, ph = width - 270.0, height - 190.0
    px1, py1 = px0 + pw, py0 + ph

    max_dist = max([float(s.get("distance_km", 0.0)) for s in stations] + [1.0])

    def map_x(dist_km: float) -> float:
        return px0 + (dist_km / max_dist) * pw

    def map_y(depth_m: float) -> float:
        return py0 + (min(max_depth, max(0.0, depth_m)) / max_depth) * ph

    # Water column backdrop
    ET.SubElement(
        svg,
        "{" + SVG_NS + "}rect",
        {
            "id": "water-column",
            "x": "{:.1f}".format(px0),
            "y": "{:.1f}".format(py0),
            "width": "{:.1f}".format(pw),
            "height": "{:.1f}".format(ph),
            "fill": p["secondary_data"],
            "fill-opacity": "0.10",
            "stroke": p["stroke_axis"],
            "stroke-width": "1.4",
        },
    )

    # Depth gridlines & depth tick labels
    depth_ticks = [0, 1000, 2000, 3000, 4000, 5000, int(max_depth)]
    seen_depths: Set[int] = set()
    grid_group = ET.SubElement(svg, "{" + SVG_NS + "}g", {"id": "depth-grid"})
    for dval in depth_ticks:
        if dval in seen_depths or dval > max_depth:
            continue
        seen_depths.add(dval)
        yy = map_y(float(dval))
        ET.SubElement(
            grid_group,
            "{" + SVG_NS + "}line",
            {
                "x1": "{:.1f}".format(px0),
                "y1": "{:.1f}".format(yy),
                "x2": "{:.1f}".format(px1),
                "y2": "{:.1f}".format(yy),
                "stroke": p["grid_subtle"],
                "stroke-width": "0.8",
                "stroke-dasharray": "4,3",
            },
        )
        lbl = ET.SubElement(
            grid_group,
            "{" + SVG_NS + "}text",
            {
                "x": "{:.1f}".format(px0 - 10.0),
                "y": "{:.1f}".format(yy + 4.0),
                "text-anchor": "end",
                "font-family": ff,
                "font-size": "10",
                "fill": p["text"],
            },
        )
        lbl.text = "{} m".format(dval)

    # Rotated vertical Y-axis title safely to left of tick labels
    y_title = ET.SubElement(
        svg,
        "{" + SVG_NS + "}text",
        {
            "id": "y-axis-title",
            "x": "24",
            "y": "{:.1f}".format(py0 + 0.5 * ph),
            "text-anchor": "middle",
            "transform": "rotate(-90 24 {:.1f})".format(py0 + 0.5 * ph),
            "font-family": ff,
            "font-size": "11",
            "font-weight": "bold",
            "fill": p["text"],
        },
    )
    y_title.text = "Depth (m)"

    # Oxygen Minimum Zone (OMZ) shaded band
    omz_top_pts = ["{:.1f},{:.1f}".format(map_x(float(s["distance_km"])), map_y(float(s.get("omz_top_m", 500.0)))) for s in stations]
    omz_bot_pts = [
        "{:.1f},{:.1f}".format(map_x(float(s["distance_km"])), map_y(float(s.get("omz_bot_m", 1400.0))))
        for s in reversed(stations)
    ]
    ET.SubElement(
        svg,
        "{" + SVG_NS + "}polygon",
        {
            "id": "omz-band",
            "data-role": "highlight",
            "points": " ".join(omz_top_pts + omz_bot_pts),
            "fill": p["highlight"],
            "fill-opacity": "0.24",
            "stroke": p["stroke_axis"],
            "stroke-width": "1.0",
        },
    )

    # Isopycnal / thermocline curve
    iso_pts = [
        "{:.1f},{:.1f}".format(map_x(float(s["distance_km"])), map_y(0.5 * (float(s.get("omz_top_m", 500.0)) + float(s.get("omz_bot_m", 1400.0)))))
        for s in stations
    ]
    ET.SubElement(
        svg,
        "{" + SVG_NS + "}polyline",
        {
            "id": "thermocline-core",
            "points": " ".join(iso_pts),
            "fill": "none",
            "stroke": p["primary_data"],
            "stroke-width": "2.2",
        },
    )

    # Bathymetry seafloor polygon
    bathy_pts = ["{:.1f},{:.1f}".format(px0, py1)]
    for s in stations:
        bathy_pts.append("{:.1f},{:.1f}".format(map_x(float(s["distance_km"])), map_y(float(s.get("bottom_m", max_depth)))))
    bathy_pts.append("{:.1f},{:.1f}".format(px1, py1))
    ET.SubElement(
        svg,
        "{" + SVG_NS + "}polygon",
        {
            "id": "seafloor-bathymetry",
            "data-role": "land_benthic",
            "points": " ".join(bathy_pts),
            "fill": p["land_benthic"],
            "stroke": p["stroke_axis"],
            "stroke-width": "1.4",
        },
    )

    # Stations, CTD cast vertical lines, icons via <use>, and distance labels
    stn_group = ET.SubElement(svg, "{" + SVG_NS + "}g", {"id": "hydrographic-stations"})
    for idx, s in enumerate(stations):
        sx = map_x(float(s["distance_km"]))
        bot_y = map_y(float(s.get("bottom_m", max_depth)))
        sid = normalize_symbol_id(str(s.get("symbol", "icon-ctd-rosette")))
        sg = ET.SubElement(stn_group, "{" + SVG_NS + "}g", {"id": "station-{}".format(idx + 1)})
        ET.SubElement(
            sg,
            "{" + SVG_NS + "}line",
            {
                "x1": "{:.1f}".format(sx),
                "y1": "{:.1f}".format(py0),
                "x2": "{:.1f}".format(sx),
                "y2": "{:.1f}".format(bot_y),
                "stroke": p["primary_data"],
                "stroke-width": "1.2",
                "stroke-dasharray": "3,2",
            },
        )
        ET.SubElement(
            sg,
            "{" + SVG_NS + "}use",
            {
                "href": "#" + sid,
                "x": "{:.1f}".format(sx - 10.0),
                "y": "{:.1f}".format(py0 - 24.0),
                "width": "20",
                "height": "20",
            },
        )
        slbl = ET.SubElement(
            sg,
            "{" + SVG_NS + "}text",
            {
                "x": "{:.1f}".format(sx),
                "y": "{:.1f}".format(py0 - 30.0),
                "text-anchor": "middle",
                "font-family": ff,
                "font-size": "10",
                "font-weight": "bold",
                "fill": p["text"],
            },
        )
        slbl.text = str(s.get("name", "Stn {}".format(idx + 1)))

        dlbl = ET.SubElement(
            sg,
            "{" + SVG_NS + "}text",
            {
                "x": "{:.1f}".format(sx),
                "y": "{:.1f}".format(py1 + 20.0),
                "text-anchor": "middle",
                "font-family": ff,
                "font-size": "10",
                "fill": p["text"],
            },
        )
        dlbl.text = "{} km".format(int(round(float(s["distance_km"]))))

    x_title = ET.SubElement(
        svg,
        "{" + SVG_NS + "}text",
        {
            "id": "x-axis-title",
            "x": "{:.1f}".format(px0 + 0.5 * pw),
            "y": "{:.1f}".format(py1 + 48.0),
            "text-anchor": "middle",
            "font-family": ff,
            "font-size": "11",
            "font-weight": "bold",
            "fill": p["text"],
        },
    )
    x_title.text = "Along-Transect Distance (km)"

    # Right-hand Legend Box (clearly outside plot frame, zero collisions)
    lx = px1 + 24.0
    ly = py0
    legend = ET.SubElement(svg, "{" + SVG_NS + "}g", {"id": "figure-legend"})
    ET.SubElement(
        legend,
        "{" + SVG_NS + "}rect",
        {
            "x": "{:.1f}".format(lx),
            "y": "{:.1f}".format(ly),
            "width": "144",
            "height": "176",
            "rx": "4",
            "fill": p["background"],
            "stroke": p["stroke_axis"],
            "stroke-width": "1.1",
        },
    )
    leg_head = ET.SubElement(
        legend,
        "{" + SVG_NS + "}text",
        {
            "x": "{:.1f}".format(lx + 12.0),
            "y": "{:.1f}".format(ly + 22.0),
            "font-family": ff,
            "font-size": "11",
            "font-weight": "bold",
            "fill": p["text"],
        },
    )
    leg_head.text = "Transect Legend"

    legend_items = [
        ("OMZ (< 60 umol/kg)", p["highlight"], "rect"),
        ("Core Isopycnal", p["primary_data"], "line"),
        ("Bathymetry", p["land_benthic"], "rect"),
        ("CTD Cast Track", p["secondary_data"], "line"),
    ]
    for row_idx, (label_txt, col_hex, shape_kind) in enumerate(legend_items):
        ry = ly + 46.0 + row_idx * 30.0
        if shape_kind == "rect":
            ET.SubElement(
                legend,
                "{" + SVG_NS + "}rect",
                {
                    "x": "{:.1f}".format(lx + 12.0),
                    "y": "{:.1f}".format(ry - 9.0),
                    "width": "14",
                    "height": "11",
                    "fill": col_hex,
                    "stroke": p["stroke_axis"],
                    "stroke-width": "0.9",
                },
            )
        else:
            ET.SubElement(
                legend,
                "{" + SVG_NS + "}line",
                {
                    "x1": "{:.1f}".format(lx + 12.0),
                    "y1": "{:.1f}".format(ry - 3.0),
                    "x2": "{:.1f}".format(lx + 26.0),
                    "y2": "{:.1f}".format(ry - 3.0),
                    "stroke": col_hex,
                    "stroke-width": "2.2",
                },
            )
        ltext = ET.SubElement(
            legend,
            "{" + SVG_NS + "}text",
            {
                "x": "{:.1f}".format(lx + 34.0),
                "y": "{:.1f}".format(ry),
                "font-family": ff,
                "font-size": "10",
                "fill": p["text"],
            },
        )
        ltext.text = label_txt

    paint_audit = audit_paint_hygiene(svg)
    collision_audit = audit_label_collisions(svg)
    counts_report = verify_required_counts(svg, spec.get("required_counts"))
    meta = {
        "channel": "compose",
        "paint_audit": paint_audit,
        "label_collision_audit": {
            "label_count": collision_audit["label_count"],
            "collision_count": collision_audit["collision_count"],
            "collisions": collision_audit["collisions"],
        },
        "required_counts_check": counts_report,
    }
    return svg, meta


def build_image_model_requests(
    spec: Dict[str, Any],
    palette: Dict[str, str],
) -> Dict[str, Any]:
    """Path C: Emit structured image_model_requests.json for raster/illustrated slots."""
    p = dict(DEFAULT_MARINE_PALETTE)
    p.update(palette or {})
    slots = spec.get("illustrated_slots") or []
    requests_out: List[Dict[str, Any]] = []
    for idx, slot in enumerate(slots):
        w = int(slot.get("width", 1024))
        h = int(slot.get("height", 768))
        slot_id = str(slot.get("slot_id") or "slot_{}".format(idx + 1))
        title = str(slot.get("title") or "Deep-Sea Observation Inset")
        expected_file = str(slot.get("expected_filename") or (slot_id + ".png"))
        requests_out.append(
            {
                "slot_id": slot_id,
                "title": title,
                "expected_filename": expected_file,
                "target_width_px": w,
                "target_height_px": h,
                "aspect_ratio": round(w / float(h), 4) if h > 0 else 1.0,
                "palette_constraints": {
                    "background": p["background"],
                    "primary_data": p["primary_data"],
                    "secondary_data": p["secondary_data"],
                    "highlight": p["highlight"],
                    "land_benthic": p["land_benthic"],
                },
                "prompt": (
                    "Scientific oceanographic illustration of {}, clean flat vector-compatible shading, "
                    "palette anchored to background {}, primary {}, secondary {}, highlight {}, benthic {}. "
                    "No embedded text labels, no watermarks, crisp edges."
                ).format(
                    title,
                    p["background"],
                    p["primary_data"],
                    p["secondary_data"],
                    p["highlight"],
                    p["land_benthic"],
                ),
                "style_notes": str(slot.get("style_notes", "Publication-grade scientific diagram inset.")),
            }
        )
    return {
        "schema_version": "1.0",
        "channel": "image_model_request",
        "request_count": len(requests_out),
        "requests": requests_out,
    }


def inspect_raster_dimensions(asset_path: Path) -> Optional[Tuple[int, int, str]]:
    """Pure-stdlib binary image header parser for PNG, JPEG, BMP, and WebP."""
    if not asset_path.exists():
        return None
    data = asset_path.read_bytes()
    if len(data) < 11:
        return None

    # PNG signature
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return (int(w), int(h), "PNG")

    # BMP signature
    if len(data) >= 26 and data[:2] == b"BM":
        w, h = struct.unpack("<ii", data[18:26])
        return (abs(int(w)), abs(int(h)), "BMP")

    # WebP signature
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return (w, h, "WEBP")
        if chunk == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return (w & 0x3FFF, h & 0x3FFF, "WEBP")

    # JPEG SOF marker scan
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 9 <= n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return (int(w), int(h), "JPEG")
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                i += 2
                continue
            if i + 4 > n:
                break
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if seg_len < 2:
                break
            i += 2 + seg_len
    return None


def audit_backfill_assets(
    requests_doc: Dict[str, Any],
    assets_dir: Path,
    palette: Dict[str, str],
    aspect_tolerance: float = 0.06,
) -> Dict[str, Any]:
    """Path C: Audit returned raster/SVG backfill assets for dimensions, aspect, and palette harmony."""
    p = dict(DEFAULT_MARINE_PALETTE)
    p.update(palette or {})
    palette_rgbs: List[Tuple[int, int, int]] = []
    for hx in p.values():
        parsed = parse_color(hx)
        if parsed["rgb"] is not None:
            palette_rgbs.append(parsed["rgb"])

    results: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    all_ok = True

    if _pil_image is None:
        warnings.append(
            {
                "code": "OPTIONAL_PIL_UNAVAILABLE",
                "severity": "warning",
                "message": "Pillow (PIL) not installed; using stdlib binary header parser for raster dimension checks.",
            }
        )

    for req in requests_doc.get("requests", []):
        slot_id = req["slot_id"]
        fname = req["expected_filename"]
        target_w = int(req["target_width_px"])
        target_h = int(req["target_height_px"])
        target_ar = float(req.get("aspect_ratio", target_w / float(target_h)))
        fpath = assets_dir / fname

        entry: Dict[str, Any] = {
            "slot_id": slot_id,
            "filename": fname,
            "exists": fpath.exists(),
            "dimensions_ok": False,
            "aspect_ok": False,
            "palette_harmony_distance": None,
            "ok": False,
        }
        if not fpath.exists():
            all_ok = False
            entry["error"] = "MISSING_BACKFILL_ASSET"
            results.append(entry)
            continue

        if fpath.suffix.lower() == ".svg":
            tree = ET.parse(str(fpath))
            vb = parse_viewbox(tree.getroot())
            aw, ah = int(round(vb["width"])), int(round(vb["height"]))
            fmt = "SVG"
        else:
            dims = inspect_raster_dimensions(fpath)
            if dims is None:
                all_ok = False
                entry["error"] = "UNREADABLE_RASTER_HEADER"
                results.append(entry)
                continue
            aw, ah, fmt = dims

        actual_ar = round(aw / float(ah), 4) if ah > 0 else 0.0
        ar_diff = abs(actual_ar - target_ar) / max(0.001, target_ar)
        dims_ok = (aw >= int(0.5 * target_w)) and (ah >= int(0.5 * target_h))
        aspect_ok = ar_diff <= aspect_tolerance

        # Optional pixel palette harmony when PIL is installed
        if _pil_image is not None and fmt != "SVG" and palette_rgbs:
            try:
                img = _pil_image.open(str(fpath)).convert("RGB").resize((24, 24))
                if hasattr(img, "get_flattened_data"):
                    pixels = list(img.get_flattened_data())
                else:
                    pixels = list(img.getdata())
                dists = [min(rgb_distance(px, prgb) for prgb in palette_rgbs) for px in pixels]
                mean_dist = round(sum(dists) / max(1, len(dists)), 2)
                entry["palette_harmony_distance"] = mean_dist
                if mean_dist > 140.0:
                    warnings.append(
                        {
                            "code": "PALETTE_HARMONY_DRIFT",
                            "severity": "warning",
                            "message": "Asset {} mean palette distance {:.1f} exceeds harmony threshold.".format(
                                fname, mean_dist
                            ),
                        }
                    )
            except Exception:
                pass

        entry["format"] = fmt
        entry["actual_width_px"] = aw
        entry["actual_height_px"] = ah
        entry["actual_aspect_ratio"] = actual_ar
        entry["aspect_drift"] = round(ar_diff, 4)
        entry["dimensions_ok"] = dims_ok
        entry["aspect_ok"] = aspect_ok
        entry["ok"] = dims_ok and aspect_ok
        if not entry["ok"]:
            all_ok = False
        results.append(entry)

    return {
        "ok": all_ok,
        "audited_count": len(results),
        "results": results,
        "warnings": warnings,
    }
