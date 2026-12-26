import sys; sys.dont_write_bytecode = True
from guard import protect
import math
import re
import contextlib
import subprocess
from pathlib import Path
import xml.etree.ElementTree as ET

try:
    import draw
    from PIL import Image, ImageStat
except ImportError:
    Image = None

need = draw.need


def vertices(group):
    path = group.find("{*}path")
    need(path is not None, "Missing vector geometry")
    return [(float(x), float(y)) for x, y in re.findall(r"[ML]\s*([-+.\deE]+)\s+([-+.\deE]+)", path.get("d", ""))]


def same(actual, expected, message):
    need(len(actual) == len(expected) and all(math.dist(a, b) < .002 for a, b in zip(actual, expected)), message)


def marker_fill(node):
    # Matplotlib omits the SVG default black fill. A stroke color is not a fill.
    style = dict(item.split(":", 1) for item in node.get("style", "").split(";") if ":" in item)
    props = {k.strip().lower(): v.strip().lower() for k, v in style.items()}
    return props.get("fill", node.get("fill", "#000000").lower())


def check_svg(file, data, plan):
    doc = ET.parse(file).getroot()
    need(doc.tag.endswith("}svg") and not doc.findall(".//{*}image"), "Expected native vector output")
    labels = ["".join(el.itertext()) for el in doc.findall(".//{*}text")]
    need(all(k in labels for k in (plan["xlabel"], plan["ylabel"])) and not any("\ufffd" in t for t in labels),
         "Missing or corrupted SVG text")
    tagged = [e for e in doc.iter() if e.get("id")]
    lookup = {e.get("id"): e for e in tagged}
    need(len(lookup) == len(tagged), "Duplicate SVG identifiers")
    frame = vertices(lookup["patch_2"])
    left, bottom = frame[0]
    right, top = frame[2]
    (xmin, xmax), (ymin, ymax) = data["limits"]
    need(xmin < xmax and ymin < ymax and left < right and bottom > top, "Degenerate axis geometry")

    def pixel(x, y):
        need(xmin <= x <= xmax and ymin <= y <= ymax, "Data clipped by axis limits")
        return (left + (x-xmin)*(right-left)/(xmax-xmin), bottom - (y-ymin)*(bottom-top)/(ymax-ymin))

    def markers(key):
        return [(float(e.get("x")), float(e.get("y"))) for e in lookup[key].findall(".//{*}use")]

    shapes = set()
    for i, group in enumerate(data["groups"]):
        if data["kind"] in ("bar", "dot", "strip") or plan.get("series"):
            need(group["label"] in labels, "Missing group label")
        name = f"readings-{i}"
        points = [pixel(x, y) for _, x, y in group["points"]]
        same(markers(name), points, "SVG observation position differs from source")
        symbols = lookup[name].findall(".//{*}use")
        need(all(marker_fill(s) == group["color"].lower() for s in symbols), "Palette changed")
        refs = {s.get("{http://www.w3.org/1999/xlink}href") for s in symbols}
        need(len(refs) == 1 and not refs.intersection(shapes), "Indistinguishable group markers")
        shapes.update(refs)
        if data["kind"] == "line":
            same(vertices(lookup[name]), points, "Time path differs from ordered observations")
        if data["error"]:
            mean, half = group["mean"], group["error"]
            expected = [pixel(i, mean-half), pixel(i, mean+half)]
            same(vertices(lookup[f"interval-{i}"]), expected, "Incorrect error limits")
            same(markers(f"center-{i}"), [pixel(i, mean)], "Incorrect plotted mean")
        if data["kind"] == "bar":
            corners = [pixel(i+dx, y) for dx, y in ((-.31, 0), (.31, 0), (.31, mean), (-.31, mean))]
            same(vertices(lookup[f"bar-{i}"]), corners, "Bar height or zero baseline changed")
            same(vertices(lookup["origin"]), [pixel(xmin, 0), pixel(xmax, 0)], "Missing zero reference")


def ink(image):
    gray = image.convert("L")
    need(ImageStat.Stat(gray).var[0] > 1, "Empty or nearly blank raster")
    bounds = gray.point(lambda p: 255 if p < 240 else 0).getbbox()
    need(bounds and min(bounds[0], bounds[1], image.width-bounds[2], image.height-bounds[3]) >= 2,
         "Ink reaches the canvas edge. Check for clipping")


