import sys; sys.dont_write_bytecode = True
"""Six offline challenges to catalyst assay normalization and reconciliation."""
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tests"))
from test_cells import AssayLedger, write_rows


def challenge(case, fault):
    records = [["Ni", "0001", "0", "298.15", "<0.001"], ["Ni", "0002", "0.001", "300", "0.018"]]
    if fault == "zero sentinel":
        case.recipe["missing_codes"] = ["0", "0.0"]
    if fault == "incompatible units":
        case.recipe["measures"]["temperature"]["to"] = "mg/L"
    if fault == "subprecision conflict":
        records.append(["Ni", "0002", "0.002", "300", "0.018"])
    if fault == "ambiguous date":
        case.header.append("date")
        for record in records:
            record.append("02/03/2025")
    (case.work/"recipe.json").write_bytes(json.dumps(case.recipe).encode())
    write_rows(case.table, [case.header, *records])
    if fault == "incompatible units":
        case.invoke(success=False)
        state = json.loads((case.out/"result.json").read_bytes())
        case.assertIn("units", str(state["uncertainty"]))
        return
    case.invoke()
    if fault == "zero sentinel":
        case.assertEqual(case.rows("ledger.csv")[0]["classification"], "zero")
    elif fault == "subprecision conflict":
        case.assertEqual(len(case.rows("conflicts.csv")), 2)
        case.assertEqual(len(case.rows("mismatches.csv")), 2)
    elif fault == "ambiguous date":
        state = json.loads((case.out/"result.json").read_bytes())
        case.assertIn("AMBIGUOUS_DATE", str(state["warnings"]))
        case.assertEqual(case.rows("clean.csv")[0]["date"], "02/03/2025")
    else:
        target = case.out/("clean.csv" if fault == "invented censor value" else "ledger.csv")
        data = target.read_bytes()
        if fault == "invented censor value":
            case.assertEqual(case.rows("clean.csv")[0]["salt"], "")
            data = data.replace(b",,1.000,", b",0.5,1.000,")
            if data == target.read_bytes():
                import csv
                rows = case.rows(target.name)
                rows[0]["salt"] = "0.5"
                with target.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.DictWriter(stream, list(rows[0]), lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(rows)
                data = target.read_bytes()
        else:
            data = data.replace(b"0001", b"0009")
        target.write_bytes(data)
        case.invoke("reconcile", success=False)
        return
    case.invoke("reconcile")


def main():
    faults = ["zero sentinel", "incompatible units", "subprecision conflict", "ambiguous date",
              "invented censor value", "swapped film identity"]
    for fault in faults:
        case = AssayLedger()
        try:
            case.setUp()
            challenge(case, fault)
        finally:
            case.doCleanups()
        print("PASS", fault)
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
