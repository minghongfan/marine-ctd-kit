import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, _contract
from workflow import filename, declared_path, restrict, read_case, save
try:
    from PIL import Image
except ImportError:
    Image = None
try:
    import yaml
except ImportError:
    yaml = None
import argparse
import csv
import hashlib
import json
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def demand(ok, reason):
    if not ok:
        raise ValueError(reason)


def distinct(pairs):
    obj = dict(pairs)
    demand(len(obj) == len(pairs), "Duplicate JSON key")
    return obj


def load(path):
    return json.loads(path.read_text(encoding=encoding_for(path)), object_pairs_hook=distinct,
                      parse_constant=lambda _: demand(False, "Nonfinite JSON number"))


def stamp(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def roots(parser):
    parser.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"), help="read-only case directory")
    parser.add_argument("-w", "--work", dest="w", type=Path, default=Path("/app/work"), help="working directory")
    parser.add_argument("-o", "--output", dest="o", type=Path, default=Path("/app/output"), help="delivery directory")
    args = parser.parse_args()
    paths = [p.resolve() for p in (args.i, args.w, args.o)]
    demand(len(set(paths)) == 3 and not any(a in b.parents for a in paths for b in paths),
           "Choose disjoint input, work and delivery directories")
    for path in (args.i, args.w, args.o):
        demand(not any(p.is_symlink() for p in (path, *path.parents)), "Linked case root")
    for path in (args.i, args.w, args.o):
        demand(not any(x.is_symlink() for x in path.rglob("*")), "Linked case file")
    args.i, args.w, args.o = paths
    args.w.mkdir(parents=True, exist_ok=True)
    return args


def checkpoint(args, reason):
    case = read_case(args.i)
    fields = _contract(case)
    demand(isinstance(fields, (dict, list)), "Expected contract keys")
    data = dict.fromkeys(fields)
    data.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=[reason])
    save(args.o / "result.json", data)
    return case


HAN = re.compile(r"[\u3007\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]")
NUMBER = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+−-]?\d+)?"
UNIT = (r"(?:°C|℃|K|wt%|%|LMH|bar|rpm|min(?:utes?)?|hours?|cycles?|days?|ppm|atm|"
        r"[kcmnμµuM]?(?:mol|Pa|Hz|A|V|W|L|M|m|g|s|F|h|Ω|J|eV))"
        r"(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)?")
MEASURE = re.compile(
    rf"(?<![a-zA-Z0-9])(?:(?:[nNpP]|R²)\s*[=<>≤≥]\s*|pH\s*=?\s*){NUMBER}(?!\d|\.\d)|"
    rf"(?:[<>≤≥]\s*)?{NUMBER}(?:\s*±\s*{NUMBER})?\s*{UNIT}(?:[ /·]+{UNIT})*(?![a-zA-Z])|"
    rf"{NUMBER}\s*±\s*{NUMBER}|[A-Za-zΑ-ω0-9]*[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+[A-Za-z0-9₀-₉]*|"
    rf"[Α-Ωα-ωϑϕϵ]+|"
    rf"(?<![a-zA-Z0-9.]){NUMBER}(?![a-zA-Z0-9]|\.\d)")


def canonical(value):
    # Limit folding to spacing, the Celsius spelling and listed punctuation.
    # Preserve the exact code points of scientific symbols during every readback.
    value = value.translate(str.maketrans({
        "℃": "°C", "\uff1a": ":", "\uff08": "(", "\uff09": ")", "\uff0c": ","}))
    return " ".join(value.split())


def span(value):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in value if not unicodedata.combining(c))


POWER = r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+"
QUANTITY = re.compile(rf"(?:[<>≤≥]\s*)?{NUMBER}(?:\s*±\s*{NUMBER})?"
                      rf"(?:\s*[×x]\s*10)?(?:{POWER})?\s*{UNIT}(?:[ /·]+{UNIT})*(?![a-zA-Z])")
STATISTIC = re.compile(rf"(?:[（(]\s*)?(?:[npNP]|R²)\s*[=<>≤≥]\s*{NUMBER}(?:\s*[)）])?")
SCIENTIFIC = re.compile(rf"{NUMBER}\s*×\s*10(?:{POWER}|\^[-−+]?\d+)")


def arrange(value, limit, glue, *, semantic=False):
    demand(type(limit) is int and limit > 0, "Invalid label width")
    fixed = [m.span() for pattern in (MEASURE, QUANTITY, STATISTIC, SCIENTIFIC) for m in pattern.finditer(value)]
    for phrase in glue:
        demand(isinstance(phrase, str) and phrase and phrase in value, "Missing protected phrase")
        fixed.extend(m.span() for m in re.finditer(re.escape(phrase), value))
    if span(value) <= limit:
        return [value]
    options = []
    for k in range(1, len(value)):
        pair = value[k-1:k+1]
        if not (pair[0].isspace() or HAN.search(pair)) or any(a < k < b for a, b in fixed):
            continue
        left, right = value[:k].rstrip(), value[k:].lstrip()
        if not left or not right or right[0] in ".,:;)]\uff0c\u3002\uff1b\uff09" or left[-1] in "([\uff08":
            continue
        cost = max(span(left), span(right))
        if cost <= limit:
            # Prefer a clause boundary near the middle, avoiding dangling connectors.
            penalty = 0
            if semantic:
                if re.search(r"\b(?:in|of|with|from|and|for|the|a|at|to|on|by|or|under)$", left, re.I):
                    penalty += 9
                if left[-1] in ",:;，。；：、" or re.match(
                        r"(?:and|for|from|with|under|via|toward|at|in|of)\b|以及|面向|基于|用于|与|及", right, re.I):
                    penalty -= 4
            options.append((cost + penalty, abs(span(left) - span(right)), [left, right]))
    demand(options, "Two intact lines do not fit. Widen the label or adjust the font within policy")
    return min(options)[2]


def occurrences(phrase, text):
    # A short acronym must not match inside another Latin word.
    left = r"(?<![A-Za-z0-9])" if re.match("[A-Za-z0-9]", phrase) else ""
    right = r"(?![A-Za-z0-9])" if re.search("[A-Za-z0-9]$", phrase) else ""
    return list(re.finditer(left + re.escape(phrase) + right, text))


def formula_atoms(text):
    """Compare equivalent source spellings only. Never alter the printed or read-back text."""
    text = text.replace("<=", "≤").replace(">=", "≥").replace("+/-", "±")
    text = re.sub(r"(?<![A-Za-z])u(?=m\b)", "μ", text.replace("µ", "μ"))
    digits = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
    text = re.sub(r"(?<=[A-Za-z0-9])\^\{?([+−-]?\d+)\}?|(?<=10)([−-]\d+)",
                  lambda m: (m[1] or m[2]).translate(digits), text)
    text = re.sub(r"\b(mol|cm|m|L|s|g|h|K|A|V)([-−]\d+)\b",
                  lambda m: m[1] + m[2].translate(digits), text)
    text = re.sub(r"(?<=\d)\s*(?:degrees?\s*|deg\s*|º)?C\b", " °C", text)
    text = re.sub(r"(?<=[A-Z])_\{?(\d+)\}?", r"\1", text)
    return re.sub(r"-(?=\d)", "−", text)


