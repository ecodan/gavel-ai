"""evaluate_gates, parse_cli_rule and the GateReport model (100% line coverage)."""

from typing import Any, List, Literal, Optional

import pytest

from gavel_ai.core.compare import CompareResult
from gavel_ai.core.gates import GateReport, GateResult, evaluate_gates, parse_cli_rule
from gavel_ai.core.run_stats import JudgeStats, PairedComparison, RunStats, VariantStats
from gavel_ai.models.config import GateRule, StatsConfig

pytestmark = pytest.mark.unit


def judge_stats(variant: str = "haiku", judge: str = "correctness", **kw: Any) -> JudgeStats:
    base = dict(variant_id=variant, judge_id=judge, kind="llm", higher_is_better=True,
                n_scenarios=40, n_records=40, n_errors=0, mean=0.76, ci_low=0.72, ci_high=0.80,
                pass_rate=0.7, pass_ci_low=0.55, pass_ci_high=0.83)
    base.update(kw)
    return JudgeStats(**base)


def stats(judges: Optional[List[JudgeStats]] = None, errors: int = 3) -> RunStats:
    return RunStats(
        run_id="run-b", trials=1, stats_config=StatsConfig(),
        variants=[VariantStats(variant_id="haiku", model_version=None, n_records=120,
                               n_errors=errors, error_rate=errors / 120)],
        judges=judges if judges is not None else [judge_stats()], comparisons=[],
    )


def comparison(judge: str = "correctness", variant: str = "haiku", **kw: Any) -> PairedComparison:
    base = dict(judge_id=judge, kind="llm", higher_is_better=True, baseline_variant=variant,
                candidate_variant=variant, n_paired=30, baseline_mean=0.84, candidate_mean=0.79,
                delta=-0.05, delta_ci_low=-0.08, delta_ci_high=-0.02, p_value=0.03, p_adjusted=0.09,
                mde=0.01, verdict="regressed")
    base.update(kw)
    return PairedComparison(**base)


def compare_of(*comps: PairedComparison) -> CompareResult:
    return CompareResult(eval_name="e", candidate_run="run-b", baseline_run="run-a",
                         shared_scenarios=30, only_in_baseline=0, only_in_candidate=0,
                         comparisons=list(comps))


def evaluate(rules: List[GateRule], run_stats: Optional[RunStats] = None,
             compare: Optional[CompareResult] = None, *, missing: bool = False,
             on_missing: Literal["skip", "fail"] = "skip", max_error_rate: Optional[float] = None,
             ) -> GateReport:
    return evaluate_gates(rules, run_stats, compare, run_id="run-b", baseline_run="run-a",
                          baseline_missing=missing, on_missing_baseline=on_missing, alpha=0.05,
                          max_error_rate=max_error_rate)


def only(report: GateReport) -> GateResult:
    assert len(report.results) == 1
    return report.results[0]


class TestParseCliRule:
    def test_parses_judge_and_value(self) -> None:
        rule = parse_cli_rule("correctness=0.8")
        assert (rule.judge, rule.min_mean) == ("correctness", 0.8)

    def test_judge_id_may_contain_equals(self) -> None:
        assert parse_cli_rule("a=b=0.5").judge == "a=b"

    @pytest.mark.parametrize("text", ["correctness", "=0.5", "x=", "x=abc"])
    def test_malformed_raises(self, text: str) -> None:
        with pytest.raises(ValueError):
            parse_cli_rule(text)


class TestReport:
    def test_passed_ignores_skips(self) -> None:
        report = GateReport(run_id="r", results=[
            GateResult(rule="x", status="skip"), GateResult(rule="y", status="pass")])
        assert report.passed and report.count("skip") == 1

    def test_failed_report_not_passed(self) -> None:
        assert not GateReport(run_id="r", results=[GateResult(rule="x", status="fail")]).passed


