import sys; sys.dont_write_bytecode = True
"""Paired contrasts and correlations with explicit row membership."""
import math
import statistics
from decimal import Decimal

try:
    import numpy as np
    from scipy import stats
except ImportError:
    np = stats = None

PAIRED = {"paired_t", "wilcoxon"}
CORRELATION = {"pearson", "spearman"}
TYPES = {"two": "two", "multi": "multi", "ols": "ols", "binary": "binary",
         "welch": "two", "welch_t": "two", "student_t": "two", "mann_whitney": "two",
         "anova": "multi", "welch_anova": "multi", "kruskal": "multi",
         "hc3": "ols", "fisher": "binary", "chi_square": "binary",
         "paired_t": "paired", "wilcoxon": "paired", "pearson": "correlation",
         "spearman": "correlation", "describe": "describe"}


def matched(rows, ids, test, empty):
    subject = test.get("subject", test.get("pair_id"))
    paired = test["method"] in PAIRED
    by_group = paired and "group" in test
    missing = set(map(str, test.get("missing_y", []))) | empty
    seen, rejected, left, right, pairs, labels = set(), [], [], [], [], []
    observations = {}

    def number(text):
        if text.strip().casefold() in missing or text.strip() in missing:
            return None
        try:
            parsed = float(text)
            return parsed if math.isfinite(parsed) else None
        except ValueError:
            return None

    if by_group:
        levels = test.get("levels", [])
        if not subject or len(levels) != 2 or len(set(levels)) != 2:
            raise ValueError("Declare a subject and two ordered levels for a long paired analysis")
    for i, row in zip(ids, rows):
        key = str(row[subject]).strip() if subject and paired else str(i)
        if key.casefold() in empty:
            rejected.append([i, "missing subject"])
            continue
        if by_group:
            side = row[test["group"]]
            if side not in levels:
                rejected.append([i, "outside declared levels"])
                continue
            record = observations.setdefault(key, {})
            if side in record:
                raise ValueError("Repeated observation for one subject and level")
            record[side] = (i, number(row[test["y"]]))
        else:
            if key in seen:
                raise ValueError("Repeated subject in wide paired data")
            seen.add(key)
            a, b = number(row[test["x"]]), number(row[test["y"]])
            if a is None or b is None:
                rejected.append([i, "incomplete pair"])
                continue
            labels.append(key)
            pairs.append(i)
            left.append(a)
            right.append(b)
    if by_group:
        for key, record in observations.items():
            if any(k not in record or record[k][1] is None for k in levels):
                rejected.extend([i, "incomplete pair"] for i, _ in record.values())
                continue
            labels.append(key)
            pairs.append([record[k][0] for k in levels])
            left.append(record[levels[0]][1])
            right.append(record[levels[1]][1])
    return (left, right), dict(n=len(pairs), included=pairs, subjects=labels, exclusions=sorted(rejected))


