import sys; sys.dont_write_bytecode = True
import math
import statistics

try:
    import estimate as model
    import numpy as np
    from scipy import stats as st
except ImportError:
    np = st = None

check = model.check


def verify_regression(x, y, ids, saved):
    """Recompute the persisted model from centered sums and residualized quadratic terms."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    check(n == len(y) == len(ids) and n >= 4 and np.all(np.isfinite([x, y])), "Invalid regression pairs")

    def agree(key, actual, expected):
        check(actual is not None and np.shape(actual) == np.shape(expected)
              and np.allclose(actual, expected, rtol=2e-7, atol=1e-10), "Regression mismatch in " + key)

    def stats(a, b):
        size = len(a)
        check(size >= 3, "No residual degrees of freedom")
        u, v = a-a.mean(), b-b.mean()
        xx, yy = sum(u*u), sum(v*v)
        check(xx > 0 and yy > 0, "Constant variable")
        slope = sum(u*v)/xx
        residual = v-u*slope
        sse = sum(residual**2)
        h = 1/size + u**2/xx
        check(sse > 1e-24*yy and min(1-h) > 1e-12, "Degenerate residuals or leverage")
        variance = sum((u*residual/(1-h))**2)/xx**2
        check(variance > 0 and np.isfinite(variance), "Undefined HC3")
        half = np.sqrt(variance)*st.t.isf(.025, size-2)
        terms = dict(slope=slope, hc3_se=np.sqrt(variance), ci95=[slope-half, slope+half],
                     p=st.f.sf(slope**2/variance, 1, size-2))
        return terms, u, residual, sse, yy, h

    terms, u, residual, sse, yy, h = stats(x, y)
    d = h*(residual/(1-h))**2*(n-2)/(2*sse)
    terms.update(cooks=d, intercept=y.mean()-terms["slope"]*x.mean(), r2=1-sse/yy)
    for key, expected in terms.items():
        agree(key, saved[key], expected)
    cut = d > 4/n
    check(saved["influential"] == [int(ids[i]) for i in np.flatnonzero(cut)], "Influence set differs")
    try:
        refit = stats(x[~cut], y[~cut])[0]
    except ValueError:
        check(saved["refit"] is None and saved.get("refit_reason"), "Missing refit limitation")
    else:
        for key, expected in refit.items():
            agree("refit " + key, saved["refit"][key], expected)
    z = u / np.std(u)
    q = z*z - np.mean(z*z) - z*(sum(z**3)/sum(z*z))
    singular = sum((terms["slope"]*u)**2) <= 1e-24*yy or np.unique(x).size < 3
    if not singular:
        extra = sum(q*residual)/sum(q*q)
        full = sum((residual-extra*q)**2)
    if singular or full <= 1e-24*yy:
        check(saved["reset_f"] is None and saved["reset_p"] is None and saved.get("reset_reason"),
              "Missing RESET limitation")
    else:
        f = extra**2*sum(q*q)*(n-3)/full
        agree("RESET", saved["reset_f"], f)
        agree("RESET p", saved["reset_p"], st.f.sf(f, 1, n-3))


def close(actual, target):
    check(math.isclose(actual, target, rel_tol=2e-8, abs_tol=1e-10), "Independent estimate disagrees")


def contrast(groups, report):
    sizes = list(map(len, groups))
    means = [statistics.fmean(a) for a in groups]
    total = sum(sizes)
    within = sum((n-1)*statistics.variance(a.tolist()) for n, a in zip(sizes, groups))
    if len(groups) == 2:
        a, b = groups
        na, nb = sizes
        error = [statistics.variance(g.tolist())/len(g) for g in groups]
        df = sum(error)**2/sum(v*v/(n-1) for v, n in zip(error, sizes))
        gap = means[0]-means[1]
        close(report["difference"], gap)
        close(report["welch_p"], st.f.sf(gap**2/sum(error), 1, df))
        k = total-2
        correction = math.exp(math.lgamma(k/2)-math.lgamma((k-1)/2))/math.sqrt(k/2)
        close(report["g"], gap*correction/math.sqrt(within/k))
        sorted_b = np.sort(b)
        wins = np.searchsorted(sorted_b, a, "left").sum()
        losses = na*nb - np.searchsorted(sorted_b, a, "right").sum()
        close(report["rank_biserial"], (wins-losses)/(na*nb))
    else:
        mean = statistics.fmean(np.concatenate(groups))
        between = sum(n*(m-mean)**2 for n, m in zip(sizes, means))
        ms = within/(total-len(groups))
        close(report["eta2"], between/(between+within))
        close(report["omega2"], (between-(len(groups)-1)*ms)/(between+within+ms))
        close(report["anova_p"], st.f.sf(between/(len(groups)-1)/ms, len(groups)-1, total-len(groups)))


def review(args, frozen):
    check(model.read(args.o/"declaration.json") == frozen, "Declaration changed")
    plan = frozen["design"]
    rows, profile = model.audit(args.i, plan, args.o, verify=True)
    check(profile == model.read(args.o/"columns.json"), "Column audit changed")
    stored = model.read(args.o/"findings.json")
    check(stored == model.infer(rows, profile, plan), "Raw-source replay differs from findings")
    excluded = set(profile["duplicate_rows"]) if plan.get("duplicate_policy") == "exact" else set()
    ids = [i for i in range(1, len(rows)+1) if i not in excluded]
    sample = [rows[i-1] for i in ids]
    for task in plan["tests"]:
        groups, selection = model.members(sample, task, profile["categorical_candidates"], ids)
        kind = model.TYPES[task["method"]]
        saved = stored["analyses"][task["name"]]
        check(selection["n"] == saved["n"] and selection["included"] == saved["included"],
              "Analysis membership differs")
        if kind == "describe":
            close(saved["mean"], sum(groups[0])/len(groups[0]))
            continue
        if kind in ("paired", "correlation"):
            a, b = groups
            if kind == "paired":
                close(saved["difference"], sum(x-y for x, y in zip(a, b))/len(a))
                if task["method"] == "paired_t" and "p" in saved:
                    close(saved["p"], st.ttest_rel(a, b).pvalue)
            elif "r" in saved:
                if task["method"] == "spearman":
                    a, b = st.rankdata(a), st.rankdata(b)
                close(saved["r"], np.corrcoef(a, b)[0, 1])
            continue
        if "limitation" in saved:
            if kind == "ols":
                for name, values in zip(("x_mean", "y_mean"), groups):
                    close(saved[name], sum(map(float, values))/len(values))
            else:
                for values, g in zip(groups, saved["groups"]):
                    check(len(values) == g["n"], "Descriptive denominator differs")
                    close(g["mean"], statistics.mean(list(map(float, values))))
            continue
        if kind == "ols":
            verify_regression(*groups, selection["included"], saved)
        elif kind == "binary":
            a, b = groups
            close(saved["risk_difference"], statistics.fmean(a)-statistics.fmean(b))
            table = [[np.count_nonzero(a), np.count_nonzero(b)],
                     [np.count_nonzero(1-a), np.count_nonzero(1-b)]]
            close(saved["fisher_p"], st.fisher_exact(table)[1])
        else:
            contrast(groups, saved)
    raw = sorted((item[k], name+"."+k) for name, item in stored["analyses"].items()
                 for k in (("p",) if "p" in item else ("welch_p", "rank_p", "anova_p", "fisher_p")) if k in item)
    value = 0.
    for i, (p, label) in enumerate(raw):
        value = max(value, p*(len(raw)-i))
        close(stored["holm"][label], min(value, 1))
    check((args.o/"interpretation.md").read_bytes() == model.narrative(stored).encode(), "Narrative drift")
    return stored


if __name__ == "__main__":
    sys.exit(model.run(False))
