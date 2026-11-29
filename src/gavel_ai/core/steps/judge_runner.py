"""
Judge runner step for OneShot workflow.

Responsibilities:
- Extract judges from eval_config.test_subjects[]
- Resolve judge model IDs in agents_config
- Execute JudgeExecutor.execute_batch() per variant group (LLM judges)
- Execute DeterministicMetric per record (deterministic judges)
- Route external-protocol judges through ExternalHttpProcessor/ScriptInputProcessor
- Store evaluation_results, deterministic_metrics, external_judged_records in context

Per Tech Spec 3.9: Extracted from run() lines 247-318.
"""

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from gavel_ai.core.contexts import RunContext
from gavel_ai.core.exceptions import ConfigError, RunPolicyError
from gavel_ai.core.issue_classifier import ExternalOutcome, classify_external_outcome
from gavel_ai.core.judge_specs import build_judge_specs
from gavel_ai.core.steps.base import Step, StepPhase
from gavel_ai.judges._preflight import (  # noqa: F401  (re-exported for existing callers)
    resolve_scenario_field as _resolve_scenario_field,
)
from gavel_ai.judges._preflight import (  # noqa: F401
    validate_geval_expected_output as _validate_geval_expected_output,
)
from gavel_ai.judges.deterministic_metric import DeterministicMetric
from gavel_ai.judges.judge_executor import JudgeExecutor
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import JudgeConfig, ScenarioFieldMapping
from gavel_ai.models.runtime import (
    DeterministicRunResult,
    ExternalJudgeRequest,
    JudgedRecord,
    OutputRecord,
    ProcessorConfig,
    ProcessorResult,
    RemoteSystemInput,
    Scenario,
    ScriptSystemInput,
)
from gavel_ai.processors.external_http_processor import ExternalHttpProcessor
from gavel_ai.processors.script_processor import ScriptInputProcessor
from gavel_ai.telemetry import get_current_run_id


def _render_judge_template(template: str, context: dict) -> str:
    """Replace {{key}} placeholders with values from context; unknown keys pass through."""
    result: str = template
    for key, value in context.items():
        result = result.replace(f"{{{{{key}}}}}", str(value))
    return result


def _build_render_context(scenario: Scenario) -> dict:
    """Build template render context from scenario input and metadata."""
    context: dict = {}
    if isinstance(scenario.input, dict):
        context.update(scenario.input)
    elif isinstance(scenario.input, str):
        context["input"] = scenario.input
    if scenario.metadata:
        context.update(scenario.metadata)
    return context


def _load_markdown_judge_config(markdown_path_str: str, eval_dir: Path) -> dict:
    """
    Load judge config from a Markdown file within eval_dir.

    Parses ## Criteria, ## Evaluation Steps, ## Threshold, ## Guidelines sections.
    Missing sections are silently absent from the returned dict.

    Raises:
        ConfigError: If the resolved path is outside eval_dir (path traversal).
        ConfigError: If the file does not exist.
    """
    resolved: Path = (eval_dir / markdown_path_str).resolve()
    eval_dir_resolved: Path = eval_dir.resolve()
    if not str(resolved).startswith(str(eval_dir_resolved)):
        raise ConfigError(
            f"markdown_path '{markdown_path_str}' resolves outside eval_dir '{eval_dir}' - "
            "Path traversal not allowed"
        )
    if not resolved.exists():
        raise ConfigError(
            f"markdown_path file not found: '{resolved}' - "
            "Verify the path is relative to the eval directory"
        )

    text: str = resolved.read_text(encoding="utf-8")
    result: dict = {}

    sections = re.split(r"^##\s+", text, flags=re.MULTILINE)
    for section in sections:
        if not section.strip():
            continue
        lines = section.splitlines()
        heading = lines[0].strip()
        body = "\n".join(lines[1:]).strip()

        if heading == "Criteria":
            result["criteria"] = body
        elif heading == "Evaluation Steps":
            steps = [line.strip().lstrip("-* ").strip() for line in body.splitlines() if line.strip()]
            result["evaluation_steps"] = steps
        elif heading == "Threshold":
            try:
                result["threshold"] = float(body.strip())
            except ValueError:
                pass
        elif heading == "Guidelines":
            result["guidelines"] = body

    return result


