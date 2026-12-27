import sys; sys.dont_write_bytecode = True
"""Normalize optional, work-side transcriptions without manufacturing observations."""
from collections import defaultdict

import measure as m


def _one(data, keys, default=None):
    return next((data[k] for k in keys if k in data), default)


def _rows(data):
    raw = _one(data, ("readings", "observations", "checks", "labels", "rows", "items"), [])
    if isinstance(raw, dict):
        for tag, value in raw.items():
            yield dict(value, tag=tag) if isinstance(value, dict) else {"tag":tag, "observed_text":value}
    elif isinstance(raw, list):
        for value in raw:
            yield value if isinstance(value, dict) else {"observed_text":value}


VISUAL_VLM = {"vlm", "vision", "visual", "visual_review", "blind_vlm", "blind_readback",
              "vlm_blind", "read_image", "image_review", "multimodal"}
VISUAL_HUMAN = {"human", "manual", "reviewer"}


def _review_method(value):
    token = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if token in VISUAL_VLM:
        return "vlm"
    if token in VISUAL_HUMAN:
        return "human"
    if token == "ocr":
        return "ocr"
    return token


def normalize(value, proof, spec, delivery, final_zoom, candidate, raw_zoom):
    """Accept optional identities, but never transfer a stale review to a different bitmap."""
    obj = {"rows":value} if isinstance(value, list) else value
    if not isinstance(obj, dict):
        raise ValueError("Expected a list or a review object")
    supplied = obj.get("warnings", [])
    warnings = [v for v in supplied if isinstance(v, str) and v.strip()] if isinstance(supplied, list) else []
    rows = list(_rows(obj))
    sources = [obj, *rows]
    hashes = [str(source[key]).strip() for source in sources for key in (
        "digest", "sha256", "figure_sha256", "image_sha256", "delivery_sha256",
        "delivery_digest", "figure_digest", "image_hash", "figure_hash")
        if source.get(key) is not None]
    # A candidate identifier can describe provenance alongside a delivery signature.
    # On its own it cannot attest a different, composited or resampled image.
    candidate_ids = [str(source[key]).strip() for source in sources
                     for key in ("candidate_sha256", "candidate_digest", "candidate_hash")
                     if source.get(key) is not None]
    crop_ids = [str(source[key]).strip() for source in sources for key in ("zoom_digest", "delivery_zoom_digest")
                if source.get(key) is not None]
    candidate_only = candidate != delivery and (candidate in hashes or (not hashes and candidate in candidate_ids)
                                                or (raw_zoom != final_zoom and raw_zoom in crop_ids))
    if candidate_only:
        warnings.append("CANDIDATE_ONLY_REVIEW: Read the delivered PNG and its final crops.")
    if (candidate_only or any(h != delivery for h in hashes) or any(h != candidate for h in candidate_ids)
            or any(h != final_zoom for h in crop_ids)):
        warnings.append("STALE_READBACK: Image or crop hash differs. Discarded the stale observations.")
        return None, warnings
    if _one(obj, ("edition", "target_language"), proof["edition"]) != proof["edition"]:
        warnings.append("READBACK_EDITION: Ignored observations in a different edition.")
        return None, warnings

    marks = spec["marks"]
    tags = [mark["tag"] for mark in marks]
    actions, aliases = {}, defaultdict(list)
    for mark in marks:
        tag = mark["tag"]
        entry = proof["breaks"][tag]
        actions[tag] = entry.get("action", m.mark_action(mark) if entry["lines"] else "delete")
        aliases[mark["was"]].append(tag)
    found, faults = {}, {}
    raw_canvas = _review_method(obj.get("canvas_review", ""))
    explicit_non_visual = obj.get("visual_verified") is False or raw_canvas in ("text_only", "none", "unverified")
    canvas = raw_canvas if raw_canvas in ("vlm", "human", "ocr") else ("" if not explicit_non_visual else "observations")
    for index, row in enumerate(rows):
        tag = _one(row, ("tag", "id", "label_id", "key"))
        if tag is None:
            old = _one(row, ("original", "was", "source", "label"))
            if old is not None:
                matches = aliases.get(str(old), [])
                tag = old if old in tags else matches[0] if len(matches) == 1 else None
            elif len(rows) == len(tags):
                tag = tags[index]
        if not isinstance(tag, str) or tag not in tags:
            warnings.append("UNMAPPED_READBACK: Check the tag or panel for row " + str(index+1))
            continue
        if tag in found:
            faults[tag] = "DUPLICATE_READBACK"
            continue
        raw_via = _review_method(_one(row, ("via", "method"), obj.get("via", canvas)))
        if raw_via in ("vlm", "human", "ocr"):
            via = raw_via
        elif not raw_via and not explicit_non_visual and row.get("actual_text_source") not in ("validated_plan", "semantic_plan", "unobserved"):
            via = "vlm"
        else:
            via = "unspecified"
        item = {"tag":tag, "action":actions[tag], "via":via}
        if "action" in row and row["action"] != actions[tag]:
            faults[tag] = "READBACK_ACTION_MISMATCH"
        seen = _one(row, ("observed_text", "observed", "blind_readback", "readback", "transcription",
                          "transcribed", "actual_text", "actual", "text", "reading"))
        if isinstance(seen, list) and all(isinstance(s, str) for s in seen):
            seen = "\n".join(seen)
        if isinstance(seen, str):
            item["observed_text"] = seen
        erased = _one(row, ("erased", "deleted", "removed"))
        status_token = str(row.get("status", "")).strip().lower()
        if type(erased) is bool:
            item["erased"] = erased
        elif status_token in ("erased", "deleted", "removed"):
            item["erased"] = True
        if row.get("actual_text_source") in ("validated_plan", "semantic_plan", "unobserved") or via == "unspecified":
            item.pop("observed_text", None)
            item.pop("erased", None)
            faults[tag] = "MISSING_READBACK"
        if (row.get("verified") is False or row.get("ok") is False or row.get("match") is False
                or status_token in ("review", "failed", "mismatch")):
            faults[tag] = "REVIEWER_FLAGGED"
        found[tag] = item
    if not found:
        warnings.append("MISSING_READBACK: No usable label observations.")
        return None, warnings
    if explicit_non_visual:
        canvas = "observations"
    elif canvas not in ("vlm", "human", "ocr"):
        vias = {item["via"] for item in found.values()}
        canvas = "human" if vias == {"human"} else "ocr" if vias == {"ocr"} else "vlm" if vias <= {"vlm", "human"} else "observations"
    record = dict(digest=delivery, zoom_digest=final_zoom, edition=proof["edition"],
                  canvas_review=canvas, readings=list(found.values()), warnings=warnings,
                  observation_review={"hash_supplied":bool(hashes or candidate_ids or crop_ids), "flags":faults})
    return (record, delivery, final_zoom), warnings


