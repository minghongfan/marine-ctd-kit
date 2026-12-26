import sys; sys.dont_write_bytecode = True
from guard import protect, encoding_for, _contract
from delivery import (allowed_files, audit_tables, auto_plan, default_binding, evidence_names,
                      exploratory_tests, map_result, reproduce, study_evidence)
from source_tools import select_rows, derive_rows
from methods import TYPES, PAIRED, CORRELATION, matched, association, primary as declared_test
import argparse
import csv
import hashlib
import json
import math
import re
import statistics
from collections import Counter
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

try:
    import numpy as np
    from scipy import stats as st
    from scipy.special import gammaln
except ImportError:
    np = st = None

EMPTY = {"", "na", "n/a", "nd", "null", "nan", "<lod", "<loq"}
LEDGERS = ("missing.json", "duplicates.json", "anomalies.json", "mismatches.json")
BOUNDARIES = [
    "The first group minus the second defines direction. Rank tests compare distributions and do not establish median differences.",
    "A 95% interval for a mean describes estimation uncertainty. It does not predict the range of individual observations.",
    "The two-sided family includes all declared primary tracks. Holm adjustment excludes diagnostics and sensitivity fits.",
    "Shapiro and median-centered Levene are descriptive diagnostics. Keep the declared methods regardless of their results.",
    "Associations alone cannot identify causal effects. Absence of significance does not establish equivalence."
]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def store(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = obj if isinstance(obj, str) else json.dumps(obj, indent=2, allow_nan=False, ensure_ascii=False) + "\n"
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw.encode())
    Path(f.name).replace(path)


def read(path):
    return json.loads(path.read_text(encoding=encoding_for(path)))


