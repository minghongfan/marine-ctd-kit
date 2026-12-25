# transect-svg-sync

Production-grade scientific Agent Skill for synchronizing, composing,
inheriting, and auditing **Marine Biogeochemistry, CTD Hydrography, and
Deep-Sea Observation** SVG figure series.

## Key Capabilities

- **Read-Only `inspect` First**: Partitions workspace SVGs into scientific
  `series` figures vs reusable `icon` assets, parses `case.json`, `task.md`,
  `terms.csv`/`terms.json`, and all three canonical `resources.yaml` paths, and
  writes `series_digest.md` + `series.starter.json`.
- **Path A — Lossless XML Restyle (`sync`)**:
  - Strips `<style>` blocks and inline `style=""` into explicit presentation
    attributes.
  - Resolves recursive CSS `var(...)`, `hsl()`/`hsla()`, `rgb()`/`rgba()`,
    3/4/6/8-digit hex, and all **148 W3C CSS named colors** with multiplicative
    alpha composition.
  - Applies role-locked marine palettes (`background`, `land_benthic`,
    `primary_data`, `secondary_data`, `highlight`, `stroke_axis`, `text`,
    `grid_subtle`) and enforces `fill != stroke`.
  - Normalizes icons into `<defs><symbol>` and binds `<use href="#...">` inside
    the nearest label ancestor `<g>` with strict `required_counts` verification.
  - Performs single-pass, longest-first, prefix-safe `terms.csv` replacement
    across split `<tspan>` nodes.
  - Evaluates nested `<g transform>` 2D affine stacks to audit world-space text
    label collisions via Separating Axis Theorem (SAT).
- **Path B — Deterministic `compose`**: Synthesizes publication-grade marine
  hydrographic transect SVGs deterministically from structured JSON specs.
- **Path C — Image-Model Requests & Backfill Audit**: Emits
  `image_model_requests.json` with locked palette constraints and verifies
  returned PNG/JPEG/BMP/WebP/SVG backfill dimensions, aspect ratio, and
  optional palette harmony.
- **Immutable `inherit` Mode**: Exports SHA-256 sealed `style_lock.json` and
  `symbol_registry.json` and synchronizes downstream figures read-only while
  rejecting any tampered lock file.
- **Harbor Contract & Atomic Safety**: Enforces explicit `--spec` precedence,
  non-blocking `warnings[]` convergence, dual-mode `output_contract` (open vs
  strict `allowed_files`), `--finalize-values` validation, symlink/path-escape
  rejection, and atomic idempotent file replacement.

## CLI Quick Reference

```bash
python -B tools/sync_transect.py inspect --root <ws> --work-dir <work>
python -B tools/sync_transect.py sync --root <ws> --spec <spec.json> --emit-locks
python -B tools/sync_transect.py compose --root <ws> --spec <compose_spec.json>
python -B tools/sync_transect.py inherit --root <ws> --spec <spec.json> --style-lock <lock.json> --symbol-registry <reg.json>
python -B tools/sync_transect.py audit --root <ws> --target-dir <out> --spec <spec.json>
python -B tools/sync_transect.py finalize --root <ws> --out-dir <out> --spec <spec.json> --finalize-values <contract_values.json>
```

## Verification

```bash
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```
