---
name: sonar-slide-patch
description: Zero-drift surgical OOXML patcher for Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation PowerPoint decks with chart-workbook dual sync, formula-cell protection, CJK <a:ea> font preservation, SHA-256 auditing, and Harbor contract convergence.
---

# sonar-slide-patch

Surgically edit existing `.pptx` presentations in pure stdlib Python 3.9+ while preserving untouched slides, masters, layouts, and themes bit-for-bit.

## Mandatory Closed-Loop Workflow (4 Core Commands)

Execute all phases in strict order using concrete Harbor paths (`/input`, `/app/work`, `/app/output`). Never mutate `.pptx` archive members directly outside this versioned pipeline.

### 1. Inspect (Read-Only, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" inspect --input-dir /input --work-dir /app/work
```
- Reads `/input/case.json`, `/input/task.md`, source `.pptx`, attachments, and all three standard `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`).
- Catalogs every slide, `shape_id`, run style (`bold`/`italic`/`color`/`<a:ea>`), `<a:hlinkClick>` hyperlink, `<a:fld type="slidenum">` field, native `<a:tbl>`, native chart + embedded `.xlsx` (flagging all `<f>` and `=...` formula cells), speaker notes, autofit tags, and baseline SHA-256 digests.
- Writes `/app/work/patch_digest.md`, `/app/work/patch.starter.json`, and `/app/work/inspect_report.json`.

### 2. Plan & Author `/app/work/patch_spec.json`
- Start from `/app/work/patch.starter.json` and populate `operations[]` with exact `shape_id`, `(row, col)`, `(series_index, point_index)`, and `expected_old` values from `patch_digest.md`.
- Never target any coordinate listed in `formula_protected_cells`; consult `manuals/ooxml_surgical_rules.md` and `manuals/chart_sync_rules.md` for complex cross-run or chart edits.
- Supported operations: `replace_text`, `replace_image` (in-place aspect-fit inside original frame bounds), `update_table_cell`, `update_chart`, `update_chart_batch`, `update_notes` (`replace`/`append`), `reorder_slides`, `delete_slide`, and `add_slide`.

### 3. Build (`patch`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" patch --spec /app/work/patch_spec.json --work-dir /app/work
```
- Performs in-place cross-run text replacement preserving bold/italic/color, `<a:ea>` CJK font runs (writing `<a:ea typeface="..."/>` when CJK text is edited/synthesized without touching untouched slides), `<a:hlinkClick>` links, and `<a:fld type="slidenum">` barriers.
- Coalesces multi-point chart edits per `(slide, shape_id)` segment, normalizes `str(new)`, refuses `<f>`/`=...` formula overwrites pre-mutation, and updates chart XML caches plus embedded `.xlsx` workbooks in lockstep.
- Synthesizes missing `notesSlide` XML + `.rels` + `[Content_Types].xml`, allocates non-colliding slide numbers via `ever_seen_parts`, and strips `<a:normAutofit>`/`<a:spAutoFit>` ONLY on modified or added slides.
- Emits `versions/v0.pptx .. vK.pptx`, `/app/work/patched.pptx`, `/app/work/change_log.md`, `/app/work/reproduce.py`, and `/app/work/patch_manifest.json`.

### 4. Verify (Reopened Read-Back, Zero-Drift & Visual Previews)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" verify --work-dir /app/work
```
- Reopens baseline and patched `.pptx` from disk; verifies XML/`.rels` integrity across PPTX and embedded `.xlsx`, strict SHA-256 zero-drift on all untouched slides/masters/layouts/themes, selective autofit stripping, hyperlinks, `slidenum` fields, formulas, and final-state read-back values.
- Persists LibreOffice + PyMuPDF visual previews to `/app/work/previews/patched_preview.pdf` and `/app/work/previews/slide_XX.png` when available (missing renderer records ONLY a soft advisory in `warnings[]` and still exits `0`).
- Writes `/app/work/verify_report.json` (`exit 0` on pass, `exit 2` on blocker). Optionally run `python3 -B /app/work/reproduce.py` to confirm bit-identical SHA-256 replay.

### 5. Finalize (Dual-Mode Harbor Contract Convergence)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" finalize --input-dir /input --work-dir /app/work --output-dir /app/output
```
- Always re-runs reopened disk verification before materializing deliverables into `/app/output`.
- **Open mode** (`allowed_files` absent/empty): ALWAYS materializes verified deliverables (`patched.pptx`, `starting_deck_backup.pptx`, `change_log.md`, `reproduce.py`, `verify_report.json`, and canonical `/app/output/result.json` with auto-populated `changes`, `summary`, `slide_count`, `patched_pptx`, `change_log`, `verification`), surfacing any still-unmapped custom `required_fields` honestly in `output_contract_check.needs_agent_mapping` and `warnings[]` without blocking (`exit 0`, `status: "completed"`).
- **Strict mode / custom overlay**: author `/app/work/contract_values.json` and pass `--finalize-values /app/work/contract_values.json`. Strictly refuses `case_id` mismatch, failed verification/zero-drift, strict `allowed_files` violations, symlinks, or `..` escapes (`exit 2`).

## Minimal `contract_values.json` (Only When `needs_agent_mapping: true`)
```json
{
  "case_id": "MARIANA-2026-09",
  "values": {
    "cruise_id": "KM2607-MARIANA",
    "zero_drift_status": "PASS"
  },
  "file_mapping": {
    "final_deck.pptx": "patched_pptx",
    "change_log.md": "change_log",
    "reproduce.py": "reproduce",
    "summary.json": "@contract_values"
  }
}
```

## Hard Refusal Gates & Offline Verification

- `inspect`: ALWAYS exits `0`; records missing files or skipped symlinks in `warnings[]`.
- `patch` / `verify` / `finalize`: exit `2` on formula overwrite, zero-drift violation, XML/rels corruption, read-back mismatch, `case_id`/mandatory-key/contract violation, or symlink/`..` escape.
- Manuals: `manuals/ooxml_surgical_rules.md`, `manuals/chart_sync_rules.md`, `manuals/contract_rules.md`.
- Offline checks: `python3 -B selftest/ocean_probes.py`, `python3 -B examples/run_ocean_demo.py`, `python3 -B -m unittest discover -s tests -v`.
