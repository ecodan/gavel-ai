"""Scorer base class: deterministic, model-free, per-record judges."""

from abc import abstractmethod
from typing import Any, ClassVar, Dict, List, Optional

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.judges._fields import (
    MISSING,
    extract_output_value,
    missing_expected_ids,
    resolve_expected,
    to_text,
)
from gavel_ai.judges.base import Judge
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario


class Scorer(Judge):
    """
    Base for built-in scorers.

    Scorers run without network or LLM calls. They raise only on bad config (at
    construction) or bad scenario data (``preflight``); bad *output* scores 0.0
    with reasoning.
    """

    kind: ClassVar[str] = "scorer"
    needs_model: ClassVar[bool] = False
    default_threshold: ClassVar[Optional[float]] = 1.0
    needs_expected: ClassVar[bool] = False

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self.options: Dict[str, Any] = dict(config.config or {})

    def requires_expected(self) -> bool:
        """Whether this configured instance needs an expected value."""
        return self.needs_expected

    def preflight(self, scenarios: List[Scenario]) -> None:
        """Raise ConfigError listing scenarios that lack an expected value."""
        if not self.requires_expected():
            return None
        missing: List[str] = missing_expected_ids(scenarios, self.options)
        if missing:
            raise ConfigError(
                f"Judge '{self.config.name}' (type '{self.config.type}') needs an expected "
                f"value but these scenarios have none: {', '.join(missing)}"
            )
        return None

    def score(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        """Score one output (sync)."""
        value: Any = extract_output_value(subject_output, self.options.get("output_field"))
        if value is MISSING:
            return JudgeResult(
                score=0.0,
                reasoning=f"output field '{self.options.get('output_field')}' not found in output",
            )
        expected: Optional[Any] = None
        if self.requires_expected():
            expected = resolve_expected(scenario, self.options)
            if expected is None:
                return JudgeResult(
                    score=0.0, reasoning=f"no expected value for scenario '{scenario.id}'"
                )
        return self.score_value(to_text(value), expected, scenario)

    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return self.score(scenario, subject_output)

    @abstractmethod
    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        """Score the resolved output text against the (optional) expected value."""
