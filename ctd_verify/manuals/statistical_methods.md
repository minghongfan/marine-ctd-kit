# Statistical Methods Reference (`ctd-stat-verify`)

This manual specifies the exact estimators, confidence intervals, effect sizes, assumption checks,
and sensitivity analyses implemented in `core/stat_methods.py`. Every method operates cleanly with
SciPy when installed and falls back deterministically to pure-Python stdlib mathematical
implementations on Python 3.9+.

## 1. Method Catalog (All 15 Methods)

| Method | Design / Oceanographic Example | Primary Outputs | Effect Sizes & CIs | Diagnostics & Sensitivity |
| --- | --- | --- | --- | --- |
| `describe` | Univariate summary of `O2`, `PSU`, or `Omega_arag` overall or by basin/depth zone | `n`, `n_missing`, mean, SD, SE, 95% mean CI, min/Q1/median/Q3/IQR/max, skewness, excess kurtosis | Mean 95% t-CI (precision of mean, not cast range) | Shapiro-Wilk normality; `row_independence` disclosure |
| `auto` | Assumption-driven automatic selection (NEVER p-hacking) | Both `primary` and `sensitivity` test results plus explicit `selection_basis` | Inherited from selected primary and sensitivity tests | Decided strictly by design, sample size, Shapiro-Wilk, Brown-Forsythe, or expected counts |
| `welch_t` | 2 independent basins (e.g., North Pacific vs Southern Ocean `O2`) with unequal variance tolerance | Welch `t`, Welch-Satterthwaite `df`, two-sided `p`, mean diff | 95% CI for mean diff, Hedges' `g`, Cohen's `d`, Glass's `delta` | Per-group Shapiro-Wilk, Brown-Forsythe; sensitivity: `mann_whitney` + duplicate/outlier checks |
| `student_t` | 2 independent groups under homoscedasticity | Pooled-variance `t`, `df = n1+n2-2`, two-sided `p` | 95% CI for mean diff, Cohen's `d`, Hedges' `g` | Per-group Shapiro-Wilk, Brown-Forsythe; sensitivity: `welch_t` |
| `mann_whitney` | 2 independent groups with skewed `chlorophyll_a` or small `n` | Mann-Whitney `U1`/`U2`, exact/asymptotic two-sided `p` | Hodges-Lehmann location shift + 95% CI, rank-biserial `r` | Shapiro-Wilk, Brown-Forsythe; sensitivity: `welch_t` |
| `anova` | `k >= 3` depth zones under approximate normality and equal variance | One-way `F`, `df_between`, `df_within`, `p` | `eta_squared`, `omega_squared`; Holm-Bonferroni pairwise posthoc (`posthoc.csv`) | Residual & group Shapiro-Wilk, Brown-Forsythe; sensitivity: `kruskal` |
| `welch_anova` | `k >= 3` depth zones with heteroscedastic variances | Welch heteroscedastic `F_welch`, `df1`, `df2`, `p` | Approximate `est_omega_squared`; Holm-Bonferroni pairwise Welch posthoc (`posthoc.csv`) | Residual & group Shapiro-Wilk, Brown-Forsythe; sensitivity: `kruskal` |
| `kruskal` | `k >= 3` skewed or ordinal marine strata | Tie-corrected Kruskal-Wallis `H`, `df = k-1`, `p` | `eta_squared_h`, `epsilon_squared`; Holm-Bonferroni pairwise Mann-Whitney posthoc (`posthoc.csv`) | Per-group Shapiro-Wilk, Brown-Forsythe; sensitivity: `welch_anova` |
| `paired_t` | Paired bottle/sensor readings at identical stations (e.g., Winkler `O2` vs CTD sensor `O2`) | Paired `t`, `df = n_pairs - 1`, `p`, mean diff | 95% CI of paired diff, Cohen's `dz`, Hedges' `gz` | Shapiro-Wilk on paired differences; sensitivity: `wilcoxon` |
| `wilcoxon` | Non-normal paired CTD differences | Signed-rank `W`, `W+`, `W-`, two-sided `p` | Matched-pairs rank-biserial `r`, Hodges-Lehmann pseudomedian + 95% CI | Shapiro-Wilk on paired differences; sensitivity: `paired_t` |
| `pearson` | Linear association (single pair or multi-pair family, e.g., `theta`, `O2`, `nitrate`) | Pearson `r`, `t`, `df = n-2`, `p`, Holm `p_holm` across pairs | Fisher-z 95% CI, `R^2` | Variable Shapiro-Wilk; sensitivity: `spearman` |
| `spearman` | Monotonic association (single pair or multi-pair family) | Spearman `rho`, `t`, `df = n-2`, `p`, Holm `p_holm` across pairs | Fisher-z 95% CI, `rho^2` | Variable Shapiro-Wilk; sensitivity: `pearson` |
| `chi_square` | `2x2` or `rxc` contingency tables (e.g., ocean basin x hypoxia category) | Pearson `chi2`, `df = (r-1)(c-1)`, `p`, Yates `p` (for `2x2`) | Cramer's `V`, Bergsma bias-corrected Cramer's `V` | Expected cell counts (`min_expected`, `<5` cell warning); `fisher` sensitivity for `2x2` |
| `fisher` | Exact `2x2` contingency association (e.g., upwelling event x undersaturation `Omega_arag < 1`) | Exact two-sided hypergeometric `p` | Conditional MLE odds ratio + exact Cornfield 95% CI; Risk Difference + Newcombe Wilson score 95% CI | Expected cell count report; `chi_square` sensitivity |
| `ols` | Simple or multiple linear regression (numeric + auto dummy-coded categoricals) | Coefficients, classic OLS SE/t/p/CI AND **HC3 robust SE/t/p/CI**, `R^2`, adj-`R^2`, model `F` | 95% OLS & HC3 CIs, `R^2`, adj-`R^2` | Residual Shapiro-Wilk, **Breusch-Pagan** heteroscedasticity, **Cook's D `> 4/n`** influential-point refit sensitivity, **Ramsey RESET-2** |

