import sys; sys.dont_write_bytecode = True
import json
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
import hashlib
try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise SystemExit("Install Pillow for the offline image fixture") from exc

TOOLS = Path(__file__).resolve().parents[1]/"scripts"


def put(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def main():
    with case_scratch() as temp:
        src, work, out = [Path(temp)/name for name in ("input", "work", "output")]
        for path in (src, work, out):
            path.mkdir()

        def run(tool, *options):
            return subprocess.run([sys.executable, "-B", TOOLS/tool, "-i", src, "-w", work, "-o", out,
                                   *options], check=True, capture_output=True, text=True).stdout.strip()

        put(src/"case.json", {"case_id":"Ni-rate-demo", "target_language":"en",
                              "output_contract":{"figure":"file", "audit":"file"}})
        put(src/"capability_scope.json", {})
        put(src/"font_rules.json", {"minimum_px":9})
        (src/"task.md").write_bytes(b"Correct the rate label and retain all temperature qualifiers.")

        def chart(label):
            image = Image.new("RGB", (320, 180), "white")
            draw = ImageDraw.Draw(image)
            draw.line([(26, 46),(26, 158),(306, 158)], fill="#374759", width=2)
            draw.line([(26,143),(90,85),(150,63),(255,52),(300,50)], fill="#085e79", width=3)
            draw.text((30, 12), label, fill="black")
            return image

        chart("Rtae at 320 K").save(src/"original.png")
        run("measure.py", "--inspect")
        put(work/"lettering.json", {"route":"G","marks":[{"tag":"rate","was":"Rtae at 320 K",
            "print":"Rate at 320 K","mode":"typo"}],
            "bind":{"figure":"figure.png","audit":"audit.csv"}})
        run("measure.py", "-p")
        chart("Rate at 320 K").save(out/"figure.png")
        zoom = run("proofread.py", "-z")
        # Stand-in for the independent reviewer on this synthetic example only.
        with Image.open(out/"figure.png") as image:
            seen, = [s for s in ("Rate at 320 K","Rtae at 320 K","Rate at 302 K")
                     if image.tobytes() == chart(s).tobytes()]
        put(out/"labels_check.json", {"digest":hashlib.sha256((out/"figure.png").read_bytes()).hexdigest(),
            "edition":"en", "zoom_digest":zoom, "canvas_review":"human",
            "warnings":["Synthetic reviewer fixture for the offline demonstration."],
            "readings":[{"tag":"rate", "via":"ocr", "observed_text":seen}]})
        run("proofread.py")
        result = json.loads((out/"result.json").read_bytes())
        assert result["status"] == "completed" and result["all_present"] and not result["uncertainty"]
        check = json.loads((out/"labels_check.json").read_bytes())
        assert check["all_verified"] and check["verified_count"] == check["total_labels"] == 1
        assert check["checks"] == check["labels"] and check["pixel_audit"]["changed_ratio"] > 0
        assert (out/"audit.csv").is_file()
        assert not (out/"report.md").exists() and not (out/"reproduce.py").exists()
        assert (work/"evidence/report.md").is_file() and (work/"evidence/reproduce.py").is_file()
        print("Verified a synthetic English typo correction, paired 3x crops and a preserved nickel rate curve.")


if __name__ == "__main__":
    main()
