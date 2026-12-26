---
name: plot-evidence
description: Create scientific plots from CSV, TSV or SQLite measurements and verify the exported geometry, units, uncertainty, sample counts and source rows. Use for catalyst comparisons, distributions, time courses and associations.
---

# Plot Evidence

## 1. Inspect the measurements

Read /input/task.md, case.json and the measurement dictionary. Keep the source read-only.
Allow up to 64 calls and 900 seconds including calibration. Use /app/work for the
specification and /app/output for the verified release.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/draw.py" --inspect
```

Open figure_digest.md and figure.starter.json in work. Confirm source hashes,
experimental units, catalyst codes, feed and conditions against the work order.

## 2. Write /app/work/figure_spec.json

Use task.md to choose the question, table, axes, units, caption and contract bindings.
Treat the starter as a draft. Adapt every value below to the current experiment.

```json
{
  "source": "screen.csv",
  "goal": "compare",
  "kind": "dot",
  "x": "catalyst",
  "y": "conversion_pct",
  "xlabel": "Catalyst (type)",
  "ylabel": "Conversion (%)",
  "error": "SD",
  "dpi": 320,
  "caption": "Conversion over supported nickel and copper at 350 K.",
  "bind": {"vector":"figure.svg", "preview":"figure.png", "count":"$n"}
}
```

For SQLite give the table name. Declare series for grouped numeric coordinates.
Use compare with dot or bar for group means with raw points. Name SD, SEM or 95% CI.
For distribution use strip, for trend use line and for association use scatter.
Omit error for these raw displays. Check technical repeats before interpreting intervals.
Bind only declared output keys. See guides/domain.md and guides/contract.md.

## 3. Draw and verify the release

```sh
python3 -B "$BASE/scripts/draw.py" --spec /app/work/figure_spec.json
```

This command renders the exports and recalculates the plotted measurements from the source.
Inspect figure.svg, figure.png and figure.pdf at publication size. Check legends, labels and units.
Reconcile plotted.json, audit.csv and caption.md with all included and excluded observations.
Verify group counts, interval endpoints and zero baselines. Retain report.md and reproduce.py.
Restricted files remain under work/private-evidence. Map outstanding contract values through
guides/contract.md and confirm case_id, completed status and all_present in result.json.
