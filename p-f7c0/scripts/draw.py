import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, check_fields, _contract
from evidence import evidence
from workflow import add_roots, add_spec, plan_path, read, save
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import statistics
import warnings
from contextlib import closing
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile

COLORS = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#000000", "#F0E442")
MARKS = ("o", "s", "^", "D", "v", "P", "X", "h")
PATTERNS = ("//", "\\\\", "xx", "..", "++", "oo", "--", "**")
LIMITS = {"compare": ("dot", "bar"), "distribution": ("strip",), "trend": ("line",),
          "association": ("scatter",)}
DEFINITIONS = {"SD": "sample standard deviation", "SEM": "standard error of the mean",
               "95% CI": "two-sided Student t interval for the mean"}
CHINESE = {"SD": "\u6837\u672c\u6807\u51c6\u5dee", "SEM": "\u5747\u503c\u6807\u51c6\u8bef", "95% CI": "\u5747\u503c\u7684\u53cc\u4fa7 Student t \u7f6e\u4fe1\u533a\u95f4"}
EXPORTS = ("figure.svg", "figure.png", "figure.pdf", "caption.md", "figure.json")


def need(condition, message):
    if not condition:
        raise ValueError(message)


def load(file):
    return json.loads(file.read_text(encoding=encoding_for(file)))


def commit(path, data):
    if not isinstance(data, (bytes, str)):
        data = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    with NamedTemporaryFile(dir=path.parent, delete=False) as buffer:
        buffer.write(data.encode() if isinstance(data, str) else data)
    Path(buffer.name).replace(path)


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def input_path(folder, source):
    name = Path(source)
    need(not name.is_absolute() and ".." not in name.parts, "Choose a relative input table without traversal")
    path = (folder/name).resolve()
    need(folder.resolve() in path.parents and path.is_file(), "Choose an input table")
    return path


def database(path):
    need(not any(Path(str(path)+ext).exists() and Path(str(path)+ext).stat().st_size
                 for ext in ("-wal", "-journal")), "Use a committed database snapshot")
    db = sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        need(db.execute("PRAGMA query_only").fetchone()[0] == 1, "Read-only mode unavailable")
    except Exception:
        db.close()
        raise
    return closing(db)


