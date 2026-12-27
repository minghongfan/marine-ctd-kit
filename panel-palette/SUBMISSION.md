# Panel Palette

## Problem & Scope

A catalyst series often starts as independent drawings. A nickel foam icon may have one shape on a
mechanism diagram and another on the corresponding selectivity panel. A legacy stylesheet can color
an activation arrow like a catalyst node. A glossary replacement can accidentally change NiO while
expanding Ni. A uniform figure set needs more than a fresh palette. The reader must still be able to
identify the catalyst, follow the reaction, read the conditions and distinguish an inhibitory bar
from a forward arrow.

Panel Palette prepares editable SVG panels from local inputs. It applies one design and a supplied
terminology list, places approved multicolor icons, records each panel and checks the files on disk.
The working example uses two synthetic catalyst cards with nickel foam, gas conversion and a 320 K
condition. The user remains responsible for the scientific interpretation, the choice of assets and
the final visual reading. The software does not infer new chemistry, recover missing experimental
measurements or generate replacement artwork.

## Architecture and limits

1. Inspect the sources. The digest shows labels, node and connector counts, paths, marker
   references and dash patterns for each panel. Check stage order and catalyst identity
   against the original drawings. The build freezes these observations before mounting icons.
2. Review series.json. Lock panel names, colors, typography, icon selectors, per-panel counts
   and terminology. Explicit identity rules precede source-color mappings, slots, role colors
   and automatic identity assignments. Activation and inhibition can have separate edge colors.
   Conflicting colors on one shared marker require separate marker definitions.
3. Resolve missing drawings and inspect the results. Affirmative drawing instructions and
   required files feed image_model_requests.json. Add reviewed SVGs through generated_svg.
   Compare work/previews/contact_sheet.png with the full previews at publication size.
   Correct clipping, occlusion, misplaced labels, inconsistent colors or missing arrowheads,
   then rebuild and audit. A reviewed raster only satisfies a matching raster contract.
4. Verify a fresh handoff. Transfer style_config.json, assets_map_resolved.json and
   terminology.json into a clean case with a new panel and inherit enabled. The original
   icon file takes priority when supplied. Otherwise a verified inline SVG supplies the
   geometry. Check the placed use count, original icon path, term, color and new quantity.

The stylesheet pass resolves static CSS, including child, attribute and first/last-child
selectors. Absolute dimensions use 96 dpi. The glossary matches once across adjacent spans
and protects chemical boundaries. Each approved icon gets scoped IDs. Multi-part placeholders
use the union of their geometry, with curve extrema and local transforms included. Neighboring
annotations remain separate. Missing dependencies, empty icons, ambiguous matches and incorrect
counts block completion. The audit reopens the SVGs to verify the frozen labels, units, spans,
geometry, effects, dash patterns, marker shapes and real symbol references. It also compares
the expected files byte for byte.

The PNG pipeline checks file structure and pixels. Text extents are approximate and installed
fonts can change the rendering. Visual review remains necessary. Without a renderer the SVG
pipeline can still perform geometry checks. Required PNGs need successful rendering or a
verified return. A restricted contract keeps excluded evidence in work/private-evidence.
The standalone replay reads the original case and carries the implementation, plan and reviewed
work files. See [contract and handoff](guides/contract.md) for exact paths and commands.

## Offline Synthetic Verification Table

These local synthetic checks used Python 3.14.3 with -B and temporary case directories.
The three commands ran offline in the order below. They carry no official score.

| Suite | Checks | Passed | What was exercised |
|---|---:|---:|---|
| test_contract.py | 7 | 7 | Input fingerprints, output types, recovery and missing dependencies |
| test_discovery.py | 16 | 16 | Discovery, exact counts, backfills, filtered contracts and standalone replay |
| test_geometry.py | 6 | 6 | Alpha, transforms, inherited anchors, clipping and renderer fallback |
| test_series.py | 14 | 14 | Symbol bytes, arrow direction, text boundaries, styling and tampering |
| Original tests | 43 | 43 | All four original modules unchanged |
| test_handoff_and_fidelity.py | 21 | 21 | Clean handoff, science checks, counts, effects, selectors, bounds, contracts and rendering |
| Unit test total | 64 | 64 | Zero failures, errors or skips |
| verify/spec_probes.py | 6 | 6 | All six altered releases rejected |
| samples/run_sample.py | 1 | 1 | Two catalyst panels, two placed icons and independent audit |

The handoff checks reproduced panel C with and without the original tube.svg. The new
14 mg label and 0.2 fill opacity survived. Removing both the source and snapshot blocked
the matched asset. A physical-size SVG retained its symbol ID and exact geometry through
repeated handoffs. Further checks rejected a modified snapshot, an incorrect current
count, a changed nested annotation before styling and an empty delivered symbol.

The offline environment rendered the two-panel contact sheet with resvg_py and reopened
the PNGs with PyMuPDF. The two previews were nonuniform with zero edge-ink pixels.
A separate local check exercised PyMuPDF rendering. CairoSVG and rsvg-convert were
unavailable locally. Fault injection exercised the four-backend order, damaged PNG
rejection and geometry fallback.

1. Run `python3 -B -m unittest discover -s tests -v`.
2. Run `python3 -B verify/spec_probes.py`.
3. Run `python3 -B samples/run_sample.py`.

The six offline synthetic fault probes in verify/spec_probes.py passed 6/6. Each test starts from a
verified nickel catalyst panel, then changes a temperature, reverses a path, breaks a marker reference,
alters a supplied asset, changes a node color or removes the verified glossary wording. The audit
rejected each changed file and accepted the restored panel. These checks carry no official score.

The separate sample generated two catalyst panels and a shared icon in a temporary directory. It
verified two placed symbols and the glossary result, and then audited the saved release. The sample
exited successfully and left no package artifacts. The unit tests and sample can be repeated using
the commands in README.md. These outcomes describe the local fixtures and leave real figure content,
legibility at publication scale and scientific judgment to the reviewer.
