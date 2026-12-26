import sys; sys.dont_write_bytecode = True
"""Exact Decimal unit conversions, true-zero/sentinel isolation, PK deduplication,
4-ledger emission, and deterministic double-run replay verification.
"""

import csv
import gc
import io
import json
import subprocess
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from core.encoding_sniff import (
    atomic_write_csv_stream,
    atomic_write_text,
    ensure_safe_path,
    isolated_tempdir,
    load_table,
    sha256_file,
    stream_audit_utf8_lf_sha256,
)


class UnitConversionError(ValueError):
    """Raised when an unsupported or incompatible marine unit conversion is requested."""


LEDGER_FILENAMES = (
    "raw_snapshot.csv",
    "cleaned.csv",
    "row_quality.csv",
    "cell_changelog.csv",
)

SUPPORTED_DEDUP_POLICIES = (
    "retain_with_flag",
    "keep_first",
    "keep_last",
    "keep_most_complete",
)

DEFAULT_TEXT_SENTINELS = frozenset(
    {"na", "n/a", "nan", "null", "none", ".", "--", "---", "n.a.", "missing"}
)

DEFAULT_NUMERIC_SENTINELS = (
    Decimal("-999"),
    Decimal("-9999"),
    Decimal("9999"),
    Decimal("-99.9"),
    Decimal("99999"),
)

# Canonical alias map (normalized lower/trimmed -> canonical symbol).
_UNIT_ALIASES = {
    "pa": "Pa",
    "hpa": "hPa",
    "kpa": "kPa",
    "dbar": "dbar",
    "bar": "bar",
    "mpa": "MPa",
    "c": "degC",
    "degc": "degC",
    "\u00b0c": "degC",
    "celsius": "degC",
    "k": "K",
    "kelvin": "K",
    "f": "degF",
    "degf": "degF",
    "\u00b0f": "degF",
    "fahrenheit": "degF",
    "g/l": "g/L",
    "mg/l": "mg/L",
    "ug/l": "ug/L",
    "\u00b5g/l": "ug/L",
    "\u03bcg/l": "ug/L",
    "ng/l": "ng/L",
    "umol/l": "umol/L",
    "\u00b5mol/l": "umol/L",
    "\u03bcmol/l": "umol/L",
    "mmol/m3": "mmol/m3",
    "mmol/m^3": "mmol/m3",
    "mmol/m\u00b3": "mmol/m3",
    "mmol/l": "mmol/L",
    "ml/l": "mL/L",
    "m/s": "m/s",
    "cm/s": "cm/s",
    "mm/s": "mm/s",
    "kn": "kn",
    "kt": "kn",
    "knots": "kn",
    "m": "m",
    "km": "km",
    "cm": "cm",
    "mm": "mm",
    "s/m": "S/m",
    "ms/cm": "mS/cm",
    "us/cm": "uS/cm",
    "\u00b5s/cm": "uS/cm",
    "\u03bcs/cm": "uS/cm",
}

# Exact linear scale factors to each physical dimension's SI base unit.
_LINEAR_GROUPS = {
    "pressure": {
        "Pa": Decimal("1"),
        "hPa": Decimal("100"),
        "kPa": Decimal("1000"),
        "dbar": Decimal("10000"),
        "bar": Decimal("100000"),
        "MPa": Decimal("1000000"),
    },
    "mass_conc": {
        "ng/L": Decimal("0.000000001"),
        "ug/L": Decimal("0.000001"),
        "mg/L": Decimal("0.001"),
        "g/L": Decimal("1"),
    },
    "o2_molar_vol": {
        "umol/L": Decimal("1"),
        "mmol/m3": Decimal("1"),
        "mmol/L": Decimal("1000"),
        "mL/L": Decimal("44.6596"),
    },
    "velocity": {
        "mm/s": Decimal("0.001"),
        "cm/s": Decimal("0.01"),
        "m/s": Decimal("1"),
        "kn": Decimal("1852") / Decimal("3600"),
    },
    "length": {
        "mm": Decimal("0.001"),
        "cm": Decimal("0.01"),
        "m": Decimal("1"),
        "km": Decimal("1000"),
    },
    "conductivity": {
        "uS/cm": Decimal("0.0001"),
        "mS/cm": Decimal("0.1"),
        "S/m": Decimal("1"),
    },
}

_O2_MOLAR_MASS_G_PER_MOL = Decimal("31.9988")
_KELVIN_OFFSET = Decimal("273.15")
_DEFAULT_NON_TERMINATING_QUANTIZE = Decimal("0.000001")


def canonicalize_unit(unit: str) -> str:
    """Normalize a marine unit symbol into its canonical registry key."""
    key = unit.strip().lower()
    if key not in _UNIT_ALIASES:
        raise UnitConversionError("Unsupported unit symbol: " + repr(unit))
    return _UNIT_ALIASES[key]


