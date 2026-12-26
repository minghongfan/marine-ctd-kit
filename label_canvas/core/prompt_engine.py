import sys; sys.dont_write_bytecode = True
"""Scenario-aware prompt synthesis and bounded repair-prompt builder."""

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

CJK_PATTERN = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")

SUBSCRIPT_CHARS = set("\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089\u208a\u208b\u208c\u208d\u208e")
SUPERSCRIPT_CHARS = set("\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b\u207c\u207d\u207e")
SCIENTIFIC_SYMBOLS = set(
    "\u03a9\u03c9\u03bc\u00b5\u03b4\u0394\u03c3\u03b1\u03b2\u03b3\u03c1\u03b8"
    "\u00b0\u2103\u2212\u00b1\u00d7\u00b7\u21cc\u2192\u2194\u2264\u2265\u2248"
)

ASCII_DEGRADE_MAP: Dict[str, str] = {
    "\u2080": "0",
    "\u2081": "1",
    "\u2082": "2",
    "\u2083": "3",
    "\u2084": "4",
    "\u2085": "5",
    "\u2086": "6",
    "\u2087": "7",
    "\u2088": "8",
    "\u2089": "9",
    "\u208a": "+",
    "\u208b": "-",
    "\u2070": "0",
    "\u00b9": "1",
    "\u00b2": "2",
    "\u00b3": "3",
    "\u2074": "4",
    "\u2075": "5",
    "\u2076": "6",
    "\u2077": "7",
    "\u2078": "8",
    "\u2079": "9",
    "\u207a": "+",
    "\u207b": "-",
}


def has_cjk(text: str) -> bool:
    """Return True if text contains any CJK or fullwidth CJK punctuation characters."""
    return bool(CJK_PATTERN.search(str(text)))


def strip_cjk_for_english(text: str) -> str:
    """Remove any accidental CJK characters to enforce pure-English output."""
    cleaned = CJK_PATTERN.sub("", str(text))
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def is_english_target(target_language: str) -> bool:
    """Return True when the figure target language is English."""
    lang = str(target_language or "en").strip().lower()
    return lang == "en" or lang.startswith("en-") or lang.startswith("en_") or lang == "english"


def build_char_by_char_guide(text: str) -> List[Dict[str, str]]:
    """Build character-by-character symbol, subscript, and superscript guide."""
    guide: List[Dict[str, str]] = []
    for idx, ch in enumerate(str(text)):
        if ch in SUBSCRIPT_CHARS or ch in SUPERSCRIPT_CHARS or ch in SCIENTIFIC_SYMBOLS or ord(ch) > 127:
            codepoint = "U+{:04X}".format(ord(ch))
            uname = unicodedata.name(ch, "UNKNOWN SYMBOL")
            if ch in SUBSCRIPT_CHARS:
                role = "TRUE SUBSCRIPT (never ASCII digit)"
            elif ch in SUPERSCRIPT_CHARS:
                role = "TRUE SUPERSCRIPT (never ASCII digit/hyphen)"
            else:
                role = "EXACT SCIENTIFIC SYMBOL"
            guide.append(
                {
                    "index": str(idx),
                    "char": ch,
                    "codepoint": codepoint,
                    "name": uname,
                    "role": role,
                }
            )
    return guide


def format_char_guide_lines(text: str) -> List[str]:
    """Render readable character-by-character formula spelling lines."""
    entries = build_char_by_char_guide(text)
    if not entries:
        return ["    - Literal ASCII characters: " + " | ".join(list(text))]
    lines: List[str] = []
    token_stream = " ".join(
        "[{} ({})]".format(ch, "U+{:04X}".format(ord(ch)) if ord(ch) > 127 else "ASCII")
        for ch in str(text)
        if ch != " "
    )
    lines.append("    - Character sequence: " + token_stream)
    for item in entries:
        lines.append(
            "    - Pos {}: '{}' ({} {}) -> {}".format(
                item["index"],
                item["char"],
                item["codepoint"],
                item["name"],
                item["role"],
            )
        )
    degraded = "".join(ASCII_DEGRADE_MAP.get(c, c) for c in str(text))
    if degraded != str(text):
        lines.append(
            "    - STRICT FORBIDDEN DEGRADATION: NEVER render '{}' in place of '{}'.".format(
                degraded, str(text)
            )
        )
    return lines


