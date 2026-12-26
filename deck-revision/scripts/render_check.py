import sys; sys.dont_write_bytecode = True
import colorsys
import contextlib
import posixpath
import hashlib
import json
import re
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from workflow import filename, read, restrict, save, scratch
from zipfile import ZipFile

PROTECTED = re.compile(r"ppt/(?:slideMasters|slideLayouts|theme)/[^/]+\.xml$")
SLIDE = re.compile(r"ppt/slides/slide[0-9]+\.xml$")
AUTOMATIC = ("normAutofit", "normAutoFit", "spAutoFit")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixed_slide(raw, tidy=False):
    """Disable silent resizing only on slide parts the caller is authorized to modify."""
    from xml.dom import minidom
    drawing = "http://schemas.openxmlformats.org/drawingml/2006/main"
    presentation = "http://schemas.openxmlformats.org/presentationml/2006/main"
    doc = minidom.parseString(raw)
    changed = False
    for kind in AUTOMATIC:
        for flag in list(doc.getElementsByTagNameNS(drawing, kind)):
            prefix = flag.prefix + ":" if flag.prefix else ""
            off = doc.createElementNS(drawing, prefix+"noAutofit")
            flag.parentNode.replaceChild(off, flag)
            changed = True
    if tidy:
        for shape in list(doc.getElementsByTagNameNS(presentation, "sp")):
            entries = shape.getElementsByTagNameNS(presentation, "ph")
            if not entries or entries[0].getAttribute("type") in ("dt", "ftr", "sldNum"):
                continue
            if shape.getElementsByTagNameNS(drawing, "fld") or shape.getElementsByTagNameNS(drawing, "blip"):
                continue
            if any(child.data.strip() for label in shape.getElementsByTagNameNS(drawing, "t")
                   for child in label.childNodes if child.nodeType in (3, 4)):
                continue
            shape.parentNode.removeChild(shape)
            changed = True
    return doc.toxml(encoding="utf-8") if changed else raw


MIN_CONTRAST = 4.5


def rgb(value):
    if isinstance(value, str):
        value = value.removeprefix("#")
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
            raise ValueError("Use a six-digit sRGB color")
        return tuple(bytes.fromhex(value))
    if len(value) != 3 or not all(0 <= v <= 255 for v in value):
        raise ValueError("Use three 8-bit channels")
    return tuple(value)


def contrast_ratio(foreground, background):
    """WCAG relative luminance. Compare the unrounded ratio with the requested threshold."""
    def luminance(color):
        channels = [c/255 for c in rgb(color)]
        linear = [c/12.92 if c <= .04045 else ((c+.055)/1.055)**2.4 for c in channels]
        return sum(c*k for c,k in zip(linear, (.2126, .7152, .0722)))
    light, dark = sorted([luminance(foreground), luminance(background)], reverse=True)
    return (light+.05)/(dark+.05)


def color_node(node, palette, backdrop=None):
    """Resolve direct sRGB, system and scheme colors with their DrawingML transformations."""
    if node is None:
        return None
    kind = node.tag.split("}")[-1]
    code = node.get("val", "")
    if kind == "sysClr":
        code = node.get("lastClr", "")
    elif kind == "schemeClr":
        code = palette.get(code, "")
    elif kind != "srgbClr":
        return None
    if not re.fullmatch("[A-Fa-f0-9]{6}", code):
        return None
    values = [n/255 for n in rgb(code)]
    alpha = 1
    for adjustment in node:
        op = adjustment.tag.split("}")[-1]
        if not re.fullmatch(r"-?\d+", adjustment.get("val", "")):
            return None
        amount = int(adjustment.get("val"))/100000
        if op == "alpha":
            alpha = amount
        elif op in ("lumMod", "lumOff"):
            h, light, sat = colorsys.rgb_to_hls(*values)
            light = light*amount if op == "lumMod" else light+amount
            values = colorsys.hls_to_rgb(h, max(0, min(1, light)), sat)
        elif op in ("tint", "shade"):
            values = [v*amount + (1-amount if op == "tint" else 0) for v in values]
        else:
            return None
    if not 0 <= alpha <= 1 or any(not 0 <= v <= 1 for v in values):
        return None
    if alpha != 1:
        if backdrop is None:
            return None
        return tuple(round(v*255*alpha + bg*(1-alpha)) for v,bg in zip(values, backdrop))
    return tuple(round(v*255) for v in values)