class TestAbsoluteRules:
    def test_min_mean_fail_and_pass(self) -> None:
        fail = only(evaluate([GateRule(judge="correctness", min_mean=0.8)], stats()))
        assert fail.status == "fail" and fail.observed == "0.76 [0.72, 0.80]"
        assert fail.rule == "min_mean 0.80" and fail.variant_id == "haiku"
        assert only(evaluate([GateRule(judge="correctness", min_mean=0.7)], stats())).status == "pass"

    def test_max_mean(self) -> None:
        assert only(evaluate([GateRule(judge="correctness", max_mean=0.7)], stats())).status == "fail"
        assert only(evaluate([GateRule(judge="correctness", max_mean=0.9)], stats())).status == "pass"

    def test_min_ci_low(self) -> None:
        assert only(evaluate([GateRule(judge="correctness", min_ci_low=0.75)], stats())).status == "fail"
        assert only(evaluate([GateRule(judge="correctness", min_ci_low=0.7)], stats())).status == "pass"

    def test_min_ci_low_without_ci_fails_closed(self) -> None:
        run_stats = stats([judge_stats(ci_low=None, ci_high=None)])
        result = only(evaluate([GateRule(judge="correctness", min_ci_low=0.1)], run_stats))
        assert result.status == "fail" and "no confidence interval" in (result.reason or "")

    def test_min_pass_rate(self) -> None:
        assert only(evaluate([GateRule(judge="correctness", min_pass_rate=0.8)], stats())).status == "fail"
        ok = only(evaluate([GateRule(judge="correctness", min_pass_rate=0.6)], stats()))
        assert ok.status == "pass" and ok.observed == "0.70 [0.55, 0.83]"

    def test_min_pass_rate_without_threshold_fails_closed(self) -> None:
        run_stats = stats([judge_stats(pass_rate=None)])
        assert only(evaluate([GateRule(judge="correctness", min_pass_rate=0.1)], run_stats)).status == "fail"

    def test_mean_without_ci_prints_just_the_mean(self) -> None:
        run_stats = stats([judge_stats(ci_low=None, ci_high=None)])
        assert only(evaluate([GateRule(judge="correctness", min_mean=0.1)], run_stats)).observed == "0.76"

    def test_no_scored_records_fails_closed(self) -> None:
        run_stats = stats([judge_stats(mean=None)])
        result = only(evaluate([GateRule(judge="correctness", min_mean=0.1)], run_stats))
        assert result.status == "fail" and result.reason == "no scored records"

    def test_unknown_judge_fails_closed(self) -> None:
        result = only(evaluate([GateRule(judge="ghost", min_mean=0.1)], stats()))
        assert result.status == "fail" and "no statistics" in (result.reason or "")

    def test_variant_expansion_and_explicit_variant(self) -> None:
        run_stats = stats([judge_stats("a"), judge_stats("b", mean=0.9)])
        run_stats.variants = [VariantStats(variant_id=v, model_version=None, n_records=1,
                                           n_errors=0, error_rate=0.0) for v in ("a", "b")]
        both = evaluate([GateRule(judge="correctness", min_mean=0.8)], run_stats)
        assert [(r.variant_id, r.status) for r in both.results] == [("a", "fail"), ("b", "pass")]
        one = evaluate([GateRule(judge="correctness", variant="b", min_mean=0.8)], run_stats)
        assert [r.variant_id for r in one.results] == ["b"]

    def test_missing_stats_fail_closed_with_reason(self) -> None:
        report = evaluate([GateRule(judge="correctness", min_mean=0.1)], None, max_error_rate=0.1)
        assert [r.status for r in report.results] == ["fail", "fail"]
        assert all("no statistics" in (r.reason or "") for r in report.results)
        assert not report.passed


