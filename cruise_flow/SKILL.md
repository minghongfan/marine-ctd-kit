---
name: cruise-multi-flow
description: End-to-end 5-stage scientific workflow combining multi-source CSV/TSV/SQLite intake, strict join cardinality guards, 4-ledger transparent cleaning, dual-track statistics, Okabe-Ito figures, programmatic {{metric_key}} report hydration, and independent audit.
---

# `cruise-multi-flow`

Execute a deterministic 5-stage scientific workflow across multi-source CSV, TSV, JSON, and SQLite datasets with strict join guards, zero hand-transcribed report metrics, and contract-safe output convergence. Complete all stages (`inspect -> plan/spec -> build -> verify -> finalize`) without early-stop shortcuts.

## Closed-Loop Workflow (4 Core Commands)

### Phase 0 — Read-Only `inspect` (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/cruise_flow.py" inspect --input-dir /input --work-dir /app/work
```
Reads `/input/case.json`, `/input/task.md`, attachments, and all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`). Profiles join keys & cardinalities (`1:1`, `1:m`, `m:1`, or `UNSAFE m:m` alert) and writes `/app/work/flow_digest.md` + `/app/work/flow.starter.json`.

### Phase 1 — Plan & Author `/app/work/flow_spec.json`
Refine `/app/work/flow.starter.json` into a verified workflow spec:
```json
{
  "case_id": "CASE-04",
  "base_table": "stations",
  "sources": [{"name": "stations", "path": "/input/stations.csv"}, {"name": "samples", "path": "/input/samples.tsv"}],
  "joins": [{"right": "samples", "on": "station_id", "expected_cardinality": "1:m"}],
  "cleaning": {"numeric_columns": ["value_a", "value_b"], "categorical_columns": ["group"]},
  "analysis": {"group_column": "group", "outcome_column": "value_a", "regression_predictors": ["value_b"]}
}
```

### Phase 2 — Build Stages 1–5 (`run`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/cruise_flow.py" run --input-dir /input --spec /app/work/flow_spec.json --work-dir /app/work --output-dir /app/output
```
1. **Stage 1 (Intake & Join Guard)**: Decodes `utf-8-sig`/`utf-16`/`gb18030`/`utf-8`; opens SQLite strictly read-only (`?mode=ro&immutable=1`, `PRAGMA query_only = ON`, write/DDL-blocking authorizer); hard-refuses accidental `m:m` Cartesian fan-out (`JoinCardinalityError`); logs `artifacts/join_audit.json`.
2. **Stage 2 (Cleaning & 4 Ledgers)**: Writes `raw_snapshot.csv`, `cleaned.csv` (missing/sentinels strictly blank `""`, NEVER zero-filled; true zeros preserved), and `row_quality.csv` (`missing`, `invalid_numeric`, `exact_duplicate_group`, `outlier` Tukey `1.5xIQR` & Modified-Z `|M| > 3.5`).
3. **Stage 3 (Dual-Track Stats)**: Welch t + Mann-Whitney, ANOVA/Welch ANOVA + Kruskal (Holm posthoc), Pearson + Spearman (Fisher-z CIs + Holm), OLS + HC3 + Shapiro + Breusch-Pagan + Cook's D `> 4/n` refit; emits `stats_summary.json` & `metrics_registry.json`.
4. **Stage 4 (Figures)**: Colorblind-safe Okabe-Ito `figures/*.svg` (+ 300 DPI `figures/*.png` when `matplotlib` is installed, soft advisory otherwise) with `cleaned.csv` SHA-256 `data_hash`, 95% CI error bars, and zero-baseline bars.
5. **Stage 5 (Report Hydration & Replay)**: Hydrates `report.md` exclusively from `{{metric_key}}` placeholders (`hydration_manifest.json`) and emits standalone `reproduce.py`.

### Phase 3 — Independent 5-Stage `audit` & Replay
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/cruise_flow.py" audit --work-dir /app/work --output-dir /app/output
```
Verifies join guards, no-zero-fill cleaning, 4 quality ledgers, dual-track stats recomputation, figure `data_hash`es, zero unresolved `{{...}}` placeholders, and zero report-vs-registry number drift. Replay `python3 -B /app/work/artifacts/reproduce.py` to confirm exit `0`.

### Phase 4 — Harbor Contract Convergence (`finalize`)
In open mode with zero missing mandatory keys, omit `--finalize-values` (or leave absent); pass `--finalize-values /app/work/contract_values.json` ONLY when `output_contract_check.needs_agent_mapping` is `true` or mandatory custom keys are declared:
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/cruise_flow.py" finalize --input-dir /input --work-dir /app/work --output-dir /app/output
```
Hard errors (audit failure, `case_id` mismatch, missing mandatory keys, disallowed files, symlinks/path escapes) exit non-zero; soft advisories stay strictly in `warnings[]` with exit `0`, `status: "completed"`, and canonical `/app/output/result.json` (open mode or when permitted).

## Safety Invariants, Manuals & Local Checks
- Atomic UTF-8 no-BOM LF writes, zero bytecode caches, zero `eval`, and strict path containment (`core/io_safety.py`).
- Manuals: `manuals/workflow_stages.md`, `manuals/join_and_stats_rules.md`, `manuals/contract_rules.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py`, `python3 -B examples/run_ocean_demo.py`, `python3 -B -m unittest discover -s tests -v`.
