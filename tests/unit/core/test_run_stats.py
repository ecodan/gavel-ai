"""Tests for core/run_stats.py: cells, comparisons, population metrics and the file."""

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pytest

from gavel_ai.core import run_stats as rs
from gavel_ai.core.judge_specs import JudgeSpec
from gavel_ai.core.score_table import PopulationSample, ScoreRow, ScoreTable
from gavel_ai.models.config import StatsConfig

pytestmark = pytest.mark.unit

FIXTURE_RUNS = Path(__file__).resolve().parents[2] / "fixtures" / "eval_root" / "support-bot" / "runs"
FAST = StatsConfig(bootstrap_samples=300, population_bootstrap_samples=200, permutation_samples=500)


def spec(judge_id: str, *, threshold: Optional[float] = None, hib: bool = True,
         kind: str = "llm", metric: Optional[str] = None, **params: Any) -> JudgeSpec:
    return JudgeSpec(judge_id=judge_id, type="t", kind=kind, threshold=threshold,
                     higher_is_better=hib, report_metric=metric, metric_params=params,
                     config_hash="h")


def rows(variant: str, judge: str, scores: Dict[str, List[Optional[float]]]) -> List[ScoreRow]:
    """None marks an errored trial."""
    out: List[ScoreRow] = []
    for scenario, values in scores.items():
        for trial, v in enumerate(values):
            out.append(ScoreRow(variant, judge, scenario, trial, v, v is None))
    return out


def table(rws: List[ScoreRow], pop: Optional[List[PopulationSample]] = None,
          trials: int = 1) -> ScoreTable:
    return ScoreTable(run_id="r1", rows=rws, population=pop or [], trials=trials)


def scen(n: int) -> List[str]:
    return [f"s{i:03d}" for i in range(n)]


