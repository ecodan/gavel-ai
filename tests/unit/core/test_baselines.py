"""Baseline resolution: ids, paths, milestone and previous, ordered by run id."""

import json
from pathlib import Path
from typing import Optional

import pytest
from run_dir_builder import uniform, write_run

from gavel_ai.core.baselines import display_run_id, list_run_dirs, read_manifest, resolve_baseline

pytestmark = pytest.mark.unit

SCORES = {"a": {"j": uniform(2, 0.5)}}


@pytest.fixture
def eval_dir(tmp_path: Path) -> Path:
    path = tmp_path / "eval"
    path.mkdir()
    return path


def test_milestone_is_greatest_run_id_excluding_candidate(eval_dir: Path) -> None:
    write_run(eval_dir, "run-20260101-000001", SCORES, milestone=True)
    write_run(eval_dir, "run-20260102-000001", SCORES, milestone=True)
    write_run(eval_dir, "run-20260103-000001", SCORES)
    candidate = write_run(eval_dir, "run-20260104-000001", SCORES, milestone=True)
    found = resolve_baseline(eval_dir, "milestone", candidate.name)
    assert found is not None and found.name == "run-20260102-000001"


def test_milestone_none_when_only_candidate_is_milestone(eval_dir: Path) -> None:
    candidate = write_run(eval_dir, "run-20260101-000001", SCORES, milestone=True)
    assert resolve_baseline(eval_dir, "milestone", candidate.name) is None


def test_previous_orders_by_run_id_not_manifest_timestamp(eval_dir: Path) -> None:
    older = write_run(eval_dir, "run-20260101-000001", SCORES)
    write_run(eval_dir, "run-20260102-000001", SCORES)
    candidate = write_run(eval_dir, "run-20260103-000001", SCORES)
    # A re-judge of the oldest run gives it the newest manifest timestamp.
    manifest = json.loads((older / "manifest.json").read_text())
    manifest["timestamp"] = "2026-12-31T00:00:00"
    (older / "manifest.json").write_text(json.dumps(manifest))
    found = resolve_baseline(eval_dir, "previous", candidate.name)
    assert found is not None and found.name == "run-20260102-000001"
    assert resolve_baseline(eval_dir, "previous", older.name) is None


def test_run_id_and_unknown_id(eval_dir: Path) -> None:
    run = write_run(eval_dir, "run-20260101-000001", SCORES)
    assert resolve_baseline(eval_dir, run.name, "run-x") == run
    assert resolve_baseline(eval_dir, "run-nope", "run-x") is None


def test_path_inside_eval_dir_outside_runs(eval_dir: Path) -> None:
    prod = write_run(eval_dir, "prod", SCORES, parent=eval_dir / "baselines")
    assert resolve_baseline(eval_dir, "baselines/prod", "run-x") == prod
    assert resolve_baseline(eval_dir, "baselines/missing", "run-x") is None


def test_absolute_path_outside_eval_dir(eval_dir: Path, tmp_path: Path) -> None:
    elsewhere = write_run(eval_dir, "copy", SCORES, parent=tmp_path / "ci-cache")
    assert resolve_baseline(eval_dir, str(elsewhere), "run-x") == elsewhere


def test_bare_directory_name_next_to_runs(eval_dir: Path) -> None:
    (eval_dir / "snapshot").mkdir()
    assert resolve_baseline(eval_dir, "snapshot", "run-x") == eval_dir / "snapshot"


def test_cwd_relative_path(eval_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = write_run(eval_dir, "copy", SCORES, parent=tmp_path / "cwd" / "cache")
    monkeypatch.chdir(tmp_path / "cwd")
    assert resolve_baseline(eval_dir, "cache/copy", "run-x") == local


def test_list_runs_without_runs_dir(tmp_path: Path) -> None:
    assert list_run_dirs(tmp_path) == []


def test_manifest_helpers(eval_dir: Path) -> None:
    run = write_run(eval_dir, "run-20260101-000001", SCORES)
    assert display_run_id(run) == "run-20260101-000001"
    bare = eval_dir / "runs" / "run-bare"
    bare.mkdir()
    assert read_manifest(bare) == {} and display_run_id(bare) == "run-bare"
    (bare / "manifest.json").write_text("{not json")
    assert read_manifest(bare) == {}
    (bare / "manifest.json").write_text("[1]")
    assert read_manifest(bare) == {}


@pytest.mark.parametrize("spec", ["milestone", "previous"])
def test_no_runs_returns_none(eval_dir: Path, spec: str) -> None:
    result: Optional[Path] = resolve_baseline(eval_dir, spec, "run-20260101-000001")
    assert result is None
