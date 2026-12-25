# Join Cardinality, Cleaning Ledgers & Dual-Track Statistics Rules

## 1. Join Cardinality Guard (`core/ingest_join.py`)

Before executing any join step between `left` and `right` on key column(s) `K`:

1. Count non-null key multiplicities on both tables: `left_max = max(count_left(k))` and `right_max = max(count_right(k))`.
2. Classify observed cardinality:
   - `1:1`: `left_max <= 1` and `right_max <= 1` (permitted)
   - `1:m`: `left_max <= 1` and `right_max > 1` (permitted)
   - `m:1`: `left_max > 1` and `right_max <= 1` (permitted)
   - `m:m`: `left_max > 1` and `right_max > 1` (**strictly refused** with `JoinCardinalityError`)
3. If `expected_cardinality` is specified in the join plan and disagrees with `observed_cardinality`, raise `JoinCardinalityError`.
4. Record `unmatched_left_count`, `unmatched_right_count`, sample unmatched keys, and `output_rows` in `join_audit.json`.

## 2. Read-Only SQLite Security Contract

SQLite sensor archives are opened strictly with:
- URI `file:<encoded_path>?mode=ro&immutable=1`
- `PRAGMA query_only = ON`
- `conn.set_authorizer(...)` allowing only `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`, and read-only schema PRAGMAs (`table_info`, `table_xinfo`, `index_list`, `index_info`). All writes (`INSERT`/`UPDATE`/`DELETE`), DDL (`CREATE`/`DROP`/`ALTER`), `ATTACH`/`DETACH`, and mutating PRAGMAs (`PRAGMA query_only = OFF`) are denied.

## 3. Four Transparent Quality Ledgers

Cleaning NEVER drops rows silently and NEVER substitutes `0` for missing/corrupt values:

1. **`missing`**: Blank cells and oceanographic sentinels (`NA`, `N/A`, `NaN`, `NULL`, `BDL`, `<LOD`, `-999`, `-9999`, `9999`, etc.) become `""` in `cleaned.csv`. Genuine `0` / `0.0` readings (e.g., depleted surface nitrate or zero fluorescence) are retained as numeric zeros and tracked separately in `true_zero_counts`.
2. **`invalid_numeric`**: Non-sentinel unparseable tokens in numeric columns (e.g., `sensor_err`, `14.2C`) become `""` in `cleaned.csv` and are logged verbatim in `invalid_numeric_values`.
3. **`exact_duplicate_group`**: Identical rows across all data columns receive a shared group ID (`DUP001`, ...) and `is_duplicate_extra = true` on repetitions; all rows remain in `cleaned.csv` by default while Stage 3 runs a deduplicated sensitivity check.
4. **`outlier`**: Numeric observations exceeding Tukey's `1.5 x IQR` fences (`< Q1 - 1.5*IQR` or `> Q3 + 1.5*IQR`) OR Modified Z-score `|M| = |0.6745 * (x - median) / MAD| > 3.5` are flagged with method annotations and retained in `cleaned.csv`, paired with an outlier-excluded sensitivity check in Stage 3.

## 4. Dual-Track Statistical Inference (`core/flow_stats.py`)

Every inference family pairs a parametric track with a distribution-free non-parametric track and discloses effect sizes, uncertainty intervals, and multiplicity control:

- **Two-Group Comparison**:
  - Parametric: Welch's two-sample t-test, Welch 95% CI of mean difference, Cohen's `d` and Hedges' `g`.
  - Non-parametric: Mann-Whitney U test (exact tie-corrected variance in pure-stdlib fallback; SciPy `mannwhitneyu` when installed), Hodges-Lehmann location shift, and rank-biserial correlation `r`.
- **Multi-Group Comparison (`k >= 3`)**:
  - Parametric: Classical One-way ANOVA (`F`, `p`, `eta2`) and heteroscedasticity-robust Welch ANOVA (`F`, `df1`, `df2`, `p`).
  - Non-parametric: Tie-corrected Kruskal-Wallis `H` (`p`, `epsilon2`) plus all pairwise comparisons adjusted by Holm-Bonferroni step-down correction.
- **Correlation Suite**:
  - Paired Pearson `r` and Spearman `rho`, each reported with Fisher-z 95% confidence intervals, raw `p`, and Holm-Bonferroni adjusted `p_holm`.
- **OLS Regression + HC3 + Sensitivity**:
  - Reports both classical OLS SE/t/p/95% CI AND MacKinnon-White **HC3** leverage-adjusted heteroscedasticity-consistent SE/t/p/95% CI (`w_i = e_i^2 / (1 - h_ii)^2`).
  - Diagnostics: Residual normality (Shapiro-Wilk via SciPy or Shapiro-Francia `W'` in pure stdlib), Breusch-Pagan heteroscedasticity LM test, and Cook's Distance (`D_i > 4/n`) influential-point detection with automatic refit comparison.
  - Sensitivity: Side-by-side slope and group-test stability across full retained data, exact duplicates removed, and flagged outliers removed.
