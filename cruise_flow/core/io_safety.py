import sys; sys.dont_write_bytecode = True
"""Filesystem safety, atomic LF writes, multi-encoding text I/O, and YAML parsing."""

import hashlib
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

try:
    import yaml as _pyyaml
    HAS_PYYAML = True
except ImportError:
    _pyyaml = None
    HAS_PYYAML = False


class PathSafetyError(ValueError):
    """Raised when a path escapes its allowed root or traverses a symlink."""


def make_temp_dir(prefix: str = "cmf_") -> Path:
    """Create a unique temporary directory without restricted helper APIs."""
    root = Path(tempfile.gettempdir()).resolve()
    target = root / (prefix + secrets.token_hex(6))
    target.mkdir(parents=True, exist_ok=True)
    return target


def cleanup_temp_dir(path: Union[str, Path]) -> None:
    """Recursively remove a temporary directory created for scratch work."""
    shutil.rmtree(str(path), ignore_errors=True)


def _check_no_null_bytes(raw_path: Union[str, Path]) -> None:
    text = str(raw_path)
    if "\x00" in text:
        raise PathSafetyError("Null byte detected in path: %r" % (text,))


def ensure_no_symlink(path: Union[str, Path], stop_at: Optional[Path] = None) -> None:
    """Reject symlinks at the target path or any parent component down to stop_at."""
    _check_no_null_bytes(path)
    p = Path(path)
    stop_resolved = stop_at.resolve() if stop_at is not None else None
    cur = p
    checked = set()
    while True:
        cur_str = str(cur)
        if cur_str in checked:
            break
        checked.add(cur_str)
        if os.path.islink(cur_str):
            raise PathSafetyError("Symlink rejected: %s" % cur_str)
        if stop_resolved is not None:
            try:
                if cur.exists() and cur.resolve() == stop_resolved:
                    break
            except OSError:
                pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def is_within_root(candidate: Path, root: Path) -> bool:
    """Return True if resolved candidate is equal to or inside resolved root."""
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_resolve_within(
    base_dir: Union[str, Path],
    rel_or_abs: Union[str, Path],
    allow_missing: bool = True,
) -> Path:
    """Resolve a path and guarantee containment inside base_dir with zero symlinks."""
    _check_no_null_bytes(base_dir)
    _check_no_null_bytes(rel_or_abs)
    base_path = Path(base_dir)
    ensure_no_symlink(base_path)
    base_resolved = base_path.resolve()

    raw = Path(rel_or_abs)
    candidate = raw if raw.is_absolute() else (base_resolved / raw)

    # Check every lexical segment under base before resolving so symlink escapes fail.
    if not raw.is_absolute():
        probe = base_resolved
        for part in raw.parts:
            if part in ("", "."):
                continue
            probe = probe / part
            if os.path.islink(str(probe)):
                raise PathSafetyError("Symlink segment rejected: %s" % probe)
    else:
        ensure_no_symlink(candidate, stop_at=base_resolved)

    resolved = candidate.resolve()
    if not is_within_root(resolved, base_resolved):
        raise PathSafetyError(
            "Path escapes allowed root (%s): %s" % (base_resolved, rel_or_abs)
        )
    if os.path.islink(str(candidate)) or os.path.islink(str(resolved)):
        raise PathSafetyError("Symlink target rejected: %s" % candidate)
    if not allow_missing and not resolved.exists():
        raise FileNotFoundError("Required path does not exist: %s" % resolved)
    return resolved


def safe_resolve_input(
    path: Union[str, Path],
    allowed_roots: Optional[Sequence[Path]] = None,
) -> Path:
    """Validate an input file path for symlinks and optional root containment."""
    _check_no_null_bytes(path)
    p = Path(path)
    ensure_no_symlink(p)
    resolved = p.resolve()
    if allowed_roots:
        if not any(is_within_root(resolved, Path(r)) for r in allowed_roots):
            raise PathSafetyError(
                "Input path escapes allowed roots: %s" % resolved
            )
    return resolved


