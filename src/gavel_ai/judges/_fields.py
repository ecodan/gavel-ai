"""
Shared field-resolution helpers for scorers and plugins.

Pure functions: dotted-path lookup, expected-value resolution, ``output_field``
extraction and JSON block extraction from free text.
"""

import json
import re
from typing import Any, Dict, List, Optional

from gavel_ai.models.runtime import Scenario


class _Missing:
    """Sentinel type for 'path did not resolve' (distinct from a None value)."""

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING: Any = _Missing()

_FENCE_RE: "re.Pattern[str]" = re.compile(r"```[A-Za-z0-9_-]*[ \t]*\n?(.*?)```", re.DOTALL)


def resolve_path(obj: Any, dotted_path: str) -> Any:
    """
    Resolve a dot path against dicts, lists (integer segments) and objects.

    Returns:
        The value, or ``MISSING`` if any segment cannot be resolved.
    """
    current: Any = obj
    for part in dotted_path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return MISSING
            current = current[part]
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return MISSING
        elif hasattr(current, part):
            current = getattr(current, part)
        else:
            return MISSING
    return current


def resolve_expected(scenario: Scenario, config: Optional[Dict[str, Any]]) -> Optional[Any]:
    """
    Resolve a scenario's expected value.

    Order: ``config.expected_field`` -> ``config.field_mapping.expected_output`` ->
    ``expected_output`` -> ``expected`` -> ``expected_behavior``. An explicitly
    configured path that does not resolve yields ``None`` (no silent fall-through).
    """
    cfg: Dict[str, Any] = config or {}
    explicit: Optional[str] = cfg.get("expected_field")
    if not explicit:
        mapping: Dict[str, Any] = cfg.get("field_mapping") or {}
        explicit = mapping.get("expected_output")
    if explicit:
        value: Any = resolve_path(scenario, explicit)
        return None if value is MISSING else value
    for name in ("expected_output", "expected", "expected_behavior"):
        candidate: Any = getattr(scenario, name, None)
        if candidate is not None:
            return candidate
    return None


def extract_json_block(text: str) -> Optional[str]:
    """
    Return the first JSON document found in ``text`` (fenced block or embedded
    object/array) as a string, or ``None`` if there is none.
    """
    stripped: str = text.strip()
    try:
        json.loads(stripped)
        return stripped
    except ValueError:
        pass
    for match in _FENCE_RE.finditer(text):
        body: str = match.group(1).strip()
        try:
            json.loads(body)
            return body
        except ValueError:
            continue
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                _, end = decoder.raw_decode(text, idx)
            except ValueError:
                continue
            return text[idx:end]
    return None


def extract_output_value(output: str, output_field: Optional[str]) -> Any:
    """
    Return the value to score. Without ``output_field`` this is the raw output;
    with it, the field is looked up in the JSON-parsed output (``MISSING`` when the
    output is not JSON or the field is absent).
    """
    if not output_field:
        return output
    block: Optional[str] = extract_json_block(output)
    if block is None:
        return MISSING
    try:
        parsed: Any = json.loads(block)
    except ValueError:
        return MISSING
    return resolve_path(parsed, output_field)


def to_text(value: Any) -> str:
    """Render a resolved value as text (JSON for containers)."""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value)


def missing_expected_ids(scenarios: List[Scenario], config: Optional[Dict[str, Any]]) -> List[str]:
    """Ids of scenarios with no resolvable expected value."""
    return [s.id for s in scenarios if resolve_expected(s, config) is None]
