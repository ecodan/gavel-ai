"""
One builder for everything the oneshot report renders.

``build_report_input`` reads a run directory, so ``gavel oneshot run`` (which has just
written the artifacts) and ``gavel oneshot report`` (which only has the directory)
render exactly the same report. It replaces two divergent assemblies of in-memory step
outputs.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from gavel_ai.core.contexts import EvalContext
from gavel_ai.core.judge_specs import JudgeSpec, load_judge_specs
from gavel_ai.core.run_stats import RunStats, load_or_compute_run_stats
from gavel_ai.core.score_table import read_judged_entries
from gavel_ai.models.runtime import DeterministicRunResult

logger = logging.getLogger(__name__)


@dataclass
class ReportInput:
    """Run data consumed by ``OneShotReporter`` (read through ``getattr``)."""

    metadata: Dict[str, Any] = field(default_factory=dict)
    results: List[Dict[str, Any]] = field(default_factory=list)
    telemetry: Dict[str, Any] = field(default_factory=dict)
    raw_results: List[Dict[str, Any]] = field(default_factory=list)
    deterministic_metrics: Optional[Dict[str, Dict[str, DeterministicRunResult]]] = None
    scenario_inputs: Dict[str, str] = field(default_factory=dict)
    judge_specs: Dict[str, JudgeSpec] = field(default_factory=dict)
    run_stats: Optional[RunStats] = None
    run_id: str = "unknown"
    trials: int = 1


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _read_raw(run_dir: Path) -> List[Dict[str, Any]]:
    path = run_dir / "results_raw.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _read_deterministic(run_dir: Path) -> Dict[str, Dict[str, DeterministicRunResult]]:
    """``results_deterministic.json`` as variant -> metric -> result (file order)."""
    nested: Dict[str, Dict[str, DeterministicRunResult]] = {}
    for item in _read_json(run_dir / "results_deterministic.json").get("results", []):
        result = DeterministicRunResult.model_validate(item)
        nested.setdefault(result.variant_id or "", {})[result.metric_name] = result
    return nested


def _load_run_stats(
    run_dir: Path, eval_config: Any, log: logging.Logger
) -> Optional[RunStats]:
    """Statistics for the report; ``None`` (bare means) when they cannot be computed."""
    try:
        return load_or_compute_run_stats(
            run_dir,
            eval_config.stats,
            write=False,
            variants=eval_config.variant_ids(),
            fallback_eval_config=eval_config,
            log=log,
        )
    except Exception:  # noqa: BLE001 - the report still renders without statistics
        log.error(
            f"Could not compute run statistics for {run_dir.name}; "
            "the report shows means without confidence intervals",
            exc_info=True,
        )
        return None


def build_report_input(
    run_dir: Path, eval_ctx: EvalContext, log: Optional[logging.Logger] = None
) -> ReportInput:
    """Assemble the report input for ``run_dir`` from the artifacts on disk.

    Statistics come from ``run_stats.json`` (recomputed when stale).
    Judged entries come from ``results_judged.jsonl``; when a run has not been judged
    (no file) every raw record is listed with no judges, so scenarios and outputs still
    render. The eval config and scenarios come from ``eval_ctx``.
    """
    active_log: logging.Logger = log or logger
    raw: List[Dict[str, Any]] = _read_raw(run_dir)
    judged: List[Dict[str, Any]] = read_judged_entries(run_dir)
    if not judged:
        judged = [{**{k: v for k, v in r.items() if k != "metadata"}, "judges": []} for r in raw]

    manifest: Dict[str, Any] = _read_json(run_dir / "manifest.json")
    run_metadata: Dict[str, Any] = _read_json(run_dir / "run_metadata.json")
    eval_config = eval_ctx.eval_config.read()

    scenarios_cfg = getattr(eval_config, "scenarios", None)
    input_source: str = (
        f"{scenarios_cfg.source} ({scenarios_cfg.name})" if scenarios_cfg is not None else ""
    )
    subject_names: List[str] = [
        ts.prompt_name for ts in (eval_config.test_subjects or []) if getattr(ts, "prompt_name", None)
    ]
    if not subject_names:
        subject_names = list(dict.fromkeys(e.get("test_subject") or "default" for e in judged))

    scenario_inputs: Dict[str, str] = {}
    try:
        scenario_inputs = {s.scenario_id: str(s.input) for s in eval_ctx.scenarios.read()}
    except Exception as e:  # noqa: BLE001 - the report still renders without inputs
        active_log.warning(f"Could not read scenarios for report inputs: {e}")

    distinct_scenarios: int = len({e["scenario_id"] for e in judged})
    trials: int = int(manifest.get("trials") or (max((int(e.get("trial", 0) or 0) for e in judged), default=0) + 1))
    timestamp: str = str(manifest.get("timestamp") or datetime.now(timezone.utc).isoformat())

    metadata: Dict[str, Any] = {
        "eval_name": manifest.get("eval_name") or eval_ctx.eval_name,
        "timestamp": timestamp,
        "config_hash": manifest.get("config_hash", "unknown"),
        "scenario_count": distinct_scenarios,
        "variant_count": len(eval_config.variant_ids()),
        "trials": trials,
        "eval_type": "oneshot",
        "input_source": input_source,
        "subject_names": subject_names,
    }
    telemetry: Dict[str, Any] = {
        "total_duration_seconds": run_metadata.get("total_duration_seconds"),
        "llm_calls": run_metadata.get("llm_calls", {}),
    }
    return ReportInput(
        metadata=metadata,
        results=judged,
        telemetry=telemetry,
        raw_results=raw,
        deterministic_metrics=_read_deterministic(run_dir),
        scenario_inputs=scenario_inputs,
        judge_specs=load_judge_specs(run_dir, eval_config),
        run_stats=_load_run_stats(run_dir, eval_config, active_log),
        run_id=str(manifest.get("run_id") or run_dir.name),
        trials=trials,
    )
