---
name: effect-estimates
description: Plan and verify catalyst experiments from CSV, TSV or SQLite data. Estimate independent and paired contrasts, correlations and regression with explicit membership, uncertainty and reproducible figures.
---

# Effect Estimates

## 1. Inspect the source
Allow 64 model calls and 900 seconds. Reserve 120 seconds for checks and contract mapping.
Read /input/case.json, /input/task.md and the measurement dictionary. Preserve every original file.
Use separate input, work and output folders. The defaults are /input, /app/work and /app/output.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/estimate.py" --inspect
```

Review design_digest.md and design.starter.json in work. Check identifiers, units, missing codes and group order.
Distinguish independent reactors from repeated measurements and technical replicates.

## 2. Review and write the plan
Write /app/work/design.json after matching each field to the data and the requested output_contract.
Declare a primary endpoint, experimental unit, contrast direction and method before inspecting estimates.

```json
{
  "primary_source": "rates.csv",
  "column_roles": {"reactor":"identifier","catalyst":"categorical_coded","temp_K":"numeric"},
  "duplicate_policy": "retain",
  "seed": 2481,
  "derive": {"specific": "after / area"},
  "tests": [
    {"name":"activation","method":"paired_t","subject":"reactor","x":"after","y":"before"},
    {"name":"trend","method":"spearman","x":"temp_K","y":"specific"}
  ],
  "bind": {
    "report": "interpretation.md",
    "paired_effect": "$analyses.activation.difference",
    "correlation": "$analyses.trend.r"
  }
}
```

For SQLite set table or one read-only sql projection. Order rows by a stable key. Supply a committed snapshot.
Use mirror or mirror_sql for another representation of the same cohort. Reconcile row multiplicities.
An opposite-format file is checked automatically when it is the only possible mirror.
Use missing_y for documented sentinel strings. Keep measured zeros. Undefined ratios remain missing.
Declare integer class codes as categorical_coded. Use numeric for measured levels and identifier for IDs.
Undeclared integers with two to six levels prompt a warning. Review their spacing before interpreting a slope.
For independent groups specify group, ordered string levels and y. The first group defines the positive direction.
Choose welch_t, student_t or mann_whitney for two levels. For more levels use anova, welch_anova or kruskal.
Use fisher or chi_square with a string event. Sparse expected cells trigger a documented Fisher fallback.
For paired_t or wilcoxon specify subject and x minus y, or subject, group, ordered levels and y for long data.
For pearson and spearman supply numeric x and y. Rank-based Fisher z intervals are approximate.
For ols inspect HC3 uncertainty, Cook's distances above 4/n, the deletion refit and quadratic RESET.

## 3. Estimate and recheck
Run the reviewed plan, then independently check the evidence with the same original inputs.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/estimate.py"
python3 -B "$BASE/scripts/recheck.py"
```

Compare raw_snapshot.csv with cleaned.csv. Inspect blank unavailable cells and preserved zeros.
Review row_quality.csv, audit.csv and members.csv before interpreting group denominators.
Tukey fences use 1.5 times the IQR. Absolute Modified-Z above 3.5 flags observations for review.
Match descriptives.csv and posthoc.csv to analysis_evidence.json, assumptions.json and figures/*.svg.
Pairwise probabilities receive Holm adjustment within each omnibus analysis. Review primary Holm values separately.
Check interpretation.md and findings.json. Retain repeated rows unless the reviewed policy specifies exact.
Use --auto only for a requested exploratory profile. Return to a reviewed plan for inference.

## 4. Finalize verified values
Read output_contract_check.needs_agent_mapping. Supply outstanding top-level fields as a JSON object in work.
Use this command when a value needs mapping. Keep the same sources, design and verified release.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/estimate.py" --finalize-values /app/work/contract_values.json
```

Check result.json for completed status, contract_valid, sources, warnings and artifacts.
A nonempty allowed_files list restricts publication. Other evidence remains in work.
Retain reproduce.py. See guides/domain.md and guides/contract.md for analysis choices and replay.

| Finding | Action |
|---|---|
| Range flag or possible category | Check the source and retain the advisory. |
| Missing pair member | Review exclusions and report the complete-pair count. |
| Missing file, invalid estimate or altered evidence | Review the partial result, repair and recheck. |
| Mirror disagreement or active database journal | Reconcile the snapshot and rerun the audit. |
