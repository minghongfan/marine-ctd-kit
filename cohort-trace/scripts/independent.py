import sys; sys.dont_write_bytecode = True
"""Numerical cross-checks from independently reloaded inputs, without reading saved estimates as observations."""
import math
import itertools
import warnings
from collections import Counter
from functools import lru_cache

# Only declaration syntax is shared. Membership and statistics are reconstructed below.
from inference import normalized, where_rules

import roster
from roster import require


def check(actual, ref):
    require(type(actual) in (int, float) and math.isclose(actual, float(ref), abs_tol=2e-10, rel_tol=2e-7),
            "Independent statistic disagrees with raw observations")


def holm(entries):
    processed = []
    for i, entry in enumerate(sorted(entries, key=lambda e: e["p_value"])):
        processed.append((len(entries)-i)*entry["p_value"])
        check(entry["p_holm"], min(1., max(processed)))


def check_bh(entries):
    ordered = sorted(entries, key=lambda e: e["p_value"])
    adjusted = 1.
    for index in range(len(ordered)-1, -1, -1):
        item = ordered[index]
        adjusted = min(adjusted, item["p_value"]*len(ordered)/(index+1))
        check(item["p_bh"], adjusted)


@lru_cache(maxsize=64)
def exact_distribution(x, y):
    """Enumerate labelled permutations independently of the production subset DP."""
    import numpy as np
    counts = Counter()
    permutations = itertools.permutations(y)
    while block := list(itertools.islice(permutations, 8192)):
        # Integer arithmetic avoids floating-point comparisons at the two tail boundaries.
        scores, multiplicities = np.unique(np.abs(np.asarray(block) @ x), return_counts=True)
        counts.update(dict(zip(scores.tolist(), multiplicities.tolist())))
    return counts


def rank_probability(a, b):
    def centered(values):
        return tuple(sum((v > x)-(v < x) for x in values) for v in values)
    x, y = centered(a), centered(b)
    observed = abs(sum(u*v for u, v in zip(x, y)))
    null = exact_distribution(tuple(sorted(x)), tuple(sorted(y)))
    return sum(n for score, n in null.items() if score >= observed)/math.factorial(len(a))


def compare_two(out, a, b, np, stats):
    method = out["method"]
    check(out["difference"], a.mean()-b.mean())
    if method == "mann_whitney":
        stat, p = stats.mannwhitneyu(a, b, alternative="two-sided")
        check(out["rank_biserial"], 2*stat/(len(a)*len(b))-1)
        check(out["hodges_lehmann"], np.median(np.subtract.outer(a, b)))
    else:
        equal = method == "student_t"
        stat, p = stats.ttest_ind(a, b, equal_var=equal)
        n, m = len(a), len(b)
        pooled = math.sqrt(((n-1)*a.var(ddof=1)+(m-1)*b.var(ddof=1))/(n+m-2))
        if pooled:
            check(out["hedges_g"], (a.mean()-b.mean())*(1-3/(4*(n+m)-9))/pooled)
        se = pooled*math.sqrt(1/n+1/m) if equal else math.hypot(stats.sem(a), stats.sem(b))
        if equal:
            df = n+m-2
        else:
            va, vb = stats.sem(a)**2, stats.sem(b)**2
            df = (va+vb)**2/(va*va/(n-1)+vb*vb/(m-1))
        check(out["df"], df)
        check(out["ci_half_width"], stats.t.isf(.025, df)*se)
    check(out["statistic"], stat)
    check(out["p_value"], p)


def check_groups(out, buckets, np, stats):
    samples = list(buckets.values())
    method = out["method"]
    for key, data in buckets.items():
        group = out["groups"][key]
        check(group["n"], len(data))
        check(group["mean"], np.mean(data))
        if len(data) > 1:
            check(group["ci_half_width"], stats.t.isf(.025, len(data)-1)*stats.sem(data))
    if method == "describe":
        return
    if method in ("student_t", "welch_t", "mann_whitney"):
        compare_two(out, *samples, np, stats)
        return
    if method == "kruskal":
        stat, p = stats.kruskal(*samples)
    elif method == "anova":
        stat, p = stats.f_oneway(*samples)
    else:
        size = np.asarray([len(x) for x in samples])
        means = np.asarray([np.mean(x) for x in samples])
        precision = size/np.asarray([np.var(x, ddof=1) for x in samples])
        ratios = precision/precision.sum()
        k = len(size)
        inverse_df = 3*np.sum((1-ratios)**2/(size-1))/(k*k-1)
        stat = np.dot(precision, (means-np.dot(ratios, means))**2)
        stat /= (k-1)*(1+2*(k-2)*inverse_df/3)
        p = stats.f.sf(stat, k-1, 1/inverse_df)
    check(out["statistic"], stat)
    check(out["p_value"], p)
    if method != "kruskal":
        values = np.concatenate(samples)
        check(out["eta_squared"], 1-sum(len(x)*x.var() for x in samples)/(len(values)*values.var()))
    require(len(out["post_hoc"]) == math.comb(len(samples), 2), "Missing post-hoc comparisons")
    for pair in out["post_hoc"]:
        a, b = pair["levels"]
        compare_two(pair, buckets[a], buckets[b], np, stats)
    holm(out["post_hoc"])


