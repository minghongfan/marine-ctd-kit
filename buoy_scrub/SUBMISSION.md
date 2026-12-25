# Submission Summary: `buoy-table-scrub` (Q01)

## Good Task

Real-world marine biogeochemistry, CTD hydrography, and moored Argo/BGC buoy observation archives routinely suffer from silent data corruption during tabular cleaning: mixed shipboard encodings (UTF-8 with BOM, UTF-16 TSVs, legacy GB18030 mooring logs, nested JSON/NDJSON exports, and SQLite cruise databases), IEEE-754 floating-point drift during unit conversions (`dbar` to `MPa`, `degC` to `K`, `mL/L` to `umol/L` dissolved oxygen), missing/sentinel codes (`-999`, `-99.9`, `NA`, `null`) erroneously zero-filled or conflated with genuine physical zeros (`0.0 dbar` surface pressure, `0.00 umol/L` anoxic water), unflagged primary-key conflicts, and non-reproducible manual edits that violate strict submission contracts.

`buoy-table-scrub` addresses this end-to-end engineering task through a closed-loop `inspect -> plan/spec -> build -> verify -> finalize` CLI workflow written in zero-dependency pure-stdlib Python 3.9+.

## Good Artifact

The skill package is self-contained under `buoy-table-scrub/` and consists strictly of plain UTF-8 (no BOM), LF-terminated `.md`, `.py`, `.json`, `.txt`, and `.csv` assets:

- **Skill Playbook & Manuals**: `SKILL.md` (strictly within 80-105 lines, enforcing the complete 5-stage loop with zero early-stop shortcuts) plus focused manuals (`manuals/scrubbing_rules.md`, `manuals/decimal_units.md`, `manuals/contract_rules.md`).
- **Core Pure-Stdlib Modules**:
  - `core/encoding_sniff.py`: multi-encoding sniffer (`utf-8-sig`, `utf-16`, `utf-8`, `gb18030`), delimiter detector (`,`, `\t`, `;`, `|`), JSON/NDJSON exact-string loader, read-only SQLite reader (`mode=ro&immutable=1` + `PRAGMA query_only = ON` + read-only authorizer), symlink/path-escape guards, and atomic `os.replace` I/O.
  - `core/cell_lineage.py`: exact `Decimal` unit conversion registry and linear `a * x + b` transforms, true-zero vs. sentinel/missing isolation, 4 explicit primary-key deduplication policies with exact-vs-conflict detection, pure-Decimal Tukey `1.5xIQR` / Modified-Z `|M| > 3.5` / range outlier screening, 4 separate auditable CSV ledgers (`raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, `cell_changelog.csv`), deterministic `reproduce.py` generation, and isolated double-run SHA-256 replay verification.
  - `core/contract.py`: Harbor input discovery across all three `resources.yaml` paths with pure-stdlib YAML fallback, dual-mode open vs. strict `output_contract` evaluation (`output_contract_check.needs_agent_mapping` and `contract_valid`), and atomic idempotent `--finalize-values` convergence enforcing `case_id` identity and mandatory keys.
- **CLI, Probes, Demo, and Unit Tests**: `tools/scrub_buoy.py` (`inspect`, `scrub`, `verify`, `finalize`), `selftest/ocean_probes.py` (6 offline synthetic adversarial fault-injection probes), `examples/run_ocean_demo.py` (5-format offline workflow demo), and a comprehensive `unittest` suite under `tests/`.

## Good Results

All validation evidence is strictly offline, deterministic, and reproducible directly inside the skill package without external services or fabricated benchmark scores:

- **Offline Synthetic Adversarial Probes (`selftest/ocean_probes.py`)**: `6/6` probes pass (`OCEAN PROBES: 6/6 passed`, exit code `0`, zero leftover files), covering:
  1. Multi-encoding ingest (`utf-8-sig`, `utf-16`, `gb18030`, NDJSON) and read-only SQLite authorizer write/DDL/ATTACH blocking with SHA-256 source immutability.
  2. Exact `Decimal` unit conversions on IEEE-754 float-trap marine measurements with zero rounding drift.
  3. True-zero (`0`, `0.0`, `0.00`, `-0.0`) preservation alongside strict sentinel/missing-to-blank isolation.
  4. All four primary-key deduplication policies, exact vs. conflicting duplicate detection, and Tukey/Modified-Z/range outlier flagging across all four CSV ledgers.
  5. Double-run zero-drift SHA-256 replay via generated `reproduce.py` plus single-byte tamper detection failure test.
  6. Harbor `inspect` across all three `resources.yaml` paths, strict `allowed_files` contract detection, `--finalize-values` refusal on `case_id` mismatch and missing mandatory keys, path-escape/symlink rejection, atomic idempotent reruns, and soft-advisory routing into `warnings[]`.
- **End-to-End Synthetic Demo (`examples/run_ocean_demo.py`)**: Executes `inspect -> scrub -> verify -> finalize` across temporary UTF-8-BOM CSV, UTF-16 TSV, GB18030 CSV, JSON, and SQLite fixtures with exit code `0` and zero leftover files.
- **Unit & Package Hygiene Suite (`python -B -m unittest discover -s tests -v`)**: Verifies all core modules, CLI subcommands, pure-stdlib `--help` execution with optional third-party imports blocked, Python 3.9+ AST compatibility, and strict packaging hygiene (UTF-8 no-BOM, LF line endings, allowed extensions, zero forbidden imports or temp-dir helpers, zero bytecode artifacts).
