import sys; sys.dont_write_bytecode = True
import base64
import csv
import io
import json
import re
from pathlib import Path
from xml.parsers.expat import ExpatError

import assets
import workflow
import style_panels as svg
from assets import first, collection
from guard import _AUTO, _contract, _fingerprints, attest, check_fields, encoding_for

DEFAULT = dict(background="white", text="#162C38", connector="#405B68", palette=["#90C7D3", "#E9B968"],
               typography=dict(family="DejaVu Sans", size=14, stroke=1.5))
ART = {".svg", ".png", ".jpg", ".jpeg"}
EVIDENCE = {"style": "scheme.json", "scheme": "scheme.json", "style_config": "style_config.json",
            "review": "inspection.json", "inspection": "inspection.json", "audit": "audit.csv",
            "report": "report.md", "assets": "assets_map_resolved.json", "assets_map": "assets_map_resolved.json",
            "terms": "terminology.json", "terminology": "terminology.json", "reproduce": "reproduce.py"}


def serial(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()


def relative(name):
    svg.check(isinstance(name, str) and name.strip(), "Expected a relative artifact path")
    token = name.replace("\\", "/").removeprefix("/app/output/")
    svg.check(not token.startswith("/") and ":" not in token and all(p not in ("", ".", "..") for p in token.split("/")),
              "Unsafe artifact path")
    return token


def named(folder, name, required=False):
    direct = folder/name
    paths = [direct] if direct.is_file() else sorted(p for p in folder.rglob(name) if p.is_file())
    svg.check(len(paths) <= 1, "Ambiguous "+name)
    if required:
        svg.check(paths, "Missing "+name)
    return paths[0] if paths else direct


def normalize_style(data):
    """Keep the resolved scheme reusable, including semantic maps and the assigned palette slots."""
    svg.check(isinstance(data, dict), "Supply a style object")
    raw = first(data, "scheme", "style", "tokens", default=data)
    svg.check(isinstance(raw, dict), "Supply a style object")
    color = first(raw, "colors", "colours", default={})
    svg.check(isinstance(color, dict), "Supply named colors")
    raw = {**color, **raw}
    palette = first(raw, "palette", "node_colors", "node_fills", "nodes", "node", "card_fill", default=DEFAULT["palette"])
    roles = dict(palette) if isinstance(palette, dict) else {}
    typo = first(raw, "typography", "fonts", "font", default={})
    typo = {"family": typo} if isinstance(typo, str) else dict(typo)
    sizes = raw.get("font_sizes", {})
    svg.check(isinstance(sizes, dict), "Use named font_sizes")
    style = dict(background=first(raw, "background", "background_color", "bg", default=DEFAULT["background"]),
                 text=first(raw, "text", "text_color", "foreground", default=DEFAULT["text"]),
                 connector=first(raw, "connector", "connector_color", "line_color", "stroke_color", "stroke",
                                 default=DEFAULT["connector"]),
                 palette=list(roles.values()) if isinstance(palette, dict) else collection(palette),
                 typography={"family": first(typo, "family", "font_family", default=raw.get("font_family", "DejaVu Sans")),
                             "size": first(typo, "size", "base_size", "font_size", "body", "body_size",
                                           default=first(sizes, "label", "body", default=raw.get("font_size", 14)))})
    for key, names, aliases in (("stroke", ("stroke_width", "line_width"), ()),
                                ("title", ("title_size", "heading_size"), ("title", "heading")),
                                ("small", ("caption_size", "small_size"), ("caption", "note", "small"))):
        value = first(typo, key, *names, default=first(sizes, *aliases, default=first(raw, *names)))
        if value is not None:
            style["typography"][key] = value
    radius = first(raw, "radius", "corner_radius", "card_radius", "rx", default=raw.get("card", {}).get("rx"))
    if radius is not None:
        style["radius"] = radius
    if roles or "palette_roles" in raw:
        svg.check(isinstance(raw.get("palette_roles", {}), dict), "Use a palette_roles map")
        style["palette_roles"] = {**roles, **raw.get("palette_roles", {})}
    for key in ("font_sizes", "connector_width", "identity_colors", "class_colors", "role_colors",
                "effect_colors", "color_remapping", "color_map", "identity_slots"):
        if key in raw:
            style[key] = dict(raw[key]) if isinstance(raw[key], dict) else raw[key]
    svg.spec(style)
    return style


def paths(value):
    if isinstance(value, str) and Path(value).suffix.lower() in ART | {".json", ".py", ".csv", ".md"}:
        yield relative(value)
    elif isinstance(value, list):
        for v in value:
            yield from paths(v)
    elif isinstance(value, dict):
        for name in ("value", "path", "file", "files", "paths", "filename"):
            if name in value:
                yield from paths(value[name])


def contract(case):
    allowed, required = workflow.delivery_paths(case)
    for key, desc in _contract(case).items():
        if key not in _AUTO and not (isinstance(desc, dict) and desc.get("required") is False):
            required.extend(paths(desc))
    return allowed, list(dict.fromkeys(required))


def configuration(args, plan, keys, fallback):
    """An explicit value, including an empty map, wins before any directory scan."""
    for name in keys:
        if name in plan:
            value = plan[name]
            if isinstance(value, str):
                source = svg.source(args.i, value)
                svg.check(source.is_file(), "Missing declared configuration "+value)
                return svg.load(source), source
            return value, None
    alternatives = {"style.json": ("style_config.json", "scheme.json"),
                    "assets_map.json": ("assets_map_resolved.json",)}
    for name in (fallback, *alternatives.get(fallback, ())):
        source = named(args.i, name)
        if source.is_file():
            return svg.load(source), source
    return None, None


def terminology(args, plan):
    def read(path):
        return svg.term_pattern(svg.load(path)) if path.suffix.lower() == ".json" else svg.glossary(path)
    for key in ("terms", "terms_csv", "terminology", "glossary"):
        if key in plan:
            supplied = plan[key]
            if isinstance(supplied, str):
                path = svg.source(args.i, supplied)
                svg.check(path.is_file(), "Missing declared terminology "+supplied)
                return read(path)
            return svg.term_pattern(supplied)
    for name in ("terms.csv", "terminology.json"):
        path = named(args.i, name)
        if path.is_file():
            return read(path)
    return svg.term_pattern({})


_ACTION = re.compile(r"新增|补绘|补画|新建|添加|生成|\b(?:create|add|generate|draw)\b", re.I)
_NEGATION = re.compile(r"不要|无需|禁止|不得|不必|不需要|请勿|避免|\b(?:do\s+not|don['’]t|never|no\s+need\s+to|avoid)\b", re.I)
_ARTWORK = re.compile(
    r'[\x60"“]([^\x60"“”\r\n]+?\.(?:svg|png))[\x60"”]|'
    r'(?<![\w./-])((?:/app/output/)?(?:[\w.-]+/)*[\w.-]+\.(?:svg|png))(?=$|[^\w])', re.I)


def requested_artwork(folder):
    """Only affirmative drawing instructions create missing panels. Keep clause polarity local."""
    task = folder/"task.md"
    if not task.is_file():
        return []
    text = task.read_text(encoding=encoding_for(task))
    names = []
    # Keep enumerated filenames together, but reset intent at a new instruction.
    clauses = re.split(r"[。！？；;!?\r\n]|\.(?=\s|$)|\bbut\b|但(?:是)?|"
                       r"\band\s+(?=do\s+not|never|don['’]t)|[，,](?=\s*(?:请|不要|禁止|无需|不得|"
                       r"不必|不需要|避免|新增|补绘|do\s+not|never|don['’]t|add\b|create\b|generate\b))",
                       text, flags=re.I)
    for clause in clauses:
        action = _ACTION.search(clause)
        if not action or _NEGATION.search(clause):
            continue
        for found in _ARTWORK.finditer(clause[action.end():]):
            token = (found[1] or found[2]).strip()
            if token.startswith("/input/"):
                continue
            name = relative(token)
            if not svg.source(folder, name).is_file() and name not in names:
                names.append(name)
    return names


def discover(args, case):
    path = args.w/"series.json"
    explicit = svg.load(path) if path.is_file() else {}
    svg.check(isinstance(explicit, dict), "Use a series specification object")
    style_keys = ("scheme", "style", "style_file")
    # A plan may also supply the style tokens directly without a scheme wrapper.
    tokens = {"palette", "typography", "font_sizes", "connector_color", "connector_width", "palette_roles",
              "color_remapping", "color_map", "identity_colors", "class_colors", "role_colors", "effect_colors",
              "stroke_width", "font_family", "font_size", "background", "text_color", "connector", "corner_radius"}
    if tokens.intersection(explicit) and not any(k in explicit for k in style_keys):
        style = explicit
    else:
        style, _ = configuration(args, explicit, style_keys, "style.json")
    if any(k in explicit for k in style_keys):
        svg.check(isinstance(style, dict), "Supply an explicit style object or path")
    scheme = normalize_style(style if style is not None else DEFAULT)
    raw, icon_file = configuration(args, explicit, ("assets_map", "assets", "assets_file"), "assets_map.json")
    if "required_counts" in explicit or "required_counts" in case:
        targets = explicit.get("required_counts", case.get("required_counts"))
        # Resolve both orientations first so a new count cannot discard unrelated rules.
        raw = {"assets": assets.config(raw) if raw is not None else {}, "required_counts": targets}
    icons = assets.config(raw) if raw is not None else {}
    for row in icons.values():
        if not svg.source(args.i, row["file"]).is_file() and icon_file and icon_file.is_file():
            candidate = svg.source(args.i, (icon_file.parent.relative_to(args.i)/row["file"]).as_posix())
            if candidate.is_file():
                row["file"] = candidate.relative_to(args.i).as_posix()
    excluded = {r["file"] for r in icons.values()} | {explicit.get("library")}
    allowed, required = contract(case)
    for name in requested_artwork(args.i):
        if name not in required:
            required.append(name)
    entries = []
    fixed = set()

    def append(entry, locked=False):
        row = {"source": entry} if isinstance(entry, str) else dict(entry)
        name = first(row, "source", "file", "name", "panel", "output", "filename")
        svg.check(isinstance(name, str), "Choose a panel name")
        name = relative(name)
        output = relative(row.get("output", Path(name).name))
        svg.check(Path(output).suffix.lower() in ART, "Choose SVG or raster figure names")
        if "preview" in row:
            row["preview"] = relative(row["preview"])
            svg.check(Path(row["preview"]).suffix.lower() == ".png", "Previews must be PNGs")
        entries.append(dict(row, source=name, output=output))
        if locked:
            fixed.add(output)
    manual = "panels" in explicit or "figures" in explicit
    declared = first(explicit, "panels", "figures", default=first(case, "panels", "figures"))
    svg.check(not manual or isinstance(declared, list), "Declare panels as an ordered array")
    if isinstance(declared, list):
        for entry in declared:
            append(entry, locked=manual and isinstance(entry, dict) and "output" in entry)
    else:
        small = []
        for p in sorted(args.i.rglob("*")):
            name = p.relative_to(args.i).as_posix()
            if not p.is_file() or p.suffix.lower() != ".svg" or name in excluded:
                continue
            if any(x.casefold() in ("icons", "assets", "symbols") for x in p.relative_to(args.i).parts[:-1]):
                continue
            if re.search(r"(^|[-_ .])(icon|asset|symbol|logo)([-_ .]|$)", p.stem, re.I) and p.name not in required:
                continue
            if not any(Path(n).name == p.name for n in required) and not re.match(r"(?:fig(?:ure)?|panel)[-_\d]", p.stem, re.I):
                try:
                    doc = svg.parse(p.read_bytes())
                    _, _, w, h = svg.viewport(doc.documentElement)
                    if max(w, h) <= 128 and not any(doc.getElementsByTagNameNS("*", kind)
                                                   for kind in ("text", "line", "marker", "use")):
                        small.append(name)
                        continue
                except (ValueError, ExpatError):
                    append(name)  # Keep malformed inputs visible for a request with the exact file name.
                    continue
            append(name)
        if not entries and not any(Path(n).suffix.lower() in ART for n in required):
            for name in small:
                append(name)
    for file in required:
        if Path(file).suffix.lower() not in ART:
            continue
        if any(file in (r["output"], r.get("preview")) for r in entries):
            continue
        match = next((r for r in entries if Path(r["output"]).stem == Path(file).stem), None)
        if match is None or (match["output"] in fixed and (
                Path(file).suffix.lower() != ".png" or Path(match["output"]).suffix.lower() != ".svg"
                or "preview" in match)):
            append({"source": file, "output": file})
        elif Path(file).suffix.lower() == ".png" and Path(match["output"]).suffix.lower() == ".svg":
            match["preview"] = file
        elif Path(file).suffix.lower() == ".svg" and Path(match["output"]).suffix.lower() == ".png":
            match["preview"] = match["output"]
            match.update(source=file, output=file)
        else:
            match["output"] = file
    outputs = [r[k] for r in entries for k in ("output", "preview") if k in r]
    svg.check(len({name.casefold() for name in outputs}) == len(outputs), "Panel filenames collide")
    absent = [r for r in entries if not svg.source(args.i, r["source"]).is_file()]
    for field in ("generated_svg", "generated_image"):
        mapping = explicit.get(field, case.get(field, {}))
        for row in entries:
            if ("generated_svg" in row or "generated_image" in row) and not (
                    field == "generated_image" and "preview" in row):
                continue
            if isinstance(mapping, dict):
                if field == "generated_image" and "preview" in row:
                    preview = row["preview"]
                    image = first(mapping, preview, Path(preview).name, Path(preview).stem)
                    if image:
                        row.setdefault("generated_preview", image)
                        continue
                value = first(mapping, row["source"], row["output"], Path(row["output"]).name, Path(row["output"]).stem)
            else:
                value = mapping if len(entries) == 1 or absent == [row] else None
            if value:
                row.setdefault(field, value)
    return explicit, scheme, icons, entries, allowed, required


def backfill(args, row, extras):
    original = svg.source(args.i, row["source"])
    for kind in ("generated_svg", "generated_image"):
        if kind not in row:
            continue
        key = relative(row[kind].removeprefix("/app/work/"))
        path = svg.source(args.w, key)
        if not path.is_file():
            path = svg.source(args.i, key)
        if path.is_file():
            data = path.read_bytes()
            if args.w in path.parents:
                extras[key] = data
            return path, data, kind
        return path, None, kind
    return original, original.read_bytes() if original.is_file() else None, "source"


def raster(data, extension):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Pillow is required to verify a supplied raster") from exc
    with Image.open(io.BytesIO(data)) as img:
        svg.check(img.format == ("PNG" if extension == ".png" else "JPEG"), "Generated image format mismatch")
        img.verify()
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        channels = img.convert("RGB").getextrema()
        svg.check(any(a != b for a, b in channels), "Uniform generated image")
        return dict(mode="supplied raster", width=img.width, height=img.height, digest=svg.digest(data))


def request(row, reason, style, icons, terms):
    return dict(source=row["source"], output=row["output"], reason=reason, state="awaiting artwork",
                style=style, required_counts={k: v["required_counts"] for k, v in icons.items()},
                terminology=terms, action="Supply reviewed artwork. Preserve reaction direction, labels and units. "
                "Use generated_svg for editable output and generated_image for a raster contract.")


def panel(args, row, style, terms, icons, library, extras, files):
    import audit
    path, data, kind = backfill(args, row, extras)
    dest, name = row["output"], row["source"]
    extension = Path(dest).suffix.lower()
    details = dict(file=dest, source=name, origin=kind)
    if not data:
        return None, [], "missing source"
    details["original"] = svg.digest(data)
    if path.suffix.lower() != ".svg":
        if kind != "generated_image":
            return None, [], "non-SVG artwork"
        if extension not in (".png", ".jpg", ".jpeg"):
            return None, [], "An editable SVG is required. A raster cannot replace it"
        render = raster(data, extension)
        files[dest] = data
        details.update(output=svg.digest(data), render=render, assets={}, counts={}, edges=[], symbols={}, colors_on_canvas={})
        return details, ["Supplied raster needs visual review of terms and arrows."], None
    try:
        scoped = svg.scoped_styles(data)
    except (ValueError, ExpatError) as exc:
        return None, [], "unsupported SVG: "+str(exc)
    # Missing asset dependencies and ambiguous groups need a corrected map, not a new panel.
    frozen = audit.freeze_science(scoped, terms, icons)
    base = assets.mount(scoped, icons)
    if svg.parse(base).getElementsByTagNameNS("*", "image"):
        return None, [], "embedded raster or image reference"
    edited = svg.harmony(base, style, terms, library)
    svg.check(any(n.localName in svg.SHAPES | {"text", "use"} and n.getAttribute("data-panel-canvas") != "true"
                  and n.getAttribute("data-role") != "background"
                  for n in assets.visible_nodes(svg.parse(edited).documentElement)), "Empty artwork")
    info, warnings = audit.inspect_panel(base, edited, edited, style, library, frozen)
    preview = svg.source(args.w, "previews/"+dest+".png")
    render = audit.raster_review(edited, preview)
    if render["mode"] == "geometry":
        warnings.append(render["note"])
    if render.get("visual_review"):
        warnings.append("Inspect the raster for edge ink or uniform appearance.")
    need = row.get("preview", dest if extension == ".png" else None)
    if need and "generated_preview" in row:
        supplied = {"source": need, "generated_image": row["generated_preview"]}
        _, image, _ = backfill(args, supplied, extras)
        svg.check(image, "Missing reviewed PNG preview")
        info["supplied_preview"] = raster(image, ".png")
        files[need] = image
        warnings.append("Check the supplied preview against the editable figure.")
    elif need:
        svg.check(render["mode"] != "geometry" and preview.is_file(), "Required PNG renderer unavailable")
        files[need] = preview.read_bytes()
        svg.check(svg.digest(files[need]) == render["digest"], "Required raster changed")
    if extension == ".svg":
        files[dest] = edited
    else:
        svg.check(extension == ".png", "Unsupported vector export format")
    details.update(**info, assets=assets.recount(edited, icons), render=render, output=svg.digest(files[dest]))
    return details, warnings, None

def replay(plan, extras):
    """Package the exact local implementation and reviewed work inputs for an offline rerun."""
    scripts = Path(__file__).resolve().parent
    names = ("style_panels.py", "assets.py", "release.py", "guard.py", "workflow.py", "audit.py")
    source = {name: (scripts/name).read_text(encoding="utf-8") for name in names}
    payload = {k: base64.b64encode(v).decode("ascii") for k, v in extras.items()}
    header = "import sys; sys.dont_write_bytecode = True\n"
    header += "import argparse, base64, json, subprocess, tempfile\nfrom pathlib import Path\n"
    header += f"scripts = {source!r}\nplan = {plan!r}\nimages = {payload!r}\n"
    body = '''import secrets, shutil
from contextlib import contextmanager

@contextmanager
def replay_scratch():
    folder = Path(tempfile.gettempdir())/("replay-"+secrets.token_hex(6))
    folder.mkdir(mode=0o700)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)

parser = argparse.ArgumentParser(description="Replay a locked panel series from the original input directory")
parser.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
parser.add_argument("-o", "--output", dest="o", type=Path, default=Path("reproduced"))
args = parser.parse_args()
with replay_scratch() as tmp:
    root, work = Path(tmp), Path(tmp)/"work"
    work.mkdir()
    for name, source in scripts.items():
        (root/name).write_bytes(source.encode())
    for name, value in images.items():
        dest = work/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(value))
    (work/"series.json").write_bytes(json.dumps(plan, ensure_ascii=False).encode())
    for command in ("style_panels.py", "audit.py"):
        run = subprocess.run([sys.executable, "-B", root/command, "-i", args.i, "-w", work, "-o", args.o])
        if run.returncode:
            sys.exit(run.returncode)
'''
    return (header+body).encode()


def tables(report, style):
    def cell(value):
        return str(value).replace("|", r"\|").replace("\n", " ")
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["source", "figure", "origin", "labels", "arrows", "assets", "review", "sha256"])
    note = ["# Series review", "", "Case "+cell(report["case_id"]), "",
            "| Figure | Origin | Labels | Markers | Assets | Preview |", "|---|---|---:|---:|---:|---|"]
    for p in report["panels"]:
        values = [p["file"], p["origin"], p["counts"].get("text", 0), len(p["edges"]),
                  sum(p["assets"].values()), p["render"].get("backend", p["render"]["mode"])]
        if p["render"]["mode"] == "supplied raster":
            values[2:5] = ["unverified"]*3
        writer.writerow([p["source"], *values, p["output"]])
        note.append("| "+" | ".join(map(cell, values))+" |")
    note.extend(["", "## Locked style", "", "| Role | Value |", "|---|---|"])
    for key, value in {**style, **style["typography"]}.items():
        if isinstance(value, dict):
            continue
        note.append(f"| {key} | {cell(', '.join(value) if isinstance(value, list) else value)} |")
    for group in ("issues", "warnings"):
        note.extend(["", "## "+group.title(), ""])
        note.extend("- "+cell(v) for v in report[group] or ["None"])
    note.extend(["", "Check kinetics, units, arrow direction and each icon against the source before publication.",
                 "To replay from the original inputs, run the accompanying reproduce.py with -i and -o.", ""])
    return "\n".join(note).encode(), stream.getvalue().encode()


