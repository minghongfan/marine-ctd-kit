# Revising catalyst evidence

## Choose the mode

Use `edit` with the supplied starting deck. Treat every revision as a complete sequence against that baseline. Keep each retained slide once and explain each omitted source position in `drop`. For `build`, use a template and list any scientific articles in `corpus`. Replace template sample slides with entries that name the selected layout and its actual placeholder indices.

A one-minute talk can use `"duration":60` and two entries of 20 and 40 seconds. The declared seconds on each slide must be positive integers. A case-level count or duration also applies. Keep the case identifier away from the cover.

## Trace a yield correction

1. Compare catalyst identity, feed, temperature, units and normalization in the original paper. Record a citation close to the claim. A recognized number alone cannot establish the interpretation.
2. Inspect `catalogue.json`. For prose, use a unique `find` string within one paragraph. For a native table, number the table, row and column from one.
3. For a chart point, give `chart`, `series`, `point` and `value`. Add `"mirror":[1,2,2]` when the first table repeats this observation. Use each workbook and table coordinate once. The saved cache and final embedded worksheet are read back together.
4. Supply picture text in `readout` in picture order. Use an empty string for an illustration without labels. Verify each transcription and unit visually. For an article PDF, check the page and crop rectangle in the candidate inventory.
5. Reopen the output. Compare `evidence_map.json` claims and workbook coordinates to the paper, and inspect the deltas in `change_log.md`. Check the axis, legend, superscripts, notes and slide duration.

New slides support table grids, category charts, source images and page crops. A chart takes a mapping of series names to numeric arrays under `plot` and one category list under `labels`. Use `speech` for speaker notes. For existing slides the original note text remains fixed. Automatic text fitting is cleared on new and edited slides. An untouched slide keeps its original XML, even when moved to another position.

## Contrast and source figures

The slide review resolves theme colors, shape fills and explicit text colors. It compares relative sRGB luminance against a 4.5:1 minimum before rounding. A low ratio creates an advisory and leaves the original formatting intact. An unresolved color is listed separately. Rendered PDF spans add a second check for native chart labels and table cells. That check estimates local background from the dominant color in the span rectangle. Review gradients, layered art and images visually.

For a paper figure, use `python3 -B scripts/slides.py figcrop-all -f paper.pdf -d 240` during preparation. Review the page and displayed point coordinates in `work/crops/index.json`. Supply a fill such as `{"art":"paper.pdf","page":2,"box":[30,80,400,260]}`. Use a rectangular `grid` for a table and a `plot` with `labels` for a native chart.
