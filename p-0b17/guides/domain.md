# Units, censoring and identity

A batch, film, time point and replicate can jointly define one observation. Include the analytical statistic when a mean and a standard deviation occupy separate rows. Never infer a sample size from the number of summary rows.

| Input | Rule | Interpreted quantity |
| --- | --- | --- |
| 1.20×10⁻³ mW | mW to W | 0.00000120 W |
| 298.15 ± 0.20 K | K to C | 25.00 ± 0.20 °C |
| 0.25 m² | m² to cm² | 2500 cm² |
| 3 cm⁻² | cm⁻² to m⁻² | 30000 m⁻² |
| <LOD | lod 25, ug/L to mg/L | upper bound 0.025 mg/L with no point value |

The zero class describes a measured source zero. A nonzero reading rounded to 0.00 stays measured. A missing code of 0 has no effect unless allow_zero_as_missing is the JSON boolean true. Use this override only with explicit documentation.

ND is censored with no invented threshold. A numeric qualifier or a declared lod, loq, lloq or uloq supplies a bound. A blank bound means the threshold was unknown. Preserve interval endpoints in brackets and quote CSV fields containing commas.

Soft range checks apply to target-unit point estimates. Ambiguous short dates remain in their original spelling. A warning calls for checking the dictionary before interpreting day and month.
