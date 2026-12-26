import sys; sys.dont_write_bytecode = True
import contextlib
import hashlib
import json
import re
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from workflow import filename, read, restrict, save, scratch
from zipfile import ZipFile

PROTECTED = re.compile(r"ppt/(?:slideMasters|slideLayouts|theme)/[^/]+\.xml$")
SLIDE = re.compile(r"ppt/slides/slide[0-9]+\.xml$")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def structural(deck, template=None):
    """Compare master parts without reserializing them, then inspect slide XML on disk."""
    with ZipFile(deck) as archive:
        parts = {p: digest(archive.read(p)) for p in archive.namelist() if PROTECTED.fullmatch(p)}
        slides = [p for p in archive.namelist() if SLIDE.fullmatch(p)]
        if not slides:
            raise ValueError("No slide parts in saved presentation")
        alerts = []
        for name in sorted(slides):
            root = ET.fromstring(archive.read(name))
            if root.findall(".//{*}normAutofit") or root.findall(".//{*}spAutoFit"):
                alerts.append(name + " contains automatic text sizing")
            for frame in root.findall(".//{*}sp"):
                if frame.find(".//{*}ph") is None or frame.find(".//{*}fld") is not None:
                    continue
                ph = frame.find(".//{*}ph")
                if ph.get("type") not in ("sldNum", "ftr", "dt") and not any(
                        (v.text or "").strip() for v in frame.findall(".//{*}t")):
                    alerts.append(name + " contains an empty placeholder")
                    break
    if template is not None:
        with ZipFile(template) as source:
            altered = [p for p in source.namelist() if PROTECTED.fullmatch(p)
                       and parts.get(p) != digest(source.read(p))]
            if altered:
                raise ValueError("Protected slide design changed in " + ", ".join(altered))
    return {"deck": digest(Path(deck).read_bytes()), "protected": parts, "slide_parts": len(slides),
            "findings": alerts, "mode": "OOXML", "pages": []}


def text_checks(words, width, height):
    """Treat edge contact and substantial word intersection as review signals."""
    warnings = []
    active = []
    for entry in sorted(words, key=lambda w: w[1]):
        x, y, right, bottom = entry[:4]
        if min(x, y, width-right, height-bottom) < -.25:
            warnings.append("text crosses the page boundary")
        active = [r for r in active if r[3] > y]
        for other in active:
            u, v, end, base = other[:4]
            common_x, common_y = min(end, right)-max(x, u), min(bottom, base)-max(y, v)
            if (entry[5:7] != other[5:7] and common_x > .55*min(right-x, end-u)
                    and common_y > .60*min(bottom-y, base-v)):
                warnings.append("possible overlapping text")
                break
        active.append(entry)
    return sorted(set(warnings))


def pixels(page, pdf):
    pix = page.get_pixmap(matrix=pdf.Matrix(.8, .8), colorspace=pdf.csGRAY, alpha=False)
    raw, w, h = pix.samples, pix.width, pix.height
    if w < 3 or h < 3 or pix.stride != w:
        raise ValueError("Unexpected preview dimensions")
    words = page.get_text("words")
    flags = text_checks(words, page.rect.width, page.rect.height)
    spread = max(raw)-min(raw)
    if spread < 3:
        flags.append("blank or nearly uniform page")
    edges = raw[:w] + raw[-w:] + raw[::w] + raw[w-1::w]
    if max(edges)-min(edges) > 32:
        flags.append("visible ink at a page edge")
    return dict(sha256=digest(raw), words=len(words), range=spread, width=w, height=h, findings=flags)


def read_pages(path, result, delivery=None):
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as pdf
            except ImportError:
                import fitz as pdf
    except ImportError:
        result["findings"].append("PyMuPDF unavailable. Only structural checks ran.")
        return
    with pdf.open(str(path)) as doc:
        if len(doc) != result["slide_parts"]:
            raise ValueError("Rendered page count differs from slide count")
        for number, page in enumerate(doc, 1):
            data = pixels(page, pdf)
            preview = page.get_pixmap(dpi=145, alpha=False).tobytes("png")
            data["png_sha256"] = digest(preview)
            if delivery is not None:
                save(delivery/"previews"/f"slide-{number:03d}.png", preview)
            result["pages"].append(data)
            result["findings"].extend(f"Page {number} - {s}" for s in data["findings"])
    result.update(mode="LibreOffice/PyMuPDF", pdf=digest(path.read_bytes()))


