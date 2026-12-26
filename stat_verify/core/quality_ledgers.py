import sys; sys.dont_write_bytecode = True
"""Data cleaning, column_roles enforcement, AST-safe derive engine, and 4 separate row-quality ledgers."""

import ast
import math
import statistics
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

MISSING_TOKENS = frozenset(
    ("", "na", "n/a", "nan", "null", "none", "missing", "-999", "-9999", ".")
)

SAFE_MATH_FUNCS = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "log": math.log,
    "log10": math.log10,
    "log1p": math.log1p,
    "exp": math.exp,
    "sqrt": math.sqrt,
    "pow": math.pow,
}

ALLOWED_AST_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Compare,
    ast.BoolOp,
    ast.IfExp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.UAdd,
    ast.USub,
    ast.Not,
    ast.And,
    ast.Or,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)


class DeriveSecurityError(ValueError):
    """Raised when a derive expression violates the AST-safe whitelist."""


def _is_missing_string(raw: Any) -> bool:
    if raw is None:
        return True
    s = str(raw).strip()
    if s == "":
        return True
    return s.lower() in MISSING_TOKENS


def _try_parse_float(raw: Any) -> Optional[float]:
    if _is_missing_string(raw):
        return None
    try:
        val = float(str(raw).strip())
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except (ValueError, TypeError):
        return None


