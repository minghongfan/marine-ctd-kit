import sys; sys.dont_write_bytecode = True
import workflow
import argparse
import hashlib
import json
import math
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

_AUTO = workflow.AUTO
_MEDIA = {".csv", ".tsv", ".xlsx", ".txt", ".md", ".json", ".pptx", ".png",
          ".pdf", ".svg", ".jpg", ".jpeg", ".py", ".sh", ".zip", ".docx", ".html"}
_CONTEXT = {}


def encoding_for(path):
    """Recognize BOMs before decoding. Keep hashing and SQLite access on original bytes."""
    with Path(path).open("rb") as f:
        head = f.read(512)
    if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if b"\0" in head:
        even, odd = head[::2].count(0), head[1::2].count(0)
        if max(even, odd) >= 2 and min(even, odd)*4 < max(even, odd):
            return "utf-16-le" if odd > even else "utf-16-be"
    return "utf-8-sig"


def _read(file):
    return json.loads(file.read_text(encoding=encoding_for(file)))


def _store(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw)
    Path(f.name).replace(path)


def _fingerprints(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Use ordinary files in the case directories")
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(1024*1024), b""):
                    h.update(block)
            result[path.relative_to(root).as_posix()] = h.hexdigest()
    return result


def _contract(case):
    return workflow.rules(case)


def allowed_files(case):
    rules = case.get("output_contract", {})
    if not isinstance(rules, dict) or rules.get("allowed_files") in (None, []):
        return None
    items = rules["allowed_files"]
    if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
        raise ValueError("allowed_files must be an array of filenames")
    names = {v.removeprefix("/app/output/") for v in items}
    if any(not n or n in {".", ".."} or any(c in n for c in "/\\:") for n in names):
        raise ValueError("Use flat delivery filenames")
    return names | {"result.json"}


def check_fields(case, bound):
    return workflow.bound(case, bound)


def _present(out, value, desc=None):
    return workflow.valid(out, value, desc)


def attest(case, result):
    if not _CONTEXT:
        return result
    out = _CONTEXT["out"]
    fields = _contract(case)
    if workflow.ACTIVE and result.get("status") == "completed":
        notes = result.setdefault("warnings", [])
        for item in result.get("uncertainty", []):
            if item not in notes:
                notes.append(item)
        result["uncertainty"] = []
        for k in ("allowed_files", "required_files", "required_figures", "required_fields", "required_keys", "properties", "required"):
            if k not in fields and result.get(k) is None:
                result.pop(k, None)
    result["provenance"] = {"input_sha256": _CONTEXT["hashes"]}
    for field in fields:
        result.setdefault(field, None)
    missing = [k for k, rule in fields.items() if k not in _AUTO | workflow.UNBOUND and not _present(out, result[k], rule)]
    meta = case.get("output_contract", {})
    required = meta.get("required_files", []) if isinstance(meta, dict) else []
    if not isinstance(required, list):
        raise ValueError("required_files must list actual files")
    for name in required:
        if not isinstance(name, str) or (name.removeprefix("/app/output/") != "result.json"
                                        and not _present(out, name, "file")):
            missing.append(str(name))
    result["all_present"] = (not missing and result.get("case_id") == case["case_id"]
                             and (allowed_files(case) == {"result.json"} or any(
                                 p.is_file() and p.stat().st_size for p in out.iterdir() if p.name != "result.json")))
    if result.get("status") in ("completed", "completed") and not result["all_present"]:
        result.update(status="partial", uncertainty=["Missing or invalid delivery: " + ", ".join(missing)])
    return result


def _restore(backup, out, previous_files):
    if not any(backup.iterdir()):
        return
    # Move only new artifacts of the failed revision to scratch. Keep the failure status visible.
    quarantine = backup.parent/("rejected-"+backup.name)
    for name in _fingerprints(out).keys() - previous_files.keys() - {"result.json"}:
        dest = quarantine/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out/name), str(dest))
    for p in backup.rglob("*"):
        if p.is_file():
            dest = out/p.relative_to(backup)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)


