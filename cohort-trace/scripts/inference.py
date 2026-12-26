import sys; sys.dont_write_bytecode = True
"""Prespecified estimates. Each analysis starts from the QC-passing join."""
import itertools
import json
import math
import re
import statistics as st
import warnings
from xml.sax.saxutils import escape, quoteattr

from roster import EMPTY, require

METHODS = {
    "describe": ("describe",),
    "group_compare": ("welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal"),
    "paired_compare": ("paired_t", "wilcoxon"),
    "correlation": ("pearson", "spearman"),
    "ols": ("ols",),
    "categorical": ("fisher", "chi_square"),
}


def interval(center, width):
    return dict(ci95=[float(center-width), float(center+width)], ci_half_width=float(width))


def summary(values, stats):
    n = len(values)
    require(n, "A declared group has no eligible measurements")
    mean = st.fmean(values)
    out = dict(n=n, mean=mean, median=st.median(values), sd=st.stdev(values) if n > 1 else None)
    if n > 1:
        out.update(interval(mean, stats.t.ppf(.975, n-1)*out["sd"]/math.sqrt(n)))
    return out


def test_t(diff, se, df, stats):
    require(se > 0 and df > 0, "No sampling variation for the requested t test")
    t = diff/se
    return dict(statistic=t, df=df, p_value=float(2*stats.t.sf(abs(t), df)),
                **interval(diff, float(stats.t.ppf(.975, df))*se))


def two_groups(a, b, method, stats):
    na, nb = len(a), len(b)
    diff = st.fmean(a)-st.fmean(b)
    if method == "mann_whitney":
        u, p = stats.mannwhitneyu(a, b, alternative="two-sided")
        shifts = sorted(x-y for x in a for y in b)
        shift = st.median(shifts)
        cut = max(0, math.floor(na*nb/2-1.96*math.sqrt(na*nb*(na+nb+1)/12)))
        return dict(statistic=float(u), p_value=float(p), rank_biserial=float(2*u/(na*nb)-1),
                    difference=diff, hodges_lehmann=shift, ci95=[shifts[cut], shifts[-1-cut]],
                    ci_method="Normal rank approximation for the shift")
    require(min(na, nb) >= 2, "Need two independent observations per group")
    va, vb = st.variance(a), st.variance(b)
    if method == "student_t":
        df = na+nb-2
        se = math.sqrt(((na-1)*va+(nb-1)*vb)/df*(1/na+1/nb))
    else:
        x, y = va/na, vb/nb
        require(x+y > 0, "No variation for Welch comparison")
        se = math.sqrt(x+y)
        df = (x+y)**2/(x*x/(na-1)+y*y/(nb-1))
    pooled = math.sqrt(((na-1)*va+(nb-1)*vb)/(na+nb-2))
    return dict(difference=diff, hedges_g=(1-3/(4*(na+nb)-9))*diff/pooled if pooled else None,
                **test_t(diff, se, df, stats))


