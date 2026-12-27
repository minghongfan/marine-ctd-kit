"""Profile committed input tables without guessing cross-source joins."""
import csv
import json
import re
import quality
import roster
import source_tools
import workflow


def cell(value):
    return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", " ")


def profile(head, rows, missing):
    columns = {field: [row[i] for row in rows if not roster.is_missing(row[i], missing)]
               for i, field in enumerate(head)}
    units = sorted({v for k, vals in columns.items() if k.strip().casefold() in ("unit", "units", "单位")
                    for v in vals})
    duplicates = len(rows) - len(set(map(tuple, rows)))
    keys, review, fields = [], [], []
    for field, values in columns.items():
        distinct = len(set(values))
        leading = any(re.match(r"^0\d", v.strip()) for v in values)
        role = quality.infer(values, field, None) if values else "unknown"
        if leading and role != "identifier":
            role = "categorical_coded"
        if (role == "identifier" and len(rows) == distinct and not duplicates
                and all(v == v.strip() for v in values)):
            keys.append(field)
        elif role in ("identifier", "unknown", "categorical_coded") or distinct == len(rows):
            review.append(field)
        unit = re.search(r"[\[(（]([^\])）]+)[\])）]\s*$", field)
        unit = unit[1] if unit else ", ".join(units) if role == "numeric" else ""
        fields.append((field, role, len(rows)-len(values), distinct, "yes" if leading else "no", unit or "—"))
    lines = [f"Rows = {len(rows)}. Exact duplicate rows = {duplicates} (精确重复行，保留次数).",
             "Candidate keys / 候选主键 — " + (", ".join(map(cell, keys)) or "none"),
             "Confirm roles, units and identity / 需确认 — " + (", ".join(map(cell, review)) or "none"),
             "", "| Column / 列名 | Type / 推断角色 | Missing / 缺失数 | Unique nonempty / 唯一非空数 | "
             "Leading zero / 前导零 | Unit / 单位 |", "|---|---|---:|---:|---|---|"]
    lines.extend("| " + " | ".join(map(cell, field)) + " |" for field in fields)
    return lines, keys


def inspect_case(src, work):
    notes, declared, case, candidates = [], {}, {}, []
    try:
        case = workflow.read(src/"case.json")
        if not isinstance(case, dict):
            case = {}
            raise ValueError("Expected a case object")
        declared = workflow.rules(case)
    except (ValueError, OSError, TypeError) as exc:
        notes.append("[warning] case.json — " + str(exc))
    missing = set(roster.EMPTY)
    current = work/"study.json"
    if current.is_file():
        try:
            missing.update(str(v).strip().casefold() for v in workflow.read(current).get("missing", []))
        except (AttributeError, OSError, ValueError, TypeError) as exc:
            notes.append("[warning] Existing study left unchanged — " + str(exc))
    names = workflow.snapshot(src)
    lines = ["# Study input review", "", "Case " + cell(case.get("case_id", "unassigned")),
             "", "| File | SHA-256 |", "|---|---|"]
    lines.extend(f"| {cell(name)} | {sha} |" for name, sha in names.items())
    for name in names:
        path = src/name
        suffix = path.suffix.lower()
        if suffix in (".csv", ".tsv"):
            specs = [dict(file=name)]
        elif suffix in (".db", ".sqlite", ".sqlite3"):
            try:
                try:
                    _, tables = source_tools.select_rows(path, sql="PRAGMA table_list")
                    specs = [dict(file=name, table=row[1]) for row in sorted(tables)
                             if row[0] == "main" and row[2] == "table" and not row[1].startswith("sqlite_")]
                except ValueError as exc:
                    if "result aliases" not in str(exc):
                        raise
                    _, tables = source_tools.select_rows(path, sql="SELECT name, sql FROM sqlite_schema "
                                                        "WHERE type='table' ORDER BY name")
                    specs = [dict(file=name, table=t) for t, ddl in tables if not t.startswith("sqlite_")
                             and not re.match(r"CREATE\s+VIRTUAL\b", ddl or "", re.I)]
                if not specs:
                    notes.append("[warning] No ordinary tables in " + name)
            except (OSError, ValueError) as exc:
                notes.append(f"[blocked] {name} — {exc}")
                continue
        else:
            continue
        for spec in specs:
            title = name + (" / " + spec["table"] if "table" in spec else "")
            lines.extend(["", "## " + cell(title), ""])
            try:
                head, rows = roster.rows_from(src, spec)
                info, keys = profile(head, rows, missing)
                lines.extend(info)
                if not rows:
                    notes.append("[warning] Empty table — " + title)
                else:
                    start = dict(tag="data", **spec)
                    if len(keys) == 1:
                        start["key"] = keys[0]
                    candidates.append(start)
            except (OSError, ValueError, csv.Error, UnicodeError) as exc:
                notes.append(f"[blocked] {title} — {exc}")
    starter = {}
    if candidates:
        first = min(candidates, key=lambda spec: "table" in spec)
        starter = dict(tables=[first], analysis_mode="exploratory")
        if len(candidates) > 1:
            notes.append("[review] Starter uses one table. Confirm identity, joins and mirrors before combining sources.")
    else:
        notes.append("[warning] No readable nonempty table. Supply observations before analysis.")
    lines.extend(["", "## Contract fields", "", *sorted(declared.keys()-workflow.AUTO), "",
                  "## Review", "", *map(cell, notes), "", "## Two steps", "", "~~~sh",
                  'BASE=/skills/weekly-skill; [ -d "$BASE/scripts" ] || BASE=.',
                  'python3 -B "$BASE/scripts/publish.py" --inspect',
                  '# Review study.starter.json and save the design as /app/work/study.json',
                  'python3 -B "$BASE/scripts/publish.py" --plan /app/work/study.json', "~~~", "",
                  "Use $analyses.<id>.p_value in delivery and {{analyses.<id>.groups.All.mean:.4f}} "
                  "in a report template. Use actual IDs and level names. Lists use zero-based indices.", ""])
    workflow.save(work/"study_digest.md", "\n".join(lines).encode())
    workflow.save(work/"study.starter.json", starter)
    print(json.dumps(dict(digest="study_digest.md", starter="study.starter.json", warnings=notes)))
    return 0
