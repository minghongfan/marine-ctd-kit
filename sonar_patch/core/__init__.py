import sys; sys.dont_write_bytecode = True
"""Core package for sonar-slide-patch (Marine Biogeochemistry & CTD Hydrography OOXML patcher)."""

import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

SKILL_NAME = "sonar-slide-patch"
SKILL_VERSION = "1.0.0"


def probe_optional_libraries() -> Dict[str, bool]:
    """Detect optional third-party libraries safely without failing in pure stdlib Python."""
    availability: Dict[str, bool] = {}
    for mod_name in ("pptx", "openpyxl", "lxml", "yaml"):
        try:
            __import__(mod_name)
            availability[mod_name] = True
        except ImportError:
            availability[mod_name] = False
    return availability


def make_safe_tempdir(prefix: str = "sonar_patch_") -> Path:
    """Create an isolated temporary directory using stdlib gettempdir + CSPRNG token."""
    base = Path(tempfile.gettempdir()).resolve()
    candidate = base / (prefix + secrets.token_hex(6))
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def cleanup_tempdir(path: Optional[Path]) -> None:
    """Remove a temporary directory safely without raising on partial cleanup."""
    if path is not None and path.exists():
        shutil.rmtree(str(path), ignore_errors=True)


def normalize_lf(text: str) -> str:
    """Normalize line endings to LF only."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def atomic_write_bytes(target: Path, payload: bytes) -> None:
    """Atomically write raw bytes to target via sibling temp file and os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / (".tmp_" + target.name + "_" + secrets.token_hex(6))
    try:
        with open(str(tmp_path), "wb") as fh:
            fh.write(payload)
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


def atomic_write_text(target: Path, text: str) -> None:
    """Atomically write UTF-8 (no BOM) LF-normalized text."""
    atomic_write_bytes(target, normalize_lf(text).encode("utf-8"))


def normalize_value_str(value: Any) -> str:
    """Convert a value to its canonical string representation before matching or serialization."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


__all__ = [
    "SKILL_NAME",
    "SKILL_VERSION",
    "probe_optional_libraries",
    "make_safe_tempdir",
    "cleanup_tempdir",
    "normalize_lf",
    "atomic_write_bytes",
    "atomic_write_text",
    "normalize_value_str",
]
