import sys; sys.dont_write_bytecode = True
import math
import contextlib
import json
import io
import shutil
import struct
import subprocess
from pathlib import Path
import re
import unicodedata
import zlib
import xml.etree.ElementTree as ET
from xml.parsers.expat import ExpatError
from collections import Counter

try:
    import style_panels as panels
    import assets
except ImportError as exc:
    raise RuntimeError("Keep both panel scripts together") from exc


def _measure(raw, em=16, span=None):
    token = str(raw).strip()
    if token.endswith("%") and span is not None:
        value = float(token[:-1])*span/100
    elif token.endswith("em"):
        value = float(token[:-2])*em
    else:
        value = panels.length(token)
    if not math.isfinite(value):
        raise ValueError("Nonfinite SVG dimension")
    return value


def _viewport(node):
    spec = node.get("viewBox")
    if spec:
        x, y, w, h = map(_measure, re.split(r"[\s,]+", spec.strip()))
    else:
        x, y, w, h = 0, 0, _measure(node.get("width")), _measure(node.get("height"))
    if min(w, h) <= 0:
        raise ValueError("Expected a positive SVG canvas")
    return x, y, w, h


def _compose(left, right):
    a, b, c, d, e, f = left
    u, v, w, z, x, y = right
    return a*u+c*v, b*u+d*v, a*w+c*z, b*w+d*z, a*x+c*y+e, b*x+d*y+f


def _placement(matrix, spec):
    tail = spec.strip()
    while tail and tail != "none":
        part = re.match(r"(\w+)\s*\(([^()]*)\)[,\s]*", tail)
        if not part:
            raise ValueError("Invalid SVG transform")
        tail = tail[part.end():]
        kind, args = part.groups()
        p = [_measure(x) for x in re.split(r"[\s,]+", args.strip())]
        if kind == "translate" and len(p) in (1, 2):
            local = 1, 0, 0, 1, p[0], p[1] if len(p) == 2 else 0
        elif kind == "scale" and len(p) in (1, 2):
            local = p[0], 0, 0, p[-1], 0, 0
        elif kind == "rotate" and len(p) in (1, 3):
            x, y = (p[1], p[2]) if len(p) == 3 else (0, 0)
            angle = math.radians(p[0])
            c, s = math.cos(angle), math.sin(angle)
            local = c, s, -s, c, x*(1-c)+s*y, y*(1-c)-s*x
        elif kind == "matrix" and len(p) == 6:
            local = p
        else:
            raise ValueError("Unsupported SVG transform " + kind)
        matrix = _compose(matrix, local)
    return matrix


def _presentation(node):
    props = dict(node.attrib)
    for decl in node.get("style", "").split(";"):
        key, sep, raw = decl.partition(":")
        if sep:
            props[key.strip()] = raw.split("!important")[0].strip()
    return props


def _invisible(style):
    return (style.get("display") == "none" or style.get("visibility") in ("hidden", "collapse")
            or _measure(style.get("opacity", 1), span=1) == 0)


def _label_boxes(node, size, anchor):
    # Anchor each absolute text chunk as a whole, including inline subscripts.
    chunks = []
    x = y = 0

    def emit(text, font):
        nonlocal x
        if not text:
            return
        text = re.sub(r"\s+", " ", text)
        if not chunks[-1][2]:
            text = text.lstrip()
        width = font*sum(1 if unicodedata.east_asian_width(c) in "WF" else .32 if c in " ilI.," else .58
                         for c in text if not unicodedata.combining(c))
        if width:
            chunks[-1][2].append((x, y, width, font))
            x += width

    def read(part, font, align):
        nonlocal x, y
        props = _presentation(part)
        if _invisible(props):
            return
        if part is not node:
            font = _measure(props.get("font-size", font), font, font)
            align = props.get("text-anchor", align)
        if not chunks or "x" in props or "y" in props:
            x = _measure(props.get("x", x), font)
            y = _measure(props.get("y", y), font)
            chunks.append((x, align, []))
        x += _measure(props.get("dx", 0), font)
        y += _measure(props.get("dy", 0), font)
        emit(part.text, font)
        for child in part:
            if child.tag.rsplit("}", 1)[-1] == "tspan":
                read(child, font, align)
            emit(child.tail, font)

    read(node, size, anchor)
    for origin, align, runs in chunks:
        if runs:
            end, _, width, _ = runs[-1]
            shift = (end+width-origin)*{"start": 0, "middle": .5, "end": 1}[align]
            for left, baseline, width, font in runs:
                yield left-shift, baseline-.8*font, width, 1.02*font


