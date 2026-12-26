import sys; sys.dont_write_bytecode = True
"""Generate synthetic reaction measurements, execute the full workflow and replay it offline."""
import json
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


def main():
    scripts = Path(__file__).resolve().parents[1]/"scripts"
    with case_scratch() as scratch:
        src, work, out, replay = [Path(scratch)/name for name in ("inputs", "work", "release", "replay")]
        src.mkdir()
        work.mkdir()
        (src/"case.json").write_bytes(json.dumps({"case_id": "Ni-kinetics", "output_contract": {
            "report": "file", "paired_effect": "number", "correlation": "number"}}, allow_nan=False).encode())
        (src/"task.md").write_bytes(b"Compare post-activation rate with baseline in matched reactors.")
        (src/"rates.csv").write_bytes(b"reactor,catalyst,after,before,area,temp_K\n"
                                      b"R1,1,6.4,5.2,2,309.6\nR2,1,5.1,5.4,1.9,302.2\n"
                                      b"R3,1,7.1,5.9,2.1,315.8\nR4,1,6.6,6.1,2,307.8\n"
                                      b"R5,2,8.2,6.9,2.6,306.5\nR6,2,8.7,7.2,2.5,317.2\n"
                                      b"R7,2,9.3,7.1,2.3,322.1\nR8,2,7.1,NA,2.4,311.1\n")
        subprocess.run([sys.executable, "-B", scripts/"estimate.py", "--inspect",
                        "-i", src, "-w", work, "-o", out], check=True)
        if out.exists() or not (work/"design.starter.json").is_file():
            raise RuntimeError("Inspection must write only in work")
        design = dict(primary_source="rates.csv", derive={"specific": "after / area"},
                      column_roles={"reactor":"identifier","catalyst":"categorical_coded"},
                      tests=[dict(name="activation", method="paired_t", x="after", y="before", subject="reactor"),
                             dict(name="trend", method="spearman", x="temp_K", y="specific")],
                      bind={"report": "interpretation.md", "paired_effect": "$analyses.activation.difference",
                            "correlation": "$analyses.trend.r"})
        (work/"design.json").write_bytes(json.dumps(design, allow_nan=False).encode())
        for script in ("estimate.py", "recheck.py"):
            subprocess.run([sys.executable, "-B", scripts/script, "-i", src, "-w", work, "-o", out], check=True)
        result = json.loads((out/"result.json").read_bytes())
        if result["status"] != "completed" or not result["all_present"]:
            raise RuntimeError("The sample failed contract verification")
        subprocess.run([sys.executable, "-B", out/"reproduce.py", "-i", src, "-o", replay], check=True)
        for name in ("findings.json","raw_snapshot.csv","cleaned.csv","row_quality.csv","descriptives.csv",
                     "posthoc.csv","assumptions.json","analysis_evidence.json","figures/activation.svg",
                     "figures/trend.svg"):
            if (out/name).read_bytes() != (replay/name).read_bytes():
                raise RuntimeError("Replay differed from the first estimate in " + name)
        print(f"Verified seven matched reactors and eight rate measurements. "
              f"Mean change {result['paired_effect']:.4f}, Spearman r {result['correlation']:.4f}.")


if __name__ == "__main__":
    main()
