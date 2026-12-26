# Contract, verification and replay

The input tree contains `case.json` with `case_id` and `output_contract`, a readable `task.md` and a CSV, TSV or committed SQLite snapshot. Use `source` relative to the input root. A SQLite plan names one table. The reader uses immutable, read-only mode with query-only enabled and rejects outstanding write journals. Use `aliases` for unusual column headers, for example `{"Efficiency / percent":"efficiency"}`.

For a contract of `{"vector":"file","count":"integer","omitted":"array"}`, use `{"vector":"figure.svg","count":"$n","omitted":"$excluded"}` in `bind`. The token `$groups` returns per-group records including the original row indices, display coordinates and any computed intervals. Bind only fields declared in the case. The wrapper supplies the identifier, status, validation flags, warnings and input fingerprints.

A normal release includes `figure.svg`, `figure.pdf`, `figure.png`, `caption.md`, `figure.json`, `plotted.json`, `report.md`, `audit.csv`, `reproduce.py` and `result.json`. An explicit `allowed_files` restricts public output. Unpublished evidence remains in the work tree under `private-evidence` for calibration. Keep that directory with the active plan.

A required field without a direct binding appears in `needs_agent_mapping`. Compute it from the case evidence and write a nonempty object such as `{"film_counts":{"Ni":4,"Cu":5}}` for a matching object field. Run `--finalize-values` with the values file on the verified draft. Only declared top-level fields can be supplied. A changed input, specification or output requires a fresh verification. Preserve the values file separately for later replay.

Without Matplotlib the program records the validated coordinates and caption. Any required missing export keeps the release incomplete. A missing optional PDF renderer becomes a warning after the structural checks. Without SciPy a numerical integration of the Student t distribution supplies the same two-sided probability. A clipped image, unverifiable source or contradictory row ledger requires correction.

From the project directory, use `python3 -B output/reproduce.py -i raw -o replayed` with the same fonts and dependencies. The generated script checks source fingerprints, rebuilds the original plan and runs calibration. Compare the row ledger and caption first. Independently supplied contract values require separate confirmation.

## Check the release record

Use JSON Schema properties and required keys, per-field type and value descriptors, or required_fields and
required_files. An absent or empty allowed_files list keeps the delivery open. Read contract_valid and
output_contract_check.needs_agent_mapping in result.json. The missing_fields list names outstanding values.
The sources array records input-relative paths and SHA-256 hashes. The artifacts array describes delivered files.
The change_record identifies the operation and any supplied fields. A rerun replaces ordinary files atomically,
keeps unrelated files intact and rejects linked paths and parent traversal. Keep the work record for verification.


## Plan selection and mapping

Write a complete specification from the work order in `/app/work/figure_spec.json`. Run `python3 -B scripts/draw.py --spec /app/work/figure_spec.json`. The specification must be inside work. An absolute path or work-relative filename is accepted. The aliases `--input`, `--work` and `--output` correspond to `-i`, `-w` and `-o`. Reopening the release with `calibrate.py` or applying verified values reuses that same specification. Keep its bytes unchanged through verification.

For existing automation, `--plan` remains an alias of `--spec` and `work/figure.json` remains the default when neither option is present. The optional `--auto` mode fills missing choices in a separate work file. The frozen plan in the release supports offline replay.

Auto mode recognizes standard file fields such as vector, preview and ledger, and the data fields count, groups and excluded. A named binding overrides that field. Unrecognized requirements stay visible. To add verified values run `python3 -B scripts/draw.py --finalize-values /app/work/contract_values.json` using the original input, work and delivery roots.
