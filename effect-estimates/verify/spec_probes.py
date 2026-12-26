import sys; sys.dont_write_bytecode = True
"""Exercise effect estimates against six local catalyst data faults."""
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tests"))
from test_extensions import ExtendedDesign


def challenge(case, fault):
    if fault == "unpaired observation":
        case.inputs.write_bytes(case.inputs.read_bytes().replace(b"3.2,2", b"NA,2"))
    if fault == "duplicated assay":
        original = case.inputs.read_bytes()
        case.inputs.write_bytes(original+original.splitlines(keepends=True)[1])
        case.plan["duplicate_policy"] = "exact"
    if fault == "unauthorized expression":
        case.plan["derive"] = {"specific":"rate.__class__"}
        state = case.run_model(code=2)
        case.assertTrue(state["uncertainty"])
        return
    case.run_model()
    target = case.out/"findings.json"
    values = json.loads(target.read_bytes())
    paired = values["analyses"]["paired_t"]
    if fault == "unpaired observation":
        case.assertEqual(paired["n"], 5)
        case.assertIn([1, "incomplete pair"], paired["exclusions"])
    elif fault == "duplicated assay":
        case.assertEqual(paired["n"], 6)
        case.assertEqual(json.loads((case.out/"duplicates.json").read_bytes())[0]["first"], 1)
    else:
        if fault == "inflated paired n":
            paired["n"] += 1
        elif fault == "reversed rate correlation":
            values["analyses"]["pearson"]["r"] *= -1
        elif fault == "narrowed interval":
            limits = values["analyses"]["spearman"]["ci95"]
            limits[1] = (limits[0]+limits[1])/2
        target.write_bytes(json.dumps(values, allow_nan=False).encode())
        state = case.run_model(False, code=2)
        case.assertTrue(state["uncertainty"])
        return
    case.run_model(False)


def main():
    for fault in ("unpaired observation", "duplicated assay", "unauthorized expression",
                  "inflated paired n", "reversed rate correlation", "narrowed interval"):
        case = ExtendedDesign()
        try:
            case.setUp()
            challenge(case, fault)
        finally:
            case.doCleanups()
        print("PASS", fault)
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
