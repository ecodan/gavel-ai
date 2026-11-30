"""Performance budget for run statistics (hardware-dependent threshold)."""

import time
from typing import List

import numpy as np
import pytest

from gavel_ai.core.judge_specs import JudgeSpec
from gavel_ai.core.run_stats import compute_run_stats
from gavel_ai.core.score_table import ScoreRow, ScoreTable
from gavel_ai.models.config import StatsConfig

pytestmark = [pytest.mark.unit, pytest.mark.slow]


def test_1000_scenarios_3_variants_3_judges_3_trials_under_five_seconds() -> None:
    gen = np.random.default_rng(0)
    variants = ["a", "b", "c"]
    judges = ["j1", "j2", "j3"]
    rows: List[ScoreRow] = []
    difficulty = gen.uniform(0.2, 0.9, 1000)
    for vi, variant in enumerate(variants):
        for judge in judges:
            for s in range(1000):
                for t in range(3):
                    score = float(np.clip(difficulty[s] + 0.02 * vi + gen.normal(0, 0.1), 0, 1))
                    rows.append(ScoreRow(variant, judge, f"s{s:04d}", t, score, False))
    specs = {
        j: JudgeSpec(judge_id=j, type="t", kind="llm", threshold=0.5, higher_is_better=True,
                     config_hash="h")
        for j in judges
    }
    table = ScoreTable("perf", rows, [], 3)

    started = time.perf_counter()
    result = compute_run_stats(table, specs, variants, StatsConfig())
    elapsed = time.perf_counter() - started

    assert len(result.judges) == 9 and len(result.comparisons) == 6
    assert elapsed < 5.0, f"compute_run_stats took {elapsed:.2f}s"
