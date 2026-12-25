# Submission Summary: transect-svg-sync

## Good Task

Marine biogeochemistry and deep-sea hydrography publications routinely combine
heterogeneous vector figures produced across multiple plotting tools:
Kuroshio and Mariana Trench CTD vertical transects, dissolved oxygen minimum
zone (OMZ) profiles, deep-sea station maps, and schematic instrument icons
(CTD rosettes, ROVs, moored buoys). In raw submissions these SVGs suffer from
incompatible `<style>` stylesheets, unresolved CSS custom properties
(`var(...)`) and `hsl()`/`hsla()` notations, collapsed transparency channels,
inconsistent palettes where filled polygons collide with their own stroke color,
fragmented `<tspan>` nomenclature (e.g., `CTD` split from `-O2`), misaligned
icon placements across nested `<g transform>` coordinate frames, and drifting
deliverable filenames under automated benchmark contracts.

`transect-svg-sync` addresses this entire multi-figure harmonization problem
through a reproducible, closed-loop CLI workflow
(`inspect -> plan/spec -> build -> verify -> finalize`) that operates in pure
Python 3.9+ standard library without requiring network calls or external
headless renderers.

## Good Artifact

The packaged skill under `transect-svg-sync/` delivers a self-contained,
stdlib-first engineering toolkit with strict separation of concerns:

- **Skill Instructions & Domain Manuals**:
  - `SKILL.md` (concise closed-loop operating guide with zero early-stop
    shortcuts)
  - `manuals/svg_rules.md` (148 W3C named colors, multiplicative alpha,
    role-locked palette & `fill != stroke` separation, cross-`<tspan>`
    prefix-safe replacement, `<defs><symbol>` label-ancestor binding, and
    nested `<g transform>` SAT collision checks)
  - `manuals/contract_rules.md` (`inspect` 3-path `resources.yaml` scanning,
    explicit `--spec` precedence, non-blocking `warnings[]` convergence,
    dual-mode `output_contract`, `--finalize-values` checks, symlink/path-escape
    rejection, and atomic idempotent writes)
  - `manuals/channels_playbook.md` (Path A `sync`, Path B deterministic
    `compose`, Path C `image_model_requests.json` & backfill verification, and
    immutable `inherit` SHA-256 lock governance)
- **Core Python Engine (`core/`)**:
  - `core/svg_paint.py`: Complete 148 W3C CSS Color 4 named-color table, hex
    3/4/6/8-digit and `rgb`/`rgba`/`hsl`/`hsla` parsers, recursive CSS `var()`
    resolver, `<style>` & inline `style=""` stripper, multiplicative alpha
    compositor, role-locked marine palette mapper, and strict `fill != stroke`
    auto-separator.
  - `core/svg_geometry.py`: Full 2D affine matrix engine (`translate`, `scale`,
    `rotate`, `skewX`, `skewY`, `matrix`), nested `<g transform>` world-space
    text quad extractor, SAT oriented-quad label collision detector, viewBox
    parser, and series-vs-icon classifier.
  - `core/svg_compose.py`: Path A lossless XML sync, single-pass longest-first
    cross-`<tspan>` `terms.csv` engine, `<defs><symbol>` + `<use>`
    label-ancestor binder with `required_counts` verification, Path B
    deterministic marine transect SVG composer, Path C `image_model_requests.json`
    emitter and pure-stdlib PNG/JPEG/BMP/WebP backfill auditor, and immutable
    `style_lock.json` / `symbol_registry.json` SHA-256 verifier.
  - `core/contract.py`: Read-only `inspect` scanner covering all three
    canonical `resources.yaml` locations plus custom paths, explicit `--spec`
    precedence merger, dual-mode `output_contract` checker, `--finalize-values`
    validator, symlink/path-traversal guards, and atomic file replacement.
- **CLI, Examples, Offline Probes & Unit Tests**:
  - `tools/sync_transect.py` exposing `inspect`, `sync`, `compose`, `inherit`,
    `audit`, and `finalize`.
  - `examples/run_ocean_demo.py` demonstrating the complete end-to-end Kuroshio
    & Mariana Trench pipeline in isolated temporary workspaces with zero
    leftover files.
  - `selftest/ocean_probes.py` implementing 6 offline synthetic adversarial
    fault-injection probes.
  - `tests/` providing comprehensive `unittest` coverage across all modules and
    CLI workflows.

## Good Results

All local offline verification suites pass cleanly in pure Python standard
library (`python -B`, zero bytecode, zero external network dependencies, zero
leftover temporary or package artifacts):

- **Offline Synthetic Adversarial Probes (`selftest/ocean_probes.py`)**:
  All 6 offline fault-injection probes pass (`OCEAN PROBES: 6/6 passed`, exit
  code `0`), verifying CSS `var()`/`hsl()` stripping + multiplicative alpha +
  `fill != stroke` separation, cross-`<tspan>` prefix-safe `terms.csv`
  replacement, nested `<g transform>` world-space label collision detection,
  label-ancestor `<use>` binding + `required_counts` mismatch rejection,
  explicit `--spec` precedence + immutable `style_lock.json` tamper rejection,
  and strict allowlist `output_contract` / `--finalize-values` / path-escape
  enforcement with idempotent atomic reruns.
- **End-to-End Offline Demo (`examples/run_ocean_demo.py`)**:
  Completes `inspect -> sync -> compose -> inherit -> audit -> finalize` on
  synthetic Kuroshio/Mariana CTD transects, OMZ profiles, and ROV/CTD/buoy
  icons with exit code `0` and full temp cleanup.
- **Unit Test Suite (`python -B -m unittest discover -s tests -v`)**:
  Comprehensive automated test suite covering paint, geometry, composition,
  contracts, and CLI commands passes with 0 failures, 0 errors, and 0 skips.

*Note: All verification metrics above come exclusively from local offline unit
tests, the offline demo, and the synthetic adversarial probes in
`selftest/ocean_probes.py`; no external benchmark scores are claimed.*
