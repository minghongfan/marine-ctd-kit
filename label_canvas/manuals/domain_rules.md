# Marine Biogeochemistry & CTD Hydrography Typography Rules

This manual defines domain invariants for scientific figure label editing across coral reef carbonate chemistry plots, benthic depth transects, and CTD hydrography schematics.

## 1. Scientific Symbol & Subscript Fidelity

Chemical stoichiometry, carbonate equilibrium notation, and oceanographic units carry strict physical meaning and must never be degraded to flat ASCII approximations:

- **Strict Distinctions (NEVER folded)**:
  - `CO₂` (U+2082 subscript two) != `CO2`
  - `CaCO₃` (U+2083 subscript three) != `CaCO3`
  - `HCO₃⁻` (U+2083 subscript three + U+207B superscript minus) != `HCO3-`
  - `μmol kg⁻¹` (U+207B U+00B9 superscript minus one) != `umol kg-1`
  - `Ω_arag` (U+03A9 Greek capital Omega) must remain crisp Greek capital Omega.
- **Permitted Attestation Foldings**:
  1. `µ` (U+00B5 micro sign) == `μ` (U+03BC Greek small letter mu)
  2. `℃` (U+2103 degree Celsius) == `°C` (U+00B0 + `C`)
  3. `−` (U+2212 minus sign) == `-` (U+002D hyphen-minus)
  4. Benign full-width/half-width punctuation (`：`->`:`, `（`->`(`, `）`->`)`, `，`->`,`) and CJK line-break spacing (pure-English spacing remains intact).
- Never apply Unicode NFKC/NFKD normalization during label attestation, because compatibility decomposition silently collapses `CO₂` into `CO2` and destroys formula integrity.

## 2. Canonical Four-Scenario Taxonomy

Every marine figure intake is deterministically routed into one of four operational scenarios:

1. **`targeted_typo`**:
   - Localized spelling or unit typos on a single-language figure (for example, `Aragonte -> Aragonite`, `Salinty -> Salinity`, `Bathymetry`).
   - **Language Isolation Invariant**: When `target_language` is English (`en`), prompts, lock lists, and repair instructions must remain 100% pure English with zero CJK glyph leakage.
2. **`glossary_translate`**:
   - Bilingual label translation driven by `terms.json` or `terms.csv`.
   - **100% Numbered Coverage**: Every source label receives an explicit numbered mapping (`1.` .. `N.`).
   - **No EN-to-target Qualifier False-Fail**: Verification evaluates each translated label against the exact target glossary entry without falsely failing because an English parenthetical qualifier in the source string was translated into target-language syntax.
3. **`formula_fix`**:
   - Carbonate chemistry, nutrient stoichiometry, and hydrographic sensor equations (`Ω_arag`, `pCO₂`, `HCO₃⁻`, `CaCO₃`, `δ¹³C`, `μmol kg⁻¹`).
   - **Wide-Banner Alert**: Any figure with `W/H >= 1.8` triggers `wide_banner_alert: true` and switches the recommended edit path to padded square `crop` + feathered `composite` so fine subscripts are not warped.
   - **Character-by-Character Guide**: Emits explicit Unicode codepoints and names for every non-ASCII symbol, subscript, and superscript.
4. **`long_title_and_delete`**:
   - Long oceanographic cruise, basin, or transect title replacements paired with watermark, draft stamp, or obsolete label removal.
   - **Zero-Qualifier-Drop 2-Line Wrap**: Splits titles cleanly at semantic boundaries while preserving 100% of depth ranges, cruise IDs, parenthetical qualifiers, years, and units (`0-4000 m`, `CTD`, `2025`) without splitting inside parentheses or separating numbers from units.
   - **Zero-Ghost Clean Erase**: Deleted elements require complete background reconstruction; attestation accepts `erased: true` (with no residual text) or `""`, and rejects any residual ghost characters.

## 3. Visual Pixel-Guard & Contrast Thresholds

- **Scenario-Adaptive Gaussian 64x64 `grid_corr` & Non-White Foreground `color_cos`** (computed via comparison-only bilinear alignment on white-composited RGB with `GaussianBlur(1.0)` prior to `grid_corr` and non-white foreground mask `min(r,g,b) < 240`, fallback to all cells):
  - `targeted_typo` / `formula_fix` (default): `grid_corr >= 0.88`, `color_cos >= 0.92`
  - `long_title_and_delete`: `grid_corr >= 0.84`, `color_cos >= 0.90`
  - `glossary_translate`: `grid_corr >= 0.78`, `color_cos >= 0.85`
- **Structural Drift Hard-Fail Gate**: Hard-fail ONLY when `grid_corr < 0.65` (catastrophic redraw) OR (`grid_corr < scenario_grid_min` AND `changed_ratio > 0.08`, where `changed_ratio` is the fraction of pixels with `max_channel_diff > 25`); milder structural drift is logged strictly in `warnings[]`.
- **Aspect Ratio Tolerance**: `<= 5.0%` deviation from original `W/H`.
- **2px Edge-Clipping Soft Advisory**: Newly introduced ink touching the outermost 2px frame is recorded accurately in `edge_clipping`/`edge_clip_ok` and logged strictly as a **non-blocking soft warning** (`EDGE_CLIPPING_2PX`) in `warnings[]` — never added to `failures[]`.
- **WCAG 2.1 Luminance Contrast**: Any text rendered by `tools/reef_pil_fix.py` must satisfy WCAG contrast `>= 3.0` (or higher when requested by `font_rules.json`) against the sampled local patch background.
