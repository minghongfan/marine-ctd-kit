# Marine Telemetry Scrubbing Rules (`buoy-table-scrub`)

This manual defines the ingestion, cell-hygiene, deduplication, outlier, and ledger provenance rules enforced by `core/encoding_sniff.py` and `core/cell_lineage.py`.

## 1. Multi-Encoding & Multi-Format Ingestion

`load_table()` sniffs input bytes deterministically without mutating the source file:

1. **SQLite archives** (`.sqlite`, `.sqlite3`, `.db`, or `SQLite format 3\x00` header):
   - Opened exclusively via read-only immutable URI: `file:///...?mode=ro&immutable=1`.
   - Protected by `PRAGMA query_only = ON` plus a strict `conn.set_authorizer(...)` callback that permits only `SELECT`, `READ`, `FUNCTION`, and read-only schema pragmas (`query_only`, `table_info`, `table_xinfo`, `table_list`).
   - All `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `DROP`, `ALTER`, `ATTACH`, `DETACH`, and write pragmas raise `sqlite3.DatabaseError`.
   - SQL `NULL` values map to empty string `""` (never zero-filled).
2. **Text & JSON encodings** (ordered precedence):
   - `utf-8-sig` (UTF-8 with `EF BB BF` BOM, stripped cleanly on ingest)
   - `utf-16` (`FF FE` LE BOM or `FE FF` BE BOM) and BOM-less `utf-16-le` / `utf-16-be` (via NUL-byte alternation)
   - Strict `utf-8`
   - Strict `gb18030` (legacy mooring and shipboard station exports)
3. **JSON formats**:
   - JSON array of objects (`[{...}, ...]`)
   - Nested envelopes (`{"records": [...]}`, `{"data": [...]}`, `{"observations": [...]}`, `{"casts": [...]}`)
   - Single JSON object wrapped as a 1-row table
   - Newline-delimited JSON objects inside a `.json` file (NDJSON)
   - Parsed with `parse_float=str` so numeric literals preserve exact decimal text before `Decimal` conversion.
4. **Delimited formats**:
   - Deterministic delimiter detection across `,`, `\t`, `;`, and `|` by evaluating column-width consistency across up to 30 non-empty lines.
   - Ragged rows are padded or merged with an explicit warning rather than silently dropped.

## 2. True-Zero vs. Sentinel / Missing Isolation

Hydrographic observations frequently contain genuine physical zeros — e.g., `0.0 dbar` sea-surface pressure, `0.00 umol/L` dissolved oxygen in an anoxic benthic core, `0.0 degC` polar freezing water, or `0 cm/s` slack-tide velocity.

- **Missing / blank cells (`""` or whitespace-only)**:
  - MUST remain blank `""` in `cleaned.csv`. Never zero-fill missing telemetry.
  - Recorded in `row_quality.csv` under `missing_cols`.
- **Sentinel codes**:
  - Default text sentinels (case-insensitive): `NA`, `N/A`, `NaN`, `null`, `None`, `.`, `--`, `---`, `n.a.`, `missing`.
  - Default numeric sentinels (exact `Decimal` equality): `-999`, `-9999`, `9999`, `-99.9`, `99999` (matching equivalent forms such as `-999.00`).
  - Per-column and global custom sentinels may be supplied via `column_sentinels` and `global_sentinels` in the scrub spec. Attempts to declare `0` as a sentinel are rejected with an advisory warning.
  - Every sentinel maps to `""` in `cleaned.csv`, is flagged in `row_quality.csv` (`invalid_or_sentinel_cols`), and logged in `cell_changelog.csv` (`action="sentinel_to_blank"`).
- **Non-numeric values in numeric columns** (e.g., `"ERR_CTD"`, `"inf"`, `"-inf"`):
  - Mapped to `""` in `cleaned.csv`, flagged under `invalid_or_sentinel_cols`, and logged as `action="invalid_to_blank"`.
- **True zeros (`0`, `0.0`, `0.00`, `-0.0`)**:
  - Protected explicitly against missing/sentinel misclassification.
  - `-0.0` / `-0` canonicalizes to `"0"` (`action="zero_normalize"`).
  - Unconverted true zeros remain `"0"` (`action="true_zero_preserved"`).
  - Converted true zeros (e.g., `0 degC -> 273.15 K`) are logged with `rule="decimal_unit_convert|true_zero_preserved"`.

## 3. Explicit Primary-Key Deduplication

Specify `primary_key` (single column or composite list such as `["buoy_id", "timestamp_utc"]`) and `dedup_policy`:

| Policy | Behavior | Exact vs. Conflict Distinction |
|---|---|---|
| `retain_with_flag` | Keeps all rows in `cleaned.csv` and flags duplicate rows with `pk_group`. | `exact_duplicate_flagged` vs. `pk_conflict_flagged` |
| `keep_first` | Retains the earliest row per primary key; drops later duplicates. | `exact_duplicate_kept/dropped` vs. `pk_conflict_kept/dropped` |
| `keep_last` | Retains the final row per primary key; drops earlier duplicates. | `exact_duplicate_kept/dropped` vs. `pk_conflict_kept/dropped` |
| `keep_most_complete` | Retains the row with the highest non-blank cell count (tie-breaker: earliest `row_index`). | `exact_duplicate_kept/dropped` vs. `pk_conflict_kept/dropped` |

Conflicting primary-key duplicates (identical PK, differing non-PK cleaned values) always emit an advisory entry in `warnings[]`. Rows with a missing PK value receive `duplicate_status="pk_missing"` and are never silently discarded.

## 4. Outlier Screening (Preserve & Flag)

Computed over kept non-blank numeric values using exact `Decimal` arithmetic:

1. **Physical range bounds** (`bounds.<col>.min` / `max`): `range_low`, `range_high`.
2. **Tukey 1.5xIQR fence** (`n >= 4`, `IQR > 0`): `tukey_low` (`< Q1 - 1.5*IQR`), `tukey_high` (`> Q3 + 1.5*IQR`).
3. **Modified Z-score** (`n >= 4`, `MAD > 0`, `M_i = 0.6745 * (x_i - median) / MAD`): `mod_z_low` (`M_i < -3.5`), `mod_z_high` (`M_i > 3.5`).

Outliers are recorded in `row_quality.csv` (`outlier_cols`) and preserved verbatim in `cleaned.csv` so downstream oceanographers can inspect anomalies rather than losing sensor spikes.

## 5. Four Separate Auditable CSV Ledgers

Every `scrub` execution writes four UTF-8 (no BOM), LF-terminated CSV files atomically:

1. `raw_snapshot.csv` — Verbatim UTF-8 snapshot of source rows prior to any modification.
2. `cleaned.csv` — Scrubbed measurements with blanks for missing/sentinel cells, exact `Decimal` units, true zeros preserved, and primary-key policy applied.
3. `row_quality.csv` — Row-indexed audit (`1..N`) spanning all four quality dimensions (`missing_cols`, `invalid_or_sentinel_cols`, `duplicate_status`/`pk_group`, `outlier_cols`) plus `kept_in_cleaned` and `true_zero_cols`.
4. `cell_changelog.csv` — Cell-level provenance with columns `row_index,primary_key,column,raw_value,cleaned_value,action,unit_from,unit_to,rule`.
