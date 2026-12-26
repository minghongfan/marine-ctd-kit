# Submission Summary: `ctd-stat-verify`

## Good Task

Marine biogeochemistry and CTD hydrography workflows regularly ingest messy shipboard bottle
cast tables and SQLite cruise archives containing missing sensor readings, corrupted numeric
tokens, exact duplicate bottle rows, extreme chlorophyll-a or oxygen anomalies, integer-coded
ocean-basin strata, and multi-question analytical requests. Producing trustworthy statistical
conclusions under Harbor task contracts requires more than calling a single test function:
agents must inspect schemas safely without mutating inputs, enforce clean data-hygiene ledgers
without silent zero-filling or silent row deletion, choose appropriate parametric or
nonparametric estimators based on assumptions rather than p-hacking, report confidence intervals,
effect sizes, post-hoc family adjustments, and sensitivity analyses, embed verifiable hashes in
publication figures, obey strict output-file allowlists and custom `result.json` schemas, and
independently re-verify every reported number directly from raw source files.

## Good Artifact

`ctd-stat-verify` packages a complete, self-contained, Python 3.9+ scientific Agent Skill with
pure-stdlib execution capability (wrapping optional scientific libraries safely so CLI tools run
without external dependencies):

- **Closed-loop workflow (`SKILL.md` + `manuals/`)**: Enforces the five-stage
  `inspect -> plan/spec -> build -> verify -> finalize` loop with dedicated reference manuals for
  statistical methodology (`manuals/statistical_methods.md`), Harbor contract and security rules
  (`manuals/contract_rules.md`), and marine science reporting guardrails
  (`manuals/interpretation_guardrails.md`).
- **Hardened I/O & Data Hygiene (`core/io_sqlite.py`, `core/quality_ledgers.py`)**:
  - Three-path `resources.yaml` discovery plus custom relative paths.
  - Defense-in-depth read-only SQLite access (`file:<path>?mode=ro&immutable=1`,
    `PRAGMA query_only = ON`, `conn.set_authorizer(...)`, and single-statement SQL validation
    allowing only `SELECT`/`WITH` and allowlisted schema pragmas).
  - Atomic writes with symlink and path-escape rejection for idempotent reruns.
  - Explicit `column_roles` overrides, AST-safe `derive` expressions (zero `eval`), blank
    preservation for missing values (never zero-filled), default exact-duplicate retention with
    sensitivity checks, and four separate row-quality ledgers (`missing`, `invalid_numeric`,
    `exact_duplicate_group`, and `outlier` via Tukey `1.5xIQR` and Modified-Z `|M| > 3.5`).
- **Complete 15-Method Statistical Engine & Visual Verification (`core/stat_methods.py`,
  `core/svg_plots.py`, `core/report_contract.py`)**:
  - Supports `describe`, assumption-driven `auto` (primary + sensitivity, never p-hacking),
    `welch_t`, `student_t`, `mann_whitney` (Hodges-Lehmann + rank-biserial `r`), `anova`,
    `welch_anova`, `kruskal` (eta-squared/epsilon-squared + Holm pairwise posthoc), `paired_t`
    (Cohen's `dz`), `wilcoxon` (matched-pairs rank-biserial + Hodges-Lehmann), `pearson` and
    `spearman` (Fisher-z CIs + Holm family adjustment), `chi_square` (`2x2` and `rxc` +
    Cramer's V + expected `<5` warnings), `fisher` (exact p-value, conditional OR CI, Newcombe
    Wilson score risk-difference CI), and `ols` (OLS & HC3 robust SE/CI, Shapiro-Wilk residuals,
    Breusch-Pagan, Cook's D `> 4/n` refit sensitivity, Ramsey RESET-2).
  - Emits all five auditable CSVs (`raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`,
    `descriptives.csv`, `posthoc.csv`), `assumptions.json` (with explicit
    `"row_independence": "unverified_from_table_alone"`), `analysis_evidence.json`, deterministic
    publication SVGs with canonical SHA-256 `data_hash`, `report.md`, `reproduce.py`, and
    Harbor dual-mode `output_contract` enforcement with `--finalize-values`.
- **Independent Verification CLI (`tools/reverify_ctd.py`)**: Independently reloads raw sources,
  re-runs cleaning and statistics, verifies SVG `data_hash`es, catches report/CSV/assumption
  tampering, and checks Harbor contract compliance.

## Good Results

Offline local verification (synthetic fixtures and fault-injection probes; no external or
official leaderboard scores are claimed):

- **Offline synthetic adversarial probes (`selftest/ocean_probes.py`)**: `OCEAN PROBES: 6/6 passed`
  (exit code `0`, zero leftover files), covering:
  1. Read-only SQLite write/DDL/ATTACH/stacked-query injection blocking vs valid `SELECT`/`WITH`/schema `PRAGMA`.
  2. AST-safe `derive` code-injection blocking vs valid oceanographic formulas and depth binning.
  3. Dirty Southern Ocean CTD data integrity (blank preservation, duplicate retention, 4 quality ledgers) plus zero-fill / dropped-duplicate tamper detection by `reverify_ctd.py`.
  4. Report p-value, SVG `data_hash`, and `row_independence` tamper detection by `reverify_ctd.py`.
  5. Harbor strict `allowed_files` routing, unmapped `needs_agent_mapping` / `contract_valid: false`, `finalize` refusal on mismatched `case_id` or missing mandatory keys, idempotent reruns, and symlink/path-escape rejection.
  6. Full 15-method Pacific/Southern Ocean CTD suite, `column_roles` integer-category override, unsupported model disclosure, assumption-driven `auto` selection, and `reverify_ctd.py` pass.
- **End-to-end offline demo (`examples/run_ocean_demo.py`)**: Runs `inspect`, `run`, `finalize`,
  `reverify_ctd.py`, and generated `reproduce.py` across synthetic CSV and SQLite CTD casts with
  exit code `0` and zero residual files.
- **Unit test suite (`tests/`)**: Verified via `python -B -m unittest discover -s tests -v` with
  all tests passing, zero failures, zero errors, and zero skips across both SciPy-assisted and
  pure-stdlib fallback paths.