def _build_judge_criteria(judge_config: Any) -> str:
    """Extract and normalise the rendered judge criteria string.

    Falls back to an empty string so callers always receive a str.
    """
    if judge_config.criteria:
        return str(judge_config.criteria)
    if judge_config.config and "criteria" in judge_config.config:
        return str(judge_config.config["criteria"])
    return ""


async def _execute_external_judge(
    judge_config: Any,
    record: OutputRecord,
    scenario: Scenario,
    logger: logging.Logger,
) -> JudgedRecord:
    """Delegate a single scoring invocation to an external judge system.

    Constructs an ExternalJudgeRequest, routes it through the appropriate
    transport (http or script), parses the response envelope, and returns a
    JudgedRecord with judge_id / score / reasoning / error / metadata["trace_id"].

    The abort_on_exec_failure / abort_on_process_error flags on judge_config
    control whether a RunPolicyError is raised for non-OK outcomes, mirroring
    the identical flags on TestSubject for task execution.
    """
    trace_id: Optional[str] = get_current_run_id()
    judge_id: str = judge_config.system_id or judge_config.name
    timestamp: str = datetime.now(timezone.utc).isoformat()
    judge_cfg: Dict[str, Any] = dict(judge_config.config or {})
    adapter: str = judge_config.adapter or "gavel"

    criteria: str = _build_judge_criteria(judge_config)

    request_payload: Dict[str, Any] = ExternalJudgeRequest(
        scenario_id=record.scenario_id,
        processor_output=record.processor_output[:32768],  # 32 KB cap
        criteria=criteria,
        expected_behavior=scenario.expected_behavior,
        custom_config=judge_cfg,
        trace_id=trace_id,
        metadata={},
    ).model_dump(exclude_none=False)

    proc_config = ProcessorConfig(
        processor_type="external",
        timeout_seconds=int(judge_cfg.get("timeout", 60)),
    )

    processor_result: ProcessorResult

    if judge_config.protocol == "http":
        endpoint: str = judge_cfg.get("endpoint", "")
        method: str = judge_cfg.get("method", "POST")
        headers: Dict[str, str] = judge_cfg.get("headers", {})
        auth: Optional[Dict[str, str]] = judge_cfg.get("auth")
        trace_header: str = judge_cfg.get("trace_header", "X-Gavel-Trace-Id")

        remote_input = RemoteSystemInput(
            id=record.scenario_id,
            endpoint=endpoint,
            method=method,
            headers=headers,
            body=request_payload,
            auth=auth,
        )
        http_processor = ExternalHttpProcessor(
            proc_config,
            abort_on_exec_failure=judge_config.abort_on_exec_failure,
            abort_on_process_error=judge_config.abort_on_process_error,
            trace_header=trace_header,
            adapter=adapter,
        )
        processor_result = await http_processor.process([remote_input])

    elif judge_config.protocol == "script":
        command: List[str] = judge_cfg.get("command", [])
        working_dir: Optional[str] = judge_cfg.get("working_dir")
        request_filename: str = judge_cfg.get("request_filename", "request.json")
        response_filename: str = judge_cfg.get("response_filename", "response.json")

        script_input = ScriptSystemInput(
            id=record.scenario_id,
            command=command,
            working_dir=working_dir,
            request_payload=request_payload,
            request_filename=request_filename,
            response_filename=response_filename,
        )
        script_processor = ScriptInputProcessor(
            proc_config,
            abort_on_exec_failure=judge_config.abort_on_exec_failure,
            abort_on_process_error=judge_config.abort_on_process_error,
            adapter=adapter,
        )
        processor_result = await script_processor.process([script_input])
    else:
        raise ConfigError(
            f"External judge '{judge_config.name}' has unsupported protocol "
            f"'{judge_config.protocol}' - expected 'http' or 'script'"
        )

    # Extract external_outcome set by the processor
    outcome: Optional[ExternalOutcome] = None
    raw_outcome = processor_result.metadata.get("external_outcome")
    if raw_outcome is not None:
        try:
            outcome = ExternalOutcome(raw_outcome)
        except ValueError:
            outcome = ExternalOutcome.PROCESS_FAILURE

    # Determine IssueTier and possibly raise RunPolicyError
    tier = classify_external_outcome(
        outcome,
        abort_on_exec_failure=judge_config.abort_on_exec_failure,
        abort_on_process_error=judge_config.abort_on_process_error,
        adapter=adapter,
    )
    if tier == "ERROR" and outcome is not None:
        error_msg: str = (
            f"External judge '{judge_config.name}' outcome classified as {tier}: "
            f"{processor_result.error or 'no detail'}"
        )
        raise RunPolicyError(
            error_msg,
            tier=tier,
            cause=RuntimeError(processor_result.error or "external judge error"),
        )

    # Parse score and reasoning from the response envelope result
    score: float = 0.0
    reasoning: Optional[str] = None
    result_metadata: Dict[str, Any] = {"trace_id": trace_id or ""}

    if processor_result.output:
        try:
            output_data = json.loads(processor_result.output)
            if isinstance(output_data, dict):
                # Support flat {"score": N, "reasoning": "..."} or nested {"result": {...}}
                result_dict: Dict[str, Any] = output_data
                nested = output_data.get("result")
                if isinstance(nested, dict):
                    result_dict = nested
                raw_score = result_dict.get("score")
                if raw_score is not None:
                    score = max(0.0, min(1.0, float(raw_score)))
                reasoning = result_dict.get("reasoning")
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    result_metadata.update({
        k: v for k, v in processor_result.metadata.items()
        if k != "trace_id"
    })
    if trace_id:
        result_metadata["trace_id"] = trace_id

    return JudgedRecord(
        test_subject=record.test_subject,
        variant_id=record.variant_id,
        trial=record.trial,
        scenario_id=record.scenario_id,
        judge_id=judge_id,
        score=score,
        reasoning=reasoning,
        error=processor_result.error,
        timestamp=timestamp,
        metadata=result_metadata,
    )


