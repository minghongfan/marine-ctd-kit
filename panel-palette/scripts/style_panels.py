import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for
import argparse
import colorsys
import csv
import hashlib
import json
import math
import re
from pathlib import Path
from fractions import Fraction
from decimal import Decimal, localcontext
from tempfile import NamedTemporaryFile
from xml.dom import minidom
from xml.parsers import expat

SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
SHAPES = {"rect", "circle", "ellipse", "polygon", "path", "polyline", "line"}

# CSS color keywords. Resolve aliases before checking palette uniqueness.
COLORS = dict(item.split("=") for item in """
aliceblue=f0f8ff antiquewhite=faebd7 aqua=00ffff aquamarine=7fffd4 azure=f0ffff
beige=f5f5dc bisque=ffe4c4 black=000000 blanchedalmond=ffebcd blue=0000ff blueviolet=8a2be2 brown=a52a2a burlywood=deb887
cadetblue=5f9ea0 chartreuse=7fff00 chocolate=d2691e coral=ff7f50 cornflowerblue=6495ed cornsilk=fff8dc crimson=dc143c cyan=00ffff
darkblue=00008b darkcyan=008b8b darkgoldenrod=b8860b darkgray=a9a9a9 darkgreen=006400 darkgrey=a9a9a9 darkkhaki=bdb76b
darkmagenta=8b008b darkolivegreen=556b2f darkorange=ff8c00 darkorchid=9932cc darkred=8b0000 darksalmon=e9967a
darkseagreen=8fbc8f darkslateblue=483d8b darkslategray=2f4f4f darkslategrey=2f4f4f darkturquoise=00ced1 darkviolet=9400d3
deeppink=ff1493 deepskyblue=00bfff dimgray=696969 dimgrey=696969 dodgerblue=1e90ff
firebrick=b22222 floralwhite=fffaf0 forestgreen=228b22 fuchsia=ff00ff gainsboro=dcdcdc ghostwhite=f8f8ff gold=ffd700
goldenrod=daa520 gray=808080 green=008000 greenyellow=adff2f grey=808080 honeydew=f0fff0 hotpink=ff69b4
indianred=cd5c5c indigo=4b0082 ivory=fffff0 khaki=f0e68c lavender=e6e6fa lavenderblush=fff0f5 lawngreen=7cfc00
lemonchiffon=fffacd lightblue=add8e6 lightcoral=f08080 lightcyan=e0ffff lightgoldenrodyellow=fafad2 lightgray=d3d3d3
lightgreen=90ee90 lightgrey=d3d3d3 lightpink=ffb6c1 lightsalmon=ffa07a lightseagreen=20b2aa lightskyblue=87cefa
lightslategray=778899 lightslategrey=778899 lightsteelblue=b0c4de lightyellow=ffffe0 lime=00ff00 limegreen=32cd32 linen=faf0e6
magenta=ff00ff maroon=800000 mediumaquamarine=66cdaa mediumblue=0000cd mediumorchid=ba55d3 mediumpurple=9370db
mediumseagreen=3cb371 mediumslateblue=7b68ee mediumspringgreen=00fa9a mediumturquoise=48d1cc mediumvioletred=c71585
midnightblue=191970 mintcream=f5fffa mistyrose=ffe4e1 moccasin=ffe4b5 navajowhite=ffdead navy=000080
oldlace=fdf5e6 olive=808000 olivedrab=6b8e23 orange=ffa500 orangered=ff4500 orchid=da70d6
palegoldenrod=eee8aa palegreen=98fb98 paleturquoise=afeeee palevioletred=db7093 papayawhip=ffefd5 peachpuff=ffdab9
peru=cd853f pink=ffc0cb plum=dda0dd powderblue=b0e0e6 purple=800080 rebeccapurple=663399 red=ff0000 rosybrown=bc8f8f royalblue=4169e1
saddlebrown=8b4513 salmon=fa8072 sandybrown=f4a460 seagreen=2e8b57 seashell=fff5ee sienna=a0522d silver=c0c0c0
skyblue=87ceeb slateblue=6a5acd slategray=708090 slategrey=708090 snow=fffafa springgreen=00ff7f steelblue=4682b4
tan=d2b48c teal=008080 thistle=d8bfd8 tomato=ff6347 turquoise=40e0d0 violet=ee82ee wheat=f5deb3 white=ffffff
whitesmoke=f5f5f5 yellow=ffff00 yellowgreen=9acd32
""".split())


def check(condition, message):
    if not condition:
        raise ValueError(message)


