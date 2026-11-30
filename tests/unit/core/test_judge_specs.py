"""judge_specs: build, hash stability, persistence and fallbacks."""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

import pytest

from gavel_ai.core.judge_specs import (
    build_judge_specs,
    load_judge_specs,
    write_judge_specs,
)
from gavel_ai.core.steps.judge_runner import prepare_judge_configs
from gavel_ai.judges.base import Judge
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.runtime import JudgeResult, Scenario

pytestmark = pytest.mark.unit

PLUGIN = "test.spec_plugin"


class SpecPlugin(Judge):
    kind = "plugin"
    needs_model = False
    default_threshold = 0.9

    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return JudgeResult(score=1.0)


@pytest.fixture(autouse=True)
def _plugin() -> Any:
    JudgeRegistry.register(PLUGIN, SpecPlugin)
    yield
    JudgeRegistry._registry.pop(PLUGIN, None)


def _specs(fx: Any) -> Dict[str, Any]:
    ctx = fx.run_context()
    prepared = prepare_judge_configs(ctx, run_preflight=False)
    return {s.judge_id: s for s in build_judge_specs(prepared, fx.eval_dir)}


def _judges(**plugin_config: Any) -> List[Dict[str, Any]]:
    return [
        {"name": "plug", "type": PLUGIN, "config": {"schema_path": "schema.json", **plugin_config}},
        {"name": "acc", "type": "classifier",
         "config": {"prediction_field": "p", "actual_field": "a", "report_metric": "mean_absolute_error"}},
        {"name": "fb", "type": "classifier",
         "config": {"prediction_field": "p", "actual_field": "a", "report_metric": "fbeta", "beta": 2}},
        {"name": "ext", "type": "x", "protocol": "script", "system_id": "ext-sys",
         "config": {"command": ["true"]}},
    ]


def test_kinds_thresholds_and_direction(eval_builder: Any) -> None:
    fx = eval_builder(judges=_judges())
    (fx.eval_dir / "schema.json").write_text("{}")
    specs = _specs(fx)
    assert specs["plug"].kind == "plugin" and specs["plug"].threshold == 0.9
    assert specs["acc"].kind == "deterministic" and specs["acc"].higher_is_better is False
    assert specs["acc"].report_metric == "mean_absolute_error" and specs["acc"].threshold is None
    assert specs["fb"].metric_params == {"average": "weighted", "beta": 2.0}
    assert specs["ext-sys"].kind == "external"


def test_threshold_precedence(eval_builder: Any) -> None:
    judges = [{"name": "t", "type": PLUGIN, "threshold": 0.6, "config": {}},
              {"name": "c", "type": PLUGIN, "threshold": 0.6, "config": {"threshold": 0.7}}]
    specs = _specs(eval_builder(judges=judges))
    assert specs["t"].threshold == 0.6 and specs["c"].threshold == 0.7


def test_hash_ignores_api_key_and_scenarios_but_sees_file_edits(eval_builder: Any) -> None:
    fx = eval_builder(judges=_judges(api_key="one"))
    (fx.eval_dir / "schema.json").write_text('{"a": 1}')
    base = _specs(fx)["plug"].config_hash

    cfg_path = fx.eval_dir / "config" / "eval_config.json"
    conf = json.loads(cfg_path.read_text())
    conf["test_subjects"][0]["judges"][0]["config"]["api_key"] = "two"
    cfg_path.write_text(json.dumps(conf))
    assert _specs(fx)["plug"].config_hash == base

    (fx.eval_dir / "data" / "scenarios.json").write_text(
        json.dumps([{"id": "z", "input": {"text": "other"}}])
    )
    assert _specs(fx)["plug"].config_hash == base

    (fx.eval_dir / "schema.json").write_text('{"a": 2}')
    assert _specs(fx)["plug"].config_hash != base


def test_hash_changes_with_config_ref_toml(eval_builder: Any) -> None:
    judges = [{"name": "r", "type": PLUGIN, "config_ref": "shared"}]
    fx = eval_builder(judges=judges)
    toml_path = fx.eval_dir / "config" / "judges" / "shared.toml"
    toml_path.write_text('limit = 1\n')
    first = _specs(fx)["r"].config_hash
    toml_path.write_text('limit = 2\n')
    assert _specs(fx)["r"].config_hash != first


def test_write_load_roundtrip_and_fallbacks(
    eval_builder: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fx = eval_builder(judges=_judges())
    (fx.eval_dir / "schema.json").write_text("{}")
    ctx = fx.run_context()
    prepared = prepare_judge_configs(ctx, run_preflight=False)
    specs = build_judge_specs(prepared, fx.eval_dir)
    run_dir = tmp_path / "rundir"
    run_dir.mkdir()
    write_judge_specs(run_dir, specs)
    loaded = load_judge_specs(run_dir)
    assert set(loaded) == {s.judge_id for s in specs}
    assert loaded["fb"] == next(s for s in specs if s.judge_id == "fb")
    assert not list(run_dir.glob("*.tmp")) and not list(run_dir.glob(".*tmp"))

    # snapshot fallback
    snap_run = tmp_path / "snap"
    (snap_run / ".config").mkdir(parents=True)
    (snap_run / ".config" / "eval_config.json").write_text(
        (fx.eval_dir / "config" / "eval_config.json").read_text()
    )
    with caplog.at_level(logging.WARNING):
        from_snapshot = load_judge_specs(snap_run)
    assert "plug" in from_snapshot and "ext-sys" in from_snapshot
    assert any("snapshot" in r.getMessage() for r in caplog.records)

    # live-config fallback
    caplog.clear()
    empty = tmp_path / "empty"
    empty.mkdir()
    with caplog.at_level(logging.WARNING):
        live = load_judge_specs(empty, ctx.eval_context.eval_config.read())
    assert "acc" in live
    assert any("current eval config" in r.getMessage() for r in caplog.records)
    assert load_judge_specs(empty) == {}
