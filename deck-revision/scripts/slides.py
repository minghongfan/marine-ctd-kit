import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, check_fields, _fingerprints, _contract
import argparse
import contextlib
import difflib
import hashlib
import io
import json
import posixpath
import re
import zipfile
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

try:
    from lxml import etree as ET
except ImportError:
    ET = None

ns = {k: "http://schemas.openxmlformats.org/" + v for k, v in {
    "p": "presentationml/2006/main", "a": "drawingml/2006/main", "c": "drawingml/2006/chart",
    "x": "spreadsheetml/2006/main", "r": "officeDocument/2006/relationships",
    "pkg": "package/2006/relationships"}.items()}
MAIN = "ppt/presentation.xml"
DECK = "presentation.pptx"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding=encoding_for(path)))


def put(path, value):
    if not isinstance(value, (str, bytes)):
        value = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as target:
        target.write(value if isinstance(value, bytes) else value.encode("utf-8"))
    Path(target.name).replace(path)


def inside(root, name):
    require(isinstance(name, str) and not Path(name).is_absolute() and ".." not in Path(name).parts,
            "Use a relative artifact name")
    path = (root / name).resolve()
    require(root.resolve() in path.parents and path.is_file(), "Missing or out-of-scope file")
    return path


def unpack(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
        require(len(files) == len(archive.infolist()), "Duplicate archive entries")
        return files


def pack(parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in parts.items():
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def q(key):
    prefix, tag = key.split(":")
    return "{" + ns[prefix] + "}" + tag


def tree(blob):
    return ET.fromstring(blob, ET.XMLParser(resolve_entities=False, no_network=True))


def xml(root):
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def relname(owner):
    parent, leaf = posixpath.split(owner)
    return posixpath.join(parent, "_rels", leaf + ".rels")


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


def links(parts, owner):
    key = relname(owner)
    if key not in parts:
        return {}
    directory = posixpath.dirname(owner)
    return {e.get("Id"): part_name(directory, e.get("Target"))
            for e in tree(parts[key]) if e.get("TargetMode") != "External"}


def ordered(parts):
    targets = links(parts, MAIN)
    keys = [targets[n.get(q("r:id"))] for n in tree(parts[MAIN]).findall("p:sldIdLst/p:sldId", ns)]
    require(len(set(keys)) == len(keys) and all(k in parts for k in keys), "Broken slide relationships")
    return keys


def reachable(parts):
    seen, queue = set(), [""]
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        require(not name or name in parts, "Broken package link to " + name)
        seen.update((name, relname(name)))
        queue.extend(links(parts, name).values())
    return seen


def take(items, index):
    require(type(index) is int and 1 <= index <= len(items), "Index outside the one-based range")
    return items[index-1]


def resequence(parts, order, dropped):
    before = reachable(parts)
    deck = tree(parts[MAIN])
    group = deck.find("p:sldIdLst", ns)
    ids = list(group)
    keep = [take(ids, i) for i in order]
    gone = {str(i) for i in range(1, len(ids)+1) if i not in order}
    require(len(set(order)) == len(order) and set(dropped) == gone
            and all(isinstance(why, str) and why.strip() for why in dropped.values()),
            "Explain every removal and retain each origin once")
    group[:] = keep
    removed = {node.get(q("r:id")) for node in ids if node not in keep}
    rels = tree(parts[relname(MAIN)])
    for rel in list(rels):
        if rel.get("Id") in removed:
            rels.remove(rel)
    for show in deck.findall(".//p:custShow", ns):
        for ref in list(show.findall("p:sldLst/p:sld", ns)):
            if ref.get(q("r:id")) in removed:
                ref.getparent().remove(ref)
        if not show.findall("p:sldLst/p:sld", ns):
            show.getparent().remove(show)
    for section in deck.xpath("//*[local-name()='section']"):
        for ref in section.xpath(".//*[local-name()='sldId']"):
            if ref.get("id") not in {s.get("id") for s in keep}:
                ref.getparent().remove(ref)
        if not section.xpath(".//*[local-name()='sldId']"):
            section.getparent().remove(section)
    parts[MAIN], parts[relname(MAIN)] = xml(deck), xml(rels)
    stale = before - reachable(parts)
    for key in stale:
        parts.pop(key, None)
    types = tree(parts["[Content_Types].xml"])
    for item in list(types):
        if item.get("PartName", "").lstrip("/") in stale:
            types.remove(item)
    parts["[Content_Types].xml"] = xml(types)
    require(set(ordered(parts)) == {k for k in parts if re.fullmatch(r"ppt/slides/slide\d+\.xml", k)},
            "Remove incoming links to discarded slides before deletion")


def pdf_api():
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf as pdf
        except ImportError:
            try:
                import fitz as pdf
            except ImportError as exc:
                raise ValueError("PDF operations require PyMuPDF") from exc
    return pdf


def chart_range(formula):
    """Resolve one straight A1 range, including quoted worksheet names."""
    sheet, sep, refs = formula.rpartition("!")
    require(sep and sheet and "[" not in sheet, "Need an internal worksheet reference")
    if sheet.startswith("'"):
        require(sheet.endswith("'"), "Unterminated worksheet name")
        sheet = sheet[1:-1].replace("''", "'")
    ends = refs.upper().split(":")
    require(len(ends) in (1, 2), "Unsupported chart range")

    def position(address):
        match = re.fullmatch(r"\$?([A-Z]{1,3})\$?([1-9]\d{0,6})", address)
        require(match, "Expected an A1 chart reference")
        col = 0
        for letter in match[1]:
            col = 26 * col + ord(letter) - 64
        require(col <= 16384 and int(match[2]) <= 1048576, "Reference outside worksheet")
        return col, int(match[2])

    def address(col, row):
        name = ""
        while col:
            col, digit = divmod(col - 1, 26)
            name = chr(65 + digit) + name
        return name + str(row)

    left, top = position(ends[0])
    right, bottom = position(ends[-1])
    require((left == right and top <= bottom) or (top == bottom and left <= right),
            "Expected a single row or column")
    return sheet, [address(c, r) for r in range(top, bottom + 1) for c in range(left, right + 1)]


def chart_data(parts, chart_path, updates=()):
    """Cross-check native caches and the embedded workbook before committing edits."""
    chart = tree(parts[chart_path])
    external = chart.findall("c:externalData", ns)
    require(len(external) == 1, "Chart requires one embedded workbook")
    path = links(parts, chart_path).get(external[0].get(q("r:id")), "")
    require(path.lower().endswith(".xlsx") and path in parts, "Missing embedded XLSX")
    book = unpack(parts[path])
    main = "xl/workbook.xml"
    rels = links(book, main)
    sheets = {s.get("name"): rels[s.get(q("r:id"))] for s in tree(book[main]).findall("x:sheets/x:sheet", ns)}
    strings = next((v for v in rels.values() if v.endswith("/sharedStrings.xml")), None)
    shared = tree(book[strings]).findall("x:si", ns) if strings else []
    roots, cells, writes, touched = {}, {}, {}, set()

    def number(value):
        require(re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?", value), "Invalid chart number")
        result = Decimal(value)
        require(result.is_finite() and -324 <= result.adjusted() <= 308, "Value outside Excel range")
        return result

    def content(cell):
        if cell is None:
            return ""
        kind, raw = cell.get("t", "n"), cell.findtext("x:v", "", ns)
        require(kind in ("s", "inlineStr", "str", "n"), "Unsupported worksheet value")
        if kind == "s":
            require(raw.isdigit() and int(raw) < len(shared), "Missing shared string")
            cell = shared[int(raw)]
        elif kind != "inlineStr":
            return raw
        return "".join(t.text or "" for t in cell.iter(q("x:t")))

    series = chart.findall(".//c:ser", ns)
    require(series and not chart.xpath(".//c:numLit|.//c:strLit|.//c:multiLvlStrRef", namespaces=ns),
            "Need workbook-backed series with simple categories")
    for change in updates:
        i, j, value = change["series"], change["point"], str(change["value"])
        require(type(i) is int and type(j) is int and 1 <= i <= len(series) and j > 0,
                "Invalid chart series or point")
        ref = series[i-1].xpath("./c:val/c:numRef|./c:yVal/c:numRef", namespaces=ns)
        require(len(ref) == 1 and (ref[0], j-1) not in writes, "Ambiguous chart update")
        number(value)
        writes[ref[0], j-1] = value
    # Stage all writes against the unmodified workbook first, then validate the final workbook once.
    commit = []
    for formula in chart.findall(".//c:f", ns):
        ref = formula.getparent()
        numeric = ref.tag == q("c:numRef")
        require(numeric or ref.tag == q("c:strRef"), "Unsupported chart formula")
        cache = ref.find("c:numCache" if numeric else "c:strCache", ns)
        name, points = chart_range(formula.text or "")
        require(name in sheets and cache is not None, "Missing chart sheet or cache")
        member = sheets[name]
        if member not in roots:
            roots[member] = tree(book[member])
            cells[member] = {node.get("r"): node for node in roots[member].findall(".//x:row/x:c", ns)}
        require(cache.find("c:ptCount", ns) is not None and
                int(cache.find("c:ptCount", ns).get("val")) == len(points), "Chart range length mismatch")
        entries = cache.findall("c:pt", ns)
        by_index = {int(pt.get("idx")): pt.find("c:v", ns) for pt in entries}
        require(len(by_index) == len(entries) and all(0 <= k < len(points) for k in by_index),
                "Duplicate or out-of-range chart point")
        for k, address in enumerate(points):
            v, cell = by_index.get(k), cells[member].get(address)
            actual, expected = content(cell), (v.text or "") if v is not None else ""
            if numeric and (actual or expected):
                require(cell is not None and cell.get("t", "n") == "n", "Non-numeric data cell")
                a, b = number(actual), number(expected)
                # Excel's binary float serialization can add a final decimal digit.
                match = abs(a-b) <= max(abs(a), abs(b)) * Decimal("1e-15")
            else:
                match = actual == expected
            require(match, "Chart cache differs from workbook at " + name + "!" + address)
            if (ref, k) in writes:
                require(v is not None and cell is not None and cell.find("x:f", ns) is None
                        and cell.find("x:v", ns) is not None, "Cannot overwrite a blank or formula cell")
                commit.append((v, cell.find("x:v", ns), writes.pop((ref, k))))
                touched.add(member)
    require(not writes, "Chart update outside cached range")
    if touched:
        require(len({id(cell) for _, cell, _ in commit}) == len(commit), "Two updates address one workbook cell")
        for cache_entry, cell, new in commit:
            cache_entry.text = cell.text = str(new)
        for member in touched:
            book[member] = xml(roots[member])
        patch = {chart_path: xml(chart), path: pack(book)}
        displayed = chart_data({**parts, **patch}, chart_path)
        parts.update(patch)
        return displayed
    text = ["".join(t.text or "" for t in p.iter(q("a:t"))) for p in chart.iter(q("a:p"))]
    return text + [v.text for v in chart.iter(q("c:v")) if v.text]


def cut_figures(doc, folder, dpi):
    """Return candidate crops with boxes in the displayed page's point coordinates."""
    require(type(dpi) is int and dpi >= 220, "Choose at least 220 DPI")
    pdf, crops = pdf_api(), []
    prefix = re.compile(r"^(?:(?:supplementary\s+)?fig(?:ure)?\.?|\u56fe)\s*[AS]?\d+", re.I)
    for page in doc:
        bounds = page.rect * page.derotation_matrix
        labels = [(pdf.Rect(*b[:4]), " ".join(b[4].split()))
                  for b in page.get_text("blocks", sort=True) if b[6] == 0 and prefix.match(b[4].strip())]
        images = [pdf.Rect(i["bbox"]) for i in page.get_image_info()]
        drawings = [d["rect"] + (-1, -1, 1, 1) for d in page.get_drawings()]
        artwork = [r for r in images + drawings if r.width*r.height < 0.96 * bounds.width*bounds.height]

        def export(box, caption, method):
            clip = (box * page.rotation_matrix) & page.rect
            if min(clip.width, clip.height) < 8:
                return
            name = f"plate-{page.number + 1:03d}-{len(crops) + 1:03d}.png"
            page.get_pixmap(clip=clip, dpi=dpi, alpha=False, annots=False).save(str(folder / name))
            crops.append(dict(file=name, page=page.number + 1, caption=caption,
                              box=list(clip), dpi=dpi, method=method))

        used = set()
        for label, text in labels:
            peers = [r for r, _ in labels if abs(r.y0 - label.y0) < 12]
            left = max([bounds.x0] + [r.x1 for r in peers if r.x1 < label.x0])
            right = min([bounds.x1] + [r.x0 for r in peers if r.x0 > label.x1])
            top = max([bounds.y0] + [r.y1 for r, _ in labels
                                      if r.y1 < label.y0 and r.x1 > left and r.x0 < right])
            area = pdf.Rect(left, top, right, label.y0 - 1)
            chosen = [r for r in artwork if area.contains(r)]
            if not chosen:
                export(area, text, "caption-band")
                continue
            region = pdf.Rect(chosen[0])
            for r in chosen:
                region |= r
            used.update(tuple(r) for r in images if area.contains(r))
            export((region + (-26, -18, 18, 20)) & area, text, "caption-artwork")
        for r in images:
            if tuple(r) not in used and min(r.width, r.height) >= 24:
                export(r, "", "unlabelled-image")
                used.add(tuple(r))
        if not labels and not images and drawings:
            export(bounds, "", "unlabelled-vector-page")
    return crops


def groups(root):
    """Only contiguous text runs can participate in a replacement."""
    for paragraph in root.iter(q("a:p")):
        runs = []
        for child in paragraph:
            text = child.find("a:t", ns) if child.tag == q("a:r") else None
            if text is not None:
                runs.append(text)
            elif runs:
                yield runs
                runs = []
        if runs:
            yield runs


def words(nodes):
    return "".join(node.text or "" for node in nodes)


def substitute(root, needle, fresh):
    require(isinstance(needle, str) and needle and type(fresh) in (str, int, float), "Use literal text or a number")
    fresh = str(fresh)
    hits = [(runs, m.start()) for runs in groups(root)
            for m in re.finditer(re.escape(needle), words(runs))]
    require(len(hits) == 1, "Find exactly one occurrence, or specify a unique phrase")
    runs, start = hits[0]
    # Unchanged characters retain their original runs when a correction changes length.
    owners = [i for i, node in enumerate(runs) for _ in (node.text or "")]
    chunks = ["" for _ in runs]
    for op, a, b, c, d in difflib.SequenceMatcher(None, needle, fresh, autojunk=False).get_opcodes():
        for offset, char in enumerate(fresh[c:d]):
            slot = a + offset * (b-a) // (d-c)
            chunks[owners[start + min(slot, len(needle)-1)]] += char
    cursor = 0
    for i, node in enumerate(runs):
        text = node.text or ""
        if cursor < start + len(needle) and cursor + len(text) > start:
            node.text = text[:max(0, start-cursor)] + chunks[i] + text[start+len(needle)-cursor:]
        cursor += len(text)


def ghosts(root):
    for shape in root.iter(q("p:sp")):
        ph = shape.find("p:nvSpPr/p:nvPr/p:ph", ns)
        if ph is None or ph.get("type") in ("sldNum", "dt", "ftr", "hdr") or shape.find(".//a:fld", ns) is not None:
            continue
        text = words(shape.iter(q("a:t"))).strip()
        if not text or re.fullmatch(r"Click to (?:add|edit)\b.*|\u5355\u51fb\u6b64\u5904\u6dfb\u52a0.*", text, re.I):
            yield shape


def charts(parts, name, root):
    targets = links(parts, name)
    return [targets[node.get(q("r:id"))] for node in root.iter(q("c:chart"))]


def edit(parts, plan):
    initial = ordered(parts)
    sequence = plan["sequence"]
    resequence(parts, [s["origin"] for s in sequence], plan.get("drop", {}))
    for request in sequence:
        key = take(initial, request["origin"])
        root = tree(parts[key])
        for command in request.get("revise", []):
            holder = root.xpath(".//p:sp/p:txBody", namespaces=ns)
            scope = [s for s in holder if any(command["find"] in words(g) for g in groups(s))]
            require(len(scope) == 1, "Plain shape text missing or ambiguous")
            fresh = command["write"] if "write" in command else command["new"]
            substitute(scope[0], command["find"], fresh)
        cells = list(request.get("cells", []))
        for point in request.get("points", []):
            if "mirror" in point:
                t, row, col = point["mirror"]
                cells.append(dict(table=t, row=row, column=col, write=point["value"]))
        visited = set()
        for change in cells:
            coord = (change["table"], change["row"], change["column"])
            require(coord not in visited, "Duplicate table update")
            visited.add(coord)
            table = take(root.findall(".//a:tbl", ns), change["table"])
            row = take(table.findall("a:tr", ns), change["row"])
            cell = take(row.findall("a:tc", ns), change["column"])
            runs = list(groups(cell))
            require(len(runs) == 1, "Edit one populated table paragraph at a time")
            value = change["write"] if "write" in change else change["new"]
            substitute(cell, words(runs[0]), value)
        pending = {}
        for point in request.get("points", []):
            chart = take(charts(parts, key, root), point["chart"])
            pending.setdefault(chart, []).append(point)
        for chart, updates in pending.items():
            require(sum(chart in links(parts, slide).values() for slide in initial) == 1,
                    "Cannot edit a shared chart in isolation")
            chart_data(parts, chart, updates)
        if request.get("revise") or cells or pending or request.get("tidy"):
            for empty in list(ghosts(root)):
                empty.getparent().remove(empty)
            from render_check import fixed_slide
            parts[key] = fixed_slide(xml(root))
    return parts


def set_speech(slide, text):
    """A custom notes master may omit the body placeholder entirely."""
    require(isinstance(text, str) and text.strip(), "Provide note text")
    notes = slide.notes_slide
    frame = notes.notes_text_frame
    if frame is None:
        try:
            from pptx.oxml import parse_xml
        except ImportError as exc:
            raise ValueError("Writing notes requires python-pptx") from exc
        shape_id = max([s.shape_id for s in notes.shapes]+[1])+1
        shape = parse_xml(
            f'<p:sp xmlns:p="{ns["p"]}" xmlns:a="{ns["a"]}"><p:nvSpPr>'
            f'<p:cNvPr id="{shape_id}" name="Speaker notes"/><p:cNvSpPr/>'
            '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>')
        notes.shapes._spTree.insert_element_before(shape, "p:extLst")
        frame = notes.notes_text_frame
    require(frame is not None, "No writable speaker-note body")
    frame.text = text


def saved_speech(parts, name):
    refs = [ref for ref in links(parts, name).values() if ref.startswith("ppt/notesSlides/")]
    require(len(refs) <= 1, "Ambiguous speaker notes")
    if not refs:
        return ""
    body = tree(parts[refs[0]]).xpath(".//p:sp[.//p:ph[@type='body']]/p:txBody/a:p", namespaces=ns)
    return "\n".join("".join(t.text or "" for t in row.iter(q("a:t"))) for row in body)


def build(source, plan, inputs):
    try:
        from pptx import Presentation
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
    except ImportError as exc:
        raise ValueError("Generation requires python-pptx") from exc
    deck = Presentation(io.BytesIO(source))
    ids = deck.slides._sldIdLst
    for slide_id in list(ids):
        deck.part.drop_rel(slide_id.rId)
        ids.remove(slide_id)
    for request in plan["sequence"]:
        slide = deck.slides.add_slide(take(list(deck.slide_layouts), request["layout"]))
        require(request.get("fill"), "Empty slide request")
        for index, content in request["fill"].items():
            slot = slide.placeholders[int(index)]
            if isinstance(content, str):
                require(content.strip() and slot.has_text_frame, "Use a text placeholder")
                slot.text = re.sub(r"(?<=\d) (?=(?:K|°C|mV|mA|V|nm|μm|Pa|Hz|s|h)\b)", "\u00a0", content)
                continue
            x, y, w, h = slot.left, slot.top, slot.width, slot.height
            slot._element.getparent().remove(slot._element)
            if "grid" in content:
                grid = content["grid"]
                require(grid and grid[0] and all(len(r) == len(grid[0]) for r in grid), "Ragged table")
                widget = slide.shapes.add_table(len(grid), len(grid[0]), x, y, w, h).table
                for j, row in enumerate(grid):
                    for k, value in enumerate(row):
                        widget.cell(j, k).text = str(value)
            elif "plot" in content:
                data = CategoryChartData()
                data.categories = content["labels"]
                for series, values in content["plot"].items():
                    require(len(values) == len(content["labels"]), "Unpaired chart data")
                    data.add_series(series, values)
                chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, x, y, w, h, data).chart
                points = [v for values in content["plot"].values() for v in values]
                if min(points) >= 0:
                    chart.value_axis.minimum_scale = 0
                elif max(points) <= 0:
                    chart.value_axis.maximum_scale = 0
            else:
                asset = inside(inputs, content["art"])
                if asset.suffix.lower() == ".pdf":
                    api = pdf_api()
                    with api.open(str(asset)) as doc:
                        page = doc[take(list(range(len(doc))), content["page"])]
                        rect = api.Rect(content["box"])
                        require(page.rect.contains(rect) and not rect.is_empty, "Invalid page crop")
                        asset = io.BytesIO(page.get_pixmap(clip=rect, dpi=240, annots=False).tobytes("png"))
                pic = slide.shapes.add_picture(str(asset) if isinstance(asset, Path) else asset, x, y)
                scale = min(w / pic.width, h / pic.height)
                pic.width, pic.height = round(pic.width * scale), round(pic.height * scale)
                pic.left, pic.top = x + (w-pic.width)//2, y + (h-pic.height)//2
        for ghost in list(ghosts(slide._element)):
            ghost.getparent().remove(ghost)
        if request.get("speech"):
            set_speech(slide, request["speech"])
    buf = io.BytesIO()
    deck.save(buf)
    from render_check import SLIDE, fixed_slide
    parts = unpack(buf.getvalue())
    for name in parts:
        if SLIDE.fullmatch(name):
            parts[name] = fixed_slide(parts[name], tidy=True)
    return parts


def visible(parts, name):
    root = tree(parts[name])
    text = [words(group) for group in groups(root)]
    for field in root.iter(q("a:fld")):
        if field.get("type", "").lower() != "slidenum":
            text.append(words(field.iter(q("a:t"))))
    for chart in charts(parts, name, root):
        text.extend(chart_data(parts, chart))
    return text


def evidence(inputs, names, starting):
    corpus = {}
    if starting:
        for i, key in enumerate(ordered(starting), 1):
            corpus[f"original#{i}"] = "\n".join(visible(starting, key))
    for name in names:
        path = inside(inputs, name)
        name = path.relative_to(inputs).as_posix()
        if path.suffix.lower() == ".pdf":
            with pdf_api().open(str(path)) as pdf:
                for page in pdf:
                    corpus[f"{name}#{page.number+1}"] = page.get_text()
        else:
            require(path.suffix.lower() in (".txt", ".md", ".tsv", ".csv", ".tex", ".json"),
                    "Unsupported evidence format")
            corpus[name] = path.read_text(encoding=encoding_for(path))
    require(any(t.strip() for t in corpus.values()), "Need readable scientific evidence")
    return corpus


NUMBER = re.compile(r"([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?|[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
                    r"(?:[ \t]*(°C|℃|%|K|LMH/bar|[kcmnμµuM]?(?:mol|Pa|Hz|A|V|W|L|M|m|g|s|F|h|Ω|J|eV)"
                    r"(?:[ /·]*(?:cm|m|mol|L|g|s|h)[⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]*)*)(?![A-Za-z]))?")


def numbers(text):
    for hit in NUMBER.finditer(text.replace("−", "-").replace("µ", "μ").replace("℃", "°C").replace("\u00a0", " ")):
        yield hit[1], (hit[2] or "").replace(" ", "")


def check_plan(case, plan, mode):
    sequence = plan["sequence"]
    require(isinstance(sequence, list) and sequence and all(type(s["seconds"]) is int and s["seconds"] > 0
            and isinstance(s["reason"], str) and s["reason"].strip() for s in sequence), "Supply pacing and purpose")
    budget = case.get("duration_seconds", plan["duration"])
    require(type(budget) is int and sum(s["seconds"] for s in sequence) == budget == plan["duration"],
            "Slide seconds must equal the declared talk duration")
    require(case.get("slide_count", len(sequence)) == len(sequence), "Slide count differs from case")
    require(mode == "edit" or plan.get("corpus"), "Generation needs a paper")
    require(check_fields(case, plan.get("bind", {})) and all(v is not None and v != "" for v in plan.get("bind", {}).values()),
            "Missing output bindings")
    for s in sequence:
        fields = {"origin", "revise", "cells", "points", "tidy"} if mode == "edit" else {"layout", "fill", "speech"}
        require(set(s) <= fields | {"seconds", "reason", "readout"}, "Unknown slide instruction")


def verify_deck(file, baseline, case, plan, mode, inputs):
    saved = unpack(file.read_bytes())
    reachable(saved)
    original = unpack(baseline) if mode == "edit" else None
    raw = ordered(original) if original else []
    sequence, keys = plan["sequence"], ordered(saved)
    require(len(keys) == len(sequence), "Unexpected slide count on disk")
    corpus = evidence(inputs, plan.get("corpus", []), original)
    ledger = {}
    for cite, source in corpus.items():
        for number, unit in numbers(source):
            ledger.setdefault((number, unit), cite)
            ledger.setdefault((number, ""), cite)
    entries = []
    for ordinal, (s, key) in enumerate(zip(sequence, keys), 1):
        slide = tree(saved[key])
        changed = not original or any(s.get(k) for k in ("revise", "cells", "points", "tidy"))
        if changed:
            require(not list(ghosts(slide)), "Remove empty placeholders on edited slides")
            require(not slide.xpath(".//a:normAutofit|.//a:normAutoFit|.//a:spAutoFit", namespaces=ns),
                    "Automatic text fitting remains on a modified slide")
        lines = visible(saved, key)
        pictures = slide.findall(".//p:pic", ns)
        reviews = s.get("readout", [])
        require(len(reviews) == len(pictures) and isinstance(reviews, list) and all(isinstance(t, str) for t in reviews),
                "Transcribe every picture in slide order, using empty strings for purely visual art")
        lines.extend(reviews)
        if not original and s.get("speech"):
            require(saved_speech(saved, key) == s["speech"], "Speaker notes differ from the plan")
            lines.append(s["speech"])
        if ordinal == 1:
            cover = re.sub(r"\s+", "", "".join(lines)).casefold()
            require(re.sub(r"\s+", "", str(case["case_id"])).casefold() not in cover, "Identifier on cover")
        locked = bool(original) and not any(s.get(k) for k in ("revise", "cells", "points", "tidy"))
        checksum = digest(saved[key])
        baseline_hash = None
        if original:
            require(key == take(raw, s["origin"]), "Unexpected slide order or relationship")
            require(saved_speech(original, key) == saved_speech(saved, key), "A retained note changed")
            baseline_hash = digest(original[key])
            if locked:
                require(checksum == baseline_hash, "Untargeted slide XML changed")
        facts = []
        for value, unit in numbers("\n".join(lines)):
            require((value, unit) in ledger, f"Slide {ordinal} lacks support for {value} {unit}")
            facts.append(dict(token=value, unit=unit, witness=ledger[value, unit]))
        entries.append(dict(position=ordinal, member=key, origin=s.get("origin"), seconds=s["seconds"],
                            reason=s["reason"], locked=locked, sha256=checksum, source_sha256=baseline_hash,
                            xml_changed=checksum != baseline_hash, facts=facts, readout=reviews))
    return dict(duration=plan["duration"], slides=entries, removed=plan.get("drop", {}),
                witnesses={k: digest(v.encode()) for k, v in corpus.items()}, deck_sha256=digest(file.read_bytes()))


def inspect_case(inputs, work, selected):
    report = {}
    for path in ([inside(inputs, selected)] if selected else sorted(inputs.rglob("*.pptx"))):
        parts = unpack(path.read_bytes())
        first = tree(parts[MAIN]).find("p:sldMasterIdLst/p:sldMasterId", ns)
        master = links(parts, MAIN)[first.get(q("r:id"))]
        layout_refs = links(parts, master)
        layouts = [layout_refs[e.get(q("r:id"))] for e in tree(parts[master]).findall(
            "p:sldLayoutIdLst/p:sldLayoutId", ns)]
        report[path.relative_to(inputs).as_posix()] = {
            "slides": [{"member": k, "sha256": digest(parts[k]), "text": visible(parts, k),
                        "empty": len(list(ghosts(tree(parts[k]))))} for k in ordered(parts)],
            "layouts": [{"layout": n, "member": k, "slots": [
                {"slot": ph.get("idx", "0"), "kind": ph.get("type", "obj")}
                for ph in tree(parts[k]).iter(q("p:ph")) if ph.get("type") not in ("dt", "ftr", "sldNum")]}
                for n, k in enumerate(layouts, 1)]}
    put(work / "catalogue.json", report)


def chronology(folder, source):
    if not folder.exists():
        return []
    require((folder / "v0_start.pptx").read_bytes() == source, "Starting version changed")
    records = []
    count = len(list(folder.glob("v*.pptx"))) - 1
    require(count == len(list(folder.glob("v*.json"))), "Incomplete history")
    for n in range(1, count+1):
        record = read(folder / f"v{n}.json")
        require(record["sha256"] == digest((folder / f"v{n}.pptx").read_bytes()), "Archived version changed")
        require(record["recipe"] == digest((folder / f"plan{n}.json").read_bytes()), "Archived plan changed")
        records.append(record)
    return records


def history(records):
    lines = ["# Presentation revisions", "", "v0 preserves the supplied deck or template."]
    for i, entry in enumerate(records, 1):
        lines += ["", f"## v{i} · {entry['mode']} · verified", "", *entry["changes"]]
    return "\n".join(lines) + "\n"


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
parser.add_argument("--finalize-values", type=Path, help="Typed values used in the reviewed release")
cfg = parser.parse_args()
for path in (cfg.i, cfg.o):
    if ".." in path.parts or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                                 for p in (path, *path.absolute().parents)):
        parser.error("Use ordinary input and replay directories")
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
        driver = [sys.executable, "-B", scratch/tool]
        roots = ["-i", src, "-w", work, "-o", out]
        code = subprocess.run([*driver, *options, *roots]).returncode
        if code and cfg.finalize_values and (out/"result.json").is_file():
            state = json.loads((out/"result.json").read_bytes())
            if state.get("needs_agent_mapping"):
                code = subprocess.run([*driver, "--finalize-values", cfg.finalize_values, *roots]).returncode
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


def evidence_map(report, plan, source_name, sources, deck, contrast):
    """Join slide members and signed claims to their source files and native chart coordinates."""
    parts = unpack(deck.read_bytes())
    pages = []
    for row, request in zip(report["slides"], plan["sequence"]):
        member = row["member"]
        claims = []
        for fact in row["facts"]:
            witness = fact["witness"]
            if witness.startswith("original#") and witness[9:].isdigit():
                file, locator = source_name, {"source_slide":int(witness[9:])}
            elif witness in sources:
                file, locator = witness, {}
            else:
                file, _, number = witness.rpartition("#")
                locator = {"page":int(number)}
            claims.append(dict(fact, source=file, source_sha256=sources[file],
                               witness_sha256=report["witnesses"][witness], **locator))
        updates = []
        paths = charts(parts, member, tree(parts[member]))
        for point in request.get("points", []):
            name = take(paths, point["chart"])
            chart = tree(parts[name])
            series = take(chart.findall(".//c:ser", ns), point["series"])
            formula = series.xpath("./c:val/c:numRef/c:f|./c:yVal/c:numRef/c:f", namespaces=ns)
            sheet, addresses = chart_range(formula[0].text)
            book = links(parts, name)[chart.find("c:externalData", ns).get(q("r:id"))]
            updates.append(dict(point, chart_part=name, workbook=book, sheet=sheet,
                                address=take(addresses, point["point"]), workbook_sha256=digest(parts[book])))
        runs = [r for r in contrast["runs"] if r["member"] == member]
        pictures = [value for value in request.get("fill", {}).values()
                    if isinstance(value, dict) and "art" in value]
        pages.append(dict(position=row["position"], member=member, slide_sha256=row["sha256"],
                          source_slide=row["origin"], source_deck=source_name, seconds=row["seconds"],
                          reason=row["reason"], preserved=row["locked"], claims=claims,
                          chart_updates=updates, pictures=pictures, picture_readout=row["readout"],
                          contrast=runs))
    return dict(deck_sha256=report["deck_sha256"], input_sha256=sources, duration=report["duration"],
                contrast={k:v for k,v in contrast.items() if k != "runs"}, slides=pages, removed=report["removed"])


def deck_evidence(versions, records, report, mode, inputs, plan, source_name, deck, contrast):
    fields = ["Slide", "Source", "Seconds", "Preserved", "Numeric witnesses", "Reason"]
    rows = [[row["position"], row["origin"] or "new", row["seconds"], "yes" if row["locked"] else "no",
             len(row["facts"]), row["reason"]] for row in report["slides"]]
    audit, text = evidence_table("Catalysis presentation review", fields, rows)
    text += f"\nTotal time {report['duration']} seconds. Archived revisions {len(records)}.\n"
    text += (f"\nWCAG text contrast target 4.5:1. Checked {contrast['checked']} runs, "
             f"{contrast['failed']} below target and {contrast['unresolved']} needing visual review. "
             "See evidence_map.json for measured colors and source links.\n")
    sources = _fingerprints(inputs)
    mapping = evidence_map(report, plan, source_name, sources, deck, contrast)
    plans = [("sequence.json", read(versions/f"plan{j+1}.json")) for j in range(len(records))]
    commands = [("slides.py", mode)]*len(records) + [("slides.py", "verify")]
    program = replay_program(plans+[(None, None)], commands,
                             ["slides.py", "guard.py", "render_check.py", "workflow.py"], sources)
    return {"audit.csv": audit, "report.md": text.encode(), "reproduce.py": program,
            "evidence_map.json": (json.dumps(mapping, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()}


def replay(mode, count):
    return ('#!/bin/sh\nset -eu\ncase "$0" in */*) here=$' + '{0%/*} ;; *) here=. ;; esac\n'
            'src=$' + '{1:-/input}\nwork=$' + '{2:-/app/work/replay}\nout=$' + '{3:-/app/output/replay}\n'
            'for n in ' + " ".join(map(str, range(1, count+1))) + '\ndo\n'
            '  python3 -B "$here/slides.py" ' + mode + ' -i "$src" -w "$work" -o "$out" -p "$here/versions/plan$n.json"\n'
            'done\npython3 -B "$here/slides.py" verify -i "$src" -w "$work" -o "$out"\n')


def process(args, case):
    src, work, out = args.i, args.w, args.o
    cmd, versions = args.command, out / "versions"
    if cmd == "inspect":
        inspect_case(src, work, args.f)
        return
    if cmd == "figcrop-all":
        target = work / "crops"
        target.mkdir(exist_ok=True)
        with pdf_api().open(str(inside(src, args.f or "paper.pdf"))) as pdf:
            crops = cut_figures(pdf, target, args.d)
        put(target / "index.json", crops)
        require(crops, "No figure candidates found")
        return
    drafting = cmd in ("build", "edit")
    plan = read(args.p or (work / "sequence.json" if drafting else out / "sequence.json"))
    explicit_start = (plan.get("starting_deck") or plan.get("source") or plan.get("source_deck")
                      or plan.get("deck") or case.get("starting_deck"))
    if explicit_start:
        start = explicit_start
    elif (src / "starting.pptx").is_file():
        start = "starting.pptx"
    else:
        pptx_files = sorted(
            p.relative_to(src).as_posix() for p in src.rglob("*")
            if p.is_file() and p.suffix.lower() == ".pptx" and not p.is_symlink()
        )
        non_tpl = [p for p in pptx_files if not re.search(r"template|master|theme|shell", Path(p).stem, re.I)]
        if len(non_tpl) == 1:
            start = non_tpl[0]
        elif len(pptx_files) == 1 and (cmd == "edit" or case.get("mode") == "edit"):
            start = pptx_files[0]
        else:
            start = "starting.pptx"
    mode = "edit" if (src / start).is_file() or (src / "starting.pptx").exists() else "build"
    require(not drafting or cmd == mode, "Use edit with an existing deck and build with a template")
    require(case.get("mode", "edit" if mode == "edit" else "generate") in
            (("edit",) if mode == "edit" else ("build", "generate")), "Case mode conflicts with available inputs")
    check_plan(case, plan, mode)
    baseline = inside(src, start if mode == "edit" else plan.get("shell", "template.pptx"))
    source_name = baseline.relative_to(src).as_posix()
    base = baseline.read_bytes()
    records = chronology(versions, base)
    if drafting:
        parts = edit(unpack(base), plan) if mode == "edit" else build(base, plan, src)
        stage = work / "candidate.pptx"
        put(stage, pack(parts))
        report = verify_deck(stage, base, case, plan, mode, src)
        n = len(records) + 1
        if n == 1:
            put(versions / "v0_start.pptx", base)
        put(versions / f"v{n}.pptx", stage.read_bytes())
        recipe = versions / f"plan{n}.json"
        put(recipe, plan)
        changes = [f"- {j}. {s['reason']} ({s['seconds']} s)" for j, s in enumerate(plan["sequence"], 1)]
        changes += [f"- Removed source slide {k}. {why}" for k, why in plan.get("drop", {}).items()]
        records.append(dict(mode=mode, changes=changes, sha256=report["deck_sha256"], recipe=digest(recipe.read_bytes())))
        put(versions / f"v{n}.json", records[-1])
        put(out / DECK, stage.read_bytes())
        put(out / "sequence.json", plan)
        put(out / "content_map.json", report)
        put(out / "change_log.md", history(records))
        put(out / "slides.py", Path(__file__).read_bytes())
        for module in ("render_check.py", "guard.py", "workflow.py"):
            support = Path(__file__).with_name(module)
            if support.is_file():
                put(out / module, support.read_bytes())
        put(out / "reproduce.sh", replay(mode, n))
        (out / "reproduce.sh").chmod(0o755)
    fresh = verify_deck(out / DECK, base, case, plan, mode, src)
    from render_check import review_delivery
    review = review_delivery(out/DECK, args.w, case, io.BytesIO(base), drafting)
    require(records and fresh["deck_sha256"] == records[-1]["sha256"], "Deck differs from latest version")
    require(read(versions / f"plan{len(records)}.json") == plan == read(out / "sequence.json"), "Plan drift")
    require(fresh == read(out / "content_map.json"), "Evidence map differs from disk")
    require((out / "change_log.md").read_bytes() == history(records).encode()
            and (out / "reproduce.sh").read_bytes() == replay(mode, len(records)).encode()
            and (out / "slides.py").read_bytes() == Path(__file__).read_bytes(), "History or replay files drifted")
    release = deck_evidence(versions, records, fresh, mode, src, plan, source_name, out/DECK, review["contrast"])
    for name, payload in release.items():
        if drafting:
            put(out/name, payload)
        require((out/name).read_bytes() == payload, "Changed release evidence " + name)
    for value in plan.get("bind", {}).values():
        if isinstance(value, str) and re.search(r"\.(pptx|json|md|sh|pdf|png|py)$", value, re.I):
            inside(out, value.removeprefix("/app/output/"))
    put(out / "result.json", dict(plan.get("bind", {}), case_id=case["case_id"], status="completed", warnings=review["findings"],
                                  uncertainty=[]))
    if cmd == "diff":
        print(json.dumps({"slides": fresh["slides"], "removed": fresh["removed"]}, ensure_ascii=True, allow_nan=False))


def main():
    cli = argparse.ArgumentParser(description="Create, revise and audit scientific PowerPoint decks")
    subs = cli.add_subparsers(dest="command", required=True)
    for command in ("inspect", "figcrop-all", "edit", "build", "diff", "verify"):
        sub = subs.add_parser(command)
        for flag, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"), ("-o", "--output", "/app/output")):
            sub.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(default), help=default)
        if command in ("inspect", "figcrop-all"):
            sub.add_argument("-f", help="relative input filename")
        else:
            sub.add_argument("-p", type=Path, help="sequence JSON")
        if command == "figcrop-all":
            sub.add_argument("-d", type=int, default=240, help="raster DPI")
    args = cli.parse_args()
    args.i, args.w, args.o = roots = [p.resolve() for p in (args.i, args.w, args.o)]
    require(len(set(roots)) == 3 and not any(a in b.parents for a in roots for b in roots), "Use disjoint roots")
    case = read(args.i / "case.json")
    partial = dict.fromkeys(_contract(case))
    partial.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Awaiting verification"])
    result = args.o / "result.json"
    put(result, partial)
    try:
        require(ET is not None, "Install lxml for OOXML operations")
        (args.i / "task.md").read_text(encoding=encoding_for(args.i / "task.md"))
        args.w.mkdir(parents=True, exist_ok=True)
        process(args, case)
    except Exception as exc:
        partial["uncertainty"] = [str(exc) or type(exc).__name__]
        put(result, partial)
        print(ascii(partial["uncertainty"][0]), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(2 if protect(lambda: main(), rewrite=len(sys.argv) > 1 and sys.argv[1] in ("build", "edit")) else 0)
