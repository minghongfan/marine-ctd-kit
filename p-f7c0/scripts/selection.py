import sys; sys.dont_write_bytecode = True
"""Resolve a catalyst figure from observed columns, preserving declared choices."""
import math
import re
from collections import Counter
from pathlib import Path
from draw import LIMITS, database, input_path, missing, need, prepare, read_table
from workflow import AUTO, declared_path, filename, restrict, rules

DATABASES = {".db", ".sqlite", ".sqlite3"}
TABULAR = DATABASES | {".csv", ".tsv"}
TIME = {"time", "times", "hour", "hours", "day", "days", "cycle", "cycles", "minute", "minutes",
        "second", "seconds", "duration", "elapsed", "tos", "aging"}
GROUP = {"catalyst", "catalysts", "film", "group", "material", "support", "metal", "treatment", "sample",
         "formulation", "class", "category", "electrode", "series", "condition", "variant"}
RESPONSE = {"conversion", "yield", "selectivity", "efficiency", "activity", "rate", "response", "flux",
            "current", "tof", "productivity", "performance", "turnover", "fe", "retention", "y"}
FACTOR = {"temperature", "temp", "pressure", "loading", "potential", "concentration", "dose", "x"}
IDENTIFIER = {"id", "row", "index", "replicate", "rep", "batch", "run", "trial", "number", "serial"}
UNITS = {"pct":"%", "percent":"%", "percentage":"%", "hours":"h", "hour":"h", "minutes":"min",
         "minute":"min", "seconds":"s", "second":"s", "days":"d", "day":"d", "cycles":"cycle",
         "cycle":"cycle", "degc":"°C", "celsius":"°C", "kelvin":"K", "wtpct":"wt%"}
UNITS.update({v.casefold():v for v in ("%", "K", "°C", "h", "min", "s", "ms", "bar", "Pa", "kPa", "MPa",
                                     "mV", "V", "mA", "A", "mM", "mol", "mmol", "mg", "g", "ppm", "rpm", "LMH")})


def tokens(name):
    return set(re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower()))


def choose_source(folder, task, plan):
    if "source" not in plan:
        sources = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                         if p.is_file() and p.suffix.lower() in TABULAR)
        named = [s for s in sources if re.search(r"(?<![\w.-])"+re.escape(s)+r"(?![\w.-])", task, re.I)]
        tables = [s for s in sources if not tokens(Path(s).stem) & {"dictionary", "terms", "glossary", "metadata"}]
        choices = named or tables or sources
        need(len(choices) == 1, "Specify source in figure.json to identify one measurement table")
        plan["source"] = choices[0]
    path = input_path(folder, plan["source"])
    if path.suffix.lower() in DATABASES and "table" not in plan:
        with database(path) as db:
            names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                     if not row[0].lower().startswith("sqlite_")]
        named = [name for name in names if re.search(r"\b"+re.escape(name)+r"\b", task, re.I)]
        need(len(named or names) == 1, "Specify the SQLite table in figure.json")
        plan["table"] = (named or names)[0]


def real(values):
    try:
        return bool(values) and all(math.isfinite(float(v)) for v in values)
    except (ValueError, TypeError, OverflowError):
        return False


def axis(column, original, categorical, units, warnings):
    title = original.strip()
    if re.fullmatch(r".+\s(?:\([^()]+\)|\[[^\[\]]+\])", title):
        return title
    unit = units.get(column, units.get(original))
    if not unit and not categorical:
        compound = re.fullmatch(r"(.+?)_(mmol|mol|umol|µmol|mg|g|mL|L)_(g|kg|mg|cm2)_(h|min|s)", title)
        if compound:
            title, amount, mass, duration = compound.groups()
            unit = "/".join((amount, mass, duration))
        elif re.search(r"_(?:[munpµ]?mol|mg|kg|mL|cm2)_", title):
            warnings.append(f"Check the compound unit for {column}. The header is preserved verbatim.")
            return title + " (source units)"
    if not unit and not categorical:
        suffix = re.search(r"(?:^|[_ /]|\[|\()([^_ /\[\]()]+)[\])]?$", title)
        if suffix:
            unit = UNITS.get(suffix[1].casefold())
            if unit and suffix.start():
                title = title[:suffix.start()].strip()
    title = title.replace("_", " ").strip()
    if categorical:
        unit = unit or "group"
    elif not unit:
        unit = "unit unspecified"
        warnings.append(f"Check the unit for {column}. No numerical conversion was applied.")
    return f"{title[:1].upper()+title[1:]} ({unit})"