def rgb(value):
    check(isinstance(value, str), 'Choose a CSS color string')
    name = value.strip().lower()
    call = re.fullmatch(r"(rgb|hsl)\(([^()]*)\)", name)
    if call:
        values = re.split(r"[,\s]+", call[2].strip())
        check(len(values) == 3, "Expected three color components")
        if call[1] == "hsl":
            h, s, light = values
            check(s.endswith("%") and light.endswith("%"), "Use percentages in HSL")
            channels = colorsys.hls_to_rgb(float(h.removesuffix("deg")) % 360 / 360,
                                           float(light[:-1])/100, float(s[:-1])/100)
        else:
            channels = [float(v[:-1])/100 if v.endswith("%") else float(v)/255 for v in values]
        check(all(0 <= v <= 1 for v in channels), "Color component outside range")
        return "#"+bytes(int(v*255+.5) for v in channels).hex().upper()
    raw = COLORS.get(name) or (name[1:] if name.startswith("#") else "")
    if len(raw) == 3:
        raw = "".join(c*2 for c in raw)
    check(re.fullmatch("[a-f0-9]{6}", raw), "Choose an opaque CSS color name or hex triplet")
    return "#"+raw.upper()


def opacity(raw):
    token = str(raw).strip()
    check(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?", token) or
          isinstance(raw, Fraction), "Use a number or percentage for SVG opacity")
    value = Fraction(token[:-1])/100 if token.endswith("%") else Fraction(token)
    return min(Fraction(1), max(Fraction(0), value))


def paint_alpha(value):
    token = value.strip().lower()
    if token == "transparent":
        return Fraction(0)
    if re.fullmatch(r"#[\da-f]{4}(?:[\da-f]{4})?", token):
        return Fraction(int(token[-1]*2 if len(token) == 5 else token[-2:], 16), 255)
    call = re.fullmatch(r"(?:rgb|hsl)a?\((.+)\)", token)
    if call:
        parts = call[1].split(",")
        if "/" in call[1]:
            return opacity(call[1].rsplit("/", 1)[1])
        if len(parts) == 4:
            return opacity(parts[-1])
    return Fraction(1)


def opaque_paint(value):
    """Split CSS paint into an opaque color and its intrinsic alpha."""
    name = value.strip().lower()
    if name == "transparent":
        return "#000000", Fraction(0)
    if re.fullmatch(r"#[\da-f]{4}(?:[\da-f]{4})?", name):
        return rgb(name[:4] if len(name) == 5 else name[:7]), paint_alpha(name)
    match = re.fullmatch(r"(rgb|hsl)a?\((.+)\)", name)
    if match:
        values = match[2].partition("/")[0]
        parts = values.split(",")
        if len(parts) == 4:
            values = ",".join(parts[:3])
        name = match[1]+"("+values.strip()+")"
    return rgb(name), paint_alpha(value)


def composite(foreground, background, *layers):
    """Source-over on an opaque panel with exact factors and only one final rounding."""
    color, intrinsic = opaque_paint(foreground)
    alpha = intrinsic*math.prod(map(opacity, layers))
    fg, bg = bytes.fromhex(color[1:]), bytes.fromhex(rgb(background)[1:])
    return "#"+bytes(int(a*alpha+b*(1-alpha)+Fraction(1, 2)) for a, b in zip(fg, bg)).hex().upper()


def load(path):
    def distinct(pairs):
        check(len(dict(pairs)) == len(pairs), "Duplicate JSON field")
        return dict(pairs)
    return json.loads(path.read_text(encoding=encoding_for(path)), object_pairs_hook=distinct)


