"""
CI gates: pure evaluation of gate rules against run statistics and a baseline comparison.

``evaluate_gates`` never raises for quality outcomes. A failed rule, a missing baseline
and missing statistics all become :class:`GateResult` rows, and anything that cannot be
established fails closed. ``max_regression`` reads the **unadjusted** ``p_value`` of the
paired comparison (the Holm-adjusted value belongs to the family of judges, not to a
single gate).
"""

from typing import TYPE_CHECKING, Dict, List, Literal, Optional, Sequence, Set, Tuple

from pydantic import BaseModel

from gavel_ai.core.run_stats import JudgeStats, PairedComparison, RunStats
from gavel_ai.models.config import GATE_CONDITIONS, GateRule

if TYPE_CHECKING:
    from gavel_ai.core.compare import CompareResult

GateStatus = Literal["pass", "fail", "skip"]

NO_STATS_REASON = "no statistics available: see run.log"
NO_BASELINE_REASON = "no baseline"


class GateResult(BaseModel):
    """The outcome of one rule for one (variant, judge)."""

    judge_id: Optional[str] = None
    variant_id: Optional[str] = None
    rule: str
    status: GateStatus
    observed: Optional[str] = None
    reason: Optional[str] = None
    note: Optional[str] = None


class GateReport(BaseModel):
    """All gate outcomes of a run (persisted as ``gates.json``)."""

    schema_version: Literal[1] = 1
    run_id: str
    baseline_run: Optional[str] = None
    results: List[GateResult]

    @property
    def passed(self) -> bool:
        """True when no gate failed (skipped gates do not fail a run)."""
        return all(r.status != "fail" for r in self.results)

    def count(self, status: GateStatus) -> int:
        """Number of results with the given status."""
        return sum(1 for r in self.results if r.status == status)


def parse_cli_rule(text: str) -> GateRule:
    """Parse ``JUDGE=VALUE`` (``--fail-under``) into a ``min_mean`` rule.

    Raises:
        ValueError: when the text is not ``JUDGE=VALUE`` with a numeric value.
    """
    judge, sep, raw = text.rpartition("=")
    judge = judge.strip()
    if not sep or not judge or not raw.strip():
        raise ValueError(f"expected JUDGE=VALUE (e.g. correctness=0.8), got '{text}'")
    try:
        value: float = float(raw)
    except ValueError:
        raise ValueError(f"'{raw.strip()}' is not a number in '{text}'") from None
    return GateRule(judge=judge, min_mean=value)


def _num(value: float) -> str:
    return f"{value:.2f}" if round(value, 2) == value else f"{value:g}"


def _rule_text(rule: GateRule) -> str:
    name: str = next(n for n in GATE_CONDITIONS if getattr(rule, n) is not None)
    return f"{name} {_num(getattr(rule, name))}"


def _interval(low: Optional[float], high: Optional[float]) -> str:
    return "" if low is None or high is None else f" [{low:.2f}, {high:.2f}]"


def _signed_interval(low: Optional[float], high: Optional[float]) -> str:
    return "" if low is None or high is None else f" [{low:+.2f}, {high:+.2f}]"


def _fail(judge: Optional[str], variant: Optional[str], rule: str, reason: str) -> GateResult:
    return GateResult(judge_id=judge, variant_id=variant, rule=rule, status="fail", reason=reason)


def _absolute(rule: GateRule, variant: str, cell: Optional[JudgeStats]) -> GateResult:
    text: str = _rule_text(rule)
    if cell is None:
        return _fail(rule.judge, variant, text, f"{NO_STATS_REASON} for judge '{rule.judge}'")
    if cell.mean is None:
        return _fail(rule.judge, variant, text, "no scored records")
    mean_text: str = f"{cell.mean:.2f}{_interval(cell.ci_low, cell.ci_high)}"

    def result(ok: bool, observed: str) -> GateResult:
        return GateResult(
            judge_id=rule.judge, variant_id=variant, rule=text,
            status="pass" if ok else "fail", observed=observed,
        )

    if rule.min_mean is not None:
        return result(cell.mean >= rule.min_mean, mean_text)
    if rule.max_mean is not None:
        return result(cell.mean <= rule.max_mean, mean_text)
    if rule.min_ci_low is not None:
        if cell.ci_low is None:
            return _fail(rule.judge, variant, text, "no confidence interval (need at least 2 scenarios)")
        return result(cell.ci_low >= rule.min_ci_low, mean_text)
    assert rule.min_pass_rate is not None
    if cell.pass_rate is None:
        return _fail(rule.judge, variant, text, "no pass rate (the judge has no threshold)")
    return result(
        cell.pass_rate >= rule.min_pass_rate,
        f"{cell.pass_rate:.2f}{_interval(cell.pass_ci_low, cell.pass_ci_high)}",
    )


