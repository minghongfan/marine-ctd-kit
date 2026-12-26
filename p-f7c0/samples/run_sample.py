import sys; sys.dont_write_bytecode = True
"""Build, calibrate and replay an isolated catalyst film comparison."""
import csv
import hashlib
import json
import math
import statistics
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
FILMS = {"Ni": [73.5, 76.1, 74.6, 75.4], "Cu": [82.2, 83.7, 84.3, 79.8, 81.5]}


def write(path, data):
    path.write_bytes((json.dumps(data, indent=2)+"\n").encode("utf-8"))


def load(path):
    return json.loads(path.read_bytes())


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def fixture(folder):
    src, work, out = [Path(folder)/k for k in ("input", "work", "output")]
    src.mkdir()
    work.mkdir()
    write(src/"case.json", {"case_id": "film-31", "output_contract": {
        "vector": "string", "preview": "string", "count": "integer", "ledger": "file"}})
    (src/"task.md").write_bytes(b"Compare film efficiencies at fixed current with measured points and SD.")
    rows = [f"{metal},{value}\n" for metal, readings in FILMS.items() for value in readings]
    (src/"raw.csv").write_bytes(("catalyst,efficiency\n"+"".join(rows)+"Cu,ND\n").encode())
    plan = dict(source="raw.csv", goal="compare", kind="bar", x="catalyst", y="efficiency",
                xlabel="Catalyst (type)", ylabel="Faradaic efficiency (%)", error="SD", dpi=320,
                caption="Faradaic efficiency of nickel and copper films at fixed current.",
                bind={"vector":"figure.svg", "preview":"figure.png", "count":"$n", "ledger":"audit.csv"})
    write(work/"figure.json", plan)
    return src, work, out


def invoke(roots, tool, *flags, expected=0):
    src, work, out = roots
    call = subprocess.run([sys.executable, "-B", SCRIPTS/tool, "-i", src, "-w", work, "-o", out, *flags],
                          capture_output=True, timeout=120)
    require(call.returncode == expected, (tool, call.returncode, call.stdout, call.stderr))


def main():
    with case_scratch() as folder:
        src, work, out = roots = fixture(folder)
        inputs = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in src.iterdir()}
        invoke(roots, "draw.py", "--inspect")
        require(not out.exists() and (work/"figure_digest.md").is_file(), "Unexpected inspection output")
        require(load(work/"figure.starter.json") == load(work/"figure.json"), "Existing plan changed")
        invoke(roots, "draw.py")
        invoke(roots, "calibrate.py")
        result = load(out/"result.json")
        require(result["status"] == "completed" and result["all_present"] and result["count"] == 9,
                "Check the release fields")
        require(result["provenance"]["input_sha256"] == inputs, "Unexpected source fingerprints")
        data = load(out/"plotted.json")
        require(data["raw_n"] == 10 and data["excluded"] == [10], "Missing reading counted as a measurement")
        for group in data["groups"]:
            values = FILMS[group["label"]]
            require(group["n"] == len(values) and math.isclose(group["mean"], statistics.mean(values)) and
                    math.isclose(group["error"], statistics.stdev(values)), "Group summary changed")
        with (out/"audit.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        require(len(rows) == 11 and rows[-1][-1] == "missing coordinate or group", "Ledger mismatch")
        replay = Path(folder)/"replayed"
        subprocess.run([sys.executable, "-B", out/"reproduce.py", "-i", src, "-o", replay],
                       check=True, timeout=150)
        for name in ("caption.md", "report.md", "audit.csv"):
            require((out/name).read_bytes() == (replay/name).read_bytes(), "Replay mismatch in "+name)
        require(load(replay/"result.json")["all_present"], "Replay failed contract verification")
    print("Verified 9 nickel and copper film measurements, one exclusion, sample SD and offline replay.")


if __name__ == "__main__":
    main()
