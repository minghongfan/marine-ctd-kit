---
name: cruise-paper-deck
description: >-
  Convert marine biogeochemistry, CTD hydrography, and deep-sea observation
  manuscripts (PDF or Markdown) into evidence-grounded, 16:9 native PPTX
  presentations with 300 DPI rotated-page figure extraction, 3-line academic
  tables, negative-bar-safe native charts, independent overlap/aspect visual
  auditing, bounded font micro-shrink rollback, and Harbor contract delivery.
---

# cruise-paper-deck

Production scientific presentation skill for **Marine Biogeochemistry, CTD
Hydrography & Deep-Sea Observation** cruise manuscripts (e.g., oxygen minimum
zones, Kuroshio nutrient transport, carbonate saturation, benthic lander
sediment fluxes). Every workflow MUST complete the full closed loop — no
early-stop shortcuts or skipping audit/finalization.

## Mandatory Closed-Loop Workflow (`inspect -> plan/spec -> build -> verify -> finalize`)

### Stage 1 — Read-Only Inspect (Always First, Always `exit 0`)
Run read-only discovery before designing or writing any presentation artifact:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/build_cruise_deck.py" inspect --input-dir /input --work-dir /app/work --dpi 300
```

- Discovers PDF (preferred) or Markdown manuscripts and optional `.pptx` templates.
- Checks all three canonical Harbor `resources.yaml` paths
  (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`,
  `inbox/environment/resources.yaml`) plus explicit `--resources`.
- Extracts paged text, tables, and **300 DPI auto-cropped figures**
  (`assets/fig_XX.png`) with rotation-matrix handling for 90°/180°/270° pages.
- Produces `/app/work/paper_digest.md`, `/app/work/deck.starter.json`, and
  `/app/work/inspect_report.json` with soft advisory warnings strictly in
  `warnings[]`.

### Stage 2 — Plan & Refine Deck Specification (`deck.starter.json` -> `deck.spec.json`)
Inspect `/app/work/paper_digest.md`, extracted `assets/fig_XX.png`, and
`/app/work/deck.starter.json`. Refine the storyline into `/app/work/deck.spec.json`:

- Use native 16:9 archetypes: `cover`, `kpi_bar`, `multi_card`, `process`,
  `figure_split`, `academic_table`, `chart`, and `closing`.
- Anchor every quantitative number, unit, and qualifier to source `page` and a
  verbatim `quote` from the manuscript.
- **Never place internal `case_id` strings** on cover, closing, body, table,
  chart, or speaker-note content.
- Allocate realistic `target_seconds` and concise `speaker_notes` per slide.
- Respect `output_contract` mode (`open` vs strict `allowed_files`) found in
  `inspect_report.json` before naming output files.

### Stage 3 — Evidence-First Native 16:9 PPTX Build
Generate the native 16:9 widescreen deck (`13.333" x 7.5"`) and provenance map:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/build_cruise_deck.py" build --spec /app/work/deck.spec.json --work-dir /app/work --output-dir /app/output
```

- Preserves natural figure aspect ratios (`<= 5%` distortion), builds 3-line
  academic tables (top/header/bottom rules only, zero vertical borders), and
  pins negative-bar chart category labels to axis `LOW` to prevent collisions.
- Writes `evidence_map.json` and `/app/work/build_manifest.json` atomically.
- Under strict `allowed_files`, pass `--output` and `--evidence-map` explicitly
  so `/app/output` contains only contract-permitted paths.

### Stage 4 — Independent Visual, Geometry & Bounded Micro-Shrink Audit
Always audit the saved `.pptx` independently before finalizing:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/build_cruise_deck.py" audit --deck /app/output/cruise_deck.pptx --work-dir /app/work
```

- Audits saved slide dimensions, foreground overlaps, edge clipping, text
  overflow, figure distortion (`<= 5%`), negative-bar axis safety, 3-line table
  borders, `evidence_map.json` coverage, and `case_id` anti-leak compliance.
- Runs bounded font micro-shrink (`max_steps=4`, readability floor `10.5 pt`)
  and **rolls back byte-for-byte** if the floor is breached or overlap does not
  improve.
- Runs optional LibreOffice/PyMuPDF raster verification when available; emits a
  soft advisory warning in `warnings[]` if unavailable (never hard-crashes).
- If any hard failure or unresolved layout warning remains, revise
  `deck.spec.json`, rebuild, and re-audit until converged.

### Stage 5 — Atomic Contract Convergence & Finalize
Close the loop by validating Harbor contract compliance and writing `result.json`:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/build_cruise_deck.py" finalize --work-dir /app/work --output-dir /app/output --finalize-values /app/work/contract_values.json
```

- Enforces dual-mode `output_contract`, rejects `case_id` mismatches, missing
  mandatory keys, symlinks, and path escapes, and writes `result.json`
  atomically. Confirm `status: "completed"` and `contract_valid: true` (`exit 0`).

## Manuals & Reference Guides
- Layout, typography, tables, charts, and pacing: [manuals/deck_design_rules.md](manuals/deck_design_rules.md)
- Provenance map, anti-leak rules, and Harbor contract: [manuals/evidence_and_contract.md](manuals/evidence_and_contract.md)
- Overlap audit, raster checks, and rollback policy: [manuals/visual_audit_playbook.md](manuals/visual_audit_playbook.md)
