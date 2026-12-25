# Harbor Output Contract & Finalize Rules

`cruise-multi-flow` supports both `open` and `strict` Harbor output contracts defined in `/input/case.json` under `output_contract`.

## 1. Dual-Mode `output_contract` Detection

- **Open Mode (`mode: "open"` or no `allowed_files` list)**:
  - `run` writes all 5-stage artifacts to `/app/work/artifacts/` and atomically mirrors them to `/output`.
  - `output_contract_check.needs_agent_mapping` is `false` and `contract_valid` is `true` when any optional `required_files` are present.
- **Strict Mode (`mode: "strict"` or non-empty `allowed_files` list)**:
  - `run` keeps `/output` completely free of unauthorized workflow files; all 5-stage artifacts stay in `/app/work/artifacts/`.
  - `run_summary.json` reports `status: "staged_for_finalize"`, `output_contract_check.needs_agent_mapping: true`, and `output_contract_check.contract_valid: false`.
  - Only `finalize --finalize-values <contract_values.json>` may write deliverables into `/output`, and every emitted relative path must belong strictly to `allowed_files`.

## 2. Finalize Validation Gates (`tools/cruise_flow.py finalize`)

Before materializing files or returning `status: "completed"`, `finalize` enforces:

1. **Independent Audit Gate**: `work/audit_report.json` must exist and report `"passed": true`.
2. **`case_id` Verification**: If `case.json` defines `case_id`, `contract_values.json` MUST supply the exact matching `case_id`; mismatches raise `ContractValidationError` (non-zero exit).
3. **Mandatory Keys Gate**: Every key listed in `output_contract.mandatory_keys` (or `required_fields`) must be present and non-empty in `contract_values.json` (`top-level`, `values`, `metrics`, or `files` JSON payloads).
4. **Allowed-File Purity & Path Containment**: Every target path is verified with `safe_resolve_within(output_dir, ...)` (zero symlinks, zero `..` escapes) and checked against `allowed_files`.
5. **Atomic Idempotent Convergence**: All files are written via temp-file + `os.replace` with canonical UTF-8 no-BOM LF formatting; re-running `finalize` produces byte-identical outputs and identical SHA-256 hashes.

## 3. Soft Advisories vs Hard Errors

- **Hard Errors (non-zero exit)**: `m:m` Cartesian join fan-out, SQLite mutation attempts, unresolved `{{...}}` placeholders, tampered `report.md` drift, missing/failed audit, `case_id` mismatch, missing mandatory contract keys, disallowed strict-mode files, symlink/path escapes.
- **Soft Advisories (`warnings[]`, exit `0`, `status: "completed"`)**: Missing optional accelerators (`matplotlib`, `scipy`, `numpy`, `PyYAML`), absent optional `resources.yaml` candidates, or informational data-quality flags retained in `row_quality.csv`.
