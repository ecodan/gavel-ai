"""
Gate step for the OneShot workflow.

Evaluates CI gates after the report is written. A failed gate is a quality outcome, not a
step error: the step records it on ``run_ctx.gate_report`` (and in ``gates.json``) and
only raises for unexpected internal errors. The CLI maps a failing report to exit code 3.
"""

import json
import logging
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from gavel_ai.core.baselines import display_run_id, resolve_baseline
from gavel_ai.core.compare import CompareResult, compare_runs, write_compare_artifacts
from gavel_ai.core.contexts import RunContext
from gavel_ai.core.gates import GateReport, evaluate_gates
from gavel_ai.core.run_stats import RUN_STATS_FILE, RunStats
from gavel_ai.core.steps.base import Step, StepPhase
from gavel_ai.models.config import EvalConfig, GateRule, GatesConfig
from gavel_ai.storage.utils import atomic_write_text

GATES_FILE = "gates.json"


class GateStep(Step):
    """Evaluate configured (and CLI) gates and write ``gates.json``."""

    def __init__(self, logger: logging.Logger, extra_rules: Sequence[GateRule] = ()):
        super().__init__(logger)
        self.extra_rules: List[GateRule] = list(extra_rules)

    @property
    def phase(self) -> StepPhase:
        return StepPhase.GATING

    @staticmethod
    def _load_stats(run_dir: Path) -> Optional[RunStats]:
        stats_file: Path = run_dir / RUN_STATS_FILE
        if not stats_file.exists():
            return None
        try:
            return RunStats.model_validate_json(stats_file.read_text(encoding="utf-8"))
        except ValueError:
            return None

    def _compare(
        self, context: RunContext, eval_config: EvalConfig, spec: str
    ) -> Tuple[Optional[CompareResult], Optional[Path]]:
        """Resolve the baseline and compare; ``(None, None)`` when there is no baseline."""
        eval_dir: Path = context.eval_context.eval_dir
        baseline_dir: Optional[Path] = resolve_baseline(eval_dir, spec, context.run_id)
        if baseline_dir is None:
            return None, None
        try:
            result = compare_runs(
                baseline_dir, context.run_dir, eval_config.stats, baseline_spec=spec,
                eval_name=eval_config.eval_name,
            )
            write_compare_artifacts(result, context.run_dir)
            return result, baseline_dir
        except Exception as e:  # noqa: BLE001 - gates fail closed; details go to the log
            self.logger.error(f"Baseline comparison failed: {e}", exc_info=True)
            context.run_logger.error(f"Baseline comparison failed: {e}", exc_info=True)
            return None, baseline_dir

    async def execute(self, context: RunContext) -> None:
        eval_config: EvalConfig = context.eval_context.eval_config.read()
        gates: GatesConfig = eval_config.gates or GatesConfig()
        rules: List[GateRule] = [*gates.rules, *self.extra_rules]
        run_stats: Optional[RunStats] = self._load_stats(context.run_dir)

        compare: Optional[CompareResult] = None
        baseline_dir: Optional[Path] = None
        needs_baseline: bool = any(r.max_regression is not None for r in rules)
        if needs_baseline:
            compare, baseline_dir = self._compare(context, eval_config, gates.baseline)
        report: GateReport = evaluate_gates(
            rules,
            run_stats,
            compare,
            run_id=context.run_id,
            baseline_run=display_run_id(baseline_dir) if baseline_dir else None,
            baseline_missing=needs_baseline and baseline_dir is None,
            on_missing_baseline=gates.on_missing_baseline,
            alpha=eval_config.stats.alpha,
            max_error_rate=gates.max_error_rate,
        )
        atomic_write_text(
            context.run_dir / GATES_FILE, json.dumps(report.model_dump(mode="json"), indent=2)
        )
        context.gate_report = report
        failed: int = report.count("fail")
        self.logger.info(
            f"Gates: {report.count('pass')} passed, {failed} failed, {report.count('skip')} skipped"
        )
