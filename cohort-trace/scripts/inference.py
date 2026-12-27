import sys; sys.dont_write_bytecode = True
"""Prespecified estimates. Each analysis starts from the QC-passing join."""
import itertools
import json
import math
import re
import statistics as st
import warnings
from collections import Counter
from functools import lru_cache

import roster
from roster import require

METHODS = {
    "describe": ("describe",),
    "group_compare": ("welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal"),
    "paired_compare": ("paired_t", "wilcoxon"),
    "correlation": ("pearson", "spearman"),
    "ols": ("ols",),
    "categorical": ("fisher", "chi_square"),
}


class NotEstimable(ValueError):
    """A valid design has too few observations or too little variation."""


def estimable(ok, reason):
    if not ok:
        raise NotEstimable(reason)


@lru_cache(maxsize=64)
def rank_null(a, b):
    """DP over assigned indices, counting tie permutations with their multiplicity."""
    n = len(a)
    states = [Counter() for _ in range(1 << n)]
    states[0][0] = 1
    for mask in range((1 << n)-1):
        x = a[bin(mask).count("1")]
        for j, y in enumerate(b):
            bit = 1 << j
            if not mask & bit:
                dest = states[mask | bit]
                for score, count in states[mask].items():
                    dest[score+x*y] += count
    return states[-1]


def rank_test(x, y, stats):
    # Twice the centered midrank is integral, so exact tail ties need no epsilon.
    n = len(x)
    a, b = [[int(2*v)-n-1 for v in stats.rankdata(values)] for values in (x, y)]
    dot = sum(u*v for u, v in zip(a, b))
    r = dot / math.sqrt(sum(u*u for u in a)*sum(v*v for v in b))
    if n <= 9:
        null = rank_null(tuple(sorted(a)), tuple(sorted(b)))
        extreme = sum(count for score, count in null.items() if abs(score) >= abs(dot))
        return r, extreme/math.factorial(n), "exact_permutation"
    p = 0. if abs(r) >= 1 else float(2*stats.t.sf(abs(r)*math.sqrt((n-2)/(1-r*r)), n-2))
    return r, p, "asymptotic_t"


def interval(center, width):
    return dict(ci95=[float(center-width), float(center+width)], ci_half_width=float(width))


def summary(values, stats):
    n = len(values)
    estimable(n, "A declared group has no eligible measurements")
    mean = st.fmean(values)
    out = dict(n=n, mean=mean, median=st.median(values), sd=st.stdev(values) if n > 1 else None)
    if n > 1:
        out.update(interval(mean, stats.t.ppf(.975, n-1)*out["sd"]/math.sqrt(n)))
    return out


def test_t(diff, se, df, stats):
    estimable(se > 0 and df > 0, "No sampling variation for the requested t test")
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
    estimable(min(na, nb) >= 2, "Need two independent observations per group")
    va, vb = st.variance(a), st.variance(b)
    if method == "student_t":
        df = na+nb-2
        se = math.sqrt(((na-1)*va+(nb-1)*vb)/df*(1/na+1/nb))
    else:
        x, y = va/na, vb/nb
        estimable(x+y > 0, "No variation for Welch comparison")
        se = math.sqrt(x+y)
        df = (x+y)**2/(x*x/(na-1)+y*y/(nb-1))
    pooled = math.sqrt(((na-1)*va+(nb-1)*vb)/(na+nb-2))
    return dict(difference=diff, hedges_g=(1-3/(4*(na+nb)-9))*diff/pooled if pooled else None,
                **test_t(diff, se, df, stats))


