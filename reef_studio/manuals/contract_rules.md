# Dual-Mode Output Contract & Staging Rules

This manual specifies how `reef-label-studio` parses `output_contract`, isolates working artifacts from final deliverables, validates `--finalize-values`, and enforces atomic idempotent delivery.

## 1. Native Nested `output_contract` Parsing

`core/contract.py` parses nested output contract objects directly with zero manual bindings:

```json
{
  "figure": {"type": "path", "required": true, "value": "figure.png"},
  "labels_check": {"type": "path", "required": true, "value": "labels_check.json"}
}
```

- **Default Figure Filename**: `figure.png` for raster outputs; `figure.svg` for editable SVG vector outputs when no explicit filename overrides it.
- **Clean 3-File `/app/output/` Delivery**: When the contract specifies named figure and check files, `/app/output/` receives strictly:
  1. `figure.png` (or `figure.svg` / contracted figure filename)
  2. `labels_check.json` (or contracted check filename)
  3. `result.json` (unless excluded by a strict allowlist)
- **Work Isolation**: All intermediate evidence (`inspect_digest.md`, `plan.starter.json`, `locked_prompt.txt`, `grid_ref.png`, `crop_*.png`, `diff_heatmap.png`, `tiles_2x2/`, `strip_3x_compare.png`, `audit_report.json`, `repair_prompt_r*.txt`) stays strictly inside `/app/work/`.
- **`audit-only` Non-Destructive Invariant**: `audit-only` writes exclusively to `/app/work/` and NEVER writes `partial` or any file into `/app/output/`.

## 2. Dual-Mode Contract Semantics

### Open Contract Mode (`allowed_files` absent or empty)

- Never hides `fields`, `report`, or `artifacts` sections declared by the contract.
- Automatically maps unambiguous standard run keys (`case_id`, `status`, `scenario`, `target_language`, `figure`, `labels_check`, `all_verified`, `visual_verified`, `total_labels`, `verified_count`, `pixel_guard`, `warnings`, `output_files`).
- Any declared custom task key (for example, `aragonite_omega_min`, `ctd_transect_id`, `station_depths_m`) that is not supplied via `--finalize-values` is reported in:
  - `output_contract_check.needs_agent_mapping` (sorted list)
  - `output_contract_check.contract_valid: false`
- If an unmapped custom key is mandatory (`required: true`), `finalize` refuses to claim `status: "completed"`, emits `status: "partial"`, records `missing_mandatory_keys`, and exits non-zero (`2`).

### Strict Allowlist Mode (non-empty `allowed_files`)

- Releases ONLY files explicitly permitted in `allowed_files` into `/app/output/`.
- Diverts any extra deliverable (including `result.json` if omitted from `allowed_files`) to `/app/work/diverted_output/` and logs the list under `output_contract_check.diverted_to_work`.

## 3. `--finalize-values` Atomic Overlay

- Pass `--finalize-values <contract_values.json>` to overlay arbitrary computed JSON values (numbers, strings, lists, nested objects, booleans) onto top-level `/app/output/result.json`.
- **Strict `case_id` Enforcement**: If `contract_values.json` carries a `case_id` that does not match the active case, `finalize` aborts with `CASE_ID_MISMATCH` (`exit 2`) before modifying `/app/output/`.
- **Protected Fields**: Overlay files cannot forge `status: "completed"` when mandatory keys, pixel guards, or attestations fail.

## 4. Security, Idempotency & Exit Semantics

- **Idempotent Reruns**: Existing regular files in `/app/output/` from prior runs NEVER cause a crash. Every staged output is written to a sibling temp file, flushed, and swapped atomically via `os.replace`.
- **Symlink & Path-Escape Rejection**: Any symlink component in input, work, or output paths, or any relative traversal (`..`) / absolute contract path, raises `ContractSecurityError` (`exit 3`) with zero writes outside boundaries.
- **Soft Advisories vs Hard Blockers**:
  - Soft advisories (such as `UNVERIFIABLE_BITMAP_OCR` under declared `text_only` capability mode, optional unmapped hints, or sanitized stray CJK metadata) go strictly to `warnings[]` with `status: "completed"` and `exit 0`.
  - Reserve `status: "partial"` and non-zero exit strictly for genuine hard blockers (failed pixel guard, failed label attestation in vision mode, missing mandatory contract keys, or `case_id` mismatch).
