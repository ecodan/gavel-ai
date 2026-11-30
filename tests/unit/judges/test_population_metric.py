"""compute_population_metric and label normalization (ADR-8)."""

import json

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.judges.base import Judge
from gavel_ai.judges.deepeval_judge import DeepEvalJudge
from gavel_ai.judges.deterministic_metric import (
    METRIC_DIRECTION,
    SKLEARN_METRIC_REGISTRY,
    ClassifierMetric,
    DeterministicMetric,
    RegressionMetric,
    compute_population_metric,
)
from gavel_ai.models.config import JudgeConfig
from gavel_ai.models.runtime import Scenario

pytestmark = pytest.mark.unit


def _classifier(metric: str = "accuracy") -> ClassifierMetric:
    cfg = JudgeConfig(
        name="c", type="classifier",
        config={"prediction_field": "label", "actual_field": "gold", "report_metric": metric},
    )
    return ClassifierMetric(cfg)


def test_label_normalization() -> None:
    metric = _classifier()
    for sid, pred, gold in [("a", "Yes", "yes"), ("b", "no ", "No")]:
        metric.evaluate_sample(sid, json.dumps({"label": pred}),
                               Scenario(id=sid, input={"gold": gold}))
    result = metric.compute()
    assert result.population_score == 1.0
    assert [(s.prediction, s.actual) for s in result.samples] == [("yes", "yes"), ("no", "no")]
    assert all(s.match for s in result.samples)


def test_function_equals_compute() -> None:
    metric = _classifier("f1")
    data = [("a", "x", "x"), ("b", "y", "x"), ("c", "y", "y")]
    for sid, pred, gold in data:
        metric.evaluate_sample(sid, json.dumps({"label": pred}),
                               Scenario(id=sid, input={"gold": gold}))
    result = metric.compute()
    y_true = [s.actual for s in result.samples if s.skip_reason is None]
    y_pred = [s.prediction for s in result.samples if s.skip_reason is None]
    assert compute_population_metric("f1", y_true, y_pred) == result.population_score


def test_regression_accepts_persisted_strings() -> None:
    cfg = JudgeConfig(name="r", type="regression",
                      config={"prediction_field": "v", "actual_field": "gold",
                              "report_metric": "mean_absolute_error"})
    metric = RegressionMetric(cfg)
    for sid, pred, gold in [("a", 1.0, 2.0), ("b", 4.0, 2.0)]:
        metric.evaluate_sample(sid, json.dumps({"v": pred}), Scenario(id=sid, input={"gold": gold}))
    result = metric.compute()
    assert result.population_score == 1.5 and result.higher_is_better is False
    samples = result.samples
    assert compute_population_metric(
        "mean_absolute_error", [s.actual for s in samples], [s.prediction for s in samples]
    ) == 1.5


def test_unknown_metric_raises() -> None:
    with pytest.raises(ConfigError, match="unknown report_metric"):
        compute_population_metric("nope", ["a"], ["a"])


def test_direction_covers_registry_and_classvars() -> None:
    assert set(SKLEARN_METRIC_REGISTRY) <= set(METRIC_DIRECTION)
    assert DeterministicMetric.kind == "deterministic" and DeterministicMetric.needs_model is False
    assert Judge.kind == "llm" and Judge.needs_model is True and Judge.default_threshold is None
    assert DeepEvalJudge.default_threshold == 0.5