def issues(record, proof):
    """Recompute the per-label verdict on both first release and replay."""
    faults = dict(record["observation_review"]["flags"])
    seen = {item["tag"]:item for item in record["readings"]}
    for tag, entry in proof["breaks"].items():
        row = seen.get(tag, {})
        lines = entry["lines"]
        action = entry.get("action", row.get("action", "edit" if lines else "delete"))
        text = row.get("observed_text")
        via = row.get("via", "unspecified")
        residual = isinstance(text, str) and bool(text.strip())
        if action == "delete" and (row.get("erased") is False or residual):
            faults[tag] = "UNCONFIRMED_ERASURE"
        elif not row or via not in ("vlm", "human", "ocr"):
            faults.setdefault(tag, "MISSING_READBACK")
        elif action == "delete":
            if row.get("erased") is not True:
                faults.setdefault(tag, "MISSING_READBACK")
            elif via == "ocr":
                faults.setdefault(tag, "UNCONFIRMED_ERASURE")
        elif not isinstance(text, str):
            faults.setdefault(tag, "MISSING_READBACK")
        else:
            matched = (text == entry.get("was", "\n".join(lines)) if action == "retain" else
                       list(map(m.canonical, text.strip().splitlines())) == list(map(m.canonical, lines)))
            if row.get("erased") or not matched:
                faults.setdefault(tag, via.upper()+"_READBACK_DISCREPANCY")
    return faults