def inspect_layout(root):
    """Estimate extents in root SVG coordinates without a platform font dependency."""
    left, top, width, height = _viewport(root)
    refs = {"#"+n.get("id"): n for n in root.iter() if n.get("id")}
    issues, objects = [], []

    def record(name, kind, matrix, box, owner):
        x, y, w, h = box
        if w <= 0 or h <= 0:
            raise ValueError("Nonpositive geometry on " + name)
        a, b, c, d, e, f = matrix
        xs, ys = zip(*[(a*u+c*v+e, b*u+d*v+f) for u in (x, x+w) for v in (y, y+h)])
        if not all(math.isfinite(t) for t in xs+ys):
            raise ValueError("Nonfinite projected SVG bounds")
        x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
        if x1 < left-.25 or y1 < top-.25 or x2 > left+width+.25 or y2 > top+height+.25:
            issues.append("Possible canvas clipping of " + name)
        if kind in ("text", "use"):
            for other, tag, node, u, v, r, s in objects:
                if node is not owner:
                    if min(x2, r)-max(x1, u) > .25 and min(y2, s)-max(y1, v) > .25:
                        issues.append("Possible overlap between " + other + " and " + name)
            objects.append((name, kind, owner, x1, y1, x2, y2))

    def visit(node, matrix, size, anchor):
        kind = node.tag.rsplit("}", 1)[-1]
        if kind in ("defs", "symbol", "marker", "pattern", "clipPath", "mask", "metadata"):
            return
        p = _presentation(node)
        if _invisible(p):
            return
        matrix = _placement(matrix, p.get("transform", ""))
        size = _measure(p.get("font-size", size), size, size)
        anchor = p.get("text-anchor", anchor)
        name = node.get("id", kind+"-"+str(len(objects)+1))
        if kind == "text":
            for box in _label_boxes(node, size, anchor):
                record(name, kind, matrix, box, node)
            return
        if kind in ("use", "rect"):
            x, y = _measure(p.get("x", 0), size, width), _measure(p.get("y", 0), size, height)
            if kind == "use":
                ref = p.get("href", p.get("{http://www.w3.org/1999/xlink}href"))
                if ref not in refs:
                    issues.append("Unresolved icon " + name)
                    return
                if "width" not in p or "height" not in p:
                    _, _, w, h = _viewport(refs[ref])
                    p.setdefault("width", w)
                    p.setdefault("height", h)
            box = x, y, _measure(p.get("width"), size, width), _measure(p.get("height"), size, height)
            record(name, kind, matrix, box, node)
        elif kind in ("circle", "ellipse"):
            x, y = _measure(p.get("cx", 0)), _measure(p.get("cy", 0))
            rx, ry = _measure(p.get("rx", p.get("r"))), _measure(p.get("ry", p.get("r")))
            record(name, kind, matrix, (x-rx, y-ry, 2*rx, 2*ry), node)
        for child in node:
            visit(child, matrix, size, anchor)

    visit(root, (1, 0, 0, 1, 0, 0), 16, "start")
    return list(dict.fromkeys(issues))



def topology(root):
    """Capture placement, shape paths, effect labels, marker direction and icon references in document order."""
    records = []
    def walk(node, path):
        kind = node.tag.rsplit("}", 1)[-1]
        if node.get("data-panel-canvas") == "true" or node.get("data-panel-library") == "true":
            return
        attrs = _presentation(node)
        locked = {k: v for k, v in attrs.items() if k not in
                  ("style", "fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity",
                   "font-size", "font-family") and not (kind == "rect" and k in ("rx", "ry"))}
        records.append((path, kind, locked))
        position = 0
        for child in node:
            if child.get("data-panel-canvas") != "true" and child.get("data-panel-library") != "true":
                walk(child, path+(position,))
                position += 1
    walk(root, ())
    return records