def compare(groups, method, stats):
    labels, samples = list(groups), list(groups.values())
    k = len(samples)
    require(k >= 2, "Need at least two groups")
    if method in ("welch_t", "student_t", "mann_whitney"):
        require(k == 2, "A two-sample method needs exactly two groups")
        return two_groups(*samples, method, stats)
    if method == "welch_anova":
        require(all(len(x) >= 2 and st.variance(x) > 0 for x in samples),
                "Welch ANOVA needs positive within-group variance")
        weights = [len(x)/st.variance(x) for x in samples]
        total = sum(weights)
        center = sum(w*st.fmean(x) for w, x in zip(weights, samples))/total
        s = sum((1-w/total)**2/(len(x)-1) for w, x in zip(weights, samples))
        df = (k*k-1)/(3*s)
        f = sum(w*(st.fmean(x)-center)**2 for w, x in zip(weights, samples))/(k-1)
        f /= 1 + 2*(k-2)*s/(k*k-1)
        out = dict(statistic=f, df=[k-1, df], p_value=float(stats.f.sf(f, k-1, df)))
    else:
        fn = stats.kruskal if method == "kruskal" else stats.f_oneway
        statistic, p = fn(*samples)
        out = dict(statistic=float(statistic), p_value=float(p))
    combined = list(itertools.chain.from_iterable(samples))
    n = len(combined)
    if method == "kruskal":
        out.update(df=k-1, epsilon_squared=(out["statistic"]-k+1)/(n-k) if n > k else None)
    else:
        center = st.fmean(combined)
        total = sum((x-center)**2 for x in combined)
        out["eta_squared"] = sum(len(x)*(st.fmean(x)-center)**2 for x in samples)/total if total else None
        out.setdefault("df", [k-1, n-k])
    post_method = {"anova": "student_t", "welch_anova": "welch_t", "kruskal": "mann_whitney"}[method]
    contrasts = [dict(levels=[a, b], method=post_method,
                      **two_groups(groups[a], groups[b], post_method, stats))
                 for a, b in itertools.combinations(labels, 2)]
    running = 0.0
    for rank, pair in enumerate(sorted(contrasts, key=lambda c: c["p_value"])):
        running = max(running, min(1.0, (len(contrasts)-rank)*pair["p_value"]))
        pair["p_holm"] = running
    out["post_hoc"] = contrasts
    return out


def regression(data, predictors, stats, np):
    ids = list(data)
    x = np.array([[1.0, *row[:-1]] for row in data.values()], dtype=float)
    y = np.array([row[-1] for row in data.values()], dtype=float)
    names = ["intercept", *predictors]

    def fit(x, y, labels):
        n, p = x.shape
        require(n > p and np.linalg.matrix_rank(x) == p, "Insufficient residual degrees of freedom or rank")
        inv = np.linalg.pinv(x)
        beta = inv @ y
        fitted = x @ beta
        error = y-fitted
        h = np.sum(x*inv.T, axis=1)
        require(np.all(h < 1-1e-12) and not np.allclose(error, 0, rtol=0, atol=1e-13),
                "HC3 requires residual variation and leverage below one")
        adjusted = error/(1-h)
        se = np.linalg.norm(inv*adjusted, axis=1)
        terms = {name: dict(estimate=float(b), se=float(s),
                            **test_t(float(b), float(s), n-p, stats)) for name, b, s in zip(labels, beta, se)}
        cook = adjusted**2*h/(p*float(error@error)/(n-p))
        return terms, fitted, cook

    terms, fitted, cook = fit(x, y, names)
    error = y-fitted
    n, p = x.shape
    rss = float(error @ error)
    r2 = 1-rss/float(((y-y.mean())**2).sum())
    conventional = np.linalg.norm(np.linalg.pinv(x), axis=1)*math.sqrt(rss/(n-p))
    for name, standard in zip(names, conventional):
        terms[name].update(ols_se=float(standard), hc3_se=terms[name]["se"],
                           ols_ci95=interval(terms[name]["estimate"], standard*stats.t.ppf(.975, n-p))["ci95"])
    squared = error**2
    denominator = float(((squared-squared.mean())**2).sum())
    bp = None
    if denominator:
        residual = squared-x @ (np.linalg.pinv(x) @ squared)
        lm = max(0., n*(1-float(residual@residual)/denominator))
        bp = dict(statistic=lm, df=p-1, p_value=float(stats.chi2.sf(lm,p-1)))
    limit = 4/len(ids)
    keep = cook <= limit
    out = dict(coefficients=terms, covariance="HC3", cook_threshold=limit,
               cooks_d=dict(zip(ids, cook.tolist())), flagged=[k for k, flag in zip(ids, keep) if not flag])
    out.update(r_squared=r2, adjusted_r_squared=1-(1-r2)*(n-1)/(n-p),
               assumptions=dict(shapiro_residual=shapiro(error, stats), breusch_pagan=bp,
                                cooks_d=out["cooks_d"], cook_threshold=limit))
    notes = []
    kept = [k for k, flag in zip(ids, keep) if flag]
    try:
        refit = fit(x[keep], y[keep], names)[0] if len(kept) != len(ids) else terms
        out["refit"] = dict(n=len(kept), member_keys=kept, coefficients=refit)
    except ValueError as exc:
        out["refit"] = None
        notes.append("Influence refit unavailable. " + str(exc))
    try:
        extra = np.column_stack((x, (fitted-fitted.mean())**2))
        reset = fit(extra, y, names+["fitted_squared"])[0]["fitted_squared"]
        out["reset_2"] = dict(statistic=reset["statistic"]**2, df=[1, reset["df"]], p_value=reset["p_value"])
    except ValueError as exc:
        out["reset_2"] = None
        notes.append("RESET-2 unavailable. " + str(exc))
    out["assumptions"]["reset_2"] = out["reset_2"]
    return out, notes


