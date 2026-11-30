"""
Run statistics (``run_stats.json``): per-variant error counts, per (variant, judge)
means with confidence intervals, and within-run comparisons against a reference variant.

Inputs are a :class:`~gavel_ai.core.score_table.ScoreTable` (long-form scores), the run's
judge specs (direction, threshold, kind) and the raw records (SUT error counts). The
statistics follow ADR-4: scenarios are the resampling unit, intervals are percentile
bootstraps, p-values come from a paired sign-flip permutation test and are Holm-adjusted
across judges within one variant pair.

Population metrics (f1, mae, ...) are recomputed on resampled scenarios through
``compute_population_metric``, the only implementation of each metric.

The file holds no timestamps or durations, so recomputing is byte-identical.
"""

import json
import logging
import time
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Sequence, Tuple
from warnings import catch_warnings, simplefilter

import numpy as np
from pydantic import BaseModel, Field, ValidationError

from gavel_ai.core import stats
from gavel_ai.core.judge_specs import JudgeSpec, load_judge_specs
from gavel_ai.core.score_table import PopulationSample, ScoreTable, load_score_table
from gavel_ai.judges.deterministic_metric import REGRESSION_METRICS, compute_population_metric
from gavel_ai.models.config import EvalConfig, StatsConfig
from gavel_ai.storage.utils import atomic_write_text
from gavel_ai.telemetry import get_tracer

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)

RUN_STATS_FILE = "run_stats.json"
TOP_N = 5
_TOLERANCE = 1e-12
_CHUNK_ELEMENTS = 4_000_000

VerdictName = Literal["improved", "regressed", "no_significant_change", "insufficient_data"]


# --------------------------------------------------------------------------- models


class VariantStats(BaseModel):
    """SUT-level counts of one variant (from the raw records)."""

    variant_id: str
    model_version: Optional[str] = None
    n_records: int
    n_errors: int
    error_rate: float


class JudgeStats(BaseModel):
    """Scores of one judge for one variant."""

    variant_id: str
    judge_id: str
    kind: str
    higher_is_better: bool
    n_scenarios: int
    n_records: int
    n_errors: int
    mean: Optional[float] = None
    std: Optional[float] = None
    ci_low: Optional[float] = None
    ci_high: Optional[float] = None
    threshold: Optional[float] = None
    pass_rate: Optional[float] = None
    pass_ci_low: Optional[float] = None
    pass_ci_high: Optional[float] = None
    flake_rate: Optional[float] = None
    within_scenario_std: Optional[float] = None
    se: Optional[float] = None
    mde: Optional[float] = None
    population: bool = False


class ScenarioDelta(BaseModel):
    """One scenario's score change between two sides of a comparison."""

    scenario_id: str
    baseline: float
    candidate: float
    delta: float


class PairedComparison(BaseModel):
    """Paired comparison of one judge between a baseline and a candidate."""

    judge_id: str
    kind: str
    higher_is_better: bool
    baseline_variant: str
    candidate_variant: str
    baseline_run: Optional[str] = None
    candidate_run: Optional[str] = None
    n_paired: int
    baseline_mean: Optional[float] = None
    candidate_mean: Optional[float] = None
    delta: Optional[float] = None
    delta_ci_low: Optional[float] = None
    delta_ci_high: Optional[float] = None
    p_value: Optional[float] = None
    p_adjusted: Optional[float] = None
    se: Optional[float] = None
    mde: Optional[float] = None
    n_excluded_errors: int = 0
    verdict: VerdictName = "insufficient_data"
    top_regressions: List[ScenarioDelta] = Field(default_factory=list)
    top_improvements: List[ScenarioDelta] = Field(default_factory=list)


class RunStats(BaseModel):
    """Contents of ``run_stats.json``."""

    schema_version: Literal[1] = 1
    run_id: str
    trials: int
    stats_config: StatsConfig
    variants: List[VariantStats] = Field(default_factory=list)
    judges: List[JudgeStats] = Field(default_factory=list)
    comparisons: List[PairedComparison] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


# ------------------------------------------------------------- population metrics


@dataclass(frozen=True)
class _Cluster:
    """All valid samples of one scenario (every trial) for a population metric."""

    y_true: np.ndarray
    y_pred: np.ndarray
    probabilities: Optional[List[Any]]
    loss_sum: float
    count: int


