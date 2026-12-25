---
name: ocean-fig-craft
description: Craft and independently verify publication-grade scientific figures using Okabe-Ito colorblind-safe palettes, WCAG/monochrome audits, explicit error-bar and sample-size disclosure, zero-baseline bar enforcement, simultaneous SVG/PDF/300-DPI-PNG rendering, canonical raw-data SHA-256 hashing, and Harbor contract convergence.
---

# Ocean Figure Craft (`ocean-fig-craft`)

Execute the complete five-stage closed loop (`inspect -> plan/spec -> build -> verify -> finalize`) for every publication figure task. Never skip independent verification or Harbor contract convergence.

## Mandatory Closed-Loop Workflow (4 Core Commands)

### Stage 1 — Read-Only Inspect (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/craft_ocean_fig.py" inspect --input-dir /input --work-dir /app/work
```
Reads `/input/case.json`, `/input/task.md`, and datasets (`.csv`, `.tsv`, `.json`), probes all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`), and writes `/app/work/fig_digest.md` and `/app/work/plot.starter.json`.

### Stage 2 — Plan & Author `/app/work/plot_spec.json`
Review `/app/work/fig_digest.md` and refine `/app/work/plot.starter.json` into `/app/work/plot_spec.json`:
```json
{
  "title": "Measured Response by Group",
  "chart_type": "bar",
  "x_col": "group",
  "y_col": "response_value",
  "show_error_bars": true,
  "error_type": "CI95",
  "palette": "okabe_ito",
  "redundant_encoding": true,
  "direct_labels": true,
  "dpi": 300,
  "output_stem": "figure_01"
}
```
Supported archetypes: `bar` (strict zero baseline), `profile` (`invert_y: true`), `line`, `scatter` (`show_trendline: true`), `box_violin`/`strip`, and `multi_panel`. Consult `manuals/publication_plot_rules.md`, `manuals/palette_and_accessibility.md`, and `manuals/contract_rules.md`.

### Stage 3 — Craft Simultaneous Publication Outputs (`build`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/craft_ocean_fig.py" craft --spec /app/work/plot_spec.json --data /input/observations.csv --out-dir /app/work/figures --case-json /input/case.json
```
- Exports simultaneous editable SVG + vector PDF + 300+ DPI PNG, captions, `figure_manifest.json`, and `reproduce.py` (clean pure-stdlib SVG fallback with soft `warnings[]` advisory if `matplotlib` is absent).
- Enforces zero-baseline bars, explicit error-bar definition (`SD`/`SEM`/`CI95`/`IQR` + `n`), Okabe-Ito/CVD/WCAG/monochrome legibility, and canonical raw-data SHA-256 `data_hash`.

### Stage 4 — Independent Verification (`verify`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/check_ocean_fig.py" --manifest /app/work/figures/figure_manifest.json --report-out /app/work/verify_report.json
```
Independently audits PNG `IHDR`/`pHYs >= 300 DPI`, PDF vector operators, SVG `<text>` clipping/overlap, WCAG/CVD/monochrome colors, and exact raw-data SHA-256 `data_hash` + plotted statistics. Fix `plot_spec.json` and repeat Stages 3–4 until `passed: true`.

### Stage 5 — Harbor Contract Convergence (`finalize`)
In open mode with zero missing mandatory keys, omit `--finalize-values`; pass `--finalize-values /app/work/contract_values.json` ONLY when `output_contract_check.needs_agent_mapping` is `true` or mandatory custom keys are declared:
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/craft_ocean_fig.py" finalize --case-json /input/case.json --manifest /app/work/figures/figure_manifest.json --verify-report /app/work/verify_report.json --out-dir /app/output
```
Refuses `case_id` mismatch, missing mandatory keys, failed verification, symlinks, or path escapes; emits canonical `/app/output/result.json` (or explicit `output_contract.summary_file`). Soft advisories belong strictly in `warnings[]` with exit `0` and `status: "completed"`.

## Convergence Recovery & Quality Gates
- **Color accessibility failure**: switch to `palette: "okabe_ito"` (or `cividis`/`viridis`) with `redundant_encoding: true`.
- **Zero-baseline violation**: remove truncated `ylim` on `bar` charts or switch to `line`/`profile`/`scatter`.
- **Error-bar ambiguity**: set explicit `error_type` (`CI95`, `SD`, `SEM`, `IQR`) with replicate `n >= 2` (or `error_col`/`n_col`).
- **Clipped/overlapping SVG text**: shorten labels, enlarge `figsize`, or use `direct_labels` collision placement.
- **No hand-edited numbers**: regenerate from unaltered raw data so `data_hash` and plotted values stay identical.
- **Clean runtime hygiene**: invoke with `python3 -B`, zero leftover temp files or bytecode caches, atomic idempotent reruns.

## Offline Diagnostics
Run `python3 -B selftest/ocean_probes.py` (6 adversarial probes) and `python3 -B examples/run_ocean_demo.py` to validate local installation integrity.
