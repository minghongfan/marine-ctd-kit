# OOXML Surgical Editing Rules (`sonar-slide-patch`)

This manual defines the non-negotiable PresentationML (`ppt/slides/slideN.xml`) mutation invariants enforced by `core/ooxml_edit.py` and audited by `core/version_audit.py`.

## 1. Bit-for-Bit Zero-Drift Preservation

- `PptxPackage` loads every ZIP entry as raw bytes and rewrites ONLY explicitly modified parts.
- Untouched slides (`ppt/slides/slide*.xml`), all `ppt/slideMasters/*.xml`, all `ppt/slideLayouts/*.xml`, and all `ppt/theme/*.xml` MUST retain exact SHA-256 parity against baseline `v0.pptx`.
- Newly created parts (added slides, synthesized speaker notes) use deterministic ZIP metadata (`2026-01-01 00:00:00`) and monotonic part numbers via `ever_seen_parts` so deleted slide numbers are never reused.

## 2. Cross-Run Text Editing, Styling & Hyperlinks

- Text replacements (`replace_text`) operate directly on `<a:p>` run sequences (`<a:r>`) without flattening paragraphs into plain strings.
- Dynamic fields such as `<a:fld type="slidenum">` act as atomic segmentation barriers: runs before and after a field are matched independently, and `<a:fld>` elements are never deleted or flattened.
- Run formatting properties (`<a:rPr>`: bold `b`, italic `i`, typeface `<a:latin>`, size `sz`, `<a:solidFill>/<a:srgbClr>`, `<a:schemeClr>`) remain anchored on surviving runs.
- Hyperlink protection: if a cross-run match spans from an unlinked run into a run carrying `<a:hlinkClick r:id="..."/>`, replacement text is carried onto the hyperlink run so external relationships (for example, BCO-DMO oceanographic dataset links) are never silently dropped.
- Leading, trailing, or consecutive spaces trigger `xml:space="preserve"` on `<a:t>`.

## 3. Native Tables (`<a:tbl>`)

- `update_table_cell` locates `<a:tbl>` inside `<p:graphicFrame>` by `shape_id`, validates `(row, col)` bounds and optional `expected_old` (after `str()` normalization), and edits `<a:tc>/<a:txBody>` in-place.
- Existing `<a:tcPr>`, cell borders, shading, and first-run `<a:rPr>` formatting are preserved verbatim.

## 4. Speaker Notes & Missing `notesSlide` Synthesis

- `update_notes` supports both `replace` and `append` modes.
- When a target slide lacks a `notesSlide` relationship (common on multibeam backscatter data tables), `PptxPackage` synthesizes a standards-compliant `ppt/notesSlides/notesSlideN.xml` with `sldImg`, `body`, and `sldNum` placeholders, creates `ppt/notesSlides/_rels/notesSlideN.xml.rels` linking back to the slide and `notesMaster` (when present), registers the slide-to-notes relationship, and adds the `[Content_Types].xml` override.
- Creating or updating speaker notes modifies the notes part and slide `.rels`, keeping `slideN.xml` itself zero-drift.

## 5. Slide Reorder, Deletion & Addition

- `reorder_slides` permutes `<p:sldId>` entries inside `ppt/presentation.xml` only; all slide XML bytes remain unchanged.
- `delete_slide` cleanly removes `<p:sldId>`, `presentation.xml.rels`, `slideN.xml`, `slideN.xml.rels`, any exclusive `notesSlide`, and `[Content_Types].xml` overrides so zero dangling internal relationships remain.
- `add_slide` attaches to an existing `slideLayout`, allocates a fresh part index from `ever_seen_parts`, emits `<a:noAutofit/>` on all shapes, includes `<a:fld type="slidenum">`, and supports optional speaker notes.

## 6. Selective Autofit Stripping

- `<a:normAutofit>` and `<a:spAutoFit>` are stripped and replaced with `<a:noAutofit/>` ONLY on slides in `(modified_slide_parts | added_slide_parts) - deleted_slide_parts`.
- Untouched slides MUST retain their exact baseline autofit XML untouched, enforced by SHA-256 zero-drift verification.