def get_model_definition(agents_config: dict, model_id: str) -> dict:
    """
    Get model definition from agents config.

    Args:
        agents_config: The agents configuration dict
        model_id: Model ID to look up (can be model name or agent name)

    Returns:
        Model definition dict with model_version, model_family, etc.

    Raises:
        ConfigError: If model not found
    """
    models = agents_config.get("_models", {})

    # Check if it's a direct model name
    if model_id in models:
        return models[model_id]

    # Check if it's an agent name that references a model
    if model_id in agents_config:
        agent = agents_config[model_id]
        referenced_model_id = agent.get("model_id")
        if referenced_model_id and referenced_model_id in models:
            return models[referenced_model_id]

    raise ConfigError(
        f"Model '{model_id}' not found in _models or agents - "
        f"Add '{model_id}' to _models section of agents.json"
    )


_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass
class PreparedJudges:
    """Fully resolved judge configurations, ready to construct and run.

    All config objects are deep copies: the ``JudgeConfig`` objects cached by the
    eval config data source are never mutated.

    Attributes:
        configs: Every judge, in config order, after config_ref / markdown / model
            resolution, reserved-key injection and criteria templating.
        resolved: The same judges *before* criteria templating (the input of the
            ``config_hash`` in ``judge_specs.json``; templating substitutes the first
            scenario's fields, which must not change a judge's identity).
        external: Judges routed to an external system (``protocol`` set).
        per_record: LLM / scorer / plugin judges run through ``JudgeExecutor``.
        deterministic: ``DeterministicMetric`` judges (population level).
        eval_dir: The eval directory injected as ``config["_gavel_eval_dir"]``.
    """

    configs: List[JudgeConfig] = field(default_factory=list)
    resolved: List[JudgeConfig] = field(default_factory=list)
    external: List[JudgeConfig] = field(default_factory=list)
    per_record: List[JudgeConfig] = field(default_factory=list)
    deterministic: List[JudgeConfig] = field(default_factory=list)
    eval_dir: Optional[Path] = None


