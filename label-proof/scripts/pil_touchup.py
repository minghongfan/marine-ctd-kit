import sys; sys.dont_write_bytecode = True
"""Human-directed adjustments to a copy of an edited PNG and visual QA helpers."""
import argparse
import io
import statistics
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat
except ImportError:
    Image = None

import measure as m
import glyphs


def png(image):
    data = io.BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def load_png(path):
    m.demand(Image is not None, "Install Pillow for image review")
    m.demand(path.is_file() and not path.is_symlink(), "Supply an ordinary edited PNG")
    with Image.open(path, formats=["PNG"]) as im:
        m.demand(not getattr(im, "is_animated", False) and im.width*im.height <= 50000000,
                 "Use a static PNG up to 50 megapixels")
        return im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")


def box_edges(box, size, normalized=False):
    if isinstance(box, str):
        box = [int(t.strip()) for t in box.split(",")]
    m.demand(len(box) == 4 and all(type(n) is int for n in box), "Use four integer box coordinates")
    x, y, w, h = box
    W, H = (1000, 1000) if normalized else size
    m.demand(0 <= x < x+w <= W and 0 <= y < y+h <= H, "Invalid repair bounds")
    edges = x, y, x+w, y+h
    if normalized:
        edges = tuple(round(v*size[i % 2]/1000) for i, v in enumerate(edges))
    m.demand(edges[0] < edges[2] and edges[1] < edges[3], "Box is below image resolution")
    return edges


def path_in(folder, name):
    """Permit absolute work paths or a relative filename beneath the specified root."""
    root = folder.resolve()
    path = root/Path(name)
    m.demand(root in path.resolve().parents and not path.is_symlink()
             and not any(p.is_symlink() for p in path.parents), "File outside the work folder")
    return path


def overlay_grid(image, step=None):
    """Label source pixels at a fixed interval or use the legacy normalized scale."""
    m.demand(step is None or type(step) is int and step > 0, "Use a positive pixel grid step")
    result = image.convert("RGB").copy()
    draw = ImageDraw.Draw(result, "RGBA")
    width, height = result.size
    def ticks(extent):
        if step is None:
            return [(round(k*(extent-1)/10), str(k*100)) for k in range(11)]
        return [(v, str(v)) for v in range(0, extent, step)]
    for x, label in ticks(width):
        draw.line((x,0,x,height-1), fill=(0,104,138,138))
        draw.text((min(x+1,max(0,width-26)), 1), label, fill="black", stroke_fill="white", stroke_width=1)
    for y, label in ticks(height):
        draw.line((0,y,width-1,y), fill=(0,104,138,138))
        draw.text((1, min(y+1, max(0,height-12))), label, fill="black", stroke_fill="white", stroke_width=1)
    return result


def require_audit(folder, source):
    record = m.load(path_in(folder, "pixel_audit.json"))
    m.demand(record.get("ok") is True and record.get("digest") == m.stamp(source),
             "Run --audit-only on this edited PNG before a localized rescue")


def paste_checked(image, patch, box):
    x, y, r, b = box
    m.demand(patch.size == (r-x, b-y), "The patch must match the crop dimensions exactly")
    out = image.copy()
    if "A" in patch.getbands():
        out.paste(patch, (x, y), patch.getchannel("A"))
    else:
        out.paste(patch, (x, y))
    return out


def touchup(image, spec, folder, rules=None):
    rules = rules or {}
    box = box_edges(spec["box"], image.size, spec.get("normalized") is True)
    x, y, r, b = box
    w, h = r-x, b-y
    m.demand(w*h*10 <= image.width*image.height, "One repair may cover at most 10% of the edited image")
    tile = image.crop(box)
    if "patch" in spec:
        m.demand(not {"text", "background"} & spec.keys(), "Choose one replacement operation")
        result = paste_checked(image, load_png(path_in(folder, spec["patch"])), box)
    else:
        draw = ImageDraw.Draw(tile)
        if "background" in spec:
            draw.rectangle((0,0,w-1,h-1), fill=spec["background"])
        if "text" in spec:
            text, size = spec["text"], spec.get("size", 16)
            m.demand(isinstance(text, str) and text.strip() and len(text.splitlines()) <= 2
                     and type(size) is int and 4 <= size <= 512, "Supply one or two lines and a valid size")
            draw_label(tile, text, spec, folder, rules, size, size, "center", inset=0)
        else:
            m.demand("background" in spec and spec.get("erase") is True, "Confirm erasure explicitly")
        result = image.copy()
        result.paste(tile, (x,y))
    m.demand(image.tobytes() != result.tobytes(), "The repair made no change")
    return result


