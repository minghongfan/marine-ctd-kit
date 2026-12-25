import sys; sys.dont_write_bytecode = True

"""Read-only ingestion of marine science PDFs, Markdown manuscripts, figures, tables, and PPTX templates."""

import contextlib
import io
import json
import re
import struct
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from core.contract import (
    PathSecurityError,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    discover_resources,
    ensure_safe_path,
    make_warning,
)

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
    from PIL import Image, ImageOps  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    ImageOps = None
    HAS_PIL = False

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False

try:
    from pptx import Presentation  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    HAS_PPTX = False


# Scientific unit pattern tailored to marine biogeochemistry, CTD hydrography & deep-sea observation.
MARINE_UNIT_PATTERN = (
    r"(?:°C|degC|PSU|psu|µmol/kg|umol/kg|µmol\s*kg-1|umol\s*kg-1|"
    r"mmol/m²/d|mmol\s*m-2\s*d-1|mmol/m2/d|µmol/L|umol/L|mL/L|mg/m³|mg/m3|"
    r"dbar|Sv|Tg\s*C/yr|Gt\s*C/yr|pH|km|m/s|cm/s|m\b|nM|µM|uM|%|days|stations|casts)"
)
QUANT_CLAIM_RE = re.compile(
    r"(?P<qualifier>(?:mean|median|max(?:imum)?|min(?:imum)?|core|peak|deficit|anomaly|"
    r"decline|increase|flux|uptake|depth|salinity|temperature|oxygen|nitrate|aragonite|"
    r"pH|transport|rate)\s+)?(?P<sign>[+\-−]?)(?P<number>\d+(?:,\d{3})*(?:\.\d+)?)"
    r"(?:\s*[±]\s*\d+(?:\.\d+)?)?\s*(?P<unit>" + MARINE_UNIT_PATTERN + r")",
    re.IGNORECASE,
)

FIGURE_CAPTION_RE = re.compile(
    r"^(?:Supplementary\s+)?(?:Fig(?:ure)?\.?\s*\d+[A-Za-z]?\s*[:.\-—]\s*.+)$",
    re.IGNORECASE,
)
TABLE_CAPTION_RE = re.compile(
    r"^(?:Supplementary\s+)?(?:Table\s*\d+[A-Za-z]?\s*[:.\-—]\s*.+)$",
    re.IGNORECASE,
)


