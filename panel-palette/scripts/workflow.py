import sys; sys.dont_write_bytecode = True
"""Read-only discovery and contract validation for a single offline case."""
import argparse
import csv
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
from xml.parsers.expat import ExpatError

PLAN = "series"
AUTO = {"status", "case_id", "uncertainty", "warnings", "provenance", "all_present", "needs_agent_mapping",
        "contract_valid", "output_contract_check", "sources", "artifacts", "change_record"}
KINDS = {"string": str, "text": str, "number": (int, float), "integer": int, "boolean": bool,
         "array": list, "list": list, "object": dict, "dict": dict, "file": str, "path": str}
ACTIVE = False
UNBOUND = set()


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
        yield folder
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
    if any(x in value for x in (":", "\\", "\x00")) or any(
            not part or part in (".", "..") or part.endswith((" ", ".")) for part in value.split("/")):
        raise ValueError("Invalid output path " + name)
    return value


def snapshot(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def rules(case):
    """Normalize a JSON Schema, typed field map or required-field list into one field map."""
    raw = case.get("output_contract", {})
    if isinstance(raw, list):
        raw = {"required_fields": raw}
    if not isinstance(raw, dict):
        raise ValueError("Use named contract fields")
    nested = raw.get("result_json")
    meta = {"allowed_files", "required_files", "required_outputs", "required_figures",
            "required_fields", "required_keys", "result_json"}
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
    if nested is not None:
        if isinstance(nested, str):
            if filename(nested) != "result.json":
                raise ValueError("Expected result.json or its field schema")
        else:
            # Some cases wrap the field map in a named result.json descriptor.
            if isinstance(nested, dict):
                nested = dict(nested)
                for name in ("path", "file", "filename"):
                    if isinstance(nested.get(name), str) and nested[name].endswith("result.json"):
                        if filename(nested.pop(name)) != "result.json":
                            raise ValueError("Use result.json at the output root")
                if "fields" in nested and isinstance(nested["fields"], (dict, list)):
                    if "required_fields" in nested:
                        raise ValueError("Choose fields or required_fields for result.json")
                    nested["required_fields"] = nested.pop("fields")
                if nested.get("type") == "object" and "properties" not in nested:
                    nested.pop("type")
            for key, rule in rules({"output_contract": nested}).items():
                if key in fields and fields[key] != rule:
                    raise ValueError("Conflicting result field " + key)
                fields[key] = rule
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


def delivery_paths(case):
    """Collect concrete artifacts in declaration order, keeping result fields separate."""
    contract = case.get("output_contract", {})
    contract = contract if isinstance(contract, dict) else {}
    nested = contract.get("result_json", {})
    sources = [contract, case]
    if isinstance(nested, dict):
        sources.append(nested)
    required = []
    for source in sources:
        for key in ("required_files", "required_outputs", "required_figures"):
            names = source.get(key, [])
            if not isinstance(names, list):
                raise ValueError("Use a list of delivery filenames for " + key)
            for item in names:
                if isinstance(item, dict):
                    item = next((item[k] for k in ("path", "file", "filename", "value") if k in item), None)
                required.append(filename(item))
    allowed = None
    for source in sources:
        names = source.get("allowed_files")
        if names is not None and not isinstance(names, list):
            raise ValueError("Use a list of delivery filenames for allowed_files")
        if names:
            permitted = {filename(n) for n in names} | {"result.json"}
            allowed = permitted if allowed is None else allowed & permitted
    return allowed, list(dict.fromkeys(required))


def restrict(case):
    allowed, required = delivery_paths(case)
    return allowed, set(required)


def inspect_case(src, work):
    """Write only derived inventory and starter files in work. Inspection never edits a case."""
    notes = []
    try:
        case = read(src/"case.json")
        if not isinstance(case, dict):
            raise ValueError("Expected a case object")
        declared = rules(case)
    except (OSError, ValueError, TypeError) as exc:
        case, declared = {}, {}
        notes.append(str(exc))
    names = snapshot(src)
    current = work/(PLAN+".json")
    starter = {}
    try:
        if current.is_file():
            starter = read(current)
        if not isinstance(starter, dict):
            raise ValueError("Expected a specification object")
    except (OSError, ValueError, IndexError) as exc:
        starter = {}
        notes.append(str(exc))
    tables = [n for n in names if n.lower().endswith((".csv", ".tsv"))]
    lines = ["# "+PLAN.title()+" input review", "", "Case "+str(case.get("case_id", "unassigned")), "",
             "| File | SHA-256 |", "| --- | --- |"]
    lines += [f"| {n} | {h} |" for n,h in names.items()]
    from guard import encoding_for
    for name in tables:
        try:
            with (src/name).open(encoding=encoding_for(src/name), newline="") as f:
                reader = csv.reader(f, delimiter="\t" if name.lower().endswith(".tsv") else ",")
                cols = next(row for row in reader if any(cell.strip() for cell in row))
            lines.append("\n"+name+" columns — "+", ".join(cols))
        except (OSError, UnicodeError, StopIteration, csv.Error):
            notes.append("Inspect the encoding and headings in "+name)
    try:
        import audit
        import style_panels as svg
        from release import backfill, discover, terminology
        args = argparse.Namespace(i=src, w=work)
        plan, style, icons, panels, _, _ = discover(args, case)
        if not current.is_file():
            starter = {"scheme":style, "panels":panels}
            if icons:
                starter["assets_map"] = {"assets":icons}
            starter["terms"] = terminology(args, plan)[1]
        lines += ["", "## Series", ""] + [row["source"]+" → "+row["output"] for row in panels]
        lines += ["", "Assets — "+", ".join(icons), "", "## Source science before styling"]
        for row in panels:
            name = row["source"]
            lines += ["", "### "+name]
            try:
                path, data, _ = backfill(args, row, {})
                if not data or path.suffix.lower() != ".svg":
                    lines.append("Needs reviewed artwork.")
                    continue
                # Show the literal source labels and edges before any terminology or icon changes.
                baseline = audit.freeze_science(svg.scoped_styles(data), (None, {}), {})
                lines.append(f"Source nodes and uses {baseline['node_count']} · connectors {baseline['connector_count']}")
                lines.extend("- "+label.replace("\n", " ") for label in baseline["source"]["labels"])
                for edge in baseline["connectors"]:
                    lines.append("- "+json.dumps(edge, ensure_ascii=False))
            except (OSError, ValueError, TypeError, KeyError, ExpatError) as exc:
                notes.append(name+" — "+str(exc))
    except Exception as exc:
        notes.append(str(exc))
    lines.extend(["", "## Contract fields", "", *sorted(declared.keys()-AUTO), "", *notes, ""])
    save(work/(PLAN+"_digest.md"), "\n".join(lines).encode())
    save(work/(PLAN+".starter.json"), starter)
    save(work/"starter.json", starter)
    print(json.dumps({"digest":PLAN+"_digest.md","starter":PLAN+".starter.json","warnings":notes}))
    return 0


def issue(case, result, out, values):
    fields = rules(case)
    if not isinstance(values, dict) or not values.keys() <= fields.keys()-AUTO:
        raise ValueError("Only declared, non-system top-level values can be supplied")
    allowed, required = restrict(case)
    proposed = dict(result, **values)
    missing, invalid = [], []
    for k in sorted(fields.keys()-AUTO):
        rule = fields[k]
        if proposed.get(k) is None and mandatory(rule):
            hint = declared_path(rule)
            if hint is not None and valid(out, hint, rule):
                proposed[k] = hint
        if proposed.get(k) is None and mandatory(rule):
            missing.append(k)
        elif not valid(out, proposed.get(k), rule):
            invalid.append(k)
    if invalid:
        raise ValueError("Invalid contract values: "+", ".join(invalid))
    if any(not valid(out, name, "file") for name in required-{"result.json"}):
        raise ValueError("One or more required output files are missing")
    if allowed is not None and set(snapshot(out))-allowed:
        raise ValueError("Files outside allowed_files")
    proposed.pop("needs_agent_mapping", None)
    if missing:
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
        target = out if allowed is None or name in allowed else work/"private-evidence"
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


def preview_release(case, base, stage, allowed, values):
    """Check the proposed public files before changing a previously verified release."""
    if allowed is None:
        return issue(case, base, stage, values)
    with scratch(prefix="public-") as public:
        for name in allowed:
            file = stage/name
            if file.is_file():
                save(public/name, file.read_bytes())
        return issue(case, base, public, values)


def envelope(case, result, out, source, owned, values=None, *, valid_release=False):
    """Describe only the verified outputs belonging to this run, using portable relative paths."""
    if isinstance(case, dict):
        try:
            if restrict(case)[0] is not None:
                return result
        except ValueError:
            if valid_release:
                raise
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
        artifacts.append({"path":name, "sha256":digest(path), "bytes":path.stat().st_size})
    result["artifacts"] = artifacts
    result["change_record"] = [{"operation":PLAN, "checked_files":[a["path"] for a in artifacts],
                                "mapped_fields":sorted(values or {})}]
    return result


def commit(case, out, work, source, record, base, values, owned=(), design=None):
    result = issue(case, base, out, values)
    result = envelope(case, result, out, source, owned, values, valid_release=True)
    result_file = out/"result.json"
    save(result_file, result)
    design = design or work/(PLAN+".json")
    save(record, dict(case_id=case["case_id"], inputs=source, outputs=snapshot(out),
                      spec=digest(design), plan_file=str(design), base=base, values=values,
                      owned=sorted(owned)))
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
    argv = sys.argv[:]
    writable = False
    case, source = {}, {}
    try:
        for path in (args.i, args.w, args.o):
            if ".." in path.parts:
                raise ValueError("Use paths without parent traversal")
            safe(path.absolute())
        src, work, out = roots = [v.resolve() for v in (args.i, args.w, args.o)]
        if len(set(roots)) != 3 or any(a in b.parents for a in roots for b in roots):
            raise ValueError("Use disjoint input, work and delivery directories")
        work.mkdir(exist_ok=True, parents=True)
        if args.inspect:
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
        design = work/(PLAN+".json")
        initial_plan = digest(design)
        same_plan = prior.get("spec") == initial_plan and prior.get("plan_file") == str(design)
        if args.finalize_values:
            if not same or current != previous or not same_plan:
                raise ValueError("Rebuild or verify the changed source, specification or release before mapping")
            if (".." in args.finalize_values.parts or not args.finalize_values.is_file() or any(
                    p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                    for p in (args.finalize_values, *args.finalize_values.absolute().parents))):
                raise ValueError("Supply a regular JSON values file")
            overlay = read(args.finalize_values)
            if not isinstance(overlay, dict) or not overlay:
                raise ValueError("Supply a nonempty JSON object")
            return commit(case, out, work, source, record, prior["base"], {**prior["values"], **overlay},
                          prior.get("owned", ()), design)
        ACTIVE = True
        UNBOUND.clear()
        # Keep the staging root disjoint from both the work and input trees.
        with scratch(prefix=".release-") as stage:
            if not rewrite:
                shutil.copytree(out, stage, dirs_exist_ok=True)
                if same and current == previous:
                    save(stage/"result.json", prior["base"])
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
            if initial_plan != digest(design):
                raise ValueError("The design changed during generation")
            if code or raw.get("status") != "completed":
                if code and rewrite and previous and current == previous:
                    raw["restored"] = sorted(set(current)-{"result.json"})
                elif not previous or not code:
                    publish(stage, out, work, allowed, {})
                if code and (stage/"image_model_requests.json").exists() and (
                        allowed is None or "image_model_requests.json" in allowed):
                    save(out/"image_model_requests.json", (stage/"image_model_requests.json").read_bytes())
                raw["status"] = "partial"
                raw["all_present"] = False
                written = {name for name,sha in snapshot(out).items() if current.get(name) != sha}
                save(final, envelope(case, raw, out, source, written))
                return 2 if code else 0
            if current != snapshot(out):
                raise ValueError("Delivery changed during generation")
            # Only retire artifacts previously published by this package. Keep unrelated files intact.
            managed = {n:previous[n] for n in prior.get("owned", ()) if n in previous}
            stale = dict(managed) if rewrite else {}
            request = "image_model_requests.json"
            if request in current and not (stage/request).is_file() and (
                    final.is_file() and read(final).get("status") == "partial"):
                stale[request] = current[request]
            staged = snapshot(stage)
            referenced = {filename(ref) for v in raw.values() if isinstance(v, str)
                          for ref in [declared_path(v)] if ref and filename(ref) in staged}
            owned = {name for name, sha in staged.items() if (allowed is None or name in allowed)
                     and (rewrite or name in referenced or name in managed or current.get(name) != sha)}
            if allowed is not None:
                foreign = {name for name in current.keys()-allowed if current[name] != stale.get(name)}
                if foreign:
                    raise ValueError("Keep unrelated files outside a restricted release: "+", ".join(sorted(foreign)))
            unchanged = same and same_plan and current == previous
            equivalent = prior.get("base") == raw and all(
                current.get(name) == sha for name, sha in staged.items()
                if name != "result.json" and (allowed is None or name in allowed))
            saved = prior.get("values", {}) if unchanged and (not rewrite or equivalent) else {}
            preview_release(case, raw, stage, allowed, saved)
            for name in staged.keys() & current.keys() - {"result.json"}:
                if staged[name] == current[name] or current[name] == managed.get(name):
                    continue
                if allowed is not None and name not in allowed:
                    continue
                # Preserve a hand-edited or earlier draft artifact before replacing it.
                backup = work/"previous-artifacts"/current[name]/filename(name)
                if not backup.is_file():
                    save(backup, (out/name).read_bytes())
            publish(stage, out, work, allowed, stale)
            return commit(case, out, work, source, record, raw, saved, owned=owned, design=design)
    except (OSError, TypeError, KeyError, ValueError, ArithmeticError, AttributeError, IndexError) as exc:
        print(str(exc), file=sys.stderr)
        if writable and not args.finalize_values:
            problem = {"case_id":case.get("case_id") if isinstance(case, dict) else None,
                       "status":"partial", "all_present":False, "uncertainty":[str(exc)], "warnings":[]}
            save(out/"result.json", envelope(case, problem, out, source, ()))
        return 0 if args.inspect else 2
    finally:
        sys.argv[:] = argv
        ACTIVE = False
        UNBOUND.clear()
