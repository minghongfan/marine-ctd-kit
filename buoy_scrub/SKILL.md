---
name: buoy-table-scrub
description: Deterministic marine biogeochemistry, CTD hydrography, and deep-sea buoy telemetry table scrubber with multi-encoding ingest, exact Decimal unit conversion, true-zero vs. sentinel isolation, primary-key deduplication, 4 auditable CSV ledgers, zero-drift replay verification, and Harbor contract finalization.
---

# Buoy Table Scrub (`buoy-table-scrub`)

Execute the full five-stage closed loop (`inspect -> plan/spec -> build -> verify -> finalize`) on every tabular cleaning task without early-stop shortcuts or source mutation.

## Core Invariants

1. **Read-Only Ingestion**: Never mutate `/input` files. Open SQLite strictly read-only (`file:...?mode=ro&immutable=1`, `PRAGMA query_only = ON`, and a write/DDL/ATTACH-blocking authorizer).
2. **Exact `Decimal` Arithmetic**: Perform all unit conversions (`dbar/MPa/kPa/bar`, `degC/K/degF`, `mg/L`, `ug/L`, `mL/L`, `umol/L`, `cm/s`, `km`, `hPa`, or custom `a * x + b`) with `decimal.Decimal` — never binary `float`.
3. **True-Zero vs. Sentinel Isolation**: Never zero-fill missing cells. Map blanks, missing tokens (`NA`, `NaN`, `null`, `--`), and sentinels (`-999`, `-9999`, `9999`, custom codes) strictly to `""` in `cleaned.csv` while preserving genuine physical zeros (`0`, `0.0`, `-0.0`).
4. **Four Auditable CSV Ledgers**: Always emit UTF-8 (no BOM) LF ledgers `raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, and `cell_changelog.csv`, plus deterministic `reproduce.py`.
5. **Harbor Contract Discipline**: Probe all three `resources.yaml` paths during `inspect`, distinguish open vs. strict `allowed_files`, reject symlinks/path escapes, and never demote soft advisories to `partial`.

## Closed-Loop Workflow (4 Core Commands)

### Stage 1 — Read-Only Inspect (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/scrub_buoy.py" inspect --input-dir /input --work-dir /app/work
```
Reviews `/input/case.json`, `/input/task.md`, attachments, and all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`), emitting `/app/work/buoy_digest.md` and `/app/work/scrub.starter.json`.

### Stage 2 — Plan & Author `/app/work/scrub.spec.json`
Refine `/app/work/scrub.starter.json` into `/app/work/scrub.spec.json` (see `manuals/scrubbing_rules.md` & `manuals/decimal_units.md`):
```json
{
  "case_id": "CASE-01",
  "source_path": "/input/data.csv",
  "primary_key": ["station_id", "depth_m"],
  "dedup_policy": "retain_with_flag",
  "numeric_columns": ["temp_c", "salinity_psu"],
  "column_sentinels": {"salinity_psu": ["-999", "-9999"]},
  "unit_conversions": {"pressure_dbar": {"from": "dbar", "to": "MPa"}},
  "bounds": {"salinity_psu": [0, 45]}
}
```

### Stage 3 — Build (Scrub + Emit 4 Ledgers & `reproduce.py`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/scrub_buoy.py" scrub --spec /app/work/scrub.spec.json --out-dir /app/work/scrub_out --case-json /input/case.json
```
Inspect `scrub_report.json` to confirm row counts, preserved true zeros, sentinel-to-blank logs, exact vs. conflicting PK duplicates, outlier flags (Tukey `1.5xIQR` & Modified-Z `|M| > 3.5`), and post-scrub double-run replay.

### Stage 4 — Verify (Zero-Drift Replay & Invariant Audit)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/scrub_buoy.py" verify --out-dir /app/work/scrub_out --case-json /input/case.json
```
Replays `reproduce.py` in isolation and verifies byte-for-byte SHA-256 identity across all four CSV ledgers.

### Stage 5 — Finalize (Atomic Idempotent Contract Convergence)
In open mode with zero missing mandatory keys, omit `--finalize-values`; pass `--finalize-values /app/work/contract_values.json` ONLY when `output_contract_check.needs_agent_mapping` is `true` or mandatory custom keys are declared:
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/scrub_buoy.py" finalize --out-dir /app/output --work-dir /app/work/scrub_out --case-json /input/case.json
```
Confirm exit code `0`, `status: "completed"`, `contract_valid: true`, and canonical `/app/output/result.json` (or custom `manifest_filename` under strict `allowed_files`). Soft advisories belong strictly in `warnings[]`.

## Failure Policy & References
- **Hard refusals (`exit 1`)**: `case_id` mismatch, missing mandatory keys when claiming `completed`, strict `allowed_files` mismatch (`needs_agent_mapping: true`), symlink/path-escape (`PathSecurityError`), or replay SHA-256 drift.
- Manuals: `manuals/scrubbing_rules.md`, `manuals/decimal_units.md`, `manuals/contract_rules.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py` and `python3 -B -m unittest discover -s tests -v`.