# report_metric -> (per-sample loss, post-transform of the mean loss). Only metrics that are
# exactly a function of a per-sample mean take the vectorized path; all others recompute
# through compute_population_metric on every resample.
_DECOMPOSABLE: Dict[str, Tuple[Callable[[np.ndarray, np.ndarray], np.ndarray], Callable[[np.ndarray], np.ndarray]]] = {
    "accuracy": (lambda t, p: (t == p).astype(float), lambda v: v),
    "mean_absolute_error": (lambda t, p: np.abs(t - p), lambda v: v),
    "mean_squared_error": (lambda t, p: (t - p) ** 2, lambda v: v),
    "root_mean_squared_error": (lambda t, p: (t - p) ** 2, np.sqrt),
}


class _PopulationMetric:
    """One population metric of one judge: builds clusters and evaluates them."""

    def __init__(self, spec: JudgeSpec, samples: Sequence[PopulationSample]) -> None:
        self.metric: str = str(spec.report_metric)
        self.regression: bool = self.metric in REGRESSION_METRICS
        self.params: Dict[str, Any] = dict(spec.metric_params)
        valid: List[PopulationSample] = [s for s in samples if _usable(s) is not None]
        self.use_probabilities: bool = bool(valid) and all(s.probability is not None for s in valid)
        self.codes: Optional[Dict[str, int]] = None
        if not self.regression and not self.use_probabilities:
            self.codes = {
                label: i
                for i, label in enumerate(
                    sorted({str(s.y_true) for s in valid} | {str(s.y_pred) for s in valid})
                )
            }
            self._encode_params()
        self.fast = _DECOMPOSABLE.get(self.metric)

    def _code(self, label: Any) -> Any:
        assert self.codes is not None
        key: str = str(label).strip().lower()
        if key not in self.codes:
            self.codes[key] = len(self.codes)
        return self.codes[key]

    def _encode_params(self) -> None:
        if "positive_label" in self.params:
            self.params["positive_label"] = self._code(self.params["positive_label"])
        if isinstance(self.params.get("labels"), list):
            self.params["labels"] = [self._code(v) for v in self.params["labels"]]

    def _array(self, values: Sequence[Optional[str]]) -> np.ndarray:
        if self.regression:
            return np.array([float(v) for v in values], dtype=float)  # type: ignore[arg-type]
        if self.codes is not None:
            return np.array([self.codes[str(v)] for v in values], dtype=np.int64)
        return np.array([str(v) for v in values], dtype=object)

    def cluster(self, samples: Sequence[PopulationSample]) -> _Cluster:
        y_true = self._array([s.y_true for s in samples])
        y_pred = self._array([s.y_pred for s in samples])
        loss_sum: float = 0.0
        if self.fast is not None:
            loss_sum = float(self.fast[0](y_true, y_pred).sum())
        return _Cluster(
            y_true=y_true,
            y_pred=y_pred,
            probabilities=[s.probability for s in samples] if self.use_probabilities else None,
            loss_sum=loss_sum,
            count=len(samples),
        )

    def value(self, clusters: Sequence[_Cluster]) -> float:
        """The metric on the pooled samples of ``clusters`` (NaN when it is undefined)."""
        try:
            probabilities = (
                list(chain.from_iterable(c.probabilities or [] for c in clusters))
                if self.use_probabilities
                else None
            )
            with catch_warnings():
                simplefilter("ignore")  # sklearn UndefinedMetricWarning on degenerate resamples
                return compute_population_metric(
                    self.metric,
                    np.concatenate([c.y_true for c in clusters]).tolist(),
                    np.concatenate([c.y_pred for c in clusters]).tolist(),
                    probabilities=probabilities,
                    params=self.params,
                )
        except Exception as e:  # noqa: BLE001 - a metric undefined on a resample is a NaN draw
            logger.debug(f"population metric '{self.metric}' undefined on a resample: {e}")
            return float("nan")

    def fast_arrays(self, clusters: Sequence[_Cluster]) -> Tuple[np.ndarray, np.ndarray]:
        return (
            np.array([c.loss_sum for c in clusters], dtype=float),
            np.array([c.count for c in clusters], dtype=float),
        )

    def fast_value(self, loss_sum: np.ndarray, count: np.ndarray) -> np.ndarray:
        assert self.fast is not None
        with np.errstate(divide="ignore", invalid="ignore"):
            return self.fast[1](loss_sum / count)


