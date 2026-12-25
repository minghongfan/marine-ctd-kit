# Submission Summary — `cruise-paper-deck`

## Good Task

Converting oceanographic research cruise manuscripts into decision-ready
scientific presentations requires far more than bullet extraction. Marine
biogeochemistry and CTD hydrography papers routinely combine dense multi-station
parameter tables, negative oxygen or aragonite saturation anomalies, benthic
lander flux budgets, and sideways-rotated landscape PDF figure pages
(`pdflscape` `/Rotate 90` or `/Rotate 270`). Standard ad-hoc slide generators
routinely clip rotated figures, stretch aspect ratios beyond readable tolerances,
draw negative bars directly over category axis labels, fabricate or misquote
quantitative units without page traceability, leak internal benchmark `case_id`
identifiers onto title slides, or fail silently when container tools such as
LibreOffice are absent.

`cruise-paper-deck` addresses this end-to-end engineering task through a
disciplined five-stage closed loop (`inspect -> plan/spec -> build -> verify ->
finalize`) anchored to strict Harbor output-contract convergence and pure-stdlib
CLI resilience.

## Good Artifact

The packaged skill is self-contained, 100% pure English, Python 3.9+ compatible,
and organized into clean modular components:

- **Skill Instructions & Manuals**: `SKILL.md` (strictly concise closed-loop
  playbook without early-stop shortcuts) supported by three focused manuals in
  `manuals/` covering layout/typography (`deck_design_rules.md`), provenance and
  Harbor contracts (`evidence_and_contract.md`), and visual audit/rollback
  (`visual_audit_playbook.md`).
- **Contract & Security Layer (`core/contract.py`)**: Checks all three canonical
  `resources.yaml` paths with a pure-stdlib YAML fallback, enforces dual-mode
  `output_contract` (`open` vs strict `allowed_files` with
  `output_contract_check.needs_agent_mapping` and `contract_valid`), validates
  `--finalize-values` overlays while refusing `case_id` mismatches or missing
  mandatory keys, performs sibling-temp atomic writes, and rejects symlinks and
  parent-directory escapes.
- **Read-Only Manuscript Ingestion (`core/paper_ingest.py`)**: Extracts paged
  text and tables from PDF or Markdown manuscripts, applies PyMuPDF
  `rotation_matrix` transforms to render upright **300 DPI auto-cropped figures**
  (`assets/fig_XX.png`) from rotated pages, suppresses optional-package stdout
  chatter so CLI output remains valid JSON, inspects PPTX template themes and
  layouts via stdlib XML, and writes `paper_digest.md` and `deck.starter.json`
  with guaranteed `exit 0`.
- **Evidence-First 16:9 Native Builder (`core/deck_layout.py`)**: Constructs
  native `13.333" x 7.5"` widescreen PPTX slides across eight archetypes
  (`cover`, `kpi_bar`, `multi_card`, `process`, `figure_split`,
  `academic_table`, `chart`, `closing`), preserves image aspect ratios within
  `<= 5%` distortion, formats 3-line academic tables via DrawingML XML borders,
  anchors negative-bar chart category labels to axis `LOW`, attaches structured
  speaker notes with pacing budgets, strips internal `case_id` values from
  slide-visible content, and emits `evidence_map.json` linking quantitative
  claims to source `page` and verbatim `quote`.
- **Independent Visual Audit & Bounded Micro-Shrink (`core/deck_audit.py`)**:
  Re-opens the saved `.pptx` independently to detect overlaps, edge clipping,
  text overflow, aspect distortion, negative-bar axis collisions, 3-line table
  conformance, and `case_id` leaks; executes bounded font micro-shrink with
  readability-floor enforcement and byte-for-byte rollback when the floor is
  breached or overlap fails to improve; runs optional LibreOffice + PyMuPDF
  raster checks with non-blocking advisory fallback warnings in `warnings[]`.
- **CLI, Synthetic Demo & Verification**: `tools/build_cruise_deck.py` exposes
  `inspect`, `build`, `audit`, and `finalize` with pure-stdlib `--help` safety;
  `examples/run_ocean_demo.py` exercises the complete offline workflow;
  `selftest/ocean_probes.py` and `tests/` verify adversarial fault modes and
  unit invariants.

## Good Results

All verification checks below are strictly offline, self-contained synthetic
tests executed directly against the packaged skill (no official external
benchmark leaderboard scores are claimed or fabricated):

- **Offline Synthetic Adversarial Probes (`selftest/ocean_probes.py`)**:
  6/6 probes pass (`OCEAN PROBES: 6/6 passed`, `rc=0`) with zero leftover files,
  covering:
  1. Rotated 90° PDF page upright 300 DPI auto-cropped figure extraction and
     `<= 5%` aspect-ratio placement fidelity.
  2. Negative-bar-safe native PPTX charts (`tickLblPos="low"`, verified against
     adversarial `nextTo` injection) and 3-line academic table DrawingML rules.
  3. Bounded font micro-shrink resolving mild overflow within `>= 10.5 pt` AND
     clean byte-for-byte rollback (`SHA-256` preserved) on readability-floor
     breach / non-improving overlap.
  4. `evidence_map.json` page+quote provenance and `case_id` anti-leak
     sanitization plus hard-failure rejection on tampered slides.
  5. Harbor strict `output_contract` (`needs_agent_mapping: true`,
     `contract_valid: false`), `case_id` mismatch refusal, missing mandatory key
     refusal, and idempotent atomic convergence.
  6. Symlink and `../` path-escape rejection, pure-stdlib `--help` with all
     optional third-party packages blocked, and graceful soft advisory fallback
     when LibreOffice (`soffice`) is unavailable.
- **Offline End-to-End Demo (`examples/run_ocean_demo.py`)**: Completes
  `inspect -> build -> audit -> finalize` cleanly (`rc=0`) on a synthetic
  3-page Kuroshio/OMZ PDF with a rotated figure page and anomaly table, leaving
  zero leftover files in package or temporary directories.
- **Unit Test Suite (`tests/`)**: Comprehensive `unittest` suite covering
  contract security, manuscript ingestion, native 16:9 layout/evidence
  generation, independent geometry/rollback auditing, and CLI execution with
  zero failures, zero errors, and zero skips.