def read_image_dimensions(path_or_bytes: Any) -> Tuple[int, int]:
    """Read natural (width, height) of PNG/JPEG using Pillow or pure-stdlib header parsing."""
    raw: bytes
    if isinstance(path_or_bytes, (str, Path)):
        raw = Path(path_or_bytes).read_bytes()
    elif isinstance(path_or_bytes, (bytes, bytearray)):
        raw = bytes(path_or_bytes)
    else:
        raise TypeError("Expected path or bytes for read_image_dimensions")

    if HAS_PIL and Image is not None:
        with Image.open(io.BytesIO(raw)) as img:
            return int(img.width), int(img.height)

    # Pure-stdlib PNG header parser.
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", raw[16:24])
        return int(w), int(h)

    # Pure-stdlib JPEG SOF parser.
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        idx = 2
        while idx + 4 < len(raw):
            if raw[idx] != 0xFF:
                idx += 1
                continue
            marker = raw[idx + 1]
            idx += 2
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > len(raw):
                break
            seg_len = struct.unpack(">H", raw[idx : idx + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and idx + 7 < len(raw):
                h, w = struct.unpack(">HH", raw[idx + 3 : idx + 7])
                return int(w), int(h)
            idx += seg_len

    return 0, 0


def auto_crop_image_bytes(
    png_bytes: bytes,
    white_threshold: int = 248,
    pad_px: int = 18,
) -> Tuple[bytes, int, int, bool]:
    """Auto-crop near-white margins from a rendered figure PNG while preserving padding."""
    if not (HAS_PIL and Image is not None):
        w, h = read_image_dimensions(png_bytes)
        return png_bytes, w, h, False

    with Image.open(io.BytesIO(png_bytes)) as img:
        rgb = img.convert("RGB")
        orig_w, orig_h = rgb.size
        bbox: Optional[Tuple[int, int, int, int]] = None

        if HAS_NUMPY and np is not None:
            arr = np.asarray(rgb)
            # Pixel is non-white if any RGB channel falls below threshold.
            mask = np.any(arr < white_threshold, axis=2)
            ys, xs = np.where(mask)
            if len(xs) > 0 and len(ys) > 0:
                bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
        else:
            gray = rgb.convert("L")
            inverted = ImageOps.invert(gray)
            thresholded = inverted.point(lambda p: 255 if p > (255 - white_threshold) else 0)
            bbox = thresholded.getbbox()

        if bbox is None:
            return png_bytes, orig_w, orig_h, False

        x0 = max(0, bbox[0] - pad_px)
        y0 = max(0, bbox[1] - pad_px)
        x1 = min(orig_w, bbox[2] + pad_px)
        y1 = min(orig_h, bbox[3] + pad_px)

        cropped = (x0 > 0) or (y0 > 0) or (x1 < orig_w) or (y1 < orig_h)
        out_img = rgb.crop((x0, y0, x1, y1)) if cropped else rgb
        out_buf = io.BytesIO()
        out_img.save(out_buf, format="PNG", dpi=(300, 300))
        return out_buf.getvalue(), int(out_img.width), int(out_img.height), cropped


def _extract_caption_from_lines(lines: Sequence[str], pattern: Any) -> str:
    """Return the first matching figure or table caption line."""
    for idx, line in enumerate(lines):
        s = line.strip()
        if pattern.match(s):
            # Include one continuation line if it completes the sentence.
            if idx + 1 < len(lines) and not s.endswith("."):
                nxt = lines[idx + 1].strip()
                if nxt and not FIGURE_CAPTION_RE.match(nxt) and not TABLE_CAPTION_RE.match(nxt):
                    return (s + " " + nxt).strip()
            return s
    return ""


def _parse_markdown_tables(text: str, page_number: int) -> List[Dict[str, Any]]:
    """Extract GitHub-flavored Markdown pipe tables from a page."""
    tables: List[Dict[str, Any]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "|" in line and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if re.match(r"^\|?[\s:\-]+\|[\s:\-|]+$", sep):
                # Look upward up to 2 lines for caption.
                caption = ""
                for back in (1, 2):
                    if i - back >= 0:
                        cand = lines[i - back].strip().lstrip("#").strip("* ").strip()
                        if TABLE_CAPTION_RE.match(cand) or cand.lower().startswith("table"):
                            caption = cand
                            break
                headers = [c.strip() for c in line.strip("|").split("|")]
                rows: List[List[str]] = []
                j = i + 2
                while j < len(lines) and "|" in lines[j]:
                    row_cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                    if len(row_cells) == len(headers):
                        rows.append(row_cells)
                    elif row_cells:
                        # Pad or trim to match header count.
                        padded = (row_cells + [""] * len(headers))[: len(headers)]
                        rows.append(padded)
                    j += 1
                if headers and rows:
                    tables.append(
                        {
                            "table_id": "table_%02d" % (len(tables) + 1),
                            "page": page_number,
                            "caption": caption or ("Table on page %d" % page_number),
                            "headers": headers,
                            "rows": rows,
                        }
                    )
                i = j
                continue
        i += 1
    return tables


def _extract_pdf_figures_from_page(
    page: Any,
    page_number: int,
    assets_dir: Path,
    next_fig_index: int,
    page_lines: Sequence[str],
    dpi: int = 300,
) -> Tuple[List[Dict[str, Any]], int]:
    """Render and auto-crop 300 DPI figures from a PDF page, handling rotated pages cleanly."""
    figures: List[Dict[str, Any]] = []
    page_rect = page.rect
    rotation = int(getattr(page, "rotation", 0)) % 360

    # Collect visual figure bounding boxes transformed into post-rotation display coordinates.
    # In PyMuPDF, get_image_info()['bbox'] and get_drawings()['rect'] use unrotated MediaBox
    # coordinates, whereas page.rect and page.get_pixmap(clip=...) use rotated display coordinates.
    rot_mat = getattr(page, "rotation_matrix", None)
    candidate_rects: List[Any] = []
    try:
        img_infos = page.get_image_info(xrefs=True)
    except Exception:
        img_infos = []

    for info in img_infos:
        bbox = info.get("bbox")
        if bbox and len(bbox) == 4:
            r = fitz.Rect(bbox)
            if rotation != 0 and rot_mat is not None:
                r = r * rot_mat
            r = r & page_rect
            if r.width >= 48 and r.height >= 48:
                candidate_rects.append(r)

    # Also detect substantial vector graphic regions (drawings) when page has plots/diagrams.
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []

    drawing_rects: List[Any] = []
    for d in drawings:
        rect = d.get("rect")
        if rect is not None:
            r = fitz.Rect(rect)
            if rotation != 0 and rot_mat is not None:
                r = r * rot_mat
            r = r & page_rect
            # Skip thin horizontal page rules or full-page borders.
            if r.width >= 8 and r.height >= 8 and not (
                r.width > page_rect.width * 0.96 and r.height > page_rect.height * 0.96
            ):
                drawing_rects.append(r)

    # Identify caption/text blocks to avoid clipping prose into vector figures when separable.
    caption_text = _extract_caption_from_lines(page_lines, FIGURE_CAPTION_RE)

    # Merge drawing rects into a unified graphic bounding box if substantial.
    if drawing_rects and not candidate_rects:
        # Exclude drawings that belong to tabular text grids if page is solely a table.
        has_table_caption = bool(_extract_caption_from_lines(page_lines, TABLE_CAPTION_RE))
        if caption_text or not has_table_caption:
            union = fitz.Rect(drawing_rects[0])
            for dr in drawing_rects[1:]:
                union |= dr
            if union.width >= 90 and union.height >= 70:
                # Add small padding around vector plot to keep tick labels visible.
                pad = 24.0
                padded = fitz.Rect(
                    max(page_rect.x0, union.x0 - pad),
                    max(page_rect.y0, union.y0 - pad),
                    min(page_rect.x1, union.x1 + pad),
                    min(page_rect.y1, union.y1 + pad),
                )
                candidate_rects.append(padded)

    # Deduplicate / merge overlapping candidate rects on the same page.
    merged_rects: List[Any] = []
    for rect in candidate_rects:
        merged = False
        for idx, existing in enumerate(merged_rects):
            if existing.intersects(rect):
                merged_rects[idx] = existing | rect
                merged = True
                break
        if not merged:
            merged_rects.append(rect)

    # Render each visual figure region at 300 DPI.
    # PyMuPDF's page.get_pixmap(dpi=300, clip=rect) automatically applies page.rotation
    # so rotated 90/180/270 degree pages render upright in natural display orientation.
    for rect in merged_rects:
        clip_rect = rect & page_rect
        if clip_rect.is_empty or clip_rect.width < 48 or clip_rect.height < 48:
            continue

        pix = page.get_pixmap(dpi=dpi, clip=clip_rect, alpha=False)
        raw_png = pix.tobytes("png")
        cropped_png, w_px, h_px, was_cropped = auto_crop_image_bytes(raw_png)
        if w_px < 100 or h_px < 80:
            continue

        fig_id = "fig_%02d" % next_fig_index
        out_file = assets_dir / ("%s.png" % fig_id)
        atomic_write_bytes(out_file, cropped_png, allowed_root=assets_dir)

        aspect = round(float(w_px) / float(h_px), 4) if h_px > 0 else 1.0
        figures.append(
            {
                "figure_id": fig_id,
                "path": str(out_file.resolve()),
                "relative_path": "assets/%s.png" % fig_id,
                "source_page": page_number,
                "page_rotation": rotation,
                "dpi": dpi,
                "pixel_width": w_px,
                "pixel_height": h_px,
                "aspect_ratio": aspect,
                "auto_cropped": was_cropped,
                "caption": caption_text or ("Extracted figure from page %d" % page_number),
            }
        )
        next_fig_index += 1

    return figures, next_fig_index


def ingest_pdf(
    pdf_path: Path,
    assets_dir: Path,
    dpi: int = 300,
) -> Dict[str, Any]:
    """Ingest a PDF manuscript with paged text, rotated-page 300 DPI figures, and tables."""
    warnings: List[Dict[str, Any]] = []
    pages: List[Dict[str, Any]] = []
    figures: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []

    if not (HAS_FITZ and fitz is not None):
        warnings.append(
            make_warning(
                "pymupdf_unavailable",
                "PyMuPDF (pymupdf/fitz) is not installed; falling back to basic binary text scan for PDF.",
                location=str(pdf_path),
            )
        )
        raw = Path(pdf_path).read_bytes()
        printable = re.findall(rb"[ -~]{12,}", raw)
        extracted_text = "\n".join(chunk.decode("ascii", errors="ignore") for chunk in printable[:200])
        pages.append(
            {
                "page": 1,
                "rotation": 0,
                "width_pt": 612.0,
                "height_pt": 792.0,
                "text": extracted_text,
            }
        )
        return {
            "source_type": "pdf",
            "source_path": str(Path(pdf_path).resolve()),
            "pages": pages,
            "figures": figures,
            "tables": tables,
            "warnings": warnings,
        }

    next_fig_idx = 1
    next_tbl_idx = 1
    doc = fitz.open(str(pdf_path))
    try:
        for idx in range(len(doc)):
            page = doc[idx]
            page_num = idx + 1
            rotation = int(getattr(page, "rotation", 0)) % 360
            text = page.get_text("text") or ""
            lines = [ln.rstrip() for ln in text.splitlines()]
            pages.append(
                {
                    "page": page_num,
                    "rotation": rotation,
                    "width_pt": round(float(page.rect.width), 2),
                    "height_pt": round(float(page.rect.height), 2),
                    "text": text.strip(),
                }
            )

            # Extract 300 DPI auto-cropped figures (with rotated page awareness).
            page_figs, next_fig_idx = _extract_pdf_figures_from_page(
                page=page,
                page_number=page_num,
                assets_dir=assets_dir,
                next_fig_index=next_fig_idx,
                page_lines=lines,
                dpi=dpi,
            )
            figures.extend(page_figs)

            # Extract structured tables via PyMuPDF find_tables when available.
            # Redirect stdout so PyMuPDF optional-package tips never pollute CLI JSON stdout.
            extracted_page_tables: List[Dict[str, Any]] = []
            if hasattr(page, "find_tables"):
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        found = page.find_tables()
                    tbl_caption = _extract_caption_from_lines(lines, TABLE_CAPTION_RE)
                    for tbl in getattr(found, "tables", []):
                        raw_rows = tbl.extract() or []
                        cleaned_rows = [
                            [("" if c is None else str(c).replace("\n", " ").strip()) for c in r]
                            for r in raw_rows
                            if any(c is not None and str(c).strip() for c in r)
                        ]
                        if len(cleaned_rows) >= 2 and len(cleaned_rows[0]) >= 2:
                            extracted_page_tables.append(
                                {
                                    "table_id": "table_%02d" % next_tbl_idx,
                                    "page": page_num,
                                    "caption": tbl_caption or ("Table %d (page %d)" % (next_tbl_idx, page_num)),
                                    "headers": cleaned_rows[0],
                                    "rows": cleaned_rows[1:],
                                }
                            )
                            next_tbl_idx += 1
                except Exception as exc:
                    warnings.append(
                        make_warning(
                            "pdf_table_extraction_warning",
                            "Table detection skipped on page %d: %s" % (page_num, exc),
                            location="page:%d" % page_num,
                        )
                    )

            # Fallback markdown/pipe table check on text if no grid table detected.
            if not extracted_page_tables:
                md_tbls = _parse_markdown_tables(text, page_num)
                for t in md_tbls:
                    t["table_id"] = "table_%02d" % next_tbl_idx
                    next_tbl_idx += 1
                    extracted_page_tables.append(t)

            tables.extend(extracted_page_tables)
    finally:
        doc.close()

    return {
        "source_type": "pdf",
        "source_path": str(Path(pdf_path).resolve()),
        "pages": pages,
        "figures": figures,
        "tables": tables,
        "warnings": warnings,
    }


def ingest_markdown(
    md_path: Path,
    assets_dir: Path,
) -> Dict[str, Any]:
    """Ingest a Markdown or plain-text cruise paper into paged text, tables, and referenced figures."""
    warnings: List[Dict[str, Any]] = []
    source_path = Path(md_path).resolve()
    raw_text = source_path.read_text(encoding="utf-8").replace("\r\n", "\n")

    # Split into explicit pages if markers exist, otherwise by top/second-level headings.
    page_marker_re = re.compile(
        r"(?:<!--\s*page\s*:\s*(\d+)\s*-->|\f|^---\s*page\s+(\d+)\s*---$)",
        re.IGNORECASE | re.MULTILINE,
    )
    pages: List[Dict[str, Any]] = []
    if page_marker_re.search(raw_text):
        chunks = re.split(
            r"(?:<!--\s*page\s*:\s*\d+\s*-->|\f|^---\s*page\s+\d+\s*---$)",
            raw_text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        page_num = 1
        for chunk in chunks:
            cleaned = chunk.strip()
            if cleaned:
                pages.append(
                    {
                        "page": page_num,
                        "rotation": 0,
                        "width_pt": 612.0,
                        "height_pt": 792.0,
                        "text": cleaned,
                    }
                )
                page_num += 1
    else:
        sections = re.split(r"(?m)(?=^##\s+)", raw_text)
        page_num = 1
        for sec in sections:
            cleaned = sec.strip()
            if cleaned:
                pages.append(
                    {
                        "page": page_num,
                        "rotation": 0,
                        "width_pt": 612.0,
                        "height_pt": 792.0,
                        "text": cleaned,
                    }
                )
                page_num += 1

    if not pages:
        pages.append(
            {"page": 1, "rotation": 0, "width_pt": 612.0, "height_pt": 792.0, "text": raw_text.strip()}
        )

    tables: List[Dict[str, Any]] = []
    figures: List[Dict[str, Any]] = []
    next_tbl_idx = 1
    next_fig_idx = 1

    md_img_re = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
    for pg in pages:
        pno = pg["page"]
        pg_tables = _parse_markdown_tables(pg["text"], pno)
        for t in pg_tables:
            t["table_id"] = "table_%02d" % next_tbl_idx
            next_tbl_idx += 1
            tables.append(t)

        for match in md_img_re.finditer(pg["text"]):
            caption = match.group(1).strip()
            ref_rel = match.group(2).strip()
            try:
                ref_path = ensure_safe_path(
                    source_path.parent / ref_rel,
                    source_path.parent,
                    allow_missing=True,
                )
            except PathSecurityError as exc:
                warnings.append(
                    make_warning(
                        "markdown_figure_path_rejected",
                        "Rejected unsafe image reference in Markdown: %s (%s)" % (ref_rel, exc),
                        location="page:%d" % pno,
                    )
                )
                continue
            if ref_path.exists() and ref_path.is_file() and not ref_path.is_symlink():
                raw_bytes = ref_path.read_bytes()
                cropped_bytes, w_px, h_px, was_cropped = auto_crop_image_bytes(raw_bytes)
                if w_px > 0 and h_px > 0:
                    fig_id = "fig_%02d" % next_fig_idx
                    out_file = assets_dir / ("%s.png" % fig_id)
                    atomic_write_bytes(out_file, cropped_bytes, allowed_root=assets_dir)
                    figures.append(
                        {
                            "figure_id": fig_id,
                            "path": str(out_file.resolve()),
                            "relative_path": "assets/%s.png" % fig_id,
                            "source_page": pno,
                            "page_rotation": 0,
                            "dpi": 300,
                            "pixel_width": w_px,
                            "pixel_height": h_px,
                            "aspect_ratio": round(float(w_px) / float(h_px), 4),
                            "auto_cropped": was_cropped,
                            "caption": caption or ("Figure %d (page %d)" % (next_fig_idx, pno)),
                        }
                    )
                    next_fig_idx += 1
            else:
                warnings.append(
                    make_warning(
                        "markdown_figure_missing",
                        "Referenced image in Markdown was not found: %s" % ref_rel,
                        location="page:%d" % pno,
                    )
                )

    return {
        "source_type": "markdown",
        "source_path": str(source_path),
        "pages": pages,
        "figures": figures,
        "tables": tables,
        "warnings": warnings,
    }


def inspect_template_pptx(template_path: Path) -> Dict[str, Any]:
    """Inspect a PPTX template's palette, fonts, slide dimensions, and layouts (stdlib-safe)."""
    tpath = Path(template_path).resolve()
    info: Dict[str, Any] = {
        "template_path": str(tpath),
        "width_in": 13.333,
        "height_in": 7.5,
        "is_16_9": True,
        "palette": {},
        "fonts": {"major": "Calibri", "minor": "Calibri"},
        "layouts": [],
    }

    if not tpath.exists() or tpath.is_symlink():
        return info

    # Pure-stdlib XML inspection works even when python-pptx is unavailable!
    try:
        with zipfile.ZipFile(str(tpath), "r") as zf:
            names = set(zf.namelist())
            if "ppt/presentation.xml" in names:
                pres_xml = ET.fromstring(zf.read("ppt/presentation.xml"))
                for elem in pres_xml.iter():
                    if elem.tag.endswith("sldSz"):
                        cx = int(elem.attrib.get("cx", 12192000))
                        cy = int(elem.attrib.get("cy", 6858000))
                        w_in = round(cx / 914400.0, 3)
                        h_in = round(cy / 914400.0, 3)
                        info["width_in"] = w_in
                        info["height_in"] = h_in
                        info["is_16_9"] = abs((w_in / h_in) - (16.0 / 9.0)) < 0.03 if h_in else False

            theme_candidates = sorted(n for n in names if n.startswith("ppt/theme/theme") and n.endswith(".xml"))
            if theme_candidates:
                theme_xml = ET.fromstring(zf.read(theme_candidates[0]))
                ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
                clr_scheme = theme_xml.find(".//a:clrScheme", ns)
                if clr_scheme is not None:
                    for slot in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4"):
                        node = clr_scheme.find("a:%s" % slot, ns)
                        if node is not None:
                            srgb = node.find("a:srgbClr", ns)
                            sys_clr = node.find("a:sysClr", ns)
                            if srgb is not None and "val" in srgb.attrib:
                                info["palette"][slot] = "#" + srgb.attrib["val"].upper()
                            elif sys_clr is not None and "lastClr" in sys_clr.attrib:
                                info["palette"][slot] = "#" + sys_clr.attrib["lastClr"].upper()
                font_scheme = theme_xml.find(".//a:fontScheme", ns)
                if font_scheme is not None:
                    maj = font_scheme.find(".//a:majorFont/a:latin", ns)
                    mn = font_scheme.find(".//a:minorFont/a:latin", ns)
                    if maj is not None and "typeface" in maj.attrib:
                        info["fonts"]["major"] = maj.attrib["typeface"]
                    if mn is not None and "typeface" in mn.attrib:
                        info["fonts"]["minor"] = mn.attrib["typeface"]

            layout_names: List[str] = []
            for lname in sorted(n for n in names if n.startswith("ppt/slideLayouts/slideLayout") and n.endswith(".xml")):
                l_xml = ET.fromstring(zf.read(lname))
                for elem in l_xml.iter():
                    if elem.tag.endswith("cSld") and "name" in elem.attrib:
                        layout_names.append(elem.attrib["name"])
                        break
            info["layouts"] = layout_names
    except Exception:
        pass

    return info


def extract_evidence_candidates(pages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extract quantitative claims with exact page number and verbatim sentence quote."""
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    for pg in pages:
        page_num = int(pg.get("page", 1))
        text = str(pg.get("text", ""))
        # Split into sentence-like chunks while preserving verbatim wording.
        sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
        for sent in sentences:
            quote = sent.strip()
            if len(quote) < 6:
                continue
            for m in QUANT_CLAIM_RE.finditer(quote):
                sign = "-" if m.group("sign") in ("-", "\u2212") else ""
                num_str = m.group("number").replace(",", "")
                try:
                    num_val = float(sign + num_str)
                except ValueError:
                    continue
                unit = m.group("unit").strip()
                qualifier = (m.group("qualifier") or "").strip()
                raw_value = (sign + m.group("number") + " " + unit).strip()
                dedup_key = (page_num, raw_value, quote[:80])
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                candidates.append(
                    {
                        "page": page_num,
                        "value": raw_value,
                        "numeric_value": num_val,
                        "unit": unit,
                        "qualifier": qualifier,
                        "quote": quote[:260],
                    }
                )
    return candidates


def _infer_title_and_subtitle(pages: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    """Infer manuscript title and subtitle from page 1 text."""
    if not pages:
        return "Deep-Sea Biogeochemistry & Hydrographic Cruise Report", "Evidence-Backed Scientific Presentation"
    lines = [ln.strip().lstrip("#").strip() for ln in pages[0].get("text", "").splitlines() if ln.strip()]
    title = lines[0][:110] if lines else "Marine Biogeochemistry Research Cruise Synthesis"
    subtitle = "CTD Hydrography, Biogeochemical Fluxes, and Deep-Sea Observations"
    for ln in lines[1:5]:
        if len(ln) >= 15 and not ln.lower().startswith("abstract") and not ln.startswith("|"):
            subtitle = ln[:130]
            break
    return title, subtitle


def _extract_anomaly_chart_from_tables_or_claims(
    tables: Sequence[Dict[str, Any]],
    claims: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Build a negative-bar-safe chart spec from extracted numeric table columns or claims."""
    # Prefer an extracted table containing negative anomalies or comparative numeric values.
    for tbl in tables:
        headers = tbl.get("headers") or []
        rows = tbl.get("rows") or []
        if len(headers) < 2 or len(rows) < 2:
            continue
        # Scan numeric columns; prioritize one with negative values.
        best_col: Optional[int] = None
        best_has_neg = False
        best_vals: List[float] = []
        best_cats: List[str] = []
        for col_idx in range(1, len(headers)):
            cats: List[str] = []
            vals: List[float] = []
            for r in rows:
                if col_idx >= len(r):
                    continue
                m = re.search(r"([+\-−]?\d+(?:\.\d+)?)", str(r[col_idx]))
                if m:
                    s = m.group(1).replace("\u2212", "-")
                    try:
                        vals.append(float(s))
                        cats.append(str(r[0])[:24])
                    except ValueError:
                        pass
            if len(vals) >= 2:
                has_neg = any(v < 0 for v in vals)
                if has_neg and not best_has_neg:
                    best_col = col_idx
                    best_has_neg = True
                    best_vals = vals
                    best_cats = cats
                elif best_col is None:
                    best_col = col_idx
                    best_vals = vals
                    best_cats = cats
        if best_col is not None and best_vals:
            return {
                "title": "%s across Observed Stations" % headers[best_col],
                "chart_type": "COLUMN_CLUSTERED",
                "categories": best_cats[:8],
                "series": [{"name": headers[best_col], "values": best_vals[:8]}],
                "value_axis_title": headers[best_col],
                "source_page": tbl.get("page", 1),
                "has_negative": best_has_neg,
            }

    # Fallback: synthesize a chart strictly from negative/quantitative claims extracted from the paper.
    neg_claims = [c for c in claims if c["numeric_value"] < 0][:4]
    pos_claims = [c for c in claims if c["numeric_value"] > 0][:3]
    selected = (neg_claims + pos_claims)[:6]
    if len(selected) >= 2:
        return {
            "title": "Observed Hydrographic Anomalies & Flux Magnitudes",
            "chart_type": "COLUMN_CLUSTERED",
            "categories": [
                ("%s (p.%d)" % (c["qualifier"] or c["unit"], c["page"]))[:24] for c in selected
            ],
            "series": [
                {
                    "name": "Measured Value",
                    "values": [c["numeric_value"] for c in selected],
                }
            ],
            "value_axis_title": selected[0]["unit"],
            "source_page": selected[0]["page"],
            "has_negative": any(c["numeric_value"] < 0 for c in selected),
        }
    return None


def build_starter_spec(
    ingested: Dict[str, Any],
    template_info: Optional[Dict[str, Any]],
    resources_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Generate a pre-filled, directly buildable deck.starter.json grounded in ingested paper evidence."""
    pages = ingested.get("pages") or []
    figures = ingested.get("figures") or []
    tables = ingested.get("tables") or []
    claims = extract_evidence_candidates(pages)
    title, subtitle = _infer_title_and_subtitle(pages)

    palette = {}
    if template_info and template_info.get("palette"):
        palette = dict(template_info["palette"])

    slides: List[Dict[str, Any]] = []

    # Slide 1: Cover (never includes case_id).
    slides.append(
        {
            "archetype": "cover",
            "title": title,
            "subtitle": subtitle,
            "eyebrow": "MARINE BIOGEOCHEMISTRY & DEEP-SEA OBSERVATION",
            "metadata": "Source: %s | %d pages analyzed"
            % (Path(ingested["source_path"]).name, len(pages)),
            "target_seconds": 45,
            "speaker_notes": "Introduce the cruise objectives, study region, and core hydrographic findings.",
            "evidence": [],
        }
    )

    # Slide 2: KPI summary bar populated strictly from extracted quantitative claims.
    top_kpis: List[Dict[str, Any]] = []
    used_units: set = set()
    for c in claims:
        if len(top_kpis) >= 4:
            break
        u_key = (c["unit"].lower(), round(c["numeric_value"], 2))
        if u_key in used_units:
            continue
        used_units.add(u_key)
        top_kpis.append(
            {
                "label": (c["qualifier"] or ("Key Metric (%s)" % c["unit"])).title()[:32],
                "value": c["value"],
                "detail": c["quote"][:78],
                "page": c["page"],
                "quote": c["quote"],
            }
        )
    if top_kpis:
        slides.append(
            {
                "archetype": "kpi_bar",
                "title": "Executive Cruise Metrics & Biogeochemical Signals",
                "kpis": top_kpis,
                "takeaways": [
                    "%s — %s (p. %d)" % (k["value"], k["detail"][:90], k["page"])
                    for k in top_kpis[:3]
                ],
                "target_seconds": 60,
                "speaker_notes": "Walk through the four headline measurements anchoring the cruise study.",
                "evidence": [
                    {
                        "value": k["value"],
                        "page": k["page"],
                        "quote": k["quote"],
                    }
                    for k in top_kpis
                ],
            }
        )

    # Slide 3: Multi-card findings from ingested manuscript pages.
    cards: List[Dict[str, Any]] = []
    for pg in pages[:3]:
        lines = [
            ln.strip().lstrip("#-* ").strip()
            for ln in pg["text"].splitlines()
            if len(ln.strip()) >= 18 and not ln.strip().startswith("|")
        ]
        if lines:
            cards.append(
                {
                    "heading": ("Page %d: %s" % (pg["page"], lines[0][:40])),
                    "bullets": [ln[:110] for ln in lines[1:4]] or [lines[0][:110]],
                    "page": pg["page"],
                }
            )
    if cards:
        slides.append(
            {
                "archetype": "multi_card",
                "title": "Synthesized Findings Across Cruise Transects",
                "cards": cards[:3],
                "target_seconds": 75,
                "speaker_notes": "Compare hydrographic structure, biogeochemical fluxes, and benthic coupling.",
                "evidence": [],
            }
        )

    # Slide 4: Sampling / observation workflow.
    slides.append(
        {
            "archetype": "process",
            "title": "Shipboard CTD & Deep-Sea Observation Workflow",
            "steps": [
                {
                    "step": "01",
                    "title": "CTD Rosette Casts",
                    "detail": "Full-depth profiles of T, S, O2, and Niskin water sampling.",
                },
                {
                    "step": "02",
                    "title": "Nutrient & Carbonate Assay",
                    "detail": "Shipboard Winkler O2, autoanalyzer nutrients, DIC & TA titration.",
                },
                {
                    "step": "03",
                    "title": "Benthic Lander Fluxes",
                    "detail": "Autonomous seafloor chambers measuring sediment O2 & carbon fluxes.",
                },
                {
                    "step": "04",
                    "title": "QA/QC & Evidence Synthesis",
                    "detail": "CRM calibration, anomaly calculation, and traceable slide provenance.",
                },
            ],
            "footer_note": "End-to-end cruise methodology aligned to GO-SHIP and GEOTRACES best practices.",
            "target_seconds": 60,
            "speaker_notes": "Highlight shipboard calibration controls and deep-sea instrumentation.",
            "evidence": [],
        }
    )

    # Slide(s) 5+: Aspect-aware figure split slides for extracted 300 DPI figures.
    for fig in figures[:3]:
        page_num = int(fig.get("source_page", 1))
        page_claims = [c for c in claims if c["page"] == page_num][:3]
        bullets = [
            "%s: %s (p. %d)" % (c["value"], c["quote"][:95], c["page"]) for c in page_claims
        ]
        if not bullets:
            bullets = [
                "Auto-cropped high-resolution cruise figure extracted from manuscript page %d."
                % page_num,
                "Natural figure proportions preserved without geometric distortion.",
            ]
        slides.append(
            {
                "archetype": "figure_split",
                "title": fig.get("caption", "Observed Cruise Figure")[:82],
                "image_path": fig["path"],
                "caption": "%s (p. %d)" % (fig.get("caption", ""), page_num),
                "bullets": bullets,
                "source_page": page_num,
                "target_seconds": 90,
                "speaker_notes": "Explain vertical structure and key gradients displayed in %s."
                % fig["figure_id"],
                "evidence": [
                    {"value": c["value"], "page": c["page"], "quote": c["quote"]}
                    for c in page_claims
                ],
            }
        )

    # Academic 3-line table slide(s).
    for tbl in tables[:2]:
        slides.append(
            {
                "archetype": "academic_table",
                "title": tbl.get("caption", "Hydrographic Station Summary Table")[:85],
                "caption": tbl.get("caption", ""),
                "headers": tbl["headers"][:7],
                "rows": [r[:7] for r in tbl["rows"][:8]],
                "footnote": "Source: Manuscript page %d. Styled as 3-line scientific table."
                % tbl.get("page", 1),
                "source_page": tbl.get("page", 1),
                "target_seconds": 75,
                "speaker_notes": "Point out station-by-station hydrographic contrasts and deep-water anomalies.",
                "evidence": [],
            }
        )

    # Negative-bar-safe native chart slide.
    chart_spec = _extract_anomaly_chart_from_tables_or_claims(tables, claims)
    if chart_spec is not None:
        slides.append(
            {
                "archetype": "chart",
                "title": chart_spec["title"][:85],
                "chart": chart_spec,
                "takeaways": [
                    "Category labels anchored at axis LOW position to eliminate negative-bar collisions.",
                    "Zero reference line separates positive transport/enrichment from negative depletion anomalies.",
                ],
                "source_page": chart_spec["source_page"],
                "target_seconds": 75,
                "speaker_notes": "Emphasize magnitude and sign of negative anomalies relative to baseline.",
                "evidence": [],
            }
        )

    # Closing slide (never leaks case_id).
    slides.append(
        {
            "archetype": "closing",
            "title": "Conclusions & Deep-Sea Observation Implications",
            "bullets": [
                "Hydrographic and biogeochemical observations confirm strong vertical-horizontal coupling.",
                "All quantitative deck metrics remain anchored to source page numbers and verbatim quotes.",
                "Open cruise data and CTD profiles ready for cross-basin intercomparison.",
            ],
            "footer": "Thank you — Questions & Cruise Data Discussion",
            "target_seconds": 45,
            "speaker_notes": "Summarize implications for regional ocean deoxygenation and carbon budgets.",
            "evidence": [],
        }
    )

    return {
        "schema_version": "1.0",
        "deck_title": title,
        "source_path": ingested["source_path"],
        "palette": palette,
        "template_info": template_info or {},
        "resources_summary": {
            "found": resources_info.get("found", False),
            "source_path": resources_info.get("source_path"),
            "contract_mode": resources_info.get("output_contract", {}).get("mode", "open"),
        },
        "pages": pages,
        "slides": slides,
    }


def write_paper_digest(
    digest_path: Path,
    ingested: Dict[str, Any],
    template_info: Optional[Dict[str, Any]],
    resources_info: Dict[str, Any],
    allowed_root: Optional[Path] = None,
) -> Path:
    """Write structured /app/work/paper_digest.md summarizing pages, figures, tables, and contract."""
    lines: List[str] = [
        "# Cruise Paper Digest",
        "",
        "- **Source**: `%s`" % ingested["source_path"],
        "- **Format**: `%s`" % ingested["source_type"],
        "- **Pages**: %d" % len(ingested.get("pages") or []),
        "- **Extracted Figures (300 DPI)**: %d" % len(ingested.get("figures") or []),
        "- **Extracted Tables**: %d" % len(ingested.get("tables") or []),
        "- **Resources Contract Found**: `%s` (`%s`)"
        % (
            resources_info.get("found", False),
            resources_info.get("source_path") or "none",
        ),
        "- **Contract Mode**: `%s`"
        % resources_info.get("output_contract", {}).get("mode", "open"),
        "",
    ]

    if template_info:
        lines.extend(
            [
                "## Template Inspection",
                "",
                "- **Path**: `%s`" % template_info.get("template_path", ""),
                "- **Dimensions**: %.3f in x %.3f in (16:9: `%s`)"
                % (
                    template_info.get("width_in", 13.333),
                    template_info.get("height_in", 7.5),
                    template_info.get("is_16_9", True),
                ),
                "- **Palette**: `%s`" % json.dumps(template_info.get("palette") or {}, sort_keys=True),
                "- **Layouts**: %s" % (", ".join(template_info.get("layouts") or []) or "none"),
                "",
            ]
        )

    figures = ingested.get("figures") or []
    if figures:
        lines.extend(["## Extracted Figures", ""])
        for fig in figures:
            lines.append(
                "- `%s` (`%s`): page %d, rotation %d deg, %d DPI, %dx%d px (aspect %.3f, cropped=%s) — %s"
                % (
                    fig["figure_id"],
                    fig["relative_path"],
                    fig["source_page"],
                    fig["page_rotation"],
                    fig["dpi"],
                    fig["pixel_width"],
                    fig["pixel_height"],
                    fig["aspect_ratio"],
                    fig["auto_cropped"],
                    fig["caption"],
                )
            )
        lines.append("")

    tables = ingested.get("tables") or []
    if tables:
        lines.extend(["## Extracted Tables", ""])
        for tbl in tables:
            lines.append("### %s (Page %d) — %s" % (tbl["table_id"], tbl["page"], tbl["caption"]))
            lines.append("")
            hdr = tbl["headers"]
            lines.append("| " + " | ".join(hdr) + " |")
            lines.append("| " + " | ".join(["---"] * len(hdr)) + " |")
            for row in tbl["rows"]:
                lines.append("| " + " | ".join(row) + " |")
            lines.append("")

    lines.extend(["## Paged Manuscript Text", ""])
    for pg in ingested.get("pages") or []:
        lines.append(
            "### Page %d (rotation=%d deg, %.1f x %.1f pt)"
            % (pg["page"], pg.get("rotation", 0), pg.get("width_pt", 612.0), pg.get("height_pt", 792.0))
        )
        lines.append("")
        lines.append(pg.get("text", "").strip() or "_[No extractable text on this page]_")
        lines.append("")

    return atomic_write_text(digest_path, "\n".join(lines), allowed_root=allowed_root)


def discover_input_artifacts(input_dir: Path) -> Dict[str, Optional[Path]]:
    """Locate primary paper (PDF preferred over Markdown/TXT) and optional PPTX template in input_dir."""
    root = Path(input_dir).resolve()
    pdf_files: List[Path] = []
    md_files: List[Path] = []
    pptx_files: List[Path] = []

    if root.exists() and root.is_dir():
        for entry in sorted(root.rglob("*")):
            if not entry.is_file() or entry.is_symlink():
                continue
            low = entry.suffix.lower()
            if low == ".pdf":
                pdf_files.append(entry)
            elif low in (".md", ".markdown", ".txt") and entry.name.lower() not in (
                "readme.md",
                "license.txt",
            ):
                md_files.append(entry)
            elif low == ".pptx":
                pptx_files.append(entry)

    return {
        "paper": pdf_files[0] if pdf_files else (md_files[0] if md_files else None),
        "template": pptx_files[0] if pptx_files else None,
    }


def run_inspect(
    work_dir: Path,
    paper_path: Optional[Path] = None,
    input_dir: Optional[Path] = None,
    template_path: Optional[Path] = None,
    resources_path: Optional[Path] = None,
    dpi: int = 300,
) -> Dict[str, Any]:
    """Execute full read-only inspect phase, always producing digest, assets, and deck.starter.json."""
    work_root = Path(work_dir).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    assets_dir = ensure_safe_path(work_root / "assets", work_root, allow_missing=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    warnings: List[Dict[str, Any]] = []
    search_roots: List[Path] = [work_root, work_root.parent]

    if input_dir is not None:
        in_dir = Path(input_dir).resolve()
        search_roots.extend([in_dir, in_dir.parent])
        discovered = discover_input_artifacts(in_dir)
        if paper_path is None:
            paper_path = discovered["paper"]
        if template_path is None:
            template_path = discovered["template"]

    if paper_path is not None:
        search_roots.append(Path(paper_path).resolve().parent)

    resources_info = discover_resources(explicit_path=resources_path, search_roots=search_roots)
    if resources_info.get("parse_error"):
        warnings.append(
            make_warning(
                "resources_parse_warning",
                "Failed parsing resources.yaml: %s" % resources_info["parse_error"],
                location=resources_info.get("source_path"),
            )
        )

    if paper_path is not None and Path(paper_path).is_symlink():
        warnings.append(
            make_warning(
                "paper_symlink_rejected",
                "Refused symlink input manuscript during read-only inspect: %s" % str(paper_path),
                location=str(paper_path),
            )
        )
        paper_path = None

    if paper_path is None or not Path(paper_path).exists():
        warnings.append(
            make_warning(
                "paper_not_found",
                "No input PDF or Markdown paper found; generated empty starter scaffold.",
                location=str(paper_path or input_dir or ""),
            )
        )
        ingested: Dict[str, Any] = {
            "source_type": "empty",
            "source_path": str(paper_path or ""),
            "pages": [],
            "figures": [],
            "tables": [],
            "warnings": [],
        }
    else:
        p = Path(paper_path).resolve()
        if p.suffix.lower() == ".pdf":
            ingested = ingest_pdf(p, assets_dir=assets_dir, dpi=dpi)
        else:
            ingested = ingest_markdown(p, assets_dir=assets_dir)
        warnings.extend(ingested.get("warnings") or [])

    template_info: Optional[Dict[str, Any]] = None
    if template_path is not None and Path(template_path).exists():
        template_info = inspect_template_pptx(Path(template_path))

    digest_path = write_paper_digest(
        digest_path=work_root / "paper_digest.md",
        ingested=ingested,
        template_info=template_info,
        resources_info=resources_info,
        allowed_root=work_root,
    )

    starter_spec = build_starter_spec(
        ingested=ingested,
        template_info=template_info,
        resources_info=resources_info,
    )
    starter_path = atomic_write_json(
        work_root / "deck.starter.json",
        starter_spec,
        allowed_root=work_root,
    )

    summary = {
        "status": "completed",
        "phase": "inspect",
        "paper_path": ingested["source_path"],
        "source_type": ingested["source_type"],
        "page_count": len(ingested.get("pages") or []),
        "figure_count": len(ingested.get("figures") or []),
        "table_count": len(ingested.get("tables") or []),
        "figures": ingested.get("figures") or [],
        "tables": ingested.get("tables") or [],
        "template_info": template_info,
        "resources": {
            "found": resources_info["found"],
            "source_path": resources_info["source_path"],
            "checked_paths": resources_info["checked_paths"],
            "output_contract": resources_info["output_contract"],
        },
        "digest_path": str(digest_path.resolve()),
        "starter_spec_path": str(starter_path.resolve()),
        "warnings": warnings,
    }
    atomic_write_json(work_root / "inspect_report.json", summary, allowed_root=work_root)
    return summary