def infer_column_roles(
    columns: Sequence[str],
    raw_rows: Sequence[Dict[str, str]],
    explicit_roles: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Infer numeric vs categorical roles, honoring explicit column_roles overrides first."""
    overrides = explicit_roles or {}
    roles: Dict[str, str] = {}
    for col in columns:
        if col in overrides:
            norm = str(overrides[col]).strip().lower()
            if norm in ("categorical", "category", "factor", "nominal", "ordinal", "id", "identifier", "text"):
                roles[col] = "categorical" if norm not in ("id", "identifier") else "identifier"
            elif norm in ("numeric", "continuous", "float", "int", "integer", "quantitative"):
                roles[col] = "numeric"
            else:
                roles[col] = norm
            continue

        non_missing = [str(r.get(col, "")).strip() for r in raw_rows if not _is_missing_string(r.get(col, ""))]
        if not non_missing:
            roles[col] = "categorical"
            continue
        parsed_count = 0
        for val in non_missing:
            if _try_parse_float(val) is not None:
                parsed_count += 1
        frac_numeric = float(parsed_count) / float(len(non_missing))
        # Numeric if >= 70% of non-missing entries parse as finite numbers (flags stray invalid_numeric strings!)
        if frac_numeric >= 0.70:
            roles[col] = "numeric"
        else:
            roles[col] = "categorical"
    return roles


def validate_ast_expression(expr: str, allowed_vars: Set[str]) -> ast.Expression:
    """Parse and strictly validate a derive arithmetic expression using AST whitelist (zero eval)."""
    if not isinstance(expr, str) or not expr.strip():
        raise DeriveSecurityError("Empty derive expression.")
    if len(expr) > 512:
        raise DeriveSecurityError("Derive expression exceeds maximum safe length (512 chars).")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise DeriveSecurityError("Invalid syntax in derive expression: %s" % str(exc))

    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_AST_NODES):
            raise DeriveSecurityError(
                "Disallowed AST construct '%s' in derive expression." % type(node).__name__
            )
        if isinstance(node, ast.Name):
            if node.id.startswith("__"):
                raise DeriveSecurityError("Dunder identifier '%s' is forbidden." % node.id)
            if node.id not in allowed_vars and node.id not in SAFE_MATH_FUNCS:
                raise DeriveSecurityError("Unknown or disallowed identifier '%s' in derive expression." % node.id)
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in SAFE_MATH_FUNCS:
                raise DeriveSecurityError("Only allowlisted math functions %s may be called." % sorted(SAFE_MATH_FUNCS.keys()))
            if node.keywords:
                raise DeriveSecurityError("Keyword arguments are not permitted in derive function calls.")
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, bool, str)):
                raise DeriveSecurityError("Unsupported constant type in derive expression.")
    return tree


def _eval_ast_node(node: ast.AST, env: Dict[str, Any]) -> Any:
    """Safely interpret a pre-validated AST node without Python eval()."""
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise DeriveSecurityError("Missing variable in evaluation context: %s" % node.id)
    if isinstance(node, ast.UnaryOp):
        operand = _eval_ast_node(node.operand, env)
        if operand is None:
            return None
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.Not):
            return not bool(operand)
        raise DeriveSecurityError("Unsupported unary op.")
    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, env)
        right = _eval_ast_node(node.right, env)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                return None
            return left / right
        if isinstance(node.op, ast.FloorDiv):
            if right == 0:
                return None
            return left // right
        if isinstance(node.op, ast.Mod):
            if right == 0:
                return None
            return left % right
        if isinstance(node.op, ast.Pow):
            if abs(right) > 100:
                raise DeriveSecurityError("Exponent magnitude > 100 rejected for safety.")
            return math.pow(float(left), float(right))
        raise DeriveSecurityError("Unsupported binary op.")
    if isinstance(node, ast.Compare):
        left = _eval_ast_node(node.left, env)
        if left is None:
            return None
        for op, comp_node in zip(node.ops, node.comparators):
            right = _eval_ast_node(comp_node, env)
            if right is None:
                return None
            if isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            elif isinstance(op, ast.Lt):
                ok = left < right
            elif isinstance(op, ast.LtE):
                ok = left <= right
            elif isinstance(op, ast.Gt):
                ok = left > right
            elif isinstance(op, ast.GtE):
                ok = left >= right
            else:
                raise DeriveSecurityError("Unsupported comparison operator.")
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.BoolOp):
        vals = [_eval_ast_node(v, env) for v in node.values]
        if any(v is None for v in vals):
            return None
        if isinstance(node.op, ast.And):
            return all(bool(v) for v in vals)
        if isinstance(node.op, ast.Or):
            return any(bool(v) for v in vals)
        raise DeriveSecurityError("Unsupported boolean operator.")
    if isinstance(node, ast.IfExp):
        cond = _eval_ast_node(node.test, env)
        if cond is None:
            return None
        return _eval_ast_node(node.body if cond else node.orelse, env)
    if isinstance(node, ast.Call):
        func_name = node.func.id  # validated as Name in SAFE_MATH_FUNCS
        args = [_eval_ast_node(a, env) for a in node.args]
        if any(a is None for a in args):
            return None
        try:
            res = SAFE_MATH_FUNCS[func_name](*args)
        except (ValueError, ZeroDivisionError, OverflowError):
            return None
        if isinstance(res, float) and (math.isnan(res) or math.isinf(res)):
            return None
        return res
    raise DeriveSecurityError("Unhandled AST node: %s" % type(node).__name__)


def apply_derive_specs(
    columns: List[str],
    typed_rows: List[Dict[str, Any]],
    cleaned_rows: List[Dict[str, str]],
    roles: Dict[str, str],
    derive_specs: Optional[Sequence[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Apply AST-safe derived columns (expr, ratio, bins) to cleaned and typed tables."""
    if not derive_specs:
        return []
    audit: List[Dict[str, Any]] = []
    for spec in derive_specs:
        name = str(spec.get("name", "")).strip()
        if not name:
            raise DeriveSecurityError("Derived column specification missing 'name'.")
        kind = str(spec.get("kind", "")).strip().lower()
        if not kind:
            if "expr" in spec:
                kind = "expr"
            elif "bins" in spec or "edges" in spec:
                kind = "bins"
            elif "numerator" in spec and "denominator" in spec:
                kind = "ratio"
            else:
                raise DeriveSecurityError("Derived column '%s' requires 'expr', 'ratio', or 'bins'." % name)

        derived_non_missing = 0
        if kind == "expr":
            expr = str(spec["expr"])
            allowed_vars = set(columns)
            tree = validate_ast_expression(expr, allowed_vars)
            for idx, trow in enumerate(typed_rows):
                val = _eval_ast_node(tree, trow)
                if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
                    trow[name] = None
                    cleaned_rows[idx][name] = ""
                else:
                    trow[name] = val
                    cleaned_rows[idx][name] = _format_clean_value(val)
                    derived_non_missing += 1
            inferred_role = str(spec.get("role", "numeric")).lower()
            roles[name] = "categorical" if inferred_role == "categorical" else "numeric"

        elif kind == "ratio":
            num_col = str(spec["numerator"])
            den_col = str(spec["denominator"])
            if num_col not in columns or den_col not in columns:
                raise DeriveSecurityError("Ratio derive references missing column: %s / %s" % (num_col, den_col))
            for idx, trow in enumerate(typed_rows):
                nv = trow.get(num_col)
                dv = trow.get(den_col)
                if isinstance(nv, (int, float)) and isinstance(dv, (int, float)) and dv != 0:
                    val = float(nv) / float(dv)
                    trow[name] = val
                    cleaned_rows[idx][name] = _format_clean_value(val)
                    derived_non_missing += 1
                else:
                    trow[name] = None
                    cleaned_rows[idx][name] = ""
            roles[name] = "numeric"

        elif kind == "bins":
            src_col = str(spec.get("source") or spec.get("column") or "")
            if src_col not in columns:
                raise DeriveSecurityError("Bins derive references unknown column: %s" % src_col)
            edges = [float(x) for x in (spec.get("edges") or spec.get("bins") or [])]
            if len(edges) < 2 or sorted(edges) != edges:
                raise DeriveSecurityError("Bins edges must be sorted numeric cutpoints of length >= 2.")
            labels = spec.get("labels")
            if labels is not None:
                if len(labels) != len(edges) - 1:
                    raise DeriveSecurityError("Bins labels length must equal len(edges) - 1.")
                label_list = [str(x) for x in labels]
            else:
                label_list = ["[%.4g, %.4g)" % (edges[i], edges[i + 1]) for i in range(len(edges) - 1)]
            right_inclusive_last = bool(spec.get("include_rightmost", True))
            for idx, trow in enumerate(typed_rows):
                sv = trow.get(src_col)
                assigned: Optional[str] = None
                if isinstance(sv, (int, float)):
                    for b_idx in range(len(edges) - 1):
                        lo = edges[b_idx]
                        hi = edges[b_idx + 1]
                        is_last = b_idx == len(edges) - 2
                        if (sv >= lo and sv < hi) or (is_last and right_inclusive_last and sv == hi):
                            assigned = label_list[b_idx]
                            break
                trow[name] = assigned
                cleaned_rows[idx][name] = "" if assigned is None else assigned
                if assigned is not None:
                    derived_non_missing += 1
            roles[name] = "categorical"
        else:
            raise DeriveSecurityError("Unsupported derive kind '%s'." % kind)

        if name not in columns:
            columns.append(name)
        audit.append(
            {
                "name": name,
                "kind": kind,
                "role": roles[name],
                "non_missing_count": derived_non_missing,
                "missing_count": len(typed_rows) - derived_non_missing,
            }
        )
    return audit


def _format_clean_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        return "%.12g" % val
    return str(val)


def _quantile_linear(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def clean_and_build_ledgers(
    raw_columns: Sequence[str],
    raw_rows: Sequence[Dict[str, str]],
    column_roles: Optional[Dict[str, str]] = None,
    derive_specs: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Clean CTD table without zero-filling missing entries or silently dropping duplicates/outliers.
    Produces 4 separate quality ledgers in row_quality.csv:
      1. missing
      2. invalid_numeric
      3. exact_duplicate_group
      4. outlier (flagged via BOTH Tukey 1.5*IQR and Modified-Z |M| > 3.5)
    """
    columns = list(raw_columns)
    roles = infer_column_roles(columns, raw_rows, explicit_roles=column_roles)

    cleaned_rows: List[Dict[str, str]] = []
    typed_rows: List[Dict[str, Any]] = []
    ledger_rows: List[Dict[str, Any]] = []

    missing_count = 0
    invalid_numeric_count = 0

    for row_idx, raw_rec in enumerate(raw_rows):
        row_id = row_idx + 1
        c_row: Dict[str, str] = {}
        t_row: Dict[str, Any] = {}
        for col in columns:
            raw_val = raw_rec.get(col, "")
            raw_str = "" if raw_val is None else str(raw_val).strip()
            role = roles[col]
            if _is_missing_string(raw_str):
                # CRITICAL: Missing values remain BLANK "", NEVER zero-filled!
                c_row[col] = ""
                t_row[col] = None
                missing_count += 1
                ledger_rows.append(
                    {
                        "row_index": row_id,
                        "ledger": "missing",
                        "column": col,
                        "raw_value": raw_str,
                        "detail": "missing_value_retained_blank",
                        "duplicate_group_id": "",
                        "tukey_outlier": "",
                        "modified_z_outlier": "",
                        "modified_z_score": "",
                    }
                )
            elif role == "numeric":
                num = _try_parse_float(raw_str)
                if num is None:
                    # Non-numeric token in numeric column: log in invalid_numeric ledger and leave blank ""
                    c_row[col] = ""
                    t_row[col] = None
                    invalid_numeric_count += 1
                    ledger_rows.append(
                        {
                            "row_index": row_id,
                            "ledger": "invalid_numeric",
                            "column": col,
                            "raw_value": raw_str,
                            "detail": "non_numeric_string_coerced_to_blank",
                            "duplicate_group_id": "",
                            "tukey_outlier": "",
                            "modified_z_outlier": "",
                            "modified_z_score": "",
                        }
                    )
                else:
                    c_row[col] = _format_clean_value(num)
                    t_row[col] = num
            else:
                # Categorical or identifier: keep exact trimmed string (e.g., integer codes "1", "2", "3")
                c_row[col] = raw_str
                t_row[col] = raw_str
        cleaned_rows.append(c_row)
        typed_rows.append(t_row)

    # Apply AST-safe derive columns BEFORE outlier/duplicate screening on derived metrics if requested
    # Note: exact duplicates are checked on original raw columns so derived columns do not mask raw duplicates
    orig_columns = list(columns)
    derive_audit = apply_derive_specs(columns, typed_rows, cleaned_rows, roles, derive_specs)

    # Ledger 3: exact_duplicate_group (retained by default!)
    sig_to_indices: Dict[Tuple[str, ...], List[int]] = {}
    for idx, c_row in enumerate(cleaned_rows):
        sig = tuple(c_row.get(c, "") for c in orig_columns)
        sig_to_indices.setdefault(sig, []).append(idx)

    duplicate_group_counter = 0
    duplicate_row_indices: Set[int] = set()
    duplicate_extra_indices: Set[int] = set()
    for sig, idx_list in sig_to_indices.items():
        if len(idx_list) > 1:
            duplicate_group_counter += 1
            gid = "dup_group_%03d" % duplicate_group_counter
            for pos, idx in enumerate(idx_list):
                duplicate_row_indices.add(idx)
                if pos > 0:
                    duplicate_extra_indices.add(idx)
                ledger_rows.append(
                    {
                        "row_index": idx + 1,
                        "ledger": "exact_duplicate_group",
                        "column": "__row__",
                        "raw_value": "",
                        "detail": "retained_by_default_group_size_%d" % len(idx_list),
                        "duplicate_group_id": gid,
                        "tukey_outlier": "",
                        "modified_z_outlier": "",
                        "modified_z_score": "",
                    }
                )

    # Ledger 4: outlier (Tukey 1.5*IQR AND Modified-Z |M| > 3.5; flagged & retained!)
    outlier_count = 0
    outlier_row_indices: Set[int] = set()
    outlier_by_column: Dict[str, Dict[str, Any]] = {}
    for col in columns:
        if roles.get(col) != "numeric":
            continue
        vals_with_idx: List[Tuple[int, float]] = [
            (i, float(t[col]))
            for i, t in enumerate(typed_rows)
            if isinstance(t.get(col), (int, float))
        ]
        if len(vals_with_idx) < 4:
            continue
        sorted_vals = sorted(v for _, v in vals_with_idx)
        q1 = _quantile_linear(sorted_vals, 0.25)
        q3 = _quantile_linear(sorted_vals, 0.75)
        iqr = q3 - q1
        tukey_lo = q1 - 1.5 * iqr
        tukey_hi = q3 + 1.5 * iqr
        med = statistics.median(sorted_vals)
        abs_devs = [abs(v - med) for v in sorted_vals]
        mad = statistics.median(abs_devs)

        col_tukey = 0
        col_modz = 0
        col_both = 0
        for row_idx, val in vals_with_idx:
            is_tukey = (val < tukey_lo or val > tukey_hi) if iqr > 0 else False
            if mad > 0:
                mod_z = 0.6744897501960817 * (val - med) / mad
                is_modz = abs(mod_z) > 3.5
            else:
                mod_z = 0.0
                is_modz = False
            if is_tukey or is_modz:
                outlier_count += 1
                outlier_row_indices.add(row_idx)
                if is_tukey:
                    col_tukey += 1
                if is_modz:
                    col_modz += 1
                if is_tukey and is_modz:
                    col_both += 1
                ledger_rows.append(
                    {
                        "row_index": row_idx + 1,
                        "ledger": "outlier",
                        "column": col,
                        "raw_value": _format_clean_value(val),
                        "detail": "retained_flagged_tukey_and_or_modz",
                        "duplicate_group_id": "",
                        "tukey_outlier": "true" if is_tukey else "false",
                        "modified_z_outlier": "true" if is_modz else "false",
                        "modified_z_score": "%.4f" % mod_z,
                    }
                )
        outlier_by_column[col] = {
            "q1": q1,
            "q3": q3,
            "iqr": iqr,
            "tukey_lower": tukey_lo,
            "tukey_upper": tukey_hi,
            "median": med,
            "mad": mad,
            "tukey_flagged": col_tukey,
            "modified_z_flagged": col_modz,
            "both_flagged": col_both,
        }

    # Sort ledger deterministically by row_index, ledger, column
    ledger_rows.sort(key=lambda r: (int(r["row_index"]), str(r["ledger"]), str(r["column"])))

    summary = {
        "n_rows_raw": len(raw_rows),
        "n_rows_cleaned": len(cleaned_rows),
        "n_columns_raw": len(orig_columns),
        "n_columns_final": len(columns),
        "missing_policy": "retained_blank_never_zero_filled",
        "duplicate_policy": "retained_by_default_with_sensitivity",
        "outlier_policy": "flagged_and_retained_tukey_1.5_iqr_and_modified_z_3.5",
        "ledger_counts": {
            "missing": missing_count,
            "invalid_numeric": invalid_numeric_count,
            "exact_duplicate_group_rows": len(duplicate_row_indices),
            "exact_duplicate_groups": duplicate_group_counter,
            "exact_duplicate_extra_rows": len(duplicate_extra_indices),
            "outlier_flags": outlier_count,
            "outlier_unique_rows": len(outlier_row_indices),
        },
        "column_roles": roles,
        "derived_columns": derive_audit,
        "outlier_thresholds": outlier_by_column,
    }
    return {
        "columns": columns,
        "orig_columns": orig_columns,
        "roles": roles,
        "cleaned_rows": cleaned_rows,
        "typed_rows": typed_rows,
        "ledger_rows": ledger_rows,
        "duplicate_extra_indices": sorted(duplicate_extra_indices),
        "outlier_row_indices": sorted(outlier_row_indices),
        "summary": summary,
    }
