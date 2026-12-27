# Contract, review and incremental delivery

## Prepare the plan

Keep /input, /app/work and /app/output disjoint. case.json must specify case_id.
Run --inspect to inventory the current inputs and review /app/work/series_digest.md.
Edit starter.json into series.json in work. An existing series.json takes priority.

| Plan role | Discovery order under /input |
|---|---|
| scheme or style_file | style.json → style_config.json → scheme.json |
| assets_map or assets_file | assets_map.json → assets_map_resolved.json |
| terms or terms_csv | terms.csv → terminology.json |

An inline plan object or input-relative path wins, including an empty object. A malformed
selected file must be corrected. The program never silently switches to a lower-priority
file. Use panels to lock the order and exact output and preview paths. For example, use
`{"source":"run1.svg","output":"figures/kinetics.svg","preview":"figures/kinetics.png"}`.
A required PNG alongside the matching SVG also enables rendering.

Declare required_files, required_outputs or required_figures at the top level or inside
output_contract. Paths can be relative or begin with /app/output/. A nonempty allowed_files
list limits publication. It does not require every listed item. Include the requested figures
and result.json. Keep unrelated files outside a restricted release.

The result fields can be a typed mapping, a required_fields list or a schema with properties
and required. They can also be nested under output_contract.result_json. For example, use
`{"result_json":{"figures":"array","total":"integer"}}` inside output_contract. Automatic
bindings include figures, total, style, review, assets, terminology, report and reproduce.
For custom bindings, use a plan such as `{"bind":{"figures":"$panels","total":"$count"}}`.
Every mandatory field needs a verified value. File descriptors accept path or value.

## Complete missing artwork

Positive requests in task.md such as “新增 figures/panel_c.svg” or “create panel_d.png”
join the missing queue. Keep negations in their own clause. Existing input references are
ignored. Check /app/work/image_model_requests.json for the exact output name, reason,
style, terminology and counts. Provide reviewed files in work and add a mapping to series.json.

```json
{"generated_svg":{"figures/panel_c.svg":"checked_c.svg"}}
```

Rebuild and audit. A generated_image needs a matching raster contract, independent visual
review and Pillow. It cannot satisfy an editable SVG or prove positive vector asset counts.
Check the new figure's directions, material labels and experimental values against the request.

## Inspect and correct the release

An open release includes the figures, scheme.json, style_config.json, assets_map_resolved.json,
terminology.json, inspection.json, report.md, audit.csv, reproduce.py and result.json.
For restricted contracts, look in /app/work/private-evidence for withheld evidence. The contact
sheet stays under /app/work/previews. The inspection record stores its work-relative path.

Rendering tries resvg_py, CairoSVG, rsvg-convert and PyMuPDF in order. The render.backend
field identifies the engine. The mode field records pixel readback or geometry fallback.
At least two rendered panels produce contact_sheet.png with filenames and a common scale.
Compare it at final size with the individual previews. Correct occlusion, crop, text ownership,
arrow visibility and inconsistent colors, then rebuild and rerun scripts/audit.py. Inspect
SVGs directly when rendering is unavailable. A required PNG needs successful rendering or
a verified raster return.

Exit 0 after publication indicates completed status and all_present true. Read warnings
separately. Exit 2 and partial status indicate a blocker. For needs_agent_mapping, supply
the verified top-level values through --finalize-values. Source, plan and release must still
match. Open releases include contract_valid, output_contract_check, source and artifact
digests and the change record. Preserve the work record. Reruns protect unrelated files,
back up changed drafts and reject links and parent traversal.

## Add panel C in a clean directory

Copy style_config.json, assets_map_resolved.json and terminology.json from the approved
release into a new input folder. Add series_c.svg and a new case.json like this.

```json
{
  "case_id":"Ni-C",
  "inherit":true,
  "required_files":["figures/series_c.svg","result.json"]
}
```

The original tube.svg is optional. When present, its contents take priority. Otherwise the
loader checks sha256 against the UTF-8 inline_svg snapshot, then builds the same scoped
symbol. source_sha256 records the original file digest. Missing or corrupt dependencies
block affected panels. Verify that the C panel contains the approved vector path and exactly
one use, the same catalyst color and term, and the new quantity such as 14 mg.

Use fresh work and output directories. To pin the new count, put
`{"inherit":true,"required_counts":{"series_c":{"tube":1}}}` in the new work/series.json.
The reverse orientation `{"tube":{"series_c":1}}` also works. Absent older panels are
ignored only with inheritance. Current counts, zeros and batch totals still apply.

```sh
python3 -B scripts/style_panels.py --inspect -i input_c -w work_c -o output_c
python3 -B scripts/style_panels.py -i input_c -w work_c -o output_c
python3 -B scripts/audit.py -i input_c -w work_c -o output_c
```

To reproduce the original batch, run the exported reproduce.py with -i pointing to the
original inputs and -o to a separate directory. It carries the implementation, plan and
reviewed work files and cleans up its scratch files.
