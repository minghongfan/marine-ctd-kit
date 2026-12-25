# `ctd-stat-verify`

Production-grade scientific Agent Skill for reproducible statistical verification of **Marine
Biogeochemistry, CTD Hydrography, and Deep-Sea Observation** datasets (Pacific and Southern Ocean
CTD bottle casts, dissolved oxygen `O2`, practical salinity `PSU`, potential temperature `theta`,
chlorophyll-a, nitrate, aragonite saturation `Omega_arag`, depth zones, and ocean basins).

## Key Capabilities

- **Closed-Loop CLI (`tools/run_ctd_stats.py`)**:
  - `inspect`: Read-only reconnaissance (always exits `0`), discovers all three `resources.yaml`
    paths plus relative custom paths, profiles CSV/TSV/JSON/SQLite attachments, writes
    `ctd_digest.md` and `plan.starter.json`.
  - `run`: Executes data-hygiene ledgers, `column_roles`, AST-safe `derive`, 15 statistical
    methods, deterministic SVG plots with embedded SHA-256 `data_hash`, `report.md`,
    `reproduce.py`, and Harbor dual-mode `output_contract` checks.
  - `finalize`: Overlays `--finalize-values <contract_values.json>` onto `result.json`, rejecting
    mismatched `case_id` or missing mandatory keys when claiming `completed`.
- **Independent Raw-Source Auditor (`tools/reverify_ctd.py`)**:
  - Independently reloads raw sources, recomputes cleaning ledgers and statistical tests, checks
    SVG `data_hash` integrity, verifies `report.md` numbers and guardrails, and audits Harbor
    contract compliance.
- **15 Supported Statistical Methods**:
  `describe`, `auto`, `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova`, `kruskal`,
  `paired_t`, `wilcoxon`, `pearson`, `spearman`, `chi_square`, `fisher`, and `ols` (with HC3
  robust SE/CI, Shapiro-Wilk residuals, Breusch-Pagan, Cook's D `> 4/n` influential-point refit
  sensitivity, and Ramsey RESET-2).
- **Pure-Stdlib Python 3.9+ Ready**:
  Optional scientific packages (`numpy`, `scipy`, `matplotlib`, `yaml`, `pandas`) are safely
  wrapped with pure-stdlib fallbacks so `--help`, all statistical computations, YAML discovery,
  and SVG generation run cleanly even in minimal Python 3.9+ containers.

## Directory Layout

- `SKILL.md` — Agent Skill workflow instructions (`inspect -> plan/spec -> build -> verify -> finalize`).
- `SUBMISSION.md` — Factual skill overview and offline verification summary.
- `manuals/` — Reference guides (`statistical_methods.md`, `contract_rules.md`, `interpretation_guardrails.md`).
- `core/` — Modular engine (`io_sqlite.py`, `quality_ledgers.py`, `stat_methods.py`, `svg_plots.py`, `report_contract.py`).
- `tools/` — Executable CLIs (`run_ctd_stats.py`, `reverify_ctd.py`).
- `selftest/ocean_probes.py` — Six offline synthetic adversarial fault-injection probes.
- `examples/run_ocean_demo.py` — End-to-end synthetic CSV + SQLite CTD demonstration.
- `tests/` — Comprehensive `unittest` verification suite.

## Quick Verification Commands

```bash
python -B tools/run_ctd_stats.py --help
python -B tools/reverify_ctd.py --help
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```