def read_table(folder, plan):
    path = input_path(folder, plan["source"])
    original = sha(path)
    if path.suffix.lower() in (".sqlite", ".db", ".sqlite3"):
        key = plan["table"]
        need(re.fullmatch(r"[A-Za-z_]\w*", key), "Use a single SQLite table name")
        with database(path) as db:
            cursor = db.execute('SELECT * FROM "'+key+'"')
            header, records = [t[0] for t in cursor.description], cursor.fetchall()
    else:
        need(path.suffix.lower() in (".tsv", ".csv"), "Unsupported source format")
        with path.open(encoding=encoding_for(path), newline="") as f:
            reader = csv.reader(f, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
            header, records = next(reader, []), list(reader)
    need(original == sha(path) and len(header) == len(set(header)) and all(header), "Source changed or invalid header")
    need(records and all(len(row) == len(header) for row in records), "Empty or ragged data")
    aliases = plan.get("aliases", {})
    need(isinstance(aliases, dict) and set(aliases) <= set(header) and
         all(isinstance(v, str) and v.strip() for v in aliases.values()), "Map original columns to short names")
    header = [aliases.get(field, field) for field in header]
    need(len(header) == len(set(header)), "Aliases collapse distinct columns")
    return [dict(zip(header, r)) for r in records], original


def read_series(folder, plan):
    records, original = read_table(folder, plan)
    need(all(k in records[0] for k in [plan["x"], plan["y"], plan.get("series") or plan["x"]]),
         "Check axis columns and any aliases against the source")
    return records, original


def missing(value):
    return value is None or str(value).strip().casefold() in ("", "na", "nd", "nan", "null", "<lod", "<loq")


def decide(plan):
    goal = plan["goal"]
    need(goal in LIMITS, "Choose a supported research goal")
    kind = plan.get("kind", LIMITS[goal][0])
    need(kind in LIMITS[goal], "Chart is incompatible with the stated goal")
    need(plan["x"] != plan["y"] and all(re.fullmatch(r".+\s(?:\([^()]+\)|\[[^\[\]]+\])", plan[k].strip())
         for k in ("xlabel", "ylabel")), "Name both axes with units or categorical roles")
    need(plan["caption"].strip() and "\n" not in plan["caption"], "Write a standalone caption")
    if kind in ("bar", "dot"):
        need(plan.get("error") in DEFINITIONS, "Define SD, SEM or 95% CI")
    else:
        need(plan.get("error") is None, "Raw-point figures have no inferred errors")
    if goal in ("compare", "distribution"):
        need(not plan.get("series") and not re.search(r"(^|[\W_])(time|date|hour|day|year|cycle)s?\b",
             plan["x"].replace("_", " ")+" "+plan["xlabel"], re.I), "Use a trend for ordered time values")
    need(type(plan.get("dpi", 320)) is int and 300 <= plan.get("dpi", 320) <= 1200, "Choose 300 to 1200 DPI")
    return kind


def multiplier(error, n):
    if error == "95% CI":
        try:
            from scipy.stats import t
        except ImportError:
            # Substitute t = sqrt(df) tan(theta). The central mass integrates cos(theta)^(df-1).
            df = n-1
            def area(theta):
                s, c = math.sin(theta), math.cos(theta)
                a = s if df % 2 == 0 else theta
                for power in range(3 if df % 2 == 0 else 2, df, 2):
                    a = (s*c**(power-1)+(power-1)*a)/power
                return a
            lo, hi = 0., math.pi/2
            target = .95*area(hi)
            for _ in range(56):
                mid = (lo+hi)/2
                if area(mid) < target:
                    lo = mid
                else:
                    hi = mid
            return math.sqrt(df/n)*math.tan((lo+hi)/2)
        return float(t.ppf(.975, n-1))/math.sqrt(n)
    return 1 if error == "SD" else 1/math.sqrt(n)


def prepare(rows, plan):
    kind = decide(plan)
    categorical = kind in ("bar", "dot", "strip")
    buckets, excluded = {}, []
    for row_id, row in enumerate(rows, 1):
        x, y = row[plan["x"]], row[plan["y"]]
        label = x if categorical else row[plan["series"]] if plan.get("series") else "All observations"
        if any(missing(v) for v in (x, y, label)):
            excluded.append(row_id)
            continue
        xv, yv = (None if categorical else float(x)), float(y)
        need(math.isfinite(yv) and (categorical or math.isfinite(xv)), "Nonfinite coordinate")
        buckets.setdefault(str(label), []).append([row_id, xv, yv])
    need(0 < len(buckets) <= len(COLORS), "Use one to eight groups or split panels")
    groups = []
    for index, (name, obs) in enumerate(buckets.items()):
        n = len(obs)
        if categorical:
            for j, point in enumerate(obs):
                delta = .4*((j+.5)/n-.5)
                if kind != "strip":
                    delta = (-1 if j % 2 == 0 else 1)*(.10+.16*(j//2)/max(1, (n-1)//2))
                point[1] = index + delta
        if kind == "line":
            obs.sort(key=lambda point: point[1])
            need(n >= 2 and len({r[1] for r in obs}) == n, "Need distinct ordered x values per line")
        group = dict(label=name, n=n, points=obs, color=COLORS[index], marker=MARKS[index])
        if plan.get("error"):
            need(n >= 2, "Intervals need at least two observations per group")
            values = [p[2] for p in obs]
            center, sd = statistics.fmean(values), statistics.stdev(values)
            half = sd*multiplier(plan["error"], n)
            group.update(mean=center, sd=sd, error=half, low=center-half, high=center+half)
        groups.append(group)
    return dict(kind=kind, n=len(rows)-len(excluded), excluded=excluded, groups=groups, error=plan.get("error"),
                error_definition=DEFINITIONS.get(plan.get("error")), raw_n=len(rows))


def describe(plan, data):
    sentences = [plan["caption"].strip(), f"{plan['ylabel']} by {plan['xlabel']}.",
                 f"N = {data['n']}. " + ", ".join(f"{g['label']} (n = {g['n']})" for g in data["groups"]) + "."]
    if data["error"]:
        error = data["error"]
        sentences.append(f"Individual observations accompany group means. Error bars show {error} ({DEFINITIONS[error]}).")
    if data["excluded"]:
        sentences.append(f"Excluded {len(data['excluded'])} rows with missing coordinates or group labels.")
    if not any(key in plan for key in ("caption_zh", "xlabel_zh", "ylabel_zh")):
        return " ".join(sentences) + "\n"
    chinese = [plan.get("caption_zh", "").strip(),
               f"\u6a2a\u8f74\u4e3a{plan.get('xlabel_zh', plan['xlabel'])}，\u7eb5\u8f74\u4e3a{plan.get('ylabel_zh', plan['ylabel'])}。",
               f"\u6709\u6548\u89c2\u6d4b\u603b\u6570 N = {data['n']}。\u5404\u7ec4\u6837\u672c\u91cf\u4e3a" +
               "、".join(f"{g['label']}（n = {g['n']}）" for g in data["groups"]) + "。"]
    if data["error"]:
        chinese.append(f"\u540c\u65f6\u663e\u793a\u5404\u7ec4\u539f\u59cb\u89c2\u6d4b\u548c\u5747\u503c，\u8bef\u5dee\u7ebf\u8868\u793a{CHINESE[error]}（{error}）。")
    else:
        chinese.append("\u56fe\u4e2d\u5c55\u793a\u539f\u59cb\u89c2\u6d4b，\u672a\u7ed8\u5236\u8bef\u5dee\u7ebf。")
    if data["excluded"]:
        chinese.append(f"\u56e0\u5750\u6807\u6216\u5206\u7ec4\u4fe1\u606f\u7f3a\u5931，\u6392\u9664 {len(data['excluded'])} \u6761\u8bb0\u5f55。")
    return " ".join(sentences) + "\n\n" + "".join(chinese) + "\n"


def render(args, plan, data):
    os.environ["MPLCONFIGDIR"] = str(args.w/"mpl")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return "Matplotlib or Pillow unavailable. Coordinates and captions are available without image exports."
    plt.rcParams.update({"svg.fonttype": "none", "svg.hashsalt": "research", "font.size": 11,
                         "font.family": plan.get("font", "DejaVu Sans"), "axes.unicode_minus": True,
                         "text.parse_math": False, "path.simplify": False, "pdf.fonttype": 42,
                         "axes.spines.right": False, "axes.spines.top": False})
    groups, kind = data["groups"], data["kind"]
    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    fig.subplots_adjust(left=.16, bottom=.21, right=.96, top=.84)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#DCE3E7", linewidth=.7)
    ax.set_xlabel(plan["xlabel"], labelpad=10)
    ax.set_ylabel(plan["ylabel"], labelpad=10)
    ax.tick_params(colors="#263846")
    ax.margins(x=.08, y=.12)
    for i, group in enumerate(groups):
        color = group["color"]
        xs, ys = zip(*[(r[1], r[2]) for r in group["points"]])
        if kind == "bar":
            bar = ax.bar(i, group["mean"], width=.62, bottom=0, color=color+"38",
                         edgecolor=color, linewidth=1.4, hatch=PATTERNS[i])[0]
            bar.set_gid(f"bar-{i}")
        if data["error"]:
            mean, delta = group["mean"], group["error"]
            ax.plot([i, i], [mean-delta, mean+delta], color="#162A38", linewidth=1.5,
                    marker="_", markersize=12, markeredgewidth=1.6, gid=f"interval-{i}", zorder=4)
            ax.plot([i], [mean], marker="_", color="#162A38", markersize=22, markeredgewidth=2.4,
                    gid=f"center-{i}", zorder=5)
        ax.plot(xs, ys, marker=group["marker"], markersize=6.7, color=color, markeredgewidth=.95,
                markeredgecolor="#263846" if color in ("#F0E442", "#E69F00") else "white",
                linestyle=("-", "--", ":", "-.")[i % 4] if kind == "line" else "none",
                linewidth=1.8, label=group["label"], gid=f"readings-{i}", zorder=3)
    heading = None
    if kind in ("bar", "dot", "strip"):
        ax.set_xlim(-.55, len(groups)-.45)
        ax.set_xticks(list(range(len(groups))), [g["label"] for g in groups])
        if kind == "bar":
            low, high = ax.get_ylim()
            ax.set_ylim(min(0, low), max(0, high))
            ax.axhline(0, color="#263846", lw=1, gid="origin")
        heading = ax.set_title(f"Mean with {data['error']} and individual measurements" if data["error"] else
                               "Individual measurements", loc="left", pad=16, fontsize=12, fontweight="bold")
    elif plan.get("series"):
        ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.015), ncol=min(4, len(groups)), frameon=False)
    with warnings.catch_warnings():
        warnings.filterwarnings("error", message="Glyph .* missing.*")
        fig.canvas.draw()
        def within(axis, bounds):
            return [tick for location, tick in zip(axis.get_majorticklocs(), axis.get_majorticklabels())
                    if bounds[0] <= location <= bounds[1]]
        xlabels = within(ax.xaxis, ax.get_xlim())
        labels = xlabels + within(ax.yaxis, ax.get_ylim()) + [ax.xaxis.label, ax.yaxis.label]
        if ax.get_legend() is not None:
            labels.append(ax.get_legend())
        labels += [t for t in (heading, ax.xaxis.get_offset_text(), ax.yaxis.get_offset_text()) if t and t.get_text()]
        for item in labels:
            box = item.get_window_extent()
            need(box.x0 >= 0 and box.y0 >= 0 and box.x1 <= fig.bbox.width and box.y1 <= fig.bbox.height,
                 "Text exceeds canvas. Shorten labels or split panels")
        boxes = [v.get_window_extent() for v in labels]
        need(not any(a.overlaps(b) for a, b in combinations(boxes, 2)), "Overlapping axis or legend text")
        data["limits"] = [list(map(float, ax.get_xlim())), list(map(float, ax.get_ylim()))]
        for ext in ("svg", "png", "pdf"):
            buf = io.BytesIO()
            fig.savefig(buf, format=ext, dpi=plan.get("dpi", 320), facecolor="white",
                        metadata={"svg": {"Date": None}, "pdf": {"CreationDate": None}}.get(ext, {}))
            commit(args.o/("figure."+ext), buf.getvalue())
    plt.close(fig)


def execute(build):
    parser = argparse.ArgumentParser(description="Plot scientific observations" if build else "Calibrate exported figures")
    add_roots(parser)
    if build:
        parser.add_argument("--auto", action="store_true",
                            help="Select axes and a chart, fill missing plan fields, render and calibrate")
    add_spec(parser)
    args = parser.parse_args()
    args.i, args.w, args.o = roots = [f.resolve() for f in (args.i, args.w, args.o)]
    need(len(set(roots)) == 3 and not any(a in b.parents for a in roots for b in roots), "Choose disjoint roots")
    args.o.mkdir(parents=True, exist_ok=True)
    case = load(args.i/"case.json")
    result = dict.fromkeys(_contract(case))
    result.update(case_id=case["case_id"], status="partial", all_present=False, uncertainty=["Export checks pending"])
    status = args.o/"result.json"
    commit(status, result)
    try:
        task = (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))
        path = plan_path(args.w, sys.argv[1:], {}, False)
        explicit = read(path) if args.plan or path.is_file() else {}
        automatic = build and args.auto
        if not build:
            frozen = load(args.o/"figure.json")
            automatic = "auto_selection" in frozen and explicit != frozen
        if automatic:
            from selection import resolve
            plan = resolve(args.i, case, task, explicit)
            if build:
                save(args.w/"figure.auto.json", plan)
        else:
            need(path.is_file(), "Supply --spec with your completed plot specification or place a plan in work/figure.json")
            plan = explicit
        bindings = plan.get("bind", {})
        need(check_fields(case, bindings), "Incomplete contract bindings")
        if build:
            decide(plan)
            rows, original = read_series(args.i, plan)
            data = prepare(rows, plan)
            limitation = render(args, plan, data)
            commit(args.o/"caption.md", describe(plan, data))
            commit(args.o/"figure.json", plan)
            if limitation:
                data["limitation"] = limitation
            data.update(source_sha256=original, files={f: sha(args.o/f) for f in
                        (EXPORTS[-2:] if limitation else EXPORTS)})
            commit(args.o/"plotted.json", data)
        from calibrate import inspect_files
        verified = inspect_files(args, plan)
        evidence(args, "figure.json", plan, verified, build)
        for field, value in bindings.items():
            if value in ("$n", "$groups", "$excluded"):
                result[field] = verified[value[1:]]
            else:
                need(value in (*EXPORTS, "plotted.json", "report.md", "audit.csv", "reproduce.py"), "Invalid file binding")
                if verified.get("limitation") and value in EXPORTS[:3]:
                    continue
                result[field] = value
        notes = [verified[key] for key in ("render_note", "limitation") if verified.get(key)]
        if plan.get("auto_selection"):
            notes.extend(plan["auto_selection"]["warnings"])
        result.update(status="completed", warnings=notes, uncertainty=[])
        commit(status, result)
    except Exception as exc:
        result["uncertainty"] = [str(exc) or type(exc).__name__]
        commit(status, result)
        sys.exit(ascii(result["uncertainty"][0]))


if __name__ == "__main__":
    sys.exit(protect(lambda: execute(True), rewrite=True))
