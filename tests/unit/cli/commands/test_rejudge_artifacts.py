"""Re-judging removes stale gates/compare artifacts and keeps the manifest's identity fields."""

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from gavel_ai.cli.commands.oneshot import (
    _read_manifest_fields,
    _remove_stale_artifacts,
    _restore_manifest_fields,
)

pytestmark = pytest.mark.unit


def test_stale_artifacts_removed_and_others_kept(tmp_path: Path) -> None:
    for name in ("gates.json", "compare_run-1.json", "compare_run-1.md", "results_raw.jsonl"):
        (tmp_path / name).write_text("x")
    removed = _remove_stale_artifacts(tmp_path)
    assert sorted(removed) == ["compare_run-1.json", "compare_run-1.md", "gates.json"]
    assert (tmp_path / "results_raw.jsonl").exists()
    assert _remove_stale_artifacts(tmp_path) == []


def test_manifest_timestamp_and_duration_restored(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"timestamp": "T0", "duration_seconds": 12.5, "status": "completed"}))
    original: Dict[str, Any] = _read_manifest_fields(tmp_path)
    manifest.write_text(json.dumps({"timestamp": "T1", "duration_seconds": 0.1, "status": "partial"}))
    _restore_manifest_fields(tmp_path, original)
    data = json.loads(manifest.read_text())
    assert data == {"timestamp": "T0", "duration_seconds": 12.5, "status": "partial"}


def test_restore_without_manifest_is_noop(tmp_path: Path) -> None:
    _restore_manifest_fields(tmp_path, _read_manifest_fields(tmp_path))
    assert not (tmp_path / "manifest.json").exists()
