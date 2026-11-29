"""Process exit codes shared by ``oneshot run`` and ``oneshot compare``.

Exit 2 is reserved for usage errors (Click/Typer), so a failed gate uses 3.
"""

from typing import Optional

from gavel_ai.core.gates import GateReport

EXIT_OK: int = 0
EXIT_ERROR: int = 1
EXIT_USAGE: int = 2
EXIT_GATE_FAILED: int = 3


def exit_code_for(gate_report: Optional[GateReport], regressed: bool = False) -> int:
    """Exit code for a finished run or comparison.

    Args:
        gate_report: Evaluated gates, or ``None`` when none were evaluated.
        regressed: True when ``compare --fail-on-regression`` saw a regressed verdict.
    """
    if regressed or (gate_report is not None and not gate_report.passed):
        return EXIT_GATE_FAILED
    return EXIT_OK
