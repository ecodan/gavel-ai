"""
Scenario processor step for OneShot workflow.

Responsibilities:
- Instantiate processor (PromptInputProcessor or ExternalHttpProcessor)
- Load prompt templates and render them with scenario variables
- Convert scenarios to PromptInput[] (local) or RemoteSystemInput[] (external+http)
- Execute via Executor with parallelism/error handling
- Store processor_results in context

Per Tech Spec 3.9: Extracted from run() lines 173-244.
Phase 2: Template rendering added to fix prompt loading bug.
"""

import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Union, cast

from gavel_ai.core.contexts import RunContext
from gavel_ai.core.exceptions import ConfigError, ProcessorError, RunPolicyError
from gavel_ai.core.executor import Executor
from gavel_ai.core.issue_classifier import classify_message
from gavel_ai.core.steps.base import Step, StepPhase
from gavel_ai.core.variants import (
    LocalVariant,
    ResolvedVariant,
    describe_variant,
    resolve_variants,
)
from gavel_ai.models.config import AsyncConfig, ErrorPolicy, EvalConfig, TestSubject, get_trials
from gavel_ai.models.runtime import (
    Input,
    OutputRecord,
    ProcessorConfig,
    ProcessorResult,
    PromptInput,
    RemoteSystemInput,
    ScriptSystemInput,
)
from gavel_ai.processors.base import InputProcessor
from gavel_ai.processors.external_http_processor import ExternalHttpProcessor
from gavel_ai.processors.prompt_processor import PromptInputProcessor
from gavel_ai.processors.script_processor import ScriptInputProcessor


def build_http_inputs(config: Dict[str, Any], scenarios: List[Any]) -> List[Input]:
    """One ``RemoteSystemInput`` per scenario from a resolved http subject config.

    ``custom_config`` in each body is ``config`` itself: the variant's resolved config,
    which for a string variant is the base ``test_subjects[0].config``.

    Raises:
        ConfigError: If ``config.endpoint`` is missing.
    """
    endpoint: Any = config.get("endpoint")
    if not endpoint:
        raise ConfigError(
            "TestSubject.config.endpoint is required for protocol='http' - "
            "Add endpoint to test_subjects[0].config in eval_config.json"
        )
    method: str = str(config.get("method", "POST"))
    base_headers: Dict[str, str] = dict(config.get("headers") or {})
    auth: Any = config.get("auth")
    inputs: List[Input] = []
    for scenario in scenarios:
        # Body must satisfy ExternalTaskRequest (scaffolds validate against it):
        # scenario_input and rendered_prompt are required fields.
        body: Dict[str, Any] = {
            "scenario_id": scenario.id,
            "scenario_input": scenario.input,
            "rendered_prompt": str(scenario.input),
            "custom_config": config,
        }
        if scenario.metadata:
            body["metadata"] = scenario.metadata
        inputs.append(
            RemoteSystemInput(
                id=scenario.id,
                endpoint=endpoint,
                method=method,
                headers=base_headers,
                body=body,
                auth=auth,
            )
        )
    return inputs


def build_script_inputs(config: Dict[str, Any], scenarios: List[Any]) -> List[Input]:
    """One ``ScriptSystemInput`` per scenario from a resolved script subject config.

    ``config.env`` (names to string values) is merged over the parent environment by the
    script processor; ``custom_config`` in each payload is ``config`` itself.

    Raises:
        ConfigError: If ``config.command`` is not a non-empty list, or ``config.env`` is
            not a map of names to string values.
    """
    command: Any = config.get("command")
    if not command or not isinstance(command, list):
        raise ConfigError(
            "TestSubject.config.command is required and must be a list for protocol='script' - "
            "Add command to test_subjects[0].config in eval_config.json"
        )
    env: Any = config.get("env") or {}
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ConfigError(
            "TestSubject.config.env must map names to string values for protocol='script' - "
            "Quote every value in test_subjects[0].config.env in eval_config.json"
        )
    request_filename: str = str(config.get("request_filename", "request.json"))
    response_filename: str = str(config.get("response_filename", "response.json"))
    inputs: List[Input] = []
    for scenario in scenarios:
        # request_payload must satisfy ExternalTaskRequest (scaffolds validate
        # against it): scenario_input and rendered_prompt are required fields.
        request_payload: Dict[str, Any] = {
            "scenario_id": scenario.id,
            "scenario_input": scenario.input,
            "rendered_prompt": str(scenario.input),
            "custom_config": config,
        }
        if scenario.metadata:
            request_payload["metadata"] = scenario.metadata
        inputs.append(
            ScriptSystemInput(
                id=scenario.id,
                command=[str(c) for c in command],
                working_dir=None,
                request_payload=request_payload,
                request_filename=request_filename,
                response_filename=response_filename,
                env=dict(env),
            )
        )
    return inputs