def normalize_lf(text: str) -> str:
    """Convert CRLF and stray CR line endings to canonical LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def atomic_write_bytes(path: Union[str, Path], data: bytes) -> Path:
    """Atomically write raw bytes to path, rejecting symlinks."""
    _check_no_null_bytes(path)
    target = Path(path)
    if os.path.islink(str(target)):
        raise PathSafetyError("Refusing to write through symlink: %s" % target)
    target.parent.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink(target.parent)
    tmp_name = ".%s.tmp.%s" % (target.name, secrets.token_hex(6))
    tmp_path = target.parent / tmp_name
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(target))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def atomic_write_text(path: Union[str, Path], text: str) -> Path:
    """Atomically write UTF-8 no-BOM text with LF line endings."""
    payload = normalize_lf(text).encode("utf-8")
    return atomic_write_bytes(path, payload)


def atomic_write_json(path: Union[str, Path], obj: Any, indent: int = 2) -> Path:
    """Atomically write canonical sorted-key JSON with UTF-8 LF formatting."""
    text = json.dumps(obj, indent=indent, sort_keys=True, ensure_ascii=True) + "\n"
    return atomic_write_text(path, text)


def read_text_multi_encoding(path: Union[str, Path]) -> Tuple[str, str]:
    """Decode text across utf-8-sig, utf-16, gb18030, and utf-8."""
    p = safe_resolve_input(path)
    raw = p.read_bytes()

    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return normalize_lf(raw.decode("utf-16")), "utf-16"
    if raw.startswith(b"\xef\xbb\xbf"):
        return normalize_lf(raw.decode("utf-8-sig")), "utf-8-sig"

    sample = raw[:4096]
    if b"\x00" in sample:
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            try:
                decoded = raw.decode(enc)
                return normalize_lf(decoded), enc
            except UnicodeDecodeError:
                continue

    for enc in ("utf-8", "gb18030", "utf-8-sig"):
        try:
            decoded = raw.decode(enc)
            return normalize_lf(decoded), enc
        except UnicodeDecodeError:
            continue

    raise UnicodeDecodeError(
        "multi-encoding", raw[:64], 0, min(len(raw), 64),
        "Unable to decode %s using utf-8-sig, utf-16, gb18030, or utf-8" % p
    )


def sha256_text(text: str) -> str:
    """Return canonical SHA-256 hex digest of LF-normalized UTF-8 text."""
    return hashlib.sha256(normalize_lf(text).encode("utf-8")).hexdigest()


def sha256_file(path: Union[str, Path], canonical_text: bool = False) -> str:
    """Return SHA-256 hex digest of a file (optionally LF-normalized text)."""
    p = safe_resolve_input(path)
    if canonical_text:
        text, _ = read_text_multi_encoding(p)
        return sha256_text(text)
    h = hashlib.sha256()
    with open(str(p), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_yaml_scalar(token: str) -> Any:
    val = token.strip()
    if not val or val in ("null", "Null", "NULL", "~"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",")]
    try:
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        pass
    return val


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_yaml_stdlib(text: str) -> Any:
    """Minimal pure-stdlib YAML subset parser for resources.yaml files."""
    lines = []
    for raw_line in normalize_lf(text).split("\n"):
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    if not lines:
        return {}

    def parse_block(start: int, base_indent: int) -> Tuple[Any, int]:
        if lines[start][1].startswith("- "):
            arr = []
            idx = start
            while idx < len(lines) and lines[idx][0] == base_indent and lines[idx][1].startswith("- "):
                item_text = lines[idx][1][2:].strip()
                idx += 1
                if not item_text:
                    if idx < len(lines) and lines[idx][0] > base_indent:
                        nested, idx = parse_block(idx, lines[idx][0])
                        arr.append(nested)
                    else:
                        arr.append(None)
                elif ":" in item_text and not (
                    item_text.startswith('"') or item_text.startswith("'")
                ):
                    k, v = item_text.split(":", 1)
                    obj = {k.strip(): _parse_yaml_scalar(v) if v.strip() else None}
                    if idx < len(lines) and lines[idx][0] > base_indent:
                        extra, idx = parse_block(idx, lines[idx][0])
                        if isinstance(extra, dict):
                            obj.update(extra)
                    arr.append(obj)
                else:
                    arr.append(_parse_yaml_scalar(item_text))
            return arr, idx

        mapping = {}
        idx = start
        while idx < len(lines) and lines[idx][0] == base_indent:
            content = lines[idx][1]
            if content.startswith("- "):
                break
            if ":" not in content:
                idx += 1
                continue
            key, rest = content.split(":", 1)
            key = key.strip().strip("'\"")
            rest = rest.strip()
            idx += 1
            if rest:
                mapping[key] = _parse_yaml_scalar(rest)
            elif idx < len(lines) and lines[idx][0] > base_indent:
                child, idx = parse_block(idx, lines[idx][0])
                mapping[key] = child
            else:
                mapping[key] = None
        return mapping, idx

    parsed, _ = parse_block(0, lines[0][0])
    return parsed


def load_yaml_file(path: Union[str, Path]) -> Tuple[Any, str]:
    """Load YAML using PyYAML if available, falling back to pure stdlib."""
    text, _ = read_text_multi_encoding(path)
    if HAS_PYYAML and _pyyaml is not None:
        data = _pyyaml.safe_load(text)
        return (data if data is not None else {}), "pyyaml"
    return _parse_yaml_stdlib(text), "stdlib"


def load_json_file(path: Union[str, Path]) -> Any:
    """Load JSON file with multi-encoding decoding and symlink safety."""
    text, _ = read_text_multi_encoding(path)
    return json.loads(text)
