import sys; sys.dont_write_bytecode = True
"""Normalize optional, work-side transcriptions without manufacturing observations."""
from collections import defaultdict

import measure as m


def _one(data, keys, default=None):
    return next((data[k] for k in keys if k in data), default)


def _rows(data):
    raw = _one(data, ("readings", "checks", "labels", "rows"), [])
    if isinstance(raw, dict):
        for tag, value in raw.items():
            yield dict(value, tag=tag) if isinstance(value, dict) else {"tag":tag, "observed_text":value}
    elif isinstance(raw, list):
        for value in raw:
            yield value if isinstance(value, dict) else {"observed_text":value}


def normalize(value, proof, spec, delivery, final_zoom, candidate, raw_zoom):
    """Accept optional identities, but never transfer a stale review to a different bitmap."""
    obj = {"rows":value} if isinstance(value, list) else value
    if not isinstance(obj, dict):
        raise ValueError("Expected a list or a review object")
    supplied = obj.get("warnings", [])
    warnings = [v for v in supplied if isinstance(v, str) and v.strip()] if isinstance(supplied, list) else []
    rows = list(_rows(obj))
    sources = [obj, *rows]
    hashes = [source[key] for source in sources for key in (
        "digest", "sha256", "figure_sha256", "image_sha256", "delivery_sha256",
        "delivery_digest", "figure_digest", "image_hash", "figure_hash")
        if source.get(key) is not None]
    reviewed = hashes[0] if hashes else delivery
    sheet = raw_zoom if reviewed == candidate else final_zoom
    stale = (reviewed not in (candidate, delivery) or any(h != reviewed for h in hashes)
             or any(source[k] != sheet for source in sources for k in ("zoom_digest", "delivery_zoom_digest")
                    if source.get(k) is not None))
    if stale:
        warnings.append("STALE_READBACK: Image or crop hash differs. Discarded the stale observations.")
        return None, warnings
    if _one(obj, ("edition", "target_language"), proof["edition"]) != proof["edition"]:
        warnings.append("READBACK_EDITION: Ignored observations in a different edition.")
        return None, warnings

    marks = spec["marks"]
    tags = [mark["tag"] for mark in marks]
    aliases = defaultdict(list)
    for mark in marks:
        aliases[mark["was"]].append(mark["tag"])
    found, faults = {}, {}
    raw_canvas = str(obj.get("canvas_review", "")).strip().lower()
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
        raw_via = str(_one(row, ("via", "method"), obj.get("via", canvas))).strip().lower()
        if raw_via in ("vlm", "human", "ocr"):
            via = raw_via
        elif not raw_via and not explicit_non_visual and row.get("actual_text_source") != "validated_plan":
            via = "vlm"
        else:
            via = "unspecified"
        item = {"tag":tag, "via":via}
        seen = _one(row, ("observed_text", "observed", "readback", "actual_text", "actual", "text", "reading"))
        if isinstance(seen, list) and all(isinstance(s, str) for s in seen):
            seen = "\n".join(seen)
        if isinstance(seen, str):
            item["observed_text"] = seen
        erased = _one(row, ("erased", "deleted", "removed"))
        if type(erased) is bool:
            item["erased"] = erased
        if row.get("actual_text_source") == "validated_plan" or row.get("via") == "text_only":
            item.pop("observed_text", None)
            faults[tag] = "PLAN_ONLY"
        if (row.get("verified") is False or row.get("ok") is False or row.get("match") is False
                or str(row.get("status", "")).lower() in ("review", "failed", "mismatch")):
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
                  observation_review={"hash_supplied":bool(hashes), "flags":faults})
    return (record, reviewed, sheet), warnings


def issues(record, proof):
    """Recompute the per-label verdict on both first release and replay."""
    faults = dict(record["observation_review"]["flags"])
    seen = {item["tag"]:item for item in record["readings"]}
    for tag, entry in proof["breaks"].items():
        row = seen.get(tag, {})
        lines = entry["lines"]
        text = row.get("observed_text")
        if not row or (lines and not isinstance(text, str)):
            faults.setdefault(tag, "MISSING_READBACK")
        elif not lines:
            if row.get("erased") is not True or text or row.get("via") == "ocr":
                faults.setdefault(tag, "UNCONFIRMED_ERASURE")
        elif row.get("erased") or list(map(m.canonical, text.splitlines())) != list(map(m.canonical, lines)):
            via = row.get("via", "unspecified")
            faults.setdefault(tag, via.upper()+"_READBACK_DISCREPANCY")
    return faults
