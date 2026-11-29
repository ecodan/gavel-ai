"""StatsConfig validation and the ValidatorStep reference_variant check."""

import logging
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.validator import ValidatorStep
from gavel_ai.models.config import EvalConfig, StatsConfig

pytestmark = pytest.mark.unit

MODEL: Dict[str, Any] = {
    "model_provider": "anthropic", "model_family": "claude", "model_version": "claude-test",
    "model_parameters": {"temperature": 0.5}, "provider_auth": {"api_key": "k"},
}


def test_defaults() -> None:
    cfg = StatsConfig()
    assert (cfg.ci_level, cfg.bootstrap_samples, cfg.population_bootstrap_samples) == (
        0.95, 2000, 1000,
    )
    assert (cfg.permutation_samples, cfg.seed, cfg.alpha, cfg.min_effect) == (10_000, 0, 0.05, 0.0)
    assert cfg.reference_variant is None and cfg.low_power_scenarios == 20


@pytest.mark.parametrize(
    "bad",
    [
        {"ci_levl": 0.9},
        {"ci_level": 0.5},
        {"ci_level": 1.0},
        {"bootstrap_samples": 99},
        {"population_bootstrap_samples": 100_001},
        {"permutation_samples": 10},
        {"alpha": 0.0},
        {"alpha": 0.5},
        {"min_effect": -0.1},
        {"low_power_scenarios": 1},
    ],
)
def test_invalid_values_rejected(bad: Dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StatsConfig(**bad)


def test_eval_config_defaults_and_parses_stats() -> None:
    base: Dict[str, Any] = {
        "eval_type": "oneshot", "eval_name": "e", "test_subject_type": "local",
        "test_subjects": [{"prompt_name": "p", "judges": []}], "variants": ["a", "b"],
        "scenarios": {"source": "file.local", "name": "s.json"},
    }
    assert EvalConfig(**base).stats == StatsConfig()
    assert EvalConfig(**base, stats={"seed": 7}).stats.seed == 7
    with pytest.raises(ValidationError):
        EvalConfig(**base, stats={"sead": 7})


async def test_validator_rejects_unknown_reference_variant(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"a": dict(MODEL), "b": dict(MODEL)},
        variants=["a", "b"],
        eval_extra={"stats": {"reference_variant": "zzz"}},
    )
    with pytest.raises(ConfigError, match="stats.reference_variant 'zzz'"):
        await ValidatorStep(logging.getLogger("t")).execute(fx.run_context())


async def test_validator_accepts_known_reference_variant(eval_builder: Any) -> None:
    fx = eval_builder(
        models={"a": dict(MODEL), "b": dict(MODEL)},
        variants=["a", "b"],
        eval_extra={"stats": {"reference_variant": "b"}},
    )
    ctx = fx.run_context()
    await ValidatorStep(logging.getLogger("t")).execute(ctx)
    assert ctx.validation_result.is_valid
