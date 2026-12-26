import sys; sys.dont_write_bytecode = True
"""Inject six independent scientific faults into an offline electrode comparison."""
import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"samples"))
try:
    from run_sample import fixture, invoke, load, require, write
finally:
    sys.path.pop(0)


def main():
    passed = 0
    with case_scratch() as folder:
        src, work, out = roots = fixture(folder)
        spec = work/"figure.json"
        plan = load(spec)

        def reject(tool, reason):
            nonlocal passed
            invoke(roots, tool, expected=2)
            result = load(out/"result.json")
            require(result["status"] == "partial" and not result["all_present"] and
                    reason in str(result["uncertainty"]), (reason, result))
            passed += 1

        # 1. An interval without a definition gives the spread no scientific meaning.
        write(spec, dict(plan, error=""))
        reject("draw.py", "Define SD")

        # 2. Two readings from the same film compete for a single reaction time.
        (src/"time.csv").write_bytes(b"catalyst,hours,efficiency\nNi,0,76.1\nNi,1,74.6\nNi,1,75.4\n")
        write(spec, dict(plan, source="time.csv", goal="trend", kind="line", x="hours",
                         series="catalyst", xlabel="Time (h)", error=None))
        reject("draw.py", "distinct ordered")
        write(spec, plan)
        invoke(roots, "draw.py")
        invoke(roots, "calibrate.py")
        original = {p:p.read_bytes() for p in out.iterdir() if p.is_file()}
        svg, record = out/"figure.svg", out/"plotted.json"

        def restore():
            for path, contents in original.items():
                path.write_bytes(contents)

        def rehash():
            data = load(record)
            data["files"][svg.name] = hashlib.sha256(svg.read_bytes()).hexdigest()
            write(record, data)

        # 3. Count the ND row as a measured copper film.
        data = load(record)
        data["groups"][1]["n"] += 1
        data["n"] += 1
        data["excluded"] = []
        write(record, data)
        reject("calibrate.py", "summary differs")
        restore()

        # 4. Move one nickel observation but update its file digest.
        tree = ET.parse(svg)
        point = tree.find(".//*[@id='readings-0']/.//{*}use")
        point.set("y", str(float(point.get("y"))+6))
        tree.write(svg, encoding="utf-8")
        rehash()
        reject("calibrate.py", "observation position")
        restore()

        # 5. Truncate the copper column at a nonzero reference and rehash the SVG.
        tree = ET.parse(svg)
        path = tree.find(".//*[@id='bar-1']/{*}path")
        changed, count = re.subn(r"([ML]\s*[-+.\deE]+\s+)([-+.\deE]+)",
                                 lambda m: m[1]+str(float(m[2])-8), path.get("d"), count=2)
        require(count == 2, "Missing baseline coordinates")
        path.set("d", changed)
        tree.write(svg, encoding="utf-8")
        rehash()
        reject("calibrate.py", "zero baseline")
        restore()

        # 6. Reclassify the missing observation in the public source ledger.
        audit = out/"audit.csv"
        require(b"missing coordinate or group" in audit.read_bytes(), "Expected one excluded row")
        audit.write_bytes(audit.read_bytes().replace(b"missing coordinate or group", b"included"))
        reject("calibrate.py", "audit.csv")
        restore()
        invoke(roots, "calibrate.py")
    print(f"SPEC PROBES: {passed}/6 passed")
    return 0 if passed == 6 else 2


if __name__ == "__main__":
    sys.exit(main())
