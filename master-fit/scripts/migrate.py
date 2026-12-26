import sys; sys.dont_write_bytecode = True
from guard import protect
import io
import math
import posixpath
import unicodedata
import uuid
import zipfile

try:
    import preflight as audit
    from pptx import Presentation
    from pptx.enum.text import MSO_ANCHOR
    from pptx.enum.chart import XL_TICK_LABEL_POSITION
    from pptx.opc.packuri import PackURI
    from pptx.oxml import parse_xml
except ImportError:
    Presentation = None

PT = 12700
ET, ns = audit.ET, audit.ns


def safe_area(size, zones):
    areas = [(0, 0, *size)]
    for a, b, w, h in zones:
        candidates = set()
        for x, y, dx, dy in areas:
            if not audit.intersects((x, y, dx, dy), (a, b, w, h)):
                candidates.add((x, y, dx, dy))
                continue
            for span in [(x, y, a-x, dy), (a+w, y, x+dx-a-w, dy),
                         (x, y, dx, b-y), (x, b+h, dx, y+dy-b-h)]:
                if min(span[2:]) > 0:
                    candidates.add(span)
        areas = sorted(candidates, key=lambda z: z[2]*z[3], reverse=True)[:128]
        audit.ensure(areas, "No content area remains")
    return areas[0]


def tag(name):
    return "{" + ns["a"] + "}" + name


def solid(prop, ink):
    for old in prop.xpath("./a:solidFill|./a:noFill|./a:gradFill|./a:pattFill|./a:blipFill", namespaces=ns):
        prop.remove(old)
    fill = ET.Element(tag("solidFill"))
    ET.SubElement(fill, tag("srgbClr"), val=ink)
    prop.insert(int(prop.find("a:ln", ns) is not None), fill)


class EmbeddedSeries:
    """Preserve the complete chart cache, formulas, number formats and embedded workbook."""
    def __init__(self, chart, book):
        self.xlsx_blob = book.blob
        self.xml = audit.root(chart.part.blob)
        self.link = self.xml.find("c:externalData", ns)
        self.xml.remove(self.link)

    def xml_bytes(self, chart_type):
        # add_chart allocates a new workbook relationship when it loads this chart.
        return ET.tostring(self.xml, encoding="UTF-8", xml_declaration=True)


def new_chart(page, shape, node, occupied, moved):
    """Build an editable graph from its actual worksheet, preserving its source frame."""
    chart = shape.chart
    if chart.part in moved or len(chart.part.rels) != 1:
        return None
    link = next(iter(chart.part.rels.values()))
    if link.is_external or not str(link.target_part.partname).lower().endswith(".xlsx"):
        return None
    owner = audit.root(chart.part.blob).find("c:externalData", ns)
    if owner is None or owner.get(audit.RID) != link.rId:
        return None
    try:
        kind = chart.chart_type
    except (NotImplementedError, ValueError, KeyError):
        return None
    data = EmbeddedSeries(chart, link.target_part)
    frame = page.shapes.add_chart(kind, *audit.rectangle(node), data)
    generated = frame.chart
    external = generated._chartSpace.find("c:externalData", ns)
    data.link.set(audit.RID, external.get(audit.RID))
    external.getparent().replace(external, parse_xml(ET.tostring(data.link)))
    if audit.negative_axes(data.xml):
        generated.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    moved[chart.part] = generated.part
    occupied.update(str(part.partname) for part in (generated.part, generated.part.chart_workbook.xlsx_part))
    return frame


def new_table(page, node, bg, colors):
    """Rebuild native rows and cells with the original spans, runs and scaled dimensions."""
    source = node.find(".//a:tbl", ns)
    rows, cols = source.findall("a:tr", ns), source.findall("a:tblGrid/a:gridCol", ns)
    audit.ensure(rows and cols and all(len(row.findall("a:tc", ns)) == len(cols) for row in rows),
                 "Invalid table grid")
    frame = page.shapes.add_table(len(rows), len(cols), *audit.rectangle(node))
    table = frame.table
    table.first_row = False
    table.horz_banding = False
    for index, col in enumerate(cols):
        table.columns[index].width = int(col.get("w"))
    for i, row in enumerate(rows):
        table.rows[i].height = int(row.get("h"))
        for j, cell in enumerate(row.findall("a:tc", ns)):
            props = cell.find("a:tcPr", ns)
            if props is None:
                props = ET.SubElement(cell, tag("tcPr"))
            backing = audit.paint(props, colors, bg)
            ink = max(("122639", "FFFFFF", "000000"), key=lambda rgb: audit.contrast(rgb, backing))
            for edge in props.xpath("./a:lnL|./a:lnR|./a:lnT|./a:lnB|./a:lnTlToBr|./a:lnBlToTr", namespaces=ns):
                props.remove(edge)
            for index, edge in enumerate(audit.EDGES):
                width = audit.rule_width(i, len(rows), edge)
                line = ET.Element(tag(edge), w=str(width))
                if width:
                    solid(line, ink)
                    ET.SubElement(line, tag("prstDash"), val="solid")
                else:
                    ET.SubElement(line, tag("noFill"))
                props.insert(index, line)
            target = table.cell(i, j)._tc
            target.getparent().replace(target, parse_xml(ET.tostring(cell)))
    # Retain the new table's editable grid and the source frame's identity and links.
    native = frame._element.find(".//a:tbl", ns)
    source.getparent().replace(source, audit.root(ET.tostring(native)))
    return frame


