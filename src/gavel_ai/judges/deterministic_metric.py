"""
Deterministic metric judges for gavel-ai.

Provides scikit-learn-backed evaluation metrics that operate on
structured processor outputs without an LLM judge call.

Includes:
- DeterministicMetric (ABC): base class
- ClassifierMetric: case-insensitive label matching + sklearn classification metrics
- RegressionMetric: unbounded signed error + sklearn regression metrics

Registered as "classifier" and "regression" in JudgeRegistry.
"""

import json
import logging
import math
import warnings
from abc import ABC, abstractmethod
from typing import Any, Callable, ClassVar, Dict, List, Optional, Sequence

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.models.config import JudgeConfig
from gavel_ai.models.runtime import (
    ClassifierDetails,
    DeterministicRunResult,
    PerSampleDeterministicResult,
    Scenario,
)

logger = logging.getLogger("gavel-ai")

AVERAGES = ("weighted", "macro", "micro")
PROBABILITY_METRICS = frozenset({"roc_auc", "log_loss", "brier"})

SKLEARN_METRIC_REGISTRY: Dict[str, Callable[..., float]] = {}

try:
    import numpy as np
    from sklearn.metrics import (
        accuracy_score,
        balanced_accuracy_score,
        cohen_kappa_score,
        confusion_matrix,
        f1_score,
        fbeta_score,
        log_loss,
        matthews_corrcoef,
        max_error,
        mean_absolute_error,
        mean_absolute_percentage_error,
        mean_squared_error,
        median_absolute_error,
        precision_recall_fscore_support,
        precision_score,
        r2_score,
        recall_score,
        roc_auc_score,
        root_mean_squared_error,
    )

    def _average(kw: Dict[str, Any]) -> str:
        return str(kw.get("average") or "weighted")

    def _binary_targets(y_true: Sequence[Any], kw: Dict[str, Any]) -> List[int]:
        positive: Any = kw.get("positive_label")
        if positive is None:
            raise ConfigError(
                "scalar probabilities require 'positive_label' - "
                "Add 'positive_label' to the judge config"
            )
        return [1 if str(y) == str(positive).strip().lower() else 0 for y in y_true]

    def _probability_matrix(probabilities: Sequence[Any]) -> Any:
        """Rows = samples, columns = sorted class keys of the first dict."""
        keys: List[str] = sorted(probabilities[0])
        return keys, np.array([[float(p[k]) for k in keys] for p in probabilities])

    def _is_multiclass(probabilities: Optional[Sequence[Any]]) -> bool:
        if not probabilities:
            raise ConfigError("probability metrics require probabilities")
        return isinstance(probabilities[0], dict)

    def _roc_auc(y_true: Sequence[Any], y_pred: Sequence[Any], **kw: Any) -> float:
        probs: Optional[Sequence[Any]] = kw.get("probabilities")
        if _is_multiclass(probs):
            keys, matrix = _probability_matrix(probs or [])
            return float(
                roc_auc_score(list(y_true), matrix, multi_class="ovr", labels=keys)
            )
        return float(roc_auc_score(_binary_targets(y_true, kw), [float(p) for p in probs or []]))

    def _log_loss(y_true: Sequence[Any], y_pred: Sequence[Any], **kw: Any) -> float:
        probs: Optional[Sequence[Any]] = kw.get("probabilities")
        if _is_multiclass(probs):
            keys, matrix = _probability_matrix(probs or [])
            return float(log_loss(list(y_true), matrix, labels=keys))
        return float(
            log_loss(_binary_targets(y_true, kw), [float(p) for p in probs or []], labels=[0, 1])
        )

    def _brier(y_true: Sequence[Any], y_pred: Sequence[Any], **kw: Any) -> float:
        """Mean squared probability error; multiclass is the sum over classes (Brier 1950)."""
        probs: Optional[Sequence[Any]] = kw.get("probabilities")
        if _is_multiclass(probs):
            keys, matrix = _probability_matrix(probs or [])
            onehot = np.array([[1.0 if str(y) == k else 0.0 for k in keys] for y in y_true])
            return float(np.mean(np.sum((matrix - onehot) ** 2, axis=1)))
        targets = np.array(_binary_targets(y_true, kw), dtype=float)
        return float(np.mean((np.array([float(p) for p in probs or []]) - targets) ** 2))

    SKLEARN_METRIC_REGISTRY = {
        "accuracy": lambda y_true, y_pred, **kw: accuracy_score(y_true, y_pred),
        "f1": lambda y_true, y_pred, **kw: f1_score(
            y_true, y_pred, average=_average(kw), zero_division=0
        ),
        "fbeta": lambda y_true, y_pred, beta=1.0, **kw: fbeta_score(
            y_true, y_pred, beta=beta, average=_average(kw), zero_division=0
        ),
        "precision": lambda y_true, y_pred, **kw: precision_score(
            y_true, y_pred, average=_average(kw), zero_division=0
        ),
        "recall": lambda y_true, y_pred, **kw: recall_score(
            y_true, y_pred, average=_average(kw), zero_division=0
        ),
        "balanced_accuracy": lambda y_true, y_pred, **kw: balanced_accuracy_score(y_true, y_pred),
        "mcc": lambda y_true, y_pred, **kw: matthews_corrcoef(y_true, y_pred),
        "cohen_kappa": lambda y_true, y_pred, **kw: cohen_kappa_score(y_true, y_pred),
        "roc_auc": _roc_auc,
        "log_loss": _log_loss,
        "brier": _brier,
        "mean_absolute_error": lambda y_true, y_pred, **kw: mean_absolute_error(y_true, y_pred),
        "mean_squared_error": lambda y_true, y_pred, **kw: mean_squared_error(y_true, y_pred),
        "root_mean_squared_error": lambda y_true, y_pred, **kw: root_mean_squared_error(
            y_true, y_pred
        ),
        "median_absolute_error": lambda y_true, y_pred, **kw: median_absolute_error(
            y_true, y_pred
        ),
        "mean_absolute_percentage_error": lambda y_true, y_pred, **kw: (
            mean_absolute_percentage_error(y_true, y_pred)
        ),
        "max_error": lambda y_true, y_pred, **kw: max_error(y_true, y_pred),
        "r2_score": lambda y_true, y_pred, **kw: r2_score(y_true, y_pred),
    }
