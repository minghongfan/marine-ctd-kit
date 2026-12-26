# Plot Evidence

## Problem and scope

A figure comparing catalyst films makes several claims at once. Its markers say which readings entered the analysis. Its mean ticks and error bars summarize those readings. Its caption states how many independent measurements support the comparison. A change to one layer can leave the others looking convincing while they describe different samples.

Consider an electrode study with four nickel readings, five measured copper readings and a final copper record marked ND. The source has ten rows. The measured sample has nine. Substituting zero for ND would depress the apparent copper efficiency, change the spread and inflate the denominator. The demonstration keeps the final row in the audit table and excludes it from every plotted statistic.

Plot Evidence takes a CSV, TSV or committed SQLite table and a declarative figure specification. It supports comparisons of independent groups, raw distributions, ordered numeric trends and associations between paired coordinates. It can deliver an editable SVG, a vector PDF, a print PNG and a caption tied to the source observations. The user chooses the scientific question, identifies the experimental unit and supplies the correct units and conditions. Those decisions require the study design.

## Selection, verification and limits

Read-only inspection creates a source digest and an editable starter under the work root. The operator writes figure_spec.json from the task and supplies it through --spec. The optional --auto mode fills missing fields in figure.auto.json. An explicit plan retains priority. Unknown units and ambiguous responses carry review notes. The specification names one source, two axes, an optional series field and the intended display. Aliases let the operator use short internal names for long instrument headings. Duplicate aliases would collapse different measurements, so the reader checks uniqueness after the mapping. The SQLite route opens a committed snapshot in immutable, query-only mode. It reads one named table and rejects a pending journal.

The plotting pass assigns a one-based row index to each record. A missing coordinate or group label creates a documented exclusion. A measured zero stays in the sample. A group comparison requires at least two independent readings per group and a named error definition. The operator chooses sample SD for dispersion, SEM for precision or a two-sided Student t interval for the mean. Raw strips and scatter plots show individual measurements without inferred intervals. Lines order the x coordinates within each series and require unique times.

The renderer uses a fixed 7.2 by 4.8 inch canvas and a print density from 300 to 1200 DPI. Labels include a unit or category role. Distinct markers complement the Okabe-Ito palette, with hatching on columns and dash patterns on lines. The text bounds check covers visible ticks, axes, headings and the legend. A reviewer should still examine the actual publication size and any overlapping data points. Eight groups fit the available marker set. Larger designs require separate panels.

Calibration reopens the original table and verifies the recorded source digest. It accounts for every source row once and recomputes means and sample variance from the named observations. The saved SVG axis rectangle and limits convert coordinates into drawing space. The checker then compares marker positions, interval endpoints, mean ticks, time paths and column references with the expected geometry. It checks PNG density, dimensions, ink and margins. It inspects PDF structure and calls an optional isolated PDF reader for a separate page rendering. When that reader is unavailable, the release records which checks were possible.

The public report and audit CSV use the same verified observations. Calibration recreates their contents and compares their bytes. The replay program embeds the specification and local scripts, checks input hashes and rebuilds in a separate directory. The operator retains responsibility for reviewing any separately computed contract values. A restricted file list moves other evidence into work. Optional warnings remain visible in a completed release. Missing required evidence and unresolved contract fields remain explicit.

## Offline synthetic verification

The following results came from local standalone unittest discovery with bytecode disabled. These are offline synthetic checks, not official scores. They measure the behavior of this implementation on generated inputs. They do not estimate performance on unpublished studies.

| Test group | Passed | Evidence checked |
| --- | ---: | --- |
| Coordinates | 5 | SQLite input integrity, ordering, scatter and strip choices, t intervals, marker placement and DPI |
| Publication exports | 8 | Raw points, mean and SD, all eight markers, aliases, bilingual captions, changed files and optional dependencies |
| Delivery boundary and computed fields | 7 | Source fingerprints, read-only destinations, isolated paths, atomic mapping, reruns and advisories |
| Automatic selection | 9 | Task cues, overrides, aliases, unit provenance, repeated times, SQLite, restricted outputs and replay |
| Explicit specification | 2 | Long path options, release calibration, mapping and path isolation |
| Total | 31 | Zero failures, errors or skips |

The sample rebuilt the nine measured film observations and compared the replayed caption, report and row ledger byte for byte. The separate `verify/spec_probes.py` run passed six of six offline synthetic probes. It challenged an undefined interval, duplicate time within a film, a denominator inflated by ND, a moved nickel marker, a truncated copper column and a false inclusion in the audit CSV. The two SVG edits received updated file hashes before calibration. Their geometry still disagreed with the source. The final restored release passed calibration again. Temporary cases were discarded after the checks.
