"""variant-overrides P1 end to end: validation before execution, the variants.json snapshot,
config_hash coverage, and id-based readers (stats, compare, report) on real run directories.

Inline variants do not execute until P2, so reader tests use fixture runs whose snapshot is
rewritten to hold inline variants.
"""

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from gavel_ai.core.compare import CompareResult, compare_runs
from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext
from gavel_ai.core.run_stats import RunStats, load_or_compute_run_stats
from gavel_ai.core.steps.report_runner import ReportRunnerStep
from gavel_ai.core.variants import variant_ids_from_snapshot
from gavel_ai.core.workflows.oneshot import OneShotWorkflow, ProcessorError
from gavel_ai.models.config import StatsConfig
from gavel_ai.models.runtime import OutputRecord
from gavel_ai.reporters.report_input import ReportInput, build_report_input
from gavel_ai.storage.utils import compute_config_hash

pytestmark = pytest.mark.integration

LOGGER: logging.Logger = logging.getLogger("test_variant_resolver_e2e")
FIXTURE_EVAL: Path = Path(__file__).resolve().parents[1] / "fixtures" / "eval_root" / "support-bot"

MODEL: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-test",
    "model_parameters": {"temperature": 0.5, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-very-secret"},
}


# --------------------------------------------------------------------------- validation


async def test_invalid_override_fails_before_any_model_call(eval_builder: Any, fake_llm: Any) -> None:
    fx = eval_builder(
        models={"m": dict(MODEL)},
        variants=["m", {"id": "hot", "model": "m", "set": {"model_parameters.temprature": 1.0}}],
    )
    workflow: OneShotWorkflow = OneShotWorkflow(fx.eval_context(), LOGGER)
    with pytest.raises(ProcessorError, match="Step validation failed") as info:
        await workflow.execute()
    assert 'set "model_parameters.temprature"' in str(info.value.__cause__)
    assert fake_llm.model_defs == []  # no provider agent was ever created
    run_ctx: LocalRunContext = workflow.run_ctx  # type: ignore[assignment]
    raw: Path = run_ctx.run_dir / "results_raw.jsonl"
    assert not raw.exists() or raw.read_text(encoding="utf-8").strip() == ""
    assert not (run_ctx.run_dir / ".config" / "variants.json").exists()


# --------------------------------------------------------------------------- snapshot


def _inline_eval(eval_builder: Any, temperature: float, name: str = "test-eval") -> Any:
    return eval_builder(
        name=name,
        models={"m": dict(MODEL)},
        agents={"a": {"model_id": "m", "prompt": "default:v1", "model_parameters": {"seed": 3}}},
        variants=[
            "m",
            {"id": "hot", "agent": "a", "set": {"model_parameters.temperature": temperature}},
        ],
    )


def test_variants_snapshot_matches_schema_and_omits_auth(eval_builder: Any) -> None:
    fx = _inline_eval(eval_builder, 0.9)
    run_ctx: LocalRunContext = fx.run_context(snapshot=True)
    config_dir: Path = run_ctx.run_dir / ".config"

    doc: Dict[str, Any] = json.loads((config_dir / "variants.json").read_text(encoding="utf-8"))
    assert doc == {
        "schema_version": 1,
        "variants": [
            {
                "id": "m",
                "kind": "string",
                "base": {"model": "m"},
                "set": {},
                "resolved": {
                    "model": "m",
                    "model_version": "claude-test",
                    "model_parameters": {"temperature": 0.5, "max_tokens": 64},
                    "prompt": "default:latest",
                },
            },
            {
                "id": "hot",
                "kind": "inline",
                "base": {"agent": "a"},
                "set": {"model_parameters.temperature": 0.9},
                "resolved": {
                    "model": "m",
                    "model_version": "claude-test",
                    "model_parameters": {"temperature": 0.9, "max_tokens": 64, "seed": 3},
                    "prompt": "default:latest",
                },
            },
        ],
    }
    text: str = (config_dir / "variants.json").read_text(encoding="utf-8")
    assert "provider_auth" not in text and "sk-very-secret" not in text

    # eval_config.json keeps inline variants as objects, written with "set".
    snapshot: Dict[str, Any] = json.loads((config_dir / "eval_config.json").read_text(encoding="utf-8"))
    assert snapshot["variants"][0] == "m"
    assert snapshot["variants"][1]["id"] == "hot"
    assert snapshot["variants"][1]["set"] == {"model_parameters.temperature": 0.9}
    assert variant_ids_from_snapshot(run_ctx.run_dir) == ["m", "hot"]


