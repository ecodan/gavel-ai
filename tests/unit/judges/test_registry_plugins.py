"""Unit tests for entry-point plugin discovery and registry metadata."""

import asyncio
import importlib.metadata
from typing import Any, Dict, Iterator, List, Optional

import pytest

from gavel_ai.core.exceptions import JudgeError
from gavel_ai.judges import JudgeRegistry
from gavel_ai.judges.base import Judge
from gavel_ai.judges.deterministic_metric import DeterministicMetric
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

pytestmark = pytest.mark.unit


class AlwaysOne(Judge):
    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return JudgeResult(score=1.0, reasoning="always")


class NotAJudge:
    pass


class _Dist:
    def __init__(self, name: str, version: str) -> None:
        self.name = name
        self.version = version


class FakeEP:
    def __init__(self, name: str, target: Any, dist: Optional[_Dist], value: str = "m:C") -> None:
        self.name = name
        self.value = value
        self.dist = dist
        self._target = target

    def load(self) -> Any:
        if isinstance(self._target, Exception):
            raise self._target
        return self._target


@pytest.fixture
def eps(monkeypatch: pytest.MonkeyPatch) -> Iterator[List[FakeEP]]:
    """Patch entry_points with a mutable list and reset plugin state around the test."""
    items: List[FakeEP] = []

    def fake(group: str = "") -> List[FakeEP]:
        assert group == "gavel_ai.judges"
        return list(items)

    monkeypatch.setattr(importlib.metadata, "entry_points", fake)
    JudgeRegistry._plugins_loaded = False
    yield items
    # Drop plugin-registered types and reset so other tests see a clean registry.
    for name in list(JudgeRegistry._sources):
        if JudgeRegistry._sources[name] != "built-in":
            JudgeRegistry._registry.pop(name, None)
            JudgeRegistry._sources.pop(name, None)
    JudgeRegistry._rejected.clear()
    JudgeRegistry._plugins_loaded = False


def test_valid_plugin_is_creatable_and_listed(eps: List[FakeEP]) -> None:
    eps.append(FakeEP("acme.always_one", AlwaysOne, _Dist("acme-judges", "1.2")))
    judge = JudgeRegistry.create(JudgeConfig(name="x", type="acme.always_one"))
    assert asyncio.run(judge.evaluate(Scenario(id="s", input="q"), "o")).score == 1.0
    rows: Dict[str, Dict[str, Any]] = {r["type"]: r for r in JudgeRegistry.describe()}
    assert rows["acme.always_one"]["source"] == "acme-judges 1.2"
    assert rows["acme.always_one"]["kind"] == "llm"
    assert rows["acme.always_one"]["status"] == "ok"
    assert JudgeRegistry.get_class("acme.always_one") is AlwaysOne
    assert "acme.always_one" in JudgeRegistry.list_available()


def test_bad_entry_points_rejected_others_unaffected(
    eps: List[FakeEP], caplog: pytest.LogCaptureFixture
) -> None:
    eps.extend(
        [
            FakeEP("regex", AlwaysOne, _Dist("evil", "1")),
            FakeEP("acme.broken", ImportError("boom"), _Dist("acme", "1")),
            FakeEP("acme.notjudge", NotAJudge, _Dist("acme", "1")),
            FakeEP("acme.detmetric", DeterministicMetric, _Dist("acme", "1")),
            FakeEP("acme.dup", AlwaysOne, _Dist("pkg-a", "1.0")),
            FakeEP("acme.dup", AlwaysOne, _Dist("pkg-b", "2.0")),
            FakeEP("deepeval.geval", AlwaysOne, _Dist("evil", "1")),
            FakeEP("acme.fine", AlwaysOne, _Dist("acme", "1")),
        ]
    )
    with caplog.at_level("ERROR", logger="gavel-ai"):
        assert JudgeRegistry.get_class("acme.fine") is AlwaysOne
    for name in ("regex", "acme.broken", "acme.notjudge", "acme.dup", "acme.detmetric"):
        assert name in JudgeRegistry._rejected, name
    assert caplog.text.count("Rejected judge plugin") >= 6

    # built-ins untouched, even when a plugin used a built-in name
    assert JudgeRegistry.create(JudgeConfig(name="r", type="regex", config={"pattern": "a"}))
    assert JudgeRegistry.get_class("deepeval.geval") is not AlwaysOne

    with pytest.raises(JudgeError, match="pkg-a 1.0 and pkg-b 2.0"):
        JudgeRegistry.create(JudgeConfig(name="d", type="acme.dup"))
    with pytest.raises(JudgeError, match="failed to import"):
        JudgeRegistry.create(JudgeConfig(name="d", type="acme.broken"))
    with pytest.raises(JudgeError, match="not a Judge subclass"):
        JudgeRegistry.create(JudgeConfig(name="d", type="acme.notjudge"))

    rejected = [r for r in JudgeRegistry.describe() if r["status"] == "rejected"]
    assert {r["type"] for r in rejected} >= {"acme.dup", "regex", "acme.broken"}
    assert all(r["reason"] for r in rejected)