def check_fit(out, predictors, matrix, y, ids, np, stats):
    def refit(x, values, terms):
        q, r = np.linalg.qr(x)
        beta = np.linalg.solve(r, q.T @ values)
        residual = values-x @ beta
        h = np.sum(q*q, axis=1)
        scores = np.linalg.solve(r, q.T)*(residual/(1-h))
        se = np.sqrt(np.diag(scores @ scores.T))
        df = len(values)-len(beta)
        for i, label in enumerate(["intercept", *predictors]):
            term = terms[label]
            check(term["estimate"], beta[i])
            check(term["se"], se[i])
            if "hc3_se" in term:
                check(term["hc3_se"], se[i])
            check(term["ci_half_width"], stats.t.isf(.025, df)*se[i])
            check(term["p_value"], 2*stats.t.cdf(-abs(beta[i]/se[i]), df))
        scale = np.dot(residual, residual)/df
        return (residual**2/scale)*h/((1-h)**2*len(beta)), residual

    x = np.column_stack((np.ones(len(y)), matrix))
    cooks, error = refit(x, y, out["coefficients"])
    n, p = x.shape
    rss, tss = np.dot(error, error), np.dot(y-y.mean(), y-y.mean())
    fitted = y-error
    check(out["r_squared"], 1-rss/tss)
    check(out["adjusted_r_squared"], 1-(rss/(n-p))/(tss/(n-1)))
    check(out["rmse"], np.sqrt(np.mean(np.square(error))))
    check(out["mae"], np.abs(error).mean())
    f = np.dot(fitted-y.mean(), fitted-y.mean())/(p-1)/(rss/(n-p))
    check(out["f_statistic"], f)
    for key in ("f_p_value", "model_p_value"):
        check(out[key], stats.f.sf(f, p-1, n-p))
    first = out["coefficients"][predictors[0]]
    check(out["p_value"], first["p_value"])
    check(out["statistic"], first["statistic"])
    for i, name in enumerate(predictors, 1):
        check(out["coefficients"][name]["hc3_se"], out["coefficients"][name]["se"])
        # Regress each predictor on all the others with an intercept.
        others = np.delete(x, i, axis=1)
        projected = others @ np.linalg.lstsq(others, x[:, i], rcond=None)[0]
        centered = x[:, i]-x[:, i].mean()
        check(out["vif"][name], np.dot(centered, centered)/np.sum((x[:, i]-projected)**2))
    for key, value, cook in zip(ids, fitted, cooks):
        check(out["fitted_values"][key], value)
        check(out["cooks_d"][key], cook)
    if out["reset_2"] is not None:
        extra = np.column_stack((x, (fitted-fitted.mean())**2))
        q, r = np.linalg.qr(extra)
        beta = np.linalg.solve(r, q.T @ y)
        adjusted = (y-extra @ beta)/(1-(q**2).sum(axis=1))
        se = np.linalg.norm(np.linalg.solve(r, q.T)[-1] * adjusted)
        reset = (beta[-1]/se)**2
        check(out["reset_2"]["statistic"], reset)
        check(out["reset_2"]["p_value"], stats.f.sf(reset, 1, n-p-1))
    mask = cooks <= 4/len(y)
    require(out["flagged"] == [key for key, keep in zip(ids, mask) if not keep], "Cook membership differs")
    if out["refit"]:
        require(out["refit"]["member_keys"] == [k for k, keep in zip(ids, mask) if keep],
                "Influence refit member keys differ")
        refit(x[mask], y[mask], out["refit"]["coefficients"])


