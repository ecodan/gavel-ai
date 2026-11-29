"""
Report runner step for OneShot workflow.

Responsibilities:
- Write results_judged.jsonl whole and atomically (join on scenario_id, variant_id, trial),
  including external judges
- Write results_deterministic.json and judge_specs.json
- Generate manifest.json with config hash (milestone flags carried over)
- Compute and save run_metadata.json
- Generate report.html via OneShotReporter

Per Tech Spec 3.9: Extracted from run() lines 320-444.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gavel_ai
from gavel_ai.core.contexts import RunContext
from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps.base import (
    DEFAULT_EVAL_ROOT,
    Step,
    StepPhase,
)
from gavel_ai.core.judge_specs import write_judge_specs
from gavel_ai.models.runtime import (
    DeterministicRunResult,
    JudgedRecord,
    OutputRecord,
    ReporterConfig,
)
from gavel_ai.reporters.oneshot_reporter import OneShotReporter
from gavel_ai.storage.utils import atomic_write_text, compute_config_hash
from gavel_ai.telemetry import get_metadata_collector


@dataclass
class RunData:
    """Data object for reporter - holds run metadata and results."""

    metadata: Dict[str, Any] = field(default_factory=dict)
    results: List[Dict[str, Any]] = field(default_factory=list)
    telemetry: Dict[str, Any] = field(default_factory=dict)
    raw_results: List[Dict[str, Any]] = field(default_factory=list)
    deterministic_metrics: Optional[Dict[str, Any]] = None
    scenario_inputs: Dict[str, str] = field(default_factory=dict)


class ReportRunnerStep(Step):
    """
    Exports results and generates reports.

    Sets context.report_content with generated report.
    """

    def __init__(self, logger: logging.Logger):
        """
        Initialize report runner step.

        Args:
            logger: Logger for step execution
        """
        super().__init__(logger)

    @property
    def phase(self) -> StepPhase:
        return StepPhase.REPORTING

    @staticmethod
    def _external_evaluations(
        records: List[JudgedRecord],
    ) -> Dict[Tuple[str, str, int], List[Dict[str, Any]]]:
        """Group external-judge results as ``judges[]`` entries keyed by record identity."""
        grouped: Dict[Tuple[str, str, int], List[Dict[str, Any]]] = {}
        for rec in records:
            grouped.setdefault((rec.scenario_id, rec.variant_id, rec.trial), []).append(
                {
                    "judge_id": rec.judge_id,
                    "score": rec.score,
                    "reasoning": rec.reasoning,
                    "evidence": None,
                    "error": rec.error,
                }
            )
        return grouped

    def _write_judged_results(
        self,
        run_context: RunContext,
        processor_results: List[OutputRecord],
        evaluation_results: List[Dict[str, Any]],
    ) -> None:
        """Write results_judged.jsonl whole and atomically.

        One entry per raw record, joined on ``(scenario_id, variant_id, trial)`` with the
        JudgeExecutor evaluations plus the external judges' results. The file is derived
        data: every judge pass rewrites it, so a re-judge never leaves duplicates.
        """
        eval_by_key: Dict[Tuple[str, str, int], Dict[str, Any]] = {
            (e["scenario_id"], e["variant_id"], int(e.get("trial", 0) or 0)): e
            for e in evaluation_results
        }
        external = self._external_evaluations(
            list(getattr(run_context, "external_judged_records", None) or [])
        )
        self.logger.debug(f"Exporting {len(processor_results)} judged results")
        lines: List[str] = []
        for record in processor_results:
            key = (record.scenario_id, record.variant_id, record.trial)
            judges: List[Dict[str, Any]] = [
                *(eval_by_key.get(key, {}).get("judges", [])),
                *external.get(key, []),
            ]
            entry: Dict[str, Any] = {**record.model_dump(exclude={"metadata"}), "judges": judges}
            lines.append(json.dumps(entry))
        atomic_write_text(
            run_context.run_dir / "results_judged.jsonl", "\n".join(lines) + ("\n" if lines else "")
        )

    def _write_deterministic_results(
        self, run_dir: Path, deterministic_metrics: Optional[Dict[str, Dict[str, Any]]]
    ) -> None:
        """Write results_deterministic.json (variant-major order); always rewritten."""
        results: List[Dict[str, Any]] = []
        for per_variant in (deterministic_metrics or {}).values():
            for result in per_variant.values():
                dumped = (
                    result.model_dump(mode="json")
                    if isinstance(result, DeterministicRunResult)
                    else dict(result)
                )
                results.append(dumped)
        atomic_write_text(
            run_dir / "results_deterministic.json",
            json.dumps({"schema_version": 1, "results": results}, indent=2),
        )

    @staticmethod
    def _carried_milestone_fields(manifest_file: Path) -> Dict[str, Any]:
        """Milestone flags stored by ``oneshot milestone`` in the manifest being replaced."""
        if not manifest_file.exists():
            return {}
        try:
            previous: Dict[str, Any] = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return {
            k: previous[k]
            for k in ("is_milestone", "milestone_comment", "milestone_timestamp")
            if k in previous
        }

    async def execute(self, run_context: RunContext) -> None:
        """
        Export results and generate report.

        Args:
            run_context: RunContext with processor_results and evaluation_results

        Raises:
            ConfigError: If required data is missing
        """
        eval_config = run_context.eval_context.eval_config.read()
        processor_results: List[OutputRecord] = run_context.processor_results
        evaluation_results = run_context.evaluation_results or []

        if processor_results is None:
            raise ConfigError(
                "ReportRunnerStep requires processor_results - Run ScenarioProcessorStep first"
            )

        test_subject: str = run_context.test_subject or "unknown"
        model_variant: str = run_context.model_variant or "unknown"
        run_dir: Path = run_context.run_dir

        self.logger.info("Exporting judged results and generating report")

        self._write_judged_results(run_context, processor_results, evaluation_results)
        self._write_deterministic_results(run_dir, run_context.deterministic_metrics)
        write_judge_specs(run_dir, list(run_context.judge_specs))

        # Get start time from metadata collector for duration calculation
        metadata_collector = get_metadata_collector()
        start_time_epoch = metadata_collector.run_start_time or time.time()

        scenario_count: int = len({r.scenario_id for r in processor_results})

        # Generate manifest.json
        manifest_file = run_dir / "manifest.json"
        try:
            config_files_for_hash: Dict[str, Path] = {
                "agents": run_dir / ".config" / "agents.json",
                "eval_config": run_dir / ".config" / "eval_config.json",
            }

            scenarios_path = run_dir / ".config" / "scenarios.json"
            if scenarios_path.exists():
                config_files_for_hash["scenarios"] = scenarios_path
            else:
                alt_scenarios = (
                    Path(DEFAULT_EVAL_ROOT)
                    / run_context.eval_context.eval_name
                    / "data"
                    / "scenarios.json"
                )
                if alt_scenarios.exists():
                    config_files_for_hash["scenarios"] = alt_scenarios

            config_hash: str = (
                compute_config_hash(config_files_for_hash)
                if len(config_files_for_hash) >= 2
                else "unknown"
            )

            failed_count = sum(1 for pr in processor_results if pr.error is not None)
            status: str = (
                "completed"
                if failed_count == 0
                else "partial"
                if failed_count < len(processor_results)
                else "failed"
            )

            # Count judges from test_subjects
            judge_count = 0
            if eval_config.test_subjects:
                for subject in eval_config.test_subjects:
                    if subject.judges:
                        judge_count += len(subject.judges)

            timestamp = datetime.now(timezone.utc).isoformat()
            manifest_data: Dict[str, Any] = {
                "timestamp": timestamp,
                "run_id": run_context.run_id,
                "eval_name": run_context.eval_context.eval_name,
                "config_hash": config_hash,
                "scenario_count": scenario_count,
                "variant_count": len(eval_config.variants),
                "trials": max((r.trial for r in processor_results), default=0) + 1,
                "gavel_version": gavel_ai.__version__,
                "judge_count": judge_count,
                "processor_type": (
                    "prompt_input"
                    if eval_config.test_subject_type == "local"
                    else "external_http"
                ),
                "status": status,
                "completed_count": len(processor_results) - failed_count,
                "failed_count": failed_count,
                "duration_seconds": time.time() - start_time_epoch,
                **self._carried_milestone_fields(manifest_file),
            }

            atomic_write_text(manifest_file, json.dumps(manifest_data, indent=2))

            self.logger.debug(f"Manifest saved to {manifest_file}")
        except FileNotFoundError as e:
            self.logger.warning(f"Could not compute config hash: {e}")
            timestamp = datetime.now(timezone.utc).isoformat()
            config_hash = "unknown"

        # Record run end and compute metadata
        self.logger.debug("Computing run metadata statistics")
        metadata_collector.record_run_end()
        run_metadata_stats = metadata_collector.compute_statistics(
            run_id=run_context.run_id,
            eval_name=run_context.eval_context.eval_name,
        )

        metadata_file = run_dir / "run_metadata.json"
        with open(metadata_file, "w", encoding="utf-8") as f:
            f.write(run_metadata_stats.model_dump_json(indent=2))

        self.logger.debug(f"Run metadata saved to {metadata_file}")

        # Generate report
        report_path = run_dir / "report.html"
        templates_dir = Path(__file__).parent.parent.parent / "reporters" / "templates"
        reporter_config = ReporterConfig(
            template_path=str(templates_dir),
            output_format="html",
        )
        reporter = OneShotReporter(reporter_config)

        # Build input_source string from scenarios config
        scenarios_cfg = getattr(eval_config, "scenarios", None)
        if scenarios_cfg is not None:
            input_source: str = f"{scenarios_cfg.source} ({scenarios_cfg.name})"
        else:
            input_source = ""

        # Build subject_names from test_subjects prompt_name, falling back to processor results
        subject_names: List[str] = [
            ts.prompt_name
            for ts in (eval_config.test_subjects or [])
            if getattr(ts, "prompt_name", None)
        ]
        if not subject_names:
            seen_subjects: set = set()
            for pr in processor_results:
                subj: str = getattr(pr, "test_subject", None) or "default"
                if subj not in seen_subjects:
                    seen_subjects.add(subj)
                    subject_names.append(subj)

        # Build scenario_inputs lookup: scenario_id → raw input string
        # Used by reporter as authoritative fallback when evaluation_results lack scenario_input
        scenarios_list = run_context.eval_context.scenarios.read()
        scenario_inputs: Dict[str, str] = {
            s.scenario_id: str(s.input) for s in scenarios_list
        }

        run_data = RunData(
            metadata={
                "eval_name": run_context.eval_context.eval_name,
                "timestamp": timestamp,
                "config_hash": config_hash,
                "scenario_count": scenario_count,
                "variant_count": len(eval_config.variants),
                "eval_type": "oneshot",
                "input_source": input_source,
                "subject_names": subject_names,
            },
            results=evaluation_results,
            telemetry={
                "total_duration_seconds": run_metadata_stats.total_duration_seconds,
                "llm_calls": run_metadata_stats.llm_calls.model_dump(),
            },
            raw_results=[r.model_dump() for r in processor_results],
            deterministic_metrics=getattr(run_context, "deterministic_metrics", None),
            scenario_inputs=scenario_inputs,
        )

        self.logger.debug(f"Generating report to {report_path}")
        report_content = await reporter.generate(run_data, "oneshot.html")
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(report_content)

        self.logger.debug(f"Report generated: {report_path}")

        duration: float = time.time() - start_time_epoch
        self.logger.info(f"Report generated in {duration:.2f}s: {report_path}")
