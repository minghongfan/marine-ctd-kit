# Cohort Trace

## Problem & Scope

A catalyst screening study can distribute its evidence across a preparation ledger, a rate export and a database maintained by the instrument team. A duplicated export can double the apparent sample size. A missing temperature can remove a run from a correlation while leaving its measured rate perfectly usable for a metal comparison. An analysis should explain both denominators.

Cohort Trace links records by the declared specimen or run key. Composite keys preserve batch identity. A second copy is checked as a mirror instead of entering the cohort twice. The analyst chooses the independent unit, group order, endpoint, units, quality rules, transformations and tests before fitting a model. A quality-screened join supports multiple analysis populations, each with a named estimate, an exclusion ledger and a figure.

The offline example compares initial rates per gram of nickel and copper catalysts. Sixteen synthetic runs have a rate in SQLite and a catalyst mass in a CSV ledger. A recorded leak disqualifies one run. The example computes specific rate and compares the two metals with a Welch test. A separate analysis estimates the rank correlation of temperature with specific rate. These artificial values illustrate the workflow and carry no experimental claim.

## Exoskeleton Architecture & Limits

The study file records decisions in ordinary scientific terms. The source reader validates headers, key uniqueness, key width and the agreement of mirrors, including their complete key sets. It opens SQLite snapshots in immutable read-only mode, sets query-only access and uses an authorizer to allow reads and selected functions. A database with a WAL or rollback journal needs a committed export. A keyed SQL query must return one row per identity. An unkeyed query produces a separate audit table.

Derived quantities use a limited expression grammar. A ratio, difference or temperature bin can refer to a qualified source column or an earlier derived quantity. Missing inputs, invalid arithmetic and zero denominators produce missing values. The ledger distinguishes unmatched sources, failed quality rules, group restrictions and unusable values. Each analysis starts from the screened join so that missingness in an unrelated endpoint does not redefine the cohort.

Independent groups support pooled and unequal-variance t tests, rank comparisons and omnibus tests. Pairwise post-hoc p-values use Holm adjustment within each omnibus family. Paired designs require a unique subject and condition combination, or a single wide record per subject. The report separates marginal means from the mean of complete differences. Pearson and Spearman analyses use the records with both coordinates. Binary comparisons report odds ratios and risk differences. Sparse binary tables use Fisher's exact test. Larger tables retain a chi-square estimate, Cramer's V and a sparse-cell warning.

Linear regression handles one or more numeric predictors. HC3 intervals use the residual degrees of freedom. The primary fit retains influential observations, and a secondary fit removes cases above Cook's distance 4/n. RESET-2 checks the squared fitted term. If the reduced design loses rank, a warning identifies the unavailable diagnostic. Independent rows, measured units and the scientific meaning of exclusions remain the analyst's responsibility. Clustered samples, survival models and causal effects need separate methods.

Publication writes a readable report, tables, scientific metrics, figures and a standalone replay script unless an explicit file list narrows delivery. Source IDs travel with plotted observations, including both rows of a long-format pair. Confirmation reads the inputs again, reconstructs the analysis populations and compares numerical fields and plotted identities before checking artifact hashes. A separate pass checks the contrasts, rank effects, contingency counts, Holm adjustment and regression estimates using a QR decomposition for HC3. Agreement cannot establish the scientific suitability of the model.

## Offline Synthetic Verification Table

These are offline synthetic checks, not official scores. The recorded run used Python 3.14.3, NumPy 2.5.3 and SciPy 1.18.1. Python warnings were treated as errors during the test run. No network access or external dataset was needed.

| Test module | Passed | Evidence checked |
|---|---:|---|
| test_contract.py | 7 | Typed bindings, original-byte provenance, restoration and incomplete inputs |
| test_contrasts.py | 4 | Direction, quartiles, ties, singleton groups and invalid membership |
| test_pipeline.py | 14 | Mirror reconciliation, composite keys, quality exclusions, checkpoints and altered deliverables |
| test_inference.py | 17 | SQL limits, derivations, all analysis families, sparse fallback, restricted delivery and raw replay |
| test_evidence.py | 6 | Joint method specification, exploratory mode, quality ledgers, integer-role advisories, read-only PRAGMAs and larger tables |
| Total | 48 | Zero failures, errors or skipped tests |

The six offline synthetic probes in verify/spec_probes.py passed 6/6. They inject an attempted table deletion, a multiplicative join, three false numerical claims and a substituted plot member. These probes carry no official score.

The replay test removes the delivery receipt, then alters a p-value, an interval half-width, a denominator and a plotted member in turn. Each change is detected from reconstructed evidence. A separate test runs the delivered reproduce.py in a fresh destination and compares the rebuilt metrics byte for byte.

Run `python3 -B samples/run_sample.py` and `python3 -B -m unittest discover -s tests -v` from the package directory. The sample verifies fifteen eligible catalyst runs and removes its temporary files on exit.
