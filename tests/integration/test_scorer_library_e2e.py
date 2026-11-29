"""
Integration test: oneshot run with scorer-library judges.

Runs the real oneshot pipeline (mocked provider) with `exact_match`, `json_schema`
(schema file in the eval dir) and a `python` file plugin, then checks the scores in
`results_judged.jsonl` and the rendered report.

Until the eval-dir injection (`_gavel_eval_dir`) is provided by the scoring-foundations
partition, this test sets it in the judge config itself.
"""

import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

import gavel_ai.cli.commands.oneshot as oneshot
from gavel_ai.cli.commands.oneshot import app
from gavel_ai.providers.factory import ProviderResult

pytestmark = pytest.mark.integration

runner = CliRunner()

OUTPUT: str = '{"id": "a", "qty": 2}'
SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["id", "qty"],
    "properties": {"id": {"type": "string"}, "qty": {"type": "integer"}},
}


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_scorers_and_python_plugin_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr(oneshot, "resolve_eval_root", lambda _: eval_root)

    assert runner.invoke(app, ["create", "--eval", "scorers"]).exit_code == 0
    eval_dir = eval_root / "scorers"

    (eval_dir / "schemas").mkdir()
    (eval_dir / "schemas" / "order.json").write_text(json.dumps(SCHEMA))
    (eval_dir / "judges").mkdir()
    (eval_dir / "judges" / "rules.py").write_text(
        "def score(scenario, output, config):\n"
        "    return {'score': 0.75, 'reasoning': 'rules for ' + scenario.id}\n"
    )
    scenarios = [
        {"id": "s1", "input": "one", "expected": OUTPUT},
        {"id": "s2", "input": "two", "expected": "something else"},
    ]
    (eval_dir / "data" / "scenarios.json").write_text(json.dumps(scenarios))

    config_path = eval_dir / "config" / "eval_config.json"
    config = json.loads(config_path.read_text())
    config["test_subjects"][0]["judges"] = [
        {"name": "em", "type": "exact_match", "config": {}},
        {
            "name": "schema",
            "type": "json_schema",
            "config": {"schema_path": "schemas/order.json"},
        },
        {
            "name": "rules",
            "type": "python",
            "config": {"callable": "judges/rules.py:score"},
        },
    ]
    config_path.write_text(json.dumps(config))

    # capsys.disabled(): the app logger keeps a stream handler that CliRunner would close.
    with capsys.disabled(), patch(
        "gavel_ai.providers.factory.ProviderFactory.call_agent", new_callable=AsyncMock
    ) as mock_agent:
        mock_agent.return_value = ProviderResult(
            output=OUTPUT, metadata={"tokens": {"total": 10}, "latency_ms": 5}
        )
        result = runner.invoke(app, ["run", "--eval", "scorers"])
    assert result.exit_code == 0, result.stdout

    run_id = [l for l in result.stdout.split("\n") if "Run ID:" in l][0].split("Run ID:")[-1].strip()
    run_dir = eval_dir / "runs" / run_id

    judged = _read_jsonl(run_dir / "results_judged.jsonl")
    scores: Dict[str, Dict[str, float]] = {
        rec["scenario_id"]: {j["judge_id"]: j["score"] for j in rec["judges"]} for rec in judged
    }
    assert scores["s1"] == {"em": 1.0, "schema": 1.0, "rules": 0.75}
    assert scores["s2"] == {"em": 0.0, "schema": 1.0, "rules": 0.75}

    report = (run_dir / "report.html").read_text()
    for name in ("em", "schema", "rules"):
        assert name in report


def test_missing_expected_fails_validation_before_any_model_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    eval_root = tmp_path / ".gavel" / "evaluations"
    eval_root.mkdir(parents=True)
    monkeypatch.setattr(oneshot, "resolve_eval_root", lambda _: eval_root)
    assert runner.invoke(app, ["create", "--eval", "noexp"]).exit_code == 0
    eval_dir = eval_root / "noexp"
    (eval_dir / "data" / "scenarios.json").write_text(json.dumps([{"id": "s1", "input": "one"}]))
    config_path = eval_dir / "config" / "eval_config.json"
    config = json.loads(config_path.read_text())
    config["test_subjects"][0]["judges"] = [{"name": "em", "type": "exact_match"}]
    config_path.write_text(json.dumps(config))

    with capsys.disabled(), patch(
        "gavel_ai.providers.factory.ProviderFactory.call_agent", new_callable=AsyncMock
    ) as mock_agent:
        result = runner.invoke(app, ["run", "--eval", "noexp"])
    assert result.exit_code != 0
    mock_agent.assert_not_called()
