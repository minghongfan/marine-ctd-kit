import sys; sys.dont_write_bytecode = True
"""Deterministic statistical engine for marine biogeochemistry & CTD hydrography (15 methods, stdlib + optional SciPy)."""

import math
import statistics
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from scipy import stats as _scipy_stats
    _HAS_SCIPY = True
except ImportError:
    _scipy_stats = None
    _HAS_SCIPY = False


SUPPORTED_METHODS = (
    "describe",
    "auto",
    "welch_t",
    "student_t",
    "mann_whitney",
    "anova",
    "welch_anova",
    "kruskal",
    "paired_t",
    "wilcoxon",
    "pearson",
    "spearman",
    "chi_square",
    "fisher",
    "ols",
)

UNSUPPORTED_MODEL_KEYWORDS = (
    "mixed_effects",
    "lmm",
    "glmm",
    "lmer",
    "gam",
    "gamm",
    "cox",
    "survival",
    "kaplan_meier",
    "arima",
    "sarima",
    "bayesian",
    "mcmc",
    "hierarchical",
    "sem",
    "manova",
    "logistic",
    "poisson_glm",
    "negative_binomial",
    "gee",
)


def _clean_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _round_opt(val: Optional[float], digits: int = 8) -> Optional[float]:
    f = _clean_float(val)
    if f is None:
        return None
    return round(f, digits)


# ---------------------------------------------------------------------------
# Pure-Python Special Functions & Distributions (Exact Fallback when no SciPy)
# ---------------------------------------------------------------------------

