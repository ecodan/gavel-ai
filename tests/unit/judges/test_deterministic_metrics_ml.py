"""Classical-ML metrics: averaging, details, probability metrics, regression extras (P5)."""

import json
from typing import Any, Dict, List, Optional, Tuple

import pytest
from sklearn import metrics as skm

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.judge_specs import _spec_for
from gavel_ai.judges.deterministic_metric import (
    METRIC_DIRECTION,
    SKLEARN_METRIC_REGISTRY,
    ClassifierMetric,
    RegressionMetric,
    compute_population_metric,
)
from gavel_ai.models.config import JudgeConfig
from gavel_ai.models.runtime import DeterministicRunResult, Scenario

pytestmark = pytest.mark.unit

TRUE: List[str] = ["a", "a", "b", "c", "c", "b"]
PRED: List[str] = ["a", "b", "b", "c", "a", "b"]


def _cfg(judge_type: str = "classifier", **config: Any) -> JudgeConfig:
    base: Dict[str, Any] = {"prediction_field": "label", "actual_field": "gold"}
    base.update(config)
    return JudgeConfig(name="m", type=judge_type, config=base)


def _run(
    metric: Any,
    rows: List[Tuple[Any, Any, Optional[Any]]],
    prob_key: str = "conf",
) -> DeterministicRunResult:
    for i, (pred, gold, prob) in enumerate(rows):
        out: Dict[str, Any] = {"label": pred}
        if prob is not None:
            out[prob_key] = prob
        metric.evaluate_sample(
            f"s{i}", json.dumps(out), Scenario(id=f"s{i}", input={"gold": gold})
        )
    return metric.compute()


def _labels_rows() -> List[Tuple[str, str, None]]:
    return [(p, t, None) for t, p in zip(TRUE, PRED, strict=True)]


@pytest.mark.parametrize("average", ["weighted", "macro", "micro"])
@pytest.mark.parametrize(
    ("metric", "fn"),
    [
        ("f1", skm.f1_score),
        ("precision", skm.precision_score),
        ("recall", skm.recall_score),
    ],
)
def test_averaged_metrics_match_sklearn(average: str, metric: str, fn: Any) -> None:
    result = _run(ClassifierMetric(_cfg(report_metric=metric, average=average)), _labels_rows())
    expected = fn(TRUE, PRED, average=average, zero_division=0)
    assert result.population_score == pytest.approx(expected, abs=1e-4)


def test_macro_f1_example_and_default_is_weighted() -> None:
    rows = [(p, t, None) for t, p in zip(["a", "a", "b", "c"], ["a", "b", "b", "c"], strict=True)]
    macro = _run(ClassifierMetric(_cfg(report_metric="f1", average="macro")), rows)
    assert macro.population_score == pytest.approx(
        skm.f1_score(["a", "a", "b", "c"], ["a", "b", "b", "c"], average="macro"), abs=1e-4
    )
    default = _run(ClassifierMetric(_cfg(report_metric="f1")), rows)
    assert default.population_score == pytest.approx(
        skm.f1_score(["a", "a", "b", "c"], ["a", "b", "b", "c"], average="weighted"), abs=1e-4
    )


def test_fbeta_uses_average() -> None:
    result = _run(
        ClassifierMetric(_cfg(report_metric="fbeta", beta=2, average="macro")), _labels_rows()
    )
    assert result.population_score == pytest.approx(
        skm.fbeta_score(TRUE, PRED, beta=2, average="macro"), abs=1e-4
    )


@pytest.mark.parametrize(
    ("metric", "fn"),
    [
        ("balanced_accuracy", skm.balanced_accuracy_score),
        ("mcc", skm.matthews_corrcoef),
        ("cohen_kappa", skm.cohen_kappa_score),
    ],
)
def test_unaveraged_classifier_metrics(metric: str, fn: Any) -> None:
    result = _run(ClassifierMetric(_cfg(report_metric=metric)), _labels_rows())
    assert result.population_score == pytest.approx(fn(TRUE, PRED), abs=1e-4)


def test_invalid_average_rejected() -> None:
    with pytest.raises(ConfigError):
        ClassifierMetric(_cfg(average="binary"))


