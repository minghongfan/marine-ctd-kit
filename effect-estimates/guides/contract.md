# Contract and recovery

## Supply the plan

Keep `case.json` and `task.md` beside the input tables. The case needs a stable `case_id` and may supply `output_contract` as a list, a top-level field mapping, `required_fields` or a schema with `properties` and `required`. Put `design.json` in the work directory. The design fixes `primary_source`, optional `mirror`, `derive`, `tests`, `seed`, `duplicate_policy` and `bind`.

A SQLite source accepts `table` or one `sql` query beginning with SELECT or WITH. Name the projected columns uniquely and order rows by a stable key. Use a committed snapshot without an associated WAL or journal. The reader enables query-only mode and checks each action against a whitelist. Aggregates, ordinary joins and nonrecursive common table expressions are supported. An opposite-format mirror must represent the same projected rows, including repeated records.

## Resolve the release

Each binding names an existing artifact or a verified path such as `$analyses.activation.difference`, `$analyses.trend.ci95.0`, `$holm.trend.p` or `$holm`. All values must resolve and pass their contract types before any bound value is committed. The program owns `case_id`, `status`, `all_present`, `provenance`, `warnings` and `uncertainty`.

With unrestricted outputs, keep every evidence file. The audit includes `columns.json`, `missing.json`, `duplicates.json`, `anomalies.json`, `mismatches.json`, `audit.csv` and `members.csv`. The analysis adds `declaration.json`, `findings.json`, `interpretation.md`, `reproduce.py` and `result.json`.

When `allowed_files` is nonempty, include `result.json` and every bound artifact. Use filenames or `/app/output/` paths. Other evidence stays under `/app/work/evidence`. A result-only contract can bind numerical values directly. Keep the work directory for rechecking.

The figures/ directory contains one SVG per fitted analysis. Bind an individual plot by its relative path, for example figures/trend.svg. The verifier compares all five source and summary CSVs, assumptions.json, analysis_evidence.json and each figure against a raw-input reconstruction.

## Review and recover

Recheck reads raw input bytes and rebuilds membership, effects, intervals, Holm values, audit tables and prose. If a revision fails after a verified release, inspect `restored` before using older files. A changed scientific design needs fresh work and output directories. Use the original tables and the same numerical environment to replay an unrestricted delivery.

```sh
python3 -B delivery/reproduce.py -i inputs -o replay
```

Range flags, possible categorical codes and a missing Fisher z interval with three rows are advisories. A missing required test, unresolved contract field or altered file blocks release. Preserve descriptive evidence if a required inferential result cannot be computed.
