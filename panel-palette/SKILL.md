---
name: panel-palette
description: Unify editable catalyst and mechanism SVG panels, reuse verified vector icons, preserve scientific labels and reaction edges, and audit the delivered series.
---

# Panel Palette

Work within 64 model calls and 900 seconds. Reserve the last 180 seconds for review and repair.
Keep /input read-only. Keep /app/work and /app/output separate. Read case.json, task.md and the
environment constraints before choosing panels. Use the same three roots for every command.

## 1. Freeze the science

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/style_panels.py" --inspect
```

Compare each original with /app/work/series_digest.md. Trace the catalyst through the stages in
order. Check node and connector counts, every value and unit, formula subscripts, charges,
arrow endpoints, dashed paths and inhibition bars. Resolve ambiguities against the original.
Inspection writes a digest and starter in work and leaves any current series.json untouched.

## 2. Lock object identities and counts

Review /app/work/starter.json and save the intended plan as /app/work/series.json. Replace the
example paths, colors, counts and terminology with verified values from this case. Keep one
material on the same color across panels. Give activation and inhibition separate marker IDs.

```json
{
  "panels": [
    {"source":"series_a.svg", "output":"figures/series_a.svg"},
    {"source":"series_b.svg", "output":"figures/series_b.svg"}
  ],
  "scheme": {
    "background":"#FFFFFF", "text":"#162C38", "connector":"#364456",
    "palette":["#0072B2", "#D55E00"], "radius":4,
    "identity_colors":{"Ni":"#0072B2", "support":"#D55E00"},
    "color_remapping":{"#FF4600":"#0072B2"},
    "effect_colors":{"activation":"#14734D", "inhibition":"#A52A2A"},
    "connector_width":2.5,
    "typography":{"family":"Arial", "size":16, "title":20, "small":11, "stroke":1.5}
  },
  "assets_map":{"assets":{"tube":{"file":"tube.svg", "selectors":["#tube",".tube"], "labels":["Sample tube"]}}},
  "required_counts":{"tube":{"series_a":1, "series_b":1}},
  "terms":{"Sample tube":"Vial"}
}
```

Omit a key to use discovery. Explicit paths and objects take priority. Empty assets_map or terms
disable that lookup. Verify actual placed uses on each panel, including zero requirements. Check
that the glossary preserves NiO, CO₂ and CO²⁺. See [scientific drawing rules](guides/domain.md).

## 3. Supply missing art, compare previews and repair

```sh
python3 -B "$BASE/scripts/style_panels.py"
```

Read result.json and inspection.json. For a missing panel, read /app/work/image_model_requests.json.
Obtain reviewed artwork from the authorized editor. Check its scientific claims against the request,
save it under /app/work and add `"generated_svg":{"figures/panel_c.svg":"approved_c.svg"}` to the plan.
Rebuild to apply the same rules and checks to the new panel. A raster return can only satisfy a
raster contract. Resolve missing icon files or faulty counts in the asset map.

Open /app/work/previews/contact_sheet.png at final size when two or more panels rendered.
Inspect each preview at full resolution. Check occlusion, cropping, legibility, arrowheads, inhibition
bars, dash patterns, object colors, icon placement and which node each label belongs to. Compare
the reaction sequence with the originals. If only geometry checks ran, open the SVGs side by side.
Correct the plan or a reviewed work copy, rebuild and inspect again until the discrepancy is resolved.

```sh
python3 -B "$BASE/scripts/audit.py"
```

Require the correct case_id, completed status, all_present true and no unresolved issues.
If needs_agent_mapping lists fields, supply verified top-level values in /app/work/contract_values.json
and run `python3 -B "$BASE/scripts/style_panels.py" --finalize-values /app/work/contract_values.json`.
Recheck the receipt. See [delivery rules](guides/contract.md) for restricted outputs and replay.

## 4. Verify a clean handoff

Copy style_config.json, assets_map_resolved.json and terminology.json into a fresh input directory
with the new SVG and a new case.json containing `"inherit":true`. Leave the original icons and
previous panels behind. Use fresh work and output directories. Inspect, build and audit again.
Confirm the new value (for example 14 mg), label, opacity, color and exact placed icon count.
Compare the symbol geometry with the approved icon. Recover the verified snapshot or source if
a dependency is missing. Keep the original release intact.
