import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, check_fields, _contract, _fingerprints
import argparse
import hashlib
import io
import json
import posixpath
import re
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile

try:
    from lxml import etree as ET
    from PIL import Image
except ImportError:
    ET = Image = None

ns = {key: "http://schemas.openxmlformats.org/" + value for key, value in {
    "p": "presentationml/2006/main", "a": "drawingml/2006/main",
    "c": "drawingml/2006/chart",
    "r": "officeDocument/2006/relationships", "pkg": "package/2006/relationships"}.items()}
MAIN = "ppt/presentation.xml"
FIXED = re.compile(r"ppt/(?:slideMasters|slideLayouts|theme)/[^/]+\.xml$")
AUTO = {"normautofit", "spautofit"}
RID = "{" + ns["r"] + "}id"


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def write(path, value):
    if not isinstance(value, bytes):
        value = (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(value)
    Path(temp.name).replace(path)


def bundle(path):
    with zipfile.ZipFile(path) as archive:
        ensure(len(archive.namelist()) == len(set(archive.namelist())), "Duplicate package member")
        return {name: archive.read(name) for name in archive.namelist()}


def root(blob):
    return ET.fromstring(blob, ET.XMLParser(resolve_entities=False, no_network=True))


def part_name(folder, target):
    """Decode a package relationship once and prevent navigation above the archive root."""
    if not isinstance(target, str) or not target or re.search(r"%(?![A-Fa-f0-9]{2})", target):
        raise ValueError("Malformed package relationship")
    decoded = re.sub(r"(?:%[A-Fa-f0-9]{2})+",
                     lambda match: bytes.fromhex(match[0].replace("%", "")).decode("utf-8"), target)
    if any(c in decoded for c in ("\\", "\0", ":", "?", "#")) or decoded.startswith("//"):
        raise ValueError("Unsafe package relationship")
    name = posixpath.normpath(posixpath.join("" if decoded.startswith("/") else folder, decoded.lstrip("/")))
    if name in ("", ".", "..") or name.startswith("../"):
        raise ValueError("Relationship escapes the archive")
    return name


def targets(parts, owner):
    folder, name = posixpath.split(owner)
    rels = posixpath.join(folder, "_rels", name + ".rels")
    if rels not in parts:
        return {}
    return {e.get("Id"): part_name(folder, e.get("Target"))
            for e in root(parts[rels]) if e.get("TargetMode") != "External"}


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def autos(node):
    return [e for e in node.iter() if isinstance(e.tag, str) and ET.QName(e).namespace == ns["a"]
            and ET.QName(e).localname.lower() in AUTO]


def face(parts):
    return {k: sha(v) for k, v in parts.items() if FIXED.fullmatch(k)}


def inventory(parts):
    doc = root(parts[MAIN])
    links = targets(parts, MAIN)
    slides = [links[e.get(RID)] for e in doc.findall("p:sldIdLst/p:sldId", ns)]
    size = doc.find("p:sldSz", ns)
    layouts = []
    for ref in doc.findall("p:sldMasterIdLst/p:sldMasterId", ns):
        master = links[ref.get(RID)]
        choices = targets(parts, master)
        layouts.extend(choices[e.get(RID)] for e in root(parts[master]).findall("p:sldLayoutIdLst/p:sldLayoutId", ns))
    return slides, (int(size.get("cx")), int(size.get("cy"))), layouts


def selected(plan, count, layouts):
    positions = plan.get("layouts", [plan.get("layout", 1)] * count)
    ensure(count and len(positions) == count and all(type(i) is int and 1 <= i <= len(layouts) for i in positions),
           "Choose one real layout per input slide")
    return [layouts[i-1] for i in positions]


def rectangle(node):
    frames = node.xpath("./p:xfrm|./p:spPr/a:xfrm|./p:grpSpPr/a:xfrm", namespaces=ns)
    ensure(len(frames) == 1, "Object needs explicit geometry")
    start, extent = (frames[0].find("a:" + k, ns) for k in ("off", "ext"))
    return (int(start.get("x")), int(start.get("y")), int(extent.get("cx")), int(extent.get("cy")))


def intersects(box, zone):
    x, y, w, h = box
    a, b, c, d = zone
    return x < a+c and a < x+w and y < b+d and b < y+h


def _rgb(code):
    ensure(len(code) == 6, "Expected six-digit RGB")
    return tuple(int(code[k:k+2], 16) / 255 for k in (0, 2, 4))


def contrast(one, two):
    def luminance(code):
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055)**2.4 for v in _rgb(code)]
        return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))
    low, high = sorted((luminance(one), luminance(two)))
    return (high + .05) / (low + .05)


