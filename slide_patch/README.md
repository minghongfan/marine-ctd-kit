# sonar-slide-patch

Zero-drift surgical OOXML PowerPoint patcher engineered for **Marine Biogeochemistry, CTD Hydrography & Deep-Sea Observation** slide decks (multibeam sonar backscatter briefings, hadal trench salinity profiles, CTD cast status decks, and ROV mission summaries).

Built in **pure Python 3.9+ stdlib** (zero required third-party dependencies; optional `pptx`, `openpyxl`, `lxml`, and `yaml` probes are safely wrapped in `try/except ImportError`).

## Key Capabilities

- **Read-only `inspect` reconnaissance (`exit 0`)**: Reads `case.json`, `task.md`, source `.pptx`, attachments, and checks all three standard `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`); writes `patch_digest.md`, `patch.starter.json`, and `inspect_report.json`.
- **Surgical PresentationML editing (`core/ooxml_edit.py`)**:
  - Cross-run text edits preserving bold/italic/color `<a:rPr>`, `<a:hlinkClick>` external hyperlinks, and `<a:fld type="slidenum">` dynamic fields.
  - Native `<a:tbl>` cell editing with `expected_old` guards.
  - Safe synthesis of missing `notesSlide` parts + `.rels` + `[Content_Types].xml` overrides, plus slide reorder, deletion, and non-colliding slide addition.
  - Selective stripping of `<a:normAutofit>` and `<a:spAutoFit>` ONLY on modified or added slides.
- **Chart XML + embedded `.xlsx` dual sync (`core/chart_sync.py`)**:
  - Coalesces multi-point edits targeting the same `(slide, shape_id)` within each structural segment and validates against the final workbook and chart cache state.
  - Normalizes `str(new)` before writes and evidence matching, syncs shared category ranges across sibling series, and strictly refuses overwriting Excel formula cells (`<f>` / `=...`) before any mutation.
- **Zero-drift version audit (`core/version_audit.py`)**:
  - Strict SHA-256 verification on ALL untouched slides, `slideMasters`, `slideLayouts`, and `themes`.
  - Emits incremental `versions/v0.pptx .. vK.pptx`, `change_log.md`, deterministic `reproduce.py`, and independent reopened read-back verification.
- **Harbor contract & path security (`core/contract.py`)**:
  - Dual-mode `output_contract` (`open` vs strict `allowed_files`), `output_contract_check.needs_agent_mapping` + `contract_valid: false`, `--finalize-values` validation (`case_id` & mandatory keys), idempotent atomic reruns, symlink & `..` traversal rejection, and soft advisories strictly separated into `warnings[]`.

## Package Layout

```text
sonar-slide-patch/
├── SKILL.md                          # Agent workflow & contract specification (80-105 lines)
├── SUBMISSION.md                     # Factual submission summary (Good Task / Artifact / Results)
├── README.md                         # Overview, CLI usage & verification guide
├── LICENSE.txt                       # MIT license
├── manuals/
│   ├── ooxml_surgical_rules.md       # PresentationML editing & zero-drift rules
│   ├── chart_sync_rules.md           # Chart XML + embedded .xlsx dual-sync & formula rules
│   └── contract_rules.md             # Harbor discovery, security & dual-mode contract rules
├── core/
│   ├── __init__.py                   # Atomic I/O, safe tempdir helpers, library probing
│   ├── contract.py                   # Discovery, path guards, dual-mode output contract
│   ├── ooxml_edit.py                 # Surgical PPTX package reader & XML editor
│   ├── chart_sync.py                 # Chart XML + embedded .xlsx dual-sync engine
│   └── version_audit.py              # SHA-256 zero-drift audit, snapshots, reproduce.py
├── tools/
│   └── patch_sonar_deck.py           # CLI: inspect | patch | verify | finalize
├── selftest/
│   ├── ocean_fixtures.py             # Pure-stdlib synthetic marine CTD/sonar PPTX generator
│   └── ocean_probes.py               # 6 offline synthetic adversarial fault-injection probes
├── examples/
│   └── run_ocean_demo.py             # End-to-end offline synthetic workflow demo
└── tests/                            # 54 unittest unit, integration & hygiene tests
```

## Quick Start & Offline Verification

Run all verification commands inside the skill root directory:

```bash
# Pure-stdlib CLI help
python -B tools/patch_sonar_deck.py --help

# 6 offline synthetic adversarial probes
python -B selftest/ocean_probes.py

# End-to-end offline synthetic demo (inspect -> patch -> verify -> reproduce.py -> finalize)
python -B examples/run_ocean_demo.py

# Full unittest suite (54 tests)
python -B -m unittest discover -s tests -v
```

## License

MIT — see `LICENSE.txt`.