class TestRecordCells:
    def test_mean_ci_and_counts_known_answer(self) -> None:
        scores = {s: [0.5 + 0.01 * i] for i, s in enumerate(scen(40))}
        result = rs.compute_run_stats(table(rows("a", "j", scores)), {"j": spec("j")}, ["a"], FAST)
        cell = result.judges[0]
        assert cell.n_scenarios == 40 and cell.n_records == 40 and cell.n_errors == 0
        assert cell.mean == pytest.approx(0.695)
        assert cell.ci_low < 0.695 < cell.ci_high
        assert cell.std == pytest.approx(float(np.std([0.5 + 0.01 * i for i in range(40)], ddof=1)))
        assert cell.se == pytest.approx(cell.std / np.sqrt(40), rel=0.25)
        assert cell.mde == pytest.approx(2.8 * cell.se)
        assert cell.pass_rate is None and cell.flake_rate is None
        assert result.comparisons == []

    def test_errored_scenarios_are_excluded(self) -> None:
        scores: Dict[str, List[Optional[float]]] = {
            s: [None if i < 3 else 1.0 if i % 2 else 0.0] for i, s in enumerate(scen(10))
        }
        raw = [{"variant_id": "a", "scenario_id": s, "trial": 0,
                "error": "boom" if i < 3 else None, "model_version": "m-1"}
               for i, s in enumerate(scen(10))]
        result = rs.compute_run_stats(table(rows("a", "j", scores)), {"j": spec("j")}, ["a"],
                                      FAST, raw_records=raw)
        v = result.variants[0]
        assert (v.n_records, v.n_errors, v.error_rate, v.model_version) == (10, 3, 0.3, "m-1")
        cell = result.judges[0]
        assert cell.n_scenarios == 7 and cell.n_errors == 3
        assert cell.mean == pytest.approx(np.mean([1.0 if i % 2 else 0.0 for i in range(3, 10)]))

    def test_all_errored_cell_has_no_mean_and_warns(self) -> None:
        result = rs.compute_run_stats(
            table(rows("a", "j", {"s1": [None], "s2": [None]})), {"j": spec("j")}, ["a"], FAST
        )
        cell = result.judges[0]
        assert (cell.n_scenarios, cell.mean, cell.ci_low) == (0, None, None)
        assert result.warnings == ["a / j: no scored records"]

    def test_single_scenario_has_no_ci(self) -> None:
        result = rs.compute_run_stats(table(rows("a", "j", {"s1": [0.9]})), {"j": spec("j")},
                                      ["a"], FAST)
        cell = result.judges[0]
        assert (cell.mean, cell.ci_low, cell.std, cell.se, cell.mde) == (0.9, None, None, None, None)

    def test_trials_pass_rate_flake_and_within_std(self) -> None:
        scores = {"s1": [0.9, 0.2], "s2": [0.9, 0.8], "s3": [0.1, 0.2], "s4": [0.7, 0.9]}
        result = rs.compute_run_stats(
            table(rows("a", "j", scores), trials=2), {"j": spec("j", threshold=0.5)}, ["a"], FAST
        )
        cell = result.judges[0]
        assert cell.n_scenarios == 4 and cell.n_records == 8
        assert cell.pass_rate == pytest.approx((0.5 + 1 + 0 + 1) / 4)
        assert cell.flake_rate == pytest.approx(0.25)
        expected = np.sqrt(np.mean([np.var(v, ddof=1) for v in scores.values()]))
        assert cell.within_scenario_std == pytest.approx(float(expected))
        assert cell.pass_ci_low is not None

    def test_unknown_judge_gets_default_spec(self) -> None:
        result = rs.compute_run_stats(table(rows("a", "mystery", {"s1": [1.0], "s2": [0.0]})),
                                      {}, ["a"], FAST)
        assert result.judges[0].kind == "unknown" and result.judges[0].higher_is_better

    def test_variants_without_raw_records_use_table(self) -> None:
        result = rs.compute_run_stats(
            table(rows("a", "j", {"s1": [1.0], "s2": [None]})), {"j": spec("j")}, ["a"], FAST
        )
        assert (result.variants[0].n_records, result.variants[0].n_errors) == (2, 1)

    def test_cells_follow_config_order(self) -> None:
        rws = [*rows("b", "j2", {"s1": [1.0], "s2": [1.0]}), *rows("a", "j1", {"s1": [1.0], "s2": [0.0]}),
               *rows("a", "j2", {"s1": [1.0], "s2": [0.0]})]
        result = rs.compute_run_stats(table(rws), {"j1": spec("j1"), "j2": spec("j2")},
                                      ["a", "b"], FAST)
        assert [(j.variant_id, j.judge_id) for j in result.judges] == [
            ("a", "j1"), ("a", "j2"), ("b", "j2")]


