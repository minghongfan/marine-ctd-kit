# Cohort Trace

Cohort Trace links catalyst experiments and other scientific observations across CSV, TSV and committed SQLite snapshots. Each question has its own denominator, diagnostic evidence and traceable figure. Publication includes an independent check against the original inputs.

## Run locally

Use Python 3.9 or later with NumPy and SciPy. Matplotlib with its Agg backend and Pillow enables 320 DPI PNG output. If unavailable, the publisher reports the limitation and still generates SVG. The original primary and sensitivity summaries and source inspection work without site packages.

Create three disjoint directories. Put `case.json` with a `case_id`, `task.md` and the original data under `materials`. Run from the package directory.

~~~sh
python -B scripts/publish.py --inspect -i materials -w draft -o delivery
# Review draft/study_digest.md. Save the adapted draft/study.starter.json as draft/study.json.
python -B scripts/publish.py --plan draft/study.json -i materials -w draft -o delivery
~~~

Inspection lists ordinary tables, field roles, units, missing values, duplicate rows and possible identifiers. Confirm the unit of observation and scientific question before accepting the starter. A single table may have no key. Multi-source joins require explicit keys. The [skill instructions](SKILL.md) give complete generic and catalyst examples.

The JSON summary on stdout includes the release status, contract and reconciliation flags, cleaned row count, per-question estimates, file names, pending mappings and warnings. Exit 0 indicates success. Exit 2 requires review of `uncertainty` in `result.json`. Required cross-source disagreements preserve the statistical evidence with status `partial`. Optional discrepancies appear in warnings.

## Inspect or replay a delivery

~~~sh
python -B scripts/confirm.py --plan draft/study.json -i materials -w draft -o delivery
python -B delivery/reproduce.py -i materials -o rebuilt
~~~

Use an empty destination for replay. The generated program carries the plan, locked template and script sources. It checks the input snapshot and the rebuilt artifact hashes. Keep the same numerical libraries, fonts and rendering environment to reproduce raster bytes. Store any separately supplied contract mapping alongside the project for future re-use.

- [Domain guide](guides/domain.md) covers the linkage and cleaning order, denominators, statistical assumptions and estimator definitions.
- [Contract guide](guides/contracts.md) explains report placeholders, file aliases, SQL reconciliation, restricted outputs and the two mapping modes.
- [Offline results](SUBMISSION.md) documents what was tested. [Fixture records](verify/gain_ablation_results.json) include individual failures, timings and ablation outcomes.

## Package layout

`scripts/workflow.py` controls staging and delivery. `inventory.py` profiles inputs. `roster.py`, `source_tools.py`, `cleaning.py` and `quality.py` reconstruct observations and ledgers. `contrasts.py` and `inference.py` compute estimates. `figures_render.py` draws traceable figures. `evidence.py` binds SQL checks and narrative values. `publish.py` calls `confirm.py` and `independent.py` before release.

## Offline verification

~~~sh
python -B -m unittest discover -s tests -v
python -B verify/spec_probes.py
python -B samples/run_sample.py
python -B verify/gain_ablation_bench.py
~~~

The sample uses a disposable nickel and copper study. The six probes attempt a forbidden SQL change, multiplication of reactor records, three numerical alterations and a source-member substitution. The benchmark runs a simple CSV baseline and the full workflow on identical synthetic inputs. Failure to reproduce an intended ablation fault causes a nonzero exit.