except ImportError:
    pass  # scikit-learn not installed; will raise at use time


# True when a larger value is better. Every key of SKLEARN_METRIC_REGISTRY must appear here.
METRIC_DIRECTION: Dict[str, bool] = {
    "accuracy": True,
    "f1": True,
    "fbeta": True,
    "precision": True,
    "recall": True,
    "balanced_accuracy": True,
    "mcc": True,
    "cohen_kappa": True,
    "roc_auc": True,
    "log_loss": False,
    "brier": False,
    "mean_absolute_error": False,
    "mean_squared_error": False,
    "root_mean_squared_error": False,
    "median_absolute_error": False,
    "mean_absolute_percentage_error": False,
    "max_error": False,
    "r2_score": True,
}

# Metrics computed on numeric targets; all others operate on string labels.
REGRESSION_METRICS = frozenset(
    {
        "mean_absolute_error",
        "mean_squared_error",
        "root_mean_squared_error",
        "median_absolute_error",
        "mean_absolute_percentage_error",
        "max_error",
        "r2_score",
    }
)


def compute_population_metric(
    report_metric: str,
    y_true: Sequence[Any],
    y_pred: Sequence[Any],
    *,
    probabilities: Optional[Sequence[Any]] = None,
    params: Optional[Dict[str, Any]] = None,
) -> float:
    """Compute one population metric; the single implementation of every metric.

    ``ClassifierMetric.compute()``, ``RegressionMetric.compute()`` and the statistics
    layer (which calls it on resampled scenarios) all go through this function.

    Args:
        report_metric: Key of ``SKLEARN_METRIC_REGISTRY``.
        y_true: Actual values (strings as persisted are accepted for regression
            metrics and converted to float).
        y_pred: Predicted values.
        probabilities: Predicted probabilities, for probability metrics: scalars
            (probability of ``params["positive_label"]``) or dicts label -> probability.
        params: Metric parameters (``beta``, ``average``, ``positive_label``).

    Raises:
        ConfigError: If ``report_metric`` is unknown or scikit-learn is missing.
    """
    metric_fn = SKLEARN_METRIC_REGISTRY.get(report_metric)
    if metric_fn is None:
        raise ConfigError(
            f"unknown report_metric '{report_metric}' - "
            f"Available: {list(SKLEARN_METRIC_REGISTRY.keys())}"
        )
    kwargs: Dict[str, Any] = dict(params or {})
    if probabilities is not None:
        kwargs["probabilities"] = probabilities
    if report_metric in REGRESSION_METRICS:
        return float(metric_fn([float(v) for v in y_true], [float(v) for v in y_pred], **kwargs))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # UndefinedMetricWarning on degenerate resamples
        return float(metric_fn(list(y_true), list(y_pred), **kwargs))


