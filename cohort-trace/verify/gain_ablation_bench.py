"""Local synthetic comparison and six isolated, process-local mechanism removals."""
import csv
import io
import itertools
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics as st
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/"scripts"/"publish.py"
BENCH = Path(__file__).resolve()
BASIC = ["metrics.json", "cleaned.csv", "report.md"]
CASES = ("inventory", "complete_control", "independent_denominators", "independent_duplicates",
         "exact_spearman", "renamed_delivery", "sql_match", "sql_block", "sql_optional",
         "sql_groups_match", "sql_groups_block", "join_filter", "ordered_cleaning", "collinear_ols",
         "wide_screen", "named_groups", "reordered_groups", "tiny_mean", "locked_template")
REMOVE = {
    "inventory": "CSV-only starter with an assumed first-column key",
    "independent_denominators": "Use a single listwise-complete cohort before all questions",
    "exact_spearman": "Use SciPy's asymptotic Spearman probability for every sample size",
    "sql_block": "Retain SQL discrepancies but remove the required-check delivery veto",
    "renamed_delivery": "Remove role aliases that deliver the cleaned wide table and report",
    "join_filter": "Keep linkage but bypass the ordered cleaning interpreter",
}


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(value, str):
        value = json.dumps(value, allow_nan=False, ensure_ascii=False, indent=2)+"\n"
    path.write_bytes(value.replace("\r\n", "\n").replace("\r", "\n").encode())


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def write_csv(path, header, data):
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\n").writerows([header, *data])
    put(path, buf.getvalue())