async def _manifest_hash(fx: Any) -> str:
    run_ctx: LocalRunContext = fx.run_context(snapshot=True)
    run_ctx.processor_results = [
        OutputRecord(
            test_subject="default",
            variant_id="m",
            scenario_id="s1",
            processor_output="out",
            timing_ms=1,
            tokens_prompt=0,
            tokens_completion=0,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
    ]
    run_ctx.evaluation_results = []
    await ReportRunnerStep(LOGGER).execute(run_ctx)
    manifest: Dict[str, Any] = json.loads((run_ctx.run_dir / "manifest.json").read_text())
    config_dir: Path = run_ctx.run_dir / ".config"
    expected: str = compute_config_hash(
        {
            "agents": config_dir / "agents.json",
            "eval_config": config_dir / "eval_config.json",
            "scenarios": config_dir / "scenarios.json",
            "variants": config_dir / "variants.json",
        }
    )
    assert manifest["config_hash"] == expected
    assert manifest["variant_count"] == 2
    return str(manifest["config_hash"])


async def test_config_hash_covers_variants_and_changes_with_an_override(eval_builder: Any) -> None:
    first: str = await _manifest_hash(_inline_eval(eval_builder, 0.9, name="eval-a"))
    second: str = await _manifest_hash(_inline_eval(eval_builder, 1.1, name="eval-b"))
    assert first != second


# --------------------------------------------------------------------------- readers


def _copy_eval(tmp_path: Path) -> Path:
    eval_dir: Path = tmp_path / "support-bot"
    shutil.copytree(FIXTURE_EVAL, eval_dir)
    return eval_dir


def _rewrite_variants(config_file: Path, variants: List[Any]) -> None:
    data: Dict[str, Any] = json.loads(config_file.read_text(encoding="utf-8"))
    data["variants"] = variants
    config_file.write_text(json.dumps(data), encoding="utf-8")


# The fixture eval's agents.json defines no models, so the inline entries' bases only need to
# parse; readers never resolve them.
INLINE_VARIANTS: List[Any] = [
    {"id": "sonnet", "model": "sonnet", "set": {"model_parameters.temperature": 0.9}},
    "haiku",
]


@pytest.mark.parametrize(
    "run_name", ["run-20260101-000001", "run-20260101-000002", "run-20260102-000001"]
)
def test_fixture_runs_read_as_before(tmp_path: Path, run_name: str) -> None:
    """Snapshot order for pre-existing runs is exactly the old str(v) reading."""
    run_dir: Path = _copy_eval(tmp_path) / "runs" / run_name
    raw: List[Any] = json.loads((run_dir / ".config" / "eval_config.json").read_text())["variants"]
    assert variant_ids_from_snapshot(run_dir) == [str(v) for v in raw]
    implicit: RunStats = load_or_compute_run_stats(run_dir, StatsConfig(), write=False, log=LOGGER)
    explicit: RunStats = load_or_compute_run_stats(
        run_dir, StatsConfig(), write=False, variants=[str(v) for v in raw], log=LOGGER
    )
    assert implicit.model_dump() == explicit.model_dump()


def test_stats_compare_and_report_use_inline_ids(tmp_path: Path) -> None:
    eval_dir: Path = _copy_eval(tmp_path)
    baseline: Path = eval_dir / "runs" / "run-20260102-000001"
    candidate: Path = eval_dir / "runs" / "run-20260102-000002"
    shutil.copytree(baseline, candidate)
    _rewrite_variants(candidate / ".config" / "eval_config.json", INLINE_VARIANTS)
    _rewrite_variants(eval_dir / "config" / "eval_config.json", INLINE_VARIANTS)

    # Stats: snapshot order (sonnet first) and the first variant as the reference.
    stats: RunStats = load_or_compute_run_stats(candidate, StatsConfig(), write=False, log=LOGGER)
    assert [v.variant_id for v in stats.variants] == ["sonnet", "haiku"]
    assert {(c.baseline_variant, c.candidate_variant) for c in stats.comparisons} == {
        ("sonnet", "haiku")
    }

    # Compare: candidate variants matched to the string-variant baseline by id.
    result: CompareResult = compare_runs(baseline, candidate, StatsConfig(), eval_name="support-bot")
    assert result.unmatched_variants == {"baseline": [], "candidate": []}
    assert [c.candidate_variant for c in result.comparisons][:1] == ["sonnet"]
    assert {c.candidate_variant for c in result.comparisons} == {"sonnet", "haiku"}

    # Report: live config with inline variants; statistics follow the id order.
    eval_ctx: LocalFileSystemEvalContext = LocalFileSystemEvalContext(
        "support-bot", eval_root=tmp_path
    )
    report: ReportInput = build_report_input(candidate, eval_ctx, log=LOGGER)
    assert report.metadata["variant_count"] == 2
    assert report.run_stats is not None
    assert [v.variant_id for v in report.run_stats.variants] == ["sonnet", "haiku"]