def test_details_shape_and_normalization() -> None:
    rows: List[Tuple[Any, Any, Any]] = [
        ("Yes", "yes", None),
        ("yes ", "No", None),
        ("no", "no", None),
        (None, "no", None),
    ]
    metric = ClassifierMetric(_cfg())
    result = _run(metric, rows[:3])
    metric.evaluate_sample("skip", json.dumps({"other": 1}), Scenario(id="skip", input={"gold": "x"}))
    result = metric.compute()
    details = result.details
    assert details is not None
    assert details.labels == ["no", "yes"]
    assert details.confusion_matrix == [[1, 1], [0, 1]]
    assert sum(sum(r) for r in details.confusion_matrix) == 3  # non-skipped only
    assert set(details.per_class["yes"]) == {"precision", "recall", "f1", "support"}
    assert details.per_class["yes"]["support"] == 1
    assert details.average == "weighted"


def test_details_none_when_all_skipped() -> None:
    metric = ClassifierMetric(_cfg())
    metric.evaluate_sample("s", "not json", Scenario(id="s", input={"gold": "x"}))
    result = metric.compute()
    assert result.details is None and result.population_score is None


def test_binary_probability_metrics_match_sklearn() -> None:
    gold = ["yes", "no", "yes", "no", "yes", "no"]
    prob = [0.9, 0.2, 0.6, 0.4, 0.3, 0.1]
    pred = ["yes" if p >= 0.5 else "no" for p in prob]
    y01 = [1 if g == "yes" else 0 for g in gold]
    expected = {
        "roc_auc": skm.roc_auc_score(y01, prob),
        "log_loss": skm.log_loss(y01, prob),
        "brier": skm.brier_score_loss(y01, prob),
    }
    for name, value in expected.items():
        metric = ClassifierMetric(
            _cfg(report_metric=name, probability_field="conf", positive_label="Yes")
        )
        result = _run(metric, [(p, g, c) for p, g, c in zip(pred, gold, prob, strict=True)])
        assert result.population_score == pytest.approx(value, abs=1e-6)
        assert [s.probability for s in result.samples] == prob
        assert result.higher_is_better is (name == "roc_auc")


def test_multiclass_ovr_probability_metrics() -> None:
    gold = ["a", "b", "c", "a", "b", "c"]
    probs = [
        {"a": 0.7, "b": 0.2, "c": 0.1},
        {"a": 0.2, "b": 0.5, "c": 0.3},
        {"a": 0.1, "b": 0.3, "c": 0.6},
        {"a": 0.4, "b": 0.4, "c": 0.2},
        {"a": 0.3, "b": 0.6, "c": 0.1},
        {"a": 0.2, "b": 0.2, "c": 0.6},
    ]
    pred = [max(p, key=p.get) for p in probs]
    matrix = [[p["a"], p["b"], p["c"]] for p in probs]
    for name, value in {
        "roc_auc": skm.roc_auc_score(gold, matrix, multi_class="ovr"),
        "log_loss": skm.log_loss(gold, matrix),
    }.items():
        result = _run(
            ClassifierMetric(_cfg(report_metric=name, probability_field="conf")),
            list(zip(pred, gold, probs, strict=True)),
        )
        assert result.population_score == pytest.approx(value, abs=1e-6)
    brier = _run(
        ClassifierMetric(_cfg(report_metric="brier", probability_field="conf")),
        list(zip(pred, gold, probs, strict=True)),
    )
    expected_brier = sum(
        sum((p[k] - (1.0 if k == g else 0.0)) ** 2 for k in "abc") for p, g in zip(probs, gold, strict=True)
    ) / len(gold)
    assert brier.population_score == pytest.approx(expected_brier)


