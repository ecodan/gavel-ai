import pytest

pytestmark = pytest.mark.unit
"""
Unit tests for DeepEval judge integration.

Tests Story 4.2 acceptance criteria:
- DeepEval judges can be instantiated
- Evaluation logic executes correctly
- Results are wrapped in JudgeResult with scores normalized to 1-10
- Errors are wrapped in JudgeError with recovery guidance
"""

import pytest
from deepeval.test_case import LLMTestCaseParams

from gavel_ai.core.exceptions import JudgeError
from gavel_ai.core.models import JudgeConfig, JudgeResult, Scenario
from gavel_ai.judges.deepeval_judge import DeepEvalJudge


@pytest.fixture(autouse=True)
def fake_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """DeepEval builds an OpenAI client when a metric is created, even though every
    model call here is mocked. A fake key keeps these tests independent of the
    developer's environment and of other tests' leftovers."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake")


@pytest.fixture
def answer_relevancy_config():
    """Create config for answer relevancy judge."""
    return JudgeConfig(
        name="relevancy",
        type="deepeval.answer_relevancy",
        threshold=0.7,
        config={"model": "gpt-4"},
    )


@pytest.fixture
def faithfulness_config():
    """Create config for faithfulness judge."""
    return JudgeConfig(
        name="faithfulness",
        type="deepeval.faithfulness",
        threshold=0.8,
    )


@pytest.fixture
def geval_config():
    """Create config for GEval judge."""
    return JudgeConfig(
        name="custom",
        type="deepeval.geval",
        threshold=0.7,
        config={
            "name": "custom_quality",
            "criteria": "Evaluate response quality",
            "evaluation_steps": ["Check accuracy", "Evaluate clarity"],
            "model": "gpt-4",
        },
    )


@pytest.fixture
def geval_config_with_template():
    """Create config for GEval judge with expected_output_template."""
    return JudgeConfig(
        name="custom_template",
        type="deepeval.geval",
        threshold=0.7,
        config={
            "name": "template_quality",
            "criteria": "Evaluate response quality",
            "evaluation_steps": ["Check accuracy", "Evaluate clarity"],
            "expected_output_template": "The capital of {{country}} is {{capital}}",
            "model": "gpt-4",
        },
    )


@pytest.fixture
def mock_scenario():
    """Create a test scenario."""
    return Scenario(
        id="scenario-1",
        input={
            "text": "What is the capital of France?",
            "context": "Geography question",
        },
        expected_behavior="Paris",
    )


class TestDeepEvalJudgeInitialization:
    """Test DeepEvalJudge initialization."""

    def test_answer_relevancy_judge_creation(self, mock_deepeval_metrics, answer_relevancy_config):
        """Test creating answer relevancy judge."""
        from unittest.mock import ANY

        judge = DeepEvalJudge(answer_relevancy_config)

        assert judge.config == answer_relevancy_config
        assert judge.metric == mock_deepeval_metrics["relevancy_instance"]
        mock_deepeval_metrics["AnswerRelevancyMetric"].assert_called_once_with(
            threshold=0.7,
            model=ANY,  # DeepEval wraps model string in GPTModel object
        )

    def test_faithfulness_judge_creation(self, mock_deepeval_metrics, faithfulness_config):
        """Test creating faithfulness judge."""
        judge = DeepEvalJudge(faithfulness_config)

        assert judge.config == faithfulness_config
        assert judge.metric == mock_deepeval_metrics["faithfulness_instance"]
        mock_deepeval_metrics["FaithfulnessMetric"].assert_called_once_with(threshold=0.8)

    def test_geval_judge_creation(self, mock_deepeval_metrics, geval_config):
        """Test creating GEval judge."""
        from unittest.mock import ANY

        judge = DeepEvalJudge(geval_config)

        assert judge.config == geval_config
        assert judge.metric == mock_deepeval_metrics["geval_instance"]
        mock_deepeval_metrics["GEval"].assert_called_once_with(
            name="custom_quality",
            criteria="Evaluate response quality",
            evaluation_steps=["Check accuracy", "Evaluate clarity"],
            evaluation_params=[
                LLMTestCaseParams.INPUT,
                LLMTestCaseParams.ACTUAL_OUTPUT,
                LLMTestCaseParams.EXPECTED_OUTPUT,
            ],
            model=ANY,  # DeepEval wraps model string in GPTModel object
            threshold=0.7,
        )

    def test_unsupported_judge_type_raises_error(self, mock_deepeval_metrics):
        """Test that unsupported judge type raises JudgeError."""
        config = JudgeConfig(
            name="unsupported",
            type="deepeval.unknown",
        )

        with pytest.raises(JudgeError) as exc_info:
            DeepEvalJudge(config)

        assert "Unsupported DeepEval judge type" in str(exc_info.value)
        assert "deepeval.unknown" in str(exc_info.value)


class TestDeepEvalJudgeEvaluation:
    """Test DeepEvalJudge evaluation."""

    @pytest.mark.asyncio
    async def test_evaluate_with_high_score(
        self, mock_deepeval_metrics, answer_relevancy_config, mock_scenario
    ):
        """Test evaluation with high score."""
        # Setup mock metric behavior
        mock_metric = mock_deepeval_metrics["relevancy_instance"]
        mock_metric.score = 0.95  # High score
        mock_metric.reason = "Highly relevant and accurate"

        judge = DeepEvalJudge(answer_relevancy_config)
        result = await judge.evaluate(mock_scenario, "The capital is Paris")

        # Verify result
        assert isinstance(result, JudgeResult)
        assert result.score == 0.95
        assert "Highly relevant" in result.reasoning
        assert "0.950" in result.evidence

        # Verify metric was called
        mock_metric.measure.assert_called_once()

    @pytest.mark.asyncio
    async def test_evaluate_with_medium_score(
        self, mock_deepeval_metrics, faithfulness_config, mock_scenario
    ):
        """Test evaluation with medium score."""
        # Setup mock metric behavior
        mock_metric = mock_deepeval_metrics["faithfulness_instance"]
        mock_metric.score = 0.55  # Medium score
        mock_metric.reason = "Partially faithful"

        judge = DeepEvalJudge(faithfulness_config)
        result = await judge.evaluate(mock_scenario, "Paris is nice")

        # Verify result
        assert isinstance(result, JudgeResult)
        assert result.score == 0.55
        assert "Partially faithful" in result.reasoning

    @pytest.mark.asyncio
    async def test_evaluate_with_low_score(
        self, mock_deepeval_metrics, answer_relevancy_config, mock_scenario
    ):
        """Test evaluation with low score."""
        # Setup mock metric behavior
        mock_metric = mock_deepeval_metrics["relevancy_instance"]
        mock_metric.score = 0.1  # Low score
        mock_metric.reason = "Not relevant"

        judge = DeepEvalJudge(answer_relevancy_config)
        result = await judge.evaluate(mock_scenario, "I don't know")

        # Verify result
        assert isinstance(result, JudgeResult)
        assert result.score == 0.1
        assert "Not relevant" in result.reasoning

    @pytest.mark.asyncio
    async def test_evaluate_with_geval(self, mock_deepeval_metrics, geval_config, mock_scenario):
        """Test evaluation with custom GEval judge."""
        # Setup mock metric behavior
        mock_metric = mock_deepeval_metrics["geval_instance"]
        mock_metric.score = 0.85  # High score for custom criteria
        mock_metric.reason = "Meets custom quality criteria: accurate and clear"

        judge = DeepEvalJudge(geval_config)
        result = await judge.evaluate(mock_scenario, "Paris is the capital")

        # Verify result
        assert isinstance(result, JudgeResult)
        assert result.score == 0.85
        assert "custom quality criteria" in result.reasoning
        assert "0.850" in result.evidence

        # Verify metric was called correctly
        mock_metric.measure.assert_called_once()


class TestDeepEvalJudgeErrorHandling:
    """Test DeepEvalJudge error handling."""

    @pytest.mark.asyncio
    async def test_evaluation_failure_raises_judge_error(
        self, mock_deepeval_metrics, answer_relevancy_config, mock_scenario
    ):
        """Test that evaluation failures raise JudgeError."""
        # Setup mock metric to raise exception
        mock_metric = mock_deepeval_metrics["relevancy_instance"]
        mock_metric.measure.side_effect = Exception("API error")

        judge = DeepEvalJudge(answer_relevancy_config)

        with pytest.raises(JudgeError) as exc_info:
            await judge.evaluate(mock_scenario, "test output")

        assert "DeepEval evaluation failed" in str(exc_info.value)
        assert "API error" in str(exc_info.value)


class TestDeepEvalJudgeScoreNormalization:
    """Test score normalization."""

    def test_score_normalization_boundary_values(
        self, mock_deepeval_metrics, answer_relevancy_config
    ):
        """Test score clamping at boundaries."""
        judge = DeepEvalJudge(answer_relevancy_config)

        # Test boundary values
        assert judge._normalize_score(0.0) == 0.0
        assert judge._normalize_score(1.0) == 1.0
        assert judge._normalize_score(0.5) == 0.5

    def test_score_normalization_range(self, mock_deepeval_metrics, answer_relevancy_config):
        """Test score pass-through across range, clamped to [0.0, 1.0]."""
        judge = DeepEvalJudge(answer_relevancy_config)

        test_cases = [
            (0.0, 0.0),
            (0.1, 0.1),
            (0.2, 0.2),
            (0.3, 0.3),
            (0.4, 0.4),
            (0.5, 0.5),
            (0.6, 0.6),
            (0.7, 0.7),
            (0.8, 0.8),
            (0.9, 0.9),
            (1.0, 1.0),
            (-0.1, 0.0),  # clamped
            (1.1, 1.0),  # clamped
        ]

        for raw_score, expected_normalized in test_cases:
            normalized = judge._normalize_score(raw_score)
            assert normalized == expected_normalized
            assert 0.0 <= normalized <= 1.0


class TestGEvalExpectedOutputTemplate:
    """Test GEval custom expected_output_template support."""

    def test_expected_output_template_rendering(
        self, mock_deepeval_metrics, geval_config_with_template, mock_scenario
    ):
        """Test that expected_output_template is rendered with scenario context."""
        # Create a scenario with template variables
        scenario_with_vars = Scenario(
            id="geography",
            input={
                "text": "What is the capital of France?",
                "country": "France",
                "capital": "Paris",
            },
            expected_behavior="Paris",
        )

        judge = DeepEvalJudge(geval_config_with_template)

        # Get expected output via _get_expected_output
        expected = judge._get_expected_output(scenario_with_vars)

        # Verify template was rendered correctly
        assert expected == "The capital of France is Paris"
        assert "{{" not in expected, "Template should be fully rendered"

    def test_expected_output_template_with_test_case(
        self, mock_deepeval_metrics, geval_config_with_template
    ):
        """Test that expected_output_template is used in test case creation."""
        scenario_with_vars = Scenario(
            id="geography",
            input={
                "text": "What is the capital?",
                "country": "France",
                "capital": "Paris",
            },
        )

        judge = DeepEvalJudge(geval_config_with_template)
        test_case = judge._create_test_case(scenario_with_vars, "Paris")

        # Verify expected_output was set to rendered template
        assert test_case.expected_output == "The capital of France is Paris"
        assert test_case.input == "What is the capital?"
        assert test_case.actual_output == "Paris"

    def test_expected_output_fallback_to_scenario(
        self, mock_deepeval_metrics, geval_config_with_template, mock_scenario
    ):
        """Test fallback to scenario.expected when no template variables."""
        # Scenario without template variables - should use scenario.expected
        judge = DeepEvalJudge(geval_config_with_template)
        expected = judge._get_expected_output(mock_scenario)

        # Should fall back to scenario.expected_behavior
        assert expected == mock_scenario.expected_behavior
        assert expected == "Paris"

    def test_geval_without_template(self, mock_deepeval_metrics, geval_config, mock_scenario):
        """Test GEval judge works without expected_output_template."""
        judge = DeepEvalJudge(geval_config)
        expected = judge._get_expected_output(mock_scenario)

        # Should use scenario.expected_behavior
        assert expected == "Paris"


class TestScenarioFieldMapping:
    """Test field_mapping dot-notation resolution in _create_test_case."""

    def test_field_mapping_resolves_input_from_dict(self, mock_deepeval_metrics, geval_config):
        """field_mapping.input overrides default input extraction."""
        geval_config.config["field_mapping"] = {"input": "input.query"}
        scenario = Scenario(
            id="s1",
            input={"query": "What is 2+2?", "text": "Ignored"},
            expected_behavior="4",
        )
        judge = DeepEvalJudge(geval_config)
        test_case = judge._create_test_case(scenario, "4")

        assert test_case.input == "What is 2+2?"

    def test_field_mapping_resolves_expected_output_from_metadata(
        self, mock_deepeval_metrics, geval_config
    ):
        """field_mapping.expected_output reads from nested metadata path."""
        geval_config.config["field_mapping"] = {"expected_output": "metadata.schema"}
        scenario = Scenario(
            id="s1",
            input="some input",
            metadata={"schema": '{"type": "object"}'},
        )
        judge = DeepEvalJudge(geval_config)
        test_case = judge._create_test_case(scenario, "output")

        assert test_case.expected_output == '{"type": "object"}'

    def test_field_mapping_resolves_actual_output_from_scenario(
        self, mock_deepeval_metrics, geval_config
    ):
        """field_mapping.actual_output overrides processor output."""
        geval_config.config["field_mapping"] = {"actual_output": "metadata.recorded_output"}
        scenario = Scenario(
            id="s1",
            input="input",
            expected_behavior="expected",
            metadata={"recorded_output": "pre-generated output"},
        )
        judge = DeepEvalJudge(geval_config)
        test_case = judge._create_test_case(scenario, "live output ignored")

        assert test_case.actual_output == "pre-generated output"

    def test_field_mapping_missing_path_falls_back(self, mock_deepeval_metrics, geval_config):
        """When a mapped path resolves to None, fallback behavior applies."""
        geval_config.config["field_mapping"] = {"actual_output": "metadata.nonexistent"}
        scenario = Scenario(id="s1", input="input", expected_behavior="expected")
        judge = DeepEvalJudge(geval_config)
        test_case = judge._create_test_case(scenario, "fallback output")

        # Falls back to processor output when resolution returns None
        assert test_case.actual_output == "fallback output"

    def test_resolve_field_traverses_nested_dict(self, mock_deepeval_metrics, geval_config):
        """_resolve_field handles multi-level dot notation."""
        scenario = Scenario(
            id="s1",
            input="x",
            metadata={"level1": {"level2": "deep value"}},
        )
        judge = DeepEvalJudge(geval_config)
        result = judge._resolve_field(scenario, "metadata.level1.level2")

        assert result == "deep value"

    def test_resolve_field_returns_none_for_missing_key(self, mock_deepeval_metrics, geval_config):
        """_resolve_field returns None when any segment is missing."""
        scenario = Scenario(id="s1", input="x")
        judge = DeepEvalJudge(geval_config)

        assert judge._resolve_field(scenario, "metadata.missing") is None
        assert judge._resolve_field(scenario, "nonexistent_attr") is None


class TestGEvalStrictMode:
    """Test strict_mode flag on GEval judge."""

    def test_strict_mode_passed_to_geval(self, mock_deepeval_metrics):
        """strict_mode=True is forwarded to the GEval constructor."""
        from unittest.mock import ANY

        config = JudgeConfig(
            name="strict-judge",
            type="deepeval.geval",
            config={
                "criteria": "Is the output correct?",
                "evaluation_steps": ["Check correctness"],
                "model": "gpt-4",
                "strict_mode": True,
            },
        )
        DeepEvalJudge(config)

        mock_deepeval_metrics["GEval"].assert_called_once_with(
            name="strict-judge",
            criteria="Is the output correct?",
            evaluation_steps=["Check correctness"],
            evaluation_params=[
                LLMTestCaseParams.INPUT,
                LLMTestCaseParams.ACTUAL_OUTPUT,
                LLMTestCaseParams.EXPECTED_OUTPUT,
            ],
            model=ANY,
            threshold=0.5,
            strict_mode=True,
        )

    def test_strict_mode_omitted_when_not_set(self, mock_deepeval_metrics, geval_config):
        """When strict_mode is absent from config, it is not forwarded to GEval."""
        from unittest.mock import ANY, call

        DeepEvalJudge(geval_config)

        _, kwargs = mock_deepeval_metrics["GEval"].call_args
        assert "strict_mode" not in kwargs


class TestRateLimitRetry:
    """Test rate-limit retry logic for DeepEval judge evaluation."""

    @pytest.mark.asyncio
    async def test_rate_limit_retries_and_succeeds(
        self, mock_deepeval_metrics, answer_relevancy_config, mock_scenario
    ):
        """Test that rate-limit errors are retried and eventually succeed."""
        from unittest.mock import AsyncMock, patch
        import tenacity

        mock_metric = mock_deepeval_metrics["relevancy_instance"]
        mock_metric.score = 0.85
        mock_metric.reason = "Good match"

        # Create RetryError with rate-limit cause
        future = tenacity.Future(1)
        future.set_exception(RuntimeError("anthropic.RateLimitError: 429 too many requests"))
        retry_error = tenacity.RetryError(future)

        call_count = 0

        async def mock_to_thread(fn, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:  # First 2 calls raise
                raise retry_error
            # 3rd call succeeds (actually run the metric measure)
            return fn(*args, **kwargs)

        judge = DeepEvalJudge(answer_relevancy_config)
        with patch("asyncio.to_thread", side_effect=mock_to_thread), patch(
            "asyncio.sleep", new_callable=AsyncMock
        ) as mock_sleep:
            result = await judge.evaluate(mock_scenario, "Paris is the capital of France")

            # Verify result is returned (metric.measure was eventually called)
            assert isinstance(result, JudgeResult)
            assert result.score == 0.85

            # Verify sleep was called twice (on first and second failure)
            assert mock_sleep.call_count == 2

    @pytest.mark.asyncio
    async def test_rate_limit_all_retries_exhausted(
        self, answer_relevancy_config, mock_scenario
    ):
        """Test that rate-limit errors raise JudgeError when all retries exhausted."""
        from unittest.mock import patch, AsyncMock
        import tenacity

        # Create RetryError with rate-limit cause
        future = tenacity.Future(1)
        future.set_exception(RuntimeError("anthropic.RateLimitError: too many requests"))
        retry_error = tenacity.RetryError(future)

        async def mock_to_thread(fn, *args, **kwargs):
            raise retry_error

        judge = DeepEvalJudge(answer_relevancy_config)
        with patch("asyncio.to_thread", side_effect=mock_to_thread), patch(
            "asyncio.sleep", new_callable=AsyncMock
        ) as mock_sleep:
            with pytest.raises(JudgeError, match="exhausted rate-limit retries"):
                await judge.evaluate(mock_scenario, "test output")

            # Should have retried 3 times (initial + 3 retries), so 3 sleeps
            assert mock_sleep.call_count == 3

    @pytest.mark.asyncio
    async def test_non_rate_limit_retry_error_raises_immediately(
        self, answer_relevancy_config, mock_scenario
    ):
        """Test that non-rate-limit RetryErrors (e.g. auth) fail immediately."""
        from unittest.mock import patch, AsyncMock
        import tenacity

        # Create RetryError with auth error cause (not rate-limit)
        future = tenacity.Future(1)
        future.set_exception(RuntimeError("anthropic.AuthenticationError: invalid key"))
        retry_error = tenacity.RetryError(future)

        async def mock_to_thread(fn, *args, **kwargs):
            raise retry_error

        judge = DeepEvalJudge(answer_relevancy_config)
        with patch("asyncio.to_thread", side_effect=mock_to_thread), patch(
            "asyncio.sleep", new_callable=AsyncMock
        ) as mock_sleep:
            with pytest.raises(JudgeError, match="DeepEval evaluation failed"):
                await judge.evaluate(mock_scenario, "test output")

            # Should NOT have slept (no retries for auth error)
            assert mock_sleep.call_count == 0