def paint(element, palette, underneath):
    import colorsys
    if element is None or element.find("a:noFill", ns) is not None:
        return underneath
    ensure(not element.xpath("./a:gradFill|./a:blipFill|./a:pattFill", namespaces=ns),
           "A nonuniform background needs a manually confirmed solid backing")
    fill = element.find("a:solidFill", ns)
    if fill is None:
        fill = element
    flavors = {"srgbClr", "schemeClr", "sysClr"}
    shade = fill if ET.QName(fill).localname in flavors else next(
        (c for c in fill if ET.QName(c).localname in flavors), None)
    if shade is None:
        ensure(ET.QName(fill).localname != "solidFill", "Unsupported solid color model")
        return underneath
    value = shade.get("lastClr", shade.get("val", ""))
    if ET.QName(shade).localname == "schemeClr":
        ensure(value in palette, "Missing theme color " + value)
        value = palette[value]
    rgb, alpha = _rgb(value), 1
    for effect in shade:
        key = ET.QName(effect).localname
        fraction = int(effect.get("val", "0")) / 100000
        if key in ("lumMod", "lumOff", "satMod"):
            h, l, s = colorsys.rgb_to_hls(*rgb)
            if key == "satMod":
                s *= fraction
            else:
                l = l * fraction if key == "lumMod" else l + fraction
            rgb = colorsys.hls_to_rgb(h, min(1, max(0, l)), min(1, max(0, s)))
        elif key in ("tint", "shade"):
            extra = 1 - fraction if key == "tint" else 0
            rgb = tuple(v * fraction + extra for v in rgb)
        elif key == "alpha":
            alpha = fraction
        elif key == "alphaMod":
            alpha *= fraction
        elif key == "alphaOff":
            alpha += fraction
    alpha = min(1, max(0, alpha))
    return "".join(f"{round(255 * (v*alpha + b*(1-alpha))):02X}" for v, b in zip(rgb, _rgb(underneath)))


def scene(parts, layout, size):
    def related(owner, prefix):
        names = [t for t in targets(parts, owner).values() if t.startswith(prefix) and t.endswith(".xml")]
        ensure(len(names) == 1, "Missing or ambiguous " + prefix + " link")
        return names[0]
    master = related(layout, "ppt/slideMasters/")
    theme = root(parts[related(master, "ppt/theme/")])
    base, page = root(parts[master]), root(parts[layout])
    palette = {"dk1": "000000", "lt1": "FFFFFF"}
    for entry in theme.findall("a:themeElements/a:clrScheme/*", ns):
        palette[ET.QName(entry).localname] = paint(entry, palette, "FFFFFF")
    mapping = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
    for node in (base.find("p:clrMap", ns), page.find("p:clrMapOvr/a:overrideClrMapping", ns)):
        if node is not None:
            mapping.update(node.attrib)
    palette.update({key: palette[name] for key, name in mapping.items() if name in palette})
    bg, zones = palette["bg1"], []
    for container in (base, page):
        bg = paint(container.find("p:cSld/p:bg/p:bgPr", ns), palette, bg)
        ref = container.find("p:cSld/p:bg/p:bgRef", ns)
        if ref is not None:
            bg = paint(ref, palette, bg)
            idx = int(ref.get("idx", "0"))
            family = "bgFillStyleLst" if idx > 1000 else "fillStyleLst"
            choices = theme.findall("a:themeElements/a:fmtScheme/a:" + family + "/*", ns)
            position = idx - (1001 if idx > 1000 else 1)
            if 0 <= position < len(choices):
                style = choices[position]
                ensure(ET.QName(style).localname in ("solidFill", "noFill"), "Unsupported theme background")
                bg = paint(style, dict(palette, phClr=bg), bg)
    width, height = size
    for container in (base, page):
        if container is base and page.get("showMasterSp", "1") in ("0", "false"):
            continue
        for shape in container.findall("p:cSld/p:spTree/*", ns):
            if shape.find(".//p:ph", ns) is not None or shape.xpath(".//p:cNvPr[@hidden='1']", namespaces=ns):
                continue
            transforms = shape.xpath("p:spPr/a:xfrm|p:grpSpPr/a:xfrm|p:xfrm", namespaces=ns)
            if not transforms:
                continue
            off, ext = (transforms[0].find("a:" + tag, ns) for tag in ("off", "ext"))
            if off is None or ext is None:
                continue
            x, y, w, h = int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))
            if x <= 0 and y <= 0 and x+w >= width and y+h >= height:
                props = shape.find("p:spPr", ns)
                if props is not None and props.find("a:solidFill", ns) is not None:
                    bg = paint(props, palette, bg)
                continue
            left, top = max(x, 0), max(y, 0)
            w, h = min(width, x+w)-left, min(height, y+h)-top
            if w > 0 and h > 0:
                zones.append((left, top, w, h))
    return bg, palette, zones


