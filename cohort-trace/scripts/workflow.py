import sys; sys.dont_write_bytecode = True
"""Read-only discovery and contract validation for a single offline case."""
import argparse
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

PLAN = "study"
AUTO = {"status", "case_id", "uncertainty", "warnings", "provenance", "all_present", "needs_agent_mapping",
        "contract_valid", "output_contract_check", "sources", "artifacts", "change_record", "metrics_reconciled", "reconciliation_checks"}
KINDS = {"string": str, "text": str, "number": (int, float), "integer": int, "boolean": bool,
         "array": list, "list": list, "object": dict, "dict": dict, "file": str, "path": str}
ACTIVE = False
UNBOUND = set()
SUMMARY = {}


@contextmanager
def scratch(dir=None, prefix="case-"):
    if dir is None:
        folder = Path(tempfile.gettempdir()) / f"cat_{secrets.token_hex(6)}"
    else:
        folder = Path(dir) / (prefix + secrets.token_hex(6))
    if folder.exists() or folder.is_symlink():
        raise FileExistsError("Scratch directory already exists")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def read(path):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("Repeated JSON field")
        return dict(pairs)
    raw = path.read_bytes()
    codec = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return json.loads(raw.decode(codec), object_pairs_hook=unique,
                      parse_constant=lambda token: float("nan"))


def save(path, data):
    if not isinstance(data, bytes):
        data = (json.dumps(data, allow_nan=False, ensure_ascii=False, indent=2)+"\n").encode()
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (path, *path.parents)):
        raise ValueError("Cannot replace a linked path")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent/(".write-"+secrets.token_hex(6))
    try:
        with tmp.open("xb") as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def safe(root):
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for p in (root, *root.parents)):
        raise ValueError("Use ordinary directories without links")
    if root.exists() and not root.is_dir():
        raise ValueError("Expected a directory")
    if root.exists() and any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                             for p in root.rglob("*")):
        raise ValueError("Linked entries are not allowed")


def filename(name):
    if not isinstance(name, str):
        raise ValueError("Use exact output names")
    value = name.removeprefix("/app/output/")
    if (any(x in value for x in (":", "\\", "\x00", "?")) or
            ("*" in value and value not in ("figures/*.svg", "figures/*.png")) or any(
            not part or part in (".", "..") or part.endswith((" ", ".")) for part in value.split("/"))):
        raise ValueError("Invalid output path " + name)
    return value