def shapiro(samples, stats):
    if len(samples) < 3 or len(samples) > 5000 or min(samples) == max(samples):
        return None
    stat, p = stats.shapiro(samples)
    return dict(statistic=float(stat), p_value=float(p))


def homogeneity(groups, stats):
    test = {}
    if len(groups) > 1 and min(map(len, groups.values())) > 1:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            f, p = stats.levene(*groups.values(), center="median")
        if math.isfinite(f) and math.isfinite(p):
            test = dict(statistic=float(f), p_value=float(p))
    return {"shapiro": {k: shapiro(v, stats) for k, v in groups.items()}, "brown_forsythe": test or None}


def adjust(results):
    running = 0.
    for rank, result in enumerate(sorted(results, key=lambda item: item["p_value"])):
        running = max(running, min(1., (len(results)-rank)*result["p_value"]))
        result["p_holm"] = running


def contingency(groups, event, method, stats):
    states = sorted(set().union(*(set(g) for g in groups.values())))
    require(len(groups) >= 2 and len(states) >= 2, "Need two or more levels on both axes")
    if event is not None:
        require(event in states, "Specified event was not observed")
        states = [event]+[s for s in states if s != event]
    small = len(groups) == len(states) == 2
    require(small or method != "fisher", "Fisher requires a 2 by 2 table")
    table = [[g.count(state) for state in states] for g in groups.values()]
    chi, p, df, exp = stats.chi2_contingency(table, correction=False)
    sparse = bool((exp < 5).any())
    actual = "fisher" if small and (sparse or method == "fisher") else "chi_square"
    n = sum(map(sum, table))
    out = dict(method=actual, requested_method=method, categories=states, table=table, sparse=sparse,
               cramers_v=math.sqrt(float(chi)/(n*min(len(groups)-1, len(states)-1))),
               expected_counts=exp.tolist(), assumptions={"expected_counts": exp.tolist(), "below_five": sparse})
    notes = []
    if actual == "fisher":
        p = stats.fisher_exact(table, alternative="two-sided")[1]
        if sparse and method != "fisher":
            notes.append("Expected cell count below five. Used the two-sided Fisher exact test.")
    else:
        out.update(statistic=float(chi), df=int(df))
        if sparse:
            notes.append("Sparse expected cells. Interpret the asymptotic chi-square test with caution.")
    out["p_value"] = float(p)
    if small:
        (a, b), (c, d) = table
        if not b*c:
            notes.append("Unbounded odds ratio. The observed risk difference remains defined.")
        rd = a/(a+b)-c/(c+d)
        z = float(stats.norm.ppf(.975))
        def wilson(hits, total):
            prop = hits/total
            center = (prop+z*z/(2*total))/(1+z*z/total)
            radius = z*math.sqrt(prop*(1-prop)/total+z*z/(4*total**2))/(1+z*z/total)
            return prop, center-radius, center+radius
        pa, la, ua = wilson(a, a+b)
        pc, lc, uc = wilson(c, c+d)
        out.update(event=states[0], odds_ratio=a*d/(b*c) if b*c else None, risk_difference=rd,
                   risk_difference_ci95=[rd-math.hypot(pa-la, uc-pc), rd+math.hypot(ua-pa, pc-lc)])
        if hasattr(stats.contingency, "odds_ratio"):
            conditional = stats.contingency.odds_ratio(table, kind="conditional")
            ci = conditional.confidence_interval()
            out["odds_ratio_ci95"] = [float(v) if math.isfinite(v) else None for v in ci]
            out["conditional_odds_ratio"] = float(conditional.statistic) if math.isfinite(conditional.statistic) else None
    return out, notes


