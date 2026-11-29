"""Unit tests for judges/_fields.py."""

from typing import Any, Dict, Optional

import pytest

from gavel_ai.judges._fields import (
    MISSING,
    extract_json_block,
    extract_output_value,
    missing_expected_ids,
    resolve_expected,
    resolve_path,
    to_text,
)
from gavel_ai.models.runtime import Scenario

pytestmark = pytest.mark.unit


def _scn(**kw: Any) -> Scenario:
    return Scenario(id="s1", input="q", **kw)


def test_resolve_path_dict_list_attr_and_missing() -> None:
    data: Dict[str, Any] = {"a": {"b": [10, {"c": 3}]}}
    assert resolve_path(data, "a.b.0") == 10
    assert resolve_path(data, "a.b.1.c") == 3
    assert resolve_path(data, "a.b.9") is MISSING
    assert resolve_path(data, "a.b.x") is MISSING
    assert resolve_path(data, "a.zzz") is MISSING
    assert resolve_path(_scn(), "id") == "s1"
    assert resolve_path(_scn(), "nope") is MISSING
    assert not MISSING and repr(MISSING) == "MISSING"


def test_resolve_expected_order() -> None:
    s = _scn(expected_output="a", expected_behavior="c", metadata={"gold": "g"})
    assert resolve_expected(s, None) == "a"
    assert resolve_expected(s, {"expected_field": "metadata.gold"}) == "g"
    assert resolve_expected(s, {"field_mapping": {"expected_output": "metadata.gold"}}) == "g"
    assert resolve_expected(s, {"expected_field": "metadata.nope"}) is None
    assert resolve_expected(_scn(expected_behavior="c"), {}) == "c"
    assert resolve_expected(_scn(), {}) is None


def test_resolve_expected_expected_before_behavior() -> None:
    # 'expected' is an alias of expected_behavior on the model; both resolve to it.
    assert resolve_expected(_scn(expected="b"), {}) == "b"


def test_missing_expected_ids() -> None:
    scenarios = [_scn(expected_output="x"), Scenario(id="s2", input="q")]
    assert missing_expected_ids(scenarios, {}) == ["s2"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ('{"a": 1}', '{"a": 1}'),
        ('x ```json\n{"a": 1}\n``` y', '{"a": 1}'),
        ("```\nnot json\n``` then [1, 2] tail", "[1, 2]"),
        ('prefix {"k": {"n": 2}} suffix', '{"k": {"n": 2}}'),
        ("{broken", None),
        ("plain words", None),
    ],
)
def test_extract_json_block(text: str, expected: Optional[str]) -> None:
    assert extract_json_block(text) == expected


def test_extract_output_value() -> None:
    assert extract_output_value("raw", None) == "raw"
    assert extract_output_value('{"a": {"b": 5}}', "a.b") == 5
    assert extract_output_value('{"a": 1}', "z") is MISSING
    assert extract_output_value("not json", "a") is MISSING


def test_to_text() -> None:
    assert to_text("s") == "s"
    assert to_text({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'
    assert to_text(5) == "5"