def _judge_class(judge_type: str) -> Optional[type]:
    """Look up a registered judge class without raising for unknown types."""
    return cast(Optional[type], JudgeRegistry._registry.get(judge_type))


def find_varying_placeholders(
    judge_config: JudgeConfig, scenarios: List[Scenario]
) -> Dict[str, List[str]]:
    """Find ``{{key}}`` placeholders in criteria / evaluation_steps whose value differs by scenario.

    Criteria are templated once per judge (from the first scenario). A placeholder that
    resolves to different values across scenarios would silently score every scenario
    against the first scenario's value.

    Returns:
        Mapping of placeholder key to the field where it appears
        (``"criteria"`` / ``"evaluation_steps[i]"``); empty when nothing varies.
    """
    texts: List[Tuple[str, str]] = []
    if judge_config.criteria:
        texts.append(("criteria", judge_config.criteria))
    for i, step in enumerate(judge_config.evaluation_steps or []):
        texts.append((f"evaluation_steps[{i}]", step))
    contexts: List[dict] = [_build_render_context(s) for s in scenarios]
    varying: Dict[str, List[str]] = {}
    for where, text in texts:
        for key in sorted(set(_PLACEHOLDER_RE.findall(text))):
            values = {str(ctx.get(key)) if key in ctx else None for ctx in contexts}
            if len(values) > 1:
                varying.setdefault(key, []).append(where)
    return varying


def _merge_config_refs(judges: List[JudgeConfig], context: RunContext, logger: logging.Logger) -> None:
    """Merge ``config_ref`` TOML files into each judge's ``config`` (in place)."""
    for judge_config in judges:
        if not judge_config.config_ref:
            continue
        try:
            toml_data = context.eval_context.get_judge_config(judge_config.config_ref)
        except ConfigError as e:
            raise ConfigError(
                f"Judge config file not found: config/judges/{judge_config.config_ref}.toml - "
                "Create the file or remove the config_ref field"
            ) from e
        if judge_config.config is None:
            judge_config.config = {}
        judge_config.config.update(toml_data)
        logger.debug(
            f"Resolved config_ref '{judge_config.config_ref}' for judge '{judge_config.name}'"
        )


def _merge_markdown_configs(
    judges: List[JudgeConfig], eval_dir: Path, logger: logging.Logger
) -> None:
    """Merge ``markdown_path`` sections into each judge's config (in place)."""
    for judge_config in judges:
        if not judge_config.markdown_path:
            continue
        md_data = _load_markdown_judge_config(judge_config.markdown_path, eval_dir)
        if judge_config.config is None:
            judge_config.config = {}
        for key, value in md_data.items():
            if key not in judge_config.config:
                judge_config.config[key] = value
        if "criteria" in md_data and judge_config.criteria is None:
            judge_config.criteria = md_data["criteria"]
        if "evaluation_steps" in md_data and judge_config.evaluation_steps is None:
            judge_config.evaluation_steps = md_data["evaluation_steps"]
        if "threshold" in md_data and judge_config.threshold is None:
            judge_config.threshold = md_data["threshold"]
        logger.debug(
            f"Loaded markdown_path '{judge_config.markdown_path}' for judge '{judge_config.name}'"
        )


