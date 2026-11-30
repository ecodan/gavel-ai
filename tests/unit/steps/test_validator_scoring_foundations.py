"""ValidatorStep identity / trials checks (trustworthy-scores P1)."""

import logging
from typing import Any, Dict, Iterator, List

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.validator import ValidatorStep
from gavel_ai.judges.base import Judge
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import ExecutionConfig, JudgeConfig, get_trials
from gavel_ai.models.runtime import JudgeResult, Scenario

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


# ---------------------------------------------------------------------------
# Judge construction / preflight / placeholder guard (task 8)
# ---------------------------------------------------------------------------

BOOM = "test.boom_ctor"
NEEDY = "test.needy"


class BoomJudge(Judge):
    def __init__(self, config: JudgeConfig) -> None:
        raise RuntimeError("bad constructor config")

    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return JudgeResult(score=1.0)


class NeedyJudge(Judge):
    constructed: int = 0

    def preflight(self, scenarios: List[Scenario]) -> None:
        missing = [s.id for s in scenarios if not s.expected_behavior]
        if missing:
            raise ConfigError(f"needs expected for {missing}")

    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        raise AssertionError("no model/judge call may happen during validation")


@pytest.fixture
def registered() -> Iterator[None]:
    JudgeRegistry.register(BOOM, BoomJudge)
    JudgeRegistry.register(NEEDY, NeedyJudge)
    try:
        yield
    finally:
        JudgeRegistry._registry.pop(BOOM, None)
        JudgeRegistry._registry.pop(NEEDY, None)


async def test_unregistered_type_fails(eval_builder: Any) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, judges=[_judge("a", type="nope.nothing")])
    with pytest.raises(ConfigError, match=r"test_subjects\[0\]\.judges\[0\].*nope\.nothing"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_constructor_error_becomes_config_error(eval_builder: Any, registered: None) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, judges=[_judge("a", type=BOOM)])
    with pytest.raises(ConfigError, match=r"judges\[0\].*bad constructor config"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_preflight_error_becomes_config_error(eval_builder: Any, registered: None) -> None:
    scenarios = [{"id": "ok", "input": "x", "expected_behavior": "y"}, {"id": "gap", "input": "x"}]
    fx = eval_builder(
        models={"m": dict(MODEL)}, judges=[_judge("a", type="classifier"), _judge("n", type=NEEDY)],
        scenarios=scenarios
    )
    with pytest.raises(ConfigError, match=r"judges\[1\].*\['gap'\]"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_varying_placeholder_is_rejected(eval_builder: Any, registered: None) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        judges=[_judge("a", type=NEEDY, criteria="Reply about {{text}}")],
    )
    with pytest.raises(ConfigError, match=r"differ across scenarios.*field_mapping"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_constant_placeholder_is_accepted(eval_builder: Any, registered: None) -> None:
    scenarios = [{"id": f"s{i}", "input": {"lang": "en", "n": i}, "expected_behavior": "e"}
                 for i in range(3)]
    fx = eval_builder(
        models={"m": dict(MODEL)},
        judges=[_judge("a", type=NEEDY, criteria="Reply in {{lang}}")],
        scenarios=scenarios,
    )
    ctx = fx.run_context()
    (fx.eval_dir / "config" / "prompts" / "default.toml").write_text('v1 = "Answer: {{lang}}"')
    await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.is_valid
