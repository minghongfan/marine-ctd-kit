# Workflow Stages & Artifact Layout

`cruise-multi-flow` executes a deterministic 5-stage scientific workflow wrapped by Phase 0 (`inspect`), independent 5-stage verification (`audit`), and Harbor contract convergence (`finalize`).

## Phase 0: Read-Only `inspect`

- **Command**: `python -B tools/cruise_flow.py inspect --input-dir /input --work-dir /app/work`
- **Behavior**:
  - Always exits `0` without modifying `/input` or `/output`.
  - Reads `/input/case.json` and `/input/task.md` when present.
  - Scans all 3 standard `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`) plus work/input relative paths and any `--extra-env-dir` locations.
  - Discovers CSV, TSV, JSON, and SQLite tables (using strict read-only SQLite connections), inspects shared candidate key columns, computes observed join cardinalities (`1:1`, `1:m`, `m:1`, or unsafe `m:m` alerts), and writes:
    - `work/flow_digest.md`
    - `work/flow.starter.json`
    - `work/inspect_summary.json`

## Stage 1: Multi-Source Intake & Join Reconciliation

- Loads CSV/TSV across `utf-8-sig`, `utf-16`, `gb18030`, and `utf-8`, tabular JSON, and SQLite tables via `file:<path>?mode=ro&immutable=1` + `PRAGMA query_only = ON` + `conn.set_authorizer(...)`.
- Evaluates join key multiplicities on both sides before joining and refuses accidental `m:m` Cartesian fan-out (`JoinCardinalityError`).
- Emits `work/artifacts/join_audit.json` documenting matched keys, unmatched left/right samples, observed cardinality, and row counts per join step.

## Stage 2: Transparent Cleaning & 4 Quality Ledgers

- Emits:
  - `work/artifacts/raw_snapshot.csv`: Immutable post-join, pre-clean snapshot with deterministic `row_id` (`R0001`, ...).
  - `work/artifacts/cleaned.csv`: Analysis table where missing values, instrument sentinels (`-999`, `NA`, `BDL`, `<LOD`, etc.), and invalid numeric tokens remain strictly blank (`""`, never zero-filled), while true physical zeros (`0`, `0.0`) are preserved.
  - `work/artifacts/row_quality.csv`: Row-aligned audit table carrying 4 distinct ledgers (`missing_cols`, `invalid_numeric_cols`, `exact_duplicate_group`, `outlier_cols`).
  - `work/artifacts/cleaning_summary.json`: Ledger totals, outlier thresholds, true-zero counts, and canonical SHA-256 hash of `cleaned.csv`.

## Stage 3: Dual-Track Statistics & Metrics Registry

- Re-reads `cleaned.csv` and `row_quality.csv` as the single source of truth.
- Computes paired parametric and non-parametric inference plus sensitivity checks (Cook's D `> 4/n`, exact duplicates dropped, flagged outliers dropped).
- Emits `work/artifacts/stats_summary.json` and flat canonical `work/artifacts/metrics_registry.json`.

## Stage 4: Publication SVG & 300 DPI PNG Figures

- Generates colorblind-safe Okabe-Ito vector SVGs (`figures/fig1_group_comparison.svg`, `figures/fig2_regression_scatter.svg`) in pure stdlib and 300 DPI PNG counterparts when `matplotlib` is installed.
- Embeds canonical `cleaned.csv` SHA-256 `data_hash`, explicit 95% Student-t CI error-bar definitions, and zero-baseline bar compliance (`y_min <= 0`), indexed in `figures/figures_manifest.json`.

## Stage 5: Programmatic Hydration, Replay & Independent Audit

- Hydrates `work/artifacts/report.md` solely from `metrics_registry.json` via `{{metric_key}}` placeholders and records exact line/value provenance in `work/artifacts/hydration_manifest.json`.
- Emits standalone deterministic `work/artifacts/reproduce.py` (line 1 disables bytecode).
- `audit` independently verifies all 5 stages and fails immediately if any `{{...}}` placeholder remains or if any number in `report.md` drifts from `metrics_registry.json`.
