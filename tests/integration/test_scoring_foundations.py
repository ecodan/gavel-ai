"""Integration tests for the scoring-foundations partition (trustworthy-scores P1)."""

import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from typer.testing import CliRunner

import gavel_ai
from gavel_ai.cli.commands.oneshot import app as oneshot_app
from gavel_ai.core.score_table import load_score_table
from gavel_ai.core.steps.judge_runner import JudgeRunnerStep
from gavel_ai.core.steps.scenario_processor import ScenarioProcessorStep
from gavel_ai.core.workflows.oneshot import OneShotWorkflow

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


# ---------------------------------------------------------------------------
# Persistence: external judges, idempotent re-judge, manifest, specs
# ---------------------------------------------------------------------------

JUDGE_SCRIPT = Path(__file__).parent.parent / "fixtures" / "scripts" / "judge_success.py"


def _ext_judge() -> Dict[str, Any]:
    return {"name": "ext", "type": "external", "protocol": "script", "system_id": "ext-judge",
            "config": {"command": [sys.executable, str(JUDGE_SCRIPT)]}}


def _classifier_judge() -> Dict[str, Any]:
    return {"name": "acc", "type": "classifier",
            "config": {"prediction_field": "label", "actual_field": "gold",
                       "report_metric": "accuracy"}}


def _two_variant_eval(eval_builder: Any, trials: int = 3, **extra: Any) -> Any:
    scenarios = [{"id": f"s{i}", "input": {"text": f"t{i}", "gold": "yes"},
                  "expected_behavior": "e"} for i in range(4)]
    return eval_builder(
        models={"m": dict(BASE_MODEL)},
        agents={"a": {"model_id": "m", "prompt": "default:v1"},
                "b": {"model_id": "m", "prompt": "default:v1"}},
        variants=["a", "b"],
        judges=[_ext_judge(), _classifier_judge()],
        scenarios=scenarios,
        execution={"trials": trials},
        **extra,
    )


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.mark.integration
async def test_run_persists_every_judge_kind(eval_builder: Any, fake_llm: Any) -> None:
    fixture = _two_variant_eval(eval_builder)
    run_ctx = await OneShotWorkflow(fixture.eval_context(), LOGGER).execute()
    run_dir = run_ctx.run_dir

    raw = _read_jsonl(run_dir / "results_raw.jsonl")
    judged = _read_jsonl(run_dir / "results_judged.jsonl")
    assert len(raw) == len(judged) == 24
    assert {e["trial"] for e in judged} == {0, 1, 2}
    for entry in judged:
        assert [j["judge_id"] for j in entry["judges"]] == ["ext-judge"]
        assert entry["judges"][0]["score"] == 0.8

    det = json.loads((run_dir / "results_deterministic.json").read_text())
    assert {r["variant_id"] for r in det["results"]} == {"a", "b"}
    specs = json.loads((run_dir / "judge_specs.json").read_text())
    by_id = {j["judge_id"]: j for j in specs["judges"]}
    assert by_id["ext-judge"]["kind"] == "external"
    assert by_id["acc"]["kind"] == "deterministic"

    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["trials"] == 3
    assert manifest["scenario_count"] == 4
    assert manifest["gavel_version"] == gavel_ai.__version__

    table = load_score_table(run_dir)
    assert len(table.rows) == 24 and table.trials == 3
    assert {s.variant_id for s in table.population} == {"a", "b"}


@pytest.mark.integration
def test_rejudge_is_idempotent_and_keeps_milestone(eval_builder: Any, fake_llm: Any) -> None:
    fixture = _two_variant_eval(eval_builder, trials=2)
    run_ctx = asyncio.run(OneShotWorkflow(fixture.eval_context(), LOGGER).execute())
    run_dir = run_ctx.run_dir
    run_id = run_ctx.run_id
    root = str(fixture.root)

    runner = CliRunner()
    result = runner.invoke(
        oneshot_app, ["milestone", "--run", run_id, "--eval", fixture.name,
                      "--comment", "keep", "--eval-root", root]
    )
    assert result.exit_code == 0, result.output
    for _ in range(2):
        result = runner.invoke(
            oneshot_app, ["judge", "--run", run_id, "--eval", fixture.name, "--eval-root", root]
        )
        assert result.exit_code == 0, result.output

    judged = _read_jsonl(run_dir / "results_judged.jsonl")
    assert len(judged) == 16
    assert len({(e["scenario_id"], e["variant_id"], e["trial"]) for e in judged}) == 16
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["is_milestone"] is True and manifest["milestone_comment"] == "keep"
    assert (run_dir / "judge_specs.json").exists()


# ---------------------------------------------------------------------------
# Report built from the run directory
# ---------------------------------------------------------------------------


def _strip_generated(html: str) -> str:
    return re.sub(r"<strong>Generated:</strong>.*?</span>", "", html, flags=re.S)


def _section(html: str, name: str) -> str:
    match = re.search(rf'<section id="{name}">.*?</section>', html, flags=re.S)
    assert match, f"section {name} missing"
    return match.group(0)


def test_report_command_matches_report_written_by_run(eval_builder: Any, fake_llm: Any) -> None:
    fixture = _two_variant_eval(
        eval_builder, trials=1, eval_extra={"error_policy": {"exit_on_error": False}}
    )

    def output(model_def: Any, prompt: str) -> str:
        if "t1" in prompt:
            raise RuntimeError("provider exploded")
        return '{"label": "yes"}'

    fake_llm.output_fn = output
    ctx = asyncio.run(OneShotWorkflow(fixture.eval_context(), LOGGER).execute())
    run_report = (ctx.run_dir / "report.html").read_text()

    result = CliRunner().invoke(
        oneshot_app,
        ["report", "--run", ctx.run_id, "--eval", fixture.name, "--eval-root", str(fixture.root)],
    )
    assert result.exit_code == 0, result.output
    cli_report = (ctx.run_dir / "report.html").read_text()

    assert "Deterministic Metrics" in run_report and "skipped" in run_report.lower()
    assert _section(cli_report, "summary") == _section(run_report, "summary")
    assert _strip_generated(cli_report) == _strip_generated(run_report)
    assert "ext-judge" in run_report  # external judge is listed


def test_deterministic_only_run_still_lists_scenarios(eval_builder: Any, fake_llm: Any) -> None:
    fixture = eval_builder(
        models={"m": dict(BASE_MODEL)},
        judges=[_classifier_judge()],
        scenarios=[{"id": "only-det", "input": {"text": "t", "gold": "yes"}}],
    )
    ctx = asyncio.run(OneShotWorkflow(fixture.eval_context(), LOGGER).execute())
    html = (ctx.run_dir / "report.html").read_text()
    assert "Scenario only-det" in html
