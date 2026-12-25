# Visual Audit & Bounded Micro-Shrink Playbook — `cruise-paper-deck`

Verification procedure for independently auditing saved `.pptx` presentations
and applying guarded typography repairs without degrading readability.

## 1. Independent Saved-Deck Audit (`core/deck_audit.py`)

`audit` always re-opens the saved `.pptx` file from disk rather than trusting
build-time layout coordinates:

1. **Canvas check**: Verifies 16:9 widescreen dimensions (`13.333" x 7.5"`).
2. **Edge clipping**: Flags any foreground shape extending outside
   `[-0.02", slide_w + 0.02"]` or `[-0.02", slide_h + 0.02"]`.
3. **Foreground overlap**: Computes pairwise intersection area between all
   non-background foreground shapes (textboxes, pictures, tables, charts,
   badges). Any intersection `> 0.02 sq in` (excluding non-text container frames
   enclosing child text) is recorded in `geometry.overlaps[]`.
4. **Text overflow**: Estimates wrapped line count and vertical height from
   run font size, bold/uppercase glyph width factors, paragraph spacing, and
   inner frame margins. Flags overflow when estimated height exceeds available
   box height by `> 2.5 pt` and `> 4%`.
5. **Figure aspect fidelity**: Reads raw embedded image dimensions directly from
   `shape.image.blob` and flags distortion `> 5%`.
6. **Negative-bar chart safety**: Inspects all chart series for values `< 0`;
   verifies chart XML `c:catAx/c:tickLblPos/@val` is `"low"` (or `"high"`),
   catching unsafe `"nextTo"` axis collisions.
7. **Three-line table verification**: Inspects table cell XML (`a:lnT`, `a:lnB`,
   `a:lnL`, `a:lnR`) for solid top/header/bottom rules and suppressed vertical
   borders.
8. **Anti-leak & evidence checks**: Flags any `case_id` appearance as a hard
   failure (`hard_failures[]`) and checks `evidence_map.json` grounding coverage.

## 2. Optional LibreOffice + PyMuPDF Raster Verification

When `--no-raster` is not set:

- Looks up `soffice` (or `libreoffice`) alongside PyMuPDF (`fitz`) and Pillow.
- Converts the saved `.pptx` to a temporary PDF inside a unique directory created
  via `make_temp_dir("cruise_raster_")` with an isolated `-env:UserInstallation`
  profile, renders each slide at `144 DPI`, checks non-white ink coverage to
  detect near-blank slides (`< 1.5%` ink), and deletes the temporary directory
  in a `finally` block.
- **Soft degradation rule**: If `soffice`, PyMuPDF, or Pillow is absent (or if
  headless LibreOffice conversion fails), `audit` logs an advisory entry
  (`code: "raster_audit_unavailable"`) inside `warnings[]` and completes
  normally (`exit 0`) based on the independent PPTX geometry audit.

## 3. Bounded Font Micro-Shrink & Clean Rollback

When `audit` runs with repair enabled (default) and detects text overflow or
overlap:

- **Bounds**:
  - Maximum iterations: `max_shrink_steps` (default `4`).
  - Step size: `1.0 pt` per iteration on affected shapes only.
  - Readability floors: `10.5 pt` for body/captions/cards, `15.0 pt` for slide
    titles (`--min-font-pt` configurable).
- **Candidate verification**: Each iteration writes candidate bytes to an
  isolated temporary `.pptx`, re-runs independent `inspect_pptx_geometry()`, and
  tracks the best strictly-improving candidate with zero new clipping or
  overlap regressions.
- **Commit vs. Byte-for-Byte Rollback**:
  - **Commit (`repair.action = "applied"`)**: Only when overflow/overlap strictly
    improves without breaching the readability floor on unresolved text and
    without stalling on geometric overlaps.
  - **Rollback (`repair.action = "rolled_back"`)**: Triggered automatically when:
    1. A target shape hits or would breach the readability floor while overflow
       remains unresolved; OR
    2. Baseline geometric overlap count (`overlap_count > 0`) does not strictly
       decrease; OR
    3. No measurable improvement is achieved within `max_shrink_steps`.
  - On rollback, the saved `.pptx` remains **byte-for-byte identical** to its
    pre-repair state and an advisory warning (`code: "micro_shrink_rolled_back"`)
    is emitted in `warnings[]`, signaling the agent to adjust `deck.spec.json`
    content density or split the slide before rebuilding.
