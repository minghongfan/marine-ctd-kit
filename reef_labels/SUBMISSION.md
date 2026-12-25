# Reef Label Studio (`reef-label-studio`) — Submission Notes

## Good Task

Scientific figures in marine biogeochemistry, CTD hydrography, and deep-sea observation routinely require targeted label editing without corrupting underlying bathymetry, sensor schematics, or empirical plots. Practical figure-editing tasks span four recurring operational challenges:

1. **Localized typo repair (`targeted_typo`)** on English-language reef and transect plots where prompt drift or mixed-language instructions risk injecting unwanted non-English text or altering untouched plot geometry.
2. **Bilingual glossary translation (`glossary_translate`)** driven by domain glossaries (`terms.json` / `terms.csv`) where every label must be translated completely without dropping scientific units or triggering false verification failures on translated qualifiers.
3. **Chemical and oceanographic formula correction (`formula_fix`)** involving true Unicode subscripts, superscripts, and Greek notation (`Ω_arag`, `CO₂`, `pCO₂`, `CaCO₃`, `HCO₃⁻`, `μmol kg⁻¹`)—frequently embedded in wide-banner figures (`W/H >= 1.8`) that deform under naive full-frame regeneration.
4. **Long title wrapping paired with clean label deletion (`long_title_and_delete`)** where multi-clause cruise/depth titles must wrap across two balanced lines with zero dropped qualifiers while draft stamps or obsolete watermarks are erased without ghosting.

Across all four tasks, downstream automated evaluators also require strict output-contract hygiene: clean `/app/output/` delivery, honest visual verification vs `text_only` disclosure, non-destructive visual audits, and atomic idempotent finalization.

## Good Artifact

`reef-label-studio` packages the full closed-loop workflow (`inspect -> plan/spec -> build -> verify -> finalize`) as a self-contained, Python 3.9+ compatible scientific skill:

- **Zero-Box Intake & Prompt Synthesis (`core/intake.py`, `core/prompt_engine.py`)**: Discovers raster/SVG figures, probes `resources.yaml` across all three canonical paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`, plus relative equivalents), classifies the four scenarios, enforces pure-English prompt isolation on `en` typo tasks, emits 100% numbered glossary checklists, builds character-by-character Unicode formula guides with wide-banner alerts, and generates balanced two-line title wraps with zero qualifier loss.
- **Non-Destructive Visual Audit & Bounded Repair (`core/canvas_audit.py`, `tools/reef_labels.py`)**: Provides `grid` (0–1000 normalized + pixel reference marked never-send-to-model), padded square `crop`, cosine-feathered `composite`, non-destructive `audit-only` (`64x64` white-RGB `grid_corr >= 0.88`, `color_cos >= 0.95`, `<= 5%` aspect tolerance, 2px edge-clipping check, `diff_heatmap.png`, `2x2` overlapping tiles, and `3x BEFORE|AFTER|DIFF` comparison strips strictly in `/app/work/`), and bounded 2–3 round `repair-prompt` generation locking passed labels verbatim.
- **Zero-OpenCV Surgical Pillow Touch-Up (`tools/reef_pil_fix.py`)**: Fixes a single residual deletion ghost or typo directly on an existing edited PNG via local border median infill while honoring `font_rules.json` and enforcing WCAG luminance contrast `>= 3.0`.
- **Dual-Mode Output Contract & Single-Pass `finalize` (`core/contract.py`)**: Parses native nested `output_contract` declarations, preserves clean 3-file `/app/output/` delivery, supports both open contracts (`needs_agent_mapping` + `contract_valid: false` while preserving `fields`/`report`/`artifacts`) and strict `allowed_files` allowlists (diverting extra outputs to `/app/work/`), supports `--finalize-values` atomic overlay with strict `case_id` and mandatory-key checks, rejects symlinks and path escapes, executes idempotent `os.replace` reruns, and handles declared `text_only` environments cleanly (`visual_verified: false`, `UNVERIFIABLE_BITMAP_OCR` in `warnings[]`, `status: "completed"`, `exit 0`).

## Good Results

All verification is strictly local, offline, and reproducible with zero external network calls and zero leftover temporary files:

- **Offline Synthetic Adversarial Fault-Injection Probes (`selftest/ocean_probes.py`)**: Runs 6 targeted fault-injection probes covering (1) English CJK-leak guard, wide-banner formula alerts, strict `CO₂ != CO2` vs `µ≡μ`/`℃≡°C`/`−≡-` folding, and bounded `repair-prompt` locking; (2) non-destructive `audit-only` detection of color shift, aspect drift `> 5%`, and 2px edge clipping with zero `/app/output/` writes; (3) EN↔ZH bilingual glossary verification without qualifier false-fails and balanced 2-line long title + ghost-free deletion checks; (4) zero-OpenCV `reef_pil_fix.py` ghost infill and WCAG `>= 3.0` contrast auto-correction; (5) dual-mode open/strict output contract mapping, `--finalize-values` `case_id` mismatch refusal, atomic idempotent reruns, and path-escape rejection; and (6) 3-path `resources.yaml` discovery, native SVG delivery (`figure.svg`), and graceful `text_only` completion with `UNVERIFIABLE_BITMAP_OCR`. Observed result: `OCEAN PROBES: 6/6 passed` (`rc=0`).
- **End-to-End Offline Synthetic Demo (`examples/run_ocean_demo.py`)**: Executes the complete `inspect -> grid -> crop -> composite -> audit-only -> repair-prompt -> reef_pil_fix -> finalize` workflow plus idempotent replay verification in isolated temporary directories (`rc=0`, zero leftover artifacts).
- **Unit & Integration Test Suite (`tests/`)**: Comprehensive `unittest` suite validating intake, prompt generation, visual metrics, attestation folding, surgical Pillow fixes, dual-mode contracts, security guards, and CLI pure-stdlib `--help` resilience (`0` failures, `0` errors, `0` skips).

No external or official benchmark leaderboard scores are claimed or inferred; all reported verification metrics reflect strictly the offline synthetic tests and adversarial probes shipped in this package.