def save(path, value):
    if not isinstance(value, bytes):
        value = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(value)
    Path(handle.name).replace(path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(root, name):
    path = (root/name).resolve()
    check(not Path(name).is_absolute() and root in path.parents, "Choose an input-relative filename")
    return path


def spec(scheme):
    """Validate and canonicalize the complete, reusable style in place."""
    core = {"background", "palette", "text", "connector", "typography"}
    paints = {"palette_roles", "identity_colors", "class_colors", "role_colors",
              "effect_colors", "color_remapping", "color_map"}
    optional = paints | {"radius", "font_sizes", "connector_width", "connector_color", "identity_slots"}
    check(isinstance(scheme, dict), "Supply a style object")
    if "connector_color" in scheme:
        scheme["connector_color"] = rgb(scheme["connector_color"])
        scheme.setdefault("connector", scheme["connector_color"])
    check(core <= scheme.keys() <= core | optional, "Specify five style roles")
    palette, font = scheme["palette"], scheme["typography"]
    if isinstance(palette, dict):
        scheme.setdefault("palette_roles", palette)
        palette = list(palette.values())
    check(isinstance(palette, list) and palette and len({rgb(v) for v in palette}) == len(palette),
          "Choose distinct palette colors")
    for key in ("background", "text", "connector"):
        scheme[key] = rgb(scheme[key])
    scheme["palette"] = [rgb(v) for v in palette]
    check(scheme["text"] != scheme["background"], "Text disappears on the background")
    for key in paints & scheme.keys():
        check(isinstance(scheme[key], dict), "Expected a color map for " + key)
        mapping = {}
        for name, value in scheme[key].items():
            check(isinstance(name, str) and name.strip(), "Expected a nonempty key in " + key)
            if key in ("color_remapping", "color_map"):
                name = opaque_paint(name)[0]
            value = rgb(value)
            check(name not in mapping or mapping[name] == value, "Conflicting colors in " + key)
            mapping[name] = value
        scheme[key] = mapping
    slots = scheme.get("identity_slots", {})
    check(isinstance(slots, dict) and all(isinstance(name, str) and name.strip()
          and type(i) is int and 0 <= i < len(palette) for name, i in slots.items()), "Invalid identity slots")

    def positive(value):
        return type(value) in (int, float) and math.isfinite(value) and value > 0
    sizes = scheme.get("font_sizes", {})
    check(isinstance(sizes, dict) and all(positive(v) for v in sizes.values()), "Text sizes must be positive")
    check(isinstance(font, dict), "Supply a typography object")
    for key, aliases in (("size", ("label", "body")), ("title", ("title", "heading")),
                         ("small", ("caption", "note", "small"))):
        for alias in aliases:
            if alias in sizes:
                font.setdefault(key, sizes[alias])
                break
    check(set(font)-{"stroke", "title", "small"} == {"family", "size"}
          and isinstance(font["family"], str) and re.fullmatch(r"[\w .,-]+", font["family"])
          and font["family"].strip() and all(positive(font.get(k, 1)) for k in ("size", "title", "small")),
          "Choose one font family and positive text sizes")
    check(positive(font.get("stroke", 1.5)) and positive(scheme.get("connector_width", 1.5)),
          "Choose a positive stroke width")
    radius = scheme.get("radius", 0)
    check(type(radius) in (int, float) and math.isfinite(radius) and radius >= 0, "Invalid radius")


def glossary(path):
    words = {}
    if path.is_file():
        with path.open(encoding=encoding_for(path), newline="") as file:
            rows = (row for row in csv.reader(file, strict=True) if any(v.strip() for v in row))
            headers = [h.strip().lower().replace(" ", "_") for h in next(rows, [])]
            def column(aliases):
                names = [i for i, name in enumerate(headers) if name in aliases]
                check(len(names) == 1, "Specify one source and one target glossary column")
                return names[0]
            before = column(("original", "from", "source", "old", "alias", "term", "source_term", "old_term",
                             "variant", "raw", "before", "原词", "原术语", "旧词", "旧术语", "术语"))
            after = column(("replacement", "to", "target", "new", "preferred", "canonical", "target_term",
                            "new_term", "standard", "after", "目标词", "统一术语", "新词", "新术语", "定稿"))
            for row in rows:
                check(max(before, after) < len(row) <= len(headers), "Ambiguous glossary")
                a, b = row[before].strip(), row[after].strip()
                check(a and b and a not in words, "Ambiguous glossary")
                words[a] = b
    return term_pattern(words)


def term_pattern(words):
    """Compile a single longest-first pass over the original visible text."""
    check(isinstance(words, dict) and all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                                          for k, v in words.items()), "Use a nonempty source and target for each term")
    boundary = r"[\w₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]"
    def pattern(s):
        left = "(?<!" + boundary + ")" if re.match(boundary, s) else ""
        right = "(?!" + boundary + ")" if re.match(boundary, s[-1]) else ""
        return left + re.escape(s) + right
    return re.compile("|".join(pattern(s) for s in sorted(words, key=len, reverse=True))) if words else None, words


def substitute(node, terms):
    regex, words = terms
    if regex is None:
        return
    def runs(parent):
        for child in parent.childNodes:
            if child.nodeType in (child.TEXT_NODE, child.CDATA_SECTION_NODE):
                yield child
            elif child.localName in ("tspan", "textPath", "a"):
                yield from runs(child)
    parts = list(runs(node))
    text = "".join(p.data for p in parts)
    spans = list(regex.finditer(text))
    expected = regex.sub(lambda match: words[match[0]], text)
    offset = 0
    for piece in parts:
        end = offset + len(piece.data)
        value = piece.data
        for hit in reversed(spans):
            left, right = hit.span()
            if left < end and right > offset:
                value = value[:max(0, left-offset)] + (words[hit[0]] if left >= offset else "") + value[right-offset:]
        piece.data = value
        offset = end
    check("".join(p.data for p in parts) == expected, "Glossary changed unrelated label text")