def stacked_lines(mark, terms, order):
    """Use the complete English label as an anchor. Keep quantities on their own language line."""
    text, source = mark["print"], mark["was"]
    if not HAN.search(text) or not re.search("[A-Za-z]", text):
        return None
    pair = None
    # Also accept explicit lines when the source and approved English wording differ.
    if isinstance(mark.get("languages"), dict):
        pair = mark["languages"]
        demand(all(isinstance(pair.get(k), str) and pair[k].strip() and len(pair[k].splitlines()) == 1
                   for k in ("en", "zh")), "Supply both language lines")
        demand(text in (pair["zh"]+" "+pair["en"], pair["en"]+" "+pair["zh"]),
               "Language lines disagree with the approved text")
    else:
        anchors = [source]
        if source in (terms or {}):
            anchors.append(terms[source])
        for anchor in anchors:
            if text.startswith(anchor+" "):
                other = text[len(anchor):].strip()
            elif text.endswith(" "+anchor):
                other = text[:-len(anchor)].strip()
            else:
                continue
            if bool(HAN.search(other)) != bool(HAN.search(anchor)):
                pair = {"zh":anchor, "en":other} if HAN.search(anchor) else {"zh":other, "en":anchor}
                break
    if not pair:
        return None
    lines = [pair[lang] for lang in order]
    demand(max(map(span, lines)) <= mark.get("limit", span(text)), "Bilingual lines exceed the available width")
    return lines


def mark_action(mark):
    if "print" in mark and mark["print"] is None:
        return "delete"
    if mark.get("action") == "retain" or ("was" in mark and mark["was"] == mark.get("print")):
        return "retain"
    return "edit"


def lettering(mark, edition, terms=None, order=None):
    old = mark["was"]
    demand(isinstance(old, str) and old.strip(), "Missing source lettering")
    if mark.get("action") == "retain":
        demand(mark.get("print", old) == old, "A retained label must match its source verbatim")
        return {"lines": [old], "width_ratio": 1}
    new = mark["print"]
    override = mark.get("override_protected", False)
    demand(type(override) is bool, "Use a boolean override_protected")
    demand(not override or mark.get("box") is not None or mark.get("panel") is not None,
           "Anchor a protected-term override by panel or box")
    preserved = getattr(terms, "protected_terms", ())
    changed = [p for p in preserved if len(occurrences(p, old)) > len(occurrences(p, new or ""))]
    demand(not changed or override, "Retain protected term exactly: " + ", ".join(changed))
    scope = {"scoped_overrides": changed} if changed else {}
    if new is None:
        return {"lines": [], "width_ratio": 0, **scope}
    demand(isinstance(new, str) and new.strip() and len(new.splitlines()) == 1 and new == new.strip(),
           "Supply one unwrapped string or null")
    if edition == "en":
        demand(not HAN.search(new), "Chinese text in an English figure")
    if edition == "preserve":
        demand(bool(HAN.search(old)) == bool(HAN.search(new)), "Unrequested language change")
    if edition in ("zh", "bilingual"):
        words = r"(?<![a-zA-Z])[A-Za-z][a-z]{2,}(?![a-zA-Z])"
        def prose(text):
            for phrase in sorted(preserved, key=len, reverse=True):
                for match in reversed(occurrences(phrase, text)):
                    text = text[:match.start()] + " " + text[match.end():]
            return re.search(words, MEASURE.sub("", text))
        if prose(new) or HAN.search(old) or prose(old):
            demand(HAN.search(new), "Missing Chinese wording")
            if edition == "bilingual":
                demand(re.search(r"[A-Za-z]", new), "Missing English wording")
            else:
                demand(not prose(new), "Unexpected English wording in a Chinese figure")

    def atoms(text):
        text = canonical(text)
        if mark.get("mode") in ("formula", "formula_fix"):
            text = formula_atoms(text)
        return Counter(re.sub(r"\s+", "", token.group()) for token in MEASURE.finditer(text))
    demand(not (atoms(old) - atoms(new)), "A condition, unit or scripted formula changed")
    # ASCII subscripts can be corrected during planning. Review still requires the exact printed script.
    digits = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
    def formulas(text):
        return Counter(re.findall(r"(?<![A-Za-z])(?:[A-Z][a-z]?\d*)+\d+(?:[A-Z][a-z]?\d*)*(?![A-Za-z])",
                                  text.translate(digits)))
    demand(not (formulas(old) - formulas(new)), "A molecular formula was dropped or changed")
    protected = mark.get("qualifiers", [])
    demand(isinstance(protected, (dict, list)), "Supply a list or translated qualifier mapping")
    translations = dict(terms or {})
    if isinstance(protected, dict):
        translations.update(protected)
    for q in protected:
        demand(isinstance(q, str) and q and q in old, "Unknown source qualifier")
        target = translations.get(q, q) if edition in ("zh", "bilingual") else q
        covered = isinstance(target, str) and target and target in new
        if edition in ("zh", "bilingual") and q not in translations:
            covered = covered or any(q in phrase and phrase in old and translated in new
                                     for phrase, translated in translations.items())
        demand(covered, "Dropped qualifier")
    if edition in ("en", "preserve"):
        words = (r"\b(?:only|at least|at most|up to|below|above|under|over|dry|wet|initial|final|apparent|"
                 r"maximum|minimum|average|steady[- ]state|normalized|excluding|including|before|after|without|with)\b")
        demand(not (Counter(re.findall(words, old.lower())) - Counter(re.findall(words, new.lower()))),
               "Dropped condition or qualifier")
    before = old
    if mark.get("mode") in ("formula", "formula_fix"):
        before = old.replace("<=", "≤").replace(">=", "≥").replace("+/-", "±")
    for sign in ("±", "≤", "≥", "<", ">"):
        demand(before.count(sign) <= new.count(sign), "Dropped comparison or uncertainty sign")
    glue = mark.get("glue", [])
    demand(isinstance(glue, list), "Expected a list of indivisible phrases")
    limit = mark.get("limit", span(new))
    explicit_role = "role" in mark
    title = mark.get("mode") in ("layout", "long_title_and_delete") and mark.get("role", "title") == "title"
    if title and (explicit_role or span(new) >= 16):
        limit = min(limit, span(new)-1)
    glue = [*glue, *(p for p in preserved if p in new)]
    lines = stacked_lines(mark, terms, order or ["zh", "en"]) if edition == "bilingual" else None
    if lines:
        demand(all(any(phrase in line for line in lines) for phrase in glue), "Split protected phrase")
    if lines is None:
        try:
            lines = arrange(new, limit, glue, semantic=title)
        except ValueError:
            if title and not explicit_role and "limit" not in mark:
                lines = [new]
            else:
                raise
    return {"lines": lines, **scope,
            "width_ratio": round(span(new) / max(1, span(old)), 4)}


def term_files(folder):
    return sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                  and p.name.lower() in ("terms.json", "terms.csv"))


class Terms(dict):
    def __init__(self):
        super().__init__()
        self.absent = set()
        self.confirmed = set()
        self.protected_terms = []


SECTIONS = {"confirmed_translations", "translations", "mapping", "glossary_map", "terms", "entries",
            "glossary", "labels"}
PROTECT = {"keep_as_english", "preserve_english", "do_not_translate", "protected_terms"}
SOURCE_KEYS = ("from", "source", "original", "en", "english", "term", "was", "source_text", "label", "text",
               "source_en", "term_en", "label_en", "english_term", "original_text", "src")
TARGET_KEYS = ("to", "target", "replacement", "zh", "chinese", "translation", "print", "target_text", "zh_cn",
               "target_zh", "term_zh", "label_zh", "chinese_term", "translated_text", "dst")
YES = {"true", "yes", "1", "y"}
NO = {"false", "no", "0", "n", ""}


def field_name(key):
    return str(key).strip().lower().replace("-", "_").replace(" ", "_")


def row_text(row, keys):
    return next((row[k].strip() for k in keys if isinstance(row.get(k), str) and row[k].strip()), "")


