# Review rules for scientific figures

Keep the source edition unless an explicit, compatible language instruction changes it. Translate glossary phrases in context. A task description can use a different language from the panel. Use a unique tag for each occurrence, even for two identical labels.

| Mark | What to inspect |
| --- | --- |
| Spelling | Compare the original and proposed strings character by character. Retain capitalization, identifiers and every qualifier. |
| Translation | Use the exact approved translation. For a bilingual label keep the English term too. |
| Formula | Match each subscript, symbol, sign and unit. Distinguish µ from μ, − from -, ′ from ' and × from x. |
| Layout | Keep units with their number, use at most two lines and inspect the baseline. Confirm erased labels leave no residue. |

Treat `glue` as a list of phrases that may never break. Use `qualifiers` for additional text that must survive verbatim. For translations, verify the scientific meaning of prose separately. The matcher cannot evaluate paraphrase quality.

Threefold crops use the same source coordinates for both sides. Compare axis scales, legend keys, adjacent curves and corner annotations on the whole image as well. Passing the coarse grid does not establish that every thin stroke survived. Read the final pixels independently before writing any observation.

Keep the edit prompt specific to the supplied figure. Include only its text, requested changes, language, approved terms and layout constraints. For a repair, name the remaining defect and protect every accepted change.

## Touch-up specification

For a native edit, reserve local repairs for one or two remaining glyphs after a successful pixel audit. Choose a small box after comparing the paired strips. A label repair may use `{"box":[40,12,142,28],"background":"white","text":"K","size":14,"color":"#142e39"}`. For a formula or translated text, supply a reviewed Unicode font under work through `font`. For a clean erasure use `{"box":[25,10,80,20],"background":"white","erase":true}` only where the original background is plain. Supply `patch` instead of text for a separately reviewed PNG crop. The helper rejects an oversized patch, a write to the original and any region covering more than 10% of the image. It writes a separate copy for another audit.

## Panel locations and absent terms

Give each visible node its own tag and source-pixel box, including repeated occurrences of `Support`. A panel ID can further distinguish locations. Mark a protected label with `{"tag":"xps-b","panel":"B","box":[360,54,68,24],"was":"XPS","action":"retain"}`. It remains in the review crops and requires a verbatim reading. Only if the task authorizes an exception, set `"override_protected":true` on the specific edit anchored by panel or box. All unlisted occurrences stay unchanged.

Use `{"was":"Pressure","not_in_figure":true}` only after confirming that a glossary entry is absent. Give it no box. The planner excludes it from the prompt and verification counts. A visible term cannot also be marked absent.

## Clean-plate typesetting

Place an authorized blank background PNG at `work/clean.png` with the original canvas dimensions. Use a separate source-pixel rectangle for every visible mark. Boxes cannot overlap. For example, use this plan with the supplied font file in work.

```json
{
  "route": "G",
  "scenario": "targeted_typo",
  "marks": [
    {"tag":"axis-a","panel":"A","was":"Temprature","print":"Temperature",
     "box":[40,20,160,32],"font":"approved.ttf","size":18,"align":"left","color":"#16394B"},
    {"tag":"axis-b","panel":"B","was":"Temprature","print":"Temperature",
     "box":[280,20,160,32],"font":"approved.ttf","size":18,"align":"left","color":"#16394B"}
  ]
}
```

Observe the minimum and maximum sizes when supplied. Both touch-ups and clean plates select face 2 for Chinese text in NotoSansCJK*.ttc. An explicit font_index on a mark overrides the plan value, which overrides the font policy. Index 0 is a valid explicit choice. A mark's `font` or the policy's `font_file` names a file under work. The font family must satisfy `allowed_fonts` when declared. Non-ASCII text requires an approved file with the required glyphs. Alignment accepts left, center or right. The renderer measures actual glyph bounds and decreases the size only to the permitted floor. Use `background` only on a known plain region. Check deletion edges around curves manually.

An explicit mark color takes precedence over the font policy. With neither color supplied, the renderer samples the median foreground RGB in the original box and falls back to black for insufficient ink. Retained labels keep their original pixels.

Run `python3 -B scripts/proofread.py --clean clean.png --audit-only`. Inspect `typeset.png`, the paired strips and exact review crops. Copy `observations.template.json` to `observations.json` and record independent readings before consulting the typesetting manifest. Then run `python3 -B scripts/proofread.py --clean clean.png --attest observations.json`. Check the [delivery status](contract.md) even when the command exits 0.

For a standalone working copy use `python3 -B scripts/pil_touchup.py --clean clean.png --spec touchup.json --output typeset.png`. This helper reads work-relative filenames and uses `work/font_rules.json` or the specification's `font_rules` object. It accepts a placement or a `marks` array with approved text and boxes. Its placement record describes the rendering step. Use the full review command for the source comparison and delivery.
