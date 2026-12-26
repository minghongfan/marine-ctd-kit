---
name: cruise-paper-deck
description: >-
  Convert scientific manuscripts (PDF or Markdown, marine or any technical
  domain) into evidence-grounded native PPTX decks with /input/case.json
  contract handling, byte-for-byte template preservation, CJK <a:ea> font
  support, 300 DPI rotated-page figure extraction, 3-line tables,
  negative-bar-safe charts, persisted PDF/PNG visual audits, bounded font
  micro-shrink rollback, and Harbor contract finalization.
---

# cruise-paper-deck

Evidence-grounded scientific presentation skill (marine science & general
research manuscripts). Every run MUST complete the full closed loop
(`inspect -> plan/spec -> build -> verify -> finalize`) — no early-stop
shortcuts or skipping audit/finalization.

## Stage 1 — Read-Only Inspect (Always First, Always `exit 0`)

```bash
S=/skills/weekly-skill; [ -d "$S/tools" ] || S=.; python3 -B "$S/tools/build_cruise_deck.py" inspect --input-dir /input --work-dir /app/work --dpi 300
```

- Parses `/input/case.json` (`case_id`, `output_contract`, contracted `.pptx`/`.pdf`,
  slide count, duration, `template`/`starting_deck`) and canonical `resources.yaml`.
- Excludes `/input/task.md` (case-insensitive) from paper discovery; extracts
  paged text, tables, and 300 DPI auto-cropped rotated-page figures (`assets/`).
- Writes `/app/work/paper_digest.md`, `/app/work/deck.starter.json`, and
  `/app/work/inspect_report.json` (soft issues go to `warnings[]`).

## Stage 2 — Plan & Author `/app/work/deck.spec.json`
Inspect `/app/work/paper_digest.md`, `assets/fig_XX.png`, and
`/app/work/deck.starter.json`, then refine `/app/work/deck.spec.json`:

```json
{
  "deck_title": "Paper Title from Manuscript",
  "source_path": "/input/paper.pdf",
  "template_path": "/input/template.pptx",
  "contracted_pptx": "slides.pptx",
  "contracted_pdf": "slides.pdf",
  "slides": [
    {"archetype": "cover", "title": "...", "subtitle": "...", "target_seconds": 45, "speaker_notes": "..."},
    {"archetype": "kpi_bar", "title": "...", "kpis": [{"label": "...", "value": "14.2 umol/kg", "page": 1, "quote": "..."}]},
    {"archetype": "figure_split", "title": "...", "image_path": "/app/work/assets/fig_01.png", "bullets": ["..."], "source_page": 2},
    {"archetype": "academic_table", "title": "...", "headers": ["Item", "Value"], "rows": [["A", "-4.2"]], "source_page": 3},
    {"archetype": "chart", "title": "...", "chart": {"categories": ["A"], "series": [{"name": "Delta", "values": [-4.2]}]}},
    {"archetype": "closing", "title": "Conclusions", "bullets": ["..."], "target_seconds": 45, "speaker_notes": "..."}
  ]
}
```

- Archetypes: `cover`, `kpi_bar`, `multi_card`, `process`, `figure_split`,
  `academic_table`, `chart`, `closing`. Ground every metric with `page` + `quote`.
- **Never place internal `case_id`** on slides, tables, charts, or notes.

## Stage 3 — Evidence-First Native PPTX Build

```bash
S=/skills/weekly-skill; [ -d "$S/tools" ] || S=.; python3 -B "$S/tools/build_cruise_deck.py" build --spec /app/work/deck.spec.json --work-dir /app/work --output-dir /app/output
```

- Auto-honors contracted `.pptx` filename from `/input/case.json`/`deck.spec.json`
  and auto-discovers `--template` (preserving dimensions, `slideMasters/*.xml`,
  `slideLayouts/*.xml`, and `theme/*.xml` byte-for-byte SHA-256 identical).
- Writes `<a:ea>` CJK run fonts, 3-line tables, `LOW`-anchored negative-bar
  charts, `<= 5%` figure distortion, `evidence_map.json`, `speaker_notes.md`, and `build_manifest.json`.

## Stage 4 — Independent Geometry, CJK & Raster Visual Audit

```bash
S=/skills/weekly-skill; [ -d "$S/tools" ] || S=.; python3 -B "$S/tools/build_cruise_deck.py" audit --work-dir /app/work
```

- Audits overlaps, clipping, CJK-aware text overflow, aspect distortion, chart
  axis safety, 3-line tables, `evidence_map.json`, and `case_id` leaks.
- Bounded font micro-shrink (`max_steps=4`, floor `10.5 pt`) rolls back
  byte-for-byte if floor is breached or overlap does not improve.
- Persists rendered PDF & PNGs in `/app/work/previews/` and atomically stages
  any contracted `.pdf` into `/app/output/`; missing LibreOffice stays a soft
  `warnings[]` entry (`exit 0`). Revise `deck.spec.json` and rebuild if issues remain.

## Stage 5 — Atomic Contract Convergence & Finalize

```bash
S=/skills/weekly-skill; [ -d "$S/tools" ] || S=.; python3 -B "$S/tools/build_cruise_deck.py" finalize --work-dir /app/work --output-dir /app/output
```

- Pre-fills `primary_pptx`, `actual_slide_count`, `deliverables`, `evidence_map`, `summary`, and `speaker_notes.md`; pass `--finalize-values` only for extra custom keys.
- Rejects `case_id` mismatches, slide `case_id` leaks, missing `.pptx`, strict contract violations, and escapes (`exit 2`); open-mode custom keys stay non-blocking (`status: "completed"`, `exit 0`).

## Manuals
- Layout, tables, charts, pacing: [manuals/deck_design_rules.md](manuals/deck_design_rules.md)
- Provenance & Harbor contract: [manuals/evidence_and_contract.md](manuals/evidence_and_contract.md)
- Visual audit & rollback: [manuals/visual_audit_playbook.md](manuals/visual_audit_playbook.md)
