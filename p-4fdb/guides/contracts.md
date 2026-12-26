# Contracts and fallback

Use three disjoint directories. The input holds case.json with case_id and optional output_contract, task.md and relative source files. Work holds study.json and five checkpoints per input and design combination. Keep these checkpoints until independent confirmation finishes.

## File and value bindings

When output_contract declares report as a file and count as an integer, use `"delivery": {"report": "analysis.md", "count": "$analyses.rate.n"}`. Object and array bindings can contain further references. Use zero-based indices in lists. Omit optional keys when unavailable. The scripts fill case_id, status, all_present, uncertainty and provenance.

A contract with no nonempty allowed_files list publishes the full evidence. This includes study.json, analysis.md, metrics.json, cohort.csv, members.csv, exclusions.csv, exclusions.json, the relevant SVGs, five source and quality CSVs, assumptions.json, analysis_evidence.json, report.md, query extracts, reproduce.py, result.json and delivery_check.json. Unkeyed queries yield query-NAME.csv. Keyed queries contribute one row per unique specimen. Choose a safe table name or a single read-only SELECT. Use unique aliases and deterministic ordering. Schema PRAGMAs are restricted to table_info, table_list, index_list, foreign_key_list and database_list. Approved SQL functions include count, avg, sum, min, max, round, coalesce and common window functions.

Set allowed_files inside output_contract only when the case restricts delivery. Supply basenames or /app/output/ paths. The result record always remains. A result-only contract receives inline metrics. The verifier keeps the receipt under work when delivery_check.json is excluded. Binding a required report that the contract forbids blocks release.

## Review and recovery

Exit 0 after verification requires completed status and verified contract fields. Inspect warnings about sparse cells, an unbounded odds ratio or an unavailable secondary diagnostic. For exit 2 read uncertainty, repair the missing evidence and rerun. Preserve original input bytes. Supply a committed database snapshot with no WAL or rollback journal. If a duplicate key appears, inspect multiplicity before deciding how to aggregate.

On a mismatch, preserve the original work directory and use fresh work and output destinations for investigation. A restored earlier artifact cannot validate a changed study. A delivered reproduce.py contains the study and script sources. Run it with the same inputs and numerical library versions to rebuild and confirm a fresh output.
