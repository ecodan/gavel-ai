"""
Core data models for gavel-ai processors, judges, and reporters.

Defines Pydantic models for:
- Input: Input data for processing
- ProcessorConfig: Configuration for processor instances
- ProcessorResult: Results from processor execution
- Scenario: Test scenario with expected behavior
- JudgeConfig: Configuration for judge instances
- JudgeResult: Results from judge evaluation
- ReporterConfig: Configuration for reporter instances
- Manifest: Run manifest with metadata for reproducibility
"""

import json
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from gavel_ai.models.config import JudgeConfig  # noqa: F401


class Input(BaseModel):
    """
    Base input data model for processor execution.

    Abstract base class for specialized input types. All inputs have an id,
    metadata for debugging, and type-specific content fields.

    Subclasses:
    - PromptInput: LLM processor inputs (user prompt, optional system prompt)
    - RemoteSystemInput: External API processor inputs (endpoint, method, body)
    - ConversationalInput: Multi-turn conversation inputs (list of turns)
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PromptInput(Input):
    """
    Input for LLM processors.

    Represents a prepared prompt ready for LLM consumption. The user field
    contains the main prompt/message, and the optional system field contains
    system instructions (e.g., "You are a helpful assistant").

    Typically created by ScenarioProcessorStep after template rendering.
    """

    model_config = ConfigDict(extra="ignore")

    user: str = Field(..., description="User-facing prompt message (pre-rendered)")
    system: Optional[str] = Field(None, description="System instructions (optional)")


class RemoteSystemInput(Input):
    """
    Input for external API processors.

    Represents an HTTP request to an external API with endpoint, method,
    headers, body, and optional authentication details.

    Typically created by ScenarioProcessorStep for external HTTP API calls.
    """

    model_config = ConfigDict(extra="ignore")

    endpoint: str = Field(..., description="API endpoint URL")
    method: str = Field(..., description="HTTP method (GET, POST, PUT, DELETE, etc.)")
    headers: Dict[str, str] = Field(default_factory=dict, description="Request headers")
    body: Dict[str, Any] = Field(default_factory=dict, description="Request body")
    auth: Optional[Dict[str, str]] = Field(
        None, description="Authentication config (e.g., bearer_token, api_key)"
    )


class ScriptSystemInput(Input):
    """Input for script/process-based external execution.

    Represents a single script invocation: the command to launch and the
    fully-specified request payload to write to the request document before
    launch. Mirrors RemoteSystemInput's role for the http transport.
    """

    model_config = ConfigDict(extra="ignore")

    command: List[str] = Field(..., description="Argument-list command (no shell interpolation)")
    working_dir: Optional[str] = Field(None, description="Working directory override")
    request_payload: Dict[str, Any] = Field(..., description="Fully-specified request document content")
    request_filename: str = Field("request.json", description="Request document filename within the temp dir")
    response_filename: str = Field("response.json", description="Response document filename within the temp dir")
    env: Dict[str, str] = Field(
        default_factory=dict,
        description="Environment variables merged over the parent environment for the subprocess",
    )

    @field_validator("command", mode="before")
    @classmethod
    def _reject_bare_str(cls, value: Any) -> Any:
        """Reject a bare str (which would otherwise coerce into a list of characters)."""
        if isinstance(value, str):
            raise ValueError("command must be an argument list (List[str]), not a bare string")
        return value


class ExternalIssue(BaseModel):
    """Structured error/warning envelope shared by both transports' response schemas (FR-6.3)."""

    model_config = ConfigDict(extra="ignore")

    code: str = Field(..., description="Stable, documented issue code")
    level: Literal["error", "warning"] = Field(..., description="Issue severity")
    message: str = Field(..., description="Human-readable description")


