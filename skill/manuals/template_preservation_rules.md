# Template Preservation Rules

This manual defines the non-negotiable template integrity and slide branding rules enforced by `core/slide_migrate.py` and verified independently by `tools/audit_deck_ooxml.py`.

## 1. Verbatim Master, Layout, and Theme SHA-256 Preservation

Institutional ocean observatory templates carry carefully tuned slide masters, layout grids, and color themes. Re-serializing OOXML parts through third-party libraries can silently alter XML attributes, namespace ordering, or default styles.

- **Protected OOXML parts**:
  - `ppt/slideMasters/*.xml`
  - `ppt/slideLayouts/*.xml`
  - `ppt/theme/*.xml`
- **Mechanism**:
  1. Before slide adaptation, `core/template_probe.compute_template_part_hashes` records the exact SHA-256 digest of every protected part from the template `.pptx` archive, and `core/slide_migrate.build_fitted_deck` snapshots their raw bytes.
  2. Sample slides originally embedded inside the template are removed from `p:sldIdLst` and `presentation.xml.rels` without touching any master, layout, or theme relationship.
  3. After saving the adapted presentation, `_restore_verbatim_template_parts` rewrites the output `.pptx` zip atomically with the exact original bytes for every protected XML part and asserts full SHA-256 equality.
- **Audit check**: `master_layout_theme_sha256` fails if any protected part is missing, extra, or differs by a single byte.

## 2. Light and Dark Background Inheritance

Institutional marine decks frequently mix dark abyssal cover/section slides (e.g., `#071A2F`, `#0B2545`) with light hydrography content/figure slides (e.g., `#F7FAFC`).

- Effective slide background color is resolved in OOXML precedence order: slide `<p:bg>` -> layout `<p:bg>` -> master `<p:bg>` -> theme `bg1` via `clrMap` / `clrMapOvr` and `clrScheme`.
- Relative luminance (`< 0.28` = dark, `>= 0.28` = light) determines the default high-contrast foreground palette (`#F4F8FB` / `#D6E8F5` on dark; `#0A1F33` / `#24435C` on light).

## 3. Cover Slide `case_id` Prohibition

Internal Harbor or expedition tracking identifiers (`case_id`, such as `MARIANA-HYD-2026-01`) must never appear on presentation covers.

- `sanitize_cover_text` strips matching `case_id` tokens and `case_id:` prefixes from cover titles, subtitles, bullets, captions, and footers, logging a soft warning in `warnings[]`.
- `audit_deck_ooxml.py` inspects all visible `<a:t>` elements on Slide 1 and any cover-role slide, failing `cover_case_id_leak` if the case ID or a literal `case_id:` label is detected.

## 4. Footer-Only-When-Requested Policy

- Footers (`type="ftr"`, `type="dt"`, `type="sldNum"`) are **disabled by default**.
- `inspect` inspects `task.md` and `case.json` to detect explicit footer requests (`footer_requested`).
- When footers are not requested, all footer, date, and slide-number placeholders are deleted from every slide.
- When footers are explicitly requested (`footer.enabled: true` with non-empty text), only the requested `ftr` placeholder is populated with explicit `<p:spPr><a:xfrm>`, WCAG-compliant foreground color, and zero autofit tags.
