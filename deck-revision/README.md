# Deck Revision

Use a reviewable slide sequence to correct a catalyst presentation or assemble a new one from a template. The release links numeric statements to the supplied evidence and keeps a history of edits.

## Install and run locally

Use Python 3.9 or newer in a dedicated environment. Run from this package directory.

```sh
python3 -B -m pip install python-pptx openpyxl lxml Pillow PyMuPDF
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The sample corrects two catalyst yields on one chart, reopens its workbook and replays the revision. The six offline synthetic probes inject invalid values, coordinates, timing, text and cover content. These are local checks, not official scores. Fixtures and generated presentations live in temporary folders. The sample and probes keep office rendering outside the test path.

## Prepare a real case

Put `case.json`, `task.md`, a starting deck or template and the scientific sources in `input/`. Keep `work/` and `output/` separate from it and each other. Use the inspection command, then review `work/sequence_digest.md` and adapt `work/sequence.starter.json` as `work/sequence.json`.

```sh
python3 -B scripts/slides.py --inspect -i input -w work -o output
python3 -B scripts/slides.py edit -i input -w work -o output
python3 -B scripts/slides.py verify -i input -w work -o output
```

For a new presentation use `build` in place of `edit`. The read-only `--inspect` command includes a catalogue of slide members and template slots when the input deck can be read.
The principal artifact is `presentation.pptx`. Review `evidence_map.json`, `report.md`, `audit.csv`, `result.json` and `work/slide_review.json` before presenting. Use `reproduce.py` for offline replay. Restricted contracts keep supporting files in `work/private-evidence`. LibreOffice on PATH and PyMuPDF enable page review. PyMuPDF also handles PDF evidence and crops. An unavailable preview appears in `warnings`.

## Layout and exit codes

- `SKILL.md` contains the workflow and a JSON example. `guides/domain.md` explains scientific checks, and `guides/contract.md` covers release and recovery.
- `scripts/` contains the CLI, structural checks, optional page review and delivery validation. `samples/`, `verify/` and `tests/` exercise those entry points offline.
- Exit 0 means inspection ran or the release passed. A valid release has `status` set to `completed` and `all_present` true. The catalogue and crop commands are planning operations. Exit 2 on a production command indicates a blocked case or an unresolved binding. Review `uncertainty` and `needs_agent_mapping`.

Released under the MIT license in `LICENSE.md`.

## Rendered delivery

With LibreOffice and PyMuPDF, an open release includes presentation.pdf and one color PNG per page in previews/. Each export uses a fresh isolated office profile with a default timeout of 90 seconds. The WCAG review compares text with its resolved background at a 4.5:1 threshold. Low contrast and unresolved colors are advisory. A single PDF path in required_files selects its filename and requires a verified render. When the renderer or PDF reader is unavailable, optional page review leaves a warning. Source PDF extraction still requires a PDF reader.

The root options also accept `--input`, `--work` and `--output`. To change the LibreOffice export limit, set `SOFFICE_TIMEOUT` to a positive integer in seconds. The default is 90.