class TestRegressionRules:
    rule = GateRule(judge="correctness", max_regression=0.02)

    def test_uses_unadjusted_p_value(self) -> None:
        # p 0.03 < alpha 0.05 even though p_adjusted 0.09 is not: the gate fails.
        result = only(evaluate([self.rule], None, compare_of(comparison())))
        assert result.status == "fail"
        assert "p 0.03 (unadjusted)" in (result.observed or "")
        assert "Δ -0.05 [-0.08, -0.02]" in (result.observed or "")

    def test_not_significant_passes_with_underpowered_note(self) -> None:
        c = comparison(p_value=0.20, mde=0.06)
        result = only(evaluate([self.rule], None, compare_of(c)))
        assert result.status == "pass" and (result.note or "").startswith("underpowered")
        assert "~0.06" in (result.note or "") and "30 scenarios" in (result.note or "")

    def test_no_note_when_powered(self) -> None:
        result = only(evaluate([self.rule], None, compare_of(comparison(p_value=0.2, mde=0.01))))
        assert result.status == "pass" and result.note is None

    def test_small_drop_within_limit_passes(self) -> None:
        c = comparison(delta=-0.01, p_value=0.001, mde=None)
        assert only(evaluate([self.rule], None, compare_of(c))).status == "pass"

    def test_require_significance_false_fails_on_any_excess_drop(self) -> None:
        rule = GateRule(judge="correctness", max_regression=0.02, require_significance=False)
        assert only(evaluate([rule], None, compare_of(comparison(p_value=0.9)))).status == "fail"

    def test_lower_is_better_direction(self) -> None:
        worse = comparison(higher_is_better=False, delta=0.05)
        better = comparison(higher_is_better=False, delta=-0.05)
        assert only(evaluate([self.rule], None, compare_of(worse))).status == "fail"
        assert only(evaluate([self.rule], None, compare_of(better))).status == "pass"

    def test_improvement_passes(self) -> None:
        assert only(evaluate([self.rule], None, compare_of(comparison(delta=0.05)))).status == "pass"

    def test_excess_drop_without_p_value_fails_closed(self) -> None:
        c = comparison(p_value=None)
        result = only(evaluate([self.rule], None, compare_of(c)))
        assert result.status == "fail" and "significance" in (result.reason or "")
        assert "p n/a" in (result.observed or "")

    def test_no_delta_fails_closed(self) -> None:
        c = comparison(delta=None, delta_ci_low=None, delta_ci_high=None, p_value=None)
        assert only(evaluate([self.rule], None, compare_of(c))).status == "fail"

    def test_wildcard_expands_over_judges_and_variants(self) -> None:
        comps = [comparison("a", "v1"), comparison("b", "v1", delta=0.0, p_value=0.9),
                 comparison("a", "v2", delta=0.0, p_value=0.9)]
        report = evaluate([GateRule(judge="*", max_regression=0.02)], None, compare_of(*comps))
        assert [(r.variant_id, r.judge_id, r.status) for r in report.results] == [
            ("v1", "a", "fail"), ("v1", "b", "pass"), ("v2", "a", "pass")]

    def test_named_variant_without_comparison_fails_closed(self) -> None:
        rule = GateRule(judge="correctness", variant="ghost", max_regression=0.02)
        result = only(evaluate([rule], None, compare_of(comparison())))
        assert result.status == "fail" and "no comparison" in (result.reason or "")

    def test_named_judge_without_comparison_fails_closed(self) -> None:
        rule = GateRule(judge="ghost", max_regression=0.02)
        assert only(evaluate([rule], None, compare_of(comparison()))).status == "fail"

    def test_empty_comparison_fails_closed(self) -> None:
        rule = GateRule(judge="*", max_regression=0.02)
        result = only(evaluate([rule], None, compare_of()))
        assert result.status == "fail" and "no comparisons" in (result.reason or "")

    def test_missing_baseline_skip_and_fail(self) -> None:
        skip = only(evaluate([self.rule], None, None, missing=True))
        assert (skip.status, skip.reason) == ("skip", "no baseline")
        fail = only(evaluate([self.rule], None, None, missing=True, on_missing="fail"))
        assert fail.status == "fail"

    def test_comparison_unavailable_fails_closed(self) -> None:
        result = only(evaluate([self.rule], None, None))
        assert result.status == "fail" and "comparison unavailable" in (result.reason or "")

    def test_regression_rules_ignore_missing_run_stats(self) -> None:
        assert only(evaluate([self.rule], None, compare_of(comparison(delta=0.1)))).status == "pass"


class TestErrorRate:
    def test_fail_row_per_variant(self) -> None:
        result = only(evaluate([], stats(errors=3), max_error_rate=0.02))
        assert (result.status, result.variant_id, result.judge_id) == ("fail", "haiku", None)
        assert result.observed == "0.025 (3 of 120)" and result.rule == "max_error_rate 0.02"

    def test_pass(self) -> None:
        assert only(evaluate([], stats(errors=1), max_error_rate=0.05)).status == "pass"


def test_underpowered_note_when_exact_test_cannot_reach_significance() -> None:
    comp = comparison(n_paired=5, delta=-0.01, se=0.0, mde=0.0, p_value=0.9)
    report = evaluate([GateRule(judge="correctness", max_regression=0.02, require_significance=True)],
                      compare=compare_of(comp))
    row = only(report)
    assert row.status == "pass"
    assert row.note is not None and "underpowered" in row.note and "cannot reach" in row.note


def test_underpowered_note_when_bootstrap_se_zero_with_delta() -> None:
    comp = comparison(n_paired=30, delta=-0.01, se=0.0, mde=0.0, p_value=0.9)
    row = only(evaluate([GateRule(judge="correctness", max_regression=0.02)], compare=compare_of(comp)))
    assert row.note is not None and "standard error is 0" in row.note


def test_no_underpowered_note_with_adequate_power() -> None:
    comp = comparison(n_paired=30, delta=-0.01, se=0.004, mde=0.011, p_value=0.9)
    row = only(evaluate([GateRule(judge="correctness", max_regression=0.02)], compare=compare_of(comp)))
    assert row.note is None


def test_star_rule_skips_candidate_cells_missing_from_baseline() -> None:
    rs = stats([judge_stats(judge="correctness"), judge_stats(judge="newjudge"),
                judge_stats(variant="sonnet", judge="correctness")])
    report = evaluate([GateRule(judge="*", max_regression=0.1)], rs, compare_of(comparison()))
    skips = [r for r in report.results if r.status == "skip"]
    assert {(r.variant_id, r.judge_id) for r in skips} == {("haiku", "newjudge"), ("sonnet", "correctness")}
    assert all(r.reason == "not in baseline" for r in skips)
    assert report.passed


def test_undefined_delta_message_says_undefined() -> None:
    comp = comparison(delta=None, delta_ci_low=None, delta_ci_high=None, p_value=None)
    row = only(evaluate([GateRule(judge="correctness", max_regression=0.1)], compare=compare_of(comp)))
    assert row.status == "fail" and row.reason is not None and "undefined" in row.reason
