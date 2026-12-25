---
name: bathymetry-deck-fit
description: Source-bound institutional PPTX template adaptation for marine biogeochemistry, CTD hydrography, and deep-sea bathymetry decks with SHA-256 master/layout/theme preservation, explicit OOXML geometry, WCAG contrast auditing, and Harbor contract convergence.
---

# Bathymetry Deck Fit

Adapt starting marine science slide decks, CTD hydrography CSV tables, and bathymetric figure assets onto an institutional light+dark PowerPoint template without modifying template masters, layouts, or theme XML parts.

Execute the complete five-stage closed loop on every run: `inspect -> plan/spec -> build -> verify -> finalize`. Do not skip inspection, audit, or finalization, and never declare completion before `audit_deck_ooxml.py` reports `passed: true` and `finalize` reports `converged: true`.

## Stage 1: Read-Only Inspect (Always First)

Probe the template, starting deck, expedition assets, `case.json`, `task.md`, and all three standard `resources.yaml` paths (`/app/environment/resources.yaml`, `/input/environment/resources.yaml`, `inbox/environment/resources.yaml`):

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/fit_bathymetry_deck.py" inspect \
  --template <template.pptx> \
  --work-dir /app/work \
  --source-deck <starting.pptx> \
  --assets-dir <assets_dir> \
  --workspace-dir <workspace_dir> \
  --input-dir <input_dir>
```

- `inspect` is strictly read-only on inputs and exits `0`.
- Review `/app/work/fit_digest.md` for layout tones (light vs dark backgrounds), placeholder coordinates, inherited title font sizes, header/footer safe zones, and Harbor `output_contract` mode.
- Use `/app/work/fit.starter.json` as the structured seed for Stage 2.

## Stage 2: Source-Bound Plan and Spec

Refine `/app/work/fit.starter.json` into a source-bound adaptation spec (e.g., `/app/work/fit_spec.json`):

1. **Preserve template identity**: Map every slide to a real `layout_index` discovered in `fit_digest.md`; never alter `ppt/slideMasters/*.xml`, `ppt/slideLayouts/*.xml`, or `ppt/theme/*.xml`.
2. **Cover slide hygiene**: Never place internal `case_id` values or `case_id:` labels anywhere on cover slides.
3. **1-to-1 source binding**: Bind every structured CTD table directly to `source_csv` or `source_rows` and structured lists to `source_items` with zero dropped, duplicated, or fabricated rows.
4. **Footer policy**: Keep `footer.enabled: false` unless `task.md` or `case.json` explicitly requests footers.
5. **Untitled slides**: Leave `title: ""` when a visual slide needs no header so unused empty `Title 1` placeholders are cleanly deleted.

Consult `manuals/template_preservation_rules.md`, `manuals/layout_fit_rules.md`, and `manuals/contract_rules.md` for detailed constraints.

## Stage 3: Build Fitted Deck

Run the deterministic builder to materialize the adapted `.pptx` atomically and verify template SHA-256 digests:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/fit_bathymetry_deck.py" build \
  --template <template.pptx> \
  --spec /app/work/fit_spec.json \
  --output <output_deck.pptx> \
  --work-dir /app/work
```

`build` enforces every layout invariant automatically:
- Restores verbatim template `slideMasters/*.xml`, `slideLayouts/*.xml`, and `theme/*.xml` bytes and verifies SHA-256 identity.
- Writes explicit `<p:spPr><a:xfrm>` coordinates (`left`, `top`, `width`, `height`) on every populated placeholder.
- Deletes all unused empty placeholders on every slide, including unused empty `Title 1` and unrequested footers.
- Enables `word_wrap = True` on titles, shrinking into `14-28 pt` with `MSO_ANCHOR.MIDDLE` only when wrapped text would overflow the title box height; short titles retain their inherited template font size.
- Strips all `<a:normAutofit>` and `<a:spAutoFit>` tags slide-wide.
- Enforces WCAG 2.1 contrast on light and dark backgrounds and fits images within `<= 5%` aspect ratio distortion.

## Stage 4: Independent OOXML Audit

Verify the generated `.pptx` independently using the pure-stdlib OOXML auditor:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/audit_deck_ooxml.py" \
  --template <template.pptx> \
  --output <output_deck.pptx> \
  --spec /app/work/fit_spec.json \
  --case-json <case.json> \
  --report /app/work/audit_report.json
```

If any violation is reported (`rc != 0`), repair `/app/work/fit_spec.json` and repeat Stages 3 and 4 until `violation_count == 0` and `passed == true`.

## Stage 5: Harbor Contract Finalize

Write `/app/work/contract_values.json` with `case_id`, `status: "completed"`, `output_pptx`, `audit_passed: true`, and any soft advisories in `warnings[]`, then converge:

```bash
S=/skills/weekly-skill
[ -d "$S/tools" ] || S=.
python3 -B "$S/tools/fit_bathymetry_deck.py" finalize \
  --finalize-values /app/work/contract_values.json \
  --work-dir /app/work \
  --workspace-dir <workspace_dir> \
  --input-dir <input_dir> \
  --audit-report /app/work/audit_report.json
```

- Under strict `output_contract.allowed_files`, verify the output filename matches an allowed path; if `output_contract_check.needs_agent_mapping` is `true`, map or rebuild to the contracted filename and re-run Stages 4 and 5.
- Confirm `finalize_report.json` shows `converged: true`, `status: "completed"`, and `output_contract_check.contract_valid: true` before finishing.
