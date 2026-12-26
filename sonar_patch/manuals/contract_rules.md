# Harbor Input Discovery, Security & Output Contract Rules (`sonar-slide-patch`)

This manual specifies the input reconnaissance, path security, and dual-mode convergence gates implemented in `core/contract.py` and `tools/patch_sonar_deck.py`.

## 1. Read-Only `inspect` Reconnaissance

- `inspect` NEVER modifies files inside `--input-dir` or the source `.pptx` and ALWAYS exits `0`.
- It reads `case.json` and `task.md`, discovers `.pptx` decks and attachments under `<input_dir>` and `<input_dir>/attachments`, and inspects all three standard `resources.yaml` paths:
  1. `/app/environment/resources.yaml`
  2. `/input/environment/resources.yaml`
  3. `inbox/environment/resources.yaml`
  (plus relative `<input_dir>/environment/resources.yaml` and `<work_dir>/environment/resources.yaml` when running in local/offline directories).
- Outputs written atomically to `--work-dir`:
  - `patch_digest.md`: human- and agent-readable catalog of slides, shape IDs, run styles, hyperlinks, `<a:fld type="slidenum">`, tables, charts, embedded `.xlsx` formula cells, notes status, autofit counts, and baseline SHA-256 digests.
  - `patch.starter.json`: starter patch specification with baseline metadata, `formula_protected_cells`, operation schema references, and `contract_values_template`.
  - `inspect_report.json`: complete machine-readable discovery report.

## 2. Symlink & Path-Escape Security Guards

- `assert_not_symlink` and `assert_safe_path` reject any path containing `..` traversal components, escaping its designated root directory, or crossing a symbolic link anywhere in its ancestor chain.
- During `inspect`, symlinks are skipped and reported in `warnings[]`; during `patch`, `verify`, and `finalize`, any symlink or path escape raises `ContractSecurityError` and aborts with exit code `2`.

## 3. Dual-Mode `output_contract` Convergence

`evaluate_output_contract` detects contract mode directly from `case.json["output_contract"]`:

- **Open Mode** (`allowed_files` absent or empty):
  - If `mandatory_keys` are empty, `finalize` atomically delivers `patched.pptx`, `change_log.md`, `reproduce.py`, and `verify_report.json` to `--output-dir`.
  - If `mandatory_keys` are non-empty, `--finalize-values <contract_values.json>` is required and validated before claiming `completed`.
- **Strict Mode** (`allowed_files` non-empty):
  - Without `--finalize-values`, `finalize` refuses to emit `completed`, writes `finalize_report.json` with `status: "blocked"`, `contract_valid: false`, and `output_contract_check.needs_agent_mapping: true`, writes zero unmapped files to `--output-dir`, and exits `2`.
  - With `--finalize-values <contract_values.json>`, `finalize` enforces:
    1. Exact `case_id` match against `case.json["case_id"]`.
    2. Presence of non-empty values for every key in `mandatory_keys`.
    3. Complete, safe `file_mapping` covering every required file and never mapping any destination outside `allowed_files` (supports symbolic sources `"patched_pptx"`, `"change_log"`, `"reproduce"`, `"verify_report"`, `"@contract_values"`, or relative paths inside `work_dir`).

## 4. Verification Gate, Atomic Idempotency & Warnings Separation

- `finalize` ALWAYS runs fresh reopened `verify_patched_deck` from disk before writing deliverables; a tampered or failed deck can never be finalized as `completed`.
- All writes use sibling temp files + `os.replace` (`atomic_write_bytes`/`atomic_write_text`), ensuring repeated `patch` and `finalize` runs are strictly idempotent and leave zero temporary artifacts.
- Hard failures belong exclusively in `blockers[]` (causing exit `2`); non-fatal soft advisories (such as dense slide text or optional library absence) belong strictly in `warnings[]`.
