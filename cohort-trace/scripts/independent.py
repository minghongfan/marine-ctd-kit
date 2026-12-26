import sys; sys.dont_write_bytecode = True
"""Numerical cross-checks from independently reloaded inputs, without reading saved estimates as observations."""
import math
import itertools
import warnings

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
            check(term["ci_half_width"], stats.t.isf(.025, df)*se[i])
            check(term["p_value"], 2*stats.t.cdf(-abs(beta[i]/se[i]), df))
        scale = np.dot(residual, residual)/df
        return (residual**2/scale)*h/((1-h)**2*len(beta)), residual

    x = np.column_stack((np.ones(len(y)), matrix))
    cooks, error = refit(x, y, out["coefficients"])
    check(out["r_squared"], 1-np.sum(error*error)/np.sum((y-y.mean())**2))
    mask = cooks <= 4/len(y)
    require(out["flagged"] == [key for key, keep in zip(ids, mask) if not keep], "Cook membership differs")
    if out["refit"]:
        refit(x[mask], y[mask], out["refit"]["coefficients"])


def verify(root, plan, run, baseline):
    require(roster.snapshot(root) == baseline and run["inputs"] == baseline, "Source SHA-256 differs")
    if not run["analyses"]:
        return
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("Inference verification requires NumPy and SciPy") from exc
    tables, _ = roster.assemble(root, plan)
    joined, _ = roster.population(tables, plan)
    specs = {q.get("analysis_id", q.get("id")): q for q in run["questions"]}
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
            rows = [joined[key] for key in keys]
            check(result["n"], len(result["member_keys"]))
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
    holm([r for r in run["analyses"].values() if "p_holm" in r])
