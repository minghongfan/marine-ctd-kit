# Cell Ledger

## Problem and scope

A catalyst screening sheet may combine film identifiers, batch labels, reported rates, detection limits, exposure dates and temperature uncertainties. A numeric import can strip leading zeros, merge separate batches or turn a censoring qualifier into a point estimate. An apparently harmless cleaning rule can also erase genuine zero current. Those changes affect later estimates and are difficult to reconstruct once the original cell locations disappear.

Cell Ledger converts a single wide CSV, TSV or committed SQLite table into a checked collection of measurement and audit tables. The recipe supplies the scientific key, declared units, display precision, missing codes, duplicate policy and output bindings. The tool retains source coordinates and raw text. It does not infer an experimental design, fill missing values, estimate a sample size from aggregate rows or decide which instrument should take precedence.

For example, a nickel film can have zero heat release at one time point and a value below the detection limit at another. The first observation remains a measured zero even if a generic missing-code list includes 0. The second retains its direction and converted threshold in separate columns. An ambiguous date remains available for a person who knows the laboratory convention.

## Exoskeleton architecture and limits

The reader fingerprints the source tree before normalization. It detects byte-order marks, handles quoted fields and checks that every row has the declared width. The SQLite path uses an immutable read-only connection with query-only mode and a single declared relation. An active write journal requires a consistent exported snapshot. The input remains untouched throughout a run.

A repair log records original and revised text for invisible spacing, fullwidth characters, minus signs and scientific notation. Batch and lot columns must participate in identity. A collision between normalized header names stops the run. The operator must decide whether sample, time, replicate and statistic columns also belong in the key. A recorded repair to an identifier merits particular attention.

The ledger gives each measurement a broad class and a more specific state. Measured, zero, missing, censored and invalid cells remain distinguishable. The zero override requires both an explicit matching code and a true Boolean option. A numeric bound can follow a comparison symbol or come from a declared detection or quantification limit. Unknown bounds stay empty. Replacing a censored reading by half its limit would require a separate scientific analysis.

Decimal arithmetic keeps the unrounded center separate from its display. A temperature offset applies to absolute values and interval endpoints, while a spread uses the scale alone. Supported power prefixes and area exponents are case sensitive. A value such as 1.20×10⁻³ mW can be converted to watts without losing its original spelling. Declared soft ranges use the target unit. A range flag or an ambiguous date adds a warning without removing the record.

The exact policy compares each measurement and its uncertainty before display rounding. Conflicting fields stay in quarantine. The most_complete policy selects a whole row and uses a deterministic textual tie-break. The authority policy follows an ordered source column, with discordant equal-priority leaders held for review. The hold policy quarantines every repeated key. The row table identifies the contributing records, and each cell carries its selected record and decision. A whole-row choice never borrows missing values from the discarded row.

Reconciliation rebuilds artifacts from the original table, checks coordinate coverage and reverses numerical conversions with exact fractions. It compares the clean table, exclusions, lineage, repair history, recipe, summary and report. The standalone replay program carries a frozen recipe and the local tools. It requires the original input directory and a separate delivery directory. Only a contract with an explicit allowed_files list narrows the delivery. Excluded audit evidence remains in the working folder for later checking.

## Offline synthetic verification

These are offline synthetic checks conducted locally with temporary case files. They are not official scores. The table reports the actual standalone unittest run with bytecode disabled.

| Test group | Passed | What was exercised |
| --- | ---: | --- |
| Original measurement and reconciliation tests | 13 | Batch keys, exact decimals, intervals, uncertainty, SQLite, UTF-16, tamper checks and restoration |
| Cleaning, quality ledgers and release | 10 | Zero override, both censor directions, typographic powers, soft flags, all four duplicate policies, restricted delivery, replay and invalid-only input |
| Contract boundary | 7 | Type checks, immutable source digests, missing materials and invalid output locations |
| Total | 30 | Zero failures, errors or skipped tests |

The offline sample creates three nickel films and six measurement cells. It checks one true zero, a converted bound with an empty point field, a temperature spread, a small power reading and a date warning. The temporary directory is removed after the run. The result demonstrates deterministic accounting on known inputs. Before using a real dataset, compare the recipe with the laboratory dictionary and inspect every conflict that could change the interpretation of the experiment.

All six offline synthetic probes in verify/spec_probes.py passed locally. They are not official scores.
The missing, duplicate, anomaly and mismatch ledgers preserve the original observation references.
Tukey and Modified-Z flags retain the recorded value for review.
