"""AutotuneIterationStep._write_output_judged joins on (scenario, variant, trial)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gavel_ai.core.adapters.backends import LocalStorageBackend
from gavel_ai.core.steps.autotune_iteration_step import AutotuneIterationStep
from gavel_ai.models.runtime import OutputRecord

pytestmark = pytest.mark.unit


def _record(trial: int) -> OutputRecord:
    return OutputRecord(
        test_subject="p", variant_id="v", scenario_id="s1", trial=trial,
        processor_output=f"out{trial}", timing_ms=0, tokens_prompt=0, tokens_completion=0,
        timestamp="2026-01-01T00:00:00+00:00",
    )


def test_trials_keep_their_own_judges(tmp_path: Path) -> None:
    ctx = SimpleNamespace(
        processor_results=[_record(0), _record(1)],
        evaluation_results=[
            {"scenario_id": "s1", "variant_id": "v", "trial": 0, "judges": [{"score": 0.1}]},
            {"scenario_id": "s1", "variant_id": "v", "trial": 1, "judges": [{"score": 0.9}]},
        ],
    )
    AutotuneIterationStep._write_output_judged(LocalStorageBackend(tmp_path), 1, ctx)  # type: ignore[arg-type]
    lines = (tmp_path / "iterations/iteration_1/output_judged.jsonl").read_text().splitlines()
    scores = [json.loads(line)["judges"][0]["score"] for line in lines]
    assert scores == [0.1, 0.9]
