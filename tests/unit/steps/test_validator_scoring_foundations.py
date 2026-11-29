"""ValidatorStep identity / trials checks (trustworthy-scores P1)."""

import logging
from typing import Any, Dict

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.validator import ValidatorStep
from gavel_ai.models.config import EvalConfig, ExecutionConfig, get_trials

LOGGER = logging.getLogger("test")
pytestmark = pytest.mark.unit

MODEL: Dict[str, Any] = {
    "model_provider": "anthropic", "model_family": "claude", "model_version": "claude-test",
    "model_parameters": {"temperature": 0.5}, "provider_auth": {"api_key": "k"},
}


def _judge(name: str, **kw: Any) -> Dict[str, Any]:
    return {"name": name, "type": "deepeval.similarity", **kw}


async def test_duplicate_variants_rejected(eval_builder: Any) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, variants=["m", "m"])
    with pytest.raises(ConfigError, match="duplicate variants"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_duplicate_judge_ids_rejected(eval_builder: Any) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, judges=[_judge("a"), _judge("a")])
    with pytest.raises(ConfigError, match="duplicate judge ids"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_external_judge_id_is_system_id(eval_builder: Any) -> None:
    ext = {"name": "x", "type": "ext", "protocol": "script", "system_id": "a",
           "config": {"command": ["true"]}}
    fx = eval_builder(models={"m": dict(MODEL)}, judges=[_judge("a"), ext])
    with pytest.raises(ConfigError, match=r"duplicate judge ids \['a'\]"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_duplicate_judge_ids_across_test_subjects(eval_builder: Any) -> None:
    subjects = [
        {"prompt_name": "default", "judges": [_judge("a")]},
        {"prompt_name": "default", "judges": [_judge("a")]},
    ]
    fx = eval_builder(models={"m": dict(MODEL)}, test_subjects=subjects)
    with pytest.raises(ConfigError, match="duplicate judge ids"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_seed_with_trials_warns(eval_builder: Any) -> None:
    seeded = {**MODEL, "model_parameters": {"seed": 1}}
    fx = eval_builder(
        models={"m": seeded},
        agents={"a": {"model_id": "m", "prompt": "default:v1"}},
        variants=["a"],
        execution={"trials": 3},
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert any("seed" in w for w in ctx.validation_result.warnings)


async def test_seed_without_trials_no_warning(eval_builder: Any) -> None:
    seeded = {**MODEL, "model_parameters": {"seed": 1}}
    fx = eval_builder(models={"m": seeded})
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert not any("seed" in w for w in ctx.validation_result.warnings)


def test_get_trials_default_and_configured(eval_builder: Any) -> None:
    base = eval_builder(models={"m": dict(MODEL)}).eval_context().eval_config.read()
    assert base.execution is None and get_trials(base) == 1
    base.execution = ExecutionConfig(trials=4)
    assert get_trials(base) == 4


@pytest.mark.parametrize("bad", [0, 101])
def test_trials_bounds(bad: int) -> None:
    with pytest.raises(ValueError):
        ExecutionConfig(trials=bad)
