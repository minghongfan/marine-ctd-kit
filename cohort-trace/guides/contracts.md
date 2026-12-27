# Contracts, reconciliation and replay

## Inputs and release states

Use disjoint input, work and output directories. Input holds `case.json` with a case ID and optional output contract, `task.md`, dictionaries and the original sources. The working directory holds `study.json`, optional templates and the five immutable checkpoints per input/design combination. Inspection only writes the digest and starter in work.

| Result | Meaning and action |
|---|---|
| Exit 0, completed | Read warnings and verify all_present, contract_valid and metrics_reconciled. |
| Exit 2, partial, needs_agent_mapping | Supply the remaining verified contract values. |
| Exit 2, partial, metrics_reconciled false | Check the source, SQL, row eligibility and affected estimates. A mapping cannot overrule a required mismatch. |
| Other exit 2 | Review uncertainty and the failed receipt. Repair inputs or the design, then rebuild. |

## File and value bindings

For example, a contract may require only these deliverables.

~~~json
{
  "case_id":"A-17",
  "output_contract":{
    "required_files":["analysis-report.md","processed_data.csv","metrics.json","figures/comparison.png"],
    "allowed_files":["analysis-report.md","processed_data.csv","metrics.json","figures/comparison.png"]
  }
}
~~~

If it also declares `count` as an integer, `report` as a file and `contrast` as a number, provide
`"delivery":{"count":"$analyses.rate.n","report":"analysis-report.md","contrast":"$analyses.rate.difference"}`.
Use named groups, such as `$analyses.rate.groups.Ni.mean`. Lists take zero-based indices.
Object and array bindings may contain other references. Schema properties with concrete file hints can bind automatically.

| Role | Accepted names include |
|---|---|
| Cleaned observations | cleaned.csv, cleaned_table.csv, cleaned_data.csv, clean_data.csv, processed_data.csv, filtered_data.csv, tidy.csv, tables/cleaned.csv and explicitly requested cohort.csv |
| Exclusions | exclusions.csv, excluded_rows.csv, exclusion_log.csv |
| Report | report.md, analysis-report.md, analysis_report.md, summary.md, analysis.md, findings.md, interpretation.md |
| Evidence | metrics.json, analysis_evidence.json, stats.json, summary.json, statistics.json, results.json, estimates.json, analysis_summary.json, analysis_results.json |
| Figures | figures/ID.svg, figures/ID.png, comparison.svg, comparison.png, figures/comparison.png, plot.png, figure.svg |

Without a requested cohort.csv alias, legacy primary studies retain the original primary/sensitivity cohort export.
An absent or empty allowed_files list publishes all evidence. A nonempty list accepts exact names and
`figures/*.svg` or `figures/*.png` for immediate children only. Use forward slashes and safe relative names.
The legacy /app/output/ prefix also works in file hints. Parent traversal, drive letters, arbitrary absolute
paths, backslashes and links are rejected. Required files must use exact names. A required PNG needs the optional
rendering stack. A forbidden figure is never rendered to disk.

The publisher always returns result.json. A result-only contract embeds metrics. If delivery_check.json is
excluded its receipt stays under work. Every delivered alias is checked against the canonical contents and
recorded with SHA-256. The receipt carries the final result hash. Its own entry in result.json has no hash
to avoid a circular dependency.

## Verify another export

Put a mirror object in the primary table's `mirrors` array. For a committed SQLite export one example is
`{"file":"archive.sqlite","table":"runs","required":true}`. Mirrors and SQL checks default to required.
For aggregate checks put `reconcile_checks` or its alias `sql_checks` at the top level of the design.

~~~json
{
  "reconcile_checks":[
    {"id":"overall","file":"mirror.sqlite","sql":"SELECT AVG(y) AS m FROM t",
     "column":"m","target":"$analyses.avg.groups.All.mean"},
    {"id":"by_arm","file":"mirror.sqlite","group_column":"arm","required":false,
     "sql":"SELECT arm,AVG(y) AS m,COUNT(y) AS n FROM t GROUP BY arm",
     "compare":{"m":"analyses.groups.groups.{group}.mean","n":"analyses.groups.groups.{group}.n"}}
  ]
}
~~~

A scalar query returns exactly one row. Grouped queries need a distinct non-null label per group.
The verifier checks for missing and extra groups. Difference equals SQL minus pipeline. The default
`rel_tol` is 1e-9 and `abs_tol` is 1e-12. Align filtering, units, missing codes and the counted population
in SQL. COUNT(*) includes missing outcomes while COUNT(y) excludes SQL NULLs. Neither handles text sentinels
automatically. A query error produces an error record. Required discrepancies retain the reviewed evidence
and block completion. Optional discrepancies issue warnings.

Use committed databases without a WAL or rollback journal. The reader opens an immutable read-only connection,
allows SELECT, WITH and restricted schema PRAGMAs and denies writes, attachments and unapproved functions.
Keyed `sql_queries` join the cohort. Unkeyed queries produce separate CSV extracts.

## Templates and custom values

A relative `report_template` resolves under work. Alternatively pass `--report-template FILE` to copy a
content-addressed version into work. Use `{{analyses.model.r_squared:.4f}}`,
`{{analyses.metal.groups.Ni.mean}}` and `{{reconciliation.metrics_reconciled}}`. Unclosed braces, unknown
paths and invalid formats stop the run. Text outside placeholders remains author-supplied. The publisher
adds the sample flow, hashes, tests, diagnostics, reconciliation and available figures. Review the prose
for scientific accuracy. Replay checks numerical bindings and bytes and cannot validate a causal claim.

~~~sh
python -B scripts/publish.py -i materials -w draft -o delivery --plan draft/study.json --report-template draft/text.md --finalize-values draft/values.json
python -B scripts/publish.py -i materials -w draft -o delivery --finalize-values draft/values.json
~~~

The first command builds and binds. The second reuses an unchanged, verified release. Supply only declared,
non-system keys. The contract checker controls status, provenance, artifacts and reconciliation fields.

## Checkpoints and independent replay

Keep `1-intake`, `2-linked`, `3-selection`, `4-estimates` and `5-delivery` under work. Selection includes
the cleaning ledger and cleaned CSV. Confirmation re-reads the sources, recomputes statistics, verifies
individual cells, checks SVG membership and compares the delivered bytes. A failed verification does not
replace a changed checkpoint. Use a fresh work/output pair for a new implementation or rendering environment.

Run `python -B delivery/reproduce.py -i materials -o rebuilt` in an empty destination. The program carries
the design, template, script sources and expected digests. Keep the original input bytes and library/font
versions. Values supplied by a separate mapping step are outside the scientific design and should be retained
with the working records.
