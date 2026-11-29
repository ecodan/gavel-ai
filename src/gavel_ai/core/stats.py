"""
Pure statistics for run scores (ADR-4): scenario-cluster bootstrap, paired sign-flip
permutation test, Holm adjustment, flake rate and verdicts. numpy only, no I/O.

The unit of resampling is the *scenario*: trials of one scenario are correlated, so a
scenario's score is the mean over its trials and scenarios are equally weighted.
"""

import zlib
from typing import Callable, List, Literal, Mapping, Optional, Sequence, Tuple, TypeVar

import numpy as np

T = TypeVar("T")

Verdict = Literal["improved", "regressed", "no_significant_change", "insufficient_data"]

# Rows per chunk when materialising (rows x n) resample / sign matrices.
_CHUNK_ELEMENTS: int = 4_000_000
# Float tolerance when comparing permuted means with the observed mean.
_TOLERANCE: float = 1e-12
# 80% power at two-sided alpha = 0.05 (1.96 + 0.84).
MDE_MULTIPLIER: float = 2.8


def cell_rng(seed: int, cell_key: str) -> np.random.Generator:
    """Deterministic generator for one statistics cell.

    ``cell_key`` is e.g. ``"ci|haiku|correctness"``; the key is hashed with crc32 so
    cells draw independent streams and results do not depend on computation order.
    """
    return np.random.default_rng(np.random.SeedSequence([seed, zlib.crc32(cell_key.encode())]))


def scenario_means(values: Mapping[str, Sequence[float]]) -> np.ndarray:
    """Mean over trials per scenario, in mapping order. Scenarios without values are dropped."""
    return np.array([float(np.mean(v)) for v in values.values() if len(v) > 0], dtype=float)