_EXACT_MAX_N = 12  # mirrors stats.paired_permutation_pvalue(exact_max_n=12)


def _underpowered_note(rule: GateRule, c: PairedComparison, alpha: float) -> Optional[str]:
    assert rule.max_regression is not None
    if c.mde is not None and c.mde > rule.max_regression:
        return (
            f"underpowered: at {c.n_paired} scenarios this run could only detect changes "
            f"larger than ~{c.mde:.2f}; a smaller regression would pass."
        )
    if rule.require_significance and 0 < c.n_paired <= _EXACT_MAX_N and 2.0 / 2**c.n_paired >= alpha:
        return (
            f"underpowered: with {c.n_paired} paired scenarios the exact permutation test cannot "
            f"reach p < {alpha:g}; a regression could never be flagged as significant."
        )
    if c.se == 0 and c.delta:
        return (
            f"underpowered: the bootstrap standard error is 0 at {c.n_paired} scenarios "
            "(identical differences), so the minimum detectable effect is not meaningful."
        )
    return None


def _regression(rule: GateRule, variant: str, c: PairedComparison, alpha: float) -> GateResult:
    assert rule.max_regression is not None
    text: str = _rule_text(rule)
    if c.delta is None:
        reason: str = (
            "no paired scenarios to compare"
            if c.n_paired == 0
            else "metric is undefined for this comparison (no finite delta)"
        )
        return _fail(c.judge_id, variant, text, reason)
    observed: str = (
        f"Δ {c.delta:+.2f}{_signed_interval(c.delta_ci_low, c.delta_ci_high)}, "
        f"p {'n/a' if c.p_value is None else f'{c.p_value:.3g}'} (unadjusted)"
    )
    worse_by: float = -(c.delta if c.higher_is_better else -c.delta)
    if worse_by <= rule.max_regression:
        failed = False
    elif not rule.require_significance:
        failed = True
    elif c.p_value is None:
        return GateResult(
            judge_id=c.judge_id, variant_id=variant, rule=text, status="fail", observed=observed,
            reason="cannot assess significance (fewer than 2 paired scenarios)",
        )
    else:
        failed = c.p_value < alpha
    note: Optional[str] = None
    if not failed:
        note = _underpowered_note(rule, c, alpha)
    return GateResult(
        judge_id=c.judge_id, variant_id=variant, rule=text,
        status="fail" if failed else "pass", observed=observed, note=note,
    )


def _missing_baseline(rule: GateRule, on_missing: Literal["skip", "fail"]) -> GateResult:
    return GateResult(
        judge_id=rule.judge, variant_id=rule.variant, rule=_rule_text(rule),
        status="skip" if on_missing == "skip" else "fail", reason=NO_BASELINE_REASON,
    )