def script_timeout(config: Dict[str, Any], default: Union[int, float]) -> Union[int, float]:
    """Seconds a script subprocess may run: ``config.timeout`` when set, else ``default``.

    Raises:
        ConfigError: If ``config.timeout`` is set but is not a positive number.
    """
    timeout: Any = config.get("timeout")
    if timeout is None:
        return default
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0:
        return timeout
    raise ConfigError(
        "TestSubject.config.timeout must be a positive number of seconds for "
        "protocol='script' - Fix test_subjects[0].config.timeout in eval_config.json"
    )


def _stamp_variant(inputs: List[Input], variant_id: str) -> List[Input]:
    """Return copies of external inputs whose request metadata carries ``variant_id``.

    Lets a single external system under test (script or http) tell which variant a
    request is for, so one run can compare engines. Gavel's value overrides any
    ``variant_id`` a scenario's own metadata may define. Other input types pass through.
    """
    stamped: List[Input] = []
    for item in inputs:
        if isinstance(item, RemoteSystemInput):
            body: Dict[str, Any] = dict(item.body or {})
            body["metadata"] = {**(body.get("metadata") or {}), "variant_id": variant_id}
            stamped.append(item.model_copy(update={"body": body}))
        elif isinstance(item, ScriptSystemInput):
            payload: Dict[str, Any] = dict(item.request_payload)
            payload["metadata"] = {**(payload.get("metadata") or {}), "variant_id": variant_id}
            stamped.append(item.model_copy(update={"request_payload": payload}))
        else:
            stamped.append(item)
    return stamped


