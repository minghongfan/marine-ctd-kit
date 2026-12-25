# Chart XML & Embedded Workbook Dual-Sync Rules (`sonar-slide-patch`)

This manual specifies the lockstep synchronization and formula-protection rules implemented in `core/chart_sync.py` and verified by `core/version_audit.py`.

## 1. Dual-Sync Invariant

Native OOXML charts store presentation data in two coupled layers:
1. **Chart XML cache** (`ppt/charts/chartN.xml`): `<c:numRef>/<c:numCache>` and `<c:strRef>/<c:strCache>` points displayed immediately by renderers.
2. **Embedded Excel workbook** (`ppt/embeddings/Microsoft_Excel_WorksheetN.xlsx`): authoritative `<worksheet>/<sheetData>` cells linked via `<c:externalData r:id="..."/>` and chart `<c:f>` formulas such as `TrenchCTD!$B$2:$B$4`.

Every chart edit MUST update both layers atomically so reopening the deck in PowerPoint, LibreOffice, or automated OOXML auditors never exhibits cache-versus-workbook drift.

## 2. Strict Formula Cell Refusal (`<f>` and `=...`)

- During `inspect`, `inspect_embedded_xlsx` scans every worksheet cell in every embedded `.xlsx` and flags all formula cells (any cell carrying `<f>` or a value beginning with `=`).
- `patch_digest.md` and `patch.starter.json` surface all formula-protected cells explicitly (`formula_protected_cells`).
- In `apply_chart_edits_batch`, Phase 1 resolves every edit in the batch to its `(sheet, cell)` coordinate and verifies formula status BEFORE any XML or workbook mutation occurs.
- If ANY edit in a batch targets a formula cell (whether addressed via `target: "val"`/`"cat"`/`"series_name"` or directly via `target: "cell"`), the engine raises `FormulaCellProtectionError` immediately, aborts the entire batch with zero partial mutation, and returns non-zero exit code `2`.
- During `verify`, every baseline formula cell across non-deleted slides is re-checked from disk to guarantee exact formula expression survival.

## 3. Multi-Point Batching & Final-State Validation

- Within each non-structural segment (between `add_slide`/`delete_slide`/`reorder_slides`), `coalesce_operations` groups all `update_chart` and `update_chart_batch` operations targeting the same `(slide, shape_id)` into a single lockstep batch.
- When multiple edits touch the same chart `shape_id` — including sequential updates to multiple points, shared category labels across sibling series, or repeated updates to the same coordinate — validation compares against the **final** chart XML cache and **final** embedded `.xlsx` state rather than stale intermediate states.
- When a shared category range (e.g., `TrenchCTD!$A$2:$A$4`) is referenced by multiple `<c:ser>` series, editing any point synchronizes all sibling series caches automatically.

## 4. Canonical `str(new)` Normalization Before Evidence Matching

- Every new value (integers, floats, strings) is normalized via `normalize_value_str` (`str(new)`) BEFORE writing `<c:v>`, updating `.xlsx`, or evaluating `values_match`.
- Numeric comparisons accept equivalent canonical decimal representations (for example `34.7` vs `34.70`) via finite float tolerance (`rel_tol=1e-9, abs_tol=1e-12`) while preserving exact string matching for labels and identifiers.
- Pure-stdlib XML mutation preserves worksheet formatting styles (`s` attributes) and existing `xl/sharedStrings.xml` entries without requiring `openpyxl`.