def protect_terms(terms, data):
    if isinstance(data, dict):
        phrase = row_text({field_name(k): v for k, v in data.items()}, (*SOURCE_KEYS, "name"))
        if phrase:
            protect_terms(terms, phrase)
        else:
            for key, value in data.items():
                if isinstance(value, list) or field_name(key) in SECTIONS | PROTECT:
                    protect_terms(terms, value)
                elif value is not False:
                    protect_terms(terms, key)
    elif isinstance(data, list):
        for item in data:
            protect_terms(terms, item)
    elif isinstance(data, str) and data.strip() and data.strip() not in terms.protected_terms:
        terms.protected_terms.append(data.strip())


def parse_terms(terms, data, confirmed=False):
    """Accept nested groups, source-to-target dictionaries and named row records."""
    if isinstance(data, list):
        for item in data:
            if isinstance(item, list) and len(item) == 2 and all(isinstance(v, str) for v in item):
                item = {"from": item[0], "to": item[1]}
            if isinstance(item, (dict, list)):
                parse_terms(terms, item, confirmed)
        return
    demand(isinstance(data, dict), "Use a glossary mapping or term rows")
    row = {field_name(k): v for k, v in data.items() if k is not None}
    if isinstance(row.get("not_in_figure"), list):
        terms.absent.update(word.strip() for word in row["not_in_figure"] if isinstance(word, str) and word.strip())
    section = field_name(row_text(row, ("section", "kind", "type", "category", "action")))
    confirmed = confirmed or section == "confirmed_translations"
    source = row_text(row, SOURCE_KEYS)
    if section in PROTECT:
        protect_terms(terms, source or row_text(row, ("value", "name", *TARGET_KEYS)))
        return
    protected_row = False
    for key, value in row.items():
        if key not in PROTECT:
            continue
        if str(value).strip().lower() in YES and source:
            protect_terms(terms, source)
            protected_row = True
        elif str(value).strip().lower() not in NO:
            protect_terms(terms, value)
    if source and (row_text(row, TARGET_KEYS) or "not_in_figure" in row or protected_row):
        if not protected_row:
            add_term(terms, row, confirmed)
        for key in SECTIONS.intersection(row):
            if isinstance(row[key], (dict, list)):
                parse_terms(terms, row[key], confirmed or key == "confirmed_translations")
        return
    grouped = any(k in SECTIONS for k in row)
    for key, value in data.items():
        name = field_name(key)
        if name in PROTECT or name == "not_in_figure":
            continue
        if name in SECTIONS and isinstance(value, (list, dict)):
            parse_terms(terms, value, confirmed or name == "confirmed_translations")
        elif isinstance(value, dict):
            item = {field_name(k): v for k, v in value.items()}
            if not row_text(item, SOURCE_KEYS) and (row_text(item, TARGET_KEYS) or "not_in_figure" in item
                    or any(str(item.get(k)).lower() in YES for k in PROTECT)):
                item["from"] = key
            parse_terms(terms, item if "from" in item else value, confirmed)
        elif isinstance(value, list):
            if any(isinstance(v, (list, dict)) for v in value):
                parse_terms(terms, value, confirmed)
        elif not grouped and isinstance(value, str) and name not in (
                "version", "notes", "description", "language", "section", "category", "type", "kind", "action"):
            add_term(terms, {"from": key, "to": value}, confirmed)


def csv_terms(terms, path):
    with path.open(encoding=encoding_for(path), newline="") as f:
        for record in csv.DictReader(f, strict=True):
            row = {field_name(k): v.strip() for k, v in record.items() if k and v and v.strip()}
            if not row:
                continue
            for key in (SECTIONS | PROTECT).intersection(row):
                value = row[key]
                if value.startswith(("[", "{")):
                    row[key] = json.loads(value, object_pairs_hook=distinct)
                elif key in PROTECT and value.lower() not in YES | NO:
                    row[key] = [p.strip() for p in re.split(r"[;,|，；]", value) if p.strip()]
            if row_text(row, SOURCE_KEYS) and not row_text(row, TARGET_KEYS):
                for key in SECTIONS:
                    if isinstance(row.get(key), str) and row[key].lower() not in YES | NO:
                        row["section"], row["to"] = key, row[key]
                        break
            parse_terms(terms, row, str(row.get("confirmed_translations", "")).lower() in YES)


def glossary(folder, *policies):
    terms = Terms()
    for path in term_files(folder):
        if path.suffix.lower() == ".csv":
            csv_terms(terms, path)
        else:
            parse_terms(terms, load(path))
    for doc in policies:
        if isinstance(doc, dict):
            for key, value in doc.items():
                if field_name(key) in PROTECT:
                    protect_terms(terms, value)
    # A preserve instruction wins over a competing translation of the same key.
    for word in terms.protected_terms:
        terms.pop(word, None)
    return terms


def add_term(terms, item, confirmed=False):
    term = row_text(item, SOURCE_KEYS)
    target = row_text(item, TARGET_KEYS)
    absent = item.get("not_in_figure", False)
    if absent is True or (isinstance(absent, str) and absent.strip().lower() in ("true", "yes", "1")):
        demand(term, "Missing absent term name")
        terms.absent.add(term)
        return
    demand(term and target and terms.get(term, target) == target,
           "Missing or conflicting glossary term")
    terms[term] = target
    if confirmed:
        terms.confirmed.add(term)


def resource_documents(folder):
    """Read the platform and mounted case declarations once per distinct path."""
    seen = set()
    platform = Path("/app/environment/resources.yaml")
    # On Windows, a drive-relative /app path is not the Harbor mount.
    paths = [platform] if platform.is_absolute() else []
    for path in (*paths, folder/"environment/resources.yaml", folder/"resources.yaml"):
        if path.is_file() and path.resolve() not in seen and not any(p.is_symlink() for p in (path, *path.parents)):
            seen.add(path.resolve())
            yield path, path.read_text(encoding=encoding_for(path))


SECRET_KEY = re.compile(r"(?:^|[_-])(?:key|token|secret|password|passwd|credentials?|authorization|auth|bearer|"
                        r"api_?auth|private_?pem|api_?key|access_?token|client_?secret)(?:$|[_-])", re.I)
POINTER = re.compile(r"\$\{[A-Za-z_]\w*\}|[A-Z_][A-Z0-9_]*")
PUBLIC_KEYS = {"name", "id", "env", "model", "tool", "type", "capability", "endpoint", "base_url", "url"}


def public_value(key, value, sensitive):
    text = str(value).strip()
    if key.endswith(("_env", "_var", "_name")) or key in PUBLIC_KEYS or key in ("class", "capability_class"):
        sensitive = False
    if sensitive and not POINTER.fullmatch(text):
        return "[redacted]"
    # Keep the host and route of an endpoint, but not userinfo or signed parameters.
    text = re.sub(r"(https?://)[^/\s@]+@", r"\1[redacted]@", text, flags=re.I)
    text = re.sub(r"(?i)([?&](?:api[_-]?key|key|token|secret|signature|access_token)=)(?!\$\{)[^&\s]+",
                  r"\1[redacted]", text)
    text = re.sub(r"(?i)(\b(?:bearer|basic)\s+)(?!\$\{)[^\s,]{8,}", r"\1[redacted]", text)
    text = re.sub(r"(?i)(\b(?:api[_-]?key|token|password|secret)\s*[=:]\s*)(?!\$\{)[^\s,]{8,}",
                  lambda m: m[0] if POINTER.fullmatch(m[0][len(m[1]):]) else m[1]+"[redacted]", text)
    return re.sub(r"\b(?:sk-|ghp_|ghs_)[A-Za-z0-9_-]{8,}", "[redacted]", text)


