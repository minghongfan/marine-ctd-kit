# Master Fit

## Problem and scope

A catalysis group may need to move a talk from a laboratory template to a meeting template with different margins, type sizes and a permanent sponsor strip. A screenshot preserves the appearance of a rate table while losing its editable cells. Copying the original master may obscure the meeting logo or move a reaction title beyond the new page. The scientific content and the host design both need explicit checks.

The input pair consists of the original presentation and the target template. A short JSON plan chooses the target layout for each page and a minimum type size. The output keeps the source order, native content and presenter notes under the selected master. The synthetic example fits a long nickel oxide title while retaining the temperature and wet-feed qualification.

## Exoskeleton architecture

### Read the two presentations

Inspection writes a digest and starter plan in work. The transfer reads both PowerPoint packages, resolves their slide and layout relationships and inventories protected master, layout and theme parts. A one-based layout selection can apply across the talk or vary by page. The target canvas and protected artwork determine the available coordinates.

The migration removes sample slides from the target and creates one destination for each source page. Fixed decorations reserve space before object placement. Matching placeholders use both index and type. An eligible target rectangle is preferred when it remains inside the allowed canvas and clear of the design. Other objects use the source geometry with a uniform scale and offset.

### Fit native elements

An empty title or unused text placeholder can occupy space in the outline even when the slide looks blank. The transfer omits those shapes. Populated text placeholders receive an explicit drawing transform with a position and extent. This makes the intended frame available to a subsequent reader even when the source position came through inheritance.

Title text wraps and sits in the vertical middle of its frame. The size search respects a 14 to 28 point range and any higher declared floor within that range. Other text can shrink by at most four one-point steps. A frame that cannot accommodate the supplied text needs a roomier layout. Native tables retain their cell spans and scale their grid into three-rule form. Negative charts place category labels at the low edge. A picture keeps its embedded data and fits according to its visible crop.

Text runs and cell contents are compared with their effective background. A low-contrast run receives a readable foreground. The check requires a contrast ratio of at least 4.5 to 1 and picture distortion no greater than two percent. The transfer keeps native chart data and embedded worksheets and preserves existing slide-number fields. It adds a native number when the source page lacks one.

### Verify the saved file

The second entry point opens the result alongside the input pair. It compares protected design hashes, selected layouts, paragraph order, speaker notes, pictures, charts, workbook digests and slide numbers. It checks actual drawing coordinates against the canvas and reserved regions. The Markdown report and CSV audit summarize the layout, paragraph count, background, contrast and distortion by page.

The release includes speaker_notes.md, evidence_map.json, a preflight report and a self-contained replay program. The program checks source hashes and reruns transfer and readback with the recorded plan. When the case restricts public filenames, retain the private evidence under work for verification. Values computed after transfer can be added under declared contract keys only while source, specification and release fingerprints agree.

## Limits and review

The target must allow its protected design to remain byte-identical. An automatic fitting directive in those immutable parts requires a compatible template. Unresolved positions and grouped shapes may require a native source export with explicit geometry. The font search estimates line wrapping. Final glyph placement depends on installed fonts and the viewer. Inspect reaction subscripts, plot labels, photo crops, scale bars and the meeting logo on the target system.

The optional office export defaults to 90 seconds and checks rendered pages for blank areas, edge ink and potential word collisions. Structural verification remains available if the renderer is absent. The result records that limitation as a warning. A changed observation, missing workbook, damaged design or invalid result binding blocks the affected release.

## Offline synthetic verification

These are local synthetic checks, not official scores. The sample generates both PowerPoint inputs in a temporary directory and exercises an offline replay.

| Check | Observed result |
| --- | --- |
| Layout tests | 10 passed for title fit, empty frames, chart labels, signed shifts, notes and evidence tampering |
| Transfer tests | 10 passed for source selection, POTX, three-line rules, restricted replay and design protection |
| Render review tests | 3 passed for structural findings, word geometry, isolated PDF export and preview tampering |
| Delivery and mapping tests | 7 passed for input hashes, file checks, disjoint paths, missing dependencies and typed values |
| Offline synthetic probes | 6 of 6 passed for altered master bytes, temperature, position, title size, alignment and slide number |
| Sample replay | Checked title fit, signed chart values, notes, editable cells and the replayed audit |

Run `python3 -B samples/run_sample.py`, `python3 -B verify/spec_probes.py` and `python3 -B -m unittest discover -s tests -v` from this package. Fixtures isolate the office executable during ordinary structural tests. The production rendering path remains available.

A local LibreOffice run exported adapted.pdf and two PNG previews from the synthetic case. A separate readback verified the saved files.
