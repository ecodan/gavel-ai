"""End-to-end run statistics (trustworthy-scores P2): run_stats.json, CLI tables, report."""

import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from typer.testing import CliRunner

from gavel_ai.cli.commands.oneshot import app as oneshot_app
from gavel_ai.cli.commands.oneshot import app_logger
from gavel_ai.core import run_stats as run_stats_module
from gavel_ai.core.run_stats import RunStats

pytestmark = pytest.mark.integration

BASE_MODEL: Dict[str, Any] = {
    "model_provider": "anthropic", "model_family": "claude", "model_version": "claude-test",
    "model_parameters": {"temperature": 0.9, "max_tokens": 64}, "provider_auth": {"api_key": "sk-test"},
}
JUDGE_SCRIPT = Path(__file__).parent.parent / "fixtures" / "scripts" / "judge_success.py"
CI_CELL = re.compile(r"\[\d\.\d\d, \d\.\d\d\] · n \d+")
runner = CliRunner()


def two_variant_eval(eval_builder: Any, n: int = 8, trials: int = 1) -> Any:
    scenarios = [{"id": f"s{i}", "input": {"text": f"t{i}", "gold": "yes"}, "expected_behavior": "e"}
                 for i in range(n)]
    ext = {"name": "ext", "type": "external", "protocol": "script", "system_id": "ext-judge",
           "config": {"command": [sys.executable, str(JUDGE_SCRIPT)]}}
    acc = {"name": "acc", "type": "classifier",
           "config": {"prediction_field": "label", "actual_field": "gold", "report_metric": "accuracy"}}
    return eval_builder(
        models={"m": dict(BASE_MODEL)},
        agents={"a": {"model_id": "m", "prompt": "default:v1"},
                "b": {"model_id": "m", "prompt": "default:v1"}},
        variants=["a", "b"], judges=[ext, acc], scenarios=scenarios,
        execution={"trials": trials},
    )


def invoke(fixture: Any, *args: str) -> Any:
    return runner.invoke(oneshot_app, [*args, "--eval", fixture.name, "--eval-root", str(fixture.root)])


def run_dir_of(fixture: Any) -> Path:
    return sorted((fixture.eval_dir / "runs").iterdir())[-1]