def compare(groups, method, stats):
    labels, samples = list(groups), list(groups.values())
    k = len(samples)
    estimable(k >= 2, "Need at least two groups")
    if method in ("welch_t", "student_t", "mann_whitney"):
        require(k == 2, "A two-sample method needs exactly two groups")
        return two_groups(*samples, method, stats)
    if method == "welch_anova":
        estimable(all(len(x) >= 2 and st.variance(x) > 0 for x in samples),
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
        estimable(len(set(itertools.chain.from_iterable(samples))) > 1,
                  "No variation for the omnibus comparison")
        fn = stats.kruskal if method == "kruskal" else stats.f_oneway
        statistic, p = fn(*samples)
        estimable(math.isfinite(statistic) and math.isfinite(p), "Undefined omnibus statistic")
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
        estimable(n > p and np.linalg.matrix_rank(x) == p, "Insufficient residual degrees of freedom or rank")
        inv = np.linalg.pinv(x)
        beta = inv @ y
        fitted = x @ beta
        error = y-fitted
        h = np.sum(x*inv.T, axis=1)
        estimable(np.all(h < 1-1e-12) and not np.allclose(error, 0, rtol=0, atol=1e-13),
                "HC3 requires residual variation and leverage below one")
        adjusted = error/(1-h)
        se = np.linalg.norm(inv*adjusted, axis=1)
        terms = {name: dict(estimate=float(b), se=float(s),
                            **test_t(float(b), float(s), n-p, stats)) for name, b, s in zip(labels, beta, se)}
        cook = adjusted**2*h/(p*float(error@error)/(n-p))
        return terms, fitted, cook

    estimable(float(np.ptp(y)) > 0, "OLS requires a nonconstant response")
    terms, fitted, cook = fit(x, y, names)
    error = y-fitted
    n, p = x.shape
    rss = float(error @ error)
    tss = float(((y-y.mean())**2).sum())
    r2 = 1-rss/tss
    f = max(0., tss-rss)*(n-p)/((p-1)*rss)
    model_p = float(stats.f.sf(f, p-1, n-p))
    # With an intercept, SST_j times the jth diagonal of (X'X)^-1 is VIF_j.
    centered = x[:, 1:]-x[:, 1:].mean(axis=0)
    inflation = (centered**2).sum(axis=0)*(np.linalg.pinv(x)[1:]**2).sum(axis=1)
    vif = {name: max(1., float(v)) if p > 2 else 1. for name, v in zip(predictors, inflation)}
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
    out.update(fitted_values=dict(zip(ids, fitted.tolist())), rmse=math.sqrt(rss/n),
               mae=float(np.mean(np.abs(error))), f_statistic=f, f_p_value=model_p, model_p_value=model_p,
               model_df=[p-1, n-p], vif=vif, p_value=terms[predictors[0]]["p_value"],
               statistic=terms[predictors[0]]["statistic"], primary_predictor=predictors[0],
               r_squared=r2, adjusted_r_squared=1-(1-r2)*(n-1)/(n-p),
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
    out["assumptions"].update(reset_2=out["reset_2"], vif=vif)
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
    bound = 1.
    for rank, result in enumerate(sorted(results, key=lambda item: -item["p_value"])):
        bound = min(bound, len(results)*result["p_value"]/(len(results)-rank))
        result["p_bh"] = bound


def contingency(groups, event, method, stats):
    states = sorted(set().union(*(set(g) for g in groups.values())))
    require(method != "fisher" or (len(groups) <= 2 and len(states) <= 2),
            "Fisher requires a 2 by 2 table")
    estimable(len(groups) >= 2 and len(states) >= 2, "Need two or more levels on both axes")
    if event is not None:
        require(event in states, "Specified event was not observed")
        states = [event]+[s for s in states if s != event]
    small = len(groups) == len(states) == 2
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
    if roster.is_missing(value, missing):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def paired(rows, spec, missing, drop, stats, trace):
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
        if roster.is_missing(name, missing) or name != name.strip():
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
    trace["member_keys"] = list(complete)
    trace["source_keys"] = [key for _, _, _, keys in points for key in keys]
    estimable(len(complete) >= 2, "Need two complete pairs")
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
    values = {name: [records[name][label][1] for label in labels] for name in complete}
    return dict(levels=labels, paired_values=values, marginal={k: summary(v, stats) for k, v in margins.items()},
                difference=mean, complete_pair_difference=mean, differences=complete,
                difference_summary=summary(differences, stats), **test), points


def _estimate(rows, base, plan, spec, stats, np, trace, drops):
    aid, kind, method = spec["analysis_id"], spec["type"], spec["method"]
    missing = codes(plan, spec)
    notes = []

    def drop(key, reason, field):
        drops.append(dict(id=key, reason=reason, detail=field, stage=aid))

    if kind == "paired_compare":
        result, points = paired(rows, spec, missing, drop, stats, trace)
        axes = ["Complete pair", "Difference, first minus second"]
    else:
        outcome = spec.get("outcome", spec.get("y", spec.get("column", plan.get("outcome"))))
        group = spec.get("group", plan.get("group")) if kind in ("group_compare", "categorical") else spec.get("group")
        levels = spec.get("levels", plan.get("levels") if group and group == plan.get("group") else None)
        if levels is not None:
            require(group and isinstance(levels, list) and all(isinstance(v, str) and v.strip() for v in levels)
                    and len(set(levels)) == len(levels) and levels,
                    "Specify unique levels for the selected group")
        predictors = trace["source_columns"][:-1] if kind in ("correlation", "ols") else []
        fields = [*predictors, outcome]
        data, labels = {}, {}
        for key, row in rows.items():
            label = row[group] if group else "All"
            if (group and roster.is_missing(label, missing)) or (levels and label not in levels):
                drop(key, "outside_group", group)
                continue
            values = []
            for field in fields:
                raw = row[field]
                value = (raw if not roster.is_missing(raw, missing) else None) if kind == "categorical" else (
                    numeric(raw, missing))
                if value is None:
                    drop(key, "missing_or_invalid", field)
                    break
                values.append(value)
            else:
                data[key], labels[key] = values, label
        trace.update(member_keys=list(data), source_keys=list(data))
        estimable(data, "No eligible observations in " + aid)
        if predictors:
            points = [(k, vals[0], vals[-1], [k]) for k, vals in data.items()]
            axes = [predictors[0], outcome]
            if kind == "correlation":
                estimable(len(data) >= 3, "Correlation requires three complete observations")
                x, y = zip(*data.values())
                estimable(len(set(x)) > 1 and len(set(y)) > 1, "Correlation requires nonconstant variables")
                if method == "spearman":
                    r, p, p_method = rank_test(x, y, stats)
                else:
                    r, p = stats.pearsonr(x, y)
                    r, p_method = float(r), "pearson_beta"
                result = dict(r=r, p_value=float(p), p_method=p_method,
                              assumptions=dict(shapiro_x=shapiro(x, stats), shapiro_y=shapiro(y, stats)))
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
            if method == "fisher":
                require(len(groups) <= 2, "Fisher requires a 2 by 2 table")
            if method in ("welch_t", "student_t", "mann_whitney"):
                require(len(groups) <= 2, "A two-sample method needs exactly two groups")
            estimable(all(groups.values()), "A declared group has no eligible data in " + aid)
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
    absent = codes(plan, spec)
    groups = {}
    for row in rows.values():
        key = row[group]
        y = numeric(row[field], absent)
        if y is not None and not roster.is_missing(key, absent) and (not levels or key in levels):
            groups.setdefault(key, []).append(y)
    if len(groups) < 2 or (levels and len(groups) != len(levels)):
        return ("welch_anova" if levels and len(levels) > 2 else "welch_t"), None, "Too few observed groups to compare."
    checks = homogeneity(groups, stats)
    nonnormal = any(x and x["p_value"] < .05 for x in checks["shapiro"].values())
    rank = "mann_whitney" if len(groups) == 2 else "kruskal"
    standard = "welch_t" if len(groups) == 2 else "welch_anova"
    if nonnormal or any(len(x) < 2 or min(x) == max(x) for x in groups.values()):
        return rank, standard, "A small, constant or nonnormal group favors a rank comparison."
    return standard, rank, "Welch allows unequal variances. Rank sensitivity uses the same records."


def normalized(spec):
    """Canonicalize the declaration before choosing fields, a method or a denominator."""
    require(isinstance(spec, dict), "Each analysis must be an object")
    item = dict(spec)
    item.setdefault("analysis_id", item.get("id"))
    aliases = {
        "group_comparison": "group_compare", "comparison": "group_compare", "paired": "paired_compare",
        "paired_comparison": "paired_compare", "regression": "ols", "linear_regression": "ols",
        "correlate": "correlation", "corr": "correlation", "descriptive": "describe",
        "descriptives": "describe", "summary": "describe", "welch": "welch_t", "welch_t_test": "welch_t",
        "welch_ttest": "welch_t", "student": "student_t", "t_test": "student_t",
        "ttest": "student_t", "student_t_test": "student_t", "mannwhitney": "mann_whitney",
        "mann_whitney_u": "mann_whitney", "kruskal_wallis": "kruskal", "one_way_anova": "anova",
        "paired_t_test": "paired_t", "spearmanr": "spearman", "pearsonr": "pearson",
        "spearman_rho": "spearman", "pearson_r": "pearson", "fisher_exact": "fisher",
        "chi2": "chi_square", "chi_squared": "chi_square", "chisquare": "chi_square",
    }

    def canonical(value):
        require(isinstance(value, str), "Use a named analysis type and method")
        name = re.sub(r"[\s-]+", "_", value.strip().casefold())
        return aliases.get(name, name)

    classes = {method: kind for kind, choices in METHODS.items() for method in choices}
    method = canonical(item["method"]) if "method" in item else None
    kind = canonical(item.get("type", item.get("kind", method or "group_compare")))
    if kind in classes:
        require(method is None or method == kind, "Conflicting analysis type and method")
        method, kind = kind, classes[kind]
    elif kind == "auto":
        kind, method = "group_compare", "auto"
    if method == kind and kind not in classes:
        method = "auto"
    method = method or "auto"
    require(kind in METHODS and (method in METHODS[kind] or
            (method == "auto" and kind not in ("describe", "ols"))), "Choose a prespecified analysis and method")
    item.update(type=kind, method=method)
    for alias, field in (("x_col", "x"), ("y_col", "y"), ("group_col", "group"), ("by", "group"),
                         ("group_by", "group"), ("value", "outcome"), ("metric", "outcome"),
                         ("variable", "outcome"), ("column", "outcome"), ("subject_key", "subject")):
        if alias in item:
            item.setdefault(field, item[alias])
    if kind == "categorical":
        item.setdefault("group", item.get("row", item.get("x")))
        if item["group"] is None:
            del item["group"]
    return item


def codes(plan, spec):
    return roster.missing_codes(plan) | roster.missing_codes(spec)


def where_rules(where):
    if where is None:
        return []
    if isinstance(where, dict) and "column" not in where:
        return [dict(column=k, **v) if isinstance(v, dict) else
                dict(column=k, op="in" if isinstance(v, list) else "==", value=v)
                for k, v in where.items()]
    entries = [where] if isinstance(where, dict) else where
    require(isinstance(entries, list) and all(isinstance(r, dict) and "column" in r for r in entries),
            "Use a where rule, list of rules or equality mapping")
    return [dict({"op": "=="}, **rule) for rule in entries]


def design(spec, plan):
    """Resolve model fields before row selection so a bad declaration cannot be isolated as sparse data."""
    kind = spec["type"]
    if kind == "paired_compare":
        require(spec.get("subject"), "Declare the pairing subject column")
        if "before" in spec or "after" in spec or ("x" in spec and "y" in spec):
            pair = [spec.get("before", spec.get("x")), spec.get("after", spec.get("y"))]
            require(all(pair) and pair[0] != pair[1], "Declare two ordered pair conditions")
            return [spec["subject"], *pair]
        spec.setdefault("condition", spec.get("group", plan.get("group")))
        spec.setdefault("outcome", spec.get("y", plan.get("outcome")))
        spec.setdefault("levels", plan.get("levels"))
        return [spec["subject"], spec["condition"], spec["outcome"]]
    outcome = spec.get("outcome", spec.get("y", plan.get("outcome")))
    if kind in ("categorical", "group_compare"):
        spec.setdefault("group", plan.get("group"))
        require(spec["group"] and spec["group"] != outcome, "Specify the grouping column")
    group = spec.get("group")
    if kind in ("ols", "correlation"):
        x = spec.get("predictors", spec.get("x"))
        predictors = [x] if isinstance(x, str) else x
        require(isinstance(predictors, list) and predictors and all(isinstance(p, str) for p in predictors)
                and len(set(predictors)) == len(predictors) and outcome not in predictors
                and (kind == "ols" or len(predictors) == 1), "Choose distinct predictors and outcome")
        require("intercept" not in predictors or kind != "ols", "The intercept term is reserved")
        return [*predictors, outcome]
    return [group, outcome] if group else [outcome]


LABELS = {"describe": "mean", "pearson": "r", "spearman": "rho", "ols": "HC3 t",
          "anova": "F", "welch_anova": "F", "kruskal": "H", "mann_whitney": "U",
          "paired_t": "t", "wilcoxon": "W", "welch_t": "t", "student_t": "t",
          "chi_square": "chi-square", "fisher": "odds_ratio"}


def analyze(rows, base, plan, spec, stats, np):
    spec = normalized(spec)
    aid, requested = spec["analysis_id"], spec["method"]
    require(isinstance(aid, str) and re.fullmatch(r"[A-Za-z0-9_-]+", aid), "Use a simple analysis_id")
    fields = design(spec, plan)
    rules = where_rules(spec.get("where"))
    for field in [*fields, *(r.get("column") for r in rules)]:
        require(isinstance(field, str) and field and (not rows or field in next(iter(rows.values()))),
                "Unknown analysis column " + str(field))
    original_n = len(rows)
    filtered, removed = {}, list(base)
    missing = codes(plan, spec)
    for key, row in rows.items():
        failures = [r["column"] for r in rules if not roster.matches(row, r, missing)]
        if failures:
            removed.append(dict(id=key, reason="where", detail=",".join(failures)))
        else:
            filtered[key] = row
    if requested == "auto":
        method, other, why = auto_method(filtered, plan, spec, stats)
        spec["method"] = method
    drops = [dict(d, stage=aid) for d in removed]
    trace = dict(analysis_id=aid, type=spec["type"], method=spec["method"], requested_method=requested,
                 source_columns=fields, original_n=original_n, where_n=len(filtered), member_keys=[], source_keys=[])
    try:
        result, drops, points = _estimate(filtered, removed, plan, spec, stats, np, trace, drops)
        result.update(status="estimated", requested_method=requested, applied_method=result["method"],
                      source_columns=fields, original_n=original_n, where_n=len(filtered),
                      primary_statistic_label=LABELS[result["method"]], primary_p_value=result.get("p_value"))
        if result["method"] == "describe":
            means = {level: group["mean"] for level, group in result["groups"].items()}
            result["primary_statistic"] = next(iter(means.values())) if len(means) == 1 else means
        else:
            result["primary_statistic"] = result.get("statistic", result.get("r", result.get("odds_ratio")))
        if requested == "auto":
            result.update(selection_reason=why, primary={k: result[k] for k in
                          ("method", "p_value", "statistic", "r", "p_method") if k in result})
            if other:
                try:
                    alt, _, _ = analyze(rows, base, plan, dict(spec, method=other), stats, np)
                    if alt["status"] == "not_estimable":
                        raise NotEstimable(alt["reason"])
                    require(result["member_keys"] == alt["member_keys"], "Sensitivity population differs")
                    result["sensitivity"] = {k: alt[k] for k in
                                             ("method", "p_value", "statistic", "r", "p_method") if k in alt}
                except NotEstimable as exc:
                    result["warnings"].append("Sensitivity unavailable. " + str(exc))
    except NotEstimable as exc:
        if len(plan.get("analyses", [])) < 2:
            raise
        result = dict(trace, status="not_estimable", reason=str(exc), warnings=[str(exc)],
                      n=len(trace["member_keys"]), excluded_rows=len(drops), axes=fields, applied_method=None,
                      primary_statistic_label=LABELS[spec["method"]], primary_statistic=None, primary_p_value=None)
        points = None
    levels = result.get("levels", spec.get("levels")) or []
    result["contrast_direction"] = " - ".join(levels) if len(levels) == 2 else None
    return result, drops, points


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
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            answer, drops, points = analyze(*population, plan, original, stats, np)
            json.dumps(answer, allow_nan=False)
        aid = answer["analysis_id"]
        require(aid not in analyses, "Repeated analysis_id")
        answer["warnings"].extend(str(w.message) for w in captured)
        notes.extend(aid + " - " + note for note in answer["warnings"])
        analyses[aid] = answer
        excluded[aid] = drops
        if points is not None:
            plots[aid] = points
    estimable(plots, "No requested analysis is estimable. " + " | ".join(notes))
    families = {}
    for aid, result in analyses.items():
        if "p_value" in result and (exploratory or result["type"] == "correlation"):
            families.setdefault("screen" if exploratory else "correlations", []).append(result)
    for family in families.values():
        adjust(family)
    return analyses, excluded, plots, notes


def plot(result, points):
    """Render an SVG whose circles retain all observation and source keys."""
    from figures_render import svg
    return svg(result, points)