def check_pdf(path):
    raw = path.read_bytes()
    need(raw.startswith(b"%PDF-") and raw.rstrip().endswith(b"%%EOF") and b"/Type /Page" in raw
         and b"/Subtype /Image" not in raw and b"/Font" in raw, "Expected a vector PDF with text")
    # A native renderer can abort the interpreter before Python can catch an import error.
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--read-pdf", str(path)]
    try:
        job = subprocess.run(command, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "PDF renderer unavailable. PDF structure, SVG geometry and PNG pixels were checked."
    if job.returncode == 2:
        raise ValueError("PDF content or rendered ink failed independent inspection")
    if job.returncode != 0 or job.stdout.strip() != b"verified":
        return "PDF rendering unavailable. Only PDF structure, SVG geometry and PNG pixels were checked."
    return None


def inspect_page(path):
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import pymupdf
    except ImportError:
        return 3
    with pymupdf.open(path) as doc:
        need(len(doc) == 1, "Unexpected PDF page count")
        page = doc[0]
        need(page.get_text().strip() and page.get_drawings() and not page.get_images(), "Missing vector content")
        pix = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
        ink(Image.frombytes("L", (pix.width, pix.height), pix.samples))
    print("verified")
    return 0


def inspect_files(args, plan):
    out = args.o
    recorded = draw.load(out/"plotted.json")
    need(draw.load(out/"figure.json") == plan, "Plot specification changed")
    rows, checksum = draw.read_series(args.i, plan)
    need(checksum == recorded["source_sha256"], "Source bytes changed")
    fresh = draw.prepare(rows, plan)
    need(all(recorded[key] == value for key, value in fresh.items()), "Data or summary differs from the source")
    included = [row for group in fresh["groups"] for row, _, _ in group["points"]]
    need(len(included) == fresh["n"] and sorted(included+fresh["excluded"]) == list(range(1, len(rows)+1)),
         "Sample ledger has repeated or missing rows")
    for group in fresh["groups"]:
        ys = [float(rows[j-1][plan["y"]]) for j, _, _ in group["points"]]
        if fresh["error"]:
            mean = math.fsum(ys)/len(ys)
            sd = math.sqrt(math.fsum((y-mean)**2 for y in ys)/(len(ys)-1))
            delta = sd*draw.multiplier(fresh["error"], len(ys))
            need(all(math.isclose(group[k], v, abs_tol=1e-12) for k, v in
                     (("mean", mean), ("sd", sd), ("error", delta), ("low", mean-delta), ("high", mean+delta))),
                 "Invalid uncertainty")
    need((out/"caption.md").read_bytes() == draw.describe(plan, fresh).encode(), "Caption or denominator changed")
    if recorded.get("limitation"):
        need(recorded["files"] == {k: draw.sha(out/k) for k in draw.EXPORTS[-2:]}, "Partial export changed")
        fresh["limitation"] = recorded["limitation"]
        return fresh
    check_svg(out/"figure.svg", recorded, plan)
    need(recorded["files"] == {k: draw.sha(out/k) for k in draw.EXPORTS}, "Export bytes have changed")
    if Image is None:
        fresh["limitation"] = "Pillow is unavailable. The raster could not be independently inspected."
        return fresh
    note = check_pdf(out/"figure.pdf")
    if note:
        fresh["render_note"] = note
    with Image.open(out/"figure.png") as image:
        dpi = plan.get("dpi", 320)
        need(image.format == "PNG" and all(abs(v-dpi) < .02 for v in image.info["dpi"])
             and min(image.info["dpi"]) >= 299.98, "PNG density differs from the print specification")
        need(abs(image.width-7.2*dpi) < 1.1 and abs(image.height-4.8*dpi) < 1.1, "Incorrect raster size")
        ink(image)
    return fresh


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--read-pdf":
        try:
            sys.exit(inspect_page(Path(sys.argv[2])))
        except Exception:
            sys.exit(2)
    sys.exit(protect(lambda: draw.execute(False), rewrite=False))