def bindings(case, explicit):
    allowed, _ = restrict(case)
    names = {"vector":"figure.svg", "svg":"figure.svg", "preview":"figure.png", "png":"figure.png",
             "pdf":"figure.pdf", "caption":"caption.md", "ledger":"audit.csv", "audit":"audit.csv",
             "report":"report.md", "reproduce":"reproduce.py", "plotted":"plotted.json",
             "n":"$n", "count":"$n", "sample_count":"$n", "groups":"$groups", "excluded":"$excluded"}
    plots = ["figure.png", "figure.svg", "figure.pdf"]
    for name in ("figure", "plot", "image"):
        names[name] = next((file for file in plots if allowed is None or file in allowed), None)
    chosen = {}
    for key, rule in rules(case).items():
        if key in AUTO or key in explicit:
            continue
        path = declared_path(rule)
        value = filename(path) if path else names.get(key.casefold())
        if not value or (path and value not in set(names.values()) | {"figure.json"}):
            continue
        kind = rule.get("type") if isinstance(rule, dict) else rule
        if value.startswith("$"):
            expected = {"number", "integer"} if value == "$n" else {"array", "list"}
            if not kind or kind in expected:
                chosen[key] = value
        elif (allowed is None or value in allowed) and (path or not kind or kind in ("string", "file", "path")):
            chosen[key] = value
    return {**chosen, **explicit}