class ExternalResponseEnvelope(BaseModel):
    """Top-level shape of every task/judge response payload, both transports (FR-6.3).

    `status: "ok"` with `issue` present => process success with internal issue (ADR-3 PROCESS_SUCCESS_WITH_ISSUE).
    `status: "error"` => process failure (ADR-3 PROCESS_FAILURE) — typically only reachable
    on the script transport where the process completed but self-reported failure
    (HTTP process failures are signaled by status code, not this envelope).
    """

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "error"] = Field(..., description="Top-level outcome status")
    result: Optional[Dict[str, Any]] = Field(None, description="Scenario result content (task output or judge score/reasoning)")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="timing_ms, turns, custom fields")
    issue: Optional[ExternalIssue] = Field(None, description="Present when status carries an error/warning")
    trace_id: Optional[str] = Field(None, description="Echo of the inbound trace_id, for correlation/debugging on the system-under-test side")

    def output_text(self) -> str:
        """The system's output as stored in ``processor_output``.

        ``result.output`` when present (a non-string value is JSON-encoded); otherwise the
        whole ``result`` as JSON, for subjects that return structured results without an
        ``output`` field; ``""`` when there is no result.
        """
        if not self.result:
            return ""
        if "output" in self.result:
            value: Any = self.result["output"]
            return value if isinstance(value, str) else json.dumps(value)
        return json.dumps(self.result)

    def result_fields(self) -> Dict[str, Any]:
        """Fields of ``result`` other than ``output``; empty when ``output`` is absent."""
        if not self.result or "output" not in self.result:
            return {}
        return {k: v for k, v in self.result.items() if k != "output"}


class ExternalTaskRequest(BaseModel):
    """Request payload sent to an external system under test (both HTTP and script transports).

    Represents the inbound document the system-under-test receives for each scenario invocation.
    The delivery mechanism differs per transport (HTTP POST body vs. temp-dir request.json file),
    but the payload shape is identical — the same Pydantic model is used for both transports.

    Per FR-6.2: includes scenario data, custom config, rendered prompt content, and trace_id.

    Bounds: rendered_prompt is capped at 32 KB before transmission; callers must truncate
    before constructing this model if the rendered prompt exceeds that limit.
    """

    model_config = ConfigDict(extra="ignore")

    scenario_id: str = Field(..., description="Scenario identifier from scenarios.json")
    scenario_input: Union[str, Dict[str, Any]] = Field(
        ..., description="Raw scenario input (string or structured object)"
    )
    rendered_prompt: str = Field(
        ...,
        description="Fully rendered prompt text ready for the system-under-test (max 32 KB)",
    )
    custom_config: Dict[str, Any] = Field(
        default_factory=dict,
        description="TestSubject.config pass-through for system-under-test configuration",
    )
    trace_id: Optional[str] = Field(
        None, description="Run-level trace identifier for correlation with telemetry.jsonl"
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Additional per-invocation metadata"
    )


class ExternalJudgeRequest(BaseModel):
    """Request payload sent to an external judge (both HTTP and script transports).

    Represents the inbound document the external judge receives for each scoring invocation.
    Like ExternalTaskRequest, the same model is used for both HTTP and script transports —
    only the delivery mechanism differs.

    Per FR-6.2: includes scenario data, judge criteria/prompt content, and trace_id.

    Bounds: processor_output is capped at 32 KB before transmission; callers must truncate
    before constructing this model if the processor output exceeds that limit.
    """

    model_config = ConfigDict(extra="ignore")

    scenario_id: str = Field(..., description="Scenario identifier from scenarios.json")
    processor_output: str = Field(
        ...,
        description="Raw processor output to be judged (max 32 KB)",
    )
    criteria: str = Field(..., description="Rendered judge criteria / scoring rubric")
    expected_behavior: Optional[str] = Field(
        None, description="Expected behavior from the scenario (optional reference for judge)"
    )
    custom_config: Dict[str, Any] = Field(
        default_factory=dict,
        description="JudgeConfig.config pass-through for judge configuration",
    )
    trace_id: Optional[str] = Field(
        None, description="Run-level trace identifier for correlation with telemetry.jsonl"
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Additional per-invocation metadata"
    )


class ConversationalInput(Input):
    """
    Input for conversational/multi-turn processors.

    Represents a conversation with multiple turns, each with a role and content.
    Supports system instructions for the entire conversation.

    Future-proofing for conversational evaluation workflows.
    """

    model_config = ConfigDict(extra="ignore")

    turns: List[Dict[str, str]] = Field(
        ..., description='Conversation turns: [{"role": "user|assistant", "content": "..."}]'
    )
    system: Optional[str] = Field(None, description="System instructions for the conversation")