def resolve(case, plan, emitted, files):
    rules = _contract(case)
    mapping = plan.get("bind")
    if mapping is None:
        mapping = {}
        for key, rule in rules.items():
            if key in _AUTO:
                continue
            if isinstance(rule, dict) and rule.get("required") is False:
                continue
            names = list(paths(rule))
            kind = rule.get("type") if isinstance(rule, dict) else rule
            if names:
                mapping[key] = names if kind == "array" or len(names) > 1 else names[0]
            elif key in ("figures", "panels", "outputs", "files"):
                mapping[key] = "$panels"
            elif key in ("total", "count", "figure_count", "panel_count"):
                mapping[key] = "$count"
            elif key in EVIDENCE:
                mapping[key] = EVIDENCE[key]
    svg.check(isinstance(mapping, dict) and check_fields(case, mapping), "Bind every requested field")
    def expand(value):
        if isinstance(value, list):
            return [expand(v) for v in value]
        if isinstance(value, dict):
            return {k: expand(v) for k, v in value.items()}
        if value == "$panels":
            return emitted
        if value == "$count":
            return len(emitted)
        name = relative(value)
        svg.check(name in files, "Unavailable artifact "+name)
        return name
    return {key: expand(v) for key, v in mapping.items()}


def publish(args, create, files, allowed):
    if create:
        notice = args.o/"image_model_requests.json"
        if notice.is_file() and "image_model_requests.json" not in files:
            notice.unlink()
    for name, data in files.items():
        dest = svg.source(args.o, name)
        if create:
            dest.parent.mkdir(parents=True, exist_ok=True)
            svg.save(dest, data)
        svg.check(dest.is_file() and dest.read_bytes() == data, "Artifact differs from sources: "+name)
    if allowed is not None:
        extras = set(_fingerprints(args.o))-allowed
        svg.check(not extras, "Unexpected delivery files: "+", ".join(sorted(extras)))


