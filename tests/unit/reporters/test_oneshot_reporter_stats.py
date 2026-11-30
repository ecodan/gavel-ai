"""OneShotReporter statistics rendering: CI cells, #comparison, jump bar, trials, other trials."""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from gavel_ai.core.judge_specs import JudgeSpec
from gavel_ai.core.run_stats import RunStats, compute_run_stats
from gavel_ai.core.score_table import ScoreRow, ScoreTable
from gavel_ai.models.config import StatsConfig
from gavel_ai.models.runtime import ReporterConfig
from gavel_ai.reporters.oneshot_reporter import (
    OneShotReporter,
    comparison_row,
    format_p,
    stats_context,
)

pytestmark = pytest.mark.unit

TEMPLATES = Path(__file__).resolve().parents[3] / "src" / "gavel_ai" / "reporters" / "templates"
CFG = StatsConfig(bootstrap_samples=200, population_bootstrap_samples=100, permutation_samples=300)
CI_CELL = re.compile(r"\[\d\.\d\d, \d\.\d\d\] · n \d+")


def spec(judge_id: str, hib: bool = True) -> JudgeSpec:
    return JudgeSpec(judge_id=judge_id, type="t", kind="llm", threshold=0.5,
                     higher_is_better=hib, config_hash="h")


def build(trials: int = 1, n: int = 12, errors: int = 0,
          variants: Optional[List[str]] = None, shift: float = 0.2) -> SimpleNamespace:
    variants = variants or ["a", "b"]
    scenarios = [f"s{i:02d}" for i in range(n)]
    rows: List[ScoreRow] = []
    results: List[Dict[str, Any]] = []
    raw: List[Dict[str, Any]] = []
    for vi, v in enumerate(variants):
        for i, s in enumerate(scenarios):
            for t in range(trials):
                failed = v == variants[-1] and i < errors
                score = None if failed else min(1.0, 0.3 + 0.04 * i + shift * vi + 0.01 * t)
                rows.append(ScoreRow(v, "quality", s, t, score, failed))
                raw.append({"variant_id": v, "scenario_id": s, "trial": t,
                            "error": "boom" if failed else None})
                results.append({
                    "scenario_id": s, "variant_id": v, "trial": t, "test_subject": "p",
                    "processor_output": f"out {s}", "error": "boom" if failed else None,
                    "judges": [] if failed else [
                        {"judge_id": "quality", "score": score, "reasoning": "r", "evidence": None}],
                })
    table = ScoreTable(run_id="run-x", rows=rows, trials=trials)
    run_stats = compute_run_stats(table, {"quality": spec("quality")}, variants, CFG, raw_records=raw)
    return SimpleNamespace(
        run_id="run-x",
        metadata={"eval_name": "e", "scenario_count": n, "trials": trials,
                  "subject_names": ["p"], "input_source": "src"},
        results=results, raw_results=raw, telemetry={}, scenario_inputs={},
        deterministic_metrics=None, run_stats=run_stats, trials=trials,
    )


async def render(run: Any) -> str:
    reporter = OneShotReporter(ReporterConfig(template_path=str(TEMPLATES), output_format="html"))
    return await reporter.generate(run, "oneshot.html")


class TestHelpers:
    def test_format_p(self) -> None:
        assert [format_p(p) for p in (None, 0.0004, 0.0023, 0.41, 1.0)] == [
            "n/a", "<0.001", "0.002", "0.41", "1.00"]

    def test_stats_context_without_stats_is_empty(self) -> None:
        ctx = stats_context(None)
        assert ctx["has_stats"] is False and ctx["comparison_rows"] == [] and ctx["stat_cells"] == {}

    def test_stats_context_cells_errors_and_rows(self) -> None:
        ctx = stats_context(build(errors=3).run_stats)
        assert ctx["has_stats"] and set(ctx["stat_cells"]) == {"a", "b"}
        assert ctx["stat_cells"]["b"]["quality"]["n"] == 9
        assert ctx["variant_errors"] == [{"variant": "b", "n_errors": 3, "n_records": 12, "percent": "25.0"}]
        assert ctx["reference_variant"] == "a" and len(ctx["comparison_rows"]) == 1

    def test_comparison_row_insufficient_shows_na(self) -> None:
        stats: RunStats = build(n=1).run_stats
        row = comparison_row(stats.comparisons[0])
        assert (row["delta"], row["ci"], row["p_adjusted"]) == ("+0.20", "n/a", "n/a")
        assert row["chip_text"] == "? insufficient data" and row["chip_class"] == "insufficient"

    def test_comparison_row_signs_and_chip(self) -> None:
        row = comparison_row(build(shift=-0.2).run_stats.comparisons[0])
        assert row["delta"] == "-0.20" and row["chip_text"] == "▼ regressed"


class TestRendering:
    async def test_summary_cells_show_mean_ci_and_n(self) -> None:
        html = await render(build())
        assert CI_CELL.search(html)
        assert "tabular-nums" in html and "overflow-x" in html
        assert "cluster-bootstrap CI" in html

    async def test_comparison_section_chip_and_jump_bar(self) -> None:
        html = await render(build())
        assert 'id="comparison"' in html and 'class="jump"' in html
        assert 'href="#comparison"' in html
        assert "▲ improved" in html and 'class="chip improved"' in html
        assert "vs a" in html

    async def test_single_variant_has_no_comparison_or_jump_bar(self) -> None:
        html = await render(build(variants=["a"]))
        assert 'id="comparison"' not in html and 'class="jump"' not in html
        assert CI_CELL.search(html)

    async def test_trials_in_header_and_other_trials_block(self) -> None:
        html = await render(build(trials=3))
        assert "<strong>trials:</strong> 3" in html
        assert "2 more trials" in html and "trial 2:" in html and "trial 3:" in html
        assert "across 3 trials" in html

    async def test_single_trial_has_neither(self) -> None:
        html = await render(build(trials=1))
        assert "<strong>trials:</strong>" not in html and "more trial" not in html

    async def test_two_trials_uses_singular(self) -> None:
        assert "1 more trial<" in await render(build(trials=2))

    async def test_error_counts_are_reported(self) -> None:
        html = await render(build(errors=3))
        assert "b: 3 of 12 records errored (25.0%) and are excluded from scores." in html
        assert "n 9" in html

    async def test_without_stats_falls_back_to_bare_means(self) -> None:
        run = build()
        run.run_stats = None
        html = await render(run)
        assert not CI_CELL.search(html) and 'id="comparison"' not in html
        assert "LLM &amp; Scorer Judges" in html