def _regression_rows(
    rule: GateRule,
    compare: Optional["CompareResult"],
    baseline_missing: bool,
    on_missing_baseline: Literal["skip", "fail"],
    alpha: float,
    run_stats: Optional[RunStats] = None,
) -> List[GateResult]:
    if baseline_missing:
        return [_missing_baseline(rule, on_missing_baseline)]
    text: str = _rule_text(rule)
    if compare is None:
        return [_fail(rule.judge, rule.variant, text, "comparison unavailable: see run.log")]
    by_variant: Dict[str, List[PairedComparison]] = {}
    for c in compare.comparisons:
        by_variant.setdefault(c.candidate_variant, []).append(c)
    variants: List[str] = [rule.variant] if rule.variant else list(by_variant)
    rows: List[GateResult] = []
    for variant in variants:
        pool: List[PairedComparison] = by_variant.get(variant, [])
        chosen: List[PairedComparison] = (
            pool if rule.judge == "*" else [c for c in pool if c.judge_id == rule.judge]
        )
        if not chosen:
            rows.append(
                _fail(rule.judge, variant, text, f"no comparison for judge '{rule.judge}' on variant '{variant}'")
            )
        rows.extend(_regression(rule, variant, c, alpha) for c in chosen)
    if rule.judge == "*" and run_stats is not None:
        rows.extend(_unmatched_rows(rule, text, run_stats, by_variant))
    if not rows:
        rows.append(_fail(rule.judge, rule.variant, text, "no comparisons available"))
    return rows


def _unmatched_rows(
    rule: GateRule, text: str, run_stats: RunStats, by_variant: Dict[str, List[PairedComparison]]
) -> List[GateResult]:
    """SKIP rows for candidate variants/judges a ``*`` rule could not compare."""
    seen: Set[Tuple[str, str]] = set()
    rows: List[GateResult] = []
    for cell in run_stats.judges:
        if rule.variant and cell.variant_id != rule.variant:
            continue
        key: Tuple[str, str] = (cell.variant_id, cell.judge_id)
        if key in seen:
            continue
        seen.add(key)
        if any(c.judge_id == cell.judge_id for c in by_variant.get(cell.variant_id, [])):
            continue
        rows.append(
            GateResult(
                judge_id=cell.judge_id, variant_id=cell.variant_id, rule=text, status="skip",
                reason="not in baseline",
            )
        )
    return rows


def _error_rate_rows(max_error_rate: float, run_stats: Optional[RunStats]) -> List[GateResult]:
    text: str = f"max_error_rate {_num(max_error_rate)}"
    if run_stats is None:
        return [_fail(None, None, text, NO_STATS_REASON)]
    return [
        GateResult(
            judge_id=None, variant_id=v.variant_id, rule=text,
            status="fail" if v.error_rate > max_error_rate else "pass",
            observed=f"{v.error_rate:.3f} ({v.n_errors} of {v.n_records})",
        )
        for v in run_stats.variants
    ]


def evaluate_gates(
    rules: Sequence[GateRule],
    run_stats: Optional[RunStats],
    compare: Optional["CompareResult"],
    *,
    run_id: str,
    baseline_run: Optional[str],
    baseline_missing: bool,
    on_missing_baseline: Literal["skip", "fail"],
    alpha: float,
    max_error_rate: Optional[float] = None,
) -> GateReport:
    """Evaluate every rule; never raises for a quality outcome.

    Args:
        rules: Gate rules (configured plus any ``--fail-under`` rules).
        run_stats: The run's statistics; ``None`` fails every gate closed.
        compare: Comparison against the baseline, needed only by ``max_regression``.
        run_id: The candidate run id.
        baseline_run: The baseline run id, when one was resolved.
        baseline_missing: True when no baseline could be resolved.
        on_missing_baseline: ``"skip"`` or ``"fail"`` for regression rules without a baseline.
        alpha: Significance level for regression rules (the unadjusted p-value is compared).
        max_error_rate: Optional per-variant SUT error-rate ceiling.
    """
    results: List[GateResult] = []
    for rule in rules:
        if rule.max_regression is not None:
            results.extend(
                _regression_rows(
                    rule, compare, baseline_missing, on_missing_baseline, alpha, run_stats
                )
            )
        elif run_stats is None:
            results.append(_fail(rule.judge, rule.variant, _rule_text(rule), NO_STATS_REASON))
        else:
            variants: List[str] = (
                [rule.variant] if rule.variant else [v.variant_id for v in run_stats.variants]
            )
            for variant in variants:
                cell = next(
                    (j for j in run_stats.judges if j.variant_id == variant and j.judge_id == rule.judge),
                    None,
                )
                results.append(_absolute(rule, variant, cell))
    if max_error_rate is not None:
        results.extend(_error_rate_rows(max_error_rate, run_stats))
    return GateReport(run_id=run_id, baseline_run=baseline_run, results=results)
