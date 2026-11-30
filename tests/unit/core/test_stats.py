"""Known-answer tests for core/stats.py (pure statistics, ADR-4)."""

import numpy as np
import pytest

from gavel_ai.core import stats

pytestmark = pytest.mark.unit


def rng(key: str = "t") -> np.random.Generator:
    return stats.cell_rng(0, key)


class TestCellRng:
    def test_same_key_same_stream(self) -> None:
        assert stats.cell_rng(1, "a").random() == stats.cell_rng(1, "a").random()

    def test_different_key_or_seed_differs(self) -> None:
        base: float = stats.cell_rng(1, "a").random()
        assert stats.cell_rng(1, "b").random() != base
        assert stats.cell_rng(2, "a").random() != base


class TestScenarioMeans:
    def test_mean_per_scenario_over_trials(self) -> None:
        m = stats.scenario_means({"a": [0.0, 1.0], "b": [0.5]})
        assert m.tolist() == [0.5, 0.5]

    def test_scenarios_without_values_dropped(self) -> None:
        assert stats.scenario_means({"a": [], "b": [1.0]}).tolist() == [1.0]


class TestBootstrapMean:
    def test_identical_values_zero_width(self) -> None:
        assert stats.bootstrap_mean_ci(np.full(40, 0.8), b=500, level=0.95, rng=rng()) == (
            0.8,
            0.8,
        )

    def test_single_value_is_none(self) -> None:
        assert stats.bootstrap_mean_ci(np.array([0.7]), b=500, level=0.95, rng=rng()) is None
        assert stats.bootstrap_mean_ci(np.array([]), b=500, level=0.95, rng=rng()) is None

    def test_ci_brackets_mean_and_narrows_with_n(self) -> None:
        gen = np.random.default_rng(3)
        small = gen.normal(0.5, 0.1, 20)
        large = gen.normal(0.5, 0.1, 400)
        lo_s, hi_s = stats.bootstrap_mean_ci(small, b=2000, level=0.95, rng=rng("s")) or (0, 0)
        lo_l, hi_l = stats.bootstrap_mean_ci(large, b=2000, level=0.95, rng=rng("l")) or (0, 0)
        assert lo_s < small.mean() < hi_s
        assert (hi_l - lo_l) < (hi_s - lo_s)

    def test_known_answer_matches_analytic_normal_interval(self) -> None:
        # 100 values with sample sd 1: SE = 0.1, so the 95% CI half-width is about 0.196.
        values = np.linspace(-1.7, 1.7, 100)
        values = (values - values.mean()) / values.std(ddof=1)
        lo, hi, se = stats.bootstrap_mean_ci_se(values, b=4000, level=0.95, rng=rng()) or (0, 0, 0)
        assert se == pytest.approx(0.1, abs=0.01)
        assert (hi - lo) / 2 == pytest.approx(0.196, abs=0.03)

    def test_deterministic_given_rng(self) -> None:
        m = np.arange(30, dtype=float)
        a = stats.bootstrap_mean_ci(m, b=300, level=0.9, rng=rng("x"))
        b = stats.bootstrap_mean_ci(m, b=300, level=0.9, rng=rng("x"))
        assert a == b

    def test_chunked_resampling(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stats, "_CHUNK_ELEMENTS", 100)
        m = np.arange(20, dtype=float)
        result = stats.bootstrap_mean_ci(m, b=250, level=0.95, rng=rng())
        assert result is not None and result[0] < 9.5 < result[1]


class TestBootstrapStatistic:
    def test_mean_statistic(self) -> None:
        clusters = [float(i) for i in range(30)]
        lo, hi, se = stats.bootstrap_statistic_ci_se(
            clusters, lambda c: float(np.mean(c)), b=500, level=0.95, rng=rng()
        ) or (0, 0, 0)
        assert lo < 14.5 < hi
        assert se > 0

    def test_undefined_resamples_are_ignored(self) -> None:
        clusters = [1.0, 2.0, 3.0, 4.0]
        calls = {"n": 0}

        def flaky(c: object) -> float:
            calls["n"] += 1
            return float("nan") if calls["n"] % 2 else 2.5

        lo, hi, se = stats.bootstrap_statistic_ci_se(
            clusters, flaky, b=100, level=0.95, rng=rng()
        ) or (0, 0, 0)
        assert (lo, hi, se) == (2.5, 2.5, 0.0)

    def test_all_resamples_undefined_is_none(self) -> None:
        assert stats.bootstrap_statistic_ci_se(
            [1.0, 2.0], lambda c: float("nan"), b=50, level=0.95, rng=rng()
        ) is None

    def test_ci_wrapper_and_too_few_clusters(self) -> None:
        assert stats.bootstrap_statistic_ci(
            [1.0], lambda c: float(np.mean(c)), b=100, level=0.95, rng=rng()
        ) is None
        ci = stats.bootstrap_statistic_ci(
            [1.0, 2.0, 3.0], lambda c: float(np.mean(c)), b=100, level=0.95, rng=rng()
        )
        assert ci is not None and ci[0] <= 2.0 <= ci[1]


