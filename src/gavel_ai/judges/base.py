"""
Judge base class and interface for gavel-ai.

Defines the abstract Judge interface that all judge implementations must follow.
Per Architecture Decision 5: DeepEval-native judges with sequential execution.
"""

from abc import ABC, abstractmethod
from typing import ClassVar, Optional

from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario
from gavel_ai.telemetry import get_tracer


class Judge(ABC):
    """
    Abstract base class for judges.

    Per Epic 4 Story 4.1: All judges must implement the evaluate() method
    and produce JudgeResult with score (0.0-1.0), reasoning, and evidence.

    Judges evaluate processor outputs against scenarios and expected behavior,
    producing scored results that enable variant comparison.

    Class attributes (read by other components with ``getattr(cls, name, default)``):

    - ``kind``: ``"llm"`` here; subclasses declare ``"scorer"``, ``"plugin"``,
      ``"deterministic"``. Judges with ``protocol`` set are ``"external"`` regardless.
    - ``needs_model``: whether the judge calls an LLM.
    - ``default_threshold``: pass/fail threshold used when the config sets none
      (``None`` means pass rate is undefined).

    A subclass may also define ``preflight(self, scenarios) -> None`` raising
    ``ConfigError`` when scenario data cannot satisfy the judge; it runs before any
    model call.
    """

    kind: ClassVar[str] = "llm"
    needs_model: ClassVar[bool] = True
    default_threshold: ClassVar[Optional[float]] = None

    def __init__(self, config: JudgeConfig):
        """
        Initialize judge with configuration.

        Args:
            config: JudgeConfig instance with judge type, threshold, and settings
        """
        self.config = config
        self.tracer = get_tracer(__name__)

    @abstractmethod
    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        """
        Evaluate a subject's output against a scenario.

        Args:
            scenario: The test scenario with input and expected behavior
            subject_output: The output from the processor/system being evaluated

        Returns:
            JudgeResult with score (0.0-1.0), optional reasoning, and optional evidence

        Raises:
            JudgeError: On evaluation failures
        """
        pass