def snapshot(root):
    root = root.resolve()
    return {p.resolve().relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def rules(case):
    """Normalize a JSON Schema, typed field map or required-field list into one field map."""
    raw = case.get("output_contract", {})
    if isinstance(raw, list):
        raw = {"required_fields": raw}
    if not isinstance(raw, dict):
        raise ValueError("Use named contract fields")
    meta = {"allowed_files", "required_files", "required_figures", "required_fields", "required_keys"}
    schema = "properties" in raw or isinstance(raw.get("required"), list)
    if schema:
        meta.update({"type", "properties", "required", "additionalProperties", "$schema", "$id", "$defs",
                     "title", "description", "examples", "definitions", "minProperties", "maxProperties"})
    fields = {key:rule for key,rule in raw.items() if key not in meta}
    props = raw.get("properties", {})
    if not isinstance(props, dict):
        raise ValueError("Expected named schema properties")
    required = raw.get("required", []) if schema else []
    if not isinstance(required, list) or not all(isinstance(k, str) and k.strip() for k in required):
        raise ValueError("Invalid required properties")
    if len(set(required)) != len(required) or (
            raw.get("additionalProperties") is False and not set(required) <= props.keys()):
        raise ValueError("Inconsistent required properties")
    for key, desc in props.items():
        rule = dict(desc) if isinstance(desc, dict) else {"type":desc}
        # Nested JSON Schema uses its own list named required. Keep it intact.
        rule["_optional"] = key not in required
        if key not in required and "required" not in rule:
            rule["required"] = False
        fields[key] = rule
    for extra in (required, raw.get("required_fields", []), raw.get("required_keys", [])):
        if isinstance(extra, dict):
            entries = list(extra.items())
        elif isinstance(extra, list):
            entries = []
            for item in extra:
                if isinstance(item, str):
                    entries.append((item, None))
                elif isinstance(item, dict) and isinstance(item.get("name", item.get("key")), str):
                    key = item.get("name", item.get("key"))
                    entries.append((key, {k:v for k,v in item.items() if k not in ("name", "key")}))
                else:
                    raise ValueError("Expected named required fields")
        else:
            raise ValueError("Expected a list or mapping of required fields")
        if len(set(k for k,_ in entries)) != len(entries):
            raise ValueError("Repeated required field")
        for key, desc in entries:
            rule = fields.get(key, {}) if desc is None else desc
            if isinstance(rule, dict):
                rule = dict(rule)
                rule.pop("_optional", None)
                if rule.get("required") is False:
                    rule["required"] = True
            fields[key] = rule
    if not all(isinstance(k, str) and k.strip() for k in fields):
        raise ValueError("Use nonempty contract field names")
    return fields


def mandatory(desc):
    return not isinstance(desc, dict) or (not desc.get("_optional") and desc.get("required") is not False)


def declared_path(desc):
    """Find a concrete file hint without treating a textual instruction as a filename."""
    current = desc
    while isinstance(current, dict):
        current = current.get("path", current.get("value"))
    if isinstance(current, str) and (current.startswith("/app/output/") or
            re.search(r"\.(?:csv|tsv|xlsx|txt|md|json|pptx|pdf|svg|png|jpe?g|py|sh|zip|docx|html)$", current, re.I)):
        filename(current)
        return current
    return None


def bound(case, values):
    fields = rules(case)
    if not isinstance(values, dict) or not set(values) <= fields.keys()-AUTO:
        return False
    missing = {k for k in fields.keys()-AUTO if mandatory(fields[k]) and k not in values}
    if ACTIVE:
        UNBOUND.update(missing)
    return ACTIVE or not missing


def valid(out, value, desc=None):
    rule = desc if isinstance(desc, dict) else {}
    if value is None:
        return not mandatory(rule)
    kind = rule.get("type", desc if isinstance(desc, str) else "")
    if not isinstance(kind, str):
        return False
    kind = kind.lower()
    expected = KINDS.get(kind)
    if expected and (not isinstance(value, expected) or
                     (kind in ("integer", "number") and isinstance(value, bool))):
        return False
    if isinstance(value, str) and (len(value) < rule.get("minLength", 0)
                                   or len(value) > rule.get("maxLength", math.inf)):
        return False
    if "enum" in rule and value not in rule["enum"]:
        return False
    if "const" in rule and value != rule["const"]:
        return False
    if isinstance(value, dict):
        if value.get("needs_agent_mapping"):
            return False
        properties = rule.get("properties", {})
        keys = rule.get("required", [])
        if isinstance(keys, list) and any(k not in value or value[k] is None for k in keys):
            return False
        if rule.get("additionalProperties") is False and not value.keys() <= properties.keys():
            return False
        return all(valid(out, v, properties.get(k, {})) for k, v in value.items())
    if isinstance(value, list):
        return (rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", math.inf)
                and all(valid(out, v, rule.get("items", {})) for v in value))
    if isinstance(value, str):
        if not value.strip() or value.strip().lower() in ("needs_agent_mapping", "todo", "tbd"):
            return False
        target = declared_path(desc)
        def artifact(s):
            return isinstance(s, str) and (s.startswith("/app/output/") or bool(
                re.search(r"\.(?:csv|tsv|xlsx|txt|md|json|pptx|pdf|svg|png|jpe?g|py|sh|zip|docx|html)$", s, re.I)))
        try:
            if artifact(target) and filename(value) != filename(target):
                return False
            if kind in ("file", "path") or artifact(value) or artifact(target):
                name = filename(value)
                file = out/name
                return (name != "result.json" and file.is_file() and not file.is_symlink()
                        and out.resolve() in file.resolve().parents and file.stat().st_size > 0)
        except (OSError, ValueError):
            return False
    if type(value) in (int, float):
        return (math.isfinite(value) and rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf))
    return True