_BACKENDS = ("resvg_py", "cairosvg", "rsvg-convert", "PyMuPDF")
_PNG = b"\x89PNG\r\n\x1a\n"


def raster_review(saved, target):
    """Isolate native renderers. A process-level crash skips to the next backend."""
    child = ("import sys,json; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
             "from audit import render_sample; "
             "print(json.dumps(render_sample(sys.stdin.buffer.read(),Path(sys.argv[2]),int(sys.argv[3]))))")
    for start in range(len(_BACKENDS)):
        try:
            proc = subprocess.run([sys.executable, "-I", "-B", "-c", child, Path(__file__).resolve().parent,
                                   target, str(start)], input=saved, capture_output=True, timeout=12)
            if proc.returncode == 0:
                return json.loads(proc.stdout.splitlines()[-1])
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            continue
    return dict(mode="geometry", note="Renderer did not complete. Inspect the SVG.")


def _render_png(backend, saved, width, height):
    if backend == "resvg_py":
        try:
            import resvg_py
        except ImportError:
            raise
        return resvg_py.svg_to_bytes(svg_string=saved.decode("utf-8"), width=width, height=height, dpi=96.)
    if backend == "cairosvg":
        try:
            import cairosvg
        except ImportError:
            raise
        return cairosvg.svg2png(bytestring=saved, output_width=width, output_height=height)
    if backend == "rsvg-convert":
        binary = shutil.which("rsvg-convert")
        if not binary:
            raise FileNotFoundError(backend)
        return subprocess.run([binary, "--format=png", "--width", str(width), "--height", str(height)],
                              check=True, input=saved, capture_output=True, timeout=8).stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import pymupdf as engine
    except ImportError:
        raise
    with engine.open(stream=saved, filetype="svg") as doc:
        page = doc[0]
        matrix = engine.Matrix(width/page.rect.width, height/page.rect.height)
        return page.get_pixmap(matrix=matrix, alpha=False).tobytes("png")


def _verify_png(data):
    """Read pixels independently of the SVG renderer. Keep the legacy mode for PyMuPDF readback."""
    panels.check(data.startswith(_PNG+b"\x00\x00\x00\rIHDR") and data.endswith(b"IEND\xaeB\x60\x82"),
                 "Incomplete PNG preview")
    w, h = struct.unpack_from(">II", data, 16)
    panels.check(0 < w*h <= 32_000_000, "Invalid preview dimensions")
    # Some decoders recover truncated image data instead of rejecting it.
    pos, image_data = 8, False
    while pos < len(data):
        length, tag = struct.unpack_from(">I4s", data, pos)
        end = pos+8+length
        panels.check(end+4 <= len(data) and zlib.crc32(data[pos+4:end]) == struct.unpack_from(">I", data, end)[0],
                     "Corrupt PNG chunk")
        image_data |= tag == b"IDAT"
        pos = end+4
        if tag == b"IEND":
            break
    panels.check(image_data and pos == len(data) and tag == b"IEND", "Incomplete PNG image data")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import pymupdf as engine
        disk = engine.Pixmap(data)
        panels.check((disk.width, disk.height) == (w, h), "Inconsistent preview dimensions")
        pixels, channels, reader = disk.samples, disk.n, "PyMuPDF"
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError):
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            pixels, channels, reader = img.convert("RGBA").tobytes(), 4, "Pillow"
    panels.check(len(pixels) == w*h*channels and channels > 0, "Incomplete preview pixels")
    def pixel(i):
        return pixels[i*channels:(i+1)*channels]
    background = Counter(pixel(i) for i in (0, w-1, w*h-1, w*(h-1))).most_common(1)[0][0]
    boundary = set(range(w)) | set(range((h-1)*w, h*w))
    for y in range(1, h-1):
        boundary.update((y*w, y*w+w-1))
    edge_ink = sum(pixel(i) != background for i in boundary)
    blank = pixels == background*(w*h)
    return dict(mode=reader, width=w, height=h, digest=panels.digest(data),
                edge_pixels=edge_ink, uniform=blank, visual_review=blank or edge_ink > 0)