def redacted_yaml(raw):
    """Render public resource declarations without expanding environment pointers."""
    seen = set()
    def lines(node, indent="", secret=False):
        if isinstance(node, (list, dict)):
            if id(node) in seen:
                return
            seen.add(id(node))
        if isinstance(node, dict):
            named = any(SECRET_KEY.search(str(v)) for k, v in node.items() if field_name(k) in ("name", "id", "env"))
            for key, value in node.items():
                name = field_name(key)
                hide = secret or bool(SECRET_KEY.search(name)) or (named and name in ("value", "default", "data"))
                prefix = f"{indent}{key}:"
                if isinstance(value, list) and all(not isinstance(v, (dict, list)) for v in value):
                    yield prefix + " [" + ", ".join(public_value(name, v, hide) for v in value) + "]"
                elif isinstance(value, (list, dict)):
                    yield prefix
                    yield from lines(value, indent+"  ", hide)
                else:
                    yield prefix + " " + public_value(name, value, hide)
        elif isinstance(node, list):
            for item in node:
                yield from lines(item, indent, secret)
        elif node is not None:
            yield indent + public_value("", node, secret)
    return "\n".join(lines(yaml_declarations(raw)))


def resource_names(folder):
    names = set()
    for _, raw in resource_documents(folder):
        text = redacted_yaml(raw)
        names.update(re.findall(r"(?m)^\s*[\w-]+_(?:env|var)\s*:\s*([A-Za-z_]\w*)\s*$", text))
        names.update(re.findall(r"(?m)^\s*(?:[\w-]*_name|name|api_key|token)\s*:\s*([A-Z][A-Z0-9_]*)\s*$", text))
        names.update(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", text))
    return sorted(names)


def title_cues(case):
    title = str(case.get("title", "")) if isinstance(case, dict) else ""
    translation = re.search(r"转中文|按确认词表|译(?:为|成)中文|translate .{0,45}(?:to|into) Chinese", title, re.I)
    if re.search(r"长标题|阈值删除|删除阈值|long title|remove (?:the )?threshold", title, re.I):
        scenario = "long_title_and_delete"
    elif translation:
        scenario = "glossary_translate"
    elif re.search(r"公式|上下标|formula|subscript|superscript", title, re.I):
        scenario = "formula_fix"
    else:
        scenario = "targeted_typo"
    return scenario, "zh" if translation else "preserve"


def languages(value):
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(code for v in value for code in languages(v)))
    if isinstance(value, dict):
        return languages([v for k, v in value.items() if field_name(k) in ("first", "second", "primary", "secondary")])
    text = field_name(value)
    aliases = {"en": ("en", "english", "eng", "英文", "英语"),
               "zh": ("zh", "cn", "chinese", "中文", "汉语", "简体中文", "zhcn", "zho"),
               "bilingual": ("bilingual", "dual", "双语", "中英双语", "英中双语"),
               "preserve": ("preserve", "source", "original", "unchanged", "保持原文")}
    if text in ("zh_first", "chinese_first", "先中后英", "中英", "中英双语", "中文在上", "中上英下"):
        return ["zh", "en"]
    if text in ("en_first", "english_first", "先英后中", "英中", "英中双语", "英文在上", "英上中下"):
        return ["en", "zh"]
    if text in ("zh_cn", "zh_hans", "simplified_chinese", "中文简体"):
        return ["zh"]
    codes = {name: code for code, names in aliases.items() for name in names}
    return list(dict.fromkeys(codes[v] for v in re.split("[^a-z\u3400-\u9fff]+", text) if v in codes))


def task_edition(task):
    """Only a positive language directive can switch an otherwise unspecified edition."""
    cues = {"en": r"(?:保留|保持|使用|改为|译为|译成)英[文语]|\b(?:keep|use|retain|translate (?:to|into)) English\b",
            "bilingual": r"(?:使用|改为|译成|制作)(?:中英|英中)?双语|\b(?:use|make|write) bilingual\b",
            "zh": r"(?:翻译成|译成|译为|改为|转为|转成|换成|标注为|使用)(?:简体)?中文|"
                  r"\b(?:use|write in|translate .{0,40}?(?:to|into)|convert .{1,40}?to) Chinese\b"}
    for sentence in re.split(r"[，。；,\n;]", task):
        if re.search(r"\b(?:not|never|avoid)\b|不要|禁止|不得|无需|不翻译|不转|勿|不必", sentence, re.I):
            continue
        for code, cue in cues.items():
            if re.search(cue, sentence, re.I):
                return code
    return None


def policy(case, scope, fonts, task, terms):
    locks, allowed, order, inferred_order = set(), [], [], []
    for doc in (scope, case, fonts):
        if not isinstance(doc, dict):
            continue
        for key in ("requested_language_mode", "language_mode", "output_language", "target_language", "edition"):
            codes = languages(doc.get(key))
            if {"en", "zh"}.issubset(codes):
                locks.add("bilingual")
                if not inferred_order:
                    inferred_order = [c for c in codes if c in ("en", "zh")]
            elif codes:
                locks.add(codes[0])
        values = languages(doc.get("allowed_languages"))
        if values:
            allowed = values if not allowed else [c for c in allowed if c in values]
            demand(allowed, "Conflicting allowed languages")
        for key in ("bilingual_order", "language_order"):
            seq = [c for c in languages(doc.get(key)) if c in ("en", "zh")]
            if seq:
                demand(not order or order == seq, "Conflicting bilingual line order")
                order = seq
    order = order or inferred_order
    demand(len(locks) <= 1, "Conflicting language locks")
    scenario, implied = title_cues(case)
    direct = next(iter(locks), None)
    if direct is None and len(allowed) == 1:
        direct = allowed[0]
    if direct is None and order:
        direct = "bilingual" if len(order) > 1 else order[0]
    edition = direct or task_edition(task) or implied
    confirmed_count = len(getattr(terms, "confirmed", ()))
    if confirmed_count >= 8 and edition == "preserve" and direct is None and any(HAN.search(v) for v in terms.values()):
        edition = "zh"
    if confirmed_count >= 8 or (edition in ("zh", "bilingual") and len(terms) >= 2):
        scenario = "glossary_translate"
    elif scenario == "targeted_typo":
        hinted, _ = title_cues({"title": task})
        if hinted in ("long_title_and_delete", "formula_fix"):
            scenario = hinted
    order_locked = edition == "bilingual" and len(order) == 2
    if edition == "bilingual" and len(order) != 2:
        order = ["zh", "en"]
    elif edition != "bilingual":
        order = []
    demand(not allowed or edition in allowed or edition == "preserve"
           or (edition == "bilingual" and {"en", "zh"}.issubset(allowed)), "Edition outside allowed_languages")
    return dict(edition=edition, scenario=scenario, locked=bool(direct) or edition != "preserve",
                allowed_languages=allowed, language_order=order, order_locked=order_locked, confirmed_count=confirmed_count,
                protected_terms=list(getattr(terms, "protected_terms", ())))


