# Selection, quality and inference

## Define an independent observation

Choose the experimental unit before linking tables. In a catalyst study this is often an independently prepared specimen or reactor run. Aggregate technical repeats by a declared rule in a read-only SELECT. For distinct batch and run combinations use a key such as `["batch","run"]`. Keyed sources must join one to one. Blank, padded and duplicate keys stop the workflow. Text identifiers preserve leading zeros.

A single table can omit `key`. Its stable within-snapshot position distinguishes even identical rows. A mirror contributes evidence only. A keyed mirror must have the same columns, identifiers and values. An unkeyed mirror compares common-column means and an unordered collection of rows that counts every occurrence.

## Follow the sample flow

1. Start from the union of source IDs. The inner join excludes IDs missing from any required table.
2. Interpret missing codes and evaluate ordered `derive` expressions. For example, `{"specific_rate":"test.rate / run.mass"}` needs compatible units. Arithmetic, comparisons, conditional expressions, log, sqrt, abs and bin are supported. Invalid operands or division by zero leave the derived value missing.
3. Apply `qc` acceptance rules and then the ordered `cleaning_steps`. A flag alone never excludes an observation.
4. Start each analysis from that same eligible table. Apply its own `where` filters and exclude only incomplete or invalid measurements needed by that question. A missing outcome in another question has no effect on its denominator.

Missing tokens are case-insensitive after trimming. Defaults include the empty string, NA, N/A, null, none, ND, NaN, <LOD, <LOQ, <ULOQ, >ULOQ, 未检出 and numeric spellings of −999. Extend the list with `missing`. A measured zero stays zero. Use separate methods for censoring if detection limits matter scientifically.

### Cleaning example

~~~json
{
  "cleaning_steps": [
    {"type":"filter","column":"qc","op":"in","value":["ok","repeat_ok"]},
    {"type":"deduplicate","subset":["specimen","phase"],"keep":"first"},
    {"type":"impute","columns":["mass"],"strategy":"median"},
    {"type":"winsorize","columns":["temperature"],"method":"quantile","quantiles":[0.05,0.95]},
    {"type":"bin","column":"temperature","thresholds":[320,340],"labels":["low","middle","high"],"output":"band"}
  ]
}
~~~

- Filters accept `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `not_in` and `not_missing`. Missing cells fail the predicate. Numeric ordering needs finite bounds. Strings can retain leading zeros.
- Deduplication defaults to all business fields. Use `first` or `last` in source order, or `drop_all` for every member of a repeated set. Deduplicate only when the design warrants it.
- Imputation accepts `mean`, `median` and `constant` with a nonmissing `value`. Each field gains an `imputed_<column>` indicator. Derived quantities were computed earlier. A later fill does not recalculate them. Single imputation understates uncertainty in many settings.
- Winsorization uses `iqr` fences with default factor 1.5 or inclusive interpolated `quantile` limits. Bins are left-closed at each threshold. For example 320 lies in the middle band and 340 in the high band.
- The ledger records counts, IDs, thresholds and before/after summaries. The funnel suppresses adjacent equal counts while retaining every step in the ledger. A six-ID union, five matches and four QC passes yield `6 → 5 → 4`.

### Four ledgers

| File | Interpretation |
|---|---|
| raw_snapshot.csv | Original fields aligned by source ID, including unmatched records and repeated unkeyed rows |
| cleaned.csv | One row per eligible observation, with source, derived and cleaning columns. Invalid numeric cells and missing cells are blank. |
| row_quality.csv | Independent source-level missing, invalid, duplicate and outlier flags |
| descriptives.csv | Overall and grouped numeric summaries for cleaned observations |

Review integer codes and units against the dictionary. Declare `identifier`, `categorical`, `categorical_coded` or `numeric` in `column_roles`. Tukey fences and absolute modified Z above 3.5 flag possible outliers. The optional primary/sensitivity summary screens only its secondary population. It uses inclusive quartiles and strict fence violations, leaving groups of fewer than four unchanged.

## Interpret the estimates

| Question | Method and interpretation |
|---|---|
| Independent measurements | Welch allows unequal variances. Use Student's pooled test only with defensible common variance. Ordered levels give first minus second. |
| Ranked measurements | Mann–Whitney compares stochastic ordering. A median-shift interpretation needs shape assumptions. |
| Several groups | ANOVA, Welch ANOVA and Kruskal–Wallis report omnibus evidence. Pairwise follow-ups use Holm within family. |
| Paired change | Supply subject and two ordered conditions or wide before/after fields. Check signed-rank symmetry. Marginal means can include incomplete subjects. |
| Correlation | Pearson measures linear association. Spearman uses tied midranks. At 3–9 complete pairs, count labelled permutations whose absolute rank score reaches the observed magnitude. From 10 pairs use a two-sided t approximation. Fisher z intervals remain approximate. |
| Adjusted outcome | OLS uses HC3 coefficient inference. The primary p value belongs to the first predictor. The conventional model F test has a separate p value. Review RMSE, MAE, adjusted R², VIF, Breusch–Pagan, RESET-2 and the refit excluding Cook's D above 4/n. |
| Categorical outcome | Declare the event string. Sparse binary cells trigger Fisher. Larger tables retain chi-square with a warning. Fisher requires 2 × 2. Event-rate plots use Wilson intervals. |

A valid but sparse or constant secondary question may be `not_estimable`. Read its reason. Illegal dimensions, malformed declarations and a wholly unestimable request stop delivery. The exploratory screen covers at most 30 numeric features and 900 group–feature combinations, with Holm and Benjamini–Hochberg adjustments over estimable screen tests. It generates hypotheses. Confirm promising findings on independent data.

A table alone cannot establish row independence, practical importance or causality. Clustered observations, time series, censoring, formal equivalence and multiple imputation require separate designs.
