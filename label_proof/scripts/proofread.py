import sys; sys.dont_write_bytecode = True
from guard import protect, check_fields, allowed_files
from release import replay, table
import io
import shutil
import subprocess
import time
import hashlib
from pathlib import Path
import pil_touchup as touch
import observations
import csv
try:
    from PIL import Image, ImageDraw, ImageChops, ImageFilter
except ImportError:
    Image = None
import argparse
import math
import re
import struct
import zlib
from xml.etree.ElementTree import ParseError

try:
    import measure as m
except ImportError:
    sys.exit("Keep measure.py beside proofread.py")


def png_rows(path, canvas):
    """Read lossless scanlines so a repair can be checked without an imaging library."""
    raw = path.read_bytes()
    m.demand(raw[:8] == b"\x89PNG\r\n\x1a\n", "Bad PNG signature")
    cursor, packed, header = 8, bytearray(), None
    while True:
        length, kind = struct.unpack_from(">I4s", raw, cursor)
        cursor += 8
        body = raw[cursor:cursor + length]
        cursor += length
        crc, = struct.unpack_from(">I", raw, cursor)
        cursor += 4
        m.demand(zlib.crc32(kind + body) == crc, "Damaged PNG chunk")
        if kind == b"IHDR":
            m.demand(header is None and cursor == 33, "Misplaced PNG header")
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            packed.extend(body)
        elif kind == b"IEND":
            m.demand(header and not body and cursor == len(raw), "Bad PNG trailer")
            break
        else:
            m.demand(kind[:1].islower() and kind not in (b"acTL", b"tRNS"),
                     "Use a static grayscale, RGB or alpha PNG")
    w, h, depth, mode, comp, filt, interlace = header
    stride = {0: 1, 2: 3, 4: 2, 6: 4}.get(mode)
    m.demand([w, h] == canvas and 0 < w * h <= 50000000, "Unexpected canvas size")
    m.demand(stride and depth == 8 and not (comp or filt or interlace), "Use noninterlaced 8-bit PNG")
    size = w * stride
    expected = (size + 1) * h
    stream = zlib.decompressobj()
    data = stream.decompress(packed, expected + 1)
    m.demand(len(data) == expected and stream.eof and not stream.unused_data, "Bad PNG image stream")
    prior = bytes(size)
    rows = []
    for start in range(0, expected, size + 1):
        code = data[start]
        m.demand(code <= 4, "Unknown PNG filter")
        row = bytearray(data[start+1:start+1+size])
        if code:
            for j in range(size):
                a = row[j-stride] if j >= stride else 0
                b = prior[j]
                c = prior[j-stride] if j >= stride else 0
                if code == 4:
                    d = a + b - c
                    pred = min((a, b, c), key=lambda v: abs(d - v))
                else:
                    pred = (a, b, (a+b)//2)[code-1]
                row[j] = (row[j] + pred) & 255
        prior = bytes(row)
        rows.append(prior)
    first = rows[0][:stride] * w
    m.demand(any(r != first for r in rows), "Blank PNG")
    if mode in (4, 6):
        m.demand(any(any(r[stride-1::stride]) for r in rows), "Invisible PNG")
    return stride, rows


def pixels(path, canvas, *, resize=False, notes=None, metrics=None):
    """Decode to a common white-backed RGB plane before comparing visible pixels."""
    if metrics is not None:
        metrics["aspect_drift"] = 0.0
    if Image is None:
        step, rows = png_rows(path, canvas)
        if step == 3:
            return step, rows
        def rgb(row):
            out = bytearray()
            for i in range(0, len(row), step):
                alpha = row[i+step-1] if step in (2, 4) else 255
                channels = row[i:i+3] if step == 4 else [row[i]]*3
                out.extend(255-((255-v)*alpha+127)//255 for v in channels)
            return bytes(out)
        return 3, list(map(rgb, rows))
    w, h = canvas
    with Image.open(path, formats=["PNG", "JPEG"]) as source:
        width, height = source.size
        m.demand(width*height <= 50000000 and not getattr(source, "is_animated", False),
                 "Use a static figure up to 50 megapixels")
        if source.format == "PNG":
            with path.open("rb") as file:
                file.seek(-12, 2)
                m.demand(file.read() == b"\0\0\0\0IEND\xaeB\x60\x82", "Bad PNG trailer")
            with Image.open(path) as check:
                check.verify()
        if (width, height) != (w, h):
            if metrics is not None:
                metrics["aspect_drift"] = abs(width*h-height*w)/(height*w)
            m.demand(resize and 20*abs(width*h-height*w) <= height*w, "Unexpected canvas size or aspect ratio")
            if notes is not None:
                notes.append(f"Aligned {width}x{height} to {w}x{h} by bilinear resize for comparison only.")
        rgba = source.convert("RGBA")
        rgb = Image.new("RGB", source.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
    if rgb.size != (w, h):
        rgb = rgb.resize((w, h), Image.Resampling.BILINEAR)
    m.demand(any(lo != hi for lo, hi in rgb.getextrema()), "Blank or invisible figure")
    raw = rgb.tobytes()
    return 3, [raw[j:j+3*w] for j in range(0, len(raw), 3*w)]


def local_only(spec, canvas, previous, current):
    w, h = canvas
    x, y, dx, dy = spec["window"]
    m.demand(all(type(v) is int for v in (x, y, dx, dy)) and x >= 0 and y >= 0
             and dx > 0 and dy > 0 and x+dx <= w and y+dy <= h and dx*dy*10 <= w*h,
             "Choose one small, bounded repair area")
    step, before = previous
    m.demand(step == current[0] and before != current[1], "Need a real repair in the same pixel format")
    for line, (old, new) in enumerate(zip(before, current[1])):
        if old == new:
            continue
        m.demand(y <= line < y+dy and old[:x*step] == new[:x*step]
                 and old[(x+dx)*step:] == new[(x+dx)*step:], "Repair affected other pixels")


def outside(y, width, boxes):
    """Yield the complement of the union of the marked intervals on this row."""
    cursor = 0
    for left, right in sorted((x, x+w) for x, top, w, h in boxes if top <= y < top+h):
        if cursor < left:
            yield cursor, left
        cursor = max(cursor, right)
    if cursor < width:
        yield cursor, width


def compare_outside(before, after, boxes):
    stride, original = before
    m.demand(stride == after[0], "Keep the source pixel format for local verification")
    for y, (old, new) in enumerate(zip(original, after[1])):
        if old == new:
            continue
        for start, end in outside(y, len(old)//stride, boxes):
            span = slice(start*stride, end*stride)
            m.demand(old[span] == new[span], "Non-target pixel drift")


def color_profile(histograms):
    """Split each intensity between adjacent bins so small shifts across a bin edge stay small."""
    profile = []
    for counts in histograms:
        bins = [0] * 5
        for value, count in enumerate(counts):
            index, offset = divmod(value, 64)
            bins[index] += count * (64-offset)
            bins[index+1] += count * offset
        profile.extend(bins)
    return profile


def block_correlation(blocks):
    """Pearson correlation of mean luminances, omitting fully masked blocks."""
    pairs = [(a/(1000*n), b/(1000*n)) for n, a, b in blocks if n]
    x, y = zip(*pairs)
    if max(x)-min(x) <= 4 and max(y)-min(y) <= 4:
        # A new blank field replacing solid ink is a structural loss even when both variances vanish.
        return float(abs(sum(x)-sum(y)) <= 32*len(x))
    if min(x) == max(x) or min(y) == max(y):
        # Pearson is undefined on a flat field. A uniform offset has no structure.
        return float(max(x)-min(x) <= 32 and max(y)-min(y) <= 32)
    mx, my = sum(x)/len(x), sum(y)/len(y)
    vx = sum((a-mx)**2 for a in x)
    vy = sum((b-my)**2 for b in y)
    return sum((a-mx)*(b-my) for a, b in pairs) / math.sqrt(vx*vy)


TARGETS = {"glossary_translate": (0.78, 0.85), "long_title_and_delete": (0.84, 0.90),
           "targeted_typo": (0.88, 0.92), "formula_fix": (0.88, 0.92)}


def grid_scores(before, after, boxes, metrics=None):
    """Low-pass structural scores, foreground color distribution and exterior change fraction."""
    stride, rows = before
    w, h = len(rows[0])//stride, len(rows)
    if Image is None:
        # Sample an approximate Gaussian neighborhood for ordinary PNGs without Pillow.
        def sample(padding):
            pairs, colors = [], [[], []]
            def masked(x, y):
                return any(a-padding <= x < a+dw+padding and b-padding <= y < b+dh+padding
                           for a, b, dw, dh in boxes)
            for j in range(64):
                y = (2*j+1)*h//128
                for i in range(64):
                    x = (2*i+1)*w//128
                    if masked(x, y):
                        continue
                    samples = []
                    for n, lines in enumerate((rows, after[1])):
                        colors[n].append(lines[y][3*x:3*x+3])
                        sums = [0,0,0]
                        for dx, a in ((-1,1),(0,2),(1,1)):
                            for dy, b in ((-1,1),(0,2),(1,1)):
                                xx, yy = max(0,min(w-1,x+dx)), max(0,min(h-1,y+dy))
                                rgb = [255]*3 if masked(xx,yy) else lines[yy][3*xx:3*xx+3]
                                for c, value in enumerate(rgb):
                                    sums[c] += value*a*b
                        samples.append(tuple(round(v/16) for v in sums))
                    pairs.append(samples)
            return pairs, colors
        pairs, raw = sample(20)
        if not pairs:
            pairs, raw = sample(0)
        if not pairs:
            return grid_scores(before, after, [], metrics)
        diffs = [max(abs(a-b) for a,b in zip(u,v)) for u,v in zip(*raw)]
        changed, ratio = any(diffs), sum(v > 32 for v in diffs)/len(diffs)
        def profile(points):
            histogram = [[0]*256 for _ in range(3)]
            for rgb in points:
                if min(rgb) < 245:
                    for c, v in enumerate(rgb):
                        histogram[c][v] += 1
            return color_profile(histogram)
        u, v = map(profile, raw)
    else:
        def frame(data):
            step, lines = data
            image = Image.frombytes(("L", "LA", "RGB", "RGBA")[step-1], (w, h), b"".join(lines))
            if step in (2, 4):
                paper = Image.new("RGB", (w, h), "white")
                paper.paste(image, mask=image.getchannel("A"))
                return paper
            return image.convert("RGB")
        source, edited = frame(before), frame(after)
        for pad in (20, 0):
            mask = Image.new("L", (w, h), 255)
            draw = ImageDraw.Draw(mask)
            for x, y, dx, dy in boxes:
                draw.rectangle((x-pad, y-pad, x+dx-1+pad, y+dy-1+pad), fill=0)
            if mask.getbbox():
                break
        if not mask.getbbox():
            mask.paste(255, (0, 0, w, h))
        red, green, blue = ImageChops.difference(source, edited).split()
        diff = ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram(mask)
        changed = sum(diff[1:]) > 0
        ratio = sum(diff[33:])/sum(diff)
        def profile(image):
            r, g, b = image.split()
            lowest = ImageChops.darker(ImageChops.darker(r, g), b)
            ink = ImageChops.multiply(mask, lowest.point(lambda x: 255 if x < 245 else 0))
            return color_profile([band.histogram(ink) for band in (r,g,b)])
        u, v = profile(source), profile(edited)
        def grid(image):
            # Whiten excluded text before filtering so it cannot bleed into the review area.
            image.paste("white", (0,0,w,h), ImageChops.invert(mask))
            soft = image.filter(ImageFilter.GaussianBlur(radius=0.8))
            return soft.resize((64,64), Image.Resampling.BOX).tobytes()
        a, b = grid(source), grid(edited)
        region = mask.resize((64,64), Image.Resampling.BOX).tobytes()
        pairs = [(a[3*i:3*i+3], b[3*i:3*i+3]) for i, active in enumerate(region) if active]
        if not pairs:
            return grid_scores(before, after, [], metrics)
    def luminance(rgb):
        return 299*rgb[0] + 587*rgb[1] + 114*rgb[2]
    corr = block_correlation([(1, luminance(a), luminance(b)) for a, b in pairs])
    norm = math.sqrt(sum(i*i for i in u)*sum(j*j for j in v))
    cosine = sum(i*j for i,j in zip(u,v))/norm if norm else float(u == v)
    if metrics is not None:
        metrics.update(changed_ratio=ratio, grid_corr=corr, color_cos=cosine)
    return corr, cosine, changed


def model_fidelity(before, after, boxes, metrics=None, scenario="targeted_typo"):
    corr, cosine, changed = grid_scores(before, after, boxes, metrics)
    target_corr, target_color = TARGETS[scenario]
    if metrics is not None:
        metrics.update(scenario=scenario, grid_corr_target=target_corr, color_cos_target=target_color,
                       catastrophic_corr=0.65)
    summary = f"grid_corr={corr:.5f}, color_cos={cosine:.5f}"
    m.demand(corr >= 0.65, "Non-target structure failed verification: " + summary)
    if corr < target_corr or cosine < target_color:
        return (f"Review {scenario} drift against advisory targets {target_corr:.2f} and "
                f"{target_color:.2f}: "+summary)
    if changed:
        return "Whole-image pixel drift within tolerance: " + summary


def magnify(image, box):
    """Produce a lossless nearest-neighbour 3x PNG. Never composite it onto the delivered figure."""
    stride, rows = image
    x, y, width, height = box
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name+data))
    header = struct.pack(">IIBBBBB", 3*width, 3*height, 8, (0, 4, 2, 6)[stride-1], 0, 0, 0)
    stream = zlib.compressobj(3)
    chunks = bytearray()
    for row in rows[y:y+height]:
        expanded = bytearray(1+width*3*stride)
        for channel in range(stride):
            values = row[x*stride+channel:(x+width)*stride:stride]
            for copy in range(3):
                expanded[1+copy*stride+channel::3*stride] = values
        chunks.extend(stream.compress(expanded*3))
    chunks.extend(stream.flush())
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", bytes(chunks)) + chunk(b"IEND", b""))


def zoom(args, proof, final, digest, write, directory="review-3x"):
    folder = args.w / directory
    folder.mkdir(exist_ok=True)
    full = (0, 0, *proof["canvas"])
    files, index = {}, {}
    reference = None
    if proof["route"] != "V":
        reference = pixels(args.i/proof["art"], proof["canvas"])
    for tag, entry in proof["breaks"].items():
        box = tuple(entry.get("box", full))
        if box not in files:
            path = folder / ("view-%03d.png" % (1+len(files)))
            expected = magnify(final, box)
            if write:
                m.save(path, expected)
            m.demand(path.read_bytes() == expected, "Zoom pixels differ from delivered image")
            files[box] = dict(file=path.name, sha256=m.stamp(path), box=list(box))
            if reference is not None:
                prior = folder / ("source-%03d.png" % len(files))
                expected = magnify(reference, box)
                if write:
                    m.save(prior, expected)
                m.demand(prior.read_bytes() == expected, "Source crop was changed")
                files[box].update(source=prior.name, source_sha256=m.stamp(prior))
            else:
                prior = folder / ("source-%03d.svg" % len(files))
                root = m.ET.parse(args.i/proof["art"]).getroot()
                x, y, w, h = box
                vx, vy, vw, vh = map(float, root.get("viewBox", "0 0 %s %s" % tuple(proof["canvas"])).split())
                sx, sy = vw/proof["canvas"][0], vh/proof["canvas"][1]
                root.set("viewBox", f"{vx+x*sx} {vy+y*sy} {w*sx} {h*sy}")
                root.set("width", str(w*3))
                root.set("height", str(h*3))
                expected = m.ET.tostring(root, encoding="utf-8")
                if write:
                    m.save(prior, expected)
                m.demand(prior.read_bytes() == expected, "Vector source crop was changed")
                files[box].update(source=prior.name, source_sha256=m.stamp(prior))
        index[tag] = files[box]
    manifest = dict(figure=digest, scale=3, views=index)
    log = folder / "index.json"
    if write:
        m.save(log, manifest)
    m.demand(m.load(log) == manifest, "Review sheet is stale")
    return m.stamp(log)


SUMMARY_FIELDS = {"case_id", "scenario", "target_language", "all_verified", "visual_verified",
                  "total_labels", "verified_count", "pixel_audit", "labels", "checks", "verification_scope",
                  "not_in_figure"}


def readings(record, proof, digest):
    m.demand(set(record) - SUMMARY_FIELDS - {"zoom_digest", "warnings", "native_edit"} ==
             {"digest", "edition", "canvas_review", "readings"},
             "Supply a canvas review and individual readings only")
    notes = record.get("warnings", [])
    m.demand(isinstance(notes, list) and all(isinstance(s, str) and s.strip() for s in notes),
             "Use individual text notes for cosmetic warnings")
    m.demand(record["digest"] == digest and record["edition"] == proof["edition"],
             "Image or edition differs from the review")
    m.demand(record["canvas_review"] in ("vlm", "human", "ocr"), "Missing visual review")
    missing = set(proof["breaks"])
    discrepancies = []
    m.demand(isinstance(record["readings"], list), "Expected readings array")
    for row in record["readings"]:
        tag = row["tag"]
        m.demand(tag in missing, "Unplanned or repeated reading")
        missing.remove(tag)
        m.demand(row.get("via") in ("ocr", "vlm", "human"), "Missing verification method")
        lines = proof["breaks"][tag]["lines"]
        if record["canvas_review"] == "ocr":
            m.demand(row["via"] == "ocr" and lines, "OCR alone cannot certify a deletion")
        if not lines:
            m.demand(set(row) == {"tag", "via", "erased"} and type(row["erased"]) is bool,
                     "Unconfirmed erasure for " + tag)
            matched = row["erased"]
        else:
            m.demand(set(row) == {"tag", "via", "observed_text"} and isinstance(row["observed_text"], str),
                     "Missing or contradictory transcription for " + tag)
            seen = row["observed_text"].splitlines()
            matched = list(map(m.canonical, seen)) == list(map(m.canonical, lines))
        if not matched:
            m.demand(row["via"] == "vlm" and proof.get("route") == "G",
                     "Spelling, conditions or line breaks differ for " + tag)
            discrepancies.append(tag)
    m.demand(not missing, "Incomplete label coverage")
    return discrepancies


def enrich(record, case, proof, spec, metrics, notes, discrepancies, text_only):
    """Keep the exact observations. Derive each verdict without trusting a supplied count."""
    reviewed = record.get("native_edit", {}).get("attested_sha256", record["digest"])
    candidate_only = reviewed != record["digest"]
    if candidate_only:
        notes.append("CANDIDATE_ONLY_REVIEW: Inspect the restored PNG before claiming final visual verification.")
    seen = {row["tag"]:row for row in record["readings"]}
    checks = []
    for mark in spec["marks"]:
        tag = mark["tag"]
        row = seen.get(tag, {})
        expected = "\n".join(proof["breaks"][tag]["lines"]) or None
        problem = discrepancies.get(tag) if isinstance(discrepancies, dict) else (
            "VLM_READBACK_DISCREPANCY" if tag in discrepancies else None)
        if candidate_only:
            problem = "CANDIDATE_ONLY_REVIEW"
        verified = not problem
        observed = row.get("observed_text")
        # In scoped review actual_text refers to the checked text layer, never an OCR transcription.
        actual = (expected or "") if text_only else ("" if row.get("erased") else observed)
        check = dict(tag=tag, original=mark["was"], expected=expected, actual_text=actual,
                     observed_text=observed, erased=row.get("erased"),
                     actual_text_source="validated_plan" if text_only else row.get("via", "unobserved"),
                     via="text_only" if text_only else row.get("via", "unobserved"), verified=verified,
                     status="passed" if verified else "review",
                     issue=problem)
        if "panel" in proof["breaks"][tag]:
            check["panel"] = proof["breaks"][tag]["panel"]
        checks.append(check)
    count = sum(row["verified"] for row in checks)
    visual = (record["canvas_review"] in ("human", "vlm") and count == len(checks)
              and all(c["via"] in ("vlm", "human", "ocr") for c in checks))
    summary = dict(case_id=case["case_id"], scenario=proof["scenario"], target_language=proof["edition"],
                   verification_scope="semantic_and_pixel" if text_only else record["canvas_review"],
                   all_verified=count == len(checks), visual_verified=visual,
                   not_in_figure=proof.get("not_in_figure", []),
                   total_labels=len(checks), verified_count=count, pixel_audit=metrics, labels=checks, checks=checks)
    for key in SUMMARY_FIELDS & record.keys():
        m.demand(record[key] == summary[key], "Review record differs from the audited evidence: "+key)
    return dict(record, **summary, warnings=list(dict.fromkeys(notes)))


def bound(value, known):
    if isinstance(value, dict):
        return bool(value) and all(bound(v, known) for v in value.values())
    if isinstance(value, list):
        return all(bound(v, known) for v in value)
    if isinstance(value, str):
        if re.search(r"\.(?:png|jpe?g|svg|pdf|json|md|txt|csv|py)$", value.strip(), re.I):
            return value.removeprefix("/app/output/") in known
        return bool(value.strip())
    return value is not None


EXTRAS = {"report.md", "audit.csv", "reproduce.py"}


def release_paths(case, spec):
    figure, labels = m.file_names(case)
    permitted = allowed_files(case)
    rules = m._contract(case)
    if permitted is None and (not rules or len(m.native_bindings(case)) == 2):
        permitted = {figure, labels, "result.json"}
        permitted.update(m.restrict(case)[1] & EXTRAS)
        for value in spec.get("bind", {}).values():
            if isinstance(value, str) and value.removeprefix("/app/output/") in EXTRAS:
                permitted.add(value.removeprefix("/app/output/"))
    return figure, labels, permitted


def publish(args, case, spec, proof, review, metrics, notes, visual):
    observed = {row["tag"]:row for row in review["readings"]}
    header = ["Tag", "Original", "Planned", "Observed", "Method"]
    rows = []
    for mark in spec["marks"]:
        tag = mark["tag"]
        record = observed.get(tag, {})
        observed_text = record.get("observed_text", "(erased)" if record.get("erased") else "Unverified")
        rows.append([tag, mark["was"], "\n".join(proof["breaks"][tag]["lines"]) or "(erase)",
                     observed_text, record.get("via", "Text plan only")])
    status = ("Full canvas checked by " + review["canvas_review"] + ". Crops inspected at 3×."
              if visual else "Full-canvas visual verification is incomplete. Review the individual readings.")
    report = ("# Scientific label review\n\n"
              f"Edition {proof['edition']}. Route {proof['route']}. {status}\n\n" + table(header, rows))
    if review["canvas_review"] == "ocr":
        report = report.replace(status, "The 3× crops matched OCR. No independent full-canvas review was recorded.")
    if review.get("native_edit", {}).get("attested_sha256", review["digest"]) != review["digest"]:
        report = report.replace(status, "Readings describe the candidate. The restored canvas awaits visual review.")
    if "grid_corr" in metrics:
        report += "\n## Exterior comparison\n\n" + table(
            ["64×64 metric", "Observed", "Advisory target"],
            [(key, f"{metrics[key]:.5f}", threshold) for key, threshold in (("grid_corr", metrics["grid_corr_target"]),
                                                                              ("color_cos", metrics["color_cos_target"]))])
        report += f"\nExterior pixels with a channel change above 32: {metrics['changed_ratio']:.3%}.\n"
    if notes:
        report += "\n## Warnings\n\n" + "".join("- " + note + "\n" for note in notes)
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerows([header, *rows])
    figure, labels, permitted = release_paths(case, spec)
    folder = args.w/"evidence"
    folder.mkdir(exist_ok=True)
    def target(name):
        return args.o/name if permitted is None or name in permitted else folder/name
    for name, data in (("report.md", report.encode()), ("audit.csv", stream.getvalue().encode()),
                       ("reproduce.py", replay(m.load(args.w/"lettering.json"), "lettering.json", proof["inputs"]))):
        m.save(target(name), data)
    for name in (figure, labels, *EXTRAS):
        if permitted is not None and name not in permitted and (args.o/name).is_file():
            (folder/name).parent.mkdir(exist_ok=True, parents=True)
            (args.o/name).replace(folder/name)


def evidence_path(args, name):
    path = args.o/name
    return path if path.is_file() else args.w/"evidence"/name


def figure_input(args, case, native=None):
    figure, _ = m.file_names(case)
    if native:
        if native == "/app/output/"+figure:
            return args.o/figure
        if native == "@default":
            for name in ("candidate.png", "edited.png", figure):
                if (args.w/name).is_file():
                    return touch.path_in(args.w, name)
        else:
            path = Path(native)
            if path.is_absolute() and path.resolve() == (args.o/figure).resolve():
                return args.o/figure
            return touch.path_in(args.w, native)
    return evidence_path(args, figure)


def inspect_pixels(args, proof, final, notes, metrics, views=False):
    source = pixels(args.i/proof["art"], proof["canvas"])
    boxes = [entry["box"] for entry in proof["breaks"].values() if "box" in entry]
    if views:
        metrics.update(touch.review_views(args.w, source, final, proof))
    if "edge_clip_2px" not in metrics:
        width, height = proof["canvas"]
        changed = []
        for side, indexes in (("top", range(min(2, height))), ("bottom", range(max(0,height-2),height))):
            if any(a-b > 32 for i in indexes for a,b in zip(source[1][i], final[1][i])):
                changed.append(side)
        for side, col in (("left", slice(0,6)), ("right", slice(-6,None))):
            if any(a-b > 32 for x,y in zip(source[1],final[1]) for a,b in zip(x[col],y[col])):
                changed.append(side)
        metrics["edge_clip_2px"] = changed
    if metrics["edge_clip_2px"]:
        notes.append("Inspect possible clipping within 2 px of the " + ", ".join(metrics["edge_clip_2px"]) + " edge.")
    if source == final:
        notes.append("Source pixels are unchanged. Inspect each intended correction.")
    if proof["route"] == "G":
        advisory = model_fidelity(source, final, boxes, metrics, proof["scenario"])
        if advisory:
            notes.append(advisory)
    if not boxes:
        notes.append("Compared the full canvas because no mark boxes were supplied.")
    return source


def component_boxes(mask):
    """Yield half-open bounds of 8-connected runs. Retain only components touching the last row."""
    width, height = mask.size
    data = mask.tobytes()
    previous, boxes = [], {}
    for y in range(height):
        parent = {}

        def root(key):
            while key in parent:
                if parent[key] in parent:
                    parent[key] = parent[parent[key]]
                key = parent[key]
            return key

        current, cursor = [], 0
        for match in re.finditer(b"\xff+", data[y*width:(y+1)*width]):
            left, right = match.span()
            # Equality at either end is a diagonal contact across two adjacent rows.
            while cursor < len(previous) and previous[cursor][1] < left:
                cursor += 1
            j = cursor
            key = y*width + left
            x0, top, x1 = left, y, right
            while j < len(previous) and previous[j][0] <= right:
                other = root(previous[j][2])
                if other != key:
                    a, b, c, _ = boxes.pop(other)
                    x0, top, x1 = min(x0, a), min(top, b), max(x1, c)
                    parent[other] = key
                j += 1
            boxes[key] = (x0, top, x1, y+1)
            current.append((left, right, key))
        previous = [(a, b, root(key)) for a, b, key in current]
        live = {key for _, _, key in previous}
        for key in boxes.keys() - live:
            yield boxes.pop(key)
    yield from boxes.values()


def peak_difference(before, after):
    red, green, blue = ImageChops.difference(before, after).split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def change_budget(before, after, scenario):
    """Count changed pixels on the whole canvas, including any known label boxes."""
    strong = peak_difference(before, after).point(lambda v: 255 if v > 12 else 0)
    changed = strong.histogram()[255]
    area = before.width * before.height
    facts = dict(changed_pixels=changed, canvas_pixels=area, changed_ratio_12=changed/area, threshold=12)
    if scenario == "glossary_translate" or 100*changed > 45*area:
        reason = "full_translation" if scenario == "glossary_translate" else "large_change"
        return None, dict(facts, mode=reason)
    return strong, dict(facts, mode="local")


def registration(before, after, boxes=()):
    """Return the shift to apply to the edit. All 81 trials share one overlap and inlier set."""
    w, h = before.size
    rx, ry = min(4, (w-1)//2), min(4, (h-1)//2)
    # Nearest-neighbor sampling with an integer crop offset preserves single-pixel shifts.
    scale = max(1, math.sqrt(w*h/180000))
    size = max(1, round((w-2*rx)/scale)), max(1, round((h-2*ry)/scale))

    def sample(frame, dx=0, dy=0):
        return frame.resize(size, Image.Resampling.NEAREST, box=(rx-dx, ry-dy, w-rx-dx, h-ry-dy))

    ref = sample(before)
    support = Image.new("L", before.size, 255)
    draw = ImageDraw.Draw(support)
    for x, y, width, height in boxes:
        draw.rectangle((x-rx, y-ry, x+width+rx-1, y+height+ry-1), fill=0)
    support = sample(support)
    if not support.getbbox():
        support.paste(255, (0, 0, *size))
    shifts = [(x, y) for x in range(-rx, rx+1) for y in range(-ry, ry+1)]

    def search(mask, ceiling):
        weights = [min(v, ceiling) for v in range(256)] * 3
        def error(shift):
            diff = ImageChops.difference(ref, sample(after, *shift))
            return sum(n*v for n, v in zip(diff.histogram(mask), weights))
        scores = {shift: error(shift) for shift in shifts}
        best = min(shifts, key=lambda s: (scores[s], abs(s[0])+abs(s[1])))
        return best, scores

    # Bound the influence of replacement ink, then freeze unchanged correspondences.
    coarse, _ = search(support, 48)
    stable = peak_difference(ref, sample(after, *coarse)).point(lambda v: 255 if v <= 12 else 0)
    stable = ImageChops.multiply(stable, support)
    if not stable.getbbox():
        stable = support
    best, scores = search(stable, 255)
    count = 3*stable.histogram()[255]
    return dict(shift_px=list(best), unchanged_mae_before=scores[0, 0]/count,
                unchanged_mae_after=scores[best]/count)


def shifted(base, edit, dx, dy):
    """Do not wrap a discarded edge around to the opposite side of the plot."""
    if not dx and not dy:
        return edit
    result = base.copy()
    result.paste(edit, (dx, dy))
    return result


def restoration_mask(before, after, scenario, *, patches=None):
    strong, facts = change_budget(before, after, scenario)
    if strong is None:
        return None, facts
    pad, radius = 10, 3
    regions = Image.new("L", before.size)
    cores = Image.new("L", before.size)
    draw, inner = ImageDraw.Draw(regions), ImageDraw.Draw(cores)
    count = 0
    for left, top, right, bottom in component_boxes(strong):
        draw.rectangle((left-pad, top-pad, right+pad-1, bottom+pad-1), fill=255)
        inset = pad - 2*radius
        inner.rectangle((left-inset, top-inset, right+inset-1, bottom+inset-1), fill=255)
        count += 1
    if patches is not None:
        patches.extend(component_boxes(regions))
    # Roll off inside the padding so clipping the Gaussian tail cannot leave a half-opacity edge.
    soft = cores.filter(ImageFilter.GaussianBlur(radius))
    mask = ImageChops.lighter(strong, ImageChops.multiply(soft, regions))
    return mask, dict(facts, clusters=count, padding_px=pad, feather_px=radius)


def match_rings(before, after, edit, patches):
    """Match local paper color using paired RGB differences on a 3 px perimeter."""
    def median(histogram):
        half = sum(histogram)//2
        for value, n in enumerate(histogram):
            half -= n
            if half < 0:
                return value

    result, corrected = edit.copy(), 0
    for box in patches:
        ref, tile = before.crop(box), after.crop(box)
        ring = Image.new("L", tile.size, 255)
        if min(tile.size) > 6:
            ring.paste(0, (3, 3, tile.width-3, tile.height-3))
        weak = peak_difference(ref, tile).point(lambda v: 255 if v <= 12 else 0)
        ring = ImageChops.multiply(ring, weak)
        if not ring.getbbox():
            continue
        diff = ImageChops.subtract(ref, tile, offset=128)
        offsets = [median(band.histogram(ring))-128 for band in diff.split()]
        if not any(offsets):
            continue
        paper = tuple(median(band.histogram(ring)) for band in tile.split())
        # Taper paper correction toward new, high-contrast ink. Preserve glyph interiors and alpha.
        distance = peak_difference(tile, Image.new("RGB", tile.size, paper))
        weight = ImageChops.lighter(weak, distance.point(lambda v: max(0, min(255, 4*(96-v)))))
        if edit.mode == "RGBA":
            offsets.append(0)
        lut = [max(0, min(255, v+d)) for d in offsets for v in range(256)]
        result.paste(edit.crop(box).point(lut), box, weight)
        corrected += 1
    return result, corrected


def _scope_forbids_composite(folder):
    scope_file = folder / "capability_scope.json"
    if not scope_file.is_file():
        return False
    try:
        scope = m.load(scope_file)
    except (OSError, ValueError):
        return False
    if not isinstance(scope, dict):
        return False
    for flag in ("allow_composite", "allow_local_composite", "composite_allowed", "allow_patch_composite"):
        if scope.get(flag) is False:
            return True
    if scope.get("model_only") is True or scope.get("model_only_edit") is True:
        return True
    for key in ("forbidden_operations", "disallowed_operations", "prohibited_operations"):
        vals = scope.get(key)
        if isinstance(vals, list) and any(
                isinstance(v, str) and v.strip().lower() in ("composite", "local_composite", "pixel_composite", "patch_composite")
                for v in vals):
            return True
    return False


def native_candidate(args, proof, image, source, candidate, digest):
    """Build a content-addressed review copy without writing to either source."""
    m.demand(Image is not None, "Install Pillow for native image restoration")
    hashes = dict(source_sha256=proof["inputs"][proof["art"]], candidate_sha256=digest)
    if getattr(args, "clean", None):
        placed = m.load(args.w/"typesetting.json")
        return image, dict(hashes, mode="clean", delivery_sha256=digest,
                           outside_changed_pixels=placed["outside_changed_pixels"],
                           authorized_pixels=placed["authorized_pixels"])
    size = tuple(proof["canvas"])
    def frame(data):
        return Image.frombytes("RGB", size, b"".join(data[1]))
    before, after = frame(source), frame(candidate)
    scenario = proof["scenario"]
    info = change_budget(before, after, scenario)[1]
    if info["mode"] == "local" and _scope_forbids_composite(args.i):
        info["mode"] = "scope_forbids_composite"
    mask, patches = None, []
    if info["mode"] == "local":
        boxes = [entry["box"] for entry in proof["breaks"].values() if "box" in entry]
        alignment = registration(before, after, boxes)
        after = shifted(before, after, *alignment["shift_px"])
        mask, aligned = restoration_mask(before, after, scenario, patches=patches)
        info = dict(aligned, raw_changed_ratio_12=info["changed_ratio_12"])
        if mask is not None:
            info.update(alignment)
    info.update(hashes)
    path = image
    raw = touch.load_png(image)
    resized = raw.size != size
    edited = raw.resize(size, Image.Resampling.BILINEAR) if resized else raw
    delivered = edited
    if mask is not None:
        # Compare visible RGB, but paste the actual pixels so transparency survives.
        with Image.open(args.i/proof["art"]) as original:
            alpha = "A" in original.getbands() or "transparency" in original.info or edited.mode == "RGBA"
            mode = "RGBA" if alpha else "RGB"
            base = original.convert(mode)
        edited = shifted(base, edited.convert(mode), *info["shift_px"])
        edited, info["tone_patches"] = match_rings(before, after, edited, patches)
        delivered = Image.composite(edited, base, mask)
        erased = []
        for tag, entry in proof["breaks"].items():
            if not entry["lines"] and "box" in entry:
                if touch.smooth_erasure(delivered, touch.box_edges(entry["box"], size)):
                    erased.append(tag)
        if erased:
            info["smoothed_deletions"] = erased
    if delivered is not raw and (resized or delivered.mode != raw.mode or delivered.tobytes() != raw.tobytes()):
        data = touch.png(delivered)
        folder = args.w/"native-review"
        folder.mkdir(exist_ok=True)
        path = folder/(hashlib.sha256(data).hexdigest()+".png")
        if path != image:
            m.save(path, data)
    info["delivery_sha256"] = m.stamp(path)
    m.demand(m.stamp(image) == digest, "Candidate changed during restoration")
    return path, info


def audit(args, case, text_only=False):
    proof, spec, svg = m.prepare(args, *m.inventory(args.i, case))
    figure, labels, permitted = release_paths(case, spec)
    names = EXTRAS | {figure, labels, "result.json"}
    m.demand(all(not f.is_symlink() and (f.is_dir() or f.relative_to(args.o).as_posix() in names)
                 for f in args.o.rglob("*")), "Unexpected delivery contents")
    m.demand(m.load(args.w/"proof.json") == proof, "Inputs or lettering changed after planning")
    if svg is not None:
        m.demand((args.w/"edited.svg").read_bytes() == svg, "SVG diverged from the plan")
        if figure.lower().endswith(".svg"):
            m.demand(evidence_path(args, figure).read_bytes() == svg, "Delivered SVG differs from the plan")
            expected = vector_record(case, proof, spec, svg)
            m.demand(m.load(evidence_path(args, labels)) == expected, "SVG check differs from its text nodes")
            return finish(args, case, spec, proof, expected, names, permitted)
    else:
        m.demand(figure.lower().endswith(".png"), "An editable SVG requires a vector source")
    image = evidence_path(args, figure)
    digest = m.stamp(image)
    review = m.load(evidence_path(args, labels))
    text_only = text_only or review.get("canvas_review") == "text_only"
    native = review.get("native_edit")
    if native is not None:
        m.demand(isinstance(native, dict) and proof["route"] == "G" and native.get("delivery_sha256") == digest
                 and native.get("source_sha256") == proof["inputs"][proof["art"]]
                 and re.fullmatch("[0-9a-f]{64}", native.get("candidate_sha256", ""))
                 and (native.get("attested_sha256") is None if text_only else
                      native.get("attested_sha256") in (digest, native["candidate_sha256"])),
                 "Native review does not match the source, candidate or delivery")
    if native and "typesetting" in native:
        placed = native["typesetting"]
        m.demand([row["tag"] for row in placed] == list(proof["breaks"]), "Missing typeset labels")
        for row in placed:
            target = proof["breaks"][row["tag"]]
            m.demand(row["text"] == "\n".join(target["lines"]) and row["status"] == "passed" and
                     ("box" not in target or tuple(row["box"]) == touch.box_edges(target["box"], proof["canvas"])),
                     "Typeset placement differs from the approved label")
    discrepancies = {}
    if text_only:
        if not proof["allow_text_only"]:
            discrepancies.update(dict.fromkeys(proof["breaks"], "VISUAL_REVIEW_PENDING"))
        expected = semantic_record(proof, digest, review["zoom_digest"])
        m.demand(all(review.get(k) == v for k,v in expected.items() if k != "warnings")
                 and not set(review) - set(expected) - SUMMARY_FIELDS - {"native_edit"}, "Text plan differs")
    elif "observation_review" in review:
        m.demand(review["digest"] == digest and review["edition"] == proof["edition"],
                 "Stored review belongs to a different figure")
        discrepancies = observations.issues(review, proof)
    else:
        discrepancies = dict.fromkeys(readings(review, proof, digest), "VLM_READBACK_DISCREPANCY")
    canvas = proof["canvas"]
    notes = list(review.get("warnings", []))
    metrics = {}
    if native and "outside_changed_pixels" in native:
        metrics.update(outside_changed_pixels=native["outside_changed_pixels"],
                       authorized_pixels=native["authorized_pixels"])
        for row in native.get("typesetting", []):
            if row.get("clipped_ink_pixels"):
                discrepancies[row["tag"]] = "MASK_CLIPS_INK"
    final = pixels(image, canvas, resize=proof["route"] == "G", notes=notes, metrics=metrics)
    if native and "input_size" in native:
        metrics.update(delivery_aspect_drift=metrics["aspect_drift"],
                       aspect_drift=native["input_aspect_drift"], input_size=native["input_size"])
        notes.append("Resized the submitted image to the original canvas using bilinear interpolation.")
    boxes = [entry["box"] for entry in proof["breaks"].values() if "box" in entry]
    m.demand(review.get("zoom_digest") and (args.w/"review-3x/index.json").is_file(),
             "Run proofread.py -z and confirm the threefold review before delivery")
    m.demand(review["zoom_digest"] == zoom(args, proof, final, digest, False), "Unconfirmed 3x reading")
    if svg is None:
        original = inspect_pixels(args, proof, final, notes, metrics)
        if proof["route"] == "G":
            if native or text_only or review.get("canvas_review") == "ocr":
                for tag in check_ink(proof, spec, original, final, metrics):
                    discrepancies.setdefault(tag, "NO_VISIBLE_CHANGE")
                    notes.append("No visible change in the review region for " + tag)
            m.demand(m.load(args.w/"edit_request.json") == m.edit_request(proof, spec), "Edit request changed")
        if proof["route"] == "P":
            if boxes:
                compare_outside(original, final, boxes)
            previous = pixels(args.w/"before.png", canvas)
            m.demand(len(spec["marks"]) == 1 or previous != original, "Use the latest edited image")
            local_only(spec, canvas, previous, final)
    for tag, problem in discrepancies.items():
        notes.append(problem+" for "+tag+". Review the final pixels against the plan.")
    m.demand(m.stamp(image) == digest, "Figure changed during review")
    review = enrich(review, case, proof, spec, metrics, notes, discrepancies, text_only)
    finish(args, case, spec, proof, review, names, permitted)


def vector_record(case, proof, spec, svg):
    """Check editable text and deletions directly in the XML, without asserting a visual reading."""
    tree = m.ET.fromstring(svg)
    rows = []
    for mark in spec["marks"]:
        tag = mark["tag"]
        nodes = [node for node in tree.iter() if node.get("id") == tag]
        lines = proof["breaks"][tag]["lines"]
        expected = "\n".join(lines)
        if lines:
            m.demand(len(nodes) == 1, "Expected one editable label " + tag)
            node = nodes[0]
            actual = "\n".join(node.itertext()) if len(node) else node.text
            m.demand(actual == expected, "SVG text differs from the planned lines")
        else:
            m.demand(not nodes, "Deleted SVG text remains")
        rows.append(dict(tag=tag, original=mark["was"], expected=expected or None,
                         actual_text=expected, actual_text_source="svg_xml", observed_text=None,
                         erased=not lines, via="svg_xml", verified=True, status="passed", issue=None))
    return dict(case_id=case["case_id"], digest=hashlib.sha256(svg).hexdigest(), edition=proof["edition"],
                target_language=proof["edition"], scenario=proof["scenario"], canvas_review="svg_xml",
                readings=[], labels=rows, checks=rows, total_labels=len(rows), verified_count=len(rows),
                verification_scope="editable_svg", visual_verified=False, all_verified=True,
                not_in_figure=proof.get("not_in_figure", []), pixel_audit={}, warnings=[])


def finish(args, case, spec, proof, review, names, permitted):
    _, labels = m.file_names(case)
    metrics, native = review["pixel_audit"], review.get("native_edit")
    answers = dict(m.native_bindings(case))
    explicit = spec.get("bind", {})
    m.demand(isinstance(explicit, dict), "Supply named contract bindings")
    for key, value in explicit.items():
        if key in answers and isinstance(value, str) and isinstance(answers[key], str):
            m.demand(value.removeprefix("/app/output/") == answers[key].removeprefix("/app/output/"),
                     "Native artifact binding differs from reviewed file")
        answers[key] = value
    m.demand(check_fields(case, answers) and all(bound(v, names) for v in answers.values()),
             "Incomplete contract bindings or references to absent files")
    notes = review["warnings"]
    m.save(args.o/labels, review)
    result = dict(answers, case_id=case["case_id"], status="completed", uncertainty=[])
    result["metrics"] = metrics
    if native is not None:
        result["native_edit"] = native
    result["visual_verified"] = review["visual_verified"]
    result["all_verified"] = review["all_verified"]
    result["verified_count"] = review["verified_count"]
    result["verification_scope"] = review["verification_scope"]
    result["warnings"] = notes
    if permitted == {"result.json"}:
        result.setdefault("review", review)
    publish(args, case, spec, proof, review, metrics, notes, review["visual_verified"])
    m.save(args.o/"result.json", result)
    m.demand(m.load(args.o/"result.json") == result, "Result did not round-trip")


def check_ink(proof, spec, source, final, metrics):
    """Check physical change in every available target region without inferring glyph identity."""
    full = (0, 0, *proof["canvas"])
    observed, counts, unchanged = {}, {}, []
    def frame(data):
        return Image.frombytes("RGB", tuple(proof["canvas"]), b"".join(data[1]))
    red, green, blue = ImageChops.difference(frame(source), frame(final)).split()
    peak = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    for mark in spec["marks"]:
        tag = mark["tag"]
        entry = proof["breaks"][tag]
        box = tuple(entry.get("box", full))
        if box not in counts:
            target = peak if box == full else peak.crop(touch.box_edges(box, peak.size))
            counts[box] = sum(target.histogram()[13:])
        if not counts[box] and (mark["was"] != mark["print"] or len(entry["lines"]) != 1):
            unchanged.append(tag)
        observed[tag] = {"region":"box" if "box" in entry else "whole_canvas", "changed_pixels":counts[box]}
    metrics["change_evidence"] = observed
    return unchanged


def clean_candidate(args, proof, spec):
    """Keep the clean background, the typeset proof and the submitted raster separate."""
    name = args.clean
    if name == "@default":
        name = args.native_edit if args.native_edit not in (None, "@default") else "clean.png"
    src = touch.path_in(args.w, name)
    plate = touch.load_png(src)
    rules = m.font_rules(args.i)
    if "font_index" in spec:
        rules = dict(rules, font_index=spec["font_index"])
    rendered, placements, lock = touch.locked_plate(
        args.i/proof["art"], plate, spec["marks"], args.w, rules, proof["breaks"])
    dst = touch.path_in(args.w, "typeset.png")
    m.demand(src.resolve() != dst.resolve(), "Use a separate clean plate and typeset image")
    m.save(dst, touch.png(rendered))
    m.save(args.w/"typesetting.json", dict(status="completed", source=m.stamp(src), digest=m.stamp(dst),
                                           placements=placements, **lock,
                                           font_rules_sha256=proof["inputs"].get("font_rules.json")))
    return dst


def read_crops(work, proof, executable, digest, zoom_digest, log):
    """Read the exact final 3x views once apiece with a bounded, offline OCR process."""
    folder = work/"review-3x"
    index = folder/"index.json"
    manifest = m.load(index)
    m.demand(m.stamp(index) == zoom_digest and manifest["figure"] == digest and manifest["scale"] == 3,
             "The OCR manifest does not match the release")
    transcripts, readings = {}, []
    deadline = time.monotonic()+45
    for tag, entry in proof["breaks"].items():
        item = manifest["views"][tag]
        crop = touch.path_in(folder, item["file"])
        m.demand(m.stamp(crop) == item["sha256"], "Stale 3x crop")
        if crop not in transcripts:
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                log["reason"] = "OCR budget exhausted"
                return None
            mode = "7" if "box" in entry and len(entry["lines"]) == 1 else "6"
            language = {"zh":"chi_sim", "bilingual":"chi_sim+eng"}.get(proof["edition"], "eng")
            try:
                task = subprocess.run([executable, str(crop), "stdout", "-l", language, "--psm", mode],
                                      capture_output=True, timeout=min(12, remaining), check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                log["reason"] = type(exc).__name__
                return None
            text = task.stdout.decode("utf-8", errors="replace").strip()
            log["crops"].append(dict(file=crop.name, sha256=item["sha256"], text=text, exit_code=task.returncode))
            if task.returncode or not text:
                return None
            transcripts[crop] = text.splitlines()
        lines = transcripts[crop]
        expected = entry["lines"]
        if not expected or ("panel" in entry and "box" not in entry):
            return None
        matches = [i for i in range(len(lines)-len(expected)+1)
                   if list(map(m.canonical, lines[i:i+len(expected)])) == list(map(m.canonical, expected))]
        if len(matches) != 1 or ("box" in entry and len(expected) != len(lines)):
            return None
        start = matches[0]
        readings.append(dict(tag=tag, via="ocr", observed_text="\n".join(lines[start:start+len(expected)])))
    if readings:
        return dict(digest=digest, edition=proof["edition"], zoom_digest=zoom_digest,
                    canvas_review="ocr", readings=readings, warnings=[])


def automatic_review(args, proof, digest, zoom_digest):
    log = dict(digest=digest, zoom_digest=zoom_digest, crops=[])
    executable = None if args.text_only else shutil.which("tesseract")
    record = read_crops(args.w, proof, executable, digest, zoom_digest, log) if executable else None
    if record is None:
        log.update(mode="text_only", diagnostic="UNVERIFIABLE_BITMAP_OCR")
        log.setdefault("reason", "Explicit text-only selection" if args.text_only else
                       "Tesseract unavailable" if not executable else "No complete exact crop reading")
    else:
        log.update(mode="ocr")
    m.save(args.w/"ocr_review.json", log)
    if record is None:
        record = semantic_record(proof, digest, zoom_digest)
        if not args.text_only:
            record["warnings"].append("OCR did not verify every final label. " + log["reason"] + ".")
        if not proof["allow_text_only"]:
            record["warnings"].append("Visual review is required by allow_text_only=false and remains pending.")
    return record


def semantic_record(proof, digest, zoom_digest):
    return dict(digest=digest, edition=proof["edition"], zoom_digest=zoom_digest,
                visual_verified=False, canvas_review="text_only", readings=[],
                expected=[dict(tag=tag, lines=item["lines"]) for tag,item in proof["breaks"].items()],
                warnings=[])


def review_candidate(args, proof, image, notes, metrics, views=False):
    """Validate the raw canvas, then score the registered pixels that will be delivered."""
    digest = m.stamp(image)
    raw = pixels(image, proof["canvas"], resize=True, notes=notes, metrics=metrics)
    original = pixels(args.i/proof["art"], proof["canvas"])
    path, info = native_candidate(args, proof, image, original, raw, digest)
    with Image.open(image) as trial:
        if tuple(proof["canvas"]) != trial.size:
            info.update(input_size=list(trial.size), input_aspect_drift=metrics["aspect_drift"])
    if getattr(args, "clean", None):
        plate = m.load(args.w/"typesetting.json")
        if "plate_original_size" in plate:
            info.update(input_size=plate["plate_original_size"], input_aspect_drift=plate["plate_aspect_drift"])
            metrics["aspect_drift"] = info["input_aspect_drift"]
    delivered = info["delivery_sha256"]
    final = raw if delivered == digest else pixels(path, proof["canvas"])
    if "outside_changed_pixels" in info:
        metrics.update(outside_changed_pixels=info["outside_changed_pixels"],
                       authorized_pixels=info["authorized_pixels"])
    inspect_pixels(args, proof, final, notes, metrics, views=views)
    if delivered == digest:
        raw_zoom = final_zoom = zoom(args, proof, raw, digest, True)
    else:
        raw_zoom = zoom(args, proof, raw, digest, True, "candidate-3x")
        final_zoom = zoom(args, proof, final, delivered, True)
    return path, info, raw_zoom, final_zoom


def audit_candidate(args, case, proof, spec, *, reuse=False):
    """Use the same pixel decision for preview and delivery, including failure diagnostics."""
    notes, metrics = [], {}
    result = dict(ok=False, issues=[], metrics=metrics, warnings=notes)
    try:
        image = clean_candidate(args, proof, spec) if args.clean else figure_input(
            args, case, args.native_edit or "@default")
        result["digest"] = digest = m.stamp(image)
        with image.open("rb") as source:
            m.demand(source.read(8) == b"\x89PNG\r\n\x1a\n", "Supply a PNG for native delivery")
        figure, labels = m.file_names(case)
        prior = {}
        existing = evidence_path(args, labels)
        if reuse and image == evidence_path(args, figure) and existing.is_file():
            try:
                stored = m.load(existing)
                if isinstance(stored, dict):
                    prior = stored
            except (OSError, ValueError):
                pass
        if prior.get("native_edit") and prior.get("digest") == digest:
            # Never register, tone-match or feather an already delivered canvas twice.
            data = prior["native_edit"]
            m.demand(data["delivery_sha256"] == digest and data["source_sha256"] == proof["inputs"][proof["art"]],
                     "Earlier restoration used different source pixels")
            info = {k:v for k,v in data.items() if k not in ("attested_sha256", "attested_zoom_digest")}
            path = image
            final = pixels(path, proof["canvas"], resize=True, notes=notes, metrics=metrics)
            inspect_pixels(args, proof, final, notes, metrics, views=True)
            final_zoom = raw_zoom = zoom(args, proof, final, digest, True)
        else:
            path, info, raw_zoom, final_zoom = review_candidate(args, proof, image, notes, metrics, views=True)
        result.update(zoom_digest=raw_zoom, delivery_digest=info["delivery_sha256"],
                      delivery_zoom_digest=final_zoom, native_edit=info)
        if path != image:
            result["delivery_preview"] = path.relative_to(args.w).as_posix()
        m.demand(m.stamp(image) == digest, "Candidate changed during review")
        result["ok"] = True
    except (OSError, ValueError, TypeError, KeyError, struct.error, zlib.error) as exc:
        result["issues"].append(str(exc))
        raise
    finally:
        m.save(args.w/"pixel_audit.json", result)
    return image, path, digest, info, raw_zoom, final_zoom


def loose_review(path):
    """Recognize a supplied observation file without trusting a previous release as new evidence."""
    if not path.is_file():
        return False
    try:
        record = m.load(path)
    except (OSError, ValueError):
        return False
    return isinstance(record, list) or (isinstance(record, dict) and "verification_scope" not in record
           and "native_edit" not in record and any(key in record for key in ("labels", "rows", "checks")))


def native_release(args, case):
    proof, spec, _ = m.prepare(args, *m.inventory(args.i, case))
    m.demand(proof["route"] == "G", "Native release requires route G")
    m.demand(not (args.attest and args.text_only), "Choose a single review mode")
    frozen = args.w/"proof.json"
    if not frozen.is_file() or (args.clean and m.load(frozen).get("inputs") == proof["inputs"]):
        m.freeze(args, case)
    m.demand(m.load(args.w/"proof.json") == proof and
             m.load(args.w/"edit_request.json") == m.edit_request(proof, spec),
             "Replan the changed inputs or request before delivery")
    figure, labels, _ = release_paths(case, spec)
    image, path, digest, info, raw_zoom, final_zoom = audit_candidate(args, case, proof, spec, reuse=True)
    existing = evidence_path(args, labels)
    delivered = info["delivery_sha256"]
    if args.clean:
        typeset = m.load(args.w/"typesetting.json")
        m.demand(typeset["digest"] == digest, "The typeset plate changed before release")
        info.update(typesetting=typeset["placements"], plate_sha256=typeset["source"])
    received, warnings = None, []
    if not args.text_only:
        names = ["readback.json", "labels_check.json"]
        if labels not in names:
            names.append(labels)
        if args.attest == "@default":
            names.insert(0, "observations.json")
        elif args.attest:
            names = [args.attest]
        paths = [touch.path_in(args.w, name) for name in names]
        if not args.attest and loose_review(existing):
            paths.append(existing)
        for observation_file in paths:
            if not observation_file.is_file():
                continue
            try:
                received, messages = observations.normalize(
                    m.load(observation_file), proof, spec, delivered, final_zoom, digest, raw_zoom)
                warnings.extend(messages)
            except (ValueError, TypeError, KeyError, OSError) as exc:
                warnings.append("Ignored unreadable observations: "+str(exc))
            # The first supplied file is authoritative even when stale. An older
            # fallback must not silently supersede a failed visual attestation.
            break
        if args.attest and not received and not warnings:
            warnings.append("No observation file was available. Review the final pixels.")
    if received:
        record, observed, sheet = received
        info.update(attested_sha256=observed, attested_zoom_digest=sheet)
    else:
        record = automatic_review(args, proof, delivered, final_zoom)
        if record["canvas_review"] != "text_only":
            info.update(attested_sha256=delivered, attested_zoom_digest=final_zoom)
    record["warnings"] = list(dict.fromkeys(record.get("warnings", [])+warnings))
    record["native_edit"] = info
    payload = path.read_bytes()
    m.demand(m.stamp(image) == digest and hashlib.sha256(payload).hexdigest() == delivered,
             "Edited figure changed during review")
    if path != args.o/figure:
        m.save(args.o/figure, payload)
    m.save(args.o/labels, record)
    audit(args, case)


def preview(args):
    if args.inspect:
        return m.inspect_case(args)
    case = m.read_case(args.i) if (args.i/"case.json").is_file() else {}
    if args.grid:
        m.demand(Image is not None, "Install Pillow to inspect the grid")
        if args.native_edit:
            frame = touch.load_png(figure_input(args, case, args.native_edit))
            frame = frame.convert("RGB")
        else:
            path, canvas = m.artwork(args.i, "G")
            frame = Image.frombytes("RGB", tuple(canvas), b"".join(pixels(path, canvas)[1]))
        m.save(args.w/"grid.png", touch.png(touch.overlay_grid(frame, args.step)))
        return 0
    if args.crop or args.composite:
        native = figure_input(args, case, args.native_edit or "@default")
        touch.require_audit(args.w, native)
        frame = touch.load_png(native)
        if args.crop:
            edges = touch.box_edges(args.crop, frame.size, args.normalized)
            m.demand((edges[2]-edges[0])*(edges[3]-edges[1])*10 <= frame.width*frame.height,
                     "Choose a localized rescue region covering at most 10% of the canvas")
            m.save(args.w/"crop.png", touch.png(frame.crop(edges)))
            m.save(args.w/"crop.json", dict(source=m.stamp(native), edges=list(edges)))
        if args.composite:
            manifest = m.load(args.w/"crop.json")
            m.demand(manifest["source"] == m.stamp(native), "Crop belongs to an earlier edit")
            x,y,r,b = manifest["edges"]
            edges = touch.box_edges([x,y,r-x,b-y], frame.size)
            patch = touch.load_png(touch.path_in(args.w, args.composite))
            m.save(args.w/"composite.png", touch.png(touch.paste_checked(frame, patch, edges)))
        return 0
    proof, spec, _ = m.prepare(args, *m.inventory(args.i, case))
    m.demand(proof["route"] == "G", "Choose a native raster edit")
    if args.repair_prompt:
        request = m.edit_request(proof, spec)
        source = figure_input(args, case, args.native_edit or "@default")
        note = args.repair_prompt
        if note == "@default":
            findings = m.load(args.w/"pixel_audit.json")
            m.demand(findings.get("digest") == m.stamp(source), "Repeat the audit for this edit")
            note = " ".join(findings["issues"] + findings["warnings"])
        m.demand(note.strip(), "Describe the remaining defect")
        text = (f"Round {args.round} of 3. Work from the latest reviewed edit. Correct only this defect.\n"
                + note + "\nKeep every successful correction intact. Original instructions follow.\n")
        m.save(args.w/"repair_prompt.txt", text.encode()+m.prompt_text(request))
        m.save(args.w/"repair_request.json", dict(source=source.name, digest=m.stamp(source),
               round=args.round, defect=note, edition=proof["edition"]))
        return 0
    audit_candidate(args, case, proof, spec, reuse=True)
    print(args.w/"pixel_audit.json")
    return 0


def main():
    cli = argparse.ArgumentParser(description="Review a scientific figure or release an independently read PNG")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("-d", metavar="REASON", help="record an unresolved limitation")
    mode.add_argument("-z", action="store_true", help="prepare 3x review crops")
    mode.add_argument("--inspect", action="store_true", help="read source metadata into work")
    mode.add_argument("--grid", action="store_true", help="write an overlay using --step pixels or a 0-1000 scale")
    cli.add_argument("--step", type=int, help="use this grid spacing in source pixels")
    mode.add_argument("--audit-only", action="store_true", help="review candidate in work without delivery writes")
    mode.add_argument("--repair-prompt", nargs="?", const="@default", metavar="DEFECT")
    cli.add_argument("--round", type=int, choices=(2,3), default=2)
    cli.add_argument("--native-edit", nargs="?", const="@default", metavar="PNG")
    cli.add_argument("--clean", nargs="?", const="@default", metavar="PLATE",
                     help="Typeset the boxed plan on an approved PNG under work")
    cli.add_argument("--attest", nargs="?", const="@default", metavar="OBSERVATIONS")
    cli.add_argument("--text-only", action="store_true", help="disclose unverified bitmap text")
    cli.add_argument("--crop", metavar="X,Y,W,H")
    cli.add_argument("--normalized", action="store_true", help="interpret crop coordinates on a 0-1000 grid")
    cli.add_argument("--composite", metavar="PATCH")
    args = m.roots(cli)
    readonly = args.inspect or args.grid or args.audit_only or args.repair_prompt or args.crop or args.composite
    try:
        if readonly:
            return preview(args)
        case = m.checkpoint(args, (args.d or "").strip() or "Review incomplete")
        if args.d is not None:
            return 2
        figure, labels = m.file_names(case)
        if figure.lower().endswith(".svg"):
            proof, spec, svg = m.prepare(args, *m.inventory(args.i, case))
            m.demand(svg is not None, "An editable SVG requires an SVG input and route V")
            if not (args.w/"proof.json").is_file():
                m.freeze(args, case)
            m.save(args.o/figure, svg)
            m.save(args.o/labels, vector_record(case, proof, spec, svg))
            audit(args, case)
        elif args.native_edit or args.attest or args.text_only or args.clean:
            native_release(args, case)
        elif args.z:
            proof, _, _ = m.prepare(args, *m.inventory(args.i, case))
            m.demand(m.load(args.w/"proof.json") == proof, "Replan the lettering before zoom review")
            image = evidence_path(args, m.file_names(case)[0])
            digest = m.stamp(image)
            print(zoom(args, proof, pixels(image, proof["canvas"], resize=proof["route"] == "G"), digest, True))
            m.demand(m.stamp(image) == digest, "Figure changed during review")
        elif (any((args.w/name).is_file() for name in ("candidate.png", "readback.json", "labels_check.json", labels))
              or not evidence_path(args, labels).is_file() or loose_review(evidence_path(args, labels))) and (
                m.load(args.w/"lettering.json").get("route", "G") == "G"):
            native_release(args, case)
        else:
            audit(args, case)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ParseError, struct.error, zlib.error) as exc:
        if not readonly:
            m.checkpoint(args, "Review failed: " + str(exc))
        print(ascii(str(exc)), file=sys.stderr)
        return 0 if args.inspect else 2
    return 0


if __name__ == "__main__":
    sys.exit(2 if protect(main, rewrite=False) else 0)
