---
name: master-fit
description: Transfer editable catalyst slides to a supplied PowerPoint master, preserve scientific evidence and verify geometry, title fit, contrast and design integrity.
---

# Master Fit

## Inventory the presentation
Budget 64 model calls and 900 seconds. Reserve the final 180 seconds for preflight and visual review.
Read /input/case.json, task.md, the source PPTX and the target PPTX or POTX design.
Prefer template, master, theme and POTX designs over source, draft or starting decks.
Set source and template in fit.json to choose exact input paths when several files match.
Keep source materials read-only. Use /app/work for the fit plan and /app/output for delivery.
Check the audience, slide count, type minimum and any mandatory layout assignments.
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/migrate.py" --inspect
```
Review fit_digest.md and fit.starter.json in work. Inspection leaves the delivery untouched.
Compare canvas sizes and identify fixed logos, headers, sidebars and footers on the selected design.
Check that protected design parts have no inherited AutoFit directives.

## Declare /app/work/fit.json
Count layouts from one, first by master and then in each master's presentation order.
Choose one target position per source slide. This example fits a cover and two reaction results.
```json
{
  "layouts": [
    1,
    6,
    7
  ],
  "floor": 12,
  "bind": {
    "deck": "adapted.pptx",
    "audit": "preflight.json",
    "report": "report.md"
  }
}
```
For the same layout on every slide use layout as one integer in place of layouts.
Use bind only for requested output_contract keys and real files. Keep the case identifier off the cover.
Leave later calculations out of bind until finalization.
The program supplies case_id, provenance, status, warnings, all_present and uncertainty.
Keep every measurement, qualifier, citation and chemical symbol in its original slide order.

## Transfer native objects
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/migrate.py"
```
Inspect adapted.pptx and preflight.json. Compare the deck with both inputs at presentation size.
Check the selected layouts and the master, layout and theme fingerprints.
Match compatible text placeholders by index and type. Verify explicit geometry on populated shapes.
Inspect the title and speaker notes on the first slide, then compare every later slide in sequence.
Remove empty title placeholders and keep actual titles vertically centered with word wrapping.
Fit title type between 14 and 28 pt while respecting the configured minimum.
For body text allow at most four one-point reductions above the selected floor.
When a frame is too small, choose another layout that preserves all scientific content.
Check foreground contrast of at least 4.5 to 1 for text, transparent table cells and chart labels.
Inspect diagram aspect ratios and source crop rectangles. Keep distortion within two percent.
Review native three-line tables for a top rule, header separator and bottom rule with no vertical grid.
Check the chart cache against the embedded workbook. Negative data place category labels at LOW.
Preserve native slide-number fields, merged cells, catalyst subscripts and signed measurements.
Review the reserved rectangles and verify that master decorations remain visible.

## Reopen and verify
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/preflight.py"
```
Compare audit.csv with report.md and preflight.json. Check the delivered picture bytes.
Compare speaker_notes.md with the original notes. Trace each page and native object in evidence_map.json.
Review /app/work/slide_review.json for the renderer, page count, edge ink and possible overlaps.
Review adapted.pdf, previews/slide-001.png onward and render.json. The office export has a 90-second default timeout set by SOFFICE_TIMEOUT.
A PDF in required_files needs both tools. Inspect each slide manually if optional rendering is unavailable.
For additional contract fields prepare a JSON object containing calculated top-level values.
```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/migrate.py" --finalize-values /app/work/contract_values.json
```

| Finding | Action |
| --- | --- |
| Protected design conflict | Select a compatible target template and repeat the transfer. |
| Missing evidence or changed measurements | Reconcile the source pair and rebuild from the original. |
| Optional preview warning | Inspect the affected pages and retain the warning with completed status. |
| needs_agent_mapping | Bind the outstanding values and confirm all_present. |

Confirm completed status and source fingerprints in result.json.
Keep reproduce.py and both evidence files. A restricted release keeps excluded files in work/private-evidence.
See guides/domain.md for layout rules and guides/contract.md for replay and contract handling.