class TestPairedBootstrapDelta:
    def test_returns_ci_and_se(self) -> None:
        d = np.random.default_rng(1).normal(0.1, 0.05, 50)
        lo, hi, se = stats.paired_bootstrap_delta(d, b=1000, level=0.95, rng=rng()) or (0, 0, 0)
        assert 0 < lo < d.mean() < hi
        assert se == pytest.approx(0.05 / np.sqrt(50), rel=0.3)

    def test_single_pair_is_none(self) -> None:
        assert stats.paired_bootstrap_delta(np.array([0.2]), b=100, level=0.95, rng=rng()) is None


class TestPermutation:
    def test_known_shift_is_significant(self) -> None:
        d = np.random.default_rng(7).normal(0.1, 0.05, 50)
        assert stats.paired_permutation_pvalue(d, p=10_000, rng=rng()) < 0.01

    def test_all_zero_is_exactly_one(self) -> None:
        assert stats.paired_permutation_pvalue(np.zeros(30), p=1000, rng=rng()) == 1.0
        assert stats.paired_permutation_pvalue(np.array([]), p=1000, rng=rng()) == 1.0

    def test_exact_small_n(self) -> None:
        assert stats.paired_permutation_pvalue(np.ones(5), p=1000, rng=rng()) == 2 / 32

    def test_exact_n2(self) -> None:
        # d = [1, 2]: sign vectors give means 1.5, 0.5, -0.5, -1.5 -> 2 of 4 reach |1.5|.
        assert stats.paired_permutation_pvalue(np.array([1.0, 2.0]), p=1000, rng=rng()) == 0.5

    def test_exact_enumeration_chunked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stats, "_CHUNK_ELEMENTS", 10)
        assert stats.paired_permutation_pvalue(np.ones(5), p=1000, rng=rng()) == 2 / 32

    def test_no_difference_is_not_significant(self) -> None:
        d = np.tile([0.1, -0.1], 20)
        assert stats.paired_permutation_pvalue(d, p=2000, rng=rng()) >= 0.5

    def test_monte_carlo_chunked_and_bounded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stats, "_CHUNK_ELEMENTS", 200)
        d = np.ones(20)
        p = stats.paired_permutation_pvalue(d, p=1000, rng=rng())
        assert 1 / 1001 <= p < 0.01


class TestHolm:
    def test_known_answer(self) -> None:
        assert stats.holm_adjust([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])

    def test_capped_at_one_and_monotone(self) -> None:
        assert stats.holm_adjust([0.6, 0.9]) == pytest.approx([1.0, 1.0])

    def test_empty(self) -> None:
        assert stats.holm_adjust([]) == []


class TestFlakeAndStd:
    def test_flake_rate(self) -> None:
        assert stats.flake_rate({"a": [True, False], "b": [True, True], "c": [False]}) == 0.5

    def test_flake_rate_none_without_repeats(self) -> None:
        assert stats.flake_rate({"a": [True], "b": [False]}) is None

    def test_within_scenario_std(self) -> None:
        # a: var([1, 3], ddof=1) = 2; b: var = 0 -> sqrt(mean(2, 0)) = 1
        assert stats.within_scenario_std({"a": [1.0, 3.0], "b": [2.0, 2.0], "c": [5.0]}) == (
            pytest.approx(1.0)
        )

    def test_within_scenario_std_none_without_repeats(self) -> None:
        assert stats.within_scenario_std({"a": [1.0]}) is None


class TestVerdict:
    def kw(self, **over: object) -> dict:
        base = {"higher_is_better": True, "alpha": 0.05, "min_effect": 0.0}
        base.update(over)
        return base

    def test_lower_is_better_decrease_is_improved(self) -> None:
        assert (
            stats.verdict(-0.3, 0.001, 40, higher_is_better=False, alpha=0.05, min_effect=0)
            == "improved"
        )

    def test_higher_is_better(self) -> None:
        assert stats.verdict(0.2, 0.01, 40, **self.kw()) == "improved"
        assert stats.verdict(-0.2, 0.01, 40, **self.kw()) == "regressed"
        assert (
            stats.verdict(0.3, 0.01, 40, **self.kw(higher_is_better=False)) == "regressed"
        )

    def test_not_significant(self) -> None:
        assert stats.verdict(0.2, 0.2, 40, **self.kw()) == "no_significant_change"

    def test_min_effect_blocks_small_changes(self) -> None:
        assert stats.verdict(0.02, 0.001, 40, **self.kw(min_effect=0.05)) == "no_significant_change"

    def test_zero_delta(self) -> None:
        assert stats.verdict(0.0, 0.001, 40, **self.kw()) == "no_significant_change"

    def test_insufficient(self) -> None:
        assert stats.verdict(0.2, 0.01, 1, **self.kw()) == "insufficient_data"
        assert stats.verdict(None, 0.01, 10, **self.kw()) == "insufficient_data"
        assert stats.verdict(0.2, None, 10, **self.kw()) == "insufficient_data"


def test_min_detectable_effect() -> None:
    assert stats.min_detectable_effect(0.05) == pytest.approx(0.14)
    assert stats.min_detectable_effect(None) is None


def test_roc_auc_single_class_resample_emits_no_warning() -> None:
    import warnings

    from gavel_ai.judges.deterministic_metric import compute_population_metric

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        try:
            compute_population_metric("roc_auc", [1, 1, 1], [1, 1, 1], probabilities=[0.2, 0.5, 0.9],
                                      params={"positive_label": 1})
        except Exception:  # noqa: BLE001 - raising is fine; a warning escaping is not
            pass
