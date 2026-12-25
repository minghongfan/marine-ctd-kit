import sys; sys.dont_write_bytecode = True
"""Core package for ctd-stat-verify: marine biogeochemistry and CTD hydrography statistical verification."""

from typing import Any, Dict

__version__ = "1.0.0"
SKILL_NAME = "ctd-stat-verify"


def runtime_capabilities() -> Dict[str, Any]:
    """Report optional third-party libraries available at runtime without requiring them."""
    caps: Dict[str, Any] = {
        "python_version": "%d.%d.%d" % (
            sys.version_info.major,
            sys.version_info.minor,
            sys.version_info.micro,
        ),
        "stdlib_ready": True,
        "optional_packages": {},
    }
    for mod_name in ("numpy", "scipy", "matplotlib", "yaml", "pandas"):
        try:
            mod = __import__(mod_name)
            caps["optional_packages"][mod_name] = getattr(mod, "__version__", "available")
        except ImportError:
            caps["optional_packages"][mod_name] = None
    return caps