def contrast_runs(archive, member, root):
    """Resolve slide, layout, master and theme colors without modifying any slide parts."""
    empty = ET.Element("empty")
    def related(owner, kind):
        folder, leaf = posixpath.split(owner)
        sidecar = posixpath.join(folder, "_rels", leaf+".rels")
        if sidecar in archive.NameToInfo:
            for rel in ET.fromstring(archive.read(sidecar)):
                if rel.get("TargetMode") != "External" and rel.get("Type", "").endswith("/"+kind):
                    name = posixpath.normpath(posixpath.join(folder, rel.get("Target", ""))).lstrip("/")
                    if name in archive.NameToInfo:
                        return name, ET.fromstring(archive.read(name))
        return "", empty

    layout_name, layout = related(member, "slideLayout")
    master_name, master = related(layout_name, "slideMaster")
    _, theme = related(master_name, "theme")
    palette = {}
    for entry in theme.findall(".//{*}clrScheme/*"):
        if len(entry):
            color = color_node(entry[0], {})
            if color is not None:
                palette[entry.tag.split("}")[-1]] = bytes(color).hex()
    mapping = {"tx1":"dk1", "tx2":"dk2", "bg1":"lt1", "bg2":"lt2"}
    for source in (master,layout,root):
        for element in source.findall("./{*}clrMap")+source.findall("./{*}clrMapOvr/{*}overrideClrMapping"):
            mapping.update(element.attrib)
    palette.update({name:palette.get(alias,"") for name,alias in mapping.items()})

    def fill(nodes, default, background):
        for props in nodes:
            if props is None:
                continue
            if props.tag.split("}")[-1] in ("fontRef", "fillRef", "bgRef"):
                if props.tag.endswith("bgRef") and props.get("idx") != "1001":
                    return None
                if props.tag.endswith("fillRef") and props.get("idx") != "1":
                    return default if props.get("idx") == "0" else None
                return color_node(props[0], palette, background) if len(props) else None
            for item in props:
                if item.tag.endswith("}solidFill"):
                    return color_node(item[0], palette, background) if len(item) else None
                if item.tag.endswith("}noFill"):
                    return default
                if item.tag.endswith(("}gradFill", "}blipFill", "}pattFill", "}grpFill")):
                    return None
        return default

    paper = (255,255,255)
    for source in (master, layout, root):
        bg = source.find("./{*}cSld/{*}bg")
        if bg is not None:
            paper = fill(bg, paper, paper)
    for native in root.findall(".//{*}sp") + root.findall(".//{*}tc"):
        body = native.find("./{*}txBody")
        if body is None:
            continue
        table = native.tag.endswith("}tc")
        holder = native.find("./{*}nvSpPr/{*}nvPr/{*}ph")
        kind = holder.get("type", "obj") if holder is not None else "other"
        chain = [native]
        if holder is not None:
            for layer in (layout, master):
                for shape in layer.findall(".//{*}sp"):
                    ph = shape.find("./{*}nvSpPr/{*}nvPr/{*}ph")
                    if ph is None:
                        continue
                    matches = (ph.get("idx", "0")==holder.get("idx","0") if layer is layout
                               else ph.get("type","obj") == kind)
                    if matches:
                        chain.append(shape)
                        kind = ph.get("type", kind)
                        break
        style = ("titleStyle" if kind in ("title", "ctrTitle") else
                 "bodyStyle" if kind in ("body", "obj", "subTitle") else "otherStyle")
        if table:
            # An inherited table style may band or recolor cells. Avoid assuming plain white.
            bg = fill([native.find("./{*}tcPr")], None, paper)
        else:
            bg = fill([n.find(path) for n in chain for path in ("./{*}spPr", "./{*}style/{*}fillRef")], paper, paper)
        for para in body.findall("./{*}p"):
            props = para.find("./{*}pPr")
            level = int(props.get("lvl", "0"))+1 if props is not None else 1
            defaults = [para.find("./{*}pPr/{*}defRPr")]
            for shape in chain:
                defaults.extend([shape.find("./{*}txBody/{*}lstStyle/{*}lvl%dpPr/{*}defRPr" % level),
                                 shape.find("./{*}style/{*}fontRef")])
            if not table:
                defaults.append(master.find("./{*}txStyles/{*}"+style+"/{*}lvl%dpPr/{*}defRPr" % level))
            for run in para:
                text = run.findtext("./{*}t", "").strip()
                if not text:
                    continue
                fg = fill([run.find("./{*}rPr"), *defaults], None, bg)
                ratio = contrast_ratio(fg,bg) if fg is not None and bg is not None else None
                yield dict(member=member, text=text[:120], foreground=bytes(fg).hex() if fg else None,
                           background=bytes(bg).hex() if bg else None, ratio=ratio,
                           passed=ratio >= MIN_CONTRAST if ratio is not None else None)