def records(path):
    with path.open("r", encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def sql_source(src, rows):
    conn = sqlite3.connect(src/"mirror.sqlite")
    try:
        with conn:
            conn.execute("CREATE TABLE t (g TEXT, x REAL, y REAL)")
            conn.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
    finally:
        conn.close()


def model_reference(rows):
    """Two-predictor centered least squares and VIF without a matrix library."""
    x, z, y = zip(*rows)
    a, b, c = [[v-st.fmean(col) for v in col] for col in (x, z, y)]
    dot = lambda u, v: math.fsum(i*j for i, j in zip(u, v))
    xx, zz, xz, xy, zy = dot(a, a), dot(b, b), dot(a, b), dot(a, c), dot(b, c)
    det = xx*zz-xz*xz
    beta, gamma = (xy*zz-zy*xz)/det, (zy*xx-xy*xz)/det
    err = math.fsum((k-beta*i-gamma*j)**2 for i, j, k in zip(a, b, c))
    return {"analyses.model.n": len(rows), "analyses.model.r_squared": 1-err/dot(c, c),
            "analyses.model.vif.x": xx*zz/det, "analyses.model.rmse": math.sqrt(err/len(rows))}


def fixture(key, src):
    src.mkdir(parents=True)
    names = BASIC.copy()
    head = ["g", "x", "y"]
    data = [["A", 1, 10], ["A", 1, 10], ["B", 2, 13], ["B", 2, 18], ["C", 3, 20], ["C", 4, 25]]
    avg = dict(analysis_id="avg", type="describe", outcome="y")
    base = dict(file="observations.csv", tag="r")
    plan = dict(tables=[base], analyses=[avg])
    expected = {"analyses.avg.groups.All.mean": 16., "analyses.avg.n": 6}
    blocked = key in ("sql_block", "sql_groups_block")
    template = None
    if key == "inventory":
        sql_source(src, data)
        names = ["study.starter.json", "study_digest.md"]
        expected = {"observed_header": True, "profiled_sql": True, "assumed_key": False, "duplicates_found": True}
    elif key == "complete_control":
        head, data = ["x", "y"], [[1, 12], [2, 16], [3, 20]]
        expected["analyses.avg.n"] = 3
    elif key == "independent_denominators":
        head, data = ["id", "x", "y"], [[i+1, x, y] for i, (_, x, y) in enumerate(data)]
        data[-1][-1] = ""
        base["key"] = "id"
        plan["outcome"] = "y"
        plan["analyses"].append(dict(analysis_id="x", type="describe", outcome="x"))
        expected = {"analyses.avg.groups.All.mean": 14.2, "analyses.avg.n": 5,
                    "analyses.x.groups.All.mean": 13/6, "analyses.x.n": 6}
    elif key == "independent_duplicates":
        expected["wide_rows"] = 6
    elif key == "exact_spearman":
        head, data = ["x", "y"], [[i, i*i] for i in range(1, 6)]
        plan["analyses"] = [dict(analysis_id="R", type="Spearman", x_col="x", y_col="y")]
        expected = {"analyses.R.r": 1., "analyses.R.p_value": 2/math.factorial(5)}
    elif key == "renamed_delivery":
        names = ["metrics.json", "analysis-report.md", "tables/cleaned.csv"]
        data[1][1] = 1.25
        plan["cleaning_steps"] = [dict(type="bin", column="x", thresholds=[2], labels=["low", "high"], output="band")]
        expected.update(wide_rows=6, has_business_and_bin=True)
    elif key.startswith("sql_"):
        data[1][1] = 1.25
        mirror = [row[:] for row in data]
        different = blocked or key == "sql_optional"
        if different:
            mirror[-1][-1] += 6
        sql_source(src, mirror)
        check = dict(id="mean", file="mirror.sqlite", required=key != "sql_optional",
                     sql="SELECT AVG(y) AS m FROM t", compare={"m": "$analyses.avg.groups.All.mean"})
        if "groups" in key:
            plan["analyses"].append(dict(avg, analysis_id="strata", group="g"))
            check.update(group_column="g", sql="SELECT g, AVG(y) AS m, COUNT(*) AS n FROM t GROUP BY g",
                         compare={"m": "analyses.strata.groups.{group}.mean",
                                  "n": "analyses.strata.groups.{group}.n"})
            expected.update(check_count=6, differing_groups=["C"] if different else [],
                            max_delta=3. if different else 0.)
        else:
            expected.update(check_count=1, max_delta=1. if different else 0.)
        plan["reconcile_checks"] = [check]
        expected["metrics_reconciled"] = not blocked
        if key == "sql_optional":
            expected["warning_issued"] = True
    elif key == "join_filter":
        head, data = ["id", "y"], [[i, i] for i in range(1, 7)]
        base["key"] = "id"
        plan["tables"].append(dict(file="qc.csv", key="id", tag="q"))
        write_csv(src/"qc.csv", ["id", "ok"], [[i, int(i < 5)] for i in range(1, 6)])
        avg["outcome"] = "r.y"
        plan["cleaning_steps"] = [dict(type="filter", column="q.ok", op="==", value=1)]
        names.append("exclusions.json")
        expected = {"funnel": [6, 5, 4], "analyses.avg.groups.All.mean": 2.5, "wide_rows": 4}
    elif key == "ordered_cleaning":
        head = ["uid", "y", "ok"]
        data = [["a", 1, 1], ["a", 2, 1], ["b", "", 1], ["c", 3, 1], ["d", 100, 1], ["e", 9, 0]]
        plan["cleaning_steps"] = [
            dict(type="filter", column="ok", op="==", value=1),
            dict(type="deduplicate", subset=["uid"], keep="first"),
            dict(type="impute", columns=["y"], strategy="median"),
            dict(type="winsorize", columns=["y"], method="quantile", quantiles=[.25, .75]),
            dict(type="bin", column="y", thresholds=[5], labels=["low", "high"], output="band")]
        expected = {"funnel": [6, 5, 4], "analyses.avg.groups.All.mean": (2.5+3+3+27.25)/4,
                    "wide_rows": 4, "imputed": 1, "high_bin": 1}
    elif key == "collinear_ols":
        head, data = ["x", "z", "y"], []
        for i in range(240):
            x = (i-120)/25
            z = x*.975+math.sin(i*1.5)*.12
            data.append([x, z, 1.35+2*x-1.2*z+.33*math.cos(i*.57)])
        plan["analyses"] = [dict(analysis_id="model", type="ols", predictors=["x", "z"], outcome="y")]
        expected = model_reference(data)
    elif key == "wide_screen":
        head = [f"v{j}" for j in range(13)]+["site", "arm", "phase"]
        data = [[math.sin(i*.3+j*.71)+.001*(i+j)**2 for j in range(13)]
                +["AB"[i % 2], "CDE"[i % 3], "FG"[i//3 % 2]] for i in range(30)]
        plan.update(analysis_mode="exploratory", analyses=[])
        names.append("figures/correlation_heatmap.svg")
        expected = {"descriptions": 13, "pair_tests": 78, "adjusted_pairs": 78, "group_tests": 39}
    elif key in ("named_groups", "reordered_groups"):
        head = ["g", "y"]
        data = [["Ni", v] for v in (3, 5, 7)]+[["Cu", v] for v in (1, 2, 3)]
        if key == "reordered_groups":
            head, data = head[::-1], [r[::-1] for r in data[::-1]]
        plan["analyses"] = [dict(analysis_id="contrast", type="Welch_t", group="g", outcome="y",
                                 levels=["Ni", "Cu"])]
        expected = {"analyses.contrast.difference": 3., "analyses.contrast.groups.Ni.mean": 5.}
    elif key in ("tiny_mean", "locked_template"):
        head, data = ["x", "y"], [[1, .0003], [2, .0005], [3, .0007]]
        expected = {"analyses.avg.groups.All.mean": .0005, "precise_text": True}
        if key == "locked_template":
            template = "## 1. 清洗与统计（28 天，α=0.05）\n\n均值 {{analyses.avg.groups.All.mean:.2f}}\n"
            plan["report_template"] = "template.md"
            expected.update(filled_template=True, changed_template_blocked=True)
    else:
        raise KeyError(key)
    put(src/"case.json", dict(case_id=key, output_contract=dict(required_files=names, allowed_files=names)))
    put(src/"task.md", f"Evaluate {key} on the supplied synthetic data. Retain observation multiplicity.\n")
    write_csv(src/"observations.csv", head, data)
    return plan, names, expected, blocked, template


def naive_inventory(src, work):
    rows = records(src/"observations.csv")
    fields = list(rows[0])
    put(work/"study.starter.json", dict(tables=[dict(file="observations.csv", tag="r", key=fields[0])]))
    put(work/"study_digest.md", "Columns: "+", ".join(fields)+"\n")
    return 0


def naive(src, work, out, mode):
    """A generic CSV script. It does not call any production modules."""
    if mode == "inspect":
        return naive_inventory(src, work)
    if mode == "verify":
        required = read(src/"case.json")["output_contract"]["required_files"]
        return 0 if all((out/f).is_file() for f in required) else 2
    plan = read(work/"study.json")
    table = plan["tables"][0]
    original = records(src/table["file"])
    # Conventional global complete-case filtering and removal of duplicate rows.
    unique = {tuple(row.values()): row for row in original if all(row.values())}
    rows = list(unique.values())
    for right in plan["tables"][1:]:
        lookup = {row[right["key"]]: row for row in records(src/right["file"])}
        rows = [{**row, **lookup[row[table["key"]]]} for row in rows if row[table["key"]] in lookup]
    write_csv(out/"cleaned.csv", list(rows[0]), [row.values() for row in rows])
    fits, report = {}, []
    means = lambda values: dict(n=len(values), mean=st.fmean(values))
    if plan.get("analysis_mode") == "exploratory":
        numeric, categories = [], []
        for field in rows[0]:
            try:
                values = [float(row[field]) for row in rows]
            except ValueError:
                categories.append(field)
            else:
                numeric.append(field)
                fits[field] = dict(type="describe", groups={"All": means(values)})
        from scipy import stats
        for x, y in itertools.combinations(numeric, 2):
            r, p = stats.spearmanr([float(row[x]) for row in rows], [float(row[y]) for row in rows])
            fits[x+"_"+y] = dict(type="correlation", r=float(r), p_value=float(p))
        for g, x in itertools.product(categories, numeric):
            levels = sorted({r[g] for r in rows})
            buckets = [[float(row[x]) for row in rows if row[g] == level] for level in levels]
            fits[g+"_"+x] = dict(type="group_compare", p_value=float(stats.f_oneway(*buckets).pvalue))
    for q in plan.get("analyses", []):
        kind, aid = q["type"].lower(), q["analysis_id"]
        y = q.get("outcome", q.get("y_col")).split(".")[-1]
        values = [float(row[y]) for row in rows]
        fit = dict(type=kind, n=len(values))
        if kind in ("describe", "welch_t"):
            group = q.get("group")
            keys = [row[group] if group else "All" for row in rows]
            fit["groups"] = {k: means([v for v, label in zip(values, keys) if label == k])
                             for k in dict.fromkeys(keys)}
            if kind == "welch_t":
                a, b = fit["groups"].values()
                fit["difference"] = a["mean"]-b["mean"]
        elif kind == "spearman":
            from scipy import stats
            r, p = stats.spearmanr([float(row[q["x_col"]]) for row in rows], values)
            fit.update(r=float(r), p_value=float(p))
        elif kind == "ols":
            import numpy as np
            x = np.asarray([[1., *[float(row[c]) for c in q["predictors"]]] for row in rows])
            beta = np.linalg.lstsq(x, values, rcond=None)[0]
            err = np.sum((values-x@beta)**2)
            fit.update(r_squared=float(1-err/np.sum((values-np.mean(values))**2)),
                       rmse=math.sqrt(err/len(values)))
        report.append(f"{aid}, n={len(values)}, mean={st.fmean(values):.2f}")
        fits[aid] = fit
    put(out/"metrics.json", dict(analyses=fits))
    put(out/"report.md", "\n".join(report or list(fits))+"\n")
    put(out/"result.json", dict(status="completed"))
    return 0


def intervention(key, src, work, out):
    """Activate one modification in a child interpreter. Keep independent checks enabled."""
    sys.path.insert(0, str(ROOT/"scripts"))
    import cleaning
    import evidence
    import inference
    import inventory
    import publish
    import roster
    import workflow

    if key == "inventory":
        inventory.inspect_case = naive_inventory
    elif key == "independent_denominators":
        original = inference.run

        def listwise(plan, link):
            rows = {k: row for k, row in link[0].items() if all(row.values())}
            result = original(plan, (rows, link[1]))
            fit = result[0]["x"]
            put(work/"probe.json", dict(x_n=fit["n"], x_mean=fit["groups"]["All"]["mean"]))
            return result

        inference.run = listwise
    elif key == "exact_spearman":
        def asymptotic(x, y, stats):
            r, p = stats.spearmanr(x, y)
            put(work/"probe.json", dict(p_value=float(p)))
            return float(r), float(p), "asymptotic_t"

        inference.rank_test = asymptotic
    elif key == "sql_block":
        original = evidence.reconcile

        def ungated(src, plan, run):
            original(src, plan, run)
            run.update(metrics_reconciled=True, uncertainty=[])
            run["reconciliation"]["metrics_reconciled"] = True
            put(work/"probe.json", dict(discrepancies=sum(q["status"] != "match"
                                                        for q in run["reconciliation_checks"]),
                                        release_allowed=run["metrics_reconciled"]))

        evidence.reconcile = ungated
    elif key == "renamed_delivery":
        workflow._ALIAS_GROUPS = ()
    elif key == "join_filter":
        cleaning.execute = lambda *args, **kwargs: None
    else:
        raise KeyError(key)
    mode = ["--inspect"] if key == "inventory" else ["--plan", str(work/"study.json")]
    sys.argv[:] = [str(SCRIPT), "-i", str(src), "-w", str(work), "-o", str(out), *mode]
    return roster.cli(lambda: publish.main(True), rewrite=True)


def worker(args):
    arm, mode, *paths = args
    src, work, out = [Path(p).resolve() for p in paths]
    if any(ROOT.resolve() not in p.parents for p in (src, work, out)):
        raise ValueError("Benchmark workers require an isolated local fixture")
    if arm == "naive":
        return naive(src, work, out, mode)
    return intervention(arm, src, work, out)


def invoke(arm, mode, src, work, out):
    if arm == "full":
        program = SCRIPT.with_name("confirm.py") if mode == "verify" else SCRIPT
        args = [program, "-i", src, "-w", work, "-o", out]
        args += ["--inspect"] if mode == "inspect" else ["--plan", work/"study.json"]
    else:
        args = [BENCH, "--worker", arm, mode, src, work, out]
    env = {**os.environ, "TMP": str(work.parent), "TEMP": str(work.parent), "TMPDIR": str(work.parent),
           "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-B", *args], cwd=ROOT, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=180)


def compare(a, b):
    if type(a) in (float, int) and type(b) in (float, int):
        return math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-12)
    return type(a) == type(b) and a == b


def field(value, path):
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def measure(key, out, changed_template_blocked):
    if key == "inventory":
        draft = read(out/"study.starter.json")
        digest = out/"study_digest.md"
        text = digest.read_text(encoding="utf-8") if digest.is_file() else ""
        table = next(iter(draft.get("tables", [])), {})
        return dict(observed_header=table.get("file") == "observations.csv" and not draft.get("analyses")
                    and all(f"| {name} |" in text for name in ("g", "x", "y")),
                    assumed_key=bool(table.get("key")), profiled_sql="mirror.sqlite / t" in text,
                    duplicates_found="Exact duplicate rows = 1" in text)
    obj = read(out/"metrics.json")
    report = out/("analysis-report.md" if key == "renamed_delivery" else "report.md")
    text = report.read_text(encoding="utf-8") if report.is_file() else ""
    cleaned = out/("tables/cleaned.csv" if key == "renamed_delivery" else "cleaned.csv")
    rows = records(cleaned) if cleaned.is_file() else []
    obj.update(wide_rows=len(rows), has_business_and_bin=bool(rows) and
               {"g", "x", "y", "band"} <= rows[0].keys(), precise_text="0.0005" in text,
               filled_template="均值 0.0005" in text and "机器审计附录" in text and "{{" not in text,
               changed_template_blocked=changed_template_blocked,
               imputed=sum(row.get("imputed_y") in ("1", "1.0", "True") for row in rows),
               high_bin=sum(row.get("band") == "high" for row in rows))
    checks = obj.get("reconciliation_checks", [])
    fits = list(obj.get("analyses", {}).values())
    obj.update(warning_issued=any("mirror.sqlite" in w for w in obj.get("warnings", [])),
               check_count=len(checks),
               max_delta=max((abs(q["difference"]) for q in checks if q.get("difference") is not None),
                             default=None),
               differing_groups=[q.get("group") for q in checks if q["status"] != "match"],
               descriptions=sum(q["type"] == "describe" for q in fits),
               group_tests=sum(q["type"] == "group_compare" for q in fits),
               pair_tests=sum(q["type"] == "correlation" for q in fits),
               adjusted_pairs=sum(q["type"] == "correlation" and "p_holm" in q and "p_bh" in q for q in fits))
    return obj


def trial(parent, key, arm, src, design):
    plan, required, expected, blocked, template = design
    folder = parent/arm
    work, out = folder/"work", folder/"out"
    work.mkdir(parents=True)
    out.mkdir()
    put(work/"study.json", plan)
    if template:
        put(work/"template.md", template)
    mode = "inspect" if key == "inventory" else "publish"
    start = time.perf_counter()
    process = invoke(arm, mode, src, work, out)
    elapsed = time.perf_counter()-start
    dest = work if mode == "inspect" else out
    result = read(out/"result.json")
    status = ("inspected" if process.returncode == 0 else "failed") if mode == "inspect" else result.get("status")
    verify_code, rejected = None, False
    if template and process.returncode == 0:
        put(work/"template.md", template+"\nChanged after release\n")
        verify = invoke(arm, "verify", src, work, out)
        verify_code = verify.returncode
        rejected = verify_code == 2 and read(out/"result.json").get("status") != "completed"
    actual = measure(key, dest, rejected)
    values = {name: field(actual, name) for name in expected}
    wrong = {name: dict(expected=value, actual=values[name]) for name, value in expected.items()
             if not compare(value, values[name])}
    missing = [name for name in required if not (dest/name).is_file() or (dest/name).stat().st_size == 0]
    wanted = "inspected" if mode == "inspect" else "partial" if blocked else "completed"
    release_ok = status == wanted and process.returncode == (2 if blocked else 0)
    if mode != "inspect" and arm != "naive":
        release_ok &= result.get("contract_valid") is (not blocked)
    false_completion = status == "completed" and (blocked or bool(missing) or bool(wrong))
    changes = (["correct primary output"] if wrong else [])+["supply "+name for name in missing]
    if not release_ok:
        changes.append("correct release decision")
    ok = release_ok and not missing and not wrong
    record = dict(fixture=key, arm=arm, passed=ok, primary_correct=not wrong, status=status,
                  expected_status=wanted, exit_code=process.returncode, required_files=required,
                  missing_files=missing, observed=values, false_completion=false_completion,
                  manual_rewrite_steps=len(changes), repairs=changes, elapsed_seconds=round(elapsed, 6))
    if verify_code is not None:
        record["tamper_confirm_exit"] = verify_code
    if not ok:
        record["failure"] = dict(differences=wrong, release_ok=release_ok, missing_files=missing,
                                 uncertainty=result.get("uncertainty", []),
                                 stderr=process.stderr.strip()[-900:])
    if arm in REMOVE:
        record["mechanism_removed"] = REMOVE[arm]
        record["before_independent_check"] = read(work/"probe.json")
    return record


def aggregate(rows):
    total = sum(len(r["required_files"]) for r in rows)
    present = total-sum(len(r["missing_files"]) for r in rows)
    correct = sum(r["primary_correct"] for r in rows)
    return dict(fixtures=len(rows), passed=sum(r["passed"] for r in rows), correct=correct,
                primary_accuracy=correct/len(rows), required_files=total, delivered_files=present,
                coverage=present/total, false_completions=sum(r["false_completion"] for r in rows),
                manual_rewrite_steps=sum(r["manual_rewrite_steps"] for r in rows),
                elapsed_seconds=round(sum(r["elapsed_seconds"] for r in rows), 6))


def reproduced(row):
    """Demand the predicted fault, not merely a failing subprocess."""
    if row["passed"] or "Traceback" in row["failure"]["stderr"]:
        return False
    key, obs = row["fixture"], row["observed"]
    intermediate = row["before_independent_check"]
    if key == "inventory":
        return row["exit_code"] == 0 and obs["assumed_key"] and not obs["profiled_sql"]
    if key == "independent_denominators":
        return intermediate.get("x_n") == 5 and compare(intermediate.get("x_mean"), 1.8)
    if key == "exact_spearman":
        return intermediate.get("p_value", 1) < 1e-9
    if key == "sql_block":
        return (intermediate.get("discrepancies") == 1 and intermediate.get("release_allowed") is True
                and row["status"] == "partial" and row["exit_code"] == 2
                and any("Reconciliation gate" in msg for msg in row["failure"]["uncertainty"]))
    if key == "renamed_delivery":
        return "tables/cleaned.csv" in row["missing_files"] and "analysis-report.md" in row["missing_files"]
    return obs["funnel"] == [6, 5] and obs["wide_rows"] == 5


def main():
    runs = {"naive": [], "full": [], "ablations": []}
    with tempfile.TemporaryDirectory(prefix="gain-", dir=ROOT) as base:
        for key in CASES:
            folder = Path(base).resolve()/key
            src = folder/"input"
            design = fixture(key, src)
            for arm in ("naive", "full"):
                row = trial(folder, key, arm, src, design)
                runs[arm].append(row)
                if arm == "full" and not row["passed"]:
                    print("FAILED", key, row["failure"], flush=True)
            if key in REMOVE:
                ablation = trial(folder, key, key, src, design)
                ablation["fault_reproduced"] = bool(row["passed"] and reproduced(ablation))
                runs["ablations"].append(ablation)
                if not ablation["fault_reproduced"]:
                    print("CHECK ABLATION", key, ablation, flush=True)
    summary = {arm: aggregate(runs[arm]) for arm in ("naive", "full")}
    summary["ablations"] = dict(tested=len(REMOVE),
                                reproduced=sum(a["fault_reproduced"] for a in runs["ablations"]))
    results = dict(scope="仅本机合成对照，不替代平台正式对照。", python=sys.version.split()[0],
                   protocol=[
                       "Identical synthetic sources and plans. Both arms start a fresh Python process per case.",
                       "Naive CSV baseline joins by key, removes duplicates and incomplete rows globally, uses "
                       "SciPy asymptotic ranks, ordinary least squares, first-seen group order and fixed names.",
                       "Full uses the actual inspect or publish entry point including built-in independent verification.",
                       "Correct means every declared target for the fixture agrees, including requested process "
                       "evidence. Numerical comparisons use rel_tol=1e-8 and abs_tol=1e-12.",
                       "Coverage counts required nonempty files, with contents checked separately. A false completion "
                       "claims completion despite a wrong target, missing file or required stop.",
                       "Manual rewrites are a reproducible repair-count proxy, not observed operator behavior. Count "
                       "one for any primary correction, one per missing file and one for an incorrect release decision.",
                       "Elapsed time is one local cold-process wall-clock observation per arm and case, including "
                       "startup and writes. Fixture setup, scoring and the extra post-release tampering probe are excluded.",
                       "Each ablation replaces one mechanism in memory for one targeted case. Other checks remain "
                       "active and may block a wrong estimate before publication. These tests do not estimate the "
                       "effect of independent components on an external population."
                   ], summary=summary, **runs)
    put(BENCH.with_name("gain_ablation_results.json"), results)
    print(results["scope"])
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(summary["full"]["passed"] != len(CASES) or summary["ablations"]["reproduced"] != len(REMOVE)
               or any("Traceback" in r.get("failure", {}).get("stderr", "") for r in runs["naive"]))


if __name__ == "__main__":
    sys.exit(worker(sys.argv[2:]) if sys.argv[1:2] == ["--worker"] else main())

