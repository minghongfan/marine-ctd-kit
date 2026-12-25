# Channels Playbook (Path A, Path B, Path C & Immutable Inherit)

Choose the channel based on Stage 1 `inspect` findings and task requirements.

## Path A — Lossless XML Restyle (`sync`)

Use when one or more source series SVGs already exist (for example, exported
Kuroshio CTD cross-sections or Mariana Trench oxygen profiles with messy CSS).

```bash
python -B tools/sync_transect.py sync \
  --root <workspace> \
  --spec <work/series.spec.json> \
  --out-dir <out> \
  --work-dir <work> \
  --emit-locks \
  --strict-counts
```

Key operations performed in deterministic order:
1. Strip `<style>` and inline `style=""`; resolve `var()`, `hsl()`, 148 W3C
   colors, and multiplicative alpha.
2. Remap paint roles onto the locked marine palette and separate any
   `fill == stroke` collisions.
3. Run single-pass prefix-safe cross-`<tspan>` terminology replacement from
   `terms.csv` / `terms.json`.
4. Inject icon `<symbol>` elements into `<defs>`, bind `<use href="#...">`
   into matching label ancestor `<g>` groups, and verify `required_counts`.
5. Run nested `<g transform>` affine label collision audit.
6. Optionally export immutable `style_lock.json` and `symbol_registry.json`.

## Path B — Deterministic Synthesis (`compose`)

Use when no source vector figure exists (or a clean baseline transect must be
synthesized directly from structured hydrographic station measurements).

```bash
python -B tools/sync_transect.py compose \
  --root <workspace> \
  --spec <compose_spec.json> \
  --out kuroshio_transect.svg \
  --out-dir <out> \
  --emit-locks
```

`compose` produces byte-identical SVGs across repeated runs with explicit
attributes, zero `<style>` tags, built-in or locked marine instrument symbols
(`icon-ctd-rosette`, `icon-rov`, `icon-moored-buoy`), bathymetry mask, OMZ
shaded band, downward-increasing depth axis, and mathematically collision-free
label layout.

## Path C — Image-Model Request & Backfill Audit

Use when a multi-panel marine layout reserves an illustrated raster slot (such
as a deep-sea hydrothermal vent chimney inset or benthic lander illustration):

1. Add `illustrated_slots` entries to your spec (`slot_id`, `title`, `width`,
   `height`, `expected_filename`, `style_notes`).
2. `sync` or `compose` emits `image_model_requests.json` containing exact
   pixel targets, aspect ratio, and locked palette hex constraints.
3. Once external/user-supplied assets are placed into `<assets_dir>`, run:
   ```bash
   python -B tools/sync_transect.py audit \
     --root <workspace> \
     --target-dir <out> \
     --image-requests <work/image_model_requests.json> \
     --assets-dir <assets_dir>
   ```
   The pure-stdlib header parser verifies PNG, JPEG, BMP, WebP, and SVG
   dimensions and aspect ratio drift, and uses Pillow (when available) to check
   pixel-level palette harmony.

## Immutable `inherit` Mode

Use when synchronizing a second batch of figures (e.g., supplemental cruise
transects) that must match a previously locked master figure series exactly.

```bash
python -B tools/sync_transect.py inherit \
  --root <downstream_ws> \
  --spec <downstream_spec.json> \
  --style-lock <master_work/style_lock.json> \
  --symbol-registry <master_work/symbol_registry.json> \
  --out-dir <downstream_out>
```

Guarantees:
- Both `style_lock.json` (`lock_sha256`) and `symbol_registry.json`
  (`registry_sha256`) are cryptographically verified before processing. Any
  modification triggers `LOCK_INTEGRITY_ERROR` and non-zero exit.
- Both files are opened strictly read-only and verified unchanged post-run
  (`lock_files_immutable: true`).
- Downstream SVGs inherit the exact locked palette, typography, stroke widths,
  and registered `<symbol>` definitions.