def extract_qualifiers(text: str) -> List[str]:
    """Extract numeric, unit, code, and parenthetical qualifiers from a title."""
    s = " ".join(str(text).split())
    qualifiers: List[str] = []
    # Parenthetical clauses
    for match in re.finditer(r"\([^)]+\)", s):
        qualifiers.append(match.group(0).strip())
    # Numeric ranges / quantities with optional scientific units
    unit_pattern = re.compile(
        r"\b\d+(?:\.\d+)?(?:\s*[-\u2013\u2014]\s*\d+(?:\.\d+)?)?"
        r"(?:\s*(?:m|km|cm|dbar|psu|PSU|atm|\u03bcatm|\u00b5atm|\u03bcmol|\u00b5mol|kg\u207b\u00b9|\u00b0C|\u2103|N|S|E|W|%))?\b"
    )
    for match in unit_pattern.finditer(s):
        tok = match.group(0).strip()
        if tok and tok not in qualifiers:
            qualifiers.append(tok)
    # Uppercase expedition/instrument/chemical identifiers (e.g., CTD, ROV, WOCE, ARGO, SBE-911)
    for match in re.finditer(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*\b", s):
        tok = match.group(0).strip()
        if tok and tok not in qualifiers:
            qualifiers.append(tok)
    return qualifiers


def _tokenize_title_units(title: str) -> List[str]:
    """Tokenize title while keeping parenthetical blocks and number+unit pairs together."""
    clean = " ".join(str(title).split())
    if not clean:
        return []
    raw_tokens: List[str] = []
    buf: List[str] = []
    paren_depth = 0
    for ch in clean:
        if ch == "(":
            paren_depth += 1
            buf.append(ch)
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
            buf.append(ch)
        elif ch.isspace() and paren_depth == 0:
            if buf:
                raw_tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        raw_tokens.append("".join(buf))

    unit_words = {
        "m", "km", "dbar", "psu", "PSU", "atm", "\u03bcatm", "\u00b5atm",
        "\u03bcmol", "\u00b5mol", "kg\u207b\u00b9", "\u00b0C", "\u2103", "m/s", "cm/s",
    }
    merged: List[str] = []
    idx = 0
    while idx < len(raw_tokens):
        cur = raw_tokens[idx]
        if idx + 1 < len(raw_tokens):
            nxt = raw_tokens[idx + 1]
            nxt_bare = nxt.rstrip(",.;:")
            if re.search(r"\d$", cur) and nxt_bare in unit_words:
                merged.append(cur + " " + nxt)
                idx += 2
                continue
        merged.append(cur)
        idx += 1
    return merged


def balance_two_line_title(title: str) -> Tuple[str, str]:
    """Split a long title into a balanced 2-line wrap without dropping any qualifier."""
    clean = " ".join(str(title).split())
    if not clean:
        return ("", "")
    tokens = _tokenize_title_units(clean)
    if len(tokens) <= 1:
        return (clean, "")

    best_split = 1
    best_score = float("inf")
    punct_bonus_chars = (":", ";", ",", "\u2014", "\u2013", "-")
    weak_end_words = {"of", "in", "at", "on", "to", "for", "and", "or", "the", "a", "an", "with", "across", "from"}

    for split_idx in range(1, len(tokens)):
        line1 = " ".join(tokens[:split_idx])
        line2 = " ".join(tokens[split_idx:])
        diff = abs(len(line1) - len(line2))
        penalty = 0.0
        last_tok = tokens[split_idx - 1]
        if last_tok.endswith(punct_bonus_chars):
            penalty -= 6.0
        if last_tok.lower().rstrip(",;:") in weak_end_words:
            penalty += 8.0
        if len(line1) < 10 or len(line2) < 10:
            penalty += 12.0
        score = float(diff) + penalty
        if score < best_score:
            best_score = score
            best_split = split_idx

    l1 = " ".join(tokens[:best_split])
    l2 = " ".join(tokens[best_split:])
    # Zero-qualifier-drop invariant check
    assert " ".join((l1 + " " + l2).split()) == clean
    return (l1, l2)


def build_locked_prompt(plan: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Synthesize a scenario-tailored zero-box image-editing prompt."""
    scenario = str(plan.get("scenario", "targeted_typo"))
    target_lang = str(plan.get("target_language", "en"))
    english_only = is_english_target(target_lang)
    artwork = plan.get("artwork", {}) if isinstance(plan.get("artwork"), dict) else {}
    width = int(artwork.get("width") or 0)
    height = int(artwork.get("height") or 0)
    aspect_ratio = float(artwork.get("aspect_ratio") or (float(width) / float(height) if height > 0 else 1.0))
    wide_banner = bool(plan.get("wide_banner_alert", aspect_ratio >= 1.8))
    labels: List[Dict[str, Any]] = list(plan.get("labels", []))
    warnings: List[str] = []

    def _safe_text(val: Any) -> str:
        s = str(val or "")
        if scenario == "targeted_typo" and english_only and has_cjk(s):
            warnings.append("SANITIZED_CJK_IN_ENGLISH_TARGET")
            return strip_cjk_for_english(s)
        return s

    lines: List[str] = []
    lines.append("SCIENTIFIC FIGURE LABEL EDIT SPECIFICATION (ZERO-BOX MODE)")
    lines.append("Scenario: {}".format(scenario))
    lines.append("Target Language: {}".format(target_lang))
    if width > 0 and height > 0:
        lines.append("Canvas Geometry: {}x{} px (W/H = {:.2f})".format(width, height, aspect_ratio))
    lines.append("")
    lines.append("GLOBAL PRESERVATION RULES:")
    lines.append("- Preserve exact canvas dimensions, aspect ratio, color palette, bathymetry/plot geometry, axes, tick marks, and legend layout.")
    lines.append("- Modify ONLY the explicitly specified text labels below. Do NOT re-render untouched data curves, coral contours, sensor icons, or axis ticks.")
    lines.append("- Never clip text within 2 px of any outer canvas edge. Maintain crisp typography with WCAG contrast >= 3.0.")
    lines.append("- NEVER draw bounding boxes, coordinate grids, or callout frames from reference tools.")
    if scenario == "targeted_typo" and english_only:
        lines.append("- STRICT LANGUAGE PURITY: Keep 100% pure English typography on the figure. Do NOT insert any non-English glyphs or translated annotations.")
    lines.append("")

    if scenario == "formula_fix":
        if wide_banner:
            lines.append(
                "WIDE-BANNER ALERT (W/H = {:.2f} >= 1.80): Use Full-Canvas Native Edit as the default primary first pass "
                "while preserving exact aspect ratio and fine subscripts; reserve padded square crop + feathered composite "
                "strictly as Optional Localized Rescue if audit-only leaves 1-2 stubborn formula glyphs.".format(aspect_ratio)
            )
            lines.append("")
        lines.append("FORMULA & SYMBOL EDITS (CHARACTER-BY-CHARACTER GUIDE):")
        for idx, item in enumerate(labels, start=1):
            tag = _safe_text(item.get("tag", "L{}".format(idx)))
            action = str(item.get("action", "formula"))
            before = _safe_text(item.get("before", ""))
            expected = _safe_text(item.get("expected_text", item.get("after", "")))
            if action == "delete":
                lines.append("  {}. [{}] DELETE '{}' -> Clean zero-ghost erase matching surrounding background.".format(idx, tag, before))
            else:
                lines.append("  {}. [{}] REPLACE '{}' -> EXACT '{}'".format(idx, tag, before, expected))
                lines.extend(format_char_guide_lines(expected))
        lines.append("")

    elif scenario == "glossary_translate":
        lines.append("COMPLETE NUMBERED BILINGUAL GLOSSARY CHECKLIST (100% COVERAGE):")
        lines.append("- Translate EVERY numbered label below into the exact target glossary string.")
        lines.append("- Retain scientific units (dbar, psu, m, umol kg^-1), chemical formulas, and site/sensor codes accurately.")
        lines.append("- Translate descriptive qualifiers naturally according to the target glossary without leaving untranslated fragments.")
        for idx, item in enumerate(labels, start=1):
            tag = str(item.get("tag", "L{}".format(idx)))
            before = str(item.get("before", ""))
            expected = str(item.get("expected_text", item.get("after", "")))
            action = str(item.get("action", "translate"))
            if action == "delete":
                lines.append("  {}. [{}] DELETE '{}' -> Erase completely with clean background infill.".format(idx, tag, before))
            elif action == "keep":
                lines.append("  {}. [{}] KEEP VERBATIM: '{}'".format(idx, tag, expected or before))
            else:
                lines.append("  {}. [{}] '{}' -> '{}'".format(idx, tag, before, expected))
        lines.append("")

    elif scenario == "long_title_and_delete":
        lines.append("LONG TITLE WRAP (ZERO-QUALIFIER-DROP) & CLEAN ERASE SPECIFICATION:")
        for idx, item in enumerate(labels, start=1):
            tag = _safe_text(item.get("tag", "L{}".format(idx)))
            action = str(item.get("action", "replace"))
            before = _safe_text(item.get("before", ""))
            expected = _safe_text(item.get("expected_text", item.get("after", "")))
            if action == "delete":
                lines.append("  {}. [{}] CLEAN ERASE '{}':".format(idx, tag, before))
                lines.append("     - Remove every glyph stroke, underline, box, or watermark completely.")
                lines.append("     - Reconstruct smooth surrounding canvas background/gradient with ZERO residual ghosting or smudge.")
            elif action in ("title_wrap", "replace") and len(expected) >= 40:
                l1, l2 = balance_two_line_title(expected)
                quals = extract_qualifiers(expected)
                lines.append("  {}. [{}] BALANCED 2-LINE TITLE REPLACEMENT:".format(idx, tag))
                if before:
                    lines.append("     - Original text: '{}'".format(before))
                lines.append("     - LINE 1: '{}'".format(l1))
                if l2:
                    lines.append("     - LINE 2: '{}'".format(l2))
                if quals:
                    lines.append("     - ZERO-QUALIFIER-DROP MANDATORY TOKENS: {}".format(", ".join(quals)))
                lines.append("     - Keep >= 8 px top/side margin so neither line touches the 2 px border.")
            else:
                lines.append("  {}. [{}] REPLACE '{}' -> '{}'".format(idx, tag, before, expected))
        lines.append("")

    else:
        # targeted_typo
        lines.append("TARGETED TYPO REPLACEMENTS (LOCALIZED EDITS ONLY):")
        for idx, item in enumerate(labels, start=1):
            tag = _safe_text(item.get("tag", "L{}".format(idx)))
            action = str(item.get("action", "replace"))
            before = _safe_text(item.get("before", ""))
            expected = _safe_text(item.get("expected_text", item.get("after", "")))
            if action == "delete":
                lines.append("  {}. [{}] DELETE '{}' -> Clean background infill, zero ghost.".format(idx, tag, before))
            elif action == "keep":
                lines.append("  {}. [{}] LOCK VERBATIM: '{}'".format(idx, tag, expected or before))
            else:
                lines.append("  {}. [{}] FIX TYPO '{}' -> '{}'".format(idx, tag, before, expected))
        lines.append("")

    font_rules = plan.get("font_rules", {}) if isinstance(plan.get("font_rules"), dict) else {}
    if font_rules:
        fam = _safe_text(font_rules.get("family", "DejaVu Sans"))
        min_c = font_rules.get("min_contrast_ratio", 3.0)
        lines.append("TYPOGRAPHY CONSTRAINTS:")
        lines.append("- Preferred font family: {} (match original figure weight & scale).".format(fam))
        lines.append("- Minimum WCAG luminance contrast ratio: >= {:.1f}.".format(float(min_c)))

    prompt_text = "\n".join(lines).strip() + "\n"

    # Strict final guard: never leak CJK prose into English targeted_typo prompts
    if scenario == "targeted_typo" and english_only and has_cjk(prompt_text):
        warnings.append("STRIPPED_RESIDUAL_CJK_PROMPT")
        prompt_text = strip_cjk_for_english(prompt_text) + "\n"

    return prompt_text, sorted(set(warnings))


def build_repair_prompt(
    plan: Dict[str, Any],
    verification: Dict[str, Any],
    round_num: int = 1,
    max_rounds: int = 3,
) -> Dict[str, Any]:
    """Generate a bounded repair prompt locking passed labels and targeting only failed tags."""
    scenario = str(plan.get("scenario", "targeted_typo"))
    target_lang = str(plan.get("target_language", "en"))
    english_only = is_english_target(target_lang)
    bounded_max = max(2, min(3, int(max_rounds)))
    warnings: List[str] = []
    if round_num > bounded_max:
        warnings.append("BOUNDED_REPAIR_LIMIT_REACHED")

    label_results: List[Dict[str, Any]] = list(verification.get("labels", []))
    passed_items = [item for item in label_results if bool(item.get("passed", False))]
    failed_items = [item for item in label_results if not bool(item.get("passed", False))]

    recommend_pil_fix = (
        len(failed_items) == 1
        and str(failed_items[0].get("action", "")) in ("delete", "replace", "typo")
    )

    lines: List[str] = []
    lines.append("BOUNDED REPAIR PROMPT — ROUND {}/{}".format(round_num, bounded_max))
    lines.append("Scenario: {} | Target Language: {}".format(scenario, target_lang))
    lines.append("")
    if not failed_items:
        lines.append("ALL LABELS VERIFIED PASSED — NO FURTHER IMAGE GENERATION NEEDED. PROCEED TO FINALIZE.")
    else:
        lines.append("LOCKED LABELS — DO NOT MODIFY (KEEP PIXEL-FOR-PIXEL VERBATIM):")
        if not passed_items:
            lines.append("  (No previously passed labels to lock yet.)")
        for idx, item in enumerate(passed_items, start=1):
            tag = str(item.get("tag", "L{}".format(idx)))
            if item.get("action") == "delete":
                lines.append("  {}. [{}] LOCKED CLEANLY ERASED (leave background untouched).".format(idx, tag))
            else:
                exp = str(item.get("expected", ""))
                if scenario == "targeted_typo" and english_only and has_cjk(exp):
                    exp = strip_cjk_for_english(exp)
                lines.append("  {}. [{}] LOCK VERBATIM: '{}'".format(idx, tag, exp))
        lines.append("")
        lines.append("FAILED LABELS — TARGETED FIXES ONLY:")
        for idx, item in enumerate(failed_items, start=1):
            tag = str(item.get("tag", "F{}".format(idx)))
            action = str(item.get("action", "replace"))
            expected = str(item.get("expected", ""))
            observed = str(item.get("observed") or "")
            reason = str(item.get("reason", "TEXT_MISMATCH"))
            if scenario == "targeted_typo" and english_only:
                expected = strip_cjk_for_english(expected)
                observed = strip_cjk_for_english(observed)
            if action == "delete":
                lines.append(
                    "  {}. [{}] REMOVE RESIDUAL GHOST (reason: {}; observed: '{}') -> "
                    "Erase completely with zero halo matching local background.".format(
                        idx, tag, reason, observed
                    )
                )
            else:
                lines.append(
                    "  {}. [{}] FIX ONLY THIS LABEL (reason: {}; saw '{}') -> REQUIRE EXACT '{}'".format(
                        idx, tag, reason, observed, expected
                    )
                )
                if scenario == "formula_fix" or reason == "SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION":
                    lines.extend(format_char_guide_lines(expected))
                elif scenario == "long_title_and_delete" and len(expected) >= 40:
                    l1, l2 = balance_two_line_title(expected)
                    lines.append("     - Balanced 2-line wrap: LINE 1='{}' | LINE 2='{}'".format(l1, l2))
                    quals = extract_qualifiers(expected)
                    if quals:
                        lines.append("     - Preserve ALL qualifiers: {}".format(", ".join(quals)))
        lines.append("")
        if recommend_pil_fix:
            lines.append(
                "SURGICAL FALLBACK HINT: Only 1 localized deletion ghost or typo remains. "
                "Prefer `python3 -B tools/reef_pil_fix.py` directly on the best PNG instead of full re-generation."
            )
        if round_num >= bounded_max:
            lines.append(
                "ROUND CAP NOTICE: Round {}/{} reached. Apply surgical Pillow touch-up or finalize with diagnostic disclosure.".format(
                    round_num, bounded_max
                )
            )

    prompt_text = "\n".join(lines).strip() + "\n"
    if scenario == "targeted_typo" and english_only and has_cjk(prompt_text):
        warnings.append("STRIPPED_RESIDUAL_CJK_REPAIR_PROMPT")
        prompt_text = strip_cjk_for_english(prompt_text) + "\n"

    return {
        "round": round_num,
        "max_rounds": bounded_max,
        "locked_tags": [str(item.get("tag", "")) for item in passed_items],
        "failed_tags": [str(item.get("tag", "")) for item in failed_items],
        "all_passed": len(failed_items) == 0,
        "recommend_pil_fix": recommend_pil_fix,
        "warnings": sorted(set(warnings)),
        "prompt": prompt_text,
    }
