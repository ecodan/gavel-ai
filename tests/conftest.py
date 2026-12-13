"""
Pytest configuration and shared fixtures for gavel-ai tests.

This module provides:
- Logging fixtures
- Mock provider fixtures
- Sample configuration fixtures
- Temporary directory fixtures
"""

import json
import logging
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional
from unittest.mock import MagicMock, patch

import httpx
import pytest

from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext


@pytest.fixture
def temp_eval_dir() -> Path:
    """Create and return a temporary evaluation directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def temp_config_file(temp_eval_dir: Path) -> Path:
    """Create and return a temporary config file path."""
    config_file = temp_eval_dir / "config.json"
    return config_file


@pytest.fixture
def sample_processor_config() -> Dict[str, Any]:
    """Return sample processor configuration."""
    return {
        "processor_type": "prompt_input",
        "parallelism": 1,
        "timeout_seconds": 30,
        "metadata": {"version": "1.0"},
    }


@pytest.fixture
def sample_eval_config() -> Dict[str, Any]:
    """Return sample evaluation configuration."""
    return {
        "eval_name": "test_eval",
        "workflow_type": "oneshot",
        "processor_config": {
            "processor_type": "prompt_input",
            "parallelism": 1,
        },
        "judge_config": [
            {
                "name": "test_judge",
                "type": "deepeval.similarity",
            }
        ],
    }


@pytest.fixture
def sample_scenarios() -> list:
    """Return sample test scenarios."""
    return [
        {
            "id": "scenario_1",
            "description": "Test scenario 1",
            "variants": [
                {
                    "id": "variant_1",
                    "name": "Test variant",
                    "input": "Test input",
                    "expected": "Test output",
                }
            ],
        },
        {
            "id": "scenario_2",
            "description": "Test scenario 2",
            "variants": [
                {
                    "id": "variant_1",
                    "name": "Another variant",
                    "input": "Another input",
                    "expected": "Another output",
                }
            ],
        },
    ]


@pytest.fixture
def mock_logger() -> logging.Logger:
    """Return a mock logger for testing."""
    logger = logging.getLogger("test_logger")
    logger.setLevel(logging.DEBUG)

    # Create a handler that logs to console for debugging
    handler = logging.StreamHandler()
    handler.setLevel(logging.DEBUG)

    # Use standard format matching project conventions
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] <%(filename)s:%(lineno)s> %(message)s"
    )
    handler.setFormatter(formatter)

    # Add handler to logger
    if not logger.handlers:
        logger.addHandler(handler)

    return logger


@pytest.fixture(scope="session", autouse=True)
def setup_logging() -> None:
    """Configure logging for all tests."""
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(levelname)s] <%(filename)s:%(lineno)s> %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


# Mock provider fixtures (placeholders for future implementation)
@pytest.fixture
def mock_claude_provider() -> Dict[str, Any]:
    """Mock Claude provider configuration."""
    return {
        "provider": "anthropic",
        "model": "claude-3-5-sonnet-20241022",
        "api_key": "mock-key",
    }


@pytest.fixture
def mock_gpt_provider() -> Dict[str, Any]:
    """Mock GPT provider configuration."""
    return {
        "provider": "openai",
        "model": "gpt-4",
        "api_key": "mock-key",
    }


@pytest.fixture
def mock_ollama_provider() -> Dict[str, Any]:
    """Mock Ollama provider configuration."""
    return {
        "provider": "ollama",
        "model": "llama2",
        "base_url": "http://localhost:11434",
    }


@pytest.fixture
def mock_deepeval_metrics():
    """
    Mock all DeepEval metrics to avoid API key requirements in tests.

    Returns a dict of mocked metric instances that can be configured per test.
    """
    with (
        patch("gavel_ai.judges.deepeval_judge.AnswerRelevancyMetric") as mock_relevancy,
        patch("gavel_ai.judges.deepeval_judge.ContextualRelevancyMetric") as mock_contextual,
        patch("gavel_ai.judges.deepeval_judge.FaithfulnessMetric") as mock_faithfulness,
        patch("gavel_ai.judges.deepeval_judge.HallucinationMetric") as mock_hallucination,
        patch("gavel_ai.judges.deepeval_judge.GEval") as mock_geval,
    ):
        # Create mock instances that will be returned
        mock_relevancy_instance = MagicMock()
        mock_contextual_instance = MagicMock()
        mock_faithfulness_instance = MagicMock()
        mock_hallucination_instance = MagicMock()
        mock_geval_instance = MagicMock()

        # Configure the class mocks to return the instances
        mock_relevancy.return_value = mock_relevancy_instance
        mock_contextual.return_value = mock_contextual_instance
        mock_faithfulness.return_value = mock_faithfulness_instance
        mock_hallucination.return_value = mock_hallucination_instance
        mock_geval.return_value = mock_geval_instance

        # Import and patch the JUDGE_TYPE_MAP to use our mocks
        from gavel_ai.judges.deepeval_judge import DeepEvalJudge

        original_map = DeepEvalJudge.JUDGE_TYPE_MAP.copy()
        DeepEvalJudge.JUDGE_TYPE_MAP = {
            "deepeval.answer_relevancy": mock_relevancy,
            "deepeval.contextual_relevancy": mock_contextual,
            "deepeval.faithfulness": mock_faithfulness,
            "deepeval.hallucination": mock_hallucination,
            "deepeval.geval": mock_geval,
        }

        yield {
            "AnswerRelevancyMetric": mock_relevancy,
            "ContextualRelevancyMetric": mock_contextual,
            "FaithfulnessMetric": mock_faithfulness,
            "HallucinationMetric": mock_hallucination,
            "GEval": mock_geval,
            "relevancy_instance": mock_relevancy_instance,
            "contextual_instance": mock_contextual_instance,
            "faithfulness_instance": mock_faithfulness_instance,
            "hallucination_instance": mock_hallucination_instance,
            "geval_instance": mock_geval_instance,
        }

        # Restore original map
        DeepEvalJudge.JUDGE_TYPE_MAP = original_map


# Markers for test categorization
def pytest_configure(config: Any) -> None:
    """Configure pytest markers."""
    config.addinivalue_line("markers", "unit: Unit tests")
    config.addinivalue_line("markers", "integration: Integration tests")
    config.addinivalue_line("markers", "slow: Slow running tests")
    config.addinivalue_line("markers", "asyncio: Async tests")


# Telemetry test fixtures
@pytest.fixture(scope="session", autouse=True)
def ensure_telemetry_initialized():
    """
    Ensure telemetry module is properly initialized for all tests.

    This fixture runs once per session and ensures our DynamicSpanProcessor
    is properly connected to the global TracerProvider. This is needed because
    pytest plugins (deepeval, logfire) may initialize OT before our module.
    """
    from gavel_ai.telemetry import spans

    # Force re-registration of our processor if needed
    if spans._dynamic_processor is None:
        spans._tracer_provider = spans._initialize_tracer_provider()

    yield

    # Reset telemetry after all tests
    from gavel_ai.telemetry import reset_telemetry

    reset_telemetry()


@pytest.fixture
def reset_telemetry_after_test():
    """Reset telemetry state after each test that uses this fixture."""
    from gavel_ai.telemetry import reset_telemetry

    yield
    reset_telemetry()


# ---------------------------------------------------------------------------
# Eval directory builder + fake LLM (scoring-foundations tests)
# ---------------------------------------------------------------------------


DEFAULT_MODEL: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-test",
    "model_parameters": {"temperature": 0.9, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-test"},
}

DEFAULT_SCENARIOS: List[Dict[str, Any]] = [
    {"id": f"s{i}", "input": {"text": f"item {i}"}, "expected_behavior": f"expected {i}"}
    for i in range(1, 5)
]


class EvalFixture:
    """Handle to an eval directory built under tmp_path."""

    def __init__(self, root: Path, name: str, runs_dir: Path) -> None:
        self.root = root
        self.name = name
        self.runs_dir = runs_dir

    @property
    def eval_dir(self) -> Path:
        return self.root / self.name

    def eval_context(self) -> LocalFileSystemEvalContext:
        return LocalFileSystemEvalContext(self.name, eval_root=self.root)

    def run_context(self, run_id: str = "run-20260101-000001", snapshot: bool = False) -> LocalRunContext:
        return LocalRunContext(
            self.eval_context(), base_dir=self.runs_dir, run_id=run_id, snapshot=snapshot
        )


EvalBuilder = Callable[..., EvalFixture]


@pytest.fixture
def eval_builder(tmp_path: Path) -> EvalBuilder:
    """Return a function that builds an eval directory (config, prompts, data) in tmp_path."""

    def build(
        *,
        variants: Optional[List[Any]] = None,
        models: Optional[Dict[str, Dict[str, Any]]] = None,
        agents: Optional[Dict[str, Dict[str, Any]]] = None,
        judges: Optional[List[Dict[str, Any]]] = None,
        scenarios: Optional[List[Dict[str, Any]]] = None,
        execution: Optional[Dict[str, Any]] = None,
        eval_extra: Optional[Dict[str, Any]] = None,
        test_subjects: Optional[List[Dict[str, Any]]] = None,
        name: str = "test-eval",
    ) -> EvalFixture:
        models = models if models is not None else {"claude-test": dict(DEFAULT_MODEL)}
        variants = variants if variants is not None else list(models.keys())
        config_dir = tmp_path / name / "config"
        (config_dir / "prompts").mkdir(parents=True)
        (config_dir / "judges").mkdir(parents=True)
        (tmp_path / name / "data").mkdir(parents=True)
        eval_config: Dict[str, Any] = {
            "eval_name": name,
            "eval_type": "oneshot",
            "test_subject_type": "local",
            "test_subjects": test_subjects
            if test_subjects is not None
            else [{"prompt_name": "default", "judges": judges or []}],
            "variants": variants,
            "scenarios": {"source": "file.local", "name": "scenarios.json"},
        }
        if execution is not None:
            eval_config["execution"] = execution
        eval_config.update(eval_extra or {})
        (config_dir / "eval_config.json").write_text(json.dumps(eval_config))
        agents_json: Dict[str, Any] = {"_models": models}
        agents_json.update(agents or {})
        (config_dir / "agents.json").write_text(json.dumps(agents_json))
        (config_dir / "prompts" / "default.toml").write_text('v1 = "Answer: {{text}}"')
        (tmp_path / name / "data" / "scenarios.json").write_text(
            json.dumps(scenarios if scenarios is not None else DEFAULT_SCENARIOS)
        )
        return EvalFixture(tmp_path, name, tmp_path / "runs")

    return build


class FakeLLM:
    """Records create_agent calls and answers call_agent via an optional callback."""

    def __init__(self) -> None:
        self.model_defs: List[Any] = []
        self.output_fn: Callable[[Any, str], str] = lambda model_def, prompt: '{"label": "yes"}'

    def create_agent(self, model_def: Any, *args: Any, **kwargs: Any) -> Any:
        self.model_defs.append(model_def)
        agent = MagicMock()
        agent.model_def = model_def
        return agent

    async def call_agent(self, agent: Any, prompt: str, **kwargs: Any) -> Any:
        result = MagicMock()
        result.output = self.output_fn(agent.model_def, prompt)
        result.metadata = {"latency_ms": 10, "tokens": {"prompt": 5, "completion": 2}}
        return result


@pytest.fixture
def fake_llm() -> Any:
    """Patch the LLM boundary (ProviderFactory in prompt_processor) with a FakeLLM."""
    fake = FakeLLM()
    with patch("gavel_ai.processors.prompt_processor.ProviderFactory") as mock_factory:
        mock_factory.return_value = fake
        yield fake


@pytest.fixture
def http_capture(monkeypatch: pytest.MonkeyPatch) -> Iterator[List[Dict[str, Any]]]:
    """Route every httpx.AsyncClient through a MockTransport that records requests.

    The mock SUT answers ``{"status": "ok", "result": {"output": "from <path>"}}``.
    """
    captured: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body: Dict[str, Any] = json.loads(request.content.decode("utf-8"))
        captured.append(
            {"url": str(request.url), "headers": dict(request.headers), "json": body}
        )
        return httpx.Response(
            200, json={"status": "ok", "result": {"output": f"from {request.url.path}"}}
        )

    transport: httpx.MockTransport = httpx.MockTransport(handler)
    real_client: Callable[..., httpx.AsyncClient] = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    yield captured