def _chunk_rows(n: int) -> int:
    return max(1, _CHUNK_ELEMENTS // max(n, 1))


def percentile_summary(
    samples: np.ndarray, level: float
) -> Optional[Tuple[float, float, float]]:
    """Percentile interval and SE of bootstrap ``samples``; non-finite draws are ignored.

    ``None`` when fewer than 2 finite draws remain (e.g. a metric undefined on resamples).
    """
    finite: np.ndarray = samples[np.isfinite(samples)]
    if len(finite) < 2:
        return None
    alpha: float = (1.0 - level) / 2.0
    lo, hi = np.quantile(finite, [alpha, 1.0 - alpha])
    return float(lo), float(hi), float(np.std(finite, ddof=1))


def bootstrap_means(m: np.ndarray, *, b: int, rng: np.random.Generator) -> np.ndarray:
    """``b`` bootstrap means of ``m`` (resampling indices with replacement)."""
    n: int = len(m)
    out: np.ndarray = np.empty(b, dtype=float)
    step: int = _chunk_rows(n)
    for start in range(0, b, step):
        rows: int = min(step, b - start)
        idx = rng.integers(0, n, (rows, n))
        out[start : start + rows] = m[idx].mean(axis=1)
    return out


def bootstrap_mean_ci_se(
    m: np.ndarray, *, b: int, level: float, rng: np.random.Generator
) -> Optional[Tuple[float, float, float]]:
    """Percentile bootstrap CI and bootstrap SE of the mean of ``m``: ``(lo, hi, se)``.

    ``None`` when fewer than 2 scenarios. Identical values give a zero-width CI.
    """
    if len(m) < 2:
        return None
    if float(np.ptp(m)) == 0.0:
        v: float = float(m[0])
        return v, v, 0.0
    return percentile_summary(bootstrap_means(m, b=b, rng=rng), level)


def bootstrap_mean_ci(
    m: np.ndarray, *, b: int, level: float, rng: np.random.Generator
) -> Optional[Tuple[float, float]]:
    """Percentile bootstrap CI of the mean of ``m`` (``None`` for fewer than 2 scenarios)."""
    result = bootstrap_mean_ci_se(m, b=b, level=level, rng=rng)
    return None if result is None else (result[0], result[1])


def bootstrap_statistic_ci_se(
    clusters: Sequence[T],
    fn: Callable[[Sequence[T]], float],
    *,
    b: int,
    level: float,
    rng: np.random.Generator,
) -> Optional[Tuple[float, float, float]]:
    """Cluster bootstrap of an arbitrary statistic: ``(lo, hi, se)``.

    ``fn`` receives the resampled clusters (a list, with repeats) and returns the
    statistic recomputed on them (``nan`` marks an undefined resample and is ignored).
    ``None`` for fewer than 2 clusters.
    """
    n: int = len(clusters)
    if n < 2:
        return None
    samples: np.ndarray = np.empty(b, dtype=float)
    for i in range(b):
        idx = rng.integers(0, n, n)
        samples[i] = fn([clusters[j] for j in idx])
    return percentile_summary(samples, level)


def bootstrap_statistic_ci(
    clusters: Sequence[T],
    fn: Callable[[Sequence[T]], float],
    *,
    b: int,
    level: float,
    rng: np.random.Generator,
) -> Optional[Tuple[float, float]]:
    """Cluster bootstrap CI of an arbitrary statistic (``None`` for fewer than 2 clusters)."""
    result = bootstrap_statistic_ci_se(clusters, fn, b=b, level=level, rng=rng)
    return None if result is None else (result[0], result[1])


def paired_bootstrap_delta(
    d: np.ndarray, *, b: int, level: float, rng: np.random.Generator
) -> Optional[Tuple[float, float, float]]:
    """CI and standard error of the mean paired difference: ``(ci_low, ci_high, se)``."""
    return bootstrap_mean_ci_se(d, b=b, level=level, rng=rng)


def paired_permutation_pvalue(
    d: np.ndarray, *, p: int, rng: np.random.Generator, exact_max_n: int = 12
) -> float:
    """Two-sided sign-flip permutation p-value for the mean of paired differences ``d``.

    Exact for ``n <= exact_max_n`` (all ``2**n`` sign vectors, no ``+1`` correction);
    otherwise Monte Carlo with ``p`` random sign vectors and
    ``p = (1 + #{|mean(s*d)| >= |mean(d)|}) / (P + 1)``. All-zero differences give 1.0.
    """
    n: int = len(d)
    if n == 0 or not np.any(d):
        return 1.0
    observed: float = abs(float(d.mean())) - _TOLERANCE
    if n <= exact_max_n:
        count: int = 0
        total: int = 1 << n
        step: int = _chunk_rows(n)
        for start in range(0, total, step):
            codes = np.arange(start, min(start + step, total))[:, None]
            signs = np.where(((codes >> np.arange(n)) & 1) == 1, 1.0, -1.0)
            count += int(np.sum(np.abs((signs * d).mean(axis=1)) >= observed))
        return count / total
    count = 0
    step = _chunk_rows(n)
    for start in range(0, p, step):
        rows: int = min(step, p - start)
        signs = rng.integers(0, 2, (rows, n)) * 2.0 - 1.0
        count += int(np.sum(np.abs((signs * d).mean(axis=1)) >= observed))
    return (1 + count) / (p + 1)


def holm_adjust(pvalues: Sequence[float]) -> List[float]:
    """Holm-Bonferroni step-down adjusted p-values, in the input order."""
    m: int = len(pvalues)
    order: List[int] = sorted(range(m), key=lambda i: pvalues[i])
    adjusted: List[float] = [0.0] * m
    running: float = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        adjusted[i] = running
    return adjusted


def flake_rate(pass_by_scenario: Mapping[str, Sequence[bool]]) -> Optional[float]:
    """Share of multi-trial scenarios whose trials disagree on pass/fail.

    ``None`` when no scenario has at least 2 trials.
    """
    multi: List[Sequence[bool]] = [v for v in pass_by_scenario.values() if len(v) >= 2]
    if not multi:
        return None
    return sum(1 for v in multi if len(set(v)) > 1) / len(multi)


def within_scenario_std(values: Mapping[str, Sequence[float]]) -> Optional[float]:
    """Pooled (root-mean) standard deviation of trial scores within scenarios.

    Uses ``ddof=1`` per scenario over scenarios with at least 2 trials; ``None`` when
    there are none.
    """
    variances: List[float] = [
        float(np.var(v, ddof=1)) for v in values.values() if len(v) >= 2
    ]
    if not variances:
        return None
    return float(np.sqrt(np.mean(variances)))


def verdict(
    delta: Optional[float],
    p_adj: Optional[float],
    n: int,
    *,
    higher_is_better: bool,
    alpha: float,
    min_effect: float,
) -> Verdict:
    """Plain-word verdict of a paired comparison, direction-aware.

    ``insufficient_data`` when there are fewer than 2 paired scenarios or no p-value.
    """
    if n < 2 or delta is None or p_adj is None:
        return "insufficient_data"
    if p_adj < alpha and abs(delta) >= min_effect and delta != 0.0:
        return "improved" if (delta > 0) == higher_is_better else "regressed"
    return "no_significant_change"


def min_detectable_effect(se: Optional[float]) -> Optional[float]:
    """Approximate minimum detectable effect: ``2.8 x SE`` (80% power, two-sided 0.05)."""
    return None if se is None else MDE_MULTIPLIER * se
