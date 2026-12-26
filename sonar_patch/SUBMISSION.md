# Submission Summary: `sonar-slide-patch` (Q09)

## Good Task

Updating scientific PowerPoint decks for marine biogeochemistry, CTD hydrography, and deep-sea observation cruises is deceptively fragile. Standard presentation libraries often flatten multi-run paragraphs (silently dropping bold/italic/color styling, BCO-DMO `<a:hlinkClick>` dataset URLs, or dynamic `<a:fld type="slidenum">` fields), rewrite untouched slides or masters (breaking corporate/institutional templates), desynchronize native chart XML caches (`ppt/charts/chartN.xml`) from embedded Excel workbooks (`ppt/embeddings/*.xlsx`), overwrite derived Excel formula cells (`<f>` / `=...`), crash when speaker notes (`notesSlide`) do not yet exist, or emit unmapped outputs that violate strict Harbor `output_contract` schemas.

`sonar-slide-patch` addresses this entire lifecycle through a mandatory five-stage closed loop (`inspect -> plan/spec -> build -> verify -> finalize`) that enforces bit-for-bit SHA-256 zero-drift on untouched deck structure, atomic chart-workbook dual synchronization with pre-mutation formula protection, deterministic replay (`reproduce.py`), and dual-mode Harbor contract convergence.

## Good Artifact

`sonar-slide-patch` is packaged as a compact, pure Python 3.9+ stdlib Agent Skill with zero mandatory external dependencies and strict runtime hygiene:

- **Core engine (`core/`)**:
  - `core/__init__.py`: atomic sibling-temp + `os.replace` writes, LF normalization, safe CSPRNG temp-directory lifecycle helpers (via `tempfile.gettempdir()` + `secrets.token_hex`), canonical `str()` value normalization, and safe `try/except ImportError` optional library probing.
  - `core/ooxml_edit.py`: raw-byte-preserving `PptxPackage` and read-only `inspect_pptx` supporting cross-run styled text replacement with hyperlink and `<a:fld type="slidenum">` preservation, native `<a:tbl>` editing, safe synthesis of missing `notesSlide` parts + `.rels` + `[Content_Types].xml`, slide reorder/delete/add with monotonic `ever_seen_parts` numbering, and selective `<a:normAutofit>`/`<a:spAutoFit>` stripping on modified/added slides only.
  - `core/chart_sync.py`: lockstep dual-sync engine for `<c:chartSpace>` caches and embedded `.xlsx` archives that validates multi-point edits on the same `shape_id` against final workbook and chart states, normalizes `str(new)` prior to matching, syncs shared category axes across sibling series, and strictly refuses `<f>`/`=...` formula overwrites before any mutation.
  - `core/version_audit.py`: strict SHA-256 zero-drift verification across untouched slides, `slideMasters`, `slideLayouts`, and `themes`; XML & internal `.rels` integrity checks across PPTX and embedded `.xlsx`; incremental `versions/v0.pptx .. vK.pptx` snapshots; `change_log.md`; deterministic bit-for-bit `reproduce.py`; and independent reopened disk read-back verification.
  - `core/contract.py`: read-only discovery of all three standard `resources.yaml` paths, symlink & `..` path-escape guards, dual-mode `output_contract` (`open` vs strict `allowed_files`, `output_contract_check.needs_agent_mapping` + `contract_valid: false`), `--finalize-values` validation (`case_id` + mandatory keys), atomic idempotent materialization, and strict separation of soft advisories into `warnings[]`.
- **CLI & documentation**: `tools/patch_sonar_deck.py` (`inspect`, `patch`, `verify`, `finalize`), `SKILL.md` (strictly within 80–105 lines), `README.md`, `LICENSE.txt` (MIT), and three targeted operational manuals under `manuals/`.

## Good Results

All reported checks below are **offline synthetic verification results** executed directly inside `sonar-slide-patch/` using pure stdlib Python (`-B`, zero bytecode, zero leftover temporary or package files); no external or official benchmark scores are claimed:

1. **Offline synthetic adversarial fault-injection probes (`python -B selftest/ocean_probes.py`)**: `OCEAN PROBES: 6/6 passed` (`exit 0`), covering:
   - Pre-mutation refusal of Excel formula cell overwrites (`TrenchCTD!C2` via series edit and `TrenchCTD!B5` via direct cell edit) with zero partial mutation.
   - SHA-256 zero-drift detection of stealth post-patch tampering on an untouched slide (`slide4.xml`) and theme (`theme1.xml`).
   - Cross-run styled text replacement preserving bold/italic/color, `<a:hlinkClick>`, and `<a:fld type="slidenum">`, with selective autofit stripping restricted to modified slides only.
   - Multi-point chart + embedded `.xlsx` dual-sync on the same `shape_id` validated against final state, plus fault-injected chart-cache desync detection.
   - Strict `output_contract` gating (`needs_agent_mapping: true` / `contract_valid: false` without `--finalize-values`), refusal of `case_id` mismatch and missing mandatory keys, and idempotent atomic convergence once valid values are supplied.
   - Safe synthesis of a missing `notesSlide`, `..` path-escape rejection, and pure-stdlib CLI `--help` execution with `pptx`, `openpyxl`, `lxml`, and `yaml` blocked via `sys.meta_path`.
2. **Offline end-to-end synthetic demo (`python -B examples/run_ocean_demo.py`)**: `exit 0` across the complete `inspect -> patch -> verify -> reproduce.py -> finalize` loop on a 5-slide marine CTD & multibeam sonar expedition deck, producing 10 incremental version snapshots (`v0.pptx .. v9.pptx`), preserving all 4 embedded formula cells, passing zero-drift audit, confirming bit-for-bit identical SHA-256 via `reproduce.py`, and converging cleanly under a strict 4-file `output_contract`.
3. **Unit, integration & packaging hygiene suite (`python -B -m unittest discover -s tests -v`)**: `54` tests passed (`0` failures, `0` errors, `0` skips), verifying OOXML editing, chart-workbook dual sync, zero-drift auditing, CLI/contract enforcement, UTF-8 no-BOM LF line endings, line-1 bytecode suppression, Python 3.9+ AST compatibility, absence of forbidden imports/tempdir calls, and packaging constraints (`<= 45` files, `< 1.5 MB`, allowed extensions only).
