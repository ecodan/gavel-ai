"""
Evaluation and run contexts for gavel-ai workflows.

Provides:
- EvalContext (ABC): Abstract interface for evaluation configuration access
- RunContext (ABC): Abstract interface for run artifact access
- LocalFileSystemEvalContext: Local filesystem implementation of EvalContext
- LocalRunContext: Local filesystem implementation of RunContext

Per Storage Abstraction Specification: Contexts expose DataSource objects,
not data directly. Steps call .read() or .write() on data sources.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, cast

from gavel_ai.core.adapters.backends import LocalStorageBackend
from gavel_ai.core.adapters.data_sources import (
    MultiFormatDataSource,
    RecordDataSource,
    StructDataSource,
)
from gavel_ai.core.exceptions import ConfigError, ResourceNotFoundError
from gavel_ai.core.scenario_filter import SelectedScenarioSource
from gavel_ai.core.variants import (
    VARIANTS_SNAPSHOT_FILE,
    VariantConfigError,
    build_variants_snapshot,
    resolve_variants,
)
from gavel_ai.models import ConversationResult, EvalConfig, OutputRecord, Scenario
from gavel_ai.models.runtime import JudgedRecord

if TYPE_CHECKING:
    from gavel_ai.core.gates import GateReport
    from gavel_ai.core.judge_specs import JudgeSpec
from gavel_ai.telemetry.metadata import RunMetadataSchema, TelemetrySpan


class EvalContext(ABC):
    """
    Evaluation configuration context (Abstract Base Class).

    Provides read-only access to evaluation configuration artifacts
    (agents, prompts, judges, scenarios) through DataSource objects.

    Storage-agnostic: Does not assume filesystem, database, or any specific backend.
    """

    @property
    @abstractmethod
    def eval_name(self) -> str:
        """Evaluation name (logical identifier)."""

    # Data sources for config artifacts
    @property
    @abstractmethod
    def eval_config(self) -> StructDataSource[EvalConfig]:
        """Evaluation configuration data source."""

    @property
    @abstractmethod
    def agents(self) -> StructDataSource[Dict]:
        """Agents and models configuration data source."""

    @property
    @abstractmethod
    def scenarios(self) -> RecordDataSource[Scenario]:
        """Test scenarios data source."""

    # Prompt template access
    @abstractmethod
    def get_prompt(self, prompt_ref: str) -> str:
        """
        Get prompt template content (cached).

        Args:
            prompt_ref: Prompt reference in format "name:version" or "name:latest"

        Returns:
            Prompt template text with {{variable}} placeholders

        Raises:
            ResourceNotFoundError: If prompt template or version not found
        """

    # Judge definition access
    @abstractmethod
    def get_judge(self, judge_name: str) -> Dict:
        """
        Get judge definition content (cached).

        Args:
            judge_name: Judge name

        Returns:
            Judge specification struct

        Raises:
            ResourceNotFoundError: If judge definition not found
        """


class RunContext(ABC):
    """
    Run execution context (Abstract Base Class).

    Provides read/write access to run-specific artifacts
    (results, metadata, reports, logs) through DataSource objects.

    Storage-agnostic: Does not assume filesystem, database, or any specific backend.
    """

    last_step_error: Optional[Exception] = None
    # Set by JudgeRunnerStep when external-protocol judges are configured
    external_judged_records: List[JudgedRecord]
    # variant -> metric -> DeterministicRunResult; set by JudgeRunnerStep
    deterministic_metrics: Dict[str, Dict[str, Any]]
    # JudgeSpec list describing the judges that scored this run; set by JudgeRunnerStep
    judge_specs: List["JudgeSpec"]
    # GateReport set by GateStep (None when gates were not evaluated)
    gate_report: Optional["GateReport"] = None

    @property
    @abstractmethod
    def eval_context(self) -> EvalContext:
        """Access to evaluation configuration."""

    @property
    @abstractmethod
    def run_id(self) -> str:
        """Run identifier (logical identifier)."""

    # Artifact data sources
    @property
    @abstractmethod
    def results_raw(self) -> RecordDataSource:
        """Raw execution results data source."""

    @property
    @abstractmethod
    def results_judged(self) -> RecordDataSource:
        """Judged results data source."""

    @property
    @abstractmethod
    def telemetry(self) -> RecordDataSource:
        """Telemetry spans data source (REQUIRED - source of truth for metrics)."""

    @property
    @abstractmethod
    def run_metadata(self) -> StructDataSource:
        """Run metadata summary data source."""

    @property
    @abstractmethod
    def reports(self) -> MultiFormatDataSource:
        """Reports in multiple formats data source."""

    @property
    @abstractmethod
    def conversations(self) -> RecordDataSource[ConversationResult]:
        """Full conversation transcripts data source."""

    @property
    @abstractmethod
    def run_logger(self) -> logging.Logger:
        """Run-specific logger."""

    @abstractmethod
    def snapshot_run_config(self) -> None:
        """
        Copy eval configs to run storage for reproducibility.

        This ensures the exact configuration used for this run is preserved,
        even if the eval config is later modified.
        """

    @abstractmethod
    def mark_step_complete(self, phase: "StepPhase") -> None:
        """
        Record a step phase as complete in append-only workflow status log.

        Args:
            phase: The StepPhase that completed successfully.
        """

    @abstractmethod
    def get_completed_steps(self) -> List["StepPhase"]:
        """
        Return list of completed step phases in order.

        Returns:
            List of StepPhase values; empty list if none recorded.
        """


class LocalFileSystemEvalContext(EvalContext):
    """
    Local filesystem evaluation context implementation.

    Provides lazy-loaded DataSource objects for evaluation configuration.
    Steps access data by calling .read() on the data sources.

    Directory structure:
        .gavel/evaluations/{eval_name}/
        ├── config/
        │   ├── eval_config.json
        │   ├── agents.json
        │   ├── prompts/
        │   │   └── {name}.toml
        │   └── judges/
        │       └── {name}.json
        └── data/
            └── scenarios.json (or .csv)
    """

    def __init__(
        self,
        eval_name: str,
        eval_root: Path = Path(".gavel/evaluations"),
        scenario_filter: Optional[str] = None,
    ):
        """
        Initialize evaluation context.

        Args:
            eval_name: Name of the evaluation
            eval_root: Root directory for evaluations (default: .gavel/evaluations)
            scenario_filter: Optional ``--scenarios`` selection (see ``core/scenario_filter.py``);
                when set, ``scenarios`` yields only the selected scenarios.
        """
        self._eval_name: str = eval_name
        self._eval_root: Path = eval_root
        self._scenario_filter: Optional[str] = scenario_filter

        # Initialize storage backend
        self._storage = LocalStorageBackend(self._eval_root / eval_name)

        # Lazy-loaded data sources
        self._eval_config_source: Optional[StructDataSource[EvalConfig]] = None
        self._agents_source: Optional[StructDataSource[Dict]] = None
        self._scenarios_source: Optional[RecordDataSource[Scenario]] = None

        # Caches
        self._prompt_cache: Dict[str, str] = {}
        self._judge_cache: Dict[str, Dict] = {}

    @property
    def eval_name(self) -> str:
        """Evaluation name."""
        return self._eval_name

    @property
    def eval_root(self) -> Path:
        """Evaluation root directory."""
        return self._eval_root

    @property
    def scenario_filter(self) -> Optional[str]:
        """The ``--scenarios`` selection applied to ``scenarios``, or ``None``."""
        return self._scenario_filter

    @property
    def eval_dir(self) -> Path:
        """Evaluation directory path."""
        return self._eval_root / self._eval_name

    @property
    def config_dir(self) -> Path:
        """Configuration directory path."""
        return self.eval_dir / "config"

    @property
    def eval_config(self) -> StructDataSource[EvalConfig]:
        """
        Evaluation configuration data source (config/eval_config.json).

        Returns DataSource - steps must call .read() to get data.
        Lazy-loaded on first access.
        """
        if self._eval_config_source is None:
            self._eval_config_source = StructDataSource(
                self._storage, "config/eval_config.json", schema=EvalConfig
            )
        return self._eval_config_source

    @property
    def agents(self) -> StructDataSource[Dict]:
        """
        Agents configuration data source (config/agents.json).

        Returns DataSource - steps must call .read() to get data.
        Lazy-loaded on first access.
        """
        if self._agents_source is None:
            self._agents_source = StructDataSource(
                self._storage,
                "config/agents.json",
                schema=None,  # Use dict for now - can add AgentsConfig schema later
            )
        return self._agents_source

    @property
    def scenarios(self) -> RecordDataSource[Scenario]:
        """
        Scenarios data source. Path is required and resolved from eval_config.scenarios.name.

        Returns DataSource - steps can:
        - Call .read() to load all scenarios into memory
        - Call .iter() to stream scenarios one at a time
        Lazy-loaded on first access.
        """
        if self._scenarios_source is None:
            scenarios_path: str = self._resolve_scenarios_path()
            source: RecordDataSource[Scenario] = RecordDataSource(
                self._storage, scenarios_path, schema=Scenario
            )
            if self._scenario_filter is not None:
                source = SelectedScenarioSource(source, self._scenario_filter)
            self._scenarios_source = source
        return self._scenarios_source

    def _resolve_scenarios_path(self) -> str:
        """Resolve scenarios file path from eval_config.scenarios.name."""
        eval_config = self.eval_config.read()
        if not eval_config.scenarios or not eval_config.scenarios.name:
            raise ConfigError(
                "eval_config.scenarios.name is required - "
                "specify the scenarios file in eval_config.json"
            )
        return f"data/{eval_config.scenarios.name}"

    def get_prompt(self, prompt_ref: str) -> str:
        """
        Get prompt template content (cached).

        Args:
            prompt_ref: Prompt reference in format "name:version" or "name:latest"

        Returns:
            Prompt template text with {{variable}} placeholders

        Raises:
            ResourceNotFoundError: If prompt template or version not found
        """
        if prompt_ref not in self._prompt_cache:
            try:
                # Parse prompt_ref: "name:version"
                name, version = prompt_ref.split(":")

                # Read TOML file
                prompt_source = StructDataSource(self._storage, f"config/prompts/{name}.toml")
                prompt_data = prompt_source.read()  # dict

                # Get specific version or latest
                if version == "latest":
                    # Get highest version number
                    versions = [k for k in prompt_data.keys() if k.startswith("v")]
                    if not versions:
                        raise ResourceNotFoundError(
                            f"Prompt '{name}' has no versions - Check prompt file format"
                        )
                    version = max(versions, key=lambda v: int(v[1:]))

                if version not in prompt_data:
                    raise ResourceNotFoundError(
                        f"Version '{version}' not found in prompt '{name}' - "
                        f"Available versions: {list(prompt_data.keys())}"
                    )

                self._prompt_cache[prompt_ref] = prompt_data[version]

            except FileNotFoundError as e:
                raise ResourceNotFoundError(
                    f"Prompt template '{name}' not found - Check config/prompts/ directory"
                ) from e
            except (KeyError, ValueError) as e:
                raise ResourceNotFoundError(
                    f"Invalid prompt reference '{prompt_ref}' - Use format 'name:version'"
                ) from e

        return self._prompt_cache[prompt_ref]

    def get_judge(self, judge_name: str) -> Dict:
        """
        Get judge definition content (cached).

        Args:
            judge_name: Judge name

        Returns:
            Judge specification struct

        Raises:
            ResourceNotFoundError: If judge definition not found
        """
        if judge_name not in self._judge_cache:
            try:
                # Read JSON file
                judge_source = StructDataSource(self._storage, f"config/judges/{judge_name}.json")
                judge_data = judge_source.read()  # dict
                self._judge_cache[judge_name] = judge_data

            except FileNotFoundError as e:
                raise ResourceNotFoundError(
                    f"Judge definition '{judge_name}' not found - Check config/judges/ directory"
                ) from e

        return self._judge_cache[judge_name]

    def get_judge_config(self, name: str) -> Dict[str, Any]:
        """
        Load judge config from config/judges/{name}.toml (cached).

        Args:
            name: Judge config name (filename without .toml extension)

        Returns:
            Parsed TOML dict with judge configuration.

        Raises:
            ConfigError: If the TOML file does not exist.
        """
        if not hasattr(self, "_judge_config_cache"):
            self._judge_config_cache: Dict[str, Dict[str, Any]] = {}

        if name not in self._judge_config_cache:
            import toml
            toml_path = self.config_dir / "judges" / f"{name}.toml"
            if not toml_path.exists():
                raise ConfigError(
                    f"Judge config file not found: config/judges/{name}.toml - "
                    "Create the file or remove the config_ref field"
                )
            self._judge_config_cache[name] = toml.load(str(toml_path))

        return self._judge_config_cache[name]


class LocalRunContext(RunContext):
    """
    Local filesystem run context implementation.

    Provides DataSource objects for run artifacts. Steps write data immediately
    to storage via the data sources.

    Directory structure:
        .gavel/runs/{run_id}/
        ├── .config/                    # Config snapshot for reproducibility
        │   ├── eval_config.json
        │   ├── agents.json
        │   ├── variants.json           # Resolved variants (when they resolve)
        │   └── scenarios.json
        ├── results_raw.jsonl           # OutputRecord records
        ├── results_judged.jsonl        # JudgedRecord records
        ├── telemetry.jsonl             # TelemetrySpan records
        ├── run_metadata.json           # RunMetadata summary
        ├── report.html                 # Primary report format
        └── run.log                     # Execution log
    """

    def __init__(
        self,
        eval_ctx: LocalFileSystemEvalContext,
        base_dir: Path = Path(".gavel/runs"),
        run_id: Optional[str] = None,
        snapshot: bool = True,
    ):
        """
        Initialize run context.

        Args:
            eval_ctx: Evaluation context with configuration
            base_dir: Base directory for runs (default: .gavel/runs)
            run_id: Run identifier (generated if not provided)
        """
        # Reference to eval context
        self._eval_ctx = eval_ctx

        # Generate run_id if not provided
        if run_id is None:
            run_id = f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

        self._run_id = run_id
        self._base_dir = base_dir

        # Initialize storage backend
        self._storage = LocalStorageBackend(base_dir)

        # Initialize all artifact data sources
        self._init_artifacts()

        # Typed step-result attributes — set by pipeline steps, consumed by downstream steps
        self.processor_results: Optional[List[OutputRecord]] = None
        self.evaluation_results: Optional[List[Dict[str, Any]]] = None
        self.external_judged_records: List[JudgedRecord] = []
        self.deterministic_metrics: Dict[str, Dict[str, Any]] = {}
        self.judge_specs: List["JudgeSpec"] = []
        self.gate_report: Optional["GateReport"] = None
        self.test_subject: Optional[str] = None
        self.model_variant: Optional[str] = None

        # Configure run-specific logger
        self._configure_logger()

        # Snapshot eval config for reproducibility
        if snapshot:
            self.snapshot_run_config()
            from gavel_ai.core.steps.base import StepPhase
            self.mark_step_complete(StepPhase.PREPARE)

    @property
    def eval_context(self) -> LocalFileSystemEvalContext:
        """Access to evaluation configuration."""
        return self._eval_ctx

    @property
    def run_id(self) -> str:
        """Run identifier."""
        return self._run_id

    @property
    def run_dir(self) -> Path:
        """Run directory path."""
        return self._base_dir / self._run_id

    def _init_artifacts(self) -> None:
        """
        Initialize artifact data sources for local filesystem storage.

        Each artifact is exposed as a DataSource property that steps
        can write to immediately.
        """
        # Raw results - JSONL with schema validation
        self._results_raw = RecordDataSource(
            self._storage, f"{self._run_id}/results_raw.jsonl", schema=OutputRecord
        )

        # Judged results - JSONL with schema validation
        self._results_judged = RecordDataSource(
            self._storage,
            f"{self._run_id}/results_judged.jsonl",
            schema=None,
        )

        # Telemetry - JSONL with schema validation
        self._telemetry = RecordDataSource(
            self._storage,
            f"{self._run_id}/telemetry.jsonl",
            schema=TelemetrySpan,
        )

        # Run metadata - JSON with schema validation
        self._run_metadata = StructDataSource(
            self._storage,
            f"{self._run_id}/run_metadata.json",
            schema=RunMetadataSchema,
        )

        # Conversations - JSONL with schema validation
        self._conversations = RecordDataSource(
            self._storage,
            f"{self._run_id}/conversations.jsonl",
            schema=ConversationResult,
        )

        # Reports - multiple formats (html, md, pdf)
        self._reports = MultiFormatDataSource(
            self._storage,
            f"{self._run_id}",  # Base directory
            "report",  # Base filename
        )

    def _configure_logger(self) -> None:
        """Configure run-specific logger for local filesystem."""
        log_file = self._base_dir / self._run_id / "run.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)

        # Create rotating file handler
        handler = RotatingFileHandler(
            log_file,
            maxBytes=10 * 1024 * 1024,  # 10MB
            backupCount=5,
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] <%(filename)s:%(lineno)s> %(message)s")
        )

        # Create run-specific logger
        self._run_logger = logging.getLogger(f"gavel_ai.{self._run_id}")
        self._run_logger.addHandler(handler)
        self._run_logger.setLevel(logging.INFO)
        self._run_logger.propagate = False

    def snapshot_run_config(self) -> None:
        """
        Copy eval configs to .config/ subdirectory for reproducibility.

        This ensures the exact configuration used for this run is preserved,
        even if the eval config is later modified.
        """
        config_snapshot_dir = f"{self._run_id}/.config"

        # Copy eval_config.json
        eval_config_content = self._eval_ctx.eval_config.read()
        eval_config_snapshot = StructDataSource(
            self._storage,
            f"{config_snapshot_dir}/eval_config.json",
        )
        eval_config_snapshot.write(eval_config_content)

        # Copy agents.json
        agents_content = self._eval_ctx.agents.read()
        agents_snapshot = StructDataSource(
            self._storage,
            f"{config_snapshot_dir}/agents.json",
        )
        agents_snapshot.write(agents_content)

        # Resolved variants (configured values; provider_auth omitted), covered by config_hash
        self._snapshot_variants(
            cast(EvalConfig, eval_config_content), agents_content, config_snapshot_dir
        )

        # Copy scenarios
        scenarios_content = self._eval_ctx.scenarios.read()
        scenarios_snapshot = RecordDataSource(
            self._storage,
            f"{config_snapshot_dir}/scenarios.json",
        )
        scenarios_snapshot.write(scenarios_content)

        import shutil
        import json as _json
        from datetime import timezone

        # Copy prompts directory
        prompts_src = self._eval_ctx.config_dir / "prompts"
        prompts_dst = self.run_dir / ".config" / "prompts"
        copied_files: List[str] = []

        if prompts_src.exists():
            shutil.copytree(str(prompts_src), str(prompts_dst), dirs_exist_ok=True)
            for f in prompts_dst.rglob("*"):
                if f.is_file():
                    copied_files.append(str(f.relative_to(self.run_dir / ".config")))

        # Write snapshot_metadata.json
        metadata = {
            "snapshotted_at": datetime.now(tz=timezone.utc).isoformat(),
            "files": copied_files,
        }
        metadata_path = self.run_dir / ".config" / "snapshot_metadata.json"
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        metadata_path.write_text(_json.dumps(metadata, indent=2), encoding="utf-8")

    def _snapshot_variants(
        self, eval_config: EvalConfig, agents: Dict[str, Any], config_snapshot_dir: str
    ) -> None:
        """Write ``.config/variants.json`` from the resolver's output.

        Skipped (with a log line) when the variants do not resolve: ``ValidatorStep``
        reports those problems and fails the run before anything executes.
        """

        def prompt_exists(prompt_ref: str) -> bool:
            try:
                self._eval_ctx.get_prompt(prompt_ref)
            except Exception:  # noqa: BLE001 - any lookup failure means "not found"
                return False
            return True

        try:
            resolved = resolve_variants(eval_config, agents, prompt_exists)
        except VariantConfigError as e:
            self._run_logger.warning(
                f"{VARIANTS_SNAPSHOT_FILE} not written: variants do not resolve ({e})"
            )
            return
        StructDataSource(self._storage, f"{config_snapshot_dir}/{VARIANTS_SNAPSHOT_FILE}").write(
            build_variants_snapshot(resolved)
        )

    def mark_step_complete(self, phase: "StepPhase") -> None:
        """
        Append phase completion entry to {run_dir}/.workflow_status (JSONL, append-only).

        Creates the file on first write.
        """
        import json
        from datetime import timezone
        status_file = self.run_dir / ".workflow_status"
        status_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "step": phase.value,
            "completed_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        with open(status_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def get_completed_steps(self) -> List["StepPhase"]:
        """
        Read .workflow_status and return completed StepPhase values in order.

        Returns empty list if file does not exist.
        """
        import json
        from gavel_ai.core.steps.base import StepPhase
        status_file = self.run_dir / ".workflow_status"
        if not status_file.exists():
            return []
        steps: List[StepPhase] = []
        with open(status_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    step_val = entry.get("step")
                    if step_val:
                        steps.append(StepPhase(step_val))
                except (json.JSONDecodeError, ValueError):
                    pass
        return steps

    # Artifact properties - expose DataSources to steps
    @property
    def results_raw(self) -> RecordDataSource:
        """
        Raw execution results data source.

        Steps write results via: run_ctx.results_raw.append(record)
        """
        return self._results_raw

    @property
    def results_judged(self) -> RecordDataSource:
        """
        Judged results data source.

        Steps write results via: run_ctx.results_judged.append(record)
        """
        return self._results_judged

    @property
    def telemetry(self) -> RecordDataSource:
        """
        Telemetry spans data source (REQUIRED - source of truth for metrics).

        Steps write spans via: run_ctx.telemetry.append(span)
        """
        return self._telemetry

    @property
    def run_metadata(self) -> StructDataSource:
        """
        Run metadata summary data source.

        Reporter writes metadata via: run_ctx.run_metadata.write(metadata)
        """
        return self._run_metadata

    @property
    def conversations(self) -> RecordDataSource[ConversationResult]:
        """
        Full conversation transcripts data source.

        Steps write transcripts via: run_ctx.conversations.append(result)
        """
        return self._conversations

    @property
    def reports(self) -> MultiFormatDataSource:
        """
        Reports in multiple formats data source.

        Reporter writes via: run_ctx.reports.write(html, "html")
        """
        return self._reports

    @property
    def run_logger(self) -> logging.Logger:
        """
        Run-specific logger configured with file handler.

        Steps use for logging: run_ctx.run_logger.info("message")
        """
        return self._run_logger


class IterationEvalContext:
    """
    Wraps a LocalFileSystemEvalContext for autotune iterations.

    Overrides get_prompt() to read the current iteration's prompt version (vN)
    from the run-local prompts.toml, falling back to the wrapped context's
    base prompt (v1) when prompts.toml does not yet exist (first iteration,
    before PrepareStep writes it). All other access delegates to the base.
    """

    def __init__(self, base: "LocalFileSystemEvalContext", prompts_toml_path: Path, version: str):
        self._base = base
        self._prompts_toml_path = prompts_toml_path
        self._version = version  # e.g. "v2"

    @property
    def prompts_toml_path(self) -> Path:
        """Path to the run-local prompts.toml that holds generated prompt versions."""
        return self._prompts_toml_path

    @property
    def version(self) -> str:
        """Current iteration's prompt version key, e.g. "v2"."""
        return self._version

    def get_prompt(self, prompt_ref: str) -> str:
        """Load vN from runs/<id>/prompts.toml; fall back to base for v1."""
        import tomllib

        if self._prompts_toml_path.exists():
            with open(self._prompts_toml_path, "rb") as f:
                data = tomllib.load(f)
            section = data.get(self._version)
            if section and "prompt" in section:
                return section["prompt"]
        return self._base.get_prompt(prompt_ref)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


