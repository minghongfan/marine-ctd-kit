import sys; sys.dont_write_bytecode = True
"""Core package for transect-svg-sync: marine hydrography SVG synchronization."""

__version__ = "1.0.0"
SKILL_NAME = "transect-svg-sync"

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

__all__ = [
    "__version__",
    "SKILL_NAME",
    "SVG_NS",
    "XLINK_NS",
]
