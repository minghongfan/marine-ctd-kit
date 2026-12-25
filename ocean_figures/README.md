# ocean-fig-craft

Production-grade scientific Agent Skill for **Marine Biogeochemistry, CTD Hydrography, and Deep-Sea Observation** figure crafting and independent verification.

## Features
- **Read-Only Workspace Inspection (`inspect`)**: inspects `case.json`, `task.md`, tabular marine datasets (`.csv`, `.tsv`, `.json`), and all three standard `resources.yaml` locations (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml` plus relative paths), writing `fig_digest.md` and `plot.starter.json` while always exiting `0`.
- **Colorblind-Safe Palette & Accessibility Engine (`core/color_audit.py`)**: ships Okabe-Ito (default), Viridis, Cividis, and Diverging Ocean palettes paired with redundant markers, linestyles, and bar hatches; enforces WCAG 2.1 contrast (`>= 4.5` text, `>= 3.0` graphics), Vienot/Machado CVD separation (`deuteranopia`, `protanopia`, `tritanopia`, rejecting unsafe red-green collisions), and monochrome lightness separation.
- **Publication Plot Engine (`core/plot_spec.py`)**: supports `bar`, `line`, `profile` (inverted CTD depth axis), `scatter` (pure-Python OLS regression), `box_violin`/`strip`, and `multi_panel` (`a`, `b`, `c`); enforces zero-baseline bars, explicit error-bar definitions (`SD`, `SEM`, `CI95`, `IQR`) with sample size `n`, collision-free direct labels, simultaneous editable SVG + TrueType vector PDF + `>= 300 DPI` PNG export, canonical SHA-256 `data_hash` embedding, captions, `figure_manifest.json`, and `reproduce.py`.
- **Independent Verifier (`tools/check_ocean_fig.py`)**: directly parses PNG binary chunks (`IHDR`, `pHYs`, `tEXt`), PDF vector operator streams, SVG XML `<text>` bounding boxes (detecting clipped or overlapping labels), palette accessibility, zero-baseline bar compliance, error-bar & `n` disclosure, and raw-data SHA-256 + recomputed statistical consistency.
- **Harbor Contract Convergence (`core/contract.py`)**: supports dual-mode `open` vs strict `allowed_files` contracts, `--finalize-values` validation (`case_id` and mandatory-key enforcement), atomic idempotent writes, and symlink/root-escape rejection.
- **Pure-Stdlib Resilient**: runs on Python 3.9+ with all optional third-party libraries (`matplotlib`, `PIL`, `pymupdf`, `yaml`) safely guarded by `try/except ImportError`, including a clean pure-stdlib SVG fallback renderer.

## Directory Layout
```text
ocean-fig-craft/
  SKILL.md
  SUBMISSION.md
  README.md
  LICENSE.txt
  manuals/
    publication_plot_rules.md
    palette_and_accessibility.md
    contract_rules.md
  core/
    __init__.py
    io_utils.py
    color_audit.py
    plot_spec.py
    contract.py
  tools/
    craft_ocean_fig.py
    check_ocean_fig.py
  selftest/
    ocean_probes.py
  examples/
    run_ocean_demo.py
  tests/
    ...
```

## Quickstart & Verification
Run all offline checks inside the skill directory with bytecode disabled (`-B`):
```bash
python -B tools/craft_ocean_fig.py --help
python -B tools/check_ocean_fig.py --help
python -B selftest/ocean_probes.py
python -B examples/run_ocean_demo.py
python -B -m unittest discover -s tests -v
```

## License
MIT License — see [LICENSE.txt](LICENSE.txt).
