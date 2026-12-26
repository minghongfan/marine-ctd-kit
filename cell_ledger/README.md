# Cell Ledger

Normalize measurements and reconcile every original coordinate, including cells excluded from the clean table.

The build and verification commands accept `--input`, `--work` and `--output` as aliases for `-i`, `-w` and `-o`. The generated replay accepts `--input` and `--output` and manages its own scratch directory.

## Install and quickstart
Use Python 3.9+ with the standard library and SQLite support. No additional library is required. From the package directory run

```sh
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The temporary demonstration checks a nickel assay with one zero, one left-censored value and one ambiguous date. For your own data follow [SKILL.md](SKILL.md). Use `-i raw -w work -o output` for disjoint local folders.

## Layout and exits
`scripts/normalize.py` builds the tables. `scripts/reconcile.py` reconstructs them from the inputs and checks quantities using exact fractions. `guard.py` validates files and `release.py` builds replay. See `guides/` for domain and contract details, `samples/` for the demo and `tests/` for offline verification.

Exit 0 and `completed` confirm reconciliation. Exit 2 indicates a blocker and leaves a partial checkpoint if the destination is writable. Review any warnings even when the process succeeds. MIT license.

## Contract review
Use --inspect to prepare a digest and a starter in work. Build or rerun a draft in the same destination.
When needs_agent_mapping lists unresolved fields, supply verified values with --finalize-values contract_values.json.
The overlay must match the declared types and the verified source, specification and delivery hashes.
The six offline synthetic fault probes in verify/spec_probes.py are local checks, not official scores.
