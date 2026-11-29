"""End-to-end acceptance for trustworthy-scores: run -> milestone -> degraded run -> gates -> compare.

Everything runs through the real CLI (CliRunner) and the real pipeline with the LLM boundary
mocked: a scorer judge (exact_match), a deterministic classifier metric, an external script
judge, trials, a path baseline (the CI case) and ``oneshot compare --json``.
"""

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from typer.testing import CliRunner

from gavel_ai.cli.commands.oneshot import app as oneshot_app
from gavel_ai.core import run_stats as run_stats_module
from gavel_ai.core.compare import CompareResult
from gavel_ai.core.gates import GateReport
from gavel_ai.core.run_stats import RunStats
from gavel_ai.judges import judge_executor

pytestmark = pytest.mark.integration

BASE_MODEL: Dict[str, Any] = {
    "model_provider": "anthropic", "model_family": "claude", "model_version": "claude-test",
    "model_parameters": {"temperature": 0.9, "max_tokens": 64}, "provider_auth": {"api_key": "sk-test"},
}
JUDGE_SCRIPT = Path(__file__).parent.parent / "fixtures" / "scripts" / "judge_success.py"
GOOD: str = '{"label": "yes"}'
BAD: str = '{"label": "no"}'
N: int = 30
ENV: Dict[str, str] = {"COLUMNS": "220"}
runner = CliRunner()