def numeric(value, missing):
    if value.strip().casefold() in missing:
        return None
    try:
        value = float(value)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def paired(rows, spec, missing, drop, stats):
    subject = spec.get("subject", spec.get("subject_key"))
    require(subject, "Declare the pairing subject column")
    wide = "before" in spec or "after" in spec or ("x" in spec and "y" in spec)
    if wide:
        labels = [spec.get("before", spec.get("x")), spec.get("after", spec.get("y"))]
    else:
        labels = spec["levels"]
    require(isinstance(labels, list) and len(labels) == 2 and labels[0] != labels[1],
            "Declare two ordered pair conditions")
    records, margins = {}, {label: [] for label in labels}
    for key, row in rows.items():
        name = row[subject]
        if name.strip().casefold() in missing or name != name.strip():
            drop(key, "missing_subject", subject)
            continue
        if wide:
            entries = [(label, row[label]) for label in labels]
        else:
            group = row[spec.get("condition", spec.get("group"))]
            if group not in labels:
                drop(key, "outside_group", group)
                continue
            entries = [(group, row[spec["outcome"]])]
        person = records.setdefault(name, {})
        for label, raw in entries:
            require(label not in person, "Duplicate subject and condition " + name)
            value = numeric(raw, missing)
            person[label] = key, value
            if value is not None:
                margins[label].append(value)
    complete, points = {}, []
    for name, person in sorted(records.items()):
        keys = list(dict.fromkeys(k for k, _ in person.values()))
        if len(person) < 2 or any(v is None for _, v in person.values()):
            for key in keys:
                drop(key, "incomplete_pair", name)
            continue
        diff = person[labels[0]][1]-person[labels[1]][1]
        complete[name] = diff
        points.append((name, len(points)+1, diff, keys))
    require(len(complete) >= 2, "Need two complete pairs")
    differences = list(complete.values())
    mean = st.fmean(differences)
    if spec["method"] == "paired_t":
        test = test_t(mean, st.stdev(differences)/math.sqrt(len(complete)), len(complete)-1, stats)
    else:
        if all(v == 0 for v in differences):
            test = dict(statistic=0.0, p_value=1.0)
        else:
            stat, p = stats.wilcoxon(differences, alternative="two-sided")
            test = dict(statistic=float(stat), p_value=float(p))
    test["assumptions"] = {"shapiro_differences": shapiro(differences, stats)}
    if spec["method"] == "paired_t":
        test["cohens_dz"] = mean/st.stdev(differences)
    else:
        nonzero = [v for v in differences if v]
        ranks = stats.rankdata([abs(v) for v in nonzero])
        test["matched_rank_biserial"] = (float(sum(r if v > 0 else -r for r, v in zip(ranks, nonzero))/sum(ranks))
                                         if nonzero else 0.)
    return dict(levels=labels, marginal={k: summary(v, stats) for k, v in margins.items()},
                difference=mean, complete_pair_difference=mean, differences=complete,
                difference_summary=summary(differences, stats), **test), points