def smooth_erasure(image, box):
    """Remove low-contrast halos inside a deletion when the surrounding plate is flat."""
    x, y, r, b = box
    x0, y0 = max(0, x-2), max(0, y-2)
    x1, y1 = min(image.width, r+2), min(image.height, b+2)
    border = [image.getpixel((u, v)) for band in (
        (x0,y0,x1,y), (x0,b,x1,y1), (x0,y,x,b), (r,y,x1,b))
        for u in range(band[0], band[2]) for v in range(band[1], band[3])]
    if not border:
        return False
    background = tuple(round(statistics.median(channel)) for channel in zip(*border))
    def distance(pixel):
        return max(abs(u-v) for u,v in zip(pixel, background))
    if sum(distance(pixel) > 8 for pixel in border) > .03*len(border):
        return False
    # A bounded tonal ramp cleans antialiasing and leaves dark neighboring ink intact.
    tile = image.crop(box)
    diff = ImageChops.difference(tile, Image.new(image.mode, tile.size, background))
    bands = diff.split()
    maximum = bands[0]
    for band in bands[1:]:
        maximum = ImageChops.lighter(maximum, band)
    alpha = maximum.point(lambda d: max(0, min(255, (64-d)*8)))
    image.paste(background, box, alpha)
    return True


def font_path(folder, filename):
    if not Path(filename).is_absolute() or folder.resolve() in Path(filename).resolve().parents:
        path = path_in(folder, filename)
        if path.is_file():
            return path
    return glyphs.installed(str(filename))


def approved_font(folder, filename, size, rules, *, text="", item=None):
    if filename:
        path = font_path(folder, filename)
        m.demand(path, "Supply an approved font file in work or a system font")
        # In Noto Sans CJK collections the Simplified Chinese face is number two.
        name = path.name.casefold()
        is_ttc = path.suffix.casefold() in (".ttc", ".otc")
        sc = name.startswith("notosanscjk") and name.endswith(".ttc") and not text.isascii()
        index = (item or {}).get("font_index", rules.get("font_index", 2 if sc else 0))
        m.demand(type(index) is int and 0 <= index <= 2147483647, "Use a nonnegative integer font_index")
        if not is_ttc and index > 0 and "font_index" not in (item or {}):
            index = 0
        font = ImageFont.truetype(str(path), size, index=index)
    else:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError as exc:
            raise ValueError("Supply a font or install Pillow 10.1 or newer") from exc
    family = font.getname()[0] if hasattr(font, "getname") else "Pillow default"
    allowed = rules.get("allowed_fonts", rules.get("allowed_families", rules.get("font_family")))
    if allowed:
        allowed = [allowed] if isinstance(allowed, str) else allowed
        m.demand(isinstance(allowed, list) and family.casefold() in {str(n).casefold() for n in allowed},
                 "The selected font family is outside font_rules.json")
    return font, family


def _family_files(name):
    if not isinstance(name, str) or not name.strip():
        return []
    low = name.strip().casefold()
    if low in ("noto sans cjk sc", "notosanscjksc", "noto sans sc"):
        return ["NotoSansCJK-Regular.ttc", "NotoSansSC-Regular.otf", "NotoSansSC-VF.ttf", "msyh.ttc"]
    if low in ("dejavu sans", "dejavusans"):
        return ["DejaVuSans.ttf"]
    if any(low.endswith(ext) for ext in (".ttf", ".ttc", ".otf", ".otc")):
        return [name.strip()]
    return [name.strip()+".ttf", name.strip().replace(" ", "")+".ttf", name.strip()+".otf"]