def chart_colors(chart):
    def child(parent, prefix, key, before=()):
        name = "{" + ns[prefix] + "}" + key
        item = parent.find(name)
        if item is None:
            item = ET.Element(name)
            at = next((i for i, e in enumerate(parent) if ET.QName(e).localname in before), len(parent))
            parent.insert(at, item)
        return item
    for axis in audit.negative_axes(chart):
        pos = child(axis, "c", "tickLblPos", ("spPr", "txPr", "crossAx", "crosses", "crossesAt", "extLst"))
        pos.set("val", "low")
    tail = ("externalData", "printSettings", "userShapes", "extLst")
    solid(child(chart, "c", "spPr", ("txPr",) + tail), "FFFFFF")
    tx = child(chart, "c", "txPr", tail)
    child(tx, "a", "bodyPr", ("lstStyle", "p"))
    child(tx, "a", "lstStyle", ("p",))
    para = child(tx, "a", "p")
    props = child(para, "a", "pPr", ("r", "endParaRPr"))
    child(props, "a", "defRPr")
    for item in chart.xpath(".//a:defRPr|.//a:rPr", namespaces=ns):
        solid(item, "122639")


def format_text(shape, bg, colors, floor, extent, is_title=False):
    for body, backing in audit.bodies(shape, colors, bg):
        runs = body.xpath("./a:p/a:r|./a:p/a:fld", namespaces=ns)
        if not runs:
            continue
        title = bool(is_title and body.getparent() is shape)
        minimum = max(floor, 14) if title else floor
        if title:
            audit.ensure(minimum <= 28, "Choose a title floor no larger than 28 pt")
            body_pr = body.find("a:bodyPr", ns)
            if body_pr is None:
                body_pr = ET.Element(tag("bodyPr"))
                body.insert(0, body_pr)
            body_pr.set("wrap", "square")
            body_pr.set("anchor", "ctr")
        props = []
        for run in runs:
            prop = run.find("a:rPr", ns)
            if prop is None:
                prop = ET.Element(tag("rPr"))
                run.insert(0, prop)
            ink = audit.paint(prop, colors, backing)
            if audit.contrast(ink, backing) < 4.5:
                ink = max(("000000", "FFFFFF"), key=lambda c: audit.contrast(c, backing))
            solid(prop, ink)
            default = 12 if run.tag == tag("fld") else 28 if title else 18
            start = max(minimum, int(prop.get("sz", default*100))/100)
            props.append((prop, min(start, 28) if title else start))
        w, h = extent
        if body.getparent().tag == tag("tc"):
            cell = body.getparent()
            row = cell.getparent()
            column = row.findall("a:tc", ns).index(cell)
            grid = row.getparent().findall("a:tblGrid/a:gridCol", ns)
            w, h = int(grid[column].get("w")), int(row.get("h"))
            settings = cell.find("a:tcPr", ns)
            if settings is None:
                settings = ET.SubElement(cell, tag("tcPr"))
            if not settings.xpath("./a:solidFill|./a:noFill", namespaces=ns):
                ET.SubElement(settings, tag("noFill"))
        text = ["".join(p.itertext()) for p in body.findall("a:p", ns)]
        def units(label):
            return sum(1 if unicodedata.east_asian_width(c) in "WF" else .54 for c in label)
        def wrapped_lines(line, capacity):
            count, used = 1, 0.0
            for word in line.split():
                length = units(word)
                if used and used+.54+length > capacity:
                    count += 1
                    used = 0
                if length > capacity:
                    extra = math.ceil(length / capacity)-1
                    count += extra
                    length -= extra*capacity
                used += length + (.54 if used else 0)
            return count
        for step in range(15 if title else 5):
            pts = max(minimum, max(n for _, n in props)-step)
            if title:
                capacity = max(1, (w/PT-14.4)/pts)
                count = sum(wrapped_lines(line, capacity) for line in text)
            else:
                count = sum(max(1, math.ceil(units(line) * pts / max(1, w/PT-8))) for line in text)
            if count * pts * 1.14 <= h/PT + .5 - (7.2 if title else 0):
                break
        else:
            raise ValueError("Text exceeds its frame. Choose a roomier layout or shorten the source with approval")
        for prop, initial in props:
            prop.set("sz", str(round(100 * max(minimum, initial-step))))


