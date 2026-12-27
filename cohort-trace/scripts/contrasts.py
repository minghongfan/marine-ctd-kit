import sys; sys.dont_write_bytecode = True
__doc__ = """Summarize QC-passing specimens and rerun after a single within-group Tukey screen."""

import math
import statistics as stats


def finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Expected a finite measurement or statistic")
    return float(value)


def describe(label, samples):
    values = list(samples.values())
    return dict(label=label, n=len(values), ids=sorted(samples),
                mean=finite(stats.fmean(values)), median=finite(stats.median(values)),
                sd=finite(stats.stdev(values)) if len(values) > 1 else None)


def combine(groups):
    gap = finite(groups[0]["mean"] - groups[1]["mean"]) if len(groups) == 2 else None
    return dict(n=sum(g["n"] for g in groups), groups=groups, difference=gap)


def summarize(rows, levels, fence):
    """Preserve group order and all primary IDs. Omit strict fence violations only in sensitivity."""
    factor = finite(fence)
    if factor <= 0 or not isinstance(levels, list) or not levels or not all(
            isinstance(g, str) and g.strip() for g in levels) or len(set(levels)) != len(levels):
        raise ValueError("Declare distinct group names and a positive fence multiplier")
    buckets = {g: {} for g in levels}
    seen = set()
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Supply specimen records as a list of objects")
    for row in rows:
        key, group = row.get("id"), row.get("group")
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError("Each specimen needs a unique nonblank string ID")
        if not isinstance(group, str) or group not in buckets:
            raise ValueError("Undeclared specimen group")
        seen.add(key)
        buckets[group][key] = finite(row.get("value"))
    primary, sensitivity, limits, flagged = [], [], [], []
    for group, samples in buckets.items():
        if not samples:
            raise ValueError("No eligible specimens in " + group)
        primary.append(describe(group, samples))
        low = high = None
        kept = samples
        if len(samples) >= 4:
            q1, _, q3 = stats.quantiles(samples.values(), n=4, method="inclusive")
            margin = factor * (q3 - q1)
            low, high = finite(q1 - margin), finite(q3 + margin)
            kept = {key: x for key, x in samples.items() if low <= x <= high}
            flagged.extend(samples.keys() - kept.keys())
        limits.append(dict(label=group, low=low, high=high))
        sensitivity.append(describe(group, kept))
    return dict(primary=combine(primary), sensitivity=combine(sensitivity),
                flagged=sorted(flagged), fences=limits)
