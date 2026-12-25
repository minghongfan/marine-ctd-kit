---
name: reef-label-studio
description: Zero-box scientific figure label editing, scenario-adaptive pixel-guard auditing, bounded repair prompting, zero-OpenCV surgical Pillow touch-up, and dual-mode contract finalization for raster (PNG/JPG) and editable vector (SVG) scientific figures.
---

# Reef Label Studio (`reef-label-studio`)

Execute the complete closed-loop workflow (`inspect -> plan/spec -> build -> verify -> finalize`) for editing, translating, repairing, and auditing text labels on scientific figures. Never take early-stop shortcuts; keep intermediate artifacts strictly in `/app/work/` and release clean, contract-compliant outputs atomically to `/app/output/`.

## Operating Invariants

- **Clean Delivery & Runtime Hygiene**: Run with `python3 -B` (zero bytecode caches). When `output_contract` names figure + check files, `/app/output/` holds strictly the contracted delivery (`figure.png`/`figure.svg`, `labels_check.json`, `result.json`, or strict `allowed_files` subset). Reject symlinks and `..` path escapes; reruns replace files atomically via `os.replace`.
- **No Unverified Visual Claims**: Require structured label attestation (`reading.json`, dict or list shape) or native SVG `<text>` extraction. Only when `text_only` is declared (`capability_scope.json`, `resources.yaml`, or `--text-only`) may raster delivery complete with `visual_verified: false` + `UNVERIFIABLE_BITMAP_OCR` in `warnings[]`.

## Closed-Loop Workflow (4 Core Commands)

### Phase 1 — Zero-Box `inspect` (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" inspect --input-dir /input --work-dir /app/work --output-dir /app/output
```
Discovers artwork (PNG/JPG/SVG), all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`), `capability_scope.json`, `terms.json`/`terms.csv` (recursive multi-section supported), `font_rules.json`, `case.json`, and `task.md`. Classifies into `targeted_typo` (strict target-language purity), `glossary_translate` (100% numbered checklist), `formula_fix` (wide-banner `W/H >= 1.8` alert + char-by-char Unicode guide), or `long_title_and_delete` (zero-qualifier-drop 2-line wrap + zero-ghost erase), writing `/app/work/inspect_digest.md`, `/app/work/plan.starter.json`, and `/app/work/locked_prompt.txt`.

### Phase 2 & 3 — Plan & Build Candidate Figure
1. **Full-Canvas Native Edit (Default Primary Route for ALL 4 Raster Scenarios)**: Feed `/app/work/locked_prompt.txt` and the clean original figure directly to the native image editor as the default first pass across `targeted_typo`, `glossary_translate`, `formula_fix`, and `long_title_and_delete`.
2. **Optional Localized Rescue (`grid` / `crop` + `composite`)**: Use ONLY if a full-canvas edit leaves 1–2 stubborn glyphs or a tiny wide-banner formula defect after `audit-only` (call `reef_labels.py grid` for work-only 0–1000 measurement — NEVER send `grid_ref.png` to an image model — then `crop` and feathered `composite`).
3. **Editable Vector SVG / Declared `text_only`**: Update SVG `<text>`/`<tspan>` cleanly (`figure.svg`), or proceed with `--text-only` when declared.

### Phase 4 — Non-Destructive Audit & Bounded Repair (`verify`)
Run non-destructive `audit-only` on every raster candidate (writes strictly to `/app/work/`: `audit_report.json`, `diff_heatmap.png`, `tiles_2x2/`, `strip_3x_compare.png`; NEVER writes to `/app/output/`):
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" audit-only --original /input/figure.png --edited /app/work/candidate_r1.png --scenario targeted_typo --work-dir /app/work
```

| Scenario | `grid_corr` min (Gaussian 64x64) | `color_cos` min (non-white FG) | Structural Hard-Fail Rule |
| :--- | :--- | :--- | :--- |
| `targeted_typo` / `formula_fix` (default) | `>= 0.88` | `>= 0.92` | `grid_corr < 0.65` OR (`grid_corr < min` AND `changed_ratio > 0.08`) |
| `long_title_and_delete` | `>= 0.84` | `>= 0.90` | Same rule; milder drift logged strictly in `warnings[]` |
| `glossary_translate` | `>= 0.78` | `>= 0.85` | Same rule; milder drift logged strictly in `warnings[]` |

- **Additional Pixel-Guard & Attestation Rules**: `aspect_diff_pct <= 5.0%` via comparison-only bilinear alignment. Outermost `2px` border ink (`EDGE_CLIPPING_2PX`) is a **non-blocking soft warning** in `warnings[]` (never fails `pixel_guard`). Attestation accepts dict or list shapes, folds `µ==μ`, `℃==°C`, `−==-`, full/half-width punctuation (`：`/`（`/`）`/`，`), and CJK line-wrap spacing, while strictly enforcing `CO₂ != CO2`, `CaCO₃ != CaCO3`, `HCO₃⁻ != HCO3-`, and `erased: true`/`""` for deletions.
- **Bounded Repair Loop (2–3 Rounds)**: Lock passed labels verbatim and target only failed tags (if 1 residual ghost/typo persists, apply surgical `tools/reef_pil_fix.py --in ... --out ... --mode erase|replace --box ... --font-rules /input/font_rules.json` honoring WCAG contrast `>= 3.0`, then re-run `audit-only`):
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" repair-prompt --plan /app/work/plan.starter.json --attest /app/work/reading_r1.json --work-dir /app/work --round 1 --max-rounds 3
```

### Phase 5 — Single-Pass Atomic Finalization (`finalize`)
`--plan` (auto-discovers `/app/work/plan.json` or `plan.starter.json`) and `--attest` (auto-discovers `/app/work/reading_final.json` or `reading.json`) are optional; pass `--finalize-values /app/work/contract_values.json` ONLY when custom contract keys need mapping:
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/reef_labels.py" finalize --native-edit /app/work/candidate_patched.png --output-dir /app/output --work-dir /app/work
```
Records `labels_check.json` (`all_verified`, `visual_verified`, `verified_count`, `total_labels`, `pixel_guard`, `labels[]`) 100% truthfully and keeps `result.json` at `status: "completed"` (`exit 0`) for any valid non-empty figure passing non-catastrophic geometry (`aspect_diff_pct <= 5.0%`, `grid_corr >= 0.65`), logging label mismatches or mild drift in `warnings[]`. Fails (`status: "failed"`, `exit 2`) ONLY on missing/empty figure, `aspect_diff_pct > 5.0%`, `grid_corr < 0.65`, `case_id` mismatch, or security violation (`exit 3`).

## Reference Manuals & Self-Tests
- `manuals/domain_rules.md`, `manuals/contract_rules.md`, `manuals/prompt_playbook.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py` (`6/6 passed`) and `python3 -B -m unittest discover -s tests -v`.
