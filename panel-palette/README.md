# Panel Palette

Apply a shared visual language to editable SVGs of reaction mechanisms, catalyst screening and related series.
Use Python 3.9 or newer. The SVG pipeline uses the standard library. For previews the renderer tries
resvg_py, CairoSVG, rsvg-convert and PyMuPDF in order. Install Pillow for raster verification
and the test suite. PyMuPDF can also read PNGs and assemble the contact sheet.

The build and verification commands accept `--input`, `--work` and `--output` as aliases for `-i`, `-w` and `-o`. The generated replay accepts `--input` and `--output` and manages its own scratch directory.

```sh
python3 -B -m pip install resvg-py pymupdf Pillow
python3 -B verify/spec_probes.py
python3 -B samples/run_sample.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes in verify/spec_probes.py inject changes to a catalyst label, temperature, reaction direction, arrowhead, icon and node color. These checks have no official score.

## Quickstart

Run from this folder. Put case.json and the scientific SVGs in a separate input directory.
For example, use `{"case_id":"Ni-320","output_contract":{"figures":"array","total":"integer"}}`.
Add style.json, assets_map.json, terms.csv or task.md when available. Set an explicit series.json
in the work directory for custom order, bindings, style tokens or reviewed backfills.

```sh
python3 -B scripts/style_panels.py --inspect -i input -w work -o output
python3 -B scripts/style_panels.py -i input -w work -o output
python3 -B scripts/audit.py -i input -w work -o output
python3 -B output/reproduce.py -i input -o replay
```

Inspection writes work/series_digest.md and work/starter.json. Review the starter and save the intended design as work/series.json. Explicit panels, scheme, assets_map and terms override discovered defaults. To map custom contract fields, run `python3 -B scripts/style_panels.py -i input -w work -o output --finalize-values work/contract_values.json` with values derived from the verified files.

Exit 0 after publication means a verified release with any advisory notes in warnings. Exit 2 indicates a blocker.
Read result.json and inspection.json before correcting inputs and rebuilding. The standalone replay
uses the original input directory and the same optional rendering dependencies.

## Review and reuse

Open work/previews/contact_sheet.png when at least two previews rendered. Check the series at
publication size, compare arrows and annotations against the original and audit the corrected
release. For an incremental series, copy style_config.json, assets_map_resolved.json and
terminology.json into a clean input folder with a new SVG and case.json. Set "inherit" to true
in the new case and require the appropriate count for the new panel. The verified inline SVG
can supply the icon without its source file. See [handoff instructions](guides/contract.md).

## Layout

- SKILL.md gives the operational sequence, a ready-to-edit JSON plan and recovery steps.
- scripts/ contains panel styling, asset matching, release assembly, readback and file integrity checks.
- guides/ covers [scientific conventions](guides/domain.md) and [contract details](guides/contract.md).
- tests/ uses synthetic files in temporary folders. samples/run_sample.py builds and audits two catalyst cards.
- SUBMISSION.md records the scope and offline checks. LICENSE.md contains the MIT license.