def restrict(case):
    contract = case.get("output_contract", {})
    contract = contract if isinstance(contract, dict) else {}
    allowed, required = contract.get("allowed_files"), contract.get("required_files", [])
    figures = contract.get("required_figures", [])
    if isinstance(figures, list) and isinstance(required, list):
        required = required + figures
    if not isinstance(required, list) or (allowed is not None and not isinstance(allowed, list)):
        raise ValueError("Use a list of delivery filenames")
    if any("*" in filename(s) for s in required):
        raise ValueError("Required files need exact names")
    return (None if not allowed else {filename(s) for s in allowed} | {"result.json"},
            {filename(s) for s in required})


def inspect_case(src, work):
    from inventory import inspect_case as inventory
    return inventory(src, work)


def allows(allowed, name):
    if allowed is None or name in allowed:
        return True
    file = Path(name)
    return (file.parent.as_posix() == "figures" and file.suffix in (".svg", ".png")
            and "figures/*" + file.suffix in allowed)


_ALIAS_GROUPS = (
    (".json", {"summary", "statistics", "stats", "results", "metrics", "estimates", "analysis_summary", "analysis_results"},
     ("analysis_evidence.json", "metrics.json", "findings.json")),
    (".md", {"report", "summary", "analysis", "analysis-report", "analysis_report", "interpretation", "findings", "results"},
     ("report.md", "interpretation.md", "analysis.md")),
    (".txt", {"report", "summary", "analysis", "interpretation"},
     ("report.md", "interpretation.md", "analysis.md")),
    (".csv", {"cleaned", "cleaned_data", "cleaned_table", "processed_data", "filtered_data", "clean_data", "tidy", "cohort"},
     ("cleaned.csv", "cohort.csv")),
    (".csv", {"excluded", "exclusion", "exclusions", "removed_rows", "excluded_rows", "exclusion_log",
              "filtered_out", "excluded_data"}, ("exclusions.csv",)),
    (".svg", {"comparison", "plot", "figure", "main", "main_plot"}, ("comparison.svg",)),
    (".png", {"comparison", "plot", "figure", "main", "main_plot"}, ("comparison.png",)),
    (".pptx", {"presentation", "revised", "revised_deck", "adapted", "adapted_deck", "output", "deck", "slides", "final", "talk", "migrated"},
     ("presentation.pptx", "adapted.pptx")),
)


def _materialize_alias(out, hint, allowed):
    name = filename(hint)
    if not allows(allowed, name):
        return False
    dest = out / name
    if any(path.is_symlink() or getattr(path, "is_junction", lambda: False)() for path in (dest, *dest.parents)):
        raise ValueError("Linked alias destination")
    if dest.exists() or name == "result.json":
        return dest.is_file() and dest.stat().st_size > 0
    suffix, stem = Path(name).suffix.lower(), Path(name).stem.lower()
    for ext, stems, sources in _ALIAS_GROUPS:
        if suffix == ext and stem in stems:
            for src_name in sources:
                cand = out / src_name
                if cand.is_file() and not cand.is_symlink() and cand.stat().st_size > 0:
                    save(dest, cand.read_bytes())
                    return True
    return False