def _make_output_record(
    proc_result: ProcessorResult,
    input_item: Input,
    test_subject: str,
    variant_id: str,
    model_version: Optional[str] = None,
    trial: int = 0,
) -> OutputRecord:
    """Convert a ProcessorResult to an OutputRecord.

    Args:
        proc_result: Raw processor output
        input_item: The PromptInput that was processed (carries scenario_id)
        test_subject: Prompt/system under test name
        variant_id: Configured variant key (entry of eval_config.variants)
        model_version: Model version string the variant resolved to
        trial: Zero-based trial index

    Returns:
        OutputRecord ready for storage and downstream steps
    """
    metadata = proc_result.metadata or {}
    tokens_info = metadata.get("tokens") or {}
    return OutputRecord(
        test_subject=test_subject,
        variant_id=variant_id,
        model_version=model_version,
        trial=trial,
        scenario_id=input_item.id,
        processor_output=str(proc_result.output),
        timing_ms=int(metadata.get("total_latency_ms", metadata.get("latency_ms", 0))),
        tokens_prompt=int(tokens_info.get("prompt", 0) if isinstance(tokens_info, dict) else 0),
        tokens_completion=int(
            tokens_info.get("completion", 0) if isinstance(tokens_info, dict) else 0
        ),
        error=proc_result.error,
        metadata=metadata,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


class ScenarioProcessorStep(Step):
    """
    Executes scenarios through the appropriate processor.

    Phase 2 (Template Rendering): Loads prompt templates, renders with scenario variables,
    creates PromptInput with rendered prompts.

    Sets context.processor_results with execution results.
    Sets context.test_subject and context.model_variant for downstream steps.
    """

    def __init__(self, logger: logging.Logger):
        super().__init__(logger)

    @property
    def phase(self) -> StepPhase:
        return StepPhase.SCENARIO_PROCESSING

    def _validate_prompt_placeholders(
        self, template_text: str, scenarios: List[Any], prompt_ref: str
    ) -> None:
        """Validate that every {{var}} placeholder in the template resolves from scenario fields.

        Raises:
            ConfigError: If any placeholder has no corresponding field in any scenario.
        """
        placeholders: Set[str] = set(re.findall(r"\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}", template_text))
        if not placeholders:
            raise ConfigError(
                f"Prompt template '{prompt_ref}' contains no {{{{var}}}} placeholders. "
                "Use {{input}} (string scenarios) or {{field}} (dict scenarios) to inject scenario data."
            )

        # Build available keys from the first scenario as representative
        sample = scenarios[0] if scenarios else None
        if sample is None:
            return
        if isinstance(sample.input, dict):
            available: Set[str] = set(sample.input.keys())
        else:
            available = {"input"}
        if sample.metadata:
            available.update(sample.metadata.keys())

        missing = placeholders - available
        if missing:
            raise ConfigError(
                f"Prompt template '{prompt_ref}' references placeholder(s) {sorted(missing)} "
                f"that are not present in scenarios. Available fields: {sorted(available)}"
            )

    def _render_template(self, template_text: str, variables: Dict[str, Any]) -> str:
        """
        Render a prompt template with scenario variables using {{var}} syntax.

        Args:
            template_text: Template string using {{var}} syntax (e.g., "... {{html}}")
            variables: Dict of scenario variables (e.g., {"html": "...", "url": "..."})

        Returns:
            Rendered prompt with variables substituted

        Raises:
            ProcessorError: If a placeholder key is missing from variables
        """
        def _replace(m: "re.Match[str]") -> str:
            key = m.group(1)
            if key not in variables:
                raise ProcessorError(
                    f"Template variable '{{{{{key}}}}}' not found in scenario. "
                    f"Available keys: {sorted(variables.keys())}"
                )
            return str(variables[key])

        return re.sub(r"\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}", _replace, template_text)

    def _render_prompt_inputs(
        self, context: RunContext, prompt_ref: str, scenarios: List[Any]
    ) -> List[Input]:
        """Load ``prompt_ref``, validate its placeholders and render one PromptInput per scenario."""
        self.logger.info(f"Loading prompt template: {prompt_ref}")
        try:
            template_text: str = context.eval_context.get_prompt(prompt_ref)
        except Exception as e:
            raise ConfigError(
                f"Failed to load prompt template '{prompt_ref}': {str(e)}. "
                f"Ensure the template exists in config/prompts/"
            ) from e

        self._validate_prompt_placeholders(template_text, scenarios, prompt_ref)

        inputs: List[Input] = []
        for scenario in scenarios:
            variables: Dict[str, Any]
            if isinstance(scenario.input, dict):
                variables = dict(scenario.input)
            else:
                variables = {"input": str(scenario.input)}
            if scenario.metadata:
                variables = {**variables, **scenario.metadata}

            rendered_prompt: str = self._render_template(template_text, variables)
            inputs.append(
                PromptInput(
                    id=scenario.scenario_id,
                    user=rendered_prompt,
                    system=None,
                    metadata={
                        "scenario_input": scenario.input,
                        "template": prompt_ref,
                        **(scenario.metadata or {}),
                    },
                )
            )

        self.logger.info(f"Created {len(inputs)} PromptInput objects with rendered templates")
        return inputs

    def _resolve(self, context: RunContext, eval_config: EvalConfig) -> List[ResolvedVariant]:
        """Resolve variants with the validator's resolver (ADR-2); never trust a cached result."""
        agents_config: Dict[str, Any] = context.eval_context.agents.read()

        def prompt_exists(prompt_ref: str) -> bool:
            try:
                context.eval_context.get_prompt(prompt_ref)
            except Exception:  # noqa: BLE001 - any lookup failure means "not found"
                return False
            return True

        return resolve_variants(eval_config, agents_config, prompt_exists)

    async def execute(self, context: RunContext) -> None:
        """
        Execute scenarios through processor for all variants.

        Each resolved variant runs with its own configuration: a local variant with its
        model definition and prompt (rendered once per distinct prompt ref), an external
        variant with inputs built from its resolved subject config.

        Args:
            context: RunContext for reading configs and writing results

        Raises:
            ConfigError: If processor configuration fails
        """
        eval_config: EvalConfig = cast(EvalConfig, context.eval_context.eval_config.read())
        scenarios: List[Any] = context.eval_context.scenarios.read()
        async_config: AsyncConfig = eval_config.async_config or AsyncConfig()
        error_policy: ErrorPolicy = eval_config.error_policy
        trials: int = get_trials(eval_config)

        if not eval_config.variants:
            raise ConfigError("No variants configured in eval_config")

        test_subject_config: Optional[TestSubject] = (
            eval_config.test_subjects[0] if eval_config.test_subjects else None
        )
        if not test_subject_config:
            raise ConfigError("No test_subjects configured in eval_config")

        variants: List[ResolvedVariant] = self._resolve(context, eval_config)
        for variant in variants:
            description: str = describe_variant(variant)
            self.logger.info(description)
            context.run_logger.info(description)

        # Determine processor type based on test_subject_type and protocol
        processor_type: str
        if eval_config.test_subject_type == "local":
            processor_type = "prompt_input"
        elif test_subject_config.protocol == "script":
            processor_type = "external_script"
        else:
            processor_type = "external_http"

        # Local inputs depend only on the prompt ref: render once per distinct ref, and
        # validate every ref's placeholders before any variant runs (ADR-4).
        prompt_inputs: Dict[str, List[Input]] = {}
        for variant in variants:
            if isinstance(variant, LocalVariant) and variant.prompt_ref not in prompt_inputs:
                prompt_inputs[variant.prompt_ref] = self._render_prompt_inputs(
                    context, variant.prompt_ref, scenarios
                )

        all_records: List[OutputRecord] = []
        first_test_subject: str = ""

        # Outer loop over all variants
        for variant in variants:
            test_subject: str = variant.label
            model_version: Optional[str] = (
                variant.model_version if isinstance(variant, LocalVariant) else None
            )
            if not first_test_subject:
                first_test_subject = test_subject

            # External inputs are built from this variant's resolved config (ADR-5).
            inputs: List[Input]
            timeout_seconds: Union[int, float] = async_config.task_timeout_seconds
            if isinstance(variant, LocalVariant):
                inputs = prompt_inputs[variant.prompt_ref]
            elif test_subject_config.protocol == "http":
                inputs = build_http_inputs(variant.config, scenarios)
                self.logger.info(
                    f"Created {len(inputs)} RemoteSystemInput objects for external+http"
                )
            elif processor_type == "external_script":
                inputs = build_script_inputs(variant.config, scenarios)
                timeout_seconds = script_timeout(variant.config, timeout_seconds)
                self.logger.info(
                    f"Created {len(inputs)} ScriptSystemInput objects for external+script"
                )
            else:
                inputs = []

            self.logger.info(
                f"Executing variant '{variant.id}' ({processor_type}) "
                f"for {len(scenarios)} scenarios"
            )

            # Create processor config
            processor_config: ProcessorConfig = ProcessorConfig(
                processor_type=processor_type,
                parallelism=async_config.num_workers,
                timeout_seconds=timeout_seconds,
                error_handling="collect_all",
            )

            # Instantiate appropriate processor
            processor: InputProcessor
            if isinstance(variant, LocalVariant):
                processor = PromptInputProcessor(
                    config=processor_config,
                    model_def=variant.model_def,
                )
            elif processor_type == "external_http":
                processor = ExternalHttpProcessor(
                    config=processor_config,
                    abort_on_exec_failure=test_subject_config.abort_on_exec_failure,
                    abort_on_process_error=test_subject_config.abort_on_process_error,
                    trace_header=variant.config.get("trace_header", "X-Gavel-Trace-Id"),
                    adapter=test_subject_config.adapter or "gavel",
                )
            elif processor_type == "external_script":
                processor = ScriptInputProcessor(
                    config=processor_config,
                    abort_on_exec_failure=test_subject_config.abort_on_exec_failure,
                    abort_on_process_error=test_subject_config.abort_on_process_error,
                    adapter=test_subject_config.adapter or "gavel",
                )
            else:
                raise ConfigError(
                    f"Unknown processor_type '{processor_type}' - "
                    f"Use 'prompt_input', 'external_http', or 'external_script'"
                )

            def _spool_for(
                trial: int,
                variant_id: str = variant.id,
                test_subject: str = test_subject,
                model_version: Optional[str] = model_version,
            ) -> Callable[[Input, ProcessorResult], None]:
                """Build the on_result callback that stamps ``trial`` on every record."""

                def _spool_result(input_item: Input, result: ProcessorResult) -> None:
                    """Convert result to OutputRecord, stream to disk, accumulate in list.

                    For external runner results, uses the pre-computed
                    metadata["external_tier"] rather than re-deriving the tier via
                    classify_message.

                    Raises RunPolicyError immediately when the error policy requires halting.
                    """
                    record: OutputRecord = _make_output_record(
                        result,
                        input_item,
                        test_subject,
                        variant_id,
                        model_version=model_version,
                        trial=trial,
                    )
                    context.results_raw.append(record)
                    all_records.append(record)

                    if result.error is not None:
                        tier: str = result.metadata.get("external_tier") or classify_message(
                            result.error
                        )
                        log_msg: str = f"scenario {input_item.id} failed [{tier}]: {result.error}"
                        self.logger.error(log_msg)
                        context.run_logger.error(log_msg)
                        if error_policy.should_halt(tier):
                            raise RunPolicyError(
                                log_msg, tier=tier, cause=Exception(result.error)
                            )

                return _spool_result

            variant_inputs: List[Input] = _stamp_variant(inputs, variant.id)
            for trial in range(trials):
                progress_label: str = (
                    f"{variant.id} trial {trial + 1}/{trials}" if trials > 1 else variant.id
                )
                executor: Executor = Executor(
                    processor=processor,
                    parallelism=async_config.num_workers,
                    error_handling="collect_all",
                    test_subject=test_subject,
                    variant_id=progress_label,
                )
                await executor.execute(variant_inputs, on_result=_spool_for(trial))

        # Store results in context for downstream steps
        variant_ids: List[str] = eval_config.variant_ids()
        context.processor_results = all_records
        context.test_subject = first_test_subject
        context.model_variant = ", ".join(variant_ids)

        self.logger.info(
            f"Executed {len(all_records)} records across "
            f"{len(variant_ids)} variant(s) successfully"
        )