def symbols(raw):
    """Capture original UTF-8 byte ranges, including quoting, entities and internal whitespace."""
    parser = expat.ParserCreate()
    found, stack = {}, []
    def start(name, attrs):
        if name.split(":")[-1] == "symbol":
            key = attrs.get("id")
            check(key and key not in found and not stack, "Need unique, non-nested symbol IDs")
            stack.append((key, parser.CurrentByteIndex))
    def finish(name):
        if name.split(":")[-1] == "symbol":
            key, begin = stack.pop()
            end = parser.CurrentByteIndex
            if raw[end:].startswith(b"</") and raw[end+2:].split(b">", 1)[0].strip() == name.encode():
                end = raw.index(b">", end)+1
            found[key] = raw[begin:end]
    parser.StartElementHandler, parser.EndElementHandler = start, finish
    parser.Parse(raw, True)
    return found


# Ignore the standard SVG prolog without asking an XML parser to resolve a DTD.
_SVG_DOCTYPE = re.compile(
    r"""<!DOCTYPE\s+svg(?:\s+PUBLIC\s+["']-//W3C//DTD SVG (?:1\.0|1\.1(?: (?:Basic|Tiny))?)//EN["']"""
    r"""\s+["']https?://www\.w3\.org/(?:TR/2001/REC-SVG-20010904/DTD/svg10|Graphics/SVG/1\.1/DTD/svg11(?:-basic|-tiny)?)\.dtd["'])?\s*>""")
_LOCAL_URL = re.compile(r"""url\(\s*(['"]?)#([^'")\s]+)\1\s*\)""", re.I)


def _safe_css(value):
    value = re.sub(r"/\*.*?\*/", "", value, flags=re.S)
    check("\\" not in value and not re.search(r"@import\b", value, re.I),
          "Resolve overriding CSS before harmonizing")
    check(not re.search(r"\burl\s*\(", _LOCAL_URL.sub("", value), re.I), "External paint references unsupported")


def parse(raw):
    text = raw.decode("utf-8-sig")
    check(not re.search(r"<!ENTITY|<\?xml-stylesheet", text, re.I), "External declarations unsupported")
    text = _SVG_DOCTYPE.sub("", text, count=1)
    check(not re.search(r"<!DOCTYPE", text, re.I), "External declarations unsupported")
    doc = minidom.parseString(text)
    check(doc.documentElement.localName == "svg" and doc.documentElement.namespaceURI in (None, SVG), "Expected SVG")
    for el in doc.getElementsByTagName("*"):
        for attr, value in el.attributes.items():
            local = attr.split(":")[-1].lower()
            check(not local.startswith("on"), "Event attributes unsupported")
            check(attr != "xml:base", "External base paths unsupported")
            if local == "href" and el.localName != "image":
                check(value.startswith("#"), "Use local SVG references only")
            if local in ("style", "fill", "stroke", "filter", "clip-path", "mask", "cursor") or (
                    local.startswith("marker") or re.search(r"\burl\s*\(", value, re.I)):
                _safe_css(value)
        check(el.localName not in ("script", "foreignObject", "animate", "animateTransform",
                                   "animateMotion", "animateColor", "set", "discard"),
              "Use static SVG panels")
        if el.localName == "style":
            _safe_css("".join(c.data for c in el.childNodes if c.nodeType in (3, 4)))
    return doc


def declarations(text):
    return {k.strip().lower(): v.strip() for part in text.split(";")
            for k, sep, v in [part.partition(":")] if sep}


# Each compound is a tag followed by zero or more exact selector tests. Keep quoted
# attribute values intact, even when they contain spaces or combinator characters.
_SELECTOR = re.compile(r"""
    (?P<tag>[A-Za-z_][\w-]*|\*) | (?P<name>[.#][\w-]+) |
    \[\s*(?P<attribute>[\w:-]+)\s*
       (?:(?P<operator>[~|^$*]?=)\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>[\w.-]+))\s*)?\] |
    :(?P<pseudo>root|first-child|last-child)\b
""", re.X)