def _usable(sample: PopulationSample) -> Optional[PopulationSample]:
    if sample.skipped or sample.y_true is None or sample.y_pred is None:
        return None
    return sample


def _group_by_scenario(samples: Sequence[PopulationSample]) -> Dict[str, List[PopulationSample]]:
    grouped: Dict[str, List[PopulationSample]] = {}
    for s in samples:
        if _usable(s) is not None:
            grouped.setdefault(s.scenario_id, []).append(s)
    return {k: grouped[k] for k in sorted(grouped)}


def _chunks(total: int, n: int) -> List[Tuple[int, int]]:
    step: int = max(1, _CHUNK_ELEMENTS // max(n, 1))
    return [(a, min(a + step, total)) for a in range(0, total, step)]


def _population_ci(
    metric: _PopulationMetric,
    clusters: Sequence[_Cluster],
    cfg: StatsConfig,
    rng: np.random.Generator,
) -> Optional[Tuple[float, float, float]]:
    """Cluster-bootstrap ``(lo, hi, se)`` of a population metric."""
    n: int = len(clusters)
    b: int = cfg.population_bootstrap_samples
    if n < 2:
        return None
    if metric.fast is not None:
        sums, counts = metric.fast_arrays(clusters)
        draws: np.ndarray = np.empty(b)
        for a, z in _chunks(b, n):
            idx = rng.integers(0, n, (z - a, n))
            draws[a:z] = metric.fast_value(sums[idx].sum(axis=1), counts[idx].sum(axis=1))
        return stats.percentile_summary(draws, cfg.ci_level)
    return stats.bootstrap_statistic_ci_se(
        clusters, metric.value, b=b, level=cfg.ci_level, rng=rng
    )


def _population_delta(
    metric: _PopulationMetric,
    base: Sequence[_Cluster],
    cand: Sequence[_Cluster],
    cfg: StatsConfig,
    rng_ci: np.random.Generator,
    rng_perm: np.random.Generator,
) -> Tuple[float, Optional[Tuple[float, float, float]], Optional[float]]:
    """Point delta, bootstrap ``(lo, hi, se)`` and permutation p-value for paired clusters."""
    n: int = len(base)
    b: int = cfg.population_bootstrap_samples
    delta: float = metric.value(cand) - metric.value(base)
    if n < 2 or not np.isfinite(delta):
        return delta, None, None
    observed: float = abs(delta) - _TOLERANCE
    boot: np.ndarray = np.empty(b)
    perm: np.ndarray = np.empty(b)
    if metric.fast is not None:
        bs, bc = metric.fast_arrays(base)
        cs, cc = metric.fast_arrays(cand)
        for a, z in _chunks(b, n):
            idx = rng_ci.integers(0, n, (z - a, n))
            boot[a:z] = metric.fast_value(cs[idx].sum(axis=1), cc[idx].sum(axis=1)) - metric.fast_value(
                bs[idx].sum(axis=1), bc[idx].sum(axis=1)
            )
            flip = rng_perm.integers(0, 2, (z - a, n)).astype(bool)
            perm[a:z] = metric.fast_value(
                np.where(flip, bs, cs).sum(axis=1), np.where(flip, bc, cc).sum(axis=1)
            ) - metric.fast_value(
                np.where(flip, cs, bs).sum(axis=1), np.where(flip, cc, bc).sum(axis=1)
            )
    else:
        for i in range(b):
            idx = rng_ci.integers(0, n, n)
            boot[i] = metric.value([cand[j] for j in idx]) - metric.value([base[j] for j in idx])
            flip = rng_perm.integers(0, 2, n).astype(bool)
            a_side = [base[j] if f else cand[j] for j, f in enumerate(flip)]
            b_side = [cand[j] if f else base[j] for j, f in enumerate(flip)]
            perm[i] = metric.value(a_side) - metric.value(b_side)
    finite_perm = perm[np.isfinite(perm)]
    p_value: float = (1 + int(np.sum(np.abs(finite_perm) >= observed))) / (len(finite_perm) + 1)
    return delta, stats.percentile_summary(boot, cfg.ci_level), p_value


# ----------------------------------------------------------- comparison building


def _rng_key(kind: str, comparison_parts: Sequence[Optional[str]]) -> str:
    return "|".join([kind, *(p or "" for p in comparison_parts)])


def _scenario_deltas(
    baseline: Mapping[str, float], candidate: Mapping[str, float], higher_is_better: bool
) -> Tuple[List[ScenarioDelta], List[ScenarioDelta]]:
    rows: List[ScenarioDelta] = [
        ScenarioDelta(
            scenario_id=s, baseline=baseline[s], candidate=candidate[s], delta=candidate[s] - baseline[s]
        )
        for s in sorted(set(baseline) & set(candidate))
    ]
    sign: float = 1.0 if higher_is_better else -1.0
    regressions = sorted((r for r in rows if sign * r.delta < 0), key=lambda r: sign * r.delta)
    improvements = sorted((r for r in rows if sign * r.delta > 0), key=lambda r: -sign * r.delta)
    return regressions[:TOP_N], improvements[:TOP_N]


def compare_record_cells(
    baseline: Mapping[str, Sequence[float]],
    candidate: Mapping[str, Sequence[float]],
    *,
    judge_id: str,
    kind: str,
    higher_is_better: bool,
    baseline_variant: str,
    candidate_variant: str,
    cfg: StatsConfig,
    baseline_run: Optional[str] = None,
    candidate_run: Optional[str] = None,
) -> PairedComparison:
    """Paired comparison of a per-record judge (scenario -> trial scores on each side).

    Scenarios scored on one side only are excluded and counted in ``n_excluded_errors``.
    ``p_adjusted`` and ``verdict`` are filled by :func:`finalize_comparisons`.
    """
    parts = [baseline_run, baseline_variant, candidate_run, candidate_variant, judge_id]
    base_means: Dict[str, float] = {
        s: float(np.mean(v)) for s, v in baseline.items() if len(v) > 0
    }
    cand_means: Dict[str, float] = {
        s: float(np.mean(v)) for s, v in candidate.items() if len(v) > 0
    }
    shared: List[str] = sorted(set(base_means) & set(cand_means))
    comparison = PairedComparison(
        judge_id=judge_id,
        kind=kind,
        higher_is_better=higher_is_better,
        baseline_variant=baseline_variant,
        candidate_variant=candidate_variant,
        baseline_run=baseline_run,
        candidate_run=candidate_run,
        n_paired=len(shared),
        n_excluded_errors=len(set(base_means) ^ set(cand_means)),
    )
    if not shared:
        return comparison
    b_arr = np.array([base_means[s] for s in shared])
    c_arr = np.array([cand_means[s] for s in shared])
    d = c_arr - b_arr
    comparison.baseline_mean = float(b_arr.mean())
    comparison.candidate_mean = float(c_arr.mean())
    comparison.delta = float(d.mean())
    boot = stats.paired_bootstrap_delta(
        d, b=cfg.bootstrap_samples, level=cfg.ci_level, rng=stats.cell_rng(cfg.seed, _rng_key("delta", parts))
    )
    if boot is not None:
        comparison.delta_ci_low, comparison.delta_ci_high, comparison.se = boot
        comparison.mde = stats.min_detectable_effect(comparison.se)
        comparison.p_value = stats.paired_permutation_pvalue(
            d, p=cfg.permutation_samples, rng=stats.cell_rng(cfg.seed, _rng_key("perm", parts))
        )
    comparison.top_regressions, comparison.top_improvements = _scenario_deltas(
        base_means, cand_means, higher_is_better
    )
    return comparison


def compare_population_cells(
    baseline: Sequence[PopulationSample],
    candidate: Sequence[PopulationSample],
    spec: JudgeSpec,
    *,
    baseline_variant: str,
    candidate_variant: str,
    cfg: StatsConfig,
    baseline_run: Optional[str] = None,
    candidate_run: Optional[str] = None,
) -> PairedComparison:
    """Paired comparison of a population metric on the scenarios both sides scored.

    The delta is ``metric(candidate) - metric(baseline)`` on shared scenarios; the
    interval is a paired cluster bootstrap and the p-value a scenario-swap permutation,
    both using ``population_bootstrap_samples`` iterations.
    """
    parts = [baseline_run, baseline_variant, candidate_run, candidate_variant, spec.judge_id]
    base_by_s = _group_by_scenario(baseline)
    cand_by_s = _group_by_scenario(candidate)
    shared: List[str] = sorted(set(base_by_s) & set(cand_by_s))
    comparison = PairedComparison(
        judge_id=spec.judge_id,
        kind=spec.kind,
        higher_is_better=spec.higher_is_better,
        baseline_variant=baseline_variant,
        candidate_variant=candidate_variant,
        baseline_run=baseline_run,
        candidate_run=candidate_run,
        n_paired=len(shared),
        n_excluded_errors=len(set(base_by_s) ^ set(cand_by_s)),
    )
    if not shared:
        return comparison
    metric = _PopulationMetric(
        spec, [s for k in shared for s in (*base_by_s[k], *cand_by_s[k])]
    )
    base_clusters = [metric.cluster(base_by_s[k]) for k in shared]
    cand_clusters = [metric.cluster(cand_by_s[k]) for k in shared]
    comparison.baseline_mean = _finite(metric.value(base_clusters))
    comparison.candidate_mean = _finite(metric.value(cand_clusters))
    delta, boot, p_value = _population_delta(
        metric,
        base_clusters,
        cand_clusters,
        cfg,
        stats.cell_rng(cfg.seed, _rng_key("delta", parts)),
        stats.cell_rng(cfg.seed, _rng_key("perm", parts)),
    )
    comparison.delta = _finite(delta)
    comparison.p_value = p_value
    if boot is not None:
        comparison.delta_ci_low, comparison.delta_ci_high, comparison.se = boot
        comparison.mde = stats.min_detectable_effect(comparison.se)
    return comparison


def _finite(value: float) -> Optional[float]:
    return float(value) if np.isfinite(value) else None


def finalize_comparisons(
    comparisons: Sequence[PairedComparison], cfg: StatsConfig
) -> List[PairedComparison]:
    """Holm-adjust p-values across one comparison family and set each verdict.

    The family is the list given (one variant pair, or one variant across two runs).
    Comparisons without a p-value (fewer than 2 paired scenarios) are left out of the
    adjustment and get ``insufficient_data``.
    """
    with_p: List[int] = [i for i, c in enumerate(comparisons) if c.p_value is not None]
    adjusted: List[float] = stats.holm_adjust([comparisons[i].p_value for i in with_p])  # type: ignore[misc]
    p_adj: Dict[int, float] = dict(zip(with_p, adjusted, strict=True))
    out: List[PairedComparison] = []
    for i, c in enumerate(comparisons):
        out.append(
            c.model_copy(
                update={
                    "p_adjusted": p_adj.get(i),
                    "verdict": stats.verdict(
                        c.delta,
                        p_adj.get(i),
                        c.n_paired,
                        higher_is_better=c.higher_is_better,
                        alpha=cfg.alpha,
                        min_effect=cfg.min_effect,
                    ),
                }
            )
        )
    return out


# --------------------------------------------------------------------- the cells


def _record_cell_stats(
    variant: str,
    spec: JudgeSpec,
    cell: Mapping[str, Sequence[float]],
    n_errors: int,
    cfg: StatsConfig,
) -> JudgeStats:
    ordered = {s: list(cell[s]) for s in sorted(cell)}
    row = JudgeStats(
        variant_id=variant,
        judge_id=spec.judge_id,
        kind=spec.kind,
        higher_is_better=spec.higher_is_better,
        n_scenarios=len(ordered),
        n_records=sum(len(v) for v in ordered.values()),
        n_errors=n_errors,
        threshold=spec.threshold,
    )
    if not ordered:
        return row
    m = stats.scenario_means(ordered)
    row.mean = float(m.mean())
    row.std = float(m.std(ddof=1)) if len(m) > 1 else None
    ci = stats.bootstrap_mean_ci_se(
        m,
        b=cfg.bootstrap_samples,
        level=cfg.ci_level,
        rng=stats.cell_rng(cfg.seed, f"ci|{variant}|{spec.judge_id}"),
    )
    if ci is not None:
        row.ci_low, row.ci_high, row.se = ci
        row.mde = stats.min_detectable_effect(row.se)
    row.within_scenario_std = stats.within_scenario_std(ordered)
    if spec.threshold is not None:
        passes: Dict[str, List[bool]] = {
            s: [x >= spec.threshold for x in v] for s, v in ordered.items()
        }
        p = stats.scenario_means({s: [float(b) for b in v] for s, v in passes.items()})
        row.pass_rate = float(p.mean())
        pass_ci = stats.bootstrap_mean_ci(
            p,
            b=cfg.bootstrap_samples,
            level=cfg.ci_level,
            rng=stats.cell_rng(cfg.seed, f"pass|{variant}|{spec.judge_id}"),
        )
        if pass_ci is not None:
            row.pass_ci_low, row.pass_ci_high = pass_ci
        row.flake_rate = stats.flake_rate(passes)
    return row


def _population_cell_stats(
    variant: str,
    spec: JudgeSpec,
    samples: Sequence[PopulationSample],
    cfg: StatsConfig,
    warnings: List[str],
) -> JudgeStats:
    by_scenario = _group_by_scenario(samples)
    n_valid: int = sum(len(v) for v in by_scenario.values())
    row = JudgeStats(
        variant_id=variant,
        judge_id=spec.judge_id,
        kind=spec.kind,
        higher_is_better=spec.higher_is_better,
        n_scenarios=len(by_scenario),
        n_records=n_valid,
        n_errors=len(samples) - n_valid,
        population=True,
    )
    if not by_scenario:
        return row
    metric = _PopulationMetric(spec, [s for v in by_scenario.values() for s in v])
    clusters = [metric.cluster(v) for v in by_scenario.values()]
    row.mean = _finite(metric.value(clusters))
    if row.mean is None:
        warnings.append(f"{variant} / {spec.judge_id}: metric '{metric.metric}' is undefined on the samples")
        return row
    ci = _population_ci(
        metric, clusters, cfg, stats.cell_rng(cfg.seed, f"ci|{variant}|{spec.judge_id}")
    )
    if ci is not None:
        row.ci_low, row.ci_high, row.se = ci
        row.mde = stats.min_detectable_effect(row.se)
    return row


def _variant_stats(
    table: ScoreTable, variants: Sequence[str], raw_records: Optional[Sequence[Mapping[str, Any]]]
) -> List[VariantStats]:
    counts: Dict[str, List[int]] = {}
    versions: Dict[str, Optional[str]] = {}
    if raw_records is not None:
        for r in raw_records:
            c = counts.setdefault(r["variant_id"], [0, 0])
            c[0] += 1
            c[1] += 1 if r.get("error") is not None else 0
            if versions.get(r["variant_id"]) is None:
                versions[r["variant_id"]] = r.get("model_version")
    else:
        seen: Dict[str, Dict[Tuple[str, int], bool]] = {}
        for row in table.rows:
            key = (row.scenario_id, row.trial)
            seen.setdefault(row.variant_id, {})[key] = seen.get(row.variant_id, {}).get(key, False) or row.errored
        counts = {v: [len(k), sum(k.values())] for v, k in seen.items()}
    ordered = [v for v in variants if v in counts] + [v for v in counts if v not in variants]
    return [
        VariantStats(
            variant_id=v,
            model_version=versions.get(v),
            n_records=counts[v][0],
            n_errors=counts[v][1],
            error_rate=counts[v][1] / counts[v][0] if counts[v][0] else 0.0,
        )
        for v in ordered
    ]


def _default_spec(judge_id: str) -> JudgeSpec:
    return JudgeSpec(judge_id=judge_id, type="unknown", kind="unknown", config_hash="")


@dataclass
class _Layout:
    """What a table contains, indexed for cell lookups (config order preserved)."""

    cells: Dict[Tuple[str, str], Dict[str, List[float]]]
    errored: Dict[Tuple[str, str], int]
    population: Dict[Tuple[str, str], List[PopulationSample]]
    variants: List[str]
    judge_ids: List[str]


def _layout(table: ScoreTable, specs: Mapping[str, JudgeSpec], variants: Sequence[str]) -> _Layout:
    errored: Dict[Tuple[str, str], int] = {}
    for row in table.rows:
        key = (row.variant_id, row.judge_id)
        errored[key] = errored.get(key, 0) + (1 if row.errored else 0)
    population: Dict[Tuple[str, str], List[PopulationSample]] = {}
    for sample in table.population:
        population.setdefault((sample.variant_id, sample.metric_id), []).append(sample)
    present: List[Tuple[str, str]] = [*errored, *population]
    in_data = {v for v, _ in present}
    judge_ids: List[str] = list(specs)
    judge_ids += [j for _, j in present if j not in judge_ids]
    return _Layout(
        cells=table.by_cell(),
        errored=errored,
        population=population,
        variants=[v for v in variants if v in in_data] + sorted(in_data - set(variants)),
        judge_ids=list(dict.fromkeys(judge_ids)),
    )


def _judge_cells(
    layout: _Layout, specs: Mapping[str, JudgeSpec], cfg: StatsConfig, warnings: List[str]
) -> List[JudgeStats]:
    judges: List[JudgeStats] = []
    for variant in layout.variants:
        for judge_id in layout.judge_ids:
            spec = specs.get(judge_id) or _default_spec(judge_id)
            key = (variant, judge_id)
            if key in layout.population and spec.report_metric:
                judges.append(
                    _population_cell_stats(variant, spec, layout.population[key], cfg, warnings)
                )
            elif key in layout.errored:
                row = _record_cell_stats(
                    variant, spec, layout.cells.get(key, {}), layout.errored[key], cfg
                )
                judges.append(row)
                if row.n_scenarios == 0:
                    warnings.append(f"{variant} / {judge_id}: no scored records")
    return judges


def _variant_pair_family(
    layout: _Layout,
    specs: Mapping[str, JudgeSpec],
    reference: str,
    variant: str,
    cfg: StatsConfig,
) -> List[PairedComparison]:
    """Every judge's comparison of ``variant`` against ``reference`` (before Holm)."""
    family: List[PairedComparison] = []
    for judge_id in layout.judge_ids:
        spec = specs.get(judge_id) or _default_spec(judge_id)
        base_key, cand_key = (reference, judge_id), (variant, judge_id)
        if spec.report_metric and base_key in layout.population and cand_key in layout.population:
            family.append(
                compare_population_cells(
                    layout.population[base_key],
                    layout.population[cand_key],
                    spec,
                    baseline_variant=reference,
                    candidate_variant=variant,
                    cfg=cfg,
                )
            )
        elif base_key in layout.errored and cand_key in layout.errored:
            family.append(
                compare_record_cells(
                    layout.cells.get(base_key, {}),
                    layout.cells.get(cand_key, {}),
                    judge_id=judge_id,
                    kind=spec.kind,
                    higher_is_better=spec.higher_is_better,
                    baseline_variant=reference,
                    candidate_variant=variant,
                    cfg=cfg,
                )
            )
    return family


def _within_run_comparisons(
    layout: _Layout,
    specs: Mapping[str, JudgeSpec],
    variants: Sequence[str],
    cfg: StatsConfig,
    warnings: List[str],
) -> List[PairedComparison]:
    reference: str = cfg.reference_variant or (variants[0] if variants else "")
    if reference not in layout.variants:
        return []
    comparisons: List[PairedComparison] = []
    for variant in (v for v in layout.variants if v != reference):
        family = _variant_pair_family(layout, specs, reference, variant, cfg)
        comparisons.extend(finalize_comparisons(family, cfg))
        excluded: int = max((c.n_excluded_errors for c in family), default=0)
        if excluded:
            warnings.append(
                f"{variant} vs {reference}: {excluded} scenarios errored on one side "
                "only and are excluded from deltas"
            )
    return comparisons


def compute_run_stats(
    table: ScoreTable,
    specs: Mapping[str, JudgeSpec],
    variants: Sequence[str],
    cfg: StatsConfig,
    *,
    raw_records: Optional[Sequence[Mapping[str, Any]]] = None,
    log: Optional[logging.Logger] = None,
) -> RunStats:
    """Compute every statistic of a run.

    Cells are emitted in config order (variants, then judges in spec order). Errored
    rows never enter a mean. ``raw_records`` supplies the SUT error counts; without it
    they are approximated from the table. ``log`` receives the timing line (default: the
    module logger).
    """
    started: float = time.perf_counter()
    warnings: List[str] = []
    with tracer.start_as_current_span("stats.compute") as span:
        layout = _layout(table, specs, variants)
        judges = _judge_cells(layout, specs, cfg, warnings)
        comparisons = _within_run_comparisons(layout, specs, variants, cfg, warnings)
        span.set_attribute("n_cells", len(judges))
        span.set_attribute("n_scenarios", max((j.n_scenarios for j in judges), default=0))
    (log or logger).debug(
        f"Computed statistics for {len(judges)} judge cells in {time.perf_counter() - started:.2f}s"
    )
    return RunStats(
        run_id=table.run_id,
        trials=table.trials,
        stats_config=cfg,
        variants=_variant_stats(table, variants, raw_records),
        judges=judges,
        comparisons=comparisons,
        warnings=warnings,
    )


# --------------------------------------------------------------------- the file


def _read_raw_records(run_dir: Path) -> Optional[List[Dict[str, Any]]]:
    raw = run_dir / "results_raw.jsonl"
    if not raw.exists():
        return None
    return [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()]


def _snapshot_variants(run_dir: Path) -> List[str]:
    snapshot = run_dir / ".config" / "eval_config.json"
    if snapshot.exists():
        variants: Any = json.loads(snapshot.read_text(encoding="utf-8")).get("variants")
        if isinstance(variants, list):
            return [str(v) for v in variants]
    return []


def _stale(stats_file: Path, run_dir: Path) -> bool:
    """True when a scoring input is newer than ``run_stats.json`` (e.g. a re-judge)."""
    mtime: float = stats_file.stat().st_mtime
    inputs = ("results_judged.jsonl", "results_deterministic.json", "judge_specs.json")
    return any((run_dir / n).exists() and (run_dir / n).stat().st_mtime > mtime for n in inputs)


def load_or_compute_run_stats(
    run_dir: Path,
    cfg: StatsConfig,
    *,
    write: bool = True,
    variants: Optional[Sequence[str]] = None,
    force: bool = False,
    fallback_eval_config: Optional[EvalConfig] = None,
    log: Optional[logging.Logger] = None,
) -> RunStats:
    """Return the run's statistics, reusing ``run_stats.json`` when it is current.

    The stored file is reused only when its embedded ``stats_config`` equals ``cfg``,
    it validates, no scoring input is newer, and ``force`` is false. Otherwise the
    statistics are recomputed (and atomically written when ``write``).

    Args:
        run_dir: The run directory.
        cfg: Statistics settings (the eval config's ``stats``).
        write: Persist a recomputed result.
        variants: Variant keys in config order; defaults to the run's config snapshot,
            then to the order records appear in.
        force: Recompute even when the stored file is current (a judge pass just ran).
        fallback_eval_config: Used to derive judge specs when the run has no
            ``judge_specs.json`` and no config snapshot.
        log: Logger for progress and warnings (default: the module logger). CLI callers
            pass the application logger.
    """
    stats_file: Path = run_dir / RUN_STATS_FILE
    if stats_file.exists() and not force:
        try:
            stored = RunStats.model_validate_json(stats_file.read_text(encoding="utf-8"))
            if stored.stats_config == cfg and not _stale(stats_file, run_dir):
                return stored
        except (ValidationError, ValueError, OSError):
            (log or logger).warning(f"{stats_file} is unreadable or invalid; recomputing")

    table: ScoreTable = load_score_table(run_dir)
    raw: Optional[List[Dict[str, Any]]] = _read_raw_records(run_dir)
    order: List[str] = list(variants) if variants else _snapshot_variants(run_dir)
    for source in (raw or []):
        if source["variant_id"] not in order:
            order.append(source["variant_id"])
    scored: bool = (run_dir / "results_judged.jsonl").exists() or (
        run_dir / "results_deterministic.json"
    ).exists()
    # Specs only matter for scores; an unjudged run has none, and asking would warn needlessly.
    specs = load_judge_specs(run_dir, fallback_eval_config) if scored else {}
    result = compute_run_stats(table, specs, order, cfg, raw_records=raw, log=log)
    if write:
        atomic_write_text(stats_file, json.dumps(result.model_dump(mode="json"), indent=2))
    return result


def low_power_note(run_stats: RunStats) -> Optional[str]:
    """The low-power note, or ``None`` when every cell has enough scenarios.

    ``mde`` is the largest minimum detectable effect across comparisons when any exist,
    else across judge means; ``n`` is the smallest scenario count.
    """
    scored = [j for j in run_stats.judges if j.n_scenarios > 0]
    if not scored:
        return None
    n: int = min(j.n_scenarios for j in scored)
    if n >= run_stats.stats_config.low_power_scenarios:
        return None
    pool: List[Optional[float]] = (
        [c.mde for c in run_stats.comparisons] if run_stats.comparisons else [j.mde for j in scored]
    )
    mdes: List[float] = [m for m in pool if m is not None]
    tail: str = (
        f"differences under ~{max(mdes):.2f} are unlikely to be detected."
        if mdes
        else "differences are unlikely to be detected."
    )
    return f"Only {n} scenarios: confidence intervals are wide; {tail}"