def yaml_declarations(raw):
    """Use safe YAML when available, with a small fallback reader for dictionaries and lists."""
    if yaml is not None:
        try:
            return yaml.safe_load(raw)
        except yaml.YAMLError:
            # A vendor-specific tag must not disclose the parser's raw source in the digest.
            pass
    try:
        return json.loads(raw)
    except ValueError:
        pass

    def scalar(value):
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            return [scalar(v) for v in value[1:-1].split(",")]
        if value.startswith("{") and value.endswith("}"):
            return {key.strip(" \"'"):scalar(v) for part in value[1:-1].split(",")
                    for key, sep, v in [part.partition(":")] if sep}
        return value.strip("\"'")

    # The fallback retains mapping context so that name/value credentials are redacted together.
    tokens = []
    for line in raw.splitlines():
        text = line.split("#", 1)[0].rstrip()
        if not text:
            continue
        depth = len(text)-len(text.lstrip())
        text = text.strip()
        if text.startswith("- "):
            tokens.append((depth, "-"))
            depth += 2
            text = text[2:].strip()
        tokens.append((depth, text))

    def read_group(pos, depth):
        sequence = tokens[pos][1] == "-"
        result = [] if sequence else {}
        while pos < len(tokens) and tokens[pos][0] == depth and (tokens[pos][1] == "-") == sequence:
            text = tokens[pos][1]
            pos += 1
            if sequence:
                key, value = None, ""
            elif re.match(r"^[^{}[\]]+?:(?:\s|$)", text):
                key, value = text.split(":", 1)
                key, value = key.strip(" \"'"), value.strip()
            else:
                return scalar(text), pos
            if value:
                # Skip block contents and multiline scalar continuations, including secrets.
                item = scalar(value)
                while pos < len(tokens) and tokens[pos][0] > depth:
                    pos += 1
            elif pos < len(tokens) and (tokens[pos][0] > depth or
                    (not sequence and tokens[pos] == (depth, "-"))):
                item, pos = read_group(pos, tokens[pos][0])
            else:
                item = ""
            if sequence:
                result.append(item)
            else:
                result[key] = item
        return result, pos
    return read_group(0, tokens[0][0])[0] if tokens else {}


def text_only_permission(folder, scope, case=None):
    """Only an explicit policy denial disables semantic and pixel review."""
    documents = [yaml_declarations(raw) for _, raw in resource_documents(folder)]
    documents.extend([scope, case])
    seen = set()
    while documents:
        current = documents.pop()
        if not isinstance(current, (list, dict)) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, list):
            documents.extend(current)
            continue
        for key, value in current.items():
            name = str(key).strip().lower().replace("-", "_")
            if name == "allow_text_only" and str(value).strip().lower() in (
                    "false", "no", "off", "0", "disabled", "forbidden", "deny"):
                return False
            if name not in ("output_contract", "description", "example", "examples", "prompt"):
                documents.append(value)
    return True


def font_rules(folder):
    """A missing policy imposes no extra constraints. Validate any supplied policy."""
    path = folder/"font_rules.json"
    if not path.exists():
        return {}
    rules = load(path)
    demand(isinstance(rules, dict), "Use an object in font_rules.json")
    return rules


def task_source(folder, case):
    """Resolve only work orders inside the case root. Missing instructions supply no language override."""
    standard = folder/"task.md"
    if standard.is_file():
        return standard
    for field in ("task_path", "task_file"):
        name = case.get(field) if isinstance(case, dict) else None
        if name is None:
            continue
        demand(isinstance(name, str) and name.strip(), "Supply a task filename")
        local = Path(name.removeprefix("/input/"))
        path = folder/local
        demand(not local.anchor and ".." not in local.parts and folder.resolve() in path.resolve().parents,
               "Keep the task file inside the input directory")
        if path.is_file():
            return path
    candidates = [p for p in folder.rglob("task.md") if p.is_file() and not p.is_symlink()]
    return candidates[0] if len(candidates) == 1 else None


def wide_banner(dims):
    return bool(dims and dims[0] >= 1.8 * dims[1])


def inventory(folder, case):
    names = ["case.json"]
    scope = {}
    if (folder/"capability_scope.json").is_file():
        names.append("capability_scope.json")
        scope = load(folder/"capability_scope.json")
    fonts = font_rules(folder)
    if (folder/"font_rules.json").is_file():
        names.append("font_rules.json")
    task_file = task_source(folder, case)
    task = ""
    if task_file is not None:
        names.append(task_file.relative_to(folder).as_posix())
        task = task_file.read_text(encoding=encoding_for(task_file))
    terms = glossary(folder, scope, case)
    names.extend(path.relative_to(folder).as_posix() for path in term_files(folder))
    if (folder/"environment/resources.yaml").is_file():
        names.append("environment/resources.yaml")
    if (folder/"resources.yaml").is_file():
        names.append("resources.yaml")
    names.extend(p.name for p in folder.iterdir() if p.suffix.lower() in (".svg", ".png", ".jpg", ".jpeg"))
    hints = resource_names(folder)
    summary = {**policy(case, scope, fonts, task, terms), "allow_text_only":text_only_permission(folder, scope, case),
               "inputs": {n: stamp(folder / n) for n in sorted(names)},
               "environment_names": sorted(set(hints)), "glossary_size": len(terms)}
    summary["font_rules_sha256"] = summary["inputs"].get("font_rules.json")
    summary["task_file"] = task_file.relative_to(folder).as_posix() if task_file else None
    for extensions, route in (((".png", ".jpg", ".jpeg"), "G"), ((".svg",), "V")):
        if sum(n.lower().endswith(extensions) for n in names) == 1 or any("original"+e in names for e in extensions):
            summary[route] = artwork(folder, route)[1]
    summary["wide_banner"] = wide_banner(summary.get("G", summary.get("V")))
    return summary, task, terms


def artwork(folder, route):
    extensions = (".svg",) if route == "V" else (".png", ".jpg", ".jpeg")
    options = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in extensions]
    options = [p for p in options if p.stem.lower() == "original"] or options
    demand(len(options) == 1, "Identify a single source figure")
    path = options[0]
    if route == "V":
        root = ET.parse(path).getroot()
        box = root.get("viewBox", "").split()
        dims = [float(root.get(key, box[j] if len(box) == 4 else "").removesuffix("px"))
                for key, j in (("width", 2), ("height", 3))]
        demand(all(v.is_integer() and v > 0 for v in dims), "Use whole SVG canvas dimensions")
        return path, [int(v) for v in dims]
    if Image is not None:
        with Image.open(path, formats=["PNG", "JPEG"]) as source:
            demand(source.width * source.height <= 50000000, "Use a canvas up to 50 megapixels")
            return path, list(source.size)
    with path.open("rb") as f:
        demand(f.read(16) == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "Invalid PNG header")
        return path, list(struct.unpack(">II", f.read(8)))