def _resolve_judge_models(
    judges: List[JudgeConfig], agents_config: dict, logger: logging.Logger
) -> None:
    """Resolve custom model ids to concrete model versions, family and auth (in place)."""
    for judge_config in judges:
        model_to_resolve = None
        if judge_config.config and "model" in judge_config.config:
            model_to_resolve = judge_config.config["model"]
        elif judge_config.model:
            model_to_resolve = judge_config.model
        if not model_to_resolve:
            continue
        try:
            model_def = get_model_definition(agents_config, model_to_resolve)
        except ConfigError as e:
            logger.error(f"Failed to resolve model for judge '{judge_config.name}': {e}")
            raise
        resolved_model: str = model_def["model_version"]
        judge_config.model = resolved_model
        if judge_config.config:
            judge_config.config["model"] = resolved_model
            judge_config.config["model_family"] = model_def["model_family"]
            provider_auth = model_def.get("provider_auth", {})
            if "api_key" in provider_auth:
                judge_config.config["api_key"] = provider_auth["api_key"]
            if "base_url" in provider_auth:
                judge_config.config["base_url"] = provider_auth["base_url"]
        logger.debug(
            f"Resolved judge '{judge_config.name}' model "
            f"'{model_to_resolve}' to '{resolved_model}'"
        )


def _inject_reserved_keys(
    judges: List[JudgeConfig], eval_dir: Path, field_mapping: Optional[ScenarioFieldMapping]
) -> None:
    """Inject ``_gavel_eval_dir`` (and ``field_mapping``) into every in-process judge.

    External judges are skipped: their config is sent to the remote system as
    ``custom_config`` and a local path has no meaning there.
    """
    for judge_config in judges:
        if judge_config.protocol in ("http", "script"):
            continue
        if judge_config.config is None:
            judge_config.config = {}
        judge_config.config["_gavel_eval_dir"] = str(eval_dir)
        if field_mapping:
            judge_config.config["field_mapping"] = field_mapping.model_dump(exclude_none=True)


def _template_criteria(judges: List[JudgeConfig], scenario: Scenario) -> None:
    """Render ``criteria`` / ``evaluation_steps`` placeholders from one scenario (in place)."""
    render_ctx = _build_render_context(scenario)
    for judge_config in judges:
        if judge_config.criteria:
            judge_config.criteria = _render_judge_template(judge_config.criteria, render_ctx)
            if judge_config.config is None:
                judge_config.config = {}
            judge_config.config["criteria"] = judge_config.criteria
        if judge_config.evaluation_steps:
            judge_config.evaluation_steps = [
                _render_judge_template(step, render_ctx) for step in judge_config.evaluation_steps
            ]
            if judge_config.config is None:
                judge_config.config = {}
            judge_config.config["evaluation_steps"] = judge_config.evaluation_steps


