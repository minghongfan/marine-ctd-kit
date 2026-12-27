import sys; sys.dont_write_bytecode = True
"""Read immutable SQLite snapshots and evaluate a small column grammar."""
import ast
import bisect
import math
import operator
import re
import sqlite3
from contextlib import closing
from pathlib import Path


_SQL_FUNCTIONS = set("""
abs avg ceil ceiling char coalesce concat count date datetime dense_rank exp first_value floor
glob group_concat hex ifnull iif instr julianday lag last_value lead length like ln
log log10 lower ltrim max min mod nth_value ntile nullif percent_rank pow power rank replace
round row_number rtrim sign sqrt strftime substr substring sum time total trim typeof unixepoch upper
""".split())


SCHEMA = {"table_info", "table_list", "index_list", "foreign_key_list", "database_list"}


def authorize(action, first, second, database, trigger):
    if action == sqlite3.SQLITE_PRAGMA and (first or "").lower() in SCHEMA and database in (None, "main"):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (first or "").lower().startswith("pragma_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_READ and database in ("main", None):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in _SQL_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def select_rows(path, table=None, sql=None):
    """Read a single projection, including ordinary joins and aggregate SELECTs."""
    path = Path(path).resolve()
    if not path.is_file() or any(Path(str(path)+suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Provide a committed SQLite snapshot without a WAL or rollback journal")
    if sql is not None and table is not None:
        raise ValueError("Choose a table or a SELECT query")
    if sql is None:
        if not isinstance(table, str) or not table.strip() or "\x00" in table:
            raise ValueError("Specify one table name or a SELECT")
        sql = 'SELECT * FROM main."' + table.replace('"', '""') + '"'
    if not isinstance(sql, str) or not re.match(r"\s*(SELECT|WITH|PRAGMA)\b", sql, re.I):
        raise ValueError("Only a read-only SELECT or schema PRAGMA is allowed")
    if re.match(r"\s*PRAGMA", sql, re.I):
        statement = re.fullmatch(r"""\s*PRAGMA\s+(?:main\.)?(\w+)(?:\s*\(\s*["']?\w+["']?\s*\))?\s*;?\s*""",
                                 sql, flags=re.I)
        if not statement or statement[1].lower() not in SCHEMA:
            raise ValueError("Only schema inspection PRAGMAs are permitted")
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA query_only").fetchone() != (1,):
                raise ValueError("Database is writable")
            db.set_authorizer(authorize)
            if table is not None and not db.execute(
                    "SELECT 1 FROM main.sqlite_schema WHERE name = ? COLLATE NOCASE AND type = 'table'",
                    (table,)).fetchone():
                raise ValueError("Unknown SQLite table " + table)
            cursor = db.execute(sql)
            headers = [c[0] for c in cursor.description or ()]
            if not headers or not all(headers) or len(headers) != len(set(headers)):
                raise ValueError("Use distinct nonempty SQLite result aliases")
            return headers, cursor.fetchall()
    except sqlite3.Error as exc:
        raise ValueError("SQLite SELECT rejected: " + str(exc)) from exc


_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: math.pow,
           ast.FloorDiv: operator.floordiv}
_COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
            ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


def _bin(value, *cuts):
    if not cuts or any(b <= a for a, b in zip(cuts, cuts[1:])):
        raise ValueError("Use ascending cut points")
    return bisect.bisect_right(cuts, value)


def _round(value, places=0):
    if int(places) != places or abs(places) > 100:
        raise ValueError("Invalid decimal precision")
    return round(value, int(places))


_CALLS = {"abs": abs, "sqrt": math.sqrt, "log": math.log, "log10": math.log10,
          "exp": math.exp, "round": _round, "bin": _bin, "min": min, "max": max}


def _finite(value):
    if value is None or not math.isfinite(float(value)):
        raise ValueError("Nonfinite operand")
    return float(value)


def _expression(text, fields):
    """Validate every branch. Qualified names address literal keys in the row."""
    if not isinstance(text, str) or len(text) > 512:
        raise ValueError("Supply a short expression")
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("Invalid derived expression") from exc
    if len(list(ast.walk(tree))) > 96:
        raise ValueError("Expression too complex")

    def build(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float, str):
            literal = node.value if isinstance(node.value, str) else _finite(node.value)
            return lambda row: literal
        if isinstance(node, (ast.Name, ast.Attribute)):
            key = ast.get_source_segment(text, node)
            if not re.fullmatch(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*", key) or key not in fields or "__" in key:
                raise ValueError("Unknown or unsafe column " + key)
            return lambda row: _finite(row[key])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            arg = build(node.operand)
            sign = -1 if isinstance(node.op, ast.USub) else 1
            return lambda row: sign * _finite(arg(row))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            left, right, operation = build(node.left), build(node.right), _BINARY[type(node.op)]
            return lambda row: _finite(operation(_finite(left(row)), _finite(right(row))))
        if isinstance(node, ast.Compare) and all(type(op) in _COMPARE for op in node.ops):
            operands = [build(item) for item in [node.left, *node.comparators]]
            ops = [_COMPARE[type(op)] for op in node.ops]
            return lambda row: all(op(operands[i](row), operands[i+1](row)) for i, op in enumerate(ops))
        if isinstance(node, ast.IfExp):
            condition, yes, no = build(node.test), build(node.body), build(node.orelse)
            return lambda row: yes(row) if condition(row) else no(row)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in _CALLS and not node.keywords):
            name = node.func.id
            args = [build(arg) for arg in node.args]
            low, high = {"round": (1, 2), "log": (1, 2), "bin": (2, 32),
                         "min": (2, 32), "max": (2, 32)}.get(name, (1, 1))
            if not low <= len(args) <= high:
                raise ValueError("Invalid argument count for " + name)
            return lambda row: _CALLS[name](*[_finite(arg(row)) for arg in args])
        raise ValueError("Unsupported derived expression")

    return build(tree.body)


def derive_rows(rows, derive):
    """Append declared columns in order. Undefined numeric operations yield missing cells."""
    if not derive:
        return [dict(r) for r in rows]
    if not rows:
        raise ValueError("No rows for derivation")
    if isinstance(derive, dict):
        steps = list(derive.items())
    elif isinstance(derive, list) and all(isinstance(step, dict) for step in derive):
        steps = [(step.get("name"), step.get("expression", step.get("expr"))) for step in derive]
    else:
        raise ValueError("Supply a derive mapping or list")
    copied = [dict(r) for r in rows]
    fields = set().union(*(r.keys() for r in copied))
    for name, expr in steps:
        if not isinstance(name, str) or not name.strip() or name in fields or "__" in name:
            raise ValueError("Use a unique derived column name")
        fn = _expression(expr, fields)
        for row in copied:
            try:
                value = fn(row)
                if isinstance(value, float) and not math.isfinite(value):
                    value = None
                row[name] = value
            except (ValueError, KeyError, ArithmeticError, TypeError):
                row[name] = None
        fields.add(name)
    return copied
