# Fitting native catalyst slides

## Choose a target layout

Read the layout list in master order. Use a one-based `layout` for all pages, or supply exactly one index per page under `layouts`. Map the title, mechanism, measured-rate table and spectrum to frames that leave room for symbols and units. The target supplies the slide size, background, protected master artwork and theme. A design with automatic fitting in its protected XML needs a compatible alternative.

Use a body `floor` in points. The default is 12. A setting above 28 cannot fit a title under the title rule. The transfer matches placeholders by both index and type. A usable target text slot may replace the source geometry. Other shapes fit within the clear area using a uniform scale. The output writes real offsets and extents, including for populated text placeholders.

## Review the numerical evidence

- Keep the slide sequence and compare every catalyst name, measurement, chemical subscript, condition and citation with its source paragraph. Check notes and the first-slide identifier rule.
- Inspect charts as editable charts. Review category order, units, cache, formulas, chart text and embedded workbook data. For tables check contrast on each cell surface. Text contrast must reach 4.5 to 1.
- Preserve the embedded picture and its crop. Check the displayed width-to-height ratio against the cropped image within two percent. Confirm fine spectra and micrograph scale bars remain readable.
- For titles, check wrapped and vertically centered text in the 14 to 28 pt range. Body text can shrink by at most four one-point steps above its floor. When text is too dense, select a larger layout. Scientific text remains intact.
- Check slide-number fields, reserved design areas and all page edges. Review `preflight.json` for geometry, minimum contrast, distortion and protected design hashes. Page previews help identify overlap and clipping that a structural check may miss.

## Compare reference shifts

For a catalyst film with positive and negative potential shifts, read the chart in source series order. A negative measurement places category tick labels at the low edge to keep the origin clear. The transfer reconstructs native graphs using the existing workbook and full chart cache. Compound objects with extra style or drawing relationships carry their original parts forward. Labels, formula references, series points and workbook hashes must match the source.

The table keeps editable text, merged spans and relative column widths. Check its upper and lower rules and the lighter line after the header. Every interior and vertical grid edge is explicitly hidden. Use speaker_notes.md and the per-slide records in evidence_map.json to identify the original condition behind each measurement.

Flattened screenshots cannot supply native table cells or chart values. Grouped or unresolved objects may require a more suitable source export. Layout fitting estimates glyph widths, so inspect the target fonts in the actual presentation viewer.