def _selector(raw):
    text = raw.strip()
    parts, weight = [], [0, 0, 0]
    pos, join = 0, None
    while pos < len(text):
        tests = []
        while match := _SELECTOR.match(text, pos):
            tag, name, attr = match["tag"], match["name"], match["attribute"]
            if tag:
                check(not tests, "A CSS type selector must come first")
                tests.append(("tag", tag))
                weight[2] += tag != "*"
            elif name:
                tests.append((name[0], name[1:]))
                weight[0 if name[0] == "#" else 1] += 1
            elif attr:
                expected = next((match[k] for k in ("double", "single", "bare") if match[k] is not None), None)
                tests.append(("attribute", (attr, match["operator"], expected)))
                weight[1] += 1
            else:
                tests.append(("pseudo", match["pseudo"]))
                weight[1] += 1
            pos = match.end()
        check(tests, "Unsupported CSS selector " + raw)
        parts.append((join, tests))
        if pos == len(text):
            break
        separator = re.compile(r"\s*>\s*|\s+").match(text, pos)
        check(separator and separator.end() < len(text), "Unsupported CSS selector " + raw)
        join = ">" if ">" in separator[0] else " "
        pos = separator.end()
    check(parts, "Empty CSS selector")
    return tuple(weight), parts


def stylesheet(doc):
    rules = []
    for el in doc.getElementsByTagNameNS("*", "style"):
        text = re.sub(r"/\*.*?\*/", "", "".join(c.data for c in el.childNodes if c.nodeType in (3, 4)), flags=re.S)
        pattern = r"([^{}]+)\{([^{}]*)\}"
        check(not re.sub(pattern, "", text).strip(), "Flatten nested CSS before styling")
        for selectors, body in re.findall(pattern, text):
            values = declarations(body)
            for selector in re.split(r",(?![^[]*\])", selectors):
                weight, parts = _selector(selector)
                rules.append((weight, parts, values))
    return sorted(rules, key=lambda rule: rule[0])


def _attribute_matches(node, spec):
    name, operator, expected = spec
    if not node.hasAttribute(name):
        return False
    actual = node.getAttribute(name)
    if operator is None or operator == "=":
        return operator is None or actual == expected
    if operator == "|=":
        return actual == expected or actual.startswith(expected+"-")
    if not expected:
        return False
    if operator == "~=":
        return expected in actual.split()
    if operator == "^=":
        return actual.startswith(expected)
    if operator == "$=":
        return actual.endswith(expected)
    return expected in actual


def _matches(node, tests):
    for kind, token in tests:
        if kind == "tag" and token not in ("*", node.localName):
            return False
        if kind == "#" and token != node.getAttribute("id"):
            return False
        if kind == "." and token not in node.getAttribute("class").split():
            return False
        if kind == "attribute" and not _attribute_matches(node, token):
            return False
        if kind == "pseudo":
            if token == "root":
                if node is not node.ownerDocument.documentElement:
                    return False
            else:
                direction = "previousSibling" if token == "first-child" else "nextSibling"
                sibling = getattr(node, direction)
                while sibling is not None:
                    if sibling.nodeType == 1:
                        return False
                    sibling = getattr(sibling, direction)
    return True


def effective(el, rules):
    def applies(node, parts, index):
        join, tests = parts[index]
        if not _matches(node, tests):
            return False
        if index == 0:
            return True
        parent = node.parentNode
        while parent and parent.nodeType == 1:
            if applies(parent, parts, index-1):
                return True
            if join == ">":
                break
            parent = parent.parentNode
        return False

    attrs, forced = {}, {}
    declarations_list = [props for _, parts, props in rules if applies(el, parts, len(parts)-1)]
    declarations_list.append(declarations(el.getAttribute("style")))
    for props in declarations_list:
        for key, value in props.items():
            clean = re.sub(r"\s*!\s*important\s*$", "", value, flags=re.I)
            (forced if clean != value else attrs)[key] = clean
    attrs.update(forced)
    return attrs