def parse_decimal_exact(raw: str) -> Optional[Decimal]:
    """Parse a finite Decimal directly from string without float intermediates."""
    s = raw.strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def format_decimal(value: Decimal, quantize_exp: Optional[str] = None) -> str:
    """Format a Decimal canonically without scientific notation or '-0' artifacts."""
    d = value
    if quantize_exp is not None:
        d = d.quantize(Decimal(quantize_exp), rounding=ROUND_HALF_EVEN)
    if d == Decimal("0"):
        return "0"
    rendered = format(d, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if rendered in ("-0", "+0", ""):
        return "0"
    return rendered


def _find_linear_group(unit: str) -> Optional[str]:
    for grp_name, mapping in _LINEAR_GROUPS.items():
        if unit in mapping:
            return grp_name
    return None


def _exact_div_or_quantize(
    numerator: Decimal,
    denominator: Decimal,
    quantize_exp: Optional[str],
) -> Decimal:
    """Divide with 28-digit Decimal precision; quantize non-terminating expansions cleanly."""
    with localcontext() as ctx:
        ctx.prec = 28
        quotient = numerator / denominator
    if quantize_exp is not None:
        return quotient.quantize(Decimal(quantize_exp), rounding=ROUND_HALF_EVEN)
    # Check if exact multiplication recovers numerator cleanly with <= 12 decimal places.
    rendered = format(quotient, "f")
    if "." in rendered:
        frac = rendered.split(".", 1)[1].rstrip("0")
        if len(frac) > 12:
            return quotient.quantize(_DEFAULT_NON_TERMINATING_QUANTIZE, rounding=ROUND_HALF_EVEN)
    return quotient


def convert_decimal_unit(
    value: Union[Decimal, str],
    unit_from: Optional[str] = None,
    unit_to: Optional[str] = None,
    linear: Optional[Dict[str, Any]] = None,
    quantize: Optional[str] = None,
) -> Decimal:
    """Convert a measurement using exact Decimal arithmetic (never float)."""
    dec_val = value if isinstance(value, Decimal) else parse_decimal_exact(str(value))
    if dec_val is None:
        raise UnitConversionError("Non-numeric value cannot be converted: " + repr(value))

    if linear is not None:
        scale = parse_decimal_exact(str(linear.get("scale", "1")))
        offset = parse_decimal_exact(str(linear.get("offset", "0")))
        if scale is None or offset is None:
            raise UnitConversionError("Invalid linear rule scale/offset: " + repr(linear))
        with localcontext() as ctx:
            ctx.prec = 28
            out = dec_val * scale + offset
        if quantize is not None:
            out = out.quantize(Decimal(quantize), rounding=ROUND_HALF_EVEN)
        return Decimal("0") if out == Decimal("0") else out

    if not unit_from or not unit_to:
        raise UnitConversionError("Both unit_from and unit_to are required unless linear is provided.")

    src = canonicalize_unit(unit_from)
    dst = canonicalize_unit(unit_to)
    if src == dst:
        res = dec_val.quantize(Decimal(quantize), rounding=ROUND_HALF_EVEN) if quantize else dec_val
        return Decimal("0") if res == Decimal("0") else res

    # Temperature affine conversions.
    temp_units = ("degC", "K", "degF")
    if src in temp_units and dst in temp_units:
        with localcontext() as ctx:
            ctx.prec = 28
            if src == "degC" and dst == "K":
                out = dec_val + _KELVIN_OFFSET
            elif src == "K" and dst == "degC":
                out = dec_val - _KELVIN_OFFSET
            elif src == "degC" and dst == "degF":
                out = (dec_val * Decimal("9")) / Decimal("5") + Decimal("32")
            elif src == "degF" and dst == "degC":
                out = _exact_div_or_quantize((dec_val - Decimal("32")) * Decimal("5"), Decimal("9"), quantize)
                return Decimal("0") if out == Decimal("0") else out
            elif src == "degF" and dst == "K":
                deg_c = _exact_div_or_quantize((dec_val - Decimal("32")) * Decimal("5"), Decimal("9"), None)
                out = deg_c + _KELVIN_OFFSET
                if quantize is None:
                    frac = format(out, "f").split(".")[1].rstrip("0") if "." in format(out, "f") else ""
                    if len(frac) > 12:
                        out = out.quantize(_DEFAULT_NON_TERMINATING_QUANTIZE, rounding=ROUND_HALF_EVEN)
            else:  # K -> degF
                out = ((dec_val - _KELVIN_OFFSET) * Decimal("9")) / Decimal("5") + Decimal("32")
        if quantize is not None:
            out = out.quantize(Decimal(quantize), rounding=ROUND_HALF_EVEN)
        return Decimal("0") if out == Decimal("0") else out

    # Same linear SI group (e.g., dbar <-> MPa, mg/L <-> ug/L, mL/L <-> umol/L, cm/s <-> m/s).
    src_grp = _find_linear_group(src)
    dst_grp = _find_linear_group(dst)
    if src_grp is not None and src_grp == dst_grp:
        # Handle knot with exact rational numerator/denominator cleanly.
        if src == "kn" or dst == "kn":
            # Convert via exact m/s rational.
            if src == "kn":
                base_num = dec_val * Decimal("1852")
                base_den = Decimal("3600")
            else:
                base_num = dec_val * _LINEAR_GROUPS["velocity"][src]
                base_den = Decimal("1")
            if dst == "kn":
                out = _exact_div_or_quantize(base_num * Decimal("3600"), base_den * Decimal("1852"), quantize)
            else:
                out = _exact_div_or_quantize(base_num, base_den * _LINEAR_GROUPS["velocity"][dst], quantize)
            return Decimal("0") if out == Decimal("0") else out

        src_factor = _LINEAR_GROUPS[src_grp][src]
        dst_factor = _LINEAR_GROUPS[dst_grp][dst]
        out = _exact_div_or_quantize(dec_val * src_factor, dst_factor, quantize)
        return Decimal("0") if out == Decimal("0") else out

    # Cross-group Dissolved Oxygen conversion between mass_conc (mg/L, g/L, ug/L) and o2_molar_vol (umol/L, mmol/m3, mL/L).
    if {src_grp, dst_grp} == {"mass_conc", "o2_molar_vol"}:
        if src_grp == "mass_conc":
            # Convert src -> mg/L -> umol/L (via O2 molar mass 31.9988 g/mol) -> dst.
            mg_per_l = _exact_div_or_quantize(
                dec_val * _LINEAR_GROUPS["mass_conc"][src], Decimal("0.001"), None
            )
            umol_num = mg_per_l * Decimal("1000")
            umol_den = _O2_MOLAR_MASS_G_PER_MOL * _LINEAR_GROUPS["o2_molar_vol"][dst]
            out = _exact_div_or_quantize(umol_num, umol_den, quantize)
            return Decimal("0") if out == Decimal("0") else out
        else:
            # Convert src -> umol/L -> mg/L -> dst.
            umol_l = dec_val * _LINEAR_GROUPS["o2_molar_vol"][src]
            g_per_l = umol_l * _O2_MOLAR_MASS_G_PER_MOL * Decimal("0.000001")
            out = _exact_div_or_quantize(g_per_l, _LINEAR_GROUPS["mass_conc"][dst], quantize)
            return Decimal("0") if out == Decimal("0") else out

    raise UnitConversionError(
        "Incompatible unit conversion from %r (%s) to %r (%s)." % (unit_from, src_grp, unit_to, dst_grp)
    )


def _decimal_percentile(sorted_vals: Sequence[Decimal], pct: Decimal) -> Decimal:
    """Compute linear-interpolated percentile using exact Decimal arithmetic."""
    n = len(sorted_vals)
    if n == 0:
        raise ValueError("Cannot compute percentile of empty sequence.")
    if n == 1:
        return sorted_vals[0]
    with localcontext() as ctx:
        ctx.prec = 28
        pos = (pct / Decimal("100")) * Decimal(n - 1)
        lower_idx = int(pos)
        upper_idx = min(lower_idx + 1, n - 1)
        frac = pos - Decimal(lower_idx)
        return sorted_vals[lower_idx] + frac * (sorted_vals[upper_idx] - sorted_vals[lower_idx])


def _decimal_median(sorted_vals: Sequence[Decimal]) -> Decimal:
    return _decimal_percentile(sorted_vals, Decimal("50"))


def _compute_column_outlier_stats(values: Sequence[Decimal]) -> Dict[str, Any]:
    """Compute Tukey 1.5xIQR fences and Modified-Z median/MAD using exact Decimal."""
    if len(values) < 4:
        return {"count": len(values), "tukey_active": False, "mod_z_active": False}
    sv = sorted(values)
    q1 = _decimal_percentile(sv, Decimal("25"))
    q3 = _decimal_percentile(sv, Decimal("75"))
    iqr = q3 - q1
    med = _decimal_median(sv)
    abs_devs = sorted(abs(v - med) for v in sv)
    mad = _decimal_median(abs_devs)

    tukey_active = iqr > Decimal("0")
    mod_z_active = mad > Decimal("0")
    return {
        "count": len(sv),
        "q1": q1,
        "q3": q3,
        "iqr": iqr,
        "tukey_low": (q1 - Decimal("1.5") * iqr) if tukey_active else None,
        "tukey_high": (q3 + Decimal("1.5") * iqr) if tukey_active else None,
        "tukey_active": tukey_active,
        "median": med,
        "mad": mad,
        "mod_z_active": mod_z_active,
    }


def _csv_string(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Serialize table to canonical UTF-8 CSV with strict LF line endings."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(list(headers))
    for row in rows:
        writer.writerow(list(row))
    return buf.getvalue()


def _parse_sentinel_sets(spec: Dict[str, Any], headers: Sequence[str]) -> Tuple[Dict[str, Set[str]], Dict[str, List[Decimal]], List[str]]:
    """Build per-column text and numeric sentinel sets while protecting true zero."""
    warnings = []  # type: List[str]
    global_extra = spec.get("global_sentinels", [])
    per_col_cfg = spec.get("column_sentinels", {})

    text_map = {}  # type: Dict[str, Set[str]]
    num_map = {}  # type: Dict[str, List[Decimal]]

    for col in headers:
        tset = set(DEFAULT_TEXT_SENTINELS)
        nlist = list(DEFAULT_NUMERIC_SENTINELS)
        combined = list(global_extra) + list(per_col_cfg.get(col, []))
        for item in combined:
            s = str(item).strip()
            if not s:
                continue
            dec = parse_decimal_exact(s)
            if dec is not None:
                if dec == Decimal("0"):
                    warnings.append(
                        "Ignored attempt to configure 0 as sentinel on column '%s'; true zero is protected." % col
                    )
                    continue
                if dec not in nlist:
                    nlist.append(dec)
            else:
                tset.add(s.lower())
        text_map[col] = tset
        num_map[col] = nlist
    return text_map, num_map, warnings


def _render_reproduce_script(
    spec: Dict[str, Any],
    source_path: Path,
    skill_root: Path,
) -> str:
    """Generate a self-contained deterministic reproduce.py script."""
    embedded_spec = json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=True)
    script_lines = [
        "import sys; sys.dont_write_bytecode = True",
        '"""Deterministic replay script generated by buoy-table-scrub."""',
        "",
        "import argparse",
        "import json",
        "from pathlib import Path",
        "",
        "SKILL_ROOT = Path(" + repr(str(skill_root.resolve())) + ")",
        "DEFAULT_SOURCE = Path(" + repr(str(source_path.resolve())) + ")",
        "EMBEDDED_SPEC = json.loads(" + repr(embedded_spec) + ")",
        "",
        "",
        "def main(argv=None):",
        '    parser = argparse.ArgumentParser(description="Replay buoy-table-scrub deterministically.")',
        '    parser.add_argument("--out-dir", required=True, help="Target directory for replay ledgers.")',
        '    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="Override source table path.")',
        '    parser.add_argument("--skill-root", default=str(SKILL_ROOT), help="Path to buoy-table-scrub root.")',
        "    args = parser.parse_args(argv)",
        "",
        "    root = Path(args.skill_root).resolve()",
        "    if str(root) not in sys.path:",
        "        sys.path.insert(0, str(root))",
        "",
        "    from core.cell_lineage import run_scrub_pipeline",
        "",
        "    spec = dict(EMBEDDED_SPEC)",
        "    spec['source_path'] = str(Path(args.source).resolve())",
        "    report = run_scrub_pipeline(",
        "        source_path=Path(args.source).resolve(),",
        "        out_dir=Path(args.out_dir).resolve(),",
        "        spec=spec,",
        "        emit_reproduce=False,",
        "        run_double_check=False,",
        "    )",
        '    print(json.dumps({"ledger_sha256": report["ledger_sha256"], "rows_in": report["rows_in"], "rows_cleaned": report["rows_cleaned"]}, sort_keys=True))',
        "    return 0",
        "",
        "",
        'if __name__ == "__main__":',
        "    raise SystemExit(main())",
        "",
    ]
    return "\n".join(script_lines)


def run_scrub_pipeline(
    source_path: Union[str, Path],
    out_dir: Union[str, Path],
    spec: Optional[Dict[str, Any]] = None,
    allowed_input_root: Optional[Union[str, Path]] = None,
    allowed_output_root: Optional[Union[str, Path]] = None,
    emit_reproduce: bool = True,
    run_double_check: bool = True,
) -> Dict[str, Any]:
    """Execute full deterministic marine table scrub and emit 4 auditable CSV ledgers."""
    cfg = dict(spec or {})
    src_resolved = ensure_safe_path(
        source_path, allowed_root=allowed_input_root, must_exist=True, allow_dir=False
    )
    out_resolved = ensure_safe_path(
        out_dir, allowed_root=allowed_output_root, must_exist=False, allow_dir=True
    )
    out_resolved.mkdir(parents=True, exist_ok=True)

    table_name = cfg.get("table")
    delimiter_override = cfg.get("delimiter")
    table = load_table(
        src_resolved,
        table_name=table_name,
        allowed_root=allowed_input_root,
        delimiter_override=delimiter_override,
    )
    headers = list(table["headers"])
    raw_rows = list(table["rows"])
    warnings = list(table.get("warnings", []))

    if table["encoding"] not in ("utf-8", "sqlite3"):
        warnings.append(
            "Source encoding '%s' normalized to UTF-8 (no BOM) with LF line endings."
            % table["encoding"]
        )

    dedup_policy = str(cfg.get("dedup_policy", "retain_with_flag"))
    if dedup_policy not in SUPPORTED_DEDUP_POLICIES:
        raise ValueError(
            "Unsupported dedup_policy %r; expected one of %s"
            % (dedup_policy, ", ".join(SUPPORTED_DEDUP_POLICIES))
        )

    pk_cols = list(cfg.get("primary_key", []))
    for pkc in pk_cols:
        if pkc not in headers:
            raise ValueError("Primary key column %r not present in source headers: %s" % (pkc, headers))

    unit_rules = dict(cfg.get("unit_conversions", {}))
    rename_map = dict(cfg.get("column_renames", {}))
    bounds_cfg = dict(cfg.get("bounds", {}))
    numeric_cols_cfg = set(cfg.get("numeric_columns", []))
    numeric_cols_cfg.update(unit_rules.keys())
    numeric_cols_cfg.update(bounds_cfg.keys())

    # Auto-detect numeric columns if not explicitly provided in spec.
    if not cfg.get("numeric_columns"):
        for ci, h in enumerate(headers):
            if h in pk_cols:
                continue
            valid_n = 0
            num_sent_n = 0
            non_blank_non_sent = 0
            col_extra_num_sents = []  # type: List[Decimal]
            for item in list(cfg.get("column_sentinels", {}).get(h, [])):
                sd = parse_decimal_exact(str(item))
                if sd is not None and sd != Decimal("0"):
                    col_extra_num_sents.append(sd)
            all_ns = list(DEFAULT_NUMERIC_SENTINELS) + col_extra_num_sents
            for r in raw_rows:
                v = r[ci].strip() if ci < len(r) else ""
                if not v or v.lower() in DEFAULT_TEXT_SENTINELS:
                    continue
                d = parse_decimal_exact(v)
                if d is not None and any(d == sn for sn in all_ns):
                    num_sent_n += 1
                    continue
                non_blank_non_sent += 1
                if d is not None:
                    valid_n += 1
            if col_extra_num_sents or num_sent_n > 0:
                numeric_cols_cfg.add(h)
            elif non_blank_non_sent > 0 and (valid_n / float(non_blank_non_sent)) >= 0.70:
                numeric_cols_cfg.add(h)

    text_sentinels, num_sentinels, sent_warnings = _parse_sentinel_sets(cfg, headers)
    warnings.extend(sent_warnings)

    # Determine output column names (renaming target column if specified in unit_rules or column_renames).
    out_headers = []  # type: List[str]
    for h in headers:
        rule = unit_rules.get(h, {})
        target_name = rule.get("target_column") or rename_map.get(h) or h
        out_headers.append(str(target_name))

    col_index = {h: i for i, h in enumerate(headers)}
    pk_indices = [col_index[c] for c in pk_cols]

    # Pass 1: Clean cells, isolate true zeros vs sentinels/blanks, record cell changelog.
    cleaned_rows_all = []  # type: List[List[str]]
    cleaned_decimals = []  # type: List[Dict[str, Decimal]]
    row_missing_cols = []  # type: List[List[str]]
    row_invalid_sent_cols = []  # type: List[List[str]]
    row_true_zero_cols = []  # type: List[List[str]]
    changelog_rows = []  # type: List[List[str]]
    row_pks = []  # type: List[str]
    row_pk_missing = []  # type: List[bool]

    sentinel_count = 0
    invalid_count = 0
    blank_count = 0
    true_zero_count = 0
    unit_convert_count = 0

    for r_idx, raw_row in enumerate(raw_rows, start=1):
        c_row = []  # type: List[str]
        dec_map = {}  # type: Dict[str, Decimal]
        miss_cols = []  # type: List[str]
        inv_cols = []  # type: List[str]
        tz_cols = []  # type: List[str]

        # Provisional primary key using trimmed raw key cells (after blank/sentinel check below).
        raw_pk_parts = [raw_row[i].strip() if i < len(raw_row) else "" for i in pk_indices]
        prov_pk = "|".join(raw_pk_parts) if pk_indices else ("row_%04d" % r_idx)

        for c_idx, h in enumerate(headers):
            out_col = out_headers[c_idx]
            raw_val = raw_row[c_idx] if c_idx < len(raw_row) else ""
            stripped = raw_val.strip()

            if stripped == "":
                c_row.append("")
                miss_cols.append(out_col)
                blank_count += 1
                continue

            if stripped.lower() in text_sentinels[h]:
                c_row.append("")
                inv_cols.append(out_col)
                sentinel_count += 1
                changelog_rows.append(
                    [str(r_idx), prov_pk, out_col, raw_val, "", "sentinel_to_blank", "", "", "text_sentinel"]
                )
                continue

            is_num_col = h in numeric_cols_cfg
            if is_num_col:
                dec = parse_decimal_exact(stripped)
                if dec is None:
                    c_row.append("")
                    inv_cols.append(out_col)
                    invalid_count += 1
                    changelog_rows.append(
                        [str(r_idx), prov_pk, out_col, raw_val, "", "invalid_to_blank", "", "", "numeric_parse_error"]
                    )
                    continue

                if any(dec == ns for ns in num_sentinels[h]):
                    c_row.append("")
                    inv_cols.append(out_col)
                    sentinel_count += 1
                    changelog_rows.append(
                        [str(r_idx), prov_pk, out_col, raw_val, "", "sentinel_to_blank", "", "", "numeric_sentinel"]
                    )
                    continue

                is_zero = dec == Decimal("0")
                if is_zero:
                    tz_cols.append(out_col)
                    true_zero_count += 1

                if h in unit_rules:
                    ur = unit_rules[h]
                    u_from = ur.get("from")
                    u_to = ur.get("to")
                    lin = ur.get("linear")
                    quant = ur.get("quantize")
                    conv = convert_decimal_unit(dec, unit_from=u_from, unit_to=u_to, linear=lin, quantize=quant)
                    cleaned_str = format_decimal(conv, quantize_exp=None)
                    c_row.append(cleaned_str)
                    dec_map[out_col] = conv
                    unit_convert_count += 1
                    rule_label = "decimal_linear" if lin is not None else "decimal_unit_convert"
                    if is_zero:
                        rule_label = rule_label + "|true_zero_preserved"
                    changelog_rows.append(
                        [
                            str(r_idx),
                            prov_pk,
                            out_col,
                            raw_val,
                            cleaned_str,
                            "unit_convert",
                            str(u_from or ""),
                            str(u_to or ""),
                            rule_label,
                        ]
                    )
                else:
                    cleaned_str = format_decimal(dec)
                    c_row.append(cleaned_str)
                    dec_map[out_col] = Decimal("0") if is_zero else dec
                    if is_zero:
                        action = "zero_normalize" if stripped.startswith("-") else "true_zero_preserved"
                        rule_lbl = "negative_zero_canonicalize" if stripped.startswith("-") else "true_zero_guard"
                        changelog_rows.append(
                            [str(r_idx), prov_pk, out_col, raw_val, cleaned_str, action, "", "", rule_lbl]
                        )
                    elif raw_val != cleaned_str:
                        changelog_rows.append(
                            [str(r_idx), prov_pk, out_col, raw_val, cleaned_str, "numeric_canonicalize", "", "", "decimal_format"]
                        )
            else:
                c_row.append(stripped)
                if raw_val != stripped:
                    changelog_rows.append(
                        [str(r_idx), prov_pk, out_col, raw_val, stripped, "whitespace_trim", "", "", "strip_whitespace"]
                    )

        # Compute cleaned primary key for deduplication.
        if pk_indices:
            c_pk_parts = [c_row[i] for i in pk_indices]
            pk_is_missing = any(part == "" for part in c_pk_parts)
            pk_val = "" if pk_is_missing else "|".join(c_pk_parts)
        else:
            pk_is_missing = False
            pk_val = "row_%04d" % r_idx

        cleaned_rows_all.append(c_row)
        cleaned_decimals.append(dec_map)
        row_missing_cols.append(miss_cols)
        row_invalid_sent_cols.append(inv_cols)
        row_true_zero_cols.append(tz_cols)
        row_pks.append(pk_val)
        row_pk_missing.append(pk_is_missing)

    # Pass 2: Explicit primary-key deduplication & exact vs conflicting duplicate detection.
    pk_groups = {}  # type: Dict[str, List[int]]
    pk_order = []  # type: List[str]
    for idx in range(len(cleaned_rows_all)):
        if row_pk_missing[idx]:
            continue
        k = row_pks[idx]
        if k not in pk_groups:
            pk_groups[k] = []
            pk_order.append(k)
        pk_groups[k].append(idx)

    duplicate_status = ["unique"] * len(cleaned_rows_all)
    pk_group_labels = [""] * len(cleaned_rows_all)
    kept_flags = [True] * len(cleaned_rows_all)

    missing_pk_rows = [i + 1 for i, m in enumerate(row_pk_missing) if m]
    if missing_pk_rows:
        for i in missing_pk_rows:
            duplicate_status[i - 1] = "pk_missing"
        warnings.append(
            "Detected %d row(s) with missing primary key value(s): row_index=%s."
            % (len(missing_pk_rows), ",".join(str(x) for x in missing_pk_rows[:10]))
        )

    exact_dup_groups = 0
    conflict_dup_groups = 0
    dropped_rows_count = 0
    group_counter = 0

    for k in pk_order:
        indices = pk_groups[k]
        if len(indices) == 1:
            continue
        group_counter += 1
        grp_label = "pk_%04d" % group_counter
        distinct_payloads = {tuple(cleaned_rows_all[i]) for i in indices}
        is_conflict = len(distinct_payloads) > 1
        if is_conflict:
            conflict_dup_groups += 1
            warnings.append(
                "Conflicting primary-key duplicate detected for key %r (%s, rows=%s); policy=%s."
                % (k, grp_label, ",".join(str(i + 1) for i in indices), dedup_policy)
            )
        else:
            exact_dup_groups += 1

        if dedup_policy == "retain_with_flag":
            status_tok = "pk_conflict_flagged" if is_conflict else "exact_duplicate_flagged"
            for i in indices:
                pk_group_labels[i] = grp_label
                duplicate_status[i] = status_tok
                kept_flags[i] = True
        else:
            if dedup_policy == "keep_first":
                winner = indices[0]
            elif dedup_policy == "keep_last":
                winner = indices[-1]
            else:  # keep_most_complete (tie-break: earliest row)
                winner = max(
                    indices,
                    key=lambda idx: (sum(1 for cell in cleaned_rows_all[idx] if cell != ""), -idx),
                )

            kept_tok = "pk_conflict_kept" if is_conflict else "exact_duplicate_kept"
            drop_tok = "pk_conflict_dropped" if is_conflict else "exact_duplicate_dropped"
            for i in indices:
                pk_group_labels[i] = grp_label
                if i == winner:
                    duplicate_status[i] = kept_tok
                    kept_flags[i] = True
                else:
                    duplicate_status[i] = drop_tok
                    kept_flags[i] = False
                    dropped_rows_count += 1
                    changelog_rows.append(
                        [
                            str(i + 1),
                            k,
                            "__row__",
                            "duplicate_row",
                            "",
                            "duplicate_dropped_" + dedup_policy,
                            "",
                            "",
                            drop_tok,
                        ]
                    )

    # Pass 3: Outlier detection (bounds, Tukey 1.5xIQR, Modified-Z |M|>3.5) on kept numeric rows.
    out_to_raw_col = {out_headers[i]: headers[i] for i in range(len(headers))}
    numeric_out_cols = [out_headers[i] for i, h in enumerate(headers) if h in numeric_cols_cfg]
    col_stats = {}  # type: Dict[str, Dict[str, Any]]
    for out_col in numeric_out_cols:
        vals = [
            cleaned_decimals[i][out_col]
            for i in range(len(cleaned_rows_all))
            if kept_flags[i] and out_col in cleaned_decimals[i]
        ]
        col_stats[out_col] = _compute_column_outlier_stats(vals)

    row_outliers = []  # type: List[List[str]]
    outlier_cells_count = 0
    for i in range(len(cleaned_rows_all)):
        flags = []  # type: List[str]
        for out_col in numeric_out_cols:
            if out_col not in cleaned_decimals[i]:
                continue
            val = cleaned_decimals[i][out_col]
            reasons = []  # type: List[str]
            raw_col = out_to_raw_col[out_col]
            b_rule = bounds_cfg.get(raw_col) or bounds_cfg.get(out_col) or {}
            if "min" in b_rule and b_rule["min"] is not None:
                b_min = parse_decimal_exact(str(b_rule["min"]))
                if b_min is not None and val < b_min:
                    reasons.append("range_low")
            if "max" in b_rule and b_rule["max"] is not None:
                b_max = parse_decimal_exact(str(b_rule["max"]))
                if b_max is not None and val > b_max:
                    reasons.append("range_high")

            st = col_stats[out_col]
            if st.get("tukey_active"):
                if val < st["tukey_low"]:
                    reasons.append("tukey_low")
                elif val > st["tukey_high"]:
                    reasons.append("tukey_high")
            if st.get("mod_z_active"):
                with localcontext() as ctx:
                    ctx.prec = 28
                    m_score = Decimal("0.6745") * (val - st["median"]) / st["mad"]
                if m_score > Decimal("3.5"):
                    reasons.append("mod_z_high")
                elif m_score < Decimal("-3.5"):
                    reasons.append("mod_z_low")

            if reasons:
                outlier_cells_count += 1
                flags.append(out_col + ":" + "|".join(reasons))
        row_outliers.append(flags)

    if outlier_cells_count > 0:
        warnings.append(
            "Flagged %d statistical or range outlier cell(s) in row_quality.csv (values preserved in cleaned.csv)."
            % outlier_cells_count
        )

    # Stream-write all 4 auditable CSV ledgers directly to sibling temp files + os.replace
    # (zero full-table StringIO buffering; exact UTF-8 no-BOM LF identity).
    source_sha256_val = table["source_sha256"]
    source_format_val = table["format"]
    source_encoding_val = table["encoding"]
    source_delimiter_val = table["delimiter"]
    source_table_val = table["table_name"]
    rows_in_count = len(raw_rows)
    rows_cleaned_count = sum(1 for kept in kept_flags if kept)
    changelog_entries_count = len(changelog_rows)

    rq_headers = [
        "row_index",
        "primary_key",
        "kept_in_cleaned",
        "missing_cols",
        "invalid_or_sentinel_cols",
        "duplicate_status",
        "pk_group",
        "outlier_cols",
        "true_zero_cols",
    ]
    cl_headers = [
        "row_index",
        "primary_key",
        "column",
        "raw_value",
        "cleaned_value",
        "action",
        "unit_from",
        "unit_to",
        "rule",
    ]

    ledger_sha256 = {}  # type: Dict[str, str]
    w_raw = atomic_write_csv_stream(
        out_resolved / "raw_snapshot.csv",
        headers,
        raw_rows,
        allowed_root=allowed_output_root,
    )
    ledger_sha256["raw_snapshot.csv"] = sha256_file(w_raw)

    cleaned_iter = (
        cleaned_rows_all[i]
        for i in range(len(cleaned_rows_all))
        if kept_flags[i]
    )
    w_clean = atomic_write_csv_stream(
        out_resolved / "cleaned.csv",
        out_headers,
        cleaned_iter,
        allowed_root=allowed_output_root,
    )
    ledger_sha256["cleaned.csv"] = sha256_file(w_clean)

    rq_iter = (
        [
            str(i + 1),
            row_pks[i],
            "true" if kept_flags[i] else "false",
            ";".join(row_missing_cols[i]),
            ";".join(row_invalid_sent_cols[i]),
            duplicate_status[i],
            pk_group_labels[i],
            ";".join(row_outliers[i]),
            ";".join(row_true_zero_cols[i]),
        ]
        for i in range(len(cleaned_rows_all))
    )
    w_rq = atomic_write_csv_stream(
        out_resolved / "row_quality.csv",
        rq_headers,
        rq_iter,
        allowed_root=allowed_output_root,
    )
    ledger_sha256["row_quality.csv"] = sha256_file(w_rq)

    w_cl = atomic_write_csv_stream(
        out_resolved / "cell_changelog.csv",
        cl_headers,
        changelog_rows,
        allowed_root=allowed_output_root,
    )
    ledger_sha256["cell_changelog.csv"] = sha256_file(w_cl)

    # Emit deterministic reproduce.py.
    resolved_spec = dict(cfg)
    resolved_spec["primary_key"] = pk_cols
    resolved_spec["dedup_policy"] = dedup_policy
    resolved_spec["numeric_columns"] = sorted(numeric_cols_cfg)
    resolved_spec["unit_conversions"] = unit_rules
    resolved_spec["column_renames"] = rename_map
    resolved_spec["bounds"] = bounds_cfg
    if table_name is not None:
        resolved_spec["table"] = table_name
    if delimiter_override is not None:
        resolved_spec["delimiter"] = delimiter_override

    skill_root = Path(__file__).resolve().parent.parent
    reproduce_path = out_resolved / "reproduce.py"
    if emit_reproduce:
        reproduce_code = _render_reproduce_script(resolved_spec, src_resolved, skill_root)
        atomic_write_text(reproduce_path, reproduce_code, allowed_root=allowed_output_root)

    # Release large parent-process table structures BEFORE spawning reproduce.py subprocess
    # to avoid dual peak-RAM residency on large datasets.
    del raw_rows, table, cleaned_rows_all, cleaned_decimals, changelog_rows
    del row_missing_cols, row_invalid_sent_cols, row_true_zero_cols, row_outliers
    del row_pks, row_pk_missing, pk_groups, kept_flags, duplicate_status, pk_group_labels
    del col_stats
    gc.collect()

    replay_result = None  # type: Optional[Dict[str, Any]]
    if emit_reproduce and run_double_check:
        replay_result = verify_scrub_outputs(
            out_dir=out_resolved,
            allowed_output_root=allowed_output_root,
        )

    report = {
        "status": "completed",
        "source_path": str(src_resolved),
        "source_sha256": source_sha256_val,
        "source_format": source_format_val,
        "source_encoding": source_encoding_val,
        "source_delimiter": source_delimiter_val,
        "source_table": source_table_val,
        "rows_in": rows_in_count,
        "rows_cleaned": rows_cleaned_count,
        "rows_dropped_dedup": dropped_rows_count,
        "columns_in": headers,
        "columns_cleaned": out_headers,
        "primary_key": pk_cols,
        "dedup_policy": dedup_policy,
        "metrics": {
            "blank_missing_cells": blank_count,
            "sentinel_to_blank_cells": sentinel_count,
            "invalid_to_blank_cells": invalid_count,
            "true_zero_cells_preserved": true_zero_count,
            "unit_converted_cells": unit_convert_count,
            "exact_duplicate_groups": exact_dup_groups,
            "conflict_duplicate_groups": conflict_dup_groups,
            "outlier_cells_flagged": outlier_cells_count,
            "changelog_entries": changelog_entries_count,
        },
        "ledger_sha256": ledger_sha256,
        "reproduce_script": str(reproduce_path) if emit_reproduce else None,
        "double_run_replay": replay_result,
        "warnings": warnings,
    }
    if emit_reproduce:
        atomic_write_text(
            out_resolved / "scrub_report.json",
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            allowed_root=allowed_output_root,
        )
    return report


def verify_scrub_outputs(
    out_dir: Union[str, Path],
    allowed_output_root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Verify all 4 ledgers, replay reproduce.py in isolated temp dir, and check zero drift."""
    out_resolved = ensure_safe_path(
        out_dir, allowed_root=allowed_output_root, must_exist=True, allow_dir=True
    )
    errors = []  # type: List[str]
    warnings = []  # type: List[str]

    primary_hashes = {}  # type: Dict[str, str]
    for fname in LEDGER_FILENAMES:
        fpath = ensure_safe_path(out_resolved / fname, allowed_root=out_resolved, must_exist=False)
        if not fpath.exists():
            errors.append("Missing required ledger file: " + fname)
            continue
        scan = stream_audit_utf8_lf_sha256(fpath)
        if scan["has_bom"]:
            errors.append("Ledger file contains forbidden UTF-8 BOM: " + fname)
        if scan["has_crlf"]:
            errors.append("Ledger file contains CRLF line endings: " + fname)
        primary_hashes[fname] = scan["sha256"]

    reproduce_path = ensure_safe_path(out_resolved / "reproduce.py", allowed_root=out_resolved, must_exist=False)
    if not reproduce_path.exists():
        errors.append("Missing deterministic replay script: reproduce.py")

    # Audit true-zero and blank-for-missing invariants from changelog & row_quality.
    invariants = {
        "zero_fill_violations": 0,
        "sentinel_blanks_verified": 0,
        "true_zeros_verified": 0,
    }
    changelog_path = out_resolved / "cell_changelog.csv"
    if changelog_path.exists():
        with open(str(changelog_path), "r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                act = row.get("action", "")
                if act in ("sentinel_to_blank", "invalid_to_blank"):
                    if row.get("cleaned_value", "") != "":
                        invariants["zero_fill_violations"] += 1
                        errors.append(
                            "Sentinel/invalid cell was not mapped to blank at row %s col %s."
                            % (row.get("row_index"), row.get("column"))
                        )
                    else:
                        invariants["sentinel_blanks_verified"] += 1
                elif act in ("true_zero_preserved", "zero_normalize") or "true_zero_preserved" in row.get("rule", ""):
                    if row.get("cleaned_value", "") == "":
                        errors.append(
                            "True zero was erased to blank at row %s col %s."
                            % (row.get("row_index"), row.get("column"))
                        )
                    else:
                        invariants["true_zeros_verified"] += 1

    # Replay reproduce.py into an isolated temp directory and verify SHA-256 identity.
    replay_hashes = {}  # type: Dict[str, str]
    mismatched_files = []  # type: List[str]
    replay_rc = None  # type: Optional[int]

    if reproduce_path.exists() and len(primary_hashes) == len(LEDGER_FILENAMES):
        with isolated_tempdir(prefix="buoy_replay_") as replay_dir:
            proc = subprocess.run(
                [sys.executable, "-B", str(reproduce_path), "--out-dir", str(replay_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            replay_rc = proc.returncode
            if proc.returncode != 0:
                errors.append(
                    "Replay script reproduce.py failed (rc=%d): %s"
                    % (proc.returncode, (proc.stderr or proc.stdout).strip())
                )
            else:
                for fname in LEDGER_FILENAMES:
                    rfile = replay_dir / fname
                    if not rfile.exists():
                        errors.append("Replay run did not emit ledger: " + fname)
                        mismatched_files.append(fname)
                        continue
                    rhash = sha256_file(rfile)
                    replay_hashes[fname] = rhash
                    if rhash != primary_hashes.get(fname):
                        mismatched_files.append(fname)
                        errors.append(
                            "SHA-256 drift detected for %s (primary=%s, replay=%s)."
                            % (fname, primary_hashes.get(fname), rhash)
                        )

    zero_drift = (len(errors) == 0) and (len(mismatched_files) == 0) and (replay_rc == 0)
    return {
        "verified": zero_drift,
        "zero_drift": zero_drift,
        "replay_exit_code": replay_rc,
        "primary_sha256": primary_hashes,
        "replay_sha256": replay_hashes,
        "mismatched_files": mismatched_files,
        "invariants": invariants,
        "errors": errors,
        "warnings": warnings,
    }
