"""Integration tests for the scoring-foundations partition (trustworthy-scores P1)."""

import logging
from typing import Any, Dict

import pytest

from gavel_ai.core.steps.judge_runner import JudgeRunnerStep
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


@pytest.mark.integration
async def test_trials_and_variant_identity(eval_builder: Any, fake_llm: Any) -> None:
    """4 scenarios x 2 same-model agent variants x 3 trials -> 24 records, distinct variant ids."""
    fixture = eval_builder(
        models={"m": dict(BASE_MODEL)},
        agents={"a": {"model_id": "m", "prompt": "default:v1"},
                "b": {"model_id": "m", "prompt": "default:v1"}},
        variants=["a", "b"],
        execution={"trials": 3},
    )
    ctx = fixture.run_context()
    await ScenarioProcessorStep(LOGGER).execute(ctx)
    records = ctx.processor_results
    assert records is not None and len(records) == 24
    assert {r.trial for r in records} == {0, 1, 2}
    assert {r.variant_id for r in records} == {"a", "b"}
    assert {r.model_version for r in records} == {"claude-test"}
    keys = {(r.scenario_id, r.variant_id, r.trial) for r in records}
    assert len(keys) == 24
    on_disk = ctx.results_raw.read()
    assert len(on_disk) == 24


@pytest.mark.integration
async def test_no_execution_block_means_one_trial(eval_builder: Any, fake_llm: Any) -> None:
    fixture = eval_builder(models={"m": dict(BASE_MODEL)})
    ctx = fixture.run_context()
    await ScenarioProcessorStep(LOGGER).execute(ctx)
    assert ctx.processor_results is not None
    assert {r.trial for r in ctx.processor_results} == {0}
    assert len(ctx.processor_results) == 4


@pytest.mark.integration
async def test_deterministic_metrics_are_per_variant(eval_builder: Any, fake_llm: Any) -> None:
    """Variant a always right, variant b always wrong -> 1.0 / 0.0 with variant_id set."""
    scenarios = [{"id": f"s{i}", "input": {"text": "t", "gold": "yes"}} for i in range(4)]
    judge = {"name": "acc", "type": "classifier",
             "config": {"prediction_field": "label", "actual_field": "gold",
                        "report_metric": "accuracy"}}
    fixture = eval_builder(
        models={"m": dict(BASE_MODEL)},
        agents={"a": {"model_id": "m", "prompt": "default:v1"},
                "b": {"model_id": "m", "prompt": "default:v1"}},
        variants=["a", "b"],
        judges=[judge],
        scenarios=scenarios,
        execution={"trials": 2},
    )
    # same model for both variants: answer by prompt order via the agent mock identity
    answers = iter(["yes"] * 8 + ["no"] * 8)
    fake_llm.output_fn = lambda model_def, prompt: '{"label": "%s"}' % next(answers)
    ctx = fixture.run_context()
    await ScenarioProcessorStep(LOGGER).execute(ctx)
    ctx.test_subject = "default"
    await JudgeRunnerStep(LOGGER).execute(ctx)
    det = ctx.deterministic_metrics
    assert det["a"]["acc"].population_score == 1.0 and det["a"]["acc"].variant_id == "a"
    assert det["b"]["acc"].population_score == 0.0 and det["b"]["acc"].variant_id == "b"
    assert {s.trial for s in det["a"]["acc"].samples} == {0, 1}
    assert len(det["a"]["acc"].samples) == 8
