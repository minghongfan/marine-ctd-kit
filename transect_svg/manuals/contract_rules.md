# Inspection, Precedence, Convergence & Contract Rules

This manual documents workspace discovery, `--spec` precedence, non-blocking
convergence, dual-mode `output_contract`, `--finalize-values`, and filesystem
safety enforced by `core/contract.py` and `tools/sync_transect.py`.

## 1. Read-Only `inspect` Discovery

- `inspect` never modifies source SVGs or task metadata and always exits `0`.
- Asset partitioning separates `.svg` files into `series_svgs` vs `icon_svgs`
  using directory hints (`icons/`, `series/`), filename hints (`rov`,
  `rosette`, `buoy` vs `transect`, `profile`, `omz`), `viewBox` scale/aspect,
  and `<text>` / primitive complexity.
- Metadata discovery scans:
  - `case.json` (root, `inbox/`, `input/`)
  - `task.md` (root, `inbox/`, `input/`)
  - `terms.csv` and `terms.json`
  - All three canonical `resources.yaml` paths:
    1. `/app/environment/resources.yaml`
    2. `/input/environment/resources.yaml`
    3. `inbox/environment/resources.yaml`
    plus custom relative or `--resources-yaml` paths (parsed via optional
    PyYAML with a pure-stdlib YAML subset fallback).
- Artifacts written to `--work-dir` (defaulting to `/app/work` when `/app` is
  writable, else `<root>/work`):
  - `series_digest.md`
  - `series.starter.json`

## 2. Explicit `--spec` Precedence

`merge_spec_with_discovery(explicit_spec, discovered_defaults)` enforces strict
precedence:
- Any top-level key present in `--spec` (`series_svgs`, `icon_svgs`,
  `terms_path`, `channel`, `required_counts`, `output_dir`, `output_map`,
  `output_contract`, etc.) is NEVER overwritten by auto-discovered defaults.
- For nested style maps (`palette`, `typography`, `stroke_widths`), explicit
  subkeys override defaults while unspecified subkeys fall back cleanly.
- Every `sync` and `inherit` JSON report emits `precedence_trace` documenting
  key provenance.

## 3. Non-Blocking Convergence (`warnings[]`)

Soft diagnostics never abort a valid pipeline run:
- Missing optional third-party packages (`PIL`, `lxml`, `yaml`)
- Multi-width stroke hierarchy advisories (> 6 distinct stroke widths)
- Small font-size advisories (< `min_readable_size`)
- Non-strict text label proximity/collision diagnostics

These are recorded as structured entries in `warnings[]` (`code`, `severity`,
`message`, optional `target`) while preserving `status: "completed"` and exit
code `0`.

## 4. Dual-Mode `output_contract`

- **Open Mode** (`allowed_files` absent or empty): Any safely written output
  inside `output_dir` satisfies the contract (`contract_valid: true`,
  `output_contract_check.needs_agent_mapping: false`).
- **Strict Allowlist Mode** (`allowed_files` non-empty list):
  - Every produced file must belong to `allowed_files`, and every required
    allowlist target must exist.
  - Any unexpected unmapped filename or missing required target sets:
    - `output_contract_check.needs_agent_mapping: true`
    - `contract_valid: false`
    with explicit `unexpected_files` and `missing_files` lists so the agent
    can add `output_map` entries in `--spec` and rerun cleanly.
  - In strict allowlist mode, `finalize` places `finalize_manifest.json` in
    `work/` (or `--manifest-dir`) rather than polluting the allowlisted
    `output_dir`.

## 5. `--finalize-values`, Path Security & Atomic Idempotency

- `finalize --finalize-values <contract_values.json>` enforces:
  1. Valid JSON object containing all mandatory keys (`case_id`, `status`,
     non-empty `outputs`). Missing keys abort with `MISSING_MANDATORY_KEY`.
  2. Exact `case_id` match against `case.json` / `--spec` / `--case-id`.
     Mismatches abort with `CASE_ID_MISMATCH`.
  3. Every referenced output exists, resolves strictly inside `output_dir`,
     contains no `..` traversal components (`PATH_ESCAPE_REJECTED`), and
     traverses zero symlinks (`SYMLINK_REJECTED`).
- All file writes use sibling temp files + `os.replace` (`atomic_write_text`)
  with UTF-8 LF encoding so interrupted writes cannot corrupt deliverables and
  repeated runs are byte-for-byte idempotent.
