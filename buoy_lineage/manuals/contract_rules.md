# Harbor Contract, Security & Convergence Rules

This manual specifies how `core/contract.py` and `tools/scrub_buoy.py` interact with Harbor benchmark workspaces, environment resources, dual-mode output contracts, and atomic finalization.

## 1. Read-Only `inspect` & All 3 `resources.yaml` Locations

`scrub_buoy.py inspect` is strictly read-only on `/input` (or `--input-dir`) and ALWAYS exits `0`. It inspects:

1. `/input/case.json` and `/input/task.md`
2. Tabular attachments under `/input/` and `/input/attachments/`
3. All three standard `resources.yaml` locations (plus custom relative equivalents for local test harnesses):
   - `/app/environment/resources.yaml`
   - `/input/environment/resources.yaml`
   - `inbox/environment/resources.yaml`

Optional YAML parsing uses `PyYAML` when available and automatically falls back to the built-in pure-stdlib parser (`parse_yaml_with_fallback`) when `yaml` is not installed. Outputs are written atomically to `--work-dir` (`/app/work/buoy_digest.md` and `/app/work/scrub.starter.json`).

## 2. Dual-Mode `output_contract`

`evaluate_output_contract()` checks `case.json -> output_contract`:

- **Open mode** (`mode: "open"` or no `allowed_files` list):
  - Standard deliverables (`raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, `cell_changelog.csv`, `reproduce.py`, `scrub_report.json`, `final_manifest.json`) are valid unless a `required_files` item is missing.
- **Strict mode** (`mode: "strict"` or non-empty `allowed_files`):
  - Every emitted file in the final output directory must appear in `allowed_files`, and every entry in `required_files` must be present.
  - Whenever unmapped files exist or required files are absent, the evaluator explicitly sets:
    - `output_contract_check.needs_agent_mapping = true`
    - `contract_valid = false`
  - Agents must map work-directory ledgers into exact contract filenames during `finalize` via `file_mappings` and `manifest_filename` inside `--finalize-values`.

## 3. `--finalize-values <contract_values.json>` & Strict Refusals

`scrub_buoy.py finalize` enforces atomic pre-validation before writing any target file:

1. **`case_id` identity**: If `case.json` defines `case_id`, `contract_values.json` MUST provide the exact matching `case_id`. A missing or mismatched `case_id` is refused with `exit 1` and `status: "error"`.
2. **Mandatory keys**: When claiming `status: "completed"`, every key listed in `output_contract.required_keys` (or `required_fields`) must be present and non-empty in `contract_values.json`. Missing keys cause immediate refusal (`exit 1`, `status: "error"`).
3. **Path security**: Symlinks (target, ancestor, or directory member), NUL bytes, and `..` traversal escaping the allowed root are unconditionally rejected with `PathSecurityError`.
4. **Atomic & idempotent reruns**: All writes use a sibling temporary file flushed with `os.fsync` and committed via `os.replace`. Running `finalize` repeatedly with identical inputs yields byte-for-byte identical SHA-256 outputs.

## 4. Soft Advisories vs. Hard Failures

| Condition | Classification | Exit Code & Status |
|---|---|---|
| Legacy encoding normalized (UTF-16, UTF-8-BOM, GB18030) | Soft advisory (`warnings[]`) | `exit 0`, `status: "completed"` |
| Outliers flagged in `row_quality.csv` | Soft advisory (`warnings[]`) | `exit 0`, `status: "completed"` |
| Conflicting PK duplicates flagged/resolved per policy | Soft advisory (`warnings[]`) | `exit 0`, `status: "completed"` |
| Optional `resources.yaml` absent | Soft advisory (`warnings[]`) | `exit 0`, `status: "completed"` |
| `case_id` mismatch or missing mandatory finalize keys | Hard error (`errors[]`) | `exit 1`, `status: "error"` |
| Strict `allowed_files` violation | Hard error (`contract_valid: false`) | `exit 1`, `status: "error"` |
| Symlink or root path escape | Hard error (`PathSecurityError`) | `exit 1`, `status: "error"` |
| Replay SHA-256 drift in `verify` | Hard error (`zero_drift: false`) | `exit 1` |
