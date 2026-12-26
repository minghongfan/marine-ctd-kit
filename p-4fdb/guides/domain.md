# Domain rules

## Identity and measurement

Use a run or independently prepared specimen as the analysis unit. A technical repeat belongs to the same specimen. Aggregate repeated readings in a prespecified SELECT or use a composite key such as `["batch", "run"]` when the records really are distinct. Mirrors use the same keys and columns and must agree cell by cell. A second export contributes no extra observations.

For rates per catalyst mass, set `"derive": {"specific_rate": "test.rate / run.mass"}` after checking the rate and mass units. Ordered expressions can reference earlier columns. Arithmetic, numeric comparisons, conditional expressions, log, sqrt, abs and bin are available. `bin(run.temperature, 320, 340)` yields 0 below 320, 1 from 320 to below 340 and 2 from 340 upward. A zero denominator leaves the derived field missing. Record instrument failures in qc and use additional missing codes sparingly.

## Choosing an estimate

| Question | Prespecification | Interpretation |
|---|---|---|
| Independent rates | welch_t or student_t | Use the pooled test only when common variance is defensible. |
| Ranked rates | mann_whitney or kruskal | Compare distributions. A median shift needs additional shape assumptions. |
| Three or more metals | anova or welch_anova | Holm adjustment covers the pairwise tests within that family. |
| Change within specimen | paired_t or wilcoxon | Supply one row per subject and condition. Check symmetry of signed differences for Wilcoxon. |
| Rate versus temperature | pearson or spearman | Check linearity or monotonicity. Fisher z intervals are approximate, especially for ranks. |
| Adjusted rate | ols with predictors and outcome | Interpret conditional slopes. The scatter uses the first predictor. Review leverage before interpreting a sensitivity refit. |
| Binary success | fisher or chi_square | Specify the exact event string. Expected counts below five trigger Fisher. An unbounded odds ratio remains undefined. |

Each comparison follows its declared level order. In long paired data use a row key distinct from the subject key. For example, set the table key to `["sample", "phase"]`, subject to run.sample and condition to run.phase. The paired figure plots one difference per complete subject. Review missing phases and both marginal counts.

The sensitivity summary uses inclusive quartiles. It does not remove flagged observations from prespecified inference. This package assumes independent units outside declared pairs. Clustered observations, time series, censoring models and causal identification need a separate design.