def association(groups, method):
    a, b = groups
    n = len(a)
    if not n:
        raise ValueError("No complete pairs")
    out = dict(x_mean=statistics.fmean(a), y_mean=statistics.fmean(b))
    if method in PAIRED:
        # Subtract the decimal readings first so equal reported changes share a rank.
        differences = [float(Decimal(str(x))-Decimal(str(y))) for x, y in zip(a, b)]
        out.update(difference=statistics.fmean(differences), nonzero=sum(x != 0 for x in differences))
    if stats is None:
        return dict(out, limitation="NumPy or SciPy unavailable. Only complete-pair summaries were computed.")
    if method in CORRELATION:
        if n < 3 or len(set(a)) == 1 or len(set(b)) == 1:
            return dict(out, limitation="Correlation needs three complete rows and variation in both measurements.")
        fit = (stats.pearsonr if method == "pearson" else stats.spearmanr)(a, b)
        r = max(-1., min(1., float(fit.statistic)))
        out.update(r=r, p=float(fit.pvalue), ci95=None, interval_method="Fisher z" if method == "pearson"
                   else "Fisher z approximation on average ranks")
        if n > 3:
            if abs(r) >= 1-1e-15:
                out["ci95"] = [math.copysign(1., r)]*2
            else:
                z, margin = math.atanh(r), 1.959963984540054 / math.sqrt(n-3)
                out["ci95"] = [math.tanh(z-margin), math.tanh(z+margin)]
        else:
            out["warning"] = "Fisher z requires more than three complete rows."
        return out
    if n < 2:
        return dict(out, limitation="Paired inference needs two complete pairs.")
    sd = statistics.stdev(differences)
    radius = float(stats.t.isf(.025, n-1))*sd/math.sqrt(n)
    out["difference_ci95"] = [out["difference"]-radius, out["difference"]+radius]
    if method == "paired_t":
        if not sd:
            return dict(out, limitation="Paired differences have zero variance.")
        t = out["difference"]*math.sqrt(n)/sd
        out.update(statistic=t, df=n-1, p=float(2*stats.t.sf(abs(t), n-1)))
    else:
        nz = np.asarray([d for d in differences if d != 0])
        if not len(nz):
            return dict(out, limitation="All paired differences are zero.")
        # Remove zero differences before ranking. Exact sign flips when feasible, normal approximation otherwise.
        ranks = stats.rankdata(abs(nz))
        plus = float(ranks[nz > 0].sum())
        negative = float(ranks[nz < 0].sum())
        score = min(plus, negative)
        if len(nz) <= 50:
            counts = {0: 1}
            for rank in (int(2*r) for r in ranks):
                for old, count in list(counts.items()):
                    counts[old+rank] = counts.get(old+rank, 0) + count
            p = min(1., 2*sum(c for s, c in counts.items() if s <= 2*score)/(2**len(nz)))
            algorithm = "exact sign flips, average ranks"
        else:
            z = abs(plus-negative)/math.sqrt(float(ranks @ ranks))
            p = float(2*stats.norm.sf(z))
            algorithm = "tie-adjusted normal approximation"
        out.update(statistic=score, p=float(p), algorithm=algorithm,
                   rank_biserial=(plus-negative)/(plus+negative))
    return out


def primary(result, groups, method):
    """Select the declared test for multiplicity while keeping companion diagnostics."""
    if method in ("two", "multi", "ols", "hc3", "binary") or "limitation" in result:
        return result
    keys = {"welch_t": "welch_p", "welch": "welch_p", "mann_whitney": "rank_p",
            "anova": "anova_p", "kruskal": "rank_p", "fisher": "fisher_p"}
    if method in keys:
        result["p"] = result[keys[method]]
    elif method == "student_t":
        fit = stats.ttest_ind(*groups, equal_var=True)
        low, high = fit.confidence_interval()
        result.update(statistic=float(fit.statistic), p=float(fit.pvalue),
                      difference_ci95=[float(low), float(high)])
    elif method == "welch_anova":
        k = len(groups)
        weights = [len(a)/float(a.var(ddof=1)) for a in groups]
        total = sum(weights)
        means = [float(a.mean()) for a in groups]
        grand = sum(w*m for w, m in zip(weights, means))/total
        correction = sum((1-w/total)**2/(len(g)-1) for w, g in zip(weights, groups))
        f = sum(w*(m-grand)**2 for w, m in zip(weights, means))/(k-1)/(1+2*(k-2)*correction/(k*k-1))
        df = (k*k-1)/(3*correction)
        result.update(statistic=f, df=[k-1, df], p=float(stats.f.sf(f, k-1, df)))
    elif method == "chi_square":
        chi, p, _, expected = stats.chi2_contingency(result["counts"], correction=False)
        if np.min(expected) < 5:
            result.update(p=result["fisher_p"], warning="Sparse expected cell. Fisher exact replaces chi-square.")
        else:
            result.update(statistic=float(chi), p=float(p))
    return result