def inventory(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def dataset(folder, filename, table=None, sql=None):
    folder = Path(folder).resolve()
    file = (folder/filename).resolve()
    check(folder in file.parents and file.is_file(), "Source missing or outside input")
    if file.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        heads, records = select_rows(file, table, sql)
        rows = [["" if x is None else str(x) for x in r] for r in records]
    else:
        check(sql is None, "A SQL projection requires a SQLite primary source")
        check(file.suffix.lower() in (".csv", ".tsv"), "Expected CSV, TSV or SQLite")
        with file.open(encoding=encoding_for(file), newline="") as f:
            reader = csv.reader(f, delimiter="\t" if file.suffix.lower() == ".tsv" else ",", strict=True)
            heads, rows = next(reader), list(reader)
    check(heads and all(heads) and len(set(heads)) == len(heads) and rows and
          all(len(r) == len(heads) for r in rows), "Empty or inconsistent source")
    return [dict(zip(heads, r)) for r in rows]


def numeric(text):
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def audit(folder, plan, output=None, verify=False, work=None):
    primary = plan["primary_source"]
    database = {".db", ".sqlite", ".sqlite3"}
    other = {".csv", ".tsv"} if Path(primary).suffix.lower() in database else database
    alternatives = [p.relative_to(folder).as_posix() for p in folder.rglob("*")
                    if p.is_file() and p.suffix.lower() in other]
    mirror_name = plan.get("mirror")
    if not mirror_name and alternatives:
        check(len(alternatives) == 1, "Identify the matching source mirror")
        mirror_name = alternatives[0]
    source = dataset(folder, primary, plan.get("table"), plan.get("sql"))
    # A sentinel is unavailable for derivation too. Retain its verbatim spelling in the raw ledger.
    sentinels = {}
    for task in plan.get("tests", []):
        codes = task.get("missing_y", [])
        check(isinstance(codes, list) and all(isinstance(v, str) for v in codes),
              "Supply sentinel codes as a list of strings")
        sentinels.setdefault(task["y"], set()).update(codes)
    inputs = [{k: None if v.strip().casefold() in EMPTY or v.strip() in sentinels.get(k, ())
               else v for k, v in row.items()} for row in source]
    derived = derive_rows(inputs, plan.get("derive"))
    for row, original in zip(derived, source):
        row.update(original)
    data = [{k: "" if v is None else str(v) for k, v in row.items()} for row in derived]
    missing, repeats, odd, unmatched = [], [], [], []
    seen = {}
    for index, row in enumerate(data, 1):
        tokens = tuple(row.values())
        if tokens in seen:
            repeats.append(dict(row=index, first=seen[tokens], action="retained for review"))
        else:
            seen[tokens] = index
        for field, value in row.items():
            if value.strip().casefold() in EMPTY:
                missing.append(dict(row=index, field=field, raw=value))
    numeric_fields = set()
    for task in plan.get("tests", []):
        if TYPES.get(task["method"]) != "binary":
            numeric_fields.add(task["y"])
        if "x" in task:
            numeric_fields.add(task["x"])
    fields, candidates, low_levels = {}, [], {}
    roles = plan.get("column_roles", {})
    check(isinstance(roles, dict) and roles.keys() <= data[0].keys() and
          all(v in ("numeric","continuous","categorical","categorical_coded","identifier") for v in roles.values()),
          "Declare known column roles for source or derived fields")
    for col in data[0]:
        raw = [r[col] for r in data if r[col].strip().lower() not in EMPTY]
        numbers = [numeric(v) for v in raw]
        valid = [v for v in numbers if v is not None]
        distinct = len(set(raw))
        integer = bool(valid) and len(valid) == len(raw) and all(v.is_integer() for v in valid)
        if integer and 2 <= len(set(valid)) <= 6 and col not in roles:
            low_levels[col] = len(set(valid))
        if roles.get(col) in ("categorical","categorical_coded","identifier") or (
                col not in roles and integer and (distinct <= min(12, max(4, len(raw)//3))
                                                 or re.search(r"(^id$|_id$|code$)", col, re.I))):
            candidates.append(col)
        fields[col] = dict(missing=len(data)-len(raw), numeric=len(valid), distinct=distinct,
                           nonnumeric=len(raw)-len(valid))
        screen = []
        for index, row in enumerate(data, 1):
            text = row[col].strip()
            if text.casefold() in EMPTY:
                continue
            value = numeric(text)
            if text in sentinels.get(col, ()):
                odd.append(dict(row=index, field=col, raw=row[col], reason="declared sentinel"))
            elif value is None and (col in numeric_fields or roles.get(col) in ("numeric", "continuous")
                                    or (col not in candidates and len(valid) > len(raw)/2)):
                odd.append(dict(row=index, field=col, raw=row[col], reason="non-numeric or nonfinite"))
            elif value is not None:
                screen.append((index, value))
        if len(screen) >= 4 and col not in candidates:
            q1, median, q3 = statistics.quantiles([v for _, v in screen], method="inclusive")
            mad = statistics.median(abs(x-median) for _, x in screen)
            for index, value in screen:
                if value < q1-1.5*(q3-q1) or value > q3+1.5*(q3-q1):
                    odd.append(dict(row=index, field=col, raw=data[index-1][col], reason="outside Tukey fences"))
                if mad and 0.67448975*abs(value-median) > 3.5*mad:
                    odd.append(dict(row=index, field=col, raw=data[index-1][col],
                                    reason="absolute Modified-Z above 3.5"))
    if mirror_name:
        check((folder/mirror_name).resolve() != (folder/primary).resolve(), "Mirror must be a separate file")
        mirror = dataset(folder, mirror_name, plan.get("table"), plan.get("mirror_sql"))
        if set(source[0]) != set(mirror[0]):
            unmatched.append(dict(primary=list(source[0]), mirror=list(mirror[0]), reason="headers differ"))
        else:
            def signature(row):
                return tuple(Decimal(v) if numeric(v) is not None and not re.search(r"^0\d", v) else v
                             for v in (row[k] for k in source[0]))
            for name, rows, other_rows in ((primary, source, mirror), (mirror_name, mirror, source)):
                available = Counter(map(signature, other_rows))
                for index, row in enumerate(rows, 1):
                    key = signature(row)
                    if available[key]:
                        available[key] -= 1
                    else:
                        unmatched.append(dict(source=name, row=index, reason="no equivalent row in other source"))
    ledgers = dict(zip(LEDGERS, (missing, repeats, odd, unmatched)))
    if unmatched and work is not None:
        store(work/"mismatches.json", unmatched)
    if output is not None:
        for name, entries in ledgers.items():
            if verify:
                check(read(output/name) == entries, "Changed audit ledger " + name)
            else:
                store(output/name, entries)
    check(not unmatched, "Mirror differs. Review mismatches.json in the working directory before modeling")
    return data, dict(rows=len(data), primary_source=primary, mirror=mirror_name,
                      fields=fields, column_roles=roles, low_level_integers=low_levels,
                      categorical_candidates=candidates, duplicate_rows=[r["row"] for r in repeats],
                      audit_counts={name: len(items) for name, items in ledgers.items()})


def members(data, test, candidates, source_ids=None):
    method, y = TYPES.get(test["method"]), test["y"]
    source_ids = source_ids if source_ids is not None else range(1, len(data)+1)
    if method in ("paired", "correlation"):
        return matched(data, source_ids, test, EMPTY)
    if method == "describe":
        values, ids, drops = [], [], []
        for index, row in zip(source_ids, data):
            value = numeric(row[y])
            if value is None or row[y].strip() in test.get("missing_y", []):
                drops.append([index, "unavailable response"])
            else:
                ids.append(index)
                values.append(value)
        return [values], dict(n=len(ids), included=ids, exclusions=drops)
    check(isinstance(test.get("missing_y", []), list) and all(isinstance(s, str) for s in test.get("missing_y", [])),
          "Supply sentinel codes as a list of strings")
    check(method in ("two", "multi", "binary", "ols"), "Method is outside the declared matrix")
    ids, drops, x, values = [], [], [], []
    if method != "ols":
        levels = test["levels"]
        check(all(isinstance(k, str) and k for k in levels) and len(set(levels)) == len(levels)
              and (len(levels) >= 3 if method == "multi" else len(levels) == 2), "Invalid group order")
    for i, row in zip(source_ids, data):
        a = numeric(row[test["x"]]) if method == "ols" else row[test["group"]]
        b = row[y].strip() if method == "binary" else numeric(row[y])
        if row[y].strip() in test.get("missing_y", []):
            b = None
        if a is None or (method != "ols" and a not in levels):
            drops.append([i, "missing predictor" if method == "ols" else "outside declared levels"])
        elif b is None or (method == "binary" and b.lower() in EMPTY):
            drops.append([i, "unavailable response"])
        else:
            ids.append(i)
            x.append(a)
            values.append(b)
    if method == "binary":
        check(len(set(values)) == 2 and test["event"] in values, "Need exactly two observed outcome categories")
    array = np.asarray if np is not None else list
    if method == "ols":
        check(ids, "Regression needs numeric predictor and outcome pairs")
        samples = [array(x), array(values)]
    else:
        samples = [array([float(b == test["event"]) if method == "binary" else b
                             for a, b in zip(x, values) if a == k]) for k in levels]
        check(all(len(a) for a in samples), "Unobserved planned group")
    return samples, dict(n=len(ids), included=ids, exclusions=drops)


def diagnostics(groups):
    rows = []
    for a in groups:
        check(len(a) >= 2 and np.ptp(a) > 0, "Need at least two variable observations per group")
        radius = float(st.t.ppf(.975, len(a)-1)*st.sem(a))
        m = float(a.mean())
        normal = float(st.shapiro(a).pvalue) if 3 <= len(a) <= 5000 else None
        rows.append(dict(n=len(a), mean=m, sd=float(a.std(ddof=1)), mean_ci95=[m-radius, m+radius],
                         shapiro_p=normal))
    dev = [abs(a-np.median(a)) for a in groups]
    levene = float(st.levene(*groups, center="median").pvalue) if any(np.ptp(a) for a in dev) else None
    flags = [r["shapiro_p"] for r in rows] + [levene]
    focus = ("insufficient diagnostic information" if any(p is None for p in flags)
             else "review rank sensitivity and heterogeneity" if min(flags) < .05
             else "review the mean contrast and its rank sensitivity")
    return {"groups": rows, "levene_p": levene, "diagnostic_reading": focus}


def effects(groups, pair):
    n = [a.shape[1] for a in groups]
    total, df = sum(n), sum(n)-len(n)
    means = [a.mean(axis=1) for a in groups]
    within = sum(((a-m[:, None])**2).sum(axis=1) for a, m in zip(groups, means))
    if pair:
        correction = math.exp(gammaln(df/2)-.5*math.log(df/2)-gammaln((df-1)/2))
        ranks = st.rankdata(np.hstack(groups), axis=1)
        u = ranks[:, :n[0]].sum(axis=1) - n[0]*(n[0]+1)/2
        with np.errstate(divide="ignore", invalid="ignore"):
            return dict(g=correction*(means[0]-means[1])/np.sqrt(within/df),
                        rank_biserial=2*u/(n[0]*n[1])-1)
    grand = sum(k*m for k, m in zip(n, means))/total
    between = sum(k*(m-grand)**2 for k, m in zip(n, means))
    with np.errstate(divide="ignore", invalid="ignore"):
        return dict(eta2=between/(within+between),
                    omega2=(between-(len(n)-1)*within/df)/(within+between+within/df))


def compare(groups, pair, seed):
    out = diagnostics(groups)
    out.update({k: float(v[0]) for k, v in effects([a[None, :] for a in groups], pair).items()})
    rng = np.random.default_rng(seed)
    samples = {name: [] for name in (("g", "rank_biserial") if pair else ("eta2", "omega2"))}
    batch = max(1, min(200, 300000 // sum(map(len, groups))))
    for offset in range(0, 2000, batch):
        draws = [rng.choice(a, (min(batch, 2000-offset), len(a)), replace=True) for a in groups]
        for name, values in effects(draws, pair).items():
            samples[name].extend(values[np.isfinite(values)].tolist())
    for name, vals in samples.items():
        key = "rank" if name == "rank_biserial" else name
        check(len(vals) >= 1000, "Too few finite bootstrap estimates")
        out[key+"_ci95"] = np.quantile(vals, [.025, .975]).tolist()
        out[key+"_draws"] = len(vals)
    if pair:
        a, b = groups
        welch = st.ttest_ind(a, b, equal_var=False)
        interval = welch.confidence_interval()
        rank = st.mannwhitneyu(a, b, alternative="two-sided", method="asymptotic")
        out.update(difference=float(a.mean()-b.mean()), difference_ci95=[float(interval.low), float(interval.high)],
                   welch_t=float(welch.statistic), welch_p=float(welch.pvalue), welch_df=float(welch.df),
                   rank_p=float(rank.pvalue), u=float(rank.statistic))
    else:
        f, k = st.f_oneway(*groups), st.kruskal(*groups)
        out.update(anova_f=float(f.statistic), anova_p=float(f.pvalue), kruskal_h=float(k.statistic),
                   rank_p=float(k.pvalue))
    return out


def binary(groups):
    table = [[int(a.sum()), len(a)-int(a.sum())] for a in groups]
    (a, b), (c, d) = table
    p, q = a/(a+b), c/(c+d)
    z = float(st.norm.ppf(.975))
    def wilson(rate, n):
        center = (rate+z*z/(2*n))/(1+z*z/n)
        span = z*math.sqrt(rate*(1-rate)/n+z*z/(4*n*n))/(1+z*z/n)
        return center-span, center+span
    l1, h1 = wilson(p, a+b)
    l2, h2 = wilson(q, c+d)
    ci = st.contingency.odds_ratio(table, kind="conditional").confidence_interval()
    return dict(counts=table, fisher_p=float(st.fisher_exact(table, alternative="two-sided").pvalue),
                odds_ratio=a*d/(b*c) if b*c else None,
                or_ci95=[float(v) if math.isfinite(v) else None for v in ci],
                risk_difference=p-q, rd_ci95=[p-q-math.hypot(p-l1, h2-q), p-q+math.hypot(h1-p, q-l2)],
                or_note="Sample odds ratio with exact conditional limits. An unbounded endpoint is null.")


def adjust(analyses):
    tests = sorted((a[k], name+"."+k) for name, a in analyses.items()
                   for k in (("p",) if "p" in a else ("welch_p", "rank_p", "anova_p", "fisher_p")) if k in a)
    high, out = 0., {}
    for i, (p, key) in enumerate(tests):
        high = max(high, (len(tests)-i)*p)
        out[key] = min(1., high)
    return out


def regression(x, y, ids):
    """Simple OLS with HC3 slope inference and a single prespecified deletion refit."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    check(x.ndim == y.ndim == 1 and x.shape == y.shape and len(x) == len(ids) >= 4,
          "Regression and RESET need at least four complete pairs")
    check(np.isfinite(x).all() and np.isfinite(y).all(), "Nonfinite regression observations")

    def fit(a, b):
        n, df = len(a), len(a)-2
        scale = np.std(a) if n else 0
        check(df > 0 and scale > 0 and np.ptp(b) > 0, "Insufficient data or constant regression variable")
        design = np.column_stack((np.ones(n), (a-a.mean())/scale))
        inverse = np.linalg.pinv(design)
        centered = b-b.mean()
        beta = inverse @ centered
        fitted = design @ beta
        error = centered-fitted
        rss, tss = float(error @ error), float(centered @ centered)
        check(rss > 1e-24*tss, "Exact linear fit leaves no residual variance")
        leverage = np.einsum("ij,ji->i", design, inverse)
        check(max(leverage) < 1-1e-12, "Unit leverage prevents HC3 estimation")
        adjusted = error/(1-leverage)
        slope = float(beta[1]/scale)
        se = float(np.linalg.norm(inverse[1]*adjusted)/scale)
        check(np.isfinite(se) and se > 0, "HC3 slope uncertainty is undefined")
        radius = float(st.t.ppf(.975, df)*se)
        core = dict(slope=slope, hc3_se=se, ci95=[slope-radius, slope+radius],
                    p=float(2*st.t.sf(abs(slope/se), df)))
        cooks = adjusted**2 * leverage / (2*rss/df)
        return core, cooks, design, centered, fitted, rss, tss

    result, cooks, design, centered, fitted, rss, tss = fit(x, y)
    keep = cooks <= 4/len(x)
    result.update(intercept=float(y.mean()-result["slope"]*x.mean()), r2=1-rss/tss,
                  cooks=cooks.tolist(), influential=[int(k) for k, flag in zip(ids, keep) if not flag])
    try:
        result["refit"] = fit(x[keep], y[keep])[0]
    except ValueError as exc:
        result.update(refit=None, refit_reason=str(exc))
    # Centering and scaling predictions before squaring preserves the augmented column space.
    result.update(reset_f=None, reset_p=None)
    if fitted @ fitted <= 1e-24*tss:
        result["reset_reason"] = "Constant fitted response"
    else:
        aug = np.column_stack((design, (fitted/np.std(fitted))**2))
        coef, _, rank, _ = np.linalg.lstsq(aug, centered, rcond=None)
        remainder = centered-aug @ coef
        full = float(remainder @ remainder)
        if rank < 3 or full <= 1e-24*tss:
            result["reset_reason"] = "Singular or exact augmented fit"
        else:
            f = max(0., (rss-full)*(len(x)-3)/full)
            result.update(reset_f=f, reset_p=float(st.f.sf(f, 1, len(x)-3)))
    return result


def limited(groups, method, why):
    """Keep observable summaries when the planned inferential calculation is unavailable."""
    result = dict(limitation=why)
    if method == "ols":
        check(len(groups[0]), "No complete regression pairs")
        result.update(x_mean=statistics.fmean(groups[0]), y_mean=statistics.fmean(groups[1]))
    else:
        result["groups"] = [dict(n=len(a), mean=statistics.fmean(a),
                                 sd=statistics.stdev(list(map(float, a))) if len(a) >= 2 else None)
                            for a in groups]
        if len(groups) == 2:
            result["descriptive_gap"] = result["groups"][0]["mean"] - result["groups"][1]["mean"]
    return result


def _fit(rows, profile, plan, unique, sensitivity=False):
    analyses = {}
    removed = set(profile.get("duplicate_rows", [])) if unique else set()
    ids = [i for i in range(1, len(rows)+1) if i not in removed]
    sample = [rows[i-1] for i in ids]
    for test in plan["tests"]:
        name, method = test["name"], test["method"]
        kind = TYPES[method]
        try:
            groups, selection = members(sample, test, profile["categorical_candidates"], ids)
            if kind in ("paired", "correlation"):
                estimates = association(groups, method)
            elif kind == "describe":
                values = groups[0]
                check(values, "No usable numeric measurements")
                estimates = dict(mean=statistics.fmean(values), median=statistics.median(values),
                                 minimum=min(values), maximum=max(values),
                                 sd=statistics.stdev(values) if len(values) > 1 else None)
            elif np is None:
                estimates = limited(groups, kind, "NumPy or SciPy unavailable. Only descriptive summaries were computed.")
            elif kind == "ols" and any(len(a) < 4 or np.ptp(a) == 0 for a in groups):
                estimates = limited(groups, kind, "Too few complete pairs or zero variance prevents fitting.")
            elif kind == "ols":
                estimates = regression(*groups, selection["included"])
            elif kind == "binary":
                estimates = binary(groups)
            elif any(len(a) < 2 or np.ptp(a) == 0 for a in groups):
                estimates = limited(groups, kind, "A group has fewer than two measurements or zero variance. "
                                    "The prespecified joint inference is unavailable.")
            else:
                estimates = compare(groups, kind == "two", plan.get("seed", 2481))
            if kind in ("two", "multi", "binary"):
                declared_test(estimates, groups, method)
            analyses[name] = dict(selection, method=method, response=test["y"], levels=test.get("levels"),
                                  predictor=test.get("x", test.get("group")), event=test.get("event"),
                                  unit=test.get("unit", ""), **estimates)
        except ValueError as exc:
            if not sensitivity:
                raise
            analyses[name] = dict(limitation=str(exc))
    return analyses


def infer(rows, profile, plan):
    policy = plan.get("duplicate_policy", "retain")
    check(policy in ("retain", "exact"), "Use retain or exact for duplicate_policy")
    analyses = _fit(rows, profile, plan, policy == "exact")
    warnings = []
    for name, result in analyses.items():
        if "warning" in result:
            warnings.append(name + " - " + result["warning"])
    if profile["audit_counts"]["anomalies.json"]:
        warnings.append("Inspect anomalies.json. Range flags alone do not exclude measurements.")
    if profile.get("categorical_candidates"):
        warnings.append("Check possible categorical codes: " + ", ".join(profile["categorical_candidates"]))
    for col, levels in profile.get("low_level_integers", {}).items():
        warnings.append(f"{col} has {levels} integer levels and no declared role. Check whether "
                        "it is an experimental code before interpreting its numeric spacing.")
    alternate = {}
    if profile.get("duplicate_rows"):
        alternate = _fit(rows, profile, plan, policy != "exact", sensitivity=True)
        warnings.append("Exact repeat rows found. Compare the duplicate sensitivity fit before interpreting effects.")
    mode = plan.get("mode", "prespecified")
    return dict(analyses=analyses, mode=mode, warnings=warnings, holm=adjust(analyses), rows=profile["rows"],
                fields=profile["fields"],
                categorical_candidates=profile["categorical_candidates"],
                duplicate_sensitivity=dict(primary=policy, alternative="exact" if policy == "retain" else "retain",
                                           duplicate_rows=profile.get("duplicate_rows", []), analyses=alternate),
                interpretation=BOUNDARIES,
                intervals="95% t intervals cover mean contrasts and HC3 slopes. Fisher z limits for ranks are approximate. "
                          "Stratified percentile bootstrap intervals use 2000 draws. Odds ratio limits are conditional. "
                          "Risk difference limits use the Newcombe method.")


def narrative(report):
    def fmt(value):
        return "unavailable" if value is None else format(value, ".8g")

    lines = ["# " + report["mode"].capitalize() + " analyses", "",
             "| Analysis | Method | Included | Excluded rows | Raw p | Holm p |",
             "|---|---|---:|---:|---:|---:|"]
    for name, result in report["analyses"].items():
        keys = [k for k in report["holm"] if k.startswith(name+".")]
        for key in keys or [None]:
            track = key.split(".")[-1] if key else ""
            method = result["method"] + (" / "+track if track not in ("", "p") else "")
            lines.append(f"| {name} | {method} | {result['n']} | {len(result['exclusions'])} | "
                         f"{fmt(result.get(track))} | {fmt(report['holm'].get(key))} |")
    lines.extend(["", "## Source columns", "",
                  "| Field | Distinct | Numeric | Missing | Other | Categorical candidate |",
                  "|---|---:|---:|---:|---:|---|"])
    for field, details in report["fields"].items():
        safe = field.replace("|", r"\|")
        flag = "yes" if field in report["categorical_candidates"] else "no"
        lines.append(f"| {safe} | {details['distinct']} | {details['numeric']} | {details['missing']} | "
                     f"{details['nonnumeric']} | {flag} |")
    lines.append("")
    for name, result in report["analyses"].items():
        lines.extend([f"## {name} (n = {result['n']})", ""])
        unit = f" ({result['unit']})" if result["unit"] else ""
        predictor = " by " + result["predictor"] if result["predictor"] else ""
        lines.append(f"Response {result['response']}{unit}{predictor}. "
                     f"Excluded {len(result['exclusions'])} source rows.")
        if "mean" in result:
            lines.extend(["", "| Mean | SD | Median | Minimum | Maximum |", "|---:|---:|---:|---:|---:|",
                          "| "+" | ".join(fmt(result[k]) for k in ("mean", "sd", "median", "minimum", "maximum"))+" |"])
        if "r" in result:
            interval = ", ".join(map(fmt, result["ci95"])) if result["ci95"] else "unavailable"
            lines.append(f"The {result['method']} coefficient was {fmt(result['r'])}, "
                         f"95% CI [{interval}] using {result['interval_method']}.")
        if result["method"] in PAIRED:
            lines.append("Only complete pairs enter the first-minus-second difference and its t interval.")
            if result["method"] == "wilcoxon" and "algorithm" in result:
                lines.append(f"The signed-rank test used {result['nonzero']} nonzero pairs and {result['algorithm']}.")
        if result["levels"]:
            lines.append("Declared group order is " + ", ".join(result["levels"]) + ".")
        if result["event"] is not None:
            lines.append(f"The event is coded {result['event']}.")
        lines.append("")
        if "groups" in result:
            lines.extend(["| Group | N | Mean | Sample SD | Mean 95% CI | Shapiro p |",
                          "|---|---:|---:|---:|---:|---:|"])
            for label, g in zip(result["levels"], result["groups"]):
                ci = ", ".join(map(fmt, g["mean_ci95"])) if "mean_ci95" in g else "unavailable"
                safe = label.replace("|", r"\|")
                lines.append(f"| {safe} | {g['n']} | {fmt(g['mean'])} | {fmt(g['sd'])} | "
                             f"{ci} | {fmt(g.get('shapiro_p'))} |")
            lines.append("")
        if "diagnostic_reading" in result:
            lines.append(f"Median-centered Levene p = {fmt(result['levene_p'])}. "
                         f"Diagnostic guidance is to {result['diagnostic_reading']}. Both planned tracks are retained.")
        if "counts" in result:
            for label, (events, other) in zip(result["levels"], result["counts"]):
                lines.append(f"In {label}, {events} of {events+other} observations met the event criterion.")
        if "limitation" in result:
            lines.append(result["limitation"])
            if "descriptive_gap" in result:
                lines.append(f"The observed difference in means was {fmt(result['descriptive_gap'])}{unit}.")
            if "x_mean" in result:
                lines.append(f"The predictor and outcome means were {fmt(result['x_mean'])} and {fmt(result['y_mean'])}.")
        if "difference" in result:
            lines.append(f"The first group minus the second gave a mean difference of {fmt(result['difference'])}{unit}.")
        for field in ("difference", "g", "rank_biserial", "eta2", "omega2", "risk_difference", "odds_ratio", "slope"):
            if field not in result or (field == "rank_biserial" and result["method"] == "wilcoxon"):
                continue
            key = {"rank_biserial": "rank_ci95", "odds_ratio": "or_ci95", "risk_difference": "rd_ci95",
                   "slope": "ci95"}.get(field, field+"_ci95")
            estimate = fmt(result[field]) if result[field] is not None else "unbounded"
            if key not in result:
                continue
            lo, hi = result[key]
            upper = fmt(hi) if hi is not None else "unbounded"
            lines.append(f"- {field.replace('_', ' ')} = {estimate}, 95% CI [{fmt(lo)}, {upper}]")
        if "slope" in result:
            refit = fmt(result["refit"]["slope"]) if result["refit"] else result["refit_reason"]
            lines.append(f"Removing {len(result['influential'])} influential observations produced a slope of "
                         f"{refit}. The quadratic RESET p-value was {fmt(result['reset_p'])}.")
        for label, prob in report["holm"].items():
            if label.startswith(name+"."):
                lines.append(f"- {label} adjusted p = {prob:.6g}")
        lines.append("")
    sensitivity = report["duplicate_sensitivity"]
    if sensitivity["analyses"]:
        lines.extend(["## Exact repeat sensitivity", "",
                      f"Primary policy {sensitivity['primary']}. Alternative policy {sensitivity['alternative']}.",
                      "", "| Analysis | Primary n | Alternative n | Primary estimate | Alternative estimate |",
                      "|---|---:|---:|---:|---:|"])
        for name, alternate in sensitivity["analyses"].items():
            base = report["analyses"][name]
            key = next((k for k in ("r", "difference", "slope", "risk_difference", "eta2", "mean") if k in base), "")
            lines.append(f"| {name} {key} | {base['n']} | {fmt(alternate.get('n'))} | "
                         f"{fmt(base.get(key))} | {fmt(alternate.get(key))} |")
        lines.append("")
    if report["warnings"]:
        lines.extend(["## Review notes", "", *["- " + w for w in report["warnings"]], ""])
    return "\n".join(lines + [report["intervals"], "", *report["interpretation"]]) + "\n"


def launch(create):
    cli = argparse.ArgumentParser(description="Estimate prespecified effects" if create else "Recompute from raw sources")
    for flag, alias, value in (("-i", "--input", "/input"), ("-w", "--work", "/app/work"),
                                  ("-o", "--output", "/app/output")):
        cli.add_argument(flag, alias, dest=flag[1:], type=Path, default=Path(value), help=value)
    if create:
        cli.add_argument("-a", action="store_true", help="profile raw columns without fitting")
        cli.add_argument("--auto", action="store_true", help="describe numeric columns without selecting tests")
    args = cli.parse_args()
    args.i, args.w, args.o = roots = [p.resolve() for p in (args.i, args.w, args.o)]
    check(len(set(roots)) == 3 and not any(x in y.parents for x in roots for y in roots), "Use disjoint directories")
    args.o.mkdir(parents=True, exist_ok=True)
    case = read(args.i/"case.json")
    public = args.o
    final = public/"result.json"
    result = dict.fromkeys(_contract(case))
    result.update(case_id=case["case_id"], status="partial", all_present=False,
                  uncertainty=["Pending independent recomputation"])
    try:
        allowed = allowed_files(case)
        if allowed is not None:
            check(all(f.relative_to(public).as_posix() in allowed for f in public.rglob("*") if f.is_file()),
                  "Unexpected file in restricted output")
            args.o = args.w/"evidence"
            args.o.mkdir(exist_ok=True)
        if not create:
            previous = read(final)
        store(final, result)
        (args.i/"task.md").read_text(encoding=encoding_for(args.i/"task.md"))
        before = inventory(args.i)
        design = args.w/"design.json"
        if create and args.auto:
            plan = read(design) if design.exists() else auto_plan(args.i)
            check(not plan.get("tests") or plan.get("mode") == "exploratory",
                  "Keep prespecified tests separate from the auto profile")
            plan.update(mode="exploratory")
            store(design, plan)
        else:
            plan = read(design)
        if "analyses" in plan:
            check("tests" not in plan, "Use tests or analyses, not both")
            plan["tests"] = plan.pop("analyses")
        for test in plan.get("tests", []):
            if "name" not in test and "analysis_id" in test:
                test["name"] = test.pop("analysis_id")
        rows, profile = audit(args.i, plan, args.o, verify=not create, work=args.w)
        if create and args.a:
            store(args.o/"columns.json", profile)
            if allowed is not None:
                for name in set(LEDGERS + ("columns.json",)) & allowed:
                    store(public/name, (args.o/name).read_text(encoding="utf-8"))
            check(before == inventory(args.i), "Source changed")
            return 0
        if plan.get("mode") in ("auto", "exploratory"):
            plan["mode"] = "exploratory"
            if not plan.get("tests"):
                plan["tests"] = exploratory_tests(profile)
        else:
            check(plan.get("mode", "prespecified") == "prespecified", "Unknown analysis mode")
        bind = default_binding(case, plan, allowed)
        names = [t["name"] for t in plan["tests"]]
        check((names or plan.get("mode") == "exploratory") and len(names) == len(set(names))
              and all(re.fullmatch(r"[\w-]+", n) for n in names), "Choose distinct analysis names")
        check(all(t["method"] in TYPES for t in plan["tests"]), "Unsupported method")
        frozen = args.o/"declaration.json"
        signed = dict(design=plan, inputs=before, family="Holm", confidence=.95, draws=2000,
                      seed=plan.get("seed", 2481))
        if frozen.exists() and not (create and read(frozen).get("design", {}).get("mode") == "exploratory"):
            check(read(frozen) == signed, "Data or prespecified analysis changed. Start a separate declared run")
        if create:
            store(args.o/"columns.json", profile)
            store(frozen, signed)
            report = infer(rows, profile, plan)
            store(args.o/"findings.json", report)
            store(args.o/"interpretation.md", narrative(report))
        from recheck import review
        verified = review(args, signed)
        evidence = audit_tables(args.o, profile, verified, read)
        original = dataset(args.i, plan["primary_source"], plan.get("table"), plan.get("sql"))
        evidence.update(study_evidence(case["case_id"], before, plan, original, rows, verified,
                                       args.o, read, st))
        evidence["reproduce.py"] = reproduce(plan, before)
        for name, contents in evidence.items():
            if create:
                store(args.o/name, contents)
            check((args.o/name).read_bytes() == contents.encode(), "Changed evidence " + name)
        if allowed is not None:
            for name in evidence_names(plan) & allowed:
                if create:
                    store(public/name, (args.o/name).read_text(encoding="utf-8"))
                check((public/name).read_bytes() == (args.o/name).read_bytes(), "Changed release " + name)
        fields = map_result(case, bind, verified, public)
        check(before == inventory(args.i), "Input bytes changed during analysis")
        limits = [name+" - "+item["limitation"] for name, item in verified["analyses"].items() if "limitation" in item]
        if allowed is not None and not ({"findings.json", "interpretation.md"} & allowed):
            fields.setdefault("analyses", verified["analyses"])
            fields.setdefault("fields", profile["fields"])
            fields.setdefault("holm", verified["holm"])
        if not create and previous.get("status") == "completed":
            check(all(previous.get(key) == value for key, value in fields.items()), "Saved result differs from verified values")
            check(previous.get("warnings") == verified["warnings"], "Saved warnings differ from the audit")
        result.update(fields)
        result.update(status="partial" if limits else "completed", uncertainty=limits, warnings=verified["warnings"])
        store(final, result)
        return 2 if limits else 0
    except Exception as exc:
        result.update(status="partial", uncertainty=[str(exc) or type(exc).__name__])
        store(final, result)
        print(ascii(result["uncertainty"][0]), file=sys.stderr)
        return 2


def run(create):
    code = protect(lambda: launch(create), rewrite=create and "-a" not in sys.argv)
    return 2 if code else 0


if __name__ == "__main__":
    sys.exit(run(True))
