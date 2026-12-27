import sys; sys.dont_write_bytecode = True
import math
import re
from pathlib import Path

import style_panels as svg


def first(data, *names, default=None):
    return next((data[key] for key in names if key in data), default)


def collection(value):
    return value if isinstance(value, list) else [] if value is None else [value]


def config(data):
    """Read a flat icon map, a wrapped map or a list of named assets."""
    assets, targets = {}, {}
    if isinstance(data, dict):
        targets = data.get("required_counts", {})
        data = first(data, "assets", "icons", "assets_map", "mappings", default=data)
    svg.check(isinstance(targets, dict), "Expected a required_counts map")
    if isinstance(data, list):
        items = [(first(d, "id", "name", "key", "asset_id", "label"), d) for d in data]
    elif isinstance(data, dict):
        items = [(k, d) for k, d in data.items() if k not in ("required_counts", "version", "description")]
    else:
        raise ValueError("Expected named assets or an asset array")
    for key, row in items:
        row = {"file": row} if isinstance(row, str) else dict(row)
        svg.check(isinstance(key, str) and key.strip() and key not in assets, "Missing or duplicate asset key")
        file = first(row, "file", "svg", "source", "path", "asset", "svg_path", "asset_path", "icon", "asset_svg")
        if isinstance(file, dict):
            file = first(file, "file", "path", "svg")
        if file is None and "inline_svg" in row:
            file = key+".svg"
        svg.check(isinstance(file, str) and file.lower().endswith(".svg"), "Choose an SVG asset for " + key)
        match = row.get("match", {})
        if isinstance(match, str):
            match = {"selector" if match.startswith(("#", ".")) else "label": match}
        rule = {**row, **match}
        labels = collection(first(rule, "labels", "label", "match_label", "text", "aliases", default=key))
        selectors = list(collection(first(rule, "selectors", "selector", "targets", "target", "target_id", default=key)))
        selectors += ["#"+str(v).lstrip("#") for v in collection(first(rule, "ids", "match_id"))]
        selectors += ["."+str(v).lstrip(".") for v in collection(first(rule, "classes", "class", "match_class"))]
        counts = {}
        # Accept both panel -> asset and asset -> panel. An explicit batch can
        # refine a previously exported per-asset map without losing other panels.
        by_panel = {name: n[key] for name, n in targets.items() if isinstance(n, dict) and key in n}
        for value in (first(row, "required_counts", "required_count", "count", default={}),
                      by_panel, targets.get(key, {})):
            if type(value) is int:
                value = {"total": value}
            svg.check(isinstance(value, dict) and all(type(n) is int and n >= 0 for n in value.values()),
                      "Use exact, nonnegative integer required_counts")
            counts.update(value)
        svg.check(all(isinstance(t, str) and t.strip() for t in labels+selectors), "Expected text labels or selectors")
        assets[key] = dict(file=file, labels=labels, selectors=selectors, required_counts=counts)
        for field in ("inline_svg", "sha256", "source_sha256"):
            if field in row:
                assets[key][field] = row[field]
    for k, n in targets.items():
        if k not in assets:
            svg.check(isinstance(n, dict) and set(n) <= assets.keys(), "Unknown asset in required_counts: " + k)
    return assets


