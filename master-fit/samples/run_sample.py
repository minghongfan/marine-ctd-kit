import sys; sys.dont_write_bytecode = True
import json
import os
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from zipfile import ZIP_DEFLATED, ZipFile

try:
    from lxml import etree as ET
    from pptx import Presentation
    from pptx.enum.text import MSO_ANCHOR
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_TICK_LABEL_POSITION
    from pptx.util import Inches, Pt
except ImportError as exc:
    raise SystemExit("Install lxml, Pillow and python-pptx to run this example") from exc

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def save(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def unpack(path):
    with ZipFile(path) as archive:
        return {key:archive.read(key) for key in archive.namelist()}


def pack(path, parts):
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for key, data in parts.items():
            archive.writestr(key, data)


def setup(root):
    src, work, out = (root/name for name in ("input", "work", "out"))
    src.mkdir()
    work.mkdir()
    save(src/"case.json", {"case_id":"K-17", "output_contract":{"deck":"file","audit":"file"}})
    (src/"task.md").write_bytes(b"Fit the catalyst title and retain conditions and notes.")
    target = src/"target_template.pptx"
    Presentation().save(target)
    # Construct a compatible synthetic master before the read-only task starts.
    parts = unpack(target)
    for key, data in list(parts.items()):
        if key.endswith(".xml"):
            node = ET.fromstring(data)
            for child in list(node.iter(A+"normAutofit", A+"spAutoFit", A+"normAutoFit")):
                child.getparent().remove(child)
            parts[key] = ET.tostring(node)
    pack(target, parts)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = ("Nickel oxide retains selectivity at 320 K under a wet feed "
                               "during repeated carbon dioxide reduction cycles")
    slide.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(42)
    slide.notes_slide.notes_text_frame.text = "Compare the nickel films at the same pressure."
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Electrode potential shifts at 320 K"
    raw = [("NiO", -27.8), ("Ni foil", 14.2), ("Ni foam", -7.5)]
    table = slide.shapes.add_table(4, 2, Inches(.5), Inches(2.2), Inches(3.5), Inches(2.5)).table
    for r, row in enumerate([("Film", "ΔE (mV)"), *raw]):
        for c, value in enumerate(row):
            table.cell(r, c).text = str(value)
    data = CategoryChartData()
    data.categories = [label for label, _ in raw]
    data.add_series("ΔE (mV)", [value for _, value in raw])
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(4.4), Inches(1.75),
                           Inches(5), Inches(4.6), data)
    slide.notes_slide.notes_text_frame.text = "Synthetic shifts relative to the same reference electrode."
    deck.save(src/"starting.pptx")
    spec = {"layout":6, "floor":12, "bind":{"deck":"adapted.pptx","audit":"preflight.json"}}
    save(work/"fit.json", spec)
    return src, work, out, spec


def invoke(paths, tool, good=True):
    src, work, out = paths[:3]
    proc = subprocess.run([sys.executable,"-B",SCRIPTS/(tool+".py"),"-i",src,"-w",work,"-o",out],
                          env=dict(os.environ, PATH=""), capture_output=True)
    result = json.loads((out/"result.json").read_bytes())
    if proc.returncode != (0 if good else 2) or result["status"] != ("completed" if good else "partial"):
        raise AssertionError((proc.returncode, result.get("uncertainty"), proc.stderr))
    return result


def main():
    with case_scratch() as folder:
        root = Path(folder)
        case = setup(root)
        invoke(case,"migrate")
        status = invoke(case,"preflight")
        deck = Presentation(case[2]/"adapted.pptx")
        title = deck.slides[0].shapes.title
        chart = next(s.chart for s in deck.slides[1].shapes if s.has_chart)
        assert chart.category_axis.tick_label_position == XL_TICK_LABEL_POSITION.LOW
        mapping = json.loads((case[2]/"evidence_map.json").read_bytes())
        assert mapping["slides"][1]["tables"][0]["cells"][1][1] == ["-27.8"]
        assert "reference electrode" in (case[2]/"speaker_notes.md").read_text(encoding="utf-8")
        assert status["all_present"] and title.text_frame.word_wrap
        assert title.text_frame.vertical_anchor == MSO_ANCHOR.MIDDLE
        assert 14 <= title.text_frame.paragraphs[0].runs[0].font.size.pt <= 28
        subprocess.run([sys.executable,"-B",case[2]/"reproduce.py","-i",case[0],"-o",root/"replay"],
                       check=True, env=dict(os.environ, PATH=""), capture_output=True)
        assert (root/"replay"/"audit.csv").read_bytes() == (case[2]/"audit.csv").read_bytes()
        print("Verified catalyst title fit, native table and negative chart, notes, evidence and offline replay.")


if __name__ == "__main__":
    main()
