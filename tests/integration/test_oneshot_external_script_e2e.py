"""End-to-end integration test: `oneshot create --type external` then `oneshot run`
against the generated script-transport scaffold as a real subprocess.

Verifies the closed-box CLI path (config-driven external target inside `oneshot`,
not a separate command group) actually works out of the box with no manual editing.
"""
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

pytestmark = pytest.mark.integration

from gavel_ai.cli.commands.oneshot import app
from gavel_ai.judges.base import Judge
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import JudgeConfig
from gavel_ai.models.runtime import JudgeResult

runner = CliRunner()


class DummyPassJudge(Judge):
    def __init__(self, config: JudgeConfig):
        self.config = config

    async def evaluate(self, scenario, subject_output, **kwargs) -> JudgeResult:
        return JudgeResult(judge_id="dummy_pass", metric_name="pass", score=1.0, reasoning="ok")


@pytest.fixture
def dummy_judge():
    saved_registry: dict = dict(JudgeRegistry._registry)
    JudgeRegistry.register("dummy_pass", DummyPassJudge)
    yield
    JudgeRegistry._registry.clear()
    JudgeRegistry._registry.update(saved_registry)


def test_external_script_scaffold_runs_end_to_end(monkeypatch, tmp_path, dummy_judge, capsys):
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr("gavel_ai.cli.commands.oneshot.resolve_eval_root", lambda _: eval_root)

    with capsys.disabled():
        result = runner.invoke(app, ["create", "--eval", "ext_script_eval", "--type", "external"])
        assert result.exit_code == 0, result.stdout

        eval_dir = eval_root / "ext_script_eval"
        assert (eval_dir / "scripts" / "sut_script_scaffold.py").exists()
        assert (eval_dir / "scripts" / "sut_http_scaffold.py").exists()

        # Swap the deepeval judge for a dummy that needs no LLM call.
        config_path = eval_dir / "config" / "eval_config.json"
        config = json.loads(config_path.read_text())
        assert config["test_subjects"][0]["system_id"] == "sut-script"
        config["test_subjects"][0]["judges"] = [{"name": "dummy_pass", "type": "dummy_pass"}]
        config_path.write_text(json.dumps(config))

        result = runner.invoke(app, ["run", "--eval", "ext_script_eval"])
        if result.exit_code != 0:
            print(result.stdout)
            print(result.exception)
        assert result.exit_code == 0
        assert "Evaluation complete" in result.stdout

        run_id_line = [line for line in result.stdout.split("\n") if "Run ID:" in line]
        assert run_id_line, "Run ID not found in output"
        run_id = run_id_line[0].split("Run ID:")[-1].strip()

        run_dir = eval_dir / "runs" / run_id
        results_raw = (run_dir / "results_raw.jsonl").read_text().strip().splitlines()
        assert len(results_raw) >= 1

        record = json.loads(results_raw[0])
        assert not record.get("error")
        # result.output is the stored output, not the whole {"output": ...} result object
        assert record["processor_output"].startswith("SUT response for scenario")


def _scaffold_with_scenarios(eval_root: Path, scenario_ids: list) -> Path:
    """Create the external scaffold with a dummy judge and the given scenarios."""
    result = runner.invoke(app, ["create", "--eval", "ext_filter", "--type", "external"])
    assert result.exit_code == 0, result.stdout
    eval_dir: Path = eval_root / "ext_filter"
    config_path: Path = eval_dir / "config" / "eval_config.json"
    config: dict = json.loads(config_path.read_text())
    config["test_subjects"][0]["judges"] = [{"name": "dummy_pass", "type": "dummy_pass"}]
    config_path.write_text(json.dumps(config))
    scenarios_path: Path = eval_dir / "data" / config["scenarios"]["name"]
    scenarios_path.write_text(
        json.dumps([{"id": sid, "input": f"clip {sid}"} for sid in scenario_ids])
    )
    return eval_dir


def test_scenarios_filter_runs_only_selected(monkeypatch, tmp_path, dummy_judge, capsys):
    """--scenarios 2-3 on an external eval runs exactly those scenarios (parfait finding #3)."""
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr("gavel_ai.cli.commands.oneshot.resolve_eval_root", lambda _: eval_root)

    with capsys.disabled():
        eval_dir = _scaffold_with_scenarios(eval_root, ["c1", "c2", "c3", "c4"])
        result = runner.invoke(app, ["run", "--eval", "ext_filter", "--scenarios", "2-3"])
        assert result.exit_code == 0, (result.stdout, result.exception)

    (run_dir,) = list((eval_dir / "runs").iterdir())
    records = [json.loads(line) for line in (run_dir / "results_raw.jsonl").read_text().splitlines()]
    assert sorted(r["scenario_id"] for r in records) == ["c2", "c3"]

    snapshot = json.loads((run_dir / ".config" / "scenarios.json").read_text())
    assert [s.get("scenario_id", s.get("id")) for s in snapshot] == ["c2", "c3"]

    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["scenario_filter"] == "2-3"
    assert manifest["scenario_count"] == 2


def test_invalid_scenarios_filter_is_usage_error(monkeypatch, tmp_path, dummy_judge, capsys):
    """An out-of-range --scenarios exits 2 before any run directory is created."""
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr("gavel_ai.cli.commands.oneshot.resolve_eval_root", lambda _: eval_root)

    with capsys.disabled():
        eval_dir = _scaffold_with_scenarios(eval_root, ["c1", "c2"])
        result = runner.invoke(app, ["run", "--eval", "ext_filter", "--scenarios", "7-8"])

    assert result.exit_code == 2
    assert not (eval_dir / "runs").exists() or not any((eval_dir / "runs").iterdir())


def test_external_scaffold_label_variant_needs_no_agents(monkeypatch, tmp_path, dummy_judge, capsys):
    """FR-7 / ADR-3: the scaffold's label variant runs with an empty agents.json.

    With a model-free judge nothing needs ``_models``, so an ``agents.json`` of ``{}``
    still runs, and every record carries ``variant_id: "baseline"`` and
    ``model_version: null``.
    """
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr("gavel_ai.cli.commands.oneshot.resolve_eval_root", lambda _: eval_root)

    with capsys.disabled():
        result = runner.invoke(app, ["create", "--eval", "ext_label", "--type", "external"])
        assert result.exit_code == 0, result.stdout
        eval_dir: Path = eval_root / "ext_label"
        config_path: Path = eval_dir / "config" / "eval_config.json"
        config: dict = json.loads(config_path.read_text())
        assert config["variants"] == ["baseline"]
        config["test_subjects"][0]["judges"] = [{"name": "dummy_pass", "type": "dummy_pass"}]
        config_path.write_text(json.dumps(config))
        (eval_dir / "config" / "agents.json").write_text("{}")

        result = runner.invoke(app, ["run", "--eval", "ext_label"])
        assert result.exit_code == 0, (result.stdout, result.exception)

    (run_dir,) = list((eval_dir / "runs").iterdir())
    records: list = [
        json.loads(line) for line in (run_dir / "results_raw.jsonl").read_text().splitlines()
    ]
    assert len(records) == 2
    for record in records:
        assert record["variant_id"] == "baseline"
        assert record["model_version"] is None
        assert record["test_subject"] == "sut-script"
        assert not record.get("error")
