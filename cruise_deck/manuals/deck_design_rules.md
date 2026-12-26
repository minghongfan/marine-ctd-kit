# Deck Design Rules — `cruise-paper-deck`

Standards for building clear, publication-grade 16:9 widescreen marine science
presentations from CTD hydrography, biogeochemistry, and deep-sea cruise papers.

## 1. Native 16:9 Canvas & Safe Geometry

- **Canvas dimensions**: `13.333 in x 7.500 in` (`12192000 x 6858000 EMU`).
- **Safe margins**: `0.55 in` left/right, `0.42 in` top/bottom; usable content
  width `12.233 in`.
- **Header band**: Top accent bar (`0.00..0.10 in`), action title box
  (`0.24..0.98 in`, width `11.38 in`), non-overlapping slide counter top-right,
  and teal divider rule at `1.04 in`.
- **Footer band**: Reserved at `7.04..7.36 in` for source notes and table
  footnotes; never collides with cards, charts, or captions.

## 2. Deep-Sea Oceanography Palette & Contrast Guards

Default semantic palette (overridable by inspected template theme tokens only
when luminance contrast checks pass):

| Token | Hex | Role |
| --- | --- | --- |
| `navy` | `#0B2545` | Cover/closing backdrop, primary titles, 3-line rules |
| `teal` | `#136F63` | Positive transport/ventilation series, section accents |
| `blue` | `#1D4E89` | Secondary data cards and workflow stages |
| `coral` | `#C84B31` | Negative oxygen/aragonite depletion anomalies, callouts |
| `surface` | `#F4F7FA` | Neutral card fills and table header tint |
| `ink` | `#102A43` | High-contrast body copy |
| `muted` | `#486581` | Captions, axis ticks, footnotes, page indicators |
| `rule` | `#BCCCDC` | Subtle card borders and chart major gridlines |

## 3. Slide Archetypes

1. `cover`: High-contrast abyssal title canvas with eyebrow, title, subtitle,
   and cruise metadata (strictly sanitized of internal `case_id`).
2. `kpi_bar`: Two to four horizontal KPI cards displaying headline cruise
   numbers with `(p. N)` page citations plus a bottom synthesis band.
3. `multi_card`: Two or three equal-width vertical analysis cards comparing
   transects, depth layers, or water masses.
4. `process`: Three to five horizontal numbered observation stages connected by
   directional flow arrows (e.g., CTD rosette -> assay -> benthic lander -> QA).
5. `figure_split`: Aspect-aware left figure pane (`7.25 in x 4.95 in`) with
   caption directly underneath and separated right-hand observational evidence
   panel (`0.30 in` gutter).
6. `academic_table`: Publication-grade 3-line table with optional top caption
   and bottom source footnote.
7. `chart`: Negative-bar-safe native PPTX column/bar chart paired with a
   dedicated anomaly-interpretation panel.
8. `closing`: High-contrast conclusions canvas with concise takeaways and
   discussion footer (never leaks `case_id`).

## 4. Aspect-Aware Figure Framing (`<= 5%` Distortion)

- Every figure extracted from PDF (`300 DPI`, rotated-page corrected via
  `page.rotation_matrix`, near-white margin auto-cropped) or Markdown is
  measured for natural `(width_px, height_px)`.
- `compute_aspect_fit()` inscribes the figure strictly inside the padded target
  frame preserving natural aspect ratio so
  `|placed_aspect - natural_aspect| / natural_aspect <= 0.05` (nominally `< 0.005`).

## 5. Three-Line Academic Tables

Tables follow scientific journal booktabs rules encoded in DrawingML cell XML:
- **Top rule**: `1.75 pt` solid `navy` on header row `a:lnT`.
- **Header-bottom rule**: `1.00 pt` solid `navy` on header row `a:lnB`.
- **Table-bottom rule**: `1.75 pt` solid `navy` on final row `a:lnB`.
- **Suppressed rules**: Explicit `a:noFill` on all left/right vertical borders
  (`a:lnL`, `a:lnR`) and all internal horizontal row dividers.
- PowerPoint built-in table banding flags (`bandRow`, `firstRow`, etc.) are
  cleared so XML borders render predictably across PowerPoint and LibreOffice.

## 6. Negative-Bar-Safe Native Charts

Oceanographic anomaly charts frequently combine negative depletion values (e.g.,
`-42.5 umol/kg` dissolved oxygen anomaly, `-185 m` aragonite shoaling) with
positive transport values. To guarantee zero collision between bars and labels:
- Set `chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW`
  (`c:tickLblPos val="low"`), pinning category labels outside the bottom/left
  plot boundary instead of at the `0` axis crossing.
- Keep `value_axis.crosses = XL_AXIS_CROSSES.AUTOMATIC` for a clean zero line.
- For single-series mixed-sign charts, color negative bars in `coral` and
  positive bars in `teal`.

## 7. Speaker Notes & Pacing Budget

- Every slide receives structured speaker notes prefixed with its pacing header:
  `[Pacing Budget: <S>s (<M> min) | Spoken Target: ~<W> words] [Sources: p. ...]`.
- Target spoken pace assumes `135 words/minute`; `pacing_summary` records per-slide
  budgets, word counts, and total deck runtime inside `build_manifest.json` and
  `evidence_map.json`.
