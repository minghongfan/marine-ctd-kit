# Layout Fit and Visual Hygiene Rules

This manual specifies the geometry, typography, contrast, image aspect, and data-binding invariants enforced across every adapted slide.

## 1. Explicit Placeholder Geometry (`<p:spPr><a:xfrm>`)

Newly instantiated PowerPoint placeholders inherit layout coordinates implicitly and omit `<p:spPr><a:xfrm>` in slide XML. Downstream renderers and LibreOffice converters can misalign placeholders lacking explicit bounds.

- Every populated placeholder MUST have `dest.left`, `dest.top`, `dest.width`, and `dest.height` explicitly assigned from the probed layout placeholder area (in EMU), guaranteeing explicit `<p:spPr><a:xfrm><a:off .../><a:ext .../></a:xfrm></p:spPr>` with positive width and height.
- Verified independently by `placeholder_xfrm` in `tools/audit_deck_ooxml.py`.

## 2. Unused Empty Placeholder Elimination

- Every slide MUST delete all unpopulated or whitespace-only placeholder shapes before save (`shape._element.getparent().remove(shape._element)`).
- This explicitly includes unused empty `Title 1` placeholders on visual/full-bleed slides, unused subtitles, unused content boxes, unused picture frames, and unrequested date/footer/slide-number placeholders.
- Verified independently by `unused_empty_placeholders`.

## 3. Smart Title Wrapping and Conditional Shrink

- Title placeholders (`title`, `ctrTitle`) ALWAYS enable `word_wrap = True` (`wrap="square"`).
- `compute_title_fit` estimates wrapped line count and vertical height inside the title box using the layout's inherited title font size.
- **Short title rule**: If wrapped text fits inside the title box height at the inherited template font size, the builder leaves `run.font.size` unset so the slide preserves its exact inherited template font size.
- **Overflow shrink rule**: ONLY when wrapped lines would overflow the title box height does the builder shrink the title font into the **`14-28 pt`** band and set `tf.vertical_anchor = MSO_ANCHOR.MIDDLE` (`anchor="ctr"`).
- Verified independently by `title_wrap_and_shrink`, which rejects out-of-band shrinks, missing `anchor="ctr"`, unnecessary shrinks of short titles, and unshrunk overflowing titles.

## 4. Zero Autofit Tags

- `<a:normAutofit>` and `<a:spAutoFit>` are strictly banned across all slide text bodies (placeholders, text boxes, and table cells).
- Every text frame sets `MSO_AUTO_SIZE.NONE` (`<a:noAutofit/>`), followed by a slide-wide XML sweep removing any residual autofit tags.
- Verified independently by `autofit_ban`.

## 5. WCAG 2.1 Contrast on Light and Dark Backgrounds

- Normal text (`< 18 pt` regular or `< 14 pt` bold) requires WCAG contrast ratio `>= 4.5:1`.
- Large text (`>= 18 pt` regular or `>= 14 pt` bold) requires `>= 3.0:1`.
- If a spec requests a low-contrast foreground color (e.g., dark navy text on a `#0B2545` abyssal layout), `choose_wcag_color` automatically switches it to a compliant high-contrast color and records an advisory in `warnings[]`.
- Table header and alternating body cells are styled for high contrast on both light and dark slide layouts.
- Verified independently by `wcag_contrast` across every text run and table cell.

## 6. Image Aspect Distortion Guard (`<= 5%`)

- Natural image pixel dimensions `(nat_w, nat_h)` are parsed in pure stdlib (`PNG`, `JPEG`, `GIF`, `BMP`) without external binaries.
- Displayed dimensions `(disp_w, disp_h)` are fitted centered inside the target box so `abs(disp_ar - nat_ar) / nat_ar <= 0.05` (effectively `0%`). Distorted requested boxes are auto-refitted with an advisory logged in `warnings[]`.
- Verified independently by `image_aspect_ratio`.

## 7. Strict 1-to-1 Row Binding

- Structured CTD hydrography tables referencing `source_csv` or `source_rows` MUST preserve exact 1-to-1 row count and cell content with zero dropped, duplicated, or fabricated rows.
- Structured lists referencing `source_items` enforce the same 1-to-1 correspondence.
- Mismatches fail fast during `build` (`MigrationError`) and are cross-checked independently by `row_binding` in `tools/audit_deck_ooxml.py`.