def analyze(rows, base, plan, spec, stats, np):
    aid = spec.get("analysis_id", spec.get("id"))
    require(isinstance(aid, str) and re.fullmatch(r"[A-Za-z0-9_-]+", aid), "Use a simple analysis_id")
    kind = spec.get("type", spec.get("kind", spec.get("method")))
    method = spec.get("method", kind)
    if kind not in METHODS:
        kind = next((k for k, methods in METHODS.items() if kind in methods), None)
    require(kind in METHODS and method in METHODS[kind], "Choose a prespecified analysis and method")
    drops = [dict(d, stage=aid) for d in base]
    missing = EMPTY | {s.strip().casefold() for s in plan.get("missing", [])+spec.get("missing", [])}
    notes = []

    def drop(key, reason, field):
        drops.append(dict(id=key, reason=reason, detail=field, stage=aid))

    if kind == "paired_compare":
        result, points = paired(rows, dict(spec, method=method), missing, drop, stats)
        axes = ["Complete pair", "Difference, first minus second"]
    else:
        outcome = spec.get("outcome", spec.get("y", spec.get("column", plan.get("outcome"))))
        group = spec.get("group", plan.get("group")) if kind in ("group_compare", "categorical") else spec.get("group")
        levels = spec.get("levels", plan.get("levels") if group and group == plan.get("group") else None)
        if levels is not None:
            require(group and isinstance(levels, list) and len(set(levels)) == len(levels) and levels,
                    "Specify unique levels for the selected group")
        if kind in ("group_compare", "categorical"):
            require(group and group != outcome, "Specify the grouping column")
        if kind in ("correlation", "ols"):
            x = spec.get("predictors", spec.get("x"))
            predictors = [x] if isinstance(x, str) else x
            require(isinstance(predictors, list) and predictors and len(set(predictors)) == len(predictors)
                    and outcome not in predictors and (kind == "ols" or len(predictors) == 1),
                    "Choose distinct predictors and outcome")
        else:
            predictors = []
        fields = [*predictors, outcome]
        data, labels = {}, {}
        for key, row in rows.items():
            label = row[group] if group else "All"
            if label.strip().casefold() in missing or (levels and label not in levels):
                drop(key, "outside_group", group)
                continue
            values = []
            for field in fields:
                raw = row[field]
                value = (raw if raw.strip().casefold() not in missing else None) if kind == "categorical" else (
                    numeric(raw, missing))
                if value is None:
                    drop(key, "missing_or_invalid", field)
                    break
                values.append(value)
            else:
                data[key], labels[key] = values, label
        require(data, "No eligible observations in " + aid)
        if predictors:
            points = [(k, vals[0], vals[-1], [k]) for k, vals in data.items()]
            axes = [predictors[0], outcome]
            if kind == "correlation":
                require(len(data) >= 3, "Correlation requires three complete observations")
                x, y = zip(*data.values())
                require(len(set(x)) > 1 and len(set(y)) > 1, "Correlation requires nonconstant variables")
                r, p = (stats.pearsonr if method == "pearson" else stats.spearmanr)(x, y)
                r = float(r)
                result = dict(r=r, p_value=float(p), assumptions=dict(shapiro_x=shapiro(x, stats), shapiro_y=shapiro(y, stats)))
                if len(data) > 3:
                    if abs(r) < 1:
                        z, radius = math.atanh(r), stats.norm.ppf(.975)/math.sqrt(len(data)-3)
                        ci = [math.tanh(z-radius), math.tanh(z+radius)]
                    else:
                        ci = [r, r]
                    result.update(ci95=ci, ci_half_width=(ci[1]-ci[0])/2, ci_method="Fisher z approximation")
            else:
                result, notes = regression(data, predictors, stats, np)
            roles = plan.get("column_roles", {})
            only_table = len(plan.get("tables", []))+len(plan.get("sql_queries", [])) == 1
            for j, field in enumerate(fields):
                declared = field in roles or (only_table and any(
                    col.split(".", 1)[-1] == field.split(".", 1)[-1] for col in roles))
                values = {float(row[j]) for row in data.values()}
                if not declared and 2 <= len(values) <= 6 and all(v.is_integer() for v in values):
                    notes.append(f"{field} has {len(values)} integer levels and no declared role. "
                                 "Check for treatment codes before interpreting numeric spacing.")
        else:
            levels = levels or sorted(set(labels.values()))
            groups = {g: [v[0] for k, v in data.items() if labels[k] == g] for g in levels}
            require(all(groups.values()), "A declared group has no eligible data in " + aid)
            if kind == "categorical":
                event = str(spec["event"]) if "event" in spec else None
                result, notes = contingency(groups, event, method, stats)
                event = result.get("event")
                result["group_sizes"] = {label: len(group) for label, group in groups.items()}
            else:
                result = compare(groups, method, stats) if kind == "group_compare" else {}
                result["assumptions"] = homogeneity(groups, stats)
                result["groups"] = {k: summary(v, stats) for k, v in groups.items()}
            result["levels"] = levels
            def y_value(value):
                if kind != "categorical":
                    return value
                return int(value == event) if event is not None else result["categories"].index(value)+1
            points = [(k, levels.index(labels[k])+1, y_value(v[0]), [k]) for k, v in data.items()]
            axes = [group or "All", outcome + (" = " + event if kind == "categorical" and event else "")]
    y_field = spec.get("outcome", spec.get("y", spec.get("column", plan.get("outcome"))))
    unit = spec.get("unit", plan.get("unit") if y_field == plan.get("outcome") else None)
    if unit and kind != "categorical":
        axes[1] += " ("+unit+")"
    keys = [k for k, _, _, _ in points]
    source_keys = [key for _, _, _, keys_in_point in points for key in keys_in_point]
    require(len(source_keys) == len(set(source_keys)) and set(source_keys).isdisjoint(d["id"] for d in drops)
            and len(source_keys)+len(drops) == len(rows)+len(base), "Member accounting failed")
    result.setdefault("method", method)
    result.update(analysis_id=aid, type=kind, n=len(keys), member_keys=keys, source_keys=source_keys,
                  excluded_rows=len(drops), axes=axes, warnings=notes)
    return result, drops, points