def words(slide):
    texts = []
    for par in slide.findall(".//a:p", ns):
        runs = par.xpath("./a:r/a:t|./a:fld[not(@type='slidenum')]/a:t", namespaces=ns)
        phrase = "".join(t.text or "" for t in runs)
        if phrase.strip():
            texts.append(phrase)
    return texts


def linked(parts, key, tag, attr):
    refs = targets(parts, key)
    return [parts[refs[e.get(attr)]] for e in root(parts[key]).iter(tag) if e.get(attr)]


def bodies(shape, palette, bg):
    for box in shape.findall("p:txBody", ns):
        yield box, paint(shape.find("p:spPr", ns), palette, bg)
    for cell in shape.findall(".//a:tc", ns):
        yield cell.find("a:txBody", ns), paint(cell.find("a:tcPr", ns), palette, bg)


def ratio(picture, blob):
    with Image.open(io.BytesIO(blob)) as image:
        width, height = image.size
    crop = picture.find("p:blipFill/a:srcRect", ns)
    if crop is not None:
        width *= 100000 - int(crop.get("l", 0)) - int(crop.get("r", 0))
        height *= 100000 - int(crop.get("t", 0)) - int(crop.get("b", 0))
    ensure(min(width, height) > 0, "Invalid crop")
    return width / height


def serials(slide):
    return [f.get("id") for f in slide.findall(".//a:fld[@type='slidenum']", ns)]


def notes(parts, slide):
    refs = [v for v in targets(parts, slide).values() if v.startswith("ppt/notesSlides/")]
    ensure(len(refs) <= 1, "Ambiguous speaker notes")
    if not refs:
        return []
    body = root(parts[refs[0]]).xpath(".//p:sp[.//p:ph[@type='body']]", namespaces=ns)
    return [line for item in body for line in words(item)]


def workbooks(parts, slide):
    return sorted(sha(parts[child]) for chart in targets(parts, slide).values() if chart.startswith("ppt/charts/")
                  for child in targets(parts, chart).values() if child.endswith(".xlsx"))


EDGES = ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr")


def rule_width(row, count, edge):
    """Return EMUs for the top, heading separator and bottom rules."""
    if (edge == "lnT" and row == 0) or (edge == "lnB" and row == count-1):
        return 19050
    return 12700 if edge == "lnB" and row == 0 else 0


def table_grid(table):
    return [[words(cell) for cell in row.findall("a:tc", ns)] for row in table.findall("a:tr", ns)]


