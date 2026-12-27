import sys; sys.dont_write_bytecode = True
"""Six offline fault injections on a synthetic catalyst-rate panel."""
import hashlib
import json
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise SystemExit("Install Pillow for the figure probes") from exc

BIN = Path(__file__).resolve().parents[1]/"scripts"


def write(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode())


def figure(path, title, damaged=False):
    image = Image.new("RGB", (480, 220), "white")
    draw = ImageDraw.Draw(image)
    draw.text((35,18), title, fill="black")
    draw.line([(20,60),(20,196),(455,196)], fill="#37465b", width=2)
    points = [(41,180),(120,111),(290,75),(427,60)]
    draw.line([(x,240-y) for x,y in points] if damaged else points, fill="#014c75", width=6)
    image.save(path)


def main():
    passed = 0
    with case_scratch() as tmp:
        src, work, out = [Path(tmp)/name for name in ("source","work","out")]
        src.mkdir()
        work.mkdir()
        write(src/"case.json", dict(case_id="Ni-foil", target_language="en",
              output_contract={"figure":{"value":"figure.png"}, "labels_check":{"value":"labels_check.json"}}))
        write(src/"font_rules.json", {})
        write(src/"capability_scope.json", {})
        (src/"task.md").write_bytes(b"Correct Rate and retain the nickel reaction temperature.")
        figure(src/"original.png","Rtae at 320 K")
        figure(work/"edited.png","Rate at 320 K")
        figure(work/"redrawn.png","Rate at 320 K", damaged=True)
        mark = {"tag":"ni","was":"Rtae at 320 K","print":"Rate at 320 K","box":[25,10,140,30]}
        plan = {"route":"G","scenario":"targeted_typo","marks":[mark]}
        write(work/"lettering.json", plan)

        def run(script, *args, want=0):
            result = subprocess.run([sys.executable, "-B", BIN/script,"-i",src,"-w",work,"-o",out,*args],
                                    capture_output=True)
            if result.returncode != want:
                raise AssertionError((script,args,result.returncode,result.stderr))

        def reject(script, *args, reason):
            nonlocal passed
            run(script, *args, want=2)
            data = json.loads((out/"result.json").read_bytes())
            if data["status"] != "partial" or reason not in str(data["uncertainty"]):
                raise AssertionError((reason, data))
            passed += 1

        # 1. A changed edition contradicts the English lock.
        write(work/"lettering.json", dict(plan, edition="zh"))
        reject("measure.py", "-p", reason="Edition")
        # 2. The model drops the temperature qualifier.
        write(work/"lettering.json", dict(plan, marks=[dict(mark, **{"print":"Rate"})]))
        reject("measure.py", "-p", reason="condition")
        write(work/"lettering.json", plan)
        run("measure.py", "-p")
        # 3. A redrawn curve changes no planned lettering.
        before = (out/"result.json").read_bytes()
        run("proofread.py", "--native-edit","redrawn.png","--audit-only",want=2)
        review = json.loads((work/"pixel_audit.json").read_bytes())
        if review["ok"] or "Non-target structure" not in str(review["issues"]) or before != (out/"result.json").read_bytes():
            raise AssertionError("The audit did not isolate the redraw")
        passed += 1
        record = {"digest":hashlib.sha256((work/"edited.png").read_bytes()).hexdigest(),
                  "edition":"en","canvas_review":"human","readings":[
                      {"tag":"ni","via":"human","observed_text":"Rate at 320 K"}]}
        # 4. A stale bitmap signature must be detected and excluded from visual evidence.
        write(work/"observations.json", dict(record, digest="0"*64))
        run("proofread.py","--native-edit","--attest")
        stale = json.loads((out/"result.json").read_bytes())
        if (stale["status"] != "needs_review" or not stale["all_present"] or stale["visual_verified"]
                or not stale["contract_valid"] or not stale["uncertainty"]
                or "STALE_READBACK" not in str(stale["warnings"])):
            raise AssertionError("A stale visual claim was accepted or blocked delivery")
        passed += 1
        # 5. A transcription changes an operating condition.
        write(work/"observations.json", dict(record, readings=[
            {"tag":"ni","via":"human","observed_text":"Rate at 302 K"}]))
        run("proofread.py","--native-edit","--attest")
        check = json.loads((out/"labels_check.json").read_bytes())
        if (check["verified_count"] or check["visual_verified"] or check["all_verified"]
                or check["checks"][0]["observed_text"] != "Rate at 302 K"
                or "READBACK_DISCREPANCY" not in str(check["warnings"])):
            raise AssertionError("The transcribed temperature discrepancy was lost")
        passed += 1
        # First prove this valid release is accepted before corrupting its evidence.
        write(work/"observations.json", record)
        run("proofread.py","--native-edit","--attest")
        # 6. Substitute a source crop from a different figure.
        (work/"review-3x/source-001.png").write_bytes((work/"redrawn.png").read_bytes())
        reject("proofread.py", reason="Source crop was changed")
    print(f"SPEC PROBES: {passed}/6 passed")
    return 0 if passed == 6 else 2


if __name__ == "__main__":
    sys.exit(main())
