import sys; sys.dont_write_bytecode = True
"""Core package for buoy-table-scrub (Q01 marine telemetry scrubbing skill)."""

from core.encoding_sniff import (
    PathSecurityError,
    atomic_write_bytes,
    atomic_write_text,
    detect_delimiter,
    ensure_safe_path,
    isolated_tempdir,
    load_table,
    make_isolated_tempdir,
    open_readonly_sqlite,
    profile_table,
    sha256_bytes,
    sha256_file,
    sniff_encoding,
)
from core.cell_lineage import (
    DEFAULT_NUMERIC_SENTINELS,
    DEFAULT_TEXT_SENTINELS,
    LEDGER_FILENAMES,
    SUPPORTED_DEDUP_POLICIES,
    UnitConversionError,
    convert_decimal_unit,
    format_decimal,
    parse_decimal_exact,
    run_scrub_pipeline,
    verify_scrub_outputs,
)
from core.contract import (
    DEFAULT_RESOURCES_PATHS,
    discover_harbor_inputs,
    evaluate_output_contract,
    finalize_contract,
    parse_yaml_with_fallback,
)

__version__ = "1.0.0"

__all__ = [
    "DEFAULT_NUMERIC_SENTINELS",
    "DEFAULT_RESOURCES_PATHS",
    "DEFAULT_TEXT_SENTINELS",
    "LEDGER_FILENAMES",
    "PathSecurityError",
    "SUPPORTED_DEDUP_POLICIES",
    "UnitConversionError",
    "__version__",
    "atomic_write_bytes",
    "atomic_write_text",
    "convert_decimal_unit",
    "detect_delimiter",
    "discover_harbor_inputs",
    "ensure_safe_path",
    "evaluate_output_contract",
    "finalize_contract",
    "format_decimal",
    "isolated_tempdir",
    "load_table",
    "make_isolated_tempdir",
    "open_readonly_sqlite",
    "parse_decimal_exact",
    "parse_yaml_with_fallback",
    "profile_table",
    "run_scrub_pipeline",
    "sha256_bytes",
    "sha256_file",
    "sniff_encoding",
    "verify_scrub_outputs",
]