def vector(path, marks, rows, edition):
    namespace = "{http://www.w3.org/2000/svg}"
    ET.register_namespace("", namespace[1:-1])
    root = ET.parse(path).getroot()
    for mark in marks:
        found = [(p, e) for p in root.iter() for e in p if e.get("id") == mark["tag"]]
        demand(len(found) == 1, "SVG label must have a unique ID")
        parent, node = found[0]
        demand(node.tag == namespace + "text" and not len(node) and node.text == mark["was"],
               "Expected a matching plain SVG text element")
        lines = rows[mark["tag"]]["lines"]
        if not lines:
            parent.remove(node)
        elif len(lines) == 1:
            node.text = lines[0]
        else:
            node.text = None
            for j, line in enumerate(lines):
                ET.SubElement(node, namespace + "tspan", x=node.get("x", "0"),
                              dy="1.2em" if j else "0").text = line
    if edition == "en":
        for item in root.iter(namespace + "text"):
            demand(not HAN.search("".join(item.itertext())), "Unedited Chinese SVG label")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def prepare(args, scan, task, terms):
    path = args.w / "lettering.json"
    spec = load(path)
    edition = spec.get("edition", scan["edition"])
    if edition != scan["edition"]:
        # With no language declaration, an English-only spelling repair preserves English.
        same_script = edition == "en" and all(not HAN.search(str(mark.get("was", "")))
                                               for mark in spec.get("marks", []) if isinstance(mark, dict))
        demand(not scan["locked"] and same_script, "Edition conflicts with the source language or language policy")
    if isinstance(terms, Terms):
        for key in sorted(PROTECT):
            protect_terms(terms, spec.get(key, []))
    order = scan.get("language_order", [])
    if edition == "bilingual":
        requested = languages(spec.get("language_order", spec.get("bilingual_order")))
        if requested:
            demand(set(requested) == {"zh", "en"}, "Use one Chinese and one English line")
            if scan.get("order_locked"):
                demand(requested == order, "Bilingual order conflicts with the case")
            order = requested
    route, marks = spec.setdefault("route", "G" if "G" in scan else "V"), spec["marks"]
    demand(route in ("G", "V", "P") and isinstance(marks, list) and marks, "Invalid route or empty plan")
    absent = set(getattr(terms, "absent", ()))
    supplied_absent = spec.get("not_in_figure", [])
    demand(isinstance(supplied_absent, list) and all(isinstance(k, str) and k.strip() for k in supplied_absent),
           "List absent source terms by name")
    absent.update(supplied_absent)
    active = []
    for mark in marks:
        demand(isinstance(mark, dict) and type(mark.get("not_in_figure", False)) is bool,
               "Use a boolean not_in_figure on each mark")
        if mark.get("not_in_figure"):
            word = mark.get("was", mark.get("term", mark.get("from")))
            demand(isinstance(word, str) and word.strip() and "box" not in mark,
                   "Name the absent source term without a target box")
            absent.add(word)
        else:
            if mark.get("action") == "retain":
                mark.setdefault("print", mark["was"])
            demand("print" in mark, "Supply print or an explicit retain action")
            if isinstance(mark.get("print"), dict) and edition == "bilingual":
                pair = mark["print"]
                demand(all(isinstance(pair.get(k), str) and pair[k].strip() for k in order),
                       "Supply the zh and en strings for a bilingual label")
                mark = dict(mark, languages=pair, **{"print":" ".join(pair[k] for k in order)})
            if "box" not in mark and isinstance(mark.get("erase"), list) and len(mark["erase"]) == 4:
                mark["box"] = mark["erase"]
            mark["action"] = mark_action(mark)
            mark.pop("scoped_overrides", None)
            active.append(mark)
    marks = active
    spec = dict(spec, marks=marks, protected_terms=list(getattr(terms, "protected_terms", ())))
    demand(marks or route == "G", "Provide a visible edit for this route")
    source, dims = artwork(args.i, route)
    scenario = spec.get("scenario", scan.get("scenario", "targeted_typo"))
    if "scenario" not in spec and scenario == "targeted_typo":
        explicit = {SCENARIOS.get(mark.get("mode"), mark.get("mode")) for mark in marks if mark.get("mode")}
        if len(explicit) == 1:
            scenario = next(iter(explicit))
        elif edition in ("zh", "bilingual"):
            scenario = "glossary_translate"
    demand(scenario in SCENARIOS.values(), "Unknown raster scenario")
    rows, locations, overrides = {}, set(), {}
    for mark in marks:
        tag = mark["tag"]
        demand(isinstance(tag, str) and tag.strip() and tag not in rows, "Invalid or repeated tag")
        panel = mark.get("panel", mark.get("panel_anchor", mark.get("anchor")))
        if panel is not None:
            demand(isinstance(panel, (str,int)) and not isinstance(panel, bool) and str(panel).strip()
                   and len(str(panel).splitlines()) == 1, "Supply one panel identifier")
            mark["panel"] = str(panel).strip()
        current = mark
        if "mode" not in mark and (route == "G" or scenario in ("long_title_and_delete", "formula_fix")):
            current = dict(mark, mode=scenario)
        rows[tag] = dict(lettering(current, edition, terms, order), action=mark["action"])
        if "scoped_overrides" in rows[tag]:
            overrides[tag] = mark["scoped_overrides"] = rows[tag]["scoped_overrides"]
        if panel is not None:
            rows[tag]["panel"] = mark["panel"]
        if "box" in mark:
            x, y, w, h = mark["box"]
            demand(all(type(n) is int for n in (x, y, w, h)) and x >= 0 and y >= 0 and
                   w > 0 and h > 0 and x+w <= dims[0] and y+h <= dims[1], "Invalid review box for " + tag)
            rows[tag]["box"] = [x, y, w, h]
        location = (mark["was"], rows[tag].get("panel"), tuple(rows[tag].get("box", ())))
        demand(route != "G" or location not in locations, "Anchor repeated lettering by panel or box")
        locations.add(location)
    visible = {mark["was"] for mark in marks}
    demand(not absent.intersection(visible), "An absent term was also selected for editing")
    def has_region(mark):
        return ("box" in mark or "mask" in mark or "erase_mask" in mark
                or isinstance(mark.get("erase"), (str, dict)))
    edited_marks = [mark for mark in marks if mark["action"] != "retain"]
    demand(all(has_region(mark) for mark in edited_marks)
           or all("box" not in rows[mark["tag"]] for mark in edited_marks),
           "Specify a box for every edited mark or use full-canvas review")
    if edition in ("zh", "bilingual"):
        for word, translation in terms.items():
            if word in absent:
                demand(not any(occurrences(word, m["was"]) for m in marks), "Absent term appears in a visible label")
                continue
            if word in spec["protected_terms"]:
                continue
            matches = [m for m in marks if occurrences(word, m["was"])]
            hits = [m["print"] for m in matches if m["action"] == "edit"]
            if matches and all(m["action"] == "retain" for m in matches):
                continue
            demand(word and isinstance(translation, str) and translation.strip() and hits and
                   all(s and translation in s and (occurrences(word, s) if edition == "bilingual" else
                       word == translation or not occurrences(word, s.replace(translation, ""))) for s in hits),
                   "Glossary coverage or language mismatch: " + word)
    proof = dict(scan, edition=edition, route=route, scenario=scenario, sheet=stamp(path), canvas=dims,
                 art=source.name, breaks=rows, not_in_figure=sorted(absent), protected_terms=spec["protected_terms"],
                 language_order=order, scoped_overrides=overrides, wide_banner=wide_banner(dims))
    if "allow_text_only" in spec:
        demand(type(spec["allow_text_only"]) is bool, "Use a boolean allow_text_only policy")
        proof["allow_text_only"] = proof["allow_text_only"] and spec["allow_text_only"]
    svg = None
    if route == "V":
        svg = vector(source, marks, rows, edition)
    if route == "P":
        demand(spec["repair"] in rows and spec["hand_picked"] is True, "Review one defect manually")
        proof["prior"] = stamp(args.w / "before.png")
    return proof, spec, svg


SCENARIOS = {"typo": "targeted_typo", "translation": "glossary_translate",
             "formula": "formula_fix", "layout": "long_title_and_delete"}


def occurrence_anchor(item):
    parts = []
    if "panel" in item:
        parts.append("panel " + str(item["panel"]))
    if "box" in item:
        parts.append("box " + json.dumps(item["box"]))
    return f"[{item['tag']}]" + (" at " + ", ".join(parts) if parts else "")


