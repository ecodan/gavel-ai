"""Rich Scores / Variant comparison tables (copy per ux.md)."""

import io
from typing import List, Optional

import pytest
from rich.console import Console

from gavel_ai.cli.stats_tables import (
    comparison_table,
    error_lines,
    print_scores,
    print_variant_comparison,
)
from gavel_ai.core.judge_specs import JudgeSpec
from gavel_ai.core.run_stats import RunStats, compute_run_stats
from gavel_ai.core.score_table import ScoreRow, ScoreTable
from gavel_ai.models.config import StatsConfig

pytestmark = pytest.mark.unit

CFG = StatsConfig(bootstrap_samples=200, permutation_samples=300, low_power_scenarios=20)


def make(n: int = 30, trials: int = 1, errors: int = 0, threshold: Optional[float] = 0.5,
         variants: Optional[List[str]] = None) -> RunStats:
    variants = variants or ["a", "b"]
    rows: List[ScoreRow] = []
    raw = []
    for vi, v in enumerate(variants):
        for i in range(n):
            for t in range(trials):
                failed = vi == len(variants) - 1 and i < errors
                score = None if failed else min(1.0, 0.2 + 0.02 * i + 0.15 * vi + 0.1 * (t % 2))
                rows.append(ScoreRow(v, "quality", f"s{i:03d}", t, score, failed))
                raw.append({"variant_id": v, "error": "x" if failed else None})
    spec = JudgeSpec(judge_id="quality", type="t", kind="llm", threshold=threshold,
                     higher_is_better=True, config_hash="h")
    return compute_run_stats(ScoreTable("r", rows, [], trials), {"quality": spec}, variants, CFG,
                             raw_records=raw)


def text(render: object) -> str:
    buf = io.StringIO()
    console = Console(file=buf, width=140, force_terminal=False, color_system=None)
    render(console)  # type: ignore[operator]
    return buf.getvalue()


def test_scores_table_columns_and_cells() -> None:
    out = text(lambda c: print_scores(c, make()))
    for header in ("Variant", "Judge", "n", "Mean", "Pass rate"):
        assert header in out
    assert "Flaky" not in out
    row = next(line for line in out.splitlines() if "quality" in line and line.count("[") == 2)
    assert " 30 " in row and "a" in row


def test_flaky_column_only_with_trials() -> None:
    assert "Flaky" in text(lambda c: print_scores(c, make(trials=2)))


def test_no_threshold_pass_rate_is_dash() -> None:
    out = text(lambda c: print_scores(c, make(threshold=None)))
    assert "–" in out


def test_error_lines_and_printing() -> None:
    stats = make(errors=3)
    assert error_lines(stats) == [
        "b: 3 of 30 records errored (10.0%) and are excluded from scores."]
    assert "b: 3 of 30 records errored (10.0%) and are excluded from scores." in text(
        lambda c: print_scores(c, stats))


def test_low_power_note_printed_for_small_runs_only() -> None:
    assert "Only 8 scenarios:" in text(lambda c: print_scores(c, make(n=8)))
    assert "Only" not in text(lambda c: print_scores(c, make(n=30)))


def test_single_scenario_row() -> None:
    out = text(lambda c: print_scores(c, make(n=1)))
    assert "n/a (need ≥2 scenarios)" in out


def test_all_errored_row() -> None:
    out = text(lambda c: print_scores(c, make(n=3, errors=3, variants=["a", "b"])))
    assert "no scored records" in out


def test_no_judges_message() -> None:
    empty = compute_run_stats(ScoreTable("r", [], [], 1), {}, [], CFG)
    assert "No judges configured: no scores to summarize." in text(lambda c: print_scores(c, empty))


def test_variant_comparison_table() -> None:
    stats = make()
    out = text(lambda c: print_variant_comparison(c, stats))
    assert "Variant comparison (vs a)" in out
    assert "▲ improved" in out and "p (adj)" in out and "+0.15" in out


def test_comparison_table_absent_for_single_variant() -> None:
    stats = make(variants=["a"])
    assert comparison_table(stats) is None
    assert text(lambda c: print_variant_comparison(c, stats)) == ""


def test_insufficient_comparison_shows_na() -> None:
    out = text(lambda c: print_variant_comparison(c, make(n=1)))
    assert "? insufficient data" in out and "n/a" in out
