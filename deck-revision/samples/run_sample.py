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

try:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
except ImportError as exc:
    raise SystemExit("Install python-pptx to run this example") from exc

SCRIPT = Path(__file__).resolve().parents[1]/"scripts"/"slides.py"


def save(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def setup(root):
    src, work, out = (root/name for name in ("input", "work", "out"))
    src.mkdir()
    work.mkdir()
    case = {"case_id":"FUEL-DEMO", "duration_seconds":60,
            "output_contract":{"talk":"file", "support":"file"}}
    save(src/"case.json", case)
    (src/"task.md").write_bytes(b"Correct two catalyst yields and preserve the operating temperature.")
    (src/"paper.md").write_bytes(b"Ni yielded 84.6 % and Cu yielded 86.9 % at 320 K.")
    deck = Presentation()
    page = deck.slides.add_slide(deck.slide_layouts[5])
    page.shapes.title.text = "Nikel and copper at 320 K"
    data = CategoryChartData()
    data.categories = ["Ni", "Cu"]
    data.add_series("Yield (%)", [81.3, 87.2])
    page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(8), Inches(4), data)
    page.notes_slide.notes_text_frame.text = "Compare both films at 320 K."
    deck.save(src/"starting.pptx")
    plan = {"duration":60, "corpus":["paper.md"],
            "bind":{"talk":"presentation.pptx","support":"content_map.json"},
            "sequence":[{"origin":1,"seconds":60,"reason":"Report corrected yields",
                         "revise":[{"find":"Nikel","write":"Nickel"}],
                         "points":[{"chart":1,"series":1,"point":1,"value":84.6},
                                   {"chart":1,"series":1,"point":2,"value":86.9}]}]}
    save(work/"sequence.json", plan)
    return src, work, out, plan


def invoke(paths, command, good=True):
    src, work, out = paths[:3]
    proc = subprocess.run([sys.executable,"-B",SCRIPT,command,"-i",src,"-w",work,"-o",out],
                          env=dict(os.environ, PATH=""), capture_output=True)
    result = json.loads((out/"result.json").read_bytes())
    if proc.returncode != (0 if good else 2) or result["status"] != ("completed" if good else "partial"):
        raise AssertionError((proc.returncode, result.get("uncertainty"), proc.stderr))
    return result


def main():
    with case_scratch() as folder:
        root = Path(folder)
        case = setup(root)
        invoke(case, "edit")
        status = invoke(case, "verify")
        page = Presentation(case[2]/"presentation.pptx").slides[0]
        chart = next(s.chart for s in page.shapes if s.has_chart)
        assert page.shapes.title.text == "Nickel and copper at 320 K"
        assert status["all_present"] and chart.series[0].values == (84.6,86.9)
        subprocess.run([sys.executable,"-B",case[2]/"reproduce.py","-i",case[0],"-o",root/"replay"],
                       check=True, env=dict(os.environ, PATH=""), capture_output=True)
        assert (root/"replay"/"presentation.pptx").read_bytes() == (case[2]/"presentation.pptx").read_bytes()
        print("Verified two catalyst yields, the final workbook, the speaker note and offline replay.")


if __name__ == "__main__":
    main()