def edit_request(proof, spec):
    edition = proof["edition"]
    language = {"en":"English only", "zh":"Chinese following the keep_as_english rules", "preserve":"the existing language",
                "bilingual":"both approved languages"}[edition]
    modes = {
        "targeted_typo": f"Use {language}. Correct only this spelling. Keep all qualifying words and case.",
        "glossary_translate": f"Apply the numbered glossary checklist in {language}. Keep units and all conditions.",
        "formula_fix": "Keep the full wide banner and existing aspect. Preserve baselines, symbol order and subscript depth.",
        "long_title_and_delete": "Balance the specified two lines, with intact units. Erase named deletions cleanly "
                                 "to the existing background with zero ghost strokes, halo or changes to curves."
    }
    names = {"μ":"Greek small mu", "µ":"micro sign", "α":"Greek small alpha", "×":"multiplication sign",
             "±":"plus or minus", "≤":"less than or equal", "≥":"greater than or equal",
             "−":"minus sign", "°":"degree sign", "′":"prime"}
    items, checklist = [], []
    for mark in spec["marks"]:
        if mark_action(mark) == "retain" or mark.get("not_in_figure"):
            continue
        row = proof["breaks"][mark["tag"]]
        default = ("layout" if len(row["lines"]) != 1 else
                   "translation" if edition in ("zh", "bilingual") else
                   "formula" if MEASURE.search(mark["print"]) else "typo")
        mode = mark.get("mode", spec.get("scenario", proof.get("scenario", default)))
        mode = SCENARIOS.get(mode, mode)
        demand(mode in modes, "Unknown edit mode")
        item = dict(tag=mark["tag"], original=mark["was"], mode=mode, rule=modes[mode], **row)
        item.setdefault("action", mark_action(mark))
        target = "\n".join(row["lines"]) or "[erase completely]"
        if not row["lines"]:
            item["rule"] = ("Erase only this text and any orphaned delimiters or dangling leader marks belonging solely "
                            "to it. Restore the surrounding background, gridlines and gradients cleanly. "
                            "Leave no ghost ink, empty white rectangle, halo or new symbol.")
        elif len(row["lines"]) == 2 and edition == "bilingual":
            item["rule"] = "Stack these exact language lines in the given order. Align their centers and baselines."
        elif len(row["lines"]) == 2:
            item["rule"] = ("Use exactly the two lines below. Keep each number and unit together and every "
                            "chemical formula, sample count and statistical comparison intact. "
                            "Balance margins within the title area.")
        elif mode == "long_title_and_delete":
            item["rule"] = "Keep this short label on one line."
        if mode == "formula_fix":
            item["symbols"] = [f"{n}. {c} = {names.get(c, unicodedata.name(c, 'literal').lower())}"
                               for n, c in enumerate(target, 1) if not c.isspace()]
        anchor = f"Panel {row['panel']} only. " if "panel" in row else ""
        item["rule"] += (f" Modify ONLY the specified occurrence {occurrence_anchor(item)}. "
                         f"Leave every other occurrence of “{mark['was']}” pixel-identical "
                         "except those separately listed.")
        target = "\n   " + target.replace("\n", "\n   ") if len(row["lines"]) == 2 else target
        checklist.append(f"{len(items)+1}. {anchor}{mark['was']} -> {target}")
        items.append(item)
    width, height = proof["canvas"]
    order = proof.get("language_order", [])
    instructions = (f"Perform a full-canvas native edit of the supplied image. Edition locked to {edition}. Use "
                    f"{language}. Keep the exact {width} × {height} px canvas and aspect ratio. No crop, padding, "
                    "stretching or redesign. Match the original font, weight, size, baseline, color and antialiasing. "
                    "Preserve rotated/vertical axis text orientation, scale bars, leader lines, ticks, curves, arrows, "
                    "colors, boxes and spacing, and freeze all unlisted text and qualifiers. Copy every target "
                    "literally, including Unicode subscripts, superscripts and signs. Do not print instructions. "
                    "Return only the complete edited PNG.")
    if wide_banner(proof["canvas"]):
        instructions += " Lock the wide banner aspect ratio, including both outer margins and every end label."
    if edition == "bilingual" and order:
        instructions += " Language order " + " then ".join(order) + "."
    protected = proof.get("protected_terms", spec.get("protected_terms", []))
    absent = set(proof.get("not_in_figure", ()))
    return dict(source=proof["art"], edition=edition, canvas=proof["canvas"], full_canvas=True,
                protected_terms=[p for p in protected if p not in absent], language_order=order,
                source_sha256=proof["inputs"][proof["art"]], plan_sha256=proof["sheet"],
                instructions=instructions, checklist=checklist, replacements=items)


def prompt_text(request):
    protected = json.dumps(request.get("protected_terms", []), ensure_ascii=False)
    exceptions = [occurrence_anchor(item) + " for " + ", ".join(item["scoped_overrides"])
                  for item in request["replacements"] if item.get("scoped_overrides")]
    qualifier = " (except explicitly targeted " + " and ".join(exceptions) + ")" if exceptions else ""
    lines = [request["instructions"], "", "keep_as_english" + qualifier + " = " + protected,
             "Outside any named exceptions, retain each listed term exactly, including case and punctuation.", ""]
    for task, item in zip(request["checklist"], request["replacements"]):
        lines.extend((task, item["rule"]))
        if "box" in item:
            lines.append("Source pixels [left, top, width, height] " + json.dumps(item["box"]))
        if "symbols" in item:
            lines.append("Symbol order " + " | ".join(item["symbols"]))
        lines.append("")
    return ("\n".join(lines)+"\n").encode()


def freeze(args, case):
    scan = inventory(args.i, case)
    save(args.w/"inventory.json", scan[0])
    proof, spec, svg = prepare(args, *scan)
    if svg is not None:
        save(args.w/"edited.svg", svg)
    if proof["route"] == "G":
        request = edit_request(proof, spec)
        save(args.w/"edit_request.json", request)
        for name in ("edit_prompt.md", "edit_prompt.txt"):
            save(args.w/name, prompt_text(request))
    save(args.w/"proof.json", proof)
    return proof, spec


def draft_marks(case, scope, terms, settings, task):
    """Suggest only supplied substitutions. Presence in a figure is a separate visual decision."""
    marks = []
    absent = set(getattr(terms, "absent", ()))
    for doc in (case, scope):
        if not isinstance(doc, dict):
            continue
        for key in ("marks", "corrections", "edits", "replacements", "label_edits"):
            rows = doc.get(key, [])
            if isinstance(rows, dict):
                rows = [{"was": k, "print": v} for k, v in rows.items()]
            if not isinstance(rows, list):
                continue
            for item in rows:
                if not isinstance(item, dict):
                    continue
                source = row_text(item, (*SOURCE_KEYS, "old", "before"))
                if source and item.get("not_in_figure") is True:
                    absent.add(source)
                    continue
                default = source if item.get("action") == "retain" else ""
                target = next((item[k] for k in (*TARGET_KEYS, "new", "after") if k in item), default)
                if source and (target is None or (isinstance(target, str) and target.strip())):
                    mark = {k: v for k, v in item.items() if k in (
                        "tag", "panel", "panel_anchor", "anchor", "box", "erase", "role", "mode",
                        "glue", "limit", "qualifiers", "action", "override_protected")}
                    mark.update(was=source, **{"print": target})
                    marks.append(mark)
        if marks:
            break
    if not marks:
        for old, new in re.findall(r'[\x60"“「]([^\x60"”」\n]+)[\x60"”」]\s*(?:->|→|改为|修改为|改成|替换为)\s*'
                                   r'[\x60"“「]([^\x60"”」\n]+)[\x60"”」]', task):
            marks.append({"was": old, "print": new})
    if settings["edition"] in ("zh", "bilingual"):
        for source, target in terms.items():
            if source in absent or any(occurrences(source, row["was"]) for row in marks):
                continue
            if settings["edition"] == "bilingual":
                pair = {"zh": target, "en": source}
                target = " ".join(pair[lang] for lang in settings["language_order"])
            marks.append({"was": source, "print": target})
    marks = [mark for mark in marks if mark["was"] not in absent]
    for index, mark in enumerate(marks, 1):
        mark.setdefault("tag", f"label-{index:03}")
        mark["action"] = mark_action(mark)
    marks.extend({"was":word, "not_in_figure":True} for word in sorted(absent))
    return marks