def inspect_deck(deck, work, template=None, exported=None, render=True, delivery=None, pdf_file=None):
    """Isolate the office profile and publish only verified render artifacts."""
    deck, work = Path(deck), Path(work)
    result = structural(deck, template)
    work.mkdir(parents=True, exist_ok=True)
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if exported:
        read_pages(Path(exported), result)
    elif render and office:
        with scratch(dir=work) as temp:
            folder = Path(temp).resolve()
            command = [office, "-env:UserInstallation="+(folder/"profile").as_uri(), "--headless",
                       "--norestore", "--nolockcheck", "--nologo", "--convert-to", "pdf", "--outdir", str(folder),
                       str(deck.resolve())]
            try:
                job = subprocess.run(command, capture_output=True, timeout=int(os.environ.get("SOFFICE_TIMEOUT", "90")), check=False)
            except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired) as exc:
                result["findings"].append("Renderer unavailable - " + type(exc).__name__)
            else:
                built = folder/(deck.stem+".pdf")
                if job.returncode or not built.is_file() or not built.stat().st_size:
                    result["findings"].append("LibreOffice did not produce a PDF. Only structural checks ran.")
                else:
                    read_pages(built, result, delivery)
                    if delivery is not None and result["mode"] == "LibreOffice/PyMuPDF":
                        result["pdf_file"] = filename(pdf_file or deck.stem+".pdf")
                        save(delivery/result["pdf_file"], built.read_bytes())
    else:
        result["findings"].append("No office render. Only structural checks ran.")
    if result["deck"] != digest(deck.read_bytes()):
        raise ValueError("Presentation changed during readback")
    save(work/"slide_review.json", result)
    return result


def pdf_target(case, stem):
    """Use a single explicitly requested PDF filename, or the deck stem by default."""
    allowed, required = restrict(case)
    names = sorted(n for n in required if n.lower().endswith(".pdf"))
    if len(names) > 1:
        raise ValueError("A single slide deck has one rendered PDF")
    if not names and allowed:
        choices = sorted(n for n in allowed if n.lower().endswith(".pdf"))
        names = choices if len(choices) == 1 else []
    return names[0] if names else stem+".pdf", any(n.lower().endswith(".pdf") for n in required)


def render_files(record):
    """Constrain cleanup to recorded render artifacts inside the ordinary release tree."""
    if "pdf" in record:
        name = filename(record["pdf_file"])
        if not name.lower().endswith(".pdf"):
            raise ValueError("Invalid PDF filename in render record")
        yield name, record["pdf"]
    for i, page in enumerate(record["pages"], 1):
        yield f"previews/slide-{i:03d}.png", page["png_sha256"]


def review_delivery(deck, work, case, template, build):
    """Export on a draft, then verify its exact paginated output without rendering a second time."""
    folder = deck.parent
    manifest = folder/"render.json"
    name, required = pdf_target(case, deck.stem)
    if build:
        prior = read(manifest) if manifest.is_file() else {}
        result = inspect_deck(deck, work, template=template, delivery=folder, pdf_file=name)
        if prior:
            current = dict(render_files(result))
            for old, checksum in render_files(prior):
                path = folder/old
                if old not in current and path.is_file() and digest(path.read_bytes()) == checksum:
                    path.unlink()
        save(manifest, result)
    else:
        result = read(manifest)
        checks = structural(deck, template)
        if any(result.get(key) != checks[key] for key in ("deck", "protected", "slide_parts")):
            raise ValueError("Rendering record belongs to another presentation")
        if "pdf" in result:
            if result.get("pdf_file") != name or len(result["pages"]) != result["slide_parts"]:
                raise ValueError("Rendered files no longer match the requested PDF or slide count")
            for artifact, checksum in render_files(result):
                if digest((folder/artifact).read_bytes()) != checksum:
                    raise ValueError("Rendered artifact changed: "+artifact)
            read_pages(folder/name, checks)
            if checks["mode"] == "OOXML":
                if required:
                    raise ValueError("Required PDF verification needs PyMuPDF")
                result["findings"].extend(checks["findings"])
            elif checks["pages"] != result["pages"]:
                raise ValueError("Page readback differs from the delivered PDF")
        elif result.get("mode") != "OOXML" or result["pages"]:
            raise ValueError("Rendering record has no PDF")
        save(work/"slide_review.json", result)
    if required and result.get("mode") != "LibreOffice/PyMuPDF":
        raise ValueError("Required PDF needs LibreOffice and PyMuPDF. "+", ".join(result["findings"]))
    return result