## 2. Assumption-Driven `auto` Policy (Zero p-Hacking)

`auto` NEVER inspects primary vs sensitivity p-values when choosing the primary estimator:
- **Two independent groups**: `welch_t` primary (`mann_whitney` sensitivity) when both groups have `n >= 5` and Shapiro-Wilk `p >= alpha`; otherwise `mann_whitney` primary (`welch_t` sensitivity).
- **`k >= 3` independent groups**: `anova` when all groups have `n >= 5`, Shapiro-Wilk `p >= alpha`, and Brown-Forsythe `p >= alpha`; `welch_anova` when normal but Brown-Forsythe `p < alpha`; `kruskal` when non-normal or small `n`.
- **Paired measurements**: `paired_t` when `n_pairs >= 5` and paired-difference Shapiro-Wilk `p >= alpha`; otherwise `wilcoxon`.
- **Bivariate numeric**: `pearson` when `n >= 5` and both variables have Shapiro-Wilk `p >= alpha`; otherwise `spearman`.
- **Categorical contingency**: `fisher` for `2x2` tables with `min_expected < 5`; otherwise `chi_square`.
- **Regression (`predictors`)**: `ols` reporting both classic OLS and HC3 robust SE/CI, highlighting HC3 primary inference whenever Breusch-Pagan `p < alpha`.

## 3. Sensitivity & Multiple-Testing Controls

- **Duplicate sensitivity**: Exact duplicate rows are RETAINED by default in `cleaned.csv`. Whenever exact duplicates exist, each statistical question is automatically re-evaluated on the deduplicated table and reported in `duplicate_sensitivity`.
- **Outlier sensitivity**: Outliers are flagged via BOTH Tukey `1.5xIQR` and Modified-Z `|M| > 3.5` in `row_quality.csv` and RETAINED in `cleaned.csv`. Whenever outliers exist, each question reports `outlier_sensitivity`.
- **Influential-point OLS refit**: Whenever any row exceeds `Cook's D > 4/n`, OLS automatically refits without those rows and reports `influential_refit_sensitivity`.
- **Family-wise error control**: Step-down **Holm-Bonferroni** adjustment is applied to all pairwise post-hoc comparisons (`k >= 3`) and all multi-pair correlation screens.