def scoped_styles(raw):
    """Freeze the cascade before moving assets. Resolve inherited custom properties locally."""
    doc = parse(raw)
    rules = stylesheet(doc)
    # Match on the unmodified tree. Removing <style> or setting parent attributes
    # must not change the meaning of :first-child or descendant selectors.
    computed = {n: effective(n, rules) for n in doc.getElementsByTagName("*")}
    originals = symbols(raw)
    before = {n.getAttribute("id"): n.toxml() for n in doc.getElementsByTagNameNS("*", "symbol")}
    var = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]+))?\s*\)")
    def visit(node, inherited):
        props = computed[node]
        variables = dict(inherited)
        variables.update({k: v for k, v in props.items() if k.startswith("--")})
        def resolve(value):
            for _ in range(32):
                if "var(" not in value:
                    return value
                def expand(match):
                    result = variables.get(match[1], match[2])
                    check(result is not None, "Missing CSS variable " + match[1])
                    return result
                value = var.sub(expand, value)
                check(len(value) < 65536, "Oversized CSS expression")
            raise ValueError("Unresolved or cyclic CSS variable")
        for key in list(node.attributes.keys()):
            value = node.getAttribute(key)
            if "var(" in value and key != "style":
                node.setAttribute(key, resolve(value))
        inline = declarations(node.getAttribute("style"))
        style = {}
        for key, value in props.items():
            if key.startswith("--"):
                continue
            value = resolve(value)
            if key in inline or key == "font":
                style[key] = value
            else:
                node.setAttribute(key, value)
        if style:
            node.setAttribute("style", "; ".join(f"{k}: {v}" for k, v in style.items()))
        elif node.hasAttribute("style"):
            node.removeAttribute("style")
        for child in list(node.childNodes):
            if child.nodeType == 1:
                if child.localName == "style":
                    node.removeChild(child)
                else:
                    visit(child, variables)
    visit(doc.documentElement, {})
    # Restore the exact encoding of self-contained symbols when no CSS was applied to them.
    for node in doc.getElementsByTagNameNS("*", "symbol"):
        key = node.getAttribute("id")
        if before[key] == node.toxml():
            node.parentNode.replaceChild(doc.createComment("keep-"+digest(originals[key])), node)
    output = doc.documentElement.toxml().encode()
    for fragment in originals.values():
        token = ("<!--keep-"+digest(fragment)+"-->").encode()
        if token in output:
            check(token not in raw, "Reserved symbol token")
            output = output.replace(token, fragment)
    return output


def paint(el, changes, css):
    style = declarations(el.getAttribute("style"))
    for name, value in changes.items():
        el.setAttribute(name, value)
        if css or name in style or ("font" in style and name.startswith("font-")):
            style.pop(name, None)
            style[name] = value + ("px" if name == "font-size" else "")
    if style:
        el.setAttribute("style", "; ".join(k+": "+v for k, v in style.items()))


def length(raw):
    """Resolve absolute SVG lengths to CSS pixels at 96 dpi."""
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(px|pt|pc|mm|cm|in)?",
                         str(raw).strip(), re.I)
    check(match, "Expected an absolute SVG length")
    units = {"px": 1, "pt": 96/72, "pc": 16, "mm": 96/25.4, "cm": 96/2.54, "in": 96}
    value = float(match[1])*units[(match[2] or "px").lower()]
    check(math.isfinite(value), "Nonfinite SVG dimension")
    return value


def viewport(root):
    view = root.getAttribute("viewBox")
    box = [float(s) for s in re.split(r"[\s,]+", view.strip())] if view else [
        0, 0, *[length(root.getAttribute(k)) for k in ("width", "height")]]
    check(len(box) == 4 and min(box[2:]) > 0 and all(map(math.isfinite, box)), "Invalid SVG dimensions")
    return box


def install(doc, originals, library):
    root = doc.documentElement
    ids = {e.getAttribute("id") for e in doc.getElementsByTagName("*") if e.hasAttribute("id")}
    group = None
    for node in list(doc.getElementsByTagNameNS("*", "use")):
        ref = node.getAttribute("href") or node.getAttributeNS(XLINK, "href")
        check(ref.startswith("#") and len(ref) > 1, "Require a local icon reference")
        key = ref[1:]
        if node.hasAttribute("data-panel-asset") and key in ids and key in library:
            check(originals.get(key) == library[key], "Asset ID conflicts with an existing symbol: " + key)
        if key not in ids:
            check(key in library, "Unresolved symbol " + key)
            if group is None:
                group = doc.createElementNS(SVG, "defs")
                group.setAttribute("xmlns", SVG)
                group.setAttribute("xmlns:xlink", XLINK)
                group.setAttribute("data-panel-library", "true")
                root.insertBefore(group, root.firstChild)
            symbol = doc.createElementNS(SVG, "symbol")
            symbol.setAttribute("id", key)
            group.appendChild(symbol)
            originals[key] = library[key]
            ids.add(key)