def issue(case, result, out, values):
    fields = rules(case)
    if not isinstance(values, dict) or not values.keys() <= fields.keys()-AUTO:
        raise ValueError("Only declared, non-system top-level values can be supplied")
    allowed, required = restrict(case)
    proposed = dict(result, **values)
    for req_name in sorted(required - {"result.json"}):
        if not valid(out, req_name, "file"):
            _materialize_alias(out, req_name, allowed)
    missing, invalid = [], []
    for k in sorted(fields.keys()-AUTO):
        rule = fields[k]
        if proposed.get(k) is None and mandatory(rule):
            hint = declared_path(rule)
            if hint is not None:
                if not valid(out, hint, rule):
                    _materialize_alias(out, hint, allowed)
                if valid(out, hint, rule):
                    proposed[k] = hint
        if proposed.get(k) is None and mandatory(rule):
            missing.append(k)
        elif not valid(out, proposed.get(k), rule):
            invalid.append(k)
    if invalid:
        raise ValueError("Invalid contract values: "+", ".join(invalid))
    if any(not valid(out, name, "file") for name in required-{"result.json"}):
        raise ValueError("One or more required output files are missing")
    if any(not allows(allowed, name) for name in snapshot(out)):
        raise ValueError("Files outside allowed_files")
    proposed.pop("needs_agent_mapping", None)
    if proposed.get("metrics_reconciled") is False:
        proposed.update(status="partial", all_present=not missing, contract_valid=False)
        if missing:
            proposed["needs_agent_mapping"] = missing
            proposed["uncertainty"] = [*result.get("uncertainty", []), "Map the remaining fields " + ", ".join(missing)]
    elif missing:
        proposed.update(needs_agent_mapping=missing, all_present=False, status="partial",
                        uncertainty=["Map the remaining contract values: "+", ".join(missing)])
    else:
        proposed.update(all_present=True, status="completed", uncertainty=[])
    proposed.setdefault("warnings", [])
    return proposed


def publish(stage, out, work, allowed, previous):
    """Commit complete files before result.json. Retain restricted evidence outside the release."""
    public = snapshot(stage)
    stale = set(previous)-set(public)
    for name in public:
        if name == "result.json":
            continue
        target = out if allows(allowed, name) else work/"private-evidence"
        data = (stage/name).read_bytes()
        if not (target/name).exists() or (target/name).read_bytes() != data:
            save(target/name, data)
        if target != out:
            stale.add(name)
    for name in stale-{"result.json"}:
        path = out/filename(name)
        if path.is_file() and previous.get(name) == hashlib.sha256(path.read_bytes()).hexdigest():
            path.unlink()
            parent = path.parent
            while parent != out and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def plan_path(work, argv, prior, reuse):
    """Use the actual CLI design, including alternate study and sequence declarations."""
    option = {"study":"--plan", "sequence":"-p"}.get(PLAN)
    if option:
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        parser.add_argument(option, dest="design", type=Path)
        selected = parser.parse_known_args(argv)[0].design
        if selected is not None:
            if PLAN == "study" and not selected.is_absolute() and not selected.is_file():
                selected = work/selected
            if any(x.is_symlink() for x in (selected, *selected.absolute().parents)):
                raise ValueError("Use an ordinary design file")
            return selected.resolve()
    if reuse and prior.get("plan_file"):
        return Path(prior["plan_file"]).resolve()
    return work/(PLAN+".json")


def preview_release(case, base, stage, allowed, values):
    """Check the proposed public files before changing a previously verified release."""
    if allowed is None:
        return issue(case, base, stage, values)
    with scratch(prefix="public-") as public:
        for name in snapshot(stage):
            if not allows(allowed, name):
                continue
            file = stage/name
            if file.is_file():
                save(public/name, file.read_bytes())
        return issue(case, base, public, values)


