import sys; sys.dont_write_bytecode = True
from guard import protect
import csv
from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from fractions import Fraction

try:
    import normalize as norm
except ImportError as exc:
    raise RuntimeError("Keep both ledger scripts together") from exc


def disk(path, columns):
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        norm.guard(reader.fieldnames == columns, "Unexpected columns in " + path.name)
        rows = list(reader)
    norm.guard(all(None not in r and None not in r.values() for r in rows), "Malformed output row")
    return rows


def confirm(row, text, rule):
    """Independently invert each reported quantity as an exact rational number."""
    normalized = norm.notation(text, rule)
    factor, offset = map(Fraction, norm.conversion(rule))
    norm.guard(row["unit"] == rule["to"], "Unit mismatch")
    if row["operator"]:
        hit = norm.CENSOR.fullmatch(normalized)
        norm.guard(hit and hit[1] == row["operator"] and not row["exact"], "Wrong censor direction")
        code = (hit[2] or "").lower()
        limit = hit[3] or rule.get(code, rule.get(code.upper()))
        if limit is not None:
            expected = norm.notation(str(limit), rule)
            norm.guard((Fraction(row["bound"])-offset)/factor == Fraction(expected), "Wrong converted bound")
        else:
            norm.guard(not row["bound"], "Invented bound")
        return
    if not row["exact"]:
        norm.guard(not row["spread"] and not row["display"], "Imputation on an excluded cell")
        return
    if row["state"] == "interval":
        hit = norm.RANGE.fullmatch(normalized)
        left, low, high, right = norm.endpoints(hit)
        norm.guard(all(v[0] == left and v[-1] == right for v in (row["exact"], row["display"])),
                   "Interval endpoint inclusion changed")
        ends = (low, high)
        for source, value, display in zip(ends, row["exact"][1:-1].split(","), row["display"][1:-1].split(",")):
            confirm(dict(row, state="number", exact=value, display=display), source, rule)
        return
    parsed = norm.READING.fullmatch(normalized)
    exact = Decimal(row["exact"])
    norm.guard(parsed and (Fraction(exact)-offset)/factor == Fraction(parsed[1]), "Inverse conversion failed")
    norm.guard((not parsed[2] and row["spread"] == "") or
               (parsed[2] and Fraction(row["spread"])/factor == Fraction(parsed[2])), "Incorrect uncertainty")
    with localcontext() as ctx:
        ctx.prec = len(row["exact"]) + 50
        rounded = exact.quantize(Decimal(1).scaleb(-rule["places"]), rounding=ROUND_HALF_EVEN)
        norm.guard(row["display"] == format(rounded, "f"), "Incorrect display rounding")


def review(args, recipe, baseline, allowed=None):
    expected = norm.artifacts(args.i, recipe, baseline)
    if allowed is not None:
        norm.guard(all(path.relative_to(args.o).as_posix() in allowed
                       for path in args.o.rglob("*") if path.is_file()), "Unlisted delivery file")
    for name, value in expected.items():
        path = norm.destination(args, allowed, name)
        same = path.read_bytes() == norm.artifact_bytes(value)
        norm.guard(same, "Replay mismatch in " + name)
    ledger = disk(norm.destination(args, allowed, "ledger.csv"), norm.FIELDS)
    recipe, sheet = norm.prepare(args.i, recipe)
    raw, clean = sheet.raw, sheet.clean
    positions = set()
    for row in ledger:
        i, j = int(row["record"])-1, int(row["column"])-1
        norm.guard((i,j) not in positions and row["raw"] == raw[i][j] and clean[0][j] == row["field"],
                   "Coordinate or raw-cell mismatch")
        positions.add((i,j))
        norm.guard(all(row[k] == str(v) for k,v in sheet.origins[i+1].items()), "Incorrect source coordinate")
        analyte, rule = norm.row_rule(recipe, clean[0], clean[i], row["field"])
        norm.guard(row["analyte"] == analyte and row["source_unit"] == rule["from"], "Wrong analyte or unit")
        confirm(row, clean[i][j], rule)
    norm.guard(len(positions) == (len(raw)-1)*len(recipe["measures"]), "Incomplete cell map")
    return expected["summary.json"], set(expected)


if __name__ == "__main__":
    sys.exit(2 if protect(lambda: norm.entry(False), rewrite=False) else 0)
