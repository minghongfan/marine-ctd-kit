# cruise-multi-flow

`cruise-multi-flow` is a production-grade scientific workflow skill for **Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation**. It executes a closed-loop 5-stage pipeline that reconciles heterogeneous oceanographic data sources (station metadata CSVs, Niskin bottle chemistry TSVs, JSON catalogs, and read-only CTD SQLite archives) into audited statistical tables, colorblind-safe publication figures, programmatically hydrated reports, and deterministic replay scripts.

## Package Layout

- `SKILL.md` — Agent skill protocol (`inspect -> plan/spec -> build -> verify -> finalize`).
- `SUBMISSION.md` — Factual summary of task, artifact architecture, and offline verification.
- `manuals/` — Reference guides for workflow stages, join/cleaning/statistics rules, and Harbor output contracts.
- `tools/cruise_flow.py` — Unified CLI (`inspect`, `run`, `audit`, `finalize`).
- `core/` — Modular implementation:
  - `core/io_safety.py`: Path containment, symlink rejection, atomic UTF-8 LF writes, multi-encoding reader, stdlib YAML fallback.
  - `core/contract.py`: Multi-path `resources.yaml` discovery, dual-mode `open`/`strict` output contracts, `--finalize-values` validation.
  - `core/ingest_join.py`: Stage 1 multi-source intake + read-only SQLite + join cardinality guard (`1:1`, `1:m`, `m:1`, refuse `m:m`) and Stage 2 transparent cleaning + 4 quality ledgers.
  - `core/flow_stats.py`: Stage 3 dual-track parametric & non-parametric statistics (with SciPy acceleration and pure-stdlib fallbacks) + `metrics_registry.json`.
  - `core/report_hydrate.py`: Stage 4 Okabe-Ito SVG/PNG figures with `data_hash`, Stage 5 `{{metric_key}}` hydration, `reproduce.py`, and independent 5-stage `audit`.
- `selftest/ocean_probes.py` — 6 offline synthetic adversarial fault-injection probes.
- `examples/run_ocean_demo.py` — End-to-end 5-stage multi-source synthetic cruise demo.
- `tests/` — Comprehensive `unittest` suite.

## Quickstart

```bash
python -B tools/cruise_flow.py --help
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```

## Runtime Dependencies

- **Required**: Python 3.9+ standard library only (`--help`, `inspect`, `run`, `audit`, `finalize`, SVG export, and pure-stdlib math all execute without third-party packages).
- **Optional Accelerators**: `numpy`, `scipy`, `matplotlib` (for 300 DPI PNG export alongside deterministic SVG), and `PyYAML` (all wrapped in `try/except ImportError` with graceful fallbacks and soft advisories).

## License

MIT License (see `LICENSE.txt`).