def _canvas(saved):
    doc = panels.parse(saved)
    panels.check(not doc.getElementsByTagNameNS("*", "image"), "External raster in SVG")
    root = doc.documentElement
    _, _, w, h = panels.viewport(root)
    # The final CSS footprint can be different from the SVG user-coordinate system.
    def length(key):
        value = root.getAttribute(key).strip()
        return _measure(value) if value and not value.endswith("%") else None
    width, height = length("width"), length("height")
    if width is None:
        width = height*w/h if height is not None else w
    if height is None:
        height = width*h/w
    panels.check(min(width, height) > 0 and all(map(math.isfinite, (width, height))), "Invalid canvas")
    return width, height


def render_sample(saved, target, start=0):
    """Prefer full SVG support for markers and alpha, checking the actual PNG on disk."""
    fallback = dict(mode="geometry", note="Inspect SVG in a viewer. Local rasterization unavailable.")
    if target is None:
        return fallback
    try:
        width, height = _canvas(saved)
        scale = min(2., 2400/max(width, height))
        w, h = (max(1, round(v*scale)) for v in (width, height))
        target.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, TypeError, ArithmeticError, AttributeError, ET.ParseError, ExpatError):
        return fallback
    with contextlib.redirect_stdout(sys.stderr):
        for backend in _BACKENDS[start:]:
            try:
                data = _render_png(backend, saved, w, h)
                report = _verify_png(data)
                panels.save(target, data)
                panels.check(target.read_bytes() == data, "Raster changed on read-back")
                report.update(backend=backend, canvas_width=width, canvas_height=height)
                return report
            except Exception:
                # Optional native bindings raise backend-specific exceptions on unsupported SVG.
                continue
    return fallback


def _tag_sheet(data):
    """Identify generated previews without a sidecar or a filename-only deletion rule."""
    body = b"tEXtpanel-palette\0contact-sheet-v1 "+panels.digest(data).encode("ascii")
    chunk = struct.pack(">I", len(body)-4)+body+struct.pack(">I", zlib.crc32(body))
    return data[:-12]+chunk+data[-12:]


def _clear_sheet(target):
    if not target.is_file() or target.is_symlink() or target.stat().st_size > 128_000_000:
        return
    data = target.read_bytes()
    tag_size = len(_tag_sheet(b""))
    if data.startswith(_PNG) and len(data) > tag_size+12:
        original = data[:-12-tag_size]+data[-12:]
        if _tag_sheet(original) == data:
            target.unlink()


