---
name: cohort-trace
description: Analyze and recheck catalyst experiments from CSV, TSV and SQLite, with traceable exclusions, statistical comparisons, diagnostics and figures.
---

# Cohort Trace

## Read the evidence

Use up to 64 calls and 900 seconds. Reserve 12 calls and 180 seconds for verification and contract mapping.
Read the actual files under /input, including case.json, task.md, dictionaries and any environment/resources.yaml.
Never substitute remembered values from familiar datasets such as Concrete, Iris or Wine.
Keep the source read-only. Use /app/work for the design and /app/output for the current release.
Use CPython 3.9 or later, NumPy and SciPy. The original two-stage summaries also work with the standard library.
Inspect the source inventory before defining an independent specimen, group order, outcome, units and quality rules.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/publish.py" --inspect
```

Read /app/work/study_digest.md and adapt /app/work/study.starter.json to the task.
Inspect the original headers and actual values before declaring types or joins.
Use one key per independent specimen or an ordered composite key for distinct batch and run combinations.
Aggregate technical repeats by a declared rule. Duplicate declared keys need reconciliation.
Declare alternate exports as mirrors with equivalent keys, columns and measurements.

## Write /app/work/study.json

Copy this example for a catalyst table with three metal codes, rate, mass, temperature and a binary activity flag.
Replace filenames and scientific variables. Map delivery fields to the actual output_contract.

```json
{
  "tables": [{"tag": "run", "file": "catalysts.csv", "key": "id"}],
  "column_roles": {"run.id": "identifier", "run.metal": "categorical_coded", "run.rate": "numeric"},
  "derive": {"specific_rate": "run.rate / run.mass"},
  "missing": ["-999"],
  "analyses": [
    {"analysis_id": "profile", "type": "describe", "outcome": "specific_rate"},
    {"analysis_id": "metal", "type": "group_compare", "method": "welch_anova", "group": "run.metal", "outcome": "specific_rate", "unit": "mmol/min/g"},
    {"analysis_id": "thermal", "type": "correlation", "method": "spearman", "x": "run.temperature", "y": "specific_rate"},
    {"analysis_id": "active", "type": "categorical", "method": "chi_square", "group": "run.metal", "outcome": "run.active"},
    {"analysis_id": "model", "type": "ols", "predictors": ["run.temperature", "run.mass"], "outcome": "run.rate"}
  ],
  "delivery": {}
}
```

Use a unique analysis_id per question. Ordered levels are strings. The first level is the reference for subtraction.
Each analysis uses its own complete records after the shared quality screen.
For an unkeyed single source the row position supplies an identity and exact duplicate records remain visible.
Declare integer class codes as categorical_coded. Use numeric for measured integers and identifier for specimen keys.
OLS and correlation retain undeclared integer variables with two to six levels and flag their spacing for review.
Use derive for ratios, differences and expressions such as bin(run.temperature, 320, 340).
An invalid numeric operand or zero divisor leaves the derived quantity missing.
Declare qc as a list of objects with column and accept. Record instrument faults separately from statistical outliers.
For an additional primary and sensitivity summary supply top-level group, outcome and unit.
The default Tukey fence multiplier is 1.5. Only the secondary summary removes strict fence violations.

## Select methods

| Type | Method | Evidence |
|---|---|---|
| describe | describe | Mean, median, sample SD and mean interval by optional group |
| group_compare | welch_t, student_t | Two independent groups, mean difference and Hedges g |
| group_compare | mann_whitney | Rank ordering, rank-biserial effect and Hodges-Lehmann shift |
| group_compare | anova, welch_anova, kruskal | Omnibus statistic, effect size and Holm pairwise tests |
| paired_compare | paired_t, wilcoxon | Complete subject differences and separate marginal means |
| correlation | pearson, spearman | Coefficient, approximate Fisher z interval and Holm family |
| categorical | chi_square | General contingency table, expected counts, degrees of freedom and Cramer's V |
| categorical | fisher | Exact binary test, odds ratio and risk difference |
| ols | ols | Simple or multiple regression, HC3 inference and sensitivity |

For paired data supply subject, condition, two ordered levels and outcome. For wide records use subject, before and after.
A repeated subject in the same condition violates the pairing design. Inspect incomplete pairs in exclusions.json.
Set event to the exact success string for a binary comparison. Sparse binary tables use Fisher's exact test.
Larger sparse tables carry a warning about asymptotic inference. Fisher requires exactly two rows and two columns.
Use method auto with a comparison, paired, correlation or categorical type for a disclosed design-based choice.
Check selection_reason and any alternative-method sensitivity. Never select the smallest observed p-value.
Inspect group Shapiro tests and Brown-Forsythe diagnostics. Review the residual and variance checks for regression.
Compare the primary coefficients with the refit after Cook's distance above 4/n. Inspect RESET-2 and leverage.

## Query committed SQLite snapshots

Use table for one named table or sql for a read-only SELECT or WITH query. Never supply a WAL or journal sidecar.
Use sql_queries entries with tag, file and sql. A key joins an extract. Unkeyed queries become separate CSV evidence.
Allowed schema PRAGMAs include table_info, table_list, index_list, foreign_key_list and database_list.
The authorizer rejects writes, schema changes, attachments and unsafe functions.

## Build and independently verify

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/publish.py" --plan /app/work/study.json
python3 -B "$BASE/scripts/confirm.py" --plan /app/work/study.json
```

Without a plan or case questions, omit --plan for an exploratory screen of the first discovered table.
The screen compares candidate groups and numeric outcomes and checks numeric associations with Holm adjustment.
Report the screen as hypothesis generation. Refine the design and rerun after reviewing its assumptions.
Inspect raw_snapshot.csv, cleaned.csv, row_quality.csv, descriptives.csv and posthoc.csv.
Read missing_cols, invalid_numeric_cols, exact_duplicate_group and outlier_flags independently.
Tukey 1.5 IQR and absolute modified Z above 3.5 flag observations without deleting them.
Read analysis_evidence.json, assumptions.json, report.md and figures. Match every point to members.csv.
Check the source hashes and the case identifier. Only a nonempty allowed_files list narrows delivery.

## Complete the contract

For a declared p_value field use a binding such as "$analyses.metal.p_value" in delivery.
If needs_agent_mapping lists custom keys, derive their values from the evidence in /app/work/contract_values.json.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/publish.py" --finalize-values /app/work/contract_values.json
```

| Finding | Action |
|---|---|
| Missing required values | Supply verified top-level fields and check the result again. |
| Disagreeing records or estimates | Inspect the join, exclusions and source hashes before rebuilding. |
| Nonfatal warnings | Report limitations alongside verified estimates. |

Confirm exit 0, completed status and all_present. Review warnings and the five checkpoints in /app/work.
Statistical significance alone establishes neither practical value nor causation. Nonsignificance cannot prove equivalence.
Mean intervals describe uncertainty in the mean. Rank tests require extra assumptions for a median interpretation.
Mixed models, survival analysis, multiple imputation, equivalence tests, mediation and causal identification require other designs.