def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (Acklam rational approx + 2 Halley refinements)."""
    if p <= 0.0:
        return -38.0
    if p >= 1.0:
        return 38.0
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
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    elif p <= phigh:
        q = p - 0.5
        r = q * q
        x = (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        ) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    # Two Halley steps for full double precision
    inv_sqrt_2pi = 1.0 / math.sqrt(2.0 * math.pi)
    for _ in range(2):
        err = norm_cdf(x) - p
        pdf = inv_sqrt_2pi * math.exp(-0.5 * x * x)
        if pdf > 0.0:
            u = err / pdf
            x -= u / (1.0 + 0.5 * x * u)
    return x


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 250
    eps = 3.0e-13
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


def betainc_reg(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    bt = math.exp(log_bt) if log_bt > -700.0 else 0.0
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def gammaincc_reg(a: float, x: float) -> float:
    """Upper regularized incomplete gamma Q(a, x)."""
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return 0.0
    eps = 3.0e-13
    fpmin = 1.0e-300
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap = a
        summ = 1.0 / a
        delta = summ
        for _ in range(300):
            ap += 1.0
            delta *= x / ap
            summ += delta
            if abs(delta) < abs(summ) * eps:
                break
        log_p = -x + a * math.log(x) - gln
        p_val = summ * (math.exp(log_p) if log_p > -700.0 else 0.0)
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
    log_q = -x + a * math.log(x) - gln
    q_val = h * (math.exp(log_q) if log_q > -700.0 else 0.0)
    return max(0.0, min(1.0, q_val))


def t_sf(t_val: float, df: float, use_scipy: bool = True) -> float:
    if df <= 0.0:
        return 1.0
    if use_scipy and _HAS_SCIPY:
        return float(_scipy_stats.t.sf(t_val, df))
    if t_val < 0.0:
        return 1.0 - t_sf(-t_val, df, use_scipy=False)
    x = df / (df + t_val * t_val)
    return 0.5 * betainc_reg(0.5 * df, 0.5, x)


def t_two_sided_p(t_val: float, df: float, use_scipy: bool = True) -> float:
    return min(1.0, max(0.0, 2.0 * t_sf(abs(t_val), df, use_scipy=use_scipy)))


def t_ppf(p: float, df: float, use_scipy: bool = True) -> float:
    if df <= 0.0:
        return norm_ppf(p)
    if use_scipy and _HAS_SCIPY:
        return float(_scipy_stats.t.ppf(p, df))
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_ppf(1.0 - p, df, use_scipy=False)
    lo = 0.0
    hi = max(5.0, norm_ppf(p) * 2.0)
    while 1.0 - t_sf(hi, df, use_scipy=False) < p and hi < 1e6:
        hi *= 2.0
    for _ in range(90):
        mid = 0.5 * (lo + hi)
        if 1.0 - t_sf(mid, df, use_scipy=False) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return 0.5 * (lo + hi)


def f_sf(f_val: float, d1: float, d2: float, use_scipy: bool = True) -> float:
    if f_val <= 0.0 or d1 <= 0.0 or d2 <= 0.0:
        return 1.0
    if use_scipy and _HAS_SCIPY:
        return float(_scipy_stats.f.sf(f_val, d1, d2))
    x = d2 / (d2 + d1 * f_val)
    return max(0.0, min(1.0, betainc_reg(0.5 * d2, 0.5 * d1, x)))


def chi2_sf(x: float, df: float, use_scipy: bool = True) -> float:
    if x <= 0.0 or df <= 0.0:
        return 1.0
    if use_scipy and _HAS_SCIPY:
        return float(_scipy_stats.chi2.sf(x, df))
    return gammaincc_reg(0.5 * df, 0.5 * x)


# ---------------------------------------------------------------------------
# Pure-Python Helpers: Quantiles, Ranks, Holm-Bonferroni, Assumptions
# ---------------------------------------------------------------------------

def quantile_linear(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def assign_midranks(values: Sequence[float]) -> Tuple[List[float], List[int]]:
    """Return 1-based midranks and tie group sizes."""
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    n = len(indexed)
    ranks = [0.0] * n
    tie_sizes: List[int] = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * ((i + 1) + (j + 1))
        count = j - i + 1
        if count > 1:
            tie_sizes.append(count)
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks, tie_sizes


def holm_bonferroni(p_values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """Step-down Holm-Bonferroni family-wise error adjustment."""
    indexed = [(i, float(p)) for i, p in enumerate(p_values) if p is not None and not math.isnan(float(p))]
    m = len(indexed)
    adjusted: List[Optional[float]] = [None] * len(p_values)
    if m == 0:
        return adjusted
    indexed.sort(key=lambda kv: kv[1])
    running_max = 0.0
    for rank_idx, (orig_idx, p_raw) in enumerate(indexed):
        factor = m - rank_idx
        p_adj = min(1.0, max(running_max, p_raw * factor))
        running_max = p_adj
        adjusted[orig_idx] = p_adj
    return adjusted


def shapiro_wilk(values: Sequence[float], use_scipy: bool = True) -> Dict[str, Any]:
    """Shapiro-Wilk normality test (SciPy when available, Royston AS R94 pure-Python fallback)."""
    vals = [float(v) for v in values if _clean_float(v) is not None]
    n = len(vals)
    if n < 3:
        return {"w": None, "p_value": None, "n": n, "status": "insufficient_n"}
    if n > 5000:
        return {"w": None, "p_value": None, "n": n, "status": "n_exceeds_5000"}
    mean_v = sum(vals) / n
    ss = sum((x - mean_v) ** 2 for x in vals)
    if ss <= 1e-30:
        return {"w": 1.0, "p_value": 1.0, "n": n, "status": "zero_variance"}
    if use_scipy and _HAS_SCIPY:
        res = _scipy_stats.shapiro(vals)
        return {
            "w": _round_opt(float(res.statistic), 6),
            "p_value": _round_opt(float(res.pvalue), 8),
            "n": n,
            "status": "ok",
            "engine": "scipy",
        }
    # Pure-Python Royston AS R94 approximation
    xs = sorted(vals)
    m = [norm_ppf((i + 1 - 0.375) / (n + 0.25)) for i in range(n)]
    m_sq = sum(v * v for v in m)
    u = 1.0 / math.sqrt(float(n))
    c1 = (-2.706056, 4.434685, -2.071190, -0.147981, 0.221157, m[-1] / math.sqrt(m_sq))
    an = (((((c1[0] * u + c1[1]) * u + c1[2]) * u + c1[3]) * u + c1[4]) * u + c1[5])
    a = [0.0] * n
    a[-1] = an
    a[0] = -an
    if n <= 5:
        phi = (m_sq - 2.0 * m[-1] * m[-1]) / max(1e-12, 1.0 - 2.0 * an * an)
        for i in range(1, n - 1):
            a[i] = m[i] / math.sqrt(phi)
    else:
        c2 = (-3.582633, 5.682633, -1.752461, -0.293762, 0.042981, m[-2] / math.sqrt(m_sq))
        an1 = (((((c2[0] * u + c2[1]) * u + c2[2]) * u + c2[3]) * u + c2[4]) * u + c2[5])
        a[-2] = an1
        a[1] = -an1
        phi = (m_sq - 2.0 * m[-1] ** 2 - 2.0 * m[-2] ** 2) / max(
            1e-12, 1.0 - 2.0 * an ** 2 - 2.0 * an1 ** 2
        )
        for i in range(2, n - 2):
            a[i] = m[i] / math.sqrt(phi)
    num = sum(a[i] * xs[i] for i in range(n))
    w = min(1.0, max(0.0, (num * num) / ss))
    if n == 3:
        p = max(0.0, min(1.0, (6.0 / math.pi) * (math.asin(math.sqrt(w)) - math.asin(math.sqrt(0.75)))))
    elif n <= 11:
        y = math.log(max(1e-15, 1.0 - w))
        gamma = 0.459 * n - 2.273
        y_t = -math.log(max(1e-15, gamma - y)) if gamma > y else 10.0
        mu = -0.0006714 * (n ** 3) + 0.025054 * (n ** 2) - 0.39978 * n + 0.5440
        sigma = math.exp(-0.0020322 * (n ** 3) + 0.062767 * (n ** 2) - 0.77857 * n + 1.3822)
        z = (y_t - mu) / sigma
        p = norm_sf(z)
    else:
        ln_n = math.log(float(n))
        y = math.log(max(1e-15, 1.0 - w))
        mu = 0.0038915 * (ln_n ** 3) - 0.083751 * (ln_n ** 2) - 0.31082 * ln_n - 1.5861
        sigma = math.exp(0.0030302 * (ln_n ** 2) - 0.082676 * ln_n - 0.4803)
        z = (y - mu) / sigma
        p = norm_sf(z)
    return {
        "w": _round_opt(w, 6),
        "p_value": _round_opt(max(0.0, min(1.0, p)), 8),
        "n": n,
        "status": "ok",
        "engine": "stdlib_royston",
    }


def brown_forsythe(groups: Sequence[Sequence[float]], use_scipy: bool = True) -> Dict[str, Any]:
    """Brown-Forsythe median-centered homogeneity of variance test."""
    cleaned = [[float(x) for x in g if _clean_float(x) is not None] for g in groups]
    cleaned = [g for g in cleaned if len(g) >= 2]
    k = len(cleaned)
    n_total = sum(len(g) for g in cleaned)
    if k < 2 or n_total <= k:
        return {"f_stat": None, "df1": None, "df2": None, "p_value": None, "status": "insufficient_data"}
    z_groups = []
    for g in cleaned:
        med = statistics.median(g)
        z_groups.append([abs(x - med) for x in g])
    grand_mean = sum(sum(zg) for zg in z_groups) / float(n_total)
    ss_between = sum(len(zg) * ((sum(zg) / len(zg)) - grand_mean) ** 2 for zg in z_groups)
    ss_within = sum(
        sum((val - (sum(zg) / len(zg))) ** 2 for val in zg) for zg in z_groups
    )
    df1 = k - 1
    df2 = n_total - k
    if ss_within <= 1e-30:
        return {"f_stat": 0.0, "df1": df1, "df2": df2, "p_value": 1.0, "status": "zero_within_dispersion"}
    f_val = (ss_between / df1) / (ss_within / df2)
    p_val = f_sf(f_val, float(df1), float(df2), use_scipy=use_scipy)
    return {
        "f_stat": _round_opt(f_val, 6),
        "df1": df1,
        "df2": df2,
        "p_value": _round_opt(p_val, 8),
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Pure-Python Linear Algebra for OLS, HC3, Breusch-Pagan, Cook's D, RESET-2
# ---------------------------------------------------------------------------

def _mat_transpose(a: Sequence[Sequence[float]]) -> List[List[float]]:
    if not a:
        return []
    return [[a[r][c] for r in range(len(a))] for c in range(len(a[0]))]


def _mat_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> List[List[float]]:
    rows = len(a)
    cols = len(b[0])
    inner = len(b)
    out = [[0.0] * cols for _ in range(rows)]
    for i in range(rows):
        ai = a[i]
        for k in range(inner):
            aik = ai[k]
            if aik == 0.0:
                continue
            bk = b[k]
            for j in range(cols):
                out[i][j] += aik * bk[j]
    return out


def _mat_vec_mul(a: Sequence[Sequence[float]], v: Sequence[float]) -> List[float]:
    return [sum(row[j] * v[j] for j in range(len(v))) for row in a]


def _mat_inv(mat: Sequence[Sequence[float]]) -> Optional[List[List[float]]]:
    """Gauss-Jordan matrix inverse with partial pivoting."""
    n = len(mat)
    aug = [list(map(float, mat[i])) + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        pivot_val = aug[pivot_row][col]
        if abs(pivot_val) < 1e-14:
            return None
        if pivot_row != col:
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        inv_p = 1.0 / aug[col][col]
        aug[col] = [v * inv_p for v in aug[col]]
        for r in range(n):
            if r != col:
                factor = aug[r][col]
                if factor != 0.0:
                    aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


# ---------------------------------------------------------------------------
# 15 Statistical Methods
# ---------------------------------------------------------------------------

def _describe_vector(vals: Sequence[float], n_missing: int = 0, alpha: float = 0.05, use_scipy: bool = True) -> Dict[str, Any]:
    clean = [float(v) for v in vals if _clean_float(v) is not None]
    n = len(clean)
    if n == 0:
        return {
            "n": 0,
            "n_missing": n_missing,
            "mean": None,
            "sd": None,
            "se": None,
            "ci_low": None,
            "ci_high": None,
            "min": None,
            "q1": None,
            "median": None,
            "q3": None,
            "iqr": None,
            "max": None,
            "skewness": None,
            "kurtosis_excess": None,
            "shapiro": {"w": None, "p_value": None, "n": 0, "status": "insufficient_n"},
        }
    s_vals = sorted(clean)
    mean_v = sum(clean) / float(n)
    sd_v = math.sqrt(sum((x - mean_v) ** 2 for x in clean) / float(n - 1)) if n >= 2 else 0.0
    se_v = sd_v / math.sqrt(float(n)) if n >= 2 else None
    if n >= 2 and se_v is not None:
        t_crit = t_ppf(1.0 - alpha / 2.0, float(n - 1), use_scipy=use_scipy)
        ci_low = mean_v - t_crit * se_v
        ci_high = mean_v + t_crit * se_v
    else:
        ci_low = None
        ci_high = None
    q1 = quantile_linear(s_vals, 0.25)
    med = quantile_linear(s_vals, 0.50)
    q3 = quantile_linear(s_vals, 0.75)
    iqr = q3 - q1
    skew = None
    kurt = None
    if n >= 3 and sd_v > 1e-15:
        m3 = sum(((x - mean_v) / sd_v) ** 3 for x in clean)
        skew = (float(n) / ((n - 1) * (n - 2))) * m3
    if n >= 4 and sd_v > 1e-15:
        m4 = sum(((x - mean_v) / sd_v) ** 4 for x in clean)
        kurt = (
            (float(n * (n + 1)) / ((n - 1) * (n - 2) * (n - 3))) * m4
            - (3.0 * ((n - 1) ** 2)) / ((n - 2) * (n - 3))
        )
    return {
        "n": n,
        "n_missing": n_missing,
        "mean": _round_opt(mean_v, 6),
        "sd": _round_opt(sd_v, 6),
        "se": _round_opt(se_v, 6),
        "ci_low": _round_opt(ci_low, 6),
        "ci_high": _round_opt(ci_high, 6),
        "min": _round_opt(s_vals[0], 6),
        "q1": _round_opt(q1, 6),
        "median": _round_opt(med, 6),
        "q3": _round_opt(q3, 6),
        "iqr": _round_opt(iqr, 6),
        "max": _round_opt(s_vals[-1], 6),
        "skewness": _round_opt(skew, 6),
        "kurtosis_excess": _round_opt(kurt, 6),
        "shapiro": shapiro_wilk(clean, use_scipy=use_scipy),
    }


def _extract_groups(
    typed_rows: Sequence[Dict[str, Any]],
    outcome: str,
    group_col: str,
    group_order: Optional[Sequence[str]] = None,
) -> Tuple[List[str], Dict[str, List[float]], Dict[str, int]]:
    groups: Dict[str, List[float]] = {}
    missing_by_group: Dict[str, int] = {}
    order: List[str] = []
    for row in typed_rows:
        g = row.get(group_col)
        if g is None or str(g).strip() == "":
            continue
        gs = str(g).strip()
        if gs not in groups:
            groups[gs] = []
            missing_by_group[gs] = 0
            order.append(gs)
        val = _clean_float(row.get(outcome))
        if val is None:
            missing_by_group[gs] += 1
        else:
            groups[gs].append(val)
    if group_order:
        ordered = [str(g) for g in group_order if str(g) in groups]
        for g in order:
            if g not in ordered:
                ordered.append(g)
        order = ordered
    else:
        order = sorted(order)
    return order, groups, missing_by_group


def run_describe(
    typed_rows: Sequence[Dict[str, Any]],
    outcome: str,
    group_col: Optional[str] = None,
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    all_vals = [_clean_float(r.get(outcome)) for r in typed_rows]
    non_missing = [v for v in all_vals if v is not None]
    n_miss = len(all_vals) - len(non_missing)
    overall = _describe_vector(non_missing, n_missing=n_miss, alpha=alpha, use_scipy=use_scipy)
    by_group: Dict[str, Any] = {}
    if group_col:
        order, groups, miss_map = _extract_groups(typed_rows, outcome, group_col)
        for g in order:
            by_group[g] = _describe_vector(groups[g], n_missing=miss_map[g], alpha=alpha, use_scipy=use_scipy)
    return {
        "method": "describe",
        "outcome": outcome,
        "group": group_col,
        "overall": overall,
        "by_group": by_group,
        "p_value": None,
        "assumptions": {
            "shapiro_overall": overall["shapiro"],
            "row_independence": "unverified_from_table_alone",
        },
        "notes": [
            "Mean 95% confidence interval reflects uncertainty in the group mean, not the individual observation range."
        ],
    }


def _two_sample_effect_sizes(x1: Sequence[float], x2: Sequence[float]) -> Dict[str, Optional[float]]:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return {"cohens_d": None, "hedges_g": None, "glass_delta": None}
    m1 = sum(x1) / n1
    m2 = sum(x2) / n2
    v1 = sum((x - m1) ** 2 for x in x1) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in x2) / (n2 - 1)
    sp = math.sqrt(((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2))
    cohens_d = (m1 - m2) / sp if sp > 1e-15 else 0.0
    df = n1 + n2 - 2
    j_corr = 1.0 - 3.0 / max(1.0, (4.0 * df - 1.0))
    hedges_g = cohens_d * j_corr
    glass_delta = (m1 - m2) / math.sqrt(v2) if v2 > 1e-15 else None
    return {
        "cohens_d": _round_opt(cohens_d, 6),
        "hedges_g": _round_opt(hedges_g, 6),
        "glass_delta": _round_opt(glass_delta, 6),
    }


def run_welch_t(
    x1: Sequence[float],
    x2: Sequence[float],
    label1: str = "group_1",
    label2: str = "group_2",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return {"method": "welch_t", "status": "insufficient_data", "p_value": None}
    m1 = sum(x1) / n1
    m2 = sum(x2) / n2
    v1 = sum((x - m1) ** 2 for x in x1) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in x2) / (n2 - 1)
    diff = m1 - m2
    se_sq = v1 / n1 + v2 / n2
    if se_sq <= 1e-30:
        t_stat = 0.0
        df = float(n1 + n2 - 2)
        p_val = 1.0
        ci_lo, ci_hi = diff, diff
        se = 0.0
    else:
        se = math.sqrt(se_sq)
        t_stat = diff / se
        denom_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df = (se_sq ** 2) / denom_df if denom_df > 1e-30 else float(n1 + n2 - 2)
        p_val = t_two_sided_p(t_stat, df, use_scipy=use_scipy)
        t_crit = t_ppf(1.0 - alpha / 2.0, df, use_scipy=use_scipy)
        ci_lo = diff - t_crit * se
        ci_hi = diff + t_crit * se
    eff = _two_sample_effect_sizes(x1, x2)
    return {
        "method": "welch_t",
        "status": "ok",
        "groups": [label1, label2],
        "n": {label1: n1, label2: n2},
        "means": {label1: _round_opt(m1, 6), label2: _round_opt(m2, 6)},
        "sds": {label1: _round_opt(math.sqrt(v1), 6), label2: _round_opt(math.sqrt(v2), 6)},
        "mean_diff": _round_opt(diff, 6),
        "se_diff": _round_opt(se, 6),
        "ci_95": [_round_opt(ci_lo, 6), _round_opt(ci_hi, 6)],
        "statistic": _round_opt(t_stat, 6),
        "statistic_name": "t",
        "df": _round_opt(df, 4),
        "p_value": _round_opt(p_val, 8),
        "effect_size": eff,
        "assumptions": {
            "shapiro": {
                label1: shapiro_wilk(x1, use_scipy=use_scipy),
                label2: shapiro_wilk(x2, use_scipy=use_scipy),
            },
            "brown_forsythe": brown_forsythe([x1, x2], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
    }


def run_student_t(
    x1: Sequence[float],
    x2: Sequence[float],
    label1: str = "group_1",
    label2: str = "group_2",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return {"method": "student_t", "status": "insufficient_data", "p_value": None}
    m1 = sum(x1) / n1
    m2 = sum(x2) / n2
    v1 = sum((x - m1) ** 2 for x in x1) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in x2) / (n2 - 1)
    df = float(n1 + n2 - 2)
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df
    diff = m1 - m2
    se = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
    if se <= 1e-30:
        t_stat = 0.0
        p_val = 1.0
        ci_lo, ci_hi = diff, diff
    else:
        t_stat = diff / se
        p_val = t_two_sided_p(t_stat, df, use_scipy=use_scipy)
        t_crit = t_ppf(1.0 - alpha / 2.0, df, use_scipy=use_scipy)
        ci_lo = diff - t_crit * se
        ci_hi = diff + t_crit * se
    eff = _two_sample_effect_sizes(x1, x2)
    return {
        "method": "student_t",
        "status": "ok",
        "groups": [label1, label2],
        "n": {label1: n1, label2: n2},
        "means": {label1: _round_opt(m1, 6), label2: _round_opt(m2, 6)},
        "sds": {label1: _round_opt(math.sqrt(v1), 6), label2: _round_opt(math.sqrt(v2), 6)},
        "mean_diff": _round_opt(diff, 6),
        "se_diff": _round_opt(se, 6),
        "ci_95": [_round_opt(ci_lo, 6), _round_opt(ci_hi, 6)],
        "statistic": _round_opt(t_stat, 6),
        "statistic_name": "t",
        "df": _round_opt(df, 4),
        "p_value": _round_opt(p_val, 8),
        "effect_size": eff,
        "assumptions": {
            "shapiro": {
                label1: shapiro_wilk(x1, use_scipy=use_scipy),
                label2: shapiro_wilk(x2, use_scipy=use_scipy),
            },
            "brown_forsythe": brown_forsythe([x1, x2], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
    }


def run_mann_whitney(
    x1: Sequence[float],
    x2: Sequence[float],
    label1: str = "group_1",
    label2: str = "group_2",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    if n1 < 1 or n2 < 1:
        return {"method": "mann_whitney", "status": "insufficient_data", "p_value": None}
    combined = list(x1) + list(x2)
    ranks, tie_sizes = assign_midranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = float(n1 * n2) - u1
    # Rank-biserial correlation r = 2*U1/(n1*n2) - 1 = 1 - 2*U2/(n1*n2)
    rank_biserial = (2.0 * u1) / float(n1 * n2) - 1.0

    # Hodges-Lehmann location shift (exact when n1*n2 <= 250000)
    diffs = sorted(a - b for a in x1 for b in x2)
    hl_shift = statistics.median(diffs)
    z_crit = norm_ppf(1.0 - alpha / 2.0)
    mean_u = 0.5 * n1 * n2
    sd_u = math.sqrt(n1 * n2 * (n1 + n2 + 1.0) / 12.0)
    k_lo = max(0, int(math.floor(mean_u - z_crit * sd_u - 0.5)))
    k_hi = min(len(diffs) - 1, int(math.ceil(mean_u + z_crit * sd_u + 0.5)) - 1)
    if k_hi < k_lo:
        k_hi = k_lo
    hl_ci = [diffs[k_lo], diffs[k_hi]]

    if use_scipy and _HAS_SCIPY:
        res = _scipy_stats.mannwhitneyu(x1, x2, alternative="two-sided", method="auto")
        p_val = float(res.pvalue)
        u_stat = float(res.statistic)
    else:
        n_tot = n1 + n2
        tie_term = sum((t ** 3 - t) for t in tie_sizes)
        var_u = (n1 * n2 / 12.0) * (
            (n_tot + 1.0) - (tie_term / float(n_tot * (n_tot - 1)) if n_tot > 1 else 0.0)
        )
        u_stat = u1
        if var_u <= 1e-30:
            p_val = 1.0
        else:
            z_val = (abs(u1 - mean_u) - 0.5) / math.sqrt(var_u)
            p_val = min(1.0, max(0.0, 2.0 * norm_sf(max(0.0, z_val))))

    return {
        "method": "mann_whitney",
        "status": "ok",
        "groups": [label1, label2],
        "n": {label1: n1, label2: n2},
        "medians": {label1: _round_opt(statistics.median(x1), 6), label2: _round_opt(statistics.median(x2), 6)},
        "statistic": _round_opt(u_stat, 4),
        "statistic_name": "U",
        "u1": _round_opt(u1, 4),
        "u2": _round_opt(u2, 4),
        "p_value": _round_opt(p_val, 8),
        "hodges_lehmann_shift": _round_opt(hl_shift, 6),
        "hodges_lehmann_ci_95": [_round_opt(hl_ci[0], 6), _round_opt(hl_ci[1], 6)],
        "effect_size": {
            "rank_biserial_r": _round_opt(rank_biserial, 6),
            "hodges_lehmann_shift": _round_opt(hl_shift, 6),
        },
        "assumptions": {
            "shapiro": {
                label1: shapiro_wilk(x1, use_scipy=use_scipy),
                label2: shapiro_wilk(x2, use_scipy=use_scipy),
            },
            "brown_forsythe": brown_forsythe([x1, x2], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
        "notes": [
            "Mann-Whitney U tests stochastic dominance / rank shift, not strictly equality of medians unless group distributions share the same shape."
        ],
    }


def run_anova(
    group_order: Sequence[str],
    groups: Dict[str, List[float]],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    valid_labels = [g for g in group_order if len(groups.get(g, [])) >= 2]
    k = len(valid_labels)
    all_vals = [x for g in valid_labels for x in groups[g]]
    n_tot = len(all_vals)
    if k < 2 or n_tot <= k:
        return {"method": "anova", "status": "insufficient_data", "p_value": None, "posthoc": []}
    grand_mean = sum(all_vals) / float(n_tot)
    ss_between = sum(
        len(groups[g]) * ((sum(groups[g]) / len(groups[g])) - grand_mean) ** 2
        for g in valid_labels
    )
    residuals: List[float] = []
    ss_within = 0.0
    for g in valid_labels:
        gm = sum(groups[g]) / len(groups[g])
        for x in groups[g]:
            r = x - gm
            residuals.append(r)
            ss_within += r * r
    ss_total = ss_between + ss_within
    df1 = k - 1
    df2 = n_tot - k
    ms_between = ss_between / df1
    ms_within = ss_within / df2
    if ms_within <= 1e-30:
        f_stat = 0.0
        p_val = 1.0
    else:
        f_stat = ms_between / ms_within
        p_val = f_sf(f_stat, float(df1), float(df2), use_scipy=use_scipy)
    eta_sq = ss_between / ss_total if ss_total > 1e-30 else 0.0
    omega_sq = max(0.0, (ss_between - df1 * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 1e-30 else 0.0

    posthoc: List[Dict[str, Any]] = []
    if k >= 3:
        raw_p: List[Optional[float]] = []
        pairs: List[Tuple[str, str, Dict[str, Any]]] = []
        for i in range(k):
            for j in range(i + 1, k):
                g1, g2 = valid_labels[i], valid_labels[j]
                res_pair = run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                pairs.append((g1, g2, res_pair))
                raw_p.append(res_pair.get("p_value"))
        adj_p = holm_bonferroni(raw_p)
        for (g1, g2, res_pair), p_adj in zip(pairs, adj_p):
            posthoc.append(
                {
                    "group_1": g1,
                    "group_2": g2,
                    "test": "pairwise_welch_t_holm",
                    "statistic": res_pair.get("statistic"),
                    "estimate": res_pair.get("mean_diff"),
                    "p_raw": res_pair.get("p_value"),
                    "p_holm": _round_opt(p_adj, 8),
                    "effect_size": res_pair.get("effect_size", {}).get("hedges_g"),
                    "effect_metric": "hedges_g",
                }
            )

    return {
        "method": "anova",
        "status": "ok",
        "groups": valid_labels,
        "k": k,
        "n_total": n_tot,
        "statistic": _round_opt(f_stat, 6),
        "statistic_name": "F",
        "df_between": df1,
        "df_within": df2,
        "p_value": _round_opt(p_val, 8),
        "effect_size": {
            "eta_squared": _round_opt(eta_sq, 6),
            "omega_squared": _round_opt(omega_sq, 6),
        },
        "posthoc": posthoc,
        "assumptions": {
            "shapiro_residuals": shapiro_wilk(residuals, use_scipy=use_scipy),
            "shapiro_by_group": {g: shapiro_wilk(groups[g], use_scipy=use_scipy) for g in valid_labels},
            "brown_forsythe": brown_forsythe([groups[g] for g in valid_labels], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
    }


def run_welch_anova(
    group_order: Sequence[str],
    groups: Dict[str, List[float]],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    valid_labels = [g for g in group_order if len(groups.get(g, [])) >= 2]
    k = len(valid_labels)
    if k < 2:
        return {"method": "welch_anova", "status": "insufficient_data", "p_value": None, "posthoc": []}
    weights: List[float] = []
    means: List[float] = []
    ns: List[int] = []
    all_vals: List[float] = []
    residuals: List[float] = []
    for g in valid_labels:
        vals = groups[g]
        all_vals.extend(vals)
        ng = len(vals)
        mg = sum(vals) / ng
        vg = sum((x - mg) ** 2 for x in vals) / (ng - 1)
        residuals.extend([x - mg for x in vals])
        if vg <= 1e-30:
            return {"method": "welch_anova", "status": "zero_group_variance", "p_value": None, "posthoc": []}
        weights.append(ng / vg)
        means.append(mg)
        ns.append(ng)
    w_sum = sum(weights)
    w_mean = sum(w * m for w, m in zip(weights, means)) / w_sum
    df1 = k - 1
    num = sum(w * ((m - w_mean) ** 2) for w, m in zip(weights, means)) / df1
    lam = sum(((1.0 - w / w_sum) ** 2) / (n - 1) for w, n in zip(weights, ns))
    denom = 1.0 + (2.0 * (k - 2) / (k * k - 1.0)) * lam
    f_welch = num / denom
    df2 = (k * k - 1.0) / (3.0 * lam) if lam > 1e-30 else float(sum(ns) - k)
    p_val = f_sf(f_welch, float(df1), float(df2), use_scipy=use_scipy)

    # Approximate omega-squared from Welch F (Albers & Lakens / Kirk approx)
    n_tot = sum(ns)
    est_omega_sq = max(0.0, (df1 * (f_welch - 1.0)) / (df1 * (f_welch - 1.0) + n_tot))

    posthoc: List[Dict[str, Any]] = []
    if k >= 3:
        raw_p: List[Optional[float]] = []
        pairs: List[Tuple[str, str, Dict[str, Any]]] = []
        for i in range(k):
            for j in range(i + 1, k):
                g1, g2 = valid_labels[i], valid_labels[j]
                res_pair = run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                pairs.append((g1, g2, res_pair))
                raw_p.append(res_pair.get("p_value"))
        adj_p = holm_bonferroni(raw_p)
        for (g1, g2, res_pair), p_adj in zip(pairs, adj_p):
            posthoc.append(
                {
                    "group_1": g1,
                    "group_2": g2,
                    "test": "pairwise_welch_t_holm",
                    "statistic": res_pair.get("statistic"),
                    "estimate": res_pair.get("mean_diff"),
                    "p_raw": res_pair.get("p_value"),
                    "p_holm": _round_opt(p_adj, 8),
                    "effect_size": res_pair.get("effect_size", {}).get("hedges_g"),
                    "effect_metric": "hedges_g",
                }
            )

    return {
        "method": "welch_anova",
        "status": "ok",
        "groups": valid_labels,
        "k": k,
        "n_total": n_tot,
        "statistic": _round_opt(f_welch, 6),
        "statistic_name": "F_welch",
        "df_between": df1,
        "df_within": _round_opt(df2, 4),
        "p_value": _round_opt(p_val, 8),
        "effect_size": {
            "est_omega_squared": _round_opt(est_omega_sq, 6),
        },
        "posthoc": posthoc,
        "assumptions": {
            "shapiro_residuals": shapiro_wilk(residuals, use_scipy=use_scipy),
            "shapiro_by_group": {g: shapiro_wilk(groups[g], use_scipy=use_scipy) for g in valid_labels},
            "brown_forsythe": brown_forsythe([groups[g] for g in valid_labels], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
    }


def run_kruskal(
    group_order: Sequence[str],
    groups: Dict[str, List[float]],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    valid_labels = [g for g in group_order if len(groups.get(g, [])) >= 1]
    k = len(valid_labels)
    combined: List[float] = []
    slices: List[Tuple[str, int, int]] = []
    for g in valid_labels:
        start = len(combined)
        combined.extend(groups[g])
        slices.append((g, start, len(combined)))
    n_tot = len(combined)
    if k < 2 or n_tot <= k:
        return {"method": "kruskal", "status": "insufficient_data", "p_value": None, "posthoc": []}
    ranks, tie_sizes = assign_midranks(combined)
    sum_r2_over_n = 0.0
    for _, s, e in slices:
        ng = e - s
        rg = sum(ranks[s:e])
        sum_r2_over_n += (rg * rg) / float(ng)
    h_raw = (12.0 / (n_tot * (n_tot + 1.0))) * sum_r2_over_n - 3.0 * (n_tot + 1.0)
    tie_denom = float(n_tot ** 3 - n_tot)
    tie_corr = 1.0 - (sum(t ** 3 - t for t in tie_sizes) / tie_denom) if tie_denom > 0 else 1.0
    h_stat = h_raw / tie_corr if tie_corr > 1e-15 else 0.0
    df = k - 1
    p_val = chi2_sf(h_stat, float(df), use_scipy=use_scipy)
    eta_sq_h = max(0.0, (h_stat - k + 1.0) / float(n_tot - k)) if n_tot > k else 0.0
    epsilon_sq = h_stat / ((n_tot * n_tot - 1.0) / (n_tot + 1.0)) if n_tot > 1 else 0.0

    posthoc: List[Dict[str, Any]] = []
    if k >= 3:
        raw_p: List[Optional[float]] = []
        pairs: List[Tuple[str, str, Dict[str, Any]]] = []
        for i in range(k):
            for j in range(i + 1, k):
                g1, g2 = valid_labels[i], valid_labels[j]
                res_pair = run_mann_whitney(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                pairs.append((g1, g2, res_pair))
                raw_p.append(res_pair.get("p_value"))
        adj_p = holm_bonferroni(raw_p)
        for (g1, g2, res_pair), p_adj in zip(pairs, adj_p):
            posthoc.append(
                {
                    "group_1": g1,
                    "group_2": g2,
                    "test": "pairwise_mann_whitney_holm",
                    "statistic": res_pair.get("statistic"),
                    "estimate": res_pair.get("hodges_lehmann_shift"),
                    "p_raw": res_pair.get("p_value"),
                    "p_holm": _round_opt(p_adj, 8),
                    "effect_size": res_pair.get("effect_size", {}).get("rank_biserial_r"),
                    "effect_metric": "rank_biserial_r",
                }
            )

    return {
        "method": "kruskal",
        "status": "ok",
        "groups": valid_labels,
        "k": k,
        "n_total": n_tot,
        "statistic": _round_opt(h_stat, 6),
        "statistic_name": "H",
        "df": df,
        "p_value": _round_opt(p_val, 8),
        "effect_size": {
            "eta_squared_h": _round_opt(eta_sq_h, 6),
            "epsilon_squared": _round_opt(epsilon_sq, 6),
        },
        "posthoc": posthoc,
        "assumptions": {
            "shapiro_by_group": {g: shapiro_wilk(groups[g], use_scipy=use_scipy) for g in valid_labels},
            "brown_forsythe": brown_forsythe([groups[g] for g in valid_labels], use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
        "notes": [
            "Kruskal-Wallis tests equality of mean ranks / stochastic dominance across groups, not automatically medians unless group distributions share the same shape."
        ],
    }


def _extract_paired(
    typed_rows: Sequence[Dict[str, Any]],
    col_a: str,
    col_b: str,
) -> Tuple[List[float], List[float], List[float]]:
    xa: List[float] = []
    xb: List[float] = []
    diffs: List[float] = []
    for row in typed_rows:
        a = _clean_float(row.get(col_a))
        b = _clean_float(row.get(col_b))
        if a is not None and b is not None:
            xa.append(a)
            xb.append(b)
            diffs.append(a - b)
    return xa, xb, diffs


def run_paired_t(
    xa: Sequence[float],
    xb: Sequence[float],
    col_a: str = "a",
    col_b: str = "b",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    diffs = [a - b for a, b in zip(xa, xb)]
    n = len(diffs)
    if n < 2:
        return {"method": "paired_t", "status": "insufficient_data", "p_value": None}
    mean_d = sum(diffs) / float(n)
    sd_d = math.sqrt(sum((d - mean_d) ** 2 for d in diffs) / float(n - 1))
    se_d = sd_d / math.sqrt(float(n))
    df = float(n - 1)
    if se_d <= 1e-30:
        t_stat = 0.0
        p_val = 1.0
        ci_lo, ci_hi = mean_d, mean_d
        cohens_dz = 0.0
    else:
        t_stat = mean_d / se_d
        p_val = t_two_sided_p(t_stat, df, use_scipy=use_scipy)
        t_crit = t_ppf(1.0 - alpha / 2.0, df, use_scipy=use_scipy)
        ci_lo = mean_d - t_crit * se_d
        ci_hi = mean_d + t_crit * se_d
        cohens_dz = mean_d / sd_d
    j_corr = 1.0 - 3.0 / max(1.0, (4.0 * df - 1.0))
    return {
        "method": "paired_t",
        "status": "ok",
        "pair": [col_a, col_b],
        "n_pairs": n,
        "mean_diff": _round_opt(mean_d, 6),
        "sd_diff": _round_opt(sd_d, 6),
        "se_diff": _round_opt(se_d, 6),
        "ci_95": [_round_opt(ci_lo, 6), _round_opt(ci_hi, 6)],
        "statistic": _round_opt(t_stat, 6),
        "statistic_name": "t",
        "df": int(df),
        "p_value": _round_opt(p_val, 8),
        "effect_size": {
            "cohens_dz": _round_opt(cohens_dz, 6),
            "hedges_gz": _round_opt(cohens_dz * j_corr, 6),
        },
        "assumptions": {
            "shapiro_differences": shapiro_wilk(diffs, use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
    }


def run_wilcoxon(
    xa: Sequence[float],
    xb: Sequence[float],
    col_a: str = "a",
    col_b: str = "b",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    diffs = [a - b for a, b in zip(xa, xb)]
    nonzero = [d for d in diffs if d != 0.0]
    n_pairs = len(diffs)
    n_nz = len(nonzero)
    if n_nz < 1:
        return {
            "method": "wilcoxon",
            "status": "all_zero_differences",
            "pair": [col_a, col_b],
            "n_pairs": n_pairs,
            "n_nonzero": 0,
            "p_value": 1.0,
            "effect_size": {"matched_rank_biserial_r": 0.0, "hodges_lehmann_pseudomedian": 0.0},
            "assumptions": {"row_independence": "unverified_from_table_alone"},
        }
    abs_d = [abs(d) for d in nonzero]
    ranks, tie_sizes = assign_midranks(abs_d)
    w_plus = sum(r for r, d in zip(ranks, nonzero) if d > 0.0)
    w_minus = sum(r for r, d in zip(ranks, nonzero) if d < 0.0)
    w_min = min(w_plus, w_minus)
    total_rank_sum = w_plus + w_minus
    matched_r_rb = (w_plus - w_minus) / total_rank_sum if total_rank_sum > 0 else 0.0

    # Hodges-Lehmann pseudomedian via Walsh averages (d_i + d_j)/2 for i <= j
    walsh = sorted(
        0.5 * (nonzero[i] + nonzero[j])
        for i in range(n_nz)
        for j in range(i, n_nz)
    )
    hl_pseudo = statistics.median(walsh)
    z_crit = norm_ppf(1.0 - alpha / 2.0)
    mean_w = n_nz * (n_nz + 1.0) / 4.0
    sd_w = math.sqrt(n_nz * (n_nz + 1.0) * (2.0 * n_nz + 1.0) / 24.0)
    idx_lo = max(0, int(math.floor(mean_w - z_crit * sd_w - 0.5)))
    idx_hi = min(len(walsh) - 1, int(math.ceil(mean_w + z_crit * sd_w + 0.5)) - 1)
    if idx_hi < idx_lo:
        idx_hi = idx_lo
    hl_ci = [walsh[idx_lo], walsh[idx_hi]]

    if use_scipy and _HAS_SCIPY:
        res = _scipy_stats.wilcoxon(nonzero, alternative="two-sided", method="auto")
        p_val = float(res.pvalue)
    else:
        tie_corr = sum((t ** 3 - t) for t in tie_sizes) / 48.0
        var_w = (n_nz * (n_nz + 1.0) * (2.0 * n_nz + 1.0) / 24.0) - tie_corr
        if var_w <= 1e-30:
            p_val = 1.0
        else:
            z_val = (abs(w_plus - mean_w) - 0.5) / math.sqrt(var_w)
            p_val = min(1.0, max(0.0, 2.0 * norm_sf(max(0.0, z_val))))

    return {
        "method": "wilcoxon",
        "status": "ok",
        "pair": [col_a, col_b],
        "n_pairs": n_pairs,
        "n_nonzero": n_nz,
        "statistic": _round_opt(w_min, 4),
        "statistic_name": "W",
        "w_plus": _round_opt(w_plus, 4),
        "w_minus": _round_opt(w_minus, 4),
        "p_value": _round_opt(p_val, 8),
        "hodges_lehmann_pseudomedian": _round_opt(hl_pseudo, 6),
        "hodges_lehmann_ci_95": [_round_opt(hl_ci[0], 6), _round_opt(hl_ci[1], 6)],
        "effect_size": {
            "matched_rank_biserial_r": _round_opt(matched_r_rb, 6),
            "hodges_lehmann_pseudomedian": _round_opt(hl_pseudo, 6),
        },
        "assumptions": {
            "shapiro_differences": shapiro_wilk(diffs, use_scipy=use_scipy),
            "row_independence": "unverified_from_table_alone",
        },
        "notes": [
            "Wilcoxon signed-rank tests symmetry of paired differences around zero (pseudomedian), not strictly the sample median difference if differences are asymmetric."
        ],
    }


def _single_correlation(
    xs: Sequence[float],
    ys: Sequence[float],
    method: str,
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    n = len(xs)
    if n < 3:
        return {"n": n, "r": None, "p_value": None, "ci_95": [None, None], "status": "insufficient_data"}
    if method == "spearman":
        x_use, _ = assign_midranks(xs)
        y_use, _ = assign_midranks(ys)
    else:
        x_use = list(xs)
        y_use = list(ys)
    mx = sum(x_use) / float(n)
    my = sum(y_use) / float(n)
    sxx = sum((a - mx) ** 2 for a in x_use)
    syy = sum((b - my) ** 2 for b in y_use)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x_use, y_use))
    if sxx <= 1e-30 or syy <= 1e-30:
        return {"n": n, "r": 0.0, "r_squared": 0.0, "p_value": 1.0, "ci_95": [None, None], "status": "zero_variance"}
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    df = n - 2
    if abs(r) >= 1.0 - 1e-15:
        t_stat = float("inf")
        p_val = 0.0
    else:
        t_stat = r * math.sqrt(df / (1.0 - r * r))
        p_val = t_two_sided_p(t_stat, float(df), use_scipy=use_scipy)
    # Fisher-z CI
    if n > 3 and abs(r) < 1.0 - 1e-12:
        z_r = math.atanh(r)
        se_z = 1.0 / math.sqrt(float(n - 3))
        z_crit = norm_ppf(1.0 - alpha / 2.0)
        ci_lo = math.tanh(z_r - z_crit * se_z)
        ci_hi = math.tanh(z_r + z_crit * se_z)
    else:
        ci_lo, ci_hi = None, None
    return {
        "n": n,
        "r": _round_opt(r, 6),
        "r_squared": _round_opt(r * r, 6),
        "t_stat": _round_opt(t_stat, 6) if not math.isinf(t_stat) else None,
        "df": df,
        "p_value": _round_opt(p_val, 8),
        "ci_95": [_round_opt(ci_lo, 6), _round_opt(ci_hi, 6)],
        "ci_method": "fisher_z",
        "status": "ok",
    }


def run_correlation(
    typed_rows: Sequence[Dict[str, Any]],
    pairs: Sequence[Tuple[str, str]],
    method: str = "pearson",
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    pair_results: List[Dict[str, Any]] = []
    raw_ps: List[Optional[float]] = []
    shapiro_map: Dict[str, Any] = {}
    for col_x, col_y in pairs:
        xs: List[float] = []
        ys: List[float] = []
        for r in typed_rows:
            vx = _clean_float(r.get(col_x))
            vy = _clean_float(r.get(col_y))
            if vx is not None and vy is not None:
                xs.append(vx)
                ys.append(vy)
        res = _single_correlation(xs, ys, method=method, alpha=alpha, use_scipy=use_scipy)
        res["x"] = col_x
        res["y"] = col_y
        pair_results.append(res)
        raw_ps.append(res.get("p_value"))
        if col_x not in shapiro_map:
            shapiro_map[col_x] = shapiro_wilk(xs, use_scipy=use_scipy)
        if col_y not in shapiro_map:
            shapiro_map[col_y] = shapiro_wilk(ys, use_scipy=use_scipy)

    adj_ps = holm_bonferroni(raw_ps)
    for rec, p_adj in zip(pair_results, adj_ps):
        rec["p_holm"] = _round_opt(p_adj, 8)

    primary_pair = pair_results[0] if pair_results else {}
    return {
        "method": method,
        "status": "ok" if pair_results else "insufficient_data",
        "n_pairs_tested": len(pair_results),
        "family_adjustment": "holm_bonferroni" if len(pair_results) > 1 else "none_single_pair",
        "pairs": pair_results,
        "statistic": primary_pair.get("r"),
        "statistic_name": "rho" if method == "spearman" else "r",
        "p_value": primary_pair.get("p_value"),
        "p_holm": primary_pair.get("p_holm"),
        "ci_95": primary_pair.get("ci_95"),
        "effect_size": {
            "r" if method == "pearson" else "rho": primary_pair.get("r"),
            "r_squared": primary_pair.get("r_squared"),
        },
        "assumptions": {
            "shapiro": shapiro_map,
            "row_independence": "unverified_from_table_alone",
        },
        "notes": [
            "Observed correlation quantifies statistical association only and does not establish causal direction."
        ],
    }


def _build_contingency_table(
    typed_rows: Sequence[Dict[str, Any]],
    row_col: str,
    col_col: str,
    row_levels: Optional[Sequence[str]] = None,
    col_levels: Optional[Sequence[str]] = None,
) -> Tuple[List[str], List[str], List[List[int]]]:
    r_set: List[str] = []
    c_set: List[str] = []
    counts: Dict[Tuple[str, str], int] = {}
    for row in typed_rows:
        rv = row.get(row_col)
        cv = row.get(col_col)
        if rv is None or cv is None:
            continue
        rs = str(rv).strip()
        cs = str(cv).strip()
        if rs == "" or cs == "":
            continue
        if rs not in r_set:
            r_set.append(rs)
        if cs not in c_set:
            c_set.append(cs)
        counts[(rs, cs)] = counts.get((rs, cs), 0) + 1
    r_order = list(row_levels) if row_levels else sorted(r_set)
    c_order = list(col_levels) if col_levels else sorted(c_set)
    matrix = [[counts.get((r, c), 0) for c in c_order] for r in r_order]
    return r_order, c_order, matrix


def run_chi_square(
    row_levels: Sequence[str],
    col_levels: Sequence[str],
    table: Sequence[Sequence[int]],
    use_scipy: bool = True,
) -> Dict[str, Any]:
    r = len(table)
    c = len(table[0]) if r > 0 else 0
    if r < 2 or c < 2:
        return {"method": "chi_square", "status": "insufficient_dimensions", "p_value": None}
    row_sums = [sum(row) for row in table]
    col_sums = [sum(table[i][j] for i in range(r)) for j in range(c)]
    n_tot = sum(row_sums)
    if n_tot == 0 or any(rs == 0 for rs in row_sums) or any(cs == 0 for cs in col_sums):
        return {"method": "chi_square", "status": "zero_marginal", "p_value": None}

    expected = [[(row_sums[i] * col_sums[j]) / float(n_tot) for j in range(c)] for i in range(r)]
    chi2_stat = 0.0
    min_exp = float("inf")
    cells_lt_5 = 0
    total_cells = r * c
    for i in range(r):
        for j in range(c):
            e_ij = expected[i][j]
            if e_ij < min_exp:
                min_exp = e_ij
            if e_ij < 5.0:
                cells_lt_5 += 1
            chi2_stat += ((table[i][j] - e_ij) ** 2) / e_ij
    df = (r - 1) * (c - 1)
    p_val = chi2_sf(chi2_stat, float(df), use_scipy=use_scipy)
    min_dim = min(r - 1, c - 1)
    cramers_v = math.sqrt(chi2_stat / (n_tot * min_dim)) if (n_tot * min_dim) > 0 else 0.0
    # Bergsma (2013) bias-corrected Cramer's V
    phi2_corr = max(0.0, (chi2_stat / float(n_tot)) - ((c - 1.0) * (r - 1.0)) / max(1.0, float(n_tot - 1)))
    r_corr = r - ((r - 1.0) ** 2) / max(1.0, float(n_tot - 1))
    c_corr = c - ((c - 1.0) ** 2) / max(1.0, float(n_tot - 1))
    denom_corr = min(r_corr - 1.0, c_corr - 1.0)
    cramers_v_corrected = math.sqrt(phi2_corr / denom_corr) if denom_corr > 1e-12 else 0.0

    yates_p = None
    if r == 2 and c == 2:
        chi2_yates = sum(
            (max(0.0, abs(table[i][j] - expected[i][j]) - 0.5) ** 2) / expected[i][j]
            for i in range(2)
            for j in range(2)
        )
        yates_p = chi2_sf(chi2_yates, 1.0, use_scipy=use_scipy)

    warnings: List[str] = []
    if cells_lt_5 > 0:
        warnings.append(
            "Expected cell count below 5 in %d/%d cells (min expected = %.3f); asymptotic chi-square approximation may be inaccurate%s."
            % (cells_lt_5, total_cells, min_exp, " (consider Fisher's exact test for 2x2)" if (r == 2 and c == 2) else "")
        )

    return {
        "method": "chi_square",
        "status": "ok",
        "shape": "%dx%d" % (r, c),
        "row_levels": list(row_levels),
        "col_levels": list(col_levels),
        "observed": [list(map(int, row)) for row in table],
        "expected": [[_round_opt(val, 4) for val in row] for row in expected],
        "n_total": int(n_tot),
        "statistic": _round_opt(chi2_stat, 6),
        "statistic_name": "chi2",
        "df": df,
        "p_value": _round_opt(p_val, 8),
        "yates_p_value": _round_opt(yates_p, 8) if yates_p is not None else None,
        "effect_size": {
            "cramers_v": _round_opt(cramers_v, 6),
            "cramers_v_bias_corrected": _round_opt(cramers_v_corrected, 6),
        },
        "assumptions": {
            "expected_cell_counts": {
                "min_expected": _round_opt(min_exp, 4),
                "cells_below_5": cells_lt_5,
                "total_cells": total_cells,
                "pct_below_5": _round_opt(100.0 * cells_lt_5 / total_cells, 2),
                "warning_triggered": cells_lt_5 > 0,
            },
            "row_independence": "unverified_from_table_alone",
        },
        "warnings": warnings,
    }


def _wilson_ci(k: int, n: int, z: float) -> Tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = float(k) / float(n)
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z * z) / (4.0 * n * n))
    return max(0.0, center - half), min(1.0, center + half)


def _log_comb(n: int, k: int) -> float:
    if k < 0 or k > n:
        return float("-inf")
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def _noncentral_hypergeom_probs(a_vals: Sequence[int], r1: int, r2: int, c1: int, log_theta: float) -> List[float]:
    log_weights = [_log_comb(r1, k) + _log_comb(r2, c1 - k) + k * log_theta for k in a_vals]
    m = max(log_weights)
    exps = [math.exp(lw - m) for lw in log_weights]
    s = sum(exps)
    return [e / s for e in exps]


def _conditional_or_mle_and_ci(
    a: int, b: int, c: int, d: int, alpha: float = 0.05
) -> Tuple[Optional[float], Optional[float], Optional[float], bool]:
    r1 = a + b
    r2 = c + d
    c1 = a + c
    c2 = b + d
    lo = max(0, r1 - c2)
    hi = min(r1, c1)
    support = list(range(lo, hi + 1))
    if len(support) <= 1:
        return None, None, None, False

    def _mean_a(lt: float) -> float:
        probs = _noncentral_hypergeom_probs(support, r1, r2, c1, lt)
        return sum(k * p for k, p in zip(support, probs))

    def _p_ge_a(lt: float) -> float:
        probs = _noncentral_hypergeom_probs(support, r1, r2, c1, lt)
        return sum(p for k, p in zip(support, probs) if k >= a)

    def _p_le_a(lt: float) -> float:
        probs = _noncentral_hypergeom_probs(support, r1, r2, c1, lt)
        return sum(p for k, p in zip(support, probs) if k <= a)

    def _bisect_monotone(fn: Any, target: float, increasing: bool) -> float:
        left, right = -35.0, 35.0
        for _ in range(90):
            mid = 0.5 * (left + right)
            val = fn(mid)
            if increasing:
                if val < target:
                    left = mid
                else:
                    right = mid
            else:
                if val > target:
                    left = mid
                else:
                    right = mid
            if right - left < 1e-10:
                break
        return 0.5 * (left + right)

    if a == lo:
        cmle: Optional[float] = 0.0
    elif a == hi:
        cmle = None
    else:
        cmle = math.exp(_bisect_monotone(_mean_a, float(a), increasing=True))

    if a == lo:
        ci_low: Optional[float] = 0.0
    else:
        ci_low = math.exp(_bisect_monotone(_p_ge_a, alpha / 2.0, increasing=True))

    upper_unbounded = False
    if a == hi:
        ci_high: Optional[float] = None
        upper_unbounded = True
    else:
        ci_high = math.exp(_bisect_monotone(_p_le_a, alpha / 2.0, increasing=False))

    return cmle, ci_low, ci_high, upper_unbounded


def run_fisher(
    row_levels: Sequence[str],
    col_levels: Sequence[str],
    table: Sequence[Sequence[int]],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    if len(table) != 2 or len(table[0]) != 2 or len(table[1]) != 2:
        return {"method": "fisher", "status": "requires_2x2_table", "p_value": None}
    a, b = int(table[0][0]), int(table[0][1])
    c, d = int(table[1][0]), int(table[1][1])
    r1, r2 = a + b, c + d
    c1, c2 = a + c, b + d
    n_tot = r1 + r2
    if n_tot == 0 or r1 == 0 or r2 == 0 or c1 == 0 or c2 == 0:
        return {"method": "fisher", "status": "zero_marginal", "p_value": None}

    # Exact two-sided hypergeometric p-value
    lo = max(0, r1 - c2)
    hi = min(r1, c1)
    support = list(range(lo, hi + 1))
    probs = _noncentral_hypergeom_probs(support, r1, r2, c1, 0.0)
    p_obs = probs[a - lo]
    p_exact = min(1.0, sum(p for p in probs if p <= p_obs + 1e-12))

    cmle_or, or_ci_lo, or_ci_hi, or_hi_unbounded = _conditional_or_mle_and_ci(a, b, c, d, alpha=alpha)
    sample_or = (float(a * d) / float(b * c)) if (b > 0 and c > 0) else None

    # Newcombe (1998) Method 10 Wilson Score CI for Risk Difference (p1 - p2)
    z = norm_ppf(1.0 - alpha / 2.0)
    p1 = float(a) / float(r1)
    p2 = float(c) / float(r2)
    l1, u1 = _wilson_ci(a, r1, z)
    l2, u2 = _wilson_ci(c, r2, z)
    rd = p1 - p2
    rd_lo = rd - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    rd_hi = rd + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)

    expected = [
        [r1 * c1 / float(n_tot), r1 * c2 / float(n_tot)],
        [r2 * c1 / float(n_tot), r2 * c2 / float(n_tot)],
    ]
    min_exp = min(expected[0][0], expected[0][1], expected[1][0], expected[1][1])

    return {
        "method": "fisher",
        "status": "ok",
        "shape": "2x2",
        "row_levels": list(row_levels),
        "col_levels": list(col_levels),
        "observed": [[a, b], [c, d]],
        "expected": [[_round_opt(v, 4) for v in row] for row in expected],
        "n_total": n_tot,
        "p_value": _round_opt(p_exact, 8),
        "statistic": _round_opt(cmle_or, 6),
        "statistic_name": "conditional_odds_ratio",
        "sample_odds_ratio": _round_opt(sample_or, 6),
        "conditional_or_ci_95": [_round_opt(or_ci_lo, 6), _round_opt(or_ci_hi, 6)],
        "conditional_or_ci_upper_unbounded": or_hi_unbounded,
        "risk_row1": _round_opt(p1, 6),
        "risk_row2": _round_opt(p2, 6),
        "risk_difference": _round_opt(rd, 6),
        "newcombe_wilson_rd_ci_95": [_round_opt(rd_lo, 6), _round_opt(rd_hi, 6)],
        "effect_size": {
            "conditional_odds_ratio": _round_opt(cmle_or, 6),
            "risk_difference": _round_opt(rd, 6),
        },
        "assumptions": {
            "expected_cell_counts": {
                "min_expected": _round_opt(min_exp, 4),
                "cells_below_5": sum(1 for row in expected for v in row if v < 5.0),
                "total_cells": 4,
            },
            "row_independence": "unverified_from_table_alone",
        },
    }


def _fit_ols_matrix(
    x_mat: Sequence[Sequence[float]],
    y_vec: Sequence[float],
    col_names: Sequence[str],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    n = len(y_vec)
    p = len(col_names)
    if n <= p + 1:
        return {"status": "insufficient_df", "n": n, "p": p}
    xt = _mat_transpose(x_mat)
    xtx = _mat_mul(xt, x_mat)
    xtx_inv = _mat_inv(xtx)
    if xtx_inv is None:
        return {"status": "collinear_design_matrix", "n": n, "p": p}
    xty = _mat_vec_mul(xt, y_vec)
    beta = _mat_vec_mul(xtx_inv, xty)
    y_hat = _mat_vec_mul(x_mat, beta)
    resid = [y_vec[i] - y_hat[i] for i in range(n)]
    rss = sum(e * e for e in resid)
    y_mean = sum(y_vec) / float(n)
    tss = sum((y - y_mean) ** 2 for y in y_vec)
    df_resid = n - p
    mse = rss / float(df_resid)
    rmse = math.sqrt(max(0.0, mse))
    r2 = 1.0 - (rss / tss) if tss > 1e-30 else 0.0
    adj_r2 = 1.0 - (1.0 - r2) * (float(n - 1) / float(df_resid))
    df_model = p - 1
    if df_model > 0 and mse > 1e-30:
        f_stat = ((tss - rss) / float(df_model)) / mse
        f_p = f_sf(f_stat, float(df_model), float(df_resid), use_scipy=use_scipy)
    else:
        f_stat = 0.0
        f_p = 1.0

    # Leverage h_ii and HC3 covariance
    leverages: List[float] = []
    hc3_weights: List[float] = []
    high_lev_warning = False
    for i in range(n):
        xi = x_mat[i]
        tmp = _mat_vec_mul(xtx_inv, xi)
        h_ii = sum(xi[j] * tmp[j] for j in range(p))
        leverages.append(h_ii)
        denom = 1.0 - h_ii
        if denom < 1e-6:
            high_lev_warning = True
            denom = 1e-6
        hc3_weights.append((resid[i] ** 2) / (denom * denom))

    # Meat matrix X^T diag(w) X
    meat = [[0.0] * p for _ in range(p)]
    for i in range(n):
        w = hc3_weights[i]
        xi = x_mat[i]
        for a in range(p):
            wia = w * xi[a]
            for b in range(p):
                meat[a][b] += wia * xi[b]
    v_hc3 = _mat_mul(_mat_mul(xtx_inv, meat), xtx_inv)

    t_crit = t_ppf(1.0 - alpha / 2.0, float(df_resid), use_scipy=use_scipy)
    coeffs: List[Dict[str, Any]] = []
    for j, cname in enumerate(col_names):
        se_ols = math.sqrt(max(0.0, mse * xtx_inv[j][j]))
        se_hc3 = math.sqrt(max(0.0, v_hc3[j][j]))
        t_ols = beta[j] / se_ols if se_ols > 1e-30 else 0.0
        p_ols = t_two_sided_p(t_ols, float(df_resid), use_scipy=use_scipy)
        t_hc3 = beta[j] / se_hc3 if se_hc3 > 1e-30 else 0.0
        p_hc3 = t_two_sided_p(t_hc3, float(df_resid), use_scipy=use_scipy)
        coeffs.append(
            {
                "term": cname,
                "estimate": _round_opt(beta[j], 6),
                "se_ols": _round_opt(se_ols, 6),
                "t_ols": _round_opt(t_ols, 6),
                "p_ols": _round_opt(p_ols, 8),
                "ci_95_ols": [_round_opt(beta[j] - t_crit * se_ols, 6), _round_opt(beta[j] + t_crit * se_ols, 6)],
                "se_hc3": _round_opt(se_hc3, 6),
                "t_hc3": _round_opt(t_hc3, 6),
                "p_hc3": _round_opt(p_hc3, 8),
                "ci_95_hc3": [_round_opt(beta[j] - t_crit * se_hc3, 6), _round_opt(beta[j] + t_crit * se_hc3, 6)],
            }
        )

    # Breusch-Pagan (Koenker studentized LM = n * R^2_aux)
    e2 = [e * e for e in resid]
    e2_mean = sum(e2) / float(n)
    tss_e2 = sum((v - e2_mean) ** 2 for v in e2)
    bp_beta = _mat_vec_mul(xtx_inv, _mat_vec_mul(xt, e2))
    e2_hat = _mat_vec_mul(x_mat, bp_beta)
    rss_e2 = sum((e2[i] - e2_hat[i]) ** 2 for i in range(n))
    r2_bp = max(0.0, min(1.0, 1.0 - rss_e2 / tss_e2)) if tss_e2 > 1e-30 else 0.0
    bp_lm = float(n) * r2_bp
    bp_df = max(1, p - 1)
    bp_p = chi2_sf(bp_lm, float(bp_df), use_scipy=use_scipy)

    # Cook's Distance > 4/n
    cooks_threshold = 4.0 / float(n)
    cooks_d: List[float] = []
    influential_positions: List[int] = []
    for i in range(n):
        h_ii = leverages[i]
        denom = max(1e-6, 1.0 - h_ii)
        di = ((resid[i] ** 2) / (p * mse)) * (h_ii / (denom * denom)) if mse > 1e-30 else 0.0
        cooks_d.append(di)
        if di > cooks_threshold:
            influential_positions.append(i)

    # Ramsey RESET-2 (nested F-test adding standardized y_hat^2)
    reset_res: Dict[str, Any]
    if df_resid > 2:
        yh_mean = sum(y_hat) / float(n)
        yh_sd = math.sqrt(sum((v - yh_mean) ** 2 for v in y_hat) / float(n))
        if yh_sd > 1e-12:
            z2 = [((v - yh_mean) / yh_sd) ** 2 for v in y_hat]
            x_aug = [list(x_mat[i]) + [z2[i]] for i in range(n)]
            xta = _mat_transpose(x_aug)
            xtx_a = _mat_mul(xta, x_aug)
            inv_a = _mat_inv(xtx_a)
            if inv_a is not None:
                b_a = _mat_vec_mul(inv_a, _mat_vec_mul(xta, y_vec))
                yh_a = _mat_vec_mul(x_aug, b_a)
                rss_a = sum((y_vec[i] - yh_a[i]) ** 2 for i in range(n))
                df_a = n - (p + 1)
                f_reset = max(0.0, ((rss - rss_a) / 1.0) / (rss_a / float(df_a))) if rss_a > 1e-30 else 0.0
                p_reset = f_sf(f_reset, 1.0, float(df_a), use_scipy=use_scipy)
                reset_res = {
                    "status": "ok",
                    "f_stat": _round_opt(f_reset, 6),
                    "df1": 1,
                    "df2": df_a,
                    "p_value": _round_opt(p_reset, 8),
                }
            else:
                reset_res = {"status": "collinear_augmented_matrix", "f_stat": None, "p_value": None}
        else:
            reset_res = {"status": "constant_predictions", "f_stat": None, "p_value": None}
    else:
        reset_res = {"status": "insufficient_df", "f_stat": None, "p_value": None}

    return {
        "status": "ok",
        "n": n,
        "p_params": p,
        "df_model": df_model,
        "df_resid": df_resid,
        "r_squared": _round_opt(r2, 6),
        "adj_r_squared": _round_opt(adj_r2, 6),
        "rmse": _round_opt(rmse, 6),
        "f_stat": _round_opt(f_stat, 6),
        "f_p_value": _round_opt(f_p, 8),
        "coefficients": coeffs,
        "residuals": resid,
        "fitted": y_hat,
        "leverages": leverages,
        "cooks_d": cooks_d,
        "cooks_threshold": _round_opt(cooks_threshold, 6),
        "influential_positions": influential_positions,
        "high_leverage_clamped": high_lev_warning,
        "breusch_pagan": {
            "lm_stat": _round_opt(bp_lm, 6),
            "df": bp_df,
            "p_value": _round_opt(bp_p, 8),
            "heteroscedastic_flag": bp_p < alpha,
        },
        "ramsey_reset_2": reset_res,
        "shapiro_residuals": shapiro_wilk(resid, use_scipy=use_scipy),
    }


def run_ols(
    typed_rows: Sequence[Dict[str, Any]],
    outcome: str,
    predictors: Sequence[str],
    roles: Dict[str, str],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    # Collect complete-case rows
    valid_rows: List[Tuple[int, Dict[str, Any], float]] = []
    for idx, row in enumerate(typed_rows):
        yv = _clean_float(row.get(outcome))
        if yv is None:
            continue
        ok = True
        for pred in predictors:
            val = row.get(pred)
            if roles.get(pred) == "numeric":
                if _clean_float(val) is None:
                    ok = False
                    break
            else:
                if val is None or str(val).strip() == "":
                    ok = False
                    break
        if ok:
            valid_rows.append((idx + 1, row, yv))

    if len(valid_rows) < len(predictors) + 3:
        return {"method": "ols", "status": "insufficient_data", "p_value": None}

    # Build design matrix (with one-hot dummy coding for categorical predictors)
    col_names: List[str] = ["(Intercept)"]
    cat_levels: Dict[str, List[str]] = {}
    for pred in predictors:
        if roles.get(pred) == "numeric":
            col_names.append(pred)
        else:
            levels = sorted({str(r.get(pred)).strip() for _, r, _ in valid_rows})
            cat_levels[pred] = levels
            for lvl in levels[1:]:
                col_names.append("%s[%s]" % (pred, lvl))

    x_mat: List[List[float]] = []
    y_vec: List[float] = []
    row_ids: List[int] = []
    for rid, row, yv in valid_rows:
        x_row = [1.0]
        for pred in predictors:
            if roles.get(pred) == "numeric":
                x_row.append(float(_clean_float(row.get(pred))))
            else:
                val_s = str(row.get(pred)).strip()
                for lvl in cat_levels[pred][1:]:
                    x_row.append(1.0 if val_s == lvl else 0.0)
        x_mat.append(x_row)
        y_vec.append(yv)
        row_ids.append(rid)

    base = _fit_ols_matrix(x_mat, y_vec, col_names, alpha=alpha, use_scipy=use_scipy)
    if base.get("status") != "ok":
        return {"method": "ols", "status": base.get("status"), "p_value": None}

    infl_pos = base["influential_positions"]
    infl_row_ids = [row_ids[i] for i in infl_pos]
    cooks_details = [
        {"row_index": row_ids[i], "cooks_d": _round_opt(base["cooks_d"][i], 6)}
        for i in infl_pos
    ]

    refit_sensitivity: Dict[str, Any] = {
        "triggered": len(infl_pos) > 0,
        "cooks_threshold": base["cooks_threshold"],
        "n_influential": len(infl_pos),
        "influential_rows": cooks_details,
    }
    if infl_pos:
        keep = [i for i in range(len(y_vec)) if i not in set(infl_pos)]
        if len(keep) > len(col_names) + 1:
            x_sub = [x_mat[i] for i in keep]
            y_sub = [y_vec[i] for i in keep]
            refit = _fit_ols_matrix(x_sub, y_sub, col_names, alpha=alpha, use_scipy=use_scipy)
            if refit.get("status") == "ok":
                refit_sensitivity["status"] = "refit_completed"
                refit_sensitivity["n_after_exclusion"] = refit["n"]
                refit_sensitivity["r_squared_refit"] = refit["r_squared"]
                refit_sensitivity["f_p_value_refit"] = refit["f_p_value"]
                refit_sensitivity["coefficients_refit"] = refit["coefficients"]
                # Compare primary slope significance flip
                if len(base["coefficients"]) > 1 and len(refit["coefficients"]) > 1:
                    p0 = base["coefficients"][1]["p_hc3"]
                    p1 = refit["coefficients"][1]["p_hc3"]
                    refit_sensitivity["primary_term_hc3_sig_changed"] = bool(
                        (p0 is not None and p1 is not None) and ((p0 < alpha) != (p1 < alpha))
                    )
            else:
                refit_sensitivity["status"] = refit.get("status")
        else:
            refit_sensitivity["status"] = "insufficient_rows_after_exclusion"

    primary_p = base["coefficients"][1]["p_hc3"] if len(base["coefficients"]) == 2 else base["f_p_value"]
    primary_p_ols = base["coefficients"][1]["p_ols"] if len(base["coefficients"]) == 2 else base["f_p_value"]
    primary_stat = base["coefficients"][1]["t_hc3"] if len(base["coefficients"]) == 2 else base["f_stat"]
    primary_stat_name = "t_hc3" if len(base["coefficients"]) == 2 else "F"

    warnings: List[str] = []
    if base["breusch_pagan"]["p_value"] is not None and base["breusch_pagan"]["p_value"] < alpha:
        warnings.append("Breusch-Pagan indicates heteroscedasticity (p < %.2f); prioritize HC3 robust SE/CI." % alpha)
    if base["ramsey_reset_2"].get("p_value") is not None and base["ramsey_reset_2"]["p_value"] < alpha:
        warnings.append("Ramsey RESET-2 indicates potential nonlinear misspecification (p < %.2f)." % alpha)
    if infl_row_ids:
        warnings.append("Cook's D > 4/n flagged %d influential row(s); inspect influential_refit_sensitivity." % len(infl_row_ids))

    return {
        "method": "ols",
        "status": "ok",
        "outcome": outcome,
        "predictors": list(predictors),
        "n": base["n"],
        "df_model": base["df_model"],
        "df_resid": base["df_resid"],
        "r_squared": base["r_squared"],
        "adj_r_squared": base["adj_r_squared"],
        "rmse": base["rmse"],
        "f_stat": base["f_stat"],
        "f_p_value": base["f_p_value"],
        "statistic": primary_stat,
        "statistic_name": primary_stat_name,
        "p_value": primary_p,
        "p_value_ols": primary_p_ols,
        "coefficients": base["coefficients"],
        "effect_size": {
            "r_squared": base["r_squared"],
            "adj_r_squared": base["adj_r_squared"],
        },
        "influential_refit_sensitivity": refit_sensitivity,
        "assumptions": {
            "shapiro_residuals": base["shapiro_residuals"],
            "breusch_pagan": base["breusch_pagan"],
            "cooks_d": {
                "threshold_4_over_n": base["cooks_threshold"],
                "n_flagged": len(infl_pos),
                "max_cooks_d": _round_opt(max(base["cooks_d"]), 6) if base["cooks_d"] else 0.0,
                "flagged_rows": cooks_details,
            },
            "ramsey_reset_2": base["ramsey_reset_2"],
            "row_independence": "unverified_from_table_alone",
        },
        "warnings": warnings,
        "notes": [
            "OLS slope estimates measure conditional linear association, not causal effect, unless identification is established externally."
        ],
    }


def _check_unsupported_method(method_name: str) -> Optional[str]:
    norm = method_name.strip().lower()
    if norm in SUPPORTED_METHODS:
        return None
    for kw in UNSUPPORTED_MODEL_KEYWORDS:
        if kw in norm:
            return (
                "Requested modeling family '%s' is not implemented in ctd-stat-verify (supported scope: "
                "descriptive, two-sample, multi-group ANOVA/Kruskal, paired tests, correlations, contingency tables, and OLS/HC3). "
                "Refusing to approximate with an incompatible model." % method_name
            )
    return "Unknown statistical method '%s' is outside the verified ctd-stat-verify catalog." % method_name


def _execute_single_question_core(
    qspec: Dict[str, Any],
    typed_rows: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    method = str(qspec.get("method", "auto")).strip().lower()
    unsupported_msg = _check_unsupported_method(method)
    if unsupported_msg is not None:
        return {
            "method": method,
            "status": "unsupported",
            "p_value": None,
            "disclosure": unsupported_msg,
            "assumptions": {"row_independence": "unverified_from_table_alone"},
            "warnings": [unsupported_msg],
        }

    outcome = qspec.get("outcome")
    group_col = qspec.get("group")
    group_order = qspec.get("group_order")

    if method == "describe":
        return run_describe(typed_rows, str(outcome), group_col=group_col, alpha=alpha, use_scipy=use_scipy)

    if method in ("welch_t", "student_t", "mann_whitney"):
        order, groups, _ = _extract_groups(typed_rows, str(outcome), str(group_col), group_order=group_order)
        if len(order) < 2:
            return {"method": method, "status": "insufficient_groups", "p_value": None, "assumptions": {"row_independence": "unverified_from_table_alone"}}
        g1, g2 = order[0], order[1]
        if method == "welch_t":
            res = run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
            res["sensitivity"] = {"mann_whitney": run_mann_whitney(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)}
            return res
        if method == "student_t":
            res = run_student_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
            res["sensitivity"] = {"welch_t": run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)}
            return res
        res = run_mann_whitney(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
        res["sensitivity"] = {"welch_t": run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)}
        return res

    if method in ("anova", "welch_anova", "kruskal"):
        order, groups, _ = _extract_groups(typed_rows, str(outcome), str(group_col), group_order=group_order)
        if method == "anova":
            res = run_anova(order, groups, alpha=alpha, use_scipy=use_scipy)
            res["sensitivity"] = {"kruskal": run_kruskal(order, groups, alpha=alpha, use_scipy=use_scipy)}
            return res
        if method == "welch_anova":
            res = run_welch_anova(order, groups, alpha=alpha, use_scipy=use_scipy)
            res["sensitivity"] = {"kruskal": run_kruskal(order, groups, alpha=alpha, use_scipy=use_scipy)}
            return res
        res = run_kruskal(order, groups, alpha=alpha, use_scipy=use_scipy)
        res["sensitivity"] = {"welch_anova": run_welch_anova(order, groups, alpha=alpha, use_scipy=use_scipy)}
        return res

    if method in ("paired_t", "wilcoxon"):
        col_a = str(qspec.get("col_a") or qspec.get("before") or qspec.get("x") or "")
        col_b = str(qspec.get("col_b") or qspec.get("after") or qspec.get("y") or "")
        xa, xb, _ = _extract_paired(typed_rows, col_a, col_b)
        if method == "paired_t":
            res = run_paired_t(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
            res["sensitivity"] = {"wilcoxon": run_wilcoxon(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)}
            return res
        res = run_wilcoxon(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
        res["sensitivity"] = {"paired_t": run_paired_t(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)}
        return res

    if method in ("pearson", "spearman"):
        raw_pairs = qspec.get("pairs")
        pair_list: List[Tuple[str, str]] = []
        if raw_pairs:
            for item in raw_pairs:
                pair_list.append((str(item[0]), str(item[1])))
        elif qspec.get("columns"):
            cols = [str(c) for c in qspec["columns"]]
            for i in range(len(cols)):
                for j in range(i + 1, len(cols)):
                    pair_list.append((cols[i], cols[j]))
        else:
            pair_list.append((str(qspec.get("x")), str(qspec.get("y"))))
        res = run_correlation(typed_rows, pair_list, method=method, alpha=alpha, use_scipy=use_scipy)
        alt_method = "spearman" if method == "pearson" else "pearson"
        res["sensitivity"] = {alt_method: run_correlation(typed_rows, pair_list, method=alt_method, alpha=alpha, use_scipy=use_scipy)}
        return res

    if method in ("chi_square", "fisher"):
        row_col = str(qspec.get("row") or qspec.get("x") or qspec.get("group") or "")
        col_col = str(qspec.get("col") or qspec.get("y") or qspec.get("outcome") or "")
        r_lvls, c_lvls, mat = _build_contingency_table(
            typed_rows,
            row_col,
            col_col,
            row_levels=qspec.get("row_levels"),
            col_levels=qspec.get("col_levels"),
        )
        if method == "chi_square":
            res = run_chi_square(r_lvls, c_lvls, mat, use_scipy=use_scipy)
            if len(r_lvls) == 2 and len(c_lvls) == 2:
                res["sensitivity"] = {"fisher": run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy)}
            return res
        res = run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy)
        res["sensitivity"] = {"chi_square": run_chi_square(r_lvls, c_lvls, mat, use_scipy=use_scipy)}
        return res

    if method == "ols":
        predictors = [str(p) for p in (qspec.get("predictors") or ([qspec["x"]] if qspec.get("x") else []))]
        return run_ols(typed_rows, str(outcome), predictors, roles, alpha=alpha, use_scipy=use_scipy)

    # method == "auto": assumption-driven selection (NEVER p-hacking!)
    return _run_auto_selector(qspec, typed_rows, roles, alpha=alpha, use_scipy=use_scipy)


def _run_auto_selector(
    qspec: Dict[str, Any],
    typed_rows: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    """Select primary & sensitivity statistical methods strictly from design + assumption diagnostics (never p-values)."""
    if qspec.get("col_a") and qspec.get("col_b"):
        col_a, col_b = str(qspec["col_a"]), str(qspec["col_b"])
        xa, xb, diffs = _extract_paired(typed_rows, col_a, col_b)
        sw = shapiro_wilk(diffs, use_scipy=use_scipy)
        norm_ok = len(diffs) >= 5 and (sw["p_value"] is not None and sw["p_value"] >= alpha)
        if norm_ok:
            primary = run_paired_t(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
            sens = run_wilcoxon(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
            basis = "paired_design_normal_differences_shapiro_p_ge_alpha"
        else:
            primary = run_wilcoxon(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
            sens = run_paired_t(xa, xb, col_a, col_b, alpha=alpha, use_scipy=use_scipy)
            basis = "paired_design_nonnormal_or_small_n_differences"
        return _wrap_auto(primary, sens, basis, {"shapiro_differences": sw})

    if qspec.get("predictors"):
        predictors = [str(p) for p in qspec["predictors"]]
        primary = run_ols(typed_rows, str(qspec["outcome"]), predictors, roles, alpha=alpha, use_scipy=use_scipy)
        bp_p = primary.get("assumptions", {}).get("breusch_pagan", {}).get("p_value")
        basis = (
            "regression_design_hc3_primary_due_to_breusch_pagan_heteroscedasticity"
            if (bp_p is not None and bp_p < alpha)
            else "regression_design_ols_with_hc3_and_cooks_sensitivity"
        )
        return _wrap_auto(primary, None, basis, primary.get("assumptions", {}))

    if qspec.get("row") and qspec.get("col"):
        r_lvls, c_lvls, mat = _build_contingency_table(typed_rows, str(qspec["row"]), str(qspec["col"]))
        chi = run_chi_square(r_lvls, c_lvls, mat, use_scipy=use_scipy)
        min_exp = chi.get("assumptions", {}).get("expected_cell_counts", {}).get("min_expected")
        if len(r_lvls) == 2 and len(c_lvls) == 2 and (min_exp is not None and min_exp < 5.0):
            primary = run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy)
            return _wrap_auto(primary, chi, "2x2_contingency_min_expected_below_5_exact_fisher", chi.get("assumptions", {}))
        sens = run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy) if (len(r_lvls) == 2 and len(c_lvls) == 2) else None
        return _wrap_auto(chi, sens, "contingency_expected_counts_support_chi_square", chi.get("assumptions", {}))

    if qspec.get("pairs"):
        pair_list = [(str(item[0]), str(item[1])) for item in qspec["pairs"]]
        sw_map: Dict[str, Any] = {}
        all_norm = True
        for cx, cy in pair_list:
            xs = [_clean_float(r.get(cx)) for r in typed_rows if _clean_float(r.get(cx)) is not None and _clean_float(r.get(cy)) is not None]
            ys = [_clean_float(r.get(cy)) for r in typed_rows if _clean_float(r.get(cx)) is not None and _clean_float(r.get(cy)) is not None]
            if cx not in sw_map:
                sw_map[cx] = shapiro_wilk(xs, use_scipy=use_scipy)
            if cy not in sw_map:
                sw_map[cy] = shapiro_wilk(ys, use_scipy=use_scipy)
            if (
                len(xs) < 5
                or sw_map[cx]["p_value"] is None
                or sw_map[cy]["p_value"] is None
                or sw_map[cx]["p_value"] < alpha
                or sw_map[cy]["p_value"] < alpha
            ):
                all_norm = False
        if all_norm:
            primary = run_correlation(typed_rows, pair_list, method="pearson", alpha=alpha, use_scipy=use_scipy)
            sens = run_correlation(typed_rows, pair_list, method="spearman", alpha=alpha, use_scipy=use_scipy)
            basis = "multi_pair_numeric_all_shapiro_p_ge_alpha"
        else:
            primary = run_correlation(typed_rows, pair_list, method="spearman", alpha=alpha, use_scipy=use_scipy)
            sens = run_correlation(typed_rows, pair_list, method="pearson", alpha=alpha, use_scipy=use_scipy)
            basis = "multi_pair_numeric_nonnormal_or_small_n_spearman_primary"
        return _wrap_auto(primary, sens, basis, {"shapiro": sw_map})

    if qspec.get("x") and qspec.get("y"):
        cx, cy = str(qspec["x"]), str(qspec["y"])
        if roles.get(cx) != "numeric" and roles.get(cy) != "numeric":
            r_lvls, c_lvls, mat = _build_contingency_table(typed_rows, cx, cy)
            chi = run_chi_square(r_lvls, c_lvls, mat, use_scipy=use_scipy)
            min_exp = chi.get("assumptions", {}).get("expected_cell_counts", {}).get("min_expected")
            if len(r_lvls) == 2 and len(c_lvls) == 2 and (min_exp is not None and min_exp < 5.0):
                primary = run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy)
                return _wrap_auto(primary, chi, "2x2_contingency_min_expected_below_5_exact_fisher", chi.get("assumptions", {}))
            sens = run_fisher(r_lvls, c_lvls, mat, alpha=alpha, use_scipy=use_scipy) if (len(r_lvls) == 2 and len(c_lvls) == 2) else None
            return _wrap_auto(chi, sens, "contingency_expected_counts_support_chi_square", chi.get("assumptions", {}))
        xs = [_clean_float(r.get(cx)) for r in typed_rows if _clean_float(r.get(cx)) is not None and _clean_float(r.get(cy)) is not None]
        ys = [_clean_float(r.get(cy)) for r in typed_rows if _clean_float(r.get(cx)) is not None and _clean_float(r.get(cy)) is not None]
        sw_x = shapiro_wilk(xs, use_scipy=use_scipy)
        sw_y = shapiro_wilk(ys, use_scipy=use_scipy)
        both_norm = (
            len(xs) >= 5
            and sw_x["p_value"] is not None
            and sw_y["p_value"] is not None
            and sw_x["p_value"] >= alpha
            and sw_y["p_value"] >= alpha
        )
        if both_norm:
            primary = run_correlation(typed_rows, [(cx, cy)], method="pearson", alpha=alpha, use_scipy=use_scipy)
            sens = run_correlation(typed_rows, [(cx, cy)], method="spearman", alpha=alpha, use_scipy=use_scipy)
            basis = "bivariate_numeric_both_shapiro_p_ge_alpha"
        else:
            primary = run_correlation(typed_rows, [(cx, cy)], method="spearman", alpha=alpha, use_scipy=use_scipy)
            sens = run_correlation(typed_rows, [(cx, cy)], method="pearson", alpha=alpha, use_scipy=use_scipy)
            basis = "bivariate_numeric_nonnormal_or_small_n_spearman_primary"
        return _wrap_auto(primary, sens, basis, {"shapiro_x": sw_x, "shapiro_y": sw_y})

    if qspec.get("outcome") and qspec.get("group"):
        outcome = str(qspec["outcome"])
        group_col = str(qspec["group"])
        order, groups, _ = _extract_groups(typed_rows, outcome, group_col, group_order=qspec.get("group_order"))
        valid = [g for g in order if len(groups[g]) >= 2]
        if len(valid) == 2:
            g1, g2 = valid[0], valid[1]
            sw1 = shapiro_wilk(groups[g1], use_scipy=use_scipy)
            sw2 = shapiro_wilk(groups[g2], use_scipy=use_scipy)
            bf = brown_forsythe([groups[g1], groups[g2]], use_scipy=use_scipy)
            norm_ok = (
                len(groups[g1]) >= 5
                and len(groups[g2]) >= 5
                and sw1["p_value"] is not None
                and sw2["p_value"] is not None
                and min(sw1["p_value"], sw2["p_value"]) >= alpha
            )
            if norm_ok:
                primary = run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                sens = run_mann_whitney(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                basis = "two_group_shapiro_p_ge_alpha_welch_t_primary_mann_whitney_sensitivity"
            else:
                primary = run_mann_whitney(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                sens = run_welch_t(groups[g1], groups[g2], g1, g2, alpha=alpha, use_scipy=use_scipy)
                basis = "two_group_nonnormal_or_small_n_mann_whitney_primary_welch_t_sensitivity"
            return _wrap_auto(primary, sens, basis, {"shapiro": {g1: sw1, g2: sw2}, "brown_forsythe": bf})
        if len(valid) >= 3:
            sw_map = {g: shapiro_wilk(groups[g], use_scipy=use_scipy) for g in valid}
            bf = brown_forsythe([groups[g] for g in valid], use_scipy=use_scipy)
            min_n = min(len(groups[g]) for g in valid)
            min_sw_p = min((sw["p_value"] for sw in sw_map.values() if sw["p_value"] is not None), default=0.0)
            norm_ok = min_n >= 5 and min_sw_p >= alpha
            eq_var_ok = bf["p_value"] is not None and bf["p_value"] >= alpha
            if norm_ok and eq_var_ok:
                primary = run_anova(valid, groups, alpha=alpha, use_scipy=use_scipy)
                sens = run_kruskal(valid, groups, alpha=alpha, use_scipy=use_scipy)
                basis = "k_group_normal_homoscedastic_anova_primary_kruskal_sensitivity"
            elif norm_ok and not eq_var_ok:
                primary = run_welch_anova(valid, groups, alpha=alpha, use_scipy=use_scipy)
                sens = run_kruskal(valid, groups, alpha=alpha, use_scipy=use_scipy)
                basis = "k_group_normal_heteroscedastic_welch_anova_primary_kruskal_sensitivity"
            else:
                primary = run_kruskal(valid, groups, alpha=alpha, use_scipy=use_scipy)
                sens = run_welch_anova(valid, groups, alpha=alpha, use_scipy=use_scipy)
                basis = "k_group_nonnormal_or_small_n_kruskal_primary_welch_anova_sensitivity"
            return _wrap_auto(primary, sens, basis, {"shapiro_by_group": sw_map, "brown_forsythe": bf})

    if qspec.get("outcome"):
        primary = run_describe(typed_rows, str(qspec["outcome"]), alpha=alpha, use_scipy=use_scipy)
        return _wrap_auto(primary, None, "single_outcome_descriptive_summary", primary.get("assumptions", {}))

    return {
        "method": "auto",
        "status": "ambiguous_spec",
        "p_value": None,
        "assumptions": {"row_independence": "unverified_from_table_alone"},
    }


def _wrap_auto(
    primary: Dict[str, Any],
    sensitivity: Optional[Dict[str, Any]],
    basis: str,
    decision_diagnostics: Dict[str, Any],
) -> Dict[str, Any]:
    out = dict(primary)
    out["requested_method"] = "auto"
    out["selected_method"] = primary.get("method")
    out["selection_basis"] = basis
    out["selection_policy"] = "assumption_driven_never_p_value_driven"
    out["selection_diagnostics"] = decision_diagnostics
    sens_dict = dict(out.get("sensitivity") or {})
    if sensitivity is not None:
        sens_dict[str(sensitivity.get("method", "alternative"))] = sensitivity
    out["sensitivity"] = sens_dict
    return out


def _validate_question_columns(
    qspec: Dict[str, Any],
    typed_rows: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
) -> List[str]:
    """Return sorted list of referenced column names absent from the dataset."""
    method = str(qspec.get("method", "auto")).strip().lower()
    if _check_unsupported_method(method) is not None:
        return []
    known_cols = set(roles.keys())
    if not known_cols and typed_rows:
        known_cols = set(typed_rows[0].keys())
    if not known_cols:
        return []

    referenced: List[str] = []
    for scalar_key in ("outcome", "group", "col_a", "col_b", "before", "after", "x", "y", "row", "col"):
        val = qspec.get(scalar_key)
        if val is not None and str(val).strip():
            referenced.append(str(val).strip())
    for list_key in ("predictors", "columns"):
        vals = qspec.get(list_key)
        if isinstance(vals, list):
            for item in vals:
                if item is not None and str(item).strip():
                    referenced.append(str(item).strip())
    pairs = qspec.get("pairs")
    if isinstance(pairs, list):
        for pair in pairs:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                for pcol in (pair[0], pair[1]):
                    if pcol is not None and str(pcol).strip():
                        referenced.append(str(pcol).strip())

    missing: List[str] = []
    for col in referenced:
        if col not in known_cols and col not in missing:
            missing.append(col)
    return missing


def _make_estimation_stopped(
    qid: str,
    title: str,
    qspec: Dict[str, Any],
    alpha: float,
    error_message: str,
) -> Dict[str, Any]:
    """Build an isolated estimation_stopped question record without crashing sibling questions."""
    return {
        "id": qid,
        "title": title,
        "method": str(qspec.get("method", "auto")).strip().lower(),
        "status": "estimation_stopped",
        "error": error_message,
        "statistic": None,
        "p_value": None,
        "effect_size": {},
        "spec": dict(qspec),
        "alpha": alpha,
        "assumptions": {"row_independence": "unverified_from_table_alone"},
        "duplicate_sensitivity": {"status": "not_applicable"},
        "outlier_sensitivity": {"status": "not_applicable"},
        "warnings": [error_message],
        "notes": [error_message],
    }


def execute_question_with_sensitivity(
    qspec: Dict[str, Any],
    typed_rows: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
    duplicate_extra_indices: Sequence[int],
    outlier_row_indices: Sequence[int],
    alpha: float = 0.05,
    use_scipy: bool = True,
) -> Dict[str, Any]:
    """Execute one statistical question plus duplicate_sensitivity and outlier_sensitivity checks."""
    qid = str(qspec.get("id") or "q_unnamed")
    title = str(qspec.get("title") or qid)

    missing_cols = _validate_question_columns(qspec, typed_rows, roles)
    if missing_cols:
        return _make_estimation_stopped(
            qid=qid,
            title=title,
            qspec=qspec,
            alpha=alpha,
            error_message="Referenced column(s) not found in dataset: %s" % ", ".join(missing_cols),
        )

    try:
        res = _execute_single_question_core(qspec, typed_rows, roles, alpha=alpha, use_scipy=use_scipy)
    except Exception as exc:
        return _make_estimation_stopped(
            qid=qid,
            title=title,
            qspec=qspec,
            alpha=alpha,
            error_message="Isolated estimation error (%s): %s" % (type(exc).__name__, str(exc)),
        )

    res["id"] = qid
    res["title"] = title
    res["spec"] = dict(qspec)
    res["alpha"] = alpha

    # Duplicate sensitivity (if exact duplicates exist)
    dup_set = set(duplicate_extra_indices)
    if dup_set and res.get("status") == "ok" and res.get("method") != "describe":
        dedup_rows = [r for i, r in enumerate(typed_rows) if i not in dup_set]
        try:
            dedup_res = _execute_single_question_core(qspec, dedup_rows, roles, alpha=alpha, use_scipy=use_scipy)
            p_full = res.get("p_value")
            p_dedup = dedup_res.get("p_value")
            res["duplicate_sensitivity"] = {
                "duplicates_present": True,
                "n_extra_duplicate_rows_removed": len(dup_set),
                "full_p_value": p_full,
                "dedup_p_value": p_dedup,
                "full_statistic": res.get("statistic"),
                "dedup_statistic": dedup_res.get("statistic"),
                "conclusion_changed_at_alpha": bool(
                    p_full is not None and p_dedup is not None and ((p_full < alpha) != (p_dedup < alpha))
                ),
            }
        except Exception as exc:
            res["duplicate_sensitivity"] = {
                "duplicates_present": True,
                "n_extra_duplicate_rows_removed": len(dup_set),
                "status": "estimation_stopped",
                "error": str(exc),
            }
    else:
        res["duplicate_sensitivity"] = {
            "duplicates_present": bool(dup_set),
            "n_extra_duplicate_rows_removed": len(dup_set),
            "status": "no_duplicates_present" if not dup_set else "not_applicable",
        }

    # Outlier sensitivity (if outliers flagged)
    out_set = set(outlier_row_indices)
    if out_set and res.get("status") == "ok" and res.get("method") != "describe":
        no_out_rows = [r for i, r in enumerate(typed_rows) if i not in out_set]
        try:
            no_out_res = _execute_single_question_core(qspec, no_out_rows, roles, alpha=alpha, use_scipy=use_scipy)
            p_full = res.get("p_value")
            p_no_out = no_out_res.get("p_value")
            res["outlier_sensitivity"] = {
                "outliers_present": True,
                "n_outlier_rows_excluded": len(out_set),
                "full_p_value": p_full,
                "no_outlier_p_value": p_no_out,
                "full_statistic": res.get("statistic"),
                "no_outlier_statistic": no_out_res.get("statistic"),
                "conclusion_changed_at_alpha": bool(
                    p_full is not None and p_no_out is not None and ((p_full < alpha) != (p_no_out < alpha))
                ),
            }
        except Exception as exc:
            res["outlier_sensitivity"] = {
                "outliers_present": True,
                "n_outlier_rows_excluded": len(out_set),
                "status": "estimation_stopped",
                "error": str(exc),
            }
    else:
        res["outlier_sensitivity"] = {
            "outliers_present": bool(out_set),
            "n_outlier_rows_excluded": len(out_set),
            "status": "no_outliers_flagged" if not out_set else "not_applicable",
        }

    # Interpretation guardrails attached to every question result
    guardrails = list(res.get("notes") or [])
    p_val = res.get("p_value")
    if p_val is not None and p_val >= alpha:
        guardrails.append(
            "Non-significant result (p = %.4g >= alpha = %.2f) indicates insufficient evidence to reject the null hypothesis, NOT proof of equivalence or zero effect."
            % (p_val, alpha)
        )
    res["notes"] = guardrails
    return res


def apply_holm_family_adjustments(
    question_results: Sequence[Dict[str, Any]],
    alpha: float = 0.05,
) -> None:
    """Apply Holm-Bonferroni family-wise adjustment across questions sharing a holm_family tag."""
    families: Dict[str, List[Dict[str, Any]]] = {}
    for qres in question_results:
        spec = qres.get("spec") or {}
        fam = spec.get("holm_family") or qres.get("holm_family")
        if fam:
            families.setdefault(str(fam), []).append(qres)

    for fam_name, members in families.items():
        fam_size = len(members)
        raw_ps = [m.get("p_value") for m in members]
        adj_ps = holm_bonferroni(raw_ps)
        for m, p_raw, p_adj in zip(members, raw_ps, adj_ps):
            m["holm_family"] = fam_name
            m["holm_family_size"] = fam_size
            m["p_holm_family"] = _round_opt(p_adj, 8)
            m["significant_holm_family"] = bool(p_adj is not None and p_adj < alpha)
            if fam_size > 1 and p_raw is not None and p_adj is not None and p_raw < alpha and p_adj >= alpha:
                notes = list(m.get("notes") or [])
                notes.append(
                    "Raw p = %.4g < alpha = %.2f does not survive Holm-Bonferroni adjustment across %d tests in family '%s' (p_holm_family = %.4g)."
                    % (p_raw, alpha, fam_size, fam_name, p_adj)
                )
                m["notes"] = notes


def _rank_top_bivariate_pairs(
    numeric_cols: Sequence[str],
    typed_rows: Sequence[Dict[str, Any]],
    max_pairs: int = 6,
) -> List[Tuple[str, str]]:
    """Select up to max_pairs bivariate numeric pairs ranked by complete-case |Spearman rho|."""
    candidates: List[Tuple[float, int, int, str, str]] = []
    n_cols = len(numeric_cols)
    for i in range(n_cols):
        for j in range(i + 1, n_cols):
            cx, cy = numeric_cols[i], numeric_cols[j]
            xs: List[float] = []
            ys: List[float] = []
            for r in typed_rows:
                vx = _clean_float(r.get(cx))
                vy = _clean_float(r.get(cy))
                if vx is not None and vy is not None:
                    xs.append(vx)
                    ys.append(vy)
            if len(xs) >= 3:
                rx, _ = assign_midranks(xs)
                ry, _ = assign_midranks(ys)
                mx = sum(rx) / float(len(rx))
                my = sum(ry) / float(len(ry))
                sxx = sum((a - mx) ** 2 for a in rx)
                syy = sum((b - my) ** 2 for b in ry)
                sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
                abs_rho = abs(sxy / math.sqrt(sxx * syy)) if (sxx > 1e-30 and syy > 1e-30) else 0.0
            else:
                abs_rho = -1.0
            candidates.append((-abs_rho, i, j, cx, cy))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return [(cx, cy) for _, _, _, cx, cy in candidates[:max_pairs]]


def build_exploratory_screen_questions(
    columns: Sequence[str],
    typed_rows: Sequence[Dict[str, Any]],
    roles: Dict[str, str],
) -> List[Dict[str, Any]]:
    """Build a full disclosed exploratory screen plan across up to 15 numeric columns & top 6 correlations."""
    numeric_cols = [c for c in columns if roles.get(c) == "numeric"]
    cat_cols = [c for c in columns if roles.get(c) == "categorical"]
    screened_numerics = numeric_cols[:15]
    questions: List[Dict[str, Any]] = []
    q_idx = 1

    # 1. Descriptive summaries for all numeric columns (up to 15)
    for col in screened_numerics:
        questions.append(
            {
                "id": "exp_%02d" % q_idx,
                "title": "Exploratory descriptive profile of %s" % col,
                "method": "describe",
                "outcome": col,
                "exploratory": True,
            }
        )
        q_idx += 1

    # 2. Auto group comparisons for all numeric columns (up to 15) against first usable categorical (with Holm family)
    usable_cats: List[str] = []
    for c in cat_cols:
        lvls = {str(r.get(c)).strip() for r in typed_rows if r.get(c) not in (None, "")}
        if 2 <= len(lvls) <= 6:
            usable_cats.append(c)

    if usable_cats and screened_numerics:
        primary_cat = usable_cats[0]
        group_family = "exploratory_group_%s" % primary_cat
        for col in screened_numerics:
            questions.append(
                {
                    "id": "exp_%02d" % q_idx,
                    "title": "Exploratory group comparison of %s across %s" % (col, primary_cat),
                    "method": "auto",
                    "outcome": col,
                    "group": primary_cat,
                    "exploratory": True,
                    "holm_family": group_family,
                }
            )
            q_idx += 1

    # 3. Top bivariate correlations (up to 6 pairs) with Holm family awareness
    if len(screened_numerics) >= 2:
        top_pairs = _rank_top_bivariate_pairs(screened_numerics, typed_rows, max_pairs=6)
        for cx, cy in top_pairs:
            questions.append(
                {
                    "id": "exp_%02d" % q_idx,
                    "title": "Exploratory association between %s and %s" % (cx, cy),
                    "method": "auto",
                    "x": cx,
                    "y": cy,
                    "exploratory": True,
                    "holm_family": "exploratory_correlations",
                }
            )
            q_idx += 1

    # 4. Auto contingency screen if >= 2 usable categoricals
    if len(usable_cats) >= 2:
        questions.append(
            {
                "id": "exp_%02d" % q_idx,
                "title": "Exploratory contingency association: %s vs %s" % (usable_cats[0], usable_cats[1]),
                "method": "auto",
                "row": usable_cats[0],
                "col": usable_cats[1],
                "exploratory": True,
            }
        )
    return questions
