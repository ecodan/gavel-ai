"""``--scenarios`` selection: positions, ranges, ids, and the errors a bad filter raises."""

import json
from pathlib import Path
from typing import List

import pytest

from gavel_ai.core.contexts import LocalFileSystemEvalContext
from gavel_ai.core.exceptions import ValidationError
from gavel_ai.core.scenario_filter import select_scenarios
from gavel_ai.models.runtime import Scenario

pytestmark = pytest.mark.unit


def _scenarios(ids: List[str]) -> List[Scenario]:
    return [Scenario(id=i, input=f"input {i}") for i in ids]


def _ids(selected: List[Scenario]) -> List[str]:
    return [s.scenario_id for s in selected]


SCENARIOS: List[Scenario] = _scenarios(["clip-a", "clip-b", "clip-c", "clip-d", "clip-e"])


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("2", ["clip-b"]),
        ("2-3", ["clip-b", "clip-c"]),
        ("1,4-5", ["clip-a", "clip-d", "clip-e"]),
        ("clip-c", ["clip-c"]),
        ("clip-e, 1", ["clip-a", "clip-e"]),  # file order, not filter order
        ("2,2,1-2,clip-b", ["clip-a", "clip-b"]),  # each scenario once
    ],
)
def test_selection(spec: str, expected: List[str]) -> None:
    assert _ids(select_scenarios(SCENARIOS, spec)) == expected


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("", "empty entry"),
        ("1,,2", "empty entry"),
        ("0", "positions start at 1"),
        ("3-2", "positions start at 1"),
        ("6", "out of range"),
        ("4-9", "out of range"),
        ("clip-z", "no scenario has id 'clip-z'"),
    ],
)
def test_invalid_filter_raises(spec: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        select_scenarios(SCENARIOS, spec)


def _eval_dir(tmp_path: Path) -> Path:
    eval_dir: Path = tmp_path / "evals" / "demo"
    (eval_dir / "config").mkdir(parents=True)
    (eval_dir / "data").mkdir()
    (eval_dir / "config" / "eval_config.json").write_text(
        json.dumps(
            {
                "eval_type": "oneshot",
                "eval_name": "demo",
                "test_subject_type": "local",
                "test_subjects": [{"prompt_name": "p", "judges": []}],
                "variants": ["v"],
                "scenarios": {"source": "file.local", "name": "scenarios.json"},
            }
        ),
        encoding="utf-8",
    )
    (eval_dir / "data" / "scenarios.json").write_text(
        json.dumps([{"id": s.scenario_id, "input": s.input} for s in SCENARIOS]),
        encoding="utf-8",
    )
    return eval_dir


def test_eval_context_applies_filter(tmp_path: Path) -> None:
    _eval_dir(tmp_path)
    ctx = LocalFileSystemEvalContext("demo", eval_root=tmp_path / "evals", scenario_filter="4-5")

    assert ctx.scenario_filter == "4-5"
    assert _ids(ctx.scenarios.read()) == ["clip-d", "clip-e"]
    with pytest.raises(TypeError):
        ctx.scenarios.write([])


def test_eval_context_without_filter_reads_all(tmp_path: Path) -> None:
    _eval_dir(tmp_path)
    ctx = LocalFileSystemEvalContext("demo", eval_root=tmp_path / "evals")

    assert ctx.scenario_filter is None
    assert len(ctx.scenarios.read()) == len(SCENARIOS)