def auto_method(rows, plan, spec, stats):
    kind = spec.get("type", spec.get("kind", "group_compare"))
    method = None
    if kind == "categorical":
        return "chi_square", None, "Use exact inference for sparse binary tables."
    if kind == "paired_compare":
        return "paired_t", "wilcoxon", "Compare mean paired change and check signed ranks."
    if kind == "correlation":
        return "pearson", "spearman", "Compare linear association with rank association."
    require(kind == "group_compare", "Choose an explicit method for this analysis type")
    field = spec.get("outcome", spec.get("y", plan.get("outcome")))
    group = spec.get("group", plan.get("group"))
    levels = spec.get("levels", plan.get("levels") if group == plan.get("group") else None)
    absent = EMPTY | {s.casefold() for s in plan.get("missing", [])+spec.get("missing", [])}
    groups = {}
    for row in rows.values():
        key = row[group]
        y = numeric(row[field], absent)
        if y is not None and key.casefold() not in absent and (not levels or key in levels):
            groups.setdefault(key, []).append(y)
    require(len(groups) >= 2, "Need two observed groups")
    checks = homogeneity(groups, stats)
    nonnormal = any(x and x["p_value"] < .05 for x in checks["shapiro"].values())
    rank = "mann_whitney" if len(groups) == 2 else "kruskal"
    standard = "welch_t" if len(groups) == 2 else "welch_anova"
    if nonnormal or any(len(x) < 2 or min(x) == max(x) for x in groups.values()):
        return rank, standard, "A small, constant or nonnormal group favors a rank comparison."
    return standard, rank, "Welch allows unequal variances. Rank sensitivity uses the same records."


def normalized(spec):
    item = dict(spec)
    kind = item.get("type", item.get("kind"))
    if kind is None:
        method = item.get("method")
        kind = next((k for k, choices in METHODS.items() if method in choices), "group_compare")
    item["type"] = {"group_comparison": "group_compare", "paired": "paired_compare",
                    "paired_comparison": "paired_compare", "regression": "ols"}.get(kind, kind)
    if "variable" in item:
        item.setdefault("outcome", item["variable"])
    if item["type"] == "categorical":
        if "x" in item:
            item.setdefault("group", item["x"])
        if "row" in item:
            item.setdefault("group", item["row"])
    if "group_by" in item:
        item.setdefault("group", item["group_by"])
    return item


