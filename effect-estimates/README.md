# Effect Estimates

Run a declared analysis of a single experimental cohort. The program reads CSV, TSV or SQLite, verifies optional mirrors and writes auditable effect estimates.

The build and verification commands accept `--input`, `--work` and `--output` as aliases for `-i`, `-w` and `-o`. The generated replay accepts `--input` and `--output` and manages its own scratch directory.

## Install

Use Python 3.9 or newer. Install compatible numerical libraries in your environment.

```sh
python3 -B -m pip install "numpy>=1.23" "scipy>=1.11"
```

The scripts use local files only. Exploratory summaries can run with the standard library. Inference requires both packages.

## Layout

- `SKILL.md` gives the operating sequence and a complete design example.
- `scripts/estimate.py` audits and fits. `scripts/recheck.py` recomputes the saved results.
- `scripts/source_tools.py` handles read-only queries and derived columns. `scripts/methods.py` implements the additional tests.
- `scripts/guard.py` and `scripts/delivery.py` protect inputs and validate the release.
- `guides/` explains design choices, output contracts and fallback behavior.
- `samples/` and `tests/` contain offline checks that use temporary directories.

## Quickstart

Run these commands from the package directory.

```sh
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

For a real run, put `case.json`, `task.md` and the source table in `inputs`. Use separate directories. Review the starter from the first command, then save the approved specification as scratch/design.json before estimating.

```sh
python3 -B scripts/estimate.py -i inputs -w scratch -o delivery --inspect
python3 -B scripts/estimate.py -i inputs -w scratch -o delivery
python3 -B scripts/recheck.py -i inputs -w scratch -o delivery
```

Exit 0 means the requested stage succeeded. An audit-only run leaves a partial checkpoint. Exit 2 indicates a blocked analysis or invalid release. Read the uncertainty field, retain any usable summaries and correct the issue before reporting. Scientific cautions appear in warnings.

## Evidence
Read raw_snapshot.csv and cleaned.csv together. Missing measurements stay blank in the clean table.
Use row_quality.csv to distinguish missing cells, invalid numbers, duplicate groups and outliers.
Read descriptives.csv and posthoc.csv alongside assumptions.json and analysis_evidence.json.
The SVGs in figures/ carry source row identifiers for each point. The verifier recreates each artifact from the selected records.
Undeclared integer variables with two to six levels prompt an advisory when used numerically.

## Contract review
Use --inspect to prepare a digest and a starter in work. Build or rerun a draft in the same destination.
When needs_agent_mapping lists unresolved fields, supply verified values with --finalize-values contract_values.json.
The overlay must match the declared types and the verified source, specification and delivery hashes.
The six offline synthetic fault probes in verify/spec_probes.py are local checks, not official scores.