class TestWithinRunComparisons:
    def make(self, shift: float, n: int = 30) -> ScoreTable:
        gen = np.random.default_rng(5)
        base = gen.uniform(0.3, 0.7, n)
        rws = rows("a", "j", {s: [float(b)] for s, b in zip(scen(n), base, strict=True)})
        rws += rows("b", "j", {s: [float(b + shift)] for s, b in zip(scen(n), base, strict=True)})
        return table(rws)

    def test_known_shift_is_improved(self) -> None:
        result = rs.compute_run_stats(self.make(0.1), {"j": spec("j")}, ["a", "b"], FAST)
        (c,) = result.comparisons
        assert (c.baseline_variant, c.candidate_variant, c.n_paired) == ("a", "b", 30)
        assert c.delta == pytest.approx(0.1)
        assert c.delta_ci_low == pytest.approx(0.1) and c.delta_ci_high == pytest.approx(0.1)
        assert c.p_value < 0.01 and c.verdict == "improved"
        assert c.baseline_mean == pytest.approx(c.candidate_mean - 0.1)
        assert len(c.top_improvements) == 5 and c.top_regressions == []

    def test_lower_is_better_decrease_is_improved(self) -> None:
        result = rs.compute_run_stats(self.make(-0.1), {"j": spec("j", hib=False)}, ["a", "b"], FAST)
        assert result.comparisons[0].verdict == "improved"
        assert result.comparisons[0].top_improvements[0].delta < 0

    def test_higher_is_better_decrease_is_regressed(self) -> None:
        result = rs.compute_run_stats(self.make(-0.1), {"j": spec("j")}, ["a", "b"], FAST)
        assert result.comparisons[0].verdict == "regressed"
        assert len(result.comparisons[0].top_regressions) == 5

    def test_identical_variants_p_one_and_zero_width_ci(self) -> None:
        result = rs.compute_run_stats(self.make(0.0), {"j": spec("j")}, ["a", "b"], FAST)
        c = result.comparisons[0]
        assert c.p_value == 1.0 and c.p_adjusted == 1.0
        assert (c.delta_ci_low, c.delta_ci_high) == (0.0, 0.0)
        assert c.verdict == "no_significant_change"

    def test_no_difference_noise(self) -> None:
        gen = np.random.default_rng(2)
        n = 40
        a = gen.uniform(0.3, 0.7, n)
        noise = np.tile([0.05, -0.05], n // 2)
        rws = rows("a", "j", {s: [float(x)] for s, x in zip(scen(n), a, strict=True)})
        rws += rows("b", "j", {s: [float(x + e)] for s, x, e in zip(scen(n), a, noise, strict=True)})
        c = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], FAST).comparisons[0]
        assert c.p_value >= 0.5 and c.delta_ci_low < 0 < c.delta_ci_high

    def test_single_pair_is_insufficient(self) -> None:
        rws = rows("a", "j", {"s1": [0.2]}) + rows("b", "j", {"s1": [0.9]})
        c = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], FAST).comparisons[0]
        assert c.n_paired == 1 and c.verdict == "insufficient_data"
        assert c.delta == pytest.approx(0.7) and c.p_value is None and c.delta_ci_low is None

    def test_no_shared_scenarios_is_insufficient(self) -> None:
        rws = rows("a", "j", {"s1": [0.2], "s2": [0.3]}) + rows("b", "j", {"s3": [0.9], "s4": [1.0]})
        result = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], FAST)
        c = result.comparisons[0]
        assert (c.n_paired, c.delta, c.verdict, c.n_excluded_errors) == (0, None, "insufficient_data", 4)
        assert any("errored on one side only" in w for w in result.warnings)

    def test_errored_scenarios_excluded_from_pairing(self) -> None:
        a = {s: [0.5] for s in scen(10)}
        b: Dict[str, List[Optional[float]]] = {s: [0.9] for s in scen(10)}
        b["s000"] = [None]
        rws = rows("a", "j", a) + rows("b", "j", b)
        c = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], FAST).comparisons[0]
        assert c.n_paired == 9 and c.n_excluded_errors == 1

    def test_holm_adjusts_across_judges_of_one_pair(self) -> None:
        gen = np.random.default_rng(11)
        rws: List[ScoreRow] = []
        for judge, shift in (("j1", 0.04), ("j2", 0.04), ("j3", 0.0)):
            base = gen.uniform(0.3, 0.7, 20)
            noise = gen.normal(0, 0.05, 20)
            rws += rows("a", judge, {s: [float(x)] for s, x in zip(scen(20), base, strict=True)})
            rws += rows("b", judge, {s: [float(x + shift + e)] for s, x, e in zip(scen(20), base, noise, strict=True)})
        specs = {j: spec(j) for j in ("j1", "j2", "j3")}
        cs = rs.compute_run_stats(table(rws), specs, ["a", "b"], FAST).comparisons
        ps = [c.p_value for c in cs]
        from gavel_ai.core import stats
        assert [c.p_adjusted for c in cs] == pytest.approx(stats.holm_adjust(ps))

    def test_reference_variant_config(self) -> None:
        rws = [*rows("a", "j", {"s1": [1.0], "s2": [0.0]}), *rows("b", "j", {"s1": [1.0], "s2": [1.0]})]
        cfg = FAST.model_copy(update={"reference_variant": "b"})
        result = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], cfg)
        assert (result.comparisons[0].baseline_variant, result.comparisons[0].candidate_variant) == ("b", "a")

    def test_unknown_reference_yields_no_comparisons(self) -> None:
        rws = [*rows("a", "j", {"s1": [1.0], "s2": [0.0]}), *rows("b", "j", {"s1": [1.0], "s2": [1.0]})]
        cfg = FAST.model_copy(update={"reference_variant": "zzz"})
        assert rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], cfg).comparisons == []


