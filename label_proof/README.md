# Label Proof

Correct scientific figure lettering from a native edit or typeset a supplied clean plate. Record which text came from the plan, OCR or independent visual review.

## Install and quickstart
Use Python 3.9+ with Pillow 9.1 or newer. Supply a compatible font file for typesetting or use Pillow 10.1+ for the default ASCII font. Local Tesseract and the required language data are optional. From the package directory run

```sh
python3 -B -m pip install "Pillow>=9.1"
python3 -B samples/run_sample.py
python3 -B verify/spec_probes.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes check the edition lock, a dropped temperature, a redrawn rate curve, a stale image digest, a changed transcription and a substituted source crop. They are not official scores. A successful run prints `SPEC PROBES: 6/6 passed`.

The sample draws a small rate figure in a temporary folder and uses a synthetic reading fixture. Follow [SKILL.md](SKILL.md) to inspect, plan and submit a full-canvas native edit. A full-canvas edit accepts a box-free plan. A supplied clean plate uses one nonoverlapping box per visible mark. The audit checks the raw candidate first. For local changes it restores the source background around feathered edit regions. Inspect the delivery preview before attesting the final digest.

## Layout and exits
`scripts/measure.py` prepares the plan. `scripts/proofread.py` verifies the final raster and writes evidence. `pil_touchup.py` edits a bounded copy of a reviewed PNG. `guard.py` and `workflow.py` check delivery integrity, and `release.py` rechecks a saved delivery and packages replay. See `guides/` for domain rules and contracts, `samples/` for the demo and `tests/` for synthetic regression cases.

A minimal raster case contains case.json, task.md and original.png. Font rules, glossary and environment declarations are optional. Place lettering.json and the edited candidate in work.

Override the three roots for measurement and review with `-i raw -w work -o output` or `--input raw --work work --output output`. Keep them disjoint. Read-only `--inspect` writes a digest with redacted resource declarations, an inventory and a starter in work. Native release writes `figure.png`, `labels_check.json` and `result.json` by default.

For a clean background, run `python3 -B scripts/proofread.py --clean clean.png` with the boxed lettering plan and approved fonts. See [the domain guide](guides/domain.md) for repeated panel labels, absent terms and font rules.

Without `--attest`, the command tries Tesseract on final 3× crops. Incomplete or unavailable OCR leads to semantic and pixel checks unless `allow_text_only` is explicitly false. This default applies even without a resource file. Review diagnostics in `work/ocr_review.json`.

A successful `semantic_and_pixel` result has `all_verified: true` within that scope and `visual_verified: false`. Its `actual_text` comes from the validated plan. Only an independent review of the final canvas can confirm the displayed wording and erasures. See [the contract](guides/contract.md).

Exit 0 means the stage succeeded. Check `completed` and `all_present` after review or verified mapping. Advisories preserve a completed release. Exit 2 indicates a blocker and leaves a partial checkpoint when the destination is writable. MIT license.
