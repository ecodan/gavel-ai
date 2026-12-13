"""Scenario selection for ``oneshot run --scenarios``.

A filter is a comma-separated list of tokens:

- ``N`` or ``A-B`` (digits only) select scenarios by 1-based position in the scenarios file.
- Any other token selects the scenario with that exact ``scenario_id``.

Selected scenarios keep their file order; a scenario named twice is selected once.
"""

import re
from typing import Any, Iterator, List, Optional, Sequence, Set, cast

from gavel_ai.core.adapters.data_sources import RecordDataSource
from gavel_ai.core.exceptions import ValidationError
from gavel_ai.models.runtime import Scenario

_POSITION_RE: re.Pattern[str] = re.compile(r"^(\d+)(?:-(\d+))?$")


def select_scenarios(scenarios: Sequence[Scenario], spec: str) -> List[Scenario]:
    """Return the scenarios selected by ``spec``, in file order.

    Raises:
        ValidationError: If ``spec`` is empty or malformed, a position is out of range,
            or an id matches no scenario.
    """
    tokens: List[str] = [t.strip() for t in spec.split(",")]
    if not spec.strip() or any(not t for t in tokens):
        raise ValidationError(f"--scenarios '{spec}' has an empty entry")

    total: int = len(scenarios)
    ids: Set[str] = {s.scenario_id for s in scenarios}
    positions: Set[int] = set()
    wanted_ids: Set[str] = set()

    for token in tokens:
        match: Optional[re.Match[str]] = _POSITION_RE.match(token)
        if match is None:
            if token not in ids:
                raise ValidationError(f"--scenarios: no scenario has id '{token}'")
            wanted_ids.add(token)
            continue
        start: int = int(match.group(1))
        end: int = int(match.group(2)) if match.group(2) else start
        if start < 1 or end < start:
            raise ValidationError(f"--scenarios: invalid range '{token}' (positions start at 1)")
        if end > total:
            raise ValidationError(
                f"--scenarios: '{token}' is out of range; the scenarios file has {total} scenarios"
            )
        positions.update(range(start, end + 1))

    return [
        s for i, s in enumerate(scenarios, start=1) if i in positions or s.scenario_id in wanted_ids
    ]


class SelectedScenarioSource(RecordDataSource[Scenario]):
    """A scenarios data source that yields only the scenarios selected by a filter."""

    def __init__(self, base: RecordDataSource[Scenario], spec: str) -> None:
        super().__init__(base._storage, base._path, schema=Scenario)
        self._base: RecordDataSource[Scenario] = base
        self._spec: str = spec

    def iter(self) -> Iterator[Scenario | dict[str, Any]]:
        """Yield the selected scenarios in file order."""
        scenarios: List[Scenario] = cast(List[Scenario], self._base.read())
        yield from select_scenarios(scenarios, self._spec)

    def append(self, record: Any) -> None:
        raise TypeError("A filtered scenario source is read-only")

    def write(self, records: Any) -> None:
        raise TypeError("A filtered scenario source is read-only")