def envelope(case, result, out, source, owned, values=None, *, valid_release=False):
    """Describe only the verified outputs belonging to this run, using portable relative paths."""
    result.setdefault("case_id", case.get("case_id") if isinstance(case, dict) else None)
    result.setdefault("warnings", [])
    result.setdefault("uncertainty", [])
    result["contract_valid"] = valid_release and result.get("status") == "completed"
    if result.get("status") not in ("completed", "partial", "failed"):
        result["status"] = "partial"
    pending = result.get("needs_agent_mapping") or []
    result["output_contract_check"] = {
        "needs_agent_mapping":bool(pending), "missing_fields":sorted(pending),
        "valid":result["contract_valid"]}
    result["sources"] = [{"path":name, "sha256":sha} for name, sha in sorted(source.items())]
    artifacts = []
    for name in sorted(set(owned)-{"result.json"}):
        path = out/filename(name)
        if not path.is_file() or path.is_symlink():
            continue
        # The study receipt itself contains the result hash. Avoid circular fingerprints.
        item = {"path":name}
        if not (PLAN == "study" and name == "delivery_check.json"):
            item.update(sha256=digest(path), bytes=path.stat().st_size)
        artifacts.append(item)
    result["artifacts"] = artifacts
    result["change_record"] = [{"operation":PLAN, "checked_files":[a["path"] for a in artifacts],
                                "mapped_fields":sorted(values or {})}]
    return result


def commit(case, out, work, source, record, base, values, study_check=None, owned=(), design=None):
    result = issue(case, base, out, values)
    result = envelope(case, result, out, source, owned, values, valid_release=True)
    result_file = out/"result.json"
    if PLAN == "study":
        audited = out/"delivery_check.json" if (out/"delivery_check.json").is_file() else work/"delivery_check.json"
        if study_check is None and audited.is_file():
            study_check = read(audited)
        if result["status"] == "partial" and result.get("metrics_reconciled") is not False:
            save(audited, {"case_id":case["case_id"], "ok":False, "reason":"Contract mapping required"})
        elif study_check:
            encoded = (json.dumps(result, allow_nan=False, ensure_ascii=False, indent=2)+"\n").encode()
            artifacts = {**study_check["artifacts"], "result.json":hashlib.sha256(encoded).hexdigest()}
            save(audited, dict(study_check, artifacts=artifacts))
    save(result_file, result)
    design = design or work/(PLAN+".json")
    save(record, dict(case_id=case["case_id"], inputs=source, outputs=snapshot(out),
                      spec=digest(design), plan_file=str(design), base=base, values=values,
                      study_check=study_check, owned=sorted(owned), summary=SUMMARY or (read(record).get("summary") if record.is_file() else {})))
    return 0 if result["status"] == "completed" else 2


