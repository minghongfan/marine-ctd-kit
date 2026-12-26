# Reading a catalyst figure

Identify what one row represents before choosing a chart. Three readings from one film describe repeatability within that film. Three independently prepared films can support a comparison of preparations. Retain batch, electrode and reactor identifiers in the source even if the figure needs only a subset of columns.

| Question | Encoding | Evidence to inspect |
| --- | --- | --- |
| Do catalyst types differ in efficiency at fixed current? | `compare` with `dot` or `bar` | Separate raw observations, mean ticks, interval endpoints and per-type counts |
| How variable are independent reactor yields? | `distribution` with `strip` | All measured yields and the exclusion list |
| Does the rate change with time on stream? | `trend` with `line` | Numeric times ordered within each series and no duplicate times |
| How does loading relate to conversion? | `association` with `scatter` | Measured coordinate pairs and a clear catalyst legend |

For a group of size n, sample SD uses n minus one degrees of freedom. SEM divides SD by the square root of n. A 95% confidence interval for the mean extends by SEM times the 97.5th percentile of Student's t distribution with n minus one degrees of freedom. A constant group legitimately has zero width. A single observation cannot estimate its own dispersion.

Numeric treatment codes can still denote categories. Label the role on the axis and retain the original codes or use approved labels. For categorical figures the plotted x includes a display offset to distinguish observations. The source row and group name establish identity. The offset has no scientific units.

Check that measured zeros survive. Empty entries, ND, NA, NaN, null, <LOD and <LOQ in required coordinates or group fields are excluded and listed by source row. Review other censored strings against the measurement dictionary before plotting. Avoid replacing a limit with an invented measurement.

The palette pairs color with a distinct marker. Bars add hatching and lines vary dashes. Check print-size output in grayscale for overlapping observations, adjacent labels and similar symbols. Compare the condition, unit and group denominator in each requested caption language.

## Automatic selection

The selector looks for the named table or a unique measurement table. It recognizes catalyst codes as groups, numeric time as an ordered coordinate and conversion, selectivity, yield or activity as potential responses. Set x, y and series explicitly for a different question. Inspect any ambiguous response warning. Source headers and the units map in case.json supply units. An unknown unit is labeled and disclosed. The program never rescales the observations.

Distinct times with at least two observations per series support a line. Repeated times or sparse series use scatter points, keeping each measured pair. A numeric factor such as loading normally yields a scatter plot. A categorical comparison with at least two measurements in every group uses means with SD by default. A request for SEM, a 95% confidence interval or bars changes that choice. A singleton group or a distribution request favors a strip. Explicit line and interval requests still undergo the strict duplicate-time and group-size checks.

Check the auto_selection section of the released figure.json for the reasoning, override keys and advisories. Supply the exact operating conditions in caption. Keep dpi between 300 and 1200, and use font for special glyphs. Add caption_zh, xlabel_zh and ylabel_zh together for a requested bilingual description.