def prepare_judge_configs(
    context: RunContext, *, run_preflight: bool = True
) -> PreparedJudges:
    """Resolve every judge config for a run, without mutating the cached eval config.

    Steps (all on deep copies): ``config_ref`` TOML merge, ``markdown_path`` merge,
    model-id resolution, injection of the reserved ``_gavel_eval_dir`` and
    (when configured) ``field_mapping`` keys into every in-process judge,
    criteria / evaluation-step templating, partition into external / per-record /
    deterministic, and (when ``run_preflight``) the ``preflight(scenarios)`` hook of
    judge classes that define one.

    Raises:
        ConfigError: On missing config files, unresolvable models, or a failing
            preflight (preflight needs the judge constructed, so a constructor error
            is reported as a ConfigError naming the judge).
    """
    logger: logging.Logger = logging.getLogger(__name__)
    eval_config = context.eval_context.eval_config.read()
    agents_config = context.eval_context.agents.read()
    scenarios: List[Scenario] = context.eval_context.scenarios.read()
    eval_dir: Path = context.eval_context.eval_dir

    judges_list: List[JudgeConfig] = [
        judge.model_copy(deep=True)
        for subject in (eval_config.test_subjects or [])
        for judge in (subject.judges or [])
    ]
    prepared = PreparedJudges(eval_dir=eval_dir)
    if not judges_list:
        return prepared

    _merge_config_refs(judges_list, context, logger)
    _merge_markdown_configs(judges_list, eval_dir, logger)
    _resolve_judge_models(judges_list, agents_config, logger)
    _inject_reserved_keys(judges_list, eval_dir, eval_config.scenarios.field_mapping)

    # Snapshot before templating: this is what the judge's identity hash is computed from
    prepared.resolved = [j.model_copy(deep=True) for j in judges_list]

    # LLM judges receive criteria once at construction, so the first scenario provides the
    # values; ValidatorStep rejects placeholders that vary across scenarios.
    if scenarios:
        _template_criteria(judges_list, scenarios[0])

    # Partition into external, per-record (LLM / scorer / plugin) and deterministic
    prepared.configs = judges_list
    for cfg in judges_list:
        if cfg.protocol in ("http", "script"):
            prepared.external.append(cfg)
            continue
        judge_class = _judge_class(cfg.type)
        if judge_class is not None and issubclass(judge_class, DeterministicMetric):
            prepared.deterministic.append(cfg)
        else:
            prepared.per_record.append(cfg)

    if run_preflight:
        run_judge_preflight(prepared, scenarios)
    return prepared


def run_judge_preflight(prepared: PreparedJudges, scenarios: List[Scenario]) -> None:
    """Construct each judge whose class defines ``preflight`` and run the hook.

    Raises:
        ConfigError: When construction or the preflight itself fails.
    """
    for cfg in prepared.configs:
        if cfg.protocol in ("http", "script"):
            continue
        judge_class = _judge_class(cfg.type)
        if judge_class is None or not callable(getattr(judge_class, "preflight", None)):
            continue
        try:
            instance = JudgeRegistry.create(cfg)
        except ConfigError:
            raise
        except Exception as e:
            raise ConfigError(
                f"Judge '{cfg.name}' ({cfg.type}) could not be constructed: {e} - "
                "Check the judge configuration"
            ) from e
        instance.preflight(scenarios)