def carry(part, moved, occupied):
    if part in moved:
        return moved[part]
    old = str(part.partname)
    audit.ensure(not old.startswith(("/ppt/slideMasters/", "/ppt/slideLayouts/", "/ppt/theme/")),
                 "Unexpected template dependency")
    name = old
    while name in occupied:
        name = posixpath.join(posixpath.dirname(name), "carried-" + posixpath.basename(name))
    occupied.add(name)
    moved[part] = part
    part.partname = PackURI(name)
    for rel in part.rels.values():
        if not rel.is_external:
            child = carry(rel.target_part, moved, occupied)
            audit.ensure(child is rel.target_part, "Unsupported slide dependency")
    return part


def geometry(shape, node, scale, offset, mapped):
    x, y = offset
    if mapped is not None:
        left, top, w, h = mapped
    else:
        dimensions = shape.left, shape.top, shape.width, shape.height
        audit.ensure(all(v is not None for v in dimensions), "Provide a layout with resolved placeholder geometry")
        left, top, w, h = [round(v * scale) for v in dimensions]
        left, top = x+left, y+top
    if node.tag == "{" + ns["p"] + "}pic":
        natural = audit.ratio(node, shape.image.blob)
        dw, dh = min(w, round(h*natural)), min(h, round(w/natural))
        left, top, w, h = left+(w-dw)//2, top+(h-dh)//2, dw, dh
    frame = node.find("p:xfrm", ns)
    if frame is None:
        settings = node.find("p:spPr", ns)
        if settings is None and node.tag == "{" + ns["p"] + "}sp":
            settings = ET.Element("{" + ns["p"] + "}spPr")
            node.insert(1, settings)
        audit.ensure(settings is not None, "Ungroup objects before migration")
        frame = settings.find("a:xfrm", ns)
        if frame is None:
            frame = ET.Element(tag("xfrm"))
            settings.insert(0, frame)
    for name, attrs in (("off", dict(x=left, y=top)), ("ext", dict(cx=w, cy=h))):
        child = frame.find(tag(name))
        if child is None:
            child = ET.SubElement(frame, tag(name))
        child.attrib.update({k: str(v) for k, v in attrs.items()})
    for dim, attr, length in (("a:tblGrid/a:gridCol", "w", w), ("a:tr", "h", h)):
        entries = node.findall(".//a:tbl/" + dim, ns)
        total = sum(int(e.get(attr)) for e in entries)
        for e in entries:
            e.set(attr, str(round(int(e.get(attr))*length/total)))
    return w, h