def faces_for(folder, item, size, rules, text):
    """Load the declared face first. A fallback never inherits its collection index."""
    primary = item.get("font", rules.get("font_file"))
    names = item.get("fallback_fonts", rules.get("fallback_fonts", []))
    names = [names] if isinstance(names, str) else names
    m.demand(isinstance(names, list), "Supply a list of fallback font files")
    expanded = []
    if not primary and rules.get("primary_font"):
        expanded.extend(_family_files(rules.get("primary_font")))
    for n in names:
        expanded.extend(_family_files(n))
    cjk = ["NotoSansCJK-Regular.ttc", "NotoSansSC-VF.ttf", "msyh.ttc"]
    math = ["DejaVuSans.ttf", "NotoSans-Regular.ttf", "arial.ttf"]
    if not primary and not text.isascii():
        preferred = cjk if m.HAN.search(text) else cjk[:1]
        primary = next((name for name in preferred if font_path(folder, name)), None)
    seen = set()
    if primary:
        seen.add(primary)
        opts = item
        if (Path(primary).name.casefold().startswith("notosanscjk") and Path(primary).suffix.casefold() == ".ttc"
                and "font_index" not in item and "font_index" not in rules):
            opts = dict(item, font_index=2)
        yield approved_font(folder, primary, size, rules, text=text, item=opts)
    for name in expanded + math + cjk:
        if name in seen or not font_path(folder, name):
            continue
        seen.add(name)
        is_cjk_ttc = Path(name).name.casefold().startswith("notosanscjk") and Path(name).suffix.casefold() == ".ttc"
        opts = {"font_index": rules.get("font_index", 2) if is_cjk_ttc else 0}
        try:
            yield approved_font(folder, name, size, rules, text=text, item=opts)
        except (ValueError, OSError):
            continue
    if not primary and not seen:
        yield approved_font(folder, None, size, rules, text=text, item=item)


def original_ink(crop):
    """Sample foreground RGB against a narrow paper rim, ignoring faint halos."""
    if crop is None:
        return "black"
    rgb = crop.convert("RGB")
    if "A" in crop.getbands():
        rgb = Image.composite(rgb, Image.new("RGB", crop.size, "white"), crop.getchannel("A"))
    width, height = rgb.size
    rim = Image.new("L", rgb.size, 255)
    if min(width, height) > 6:
        rim.paste(0, (3, 3, width-3, height-3))
    paper = tuple(ImageStat.Stat(rgb, rim).median)
    red, green, blue = ImageChops.difference(rgb, Image.new("RGB", rgb.size, paper)).split()
    delta = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    ink = delta.point(lambda d: 255 if d > 30 else 0)
    if ink.histogram()[255] < 8:
        return "black"
    return tuple(ImageStat.Stat(rgb, ink).median)


