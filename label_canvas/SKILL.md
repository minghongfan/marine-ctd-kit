---
name: reef-label-studio
description: Zero-box scientific figure label editing, scenario-adaptive pixel-guard auditing, bounded repair prompting, zero-OpenCV surgical Pillow touch-up, and dual-mode contract finalization for raster (PNG/JPG) and editable vector (SVG) scientific figures.
---

# Reef Label Studio (`reef-label-studio`)

Execute the mandatory 5-step closed loop (`inspect -> plan -> edit+audit -> VLM reading -> finalize+repair`) for editing, translating, repairing, and auditing text labels on scientific figures. Never take early-stop shortcuts; keep intermediate files in `/app/work/` and stage contracted outputs atomically to `/app/output/`.

## Operating Invariants

- **Clean Delivery & Hygiene**: Run with `python3 -B` (zero bytecode caches). When `output_contract` names figure + check files, `/app/output/` holds strictly the contracted delivery (`figure.png`/`figure.svg`, `labels_check.json`, `result.json`, or strict `allowed_files` subset). Reject symlinks and `..` path escapes; reruns overwrite atomically via `os.replace`.
- **Mandatory VLM Closed Loop**: On raster figures (unless `text_only` is declared), `finalize` enforces non-empty `labels[]`, pixel changes vs original, VLM attestation (`--attest`), and 100% label verification (`exit 2` with non-destructive disk safety net + `repair_prompt_auto.txt` until verified; `--best-effort` is permitted ONLY after completing 3 repair rounds).

## Mandatory 5-Step Closed Loop

### Step 1 — Zero-Box `inspect` (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" inspect --input-dir /input --work-dir /app/work --output-dir /app/output
```
Discovers artwork (PNG/JPG/SVG), all 3 `resources.yaml` paths, `capability_scope.json`, `terms.json`/`terms.csv`, `font_rules.json`, `case.json`, and `task.md`. Classifies into `targeted_typo`, `glossary_translate`, `formula_fix` (`W/H >= 1.8` alert + char-by-char Unicode guide), or `long_title_and_delete` (zero-qualifier-drop 2-line wrap + zero-ghost erase), writing `/app/work/inspect_digest.md`, `/app/work/plan.starter.json`, and `/app/work/locked_prompt.txt`.

### Step 2 — Author `/app/work/plan.json` & Run `plan` (Required Whenever `plan_ready=false`)
When `inspect` emits `"plan_ready": false` (e.g., `case.json` has no `labels[]` and no `terms.json`), inspect the original figure and `/input/task.md`, write non-empty `labels[]` to `/app/work/plan.json`, and compile `/app/work/locked_prompt.txt`:
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" plan --plan /app/work/plan.json --work-dir /app/work
```

### Step 3 — Full-Canvas Native Edit & Non-Destructive `audit-only`
1. **Default Primary Route (ALL 4 Raster Scenarios)**: Feed `/app/work/locked_prompt.txt` and the clean original figure directly to the native image editor to generate `/app/work/candidate_r1.png`.
2. **Non-Destructive Audit** (writes `audit_report.json`, `diff_heatmap.png`, `tiles_2x2/`, `strip_3x_compare.png` strictly to `/app/work/`):
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" audit-only --original /input/figure.png --edited /app/work/candidate_r1.png --scenario targeted_typo --work-dir /app/work
```
| Scenario | `grid_corr` min (Gaussian 64x64) | `color_cos` min (non-white FG) | Hard-Fail Rule |
| :--- | :--- | :--- | :--- |
| `targeted_typo` / `formula_fix` | `>= 0.88` | `>= 0.92` | `grid_corr < 0.65` OR (`grid_corr < min` AND `changed_ratio > 0.08`) |
| `long_title_and_delete` | `>= 0.84` | `>= 0.90` | Same rule; milder drift and `2px` edge ink go to `warnings[]` |
| `glossary_translate` | `>= 0.78` | `>= 0.85` | Same rule; `aspect_diff_pct <= 5.0%` required |

### Step 4 — VLM Label-by-Label Verification (`reading_r1.json`)
Inspect `/app/work/candidate_r1.png` together with `/app/work/tiles_2x2/` and `/app/work/strip_3x_compare.png` via VLM and write every planned label's observed text (or `{"tag": "D1", "erased": true}`) to `/app/work/reading_r1.json`. Folding allows `µ==μ`, `℃==°C`, `−==-`, full/half-width punctuation, and CJK wrap spacing while strictly rejecting `CO₂ != CO2`, `CaCO₃ != CaCO3`, `HCO₃⁻ != HCO3-`, and deletion ghosts.

### Step 5 — Gated `finalize` & Bounded Repair Rounds (2–3 Rounds)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" finalize --plan /app/work/plan.json --native-edit /app/work/candidate_r1.png --attest /app/work/reading_r1.json --output-dir /app/output --work-dir /app/work
```
- **On `exit 2` (`LABELS_NOT_ALL_VERIFIED` or `MISSING_VLM_ATTESTATION`)**: `finalize` stages a non-destructive disk safety net (`result.json` `status: "completed"`, `labels_check.json` with both `labels[]` and `checks[]`) and writes `/app/work/repair_prompt_auto.txt`. Execute repair rounds 2–3 using `repair_prompt_auto.txt` (or optional localized `crop`+`composite` / zero-OpenCV `tools/reef_pil_fix.py --in ... --out ... --mode erase|replace --box ... --font-rules /input/font_rules.json` for 1 stubborn typo/ghost), re-run `audit-only` + VLM reading, and re-run `finalize --attest` until `exit 0`.
- **Bounded Escape Hatch**: ONLY after completing 3 repair rounds when a stubborn glyph still resists repair, pass `--best-effort` to close cleanly with `exit 0`. Pass `--finalize-values /app/work/contract_values.json` only when extra custom contract keys need mapping; use `--text-only` only when `text_only` is declared.

## Reference Manuals & Self-Tests
- `manuals/domain_rules.md`, `manuals/contract_rules.md`, `manuals/prompt_playbook.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py` (`6/6 passed`) and `python3 -B -m unittest discover -s tests -v`.
