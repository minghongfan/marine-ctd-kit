# Reef Label Studio (`reef-label-studio`)

Production-grade scientific Agent Skill for editing, translating, auditing, repairing, and delivering figure labels across **Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation** (coral reef carbonate chemistry figures, aragonite saturation `Ω_arag`, dissolved `CO₂`, benthic depth transects, and CTD sensor diagrams).

## Key Capabilities

- **Zero-Box Intake (`tools/reef_labels.py inspect`)**: Always exits `0`; discovers raster/SVG artwork, probes `resources.yaml` across `/app/environment/resources.yaml`, `/input/environment/resources.yaml`, and `inbox/environment/resources.yaml` (plus workspace-relative equivalents), reads `capability_scope.json`, `terms.json`/`terms.csv`, `font_rules.json`, `case.json`, and `task.md`, and auto-classifies 4 canonical scenarios (`targeted_typo`, `glossary_translate`, `formula_fix`, `long_title_and_delete`).
- **Scenario-Hardened Prompting (`core/prompt_engine.py`)**:
  - `targeted_typo`: Enforces pure target-language isolation (zero CJK leakage on `en` figures).
  - `glossary_translate`: Emits 100% numbered bilingual checklists without EN-to-target qualifier false-fails.
  - `formula_fix`: Raises wide-banner `W/H >= 1.8` alerts and character-by-character Unicode symbol/subscript guides (`CO₂ != CO2`, `CaCO₃ != CaCO3`).
  - `long_title_and_delete`: Computes balanced 2-line wraps with zero qualifier drop and specifies zero-ghost clean background erase.
- **Non-Destructive Visual Audit & Bounded Repair (`core/canvas_audit.py`)**:
  - `grid`: Draws 0–1000 normalized + pixel coordinate reference grids in `/app/work/` stamped `NEVER SEND TO IMAGE MODEL`.
  - `crop` & `composite`: Padded square crops and cosine-feathered full-resolution compositing for wide-banner or localized fixes.
  - `audit-only`: Computes 64x64 white-RGB bilinear comparison-only `grid_corr >= 0.88`, `color_cos >= 0.95`, `<= 5%` aspect tolerance, and 2px edge-clipping checks; saves `diff_heatmap.png`, `2x2` overlapping tiles, and `3x BEFORE|AFTER|DIFF` comparison strips strictly in `/app/work/` without ever writing to `/app/output/`.
  - `repair-prompt`: Locks passed labels verbatim and targets only failed tags across bounded 2–3 rounds.
- **Zero-OpenCV Surgical Pillow Touch-Up (`tools/reef_pil_fix.py`)**: Repairs 1 residual deletion ghost or typo on an existing PNG using local border median interpolation, honoring `font_rules.json` and enforcing WCAG luminance contrast `>= 3.0`.
- **Dual-Mode Output Contract & Single-Pass `finalize` (`core/contract.py`)**:
  - Native nested `output_contract` parsing (`figure.png` / `figure.svg`, `labels_check.json`, clean 3-file `/app/output/` delivery).
  - Open contracts preserve `fields`/`report`/`artifacts`, auto-map standard keys, and flag unmapped custom keys in `output_contract_check.needs_agent_mapping` with `contract_valid: false`.
  - Strict allowlist contracts release ONLY permitted files to `/app/output/` and divert extras to `/app/work/diverted_output/`.
  - `--finalize-values` atomically overlays arbitrary JSON values onto top-level `result.json` while refusing `case_id` mismatches or missing mandatory keys when claiming `completed`.
  - Idempotent atomic `os.replace` reruns, symlink and path-escape rejection, and graceful `text_only` delivery (`visual_verified: false`, `UNVERIFIABLE_BITMAP_OCR` in `warnings[]`, `status: "completed"`, `exit 0`).

## Quick CLI Reference

```bash
python -B tools/reef_labels.py --help
python -B tools/reef_pil_fix.py --help
python -B tools/reef_labels.py inspect --input-dir /app/input --work-dir /app/work
python -B tools/reef_labels.py audit-only --original /app/input/figure.png --edited /app/work/cand.png --work-dir /app/work
python -B tools/reef_labels.py finalize --plan /app/work/plan.starter.json --native-edit /app/work/cand.png --attest /app/work/reading.json --output-dir /app/output --work-dir /app/work
```

## Verification

```bash
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```