def run(plan, population):
    analyses, excluded, plots, notes = {}, {}, {}, []
    declarations = plan.get("analyses", [])
    require(isinstance(declarations, list), "Use an array of prespecified analyses")
    if not declarations:
        return analyses, excluded, plots, notes
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("Install NumPy and SciPy for prespecified analyses") from exc
    exploratory = plan.get("analysis_mode") == "exploratory"
    for original in declarations:
        spec = normalized(original)
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            try:
                auto = spec.get("method") == "auto"
                if auto:
                    method, other, why = auto_method(population[0], plan, spec, stats)
                    spec.update(method=method)
                answer, drops, points = analyze(*population, plan, spec, stats, np)
                if auto:
                    answer.update(requested_method="auto", selection_reason=why,
                                  primary={k: answer[k] for k in ("method", "p_value", "statistic", "r") if k in answer})
                    if other:
                        try:
                            alternate, _, _ = analyze(*population, plan, dict(spec, method=other), stats, np)
                            require(answer["member_keys"] == alternate["member_keys"], "Sensitivity population differs")
                            answer["sensitivity"] = {k: alternate[k] for k in ("method", "p_value", "statistic", "r")
                                                     if k in alternate}
                        except (ArithmeticError, ValueError) as exc:
                            answer["warnings"].append("Sensitivity unavailable. " + str(exc))
                json.dumps(answer, allow_nan=False)
            except (ArithmeticError, ValueError) as exc:
                if not exploratory:
                    raise
                notes.append(spec["analysis_id"]+" unavailable. "+str(exc))
                continue
        aid = answer["analysis_id"]
        require(aid not in analyses, "Repeated analysis_id")
        answer["warnings"].extend(str(w.message) for w in captured)
        notes.extend(aid + " - " + note for note in answer["warnings"])
        analyses[aid] = answer
        excluded[aid] = drops
        plots[aid] = points
    families = {}
    for aid, result in analyses.items():
        if "p_value" in result and (exploratory or result["type"] == "correlation"):
            families.setdefault("screen" if exploratory else "correlations", []).append(result)
    for family in families.values():
        adjust(family)
    return analyses, excluded, plots, notes


def plot(result, points):
    """Every point carries both its statistical unit and its contributing source keys."""
    aid = result["analysis_id"]
    require([p[0] for p in points] == result["member_keys"], "Plot members do not match analysis")
    x, y = [[p[j] for p in points] for j in (1, 2)]
    left, right, top, bottom = 110, 690, 72, 370

    def scale(values, lo, hi):
        a, b = min(values), max(values)
        return lambda value: (lo+hi)/2 if a == b else lo+(hi-lo)*(value-a)/(b-a)

    sx, sy = scale(x, left, right), scale(y, bottom, top)
    xlabel, ylabel = (escape(s) for s in result["axes"])
    body = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 475" data-analysis-id="{aid}" '
            'font-family="sans-serif" font-size="14" fill="#163853">',
            '<rect width="800" height="475" fill="white"/>',
            f'<text x="44" y="28" font-size="19">{aid} / {result["method"]} / n = {len(points)}</text>',
            f'<text x="94" y="52">{ylabel}</text>',
            f'<text x="400" y="445" text-anchor="middle">{xlabel}</text>',
            '<path d="M92 62 V384 H710" fill="none" stroke="#163853"/>']
    for value in sorted({min(y), max(y), (min(y)+max(y))/2}):
        body.append(f'<text x="88" y="{sy(value)+4:.4f}" text-anchor="end">{value:.5g}</text>')
    categorical = result["type"] in ("group_compare", "describe", "categorical")
    ticks = list(enumerate(result["levels"], 1)) if categorical else [
        (v, f"{v:.5g}") for v in sorted({min(x), max(x), (min(x)+max(x))/2})]
    for v, label in ticks:
        body.append(f'<text x="{sx(v):.4f}" y="406" text-anchor="middle">{escape(str(label))}</text>')
    for i, (key, a, b, rows) in enumerate(points):
        members = quoteattr(json.dumps(rows, ensure_ascii=False, allow_nan=False))
        offset = ((i*7) % 17 - 8) if categorical else 0
        body.append(f'<circle data-member={quoteattr(key)} data-source-keys={members} '
                    f'cx="{sx(a)+offset:.4f}" cy="{sy(b):.4f}" r="4" fill="#146F97" opacity=".65">'
                    f'<title>{escape(key)} | {a:.6g}, {b:.6g}</title></circle>')
    return "\n".join(body+["</svg>", ""])
