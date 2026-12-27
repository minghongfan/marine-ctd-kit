# Inputs, evidence and delivery

## Files and bindings

Keep the input, work and output roots disjoint. Supply `case.json` with a `case_id` and `original.png`, `original.jpg`, `original.jpeg` or `original.svg`. The planner reads the specified `task_path` / `task_file` or a task document in the input tree. Preserve the supplied language, capability and font policies. A missing font policy gives a null `font_rules_sha256`. Correct malformed policies before proceeding.

The default raster contract publishes `figure.png`, `labels_check.json` and `result.json`. An explicit `output_contract` may specify nested paths, object wrappers and additional fields. Bind only user-defined fields in `lettering.json`, for example `"bind":{"panel":"figure.png"}` for a declared panel file. A file field may also name its absolute `/app/output` path. Keep `report.md`, `audit.csv` and `reproduce.py` in `/app/work/evidence/` unless the contract requests them.

For additional required values, check the declared types and supply a JSON object such as `{"panel_count":4}` using `--finalize-values /app/work/contract_values.json`. Reconcile changed inputs, missing fields or invalid bindings before acceptance.

## Which image to read

The default route `G` delivers the full-canvas native edit, resizing it to the source canvas when needed. An authorized `--local-composite` can align and feather localized changes onto the source outside glossary translation when at most 45% of pixels differ by more than 12 in any RGB channel. A `--clean` run places approved text on a supplied plate and locks exterior pixels to the original. Reuse the same options for preview and release.

Run `--audit-only` and inspect `pixel_audit.json`. If `delivery_preview` is present, open it under the work root. Otherwise inspect the candidate itself. Compare the four `audit_tiles/`, the heatmap and the paired `audit_strips/`. Each boxed pair includes up to 12 extra source pixels on every side. Wide figures also include `margin-left.png` and `margin-right.png`. The final `review-3x/index.json` identifies exact review crops.

Copy `observations.template.json` to `observations.json`. The template carries the final image and crop digests, edition, tags, actions and blank answers. Read first, then compare with the plan. For an actual human review, change both the canvas and row methods to `human`. A completed transcription might contain

```json
{"edition":"en","canvas_review":"human","readings":[
  {"tag":"rate","action":"edit","via":"human","observed_text":"Rate at 320 K"},
  {"tag":"xps","action":"retain","via":"human","observed_text":"XPS"},
  {"tag":"threshold","action":"delete","via":"human","erased":true}
]}
```

Pass `--attest observations.json`. Keep the template digests or omit hashes after an independent reading of the current delivery. Explicit mismatches trigger `STALE_READBACK`. A lone candidate digest cannot attest a different delivery, even when only resizing changed the bytes. Such a review also raises `CANDIDATE_ONLY_REVIEW`. Read the new final preview and crops after each revision.

## Verification scope

Each active mark has an `action` and `planned_text`. A deletion has an empty target. Retained text must match the source verbatim. Residual lettering or `erased: false` produces `UNCONFIRMED_ERASURE`. Missing observations leave `actual_text` and `observed_text` null, with source `unobserved` and issue `MISSING_READBACK`.

| Evidence | What the result establishes |
| --- | --- |
| Human or VLM review | Final-canvas inspection and matching individual observations can establish `visual_verified: true`. |
| OCR alone | Local Tesseract can read final 3× crops. Inspect `ocr_review.json` for coverage. OCR alone cannot sign off the canvas or confirm deletion. |
| Explicit `--text-only` | When `allow_text_only` permits it, the plan and pixels can pass within `semantic_and_pixel` scope. Source is `semantic_plan`, `actual_text` remains null and `visual_verified` is false. |
| Editable SVG | Route `V` verifies the delivered XML text and unchanged structure. It does not certify visual appearance. |

An explicit policy denial takes precedence over permission. Missing, incomplete or stale readings never opt into `--text-only`. Keep `planned_text` separate from independently observed lettering.

## Pixel checks and exit status

The audit compares the delivered RGB image against the source. At width ≥ 1.8 times height, aspect drift above 2% prompts extra scrutiny. Drift above 5% or `grid_corr < 0.65` fails the structural check. A high grid score alone cannot protect a thin arrow.

Boxed edits and deletions need visible change. Retained terms and exterior features receive stricter comparisons in locked clean or local mode. Direct edits allow small shifts and noise. Each deletion uses its own final paper color to check residual strokes and interrupted crossing lines. Box every edit and deletion to enable exterior localization.

Resampling a hard-edged trace can introduce a connected band of intermediate colors. If the exterior check flags that band, inspect the curve at 3× even when global correlation is high.

Both check and result files expose `blocking_defects` as issue codes. Inspect `NO_VISIBLE_CHANGE`, `RETAINED_LABEL_MUTATED`, `RESIDUAL_ERASE_INK`, `ERASE_CUT_LINE` and `EXTERIOR_DRIFT` alongside individual discrepancies.

- `completed` requires all checks verified, no blocking defects and either visual confirmation, route `V` or an explicitly requested and permitted text-only scope.
- A valid, file-complete `needs_review` delivery also exits 0. It keeps `all_present` and `contract_valid` true. Read `uncertainty` before deciding what to repair.
- Missing required files, invalid bindings, broken images or failed structural checks exit 2. Failed revisions use rollback protection. A partial checkpoint cannot certify the delivery.

## Recheck and replay

Run `python3 -B scripts/release.py -i raw -w work -o output` with the original roots. For a native delivery run `python3 -B work/evidence/reproduce.py -i raw -o replayed --evidence output` from the project root. For a legacy release run `python3 -B reproduce.py -i raw -o replayed` from the delivery directory. Supply `--prior before.png` for local repairs. Replay checks the delivered raster without repeating the compositing step.