class ProcessorConfig(BaseModel):
    """
    Configuration model for processor instances.

    Uses extra='ignore' for forward compatibility - unknown fields are silently ignored.

    Per Architecture Decision 3: Contains behavioral rules for processors including
    async configuration, parallelism, error handling, and timeout settings.
    """

    model_config = ConfigDict(extra="ignore")

    processor_type: str
    parallelism: int = 1
    timeout_seconds: Union[int, float] = 30  # float only from a script subject's config.timeout
    error_handling: str = "fail_fast"  # Options: fail_fast, continue_on_error, retry


class ProcessorResult(BaseModel):
    """
    Result model from processor execution.

    Contains output (any type), optional metadata, and optional error information.
    Output can be string, dict, list, or any JSON-serializable data.
    """

    model_config = ConfigDict(extra="ignore")

    output: Any
    metadata: Dict[str, Any] = {}
    error: Optional[str] = None


class Scenario(BaseModel):
    """
    Test scenario model with input data and expected behavior.

    Represents a single test scenario to be evaluated, with input data
    and optional expected behavior for judge evaluation.

    Supports both old and new field names:
    - Old: id, input (dict), expected_behavior
    - New: scenario_id, input (string), expected
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str = Field(..., validation_alias=AliasChoices("id", "scenario_id"))
    input: Union[str, Dict[str, Any]]
    expected_behavior: Optional[str] = Field(
        None, validation_alias=AliasChoices("expected_behavior", "expected")
    )
    expected_output: Optional[Any] = Field(
        None,
        description=(
            "Golden reference output. May be a string or a complex object (dict/list). "
            "Used by field_mapping.expected_output='expected_output'. "
            "Also checked as a fallback by _get_expected_output when no field_mapping is set."
        ),
    )
    context: Optional[str] = None
    metadata: Dict[str, Any] = {}

    @property
    def expected(self) -> Optional[str]:
        """Backward compatibility: access expected_behavior as expected."""
        return self.expected_behavior

    @property
    def scenario_id(self) -> str:
        """Backward compatibility: access id as scenario_id."""
        return self.id


class JudgeResult(BaseModel):
    """
    Result model from judge evaluation.

    Per Epic 4 Story 4.1: Contains score (0.0-1.0), reasoning, and evidence.
    All judges must produce scores on a consistent 0.0-1.0 scale for comparability.
    """

    model_config = ConfigDict(extra="ignore")

    score: float = Field(..., ge=0.0, le=1.0, description="Score from 0.0-1.0")
    reasoning: Optional[str] = Field(None, description="Optional explanation of the score")
    evidence: Optional[str] = Field(None, description="Optional evidence supporting the score")


class JudgeEvaluation(BaseModel):
    """
    Single judge evaluation with judge_id and result.

    Per Epic 4 Story 4.5: Combines judge identifier with evaluation result
    for tracking multiple judge evaluations on the same output.
    """

    model_config = ConfigDict(extra="ignore")

    judge_id: str = Field(..., description="Judge identifier")
    score: float = Field(..., ge=0.0, le=1.0, description="Score from 0.0-1.0")
    reasoning: Optional[str] = Field(None, description="Explanation of the score")
    evidence: Optional[str] = Field(None, description="Evidence supporting the score")
    error: Optional[str] = Field(
        None, description="Error reported by the judge (set for external judges that failed)"
    )


class EvaluationResult(BaseModel):
    """
    Complete evaluation result with scenario, output, and all judge scores.

    Per Epic 4 Story 4.6: Result format for storage in results.jsonl.
    Contains all data needed for analysis and re-judging.
    """

    model_config = ConfigDict(extra="ignore")

    scenario_id: str = Field(..., description="Scenario identifier")
    variant_id: str = Field(..., description="Model/agent variant identifier")
    trial: int = Field(0, ge=0, description="Zero-based trial index within (scenario, variant)")
    subject_id: str = Field(..., description="Subject identifier (PUT or SUT)")
    scenario_input: Union[str, Dict[str, Any]] = Field(
        ..., description="Original scenario input for re-judging"
    )
    expected_behavior: Optional[str] = Field(None, description="Expected behavior from scenario")
    processor_output: str = Field(..., description="Output from processor")
    judges: list[JudgeEvaluation] = Field(default_factory=list, description="Judge evaluations")
    timestamp: str = Field(..., description="ISO 8601 timestamp")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Additional metadata")


class ArtifactRef(BaseModel):
    """
    Reference to a run artifact with metadata.

    Used by Run.artifacts property to describe available artifacts.
    """

    model_config = ConfigDict(extra="ignore")

    path: str = Field(..., description="Relative or absolute path to artifact")
    type: str = Field(..., description="Artifact type (json, jsonl, html, log, etc.)")
    size: int = Field(..., description="Size in bytes")


class Manifest(BaseModel):
    """
    Run manifest with metadata for reproducibility and tracking.

    Per FR-3.2 and FR-8.5: Captures run metadata including deterministic
    config hash for reproducibility verification.

    Per Story 6.5: Includes milestone marking to preserve important runs.

    Stored as manifest.json in run directory.
    """

    model_config = ConfigDict(extra="ignore")

    timestamp: datetime = Field(..., description="Run start time (ISO 8601)")
    config_hash: str = Field(..., description="SHA-256 hash of all configs for reproducibility")
    scenario_count: int = Field(..., description="Number of scenarios executed")
    variant_count: int = Field(..., description="Number of variants tested")
    judge_versions: List[Dict[str, str]] = Field(..., description="List of judge versions used")
    status: Literal["completed", "failed", "partial"] = Field(
        ..., description="Run completion status"
    )
    duration: float = Field(..., description="Total run time in seconds")
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Custom metadata key/value pairs"
    )
    is_milestone: bool = Field(
        default=False, description="Whether this run is marked as a milestone"
    )
    milestone_comment: Optional[str] = Field(
        None, description="Comment explaining why this is a milestone"
    )
    milestone_timestamp: Optional[datetime] = Field(
        None, description="When this run was marked as a milestone"
    )


class ReporterConfig(BaseModel):
    """
    Configuration model for reporter instances.

    Uses extra='ignore' for forward compatibility - unknown fields are silently ignored.

    Per Architecture Decision 8: Contains template path, output format, and custom
    variables for report generation.
    """

    model_config = ConfigDict(extra="ignore")

    template_path: str = Field(..., description="Path to template directory or file")
    output_format: str = Field(..., description="Output format: html, markdown, or json")
    custom_vars: Optional[Dict[str, Any]] = Field(
        None, description="Custom variables for template rendering"
    )


class OutputRecord(BaseModel):
    """
    Single raw processor execution result.

    Per Data Schemas Specification: Raw execution result before judging.
    Used in results_raw.jsonl storage.

    Field mapping from EvaluationResult:
    - subject_id → test_subject (per spec naming)
    - Added: timing_ms, tokens_prompt, tokens_completion, error
    - Removed: judges[], scenario_input, expected_behavior (only raw result)
    """

    model_config = ConfigDict(extra="ignore")

    test_subject: str = Field(..., description="Test subject identifier (prompt name or system ID)")
    variant_id: str = Field(
        ..., description="Configured variant key (unique per entry of eval_config.variants)"
    )
    model_version: Optional[str] = Field(
        None, description="Model version string the variant resolved to (informational)"
    )
    trial: int = Field(0, ge=0, description="Zero-based trial index within (scenario, variant)")
    scenario_id: str = Field(..., description="Scenario identifier")
    processor_output: str = Field(..., description="Raw output from processor/model")
    timing_ms: int = Field(..., ge=0, description="Execution time in milliseconds")
    tokens_prompt: int = Field(..., ge=0, description="Prompt tokens consumed")
    tokens_completion: int = Field(..., ge=0, description="Completion tokens generated")
    error: Optional[str] = Field(None, description="Error message if execution failed")
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Additional metadata (e.g. turn_number)"
    )
    timestamp: str = Field(..., description="ISO 8601 timestamp of execution")


class JudgedRecord(BaseModel):
    """
    Single judge evaluation result.

    Per Data Schemas Specification: Denormalized judge evaluation.
    One OutputRecord can have multiple JudgedRecords (one per judge).
    Used in results_judged.jsonl storage.

    Joins with OutputRecord on (test_subject, variant_id, scenario_id).
    """

    model_config = ConfigDict(extra="ignore")

    test_subject: str = Field(..., description="Test subject identifier")
    variant_id: str = Field(..., description="Model variant ID")
    trial: int = Field(0, ge=0, description="Zero-based trial index within (scenario, variant)")
    scenario_id: str = Field(..., description="Scenario identifier")
    judge_id: str = Field(..., description="Judge name from eval config")
    score: float = Field(..., ge=0.0, le=1.0, description="Score from 0.0-1.0 (normalized scale)")
    reasoning: Optional[str] = Field(None, description="Judge's explanation (null if error)")
    error: Optional[str] = Field(None, description="Error message if judging failed")
    timestamp: str = Field(..., description="ISO 8601 timestamp of evaluation")
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Additional metadata (e.g. trace_id for externally-delegated judging)"
    )


class Turn(BaseModel):
    """
    Standardized conversation turn for reporting.
    """

    model_config = ConfigDict(extra="ignore")

    role: str = Field(..., description="Role: 'user' or 'assistant'")
    content: str = Field(..., description="Text content of the turn")
    duration_ms: float = Field(0.0, description="Duration in milliseconds")
    timestamp: datetime = Field(default_factory=datetime.now)


class VariantResult(BaseModel):
    """
    Comparison variant result for a specific scenario.
    """

    model_config = ConfigDict(extra="ignore")

    variant_id: str
    turns: List[Turn] = Field(default_factory=list)
    judgments: List[Dict[str, Any]] = Field(default_factory=list)
    metrics: Dict[str, float] = Field(default_factory=dict)
    output: Optional[str] = None
    timing: Dict[str, float] = Field(default_factory=dict)


class ScenarioResult(BaseModel):
    """
    Scenario-level aggregation of variants for comparison.
    """

    model_config = ConfigDict(extra="ignore")

    scenario_id: str
    system_input: Optional[str] = None
    test_subject: Optional[str] = None
    variants: Dict[str, VariantResult] = Field(default_factory=dict)


class PerSampleDeterministicResult(BaseModel):
    """Per-sample result from a deterministic metric evaluation."""

    model_config = ConfigDict(extra="ignore")

    scenario_id: str = Field(..., description="Scenario identifier")
    trial: int = Field(0, ge=0, description="Zero-based trial index within (scenario, variant)")
    probability: Optional[Any] = Field(
        None, description="Predicted probability (scalar or per-class dict) for probability metrics"
    )
    prediction: Optional[str] = Field(None, description="Extracted prediction value (str representation)")
    actual: Optional[str] = Field(None, description="Actual value from scenario (str representation)")
    match: Optional[bool] = Field(None, description="Whether prediction matched actual (classifier only)")
    raw_score: Optional[float] = Field(None, description="Signed error value (regression only)")
    skip_reason: Optional[str] = Field(None, description="Reason sample was skipped, or None if included")


class ClassifierDetails(BaseModel):
    """Per-class breakdown of a classifier metric (labels are normalized)."""

    model_config = ConfigDict(extra="ignore")

    labels: List[str] = Field(default_factory=list, description="Sorted normalized labels")
    per_class: Dict[str, Dict[str, float]] = Field(
        default_factory=dict, description="label -> {precision, recall, f1, support}"
    )
    confusion_matrix: List[List[int]] = Field(
        default_factory=list, description="rows = actual, columns = predicted, in `labels` order"
    )
    average: Literal["weighted", "macro", "micro"] = "weighted"


class DeterministicRunResult(BaseModel):
    """Aggregated result from running a deterministic metric over all samples."""

    model_config = ConfigDict(extra="ignore")

    metric_name: str = Field(..., description="Judge config name (e.g. 'label_accuracy')")
    judge_type: str = Field(..., description="Judge type: 'classifier' or 'regression'")
    report_metric: str = Field(..., description="scikit-learn metric name (e.g. 'accuracy', 'mean_absolute_error')")
    population_score: Optional[float] = Field(None, description="Aggregate metric score; None when all samples skipped")
    samples: List[PerSampleDeterministicResult] = Field(default_factory=list)
    variant_id: Optional[str] = Field(None, description="Variant the metric was computed for")
    higher_is_better: bool = Field(True, description="Direction of the metric (from METRIC_DIRECTION)")
    details: Optional[ClassifierDetails] = Field(
        None, description="Per-class details (classifier metrics only)"
    )


class ReportData(BaseModel):
    """
    Unified evaluation report data structure.
    """

    model_config = ConfigDict(extra="ignore")

    title: str
    run_id: str
    generated_at: datetime = Field(default_factory=datetime.now)
    summary_metrics: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    performance_metrics: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    scenarios: List[ScenarioResult] = Field(default_factory=list)
    scenarios_by_subject: Dict[str, List[ScenarioResult]] = Field(default_factory=dict)
    deterministic_results: List[DeterministicRunResult] = Field(default_factory=list)
