# Choices for reaction measurements

## Establish the experimental unit

Independent reactors can support an independent contrast. Repeated aliquots from one reactor do not add independent reactors. Keep the reactor code even when measurement values coincide. Treat a catalyst number as a group unless its numerical scale has a scientific interpretation.

For paired measurements, use `x` as the first condition and `y` as the second. Wide data may supply a unique `subject`. Long data require `subject`, `group`, two ordered string `levels` and one numerical `y`. A repeated subject-phase combination blocks pairing. Missing phases are excluded with their row numbers. The paired mean interval describes the mean of the within-reactor differences. The signed-rank p-value tests a different estimand under symmetry. It omits exact zeros, assigns average ranks and uses an exact sign distribution through 50 nonzero differences. Larger sets use a tie-adjusted normal approximation.

## Declare units and transformations

Use `derive` as an ordered mapping, for example `{"specific":"rate / area","change":"after - before","band":"bin(temp_K, 300, 320)"}`. Cut points belong to the higher bin. The output starts at zero. Arithmetic, comparisons, conditional expressions, `abs`, `round`, `sqrt`, `log`, `log10`, `exp`, `min` and `max` are available. Unavailable operands, invalid logarithms and zero denominators yield missing cells. Match column names exactly. Use SQL aliases for headers containing spaces. A dotted name can only read a literal field.

Inspect missingness and replicate identity before choosing a policy. `retain` keeps exact repeats in the primary run and fits a second analysis with first occurrences only. `exact` reverses these roles. Source row numbers stay fixed across runs. The alternative fit stays outside Holm adjustment.

## Check the evidence

Use column_roles to mark identifiers, measured numeric columns and categorical codes. An undeclared column with two to six integer levels may encode experimental conditions. Review its scale before interpreting OLS or correlation. Each analysis retains its own source rows. For long pairs, each plotted difference identifies both records. For a binary response, the plotted value is one for the declared event and zero for the observed alternative.

A multi-group analysis creates one pairwise Holm family per endpoint. ANOVA variants use pairwise Welch tests with mean differences and unadjusted 95% intervals. Kruskal comparisons use two-sided Mann-Whitney probabilities. The mean gap beside a rank test is descriptive. An analysis without group contrasts produces a header-only posthoc.csv.

## Interpret estimates

| Scientific question | Method | Reading |
|---|---|---|
| Mean activity contrast | `welch_t` or `student_t` | Use Student's test only with a justified common variance. |
| Independent ranks | `mann_whitney` | Report the rank-biserial direction. |
| Several catalyst families | `anova`, `welch_anova` or `kruskal` | A global test does not locate a pairwise difference. |
| Matched activation | `paired_t` or `wilcoxon` | Name the order and count complete pairs. |
| Linear or monotone relation | `pearson` or `spearman` | Fisher z limits require four rows and are approximate for ranks. |
| Binary yield target | `fisher` or `chi_square` | Specify the event and report absolute risk difference with the odds ratio. |
| Rate versus temperature | `ols` | Inspect the HC3 slope, high-influence refit and RESET diagnostic. |

The legacy `two` and `multi` methods include both mean and rank tests in one Holm family. Named methods contribute only the selected primary test. `binary` retains Fisher inference. `welch` and `hc3` remain accepted. Shapiro, Levene, influence checks and sensitivity analyses do not choose the primary test.