def read_icon(root, key, row):
    path = svg.source(root, row["file"])
    if path.is_file():
        raw = path.read_bytes()
        row["source_sha256"] = svg.digest(raw)
    else:
        snapshot = row.get("inline_svg")
        if not snapshot:
            # An old, unused member of a series may lack a local icon. Never
            # trust a stale symbol ID to satisfy an actual match or count.
            row.pop("symbol", None)
            return None
        svg.check(isinstance(snapshot, str), "Invalid inline_svg for "+key)
        raw = snapshot.encode("utf-8")
        if "sha256" in row:
            svg.check(str(row["sha256"]).lower() == svg.digest(raw), "Asset inline_svg sha256 mismatch: "+key)
    icon = svg.parse(svg.scoped_styles(raw)).documentElement
    # A width/height-only SVG starts at integer zero. Canonicalize every
    # coordinate as a float so the exported viewBox survives repeated handoffs.
    box = " ".join(str(float(v)) for v in svg.viewport(icon))
    icon.setAttribute("xmlns", svg.SVG)
    icon.setAttribute("viewBox", box)
    # Snapshot before ID scoping. A second handoff must not add another prefix.
    # Reparse once to canonicalize namespace declarations added to bare SVGs.
    icon = svg.parse(icon.toxml().encode()).documentElement
    snapshot = icon.toxml()
    ident = "palette-"+svg.digest(key.encode()+b"\0"+snapshot.encode())[:16]
    svg.check(has_geometry(icon), "Asset has no visible vector geometry: "+key)
    doc = icon.ownerDocument
    symbol = doc.createElementNS(svg.SVG, "symbol")
    for attr in icon.attributes.keys():
        if attr not in ("id", "x", "y", "width", "height", "viewBox"):
            symbol.setAttribute(attr, icon.getAttribute(attr))
    symbol.setAttribute("id", ident)
    symbol.setAttribute("xmlns", svg.SVG)
    symbol.setAttribute("xmlns:xlink", svg.XLINK)
    symbol.setAttribute("viewBox", box)
    while icon.firstChild:
        symbol.appendChild(icon.firstChild)
    # Local IDs inside a mounted icon must not capture another icon's gradient or clip path.
    nodes = list(symbol.getElementsByTagName("*"))
    svg.check(all(n.localName not in ("image", "symbol") for n in nodes), "Use standalone vector icons")
    ids = {n.getAttribute("id"): ident+"-"+n.getAttribute("id") for n in nodes if n.getAttribute("id")}
    svg.check(len(ids) == sum(n.hasAttribute("id") for n in nodes), "Blank or duplicate icon ID")
    for node in [symbol, *nodes]:
        for attr in list(node.attributes.keys()):
            value = node.getAttribute(attr)
            if attr == "id" and node is not symbol:
                value = ids[value]
            if attr in ("href", "xlink:href"):
                svg.check(value.startswith("#") and value[1:] in ids, "Nonlocal icon reference")
                value = "#"+ids[value[1:]]
            def local(match):
                svg.check(match[1] in ids, "Unknown internal icon paint")
                return "url(#"+ids[match[1]]+")"
            value = re.sub(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", local, value)
            node.setAttribute(attr, value)
    row.update(sha256=svg.digest(snapshot.encode()), symbol=ident, inline_svg=snapshot, viewBox=box)
    return symbol.toxml().encode()


def text(node):
    return "".join(c.data if c.nodeType in (3, 4) else text(c) for c in node.childNodes)


def visible_nodes(root):
    for node in root.childNodes:
        if node.nodeType != 1 or node.localName in ("defs", "symbol", "marker", "mask", "clipPath", "pattern"):
            continue
        yield node
        yield from visible_nodes(node)


def matches(node, rule, key):
    if node.getAttribute("data-asset") == key:
        return True
    if node.localName not in svg.SHAPES | {"g", "use", "image"}:
        return False
    for token in rule["selectors"]:
        if not token.startswith(".") and node.getAttribute("id") == token.lstrip("#"):
            return True
        if not token.startswith("#") and token.lstrip(".") in node.getAttribute("class").split():
            return True
    return False


def candidates(root, key, rule):
    nodes = list(visible_nodes(root))
    found = [n for n in nodes if matches(n, rule, key)]
    labels = {" ".join(x.split()).casefold() for x in rule["labels"]}
    for node in nodes:
        if node.localName != "text" or " ".join(text(node).split()).casefold() not in labels:
            continue
        group = node.parentNode
        while group is not root:
            if group.localName == "g":
                shapes = [n for n in visible_nodes(group) if n.localName in svg.SHAPES | {"image", "use"}]
                if shapes:
                    if not any(n in found for n in shapes+[group]):
                        found.append(group)
                    break
            group = group.parentNode
    return list(dict.fromkeys(found))


_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_GAP = re.compile(r"[\s,]*")


def _bezier(start, c1, c2, end):
    """Interior extrema of a cubic in its final coordinate system."""
    a = -start+3*c1-3*c2+end
    b = 3*(start-2*c1+c2)
    c = 3*(c1-start)
    # Interior samples also distinguish a monotone curve from a straight line.
    for t in (.25, .75):
        yield ((a*t+b)*t+c)*t+start
    for part in ("real", "imag"):
        u, v, w = 3*getattr(a, part), 2*getattr(b, part), getattr(c, part)
        if abs(u) < 1e-14*max(abs(v), abs(w)) or u == 0:
            roots = [-w/v] if v else []
        else:
            delta = v*v-4*u*w
            roots = [(-v+d*math.sqrt(delta))/(2*u) for d in (-1, 1)] if delta >= 0 else []
        for t in roots:
            if 0 < t < 1:
                yield ((a*t+b)*t+c)*t+start


def _arc(start, end, rx, ry, angle, large, sweep, project):
    """SVG endpoint-to-center conversion, retaining only extrema on the swept arc."""
    rx, ry = abs(rx), abs(ry)
    if not rx or not ry or start == end:
        return
    phi = math.radians(angle)
    axis = complex(math.cos(phi), math.sin(phi))
    delta = (start-end)/2/axis
    normalized = complex(delta.real/rx, delta.imag/ry)
    scale = max(1, abs(normalized))
    rx, ry, normalized = rx*scale, ry*scale, normalized/scale
    svg.check(abs(normalized) > 0, "Indeterminate SVG arc")
    offset = 0j if scale > 1 else -normalized*1j*math.sqrt(max(0, 1/abs(normalized)**2-1))
    if sweep == large:
        offset = -offset
    center = (start+end)/2 + axis*complex(rx*offset.real, ry*offset.imag)
    begin, finish = normalized-offset, -normalized-offset
    first = math.atan2(begin.imag, begin.real)
    sign = 1 if sweep else -1
    span = (sign*(math.atan2(finish.imag, finish.real)-first)) % math.tau
    origin = project(center)
    u, v = project(center+axis*rx)-origin, project(center+axis*1j*ry)-origin
    middle = first+sign*span/2
    yield origin+u*math.cos(middle)+v*math.sin(middle)
    for t in (math.atan2(v.real, u.real), math.atan2(v.imag, u.imag)):
        for theta in (t, t+math.pi):
            # The exact endpoints are yielded by the caller.
            if 1e-13 < (sign*(theta-first)) % math.tau < span-1e-13:
                yield origin+u*math.cos(theta)+v*math.sin(theta)


def _path_points(data, project):
    """Yield drawn endpoints and exact curve extrema. Moveto alone paints nothing."""
    offset, command, previous = 0, "", ""
    point = start = control = 0j

    def number(flag=False):
        nonlocal offset
        offset = _GAP.match(data, offset).end()
        if flag:
            svg.check(offset < len(data) and data[offset] in "01", "Invalid SVG arc flag")
            offset += 1
            return int(data[offset-1])
        match = _NUMBER.match(data, offset)
        svg.check(match, "Invalid SVG path argument")
        offset = match.end()
        value = float(match[0])
        svg.check(math.isfinite(value), "Nonfinite SVG path coordinate")
        return value

    def pair():
        return base+complex(number(), number())

    while True:
        offset = _GAP.match(data, offset).end()
        if offset == len(data):
            return
        if data[offset].isalpha():
            command = data[offset]
            offset += 1
        kind = command.upper()
        svg.check(kind and kind in "MLHVCSQTAZ" and (previous or kind == "M"), "Invalid SVG path command")
        base = point if command.islower() else 0j
        if kind == "M":
            point = start = pair()
            command = "l" if command == "m" else "L"
            previous = kind
            continue
        if kind == "Z":
            end, command = start, ""
        elif kind == "H":
            end = complex(base.real+number(), point.imag)
        elif kind == "V":
            end = complex(point.real, base.imag+number())
        elif kind in "CSQT":
            family = "CS" if kind in "CS" else "QT"
            reflected = 2*point-control if previous in family else point
            c1 = pair() if kind in "CQ" else reflected
            if family == "CS":
                control = c2 = pair()
                end = pair()
            else:
                control, end = c1, pair()
                c1, c2 = (point+2*control)/3, (end+2*control)/3
            yield from _bezier(*map(project, (point, c1, c2, end)))
        elif kind == "A":
            args = number(), number(), number(), number(True), number(True)
            end = pair()
            yield from _arc(point, end, *args, project)
        else:
            end = pair()
        yield project(point)
        yield project(end)
        point, previous = end, kind


def _points(node, project, viewport=None):
    def number(key, fallback="0"):
        raw = node.getAttribute(key) or fallback
        if raw.endswith("%") and viewport:
            scale = viewport[3] if key in ("height", "y", "cy", "ry", "y1", "y2") else viewport[2]
            return float(raw[:-1])*scale/100
        return svg.length(raw)

    kind = node.localName
    if kind == "path":
        yield from _path_points(node.getAttribute("d"), project)
    elif kind in ("polygon", "polyline"):
        raw = node.getAttribute("points")
        svg.check(not _NUMBER.sub("", raw).strip(" \t\r\n,"), "Invalid SVG points")
        values = [float(n) for n in _NUMBER.findall(raw)]
        svg.check(len(values) >= 4 and len(values) % 2 == 0, "Expected SVG coordinate pairs")
        for x, y in zip(values[::2], values[1::2]):
            yield project(complex(x, y))
    elif kind == "line":
        for i in ("1", "2"):
            yield project(complex(number("x"+i), number("y"+i)))
    elif kind in ("circle", "ellipse"):
        rx, ry = (number("r"),)*2 if kind == "circle" else (number("rx"), number("ry"))
        svg.check(min(rx, ry) > 0, "Invalid icon radius")
        center = complex(number("cx"), number("cy"))
        origin = project(center)
        u, v = project(center+rx)-origin, project(center+1j*ry)-origin
        radius = complex(math.hypot(u.real, v.real), math.hypot(u.imag, v.imag))
        yield origin-radius
        yield origin+radius
    else:
        x, y, w, h = (number(k) for k in ("x", "y", "width", "height"))
        svg.check(min(w, h) > 0, "Give icon placeholders positive extents")
        for a in (x, x+w):
            for b in (y, y+h):
                yield project(complex(a, b))


def _bounds(points):
    left = top = math.inf
    right = bottom = -math.inf
    for point in points:
        x, y = point.real, point.imag
        svg.check(math.isfinite(x) and math.isfinite(y), "Nonfinite icon coordinate")
        left, top = min(left, x), min(top, y)
        right, bottom = max(right, x), max(bottom, y)
    svg.check(right > left or bottom > top, "Give icon placeholders finite extents")
    return left, top, right-left, bottom-top


def location(node):
    return _bounds(_points(node, lambda z: z))


def _property(node, key, default=""):
    style = svg.declarations(node.getAttribute("style"))
    return style.get(key, node.getAttribute(key) or default).strip()


def has_geometry(root):
    """Ignore definition-only, transparent and degenerate vector content."""
    ids = {el.getAttribute("id"): el for el in root.getElementsByTagName("*") if el.hasAttribute("id")}
    viewport = svg.viewport(root) if root.hasAttribute("viewBox") else None

    def painted(node, inherited, seen):
        if _property(node, "display").lower() == "none" or not svg.opacity(_property(node, "opacity", "1")):
            return False
        transform = _property(node, "transform")
        if "scale" in transform or "matrix" in transform:
            from audit import _placement
            a, b, c, d, _, _ = _placement((1, 0, 0, 1, 0, 0), transform)
            if a*d == b*c:
                return False
        style = dict(inherited)
        for attr in ("fill", "stroke", "fill-opacity", "stroke-opacity", "visibility", "stroke-width"):
            value = _property(node, attr)
            if value and value != "inherit":
                style[attr] = value
        kind = node.localName
        if kind == "use":
            ref = node.getAttribute("href") or node.getAttributeNS(svg.XLINK, "href")
            target = ids.get(ref[1:])
            return bool(target and target not in seen and painted(target, style, seen | {target}))
        if kind in svg.SHAPES:
            if style.get("visibility") in ("hidden", "collapse"):
                return False
            def visible(field, default):
                color = style.get(field, default).lower()
                return color != "none" and svg.paint_alpha(color) and svg.opacity(style.get(field+"-opacity", 1))
            try:
                _, _, w, h = _bounds(_points(node, lambda z: z, viewport))
            except ValueError:
                return False
            width = _NUMBER.match(style.get("stroke-width", "1"))
            if visible("stroke", "none") and width and float(width[0]) > 0:
                return True
            if kind == "line" or not min(w, h) or not visible("fill", "black"):
                return False
            if kind in ("path", "polygon", "polyline"):
                # An open diagonal with no stroke also has a positive bounding box.
                points = iter(_points(node, lambda z: z, viewport))
                a = next(points)
                direction = next((v-a for v in points if v != a), 0j)
                return any(abs(((v-a)*direction.conjugate()).imag) > 0 for v in points)
            return True
        return any(painted(child, style, seen) for child in node.childNodes
                   if child.nodeType == 1 and child.localName not in
                   ("defs", "symbol", "marker", "pattern", "clipPath", "mask", "metadata", "title", "desc"))

    return painted(root, {}, {root})


def _inherited(node, name):
    while node.nodeType == 1:
        value = _property(node, name)
        if value and value != "inherit":
            return value
        node = node.parentNode
    return ""


def _edge(node):
    return (node.getAttribute("data-role") == "connector" or node.hasAttribute("data-effect")
            or any(_inherited(node, k) not in ("", "none") for k in ("marker", "marker-start", "marker-mid", "marker-end")))


def _targets(node):
    if node.localName != "g":
        svg.check(node.localName in svg.SHAPES | {"image", "use"}, "Mark a shape or group as an asset")
        svg.check(not _edge(node) and node.getAttribute("data-role") != "background",
                  "An icon cannot replace a reaction edge or background")
        return [node]
    children = list(visible_nodes(node))
    svg.check(not any(n.hasAttribute("data-asset") for n in children), "Nested asset group")
    svg.check(not any(_edge(n) for n in [node, *children]), "An icon group contains a reaction edge")
    shapes = [n for n in children if n.localName in svg.SHAPES | {"image", "use"}
              and n.getAttribute("data-role") != "background"]
    marked = [n for n in children if n.getAttribute("data-role") == "placeholder"]
    svg.check(len(marked) <= 1, "Ambiguous icon group: mark only one placeholder")
    if marked:
        return _targets(marked[0])
    legacy = [n for n in shapes if n.localName in ("use", "image")]
    svg.check(len(legacy) <= 1, "Ambiguous icon group. Mark one object with data-role=placeholder")
    if legacy:
        return legacy
    shapes = [n for n in shapes if n.localName not in ("line", "polyline") and not (
        n.localName == "path" and _inherited(n, "fill") == "none" and n.getAttribute("data-role") != "node")]
    svg.check(shapes, "No replaceable shape in icon group")
    return shapes


def replacement_groups(root, assets):
    """The same authorization list drives source auditing and actual replacement."""
    groups, claimed = [], {}
    for key, rule in assets.items():
        for target in candidates(root, key, rule):
            svg.check(rule.get("symbol"), f"Asset {key}: missing {rule['file']} and inline_svg")
            nodes = _targets(target)
            if all(claimed.get(n) == key for n in nodes):
                continue
            svg.check(not any(n in claimed for n in nodes), "Competing asset matches")
            claimed.update(dict.fromkeys(nodes, key))
            groups.append((key, nodes))
    return groups


def _merged_location(nodes):
    """Express every old part in the first part's coordinate system."""
    from audit import _placement

    def matrix(node):
        branch = []
        while node.nodeType == 1:
            branch.append(_property(node, "transform"))
            node = node.parentNode
        result = (1, 0, 0, 1, 0, 0)
        for transform in reversed(branch):
            result = _placement(result, transform)
        return result

    a, b, c, d, e, f = matrix(nodes[0])
    det = a*d-b*c
    svg.check(det, "Cannot place icon in a singular coordinate system")

    def projected(node):
        u, v, w, z, x, y = matrix(node)
        def project(point):
            px, py = point.real, point.imag
            dx, dy = u*px+w*py+x-e, v*px+z*py+y-f
            return complex((d*dx-c*dy)/det, (a*dy-b*dx)/det)
        return _points(node, project)

    return _bounds(point for node in nodes for point in projected(node))


def mount(raw, assets):
    """Replace only authorized shapes. Preserve sibling and nested annotations."""
    if not assets:
        return raw
    doc = svg.parse(raw)
    root = doc.documentElement
    groups = replacement_groups(root, assets)
    if not groups:
        return raw
    for key, nodes in groups:
        node = nodes[0]
        box = location(node) if len(nodes) == 1 else _merged_location(nodes)
        svg.check(min(box[2:]) > 0, "Give icon placeholders positive width and height")
        use = doc.createElementNS(svg.SVG, "use")
        use.setAttribute("xmlns", svg.SVG)
        for k in ("id", "class", "transform", "opacity", "aria-label", "visibility", "display"):
            value = _property(node, k)
            if value:
                use.setAttribute(k, value)
        for k, v in zip(("x", "y", "width", "height"), box):
            use.setAttribute(k, format(v, ".12g"))
        use.setAttribute("data-panel-asset", key)
        ref = "#"+assets[key]["symbol"]
        use.setAttribute("href", ref)
        use.setAttribute("xmlns:xlink", svg.XLINK)
        use.setAttributeNS(svg.XLINK, "xlink:href", ref)
        node.parentNode.replaceChild(use, node)
        for old in nodes[1:]:
            old.parentNode.removeChild(old)
    fragments = svg.symbols(raw)
    for node in list(doc.getElementsByTagNameNS("*", "symbol")):
        block = fragments[node.getAttribute("id")]
        token = "source-"+svg.digest(block)
        svg.check(("<!--"+token+"-->").encode() not in raw, "Reserved source token")
        node.parentNode.replaceChild(doc.createComment(token), node)
    output = root.toxml().encode()
    for block in fragments.values():
        output = output.replace(("<!--source-"+svg.digest(block)+"-->").encode(), block)
    return output


def recount(saved, assets):
    nodes = list(visible_nodes(svg.parse(saved).documentElement))
    return {key: sum(n.localName == "use" and n.getAttribute("href") == "#"+row.get("symbol", "")
                     for n in nodes) for key, row in assets.items()}


def discrepancies(assets, records, inherit=False):
    for key, row in assets.items():
        for panel, needed in row["required_counts"].items():
            chosen = [r for r in records if panel in ("total", "*", r["source"], r["file"],
                                                       Path(r["source"]).name, Path(r["file"]).name,
                                                       Path(r["source"]).stem, Path(r["file"]).stem)]
            if inherit and not chosen and panel not in ("total", "*"):
                continue
            if needed and "symbol" not in row:
                yield f"Asset {key} in {panel}: missing {row['file']} and inline_svg"
                continue
            got = sum(r["assets"].get(key, 0) for r in chosen)
            if got != needed or not chosen:
                yield f"Asset {key} in {panel}: required {needed}, found {got}"