def _node_color(node, scheme, original):
    """Apply explicit rules first, then reuse the series' stable object slots."""
    palette = scheme["palette"]
    ident, name, slot, role = (node.getAttribute(k) for k in ("id", "data-node", "data-slot", "data-role"))
    classes = node.getAttribute("class").split()
    identities = scheme.get("identity_colors", {})
    for field, tokens in (("id", [ident]), ("data-node", [name]), ("data-slot", [slot]),
                          ("data-role", [role]), ("class", classes)):
        specific = scheme.get({"class": "class_colors", "data-role": "role_colors"}.get(field), {})
        for token in tokens:
            if not token:
                continue
            prefix = {"id": "#", "class": "."}.get(field, "")
            for mapping in (identities, specific):
                for key in (token, prefix+token):
                    if key in mapping:
                        return mapping[key]
    remap = scheme.get("color_remapping", {})
    aliases = scheme.get("color_map", {})
    if remap or aliases:
        for field in ("fill", "stroke"):
            paint = original.get(field, "")
            if not paint or paint == "none" or paint.startswith("url("):
                continue
            normalized = opaque_paint(paint)[0]
            if normalized in remap or normalized in aliases:
                return remap.get(normalized) or aliases[normalized]
    index = node.getAttribute("data-index")
    if index or re.fullmatch(r"[+-]?\d+", slot):
        index = int(index or slot)
        check(0 <= index < len(palette), "Palette index outside scheme")
        return palette[index]
    if role in scheme.get("palette_roles", {}):
        return scheme["palette_roles"][role]
    identity = ident or name or (classes[0] if classes else "")
    if not identity:
        return palette[0]
    slots = scheme.setdefault("identity_slots", {})
    return palette[slots.setdefault(identity, len(slots) % len(palette))]


def _edge_paints(root, styles, scheme):
    """Resolve the referencing edges first, even when their markers precede them."""
    arrows, markers, effects = set(), {}, {}
    roles = scheme.get("palette_roles", {})
    colors = {key: roles[key] for key in ("activation", "inhibition") if key in roles}
    colors.update(scheme.get("effect_colors", {}))

    def collect(node, inherited, effect):
        if node.localName in ("defs", "symbol", "marker", "mask", "clipPath", "pattern"):
            return
        props = styles[node]
        effect = node.getAttribute("data-effect") or effect
        shorthand = props.get("marker", node.getAttribute("marker"))
        links = dict(inherited)
        for key in ("marker-start", "marker-mid", "marker-end"):
            value = props.get(key, node.getAttribute(key)) or shorthand
            if value and value != "inherit":
                links[key] = value
        if node.localName in SHAPES:
            color = colors.get(effect, scheme["connector"])
            effects[node] = color
            for link in links.values():
                if link.strip().lower() == "none":
                    continue
                arrows.add(node)
                match = _LOCAL_URL.fullmatch(link.strip())
                check(match, "Use a local arrow or inhibition marker")
                key = match[2]
                check(markers.setdefault(key, color) == color,
                      "Split shared marker #" + key + " between edges with different effect colors")
        for child in node.childNodes:
            if child.nodeType == 1:
                collect(child, links, effect)
    collect(root, {}, "")
    return arrows, markers, effects


