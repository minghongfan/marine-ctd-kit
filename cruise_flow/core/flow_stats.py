import sys; sys.dont_write_bytecode = True
"""Stage 3 dual-track parametric & non-parametric statistics with pure-stdlib fallbacks."""

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.io_safety import atomic_write_json

try:
    import numpy as _np
    HAS_NUMPY = True
except ImportError:
    _np = None
    HAS_NUMPY = False

try:
    from scipy import stats as _scipy_stats
    HAS_SCIPY = True
except ImportError:
    _scipy_stats = None
    HAS_SCIPY = False


# --- Pure-stdlib mathematical distribution primitives ---

def _norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _norm_ppf(p: float) -> float:
    """Acklam rational approximation to standard normal inverse CDF."""
    if p <= 0.0:
        return -float("inf")
    if p >= 1.0:
        return float("inf")
    if p == 0.5:
        return 0.0

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        return num / den
    if p <= p_high:
        q = p - 0.5
        r = q * q
        num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        den = (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        return num / den
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    num = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
    den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    return num / den


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _gammaincc(a: float, x: float) -> float:
    """Regularized upper incomplete gamma function Q(a, x)."""
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return 0.0
    eps = 1.0e-12
    fpmin = 1.0e-300
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(300):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * eps:
                break
        p_val = total * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p_val))
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b
    h = d
    for i in range(1, 300):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    q_val = math.exp(-x + a * math.log(x) - gln) * h
    return max(0.0, min(1.0, q_val))


def t_two_sided_p(t_val: float, df: float) -> float:
    if df <= 0.0 or not math.isfinite(t_val):
        return 1.0
    if HAS_SCIPY and _scipy_stats is not None:
        return float(2.0 * _scipy_stats.t.sf(abs(t_val), df))
    x = df / (df + t_val * t_val)
    return max(0.0, min(1.0, _betainc(0.5 * df, 0.5, x)))


def t_ppf(p: float, df: float) -> float:
    if HAS_SCIPY and _scipy_stats is not None:
        return float(_scipy_stats.t.ppf(p, df))
    if p <= 0.0:
        return -float("inf")
    if p >= 1.0:
        return float("inf")
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_ppf(1.0 - p, df)
    # Bisection on upper tail survival function.
    target_sf = 1.0 - p
    lo = 0.0
    hi = max(10.0, _norm_ppf(p) * 3.0)
    while 0.5 * _betainc(0.5 * df, 0.5, df / (df + hi * hi)) > target_sf:
        hi *= 2.0
        if hi > 1e8:
            break
    for _ in range(90):
        mid = 0.5 * (lo + hi)
        sf = 0.5 * _betainc(0.5 * df, 0.5, df / (df + mid * mid))
        if sf > target_sf:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def f_sf(f_val: float, df1: float, df2: float) -> float:
    if f_val <= 0.0 or df1 <= 0.0 or df2 <= 0.0:
        return 1.0
    if not math.isfinite(f_val):
        return 0.0
    if HAS_SCIPY and _scipy_stats is not None:
        return float(_scipy_stats.f.sf(f_val, df1, df2))
    x = df2 / (df2 + df1 * f_val)
    return max(0.0, min(1.0, _betainc(0.5 * df2, 0.5 * df1, x)))


def chi2_sf(x_val: float, df: float) -> float:
    if x_val <= 0.0 or df <= 0.0:
        return 1.0
    if HAS_SCIPY and _scipy_stats is not None:
        return float(_scipy_stats.chi2.sf(x_val, df))
    return _gammaincc(0.5 * df, 0.5 * x_val)


# --- Basic descriptive helpers ---

def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / float(len(xs))