def contact_sheet(work, records):
    """Place verified previews at one common CSS-pixel scale in the working directory."""
    target = work.resolve()/"previews"/"contact_sheet.png"
    panels.check(not target.is_symlink() and target.resolve() == target, "Refusing linked review sheet path")
    items = []
    for row in records:
        render = row["render"]
        if render["mode"] in ("geometry", "supplied raster"):
            continue
        path = panels.source(work.resolve(), "previews/"+row["file"]+".png")
        if path.is_file() and panels.digest(path.read_bytes()) == render["digest"]:
            items.append((path, row["file"], render.get("canvas_width", render["width"]),
                          render.get("canvas_height", render["height"])))
    if len(items) < 2:
        _clear_sheet(target)
        return None
    scale = min(1., 8000/sum(item[2] for item in items), 3000/max(item[3] for item in items))
    tiles, x = [], 16
    for path, name, width, height in items:
        w, h = max(1, round(width*scale)), max(1, round(height*scale))
        cell = max(w, len(name)*10+8)
        tiles.append((path, name, x, x+(cell-w)//2, w, h))
        x += cell+16
    size = (x, max(t[-1] for t in tiles)+54)
    panels.check(size[0]*size[1] <= 32_000_000, "Too many panels for one review sheet")
    try:
        from PIL import Image, ImageDraw, ImageFont
        sheet = Image.new("RGB", size, "#EDF1F4")
        draw = ImageDraw.Draw(sheet)
        try:
            font = ImageFont.load_default(size=15)
        except TypeError:
            font = ImageFont.load_default()
        for path, name, left, x, w, h in tiles:
            try:
                draw.text((left, 10), name, font=font, fill="#162C38")
            except UnicodeEncodeError:
                draw.text((left, 10), name.encode("ascii", "backslashreplace").decode(), font=font, fill="#162C38")
            with Image.open(path) as image:
                tile = image.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
                sheet.paste(tile, (x, 38), tile)
        buf = io.BytesIO()
        sheet.save(buf, "PNG")
        data = buf.getvalue()
    except ImportError:
        with contextlib.redirect_stdout(sys.stderr):
            import pymupdf as engine
        with engine.open() as doc:
            page = doc.new_page(width=size[0], height=size[1])
            for path, name, left, x, w, h in tiles:
                page.insert_text((left, 24), name, fontsize=14)
                page.insert_image(engine.Rect(x, 38, x+w, 38+h), stream=path.read_bytes())
            data = page.get_pixmap(alpha=False).tobytes("png")
    data = _tag_sheet(data)
    _verify_png(data)
    panels.save(target, data)
    panels.check(target.read_bytes() == data, "Review sheet changed on read-back")
    return target.relative_to(work.resolve()).as_posix()


def appearance(saved, scheme):
    """Compute each painted feature against the common canvas without flattening alpha."""
    doc = panels.parse(saved)
    rules = panels.stylesheet(doc)
    colors = Counter()
    def walk(node, inherited, strength):
        kind = node.localName
        if kind in ("defs", "marker", "symbol", "clipPath", "mask", "pattern", "linearGradient", "radialGradient"):
            return
        local = {k: node.getAttribute(k) for k in node.attributes.keys()}
        local.update(panels.effective(node, rules))
        if local.get("display") == "none":
            return
        strength *= panels.opacity(local.get("opacity", 1))
        attrs = dict(inherited)
        attrs.update({k: v for k, v in local.items() if v != "inherit"})
        if kind in panels.SHAPES or kind in ("text", "tspan"):
            for field in ("fill", "stroke"):
                paint = attrs.get(field, "none")
                if paint.lower() in ("none", "currentcolor") or paint.lower().startswith("url("):
                    continue
                if field == "fill" and kind in ("line", "polyline"):
                    continue
                alpha = panels.opacity(attrs.get(field+"-opacity", 1))
                sample = panels.composite(paint, scheme["background"], strength, alpha)
                colors[sample] += 1
        for child in node.childNodes:
            if child.nodeType == child.ELEMENT_NODE:
                walk(child, attrs, strength)
    walk(doc.documentElement, {}, 1)
    return dict(colors)


_MARKER_KEYS = ("marker", "marker-start", "marker-mid", "marker-end")
_GEOMETRY = ("id", "data-node", "data-role", "data-slot", "data-index", "data-effect",
             "x", "y", "dx", "dy", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
             "width", "height", "points", "d", "transform", "viewBox", "refX", "refY", "orient",
             "markerWidth", "markerHeight", "markerUnits", "baseline-shift", "href", "xlink:href")
_SCIENCE_TOKENS = re.compile(r"[+−-]?\d+(?:[.,]\d+)?(?:[Ee][+−-]?\d+)?|[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+|[A-Za-zµμ°Ω%]+")


def _attrs(node):
    return {**dict(node.attributes.items()), **panels.effective(node, [])}


def _geometry(node):
    props = _attrs(node)
    return {k: props[k] for k in _GEOMETRY if k in props and
            not (node.localName == "rect" and k in ("rx", "ry"))}


def _label(node, terms):
    """Project authorized phrases across span boundaries without editing the source DOM."""
    runs, spans = [], []
    def read(part):
        start = len(runs)
        for child in part.childNodes:
            if child.nodeType in (3, 4):
                runs.append(child.data)
            elif child.localName in ("tspan", "textPath", "a"):
                read(child)
        if part is not node:
            spans.append((part, start, len(runs)))
    read(node)
    raw = "".join(runs)
    regex, words = terms
    if regex:
        # A replacement belongs to the span containing the first source character.
        # Track each match once, including matches crossing multiple tspan elements.
        projected = []
        offset = 0
        matches = iter(regex.finditer(raw))
        match = next(matches, None)
        for run in runs:
            end = offset+len(run)
            chunk = []
            while match is not None and match.start() < end:
                if match.start() >= offset:
                    chunk.extend((raw[offset:match.start()], words[match[0]]))
                offset = min(end, match.end())
                if match.end() > end:
                    break
                match = next(matches, None)
            chunk.append(raw[offset:end])
            projected.append("".join(chunk))
            offset = end
        runs = projected
    expected = "".join(runs)
    return dict(text=expected, tokens=_SCIENCE_TOKENS.findall(expected), position=_geometry(node),
                spans=[dict(kind=part.localName, position=_geometry(part), text="".join(runs[a:b]))
                       for part, a, b in spans])


def _marker_shapes(root, edges):
    # Preserve the bar or arrowhead itself as well as the direction of its reference.
    markers = {m.getAttribute("id"): m for m in root.getElementsByTagNameNS("*", "marker")}
    referenced = {}
    for edge in edges:
        for link in edge["markers"].values():
            match = re.fullmatch(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", link)
            panels.check(match and match[1] in markers, "Missing arrow or inhibition marker")
            key = match[1]
            if key not in referenced:
                marker = markers[key]
                referenced[key] = [dict(kind=n.localName, geometry=_geometry(n))
                                   for n in (marker, *marker.getElementsByTagName("*"))]
    return referenced


def _science(root, terms=(None, {}), groups=(), icons=None):
    """Record the authorized post-replacement topology directly from the unmounted drawing."""
    removed = {n for _, group in groups for n in group}
    replacements = {group[0]: key for key, group in groups}
    shapes, edges, labels, uses = [], [], [], []
    inherited_keys = ("fill", "stroke-dasharray", "stroke-dashoffset", "data-effect", *_MARKER_KEYS)

    def walk(node, inherited, transforms):
        kind = node.localName
        if kind in ("defs", "marker", "symbol", "mask", "clipPath", "pattern", "metadata") or (
                node.getAttribute("data-panel-canvas") == "true"):
            return
        if node in removed:
            if node in replacements:
                key = replacements[node]
                uses.append(dict(asset=key, href="#"+icons[key]["symbol"]))
            return
        attrs = _attrs(node)
        style = dict(inherited)
        style.update({k: attrs[k] for k in inherited_keys if k in attrs and attrs[k] != "inherit"})
        if "transform" in attrs:
            transforms = [*transforms, attrs["transform"]]
        if kind == "text":
            labels.append(dict(transforms=transforms, **_label(node, terms)))
            return
        if kind == "use":
            ref = attrs.get("href") or attrs.get("xlink:href")
            if "data-panel-asset" in attrs:
                uses.append(dict(asset=attrs["data-panel-asset"], href=ref))
            else:
                uses.append(dict(position=_geometry(node), transforms=transforms, href=ref))
        if kind in panels.SHAPES:
            links = {k: style[k] for k in _MARKER_KEYS if style.get(k, "none") != "none"}
            role = attrs.get("data-role")
            edge = (links or role == "connector" or attrs.get("data-effect") or kind in ("line", "polyline")
                    or (kind == "path" and style.get("fill") == "none" and role != "node"))
            record = dict(kind=kind, geometry=_geometry(node), transforms=transforms)
            if edge:
                record.update(markers=links, effect=style.get("data-effect"), dash=style.get("stroke-dasharray", "none"),
                              offset=style.get("stroke-dashoffset", "0"))
                edges.append(record)
            else:
                shapes.append(record)
        for child in node.childNodes:
            if child.nodeType == 1:
                walk(child, style, transforms)
    # Carry the full transform chain through groups to preserve endpoint coordinates.
    walk(root, {}, [])
    nodes = json.dumps(shapes, sort_keys=True, ensure_ascii=False).encode()
    count = sum(n["geometry"].get("data-role") != "background" for n in shapes)+len(uses)
    return dict(canvas=_geometry(root), labels=labels, connectors=edges, connector_count=len(edges), node_count=count,
                marker_shapes=_marker_shapes(root, edges),
                nodes_sha256=panels.digest(nodes), uses=uses, asset_counts=dict(Counter(
                    item["asset"] for item in uses if "asset" in item)))


def _check_symbols(root):
    refs = {n.getAttribute("id"): n for n in root.getElementsByTagName("*") if n.hasAttribute("id")}
    checked = set()
    for node in assets.visible_nodes(root):
        if node.localName != "use":
            continue
        ref = node.getAttribute("href") or node.getAttributeNS(panels.XLINK, "href")
        target = refs.get(ref[1:])
        panels.check(ref.startswith("#") and target is not None and target.localName == "symbol",
                     "Unresolved icon reference or missing symbol "+ref)
        if ref not in checked:
            panels.check(assets.has_geometry(target), "Empty or invisible symbol "+ref)
            checked.add(ref)


def freeze_science(scoped, terms, icons):
    """Freeze labels, connections and authorized placeholders before assets.mount can change them."""
    root = panels.parse(scoped).documentElement
    groups = assets.replacement_groups(root, icons) if icons else []
    frozen = _science(root, terms, groups, icons)
    frozen["source"] = dict(labels=[_label(n, (None, {}))["text"] for n in assets.visible_nodes(root)
                                   if n.localName == "text"],
                            node_count=frozen["node_count"]+sum(len(nodes)-1 for _, nodes in groups))
    return frozen


def verify_science(saved, frozen):
    """Re-open the delivered bytes and compare with the pre-mount baseline, including nested labels."""
    root = panels.parse(saved).documentElement
    _check_symbols(root)
    current = _science(root)
    for field, message in (("canvas", "Scientific canvas dimensions changed"),
                           ("labels", "Scientific label, value, unit or subscript changed"),
                           ("connectors", "Reaction endpoint, direction, marker or dash changed"),
                           ("marker_shapes", "Arrowhead or inhibition marker geometry changed"),
                           ("connector_count", "Reaction connector count changed"),
                           ("node_count", "Scientific node count changed"),
                           ("nodes_sha256", "Scientific node geometry changed"),
                           ("uses", "Icon reference changed"), ("asset_counts", "Per-panel asset count changed")):
        panels.check(current[field] == frozen[field], message)


def inspect_panel(original, saved, expected, scheme, library, frozen=None):
    require = panels.check
    if frozen is not None:
        verify_science(saved, frozen)
    else:
        _check_symbols(panels.parse(saved).documentElement)
    root, previous = ET.fromstring(saved), ET.fromstring(original)
    require(topology(previous) == topology(root), "Scientific node, geometry, icon reference or direction changed")
    protected, delivered = panels.symbols(original), panels.symbols(saved)
    require(protected.keys() <= delivered.keys() and all(
        block == protected.get(key, library.get(key)) for key, block in delivered.items()), "Symbol bytes changed")
    ids = [el.get("id") for el in root.iter() if el.get("id") is not None]
    require(all(ids) and len(ids) == len(set(ids)), "Blank or duplicate SVG ID")
    names = {n.get("id"): n.tag.rsplit("}", 1)[-1] for n in root.iter() if n.get("id")}
    counts, edges = Counter(), []
    for _, kind, attrs in topology(root):
        counts[kind] += 1
        for end in ("marker-start", "marker-mid", "marker-end", "marker"):
            link = attrs.get(end, "none")
            if link != "none":
                match = re.fullmatch(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", link)
                require(match and names.get(match[1]) == "marker", "Missing arrow or inhibition marker")
                edges.append(dict(element=attrs.get("id"), end=end, marker=match[1], effect=attrs.get("data-effect")))
    require(saved == expected, "Style, wording or source geometry differs from the declared series")
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] == "use":
            ref = node.get("href") or node.get("{http://www.w3.org/1999/xlink}href", "")
            require(ref.startswith("#") and ref[1:] in names, "Unresolved icon reference")
        if node.get("data-panel-canvas") == "true":
            require(_presentation(node)["fill"] == scheme["background"], "Mismatched background")
    try:
        findings = inspect_layout(root)
    except (ValueError, TypeError, KeyError) as exc:
        findings = ["Geometry estimate unavailable: " + str(exc)]
    widths = {_presentation(node).get("stroke-width", "1") for node in root.iter()
              if node.get("data-role") == "connector" or node.get("marker-end") or node.get("marker-start")}
    if len(widths) > 1:
        findings.append("Multiple connector widths. Review intended line hierarchy.")
    return dict(counts=dict(counts), edges=edges, colors_on_canvas=appearance(saved, scheme),
                **({"science": frozen} if frozen is not None else {}),
                symbols={k: panels.digest(v) for k, v in delivered.items()}), findings


if __name__ == "__main__":
    sys.exit(panels.entry(False))
