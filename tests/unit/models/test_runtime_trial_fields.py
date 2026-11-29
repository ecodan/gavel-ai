"""Old-shape JSON (written before trials / model_version) must still validate."""

import pytest

from gavel_ai.models.runtime import (
    DeterministicRunResult,
    EvaluationResult,
    JudgedRecord,
    JudgeEvaluation,
    OutputRecord,
    PerSampleDeterministicResult,
)


@pytest.mark.unit
def test_old_output_record_defaults() -> None:
    rec = OutputRecord.model_validate(
        {
            "test_subject": "p", "variant_id": "claude-3", "scenario_id": "s1",
            "processor_output": "x", "timing_ms": 1, "tokens_prompt": 1,
            "tokens_completion": 1, "timestamp": "2026-01-01T00:00:00+00:00",
        }
    )
    assert rec.trial == 0 and rec.model_version is None


@pytest.mark.unit
def test_old_judged_and_evaluation_defaults() -> None:
    judged = JudgedRecord.model_validate(
        {"test_subject": "p", "variant_id": "v", "scenario_id": "s", "judge_id": "j",
         "score": 0.5, "timestamp": "t"}
    )
    assert judged.trial == 0
    ev = EvaluationResult.model_validate(
        {"scenario_id": "s", "variant_id": "v", "subject_id": "p", "scenario_input": "i",
         "processor_output": "o", "timestamp": "t"}
    )
    assert ev.trial == 0
    assert JudgeEvaluation(judge_id="j", score=1.0).error is None


@pytest.mark.unit
def test_old_deterministic_defaults() -> None:
    sample = PerSampleDeterministicResult.model_validate({"scenario_id": "s"})
    assert sample.trial == 0 and sample.probability is None
    res = DeterministicRunResult.model_validate(
        {"metric_name": "m", "judge_type": "classifier", "report_metric": "accuracy"}
    )
    assert res.variant_id is None and res.higher_is_better is True and res.details is None
