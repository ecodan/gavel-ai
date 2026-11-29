"""Unit tests for `gavel judges list`."""

import importlib.metadata
import json
from typing import Any, Dict, Iterator, List

import pytest
from typer.testing import CliRunner

from gavel_ai.cli.main import app
from gavel_ai.judges import JudgeRegistry

pytestmark = pytest.mark.unit

runner = CliRunner()


class _BadEP:
    name = "regex"
    value = "evil:Regex"
    dist = None

    def load(self) -> Any:
        raise AssertionError("must not load un-namespaced entry points")


@pytest.fixture
def rejected_ep(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group="": [_BadEP()])
    JudgeRegistry._plugins_loaded = False
    # Load now so the rejection ERROR log is emitted outside CliRunner's captured streams.
    JudgeRegistry.describe()
    yield
    JudgeRegistry._rejected.clear()
    JudgeRegistry._plugins_loaded = False


def test_list_table() -> None:
    result = runner.invoke(app, ["judges", "list"])
    assert result.exit_code == 0, result.output
    for needle in ("exact_match", "scorer", "python", "plugin", "classifier", "deterministic"):
        assert needle in result.output
    assert "deepeval.geval" in result.output and "llm" in result.output
    assert "Rejected plugins" not in result.output


def test_list_shows_rejected_with_reason(rejected_ep: None) -> None:
    result = runner.invoke(app, ["judges", "list"])
    assert result.exit_code == 0
    assert "Rejected plugins" in result.output
    assert "not namespaced" in result.output.replace("\n", " ")


def test_list_json(rejected_ep: None) -> None:
    result = runner.invoke(app, ["judges", "list", "--json"])
    assert result.exit_code == 0
    rows: List[Dict[str, Any]] = json.loads(result.stdout)
    assert all("status" in r for r in rows)
    kinds = {r["type"]: r["kind"] for r in rows if r["status"] == "ok"}
    assert kinds["exact_match"] == "scorer" and kinds["python"] == "plugin"
    assert any(r["status"] == "rejected" and r["reason"] for r in rows)