def table_proof(before, after, palette, bg):
    def structure(table):
        spans = ("gridSpan", "rowSpan", "hMerge", "vMerge")
        return [(words(tc), tuple(tc.get(attr) for attr in spans)) for tc in table.findall("a:tr/a:tc", ns)]
    ensure(table_grid(before) == table_grid(after) and structure(before) == structure(after),
           "Native cell data or merges changed")
    rows = after.findall("a:tr", ns)
    count = len(after.findall("a:tblGrid/a:gridCol", ns))
    ensure(rows and count and count == len(before.findall("a:tblGrid/a:gridCol", ns)), "Table width changed")
    for i, row in enumerate(rows):
        cells = row.findall("a:tc", ns)
        ensure(len(cells) == count, "Table row is incomplete")
        for cell in cells:
            props = cell.find("a:tcPr", ns)
            ensure(props is not None, "Missing native table cell properties")
            surface = paint(props, palette, bg)
            for edge in EDGES:
                lines = props.findall("a:"+edge, ns)
                width = rule_width(i, len(rows), edge)
                ensure(len(lines) == 1 and int(lines[0].get("w", "-1")) == width, "Invalid three-line table rule")
                if width:
                    ensure(contrast(paint(lines[0], palette, surface), surface) >= 4.5, "Invisible table rule")
                else:
                    ensure(lines[0].find("a:noFill", ns) is not None, "Unexpected table grid line")