def protect(entry, rewrite=False):
    return workflow.run(entry, _protect, rewrite)


def _protect(entry, rewrite=False):
    """Keep verified artifacts in scratch during a rebuild. Leave failures explicit."""
    if "-h" in sys.argv or "--help" in sys.argv:
        return entry()
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag, alias, default in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        parser.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(default))
    cfg, _ = parser.parse_known_args()
    src, work, out = [p.resolve() for p in (cfg.i, cfg.w, cfg.o)]
    roots = (src, work, out)
    if len(set(roots)) != 3 or any(a in b.parents for a in roots for b in roots):
        print("Choose disjoint input, work and delivery directories", file=sys.stderr)
        raise SystemExit(2)
    final = out/"result.json"
    try:
        case = _read(src/"case.json")
        partial = dict.fromkeys(_contract(case))
        partial.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Verification pending"],
                       provenance={})
        out.mkdir(parents=True, exist_ok=True)
        if any(p.is_symlink() for p in out.rglob("*")):
            raise ValueError("Refusing linked output paths")
        if rewrite or not final.exists():
            _store(final, partial)
        work.mkdir(parents=True, exist_ok=True)
        hashes = _fingerprints(src)
        _CONTEXT.update(out=out, hashes=hashes)
        receipt = work/(".verified-"+hashlib.sha256(str(out).encode()).hexdigest()[:16]+".json")
        with workflow.scratch(dir=work, prefix="safekeep-") as tmp:
            backup = Path(tmp)
            previous, current = {}, {}
            if rewrite and receipt.is_file():
                previous = _read(receipt)
                current = _fingerprints(out)
                if previous.get("case_id") == case["case_id"] and previous.get("files") and all(
                        current.get(k) == v for k, v in previous["files"].items()):
                    for name in previous["files"]:
                        dest = backup/name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(out/name, dest)
            failure = None
            try:
                code = entry()
            except (SystemExit, Exception) as exc:
                failure = exc
                code = exc.code if isinstance(exc, SystemExit) else 1
            try:
                data = _read(final)
                if data.get("case_id") != case["case_id"] or _fingerprints(src) != hashes:
                    raise ValueError("Input contents or case identifier changed")
                if code and data.get("status") in ("completed", "completed"):
                    data = dict(partial)
                if failure and data.get("status") == "partial":
                    data["uncertainty"] = [str(failure) or type(failure).__name__]
                complete = data.get("status") in ("completed", "completed")
                attest(case, data)
                if (complete and data["status"] not in ("completed", "completed")) or (data.get("uncertainty") and
                        str(data["uncertainty"][0]).startswith("Missing or invalid delivery:")):
                    code = 1
                if not workflow.ACTIVE and not code and data["status"] in ("completed", "completed"):
                    files = _fingerprints(out)
                    files.pop("result.json", None)
                    _store(receipt, dict(case_id=case["case_id"], files=files, findings=data.get("uncertainty", [])))
                elif any(backup.iterdir()):
                    _restore(backup, out, current)
                    data["restored"] = sorted(previous["files"])
                    data["all_present"] = False
                    if "delivery_check.json" in previous["files"]:
                        _store(out/"delivery_check.json", dict(ok=False, case_id=case["case_id"],
                                                               reason="Restored an earlier verified run"))
                _store(final, data)
            except Exception:
                _restore(backup, out, current)
                raise
            if failure:
                raise SystemExit(2)
            return code
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if "partial" in locals() and out.is_dir() and not final.is_symlink():
            partial["uncertainty"] = [str(exc) or type(exc).__name__]
            try:
                _store(final, partial)
            except OSError as err:
                raise SystemExit(ascii(str(err))) from err
        raise SystemExit(2) from exc
    finally:
        _CONTEXT.clear()
