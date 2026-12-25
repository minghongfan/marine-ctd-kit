# Harbor Contract and Security Convergence Rules

This manual documents workspace discovery, dual-mode output contract evaluation, `--finalize-values` validation, atomic idempotency, and path security enforced by `core/contract.py` and `tools/fit_bathymetry_deck.py`.

## 1. Read-Only Inspect First

- Every execution begins with `fit_bathymetry_deck.py inspect`.
- `inspect` never mutates input files (template, starting deck, assets, `case.json`, `task.md`, `resources.yaml`).
- `inspect` probes ALL three standard `resources.yaml` locations plus workspace/input relative variants:
  1. `/app/environment/resources.yaml`
  2. `/input/environment/resources.yaml`
  3. `inbox/environment/resources.yaml`
- Outputs written atomically to `--work-dir` (default `/app/work`):
  - `fit_digest.md`: Human- and agent-readable summary of layouts, backgrounds, placeholders, safe zones, assets, contract mode, and warnings.
  - `fit.starter.json`: Pre-filled source-bound slide adaptation specification.
- `inspect` always exits `0`; missing optional context files are surfaced strictly as soft advisories inside `warnings[]`.

## 2. Dual-Mode `output_contract`

`output_contract` is extracted from `resources.yaml` and `case.json` (`case.json` overrides when both exist):

- **Open mode** (`mode: "open"` and empty `allowed_files`): Any valid delivered output `.pptx` path passes contract filename mapping (`contract_valid: true`, `needs_agent_mapping: false`).
- **Strict mode** (`allowed_files` non-empty or `mode: "strict"`): Every emitted output file must match an entry in `allowed_files` (exact relative path or basename match) and every required allowed file must be delivered.
  - When an output file does not map to `allowed_files`, `evaluate_output_contract` sets:
    - `output_contract_check.needs_agent_mapping: true`
    - `output_contract_check.contract_valid: false`
    - Populates `unmapped_outputs` and `missing_allowed_files`.

## 3. `--finalize-values` Validation Rules

`fit_bathymetry_deck.py finalize --finalize-values <contract_values.json>` enforces strict convergence:

- **`case_id` alignment**: Refuses convergence (`status: "rejected"`, `converged: false`, exit code `1`) if `case_id` in `contract_values.json` does not match `case.json`.
- **Mandatory keys when claiming `status: "completed"`**: Requires non-empty `case_id`, `status`, `output_pptx`, `audit_passed`, plus any additional `required_keys` declared in `output_contract`.
- **Audit gate**: Refuses `status: "completed"` if the supplied `--audit-report` (or live audit via `--template`) did not pass (`passed: true`), or if `audit_passed` is not `true`.
- **Soft advisories**: Non-fatal notes (such as WCAG auto-remediations, cover `case_id` stripping, or aspect auto-refitting) belong strictly in `warnings[]` and never block convergence when hard invariants pass.

## 4. Path Security and Atomic Idempotency

- **Symlink and path-escape rejection**: `validate_safe_path` rejects null bytes, symbolic links at the target or any ancestor component, and `..` traversal escaping `base_dir` (`PathSecurityError`).
- **Atomic writes**: All JSON, Markdown, and `.pptx` outputs are written to a unique sibling temporary file, flushed/fsynced, and committed via `os.replace`, ensuring idempotent reruns leave zero corrupted partial artifacts.
- **Temporary directories**: All temporary scratch folders use `Path(tempfile.gettempdir()).resolve() / (prefix + secrets.token_hex(6))` and are cleaned up unconditionally in `finally:` blocks.
