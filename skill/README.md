# bathymetry-deck-fit

Source-bound scientific PowerPoint template adaptation skill themed around **Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation**.

## Key Capabilities

- **Read-only workspace inspection (`inspect`)**: Probes institutional template `.pptx` layouts, light/dark backgrounds, header/footer safe zones, starting source decks, expedition figure/CSV assets, `case.json`, `task.md`, and all three standard `resources.yaml` paths; writes `fit_digest.md` and `fit.starter.json` while exiting `0`.
- **Verbatim template preservation**: Restores exact byte-identical `ppt/slideMasters/*.xml`, `ppt/slideLayouts/*.xml`, and `ppt/theme/*.xml` parts and verifies SHA-256 digests on every build.
- **OOXML layout & typography invariants**:
  - Explicit `<p:spPr><a:xfrm>` geometry on every populated placeholder.
  - Complete removal of unused empty placeholders (explicitly including empty `Title 1` and unrequested footers).
  - Smart title wrapping (`word_wrap = True`) with conditional `14-28 pt` + `MSO_ANCHOR.MIDDLE` shrink only on box-height overflow; short titles keep inherited template font sizes.
  - Global ban on `<a:normAutofit>` and `<a:spAutoFit>` tags.
  - WCAG 2.1 contrast enforcement on light and dark backgrounds.
  - Image aspect distortion guard (`<= 5%`).
  - Zero internal `case_id` leakage onto cover slides.
  - Strict 1-to-1 row binding on structured CTD tables and lists.
  - Footer placeholders populated only when explicitly requested.
- **Independent pure-stdlib OOXML auditor (`tools/audit_deck_ooxml.py`)**: Independently audits all ten invariants directly against `.pptx` zip XML parts without requiring `python-pptx` or `PIL`.
- **Harbor contract convergence (`finalize`)**: Enforces dual-mode (`open` vs strict `allowed_files`) output contracts, `--finalize-values` validation, `case_id` alignment, atomic idempotent writes, and symlink/path-escape rejection.

## Package Layout

```text
bathymetry-deck-fit/
├── SKILL.md
├── SUBMISSION.md
├── README.md
├── LICENSE.txt
├── manuals/
│   ├── template_preservation_rules.md
│   ├── layout_fit_rules.md
│   └── contract_rules.md
├── core/
│   ├── __init__.py
│   ├── contract.py
│   ├── template_probe.py
│   └── slide_migrate.py
├── tools/
│   ├── fit_bathymetry_deck.py
│   └── audit_deck_ooxml.py
├── selftest/
│   └── ocean_probes.py
├── examples/
│   └── run_ocean_demo.py
└── tests/
    ├── __init__.py
    ├── test_contract_and_probe.py
    ├── test_slide_migrate.py
    └── test_audit_and_cli.py
```

## Quick Verification

```bash
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
python -B tools/fit_bathymetry_deck.py --help
python -B tools/audit_deck_ooxml.py --help
```