def test_run_writes_stats_and_prints_tables(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    result = invoke(fixture, "run")
    assert result.exit_code == 0, result.output
    run_dir = run_dir_of(fixture)

    stats = RunStats.model_validate_json((run_dir / "run_stats.json").read_text())
    assert [v.variant_id for v in stats.variants] == ["a", "b"]
    assert {(c.candidate_variant, c.judge_id) for c in stats.comparisons} == {
        ("b", "ext-judge"), ("b", "acc")}
    assert len(stats.comparisons) == 2 * (len(stats.variants) - 1)

    assert "Scores" in result.output and "Variant comparison" in result.output
    assert "Only 8 scenarios:" in result.output

    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert 'id="comparison"' in html and CI_CELL.search(html)


def test_report_command_regenerates_same_statistics(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    assert invoke(fixture, "run").exit_code == 0
    run_dir = run_dir_of(fixture)
    (run_dir / "report.html").unlink()

    result = runner.invoke(oneshot_app, ["report", "--run", run_dir.name, "--eval", fixture.name,
                                         "--eval-root", str(fixture.root)])
    assert result.exit_code == 0, result.output
    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert 'id="comparison"' in html and CI_CELL.search(html)


def test_analyze_prints_scores_table_and_low_power_note(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder, n=8)
    assert invoke(fixture, "run").exit_code == 0
    run_id = run_dir_of(fixture).name

    result = runner.invoke(oneshot_app, ["analyze", "--run", run_id, "--eval", fixture.name,
                                         "--eval-root", str(fixture.root)])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Run metrics" in out and "Scores" in out
    for column in ("Variant", "Judge", "n", "Mean", "Pass rate"):
        assert column in out
    assert re.search(r"^Only 8 scenarios:", out, flags=re.M)
    assert out.index("Run metrics") < out.index("Scores")


def test_analyze_does_not_write_run_stats(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    assert invoke(fixture, "run").exit_code == 0
    run_dir = run_dir_of(fixture)
    (run_dir / "run_stats.json").unlink()
    result = runner.invoke(oneshot_app, ["analyze", "--run", run_dir.name, "--eval", fixture.name,
                                         "--eval-root", str(fixture.root)])
    assert result.exit_code == 0 and "Scores" in result.output
    assert not (run_dir / "run_stats.json").exists()


def test_forced_stats_failure_keeps_run_and_report(
    eval_builder: Any, fake_llm: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("forced stats failure")

    monkeypatch.setattr(run_stats_module, "compute_run_stats", boom)
    records: List[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Capture()
    app_logger.addHandler(handler)
    fixture = two_variant_eval(eval_builder)
    try:
        result = invoke(fixture, "run")
    finally:
        app_logger.removeHandler(handler)
    assert result.exit_code == 0, result.output
    run_dir = run_dir_of(fixture)
    assert not (run_dir / "run_stats.json").exists()
    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert not CI_CELL.search(html) and 'id="comparison"' not in html
    assert "Statistics unavailable" in result.output
    errors = [r for r in records if r.levelno == logging.ERROR]
    assert any("Could not compute run statistics" in r.getMessage() for r in errors)
    assert any(r.exc_info and "forced stats failure" in str(r.exc_info[1]) for r in errors)


def test_rejudge_refreshes_run_stats(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    assert invoke(fixture, "run").exit_code == 0
    run_dir = run_dir_of(fixture)
    stats_file = run_dir / "run_stats.json"
    stored: Dict[str, Any] = json.loads(stats_file.read_text())
    stored["warnings"] = ["sentinel"]
    stats_file.write_text(json.dumps(stored))

    result = runner.invoke(oneshot_app, ["judge", "--run", run_dir.name, "--eval", fixture.name,
                                         "--eval-root", str(fixture.root)])
    assert result.exit_code == 0, result.output
    refreshed = RunStats.model_validate_json(stats_file.read_text())
    assert refreshed.warnings == []
    assert len(refreshed.judges) == 4


def test_config_stats_block_changes_confidence_level(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    cfg_path = fixture.eval_dir / "config" / "eval_config.json"
    cfg: Dict[str, Any] = json.loads(cfg_path.read_text())
    cfg["stats"] = {"ci_level": 0.9, "seed": 3, "reference_variant": "b"}
    cfg_path.write_text(json.dumps(cfg))
    assert invoke(fixture, "run").exit_code == 0
    stats = RunStats.model_validate_json((run_dir_of(fixture) / "run_stats.json").read_text())
    assert (stats.stats_config.ci_level, stats.stats_config.seed) == (0.9, 3)
    assert {(c.baseline_variant, c.candidate_variant) for c in stats.comparisons} == {("b", "a")}


def test_unknown_reference_variant_fails_validation(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder)
    cfg_path = fixture.eval_dir / "config" / "eval_config.json"
    cfg: Dict[str, Any] = json.loads(cfg_path.read_text())
    cfg["stats"] = {"reference_variant": "zzz"}
    cfg_path.write_text(json.dumps(cfg))
    result = invoke(fixture, "run")
    assert result.exit_code == 1
    assert "reference_variant" in result.output + (result.stderr if result.stderr_bytes else "")


def test_trials_report_has_other_trials_block(eval_builder: Any, fake_llm: Any) -> None:
    fixture = two_variant_eval(eval_builder, n=4, trials=3)
    assert invoke(fixture, "run").exit_code == 0
    html = (run_dir_of(fixture) / "report.html").read_text(encoding="utf-8")
    assert "<strong>trials:</strong> 3" in html and "2 more trials" in html
    stats = RunStats.model_validate_json((run_dir_of(fixture) / "run_stats.json").read_text())
    assert stats.trials == 3
    ext: List[Any] = [j for j in stats.judges if j.judge_id == "ext-judge"]
    assert all(j.n_records == 12 and j.n_scenarios == 4 for j in ext)
