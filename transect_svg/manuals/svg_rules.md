# SVG Paint, Terminology, Symbol Binding & Geometry Rules

This manual specifies the exact engineering invariants enforced by
`core/svg_paint.py`, `core/svg_geometry.py`, and `core/svg_compose.py`.

## 1. CSS Stripping, Custom Properties & Color Normalization

1. **Zero Residual CSS**: All `<style>` tags and element-level `style="..."`
   attributes are parsed in cascade order (XML presentation attribute <
   stylesheet rule ordered by CSS specificity < inline `style=""`), resolved
   into explicit SVG XML attributes, and removed from the serialized SVG.
2. **Recursive `var()` Resolution**: Custom properties declared in `:root`,
   `svg`, `*`, or ancestor groups (`--token: value`) are inherited down the
   element tree and resolved recursively, including nested `var(--a, var(--b))`
   fallbacks up to a safe recursion bound.
3. **Complete Color Parsing**:
   - All **148 W3C CSS Color Module Level 4 named colors** (including
     `rebeccapurple` and all `gray`/`grey` aliases) plus `transparent`, `none`,
     `currentColor`, and `url(...)`.
   - Hex notations `#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`.
   - Functional notations `rgb()`, `rgba()`, `hsl()`, `hsla()` in both comma
     (CSS Color 3) and space/slash (CSS Color 4) syntax, supporting angle units
     (`deg`, `rad`, `grad`, `turn`) and percentage channels.
4. **Multiplicative Alpha Composition**:
   When a color contains an embedded alpha channel (`rgba()`, `hsla()`,
   `#rgba`, `#rrggbbaa`) and the element already carries `fill-opacity` or
   `stroke-opacity`, the emitted explicit opacity is computed multiplicatively:
   `effective_channel_opacity = round(color_alpha * existing_channel_opacity, 4)`.
   The color attribute itself is normalized to opaque `#rrggbb` hex for uniform
   compatibility across SVG renderers.

## 2. Role-Locked Marine Palette & Strict `fill != stroke` Separation

Default semantic roles for marine hydrography and CTD transect figures:

| Role | Default Hex | Scientific Usage |
| :--- | :--- | :--- |
| `background` | `#f7fafc` | Paper canvas and legend panels |
| `land_benthic` | `#d6c7b2` | Seafloor bathymetry, continental slope, sediment masks |
| `primary_data` | `#0b4f6c` | Primary Kuroshio/CTD hydrographic curves and profiles |
| `secondary_data` | `#1b9aaa` | Secondary salinity/isopycnal contours and water column tints |
| `highlight` | `#d95d39` | Oxygen minimum zone (OMZ) core, hydrothermal anomalies, ROV highlights |
| `stroke_axis` | `#1e293b` | Depth/distance axes, ticks, plot frames, polygon borders |
| `text` | `#0f172a` | Titles, axis labels, station tags, legend annotations |
| `grid_subtle` | `#cbd5e1` | Subtle dashed depth and longitude graticules |

**Strict `fill != stroke` Guard**: Whenever an element has both visible `fill`
and visible `stroke` (`alpha > 0`, `stroke-width > 0`) whose normalized colors
match or fall below the perceptual separation threshold, the engine
automatically reassigns `stroke` to a contrasting role from the locked palette
(preferring `stroke_axis`, then `text`, then `highlight`, then `background`)
and logs the separation in `fill_stroke_separations`.

## 3. `<defs><symbol>` + `<use>` Label-Ancestor Binding

- Discovered icon SVGs (e.g., `ctd_rosette_icon.svg`, `rov_icon.svg`,
  `moored_buoy_icon.svg`) are stripped of `<style>`, mapped onto the locked
  palette, and stored as `<symbol id="icon-<slug>" viewBox="...">` under `<defs>`.
- Label-ancestor bindings match target `<text>` labels (or `<g data-icon-slot>`
  markers), climb to the nearest `<g>` ancestor, and append
  `<use href="#icon-<slug>" ... data-transect-injected="true"/>` directly
  inside that ancestor `<g>` so the icon inherits its exact coordinate transform.
- Reruns purge only prior `data-transect-injected="true"` `<use>` nodes before
  re-binding, ensuring idempotent output.
- `verify_required_counts` verifies that every referenced symbol exists in
  `<defs>` and every symbol listed in `required_counts` matches exact `<use>`
  multiplicity.

## 4. Prefix-Safe Single-Pass Cross-`<tspan>` Terminology Replacement

- Terminology tables (`terms.csv` or `terms.json`) are compiled into a single
  alternation regex sorted strictly by descending source length (`len(src)`),
  with alphanumeric/hyphen token boundary guards (`(?<![A-Za-z0-9_-])` /
  `(?![A-Za-z0-9_-])`).
- Each `<text>` element's nested `<tspan>` text and tail slots are flattened
  into an indexed character span, matched once in a single pass, and mapped
  back onto the original `<tspan>` segments. Because the scan is single-pass
  and longest-first:
  - A split term like `<tspan>CTD</tspan><tspan>-O2</tspan>` matches `CTD-O2`
    cleanly without being corrupted by a shorter `CTD` rule.
  - Output text emitted by one replacement is never re-matched by another rule.

## 5. Nested `<g transform>` 2D Affine Label Collision Audit

- Every ancestor transform (`translate`, `scale`, `rotate(a[, cx, cy])`,
  `skewX`, `skewY`, `matrix`) is composed top-down into a 3x3 2D affine matrix.
- Each visible `<text>` block (including multi-line `<tspan>` `y`/`dy` shifts)
  is estimated in local user coordinates, transformed into a 4-corner world
  quad, and tested pairwise with Separating Axis Theorem (SAT) so hidden
  transform-induced overlaps are caught while non-overlapping rotated labels
  (such as vertical `Depth (m)` axis titles) do not trigger false positives.