def compute_classifier_details(
    y_true: Sequence[str], y_pred: Sequence[str], average: str
) -> ClassifierDetails:
    """Per-class precision/recall/f1/support and the confusion matrix over normalized labels."""
    labels: List[str] = sorted(set(y_true) | set(y_pred))
    precision, recall, f1, support = precision_recall_fscore_support(
        list(y_true), list(y_pred), labels=labels, zero_division=0
    )
    per_class: Dict[str, Dict[str, float]] = {
        label: {
            "precision": float(precision[i]),
            "recall": float(recall[i]),
            "f1": float(f1[i]),
            "support": float(support[i]),
        }
        for i, label in enumerate(labels)
    }
    matrix: List[List[int]] = confusion_matrix(
        list(y_true), list(y_pred), labels=labels
    ).astype(int).tolist()
    return ClassifierDetails(
        labels=labels,
        per_class=per_class,
        confusion_matrix=matrix,
        average=average,  # type: ignore[arg-type]
    )


def _as_probability(value: Any) -> float:
    """Coerce to a probability in [0, 1]; raises ValueError/TypeError otherwise."""
    if isinstance(value, bool):
        raise ValueError("boolean is not a probability")
    prob: float = float(value)
    if math.isnan(prob) or not 0.0 <= prob <= 1.0:
        raise ValueError(f"probability out of range: {prob}")
    return prob


def _resolve_path(obj: Any, dotted_key: str) -> Any:
    """
    Navigate a nested dict using a dotted-path key (e.g. "result.label").

    Raises:
        KeyError: If any key in the path is absent.
    """
    parts = dotted_key.split(".")
    current: Any = obj
    for part in parts:
        if isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(part)
    return current


