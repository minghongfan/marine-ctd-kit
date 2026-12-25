# Zero-Box Prompting, Cropped Composite & Repair Playbook

This playbook documents how `reef-label-studio` prepares deterministic zero-box prompts, handles wide-banner oceanography figures, runs bounded repair rounds, and escalates cleanly to surgical Pillow touch-up.

## 1. Zero-Box Principle

- Coordinate reference grids (`tools/reef_labels.py grid`) carry a red header stamping `NEVER SEND TO IMAGE MODEL` and exist strictly for human/agent inspection and box measurement inside `/app/work/`.
- Image-generation prompts (`locked_prompt.txt`) describe label replacements in clean prose without asking models to draw rectangles, red boxes, or grid overlays onto the artwork.

## 2. Scenario Prompt Strategies

1. **`targeted_typo`**:
   - Keeps prompts 100% in the target language (`en` figures never contain CJK characters or bilingual commentary).
   - Enumerates exact before-to-after word swaps and locks untouched hydrographic contours, axes, and legends.
2. **`glossary_translate`**:
   - Emits a 100% numbered checklist (`1.` through `N.`) pairing every source label with its exact target glossary string.
   - Preserves scientific units (`dbar`, `psu`, `m`, `μmol kg⁻¹`), formulas (`Ω_arag`, `CO₂`), and sensor acronyms (`CTD`, `ROV`).
3. **`formula_fix`**:
   - Uses **Full-Canvas Native Edit** as the default primary first pass across all 4 raster scenarios.
   - Computes canvas aspect ratio `W/H`. Whenever `W/H >= 1.8`, raises `WIDE-BANNER ALERT` and reserves padded square `crop` + feathered `composite` strictly as **Optional Localized Rescue** if `audit-only` leaves 1–2 stubborn formula glyphs.
   - Prints explicit character-by-character Unicode names, codepoints, and forbidden ASCII degradations (`CO₂` must never degrade to `CO2`).
4. **`long_title_and_delete`**:
   - Splits long titles into balanced two-line wraps (`LINE 1` / `LINE 2`) verified to drop zero words and zero qualifiers.
   - Instructs complete glyph removal and local gradient/background reconstruction with zero residual ghost halo.

## 3. Bounded Repair Loop (2-3 Rounds)

After running non-destructive `audit-only` and recording a visual observation JSON (`reading.json`, accepting either dict or list shapes):

```bash
python -B tools/reef_labels.py repair-prompt \
  --plan /app/work/plan.starter.json \
  --attest /app/work/reading_r1.json \
  --work-dir /app/work \
  --round 1 \
  --max-rounds 3
```

- Every label that passed exact folded verification (`µ==μ`, `℃==°C`, `−==-`, strict `CO₂ != CO2`, clean `erased: true` or `""`) is locked verbatim under `LOCKED LABELS — DO NOT MODIFY`.
- Only failed tags appear in `FAILED LABELS — TARGETED FIXES ONLY`, with exact diagnostic reasons (`SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION`, `DELETION_GHOST_DETECTED`, `QUALIFIER_DROPPED`, `TEXT_MISMATCH`).
- Cap generative repair at 2-3 rounds to avoid cumulative texture drift.

## 4. Surgical Pillow Fallback (`tools/reef_pil_fix.py`)

When an otherwise passing candidate PNG retains **exactly 1 localized deletion ghost or 1 residual typo**:

- **Erase 1 residual deletion ghost**:
  ```bash
  python -B tools/reef_pil_fix.py \
    --in /app/work/candidate_r2.png \
    --out /app/work/candidate_patched.png \
    --mode erase \
    --box 720,40,940,85 \
    --border-sample-px 6
  ```
- **Replace 1 residual typo (honoring `font_rules.json` + WCAG contrast >= 3.0)**:
  ```bash
  python -B tools/reef_pil_fix.py \
    --in /app/work/candidate_patched.png \
    --out /app/work/candidate_final.png \
    --mode replace \
    --box 120,310,280,348 \
    --text "Aragonite" \
    --font-rules /app/input/font_rules.json
  ```
- Re-run `audit-only` on the patched PNG, update `reading.json`, and run single-pass `finalize`.