def check_members(result, spec, plan, joined, base):
    """Recover complete records from every eligible input, without selecting by saved keys."""
    codes = roster.missing_codes(plan) | roster.missing_codes(spec)
    rules = where_rules(spec.get("where"))
    eligible = {k: r for k, r in joined.items() if all(roster.matches(r, rule, codes) for rule in rules)}
    check(result["original_n"], len(joined))
    check(result["where_n"], len(eligible))

    def number(value):
        try:
            return not roster.is_missing(value, codes) and math.isfinite(float(value))
        except (TypeError, ValueError):
            return False

    kind = spec["type"]
    y = spec.get("outcome", spec.get("y", plan.get("outcome")))
    group = spec.get("group", plan.get("group") if kind in ("group_compare", "categorical") else None)
    if kind == "paired_compare":
        subject = spec["subject"]
        wide = "before" in spec or "after" in spec or ("x" in spec and "y" in spec)
        condition = spec.get("condition", spec.get("group", plan.get("group")))
        levels = ([spec.get("before", spec.get("x")), spec.get("after", spec.get("y"))]
                  if wide else spec.get("levels", plan.get("levels")))
        fields_used = [subject, *levels] if wide else [subject, condition, y]
        pairs = {}
        for key, row in eligible.items():
            name = row[subject]
            if roster.is_missing(name, codes) or name.strip() != name:
                continue
            if wide:
                values = {level: row[level] for level in levels}
            elif row[condition] in levels:
                values = {row[condition]: row[y]}
            else:
                continue
            for level, value in values.items():
                if number(value):
                    pairs.setdefault(name, {})[level] = (key, float(value))
        members = sorted(name for name, parts in pairs.items() if len(parts) == 2)
        keys = [key for name in members for key in dict.fromkeys(k for k, _ in pairs[name].values())]
        if result.get("status") != "not_estimable":
            for name in members:
                require(result["paired_values"][name] == [pairs[name][level][1] for level in levels],
                        "Independent paired measurements differ")
    else:
        levels = spec.get("levels", plan.get("levels") if group and group == plan.get("group") else None)
        x = spec.get("predictors", spec.get("x")) if kind in ("correlation", "ols") else []
        fields = [x] if isinstance(x, str) else x
        fields_used = [*fields, y] if fields else ([group, y] if group else [y])
        keys = []
        for key, row in eligible.items():
            if group and (roster.is_missing(row[group], codes) or (levels and row[group] not in levels)):
                continue
            valid = (not roster.is_missing(row[y], codes) if kind == "categorical"
                     else all(number(row[field]) for field in [*fields, y]))
            if valid:
                keys.append(key)
        members = keys
    require(result["source_columns"] == fields_used, "Independent source fields differ")
    if result.get("status") != "not_estimable":
        if kind in ("describe", "group_compare", "categorical") and not levels:
            levels = sorted({joined[k][group] for k in keys}) if group else ["All"]
        if kind in ("describe", "group_compare", "categorical", "paired_compare"):
            require(result["levels"] == levels, "Independent group ordering differs")
            direction = " - ".join(levels) if len(levels) == 2 else None
            require(result["contrast_direction"] == direction, "Independent contrast direction differs")
    require(result["member_keys"] == members and result["source_keys"] == keys,
            "Independent complete-record denominator differs")
    check(result["n"], len(members))
    check(result["excluded_rows"], len(joined)+len(base)-len(keys))
    require(result["primary_p_value"] == result.get("p_value") and result["requested_method"] == spec["method"],
            "Independent primary method or probability differs")
    return [joined[key] for key in keys]


