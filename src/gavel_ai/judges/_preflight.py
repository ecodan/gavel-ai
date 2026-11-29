"""
Scenario-data preflight helpers shared by judges and the judge runner.

Kept in ``judges/`` (not ``core/steps``) so judge classes can use them from a
``preflight(scenarios)`` hook without importing the step layer.
"""

import json
from typing import Any, List, Optional

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.models.config import ScenarioFieldMapping
from gavel_ai.models.runtime import Scenario


def resolve_scenario_field(scenario: Scenario, path: str) -> Optional[str]:
    """Resolve a dot-notation path starting from a scenario object.

    Mirrors DeepEvalJudge._resolve_field — kept here so the runner can
    validate field_mapping against scenario data without importing the judge.
    """
    node: Any = scenario
    for key in path.split("."):
        if isinstance(node, dict):
            node = node.get(key)
        elif hasattr(node, key):
            node = getattr(node, key)
        else:
            return None
        if node is None:
            return None
    if node is None:
        return None
    if isinstance(node, (dict, list)):
        return json.dumps(node)
    return str(node)


def validate_geval_expected_output(
    judge_name: str,
    scenarios: List[Scenario],
    field_mapping: Optional[ScenarioFieldMapping],
) -> None:
    """Raise ConfigError if any scenario cannot resolve expected_output for a GEval judge.

    Called once at judge startup — fails fast before any API calls are made.
    """
    path = field_mapping.expected_output if field_mapping else None
    missing: List[str] = []

    for scenario in scenarios:
        value = (
            resolve_scenario_field(scenario, path)
            if path
            else (scenario.expected_behavior or "")
        )
        if not value:
            missing.append(scenario.id)

    if missing:
        hint = (
            f"field_mapping.expected_output='{path}'"
            if path
            else "scenario.expected_behavior (no field_mapping.expected_output configured)"
        )
        ids_preview = ", ".join(missing[:5]) + ("..." if len(missing) > 5 else "")
        raise ConfigError(
            f"GEval judge '{judge_name}' requires expected_output but "
            f"{len(missing)} scenario(s) have none (checked {hint}): {ids_preview}. "
            f"Add expected_behavior to each scenario or set field_mapping.expected_output "
            f"in the scenarios section of eval_config.json."
        )