def test_same_distribution_listed_twice_is_not_a_collision(eps: List[FakeEP]) -> None:
    eps.append(FakeEP("acme.once", AlwaysOne, _Dist("acme", "1")))
    eps.append(FakeEP("acme.once", AlwaysOne, _Dist("acme", "1")))
    assert JudgeRegistry.get_class("acme.once") is AlwaysOne
    assert "acme.once" not in JudgeRegistry._rejected


def test_entry_without_dist_and_enumeration_failure(
    eps: List[FakeEP], monkeypatch: pytest.MonkeyPatch
) -> None:
    eps.append(FakeEP("acme.nodist", AlwaysOne, None))
    assert JudgeRegistry.describe()
    row = next(r for r in JudgeRegistry.describe() if r["type"] == "acme.nodist")
    assert row["source"] == "unknown"

    def boom(group: str = "") -> List[FakeEP]:
        raise RuntimeError("no metadata")

    monkeypatch.setattr(importlib.metadata, "entry_points", boom)
    JudgeRegistry._plugins_loaded = False
    assert "exact_match" in JudgeRegistry.list_available()


def test_plugins_load_lazily_once(eps: List[FakeEP]) -> None:
    eps.append(FakeEP("acme.late", AlwaysOne, _Dist("acme", "1")))
    assert JudgeRegistry._plugins_loaded is False
    JudgeRegistry.list_available()
    assert JudgeRegistry._plugins_loaded is True
    eps.append(FakeEP("acme.later", AlwaysOne, _Dist("acme", "1")))
    assert JudgeRegistry.get_class("acme.later") is None  # loaded once only


def test_register_source_backward_compatible_and_duplicate() -> None:
    JudgeRegistry.register("tmp.one", AlwaysOne)
    try:
        assert JudgeRegistry._sources["tmp.one"] == "built-in"
        with pytest.raises(JudgeError, match="already registered"):
            JudgeRegistry.register("tmp.one", AlwaysOne, source="x")
    finally:
        JudgeRegistry._registry.pop("tmp.one")
        JudgeRegistry._sources.pop("tmp.one")


def test_unknown_type_error_lists_available() -> None:
    with pytest.raises(JudgeError, match="not found"):
        JudgeRegistry.create(JudgeConfig(name="x", type="nope"))
    assert JudgeRegistry.get_class("nope") is None
    assert JudgeRegistry.kind_of("nope") is None


def test_describe_builtin_kinds() -> None:
    rows: Dict[str, Dict[str, Any]] = {
        r["type"]: r for r in JudgeRegistry.describe() if r["status"] == "ok"
    }
    for name in ("exact_match", "contains", "regex", "json_valid", "json_schema", "text_similarity"):
        assert rows[name]["kind"] == "scorer" and rows[name]["needs_model"] is False
    assert rows["python"]["kind"] == "plugin" and rows["python"]["needs_model"] is False
    for name in ("classifier", "regression"):
        assert issubclass(JudgeRegistry.get_class(name), DeterministicMetric)  # type: ignore[arg-type]
        assert rows[name]["kind"] == "deterministic"
    assert rows["deepeval.geval"]["kind"] == "llm" and rows["deepeval.geval"]["needs_model"] is True
    assert rows["exact_match"]["source"] == "built-in"
    assert JudgeRegistry.kind_of("python") == "plugin"


def test_clear_resets_plugin_state(eps: List[FakeEP]) -> None:
    eps.append(FakeEP("acme.x", AlwaysOne, _Dist("acme", "1")))
    JudgeRegistry.list_available()
    snapshot = dict(JudgeRegistry._registry)
    sources = dict(JudgeRegistry._sources)
    try:
        JudgeRegistry.clear()
        assert JudgeRegistry._plugins_loaded is False
        assert JudgeRegistry._rejected == {} and JudgeRegistry._sources == {}
        assert JudgeRegistry._registry == {}
    finally:
        JudgeRegistry._registry.update(snapshot)
        JudgeRegistry._sources.update(sources)
        JudgeRegistry._plugins_loaded = False
