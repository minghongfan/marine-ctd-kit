import sys; sys.dont_write_bytecode = True
"""Offline catalyst-rate study. Every input and delivery is temporary."""
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"


def fixture(root):
    src, work, out = (root/name for name in ("input", "work", "output"))
    src.mkdir()
    work.mkdir()
    (src/"task.md").write_bytes(b"Compare initial rates per gram for nickel and copper catalysts.")
    case = dict(case_id="rate-031", output_contract={"report": "file", "p_value": "number"})
    (src/"case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
    samples = [(f"R{i:02d}", "Ni" if i < 8 else "Cu", 2, "ok" if i != 15 else "leak")
               for i in range(16)]
    (src/"runs.csv").write_bytes(("id,metal,mass,qc\n"+"".join(
        f"{key},{group},{mass},{qc}\n" for key, group, mass, qc in samples)).encode())
    with closing(sqlite3.connect(root/"input"/"rates.db")) as db:
        db.execute("CREATE TABLE readings(id TEXT, rate REAL, temperature REAL)")
        db.executemany("INSERT INTO readings VALUES (?,?,?)",
                       [(key, 40-i+.2*(i%3), 330+2*(i%7)) for i, (key, *_) in enumerate(samples)])
        db.commit()
    plan = dict(tables=[dict(tag="run", file="runs.csv", key="id")],
                sql_queries=[dict(tag="test", file="rates.db", key="id",
                                  sql="SELECT id, rate, temperature FROM readings")],
                derive={"specific_rate": "test.rate / run.mass"},
                qc=[dict(column="run.qc", accept=["ok"])],
                group="run.metal", outcome="specific_rate", unit="mmol/min/g", levels=["Ni", "Cu"],
                analyses=[dict(analysis_id="rate", type="group_compare", method="welch_t"),
                          dict(analysis_id="thermal", type="correlation", method="spearman",
                               x="test.temperature", y="specific_rate")],
                delivery=dict(report="analysis.md", p_value="$analyses.rate.p_value"))
    (work/"study.json").write_bytes(json.dumps(plan, allow_nan=False).encode())
    return src, work, out


def main():
    with case_scratch() as scratch:
        src, work, out = fixture(Path(scratch))
        for script in ("publish.py", "confirm.py"):
            subprocess.run([sys.executable, "-B", SCRIPTS/script, "-i", src, "-w", work, "-o", out], check=True)
        result = json.loads((out/"result.json").read_bytes())
        metrics = json.loads((out/"metrics.json").read_bytes())
        if (result["status"] != "completed" or not result["all_present"]
                or len(metrics["analyses"]["rate"]["member_keys"]) != 15
                or not (out/"plot-rate.svg").is_file() or not (out/"reproduce.py").is_file()):
            raise SystemExit("Synthetic verification failed")
        print(f'Verified 15 catalyst runs. Two-sided Welch p = {result["p_value"]:.6g}.')


if __name__ == "__main__":
    main()
