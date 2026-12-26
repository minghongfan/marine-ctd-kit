---
name: cell-ledger
description: Clean catalysis measurements from CSV, TSV or a SQLite snapshot with cell lineage, true-zero protection, converted censor bounds and auditable duplicate decisions.
---

# Cell Ledger

## Inspect
Budget 64 model calls and 900 seconds. Leave 180 seconds for reconciliation.
Read /input/case.json, task.md, the raw table, its dictionary and any unit policy.
Keep inputs read-only. Use /app/work for the recipe and /app/output for delivery.
Identify batch, film, replicate, sampling time and statistic before choosing the key.
Keep sample IDs as text. Preserve leading zeros and distinguish batches and lots.
Use one wide CSV, TSV or committed SQLite snapshot. For SQLite specify relation.
Use UTF-8 or BOM-marked UTF-16 for text. Review header repairs and quoted fields.
Keep published means, dispersions and replicate observations distinct.

## Freeze the recipe
Use --inspect on normalize.py for recipe_digest.md and recipe.starter.json in work. Inputs and releases stay unchanged.
Write /app/work/recipe.json. Replace column names and limits with documented values.
```json
{
  "table": "assay.csv",
  "identity": ["batch", "film"],
  "missing_codes": ["NA", -999],
  "allow_zero_as_missing": false,
  "dedup": "exact",
  "measures": {
    "heat": {"from":"mW","to":"W","places":8,"lod":"0.01","uloq":"400"},
    "temperature": {"from":"K","to":"C","places":2,"range":[0,120]}
  },
  "bind": {"samples":"clean.csv","count":"$coordinates"}
}
```
Use normalized column names. Include all batch and lot keys in identity.
Use one declared source unit per measure. Match prefixes and exponents exactly.
Set places for display only. Use the same from and to for unchanged units.
Supply lod and uloq in source units. Set range limits in target units.
A configured zero code is ignored unless allow_zero_as_missing is explicitly true.
Match bind to the contract. Remove example bindings when the contract has no such keys.
Use $states, $classes or $destinations to expose computed summary fields.

## Normalize
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/normalize.py"
```
Read repairs.csv for BOM, invisible characters, fullwidth text, scientific notation and spacing.
Check ledger.csv against one-based records and columns. The header is record one.
The five classes are measured, zero, missing, censored and invalid.
Use state for finer distinctions between blank, NA, ND, sentinels, bounds and intervals.
Read exact before display. Half-even rounding can display a positive value as zero.
A temperature offset applies to the center and endpoints. Spread uses the scale alone.
Read each *_bound with *_operator. Never substitute a limit for a measured value.
Keep ambiguous dates as written. Check warnings before interpreting ranges or dates.

## Inspect repeats
The default exact policy compares unrounded values and spreads within each key and field.
Exact repeats collapse. Discordant cells remain separate in conflicts.csv.
Use most_complete for a documented whole-row preference. A stable textual tie-break preserves order invariance.
Use {"policy":"authority","column":"origin","order":["signed","draft"]} as dedup for a ranked source.
Use hold to quarantine every repeated key. Never average conflicting readings.
Review row_lineage.csv and selected_record in ledger.csv before interpreting clean.csv.
Preserve unselected coordinates in the audit even when a winning row exists.

Read the missing, duplicates, anomalies and mismatches ledgers separately.
Tukey fences use 1.5 times the interquartile range. Absolute Modified-Z above 3.5 flags possible outliers.
Review flagged observations without automatic deletion.

## Reconcile
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/reconcile.py"
```
This replays raw coordinates, checks exact inverse conversions and compares delivered artifacts.
Review report.md, summary.json and the input fingerprints. Keep reported warnings separate from uncertainty.

| Finding | Action |
| --- | --- |
| Ambiguous date or soft range flag | Preserve the reading, keep the warning and review its context. |
| Conflicting repeats | Inspect conflicts.csv and the authority policy. |
| Missing source, invalid unit, altered evidence or broken contract | Exit 2 leaves partial status. Repair and rebuild. |

On exit 0 check completed and all_present in result.json.
Keep full evidence by default. An explicit allowed_files list moves excluded evidence to work.
Use reproduce.py with the original inputs and a new destination to replay the recipe.
See guides/domain.md for unit examples and guides/contract.md for release checks.

## Complete the contract
Rebuild drafts in the same destination. Review needs_agent_mapping when a contract field remains unresolved.
Supply a JSON object of verified top-level values with --finalize-values /app/work/contract_values.json.
Use the same input, work and output directories. A changed source or artifact requires a fresh verification.