def design(rows, task, plan, notes):
    fields = list(rows[0])
    values = {f:[r[f] for r in rows if not missing(r[f])] for f in fields}
    words = {f:tokens(f) for f in fields}
    numeric = [f for f in fields if real(values[f])]
    groups = [f for f in fields if values[f] and len(set(values[f])) <= 8 and (
              (words[f] & GROUP and not words[f] & (FACTOR | RESPONSE | TIME)) or
              (f not in numeric and not words[f] & IDENTIFIER))]
    groups.sort(key=lambda f:(len(set(values[f])) == 1, not bool(words[f] & GROUP)))
    measured = [f for f in numeric if f not in groups and not words[f] & IDENTIFIER]
    intent = tokens(task)
    kind = plan.get("kind")
    mapped = next((g for g,kinds in LIMITS.items() if kind in kinds), None)
    goal = plan.get("goal", mapped)
    prefer_group = goal in ("compare", "distribution") or (not goal and bool(
        intent & {"compare", "comparison", "distribution", "strip", "bars", "bar", "dot"})
        and not intent & {"time", "trend", "trajectory", "scatter", "association", "correlation"})
    if "y" not in plan:
        valid = [f for f in measured if f not in (plan.get("x"), plan.get("series"))]
        need(valid, "Identify a numeric response column with y in figure.json")
        def score(f):
            terms = words[f]
            return (bool(terms & RESPONSE), bool(terms & intent), not bool(terms & TIME),
                    not bool(terms & FACTOR), fields.index(f))
        plan["y"] = max(valid, key=score)
        if len(valid) > 1 and sum(score(f)[:-1] == score(plan["y"])[:-1] for f in valid) > 1:
            notes.append("Several numeric responses fit the question. Review y or set it explicitly.")
    y = plan["y"]
    need(y in fields, "Unknown response column")
    groups = [f for f in groups if f != y and f != plan.get("series")]
    numeric_x = [f for f in measured if f != y and f != plan.get("series")]
    varying = [f for f in numeric_x if len({float(v) for v in values[f]}) > 1]
    times = [f for f in varying if words[f] & TIME]
    if "x" not in plan:
        if groups and (prefer_group or (not varying and goal not in ("trend", "association"))):
            plan["x"] = groups[0]
        elif numeric_x:
            factors = [f for f in varying if words[f] & FACTOR]
            plan["x"] = (times or factors or varying or numeric_x)[0]
        else:
            raise ValueError("Specify x and y for a category comparison or numeric coordinate pair")
    x = plan["x"]
    need(x in fields and x != y, "Choose distinct source columns for x and y")
    categorical = goal in ("compare", "distribution") if goal else x in groups or x not in numeric
    if not categorical and "series" not in plan:
        series = next((f for f in groups if f != x and len(set(values[f])) > 1), None)
        if series:
            plan["series"] = series
    series = plan.get("series")
    need(not series or (series in fields and series not in (x,y)), "Select a separate series column")
    pairs = [(str(r[series]) if series else "", r[x]) for r in rows
             if not any(missing(r[f]) for f in (x,y,series or x))]
    need(pairs, "No complete coordinate pairs for this figure")
    if categorical:
        counts = Counter(str(v) for _,v in pairs)
        raw = bool(intent & {"distribution", "strip", "raw", "individual", "technical"}) and not (
            intent & {"mean", "means", "sd", "sem", "ci", "bar", "bars"} or plan.get("error"))
        raw = raw or plan.get("error", "SD") is None or min(counts.values()) < 2
        if not goal:
            goal = "distribution" if raw else "compare"
        if goal == "compare":
            plan.setdefault("kind", "bar" if intent & {"bar", "bars"} else "dot")
            if "error" not in plan:
                plan["error"] = ("95% CI" if re.search(r"95\s*%?\s*(?:ci\b|confidence)", task, re.I) else
                                 "SEM" if re.search(r"\bsem\b|standard error", task, re.I) else "SD")
                notes.append("Check independent experimental units before interpreting group intervals.")
        else:
            plan.setdefault("kind", "strip")
    else:
        if not goal:
            ordered = bool(words[x] & TIME or intent & {"trend", "trajectory", "line"})
            unique = len({(g,float(v)) for g,v in pairs}) == len(pairs)
            enough = min(Counter(g for g,_ in pairs).values()) >= 2
            goal = "trend" if ordered and unique and enough and "scatter" not in intent else "association"
            if ordered and not (unique and enough):
                notes.append("Repeated or sparse coordinates are shown as observations without connecting lines.")
        plan.setdefault("kind", "line" if goal == "trend" else "scatter")
    plan.setdefault("goal", goal)
    return categorical


def resolve(folder, case, task, overrides):
    """Freeze the selected axes, transformation and units for calibration and offline replay."""
    need(isinstance(overrides, dict), "Supply a JSON object for figure overrides")
    plan, notes = dict(overrides), []
    choose_source(folder, task, plan)
    rows, _ = read_table(folder, plan)
    categorical = design(rows, task, plan, notes)
    original = {v:k for k,v in plan.get("aliases", {}).items()}
    units = case.get("units", {})
    units = units if isinstance(units, dict) else {}
    for key in ("x", "y"):
        if key+"label" not in plan:
            column = plan[key]
            plan[key+"label"] = axis(column, original.get(column,column), categorical and key=="x", units, notes)
    plan.setdefault("caption", {"compare":"Group means and individual measurements.",
                                "distribution":"Distribution of individual measurements.",
                                "trend":"Observed response across ordered measurements.",
                                "association":"Paired observations from the same source rows."}[plan["goal"]])
    plan.setdefault("dpi", 320)
    plan["bind"] = bindings(case, plan.get("bind", {}))
    data = prepare(rows, plan)
    basis = {"line":"Distinct ordered coordinates within each series.",
             "scatter":"Paired numeric observations without aggregation.",
             "strip":"Individual readings by category without an inferred interval.",
             "bar":"Zero-based bars, observed values and named intervals.",
             "dot":"Category means, observed values and named intervals."}
    plan["auto_selection"] = dict(reason=basis[data["kind"]], overrides=sorted(overrides), warnings=notes)
    return plan