def _var_sample(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = _mean(xs)
    return sum((x - m) * (x - m) for x in xs) / float(n - 1)


def _sd_sample(xs: Sequence[float]) -> float:
    return math.sqrt(max(0.0, _var_sample(xs)))


def _quantile(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(s[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(s[lo])
    frac = pos - lo
    return float(s[lo]) * (1.0 - frac) + float(s[hi]) * frac


def _average_ranks(values: Sequence[float]) -> Tuple[List[float], List[int]]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda pair: pair[1])
    ranks = [0.0] * n
    tie_sizes = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * ((i + 1) + (j + 1))
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        tie_len = j - i + 1
        if tie_len > 1:
            tie_sizes.append(tie_len)
        i = j + 1
    return ranks, tie_sizes


def holm_bonferroni(p_values: Sequence[float]) -> List[float]:
    """Apply Holm-Bonferroni step-down family-wise error correction."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda pair: pair[1])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank_idx, (orig_idx, p_raw) in enumerate(indexed):
        factor = float(m - rank_idx)
        cand = min(1.0, max(0.0, float(p_raw) * factor))
        running_max = max(running_max, cand)
        adjusted[orig_idx] = running_max
    return adjusted


# --- Group summary & Dual-track Two-Group Comparison ---

def summarize_group(xs: Sequence[float]) -> Dict[str, Any]:
    n = len(xs)
    m = _mean(xs)
    sd = _sd_sample(xs)
    se = sd / math.sqrt(float(n)) if n > 0 else 0.0
    t_crit = t_ppf(0.975, float(n - 1)) if n > 1 else 0.0
    q1 = _quantile(xs, 0.25)
    med = _quantile(xs, 0.50)
    q3 = _quantile(xs, 0.75)
    return {
        "n": n,
        "mean": m,
        "sd": sd,
        "se": se,
        "ci95_low": m - t_crit * se,
        "ci95_high": m + t_crit * se,
        "median": med,
        "q1": q1,
        "q3": q3,
        "iqr": q3 - q1,
    }


def _hodges_lehmann_shift(a: Sequence[float], b: Sequence[float]) -> float:
    na = len(a)
    nb = len(b)
    if na == 0 or nb == 0:
        return 0.0
    diffs = []
    if na * nb <= 50000:
        for xa in a:
            for xb in b:
                diffs.append(xa - xb)
    else:
        # Deterministic strided sampling for very large pairs.
        step_a = max(1, na // 200)
        step_b = max(1, nb // 200)
        for xa in a[::step_a]:
            for xb in b[::step_b]:
                diffs.append(xa - xb)
    return _quantile(diffs, 0.5)


def two_group_dual_track(
    group_a_name: str,
    a: Sequence[float],
    group_b_name: str,
    b: Sequence[float],
) -> Dict[str, Any]:
    """Welch t-test (Cohen's d + 95% CI) paired with Mann-Whitney U (HL shift + rank-biserial r)."""
    na = len(a)
    nb = len(b)
    if na < 2 or nb < 2:
        raise ValueError("Two-group comparison requires >= 2 observations per group.")

    ma = _mean(a)
    mb = _mean(b)
    va = _var_sample(a)
    vb = _var_sample(b)
    diff = ma - mb
    se_diff = math.sqrt(va / float(na) + vb / float(nb))

    if se_diff > 0.0:
        t_stat = diff / se_diff
        num = (va / float(na) + vb / float(nb)) ** 2
        den = ((va / float(na)) ** 2) / float(na - 1) + ((vb / float(nb)) ** 2) / float(nb - 1)
        df_welch = num / den if den > 0.0 else float(na + nb - 2)
        p_welch = t_two_sided_p(t_stat, df_welch)
        t_crit = t_ppf(0.975, df_welch)
        ci_low = diff - t_crit * se_diff
        ci_high = diff + t_crit * se_diff
    else:
        t_stat = 0.0
        df_welch = float(na + nb - 2)
        p_welch = 1.0
        ci_low = diff
        ci_high = diff

    pooled_var = ((na - 1) * va + (nb - 1) * vb) / float(na + nb - 2)
    pooled_sd = math.sqrt(max(0.0, pooled_var))
    cohens_d = (diff / pooled_sd) if pooled_sd > 0.0 else 0.0
    j_corr = 1.0 - 3.0 / (4.0 * float(na + nb - 2) - 1.0)
    hedges_g = cohens_d * j_corr

    # Non-parametric: Mann-Whitney U with exact tie correction.
    combined = list(a) + list(b)
    ranks, tie_sizes = _average_ranks(combined)
    rank_sum_a = sum(ranks[:na])
    u_a = rank_sum_a - na * (na + 1) / 2.0
    u_b = float(na * nb) - u_a
    rank_biserial_r = (2.0 * u_a) / float(na * nb) - 1.0
    hl_shift = _hodges_lehmann_shift(a, b)

    if HAS_SCIPY and _scipy_stats is not None:
        mwu_res = _scipy_stats.mannwhitneyu(a, b, alternative="two-sided")
        u_stat = float(mwu_res.statistic)
        p_mwu = float(mwu_res.pvalue)
        mwu_backend = "scipy"
    else:
        u_stat = u_a
        n_tot = float(na + nb)
        mu_u = float(na * nb) / 2.0
        tie_term = sum(float(t) ** 3 - float(t) for t in tie_sizes)
        var_u = (float(na * nb) / 12.0) * (
            (n_tot + 1.0) - (tie_term / (n_tot * (n_tot - 1.0)) if n_tot > 1.0 else 0.0)
        )
        if var_u > 0.0:
            diff_u = abs(u_a - mu_u)
            z_u = max(0.0, diff_u - 0.5) / math.sqrt(var_u)
            p_mwu = max(0.0, min(1.0, 2.0 * _norm_sf(z_u)))
        else:
            p_mwu = 1.0
        mwu_backend = "stdlib"

    return {
        "group_a": group_a_name,
        "group_b": group_b_name,
        "summary_a": summarize_group(a),
        "summary_b": summarize_group(b),
        "parametric": {
            "test": "welch_t",
            "t_stat": t_stat,
            "df": df_welch,
            "p_value": p_welch,
            "mean_diff": diff,
            "welch_ci95_low": ci_low,
            "welch_ci95_high": ci_high,
            "cohens_d": cohens_d,
            "hedges_g": hedges_g,
        },
        "nonparametric": {
            "test": "mann_whitney_u",
            "u_stat": u_stat,
            "u_a": u_a,
            "u_b": u_b,
            "p_value": p_mwu,
            "hodges_lehmann_shift": hl_shift,
            "rank_biserial_r": rank_biserial_r,
            "backend": mwu_backend,
        },
    }


# --- Multi-group (k >= 3): One-way / Welch ANOVA + Kruskal-Wallis + Holm posthoc ---

def multi_group_dual_track(groups: Dict[str, List[float]]) -> Dict[str, Any]:
    """One-way & Welch ANOVA (eta2) paired with Kruskal-Wallis (epsilon2 + Holm posthoc)."""
    group_names = sorted(k for k, v in groups.items() if len(v) >= 2)
    k = len(group_names)
    if k < 3:
        raise ValueError("Multi-group comparison requires >= 3 groups with >= 2 values each.")

    all_vals = []
    summaries = {}
    for name in group_names:
        vals = groups[name]
        summaries[name] = summarize_group(vals)
        all_vals.extend(vals)

    n_total = len(all_vals)
    grand_mean = _mean(all_vals)
    ss_between = sum(
        float(len(groups[g])) * ((summaries[g]["mean"] - grand_mean) ** 2)
        for g in group_names
    )
    ss_within = sum(
        sum((x - summaries[g]["mean"]) ** 2 for x in groups[g])
        for g in group_names
    )
    ss_total = ss_between + ss_within
    df_between = float(k - 1)
    df_within = float(n_total - k)
    ms_between = ss_between / df_between
    ms_within = ss_within / df_within if df_within > 0.0 else 0.0
    f_anova = (ms_between / ms_within) if ms_within > 0.0 else 0.0
    p_anova = f_sf(f_anova, df_between, df_within)
    eta2 = (ss_between / ss_total) if ss_total > 0.0 else 0.0

    # Welch ANOVA (heteroscedasticity-robust).
    weights = []
    valid_welch = True
    for g in group_names:
        v = _var_sample(groups[g])
        if v <= 0.0:
            valid_welch = False
            break
        weights.append(float(len(groups[g])) / v)

    if valid_welch:
        w_sum = sum(weights)
        x_bar_w = sum(
            weights[idx] * summaries[g]["mean"] for idx, g in enumerate(group_names)
        ) / w_sum
        num_w = sum(
            weights[idx] * ((summaries[g]["mean"] - x_bar_w) ** 2)
            for idx, g in enumerate(group_names)
        ) / float(k - 1)
        lam = (3.0 / float(k * k - 1)) * sum(
            (((1.0 - weights[idx] / w_sum) ** 2) / float(len(groups[g]) - 1))
            for idx, g in enumerate(group_names)
        )
        welch_f = num_w / (1.0 + (2.0 * float(k - 2) / 3.0) * lam)
        welch_df1 = float(k - 1)
        welch_df2 = (1.0 / lam) if lam > 0.0 else df_within
        welch_p = f_sf(welch_f, welch_df1, welch_df2)
    else:
        welch_f = f_anova
        welch_df1 = df_between
        welch_df2 = df_within
        welch_p = p_anova

    # Non-parametric: Kruskal-Wallis H with tie correction.
    ranks, tie_sizes = _average_ranks(all_vals)
    pos = 0
    r_term = 0.0
    for g in group_names:
        ng = len(groups[g])
        rg = sum(ranks[pos:pos + ng])
        r_term += (rg * rg) / float(ng)
        pos += ng
    h_raw = (12.0 / float(n_total * (n_total + 1))) * r_term - 3.0 * float(n_total + 1)
    tie_denom = float(n_total ** 3 - n_total)
    tie_num = sum(float(t) ** 3 - float(t) for t in tie_sizes)
    c_tie = 1.0 - (tie_num / tie_denom) if tie_denom > 0.0 else 1.0
    h_stat = (h_raw / c_tie) if c_tie > 0.0 else 0.0
    p_kw = chi2_sf(h_stat, float(k - 1))
    epsilon2 = max(0.0, min(1.0, h_stat / float(n_total - 1)))

    # Pairwise posthoc with Holm-Bonferroni correction.
    pair_records = []
    raw_mwu_ps = []
    raw_welch_ps = []
    for i in range(k):
        for j in range(i + 1, k):
            ga = group_names[i]
            gb = group_names[j]
            res = two_group_dual_track(ga, groups[ga], gb, groups[gb])
            pair_records.append({
                "pair": "%s vs %s" % (ga, gb),
                "group_a": ga,
                "group_b": gb,
                "welch_t": res["parametric"]["t_stat"],
                "welch_p_raw": res["parametric"]["p_value"],
                "cohens_d": res["parametric"]["cohens_d"],
                "mwu_u": res["nonparametric"]["u_stat"],
                "mwu_p_raw": res["nonparametric"]["p_value"],
                "hodges_lehmann_shift": res["nonparametric"]["hodges_lehmann_shift"],
                "rank_biserial_r": res["nonparametric"]["rank_biserial_r"],
            })
            raw_mwu_ps.append(res["nonparametric"]["p_value"])
            raw_welch_ps.append(res["parametric"]["p_value"])

    holm_mwu = holm_bonferroni(raw_mwu_ps)
    holm_welch = holm_bonferroni(raw_welch_ps)
    for idx, rec in enumerate(pair_records):
        rec["mwu_p_holm"] = holm_mwu[idx]
        rec["welch_p_holm"] = holm_welch[idx]

    return {
        "groups": group_names,
        "group_summaries": summaries,
        "n_total": n_total,
        "k_groups": k,
        "parametric": {
            "oneway_anova": {
                "f_stat": f_anova,
                "df_between": df_between,
                "df_within": df_within,
                "p_value": p_anova,
                "eta2": eta2,
            },
            "welch_anova": {
                "f_stat": welch_f,
                "df1": welch_df1,
                "df2": welch_df2,
                "p_value": welch_p,
            },
        },
        "nonparametric": {
            "kruskal_wallis": {
                "h_stat": h_stat,
                "df": float(k - 1),
                "p_value": p_kw,
                "epsilon2": epsilon2,
            },
            "pairwise_posthoc_holm": pair_records,
        },
    }


# --- Dual-track Correlations (Pearson r + Spearman rho + Fisher-z 95% CI + Holm) ---

def _fisher_z_ci(r: float, n: int) -> Tuple[float, float]:
    if n <= 3:
        return (-1.0, 1.0)
    clamped = max(-0.999999, min(0.999999, r))
    z = 0.5 * math.log((1.0 + clamped) / (1.0 - clamped))
    se = 1.0 / math.sqrt(float(n - 3))
    z_crit = 1.959963984540054
    lo = math.tanh(z - z_crit * se)
    hi = math.tanh(z + z_crit * se)
    return (lo, hi)


def _pearson_core(xs: Sequence[float], ys: Sequence[float]) -> Tuple[float, float]:
    n = len(xs)
    if n < 3:
        return 0.0, 1.0
    mx = _mean(xs)
    my = _mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0.0 or syy <= 0.0:
        return 0.0, 1.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    if abs(r) >= 1.0:
        return r, 0.0
    t_stat = r * math.sqrt(float(n - 2) / (1.0 - r * r))
    return r, t_two_sided_p(t_stat, float(n - 2))


def correlation_suite_dual_track(
    pairs: Sequence[Tuple[str, str, Sequence[float], Sequence[float]]],
) -> List[Dict[str, Any]]:
    """Compute Pearson r and Spearman rho with Fisher-z 95% CIs and Holm-Bonferroni."""
    results = []
    pearson_ps = []
    spearman_ps = []

    for x_name, y_name, xs, ys in pairs:
        n = len(xs)
        r_p, p_p = _pearson_core(xs, ys)
        p_ci_lo, p_ci_hi = _fisher_z_ci(r_p, n)

        rx, _ = _average_ranks(xs)
        ry, _ = _average_ranks(ys)
        rho_s, p_s = _pearson_core(rx, ry)
        s_ci_lo, s_ci_hi = _fisher_z_ci(rho_s, n)

        results.append({
            "x": x_name,
            "y": y_name,
            "n": n,
            "pearson": {
                "r": r_p,
                "p_raw": p_p,
                "ci95_low": p_ci_lo,
                "ci95_high": p_ci_hi,
            },
            "spearman": {
                "rho": rho_s,
                "p_raw": p_s,
                "ci95_low": s_ci_lo,
                "ci95_high": s_ci_hi,
            },
        })
        pearson_ps.append(p_p)
        spearman_ps.append(p_s)

    p_holm_pearson = holm_bonferroni(pearson_ps)
    p_holm_spearman = holm_bonferroni(spearman_ps)
    for idx, rec in enumerate(results):
        rec["pearson"]["p_holm"] = p_holm_pearson[idx]
        rec["spearman"]["p_holm"] = p_holm_spearman[idx]
    return results


# --- Pure-stdlib small matrix helpers for OLS + HC3 + Cook's D ---

def _mat_transpose(mat: Sequence[Sequence[float]]) -> List[List[float]]:
    if not mat:
        return []
    rows = len(mat)
    cols = len(mat[0])
    return [[float(mat[r][c]) for r in range(rows)] for c in range(cols)]


def _mat_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> List[List[float]]:
    m = len(a)
    k = len(a[0])
    n = len(b[0])
    out = [[0.0] * n for _ in range(m)]
    for i in range(m):
        ai = a[i]
        oi = out[i]
        for t in range(k):
            ait = ai[t]
            if ait == 0.0:
                continue
            bt = b[t]
            for j in range(n):
                oi[j] += ait * bt[j]
    return out


def _mat_inv(mat: Sequence[Sequence[float]]) -> List[List[float]]:
    """Gauss-Jordan matrix inversion with partial pivoting."""
    n = len(mat)
    aug = [
        [float(mat[i][j]) for j in range(n)] + [1.0 if i == j else 0.0 for j in range(n)]
        for i in range(n)
    ]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        pivot_val = aug[pivot_row][col]
        if abs(pivot_val) < 1e-14:
            raise ValueError("Singular design matrix encountered during OLS inversion.")
        if pivot_row != col:
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        inv_pivot = 1.0 / aug[col][col]
        aug[col] = [v * inv_pivot for v in aug[col]]
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor != 0.0:
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


def _shapiro_residual_check(residuals: Sequence[float]) -> Dict[str, Any]:
    """Run Shapiro-Wilk (SciPy) or Blom normal-scores Shapiro-Francia (stdlib)."""
    n = len(residuals)
    if n < 3:
        return {"w_stat": 1.0, "p_value": 1.0, "normal_at_0_05": True, "backend": "insufficient_n"}
    if HAS_SCIPY and _scipy_stats is not None:
        w_stat, p_val = _scipy_stats.shapiro(residuals)
        return {
            "w_stat": float(w_stat),
            "p_value": float(p_val),
            "normal_at_0_05": bool(p_val >= 0.05),
            "backend": "scipy_shapiro",
        }
    # Pure-stdlib Shapiro-Francia W' + Royston (1993) log-normal approximation.
    sr = sorted(residuals)
    m_scores = [_norm_ppf((float(i + 1) - 0.375) / (float(n) + 0.25)) for i in range(n)]
    r_corr, _ = _pearson_core(sr, m_scores)
    w_prime = max(0.0, min(1.0, r_corr * r_corr))
    if w_prime >= 0.9999999:
        p_val = 1.0
    else:
        ln_n = math.log(float(n))
        u = math.log(ln_n) - ln_n
        v = math.log(ln_n) + 2.0 / ln_n
        mu = -1.2725 + 1.0521 * u
        sigma = 1.0308 - 0.26758 * v
        z_stat = (math.log(max(1e-15, 1.0 - w_prime)) - mu) / max(1e-9, sigma)
        p_val = max(0.0, min(1.0, _norm_sf(z_stat)))
    return {
        "w_stat": w_prime,
        "p_value": p_val,
        "normal_at_0_05": bool(p_val >= 0.05),
        "backend": "stdlib_shapiro_francia",
    }


def _fit_ols_core(
    x_rows: Sequence[Sequence[float]],
    y_vals: Sequence[float],
    predictor_names: Sequence[str],
    row_ids: Sequence[str],
) -> Dict[str, Any]:
    n = len(y_vals)
    p = len(predictor_names) + 1
    if n <= p + 1:
        raise ValueError("OLS requires n > p + 1 observations (n=%d, p=%d)." % (n, p))

    x_mat = [[1.0] + [float(v) for v in row] for row in x_rows]
    xt = _mat_transpose(x_mat)
    xtx = _mat_mul(xt, x_mat)
    xtx_inv = _mat_inv(xtx)
    y_col = [[float(v)] for v in y_vals]
    xty = _mat_mul(xt, y_col)
    beta_col = _mat_mul(xtx_inv, xty)
    beta = [b[0] for b in beta_col]

    y_hat = [sum(x_mat[i][j] * beta[j] for j in range(p)) for i in range(n)]
    resid = [float(y_vals[i]) - y_hat[i] for i in range(n)]
    y_mean = _mean(y_vals)
    sse = sum(e * e for e in resid)
    sst = sum((float(y) - y_mean) ** 2 for y in y_vals)
    r2 = 1.0 - (sse / sst) if sst > 0.0 else 0.0
    df_resid = float(n - p)
    k_pred = len(predictor_names)
    adj_r2 = 1.0 - (1.0 - r2) * float(n - 1) / df_resid if df_resid > 0.0 else r2
    mse = sse / df_resid
    rmse = math.sqrt(max(0.0, mse))
    ssr = max(0.0, sst - sse)
    f_stat = ((ssr / float(k_pred)) / mse) if (k_pred > 0 and mse > 0.0) else 0.0
    f_p = f_sf(f_stat, float(k_pred), df_resid)

    # Leverage h_ii and HC3 robust sandwich covariance.
    leverages = []
    hc3_weights = []
    for i in range(n):
        xi = x_mat[i]
        # h_ii = x_i^T (X^T X)^{-1} x_i
        tmp = [sum(xtx_inv[j][c] * xi[c] for c in range(p)) for j in range(p)]
        h_ii = sum(xi[j] * tmp[j] for j in range(p))
        h_safe = min(max(h_ii, 0.0), 1.0 - 1e-10)
        leverages.append(h_safe)
        denom = (1.0 - h_safe) ** 2
        hc3_weights.append((resid[i] * resid[i]) / denom)

    meat = [[0.0] * p for _ in range(p)]
    for i in range(n):
        wi = hc3_weights[i]
        xi = x_mat[i]
        for r in range(p):
            w_xr = wi * xi[r]
            for c in range(p):
                meat[r][c] += w_xr * xi[c]
    cov_hc3 = _mat_mul(_mat_mul(xtx_inv, meat), xtx_inv)
    t_crit = t_ppf(0.975, df_resid)

    term_names = ["intercept"] + list(predictor_names)
    coefficients = []
    for j, name in enumerate(term_names):
        est = beta[j]
        se_cl = math.sqrt(max(0.0, mse * xtx_inv[j][j]))
        se_hc3 = math.sqrt(max(0.0, cov_hc3[j][j]))
        t_cl = (est / se_cl) if se_cl > 0.0 else 0.0
        p_cl = t_two_sided_p(t_cl, df_resid)
        t_hc3 = (est / se_hc3) if se_hc3 > 0.0 else 0.0
        p_hc3 = t_two_sided_p(t_hc3, df_resid)
        coefficients.append({
            "term": name,
            "estimate": est,
            "se_classical": se_cl,
            "t_classical": t_cl,
            "p_classical": p_cl,
            "ci95_classical_low": est - t_crit * se_cl,
            "ci95_classical_high": est + t_crit * se_cl,
            "se_hc3": se_hc3,
            "t_hc3": t_hc3,
            "p_hc3": p_hc3,
            "ci95_hc3_low": est - t_crit * se_hc3,
            "ci95_hc3_high": est + t_crit * se_hc3,
        })

    # Cook's distance D_i = (e_i^2 / (p * MSE)) * (h_i / (1 - h_i)^2).
    cooks_threshold = 4.0 / float(n)
    cooks_values = []
    influential = []
    for i in range(n):
        h_i = leverages[i]
        denom = float(p) * mse * ((1.0 - h_i) ** 2)
        d_i = ((resid[i] * resid[i]) * h_i / denom) if denom > 0.0 else 0.0
        cooks_values.append(d_i)
        if d_i > cooks_threshold:
            influential.append({
                "row_id": row_ids[i],
                "index": i,
                "cooks_d": d_i,
                "leverage": h_i,
                "residual": resid[i],
            })

    # Breusch-Pagan test: regress e_i^2 on X.
    e2 = [e * e for e in resid]
    e2_mean = _mean(e2)
    sst_bp = sum((u - e2_mean) ** 2 for u in e2)
    if sst_bp > 0.0:
        e2_col = [[u] for u in e2]
        beta_bp = [b[0] for b in _mat_mul(xtx_inv, _mat_mul(xt, e2_col))]
        sse_bp = sum(
            (e2[i] - sum(x_mat[i][j] * beta_bp[j] for j in range(p))) ** 2
            for i in range(n)
        )
        r2_bp = max(0.0, min(1.0, 1.0 - sse_bp / sst_bp))
        bp_lm = float(n) * r2_bp
        bp_p = chi2_sf(bp_lm, float(k_pred))
    else:
        bp_lm = 0.0
        bp_p = 1.0

    shapiro_res = _shapiro_residual_check(resid)

    return {
        "n": n,
        "k_predictors": k_pred,
        "df_resid": df_resid,
        "r2": r2,
        "adj_r2": adj_r2,
        "f_stat": f_stat,
        "f_p_value": f_p,
        "rmse": rmse,
        "coefficients": coefficients,
        "cov_hc3": cov_hc3,
        "diagnostics": {
            "shapiro_wilk": shapiro_res,
            "breusch_pagan": {
                "lm_stat": bp_lm,
                "df": float(k_pred),
                "p_value": bp_p,
                "heteroscedastic_at_0_05": bool(bp_p < 0.05),
            },
            "cooks_distance": {
                "threshold": cooks_threshold,
                "max_cooks_d": max(cooks_values) if cooks_values else 0.0,
                "influential_count": len(influential),
                "influential_points": influential,
            },
        },
        "fitted": y_hat,
        "residuals": resid,
    }


def ols_hc3_regression_with_sensitivity(
    x_rows: Sequence[Sequence[float]],
    y_vals: Sequence[float],
    predictor_names: Sequence[str],
    outcome_name: str,
    row_ids: Sequence[str],
) -> Dict[str, Any]:
    """Fit OLS + HC3 robust SE/CI + Shapiro + Breusch-Pagan + Cook's D > 4/n refit."""
    base = _fit_ols_core(x_rows, y_vals, predictor_names, row_ids)
    infl_indices = set(
        pt["index"] for pt in base["diagnostics"]["cooks_distance"]["influential_points"]
    )
    primary_slope = base["coefficients"][1]["estimate"]

    refit_summary = {
        "performed": False,
        "excluded_count": len(infl_indices),
        "excluded_row_ids": [
            pt["row_id"] for pt in base["diagnostics"]["cooks_distance"]["influential_points"]
        ],
        "refit_n": base["n"],
        "refit_r2": base["r2"],
        "refit_primary_slope": primary_slope,
        "refit_primary_slope_hc3_se": base["coefficients"][1]["se_hc3"],
        "refit_primary_slope_hc3_p": base["coefficients"][1]["p_hc3"],
        "slope_change_pct": 0.0,
        "direction_stable": True,
    }

    if infl_indices:
        keep_x = [x_rows[i] for i in range(len(y_vals)) if i not in infl_indices]
        keep_y = [y_vals[i] for i in range(len(y_vals)) if i not in infl_indices]
        keep_ids = [row_ids[i] for i in range(len(y_vals)) if i not in infl_indices]
        if len(keep_y) > len(predictor_names) + 2:
            try:
                refit = _fit_ols_core(keep_x, keep_y, predictor_names, keep_ids)
                refit_slope = refit["coefficients"][1]["estimate"]
                pct = (
                    abs(refit_slope - primary_slope) / abs(primary_slope) * 100.0
                    if abs(primary_slope) > 1e-12
                    else 0.0
                )
                refit_summary = {
                    "performed": True,
                    "excluded_count": len(infl_indices),
                    "excluded_row_ids": [
                        pt["row_id"]
                        for pt in base["diagnostics"]["cooks_distance"]["influential_points"]
                    ],
                    "refit_n": refit["n"],
                    "refit_r2": refit["r2"],
                    "refit_primary_slope": refit_slope,
                    "refit_primary_slope_hc3_se": refit["coefficients"][1]["se_hc3"],
                    "refit_primary_slope_hc3_p": refit["coefficients"][1]["p_hc3"],
                    "slope_change_pct": pct,
                    "direction_stable": (primary_slope * refit_slope) >= 0.0,
                }
            except ValueError as exc:
                refit_summary["skipped_reason"] = str(exc)

    # Drop raw per-row arrays before JSON export while keeping scalar metrics complete.
    result = {
        "outcome": outcome_name,
        "predictors": list(predictor_names),
        "n": base["n"],
        "k_predictors": base["k_predictors"],
        "df_resid": base["df_resid"],
        "r2": base["r2"],
        "adj_r2": base["adj_r2"],
        "f_stat": base["f_stat"],
        "f_p_value": base["f_p_value"],
        "rmse": base["rmse"],
        "coefficients": base["coefficients"],
        "cov_hc3": base["cov_hc3"],
        "diagnostics": base["diagnostics"],
        "cooks_d_sensitivity_refit": refit_summary,
    }
    return result


# --- Formatting & Stage 3 orchestrator ---

def format_metric_value(val: Any, kind: str = "float") -> str:
    """Canonical deterministic string formatting for metrics_registry.json."""
    if val is None:
        return "NA"
    if kind == "int":
        return str(int(val))
    if kind == "str":
        return str(val)
    if kind == "bool":
        return "true" if bool(val) else "false"
    num = float(val)
    if not math.isfinite(num):
        return "NA"
    if kind == "p":
        if num < 0.0001 and num > 0.0:
            return "%.3e" % num
        return "%.4f" % num
    if kind == "pct":
        return "%.2f%%" % num
    return "%.4f" % num


def _extract_float(row: Dict[str, str], col: str) -> Optional[float]:
    raw = str(row.get(col, "")).strip()
    if not raw:
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def run_stage3_dual_track_stats(
    cleaned_rows: Sequence[Dict[str, str]],
    quality_rows: Sequence[Dict[str, str]],
    analysis_spec: Dict[str, Any],
    cleaning_summary: Dict[str, Any],
    join_audit: Dict[str, Any],
    out_dir: Path,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run full Stage 3 dual-track stats suite and emit stats_summary + metrics_registry."""
    out_dir.mkdir(parents=True, exist_ok=True)
    quality_by_id = {r["row_id"]: r for r in quality_rows}

    group_col = str(analysis_spec["group_column"])
    outcome_col = str(analysis_spec["outcome_column"])
    predictors = list(analysis_spec.get("regression_predictors") or [])
    if not predictors:
        raise ValueError("analysis_spec requires at least one regression predictor.")
    primary_predictor = predictors[0]

    # Partition values by group for multi-group and two-group analyses.
    groups_map = {}
    for row in cleaned_rows:
        g = str(row.get(group_col, "")).strip()
        val = _extract_float(row, outcome_col)
        if g and val is not None:
            groups_map.setdefault(g, []).append(val)

    sorted_groups = sorted(g for g, vals in groups_map.items() if len(vals) >= 2)
    two_pair = analysis_spec.get("two_group_pair")
    if isinstance(two_pair, list) and len(two_pair) == 2:
        ga, gb = str(two_pair[0]), str(two_pair[1])
    elif len(sorted_groups) >= 2:
        ga, gb = sorted_groups[0], sorted_groups[1]
    else:
        raise ValueError("Insufficient groups in %r for two-group comparison." % group_col)

    two_group_res = two_group_dual_track(ga, groups_map[ga], gb, groups_map[gb])

    multi_group_res = None
    if len(sorted_groups) >= 3:
        multi_group_res = multi_group_dual_track(
            {g: groups_map[g] for g in sorted_groups}
        )

    # Correlation pairs.
    corr_spec = analysis_spec.get("correlation_pairs")
    if not corr_spec:
        corr_spec = [[primary_predictor, outcome_col]]
    corr_inputs = []
    for pair in corr_spec:
        x_col, y_col = str(pair[0]), str(pair[1])
        xs = []
        ys = []
        for row in cleaned_rows:
            xv = _extract_float(row, x_col)
            yv = _extract_float(row, y_col)
            if xv is not None and yv is not None:
                xs.append(xv)
                ys.append(yv)
        if len(xs) >= 3:
            corr_inputs.append((x_col, y_col, xs, ys))
    corr_results = correlation_suite_dual_track(corr_inputs)

    # Regression: OLS + HC3 + Diagnostics + Cook's D sensitivity.
    def _build_reg_subset(subset_rows: Sequence[Dict[str, str]]) -> Tuple[List[List[float]], List[float], List[str]]:
        x_list = []
        y_list = []
        ids = []
        for row in subset_rows:
            yv = _extract_float(row, outcome_col)
            if yv is None:
                continue
            xvals = [_extract_float(row, p) for p in predictors]
            if any(v is None for v in xvals):
                continue
            x_list.append([float(v) for v in xvals])
            y_list.append(yv)
            ids.append(row["row_id"])
        return x_list, y_list, ids

    reg_x, reg_y, reg_ids = _build_reg_subset(cleaned_rows)
    reg_res = ols_hc3_regression_with_sensitivity(
        reg_x, reg_y, predictors, outcome_col, reg_ids
    )

    # Sensitivity checks: exact duplicates removed & flagged outliers removed.
    dedup_rows = [
        r for r in cleaned_rows
        if quality_by_id.get(r["row_id"], {}).get("is_duplicate_extra") != "true"
    ]
    analysis_vars = set([outcome_col] + list(predictors))
    no_outlier_rows = []
    for r in cleaned_rows:
        qrow = quality_by_id.get(r["row_id"], {})
        out_cols = set(c for c in qrow.get("outlier_cols", "").split(";") if c)
        if not (out_cols & analysis_vars):
            no_outlier_rows.append(r)

    def _sensitivity_snapshot(label: str, subset_rows: Sequence[Dict[str, str]]) -> Dict[str, Any]:
        sx, sy, sids = _build_reg_subset(subset_rows)
        sub_groups = {}
        for row in subset_rows:
            g = str(row.get(group_col, "")).strip()
            v = _extract_float(row, outcome_col)
            if g and v is not None:
                sub_groups.setdefault(g, []).append(v)

        snap = {"label": label, "row_count": len(subset_rows)}
        if len(sy) > len(predictors) + 2:
            try:
                rsub = _fit_ols_core(sx, sy, predictors, sids)
                snap["reg_n"] = rsub["n"]
                snap["reg_slope"] = rsub["coefficients"][1]["estimate"]
                snap["reg_slope_hc3_p"] = rsub["coefficients"][1]["p_hc3"]
                snap["reg_r2"] = rsub["r2"]
                base_slope = reg_res["coefficients"][1]["estimate"]
                snap["slope_direction_stable"] = (base_slope * snap["reg_slope"]) >= 0.0
            except ValueError as exc:
                snap["reg_n"] = len(sy)
                snap["reg_skipped_reason"] = str(exc)
        if len(sub_groups.get(ga, [])) >= 2 and len(sub_groups.get(gb, [])) >= 2:
            tg = two_group_dual_track(ga, sub_groups[ga], gb, sub_groups[gb])
            snap["twogroup_welch_p"] = tg["parametric"]["p_value"]
            snap["twogroup_mwu_p"] = tg["nonparametric"]["p_value"]
            snap["twogroup_cohens_d"] = tg["parametric"]["cohens_d"]
        return snap

    sensitivity = {
        "full_retained": {
            "label": "full_retained",
            "row_count": len(cleaned_rows),
            "reg_n": reg_res["n"],
            "reg_slope": reg_res["coefficients"][1]["estimate"],
            "reg_slope_hc3_p": reg_res["coefficients"][1]["p_hc3"],
            "reg_r2": reg_res["r2"],
            "twogroup_welch_p": two_group_res["parametric"]["p_value"],
            "twogroup_mwu_p": two_group_res["nonparametric"]["p_value"],
            "twogroup_cohens_d": two_group_res["parametric"]["cohens_d"],
        },
        "dedup_exact": _sensitivity_snapshot("dedup_exact", dedup_rows),
        "no_outliers": _sensitivity_snapshot("no_outliers", no_outlier_rows),
    }

    stats_summary = {
        "backends": {
            "numpy": HAS_NUMPY,
            "scipy": HAS_SCIPY,
        },
        "analysis_spec": {
            "group_column": group_col,
            "outcome_column": outcome_col,
            "regression_predictors": predictors,
            "two_group_pair": [ga, gb],
            "correlation_pairs": [[c["x"], c["y"]] for c in corr_results],
        },
        "two_group": two_group_res,
        "multi_group": multi_group_res,
        "correlations": corr_results,
        "regression": reg_res,
        "sensitivity": sensitivity,
    }
    atomic_write_json(out_dir / "stats_summary.json", stats_summary)

    # Build canonical flat metrics_registry.json for Stage 5 programmatic hydration.
    metrics = {}

    def reg(key: str, val: Any, kind: str = "float", category: str = "general") -> None:
        metrics[key] = {
            "value": val,
            "formatted": format_metric_value(val, kind=kind),
            "kind": kind,
            "category": category,
        }

    step_cards = [s.get("observed_cardinality", "none") for s in join_audit.get("steps", [])]
    join_card_str = " -> ".join(step_cards) if step_cards else "single_table"
    ledgers = cleaning_summary.get("ledgers", {})

    reg("dataset_total_rows", len(cleaned_rows), "int", "dataset")
    reg("dataset_join_steps", len(step_cards), "int", "dataset")
    reg("dataset_join_cardinality", join_card_str, "str", "dataset")
    reg("cleaned_data_sha256", cleaning_summary.get("cleaned_csv_sha256", ""), "str", "integrity")
    reg("cleaned_data_sha256_short", str(cleaning_summary.get("cleaned_csv_sha256", ""))[:16], "str", "integrity")

    reg("qc_missing_cells", ledgers.get("missing", {}).get("cells", 0), "int", "quality")
    reg("qc_missing_rows", ledgers.get("missing", {}).get("rows", 0), "int", "quality")
    reg("qc_invalid_numeric_cells", ledgers.get("invalid_numeric", {}).get("cells", 0), "int", "quality")
    reg("qc_invalid_numeric_rows", ledgers.get("invalid_numeric", {}).get("rows", 0), "int", "quality")
    reg("qc_duplicate_groups", ledgers.get("exact_duplicate_group", {}).get("groups", 0), "int", "quality")
    reg("qc_duplicate_extra_rows", ledgers.get("exact_duplicate_group", {}).get("extra_rows", 0), "int", "quality")
    reg("qc_outlier_cells", ledgers.get("outlier", {}).get("cells", 0), "int", "quality")
    reg("qc_outlier_rows", ledgers.get("outlier", {}).get("rows", 0), "int", "quality")
    reg("qc_true_zero_cells", cleaning_summary.get("total_true_zero_cells", 0), "int", "quality")

    reg("group_column", group_col, "str", "spec")
    reg("outcome_column", outcome_col, "str", "spec")
    reg("primary_predictor", primary_predictor, "str", "spec")
    reg("twogroup_a", ga, "str", "two_group")
    reg("twogroup_b", gb, "str", "two_group")
    reg("twogroup_a_n", two_group_res["summary_a"]["n"], "int", "two_group")
    reg("twogroup_b_n", two_group_res["summary_b"]["n"], "int", "two_group")
    reg("twogroup_a_mean", two_group_res["summary_a"]["mean"], "float", "two_group")
    reg("twogroup_b_mean", two_group_res["summary_b"]["mean"], "float", "two_group")
    reg("twogroup_welch_t", two_group_res["parametric"]["t_stat"], "float", "two_group")
    reg("twogroup_welch_df", two_group_res["parametric"]["df"], "float", "two_group")
    reg("twogroup_welch_p", two_group_res["parametric"]["p_value"], "p", "two_group")
    reg("twogroup_mean_diff", two_group_res["parametric"]["mean_diff"], "float", "two_group")
    reg("twogroup_welch_ci_low", two_group_res["parametric"]["welch_ci95_low"], "float", "two_group")
    reg("twogroup_welch_ci_high", two_group_res["parametric"]["welch_ci95_high"], "float", "two_group")
    reg("twogroup_cohens_d", two_group_res["parametric"]["cohens_d"], "float", "two_group")
    reg("twogroup_mwu_u", two_group_res["nonparametric"]["u_stat"], "float", "two_group")
    reg("twogroup_mwu_p", two_group_res["nonparametric"]["p_value"], "p", "two_group")
    reg("twogroup_hl_shift", two_group_res["nonparametric"]["hodges_lehmann_shift"], "float", "two_group")
    reg("twogroup_rank_biserial_r", two_group_res["nonparametric"]["rank_biserial_r"], "float", "two_group")

    if multi_group_res is not None:
        reg("multigroup_k", multi_group_res["k_groups"], "int", "multi_group")
        reg("multigroup_n", multi_group_res["n_total"], "int", "multi_group")
        reg("multigroup_anova_f", multi_group_res["parametric"]["oneway_anova"]["f_stat"], "float", "multi_group")
        reg("multigroup_anova_p", multi_group_res["parametric"]["oneway_anova"]["p_value"], "p", "multi_group")
        reg("multigroup_eta2", multi_group_res["parametric"]["oneway_anova"]["eta2"], "float", "multi_group")
        reg("multigroup_welch_f", multi_group_res["parametric"]["welch_anova"]["f_stat"], "float", "multi_group")
        reg("multigroup_welch_p", multi_group_res["parametric"]["welch_anova"]["p_value"], "p", "multi_group")
        reg("multigroup_kw_h", multi_group_res["nonparametric"]["kruskal_wallis"]["h_stat"], "float", "multi_group")
        reg("multigroup_kw_p", multi_group_res["nonparametric"]["kruskal_wallis"]["p_value"], "p", "multi_group")
        reg("multigroup_epsilon2", multi_group_res["nonparametric"]["kruskal_wallis"]["epsilon2"], "float", "multi_group")
    else:
        for k_name in (
            "multigroup_k", "multigroup_n", "multigroup_anova_f", "multigroup_anova_p",
            "multigroup_eta2", "multigroup_welch_f", "multigroup_welch_p",
            "multigroup_kw_h", "multigroup_kw_p", "multigroup_epsilon2",
        ):
            reg(k_name, "NA", "str", "multi_group")

    if corr_results:
        c0 = corr_results[0]
        reg("corr_primary_pair", "%s vs %s" % (c0["x"], c0["y"]), "str", "correlation")
        reg("corr_primary_n", c0["n"], "int", "correlation")
        reg("corr_primary_pearson_r", c0["pearson"]["r"], "float", "correlation")
        reg("corr_primary_pearson_p_raw", c0["pearson"]["p_raw"], "p", "correlation")
        reg("corr_primary_pearson_p_holm", c0["pearson"]["p_holm"], "p", "correlation")
        reg("corr_primary_pearson_ci_low", c0["pearson"]["ci95_low"], "float", "correlation")
        reg("corr_primary_pearson_ci_high", c0["pearson"]["ci95_high"], "float", "correlation")
        reg("corr_primary_spearman_rho", c0["spearman"]["rho"], "float", "correlation")
        reg("corr_primary_spearman_p_raw", c0["spearman"]["p_raw"], "p", "correlation")
        reg("corr_primary_spearman_p_holm", c0["spearman"]["p_holm"], "p", "correlation")
        reg("corr_primary_spearman_ci_low", c0["spearman"]["ci95_low"], "float", "correlation")
        reg("corr_primary_spearman_ci_high", c0["spearman"]["ci95_high"], "float", "correlation")
        reg("corr_pair_count", len(corr_results), "int", "correlation")

    slope_coef = reg_res["coefficients"][1]
    intercept_coef = reg_res["coefficients"][0]
    diag = reg_res["diagnostics"]
    refit = reg_res["cooks_d_sensitivity_refit"]

    reg("reg_n", reg_res["n"], "int", "regression")
    reg("reg_r2", reg_res["r2"], "float", "regression")
    reg("reg_adj_r2", reg_res["adj_r2"], "float", "regression")
    reg("reg_rmse", reg_res["rmse"], "float", "regression")
    reg("reg_intercept", intercept_coef["estimate"], "float", "regression")
    reg("reg_slope", slope_coef["estimate"], "float", "regression")
    reg("reg_slope_se_classical", slope_coef["se_classical"], "float", "regression")
    reg("reg_slope_p_classical", slope_coef["p_classical"], "p", "regression")
    reg("reg_slope_ci_classical_low", slope_coef["ci95_classical_low"], "float", "regression")
    reg("reg_slope_ci_classical_high", slope_coef["ci95_classical_high"], "float", "regression")
    reg("reg_slope_se_hc3", slope_coef["se_hc3"], "float", "regression")
    reg("reg_slope_p_hc3", slope_coef["p_hc3"], "p", "regression")
    reg("reg_slope_ci_hc3_low", slope_coef["ci95_hc3_low"], "float", "regression")
    reg("reg_slope_ci_hc3_high", slope_coef["ci95_hc3_high"], "float", "regression")
    reg("reg_shapiro_w", diag["shapiro_wilk"]["w_stat"], "float", "diagnostics")
    reg("reg_shapiro_p", diag["shapiro_wilk"]["p_value"], "p", "diagnostics")
    reg("reg_shapiro_backend", diag["shapiro_wilk"]["backend"], "str", "diagnostics")
    reg("reg_bp_lm", diag["breusch_pagan"]["lm_stat"], "float", "diagnostics")
    reg("reg_bp_p", diag["breusch_pagan"]["p_value"], "p", "diagnostics")
    reg("reg_cooks_threshold", diag["cooks_distance"]["threshold"], "float", "diagnostics")
    reg("reg_cooks_max", diag["cooks_distance"]["max_cooks_d"], "float", "diagnostics")
    reg("reg_cooks_influential_n", diag["cooks_distance"]["influential_count"], "int", "diagnostics")
    reg("reg_cooks_refit_n", refit["refit_n"], "int", "sensitivity")
    reg("reg_cooks_refit_slope", refit["refit_primary_slope"], "float", "sensitivity")
    reg("reg_cooks_refit_r2", refit["refit_r2"], "float", "sensitivity")
    reg("reg_cooks_slope_change_pct", refit["slope_change_pct"], "pct", "sensitivity")

    dedup_snap = sensitivity["dedup_exact"]
    no_out_snap = sensitivity["no_outliers"]
    reg("sens_dedup_n", dedup_snap.get("reg_n", dedup_snap["row_count"]), "int", "sensitivity")
    reg("sens_dedup_slope", dedup_snap.get("reg_slope", slope_coef["estimate"]), "float", "sensitivity")
    reg("sens_no_outlier_n", no_out_snap.get("reg_n", no_out_snap["row_count"]), "int", "sensitivity")
    reg("sens_no_outlier_slope", no_out_snap.get("reg_slope", slope_coef["estimate"]), "float", "sensitivity")

    registry = {
        "schema_version": "1.0",
        "cleaned_data_sha256": cleaning_summary.get("cleaned_csv_sha256", ""),
        "metric_count": len(metrics),
        "metrics": metrics,
    }
    atomic_write_json(out_dir / "metrics_registry.json", registry)
    return stats_summary, registry
