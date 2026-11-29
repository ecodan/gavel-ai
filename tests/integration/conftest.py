"""Shared builders for integration tests that need a real on-disk eval directory."""

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext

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
        variants: Optional[List[str]] = None,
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
        from unittest.mock import MagicMock

        self.model_defs.append(model_def)
        agent = MagicMock()
        agent.model_def = model_def
        return agent

    async def call_agent(self, agent: Any, prompt: str, **kwargs: Any) -> Any:
        from unittest.mock import MagicMock

        result = MagicMock()
        result.output = self.output_fn(agent.model_def, prompt)
        result.metadata = {"latency_ms": 10, "tokens": {"prompt": 5, "completion": 2}}
        return result


@pytest.fixture
def fake_llm() -> Any:
    """Patch the LLM boundary (ProviderFactory in prompt_processor) with a FakeLLM."""
    from unittest.mock import patch

    fake = FakeLLM()
    with patch("gavel_ai.processors.prompt_processor.ProviderFactory") as mock_factory:
        mock_factory.return_value = fake
        yield fake
