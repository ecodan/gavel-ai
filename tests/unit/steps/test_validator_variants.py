"""ValidatorStep checks for inline variants (variant-overrides P1)."""

import logging
from typing import Any, Dict, List

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.validator import ValidatorStep

LOGGER: logging.Logger = logging.getLogger("test")
pytestmark = pytest.mark.unit

MODEL: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-test",
    "model_parameters": {"temperature": 0.5},
    "provider_auth": {"api_key": "k"},
}
OTHER: Dict[str, Any] = {**MODEL, "model_version": "claude-other"}
JUDGE: Dict[str, Any] = {"name": "sim", "type": "exact_match"}


async def test_inline_variants_pass(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL), "o": dict(OTHER)},
        agents={"a": {"model_id": "m", "prompt": "default:v1"}},
        variants=[
            "m",
            {"id": "hot", "agent": "a", "set": {"model_parameters.temperature": 0.9}},
            {"id": "o-v1", "model": "o", "set": {"prompt": "default:v1"}},
        ],
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.is_valid


async def test_invalid_overrides_reported_together(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        variants=[
            "m",
            {"id": "hot", "model": "m", "set": {"model_parameters.temprature": 0.9}},
            {"id": "v9", "model": "m", "set": {"prompt": "default:v9"}},
            {"id": "both", "agent": "a", "model": "m"},
        ],
    )
    ctx = fx.run_context()
    with pytest.raises(ConfigError) as info:
        await ValidatorStep(LOGGER).execute(ctx)
    expected: List[str] = [
        'variants[1] "hot": set "model_parameters.temprature": not a supported model parameter '
        '(did you mean "temperature"?)',
        'variants[2] "v9": set "prompt": prompt "default:v9" not found',
        'variants[3] "both": "agent" and "model" are mutually exclusive',
    ]
    assert ctx.validation_result.errors == expected
    assert not ctx.validation_result.is_valid
    for problem in expected:
        assert problem in str(info.value)


async def test_string_variant_errors_keep_naming_the_variant(eval_builder: Any) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, variants=["unknown-variant"])
    with pytest.raises(ConfigError, match='"unknown-variant": not found in _models or agents'):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_duplicate_ids_across_string_and_inline(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL), "o": dict(OTHER)}, variants=["m", {"id": "m", "model": "o"}]
    )
    with pytest.raises(ConfigError, match=r"duplicate variants \['m'\]"):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_identical_variants_rejected(eval_builder: Any) -> None:
    fx = eval_builder(models={"m": dict(MODEL)}, variants=["m", {"id": "copy", "model": "m"}])
    with pytest.raises(ConfigError, match='variants\\[0\\] "m" and variants\\[1\\] "copy" resolve'):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_reference_variant_and_gate_variant_by_inline_id(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        judges=[JUDGE],
        variants=["m", {"id": "hot", "model": "m", "set": {"model_parameters.temperature": 1.0}}],
        eval_extra={
            "stats": {"reference_variant": "hot"},
            "gates": {"rules": [{"judge": "sim", "variant": "hot", "min_mean": 0.5}]},
        },
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.is_valid


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"stats": {"reference_variant": "cold"}}, r"stats.reference_variant 'cold' is not in variants \['m', 'hot'\]"),
        (
            {"gates": {"rules": [{"judge": "sim", "variant": "cold", "min_mean": 0.5}]}},
            r"gates.rules\[0\].variant: 'cold' is not in variants \['m', 'hot'\]",
        ),
    ],
)
async def test_unknown_reference_or_gate_variant(
    eval_builder: Any, extra: Dict[str, Any], message: str
) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        judges=[JUDGE],
        variants=["m", {"id": "hot", "model": "m", "set": {"model_parameters.temperature": 1.0}}],
        eval_extra=extra,
    )
    with pytest.raises(ConfigError, match=message):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_seed_warning_from_inline_override(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        variants=["m", {"id": "seeded", "model": "m", "set": {"model_parameters.seed": 1}}],
        execution={"trials": 3},
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    seed_warnings: List[str] = [w for w in ctx.validation_result.warnings if "seed" in w]
    assert seed_warnings == [
        "Variant 'seeded' sets model_parameters.seed with trials > 1 - trials may return "
        "identical samples, understating run-to-run variance"
    ]


async def test_autotune_rejects_prompt_override(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        variants=[{"id": "v1", "model": "m", "set": {"prompt": "default:v1"}}],
        eval_extra={
            "workflow_type": "autotune",
            "tuning": {"max_rounds": 2, "tuning_agent_model": "m"},
        },
    )
    with pytest.raises(ConfigError, match='set "prompt" is not supported in autotune evals'):
        await ValidatorStep(LOGGER).execute(fx.run_context())


async def test_autotune_allows_parameter_override(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        variants=[{"id": "hot", "model": "m", "set": {"model_parameters.temperature": 1.0}}],
        eval_extra={
            "workflow_type": "autotune",
            "tuning": {"max_rounds": 2, "tuning_agent_model": "m"},
        },
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.is_valid


def _script_subject(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"system_id": "sut", "protocol": "script", "config": config, "judges": []}]


async def test_external_label_variants_need_no_models(eval_builder: Any) -> None:
    fx = eval_builder(
        models={},
        variants=["whisper", {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet"}}],
        test_subjects=_script_subject({"command": ["python", "sut.py"]}),
        eval_extra={"test_subject_type": "external"},
    )
    ctx = fx.run_context()
    await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.is_valid


async def test_external_invalid_override_rejected(eval_builder: Any) -> None:
    fx = eval_builder(
        models={},
        variants=[{"id": "x", "set": {"config.endpoint": "http://x", "config.timeout": -1}}],
        test_subjects=_script_subject({"command": ["python", "sut.py"]}),
        eval_extra={"test_subject_type": "external"},
    )
    ctx = fx.run_context()
    with pytest.raises(ConfigError):
        await ValidatorStep(LOGGER).execute(ctx)
    assert ctx.validation_result.errors == [
        'variants[0] "x": set "config.endpoint": not a script setting (endpoint is an http setting)',
        'variants[0] "x": set "config.timeout": timeout must be a positive number of seconds',
    ]


async def test_local_eval_still_requires_models(eval_builder: Any) -> None:
    fx = eval_builder(models={}, variants=["m"])
    with pytest.raises(ConfigError, match="missing '_models' section"):
        await ValidatorStep(LOGGER).execute(fx.run_context())