@dataclass
class IterationRunContext:
    """
    Thin per-iteration run context that redirects result/judgment storage
    to iterations/iteration_N/ within the outer run directory.

    Shares eval_ctx (an IterationEvalContext), run_id, and run_logger with
    the outer LocalRunContext; mark_step_complete() is a no-op since the
    outer context tracks top-level step completion.
    """

    eval_ctx: IterationEvalContext
    run_id: str
    run_logger: logging.Logger
    run_dir: Path
    results_raw: RecordDataSource
    last_step_error: Optional[Exception] = None
    processor_results: List[OutputRecord] = field(default_factory=list)
    evaluation_results: Optional[List[Dict[str, Any]]] = None
    evaluation_results_data: List[JudgedRecord] = field(default_factory=list)
    external_judged_records: List[JudgedRecord] = field(default_factory=list)
    deterministic_metrics: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    judge_specs: List["JudgeSpec"] = field(default_factory=list)
    gate_report: Optional["GateReport"] = None
    test_subject: Optional[str] = None
    model_variant: Optional[str] = None

    @property
    def eval_context(self) -> IterationEvalContext:
        """Alias for eval_ctx — satisfies the RunContext.eval_context contract that
        ScenarioProcessorStep and JudgeRunnerStep rely on via duck typing."""
        return self.eval_ctx

    def mark_step_complete(self, phase: "StepPhase") -> None:
        """No-op — the outer LocalRunContext tracks top-level step completion."""
        pass


__all__ = [
    # Abstract base classes
    "EvalContext",
    "RunContext",
    # Concrete implementations
    "LocalFileSystemEvalContext",
    "LocalRunContext",
    # Autotune per-iteration contexts
    "IterationEvalContext",
    "IterationRunContext",
]
