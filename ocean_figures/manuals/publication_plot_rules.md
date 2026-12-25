# Publication Plotting Rules for Marine Biogeochemistry & CTD Hydrography

## 1. Scientific Figure Archetypes
`ocean-fig-craft` supports seven figure archetypes via `core/plot_spec.py`:

- `bar`: Simple or grouped categorical comparisons (e.g., surface chlorophyll-a across Pacific and Southern Ocean stations). Always enforces a zero baseline (`ylim` includes `0.0`), optional grouped hatches for monochrome print distinction, and direct value annotations above error caps.
- `profile`: Vertical CTD hydrographic casts (e.g., dissolved oxygen, temperature, salinity, or nitrate vs depth/pressure). Defaults to `invert_y: true` so the sea surface (`0 m`) is at the top and abyssal depths extend downward, with optional horizontal CI ribbons and direct curve labels.
- `line`: Longitudinal transects, time-series moorings, or seasonal trajectories with distinct markers, linestyles, and shaded uncertainty bands.
- `scatter`: Continuous biogeochemical relationships (e.g., aragonite saturation state vs depth or DIC vs pH) with pure-Python OLS linear regression (`R2`, slope, intercept, `n`) and distinct markers per basin.
- `box_violin` / `strip`: Raw replicate observations plotted with deterministic jitter overlaid by median/IQR boxes or mean plus uncertainty bars and explicit per-group `n`.
- `multi_panel`: Coordinated multi-panel layouts (`panels: [...]`) labeled with bold lowercase tags (`a`, `b`, `c`, ...) placed outside each plot frame.

## 2. Zero-Baseline Bar Enforcement
- Bar length encodes magnitude relative to zero. Truncating a bar chart y-axis (`ymin > 0` or `ymax < 0`) exaggerates relative differences and is unconditionally refused by both `craft_ocean_fig.py` and `check_ocean_fig.py`.
- When zoomed ranges around a high baseline are scientifically required (e.g., deep-sea salinity from `34.4` to `34.9 PSU`), use `line`, `profile`, `scatter`, or `strip` instead of `bar`.

## 3. Explicit Error-Bar Definition & Sample Size (`n`) Disclosure
- Unlabeled error bars are scientifically uninterpretable. Whenever `show_error_bars: true` (or `error_col` / `yerr_col` is supplied), `error_type` MUST explicitly be one of:
  - `SD` — sample standard deviation (`ddof = 1`)
  - `SEM` — standard error of the mean (`SD / sqrt(n)`)
  - `CI95` — two-tailed 95% Student-t confidence interval (`t_{0.975, n-1} * SEM`)
  - `IQR` — interquartile range around the median (`Q25` to `Q75`)
- Both the rendered figure text (footer/annotations) and the generated caption file MUST explicitly display the error-bar definition and sample size `n` (e.g., `Error bars: 95% CI (n = 12-15 per group)`).

## 4. Direct, Non-Overlapping Label Placement
- `resolve_label_collisions` in `core/plot_spec.py` deterministically resolves 2D bounding-box collisions among direct data labels, keeping all text inside figure margins.
- `tools/check_ocean_fig.py` independently parses every `<text>` element in the rendered SVG (including affine transforms such as `-90 deg` y-axis labels) and fails on clipped or overlapping text boxes.

## 5. Multi-Format Export & Canonical Data Lineage
- Under `matplotlib` (`Agg` backend), `craft` simultaneously emits:
  - Editable vector SVG (`svg.fonttype = 'none'`) with embedded `<metadata>` block.
  - Vector PDF (`pdf.fonttype = 42`, embedded TrueType fonts) with vector drawing operators and provenance metadata.
  - Raster PNG at `>= 300 DPI` with explicit `pHYs` resolution chunk and `tEXt` metadata chunk.
- Every format, caption file, and `figure_manifest.json` carries the canonical SHA-256 `data_hash` computed from normalized tabular source data alongside exact `source_file_sha256`.
- A deterministic `reproduce.py` script and `<stem>_spec.json` snapshot are emitted alongside every crafted figure.