def verify(root, plan, run, baseline):
    require(roster.snapshot(root) == baseline and run["inputs"] == baseline, "Source SHA-256 differs")
    tables, _ = roster.assemble(root, plan)
    ledger = []
    joined, base = roster.population(tables, plan, ledger, independent=True)
    if "cleaning_ledger" in run:
        require(ledger == run["cleaning_ledger"], "Independent cleaning ledger differs")
    if not run["analyses"]:
        return
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("Inference verification requires NumPy and SciPy") from exc
    questions = plan.get("analyses") or run["questions"]
    specs = {q.get("analysis_id", q.get("id")): normalized(q) for q in questions}
    require(specs.keys() == run["analyses"].keys(), "Independent analysis list differs")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for aid, result in run["analyses"].items():
            spec = specs[aid]
            kind, method = result["type"], result["method"]
            x = spec.get("predictors", spec.get("x"))
            y = spec.get("outcome", spec.get("y", spec.get("column", spec.get("variable", plan.get("outcome")))))
            group = spec.get("group", spec.get("group_by", plan.get("group")))
            keys = result["source_keys"]
            require(len(keys) == len(set(keys)) and set(keys) <= joined.keys(), "Unknown analysis record")
            rows = check_members(result, spec, plan, joined, base)
            if result.get("status") == "not_estimable":
                require(result.get("reason") and result.get("warnings") and result["applied_method"] is None,
                        "Missing non-estimability evidence")
                continue
            fallback = (kind == "categorical" and spec["method"] == "chi_square" and method == "fisher"
                        and result["sparse"])
            require(kind == spec["type"] and result["applied_method"] == method
                    and (spec["method"] in ("auto", method) or fallback), "Independent method differs")
            if kind == "paired_compare":
                subject = spec.get("subject", spec.get("subject_key"))
                wide = "before" in spec or "x" in spec
                a, b = result["levels"]
                pairs = {}
                for row in rows:
                    if wide:
                        pairs[row[subject]] = {a: float(row[a]), b: float(row[b])}
                    else:
                        phase = row[spec.get("condition", group)]
                        pairs.setdefault(row[subject], {})[phase] = float(row[y])
                diffs = np.array([values[a]-values[b] for values in pairs.values()])
                check(result["n"], len(diffs))
                check(result["complete_pair_difference"], diffs.mean())
                if method == "paired_t":
                    stat, p = stats.ttest_1samp(diffs, 0)
                    check(result["ci_half_width"], stats.t.isf(.025, len(diffs)-1)*stats.sem(diffs))
                    check(result["cohens_dz"], diffs.mean()/diffs.std(ddof=1))
                else:
                    stat, p = stats.wilcoxon(diffs) if np.any(diffs) else (0, 1)
                check(result["statistic"], stat)
                check(result["p_value"], p)
            elif kind == "categorical":
                field = spec.get("group", spec.get("row", spec.get("x", group)))
                table = np.array([[sum(row[field] == g and row[y] == c for row in rows)
                                   for c in result["categories"]] for g in result["levels"]])
                require(table.tolist() == result["table"], "Cross-tabulation changed")
                expected = np.outer(table.sum(axis=1), table.sum(axis=0))/table.sum()
                chi = ((table-expected)**2/expected).sum()
                check(result["cramers_v"], np.sqrt(chi/(table.sum()*(min(table.shape)-1))))
                if method == "fisher":
                    check(result["p_value"], stats.fisher_exact(table)[1])
                else:
                    df = (table.shape[0]-1)*(table.shape[1]-1)
                    check(result["statistic"], chi)
                    check(result["df"], df)
                    check(result["p_value"], stats.chi2.sf(chi, df))
            elif kind == "correlation":
                predictor = x[0] if isinstance(x, list) else x
                a, b = [[float(row[field]) for row in rows] for field in (predictor, y)]
                r, p = (stats.pearsonr if method == "pearson" else stats.spearmanr)(a, b)
                check(result["r"], r)
                if method == "spearman":
                    if len(a) <= 9:
                        require(result.get("p_method") == "exact_permutation", "Expected exact Spearman test")
                        p = rank_probability(a, b)
                        require(result["p_value"] == p, "Independent exact permutation probability differs")
                    else:
                        require(result.get("p_method") == "asymptotic_t", "Expected asymptotic Spearman test")
                check(result["p_value"], p)
                if abs(r) < 1 and len(rows) > 3:
                    z, width = np.arctanh(r), stats.norm.isf(.025)/math.sqrt(len(rows)-3)
                    check(result["ci95"][0], np.tanh(z-width))
                    check(result["ci95"][1], np.tanh(z+width))
            elif kind == "ols":
                predictors = [x] if isinstance(x, str) else x
                matrix = np.array([[float(row[k]) for k in predictors] for row in rows])
                check_fit(result, predictors, matrix, np.array([float(row[y]) for row in rows]), keys, np, stats)
            else:
                if kind == "describe" and "group" not in spec and "group_by" not in spec:
                    group = None
                buckets = {level: np.array([float(row[y]) for row in rows if not group or row[group] == level])
                           for level in result["levels"]}
                check_groups(result, buckets, np, stats)
    family = [r for r in run["analyses"].values() if "p_value" in r
              and (run["analysis_mode"] == "exploratory" or r["type"] == "correlation")]
    holm(family)
    check_bh(family)
