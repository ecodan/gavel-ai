"""prepare_judge_configs: deep copies, reserved-key injection, preflight hook."""

import copy
from typing import Any, Iterator, List

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.judge_runner import (
    find_varying_placeholders,
    prepare_judge_configs,
)
from gavel_ai.judges.base import Judge
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import JudgeConfig
from gavel_ai.models.runtime import JudgeResult, Scenario

pytestmark = pytest.mark.unit

PLAIN = "test.plain_judge"
PICKY = "test.picky_judge"


class PlainJudge(Judge):
    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return JudgeResult(score=1.0)


class PickyJudge(PlainJudge):
    def preflight(self, scenarios: List[Scenario]) -> None:
        missing = [s.id for s in scenarios if not s.expected_behavior]
        if missing:
            raise ConfigError(f"Judge '{self.config.name}' needs expected values: {missing}")


@pytest.fixture(autouse=True)
def _registered() -> Iterator[None]:
    JudgeRegistry.register(PLAIN, PlainJudge)
    JudgeRegistry.register(PICKY, PickyJudge)
    try:
        yield
    finally:
        JudgeRegistry._registry.pop(PLAIN, None)
        JudgeRegistry._registry.pop(PICKY, None)


def _judge(name: str, type_: str = PLAIN, **kw: Any) -> dict:
    return {"name": name, "type": type_, **kw}


def test_injects_reserved_keys_into_non_geval_judge(eval_builder: Any) -> None:
    fx = eval_builder(
        judges=[_judge("p")],
        eval_extra={"scenarios": {"source": "file.local", "name": "scenarios.json",
                                  "field_mapping": {"expected_output": "metadata.gold"}}},
    )
    prepared = prepare_judge_configs(fx.run_context())
    cfg = prepared.configs[0].config
    assert cfg["_gavel_eval_dir"] == str(fx.eval_dir)
    assert cfg["field_mapping"] == {"expected_output": "metadata.gold"}
    assert prepared.per_record == prepared.configs


def test_cached_eval_config_is_not_mutated(eval_builder: Any) -> None:
    fx = eval_builder(
        judges=[_judge("p", criteria="Answer {{text}}", config={"model": "claude-test"})],
    )
    ctx = fx.run_context()
    original = ctx.eval_context.eval_config.read()
    before = copy.deepcopy(original.model_dump())
    prepare_judge_configs(ctx)
    assert ctx.eval_context.eval_config.read().model_dump() == before
    # a second preparation is identical (no state accumulates in shared objects)
    first = prepare_judge_configs(ctx).configs[0].model_dump()
    second = prepare_judge_configs(ctx).configs[0].model_dump()
    assert first == second


def test_resolved_snapshot_precedes_templating(eval_builder: Any) -> None:
    fx = eval_builder(judges=[_judge("p", criteria="Answer {{text}}")])
    prepared = prepare_judge_configs(fx.run_context())
    assert prepared.configs[0].criteria == "Answer item 1"
    assert prepared.resolved[0].criteria == "Answer {{text}}"


def test_preflight_hook_runs_and_reports(eval_builder: Any) -> None:
    scenarios = [{"id": "ok", "input": "x", "expected_behavior": "y"},
                 {"id": "bad", "input": "x"}]
    fx = eval_builder(judges=[_judge("picky", PICKY)], scenarios=scenarios)
    with pytest.raises(ConfigError, match=r"\['bad'\]"):
        prepare_judge_configs(fx.run_context())
    # opt-out used by the validator, which runs preflight itself
    assert prepare_judge_configs(fx.run_context(), run_preflight=False).configs


def test_partition_external_and_deterministic(eval_builder: Any) -> None:
    ext = {"name": "ext", "type": "any", "protocol": "script", "config": {"command": ["true"]}}
    det = _judge("cls", "classifier", config={"prediction_field": "label", "actual_field": "gold"})
    fx = eval_builder(judges=[_judge("p"), ext, det])
    prepared = prepare_judge_configs(fx.run_context())
    assert [j.name for j in prepared.per_record] == ["p"]
    assert [j.name for j in prepared.external] == ["ext"]
    assert [j.name for j in prepared.deterministic] == ["cls"]
    # external configs are sent to a remote system: no local path injected
    assert "_gavel_eval_dir" not in (prepared.external[0].config or {})


def test_find_varying_placeholders() -> None:
    scenarios = [
        Scenario(id="a", input={"lang": "en", "q": "1"}),
        Scenario(id="b", input={"lang": "en", "q": "2"}),
    ]
    cfg = JudgeConfig(name="j", type=PLAIN, criteria="Reply in {{lang}}",
                      evaluation_steps=["Check {{q}}"])
    assert find_varying_placeholders(cfg, scenarios) == {"q": ["evaluation_steps[0]"]}
    constant = JudgeConfig(name="j", type=PLAIN, criteria="Reply in {{lang}}")
    assert find_varying_placeholders(constant, scenarios) == {}
