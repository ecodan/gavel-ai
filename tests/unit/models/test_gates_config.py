"""GateRule / GatesConfig validation and the ValidatorStep gate checks."""

import logging
from typing import Any, Dict, List

import pytest
from pydantic import ValidationError

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.validator import ValidatorStep
from gavel_ai.models.config import EvalConfig, GateRule, GatesConfig

pytestmark = pytest.mark.unit

MODEL: Dict[str, Any] = {
    "model_provider": "anthropic", "model_family": "claude", "model_version": "claude-test",
    "model_parameters": {}, "provider_auth": {"api_key": "sk-test"},
}
SCENARIOS: List[Dict[str, Any]] = [{"id": f"s{i}", "input": "x", "expected": "y"} for i in range(3)]
JUDGES: List[Dict[str, Any]] = [
    {"name": "em", "type": "exact_match", "config": {}},
    {"name": "sim", "type": "text_similarity", "config": {}},
]


def make_validator() -> ValidatorStep:
    return ValidatorStep(logging.getLogger("t"))


class TestGateRule:
    def test_single_condition_is_valid(self) -> None:
        assert GateRule(judge="j", min_mean=0.8).require_significance is True

    @pytest.mark.parametrize("kwargs", [
        {}, {"min_mean": 0.5, "max_mean": 0.9}, {"min_pass_rate": 0.5, "max_regression": 0.1},
    ])
    def test_zero_or_many_conditions_rejected(self, kwargs: Dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="set exactly one of"):
            GateRule(judge="j", **kwargs)

    def test_wildcard_only_with_max_regression(self) -> None:
        assert GateRule(judge="*", max_regression=0.02).judge == "*"
        with pytest.raises(ValidationError, match="only allowed with max_regression"):
            GateRule(judge="*", min_mean=0.5)

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            GateRule(judge="x", min_mena=0.8)  # type: ignore[call-arg]

    def test_bounds(self) -> None:
        with pytest.raises(ValidationError):
            GateRule(judge="j", min_pass_rate=1.5)
        with pytest.raises(ValidationError):
            GateRule(judge="j", max_regression=-0.1)


class TestGatesConfig:
    def test_defaults(self) -> None:
        cfg = GatesConfig()
        assert (cfg.baseline, cfg.on_missing_baseline, cfg.max_error_rate, cfg.rules) == (
            "milestone", "skip", None, [])

    def test_unknown_key_and_bad_policy_rejected(self) -> None:
        with pytest.raises(ValidationError):
            GatesConfig(baselin="x")  # type: ignore[call-arg]
        with pytest.raises(ValidationError):
            GatesConfig(on_missing_baseline="ignore")  # type: ignore[arg-type]

    def test_eval_config_default_none_and_parses(self) -> None:
        base: Dict[str, Any] = {
            "eval_type": "oneshot", "eval_name": "e", "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "p", "judges": []}], "variants": ["a"],
            "scenarios": {"source": "file.local", "name": "s.json"},
        }
        assert EvalConfig(**base).gates is None
        cfg = EvalConfig(**base, gates={"rules": [{"judge": "j", "min_mean": 0.8}]})
        assert cfg.gates is not None and cfg.gates.rules[0].min_mean == 0.8


async def run_validation(eval_builder: Any, gates: Dict[str, Any], **extra: Any) -> Any:
    fx = eval_builder(models={"a": dict(MODEL)}, variants=["a"], judges=JUDGES, scenarios=SCENARIOS,
                      eval_extra={"gates": gates, **extra})
    ctx = fx.run_context()
    await make_validator().execute(ctx)
    return ctx


async def test_valid_gates_pass_validation(eval_builder: Any) -> None:
    ctx = await run_validation(eval_builder, {"rules": [
        {"judge": "em", "min_pass_rate": 0.5}, {"judge": "*", "max_regression": 0.02},
        {"judge": "sim", "variant": "a", "min_mean": 0.3}], "max_error_rate": 0.1})
    assert ctx.validation_result.is_valid


@pytest.mark.parametrize("rule, message", [
    ({"judge": "ghost", "min_mean": 0.5}, r"gates\.rules\[0\]\.judge: unknown judge 'ghost'"),
    ({"judge": "em", "variant": "zzz", "min_mean": 0.5}, r"gates\.rules\[0\]\.variant: 'zzz'"),
    ({"judge": "sim", "min_pass_rate": 0.5}, r"gates\.rules\[0\]\.min_pass_rate: judge 'sim' has no effective"),
])
async def test_invalid_gate_rules_fail_validation(eval_builder: Any, rule: Dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        await run_validation(eval_builder, {"rules": [rule]})


@pytest.mark.parametrize("rule, message", [
    ({"judge": "em", "min_mean": 0.5, "max_mean": 0.9}, "set exactly one of"),
    ({"judge": "*", "min_mean": 0.5}, "only allowed with max_regression"),
    ({"judge": "em"}, "got none"),
])
async def test_structurally_invalid_rules_fail_before_validation(
    eval_builder: Any, rule: Dict[str, Any], message: str
) -> None:
    fx = eval_builder(models={"a": dict(MODEL)}, variants=["a"], judges=JUDGES, scenarios=SCENARIOS,
                      eval_extra={"gates": {"rules": [rule]}})
    with pytest.raises(ValidationError, match=message):
        await make_validator().execute(fx.run_context())


async def test_unknown_top_level_key_warns_with_suggestion(
    eval_builder: Any, caplog: pytest.LogCaptureFixture
) -> None:
    fx = eval_builder(models={"a": dict(MODEL)}, variants=["a"], judges=JUDGES, scenarios=SCENARIOS,
                      eval_extra={"gate": {"rules": []}, "zzzzzz": 1})
    ctx = fx.run_context()
    with caplog.at_level(logging.WARNING, logger="t"):
        await make_validator().execute(ctx)
    messages = [r.getMessage() for r in caplog.records]
    assert any("Did you mean 'gates'" in m and "'gate'" in m for m in messages)
    assert any("unknown key 'zzzzzz' is ignored." in m and "Did you mean" not in m for m in messages)
    assert ctx.validation_result.is_valid
    assert any("Did you mean 'gates'" in w for w in ctx.validation_result.warnings)


async def test_unreadable_config_skips_key_check(eval_builder: Any) -> None:
    fx = eval_builder(models={"a": dict(MODEL)}, variants=["a"], judges=JUDGES, scenarios=SCENARIOS)
    ctx = fx.run_context()
    warnings: List[str] = []
    (fx.eval_dir / "config" / "eval_config.json").write_text("[1, 2]")
    make_validator()._warn_unknown_top_level_keys(ctx, warnings)
    (fx.eval_dir / "config" / "eval_config.json").write_text("{broken")
    make_validator()._warn_unknown_top_level_keys(ctx, warnings)
    assert warnings == []
