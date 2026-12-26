# Inputs, fallback and replay

Supply case.json with case_id, the source figure and any available task.md. The optional output_contract sets the delivery fields. When task.md is absent, the planner checks task_path or task_file inside the input root and then a unique nested task.md. Without a work order it has no text directive for overriding the edition. Missing font_rules.json uses an empty policy and a null font_rules_sha256. A malformed policy requires correction. Keep any supplied capability_scope.json intact. Identify original.png, original.jpg, original.jpeg or original.svg. Only list user-defined result fields in bind. A file field may point to a filename or its absolute /app/output path.

The native contract `{"figure":{"value":"figure.png"},"labels_check":{"value":"labels_check.json"}}` publishes those two files and result.json. The same names apply by default. The fields accept flat paths under /app/output. An explicit object type preserves the nested value wrapper. Legacy artifact bindings retain the full report, audit CSV and reproduction script. A contract such as `{"allowed_files":["figure.png","result.json"],"panel":"file"}` needs `{"panel":"figure.png"}` in bind. Other evidence stays in /app/work/evidence. Keep the review folder and plan together.

Pillow compares visible RGB against white and aligns native edits with up to 5% aspect drift. If padding masks the whole canvas, the audit uses unpadded target boxes. If no visible exterior remains, the verifier compares the full canvas. Install Pillow for local restoration, JPEG, palette transparency and alignment.

The raw candidate passes the structural check before any restoration. For native edits outside the glossary translation scenario, the script measures the share of all pixels whose largest absolute RGB channel difference exceeds 12. At 45% or less, each 8-connected cluster gets a bounding box with 10 px of padding. The script applies a 3 px Gaussian feather at the boundaries and copies the local edits onto the original background. Full glossary translations and edits above 45% retain the whole candidate. For a boxed deletion on uniform paper, the local pass attenuates faint residual edges inside the box. The source stays read-only.

For native delivery run `python3 -B work/evidence/reproduce.py -i raw -o replayed --evidence output` from your local project root. For legacy releases use `python3 -B reproduce.py -i raw -o replayed` from the delivery directory. Supply `--evidence folder` when the reviewed figure and reading are elsewhere, and `--prior before.png` for local repairs. Replay reconstructs the plan and checks the exact delivered raster without repeating the feathering step.

Use `python3 -B scripts/release.py -i raw -w work -o output` to verify the saved delivery against the frozen plan, source fingerprints, paired crops and label checks. Use the same roots as the original release.

## Evidence and mapping

An observation can contain `{"digest":"…","edition":"en","canvas_review":"human","readings":[{"tag":"rate","via":"human","observed_text":"Rate at 320 K"}]}`. Review the final image first. When restoration changes it, the audit writes `work/native-review/<delivery_digest>.png`. Copy `delivery_digest` and `delivery_zoom_digest` from `pixel_audit.json` into the observation's `digest` and `zoom_digest` fields. A reading made on the raw candidate uses its own `digest` and `zoom_digest`. The script checks the matching image and crop manifest. When the candidate and delivery differ, a raw-only reading is retained with CANDIDATE_ONLY_REVIEW and visual_verified false. An invalid supplied attestation fails validation.

## Automatic reading and verification scope

The inspector reads the case, optional `capability_scope.json` and both mounted `environment/resources.yaml` files. It removes sensitive lines from the digest. `allow_text_only` defaults to true with or without configuration files, regardless of the declared reader tools. An explicit denial in the case, scope, resources or lettering plan takes precedence.

With `--native-edit edited.png` or `--clean clean.png`, omit `--attest` to try the local Tesseract executable on the final 3× views. The reader chooses English, simplified Chinese or both from the edition. It requires a unique match for each planned reading and checks the crop hashes against the final manifest. It cannot confirm an erasure or distinguish repeated panel labels without boxes. Supply independent readings for those checks. The work-only file `ocr_review.json` holds the diagnostic and available transcripts.

When exact OCR coverage is unavailable, the permitted fallback checks the frozen plan and pixel evidence. The explicit `--text-only` option selects this scope directly. If the policy forbids fallback, supply a complete visual attestation or obtain an exact OCR reading. A malformed supplied attestation always fails validation.

| Scope | Meaning of a passed check | Visual verification |
| --- | --- | --- |
| `semantic_and_pixel` | The checked plan preserves required wording and conditions, and the raster passes the structural checks. | False |
| `ocr` | The final 3× crops match the expected text. | False |
| `human` or `vlm` | A reviewer attested the final canvas and matched the individual reading. | True only when all visible checks agree |

Under `semantic_and_pixel`, `actual_text_source` is `validated_plan`. The field `actual_text` contains the planned lines or an empty string for a deletion. The `observed_text` field is null. With a valid plan and pixel audit, each check has `status` set to `passed` and `issue` set to null. The `verified_count` equals `total_labels`, so `all_verified` is true within the stated scope. These records do not establish which glyphs the bitmap actually contains. A valid contract completes with exit 0.

For automatic OCR and semantic checks, `pixel_audit.change_evidence` reports the number of pixels that changed by more than 12 in any RGB channel. Every requested replacement, two-line reflow or deletion needs a visible change in its region. Without boxes all tags share the same full-canvas count. Supply boxes for location-specific evidence.

Review labels_check.json for the case ID, scenario, edition, pixel metrics, original text, proposed text and individual verdicts in labels and checks. A VLM discrepancy remains visible even on a completed delivery and reduces verified_count. The verification flags remain false for an unresolved reading. Border ink is advisory.

For an additional required result field, supply verified values in a JSON object such as `{"panel_count":4}`. Use `--finalize-values` with that file after reviewing the declared types. Changed inputs, changed delivery files or missing keys require reconciliation before completion.