class DeterministicMetric(ABC):
    """
    Abstract base class for deterministic (non-LLM) evaluation metrics.

    Subclasses implement evaluate_sample() for per-record scoring and
    compute() to aggregate into a population metric using scikit-learn.
    """

    kind: ClassVar[str] = "deterministic"
    needs_model: ClassVar[bool] = False
    default_threshold: ClassVar[Optional[float]] = None
    default_report_metric: ClassVar[str] = "accuracy"

    @classmethod
    def metric_params_from(cls, cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Parameters ``compute_population_metric`` needs, as persisted in the judge spec."""
        return {}

    def __init__(self, config: JudgeConfig) -> None:
        self.config: JudgeConfig = config
        self.name: str = config.name
        self.judge_type: str = config.type
        cfg: Dict[str, Any] = config.config or {}
        self.prediction_field: str = cfg.get("prediction_field", "prediction")
        self.actual_field: str = cfg.get("actual_field", "actual")
        self.report_metric: str = cfg.get("report_metric", self.default_report_metric)
        self._samples: List[PerSampleDeterministicResult] = []

    @abstractmethod
    def evaluate_sample(
        self,
        scenario_id: str,
        processor_output: str,
        scenario: Scenario,
    ) -> PerSampleDeterministicResult:
        """
        Evaluate a single sample.

        Args:
            scenario_id: Identifier of the scenario being evaluated.
            processor_output: Raw string output from the processor/model.
            scenario: The scenario providing ground-truth values.

        Returns:
            PerSampleDeterministicResult (skip_reason set when skipped).
        """

    @abstractmethod
    def compute(self) -> DeterministicRunResult:
        """
        Aggregate accumulated samples into a population metric.

        Returns:
            DeterministicRunResult with population_score=None when all skipped.
        """

    def _parse_output(self, processor_output: str) -> Optional[Dict[str, Any]]:
        """Parse processor_output as JSON dict; return None on failure."""
        try:
            parsed = json.loads(processor_output)
            if isinstance(parsed, dict):
                return parsed
            return None
        except (json.JSONDecodeError, TypeError):
            return None

    def _resolve_actual(self, scenario: Scenario) -> Optional[Any]:
        """
        Resolve actual value from scenario using actual_field path.

        Checks scenario.input (if dict) first, then scenario.model_dump().
        Returns None if not found.
        """
        # Try scenario.input dict first
        if isinstance(scenario.input, dict):
            try:
                return _resolve_path(scenario.input, self.actual_field)
            except KeyError:
                pass
        # Fall back to full scenario dict
        try:
            return _resolve_path(scenario.model_dump(), self.actual_field)
        except KeyError:
            return None


class ClassifierMetric(DeterministicMetric):
    """
    Deterministic classifier metric.

    Extracts a label prediction from JSON processor output,
    compares case-insensitively against the actual label from the scenario,
    and computes a population metric (e.g. accuracy, f1, fbeta) via scikit-learn.
    """

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        cfg: Dict[str, Any] = config.config or {}
        if self.report_metric == "fbeta" and "beta" not in cfg:
            raise ConfigError(
                f"ClassifierMetric '{self.name}': report_metric='fbeta' requires 'beta' in config - "
                "Add 'beta' field to judge config"
            )
        self.beta: float = float(cfg.get("beta", 1.0))
        self.average: str = str(cfg.get("average", "weighted"))
        if self.average not in AVERAGES:
            raise ConfigError(
                f"ClassifierMetric '{self.name}': invalid average '{self.average}' - "
                f"Use one of {list(AVERAGES)}"
            )
        positive: Any = cfg.get("positive_label")
        self.positive_label: Optional[str] = (
            None if positive is None else str(positive).strip().lower()
        )
        self.probability_field: Optional[str] = cfg.get("probability_field")
        if self.report_metric in PROBABILITY_METRICS and not self.probability_field:
            raise ConfigError(
                f"ClassifierMetric '{self.name}': report_metric='{self.report_metric}' requires "
                "'probability_field' in config - Add 'probability_field' to judge config"
            )
        self._y_true: List[str] = []
        self._y_pred: List[str] = []
        self._probabilities: List[Any] = []

    @classmethod
    def metric_params_from(cls, cfg: Dict[str, Any]) -> Dict[str, Any]:
        params: Dict[str, Any] = {"average": str(cfg.get("average", "weighted"))}
        if cfg.get("report_metric") == "fbeta":
            params["beta"] = float(cfg.get("beta", 1.0))
        if cfg.get("positive_label") is not None:
            params["positive_label"] = str(cfg["positive_label"]).strip().lower()
        return params

    @property
    def metric_params(self) -> Dict[str, Any]:
        return self.metric_params_from(self.config.config or {})

    def _extract_probability(self, parsed: Dict[str, Any]) -> Any:
        """Probability (scalar or per-class dict) from the parsed output.

        Raises:
            KeyError: field absent.
            ValueError: value is not a probability.
        """
        raw: Any = _resolve_path(parsed, str(self.probability_field))
        if isinstance(raw, dict):
            return {
                str(k).strip().lower(): _as_probability(v) for k, v in raw.items()
            }
        return _as_probability(raw)

    def evaluate_sample(
        self,
        scenario_id: str,
        processor_output: str,
        scenario: Scenario,
    ) -> PerSampleDeterministicResult:
        parsed = self._parse_output(processor_output)
        if parsed is None:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                skip_reason="outputs is not a dict",
            )
            self._samples.append(result)
            return result

        # Extract prediction
        try:
            prediction = str(_resolve_path(parsed, self.prediction_field))
        except KeyError:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                skip_reason=f"prediction_field not found: {self.prediction_field}",
            )
            self._samples.append(result)
            return result

        # Extract actual
        actual_value = self._resolve_actual(scenario)
        if actual_value is None:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                prediction=prediction,
                skip_reason=f"actual_field not found: {self.actual_field}",
            )
            self._samples.append(result)
            return result

        probability: Any = None
        if self.probability_field:
            try:
                probability = self._extract_probability(parsed)
            except KeyError:
                if self.report_metric in PROBABILITY_METRICS:
                    result = PerSampleDeterministicResult(
                        scenario_id=scenario_id,
                        prediction=prediction,
                        skip_reason=f"probability_field not found: {self.probability_field}",
                    )
                    self._samples.append(result)
                    return result
            except (TypeError, ValueError):
                if self.report_metric in PROBABILITY_METRICS:
                    result = PerSampleDeterministicResult(
                        scenario_id=scenario_id,
                        prediction=prediction,
                        skip_reason=f"invalid probability in field: {self.probability_field}",
                    )
                    self._samples.append(result)
                    return result

        # Labels are normalized once so the scored arrays, the per-sample match flag and
        # the persisted samples all agree.
        prediction = prediction.strip().lower()
        actual = str(actual_value).strip().lower()
        match = prediction == actual

        self._y_true.append(actual)
        self._y_pred.append(prediction)
        self._probabilities.append(probability)

        result = PerSampleDeterministicResult(
            scenario_id=scenario_id,
            prediction=prediction,
            actual=actual,
            match=match,
            probability=probability,
        )
        self._samples.append(result)
        return result

    def compute(self) -> DeterministicRunResult:
        population_score: Optional[float] = None
        if self._y_true:
            probabilities: Optional[List[Any]] = (
                list(self._probabilities) if self.report_metric in PROBABILITY_METRICS else None
            )
            try:
                population_score = compute_population_metric(
                    self.report_metric,
                    self._y_true,
                    self._y_pred,
                    probabilities=probabilities,
                    params=self.metric_params,
                )
            except ValueError as exc:  # e.g. roc_auc with a single class present
                logger.warning(f"Metric '{self.name}' ({self.report_metric}) not computable: {exc}")
            if population_score is not None and not math.isfinite(population_score):
                logger.warning(
                    f"Metric '{self.name}' ({self.report_metric}) is undefined for these samples"
                )
                population_score = None

        details: Optional[ClassifierDetails] = (
            compute_classifier_details(self._y_true, self._y_pred, self.average)
            if self._y_true
            else None
        )
        return DeterministicRunResult(
            metric_name=self.name,
            judge_type=self.judge_type,
            report_metric=self.report_metric,
            population_score=population_score,
            samples=list(self._samples),
            higher_is_better=METRIC_DIRECTION.get(self.report_metric, True),
            details=details,
        )


class RegressionMetric(DeterministicMetric):
    """
    Deterministic regression metric.

    Extracts a numeric prediction from JSON processor output,
    computes unbounded signed error (prediction − actual),
    and aggregates via scikit-learn regression metric.
    """

    default_report_metric: ClassVar[str] = "mean_absolute_error"

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self._y_true: List[float] = []
        self._y_pred: List[float] = []

    def evaluate_sample(
        self,
        scenario_id: str,
        processor_output: str,
        scenario: Scenario,
    ) -> PerSampleDeterministicResult:
        parsed = self._parse_output(processor_output)
        if parsed is None:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                skip_reason="outputs is not a dict",
            )
            self._samples.append(result)
            return result

        # Extract prediction
        try:
            prediction_raw = _resolve_path(parsed, self.prediction_field)
            prediction_val = float(prediction_raw)
        except KeyError:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                skip_reason=f"prediction_field not found: {self.prediction_field}",
            )
            self._samples.append(result)
            return result
        except (TypeError, ValueError):
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                skip_reason=f"prediction_field not found: {self.prediction_field}",
            )
            self._samples.append(result)
            return result

        # Extract actual
        actual_value = self._resolve_actual(scenario)
        if actual_value is None:
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                prediction=str(prediction_val),
                skip_reason=f"actual_field not found: {self.actual_field}",
            )
            self._samples.append(result)
            return result

        try:
            actual_val = float(actual_value)
        except (TypeError, ValueError):
            result = PerSampleDeterministicResult(
                scenario_id=scenario_id,
                prediction=str(prediction_val),
                skip_reason=f"actual_field not found: {self.actual_field}",
            )
            self._samples.append(result)
            return result

        raw_score = prediction_val - actual_val

        self._y_true.append(actual_val)
        self._y_pred.append(prediction_val)

        result = PerSampleDeterministicResult(
            scenario_id=scenario_id,
            prediction=str(prediction_val),
            actual=str(actual_val),
            raw_score=raw_score,
        )
        self._samples.append(result)
        return result

    def compute(self) -> DeterministicRunResult:
        population_score: Optional[float] = None
        if self._y_true:
            population_score = compute_population_metric(
                self.report_metric, self._y_true, self._y_pred
            )

        return DeterministicRunResult(
            metric_name=self.name,
            judge_type=self.judge_type,
            report_metric=self.report_metric,
            population_score=population_score,
            samples=list(self._samples),
            higher_is_better=METRIC_DIRECTION.get(self.report_metric, True),
        )


# Module-level registration
from gavel_ai.judges.judge_registry import JudgeRegistry  # noqa: E402

JudgeRegistry.register("classifier", ClassifierMetric)
JudgeRegistry.register("regression", RegressionMetric)
