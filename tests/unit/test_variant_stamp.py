"""variant_id is stamped into external request metadata per variant."""

import pytest

from gavel_ai.core.steps.scenario_processor import _stamp_variant
from gavel_ai.models.runtime import RemoteSystemInput, ScriptSystemInput

pytestmark = pytest.mark.unit


def test_script_input_gets_variant_id_without_mutating_original() -> None:
    original = ScriptSystemInput(
        id="s1",
        command=["x"],
        request_payload={"scenario_id": "s1", "metadata": {"variant_id": "spoof", "k": 1}},
    )
    out = _stamp_variant([original], "engine-a")[0]
    assert out.request_payload["metadata"] == {"variant_id": "engine-a", "k": 1}
    assert original.request_payload["metadata"]["variant_id"] == "spoof"


def test_http_input_gets_variant_id() -> None:
    original = RemoteSystemInput(id="s1", endpoint="http://x", method="POST", body={"scenario_id": "s1"})
    out = _stamp_variant([original], "engine-b")[0]
    assert out.body["metadata"] == {"variant_id": "engine-b"}
    assert "metadata" not in (original.body or {})
