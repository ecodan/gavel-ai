"""
Judges module for gavel-ai.

Judge implementations for LLM evaluation.

This module contains the Judge base class and DeepEval integration for scoring LLM outputs.
Per Architecture Decision 5: DeepEval-native judges with sequential execution.
"""

from typing import Any, Dict, Type

# Importing deterministic_metric registers "classifier" and "regression".
from gavel_ai.judges import deterministic_metric as _deterministic_metric  # noqa: F401
from gavel_ai.judges.base import Judge
from gavel_ai.judges.deepeval_judge import DeepEvalJudge
from gavel_ai.judges.judge_executor import JudgeExecutor
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.judges.python_judge import PythonJudge
from gavel_ai.judges.scorers import (
    ContainsScorer,
    ExactMatchScorer,
    JsonSchemaScorer,
    JsonValidScorer,
    RegexScorer,
    TextSimilarityScorer,
)

_BUILTIN_TYPES: Dict[str, Type[Any]] = {
    "exact_match": ExactMatchScorer,
    "contains": ContainsScorer,
    "regex": RegexScorer,
    "json_valid": JsonValidScorer,
    "json_schema": JsonSchemaScorer,
    "text_similarity": TextSimilarityScorer,
    "python": PythonJudge,
    "classifier": _deterministic_metric.ClassifierMetric,
    "regression": _deterministic_metric.RegressionMetric,
}


def _register_default_judges() -> None:
    """Register default judge implementations with the registry (idempotent)."""
    # Register DeepEvalJudge for all supported DeepEval types
    for judge_type in DeepEvalJudge.JUDGE_TYPE_MAP.keys():
        if judge_type not in JudgeRegistry._registry:
            JudgeRegistry.register(judge_type, DeepEvalJudge)
    for judge_type, judge_class in _BUILTIN_TYPES.items():
        if judge_type not in JudgeRegistry._registry:
            JudgeRegistry.register(judge_type, judge_class)


# Auto-register judges on module import
_register_default_judges()

# Export public API
__all__ = ["Judge", "DeepEvalJudge", "JudgeRegistry", "JudgeExecutor", "PythonJudge"]
