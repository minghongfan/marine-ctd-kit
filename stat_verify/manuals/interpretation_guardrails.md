# Scientific Interpretation Guardrails (`ctd-stat-verify`)

Oceanographic and marine biogeochemical inference requires disciplined language that separates
computed evidence from unverified physical or causal claims. Every `report.md` and finalized
summary produced with `ctd-stat-verify` MUST follow these seven guardrails:

1. **Zero Substituted Benchmark Numbers**:
   Report ONLY numbers computed directly from the ingested dataset. Never substitute memorized
   statistics or variable descriptions from classic machine-learning datasets (such as Concrete
   Compressive Strength, Iris, Wine, or Boston Housing). `tools/reverify_ctd.py` actively checks
   both numerical fidelity against raw sources and classic dataset contamination.

2. **Non-Significance (`p >= alpha`) Is Not Equivalence**:
   Failing to reject the null hypothesis (e.g., `p = 0.24` comparing Pacific vs Southern Ocean
   aragonite saturation `Omega_arag`) indicates insufficient statistical evidence to conclude a
   difference at level `alpha`, NOT proof that the basins are identical or equivalent. Always cite
   the confidence interval width to show which effect magnitudes remain compatible with the data.

3. **Mean Confidence Interval vs Individual Observation Range**:
   A 95% confidence interval for the mean (e.g., dissolved oxygen `212.4` to `224.8 umol/kg`)
   quantifies uncertainty in the group mean estimate, NOT the range within which 95% of individual
   CTD bottle casts fall. Report IQR, min/max, or SD when describing individual cast spread.

4. **Rank-Based Tests Are Not Automatic Median Tests**:
   Mann-Whitney U, Kruskal-Wallis H, and Wilcoxon signed-rank tests assess stochastic dominance,
   rank-sum differences, or symmetry of paired differences around a pseudomedian. Do NOT state
   that a significant rank test proves a difference in sample medians unless group distributions
   demonstrably share the same shape and scale. Pair rank p-values with Hodges-Lehmann shifts and
   rank-biserial correlations.

5. **Association Is Not Causation**:
   Significant Pearson/Spearman correlations or OLS regression slopes (e.g., dissolved oxygen vs
   nitrate or potential temperature `theta`) measure statistical association within the sampled
   water column. Causal biogeochemical mechanisms (remineralization, ventilation, water-mass
   mixing) require physical/experimental identification beyond a cross-sectional table.

6. **Row Independence Is Always Unverified From a Table Alone**:
   `assumptions.json` and `report.md` ALWAYS record
   `"row_independence": "unverified_from_table_alone"`. CTD rosette casts collect multiple Niskin
   bottles along the same vertical profile, and adjacent stations along a transect exhibit spatial
   and hydrographic autocorrelation. Naive standard errors can understate uncertainty when
   clustering exists.

7. **Honest Disclosure of Exploratory Screens & Unsupported Models**:
   - When no explicit `plan.json` questions are provided, disclose clearly that outputs represent
     an exploratory screen.
   - When a prompt asks for a model outside the verified 15-method scope (e.g., linear mixed
     models for nested cast-level random intercepts, GAM smooths over depth, Cox survival models,
     or Bayesian hierarchical models), state the limitation explicitly with `status: "unsupported"`
     rather than silently fitting an inappropriate OLS or ANOVA model.