@pytest.fixture(autouse=True)
def _quiet_module_loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Module loggers that propagate to pytest's live-log handler close CliRunner's stdout.

    ``JudgeExecutor`` logs one INFO line per scored scenario through such a logger, so keep
    its records out of the root logger for these CLI-driven tests.
    """
    monkeypatch.setattr(judge_executor.logger, "propagate", False)


def build_eval(eval_builder: Any, *, trials: int = 1, gates: Optional[Dict[str, Any]] = None,
               n: int = N, tolerant: bool = False) -> Any:
    scenarios = [{"id": f"s{i}", "input": {"text": f"t{i}", "gold": "yes"}, "expected": GOOD}
                 for i in range(n)]
    judges = [
        {"name": "exact", "type": "exact_match", "config": {}},
        {"name": "acc", "type": "classifier",
         "config": {"prediction_field": "label", "actual_field": "gold", "report_metric": "accuracy"}},
        {"name": "ext", "type": "external", "protocol": "script", "system_id": "ext-judge",
         "config": {"command": [sys.executable, str(JUDGE_SCRIPT)]}},
    ]
    extra: Dict[str, Any] = {"stats": {"bootstrap_samples": 300, "permutation_samples": 1000,
                                       "population_bootstrap_samples": 200}}
    if gates is not None:
        extra["gates"] = gates
    if tolerant:
        extra["error_policy"] = {"exit_on_error": False}
    return eval_builder(models={"m": dict(BASE_MODEL)}, agents={"a": {"model_id": "m", "prompt": "default:v1"}},
                        variants=["a"], judges=judges, scenarios=scenarios,
                        execution={"trials": trials}, eval_extra=extra)


def degrade(fake_llm: Any, every: int = 3) -> None:
    """Make the mocked model answer wrongly for every ``every``-th scenario."""
    def output(model_def: Any, prompt: str) -> str:
        index = int(prompt.split("Answer: t")[1].split()[0])
        return BAD if index % every == 0 else GOOD
    fake_llm.output_fn = output


def run_eval(fixture: Any, *args: str) -> Any:
    result = runner.invoke(oneshot_app, ["run", "--eval", fixture.name, "--eval-root", str(fixture.root), *args], env=ENV)
    time.sleep(1.1)  # run ids have one-second resolution
    return result


def compare(fixture: Any, *args: str) -> Any:
    return runner.invoke(oneshot_app, ["compare", "--eval", fixture.name, "--eval-root", str(fixture.root), *args], env=ENV)


def latest_run(fixture: Any) -> Path:
    return sorted((fixture.eval_dir / "runs").iterdir())[-1]


def set_gates(fixture: Any, gates: Dict[str, Any]) -> None:
    path = fixture.eval_dir / "config" / "eval_config.json"
    config: Dict[str, Any] = json.loads(path.read_text())
    config["gates"] = gates
    path.write_text(json.dumps(config))


REGRESSION_GATES: Dict[str, Any] = {
    "baseline": "milestone",
    "rules": [{"judge": "exact", "max_regression": 0.02},
              {"judge": "exact", "min_mean": 0.5}],
}


def mark_milestone(fixture: Any, run_id: str) -> None:
    result = runner.invoke(oneshot_app, ["milestone", "--run", run_id, "--eval", fixture.name,
                                         "--eval-root", str(fixture.root), "--comment", "prod"])
    assert result.exit_code == 0, result.output


def test_run_milestone_degraded_run_gates_and_compare(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, gates=REGRESSION_GATES)

    # Run A: no milestone yet, so the regression rule is skipped and the run passes.
    first = run_eval(fixture)
    assert first.exit_code == 0, first.output
    run_a = latest_run(fixture)
    assert "No baseline milestone yet: regression gates skipped" in first.output
    assert f"gavel oneshot milestone --run {run_a.name}" in first.output
    report_a = GateReport.model_validate_json((run_a / "gates.json").read_text())
    assert [r.status for r in report_a.results] == ["skip", "pass"]
    assert not list(run_a.glob("compare_*"))
    mark_milestone(fixture, run_a.name)

    # Run B: degraded outputs, regression gate fails, exit code 3.
    degrade(fake_llm)
    second = run_eval(fixture)
    assert second.exit_code == 3, second.output
    run_b = latest_run(fixture)
    assert run_b != run_a
    assert "FAIL" in second.output and "of 2 gates failed" in second.output
    assert f'Baseline: run {run_a.name} (milestone: "prod")' in second.output
    assert "(unadjusted)" in second.output
    for artifact in ("report.html", "run_stats.json", "gates.json", f"compare_{run_a.name}.md",
                     f"compare_{run_a.name}.json"):
        assert (run_b / artifact).exists(), artifact
    report_b = GateReport.model_validate_json((run_b / "gates.json").read_text())
    assert report_b.baseline_run == run_a.name
    regression = next(r for r in report_b.results if r.rule.startswith("max_regression"))
    assert regression.status == "fail" and regression.judge_id == "exact"
    assert "| Variant | Judge |" in (run_b / f"compare_{run_a.name}.md").read_text()
    stats = RunStats.model_validate_json((run_b / "run_stats.json").read_text())
    assert {j.judge_id for j in stats.judges} == {"exact", "acc", "ext-judge"}

    # Compare via the CLI, as JSON: stdout is only the document; gates.json stays untouched.
    gates_before = (run_b / "gates.json").read_bytes()
    as_json = compare(fixture, "--baseline", "milestone", "--json")
    assert as_json.exit_code == 3
    document = CompareResult.model_validate(json.loads(as_json.stdout))
    assert document.baseline_run == run_a.name and document.candidate_run == run_b.name
    assert document.shared_scenarios == N and document.gates is not None
    by_judge = {c.judge_id: c for c in document.comparisons}
    assert by_judge["exact"].verdict == "regressed"
    assert by_judge["acc"].verdict == "regressed"           # the deterministic classifier metric
    assert by_judge["ext-judge"].verdict == "no_significant_change"
    assert (run_b / "gates.json").read_bytes() == gates_before

    # Human output without gates exits 0 unless --fail-on-regression.
    table = compare(fixture, "--baseline", "milestone", "--no-gates")
    assert table.exit_code == 0, table.output
    assert "▼ regressed" in table.output and "Top regressions: a / exact" in table.output
    assert "Wrote:" in table.output and "compare_" in table.output
    assert compare(fixture, "--baseline", "milestone", "--no-gates", "--fail-on-regression").exit_code == 3

    # --no-gates on run: no gates.json and exit 0.
    skipped = run_eval(fixture, "--no-gates")
    assert skipped.exit_code == 0, skipped.output
    assert not (latest_run(fixture) / "gates.json").exists()


def test_path_baseline_in_ci_without_runs_directory(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder)
    assert run_eval(fixture).exit_code == 0
    run_a = latest_run(fixture)
    mark_milestone(fixture, run_a.name)

    # compare by id and by path of a copied run directory produce the same rows
    degrade(fake_llm)
    assert run_eval(fixture).exit_code == 0
    prod = fixture.eval_dir / "baselines" / "prod"
    prod.parent.mkdir()
    shutil.copytree(run_a, prod)
    by_id = compare(fixture, "--baseline", run_a.name, "--json", "--no-gates")
    by_path = compare(fixture, "--baseline", "baselines/prod", "--json", "--no-gates")
    assert by_id.exit_code == by_path.exit_code == 0
    rows = lambda r: [(c["judge_id"], c["delta"], c["verdict"]) for c in json.loads(r.stdout)["comparisons"]]  # noqa: E731
    assert rows(by_id) == rows(by_path) and rows(by_id)

    # CI case: the original run is gone, gates.baseline is a path, and a degraded run still fails.
    shutil.rmtree(run_a)
    set_gates(fixture, {"baseline": "baselines/prod", "rules": [{"judge": "exact", "max_regression": 0.02}]})
    result = run_eval(fixture)
    assert result.exit_code == 3, result.output
    report = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert [r.status for r in report.results] == ["fail"]
    assert report.baseline_run == run_a.name


def test_trials_flow_through_to_stats_and_compare(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, trials=3, n=10)
    assert run_eval(fixture).exit_code == 0
    run_a = latest_run(fixture)
    degrade(fake_llm)
    result = run_eval(fixture)
    assert result.exit_code == 0 and "Flaky" in result.output
    stats = RunStats.model_validate_json((latest_run(fixture) / "run_stats.json").read_text())
    assert stats.trials == 3
    exact = next(j for j in stats.judges if j.judge_id == "exact")
    assert exact.n_records == 30 and exact.n_scenarios == 10

    out = compare(fixture, "--baseline", run_a.name, "--json")
    document = json.loads(out.stdout)
    assert out.exit_code == 0 and (document["trials_baseline"], document["trials_candidate"]) == (3, 3)
    assert not any("Trial counts differ" in w for w in document["warnings"])
    assert next(c for c in document["comparisons"] if c["judge_id"] == "exact")["n_paired"] == 10


def test_fail_under_and_usage_errors(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=10)
    failing = run_eval(fixture, "--fail-under", "exact=1.5")
    assert failing.exit_code == 3 and "min_mean 1.50" in failing.output
    assert (latest_run(fixture) / "gates.json").exists()
    assert run_eval(fixture, "--fail-under", "exact=0.5").exit_code == 0
    malformed = run_eval(fixture, "--fail-under", "exact")
    assert malformed.exit_code == 2


def test_error_rate_gate_fails_on_sut_errors(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=10, gates={"max_error_rate": 0.05}, tolerant=True)

    def output(model_def: Any, prompt: str) -> str:
        if "Answer: t3" in prompt:
            raise RuntimeError("provider exploded")
        return GOOD

    fake_llm.output_fn = output
    result = run_eval(fixture)
    report = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert result.exit_code == 3, result.output
    (row,) = report.results
    assert (row.status, row.judge_id, row.variant_id) == ("fail", None, "a")
    assert "1 of 10" in (row.observed or "")


def test_missing_baseline_policy(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=10, gates={
        "on_missing_baseline": "fail", "rules": [{"judge": "exact", "max_regression": 0.02}]})
    result = run_eval(fixture)
    assert result.exit_code == 3, result.output
    report = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert [(r.status, r.reason) for r in report.results] == [("fail", "no baseline")]


def test_compare_without_baseline_is_an_error_panel(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=6)
    assert run_eval(fixture).exit_code == 0
    result = compare(fixture, "--baseline", "milestone")
    assert result.exit_code == 1
    assert "No baseline run" in result.output and "gavel oneshot milestone --run" in result.output
    unknown = compare(fixture, "--baseline", "run-nope")
    assert unknown.exit_code == 1 and "run-nope" in unknown.output


def test_forced_stats_failure_fails_every_gate_closed(
    eval_builder: Any, fake_llm: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("forced stats failure")

    monkeypatch.setattr(run_stats_module, "compute_run_stats", boom)
    fixture = build_eval(eval_builder, n=6, gates={"rules": [{"judge": "exact", "min_mean": 0.1}]})
    result = run_eval(fixture)
    assert result.exit_code == 3, result.output
    assert "no statistics available" in result.output
    run_dir = latest_run(fixture)
    assert (run_dir / "report.html").exists() and not (run_dir / "run_stats.json").exists()


@pytest.mark.parametrize("rule", [
    {"judge": "ghost", "min_mean": 0.5},
    {"judge": "exact", "variant": "zzz", "min_mean": 0.5},
    {"judge": "exact", "min_mean": 0.5, "max_mean": 0.9},
    {"judge": "*", "min_mean": 0.5},
    {"judge": "exact", "min_pass_rate": 0.5, "max_regression": 0.1},
])
def test_invalid_gate_config_exits_1_before_any_model_call(
    eval_builder: Any, fake_llm: Any, rule: Dict[str, Any]
) -> None:
    fixture = build_eval(eval_builder, n=4, gates={"rules": [rule]})
    result = run_eval(fixture)
    assert result.exit_code == 1
    assert fake_llm.model_defs == []


def test_unknown_gates_key_fails_validation(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=4, gates={"rules": [], "max_eror_rate": 0.1})
    result = run_eval(fixture)
    assert result.exit_code == 1 and fake_llm.model_defs == []


def test_min_pass_rate_on_judge_without_threshold_fails_validation(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=4, gates={"rules": [{"judge": "acc", "min_pass_rate": 0.5}]})
    result = run_eval(fixture)
    assert result.exit_code == 1 and fake_llm.model_defs == []


def test_gate_step_artifacts_listed_in_failure_footer(eval_builder: Any, fake_llm: Any) -> None:
    fixture = build_eval(eval_builder, n=6, gates={"rules": [{"judge": "exact", "min_mean": 1.5}]})
    result = run_eval(fixture)
    run_dir = latest_run(fixture)
    assert result.exit_code == 3
    assert str(run_dir / "gates.json") in result.output.replace("\n", "")
    assert "✗ 1 of 1 gates failed." in result.output
