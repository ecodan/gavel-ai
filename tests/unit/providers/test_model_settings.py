"""Tests for model_parameters -> pydantic-ai ModelSettings mapping (ADR-9)."""

import logging
from typing import Any, Dict

import pytest

from gavel_ai.models.agents import ModelDefinition
from gavel_ai.providers import factory as factory_module
from gavel_ai.providers.factory import ProviderFactory, to_model_settings


def _model_def(params: Dict[str, Any]) -> ModelDefinition:
    return ModelDefinition(
        model_provider="anthropic",
        model_family="claude",
        model_version="claude-test",
        model_parameters=params,
        provider_auth={"api_key": "sk-test"},
    )


@pytest.fixture(autouse=True)
def _reset_warned() -> None:
    factory_module._WARNED_UNSUPPORTED.clear()


@pytest.mark.unit
def test_settings_applied_to_agent() -> None:
    agent = ProviderFactory().create_agent(_model_def({"temperature": 0.0, "max_tokens": 64}))
    assert agent.model_settings == {"temperature": 0.0, "max_tokens": 64}


@pytest.mark.unit
def test_unknown_key_warned_once_and_dropped(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="gavel_ai.providers.factory"):
        first = to_model_settings({"foo": 1, "temperature": 0.1}, "m1")
        second = to_model_settings({"foo": 2}, "m1")
        other_model = to_model_settings({"foo": 3}, "m2")
    assert first == {"temperature": 0.1}
    assert second == {} and other_model == {}
    warnings = [r for r in caplog.records if "'foo'" in r.getMessage()]
    assert len(warnings) == 2  # once for m1, once for m2


@pytest.mark.unit
def test_none_parameters_give_empty_settings() -> None:
    assert to_model_settings(None) == {}


@pytest.mark.unit
def test_all_supported_keys_pass_through() -> None:
    params = {k: 1 for k in factory_module.SUPPORTED_MODEL_SETTINGS}
    assert to_model_settings(params) == params
