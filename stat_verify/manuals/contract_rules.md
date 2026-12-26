# Harbor Contract, Data Hygiene & Security Rules (`ctd-stat-verify`)

## 1. Read-Only Inspection & `resources.yaml` Discovery

`tools/run_ctd_stats.py inspect` MUST always exit `0` and never mutate `/input`. It inspects:
- `/input/case.json` and `/input/task.md`
- Tabular (`.csv`, `.tsv`, `.json`) and SQLite (`.sqlite`, `.sqlite3`, `.db`) attachments
- All three standard Harbor `resources.yaml` locations plus custom relative paths:
  1. `/app/environment/resources.yaml`
  2. `/input/environment/resources.yaml`
  3. `inbox/environment/resources.yaml` (plus `<input_dir>/environment/resources.yaml` and `<input_dir>/inbox/environment/resources.yaml`)

## 2. Strict Read-Only SQLite Security

SQLite ingestion enforces four stacked defenses in `core/io_sqlite.py`:
1. Immutable read-only URI connection: `file:<encoded_path>?mode=ro&immutable=1`.
2. Connection guard: `PRAGMA query_only = ON`.
3. `conn.set_authorizer(...)`: permits ONLY `SQLITE_SELECT`, `SQLITE_READ`, safe `SQLITE_FUNCTION`
   (blocking `load_extension`, `fts3_tokenizer`, etc.), `SQLITE_RECURSIVE`, and allowlisted schema
   pragmas (`table_info`, `table_list`, `index_list`, `foreign_key_list`). All writes (`INSERT`,
   `UPDATE`, `DELETE`), DDL (`CREATE`, `DROP`, `ALTER`), `ATTACH`/`DETACH`, transactions, and
   non-allowlisted pragmas (`journal_mode`, `writable_schema`, etc.) are denied.
4. Pre-execution SQL validation: strips comments, forbids stacked multi-statement queries
   separated by `;`, and rejects any statement not starting with `SELECT`, `WITH`, or an
   allowlisted read-only `PRAGMA`.

## 3. AST-Safe `derive` & `column_roles`

- `column_roles`: Maps column names to `"categorical"`, `"numeric"`, or `"identifier"`. Essential
  for forcing integer-coded hydrographic strata (e.g., `basin_code`: `1`, `2`, `3`) to categorical
  before ANOVA, chi-square, or OLS dummy coding.
- `derive`: Supports `expr`, `ratio`, and `bins`. Arithmetic expressions are parsed via
  `ast.parse(..., mode="eval")` and evaluated with a strict node interpreter (`core/quality_ledgers.py`)
  allowing ONLY constants, known column names, basic arithmetic/boolean/comparison operators,
  conditional expressions, and allowlisted math functions (`abs`, `min`, `max`, `round`, `log`,
  `log10`, `log1p`, `exp`, `sqrt`, `pow`). Zero `eval()`, zero attribute access, zero lambdas,
  zero comprehensions, zero dunder identifiers.

## 4. Path Hygiene & Idempotent Reruns

- All writes reject symlinks on targets and intermediate directories within the allowed root.
- All paths are checked for directory traversal / root containment (`ensure_safe_path`).
- All files are written atomically via temporary sibling + `os.replace` with UTF-8 no-BOM and `LF`
  (`\n`) line endings.
- Re-running `run_ctd_stats.py run` over an existing `/app/output/` directory is strictly idempotent.

## 5. Dual-Mode Harbor `output_contract` & `--finalize-values`

- **Open mode** (no `allowed_files` list in `case.json`): writes all 5 CSVs, JSONs, `figures/*.svg`,
  `report.md`, `reproduce.py`, and `result.json` into `/app/output/`.
- **Strict allowlist mode** (`output_contract.allowed_files` present): writes ONLY files matching
  `allowed_files` into `/app/output/` and routes all auxiliary audit artifacts into
  `/app/work/artifacts/`.
- **Custom required keys**: When `output_contract.required_keys` (or `result_schema.required`)
  includes unmapped custom top-level keys, `run` sets:
  - `output_contract_check.needs_agent_mapping = true`
  - `output_contract_check.contract_valid = false`
  - `status = "pending_finalization"`
- **`finalize` / `--finalize-values <contract_values.json>`**:
  - Overlays arbitrary top-level JSON values onto `/app/output/result.json`.
  - Refuses (non-zero exit) if `case_id` in `contract_values.json` mismatches `case.json`.
  - Refuses (non-zero exit) if claiming `status = "completed"` while any mandatory key is missing.
- **Soft advisories**: Statistical warnings (heteroscedasticity, low expected counts, Cook's D,
  exploratory mode) are placed strictly in `warnings[]` with `exit 0` and `status: "completed"`
  once contract keys are satisfied.
