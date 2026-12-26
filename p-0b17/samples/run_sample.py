import sys; sys.dont_write_bytecode = True
import json
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
import csv
from decimal import Decimal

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

        put(src/"case.json", {"case_id":"Ni-kinetics", "output_contract":{"samples":"file", "count":"integer"}})
        (src/"task.md").write_bytes(b"Normalize the nickel assay by batch. Keep censored readings separate.")
        (src/"assay.csv").write_bytes(("batch,film,heat,temperature,date\n"
            "Ni,001,1.20×10⁻³ mW,298.15 ± 0.20 K,04/05/2025\n"
            "Ni,002,<LOD,310,2025-05-06\nNi,003,0.0,312,2025-05-06\n").encode())
        put(work/"recipe.json", {
            "table":"assay.csv", "identity":["batch","film"], "dedup":"exact", "missing_codes":[0],
            "measures":{"heat":{"from":"mW","to":"W","places":8,"lod":"0.01"},
                        "temperature":{"from":"K","to":"C","places":2}},
            "bind":{"samples":"clean.csv","count":"$coordinates"}})
        run("normalize.py")
        run("reconcile.py")
        result = json.loads((out/"result.json").read_bytes())
        with (out/"clean.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert result["all_present"] and result["count"] == 6 and result["status"] == "completed"
        assert result["warnings"][0].startswith("AMBIGUOUS_DATE")
        assert Decimal(rows[0]["heat"]) == Decimal("0.0000012") and rows[0]["temperature_spread"] == "0.20"
        assert not rows[1]["heat"] and Decimal(rows[1]["heat_bound"]) == Decimal("0.00001")
        assert rows[2]["heat_state"] == "zero"
        print("Verified 3 films, 6 cells, 1 censored reading, 1 true zero and 1 date warning.")


if __name__ == "__main__":
    main()