def run(entry, original, rewrite):
    global ACTIVE
    if not sys.argv[0].lower().endswith(".py") or ACTIVE:
        return original(entry, rewrite=rewrite)
    if "-h" in sys.argv or "--help" in sys.argv:
        print("Shared options: --inspect   --finalize-values FILE   -i INPUT   -w WORK   -o OUTPUT")
        return original(entry, rewrite=rewrite)
    parse = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        parse.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(default))
    parse.add_argument("--finalize-values", type=Path)
    parse.add_argument("--inspect", action="store_true")
    args, remaining = parse.parse_known_args()
    readonly = args.inspect or (PLAN == "lettering" and any(opt in sys.argv for opt in
               ("--grid","--audit-only","--crop","--composite","--repair-prompt")))
    argv = sys.argv[:]
    SUMMARY.clear()
    writable = False
    case, source, prior = {}, {}, {}
    try:
        for path in (args.i, args.w, args.o):
            if ".." in path.parts:
                raise ValueError("Use paths without parent traversal")
            safe(path.absolute())
        src, work, out = roots = [v.resolve() for v in (args.i, args.w, args.o)]
        if len(set(roots)) != 3 or any(a in b.parents for a in roots for b in roots):
            raise ValueError("Use disjoint input, work and delivery directories")
        work.mkdir(exist_ok=True, parents=True)
        if readonly:
            if PLAN == "lettering":
                try:
                    return entry()
                except (SystemExit, Exception) as exc:
                    if not args.inspect:
                        raise
                    print(str(exc), file=sys.stderr)
                    return 0
            return inspect_case(src, work)
        out.mkdir(exist_ok=True, parents=True)
        writable = True
        source = snapshot(src)
        case = read(src/"case.json")
        if not isinstance(case, dict) or not case.get("case_id"):
            raise ValueError("Missing case_id")
        allowed, _ = restrict(case)
        final = out/"result.json"
        record = work/(".release-"+hashlib.sha256(str(out).encode()).hexdigest()[:16]+".json")
        prior = read(record) if record.is_file() else {}
        same = prior.get("case_id") == case["case_id"] and prior.get("inputs") == source
        previous = prior.get("outputs", {})
        current = snapshot(out)
        design = plan_path(work, remaining, prior, bool(args.finalize_values) or (not rewrite and PLAN == "sequence"))
        initial_plan = digest(design)
        same_plan = prior.get("spec") == initial_plan and prior.get("plan_file") == str(design)
        combined = bool(args.finalize_values and rewrite and Path(argv[0]).name == "publish.py" and
                        (not prior or any(a.split("=")[0] in ("--plan", "--report-template") for a in remaining)))
        overlay = {}
        if args.finalize_values:
            if not combined and (not same or current != previous or not same_plan):
                raise ValueError("Rebuild or verify the changed source, specification or release before mapping")
            if (".." in args.finalize_values.parts or not args.finalize_values.is_file() or any(
                    p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                    for p in (args.finalize_values, *args.finalize_values.absolute().parents))):
                raise ValueError("Supply a regular JSON values file")
            overlay = read(args.finalize_values)
            if not isinstance(overlay, dict) or not overlay:
                raise ValueError("Supply a nonempty JSON object")
            if not combined:
                check = prior.get("study_check") or {}
                locked = check.get("report_template")
                if locked:
                    from evidence import fingerprint, load_template
                    if fingerprint(load_template(work, check)) != check.get("template_sha256"):
                        raise ValueError("Rebuild the changed report template before mapping")
                return commit(case, out, work, source, record, prior["base"], {**prior["values"], **overlay},
                          prior.get("study_check"), prior.get("owned", ()), design)
        ACTIVE = True
        UNBOUND.clear()
        # Keep the staging root disjoint from both the work and input trees.
        with scratch(prefix=".release-") as stage:
            is_deck = PLAN == "sequence"
            include = not rewrite or is_deck or PLAN == "lettering"
            if include:
                if allowed is not None and PLAN in ("figure", "story", "sequence", "fit"):
                    private = work/"private-evidence"
                    if private.is_dir():
                        shutil.copytree(private, stage, dirs_exist_ok=True)
                shutil.copytree(out, stage, dirs_exist_ok=True)
            elif PLAN == "design" and (out/"declaration.json").is_file():
                old = read(out/"declaration.json")
                if old.get("design", {}).get("mode") not in ("auto","exploratory") and (
                        final.is_file() and read(final).get("status") == "completed"):
                    shutil.copyfile(out/"declaration.json", stage/"declaration.json")
            if not rewrite and same and current == previous:
                save(stage/"result.json", prior["base"])
                if PLAN == "study" and prior.get("study_check"):
                    audit = (stage if (stage/"delivery_check.json").is_file() else work)/"delivery_check.json"
                    save(audit, prior["study_check"])
            sys.argv[:] = [argv[0], *remaining, "-i", str(src), "-w", str(work), "-o", str(stage)]
            try:
                code = original(entry, rewrite=False)
            except SystemExit as exc:
                code = 0 if exc.code in (0, None) else 2
            if not (stage/"result.json").is_file():
                raise ValueError("The requested operation did not produce a case result")
            raw = read(stage/"result.json")
            if source != snapshot(src):
                raise ValueError("Source bytes changed during verification")
            safe(stage)
            if initial_plan != digest(design) and not (PLAN == "design" and "--auto" in remaining):
                raise ValueError("The design changed during generation")
            if code or (raw.get("status") != "completed" and raw.get("metrics_reconciled") is not False):
                if code and rewrite and previous and current == previous:
                    raw["restored"] = sorted(set(current)-{"result.json"})
                elif not previous or not code:
                    publish(stage, out, work, allowed, {})
                if code and (stage/"image_model_requests.json").exists() and (
                        allowed is None or "image_model_requests.json" in allowed):
                    save(out/"image_model_requests.json", (stage/"image_model_requests.json").read_bytes())
                if code and PLAN == "study":
                    dest = out if allowed is None or "delivery_check.json" in allowed else work
                    save(dest/"delivery_check.json", {"case_id":case["case_id"],"ok":False,
                                                      "reason":"Evidence did not pass verification"})
                raw["status"] = "partial"
                raw["all_present"] = False
                written = {name for name,sha in snapshot(out).items() if current.get(name) != sha}
                save(final, envelope(case, raw, out, source, written))
                return 2 if code else 0
            if current != snapshot(out):
                raise ValueError("Delivery changed during generation")
            # Only retire artifacts previously published by this package. Keep unrelated files intact.
            managed = {n:previous[n] for n in prior.get("owned", ()) if n in previous}
            stale = dict(managed) if rewrite or PLAN == "lettering" else {}
            request = "image_model_requests.json"
            if PLAN == "series" and request in current and not (stage/request).is_file() and (
                    final.is_file() and read(final).get("status") == "partial"):
                stale[request] = current[request]
            staged = snapshot(stage)
            referenced = {filename(ref) for v in raw.values() if isinstance(v, str)
                          for ref in [declared_path(v)] if ref and filename(ref) in staged}
            owned = {name for name, sha in staged.items() if allows(allowed, name)
                     and (not include or name in referenced or name in managed or current.get(name) != sha)}
            if allowed is not None:
                foreign = {name for name in current.keys()-allowed if not allows(allowed, name) and current[name] != stale.get(name)}
                if foreign:
                    raise ValueError("Keep unrelated files outside a restricted release: "+", ".join(sorted(foreign)))
            unchanged = same and same_plan and current == previous
            equivalent = prior.get("base") == raw and all(
                current.get(name) == sha for name, sha in staged.items()
                if name not in ("result.json", "delivery_check.json") and allows(allowed, name))
            saved = prior.get("values", {}) if unchanged and (not rewrite or equivalent) else {}
            saved = {**saved, **overlay}
            preview_release(case, raw, stage, allowed, saved)
            for name in staged.keys() & current.keys() - {"result.json"}:
                if staged[name] == current[name] or current[name] == managed.get(name):
                    continue
                if not allows(allowed, name):
                    continue
                # Preserve a hand-edited or earlier draft artifact before replacing it.
                backup = work/"previous-artifacts"/current[name]/filename(name)
                if not backup.is_file():
                    save(backup, (out/name).read_bytes())
            publish(stage, out, work, allowed, stale)
            return commit(case, out, work, source, record, raw, saved, owned=owned, design=design)
    except (OSError, TypeError, KeyError, ValueError, ArithmeticError, AttributeError, IndexError) as exc:
        print(str(exc), file=sys.stderr)
        if writable and (not args.finalize_values or not (out/"result.json").is_file()):
            problem = {"case_id":case.get("case_id") if isinstance(case, dict) else None,
                       "status":"partial", "all_present":False, "uncertainty":[str(exc)], "warnings":[]}
            save(out/"result.json", envelope(case, problem, out, source, ()))
        return 0 if args.inspect else 2
    finally:
        if writable and Path(argv[0]).name in ("publish.py", "confirm.py") and (out/"result.json").is_file():
            try:
                reply = read(out/"result.json")
                summary = {key: reply.get(key, default) for key, default in (
                    ("status", "partial"), ("contract_valid", False), ("metrics_reconciled", False),
                    ("cleaned_rows", None), ("analyses", {}), ("needs_agent_mapping", []),
                    ("artifacts", []), ("warnings", []), ("uncertainty", []))}
                if SUMMARY or args.finalize_values:
                    summary.update(SUMMARY or prior.get("summary") or {})
                summary["artifacts"] = [a["path"] for a in summary["artifacts"]]
                print(json.dumps(summary, allow_nan=False))
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                pass
        sys.argv[:] = argv
        ACTIVE = False
        UNBOUND.clear()