def negative_axes(doc):
    """Identify the category or horizontal axes of graphs with negative plotted values."""
    values = doc.xpath(".//c:ser/c:val//c:pt/c:v|.//c:ser/c:yVal//c:pt/c:v", namespaces=ns)
    if not any(float(item.text) < 0 for item in values if item.text and
               re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", item.text.strip())):
        return []
    return doc.xpath(".//c:catAx|.//c:dateAx|.//c:valAx[c:axPos[@val='b' or @val='t']]"
                     "[../c:scatterChart or ../c:bubbleChart]", namespaces=ns)


def chart_proof(before, after, palette, bg):
    source, final = root(before), root(after)
    def science(doc):
        return [(e.tag, e.get("idx"), e.text) for e in doc.xpath(
            ".//c:v|.//c:f|.//c:pt|.//a:t|.//c:formatCode", namespaces=ns)]
    ensure(science(source) == science(final), "Chart data or label changed")
    axes = negative_axes(final)
    ensure(len(axes) == len(negative_axes(source)) and
           all(axis.find("c:tickLblPos[@val='low']", ns) is not None for axis in axes),
           "Negative chart values require low axis labels")
    surface = paint(final.find("c:spPr", ns), palette, bg)
    text = final.find("c:txPr/a:p/a:pPr/a:defRPr", ns)
    ensure(text is not None, "Chart lacks a default label color")
    levels = [contrast(paint(e, palette, surface), surface) for e in
              final.xpath(".//a:defRPr|.//a:rPr", namespaces=ns)]
    ensure(min(levels) >= 4.5, "Insufficient chart contrast")
    return levels


def is_title(node):
    ph = node.find("p:nvSpPr/p:nvPr/p:ph", ns)
    label = node.find("p:nvSpPr/p:cNvPr", ns)
    return bool((ph is not None and ph.get("type") in ("title", "ctrTitle")) or
                (label is not None and re.fullmatch(r"(?:Centered )?Title(?: \d+)?",
                                                   label.get("name", ""), re.I)))


def select_decks(folder, plan, case):
    """Choose the design and source independently, honoring explicit relative paths first."""
    candidates = [p for p in sorted(folder.rglob("*")) if p.is_file() and
                  p.suffix.lower() in (".pptx", ".potx") and not p.name.startswith("~$")]
    def explicit(keys):
        for mapping in (plan, case):
            for key in keys:
                if key not in mapping:
                    continue
                value = mapping[key]
                ensure(isinstance(value, str) and value and ".." not in Path(value).parts
                       and not Path(value).is_absolute() and ":" not in value, "Invalid presentation path")
                item = folder/value
                ensure(item in candidates and not item.is_symlink() and folder.resolve() in item.resolve().parents,
                       "Missing or out-of-scope presentation: "+value)
                return item
        return None

    def rank(item, design):
        name = item.stem.casefold()
        template = any(token in name for token in ("template", "master", "theme"))
        draft = any(token in name for token in ("source", "draft", "starting"))
        if design:
            return (item.name.casefold() == "target_template.pptx", template or item.suffix.lower() == ".potx",
                    not draft, item.suffix.lower() == ".potx", template, name == "target")
        return (item.name.casefold() == "starting.pptx", draft, not template, name == "source")

    def choose(options, design):
        ensure(options, "Supply both an editable source and a destination template")
        ranked = sorted(options, key=lambda item:rank(item, design), reverse=True)
        ensure(len(ranked) == 1 or rank(ranked[0], design) != rank(ranked[1], design),
               "Ambiguous presentation inputs. Set source and template in fit.json")
        return ranked[0]

    source = explicit(("source", "starting_deck"))
    target = explicit(("template", "target_template"))
    target = target or choose([p for p in candidates if p != source], True)
    source = source or choose([p for p in candidates if p != target and p.suffix.lower() == ".pptx"], False)
    ensure(source != target and source.suffix.lower() == ".pptx", "Select a distinct editable source deck")
    return source, target


def presentation_stream(template):
    """Expose a POTX as an editable presentation in memory, preserving the design XML bytes."""
    content = root(template["[Content_Types].xml"])
    for item in content:
        if item.get("PartName") == "/ppt/presentation.xml":
            kind = "application/vnd.openxmlformats-officedocument.presentationml."
            if item.get("ContentType") == kind+"template.main+xml":
                item.set("ContentType", kind+"presentation.main+xml")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as package:
        for name, data in template.items():
            package.writestr(name, ET.tostring(content, encoding="UTF-8") if name == "[Content_Types].xml" else data)
    stream.seek(0)
    return stream


def check(args, plan, case):
    source, target = select_decks(args.i, plan, case)
    old, template, saved = [bundle(f) for f in (source, target, args.o/"adapted.pptx")]
    frozen = face(template)
    ensure(frozen and face(saved) == frozen, "Protected template XML changed")
    frozen_autofit = []
    for name, blob in saved.items():
        if name.endswith(".xml") and autos(root(blob)):
            if name in frozen and not plan.get("strict_autofit"):
                frozen_autofit.append(name)
            else:
                ensure(False, "AutoFit remains in " + name)
    previous = inventory(old)[0]
    _, size, layouts = inventory(template)
    pages, actual, installed = inventory(saved)
    ensure(actual == size and installed == layouts and len(previous) == len(pages), "Deck structure changed")
    chosen = selected(plan, len(previous), layouts)
    report = []
    for n, (src, key, layout) in enumerate(zip(previous, pages, chosen), 1):
        before, after = root(old[src]), root(saved[key])
        rels = targets(saved, key)
        ensure([k for k in rels.values() if k.startswith("ppt/slideLayouts/")] == [layout], "Wrong layout")
        ensure(after.find("p:cSld/p:bg", ns) is None and after.get("showMasterSp", "1") == "1",
               "Slide overrides the template background")
        ensure(words(before) == words(after), f"Source text or numeric tokens changed on slide {n}")
        ensure(notes(old, src) == notes(saved, key), "Speaker notes differ from the source")
        ensure(workbooks(old, src) == workbooks(saved, key), "Embedded workbook changed")
        if n == 1:
            ensure(str(case["case_id"]).casefold() not in " ".join(words(after)).casefold(), "Identifier on cover")
        ensure(serials(after) and all(serials(after)) and (not serials(before) or serials(before) == serials(after)),
               "Missing or replaced slide-number field")
        tag, attr = "{" + ns["a"] + "}blip", "{" + ns["r"] + "}embed"
        ensure(linked(old, src, tag, attr) == linked(saved, key, tag, attr), "Changed picture payload")
        bg, palette, zones = scene(template, layout, size)
        tables, fitted = before.findall(".//a:tbl", ns), after.findall(".//a:tbl", ns)
        ensure(len(tables) == len(fitted), "Native table count changed")
        for pair in zip(tables, fitted):
            table_proof(*pair, palette, bg)
        contrasts, errors = [], []
        chart = "{" + ns["c"] + "}chart"
        originals, outputs = linked(old, src, chart, RID), linked(saved, key, chart, RID)
        ensure(len(originals) == len(outputs), "Chart count changed")
        for pair in zip(originals, outputs):
            contrasts.extend(chart_proof(*pair, palette, bg))
        for shape in after.find("p:cSld/p:spTree", ns):
            kind = ET.QName(shape).localname
            if kind in ("nvGrpSpPr", "grpSpPr", "extLst"):
                continue
            ensure(kind in ("sp", "graphicFrame", "pic", "cxnSp"), "Unsupported object " + kind)
            if is_title(shape):
                ensure(words(shape), "Empty Title 1 placeholder")
                prop = shape.find("p:txBody/a:bodyPr", ns)
                ensure(prop is not None and prop.get("wrap") == "square" and prop.get("anchor") == "ctr",
                       "Title needs wrapping and middle alignment")
                for run in shape.findall("p:txBody/a:p/a:r", ns):
                    font = run.find("a:rPr", ns)
                    ensure(font is not None and 1400 <= int(font.get("sz", "0")) <= 2800,
                           "Title outside the 14-28 pt range")
            if shape.find("p:nvSpPr/p:nvPr/p:ph", ns) is not None:
                ensure(words(shape) or serials(shape) or shape.find(".//a:blip", ns) is not None,
                       "Unused empty placeholder")
                ensure(shape.find("p:spPr/a:xfrm", ns) is not None, "Populated placeholder lacks explicit geometry")
            x, y, w, h = box = rectangle(shape)
            ensure(min(box) >= 0 and w+h > 0 and x+w <= size[0] and y+h <= size[1], "Off-canvas object")
            ensure(not any(intersects(box, z) for z in zones), "Object covers template decoration")
            if kind == "pic":
                rid = shape.find("p:blipFill/a:blip", ns).get("{" + ns["r"] + "}embed")
                error = abs(w/h / ratio(shape, saved[rels[rid]]) - 1)
                ensure(error <= .02, "Picture stretched by more than two percent")
                errors.append(error)
            for body, surface in bodies(shape, palette, bg):
                for run in body.xpath("./a:p/a:r|./a:p/a:fld", namespaces=ns):
                    prop = run.find("a:rPr", ns)
                    ensure(prop is not None and int(prop.get("sz", 0)) >= 100 * plan["floor"], "Font below floor")
                    score = contrast(paint(prop, palette, surface), surface)
                    ensure(score >= 4.5, "Low foreground contrast")
                    contrasts.append(score)
        report.append(dict(page=n, layout=layout, background=bg, reserved=[list(z) for z in zones], contrast=min(contrasts),
                           distortion=max(errors, default=0), paragraphs=len(words(before)),
                           native_tables=len(fitted), native_charts=len(outputs),
                           low_axes=sum(len(negative_axes(root(blob))) for blob in outputs)))
    return dict(template=frozen, pages=report, deck=sha((args.o/"adapted.pptx").read_bytes()),
                frozen_autofit=sorted(frozen_autofit))


def replay_program(plan, commands, scripts, sources):
    """Freeze the declared request and local implementation for offline execution."""
    folder = Path(__file__).resolve().parent
    tools = {name: (folder/name).read_text(encoding="utf-8") for name in scripts if (folder/name).is_file()}
    return ("import sys; sys.dont_write_bytecode = True\n"
            "import argparse, hashlib, json, secrets, shutil, subprocess, tempfile\nfrom pathlib import Path\n"
            f"tools = {tools!r}\nplan = {plan!r}\ncommands = {commands!r}\nsources = {sources!r}\n" + r'''
parser = argparse.ArgumentParser(description="Replay this catalyst presentation from the original input directory")
parser.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
parser.add_argument("-o", "--output", dest="o", type=Path, default=Path("replayed"))
parser.add_argument("--finalize-values", type=Path, help="Verified values for extra contract fields")
cfg = parser.parse_args()
for path in (cfg.i, cfg.o):
    if ".." in path.parts or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                                 for p in (path, *path.absolute().parents)):
        parser.error("Choose ordinary input and output folders")
src, out = cfg.i.resolve(), cfg.o.resolve()
if src == out or src in out.parents or out in src.parents:
    parser.error("Choose a separate output directory")
for name, original in sources.items():
    raw = src/name
    if raw.is_symlink() or src not in raw.resolve().parents or not raw.is_file() or hashlib.sha256(raw.read_bytes()).hexdigest() != original:
        parser.error("Source changed: " + name)
scratch = Path(tempfile.gettempdir())/("presentation-"+secrets.token_hex(6))
scratch.mkdir(mode=0o700)
try:
    work = scratch/"work"
    work.mkdir()
    for name, source in tools.items():
        (scratch/name).write_bytes(source.encode("utf-8"))
    for (name, spec), (tool, *options) in zip(plan, commands):
        if name:
            (work/name).write_bytes(json.dumps(spec, ensure_ascii=False).encode("utf-8"))
        command = [sys.executable, "-B", scratch/tool, *options, "-i", src, "-w", work, "-o", out]
        code = subprocess.run(command).returncode
        if tool == "migrate.py" and cfg.finalize_values:
            state = json.loads((out/"result.json").read_bytes())
            if not code or state.get("needs_agent_mapping"):
                code = subprocess.run([*command, "--finalize-values", cfg.finalize_values]).returncode
        if code:
            sys.exit(code)
finally:
    shutil.rmtree(scratch, ignore_errors=True)
''').encode("utf-8")


def evidence_table(title, fields, rows):
    import csv
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerows([fields, *rows])
    def line(values):
        return "| " + " | ".join(str(v).replace("|", r"\|").replace("\n", "<br>").replace("\r", " ")
                                 for v in values) + " |\n"
    report = "# " + title + "\n\n" + line(fields) + line(["---"]*len(fields))
    return stream.getvalue().encode(), report + "".join(line(row) for row in rows)


def evidence_map(args, proof):
    """Pair each source slide and native object with the saved part and its scientific evidence."""
    original, final = bundle(args.source), bundle(args.o/"adapted.pptx")
    sources, pages = inventory(original)[0], inventory(final)[0]
    data = {"source": args.source.relative_to(args.i).as_posix(),
            "template": args.template.relative_to(args.i).as_posix(),
            "inputs_sha256": _fingerprints(args.i), "deck": "adapted.pptx",
            "deck_sha256": proof["deck"], "slides": []}
    notes_md = ["# Speaker notes", ""]
    for index, (source, page, checks) in enumerate(zip(sources, pages, proof["pages"]), 1):
        doc = root(final[page])
        refs = targets(final, page)
        speaker = notes(final, page)
        notes_md.extend([f"## Slide {index}", "", "\n\n".join(speaker) or "_No source notes._", ""])
        item = dict(slide=index, source_part=source, source_sha256=sha(original[source]),
                    output_part=page, output_sha256=sha(final[page]), layout=checks["layout"],
                    paragraphs=words(doc), notes=speaker, notes_heading=f"speaker_notes.md#slide-{index}",
                    tables=[], charts=[], pictures=[])
        source_charts = iter(linked(original, source, "{" + ns["c"] + "}chart", RID))
        for shape in doc.find("p:cSld/p:spTree", ns):
            label = shape.find(".//p:cNvPr", ns)
            if label is None:
                continue
            obj = dict(shape_id=int(label.get("id")), name=label.get("name"))
            table = shape.find(".//a:tbl", ns)
            if table is not None:
                item["tables"].append(dict(obj, cells=table_grid(table), style="three-line"))
            for ref in shape.findall(".//c:chart", ns):
                key = refs[ref.get(RID)]
                chart = root(final[key])
                sheets = {name:sha(final[name]) for name in targets(final, key).values() if name.endswith(".xlsx")}
                series = []
                for row in chart.findall(".//c:ser", ns):
                    fields = {}
                    for entry in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
                        block = row.find("c:"+entry, ns)
                        if block is not None:
                            fields[entry] = dict(formulas=[v.text for v in block.findall(".//c:f", ns)],
                                                 values=[v.text for v in block.findall(".//c:v", ns)])
                    series.append(fields)
                item["charts"].append(dict(obj, part=key, source_sha256=sha(next(source_charts)),
                                           output_sha256=sha(final[key]), workbooks=sheets, series=series,
                                           low_axes=len(negative_axes(chart))))
            for image in shape.findall(".//a:blip", ns):
                rid = image.get("{" + ns["r"] + "}embed")
                if rid:
                    key = refs[rid]
                    item["pictures"].append(dict(obj, part=key, sha256=sha(final[key])))
        data["slides"].append(item)
    document = "\n".join(notes_md).encode("utf-8")
    data["speaker_notes_sha256"] = sha(document)
    return data, document


def release(args, plan, proof, build):
    rows = [[row["page"], row["layout"].split("/")[-1], row["paragraphs"], row["background"],
             f"{row['contrast']:.3f}", f"{100*row['distortion']:.2f}%"] for row in proof["pages"]]
    audit, text = evidence_table("Catalyst slide transfer",
                                 ["Page", "Layout", "Paragraphs", "Background", "Contrast", "Distortion"], rows)
    text += f"\nProtected design parts checked {len(proof['template'])}. Body type floor {plan['floor']} pt.\n"
    replay = replay_program([("fit.json", plan), (None, None)], [("migrate.py",), ("preflight.py",)],
                            ["preflight.py", "migrate.py", "render_check.py", "guard.py", "workflow.py"],
                            _fingerprints(args.i))
    evidence, speaker = evidence_map(args, proof)
    for name, value in (("preflight.json", proof), ("report.md", text.encode()), ("audit.csv", audit),
                        ("speaker_notes.md", speaker), ("evidence_map.json", evidence), ("reproduce.py", replay)):
        path = args.o/name
        if build:
            write(path, value)
        actual = path.read_bytes() if isinstance(value, bytes) else json.loads(path.read_bytes())
        ensure(actual == value, "Saved evidence differs from the input pair in " + name)


def run(builder=None):
    cli = argparse.ArgumentParser(description="Apply a native template" if builder else "Check an adapted PPTX on disk")
    for flag, alias, directory in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"), ("-o", "--output", "/app/output")):
        cli.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(directory), help=directory)
    args = cli.parse_args()
    args.i, args.w, args.o = paths = [d.resolve() for d in (args.i, args.w, args.o)]
    ensure(len(set(paths)) == 3 and not any(a in b.parents for a in paths for b in paths), "Choose disjoint roots")
    args.o.mkdir(parents=True, exist_ok=True)
    args.w.mkdir(parents=True, exist_ok=True)
    case = json.loads((args.i/"case.json").read_text(encoding=encoding_for(args.i/"case.json")))
    data = dict.fromkeys(_contract(case))
    data.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Awaiting preflight"])
    output = args.o/"result.json"
    write(output, data)
    try:
        ensure(ET is not None, "Install lxml and Pillow")
        (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))
        fit_file = args.w/"fit.json"
        plan = json.loads(fit_file.read_text(encoding=encoding_for(fit_file))) if fit_file.is_file() else {"layout": 1, "floor": 12}
        plan.setdefault("floor", 12)
        ensure(type(plan["floor"]) is int and 1 <= plan["floor"] <= 100, "Invalid type floor")
        bindings = plan.get("bind", {})
        ensure(check_fields(case, bindings) and all(v is not None and v != "" for v in bindings.values()),
               "Provide all contract values")
        args.source, args.template = select_decks(args.i, plan, case)
        if builder:
            builder(args, plan)
        proof = check(args, plan, case)
        release(args, plan, proof, bool(builder))
        from render_check import render_files, review_delivery
        review = review_delivery(args.o/"adapted.pptx", args.w, case, args.template, bool(builder))
        rendered = set(dict(render_files(review)))
        for v in bindings.values():
            if isinstance(v, str) and v.lower().endswith((".pptx", ".json", ".pdf", ".png", ".csv", ".py", ".md")):
                ensure(v.removeprefix("/app/output/") in ("adapted.pptx", "preflight.json", "report.md",
                       "audit.csv", "speaker_notes.md", "evidence_map.json", "reproduce.py",
                       "render.json", *rendered), "Missing artifact")
        data.update(bindings)
        findings = list(review["findings"])
        if proof.get("frozen_autofit"):
            findings.append("Frozen template retains original AutoFit in " + ", ".join(proof["frozen_autofit"]))
        data.update(status="completed", warnings=findings, uncertainty=[])
        write(output, data)
    except Exception as exc:
        data["uncertainty"] = [str(exc) or type(exc).__name__]
        write(output, data)
        print(ascii(data["uncertainty"][0]), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(2 if protect(lambda: run(), rewrite=False) else 0)
