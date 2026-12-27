---
name: cohort-trace
description: Trace catalyst experiments and other multi-step research cohorts across CSV, TSV and SQLite. Audit cleaning, compare groups, fit models and verify reports and figures offline.
---

# Cohort Trace

## Two steps from source review to verified delivery

Cohort Trace grew out of catalyst and reactor studies. Use the same row-level provenance for other
scientific tables, paired observations and linked research cohorts. Read the task, dictionary, case
contract and original data before choosing the independent unit, group order, measurement units or exclusions.
Keep the input read-only. Use CPython 3.9+, NumPy and SciPy for inference. Matplotlib enables 320 DPI PNG.
The original linked primary and sensitivity summaries and SVG renderer can run without site packages.

1. Inspect every committed table and review the source hashes, field profiles, duplicate counts and tentative keys.
2. Save the reviewed design as /app/work/study.json and run the publisher. It independently rechecks the
   source, membership, statistics, reconciliation, figures, report and contract before issuing the result.

~~~sh
BASE=/skills/weekly-skill; [ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/publish.py" --inspect
# Review study_digest.md and adapt study.starter.json to the questions in task.md.
python3 -B "$BASE/scripts/publish.py" --plan /app/work/study.json
~~~

The starter is built from an observed nonempty table. Multiple inputs require an explicit decision on
linkage or mirrors. An empty starter means that inspection found no readable nonempty table.
Inspection leaves an existing study.json untouched. For a single source without a reliable key, omit
key to retain independent duplicate observations. A row position identifies the observation in this snapshot.
Declare a unique key or equally sized composite keys for joins. Preserve leading zeros.
Aggregate technical replicates by a scientifically justified rule before joining.

Read the stdout JSON and result.json. A verified release has exit 0, completed, all_present,
contract_valid and metrics_reconciled. Read warnings even after success. On exit 2 read uncertainty
and needs_agent_mapping. Keep all valid evidence available for review.

## Example with an unkeyed research table

Assume measurements.csv has group, x and y. The committed archive contains the same observations
in t. Here the filter matches the archive inclusion rule. The derived band does not remove any records.

~~~json
{
  "tables": [{"tag":"obs", "file":"measurements.csv"}],
  "column_roles": {"group":"categorical", "x":"numeric", "y":"numeric"},
  "cleaning_steps": [
    {"type":"filter", "column":"x", "op":"not_missing"},
    {"type":"bin", "column":"x", "thresholds":[5], "labels":["low","high"], "output":"band"}
  ],
  "analyses": [
    {"analysis_id":"avg_y", "type":"describe", "outcome":"y"},
    {"analysis_id":"strata", "type":"describe", "group":"group", "outcome":"y"},
    {"analysis_id":"rank", "type":"Spearman", "x_col":"x", "y_col":"y"}
  ],
  "reconcile_checks": [
    {"id":"overall", "file":"archive.sqlite", "sql":"SELECT AVG(y) AS m FROM t WHERE x IS NOT NULL",
     "compare":{"m":"analyses.avg_y.groups.All.mean"}, "required":true},
    {"id":"by_group", "file":"archive.sqlite", "group_column":"arm",
     "sql":"SELECT [group] AS arm, AVG(y) AS m, COUNT(y) AS n FROM t WHERE x IS NOT NULL GROUP BY [group]",
     "compare":{"m":"analyses.strata.groups.{group}.mean","n":"analyses.strata.groups.{group}.n"}}
  ],
  "report_template":"report_template.md"
}
~~~

Write the requested sections in the language of task.md. Save this example under work as
report_template.md. Use actual analysis IDs and group names.

~~~md
## 1. 清洗与统计（28 天，α=0.05）

清洗后保留 {{cleaned_rows}} 行。y 有 {{analyses.avg_y.n}} 个有效观测，均值为 {{analyses.avg_y.groups.All.mean:.4f}}。
Spearman 相关系数为 {{analyses.rank.r:.4f}}，双侧 p 值为 {{analyses.rank.p_value:.6g}}。
跨源核对通过情况为 {{reconciliation.metrics_reconciled}}。
~~~

Use a result only if it is estimable. Unknown fields and stray braces block delivery.
A fixed-point format that would erase a nonzero value falls back to six significant digits.
The publisher appends the audit tables and figures. Regenerate the report from the design if its text changes.

## Catalyst study example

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

Use a unique analysis_id per question. Type, kind and method are case-insensitive.
Use x_col/y_col, group_col/by and value/metric as aliases for x/y, group and outcome.
Add a per-question filter such as `"where":{"column":"temperature","op":">=","value":320}`.
Check requested_method, applied_method, primary_statistic_label, primary_p_value and contrast_direction.
Review the reasons for not_estimable questions. A valid secondary estimate can still be delivered.
All unavailable questions or an invalid specification stop the run. Ordered levels are strings. The first level is the reference for subtraction.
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
For Spearman with 3–9 complete pairs the two-sided p value uses exact permutations with tied midranks.
From 10 pairs onward it uses a t approximation. The Fisher z interval remains approximate.
For OLS, p_value tests the first predictor using HC3. model_p_value tests the overall conventional F statistic.
Review RMSE, MAE, adjusted R² and predictor VIF before interpreting the slopes.
Check selection_reason and any alternative-method sensitivity. Never select the smallest observed p-value.
Inspect group Shapiro tests and Brown-Forsythe diagnostics. Review the residual and variance checks for regression.
Compare the primary coefficients with the refit after Cook's distance above 4/n. Inspect RESET-2 and leverage.

## Query committed SQLite snapshots

Use table for one named table or sql for a read-only SELECT or WITH query. Never supply a WAL or journal sidecar.
Use sql_queries entries with tag, file and sql. A key joins an extract. Unkeyed queries become separate CSV evidence.
Allowed schema PRAGMAs include table_info, table_list, index_list, foreign_key_list and database_list.
The authorizer rejects writes, schema changes, attachments and unsafe functions.

## Optional independent recheck

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/confirm.py" --plan /app/work/study.json
```

Without a plan or case questions, omit --plan for an exploratory screen of the first discovered table.
The screen compares candidate groups and numeric outcomes and checks numeric associations with Holm and BH adjustments.
The automatic screen covers all pairs up to 30 numeric columns. Above that limit, prespecify questions.
Report the screen as hypothesis generation. Refine the design and rerun after reviewing its assumptions.
Inspect raw_snapshot.csv, cleaned.csv, row_quality.csv, descriptives.csv and posthoc.csv.
Read missing_cols, invalid_numeric_cols, exact_duplicate_group and outlier_flags independently.
Tukey 1.5 IQR and absolute modified Z above 3.5 flag observations without deleting them.
Read analysis_evidence.json, assumptions.json, report.md and figures. Match every point to members.csv.
Check the source hashes and the case identifier. Only a nonempty allowed_files list narrows delivery.

## Complete the contract

Pass --report-template FILE to copy a template into work. Pass --finalize-values FILE alongside --plan
to bind verified custom values during publication. The standalone mapping form below requires unchanged
inputs, design, template and published evidence. See [contract rules](guides/contracts.md) and
[selection and inference](guides/domain.md) for path restrictions, missing codes and cleaning rules.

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