def migrate(args, plan):
    audit.ensure(Presentation is not None, "Install python-pptx")
    source, target = args.source, args.template
    template = audit.bundle(target)
    for name in audit.face(template):
        if plan.get("strict_autofit"):
            audit.ensure(not audit.autos(audit.root(template[name])), "Immutable template contains AutoFit in " + name)
    old, deck = Presentation(str(source)), Presentation(audit.presentation_stream(template))
    _, size, layout_names = audit.inventory(template)
    layouts = {str(l.part.partname).lstrip("/"): l for m in deck.slide_masters for l in m.slide_layouts}
    for slide in list(deck.slides._sldIdLst):
        deck.part.drop_rel(slide.rId)
        deck.slides._sldIdLst.remove(slide)
    names = audit.selected(plan, len(old.slides), layout_names)
    pages = [deck.slides.add_slide(layouts[k]) for k in names]
    moved = {src.part: dst.part for src, dst in zip(old.slides, pages)}
    occupied = {str(p.partname) for p in deck.part.package.iter_parts()}
    for num, (src, dst, layout) in enumerate(zip(old.slides, pages, names), 1):
        bg, colors, zones = audit.scene(template, layout, size)
        x, y, width, height = safe_area(size, zones)
        floor = plan["floor"]
        for holder in list(dst.shapes):
            dst.shapes._spTree.remove(holder._element)
        if not audit.serials(src._element):
            foot = int(PT * (floor*1.4+7))
            height -= foot
            note = dst.shapes.add_textbox(x+width-PT*58, y+height, PT*58, foot)
            note._element.find(".//p:cNvPr", ns).set("id", str(max([s.shape_id for s in src.shapes]+[1])+1))
            para = note.text_frame.paragraphs[0]._p
            field = ET.SubElement(para, tag("fld"), type="slidenum", id="{" + str(uuid.uuid4()).upper() + "}")
            ET.SubElement(field, tag("t")).text = str(num)
            raw = audit.root(ET.tostring(note._element))
            format_text(raw, bg, colors, floor, (PT*58, foot))
            dst.shapes._spTree.replace(note._element, parse_xml(ET.tostring(raw)))
        scale = min(width / old.slide_width, height / old.slide_height)
        offset = (x+int((width-old.slide_width*scale)/2), y+int((height-old.slide_height*scale)/2))
        for shape in src.shapes:
            node = audit.root(ET.tostring(shape._element))
            title = audit.is_title(node)
            if ((shape.is_placeholder or title) and node.tag == "{" + ns["p"] + "}sp" and
                    not audit.words(node) and not audit.serials(node) and node.find(".//a:blip", ns) is None):
                continue
            mapped = None
            for holder in node.findall(".//p:ph", ns):
                matching = [h for h in dst.slide_layout.placeholders
                            if h.placeholder_format.idx == int(holder.get("idx", "0"))
                            and h.placeholder_format.type == shape.placeholder_format.type]
                if not matching:
                    holder.getparent().remove(holder)
                elif shape.has_text_frame:
                    slot = matching[0]
                    rect = (slot.left, slot.top, slot.width, slot.height)
                    if all(v is not None and v >= 0 for v in rect) and slot.left+slot.width <= size[0] and (
                            slot.top+slot.height <= y+height and not any(audit.intersects(rect, z) for z in zones)):
                        mapped = rect
            extent = geometry(shape, node, scale, offset, mapped)
            frame = new_chart(dst, shape, node, occupied, moved) if shape.has_chart else None
            for el in node.iter():
                for attr, rid in list(el.attrib.items()):
                    if attr.startswith("{" + ns["r"] + "}") and rid:
                        if frame is not None and el.tag == "{" + ns["c"] + "}chart" and attr == audit.RID:
                            el.set(attr, frame._element.find(".//c:chart", ns).get(audit.RID))
                            continue
                        rel = src.part.rels[rid]
                        dest = rel.target_ref if rel.is_external else carry(rel.target_part, moved, occupied)
                        el.set(attr, dst.part.relate_to(dest, rel.reltype, rel.is_external))
            format_text(node, bg, colors, floor, extent, title)
            if shape.has_table:
                frame = new_table(dst, node, bg, colors)
            inserted = parse_xml(ET.tostring(node))
            if frame is None:
                dst.shapes._spTree.insert_element_before(inserted, "p:extLst")
            else:
                dst.shapes._spTree.replace(frame._element, inserted)
            if title:
                copied = next(obj for obj in dst.shapes if obj._element is inserted)
                copied.text_frame.word_wrap = True
                copied.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        if src.has_notes_slide and src.notes_slide.notes_text_frame is not None:
            text = src.notes_slide.notes_text_frame.text
            if text:
                notes = dst.notes_slide.notes_text_frame
                audit.ensure(notes is not None, "The target notes master needs a body placeholder")
                notes.text = text
    stream = io.BytesIO()
    deck.save(stream)
    parts = audit.bundle(stream)
    for name, value in list(parts.items()):
        if audit.FIXED.fullmatch(name):
            if name in template:
                parts[name] = template[name]
            else:
                audit.ensure(name.startswith("ppt/theme/"), "Unexpected template part")
                del parts[name]
                theme = next(k for k in template if k.startswith("ppt/theme/") and k.endswith(".xml"))
                for key in list(parts):
                    if key.endswith(".rels") or key == "[Content_Types].xml":
                        parts[key] = parts[key].replace(posixpath.basename(name).encode(), posixpath.basename(theme).encode())
            continue
        if name.endswith(".xml"):
            parsed = audit.root(parts[name])
            is_chart = parsed.tag == "{" + ns["c"] + "}chartSpace"
            if is_chart:
                chart_colors(parsed)
            found = audit.autos(parsed)
            for item in found:
                item.getparent().remove(item)
            if found or is_chart:
                parts[name] = ET.tostring(parsed, encoding="UTF-8", xml_declaration=True)
    content = audit.root(parts["[Content_Types].xml"])
    seen = set()
    for el in list(content):
        key = el.get("PartName")
        if key and key in seen:
            content.remove(el)
        seen.add(key)
    parts["[Content_Types].xml"] = ET.tostring(content, encoding="UTF-8", xml_declaration=True)
    stage = io.BytesIO()
    with zipfile.ZipFile(stage, "w", zipfile.ZIP_DEFLATED) as z:
        for name, payload in parts.items():
            z.writestr(name, payload)
    audit.write(args.o/"adapted.pptx", stage.getvalue())


if __name__ == "__main__":
    sys.exit(2 if protect(lambda: audit.run(migrate), rewrite=True) else 0)