def test_probability_skips_and_config_errors() -> None:
    metric = ClassifierMetric(
        _cfg(report_metric="roc_auc", probability_field="conf", positive_label="yes")
    )
    result = _run(
        metric,
        [("yes", "yes", 0.9), ("no", "no", None), ("yes", "no", 1.5), ("no", "no", 0.1)],
    )
    reasons = [s.skip_reason for s in result.samples]
    assert reasons[0] is None and reasons[3] is None
    assert "probability" in str(reasons[1]) and "probability" in str(reasons[2])
    assert result.details is not None
    assert sum(sum(r) for r in result.details.confusion_matrix) == 2
    with pytest.raises(ConfigError):
        ClassifierMetric(_cfg(report_metric="roc_auc"))
    with pytest.raises(ConfigError):
        compute_population_metric("roc_auc", ["a", "b"], ["a", "b"], probabilities=[0.1, 0.9])


def test_single_class_roc_auc_is_none_not_error() -> None:
    metric = ClassifierMetric(
        _cfg(report_metric="roc_auc", probability_field="conf", positive_label="yes")
    )
    result = _run(metric, [("yes", "yes", 0.9), ("yes", "yes", 0.8)])
    assert result.population_score is None


@pytest.mark.parametrize(
    ("metric", "fn"),
    [
        ("root_mean_squared_error", skm.root_mean_squared_error),
        ("median_absolute_error", skm.median_absolute_error),
        ("mean_absolute_percentage_error", skm.mean_absolute_percentage_error),
        ("max_error", skm.max_error),
        ("mean_absolute_error", skm.mean_absolute_error),
    ],
)
def test_regression_metrics(metric: str, fn: Any) -> None:
    gold = [3.0, 5.0, 2.5, 7.0]
    pred = [2.5, 5.0, 4.0, 8.0]
    result = _run(RegressionMetric(_cfg("regression", report_metric=metric)), list(zip(pred, gold, [None] * 4, strict=True)))
    assert result.population_score == pytest.approx(fn(gold, pred), abs=1e-6)
    assert result.higher_is_better is False


def test_regression_default_metric_is_mae() -> None:
    metric = RegressionMetric(_cfg("regression"))
    assert metric.report_metric == "mean_absolute_error"
    spec = _spec_for(_cfg("regression"), _cfg("regression"), None)
    assert spec.report_metric == "mean_absolute_error" and spec.higher_is_better is False


def test_direction_covers_registry_and_errors_are_lower_better() -> None:
    assert set(METRIC_DIRECTION) == set(SKLEARN_METRIC_REGISTRY)
    for name in (
        "mean_absolute_error", "mean_squared_error", "root_mean_squared_error",
        "median_absolute_error", "mean_absolute_percentage_error", "max_error",
        "log_loss", "brier",
    ):
        assert METRIC_DIRECTION[name] is False


@pytest.mark.parametrize(
    "extra",
    [
        {"report_metric": "f1", "average": "macro"},
        {"report_metric": "precision", "average": "micro"},
        {"report_metric": "fbeta", "beta": 0.5, "average": "macro"},
        {"report_metric": "mcc"},
        {"report_metric": "roc_auc", "probability_field": "conf", "positive_label": "Yes"},
        {"report_metric": "brier", "probability_field": "conf", "positive_label": "yes"},
    ],
)
def test_spec_metric_params_reproduce_population_score(extra: Dict[str, Any]) -> None:
    gold = ["yes", "no", "yes", "no", "yes", "no", "no"]
    prob = [0.9, 0.2, 0.6, 0.4, 0.3, 0.1, 0.7]
    pred = ["yes" if p >= 0.5 else "no" for p in prob]
    cfg = _cfg(**extra)
    result = _run(ClassifierMetric(cfg), list(zip(pred, gold, prob, strict=True)))
    spec = _spec_for(cfg, cfg, None)
    samples = [s for s in result.samples if s.skip_reason is None]
    uses_prob = extra["report_metric"] in {"roc_auc", "brier"}
    again = compute_population_metric(
        spec.report_metric or "",
        [s.actual for s in samples],
        [s.prediction for s in samples],
        probabilities=[s.probability for s in samples] if uses_prob else None,
        params=spec.metric_params,
    )
    assert again == pytest.approx(result.population_score or 0.0)
    assert spec.higher_is_better is METRIC_DIRECTION[extra["report_metric"]]
    assert spec.metric_params["average"] == extra.get("average", "weighted")
