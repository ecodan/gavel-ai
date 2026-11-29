"""load_score_table against the support-bot fixture runs."""

import logging
from pathlib import Path

import pytest

from gavel_ai.core.score_table import load_score_table

pytestmark = pytest.mark.unit

RUNS = Path(__file__).parents[2] / "fixtures" / "eval_root" / "support-bot" / "runs"


def test_pre_initiative_run_loads_with_defaults() -> None:
    table = load_score_table(RUNS / "run-20260101-000001")
    assert table.run_id == "run-20260101-000001"
    assert table.population == []
    assert table.trials == 1
    assert len(table.rows) == 6
    assert {r.trial for r in table.rows} == {0}
    # model version ids are the variant ids in old runs
    assert {r.variant_id for r in table.rows} == {"claude-haiku-4-5", "claude-sonnet-4-5"}
    assert not any(r.errored for r in table.rows)


def test_duplicated_entries_collapse_to_last_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        table = load_score_table(RUNS / "run-20260101-000002")
    keys = {(r.scenario_id, r.variant_id, r.judge_id) for r in table.rows}
    assert len(table.rows) == len(keys) == 6
    assert any("duplicate" in r.getMessage() for r in caplog.records)
    # the re-judge (last) values win over the stale first pass
    assert all(r.score != 0.1 for r in table.rows if r.score is not None)


def test_new_shape_run() -> None:
    table = load_score_table(RUNS / "run-20260102-000001")
    assert table.trials == 2
    assert {r.variant_id for r in table.rows} == {"haiku", "sonnet"}
    assert {r.judge_id for r in table.rows} == {"correctness", "ext-judge"}
    assert {s.metric_id for s in table.population} == {"label_acc"}
    assert {s.trial for s in table.population} == {0, 1}

    # SUT error: sonnet s4 trial 1 has no judge rows at all
    assert not [r for r in table.rows
                if (r.variant_id, r.scenario_id, r.trial) == ("sonnet", "s4", 1)]
    skipped = [s for s in table.population if s.skipped]
    assert [(s.variant_id, s.scenario_id, s.trial) for s in skipped] == [("sonnet", "s4", 1)]

    # external judge errors mark only that judge's row errored
    errored = [r for r in table.rows if r.errored]
    assert [(r.variant_id, r.judge_id, r.scenario_id, r.trial) for r in errored] == [
        ("haiku", "ext-judge", "s3", 0)
    ]
    assert errored[0].score is None


def test_by_cell_groups_trials_and_drops_errored() -> None:
    cells = load_score_table(RUNS / "run-20260102-000001").by_cell()
    assert len(cells[("haiku", "correctness")]["s1"]) == 2
    assert len(cells[("haiku", "ext-judge")]["s3"]) == 1  # trial 0 errored
    assert ("sonnet", "ext-judge") in cells


def test_missing_files_do_not_raise(tmp_path: Path) -> None:
    empty = tmp_path / "run-x"
    empty.mkdir()
    table = load_score_table(empty)
    assert table.rows == [] and table.population == [] and table.trials == 1
