---
name: sonar-slide-patch
description: Zero-drift surgical OOXML patcher for Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation PowerPoint decks with chart-workbook dual sync, formula-cell protection, SHA-256 auditing, and Harbor contract convergence.
---

# sonar-slide-patch

Surgically edit existing `.pptx` expedition briefings (multibeam sonar tables, hadal trench salinity charts, CTD cast summaries, ROV mission briefings) in pure Python 3.9+ stdlib while preserving untouched slides, masters, layouts, and themes bit-for-bit.

## Mandatory Closed-Loop Workflow (No Early-Stop Shortcuts)

Execute all five phases in strict order. Never skip `inspect`, `verify`, or `finalize`, and never mutate `.pptx` archive members directly outside this versioned pipeline.

### 1. Inspect (Read-Only, Always Exits `0`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" inspect --input-dir /input --work-dir /app/work
```
- Reads `/input/case.json`, `/input/task.md`, source `.pptx`, and attachments without mutating any input file.
- Checks all three standard `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`).
- Catalogs every slide, `shape_id`, run style (`bold`/`italic`/`color`), `<a:hlinkClick>` hyperlink, `<a:fld type="slidenum">` dynamic field, native `<a:tbl>`, native chart + embedded `.xlsx` (flagging all `<f>` and `=...` formula cells), speaker notes presence, autofit tags, and baseline SHA-256 digests.
- Writes `/app/work/patch_digest.md`, `/app/work/patch.starter.json`, and `/app/work/inspect_report.json`.

### 2. Plan & Author `/app/work/patch_spec.json`
- Start from `/app/work/patch.starter.json` and populate `operations[]` using exact `shape_id`, `(row, col)`, `(series_index, point_index)`, and `expected_old` values from `patch_digest.md`.
- Never target any coordinate listed in `formula_protected_cells`; read `manuals/ooxml_surgical_rules.md` and `manuals/chart_sync_rules.md` before writing complex cross-run or chart specs.
- Supported operations: `replace_text`, `update_table_cell`, `update_chart`, `update_chart_batch`, `update_notes` (`replace`/`append`), `reorder_slides`, `delete_slide`, and `add_slide`.

### 3. Build (`patch`)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" patch --spec /app/work/patch_spec.json --work-dir /app/work
```
- Performs in-place cross-run text replacement preserving bold/italic/color, `<a:hlinkClick>` relationships, and `<a:fld type="slidenum">` atomic barriers.
- Coalesces multi-point chart edits on the same `(slide, shape_id)` per structural segment, normalizes `str(new)` prior to matching, refuses `<f>`/`=...` formula overwrites pre-mutation, and updates chart XML caches plus embedded `.xlsx` workbooks in lockstep.
- Safely synthesizes missing `notesSlide` XML + `.rels` + `[Content_Types].xml` entries, allocates monotonic non-colliding slide numbers via `ever_seen_parts`, and strips `<a:normAutofit>`/`<a:spAutoFit>` ONLY on modified or newly added slides.
- Emits incremental snapshots `versions/v0.pptx .. vK.pptx`, `/app/work/patched.pptx`, `/app/work/change_log.md`, `/app/work/reproduce.py`, and `/app/work/patch_manifest.json`.

### 4. Verify (Reopened Disk Read-Back & Zero-Drift Audit)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" verify --work-dir /app/work
```
- Reopens baseline and patched `.pptx` files from disk and checks XML and internal `.rels` integrity across PPTX and embedded `.xlsx` archives.
- Enforces strict SHA-256 zero-drift on ALL untouched slides, `slideMasters`, `slideLayouts`, and `themes`, verifies selective autofit stripping, confirms `<a:hlinkClick>` and `<a:fld type="slidenum">` retention, validates final-state multi-point chart + `.xlsx` values, and confirms all Excel formula cells survived untouched.
- Writes `/app/work/verify_report.json` (`exit 0` on pass, `exit 2` on any blocker; non-fatal advisories stay strictly in `warnings[]`).
- Run `python3 -B /app/work/reproduce.py` to confirm deterministic bit-for-bit SHA-256 replay.

### 5. Finalize (Dual-Mode Harbor Contract Convergence)
```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/patch_sonar_deck.py" finalize --input-dir /input --work-dir /app/work --output-dir /output --finalize-values /app/work/contract_values.json
```
- Always re-runs reopened verification from disk before materializing outputs so tampered decks cannot be finalized.
- **Open mode** (no `allowed_files` and no `mandatory_keys`): atomically writes `patched.pptx`, `change_log.md`, `reproduce.py`, and `verify_report.json` to `/output` (`--finalize-values` optional).
- **Strict mode** (`allowed_files` non-empty): without `--finalize-values`, refuses `completed` with `output_contract_check.needs_agent_mapping: true` and `contract_valid: false` (`exit 2`). With `--finalize-values`, strictly refuses `case_id` mismatch, missing `mandatory_keys`, unmapped required files, disallowed destinations, symlinks, or `..` path escapes; otherwise atomically and idempotently writes exact `allowed_files`.

## Minimal `contract_values.json` Schema (Strict Mode / Mandatory Keys)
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

## Hard Refusal Gates & Exit Codes

- `inspect`: ALWAYS exits `0`; records missing files or skipped symlinks in `warnings[]`.
- `patch`: exits `2` on `FormulaCellProtectionError`, `ChartSyncError`, `OoxmlEditError`, `ContractSecurityError`, or failed post-patch verification; zero partial output written on formula refusal.
- `verify`: exits `0` only when XML integrity, SHA-256 zero-drift, selective autofit, hyperlinks, `slidenum` fields, formulas, and all final-state read-back checks pass; exits `2` otherwise.
- `finalize`: exits `0` only when fresh verification passes and `output_contract` converges (`status: "completed"`, `contract_valid: true`); exits `2` (`status: "blocked"`) on any contract, `case_id`, mandatory key, verification, or symlink/escape violation.

## Reference Manuals & Offline Verification

- PresentationML surgical rules: `manuals/ooxml_surgical_rules.md`
- Chart XML & embedded `.xlsx` dual-sync rules: `manuals/chart_sync_rules.md`
- Harbor discovery, security & contract rules: `manuals/contract_rules.md`
- Offline adversarial probes (`6/6`): `python3 -B selftest/ocean_probes.py`
- Offline synthetic expedition demo: `python3 -B examples/run_ocean_demo.py`
- Full unit & packaging test suite: `python3 -B -m unittest discover -s tests -v`
