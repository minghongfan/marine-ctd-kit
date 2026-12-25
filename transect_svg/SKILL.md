---
name: transect-svg-sync
description: >
  Synchronize, restyle, compose, inherit, and audit scientific SVG figure series
  with lossless XML attribute normalization, role-locked palettes, symbol
  binding, prefix-safe cross-tspan terminology sync, affine label-collision
  audits, and Harbor output-contract finalization.
---

# `transect-svg-sync`

Synchronize multi-figure scientific SVG series through a strict five-stage closed loop (`inspect -> plan/spec -> build -> verify -> finalize`). Never skip `inspect`, `audit`, or `finalize`.

## Mandatory Closed-Loop Workflow (4 Core Commands)

### Stage 1 — Read-Only `inspect` (Always First, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/sync_transect.py" inspect --root /input --work-dir /app/work
```
Partitions discovered SVGs into `series` vs `icon` assets, reads `case.json`, `task.md`, `terms.csv`/`terms.json`, scans all 3 `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`), and writes `/app/work/series_digest.md` + `/app/work/series.starter.json`.

### Stage 2 — `plan/spec` Lock (`/app/work/series_spec.json`)
Refine `/app/work/series.starter.json` into `/app/work/series_spec.json`. Explicit `--spec` keys are NEVER overwritten by auto-discovery:
```json
{
  "case_id": "CASE-05",
  "channel": "sync",
  "series_svgs": ["fig1.svg", "fig2.svg"],
  "icon_svgs": ["icons/sensor.svg"],
  "terms_path": "terms.csv",
  "icon_bindings": [{"label": "Station A", "symbol_id": "icon_sensor"}],
  "required_counts": {"icon_sensor": 2},
  "output_dir": "/app/output"
}
```

### Stage 3 — `build` (Channel Execution: `sync`, `compose`, or `inherit`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/sync_transect.py" sync --root /input --spec /app/work/series_spec.json --work-dir /app/work --out-dir /app/output --emit-locks
```
- **Path A (`sync`)**: Lossless XML restyle stripping `<style>`, `var()`, `hsl()`/`hsla()`, resolving 148 W3C colors + multiplicative alpha, enforcing `fill != stroke`, `<defs><symbol>` + `<use>` label-ancestor binding with exact `required_counts`, and prefix-safe single-pass cross-`<tspan>` `terms.csv` sync.
- **Path B (`compose`)**: Replace `sync` with `compose --spec /app/work/series_spec.json --out-dir /app/output` for deterministic SVG synthesis.
- **Path C (Image-Model Requests)**: Declare `illustrated_slots` to emit `image_model_requests.json` and backfill-audit returned assets.
- **Immutable `inherit`**: Replace `sync` with `inherit --style-lock /app/work/style_lock.json --symbol-registry /app/work/symbol_registry.json` to enforce immutable SHA-256-verified locks.

### Stage 4 — `verify` (`audit`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/sync_transect.py" audit --root /input --target-dir /app/output --spec /app/work/series_spec.json
```
Verifies zero remaining `<style>`, `var()`, `hsl()`, or `fill == stroke` collisions, exact `required_counts`, nested `<g transform>` 2D affine label-collision checks, and backfill geometry. Soft geometry/renderer/multi-width advisories stay strictly in `warnings[]` (`exit 0`, `status: "completed"`).

### Stage 5 — `finalize`
Prepare `/app/work/contract_values.json` (`case_id`, `status`, `outputs`; pass `--finalize-values` for contract verification and strict `allowed_files` convergence):
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/sync_transect.py" finalize --root /input --out-dir /app/output --spec /app/work/series_spec.json --finalize-values /app/work/contract_values.json
```
Strictly rejects `case_id` mismatches, missing mandatory keys/fields, symlinks, and `..` escapes; writes canonical `/app/output/result.json` (open mode or when permitted) and `/app/work/finalize_manifest.json`.

## Reference Manuals & Local Checks
- `manuals/svg_rules.md`, `manuals/contract_rules.md`, `manuals/channels_playbook.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py` and `python3 -B -m unittest discover -s tests -v`.
