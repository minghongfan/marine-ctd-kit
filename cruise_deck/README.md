# cruise-paper-deck

Evidence-grounded 16:9 native PPTX slide generation, independent visual
auditing, bounded font micro-shrink rollback, and Harbor contract delivery for
**Marine Biogeochemistry, CTD Hydrography & Deep-Sea Observation** cruise
manuscripts.

## Key Capabilities

- **Read-Only Manuscript & Template Inspection (`inspect`)**:
  - Ingests paged PDF (via PyMuPDF, with pure-stdlib fallback for Markdown/text)
    and extracts structured tables plus **300 DPI auto-cropped figures**
    (`assets/fig_XX.png`), transforming bounding boxes via `rotation_matrix` so
    90°/180°/270° rotated PDF pages render upright without clipping.
  - Probes optional PPTX templates (slide dimensions, color theme, font scheme,
    layout names) using pure-stdlib XML inspection.
  - Checks all three canonical `resources.yaml` paths
    (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`,
    `inbox/environment/resources.yaml`) and writes `paper_digest.md` and
    `deck.starter.json`, always exiting `0`.
- **Evidence-First 16:9 Native Builder (`build`)**:
  - Generates native `13.333" x 7.5"` widescreen `.pptx` decks across eight
    archetypes: `cover`, `kpi_bar`, `multi_card`, `process`, `figure_split`
    (`<= 5%` aspect distortion), `academic_table` (3-line rules only), `chart`
    (negative-bar-safe native PPTX charts with category labels pinned `LOW`),
    and `closing`.
  - Attaches speaker notes with pacing budgets and generates `evidence_map.json`
    linking every quantitative number, unit, and qualifier on slides to source
    `page` and verbatim `quote`.
  - Prevents internal `case_id` leakage across slides and speaker notes.
- **Independent Visual Audit & Bounded Micro-Shrink Rollback (`audit`)**:
  - Audits saved `.pptx` geometry (overlaps, edge clipping, text overflow,
    aspect distortion, negative-bar axis labels, 3-line tables, `case_id`
    leaks) plus optional LibreOffice/PyMuPDF raster verification (graceful soft
    warning in `warnings[]` if `soffice` or `fitz` is unavailable).
  - Applies bounded font micro-shrink (`<= 4` steps, readability floor
    `10.5 pt`) and rolls back byte-for-byte if the readability floor is breached
    or overlap fails to improve.
- **Harbor Contract Convergence (`finalize`)**:
  - Supports dual-mode `output_contract` (`open` vs strict `allowed_files`),
    `--finalize-values` overlays, `case_id` consistency enforcement, mandatory
    key verification, symlink/path-escape rejection, and atomic idempotent
    `result.json` generation.

## Package Structure

```text
cruise-paper-deck/
  SKILL.md                     # Closed-loop skill playbook
  SUBMISSION.md                # Factual task, artifact, and offline verification summary
  README.md                    # Usage and architecture reference
  LICENSE.txt                  # MIT license
  manuals/
    deck_design_rules.md       # 16:9 geometry, palette, tables, charts, pacing
    evidence_and_contract.md   # Provenance map, anti-leak, Harbor contract rules
    visual_audit_playbook.md   # Independent audit, raster checks, micro-shrink rollback
  core/
    __init__.py
    contract.py                # resources.yaml discovery, dual-mode contract, atomic I/O
    paper_ingest.py            # PDF/MD ingest, rotated-page 300 DPI figures, tables
    deck_layout.py             # Native 16:9 PPTX builder & evidence_map.json
    deck_audit.py              # Geometry/overlap/raster auditor & bounded rollback
  tools/
    build_cruise_deck.py       # CLI: inspect | build | audit | finalize
  selftest/
    ocean_probes.py            # 6 offline synthetic adversarial fault-injection probes
  examples/
    run_ocean_demo.py          # End-to-end offline synthetic cruise demo
  tests/                       # Comprehensive unittest suite
```

## CLI Quick Start

```bash
# 1. Read-only inspect
python -B tools/build_cruise_deck.py inspect --input-dir /app/input --work-dir /app/work

# 2. Build 16:9 PPTX + evidence_map.json
python -B tools/build_cruise_deck.py build --spec /app/work/deck.starter.json --work-dir /app/work --output-dir /app/output

# 3. Independent audit + bounded micro-shrink rollback
python -B tools/build_cruise_deck.py audit --deck /app/output/cruise_deck.pptx --work-dir /app/work

# 4. Validate Harbor contract & write atomic result.json
python -B tools/build_cruise_deck.py finalize --work-dir /app/work --output-dir /app/output
```

`python -B tools/build_cruise_deck.py --help` runs in pure Python 3.9+ stdlib
with zero required third-party dependencies. Optional runtime packages
(`python-pptx`, `pymupdf`, `Pillow`, `numpy`, `PyYAML`, and LibreOffice
`soffice`) unlock full PPTX synthesis, 300 DPI PDF extraction, and raster
auditing.

## Verification

```bash
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```
