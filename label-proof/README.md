# Label Proof

Proofread lettering in catalysis figures, XPS plots, TEM images and reaction diagrams. The tool compiles approved changes, checks the delivered image against the original and stores the reviewer’s transcription separately from the planned wording.

## Offline quickstart

Use Python 3.9+ and Pillow 9.1+. Supply an approved font for typesetting or use Pillow 10.1+ for the default ASCII face. Tesseract and its local language data are optional. From this directory run

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The sample draws a rate plot with synthetic readings in a temporary directory. The six probes cover an edition conflict, a missing temperature, a redrawn curve, a stale digest, an altered transcription and a misplaced crop. These local fixtures do not estimate a platform score.

## Workflow

Follow [SKILL.md](SKILL.md) for the commands and [the domain guide](guides/domain.md) for repeated labels, protected terms and approved fonts. Keep the input, work and output directories disjoint. The defaults are `/input`, `/app/work` and `/app/output`. Override them with `-i raw -w work -o output`.

1. Supply `case.json` and the original PNG, JPEG or editable SVG. Include the task, scope, glossary and font rules when available. Run `scripts/measure.py --inspect`, check the starter against the figure, save `lettering.json` in work and compile it with `-p`.
2. Use the original image for a full-canvas native edit. Give each repeated node its own tag and box. Mark protected occurrences with `"action":"retain"`. Local compositing and clean-plate typesetting are optional rescue paths. Editable SVG uses route `V`.
3. Run `scripts/proofread.py --native-edit edited.png --audit-only`. Copy `observations.template.json` to `observations.json`. Review the final canvas, 3× pairs and wide-image margins before consulting the plan. Fill in what was actually seen. Rerun the same edit command with `--attest observations.json` in place of `--audit-only`.
4. Recheck the delivery with `scripts/release.py`. The default raster delivery contains `figure.png`, `labels_check.json` and `result.json`. Supplementary files stay in `work/evidence/` unless the contract requests them.

## Reading the result

Exit 0 covers both `completed` and a file-complete `needs_review`. Check `status`, `blocking_defects` and `uncertainty`. Missing or stale readings, OCR without visual confirmation, discrepancies and pixel defects require review. Unread labels have `actual_text: null`. A permitted, explicit `--text-only` run can complete within its semantic and pixel scope while `visual_verified` remains false.

Exit 2 signals a hard failure such as an invalid binding, missing required file or unusable image. See [the delivery contract](guides/contract.md) for verification, rollback and replay. MIT license.
