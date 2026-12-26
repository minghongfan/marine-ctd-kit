---
name: ctd-stat-verify
description: >
  End-to-end statistical verification skill for scientific tabular and SQLite datasets
  with read-only SQLite security, AST-safe derived metrics, four separate row-quality
  ledgers, 15 statistical methods with assumption diagnostics and sensitivity checks,
  SHA-256 hash-locked SVG figures, independent recomputation, and Harbor contract delivery.
---

# `ctd-stat-verify`: Auditable Statistical Verification

Execute the full five-stage closed loop (`inspect -> plan/spec -> build -> verify -> finalize`) on every task. Do NOT skip stages or take early-stop shortcuts.

## Mandatory Five-Stage Closed Loop (4 Core Commands)

### Stage 1 — `inspect` (Read-Only, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/run_ctd_stats.py" inspect --input-dir /input --work-dir /app/work --app-dir /app
```
Reads `/input/case.json`, `/input/task.md`, attachments, and all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`). Opens SQLite strictly read-only (`?mode=ro&immutable=1`, `PRAGMA query_only = ON`, authorizer blocking writes/DDL). Writes `/app/work/ctd_digest.md` and `/app/work/plan.starter.json`.

### Stage 2 — `plan/spec` (`/app/work/plan.json`)
Review `/app/work/ctd_digest.md` and author `/app/work/plan.json` (if omitted, `run` auto-compiles any embedded `analysis_plan`/`questions`/`derive` in `case.json` before falling back to a full multi-column exploratory screen with Holm family awareness):
```json
{
  "case_id": "CASE-02",
  "alpha": 0.05,
  "column_roles": {"stratum_code": "categorical"},
  "derive": [{"name": "ratio_ab", "kind": "ratio", "numerator": "col_a", "denominator": "col_b"}],
  "questions": [
    {"id": "q1", "method": "auto", "outcome": "col_a", "group": "stratum_code"},
    {"id": "q2", "method": "ols", "outcome": "col_a", "predictors": ["col_b"]}
  ]
}
```
Supported 15 methods: `describe`, `auto` (assumption-driven, never p-hacking), `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova`, `kruskal`, `paired_t`, `wilcoxon`, `pearson`, `spearman`, `chi_square`, `fisher`, `ols` (with HC3, Shapiro, Breusch-Pagan, Cook's D `> 4/n` refit, RESET-2). Keep unsupported families (LMM, GAM, Cox, MCMC) explicit so an honest `unsupported` disclosure is emitted.

### Stage 3 — `build` (Auditable Artifacts & Figures)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/run_ctd_stats.py" run --input-dir /input --work-dir /app/work --output-dir /app/output --plan /app/work/plan.json
```
Emits 5 CSVs (`raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, `descriptives.csv`, `posthoc.csv`), `assumptions.json` (always recording `"row_independence": "unverified_from_table_alone"`), `analysis_evidence.json`, SHA-256 hash-locked `figures/*.svg`, `report.md`, `reproduce.py`, and `result.json`.
- Missing values remain blank `""` (NEVER zero-filled); exact duplicates retained by default with `duplicate_sensitivity`; outliers flagged via Tukey `1.5xIQR` & Modified-Z `|M| > 3.5` and retained with `outlier_sensitivity`.

### Stage 4 — `verify` (Independent Raw-Source Recomputation)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reverify_ctd.py" --input-dir /input --output-dir /app/output --work-dir /app/work
```
Independently reloads raw sources, recomputes all cleaning ledgers, statistics, SVG `data_hash`es, and `report.md` tables, and verifies Harbor contract rules. Also replay `python3 -B /app/output/reproduce.py` (or `/app/work/artifacts/reproduce.py` in strict mode) to verify standalone determinism.

### Stage 5 — `finalize` (Harbor Contract Convergence & Provenance)
Inspect `output_contract_check` in `/app/output/result.json`. Whenever `contract_valid` is `false` or `needs_agent_mapping` is `true`, extract real computed values from `analysis_evidence.json` / `assumptions.json` / `descriptives.csv` into `/app/work/contract_values.json` (flat top-level keys or nested `values: {...}`) and run `finalize --finalize-values` until `contract_valid: true` and `exit 0` (CLI exits `2` with `OPEN_CONTRACT_MAPPING_REQUIRED` while keeping disk `result.json` `status: "completed"` until mapped; omit `--finalize-values` ONLY when zero extra contract keys are required):
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/run_ctd_stats.py" finalize --input-dir /input --output-dir /app/output --finalize-values /app/work/contract_values.json
```
`finalize` refuses mismatched `case_id` or missing strict mandatory keys and populates `sources`, `uncertainty`, `change_record`, and `artifact_sha256` in `/app/output/result.json`. Soft statistical advisories belong strictly in `warnings[]`.

## Interpretation Guardrails & Manuals
- Never substitute memorized benchmark numbers (Concrete/Iris/Wine); `p >= alpha` != equivalence; mean CI != individual range; rank test != automatic median test; association != causation.
- Manuals: `manuals/statistical_methods.md`, `manuals/contract_rules.md`, `manuals/interpretation_guardrails.md`.