def run(args, create):
    import audit
    case = svg.load(args.i/"case.json")
    final = args.o/"result.json"
    state = dict.fromkeys(_contract(case))
    state.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Panel review pending"])
    try:
        prior = None if create else svg.load(final)
        svg.save(final, state)
        baseline = _fingerprints(args.i)
        plan, style, icons, entries, allowed, required = discover(args, case)
        terms = terminology(args, plan)
        library = {}
        if plan.get("library"):
            raw = svg.source(args.i, plan["library"]).read_bytes()
            svg.check(not svg.parse(raw).getElementsByTagNameNS("*", "image"), "Raster inside symbol library")
            library.update(svg.symbols(svg.scoped_styles(raw)))
            svg.check(library, "No reusable symbols found")
        for key, icon in icons.items():
            content = assets.read_icon(args.i, key, icon)
            if content is not None:
                library[icon["symbol"]] = content
        files, extras, requests = {}, {}, []
        report = dict(case_id=case["case_id"], sources=baseline, design=svg.digest(serial(plan)),
                      panels=[], issues=[], warnings=[])
        for row in entries:
            name = row["source"]
            try:
                record, warnings, reason = panel(args, row, style, terms, icons, library, extras, files)
                if reason:
                    requests.append(request(row, reason, style, icons, terms[1]))
                    report["issues"].append(name+" - "+reason)
                    continue
                report["panels"].append(record)
                report["warnings"].extend(name+" - "+warning for warning in warnings)
            except (ValueError, TypeError, KeyError, OSError, ExpatError) as exc:
                report["issues"].append(name+" - "+str(exc))
        if not report["panels"]:
            report["issues"].append("No valid figures")
        inherit = plan.get("inherit") is True or case.get("inherit") is True
        report["issues"].extend(assets.discrepancies(icons, report["panels"], inherit=inherit))
        sheet = audit.contact_sheet(args.w, report["panels"])
        if sheet:
            report["contact_sheet"] = sheet
        if requests:
            files["image_model_requests.json"] = serial(requests)
            if create:
                svg.save(args.w/"image_model_requests.json", requests)
        elif create and (args.w/"image_model_requests.json").is_file():
            (args.w/"image_model_requests.json").unlink()
        files.update({"scheme.json": serial(style), "style_config.json": serial(style),
                      "assets_map_resolved.json": serial({"assets": icons}),
                      "terminology.json": serial(dict(terms[1])), "reproduce.py": replay(plan, extras)})
        if not create and allowed is not None and "inspection.json" not in allowed:
            # A filtered release has no public preview log. Keep the observations made at export.
            prior_notes = prior.get("warnings", [])
            def fixed(notes):
                return [n for n in notes if not any(p in n for p in (
                    "Preview could not be opened.", "Renderer did not complete.", "Inspect SVG in a viewer.",
                    "Raster review unavailable (", "Inspect the raster for edge ink or uniform appearance."))]
            svg.check(fixed(report["warnings"]) == fixed(prior_notes), "Geometry warnings changed")
            report["warnings"] = prior_notes
        if not create and (allowed is None or "inspection.json" in allowed):
            previous = svg.load(args.o/"inspection.json")
            for recorded, current in zip(previous["panels"], report["panels"]):
                old, new = recorded["render"], current["render"]
                if (old["mode"] != new["mode"] or old.get("backend") != new.get("backend")
                        or (new["mode"] == "geometry" and old != new)):
                    # Only optional previews can vary. Reuse the saved renderer observation for replay.
                    messages = [recorded["render"].get("note"), current["render"].get("note"),
                                "Inspect the raster for edge ink or uniform appearance."]
                    prefix = current["source"]+" - "
                    ignored = {prefix+s for s in messages if s}
                    for field in (previous, report):
                        field["warnings"] = [s for s in field["warnings"] if s not in ignored]
                    current["render"] = recorded["render"]
                    # A contact sheet is optional work evidence, tied to the available renderers.
                    report.pop("contact_sheet", None)
                    if "contact_sheet" in previous:
                        report["contact_sheet"] = previous["contact_sheet"]
            svg.check(previous == report, "Inspection record or inputs changed")
            report = svg.load(args.o/"inspection.json")
        files["inspection.json"] = serial(report)
        files["report.md"], files["audit.csv"] = tables(report, style)
        for key, rule in _contract(case).items():
            if key in EVIDENCE:
                for name in paths(rule):
                    default = EVIDENCE[key]
                    if Path(name).suffix == Path(default).suffix and name not in files:
                        files[name] = files[default]
        if allowed is not None:
            if create:
                for name in set(EVIDENCE.values()) - allowed:
                    workflow.save(args.w/"private-evidence"/name, files[name])
            files = {n: b for n, b in files.items() if n in allowed}
        if create:
            publish(args, True, files, allowed)
        # Reopen each delivered vector, including on independent audits. Report the
        # affected panel even if the subsequent whole-file comparison would also fail.
        for record in report["panels"]:
            name = record["file"]
            if name not in files or Path(name).suffix.lower() != ".svg":
                continue
            try:
                saved = svg.source(args.o, name).read_bytes()
                audit.verify_science(saved, record["science"])
                svg.check(assets.recount(saved, icons) == record["assets"], "Placed asset counts changed")
            except (ValueError, TypeError, OSError, KeyError, ExpatError) as exc:
                raise ValueError(name+" - "+str(exc)) from exc
        if not create:
            publish(args, False, files, allowed)
        emitted = [p["file"] for p in report["panels"] if p["file"] in files]
        emitted.extend(row["preview"] for row in entries if row["output"] not in files and row.get("preview") in files)
        state["warnings"] = report["warnings"]
        svg.check(not report["issues"], " | ".join(report["issues"]))
        svg.check(emitted, "No eligible figure in allowed_files")
        missing = sorted(set(required)-files.keys()-{"result.json"})
        svg.check(not missing, "Missing required files: "+", ".join(missing))
        state.update(resolve(case, plan, emitted, files))
        svg.check(baseline == _fingerprints(args.i), "Inputs changed during export")
        svg.check(plan == (svg.load(args.w/"series.json") if (args.w/"series.json").exists() else {}),
                  "Series plan changed during export")
        state.update(status="completed", uncertainty=[])
        attest(case, state)
        svg.check(state["all_present"], "Broken output contract")
        svg.check(create or prior == state, "Saved contract fields differ")
        svg.save(final, state)
        svg.check(svg.load(final) == state, "Incomplete result write")
        return 0
    except Exception as exc:
        state.update(status="partial", uncertainty=[str(exc) or type(exc).__name__])
        svg.save(final, state)
        print(ascii(state["uncertainty"][0]), file=sys.stderr)
        return 2
