# Submission Summary: bathymetry-deck-fit

## Good Task

Marine research groups, hydrographic observatories, and deep-sea expedition teams routinely need to migrate scientific content—starting presentation drafts, CTD rosette station tables, and multibeam bathymetry figure assets—onto an institutional light+dark PowerPoint template under strict branding and Harbor output contracts. Generic slide generators break institutional decks in recurring, measurable ways: they mutate slide master/layout/theme XML parts, omit explicit placeholder `<p:spPr><a:xfrm>` bounds, leave empty `Title 1` or unrequested footer placeholders visible, rely on `<a:normAutofit>`/`<a:spAutoFit>` tags that render inconsistently across viewers, shrink short titles unnecessarily or let long titles overflow, render dark-on-dark low-contrast text on abyssal dark layouts, stretch bathymetric swath figures beyond 5% aspect distortion, leak internal `case_id` identifiers onto cover slides, or drop rows from source CTD CSV datasets.

`bathymetry-deck-fit` solves this task through a deterministic, closed-loop five-stage workflow (`inspect -> plan/spec -> build -> verify -> finalize`) backed by an independent pure-stdlib OOXML auditor and strict Harbor contract convergence.

## Good Artifact

The skill package is self-contained, Python 3.9+ compatible, pure-English, and adheres strictly to packaging and runtime hygiene constraints:

- **Entry workflow (`SKILL.md`)**: Concise operational specification guiding the full closed loop from read-only inspection through independent OOXML audit and Harbor contract finalization, supported by focused reference manuals in `manuals/`.
- **Core library (`core/`)**:
  - `core/contract.py`: Symlink and path-escape guards, atomic file writers, three-path `resources.yaml` discovery, dual-mode (`open` vs strict `allowed_files`) output contract evaluator, and `--finalize-values` convergence validator.
  - `core/template_probe.py`: Pure-stdlib OOXML template inspector resolving slide masters, layouts, inherited placeholder bounds and font sizes, light/dark backgrounds, WCAG 2.1 luminance/contrast, natural image pixel dimensions, starting deck contents, and asset inventories; emits `fit_digest.md` and `fit.starter.json`.
  - `core/slide_migrate.py`: Source-bound template adapter performing verbatim SHA-256-verified restoration of `ppt/slideMasters/*.xml`, `ppt/slideLayouts/*.xml`, and `ppt/theme/*.xml`, explicit `<p:spPr><a:xfrm>` materialization, complete unused empty placeholder removal (including empty `Title 1` and unrequested footers), conditional `14-28 pt` `MSO_ANCHOR.MIDDLE` title shrinking only on height overflow, global `<a:normAutofit>`/`<a:spAutoFit>` elimination, WCAG contrast remediation on light and dark layouts, `<= 5%` image aspect ratio fitting, cover `case_id` sanitization, and strict 1-to-1 CSV/table/list row binding.
- **CLIs (`tools/`)**:
  - `tools/fit_bathymetry_deck.py`: Unified `inspect`, `build`, and `finalize` CLI with pure-stdlib `--help` support.
  - `tools/audit_deck_ooxml.py`: Independent pure-stdlib OOXML auditor verifying all ten structural, visual, and source-binding invariants directly from `.pptx` zip XML parts without depending on `python-pptx` or `PIL`.
- **Offline verification (`selftest/`, `examples/`, `tests/`)**:
  - `selftest/ocean_probes.py`: Six offline synthetic adversarial fault-injection probes.
  - `examples/run_ocean_demo.py`: End-to-end offline synthetic demonstration generating a light+dark institutional marine template, starting deck, multibeam PNG swath, and CTD CSV in an isolated temporary directory and cleaning up completely.
  - `tests/`: Comprehensive `unittest` suite exercising contract rules, probe logic, migration invariants, auditor fault detection, CLI execution, and pure-stdlib import isolation.

## Good Results

All local offline verification checks pass cleanly with zero leftover files or bytecode artifacts:

- **Offline synthetic adversarial probes (`python -B selftest/ocean_probes.py`)**: `OCEAN PROBES: 6/6 passed` (`rc=0`), verifying verbatim template SHA-256 tamper detection, unused empty `Title 1` removal and missing `<a:xfrm>` detection, short-title inheritance vs `14-28 pt` `MSO_ANCHOR.MIDDLE` long-title shrink and `<a:normAutofit>` banning, dark-on-dark WCAG contrast remediation and `> 5%` image aspect distortion detection, cover `case_id` leak and unrequested footer detection, and 1-to-1 CSV row binding plus strict Harbor `output_contract` rejection.
- **Offline end-to-end synthetic demo (`python -B examples/run_ocean_demo.py`)**: Exits `0` across `inspect -> build -> audit_deck_ooxml -> finalize` on a 5-slide light+dark Mariana Trench CTD expedition deck (`13` preserved template XML parts verified SHA-256 identical, `0` audit violations across `3` light and `2` dark slides, `converged: true`).
- **Unit test suite (`python -B -m unittest discover -s tests -v`)**: Full unit and integration test coverage across `core/`, `tools/`, `selftest/`, and `examples/` with 0 failures, 0 errors, and 0 skips.
- **Pure-stdlib CLI isolation**: Both `tools/fit_bathymetry_deck.py --help` and `tools/audit_deck_ooxml.py --help` succeed with third-party modules (`pptx`, `PIL`, `lxml`, `yaml`, `fitz`, `numpy`) import-blocked.

Note: All reported results above are from offline synthetic adversarial probes, demos, and unit tests run within this skill package; no external or official leaderboard benchmark scores are claimed.