def _alpha_text(amount):
    # Preserve terminating products exactly. Round recurring byte fractions once.
    with localcontext() as context:
        context.prec = max(24, len(str(amount.denominator)) * 4)
        value = format(Decimal(amount.numerator)/Decimal(amount.denominator), "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def harmony(raw, scheme, terms, library):
    doc = parse(raw)
    root = doc.documentElement
    check(not doc.getElementsByTagNameNS("*", "image"), "Embedded raster needs source artwork")
    originals = symbols(raw)
    install(doc, originals, library)
    box = viewport(root)
    css = stylesheet(doc)
    styles = {n: effective(n, css) for n in doc.getElementsByTagName("*")}
    arrows, markers, edge_colors = _edge_paints(root, styles, scheme)
    font = scheme["typography"]
    outline_width = font.get("stroke", 1.5)
    edge_width = scheme.get("connector_width", outline_width)
    backgrounds = []
    # The largest original text role is a heading only when it stands above the body hierarchy.
    def size(node):
        try:
            return length(styles[node].get("font-size", node.getAttribute("font-size")))
        except ValueError:
            return 0
    sizes = [size(n) for n in doc.getElementsByTagNameNS("*", "text")]
    peak = max(sizes, default=0)

    def visit(node, inherited=None, marker=None, scale=1):
        kind = node.localName
        if kind in ("symbol", "mask", "clipPath", "pattern", "linearGradient", "radialGradient", "filter"):
            return
        style = styles[node]
        role = node.getAttribute("data-role")
        original = dict(inherited or {})
        for key in ("color", "fill", "stroke", "fill-opacity", "stroke-opacity"):
            current = style.get(key, node.getAttribute(key)).strip().lower()
            if current and current != "inherit":
                original[key] = current
        for key in ("fill", "stroke"):
            if original.get(key) == "currentcolor":
                original[key] = original.get("color", "black")
        fill, stroke = original.get("fill", ""), original.get("stroke", "")
        check(not fill.startswith("var("), "Resolve CSS fill variables first")
        if kind == "marker":
            marker = markers.get(node.getAttribute("id"), scheme["connector"])
        changes = {}
        if kind in ("text", "tspan", "textPath"):
            if kind == "text":
                substitute(node, terms)
                labels = (node.getAttribute("id")+" "+node.getAttribute("class")).lower().split()
                heading = role in ("title", "heading") or "title" in labels or "heading" in labels
                heading |= not role and not labels and size(node) == peak and peak >= 1.35*font["size"] and min(sizes) < peak
                scale = font.get("title", font["size"]*1.25)/font["size"] if heading else 1
                if role in ("caption", "small", "note") or {"caption", "small", "note"}.intersection(labels):
                    scale = font.get("small", font["size"]*.85)/font["size"]
            if kind == "tspan" and style.get("baseline-shift", node.getAttribute("baseline-shift")) in ("sub", "super"):
                scale = .75
            changes = {"fill": scheme["text"], "font-family": font["family"],
                       "font-size": format(font["size"]*scale, ".10g")}
        elif kind in SHAPES:
            full = False
            if kind == "rect" and node.parentNode is root and not role and not node.getAttribute("transform"):
                try:
                    dims = [length(node.getAttribute(k) or "0") for k in ("x", "y", "width", "height")]
                    full = all(math.isclose(a, b) for a, b in zip(dims, box))
                except ValueError:
                    full = all(node.getAttribute(k) == "100%" for k in ("width", "height"))
            if marker:
                if fill != "none" and kind not in ("line", "polyline"):
                    changes["fill"] = marker
                if stroke and stroke != "none":
                    changes.update({"stroke": marker, "stroke-width": format(outline_width, ".10g")})
            elif role == "background" or (full and fill != "none"):
                backgrounds.append(node)
                changes = {"fill": scheme["background"]}
            elif (role == "connector" or node.getAttribute("data-effect") or node in arrows
                  or kind in ("line", "polyline") or (kind == "path" and fill == "none" and role != "node")):
                color = edge_colors[node]
                changes = {"stroke": color, "stroke-width": format(edge_width, ".10g")}
                if fill != "none" and kind in ("polygon", "path"):
                    changes["fill"] = color
            else:
                color = _node_color(node, scheme, original)
                changes = {"stroke" if fill == "none" else "fill": color,
                           "stroke-width": format(outline_width, ".10g")}
                if fill != "none" and stroke and stroke != "none":
                    changes["stroke"] = scheme["connector"]
            if kind == "rect" and node not in backgrounds and not marker:
                radius = scheme.get("radius", 6)
                changes.update(rx=format(radius, ".10g"), ry=format(radius, ".10g"))
        for field in ("fill", "stroke"):
            if field in changes:
                key = field+"-opacity"
                amount = paint_alpha(original.get(field, ""))*opacity(original.get(key, 1))
                if amount != 1 or (inherited and paint_alpha(inherited.get(field, "")) != 1):
                    changes[key] = _alpha_text(amount)
        if changes:
            paint(node, changes, css or node.hasAttribute("class"))
        for child in list(node.childNodes):
            if child.nodeType == child.ELEMENT_NODE and (kind != "defs" or child.localName == "marker"):
                visit(child, original, marker, scale)

    visit(root)
    if not backgrounds:
        back = doc.createElementNS(SVG, "rect")
        back.setAttribute("xmlns", SVG)
        back.setAttribute("data-panel-canvas", "true")
        for k, v in zip(("x", "y", "width", "height"), box):
            back.setAttribute(k, str(v))
        paint(back, {"fill": scheme["background"], "stroke": "none"}, css)
        root.insertBefore(back, root.firstChild)
    for element in list(doc.getElementsByTagNameNS("*", "symbol")):
        key = element.getAttribute("id")
        token = "symbol-"+digest(originals[key])
        check(("<!--"+token+"-->").encode() not in raw, "Reserved insertion token")
        element.parentNode.replaceChild(doc.createComment(token), element)
    result = root.toxml().encode()+b"\n"
    for block in originals.values():
        token = ("<!--symbol-"+digest(block)+"-->").encode()
        check(result.count(token) == 1, "Missing protected symbol")
        result = result.replace(token, block)
    return result



def main(create):
    from release import run
    cli = argparse.ArgumentParser(description="Unify SVG panels" if create else "Audit delivered SVG panels")
    for flag, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        cli.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(default), help=default)
    args = cli.parse_args()
    args.i, args.w, args.o = [p.resolve() for p in (args.i, args.w, args.o)]
    return run(args, create)


def entry(create):
    try:
        return 2 if protect(lambda: main(create), rewrite=create) else 0
    except SystemExit as exc:
        if exc.code in (0, None):
            return 0
        print(exc.code, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(entry(True))