def pop_samples(variant: str, metric: str, labels: List[str], preds: List[str],
                scenarios: Optional[List[str]] = None, skipped: Optional[List[int]] = None
                ) -> List[PopulationSample]:
    scenarios = scenarios or [f"s{i:03d}" for i in range(len(labels))]
    return [
        PopulationSample(variant, metric, sid, 0, None if i in (skipped or []) else t,
                         None if i in (skipped or []) else p, None, i in (skipped or []))
        for i, (sid, t, p) in enumerate(zip(scenarios, labels, preds, strict=True))
    ]


class TestPopulationMetrics:
    labels = ["yes", "no"] * 20

    def test_counting_wrapper_sees_population_bootstrap_samples(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = {"n": 0}
        real = rs.compute_population_metric

        def counting(*a: Any, **k: Any) -> float:
            calls["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(rs, "compute_population_metric", counting)
        preds = [lab if i % 5 else ("no" if lab == "yes" else "yes") for i, lab in enumerate(self.labels)]
        cfg = StatsConfig(bootstrap_samples=100, population_bootstrap_samples=150)
        result = rs.compute_run_stats(
            table([], pop_samples("a", "f", self.labels, preds)),
            {"f": spec("f", kind="deterministic", metric="f1")}, ["a"], cfg,
        )
        cell = result.judges[0]
        assert cell.population and cell.n_scenarios == 40 and cell.n_records == 40
        assert calls["n"] >= 150
        expected = real("f1", self.labels, preds)
        assert cell.mean == pytest.approx(expected)
        assert cell.ci_low < expected < cell.ci_high

    def test_fast_path_accuracy_has_no_sklearn_calls_per_resample(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = {"n": 0}
        real = rs.compute_population_metric

        def counting(*a: Any, **k: Any) -> float:
            calls["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(rs, "compute_population_metric", counting)
        preds = [lab if i % 4 else "x" for i, lab in enumerate(self.labels)]
        result = rs.compute_run_stats(
            table([], pop_samples("a", "acc", self.labels, preds)),
            {"acc": spec("acc", kind="deterministic", metric="accuracy")}, ["a"], FAST,
        )
        assert calls["n"] == 1
        cell = result.judges[0]
        assert cell.mean == pytest.approx(0.75)
        assert cell.ci_low < 0.75 < cell.ci_high

    def test_fast_and_generic_paths_agree(self, monkeypatch: pytest.MonkeyPatch) -> None:
        preds_a = [lab if i % 4 else "x" for i, lab in enumerate(self.labels)]
        preds_b = [lab if i % 8 else "x" for i, lab in enumerate(self.labels)]
        samples = [*pop_samples("a", "acc", self.labels, preds_a),
                   *pop_samples("b", "acc", self.labels, preds_b)]
        specs = {"acc": spec("acc", kind="deterministic", metric="accuracy")}
        cfg = StatsConfig(bootstrap_samples=100, population_bootstrap_samples=400, permutation_samples=500)
        fast = rs.compute_run_stats(table([], samples), specs, ["a", "b"], cfg)
        monkeypatch.setattr(rs, "_DECOMPOSABLE", {})
        slow = rs.compute_run_stats(table([], samples), specs, ["a", "b"], cfg)
        for f, s in zip(fast.judges, slow.judges, strict=True):
            assert f.mean == pytest.approx(s.mean)
            assert f.ci_low == pytest.approx(s.ci_low, abs=0.06)
            assert f.ci_high == pytest.approx(s.ci_high, abs=0.06)
        fc, sc = fast.comparisons[0], slow.comparisons[0]
        assert fc.delta == pytest.approx(sc.delta) and fc.delta == pytest.approx(0.125 - 0.0 + 0.0, abs=0.2)
        assert fc.delta_ci_low == pytest.approx(sc.delta_ci_low, abs=0.08)

    def test_lower_is_better_regression_decrease_is_improved(self) -> None:
        gen = np.random.default_rng(4)
        actual = [str(float(x)) for x in gen.uniform(0, 10, 30)]
        bad = [str(float(a) + 3.0 + e) for a, e in zip(actual, gen.normal(0, 0.3, 30), strict=True)]
        good = [str(float(a) + 0.5 + e) for a, e in zip(actual, gen.normal(0, 0.3, 30), strict=True)]
        samples = [*pop_samples("a", "mae", actual, bad), *pop_samples("b", "mae", actual, good)]
        specs = {"mae": spec("mae", kind="deterministic", metric="mean_absolute_error", hib=False)}
        result = rs.compute_run_stats(table([], samples), specs, ["a", "b"], FAST)
        c = result.comparisons[0]
        assert c.delta < -2 and c.delta_ci_high < 0
        assert c.p_value < 0.05 and c.verdict == "improved"
        assert not c.higher_is_better
        assert result.judges[0].mean == pytest.approx(
            np.mean([abs(float(p) - float(t)) for p, t in zip(bad, actual, strict=True)]))

    def test_generic_path_paired_comparison_f1(self) -> None:
        labels = ["a", "b", "c"] * 20
        bad = [lab if i % 3 else "c" for i, lab in enumerate(labels)]
        good = list(labels)
        samples = [*pop_samples("x", "f", labels, bad), *pop_samples("y", "f", labels, good)]
        cfg = StatsConfig(bootstrap_samples=100, population_bootstrap_samples=200, permutation_samples=100)
        result = rs.compute_run_stats(
            table([], samples), {"f": spec("f", kind="deterministic", metric="f1")}, ["x", "y"], cfg)
        c = result.comparisons[0]
        assert c.delta > 0.2 and c.verdict == "improved" and c.p_value <= 0.02
        assert c.se > 0 and c.mde == pytest.approx(2.8 * c.se)

    def test_skipped_samples_excluded_and_counted(self) -> None:
        result = rs.compute_run_stats(
            table([], pop_samples("a", "acc", ["y", "n", "y", "n"], ["y", "n", "n", "n"], skipped=[0, 1])),
            {"acc": spec("acc", kind="deterministic", metric="accuracy")}, ["a"], FAST)
        cell = result.judges[0]
        assert (cell.n_scenarios, cell.n_records, cell.n_errors, cell.mean) == (2, 2, 2, 0.5)

    def test_all_skipped_cell_has_no_mean(self) -> None:
        result = rs.compute_run_stats(
            table([], pop_samples("a", "acc", ["y", "n"], ["y", "n"], skipped=[0, 1])),
            {"acc": spec("acc", kind="deterministic", metric="accuracy")}, ["a"], FAST)
        assert result.judges[0].mean is None and result.judges[0].n_scenarios == 0

    def test_single_scenario_population_has_no_ci(self) -> None:
        result = rs.compute_run_stats(
            table([], pop_samples("a", "f", ["y", "n"], ["y", "y"], scenarios=["s1", "s1"])),
            {"f": spec("f", kind="deterministic", metric="f1")}, ["a"], FAST)
        assert result.judges[0].mean is not None and result.judges[0].ci_low is None

    def test_undefined_metric_warns(self) -> None:
        result = rs.compute_run_stats(
            table([], pop_samples("a", "x", ["y", "n"], ["y", "n"])),
            {"x": spec("x", kind="deterministic", metric="not_a_metric")}, ["a"], FAST)
        assert result.judges[0].mean is None and "undefined" in result.warnings[0]

    def test_labels_encoded_and_params_mapped(self) -> None:
        labels = ["pos", "neg"] * 15
        preds = [lab if i % 3 else "neg" for i, lab in enumerate(labels)]
        seen: List[Any] = []
        real = rs.compute_population_metric

        def spy(metric: str, yt: Any, yp: Any, **kw: Any) -> float:
            seen.append((np.asarray(yt).dtype.kind, kw.get("params")))
            return real("accuracy", yt, yp)

        import gavel_ai.core.run_stats as mod
        mod.compute_population_metric = spy  # restored below
        try:
            rs.compute_run_stats(
                table([], pop_samples("a", "f", labels, preds)),
                {"f": spec("f", kind="deterministic", metric="custom", positive_label="POS",
                           labels=["neg", "pos", "absent"])}, ["a"], FAST)
        finally:
            mod.compute_population_metric = real
        kinds = {k for k, _ in seen}
        assert kinds == {"i"}
        assert seen[0][1] == {"positive_label": 1, "labels": [0, 1, 2]}

    def test_probabilities_are_forwarded_and_labels_stay_strings(self) -> None:
        seen: List[Any] = []
        real = rs.compute_population_metric

        def spy(metric: str, yt: Any, yp: Any, *, probabilities: Any = None, **kw: Any) -> float:
            seen.append((np.asarray(yt).dtype.kind, probabilities))
            return real("accuracy", yt, yp)

        samples = [PopulationSample("a", "p", f"s{i}", 0, "y" if i % 2 else "n", "y", [0.1, 0.9], False)
                   for i in range(10)]
        import gavel_ai.core.run_stats as mod
        mod.compute_population_metric = spy
        try:
            rs.compute_run_stats(table([], samples),
                                 {"p": spec("p", kind="deterministic", metric="custom")}, ["a"], FAST)
        finally:
            mod.compute_population_metric = real
        assert seen[0][0] == "U" and seen[0][1] == [[0.1, 0.9]] * 10

    def test_metric_failure_on_resamples_gives_none_ci(self) -> None:
        def boom(*a: Any, **k: Any) -> float:
            if boom.calls:  # type: ignore[attr-defined]
                raise ValueError("undefined")
            boom.calls += 1  # type: ignore[attr-defined]
            return 0.5

        boom.calls = 0  # type: ignore[attr-defined]
        import gavel_ai.core.run_stats as mod
        real = mod.compute_population_metric
        mod.compute_population_metric = boom
        try:
            result = rs.compute_run_stats(
                table([], pop_samples("a", "f", ["y", "n", "y", "n"], ["y", "n", "n", "n"])),
                {"f": spec("f", kind="deterministic", metric="custom")}, ["a"], FAST)
        finally:
            mod.compute_population_metric = real
        assert result.judges[0].mean == 0.5 and result.judges[0].ci_low is None

    def test_population_comparison_without_shared_scenarios(self) -> None:
        samples = [*pop_samples("a", "acc", ["y", "n"], ["y", "n"], scenarios=["s1", "s2"]),
                   *pop_samples("b", "acc", ["y", "n"], ["y", "n"], scenarios=["s3", "s4"])]
        result = rs.compute_run_stats(
            table([], samples), {"acc": spec("acc", kind="deterministic", metric="accuracy")},
            ["a", "b"], FAST)
        assert result.comparisons[0].verdict == "insufficient_data" and result.comparisons[0].n_paired == 0

    def test_population_comparison_single_shared_scenario(self) -> None:
        samples = [*pop_samples("a", "acc", ["y"], ["y"], scenarios=["s1"]),
                   *pop_samples("b", "acc", ["y"], ["n"], scenarios=["s1"])]
        c = rs.compute_run_stats(
            table([], samples), {"acc": spec("acc", kind="deterministic", metric="accuracy")},
            ["a", "b"], FAST).comparisons[0]
        assert c.n_paired == 1 and c.delta == -1.0 and c.delta_ci_low is None and c.verdict == "insufficient_data"

    def test_identical_population_sides_p_is_one(self) -> None:
        labels = ["y", "n"] * 10
        samples = [*pop_samples("a", "f", labels, labels), *pop_samples("b", "f", labels, labels)]
        c = rs.compute_run_stats(
            table([], samples), {"f": spec("f", kind="deterministic", metric="f1")},
            ["a", "b"], FAST).comparisons[0]
        assert c.delta == 0.0 and c.p_value == 1.0 and c.verdict == "no_significant_change"


class TestFinalizeAndReuse:
    def test_compare_functions_support_cross_run_ids(self) -> None:
        c = rs.compare_record_cells(
            {s: [0.4] for s in scen(10)}, {s: [0.9] for s in scen(10)}, judge_id="j", kind="llm",
            higher_is_better=True, baseline_variant="a", candidate_variant="a", cfg=FAST,
            baseline_run="r1", candidate_run="r2")
        (final,) = rs.finalize_comparisons([c], FAST)
        assert (final.baseline_run, final.candidate_run, final.verdict) == ("r1", "r2", "improved")
        assert c.verdict == "insufficient_data"  # finalize does not mutate its input


def copy_run(tmp_path: Path, name: str = "run-20260102-000001") -> Path:
    dest = tmp_path / name
    shutil.copytree(FIXTURE_RUNS / name, dest)
    return dest


class TestRunDirectory:
    def test_fixture_run_cells(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        result = rs.load_or_compute_run_stats(run, FAST, write=False, variants=["haiku", "sonnet"])
        assert result.run_id == "run-20260102-000001" and result.trials == 2
        assert [v.variant_id for v in result.variants] == ["haiku", "sonnet"]
        assert sum(v.n_errors for v in result.variants) == 1
        pop = next(j for j in result.judges if j.population and j.variant_id == "sonnet")
        persisted = json.loads((run / "results_deterministic.json").read_text())["results"]
        score = next(r for r in persisted if r["variant_id"] == "sonnet")["population_score"]
        assert pop.mean == pytest.approx(score)
        assert {c.judge_id for c in result.comparisons} == {"correctness", "ext-judge", "label_acc"}
        assert not (run / rs.RUN_STATS_FILE).exists()

    def test_write_is_byte_identical_across_recompute(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"])
        first = (run / rs.RUN_STATS_FILE).read_bytes()
        rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"], force=True)
        assert (run / rs.RUN_STATS_FILE).read_bytes() == first
        text = first.decode()
        assert "timestamp" not in text and "duration" not in text
        assert rs.RunStats.model_validate_json(text).stats_config == FAST

    def test_stored_file_reused_when_config_matches(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"])
        stored = json.loads((run / rs.RUN_STATS_FILE).read_text())
        stored["warnings"] = ["sentinel"]
        (run / rs.RUN_STATS_FILE).write_text(json.dumps(stored))
        reused = rs.load_or_compute_run_stats(run, FAST, write=False)
        assert reused.warnings == ["sentinel"]

    def test_different_ci_level_recomputes(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"])
        other = FAST.model_copy(update={"ci_level": 0.8})
        result = rs.load_or_compute_run_stats(run, other, write=True, variants=["haiku", "sonnet"])
        assert result.stats_config.ci_level == 0.8
        assert rs.RunStats.model_validate_json((run / rs.RUN_STATS_FILE).read_text()).stats_config.ci_level == 0.8

    def test_newer_scores_recompute(self, tmp_path: Path) -> None:
        import os
        run = copy_run(tmp_path)
        rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"])
        stored = json.loads((run / rs.RUN_STATS_FILE).read_text())
        stored["warnings"] = ["sentinel"]
        (run / rs.RUN_STATS_FILE).write_text(json.dumps(stored))
        later = (run / rs.RUN_STATS_FILE).stat().st_mtime + 10
        os.utime(run / "results_judged.jsonl", (later, later))
        assert rs.load_or_compute_run_stats(run, FAST, write=False, variants=["haiku", "sonnet"]).warnings == []

    def test_corrupt_file_recomputes(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        (run / rs.RUN_STATS_FILE).write_text("{not json")
        result = rs.load_or_compute_run_stats(run, FAST, write=True, variants=["haiku", "sonnet"])
        assert result.judges and rs.RunStats.model_validate_json((run / rs.RUN_STATS_FILE).read_text())

    def test_variants_from_snapshot_or_records(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        (run / ".config").mkdir(exist_ok=True)
        (run / ".config" / "eval_config.json").write_text(json.dumps({"variants": ["sonnet", "haiku"]}))
        result = rs.load_or_compute_run_stats(run, FAST, write=False)
        assert [v.variant_id for v in result.variants] == ["sonnet", "haiku"]
        assert result.comparisons[0].baseline_variant == "sonnet"

    def test_legacy_run_without_trials_or_specs(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path, "run-20260101-000001")
        result = rs.load_or_compute_run_stats(run, FAST, write=False)
        assert result.trials == 1 and result.judges

    def test_run_without_judged_results(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path, "run-20260101-000001")
        (run / "results_judged.jsonl").unlink()
        result = rs.load_or_compute_run_stats(run, FAST, write=False)
        assert result.judges == [] and result.variants

    def test_missing_raw_records(self, tmp_path: Path) -> None:
        run = copy_run(tmp_path)
        (run / "results_raw.jsonl").unlink()
        result = rs.load_or_compute_run_stats(run, FAST, write=False, variants=["haiku", "sonnet"])
        assert result.variants and result.judges


class TestLowPowerNote:
    def stats(self, n: int, **cfg: Any) -> rs.RunStats:
        scores = {s: [0.2 + 0.6 * (i % 2)] for i, s in enumerate(scen(n))}
        return rs.compute_run_stats(table(rows("a", "j", scores)), {"j": spec("j")}, ["a"],
                                    FAST.model_copy(update=cfg))

    def test_note_for_small_n(self) -> None:
        note = rs.low_power_note(self.stats(8))
        assert note is not None and note.startswith("Only 8 scenarios: confidence intervals are wide;")
        assert "differences under ~" in note

    def test_no_note_for_enough_scenarios(self) -> None:
        assert rs.low_power_note(self.stats(30)) is None

    def test_threshold_is_configurable(self) -> None:
        assert rs.low_power_note(self.stats(30, low_power_scenarios=50)) is not None

    def test_no_note_when_nothing_scored(self) -> None:
        empty = rs.compute_run_stats(table([]), {}, [], FAST)
        assert rs.low_power_note(empty) is None

    def test_single_scenario_note_has_no_number(self) -> None:
        note = rs.low_power_note(self.stats(1))
        assert note == "Only 1 scenarios: confidence intervals are wide; differences are unlikely to be detected."

    def test_uses_comparison_mde_when_present(self) -> None:
        rws = rows("a", "j", {s: [0.5] for s in scen(6)}) + rows(
            "b", "j", {s: [0.5 + 0.1 * (i % 2)] for i, s in enumerate(scen(6))})
        result = rs.compute_run_stats(table(rws), {"j": spec("j")}, ["a", "b"], FAST)
        note = rs.low_power_note(result)
        assert note is not None and f"~{result.comparisons[0].mde:.2f}" in note
