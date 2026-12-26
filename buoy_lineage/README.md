# `buoy-table-scrub`

Deterministic marine biogeochemistry, CTD hydrography, and deep-sea buoy telemetry table scrubber built in pure-stdlib Python 3.9+.

## Capabilities

- **Multi-encoding & multi-format read-only ingest**: Sniffs `utf-8-sig`, `utf-16` (LE/BE with or without BOM), `gb18030`, and `utf-8`; detects `,`, `\t`, `;`, and `|` delimiters; parses JSON arrays, nested JSON envelopes, and NDJSON-in-`.json` with lossless string preservation; opens SQLite databases strictly read-only (`mode=ro&immutable=1`, `PRAGMA query_only = ON`, and an authorizer blocking all writes, DDL, and `ATTACH`).
- **Exact `Decimal` scientific unit conversion**: Converts pressure (`dbar`, `MPa`, `kPa`, `bar`, `hPa`, `Pa`), temperature (`degC`, `K`, `degF`), mass concentration (`g/L`, `mg/L`, `ug/L`, `ng/L`), dissolved oxygen (`mL/L`, `umol/L`, `mmol/m3`, `mmol/L`, `mg/L`), current velocity (`cm/s`, `m/s`, `mm/s`, `kn`), distance (`km`, `m`, `cm`, `mm`), conductivity (`S/m`, `mS/cm`, `uS/cm`), and arbitrary linear `a * x + b` rules using `decimal.Decimal` with zero IEEE-754 drift.
- **True-zero vs. sentinel/missing isolation**: Preserves genuine physical zeros (`0`, `0.0`, `0.00`, `-0.0` canonicalized cleanly) while mapping blanks, missing strings, and numeric sentinels (`-999`, `-9999`, `9999`, `-99.9`, `99999`, plus spec-defined codes) strictly to blank `""` — never zero-filling.
- **Explicit primary-key deduplication & four CSV ledgers**: Supports `retain_with_flag`, `keep_first`, `keep_last`, and `keep_most_complete`, separates exact duplicates from conflicting primary-key duplicates, screens outliers via physical bounds, Tukey `1.5xIQR`, and Modified-Z `|M| > 3.5`, and emits `raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, and `cell_changelog.csv`.
- **Zero-drift replay & Harbor contract convergence**: Generates deterministic `reproduce.py`, verifies byte-for-byte SHA-256 identity in an isolated temporary directory, inspects all three `resources.yaml` paths, enforces dual-mode open vs. strict `output_contract`, and finalizes atomically via `--finalize-values`.

## Package Layout

```text
buoy-table-scrub/
  SKILL.md                 # Closed-loop skill instructions (inspect -> plan/spec -> build -> verify -> finalize)
  SUBMISSION.md            # Factual task, artifact, and offline verification summary
  README.md                # Package overview and commands
  LICENSE.txt              # MIT License
  manuals/
    scrubbing_rules.md     # Ingestion, true-zero/sentinel, dedup, outlier, and 4-ledger rules
    decimal_units.md       # Exact Decimal unit registry and custom linear transforms
    contract_rules.md      # Harbor discovery, dual-mode output_contract, and security rules
  core/
    __init__.py
    encoding_sniff.py      # Sniffer, delimiter/JSON/SQLite readers, path security, atomic I/O
    cell_lineage.py        # Decimal units, cell cleaning, PK dedup, outliers, ledgers, replay
    contract.py            # Harbor inspect, YAML stdlib fallback, dual-mode contract, finalize
  tools/
    scrub_buoy.py          # CLI: inspect, scrub, verify, finalize
  selftest/
    ocean_probes.py        # 6 offline synthetic adversarial fault-injection probes
  examples/
    run_ocean_demo.py      # 5-format offline end-to-end demo (zero leftover files)
  tests/                   # Comprehensive Python unittest suite
```

## Quick Verification

Run from inside `buoy-table-scrub/`:

```bash
python -B tools/scrub_buoy.py --help
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```
