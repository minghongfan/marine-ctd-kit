import sys; sys.dont_write_bytecode = True
"""Six synthetic catalyst-study faults. Every fixture lives in disposable scratch space."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"scripts"), str(ROOT/"samples")]
try:
    import confirm
    import roster
    import source_tools
    import workflow
    from run_sample import fixture
finally:
    del sys.path[:2]


def rejected(name, action, message):
    try:
        action()
    except ValueError as exc:
        if message.lower() in str(exc).lower():
            print("PASS", name)
            return
        raise AssertionError(f"{name} rejected for an unrelated reason: {exc}") from exc
    raise AssertionError(f"{name} was accepted")


def main():
    with workflow.scratch() as root:
        src, work, out = fixture(root.resolve())
        case = roster.read_json(src/"case.json")
        plan = roster.read_json(work/"study.json")
        args = SimpleNamespace(i=src, w=work, o=out)
        original = roster.snapshot(src)
        subprocess.run([sys.executable, "-B", ROOT/"scripts"/"publish.py",
                        "-i", src, "-w", work, "-o", out], check=True)
        def replay():
            return confirm.inspect(args, case, plan, original)
        replay()
        rejected("attempted catalyst table deletion",
                 lambda: source_tools.select_rows(src/"rates.db", sql="DROP TABLE readings"), "read-only")
        projected = dict(tag="test", file="rates.db", key="id",
                         sql="SELECT a.id, b.rate FROM readings a CROSS JOIN readings b")
        rejected("multiplied rate records",
                 lambda: roster.assemble(src, dict(plan, sql_queries=[projected])), "Duplicate identifier")
        saved = out/"analysis_evidence.json"
        raw = saved.read_bytes()
        for field, label in (("p_value", "fabricated nickel effect"), ("ci_half_width", "narrowed rate interval"),
                             ("n", "inflated reactor count")):
            evidence = json.loads(raw)
            estimate = evidence["analyses"]["rate"]
            estimate[field] = estimate[field]/2 if field != "n" else estimate[field]+5
            saved.write_bytes(json.dumps(evidence, allow_nan=False).encode())
            rejected(label, replay, field)
            saved.write_bytes(raw)
        figure = out/"figures"/"rate.svg"
        svg = figure.read_bytes()
        altered = svg.replace(b'data-member="R00"', b'data-member="R15"', 1)
        if altered == svg:
            raise AssertionError("No rate point available for substitution")
        figure.write_bytes(altered)
        rejected("leaking reactor substituted into rate plot", replay, "Plot membership")
        if roster.snapshot(src) != original:
            raise AssertionError("An input changed")
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
