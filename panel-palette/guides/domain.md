# Scientific drawing rules

## Establish the baseline

Before styling, compare each SVG to the source inventory in series_digest.md. Read the reaction
in order. Record the catalyst and support, concentrations, temperature, power, time, units,
subscripts and ionic charges. Follow each path from start to end, including marker-start,
marker-mid, marker-end, dashed segments and inhibition bars. Verify any panel returned by an
editor against the same evidence.

The build freezes the original labels, text runs, node geometry and connectors before icon
replacement. It projects only the approved glossary and matched shapes into the expected
result. In inspection.json, compare each panel's science.source with its labels, connectors,
marker_shapes and asset_counts. The audit reopens each SVG and checks these features and
the exact expected output bytes. A two-shape legacy icon can legitimately become one use.

## Choose a stable palette

Assign one chemical identity to each color. Explicit identity_colors take precedence over
source colors. Keys can be an ID, data-node, data-slot, data-role or class token. Use
class_colors and role_colors for narrower rules. Then color_remapping (alias color_map)
looks up the original effective fill or stroke as normalized hex. Next come data-index or a
numeric data-slot, then data-role in palette_roles. A dictionary palette supplies both its
ordered colors and its named roles. Colors must be distinct after normalization, including
CSS synonyms such as grey and gray.

Without a rule, the first encounter assigns an ID, data-node or class a palette slot. Subsequent
panels and exported identity_slots reuse it. Unmarked shapes use slot zero. Prefer explicit
identity_colors when IDs differ across drawings. Transparent color alpha multiplies local
fill-opacity or stroke-opacity once. Group opacity still applies. Check the resulting contrast.

Use font_sizes.label or body for labels, title or heading for headings, and caption, note or
small for annotations. Explicit typography values take priority. Set connector_color or
connector and a separate connector_width for reaction edges. The ordinary node outline uses
typography.stroke or stroke_width. A missing connector_width inherits that width. Keep
fill="none" on open paths. Use data-role="node" on an unfilled path that represents a node.
Set effect_colors.activation and effect_colors.inhibition or the corresponding palette_roles.
Give differently colored effects their own markers. A shared marker with conflicting colors
blocks export. Inspect both the arrow and bar at publication size.

## Replace a legacy icon

A flat assets_map.json can be `{"Ni foam":"mesh.svg"}`. Use explicit rules for groups or labels.

```json
{
  "assets": {
    "mesh": {
      "file": "mesh.svg",
      "selectors": ["#anode", ".electrode"],
      "labels": ["Ni foam"],
      "required_counts": {"kinetics.svg": 1, "selectivity.svg": 1}
    }
  }
}
```

Use data-asset, ID or class to identify a shape or group. Exact labels can locate the nearest
enclosing group with shapes. Rectangles, circles, ellipses, paths, polygons, polylines, lines,
images and uses need finite bounds with positive width and height when replaced. A matched
legacy group can combine several shapes. One use occupies their union at the first shape's
position. Text and nested annotations stay in place. If the group includes unrelated shapes,
mark just the intended one with data-role="placeholder". Separate reaction arrows and nested
assets first. Multiple placeholders and competing asset matches block release.

Supply a standalone SVG with visible geometry and a viewBox or absolute dimensions. Local
paint IDs are scoped to each symbol. Verify the delivered use resolves to the approved
nonempty symbol. A separate library can supply pre-existing local symbol IDs. Each count
applies to placed instances. Use a total only when it applies to the entire current batch.

## Check the glossary and SVG

Use one source and one target header in terms.csv. Pairs include variant/preferred,
raw/standard, before/after, original/replacement, from/to, 原术语/统一术语 and 旧词/定稿.
Blank rows are ignored. Resolve empty terms and conflicting mappings. The longest phrase
wins in a single pass across adjacent spans. Check CO against CO2, CO₂, CO²⁺ and COD,
including a digit or charge in a separate tspan. Preserve the distinction between Ni and NiO.

Static CSS supports tags, classes, IDs, descendants, direct children, attribute tests,
:first-child and :last-child. Use px, pt, pc, mm, cm or in for absolute dimensions at 96 dpi.
Remove scripts, event handlers, animations, external styles and remote paint references.
Use a plain SVG doctype or the standard W3C SVG declaration without an internal subset.
Review font substitution, overlapping text and clipping on the previews before accepting
geometry warnings.
