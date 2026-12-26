# Cohort Trace

Link catalyst records by specimen, estimate prespecified contrasts and verify each figure against its analytical population. The scripts work offline on user-supplied data.

OLS and correlation retain undeclared integer variables with two to six observed levels and disclose their possible use as experimental codes. Set column_roles after checking the dictionary.

The build and verification commands accept `--input`, `--work` and `--output` as aliases for `-i`, `-w` and `-o`. The generated replay accepts `--input` and `--output` and manages its own scratch directory.

## Install and quickstart

Use Python 3.9 or later. The original linked primary and sensitivity summaries use the standard library. Install compatible NumPy and SciPy releases for the analyses array, example and full test suite.

```sh
python3 -B -m pip install numpy scipy
python3 -B verify/spec_probes.py
python3 -B samples/run_sample.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes in verify/spec_probes.py inject a forbidden SQL statement, multiplied reactor records, altered statistics and a substituted plot member. They provide engineering evidence only and carry no official score.

The sample creates a synthetic nickel and copper study in a temporary directory and deletes it on exit. For your own data, put case.json, task.md and input tables in materials. Copy the JSON from SKILL.md to draft/study.json, replace the example fields, and choose a fresh delivery directory.

```sh
python3 -B scripts/publish.py --inspect -i materials -w draft -o delivery
python3 -B scripts/publish.py -i materials -w draft -o delivery
python3 -B scripts/confirm.py -i materials -w draft -o delivery
python3 -B delivery/reproduce.py -i materials -o rebuilt
```

## Layout and exit codes

- SKILL.md gives the container workflow. The two guides explain analysis assumptions and failure recovery.
- scripts/roster.py and source_tools.py read the inputs. contrasts.py and inference.py compute the estimates. quality.py produces four distinct quality ledgers. publish.py and confirm.py release and verify the evidence. independent.py rereads the sources and uses separate arithmetic checks.
- samples contains the smoke demo. tests contains synthetic fixtures and validation cases. SUBMISSION.md records the offline checks.

Exit 0 means success. Exit 2 signals a blocking input, design, contract or verification error. Inspect uncertainty in result.json when the case and destination are available. Warnings preserve a verified release. The standalone replay needs the original input directory and the same numerical dependencies.

Without a study file or case questions the program discloses an exploratory screen of the first available table. Supply an explicit study to reconcile multiple sources. When result.json lists needs_agent_mapping, derive only those fields from verified evidence and run `python3 -B scripts/publish.py -i materials -w draft -o delivery --finalize-values draft/contract_values.json`. Inspect the completed result and warnings.
