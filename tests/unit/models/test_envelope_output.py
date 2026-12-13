"""ExternalResponseEnvelope.output_text / result_fields: the rule both transports share."""

import json
from typing import Any, Dict, Optional

import pytest

from gavel_ai.models.runtime import ExternalResponseEnvelope

pytestmark = pytest.mark.unit


def _envelope(result: Optional[Dict[str, Any]]) -> ExternalResponseEnvelope:
    return ExternalResponseEnvelope(status="ok", result=result)


def test_string_output_is_returned_as_is() -> None:
    assert _envelope({"output": "hello"}).output_text() == "hello"


def test_non_string_output_is_json_encoded() -> None:
    assert json.loads(_envelope({"output": {"a": 1}}).output_text()) == {"a": 1}


def test_result_without_output_is_json_encoded_whole() -> None:
    assert json.loads(_envelope({"label": "x"}).output_text()) == {"label": "x"}


@pytest.mark.parametrize("result", [None, {}])
def test_no_result_is_empty_text(result: Optional[Dict[str, Any]]) -> None:
    assert _envelope(result).output_text() == ""


def test_result_fields_exclude_output() -> None:
    assert _envelope({"output": "o", "engine": "v2", "n": 3}).result_fields() == {
        "engine": "v2",
        "n": 3,
    }


def test_result_fields_empty_without_output_field() -> None:
    assert _envelope({"label": "x"}).result_fields() == {}
