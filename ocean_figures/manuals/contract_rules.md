# Harbor Execution, Security & Output Contract Rules

## 1. Read-Only Inspection & `resources.yaml` Discovery
- Always begin with `python -B tools/craft_ocean_fig.py inspect --input-dir <in> --work-dir <work>`.
- `inspect` never mutates input files and always exits `0`, writing `fig_digest.md` and `plot.starter.json` into `<work>`.
- `discover_resources_yaml` probes all three standard environment paths plus custom relative directories:
  1. `/app/environment/resources.yaml`
  2. `/input/environment/resources.yaml`
  3. `inbox/environment/resources.yaml`
  4. `<input_dir>/environment/resources.yaml`, `<work_dir>/environment/resources.yaml`, and any `--resources-dir` flags.
- Uses `PyYAML` when available and transparently falls back to a pure-stdlib YAML subset parser when offline or unbundled.

## 2. Dual-Mode `output_contract` (`open` vs `strict`)
`core/contract.py` parses `case.json` and evaluates `output_contract_check`:

- **Open mode** (`mode: "open"` or empty `allowed_files`):
  - Standard deliverables in `--out-dir` are accepted directly; `needs_agent_mapping` is `false` and `contract_valid` is `true` once all `required_files` exist.
- **Strict `allowed_files` mode** (`mode: "strict"` or non-empty `allowed_files`):
  - During `craft`, staging artifacts do not automatically satisfy strict target paths; `output_contract_check` reports `needs_agent_mapping: true` and `contract_valid: false` until explicit convergence via `finalize`.
  - During `finalize`, provide `file_mapping` inside `contract_values.json` mapping each strict target relative path to its verified staged artifact, and ensure `--out-dir` contains only paths listed in `allowed_files` plus all `required_files`.

## 3. Finalization Gates (`--finalize-values`)
`python -B tools/craft_ocean_fig.py finalize` refuses (`exit 1`, `contract_valid: false`, `status: "failed"`) when claiming `status: "completed"` if any of the following hold:
1. `case_id` in `contract_values.json` disagrees with `case.json` (or `figure_manifest.json`).
2. Any key listed in `output_contract.mandatory_keys` / `required_fields` is missing, null, or empty.
3. The independent verification report (`--verify-report`) has `passed != true`.
4. Strict `allowed_files` mode still has unexpected or missing required files.

## 4. Atomic Idempotency, Path Security & Soft Advisories
- **Atomic writes**: every file write uses a sibling temp file with `fsync` and `os.replace`, ensuring reruns are idempotent and leave zero partial files.
- **Path security**: `ensure_safe_path` rejects symlinks (including ancestor components), null bytes, and `..` root-escape traversals.
- **Soft advisories**: non-fatal diagnostics (such as pure-stdlib SVG fallback when `matplotlib` is absent, or monochrome lightness notes mitigated by hatches/markers) are recorded strictly in `warnings[]` while returning `exit 0` and `status: "completed"`.
- **Temporary directories**: internal probes and demos allocate isolated directories under `Path(tempfile.gettempdir()).resolve()` with random hex suffixes and unconditionally remove them inside `finally` blocks.
