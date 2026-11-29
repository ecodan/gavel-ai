"""Integration tests for the scoring-foundations partition (trustworthy-scores P1)."""

import logging
from typing import Any, Dict

import pytest

from gavel_ai.core.steps.scenario_processor import ScenarioProcessorStep

LOGGER = logging.getLogger("test")

BASE_MODEL: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-test",
    "model_parameters": {"temperature": 0.9, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-test"},
}


@pytest.mark.integration
async def test_agent_model_parameters_override_model(
    eval_builder: Any, fake_llm: Any
) -> None:
    fixture = eval_builder(
        models={"m": dict(BASE_MODEL)},
        agents={"hot": {"model_id": "m", "prompt": "default:v1"},
                "cold": {"model_id": "m", "prompt": "default:v1",
                         "model_parameters": {"temperature": 0.2}}},
        variants=["hot", "cold"],
    )
    await ScenarioProcessorStep(LOGGER).execute(fixture.run_context())
    params = [d.model_parameters for d in fake_llm.model_defs]
    assert {"temperature": 0.9, "max_tokens": 64} in params
    assert {"temperature": 0.2, "max_tokens": 64} in params