def draw_label(tile, text, item, folder, rules, size, minimum, align, inset=1, *, original=None):
    for height in range(size, minimum-1, -1):
        width, extent, runs = glyphs.layout(text, faces_for(folder, item, height, rules, text), height, align)
        if width <= tile.width-inset*2 and extent <= tile.height-inset*2:
            break
    else:
        raise ValueError("Text exceeds its box at the minimum approved size")
    left = {"left":inset, "center":(tile.width-width)//2, "right":tile.width-width-inset}[align]
    top = (tile.height-extent)//2
    color = item.get("color", rules.get("color"))
    if color is None:
        color = original_ink(original)
    draw, manifest = ImageDraw.Draw(tile), []
    for x, y, chunk, font, family in runs:
        draw.text((left+x, top+y), chunk, fill=tuple(color) if isinstance(color, list) else color,
                  font=font, anchor="ls")
        manifest.append(dict(text=chunk, font=family, font_index=getattr(font, "index", 0)))
    return dict(size=height, font=manifest[0]["font"], font_index=manifest[0]["font_index"], runs=manifest)


def region(item, entry, folder, size, normalized=False):
    """Resolve a layout box and its authorized area. A mask may only narrow that area."""
    erase = item.get("erase")
    mask_file = item.get("erase_mask", item.get("mask"))
    if isinstance(erase, dict):
        mask_file = erase.get("mask", mask_file)
        erase = erase.get("box")
    if isinstance(erase, str):
        mask_file, erase = erase, None
    layout = entry.get("box", item.get("box"))
    bounds = erase if isinstance(erase, (tuple, list)) else layout
    area = box_edges(bounds, size, normalized) if bounds is not None else None
    if mask_file:
        mask = load_png(path_in(folder, mask_file))
        mask = (mask.getchannel("A") if mask.mode == "RGBA" and mask.getchannel("A").getextrema()[0] < 255
                else mask.convert("L"))
        if mask.size == size:
            area = area or mask.getbbox()
            m.demand(area, "Empty erase mask")
            mask = mask.crop(area)
        m.demand(area and mask.size == (area[2]-area[0], area[3]-area[1]),
                 "Match mask size to the source or erase box")
        mask = mask.point(lambda p: 255 if p else 0)
        m.demand(mask.getbbox(), "Empty erase mask inside the allowed box")
    else:
        m.demand(area, "Supply an erase box or mask for each clean label")
        mask = Image.new("L", (area[2]-area[0], area[3]-area[1]), 255)
    return box_edges(layout, size, normalized) if layout is not None else area, area, mask


def outside_changes(before, after, allowed):
    """Count changed exterior pixels, including RGB under unchanged transparency."""
    changed = 0
    # Bound the temporary difference planes even on very wide source canvases.
    rows = max(1, 2_000_000 // before.width)
    for y in range(0, before.height, rows):
        rect = (0, y, before.width, min(before.height, y+rows))
        bands = ImageChops.difference(before.crop(rect), after.crop(rect)).split()
        peak = bands[0]
        for channel in bands[1:]:
            peak = ImageChops.lighter(peak, channel)
        exterior = ImageChops.multiply(peak, ImageChops.invert(allowed.crop(rect)))
        changed += sum(exterior.histogram()[1:])
    return changed


def locked_plate(source, plate, marks, folder, rules, breaks=None):
    """Use only authorized clean pixels, then lock again after drawing and verify all channels."""
    with Image.open(source, formats=["PNG", "JPEG"]) as image:
        mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
        original = image.convert(mode)
    lock = {}
    if plate.size != original.size:
        reference = original.width*plate.height
        delta = abs(original.height*plate.width-reference)
        m.demand(20*delta <= reference, "Clean plate aspect drift exceeds 5%")
        lock.update(plate_original_size=list(plate.size), plate_aspect_drift=delta/reference)
        plate = plate.resize(original.size, Image.Resampling.BILINEAR)
    allowed = Image.new("L", original.size)
    resolved = {}
    for item in marks:
        if item.get("not_in_figure") is True:
            continue
        tag = item.get("tag", str(len(resolved)+1))
        entry = breaks[tag] if breaks is not None else item
        if m.mark_action(item) == "retain":
            resolved[tag] = None
            continue
        places = region(item, entry, folder, original.size, item.get("normalized") is True and breaks is None)
        resolved[tag] = places
        _, area, mask = places
        allowed.paste(255, area, mask)
    if mode == "RGB" and plate.mode == "RGBA":
        flat = Image.new("RGB", original.size, "white")
        flat.paste(plate, mask=plate.getchannel("A"))
        plate = flat
    base = Image.composite(plate.convert(mode), original, allowed)
    result, placements = clean_plate(base, marks, folder, rules, breaks, resolved=resolved, original=original)
    del base
    result.paste(original, (0, 0), ImageChops.invert(allowed))
    changed = outside_changes(original, result, allowed)
    m.demand(changed == 0, "Unexpected change outside the authorized erase mask")
    lock.update(outside_changed_pixels=changed, authorized_pixels=allowed.histogram()[255])
    return result, placements, lock


def clean_plate(image, marks, folder, rules, breaks=None, *, resolved=None, original=None):
    """Typeset a reviewed clean plate. Boxes are the only permitted drawing surfaces."""
    result, placements, used = image.copy(), [], []
    m.demand(isinstance(marks, list) and marks, "Supply placements for the clean plate")
    for item in marks:
        if item.get("not_in_figure") is True:
            continue
        tag = item.get("tag", str(len(placements)+1))
        entry = breaks[tag] if breaks is not None else item
        if m.mark_action(item) == "retain":
            row = dict(tag=tag, status="passed", text=item["was"], operation="retain")
            if "box" in entry:
                row["box"] = list(box_edges(entry["box"], image.size,
                                            item.get("normalized") is True and breaks is None))
            placements.append(row)
            continue
        box, area, mask = (resolved[tag] if resolved is not None else
                           region(item, entry, folder, image.size, item.get("normalized") is True and breaks is None))
        x,y,r,b = box
        m.demand(not any(x < right and left < r and y < bottom and top < b
                         for left,top,right,bottom in used), "Clean-plate text boxes overlap")
        used.append(box)
        text = ("\n".join(entry["lines"]) if breaks is not None else
                item.get("text", item.get("print", "")))
        if not text:
            m.demand((breaks is not None and not entry["lines"]) or item.get("erase") is True
                     or ("print" in item and item["print"] is None), "Confirm the deletion")
            if "background" in item:
                result.paste(item["background"], area, mask)
            tile = result.crop(area)
            smooth_erasure(result, area)
            result.paste(tile, area, ImageChops.invert(mask))
            placements.append(dict(tag=tag, status="passed", box=list(box), text="", operation="erase"))
            continue
        m.demand(isinstance(text,str) and text.strip() and len(text.splitlines()) <= 2, "Use one or two text lines")
        minimum = rules.get("minimum_px", rules.get("min_font_size", 9))
        maximum = rules.get("maximum_px", rules.get("max_font_size", 512))
        m.demand(all(type(v) is int for v in (minimum,maximum)) and 1 <= minimum <= maximum <= 512,
                 "Invalid font size policy")
        size = item.get("size", item.get("font_size", min(maximum, max(minimum, b-y))))
        m.demand(type(size) is int and minimum <= size <= maximum, "Font size is outside font_rules.json")
        align = item.get("align", "center")
        m.demand(align in ("left","center","right"), "Invalid text alignment")
        tile = result.crop(box)
        if "background" in item:
            tile.paste(item["background"], (0,0,tile.width,tile.height))
        clip = Image.new("L", tile.size)
        clip.paste(mask, (area[0]-x, area[1]-y))
        unlettered = tile.copy() if clip.getextrema()[0] < 255 else None
        crop = None
        if original is not None and "color" not in item and "color" not in rules:
            crop = original.crop(box)
        record = draw_label(tile, text, item, folder, rules, size, minimum, align, original=crop)
        if unlettered is not None:
            record["clipped_ink_pixels"] = outside_changes(unlettered, tile, clip)
        result.paste(tile, (x,y), clip)
        placements.append(dict(tag=tag, status="passed", box=list(box), text=text,
                               operation="typeset", **record))
    return result, placements


def review_views(work, original, final, proof):
    """Generate a difference image, four separate quadrants and paired threefold strips."""
    m.demand(Image is not None, "Install Pillow for visual aids")
    width, height = proof["canvas"]
    size = (width,height)
    a, b = (Image.frombytes("RGB", size, b"".join(data[1])) for data in (original, final))
    diff = ImageChops.difference(a,b)
    r, g, blue = diff.split()
    peak = ImageChops.lighter(ImageChops.lighter(r,g),blue)
    heat = peak.point(lambda v: min(255, v*4))
    zero = Image.new("L", size, 0)
    m.save(work/"diff_heatmap.png", png(Image.merge("RGB", (heat,peak,zero))))
    # Preserve older review links while publishing stable, discoverable audit directories.
    def save_view(folder, previous, name, view):
        payload = png(view)
        m.save(work/folder/name, payload)
        m.save(work/previous/name, payload)

    previous_audit = work/"pixel_audit.json"
    prior_strips = []
    if previous_audit.is_file():
        try:
            prior_strips = m.load(previous_audit)["metrics"]["strips"]
        except (OSError, KeyError, TypeError, ValueError):
            pass
    for j in range(2):
        for i in range(2):
            rect = (i*width//2,j*height//2,(i+1)*width//2,(j+1)*height//2)
            if rect[0] < rect[2] and rect[1] < rect[3]:
                save_view("audit_tiles", "tiles", f"tile-{j+1}-{i+1}.png", b.crop(rect))
    def comparison(rect):
        left, top, right, bottom = rect
        span, high = 3*(right-left), 3*(bottom-top)
        pair = Image.new("RGB", (span, high*2+2), "#236987")
        for k, image in enumerate((a, b)):
            part = image.crop(rect).resize((span, high), Image.Resampling.NEAREST)
            pair.paste(part, (0, k*(high+2)))
        return pair

    boxes = {tuple(v["box"]) for v in proof["breaks"].values() if "box" in v}
    if not boxes or any("box" not in v for v in proof["breaks"].values()):
        boxes.add((0,0,width,height))
    files = []
    for index, (x,y,w,h) in enumerate(sorted(boxes),1):
        pad = 0 if (x,y,w,h) == (0,0,width,height) else 12
        for top in range(y,y+h,160):
            for left in range(x,x+w,1400):
                right, bottom = min(x+w,left+1400), min(y+h,top+160)
                strip = comparison((max(0, left-pad), max(0, top-pad),
                                    min(width, right+pad), min(height, bottom+pad)))
                name = f"strip-{index}-{top}-{left}.png"
                save_view("audit_strips", "strips-3x", name, strip)
                files.append(name)
    margins = []
    edge = min(width, max(24, width//10))
    for name, left in (("margin-left.png", 0), ("margin-right.png", width-edge)):
        path = work/"audit_strips"/name
        if width >= 1.8*height:
            m.save(path, png(comparison((left, 0, left+edge, height))))
            margins.append(name)
        else:
            path.unlink(missing_ok=True)
    if isinstance(prior_strips, list):
        for name in prior_strips:
            if (isinstance(name, str) and name not in files and name.startswith("strip-")
                    and name.endswith(".png") and all(s.isdecimal() for s in name[6:-4].split("-"))):
                for folder in ("audit_strips", "strips-3x"):
                    (work/folder/name).unlink(missing_ok=True)
    edges = ((0,0,width,min(2,height)), (0,max(0,height-2),width,height),
             (0,0,min(2,width),height), (max(0,width-2),0,width,height))
    added = ImageChops.subtract(a, b)
    touches = []
    for side, box in zip(("top","bottom","left","right"), edges):
        if any(hi > 32 for _, hi in added.crop(box).getextrema()):
            touches.append(side)
    return dict(edge_clip_2px=touches, strips=files, margin_strips=margins, tiles="audit_tiles", strip_directory="audit_strips",
                strip_scale=3, heatmap="diff_heatmap.png")


def main():
    parser = argparse.ArgumentParser(description="Apply one bounded repair to a copy of an existing edited PNG")
    parser.add_argument("-w", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("-i", "--input", help="Source PNG under work, defaults to edited.png or clean.png")
    parser.add_argument("-o", "--output", default="touchup.png")
    parser.add_argument("--spec", default="touchup.json")
    parser.add_argument("--clean", nargs="?", const="@input", metavar="PLATE",
                        help="Typeset approved placements on a clean background PNG under work")
    parser.add_argument("--original", help="Source figure in work for exact exterior pixel lock")
    args = parser.parse_args()
    try:
        source = args.clean if args.clean not in (None, "@input") else args.input
        if source is None:
            source = "clean.png" if args.clean and (args.work/"clean.png").is_file() else "edited.png"
        src, dst, plan = (path_in(args.work,name) for name in (source,args.output,args.spec))
        m.demand(dst.suffix.lower() == ".png" and src.resolve() != dst.resolve(), "Write a separate PNG")
        spec = m.load(plan)
        rules_file = path_in(args.work, "font_rules.json")
        rules = m.load(rules_file) if rules_file.is_file() else spec.get("font_rules", {})
        if args.clean:
            if "font_index" in spec:
                rules = dict(rules, font_index=spec["font_index"])
            original = path_in(args.work, args.original or "original.png")
            options = (load_png(src), spec.get("marks", [spec]), args.work, rules)
            if args.original or original.is_file():
                result, placements, lock = locked_plate(original, *options)
            else:
                result, placements = clean_plate(*options)
                lock = {}
        else:
            require_audit(args.work, src)
            result = touchup(load_png(src), spec, args.work, rules)
        m.save(dst, png(result))
        if args.clean:
            m.save(path_in(args.work, "typesetting.json"), dict(status="completed", digest=m.stamp(dst),
                                                               source=m.stamp(src), placements=placements, **lock))
        print(dst)
        return 0
    except (OSError, TypeError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
