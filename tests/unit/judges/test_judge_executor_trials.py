"""JudgeExecutor trial awareness: execute(trial=) and 3/4-tuple batches."""

from typing import Iterator

import pytest

from gavel_ai.judges.base import Judge
from gavel_ai.judges.judge_executor import JudgeExecutor
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

pytestmark = pytest.mark.unit

STUB_TYPE = "test.stub_trial_judge"


class StubJudge(Judge):
    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return JudgeResult(score=1.0 if subject_output == "ok" else 0.0)


@pytest.fixture
def executor() -> Iterator[JudgeExecutor]:
    JudgeRegistry.register(STUB_TYPE, StubJudge)
    try:
        yield JudgeExecutor([JudgeConfig(name="stub", type=STUB_TYPE)])
    finally:
        JudgeRegistry._registry.pop(STUB_TYPE, None)


async def test_execute_stamps_trial(executor: JudgeExecutor) -> None:
    scenario = Scenario(id="s1", input="hi")
    default = await executor.execute(scenario, "ok", "v")
    assert default.trial == 0
    third = await executor.execute(scenario, "ok", "v", trial=2)
    assert third.trial == 2


async def test_execute_batch_accepts_both_arities(executor: JudgeExecutor) -> None:
    scenario = Scenario(id="s1", input="hi")
    results = await executor.execute_batch(
        [(scenario, "ok", "a"), (scenario, "bad", "b", 3), (scenario, "ok", "b", 1)]
    )
    assert [(r.variant_id, r.trial) for r in results] == [("a", 0), ("b", 3), ("b", 1)]
    assert [r.judges[0].score for r in results] == [1.0, 0.0, 1.0]
