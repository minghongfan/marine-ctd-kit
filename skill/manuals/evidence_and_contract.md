# Evidence Provenance & Harbor Contract Manual — `cruise-paper-deck`

Operational rules governing quantitative claim grounding, anti-leak hygiene,
Harbor dual-mode output contracts, and filesystem security.

## 1. Evidence Map (`evidence_map.json`)

Every build emits `evidence_map.json` linking quantitative values displayed on
slides back to ingested manuscript pages:

- **Captured sources**: Explicit `slide["evidence"]` arrays plus automated scan
  of all visible text across KPIs, cards, process steps, figure captions/bullets,
  table cells (pairing numbers with header unit hints), and chart data points.
- **Required fields per entry**:
  - `claim_id`: Sequential identifier (`E001`, `E002`, ...).
  - `slide_index`, `slide_title`, `location`: Exact slide placement.
  - `number`, `raw_value`, `unit`, `qualifier`: Structured quantitative claim.
  - `source_page`: 1-indexed manuscript page number.
  - `quote`: Verbatim sentence excerpt from the ingested manuscript page.
  - `grounded`: Boolean (`true` only when both `source_page` and verbatim
    `quote` are verified).
- Any quantitative claim lacking a verbatim manuscript match is surfaced in
  `ungrounded_claims[]` and flagged with an advisory warning in `warnings[]`.

## 2. Anti-Leak Policy (`case_id` Protection)

Internal benchmark or container identifiers (`case_id`) belong strictly in
control manifests (`build_manifest.json`, `result.json`) and MUST NEVER appear
on presentation slides:

- `core/deck_layout.py` sanitizes cover titles, subtitles, metadata, closing
  footers, body text, and speaker notes via `sanitize_no_case_id()`.
- `core/deck_audit.py` independently scans all saved slide shapes, tables, chart
  XML strings, and speaker notes for `case_id`. Any leak records a `hard_failures`
  entry (`case_id_leak`), causing `audit` to exit `2` and `finalize` to refuse
  `status: "completed"`.

## 3. Canonical `resources.yaml` Discovery

`discover_resources()` checks explicit `--resources` (if supplied), then always
probes all three canonical Harbor locations in order:

1. `/app/environment/resources.yaml`
2. `/input/environment/resources.yaml`
3. `inbox/environment/resources.yaml`

Followed by relative workspace paths (`inbox/environment/resources.yaml`,
`environment/resources.yaml`, `resources.yaml`). Parsing uses PyYAML when
installed and falls back seamlessly to a pure-stdlib indentation-aware YAML
parser when PyYAML is absent.

## 4. Dual-Mode `output_contract` (`open` vs `strict`)

- **Open mode**: Active when `output_contract.mode: open` or no `allowed_files`
  list is declared. Standard delivery writes `cruise_deck.pptx`,
  `evidence_map.json`, and `result.json` into `output_dir`.
- **Strict mode**: Active when `output_contract.mode: strict` or
  `allowed_files` is non-empty. Every non-temporary file inside `output_dir`
  MUST match an `allowed_files` pattern, and every `required_files` pattern must
  be present.
- When unexpected files, missing required files, or missing mandatory keys are
  detected, `finalize` sets:
  - `output_contract_check.needs_agent_mapping = true`
  - `contract_valid = false`
  - `status = "failed"` and returns exit code `2`.
- To converge under strict mode when `evidence_map.json` is not in
  `allowed_files`, pass `--output /app/output/<allowed_name>.pptx` and
  `--evidence-map /app/work/evidence_map.json` to `build`.

## 5. `--finalize-values` & Convergence Refusal Guards

`finalize` accepts `--finalize-values <contract_values.json>` to overlay
task-specific top-level contract keys into `result.json`:

- **Case ID consistency**: `case_id` is cross-checked across `--case-id`,
  `resources.yaml`, `build_manifest.json`, and `--finalize-values`. Any conflict
  refuses `completed` (`status: "failed"`, `contract_valid: false`, `exit 2`).
- **Mandatory keys**: Default keys (`status`, `deck_path`, `evidence_map_path`)
  plus all `output_contract.required_keys` must be present and non-empty. Missing
  mandatory keys cannot be bypassed by setting `"status": "completed"` in
  `--finalize-values`.
- **Non-blocking advisory warnings**: Soft runtime warnings (e.g., missing
  LibreOffice binary) stay strictly inside `warnings[]` without blocking
  `status: "completed"` (`exit 0`).

## 6. Path Security, Symlinks & Atomic Idempotency

- `ensure_safe_path()` and `assert_no_symlink_tree()` reject any symlink or
  `..` parent traversal escaping the permitted root with `PathSecurityError`
  (`exit 2` in write/audit/finalize commands; soft rejection warning in
  read-only `inspect`).
- All file writes use sibling temp files (`.tmp_<name>_<hex>`) + `os.fsync()` +
  `os.replace()` for atomic idempotent reruns with zero temporary leftovers.
