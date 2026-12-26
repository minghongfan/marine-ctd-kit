# Master Fit

Move an editable catalyst presentation onto a supplied PowerPoint master. Reopen the deck to check the layout, measurements, speaker notes, charts and protected design files.

## Install and run locally

Use Python 3.9 or newer in a dedicated environment. Run from this package directory.

```sh
python3 -B -m pip install python-pptx lxml Pillow PyMuPDF
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The sample fits a long nickel oxide title, migrates a three-line table and a native chart of signed potential shifts, checks the protected design and replays the migration. The six offline synthetic probes inject master, temperature, geometry, type size, alignment and numbering faults. These are local checks, not official scores. Fixtures and generated presentations live in temporary folders. The sample and probes keep office rendering outside the test path.

## Prepare a real case

Put `case.json`, `task.md`, `starting.pptx` and `target_template.pptx` in `input/`. For other filenames, use source and template in the plan. Discovery ranks names containing template, master or theme and recognizes POTX designs. Keep `work/` and `output/` separate from it and each other. Use the inspection command, then review `work/fit_digest.md` and adapt `work/fit.starter.json` as `work/fit.json`.

```sh
python3 -B scripts/migrate.py --inspect -i input -w work -o output
python3 -B scripts/migrate.py -i input -w work -o output
python3 -B scripts/preflight.py -i input -w work -o output
```

Choose `layout` for a single target layout or `layouts` for one position per source slide. Pick a compatible master without protected automatic fitting directives.
The principal artifact is `adapted.pptx`. Review `report.md`, `audit.csv`, `result.json` and `work/slide_review.json` before presenting. Compare `speaker_notes.md` with the source and use `evidence_map.json` to trace slides, table cells, chart formulas, values, workbook hashes and pictures. The offline `reproduce.py` reruns transfer and preflight. LibreOffice on PATH and PyMuPDF enable page review. An unavailable preview appears in `warnings`.

## Layout and exit codes

- `SKILL.md` contains the workflow and a JSON example. `guides/domain.md` explains scientific checks, and `guides/contract.md` covers release and recovery.
- `scripts/` contains the CLI, structural checks, optional page review and delivery validation. `samples/`, `verify/` and `tests/` exercise those entry points offline.
- Exit 0 means inspection ran or the release passed. A valid release has `status` set to `completed` and `all_present` true. Exit 2 on a production command indicates a blocked case or an unresolved binding. Review `uncertainty` and `needs_agent_mapping`.

Released under the MIT license in `LICENSE.md`.

## Rendered delivery

With LibreOffice and PyMuPDF, an open release includes adapted.pdf and one color PNG per page in previews/. Each export uses a fresh isolated office profile and a default timeout of 90 seconds. A single PDF path in required_files selects its filename and requires a verified render. When the renderer or PDF reader is unavailable, optional page review leaves a warning.

The root options also accept `--input`, `--work` and `--output`. To change the LibreOffice export limit, set `SOFFICE_TIMEOUT` to a positive integer in seconds. The default is 90.
