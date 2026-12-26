# Plot Evidence

Build an editable scientific figure from a table and check the exported observations, uncertainty, caption and sample counts against the source. The example compares Faradaic efficiency for nickel and copper films at fixed current.

## Install and quickstart

Use Python 3.9 or later. The complete rendering path uses Matplotlib and Pillow. SciPy supplies Student t quantiles when installed. The optional PyMuPDF package adds an independent rendered PDF check.

```sh
python3 -B -m pip install "matplotlib>=3.7" Pillow scipy "pyparsing<3.3; python_version < '3.10'"
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The demo creates a temporary ten-row case, checks nine measurements and one exclusion, then replays the release. The six offline synthetic probes exercise ambiguous error bars, repeated time, an inflated count, a moved observation, a shifted bar reference and a false inclusion. They are not official scores. A successful run prints `SPEC PROBES: 6/6 passed`. All fixtures and figures are temporary.

## Layout and use

[SKILL.md](SKILL.md) covers inspection, specification and rendering. Place `case.json`, `task.md` and the measurement table under `raw`. Use `--input raw --work work --output output` or the equivalent `-i raw -w work -o output`. Inspect the source, then write `work/figure_spec.json` from the task and run `python3 -B scripts/draw.py --input raw --work work --output output --spec figure_spec.json`. This command renders and independently checks the exports. Later calibration and value mapping remember the selected file.

`scripts/selection.py` resolves automatic choices. `scripts/draw.py` builds the display. `scripts/calibrate.py` reopens the exports and original table. `evidence.py` creates the report, ledger and replay. `guard.py` and `workflow.py` validate the release. The [domain guide](guides/domain.md) covers design decisions. The [contract guide](guides/contract.md) covers output fields, optional dependencies and replay. The isolated exercises live in `samples/`, `verify/` and `tests/`.

## Exit codes

Inspection exits 0 and writes only under work. A verified release exits 0 with `completed` and `all_present: true`, including when an optional reader warning applies. Exit 2 indicates a required mapping or a hard failure. Read `result.json` when available and resolve the named issue. A rejected finalization preserves the existing result. MIT license.