class JudgeRunnerStep(Step):
    """
    Executes judges on processor results.

    Sets context.evaluation_results with LLM judge evaluations.
    Sets context.deterministic_metrics with deterministic metric results.
    Sets context.external_judged_records with externally-delegated judge results.
    """

    def __init__(self, logger: logging.Logger):
        super().__init__(logger)

    @property
    def phase(self) -> StepPhase:
        return StepPhase.JUDGING

    async def execute(self, context: RunContext) -> None:  # noqa: C901
        """
        Execute judges on processor results, grouped by variant_id.

        Args:
            context: RunContext with processor_results to evaluate

        Raises:
            ConfigError: If judge configuration fails
        """
        eval_config = context.eval_context.eval_config.read()
        scenarios = context.eval_context.scenarios.read()
        processor_results: List[OutputRecord] = context.processor_results

        if processor_results is None:
            raise ConfigError(
                "JudgeRunnerStep requires processor_results - Run ScenarioProcessorStep first"
            )

        test_subject = context.test_subject or "unknown"

        if not any(s.judges for s in (eval_config.test_subjects or [])):
            self.logger.info("No judges configured - skipping judging")
            context.evaluation_results = []
            context.deterministic_metrics = {}
            context.judge_specs = []
            return

        prepared: PreparedJudges = prepare_judge_configs(context)
        context.judge_specs = build_judge_specs(prepared, context.eval_context.eval_dir)
        external_configs = prepared.external
        llm_configs = prepared.per_record
        det_configs = prepared.deterministic

        # Build scenario lookup map
        scenario_map = {s.id: s for s in scenarios}

        # --- Deterministic metrics (one metric instance per variant and config) ---
        deterministic_metrics: Dict[str, Dict[str, DeterministicRunResult]] = {}
        if det_configs:
            variant_ids: List[str] = list(dict.fromkeys(r.variant_id for r in processor_results))
            self.logger.info(
                f"Running {len(det_configs)} deterministic metric(s) on "
                f"{len(processor_results)} records across {len(variant_ids)} variant(s)"
            )
            for variant_id in variant_ids:
                variant_records = [r for r in processor_results if r.variant_id == variant_id]
                per_variant: Dict[str, DeterministicRunResult] = {}
                for det_cfg in det_configs:
                    metric: DeterministicMetric = JudgeRegistry.create(det_cfg)
                    for record in variant_records:
                        scenario = scenario_map.get(record.scenario_id)
                        if scenario is None:
                            self.logger.warning(
                                f"Scenario '{record.scenario_id}' not found for deterministic "
                                f"metric '{det_cfg.name}'"
                            )
                            continue
                        sample = metric.evaluate_sample(
                            record.scenario_id, record.processor_output, scenario
                        )
                        sample.trial = record.trial
                    run_result: DeterministicRunResult = metric.compute()
                    run_result.variant_id = variant_id
                    per_variant[det_cfg.name] = run_result
                    self.logger.info(
                        f"Deterministic metric '{det_cfg.name}' [{variant_id}]: "
                        f"population_score={run_result.population_score}, "
                        f"samples={len(run_result.samples)}"
                    )
                deterministic_metrics[variant_id] = per_variant

        context.deterministic_metrics = deterministic_metrics

        # --- External judges ---
        external_judged_records: List[JudgedRecord] = []
        if external_configs:
            self.logger.info(
                f"Running {len(external_configs)} external judge(s) on "
                f"{len(processor_results)} records"
            )
            for ext_cfg in external_configs:
                for record in processor_results:
                    scenario = scenario_map.get(record.scenario_id)
                    if scenario is None:
                        self.logger.warning(
                            f"Scenario '{record.scenario_id}' not found for external judge "
                            f"'{ext_cfg.name}' - skipping record"
                        )
                        continue
                    judged = await _execute_external_judge(
                        ext_cfg, record, cast(Scenario, scenario), self.logger
                    )
                    external_judged_records.append(judged)
                    self.logger.debug(
                        f"External judge '{ext_cfg.name}' scored scenario "
                        f"'{record.scenario_id}': score={judged.score}"
                    )

        context.external_judged_records = external_judged_records
        if external_judged_records:
            self.logger.info(
                f"External judging complete: {len(external_judged_records)} JudgedRecord(s)"
            )

        # --- LLM judges ---
        if not llm_configs:
            self.logger.info("No LLM judges configured")
            context.evaluation_results = []
            return

        # Group processor results by variant_id
        groups: Dict[str, List[OutputRecord]] = defaultdict(list)
        for record in processor_results:
            groups[record.variant_id].append(record)

        self.logger.info(
            f"Running {len(llm_configs)} LLM judges on {len(processor_results)} records "
            f"across {len(groups)} variant(s)"
        )

        judge_executor = JudgeExecutor(
            judge_configs=llm_configs,
            error_handling="fail_fast",
        )

        all_results = []
        for variant_id, group in groups.items():
            batch = [
                (scenario_map[r.scenario_id], r.processor_output, r.variant_id, r.trial)
                for r in group
            ]
            results = await judge_executor.execute_batch(
                evaluations=batch,
                subject_id=test_subject,
                test_subject=test_subject,
            )
            all_results.extend(results)

        # Convert to dict format for storage
        evaluation_results_dicts: List[Dict[str, Any]] = [
            r.model_dump() if hasattr(r, "model_dump") else r for r in all_results
        ]

        context.evaluation_results = evaluation_results_dicts

        self.logger.info(f"Judging complete: {len(evaluation_results_dicts)} evaluations")