def svg_suggestions(path, marks):
    """Anchor exact editable occurrences. Unmatched words still require visual inspection."""
    root = ET.parse(path).getroot()
    nodes = list(root.iter("{http://www.w3.org/2000/svg}text"))
    suggestions = []
    for mark in marks:
        matches = [n.get("id") for n in nodes if not len(n) and n.text == mark["was"] and n.get("id")]
        if matches and not mark.get("not_in_figure"):
            suggestions.extend(dict(mark, tag=key) for key in matches)
        else:
            suggestions.append(mark)
    return suggestions


def inspect_case(args):
    """Inventory available case material without creating or rewriting a delivery."""
    warnings = []
    def optional(name, reader):
        try:
            return reader()
        except (ValueError, KeyError, TypeError, AttributeError, OSError, csv.Error, ET.ParseError, struct.error) as exc:
            warnings.append(f"{name} - {exc}")
            return {}
    case = optional("case", lambda: read_case(args.i))
    scope_file = args.i/"capability_scope.json"
    scope = optional("scope", lambda: load(scope_file)) if scope_file.is_file() else {}
    fonts = optional("font rules", lambda: font_rules(args.i))
    task_file = optional("task", lambda: task_source(args.i, case))
    terms = optional("glossary", lambda: glossary(args.i, scope, case))
    resources = optional("resource declarations", lambda: resource_names(args.i))
    task = optional("task text", lambda: task_file.read_text(encoding=encoding_for(task_file))) if task_file else ""
    task = task or ""
    settings = optional("language", lambda: policy(case, scope, fonts, task, terms))
    if not settings:
        settings = policy({}, {}, {}, "", terms)
    edition, scenario = settings["edition"], settings["scenario"]
    permission = optional("visual review", lambda:text_only_permission(args.i, scope, case)) is True
    extensions = {p.suffix.lower() for p in args.i.glob("*") if p.is_file()}
    route = "V" if ".svg" in extensions and not extensions.intersection({".png", ".jpg", ".jpeg"}) else "G"
    material = optional("figure", lambda: artwork(args.i, route))
    source, dims = (material[0].name, material[1]) if material else ("unresolved", [])
    inputs = {p.relative_to(args.i).as_posix(): stamp(p) for p in sorted(args.i.rglob("*")) if p.is_file()}
    details = dict(settings, source=source, canvas=dims, wide_banner=wide_banner(dims),
                   inputs=inputs, environment_names=resources,
                   font_rules_sha256=inputs.get("font_rules.json"),
                   task_file=task_file.relative_to(args.i).as_posix() if task_file else None,
                   allow_text_only=permission, glossary_size=len(terms), warnings=warnings)
    marks = draft_marks(case, scope, terms, settings, task)
    if route == "V" and material:
        marks = svg_suggestions(material[0], marks)
    absent = [m["was"] for m in marks if m.get("not_in_figure")]
    details["not_in_figure"] = absent
    starter = dict(settings, route=route, source=source, canvas=dims, glossary=dict(terms),
                   not_in_figure=absent, task_file=details["task_file"], marks=marks, bind={})
    if isinstance(case, dict):
        starter["bind"] = optional("contract", lambda: native_bindings(case))
    text = ["# Figure inspection", "", f"Source {source}. Canvas {dims}. Edition {edition}.",
            f"Scenario {scenario}. Explicit --text-only permitted: {permission}.",
            f"Glossary entries {len(terms)}. Resource names " + ", ".join(resources),
            "Language order " + " → ".join(settings["language_order"]),
            "protected_terms / keep_as_english = " + json.dumps(settings["protected_terms"], ensure_ascii=False),
            "not_in_figure = " + json.dumps(absent, ensure_ascii=False),
            "", "## Glossary", ""]
    text.extend(f"- {source_text} → {target}" for source_text, target in terms.items())
    text.extend(["", "## Source fingerprints", "", "| File | SHA-256 |", "| --- | --- |"])
    text.extend(f"| {name} | {sha} |" for name, sha in inputs.items())
    documents = optional("resource text", lambda: list(resource_documents(args.i)))
    for path, raw in documents:
        origin = "Platform" if path == Path("/app/environment/resources.yaml") else "Input"
        text.extend(["", f"## {origin} resources.yaml (redacted)", ""])
        text.extend("    "+line for line in redacted_yaml(raw).splitlines())
    text.extend(["", "## Review notes", ""]+["- "+w for w in warnings])
    save(args.w/"inventory.json", details)
    for name in ("figure_digest.md", "lettering_digest.md"):
        save(args.w/name, ("\n".join(text)+"\n").encode())
    save(args.w/"lettering.starter.json", starter)
    print(args.w/"figure_digest.md")
    return 0


def delivery_files(case):
    """Resolve artifact names once, including schemas that only list required files."""
    fields = _contract(case)
    allowed, required = restrict(case)
    for aliases, default, extensions in (
            (("figure", "figure_path", "corrected_figure", "figure_png", "figure_svg", "edited_figure"),
             case.get("_default_figure", "figure.png"), (".png", ".svg")),
            (("labels_check", "labels_check_path", "labels_check_json", "label_check"), "labels_check.json", (".json",))):
        key = next((k for k in aliases if k in fields), None)
        rule = fields.get(key, {})
        path = declared_path(rule)
        wrapper = None
        if isinstance(rule, dict) and rule.get("type") == "object":
            properties = rule.get("properties", {})
            wrapper = "path" if "path" in properties else "value"
            path = path or declared_path(properties.get(wrapper))
        if path is None:
            for choices in (required, allowed or set()):
                options = {s for s in choices if s.lower().endswith(extensions) and s != "result.json"}
                if len(options) == 1:
                    path = options.pop()
                    break
        path = path or ({"figure_png":"figure.png", "figure_svg":"figure.svg"}.get(key, default))
        name = filename(path)
        demand(name.lower().endswith(extensions) and name.lower() != "result.json",
               "Invalid delivery filename for " + aliases[0])
        yield key, name, {wrapper:path} if wrapper else path


def native_bindings(case):
    return {key:value for key, _, value in delivery_files(case) if key}


def file_names(case):
    return tuple(name for _, name, _ in delivery_files(case))


def main():
    parser = argparse.ArgumentParser(description="Inventory a figure or freeze its lettering and line breaks")
    parser.add_argument("--inspect", action="store_true", help="inventory source and edition without editing")
    parser.add_argument("-p", "--plan", dest="p", action="store_true", help="compile lettering.json and prepare vector edits")
    if any(v in sys.argv for v in ("--grid", "--audit-only", "--crop", "--composite", "--repair-prompt",
                                   "--native-edit", "--attest", "--text-only", "--clean", "--local-composite")):
        import proofread
        return proofread.main()
    args = roots(parser)
    if args.inspect:
        return inspect_case(args)
    case = checkpoint(args, "Awaiting final image and independent reading")
    if args.p:
        freeze(args, case)
    else:
        save(args.w/"inventory.json", inventory(args.i, case)[0])


if __name__ == "__main__":
    sys.exit(2 if protect(main, rewrite=False) else 0)