def contrast_summary(runs):
    known = [r for r in runs if r["ratio"] is not None]
    return dict(threshold=MIN_CONTRAST, checked=len(known), unresolved=len(runs)-len(known),
                failed=sum(not row["passed"] for row in known),
                minimum=min((r["ratio"] for r in known), default=None), runs=runs)


def structural(deck, template=None):
    """Compare master parts without reserializing them, then inspect slide XML on disk."""
    with ZipFile(deck) as archive:
        parts = {p: digest(archive.read(p)) for p in archive.namelist() if PROTECTED.fullmatch(p)}
        slides = [p for p in archive.namelist() if SLIDE.fullmatch(p)]
        if not slides:
            raise ValueError("No slide parts in saved presentation")
        alerts, runs = [], []
        for name in sorted(slides):
            root = ET.fromstring(archive.read(name))
            runs.extend(contrast_runs(archive, name, root))
            if any(root.find(".//{*}"+kind) is not None for kind in AUTOMATIC):
                alerts.append(name + " contains automatic text sizing")
            for frame in root.findall(".//{*}sp"):
                if frame.find(".//{*}ph") is None or frame.find(".//{*}fld") is not None:
                    continue
                ph = frame.find(".//{*}ph")
                if ph.get("type") not in ("sldNum", "ftr", "dt") and not any(
                        (v.text or "").strip() for v in frame.findall(".//{*}t")):
                    alerts.append(name + " contains an empty placeholder")
                    break
    contrast = contrast_summary(runs)
    for row in runs:
        if row["passed"] is False:
            alerts.append(f"{row['member']} WCAG contrast {row['ratio']:.3f}:1 below 4.5:1 for {row['text']!r}")
    if contrast["unresolved"]:
        alerts.append(f"Inspect {contrast['unresolved']} text runs with unresolved foreground or background colors.")
    if template is not None:
        with ZipFile(template) as source:
            altered = [p for p in source.namelist() if PROTECTED.fullmatch(p)
                       and parts.get(p) != digest(source.read(p))]
            if altered:
                raise ValueError("Protected slide design changed in " + ", ".join(altered))
    return {"deck": digest(Path(deck).read_bytes()), "protected": parts, "slide_parts": len(slides),
            "contrast": contrast, "findings": alerts, "mode": "OOXML", "pages": []}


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


def rendered_contrast(page, pdf, pixmap):
    """Cross-check rendered spans, including chart labels and native table text."""
    text = page.get_text("dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)
    raw = pixmap.samples
    scale_x, scale_y = pixmap.width/page.rect.width, pixmap.height/page.rect.height
    runs = []
    for block in text["blocks"]:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if not span["text"].strip():
                    continue
                rect = (pdf.Rect(span["bbox"]) * page.rotation_matrix) & page.rect
                x0, x1 = max(0,int(rect.x0*scale_x)), min(pixmap.width,int(rect.x1*scale_x))
                y0, y1 = max(0,int(rect.y0*scale_y)), min(pixmap.height,int(rect.y1*scale_y))
                samples = Counter()
                for y in range(y0,y1,max(1,(y1-y0)//30)):
                    for x in range(x0,x1,max(1,(x1-x0)//90)):
                        offset = y*pixmap.stride + x*3
                        samples[raw[offset:offset+3]] += 1
                background = None
                if samples:
                    color, count = samples.most_common(1)[0]
                    if count >= .50 * sum(samples.values()):
                        background = color.hex()
                foreground = f"{span['color'] & 0xffffff:06x}"
                ratio = contrast_ratio(foreground, background) if background else None
                runs.append(dict(text=span["text"][:120], bbox=list(rect), foreground=foreground,
                                 background=background, ratio=ratio,
                                 passed=ratio >= MIN_CONTRAST if ratio is not None else None))
    return contrast_summary(runs)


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
            pixmap = page.get_pixmap(dpi=145, colorspace=pdf.csRGB, alpha=False)
            preview = pixmap.tobytes("png")
            data["contrast"] = scan = rendered_contrast(page, pdf, pixmap)
            if scan["failed"]:
                data["findings"].append(f"WCAG contrast below 4.5:1 for {scan['failed']} rendered text spans")
            if scan["unresolved"]:
                data["findings"].append(f"Inspect {scan['unresolved']} spans on varying backgrounds")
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
        if any(result.get(key) != checks[key] for key in ("deck", "protected", "slide_parts", "contrast")):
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
