---
name: deck-revision
description: Revise catalyst presentations or build a native PPTX from a template, with traceable measurements, editable charts, speaker notes and revision history.
---

# Deck Revision

## 1. Inspect

Read the case, work order and scientific sources under /input. Keep source bytes unchanged.
Plan within 64 model calls and 900 seconds. Reserve the last 180 seconds for readback.

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/slides.py" --inspect
```

Read sequence_digest.md, sequence.starter.json and catalogue.json in /app/work.
Identify the original catalyst, feed, reference electrode, denominator, units and exact source values.
Use the slide numbers, layout numbers and placeholder indices from the catalogue.

## 2. Edit

Write /app/work/sequence.json. Adapt this one-slide example to the actual work order and contract.

```json
{
  "duration": 60,
  "corpus": ["paper.md"],
  "bind": {"talk":"presentation.pptx","support":"evidence_map.json"},
  "sequence": [
    {"origin":1,"seconds":60,"reason":"Compare corrected nickel and copper yields at 320 K",
     "revise":[{"find":"Nikel","write":"Nickel"}],
     "points":[{"chart":1,"series":1,"point":1,"value":84.6},
               {"chart":1,"series":1,"point":2,"value":86.9}]}
  ]
}
```

Keep each retained origin once in final order. Explain removed positions in drop. Match total seconds exactly.
Choose a unique phrase in one paragraph. Preserve scientific qualifiers, signs and the notes of retained slides.
Use one-based chart and table coordinates. Add "mirror":[1,2,2] to a point to update a matching table cell.
Use "cells":[{"table":1,"row":2,"column":2,"write":"84.6"}] for a separate cell. Write each coordinate once.
Transcribe picture labels in readout in picture order. Use an empty string for an unlabeled image.
For a template, replace origin and edits with layout, fill and optional speech. Use build in the command below.
Consult guides/domain.md for chart arrays, figure crops and editable table grids.

```sh
python3 -B "$BASE/scripts/slides.py" edit
```

## 3. Verify

```sh
python3 -B "$BASE/scripts/slides.py" verify
```

Open presentation.pptx and evidence_map.json under /app/output. Compare spreadsheet cells, claims and hash records.
Read /app/work/slide_review.json. Review text below 4.5:1 and any unresolved backgrounds at presentation size.
Check page previews for cropped units, shifted curves and axis labels. Optional rendering has a 90-second default timeout set by SOFFICE_TIMEOUT.
Continue through verification when the renderer or a color is unavailable. Keep those findings in warnings.
Review change_log.md and the numbered versions. Preserve reproduce.py for an offline replay.
For restricted delivery, review additional evidence under /app/work/private-evidence.
Resolve named contract fields in needs_agent_mapping using guides/contract.md and repeat verification.
Confirm completed, all_present and matching source fingerprints in result.json.
