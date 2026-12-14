# Tech Overview

> Canon document. Updated by the Synthesis agent at the close of each initiative.

## What This Is

Gavel-AI is a Python-based CLI evaluation engine that follows a clean architecture pattern. It orchestrates the flow from configuration loading and scenario execution via LLM providers to automated judging and HTML/Markdown reporting. Beyond one-shot scoring, it also supports **autotune** — an automated, iterative prompt-optimization workflow that rewrites and re-judges a prompt against a scenario set until it converges.

---

## Tech Stack

| Category | Selection | Notes |
|----------|-----------|-------|
| **Language/Runtime** | Python 3.10+ | Supported versions up to 3.13. |
| **CLI Framework** | Typer | Hierarchical command structure built on Click. |
| **LLM Abstraction** | Pydantic-AI | Swappable providers (Claude, GPT, Gemini, Ollama). |
| **Evaluation/Judges** | DeepEval + scikit-learn | LLM-as-judge (11 DeepEval types including conversational), model-free scorers (`exact_match`, `contains`, `regex`, `text_similarity`, `json_valid`, `json_schema`), `python` plugin judges, and deterministic population metrics (classifier/regression via scikit-learn). |
| **Statistics** | numpy (in-house, no scipy/pandas) | Scenario-cluster bootstrap CIs, paired sign-flip permutation tests, Holm adjustment in `core/stats.py`. `numpy>=1.26` and `jsonschema>=4.0` are declared runtime dependencies. |
| **Reporting** | Jinja2 | Template-based HTML and Markdown report generation. |
| **Observability** | OpenTelemetry | Native instrumentation for distributed tracing. |
| **Configuration** | Pydantic | Type-safe config schemas and field validation. |
| **Storage** | Filesystem-based | JSON/JSONL artifacts with a modular storage interface. |

---

## Project Structure

```
gavel-ai/
├── src/gavel_ai/          # Source code root
│   ├── cli/               # Typer commands and CLI presentation logic
│   ├── core/              # Shared models, exceptions, step base classes, and the statistics layer
│   │   ├── score_table.py / judge_specs.py / stats.py / run_stats.py   # read-side statistics (see Trustworthy Scores)
│   │   ├── compare.py / gates.py / baselines.py                         # cross-run comparison and quality gates
│   │   ├── variants.py                                                  # variant resolver (string + inline variants; see Variant Overrides)
│   │   └── scenario_filter.py                                           # `oneshot run --scenarios` selection
│   ├── processors/        # Execution logic (OneShot, Conversational, Autotune)
│   ├── judges/            # DeepEval adapters, scorers/, PythonJudge, DeterministicMetric, JudgeRegistry
│   ├── reporters/         # Jinja2 rendering; report_input.py builds ReportInput from the run directory
│   ├── storage/           # Persistence layer (RunContext, filesystem)
│   ├── providers/         # LLM provider factory and abstraction layer
│   ├── scaffolds/         # Standalone helpers for external SUT authors (no core imports)
│   ├── skill/             # Bundled Claude Code skill installed by `gavel skill`
│   └── telemetry/         # OpenTelemetry setup and instrumentation
├── tests/                 # unit and integration tests
├── docs/                  # Human-readable documentation
└── _bmad/                 # BMM-specific infrastructure
```

---

## Architecture

### System Design

Gavel-AI uses a **Layered Service Architecture** centered around the **RunContext** abstraction. The system is designed to be pluggable, allowing developers to swap out storage backends, judges, or LLM providers without modifying the core orchestrator. All execution state is persisted to the filesystem to ensure transparency and reproducibility.

### Key Components

| Component | Responsibility | Key Files |
|-----------|----------------|-----------|
| **Executor** | Orchestrates the end-to-end evaluation flow. | `src/gavel_ai/core/executor.py` |
| **Processor** | Implements specific workflow logic (e.g., OneShot). | `src/gavel_ai/processors/` |
| **Judge** | Evaluates LLM output against a scenario (LLM-based via DeepEval, or deterministic via `DeterministicMetric`). | `src/gavel_ai/judges/` |
| **RunContext** | Manages the lifecycle of a single evaluation run and its artifacts. | `src/gavel_ai/core/contexts.py` |
| **ProviderFactory** | Creates Pydantic-AI agents based on model definitions. | `src/gavel_ai/providers/factory.py` |
| **Reporter** | Renders Jinja2 HTML/Markdown reports. `OneShotReporter._build_context()` enriches the Jinja2 context with execution time, input source, subject names, scenario count, and collapse thresholds. The OneShot template renders split LLM/deterministic judge sections, per-subject sub-headings, table-layout scenario detail with collapsible inputs and truncatable responses. `AutotuneReporter` extends `Jinja2Reporter` and renders `templates/autotune.html` (Score Progression table, Per-Judge Detail, Best Prompt Version, Run Summary — see Autotune Workflow below). | `src/gavel_ai/reporters/`, `src/gavel_ai/reporters/templates/oneshot.html`, `src/gavel_ai/reporters/templates/autotune.html` |
| **TuningAgent** | LLM-as-meta-optimizer; rewrites the prompt under test based on the prior iteration's scores and judge reasoning. Uses `ProviderFactory.create_agent()` directly — no separate LLM abstraction. | `src/gavel_ai/core/autotune/tuning_agent.py` |
| **ExternalHttpProcessor** | Sends `ExternalTaskRequest` payloads to HTTP endpoints via `httpx`; classifies HTTP 4xx/5xx and envelope-level issues into `ExternalOutcome` tiers; injects `X-Gavel-Trace-Id` header. | `src/gavel_ai/processors/external_http_processor.py` |
| **ScriptInputProcessor** | Launches subprocess scripts via `asyncio`; writes request document to a temp dir, reads response document after exit; enforces path confinement; classifies non-zero exit codes and envelope errors. | `src/gavel_ai/processors/script_processor.py` |
| **ScoreTable loader** | `load_score_table(run_dir)` is the single reader that turns `results_judged.jsonl` + `results_deterministic.json` into long-form `ScoreRow`/`PopulationSample` rows. `read_judged_entries()` keeps the last entry per `(scenario_id, variant_id, trial)`. | `src/gavel_ai/core/score_table.py` |
| **Stats layer** | `stats.py` (pure numpy), `run_stats.py` (`compute_run_stats`, `load_or_compute_run_stats`, `compare_record_cells`, `compare_population_cells`, `finalize_comparisons`) producing `run_stats.json`. | `src/gavel_ai/core/stats.py`, `src/gavel_ai/core/run_stats.py` |
| **Compare / Gates** | `compare_runs()` pairs two runs by `(variant_id, judge_id, scenario_id)`; `evaluate_gates()` is pure; `GateStep` does the I/O; `resolve_baseline()` picks `milestone`/`previous`/id/path. | `src/gavel_ai/core/compare.py`, `gates.py`, `baselines.py`, `core/steps/gate_step.py` |
| **JudgeSpecs** | `judge_specs.json` records the judges that actually produced a run's scores (kind, effective threshold, direction, `config_hash`). | `src/gavel_ai/core/judge_specs.py` |
| **ReportInput builder** | `build_report_input(run_dir, eval_ctx)` is the one way a report gets data; shared by `oneshot run` (via `ReportRunnerStep`) and `oneshot report`. `RunData` in `report_runner.py` is an alias of `ReportInput`. | `src/gavel_ai/reporters/report_input.py` |
| **Scorers / PythonJudge** | `Scorer(Judge)` base with sync `score()`; six built-ins; `PythonJudge` loads a file/module callable or `Judge` subclass. | `src/gavel_ai/judges/scorers/`, `src/gavel_ai/judges/python_judge.py` |
| **Variant resolver** | `resolve_variants(eval_config, agents, prompt_exists)` turns every `variants` entry (string or inline `VariantSpec`) into a `LocalVariant` (model definition, prompt ref, label) or `ExternalVariant` (resolved subject config, label), or raises `VariantConfigError` listing every problem. The only variant lookup for oneshot/autotune: used by `ValidatorStep`, `ScenarioProcessorStep` and the `.config/variants.json` snapshot. Also `describe_variant`, `build_variants_snapshot`, `effective_config`, `variant_ids_from_snapshot`. | `src/gavel_ai/core/variants.py` |
| **Scenario filter** | `select_scenarios(scenarios, spec)` / `SelectedScenarioSource` back `oneshot run --scenarios` (1-based positions, `A-B` ranges, scenario ids; file order kept). `LocalFileSystemEvalContext(scenario_filter=...)` wraps the scenarios source, so the snapshot holds only selected scenarios. | `src/gavel_ai/core/scenario_filter.py`, `src/gavel_ai/core/contexts.py` |
| **Scaffolds** | `_BaseSystemUnderTest` (abstract base), `RemoteSystemUnderTest` (HTTP), `ScriptSystemUnderTest` (subprocess + `main()` entry point); `_materialize.py` for SHA-256-headed template generation. Intentionally isolated from `gavel_ai.core.*`. | `src/gavel_ai/scaffolds/` |

### Data Flow

```
CLI → Config Discovery → [Executor] → [Processor] → LLM Provider → [Judge] → [RunContext] → JSONL Artifacts → [Reporter] → HTML/MD
```

OneShot step order (`OneShotWorkflow`): `ValidatorStep → ScenarioProcessorStep → JudgeRunnerStep → ReportRunnerStep → GateStep` (`GateStep` appended only when `eval_config.gates` or `--fail-under` rules exist and gates are not disabled). `ReportRunnerStep` persists all artifacts first (judged results, deterministic results, judge specs, manifest, run stats), then renders the report from disk via `build_report_input`.

### Key Architecture Decisions

- **Immutability of Raw Results:** The `results_raw.jsonl` file is never modified after execution to ensure benchmarks are stable and reproducible.
- **Provider Agnosticism:** All LLM calls must go through the `ProviderFactory` and Pydantic-AI to prevent vendor lock-in.
- **OTel-First Observability:** Every significant execution step must emit an OpenTelemetry span rather than relying solely on traditional logging.
- **Statistics are a read-side layer over artifacts** (trustworthy-scores ADR-1): steps keep producing records; everything statistical (`analyze`, `report`, `compare`, gates) reads the run directory through one loader, so old and new runs share one code path.
- **Comparison happens inside one run, not across runs** (variant-overrides): arms of an experiment are variants of one run (same scenario snapshot, same judges, interleaved execution, paired statistics); inline variants make arms cheap to declare. Multi-run "studies" were deliberately not adopted. See Variant Overrides.

---

## Autotune Workflow

`AutotuneWorkflow` (`core/workflows/autotune.py`) runs an execute → judge → rewrite loop until convergence, orchestrated as a `CompositeStep` pipeline:

```
PrepareStep (seed runs/<id>/prompts.toml v1 from config/prompts/<name>.toml)
  → ValidatorStep
  → AutotuneIterationStep (loops up to tuning.max_rounds)
        ScenarioProcessorStep → JudgeRunnerStep → [convergence check] → TuneStep
  → AutotuneReportingStep (AutotuneReporter renders templates/autotune.html)
```

### Key Architecture Decisions (ADRs — see `.cicadas/active/feat-autotune/tech-design.md` while active; archived afterward)

- **`CompositeStep` base class** (`core/steps/base.py`): owns an ordered `child_steps` list and `run_children()`, which calls each child through `safe_execute()` so inner steps get the same error-policy handling, `.workflow_status` tracking, and OTel spans as top-level steps. `AutotuneIterationStep` subclasses it, calling `run_children()` once per iteration with an `IterationRunContext`.
- **`IterationRunContext` + `IterationEvalContext`** (`core/contexts.py`): lightweight per-iteration wrappers — `IterationRunContext` redirects `results_raw`/`evaluation_results`/`run_dir` to `iterations/iteration_N/` while sharing the outer run's `eval_ctx`/`run_logger`/`run_id`; `IterationEvalContext` wraps `LocalFileSystemEvalContext` and overrides `get_prompt()` to read the current iteration's version (`vN`) from `runs/<id>/prompts.toml`, falling back to the base eval context for `v1`. Without this override, every iteration would silently re-run the original `v1` prompt — the loop would never see TuneStep's rewrites. All other `EvalContext` methods delegate unchanged via `__getattr__`.
- **`TuningAgent` uses `ProviderFactory` directly** (`core/autotune/tuning_agent.py`): same factory `PromptInputProcessor` uses, one async call per iteration — no second LLM abstraction introduced.
- **Prompt versions live in `runs/<id>/prompts.toml`, not `config/prompts/`**: keeps the eval directory immutable/read-only during runs (multiple concurrent autotune runs against the same eval don't race); `v1` is seeded by `PrepareStep` from the eval's permanent prompt, `v2+` are appended by `TuneStep`. Promoting a winning version to permanent is a manual Builder step (copy the text into `config/prompts/<name>.toml` as a new version).
- **Convergence check fires before `TuneStep`** on the iteration that triggers it — avoids a wasted TuningAgent rewrite call for a prompt version that will never be used.
- **`AutotuneReporter(Jinja2Reporter)`**: overrides `_build_context()` and renders `templates/autotune.html` with vanilla-JS score progression (no chart library dependency), matching the `OneShotReporter` subclass pattern.

### Convergence

Checked in priority order each round — first match wins and is recorded as `convergence_reason`:
`max_rounds_reached` → `target_score_achieved` → `minimal_improvement` (`|current − previous| < convergence_threshold`) → `performance_degraded` (`avg_score` drop exceeds `degradation_tolerance`).

### Score normalization (critical convention)

All `avg_score` / convergence-threshold values are on the **0.0–1.0 scale** — the native scale of every judge type (DeepEval-backed and deterministic `classifier`/`regression` alike), so `AutotuneIterationStep`/`normalize_score()` is a pass-through, not a rescale. `convergence_threshold`, `target_score`, and `degradation_tolerance` in `TuningConfig` are all on this same 0.0–1.0 scale as the underlying `JudgeResult.score`.

---

## Data Models

### OutputRecord

`OutputRecord` is the unified in-pipeline type emitted by `ScenarioProcessorStep` and consumed by `JudgeRunnerStep` and `ReportRunnerStep`.

```python
class OutputRecord(BaseModel):
    scenario_id: str
    variant_id: str
    test_subject: str
    processor_output: str             # The literal LLM response
    timing_ms: float                  # Wall-clock latency
    tokens_prompt: int
    tokens_completion: int
    error: Optional[str] = None
    metadata: Dict[str, Any] = {}
    trial: int = 0                    # trials loop index (trustworthy-scores ADR-3)
    model_version: Optional[str] = None  # resolved model version; variant_id is now the variant KEY (ADR-2)
```

Key invariant: the composite record key is `(variant_id, scenario_id, trial)` everywhere — judge grouping in `JudgeRunnerStep`, the join in `ReportRunnerStep`, `EvaluationResult.trial`/`JudgedRecord.trial`, and the autotune join. `metadata` is excluded from `results_judged.jsonl` entries.

### JudgeResult

```python
class JudgeResult(BaseModel):
    score: float                      # 0.0-1.0 scaled score
    reasoning: str                    # LLM's explanation for the score
    evidence: str                     # Specific quotes or data supporting reasoning
```

### DeterministicRunResult / PerSampleDeterministicResult

New models for GT-comparison metrics (no LLM call). `DeterministicMetric` subclasses (`ClassifierMetric`, `RegressionMetric`) accumulate per-sample pairs and expose `compute()` which returns a population-level score via scikit-learn.

```python
class PerSampleDeterministicResult(BaseModel):
    scenario_id: str
    prediction: Optional[str] = None   # None when skipped before extraction
    actual: Optional[str] = None
    match: Optional[bool] = None       # ClassifierMetric only
    raw_score: Optional[float] = None  # Signed error, RegressionMetric only
    skip_reason: Optional[str] = None  # Set when sample is excluded from population metric

class DeterministicRunResult(BaseModel):
    metric_name: str
    judge_type: str                    # "classifier" or "regression"
    report_metric: str                 # scikit-learn metric name
    population_score: Optional[float]  # None if all samples skipped
    samples: List[PerSampleDeterministicResult]
```

Since trustworthy-scores, `DeterministicRunResult` also carries `variant_id`, `higher_is_better` (from `METRIC_DIRECTION[report_metric]`) and `details: Optional[ClassifierDetails]` (`labels`, `per_class` precision/recall/f1/support, `confusion_matrix` rows=actual, `average`); `PerSampleDeterministicResult` gained `trial` and `probability`. Classifier labels are normalized (`strip().lower()`) before they reach scikit-learn, so the population metric agrees with the per-sample `match` flag. `context.deterministic_metrics` is now `Dict[variant_id, Dict[metric_name, DeterministicRunResult]]` (one `DeterministicMetric` instance per `(variant, judge config)`).

Key invariant: deterministic results flow through `context.deterministic_metrics` → persisted to **`results_deterministic.json`** (`{"schema_version": 1, "results": [...]}`, always rewritten on a judge pass) → `ReportInput` → report. They are **never written to `results_raw.jsonl` or `results_judged.jsonl`**.

### TuningConfig / IterationMetadata / AutotuneRunSummary (autotune)

```python
class TuningConfig(BaseModel):
    """EvalConfig.tuning — required when workflow_type == 'autotune'."""
    max_rounds: int                              # required, >= 1
    convergence_threshold: float = 0.02          # |current - previous| < threshold (0.0-1.0)
    target_score: Optional[float] = None         # stop early once avg_score reaches this (0.0-1.0)
    degradation_tolerance: float = 0.05          # stop if avg_score drops by more than this
    tuning_agent_model: str                      # required; key in agents.json._models
    tuning_agent_temperature: float = 0.7

class IterationMetadata(BaseModel):
    """Persisted to iterations/iteration_N/metadata.json."""
    iteration: int
    prompt_version: str                          # "v1", "v2", ...
    score: float                                  # mean normalized score (0.0-1.0)
    improvement: float                            # current_score - previous_score
    judge_scores: Dict[str, float]                # per-judge mean score breakdown
    converged: bool
    convergence_reason: Optional[str]             # one of the four convergence criteria, or null

class AutotuneRunSummary(BaseModel):
    """Persisted to runs/<id>/run_summary.json; consumed by AutotuneReporter."""
    eval_name: str
    run_id: str
    total_iterations: int
    best_iteration: int
    best_score: float
    final_score: float
    converged: bool
    convergence_reason: Optional[str]
    iterations: List[IterationMetadata]
```

`EvalConfig` gained `workflow_type: Literal["oneshot", "conversational", "autotune"]` and `tuning: Optional[TuningConfig] = None` (additive, non-breaking). `StepPhase` gained `AUTOTUNE_ITERATION`, `TUNING` and (trustworthy-scores) `GATING`.

`runs/<id>/prompts.toml` (run-local, not the eval's permanent `config/prompts/`): `[v1]` seeded from the eval's prompt at `PrepareStep`; `[v2]`, `[v3]`, ... appended by `TuneStep` with `prompt`, `iteration`, and `avg_score` (normalized 0.0-1.0) fields.

---

## API & Interface Surface

### CLI Command Groups

```
gavel init [--eval-root DIR] [--force]
gavel oneshot <create|run|judge|compare|analyze|report|list|milestone>
gavel conv <create|generate>
gavel autotune <create|run>
gavel judges list [--json]
gavel skill ...        # installs the bundled Claude Code skill
```

`gavel init` initializes the project by writing `.gavel/config.json` with the chosen eval root. Idempotent; `--force` overwrites. All eval-touching commands emit a soft yellow warning to stderr if `.gavel/config.json` is absent (suppress-able by running `gavel init` first).

`gavel oneshot create` accepts:
- `--type local|in-situ|external` — eval type; in-situ skips prompt generation; `external` scaffolds a closed-box eval targeting an out-of-process system under test
- `--template default|classification|regression|conversational` — scaffold template; classification/regression wire deterministic judges

**`--type external`** scaffolds *both* transport variants so the builder can pick whichever fits, rather than a separate `closed-box` command group (config-driven target inside `oneshot`, not a distinct workflow). Since variant-overrides it writes `variants: ["baseline"]` (a label) and an `agents.json` holding only `_models` (the judges' models; `generate_agents_config(..., include_agents=eval_type != "external")`); no agent entry is needed to execute. (Here "transport variants" means the two scaffolded test subjects, not `eval_config.variants`.)
- `scripts/sut_script_scaffold.py` (subclasses `ScriptSystemUnderTest`) — active, `test_subjects[0]`, `system_id: "sut-script"`, `command` is an **absolute path** (`ScriptInputProcessor` runs the subprocess with a fresh per-scenario temp dir as `cwd`, so a relative path never resolves).
- `scripts/sut_http_scaffold.py` (subclasses `RemoteSystemUnderTest`) — inert placeholder, `system_id: "sut-http"`, `judges: []`.

**Judge pooling caveat**: `JudgeRunnerStep` sums `subject.judges` across *every* entry in `eval_config.test_subjects`, not just index 0 (only SUT *execution* reads index 0 exclusively). The inactive scaffolded subject is given `judges: []` for this reason — a non-empty judges list on a dormant subject still executes and double-judges every run. Switching the active variant means moving both the subject's position and its `judges` list.

`gavel oneshot run --eval NAME [--scenarios F] [--no-gates] [--fail-under JUDGE=VALUE]... [--eval-root DIR]` runs the workflow (`--scenarios` selects scenarios via `core/scenario_filter.py` — e.g. `7-8`, `1,3,5-9`, `clip-07`; it was accepted but ignored before PR #10; an empty, malformed or out-of-range selection exits 2 before a run is created, and `manifest.json` records `scenario_filter`), prints the run summary, a Scores table, a Variant comparison table (2+ variants) and a Gates table (when gates ran). **Exit codes** (`cli/exit_codes.py`): `0` ok, `1` error (Rich panel on stderr, no stack trace), `2` usage error (Click/Typer; `--fail-under` malformed), `3` gate failed (`EXIT_GATE_FAILED`). `typer.Exit(3)` is raised outside the broad `except Exception` in `run`.

`gavel oneshot compare --eval NAME [--run ID] [--baseline ID|PATH|milestone|previous] [--top N=5] [--json] [--fail-on-regression] [--fail-under JUDGE=VALUE]... [--no-gates]` pairs a candidate run (default latest) with a baseline (default `milestone`), writes `compare_<baseline>.json`/`.md` into the candidate run dir, and exits 3 when a gate fails or (`--fail-on-regression`) any comparison regressed. It evaluates gates against the baseline given on the command line, not `gates.baseline`, and never writes `gates.json`. `--json` keeps stdout pure (it uses a dedicated stderr-only logger).

`gavel oneshot judge --run ID` re-scores a run with the live eval config: rewrites `results_judged.jsonl` whole, rewrites `results_deterministic.json`, `judge_specs.json`, `run_stats.json`, deletes stale `gates.json` and `compare_*` files (with a notice) and preserves the manifest's original `timestamp`/`duration_seconds` and milestone fields. It never evaluates gates. `gavel oneshot report --run ID` renders the same report `run` writes (via `build_report_input`). `gavel judges list` shows every registered judge type with kind, source, needs-model and rejected-plugin status.

`gavel oneshot analyze --run RUN_ID [--eval NAME] [--eval-root DIR]` computes performance metrics from `results_raw.jsonl` — success/error counts and error rate, latency avg/p50/p95, throughput, token totals — via `core/run_metrics.py::compute_run_metrics()` (pure function, transport-agnostic; reads `OutputRecord.timing_ms`/`tokens_prompt`/`tokens_completion`/`error`/`timestamp` directly, not from `metadata`), then a Scores table from `run_stats.json` (recomputed in memory, not rewritten, when absent or stale).

`gavel autotune create --eval NAME [--eval-root DIR] [--force]` scaffolds an autotune eval directory: `eval_config.json` (`workflow_type: "autotune"` + a `tuning` block), `agents.json` (registers a test-subject model and, by convention, a separate-provider judge model — see Common Mistakes), `config/prompts/<name>.toml` (v1 seed prompt), and `data/scenarios.json` pre-populated with working sample scenarios (mirrors the `oneshot create` scaffold convention so `gavel autotune run` works immediately without edits). Uses `--eval` (not a positional eval-name arg) to match the rest of the CLI's option-based pattern.

`gavel autotune run --eval NAME [--run RUN_ID] [--eval-root DIR]` executes the optimization loop; `--run` resumes a previously interrupted run by ID (continuing from the last completed iteration recorded in `.workflow_status`).

### External Dependencies

| Service / API | Purpose | Auth method |
|---------------|---------|-------------|
| Anthropic API | Claude models | `ANTHROPIC_API_KEY` |
| OpenAI API | GPT models | `OPENAI_API_KEY` |
| Google Vertex | Gemini models (AI Studio: `GOOGLE_API_KEY`; Vertex AI: `project`+`location`+ADC) | `GOOGLE_API_KEY` or `GOOGLE_APPLICATION_CREDENTIALS` |
| Ollama | Local model execution | Instance URL (default: localhost:11434) |

---

## Implementation Conventions

### Naming

| Construct | Convention | Example |
|-----------|-----------|---------|
| Functions/Methods | `snake_case` | `run_evaluation()` |
| Classes | `PascalCase` | `RunContext` |
| JSON Fields | `snake_case` | `"variant_id"` |
| Log Levels | Standard Python | `logging.INFO` |

### Key Patterns

- **Error Handling:** Use custom exceptions from `gavel_ai.core.exceptions`. Never swallow transient API errors; use the built-in retry logic. `core/issue_classifier.py::classify(exc)` maps exceptions to three tiers: `ERROR` (HTTP 4xx/5xx, rate limits, unclassified), `WARNING` (schema/config validation failures). `EvalConfig.error_policy` (`ErrorPolicy` model) carries `exit_on_error: bool = True` and `exit_on_warning: bool = False`. `Step.safe_execute()` accepts `error_policy` and raises `RunPolicyError` immediately when a classified tier exceeds the configured threshold (fail-fast; `RunPolicyError` is never re-wrapped). `ScenarioProcessorStep` applies the same policy per-scenario using `collect_all` executor mode: error records are always written before the policy check fires.
- **DeepEval judge types & thresholds:** `deepeval.geval`, `.hallucination`, `.answer_relevancy`, `.faithfulness`, `.contextual_precision`, `.contextual_recall`, `.contextual_relevancy`, `.toxicity`, `.conversation_completeness`, `.conversational_geval`, `.turn_relevancy` (default threshold 0.5). Recommended: Toxicity 0.85-0.95; ConversationCompleteness 0.70-0.85; AnswerRelevancy/Faithfulness 0.65-0.80.
- **Judge config naming:** use `name` and `type` (not `id`/`judge_type`). `ResultsExporter`/`ReJudge` no longer exist; the config hash utility is `storage/utils.py::compute_config_hash`; re-judging is `gavel oneshot judge`.
- **Atomic artifact writes:** derived artifacts (`results_judged.jsonl`, `results_deterministic.json`, `judge_specs.json`, `run_stats.json`, manifest, compare/gates files) are written with `storage/utils.py::atomic_write_text` (temp file + `os.replace`).
- **Test infrastructure:** `tests/conftest.py` provides `eval_builder` (real on-disk eval dir) and `fake_llm` (patches `ProviderFactory` in `prompt_processor`); `tests/run_dir_builder.py` builds run directories; `tests/fixtures/eval_root/support-bot/runs/` holds fixture runs. `tests/` is not a package. Targets: 100% line coverage on `core/stats.py` and `core/gates.py`.
- **Testing:** New features MUST include unit tests in `tests/unit` and, if they touch execution, integration tests in `tests/integration`.
- **OTel Spans:** Use the `tracer` from `gavel_ai.telemetry` to wrap LLM calls and judge evaluations.
- **Step Tracking:** `Step.safe_execute()` calls `context.mark_step_complete(self.phase)` on success. `LocalRunContext` appends entries to `{run_dir}/.workflow_status` (JSONL, append-only). On init, `StepPhase.PREPARE` is written after `snapshot_run_config()`. Call `context.get_completed_steps()` to read the log.
- **Snapshot:** `LocalRunContext.snapshot_run_config()` copies `config/`, `prompts/`, and scenarios to `{run_dir}/.config/` and writes `snapshot_metadata.json`. Prompt copies land in `.config/prompts/`. It also writes `.config/variants.json` from the resolver output (configured values, `provider_auth` omitted; skipped with a run-log line when variants do not resolve), and `config_hash` covers it.
- **Variant identity readers:** anything that needs variant ids calls `EvalConfig.variant_ids()` (live config) or `core/variants.py::variant_ids_from_snapshot(run_dir)` (past run); never `str(entry)` or `list(eval_config.variants)`, which would yield a dict repr for inline variants.
- **Judge config TOML:** Set `config_ref: "name"` on a `JudgeConfig` to load `config/judges/{name}.toml` at run time. `JudgeRunnerStep` resolves and merges TOML into `judge_config.config` before passing to `JudgeExecutor`. Use `LocalFileSystemEvalContext.get_judge_config(name)` to load directly (result is cached).
- **Judge config Markdown:** Set `markdown_path: "relative/path.md"` on a `JudgeConfig` to load judge config from a Markdown file. `JudgeRunnerStep._load_markdown_judge_config()` parses `## Criteria`, `## Evaluation Steps`, `## Threshold`, and `## Guidelines` sections. Path must remain within the eval dir (path traversal rejected with `ConfigError`). Merged after `config_ref` resolution; markdown fields take precedence.
- **Judge criteria templating:** `criteria` (str) and each item in `evaluation_steps` (list) support `{{key}}` substitution. `JudgeRunnerStep._render_judge_template()` applies replacements using scenario fields (`_build_render_context()`: dict inputs unpacked, string inputs become `{"input": value}`, metadata keys merged). Unknown `{{key}}` placeholders are left unchanged.
- **Prompt templates:** Use `{{var}}` syntax in `.toml` prompt files. `ScenarioProcessorStep` validates placeholder→scenario field mapping at run-start for `local` evals (once per distinct variant prompt ref, all refs before any variant runs) and raises `ConfigError` early rather than sending literal placeholder text to the LLM. The renderer is a lightweight regex substitution — literal `{` and `}` in prompt text (JSON examples, code snippets) are passed through unchanged.
- **Token extraction:** `ProviderFactory` reads `response.usage.input_tokens` / `response.usage.output_tokens` (pydantic-ai `RunUsage` fields). `timing_ms` on `OutputRecord` is sourced from `metadata["total_latency_ms"]` (aggregated by `PromptInputProcessor`).
- **CLI error display:** Failed runs print a Rich panel to stderr with the human-readable cause and the exact path to `run.log`. Full stack traces are logged via `exc_info=True` in `Step.safe_execute()` and `OneShotWorkflow.execute()`. `OneShotWorkflow.run_ctx` is set before execution begins so the log path is always available on failure.
- **Eval root resolution:** `cli/common.py::resolve_eval_root(eval_root_str)` applies 4-tier resolution: explicit `--eval-root` CLI flag → `GAVEL_EVAL_ROOT` env var (handled by Typer `envvar=` param) → `.gavel/config.json["eval_root"]` → `.gavel/evaluations` default. All eval-touching commands accept `--eval-root` via `Annotated[Optional[str], typer.Option("--eval-root", envvar="GAVEL_EVAL_ROOT", ...)] = None` — the `None` default is critical so direct Python calls in tests receive `None`, not Typer's `OptionInfo` object.
- **Packaging (library use):** `pyproject.toml` declares `[tool.setuptools.packages.find] where = ["src"]` and `[tool.setuptools.package-data] gavel_ai = ["reporters/templates/*"]` so `pip install gavel-ai` or `uv add gavel-ai` from an external project picks up all modules and Jinja2 templates.
- **DeterministicMetric routing:** `JudgeRunnerStep` partitions judges by checking the class registered in `JudgeRegistry`. Types `"classifier"` and `"regression"` route to the deterministic inline loop (synchronous, no `JudgeExecutor`). All other types route to `JudgeExecutor` (LLM path). Results stored in `context.deterministic_metrics: Dict[str, DeterministicRunResult]`.
- **Score averaging exclusion:** `OneShotReporter` skips judge scores for `(scenario_id, variant_id)` pairs where `OutputRecord.error` is not None. HTML template shows `(N skipped)` annotation per variant/judge when exclusions occurred. Statistics follow the same rule (errored rows never enter a mean; see Trustworthy Scores).
- **Scaffold convention — cross-provider judge:** `gavel oneshot create`/`conv create`/`autotune create` all register a *different*-provider model for the LLM judge than the test-subject model (e.g., test subject on `claude-haiku` / Anthropic, judge on `gpt-5-mini` / OpenAI) to avoid same-model self-evaluation bias. This means a freshly scaffolded eval needs **both** `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` set (real values, not the `{{VAR}}` placeholders) before `run` succeeds — if you only have one provider's key, edit the judge's `"model"` field in `eval_config.json` to point at a model your configured provider supports (and prune the unused `_models` entry from `agents.json`).

---

## External Runner

### Overview

`test_subject_type: "external"` delegates scenario execution (and optionally judging) to a process outside gavel's own runtime. Two transports are supported, selected by `TestSubject.protocol` (or `JudgeConfig.protocol` for external judges):

| Transport | Trigger | Wire mechanism |
|-----------|---------|----------------|
| `"http"` | `ExternalHttpProcessor` | HTTP POST via `httpx`; request body is an `ExternalTaskRequest` JSON payload; response is an `ExternalResponseEnvelope` JSON body |
| `"script"` | `ScriptInputProcessor` | `asyncio` subprocess; request written to `{tmpdir}/{request_filename}` (default `request.json`) before launch; response read from `{tmpdir}/{response_filename}` (default `response.json`) after exit |

Both transports share the same `ExternalTaskRequest` / `ExternalJudgeRequest` request models and the `ExternalResponseEnvelope` response model.

`ScenarioProcessorStep` builds the outbound payload for both transports as a dict satisfying `ExternalTaskRequest`: `scenario_id`, `scenario_input` (the scenario's raw `input`), `rendered_prompt` (falls back to `str(scenario.input)` — external subjects have no prompt template to render), `custom_config` (the variant's resolved `config` dict; for a string variant, the subject's base `config` unchanged), and `metadata` (always carrying `variant_id`, stamped per variant by `_stamp_variant`). Inputs are built per variant by `build_http_inputs(config, scenarios)` / `build_script_inputs(config, scenarios)` in `scenario_processor.py`; for script subjects `script_timeout(config, default)` sets the per-variant `ProcessorConfig.timeout_seconds` (`Union[int, float]`) from `config.timeout`, else `async.task_timeout_seconds`, and `ScriptSystemInput.env` (from `config.env`) is merged over a copy of `os.environ` for that subprocess only (empty `env` inherits unchanged). External records carry `model_version: null`; the record label is `system_id`. All four required/used fields must be present or the scaffold SDK's `_BaseSystemUnderTest._parse_and_validate` rejects the request before `handle()` ever runs.

### Two-Tier Failure Model (ADR-3)

| Tier | `ExternalOutcome` enum | Meaning | Default halt behaviour |
|------|------------------------|---------|------------------------|
| Tier 1 | `PROCESS_FAILURE` | Transport-level failure: HTTP 4xx/5xx, connection error, timeout, non-zero subprocess exit, missing/invalid response document | Halt (`abort_on_exec_failure=True`) |
| Tier 2 | `PROCESS_SUCCESS_WITH_ISSUE` | Transport succeeded; response envelope carries `issue` with `status: "ok"` | Continue (`abort_on_process_error=False`) |

`classify_external_outcome(outcome, abort_on_exec_failure, abort_on_process_error, adapter)` maps outcome + policy flags to an issue tier string (`"ERROR"` / `"WARNING"`) which is stored in `ProcessorResult.metadata["external_tier"]`. The pipeline's `error_policy.should_halt(tier)` controls the actual halt decision — processors never raise for classified outcomes.

### Response Envelope

```python
ExternalResponseEnvelope:
    status: "ok" | "error"
    result: Optional[Dict[str, Any]]        # task output or judge score/reasoning
    metadata: Dict[str, Any]                # timing_ms, turns, custom fields
    issue: Optional[ExternalIssue]          # present on Tier-2 or status=error
    trace_id: Optional[str]                 # echo of inbound trace_id

ExternalIssue:
    code: str                               # stable documented code
    level: "error" | "warning"
    message: str
```

`envelope.output_text()` is what both transports store as `processor_output`: `result.output` (JSON-encoded when not a string), else the whole `result` as JSON, else `""`. `envelope.result_fields()` (the other `result` keys, only when `output` is present) goes to `metadata.result_fields`. Before PR #10 the whole `result` object was stored, so judges saw JSON.

### Judge Delegation

`JudgeRunnerStep._execute_external_judge()` is invoked when `JudgeConfig.protocol` is set. It constructs an `ExternalJudgeRequest` (scenario_id, processor_output, rendered criteria, expected_behavior, custom_config, trace_id) and routes to `ExternalHttpProcessor` or `ScriptInputProcessor`. `JudgeConfig.system_id` is written as `judge_id` on the resulting `JudgedRecord`.

### Scaffolds Package

`gavel_ai.scaffolds` provides base classes for external system authors to build compliant SUT integrations. The package is intentionally isolated (no `gavel_ai.core.*` imports) so it can be installed in a separate service environment.

- `_BaseSystemUnderTest.process(raw_dict)`: full parse-validate → `handle()` → assemble lifecycle; emits structured log line with `trace_id` per invocation; wraps `handle()` exceptions into `status: "error"` envelopes automatically.
- Subclasses implement only `handle(request: ExternalTaskRequest) -> dict | ExternalIssue`.
- `ScriptSystemUnderTest.main()`: reads `request.json` from `argv[1]`, calls `process()`, writes `response.json` to `argv[2]` — entry point for subprocess scripts.
- `_materialize.py`: writes scaffold template files with a SHA-256 header so gavel can detect user modifications before overwriting.

### ADR-10 Adapter Seam

All external processors and `JudgeConfig` accept an `adapter` field (default: `"gavel"`). Only `"gavel"` is implemented in the current MVP; the field reserves a forward-compat path for plugging in custom protocol translators without schema changes.

### Schema Reference

`docs/specs/schema-external-runner.md` documents all external runner config fields, request/response schemas, and the two-tier failure model in detail.

---

## Trustworthy Scores (statistics, compare, gates, scorers)

Added by the `trustworthy-scores` initiative (5 partitions: scoring-foundations, run-statistics, compare-and-gates, scorer-library, ml-metrics, plus review fixes). Goal: a score is reported with uncertainty, comparisons are paired and significance-tested, and CI can fail a build on a regression.

```mermaid
flowchart LR
  raw[results_raw.jsonl<br/>append-once] --> J[JudgeRunnerStep<br/>prepare_judge_configs]
  J --> R[ReportRunnerStep<br/>persist then compute]
  R --> jd[results_judged.jsonl<br/>rewritten whole]
  R --> det[results_deterministic.json]
  R --> js[judge_specs.json]
  jd & det & js --> ST[load_score_table]
  ST --> RS[run_stats.json]
  RS --> RI[build_report_input -> report.html]
  RS --> G[GateStep -> gates.json]
  ST --> C[compare_runs -> compare_*.json/.md]
  C --> G
```

### Key Decisions (from the initiative ADRs)

1. **One ScoreTable, read from disk (ADR-1).** `load_score_table(run_dir)` is the only parser of judged scores: per-record rows `ScoreRow(variant_id, judge_id, scenario_id, trial, score, errored)` and `PopulationSample` rows for deterministic metrics. Judge metadata (kind, effective threshold, direction, metric params, `config_hash`) comes from `judge_specs.json`, not the `.config/` snapshot, because `oneshot judge` scores with the live config and judge TOML/Markdown files are not snapshotted. Runs without `judge_specs.json` fall back to the `.config/eval_config.json` snapshot, then the current config, with a WARNING. Errored rows (SUT error or the judge entry's own `error`) carry no score for statistics.
2. **Variant identity (ADR-2).** `OutputRecord.variant_id` is the configured variant key (entry of `eval_config.variants`); the resolved model version moved to `model_version`. Two agent variants on one model previously collided in every `(scenario_id, variant_id)` join. `ValidatorStep` rejects duplicate variants and duplicate judge ids (judge id = `JudgeConfig.judge_id` = `system_id or name` for external judges, else `name`). `compare` maps legacy baselines (variant id == model version) only when unambiguous, else lists them unmatched and asks for a re-run baseline.
3. **Trials (ADR-3).** `eval_config.execution.trials` (default 1, max 100, helper `get_trials()`): `ScenarioProcessorStep` runs one sequential executor pass per trial per variant and stamps `trial` on each record (progress label e.g. `"a trial 2/3"`; `core/executor.py` unchanged). Per-scenario telemetry entries are overwritten per trial.
4. **Cluster bootstrap + permutation + Holm (ADR-4), pure numpy (`core/stats.py`).** The scenario is the resampling unit (trials of a scenario are correlated); a scenario's score is the mean of its non-errored trials, the point estimate is the mean of those means. CI = percentile bootstrap (`stats.bootstrap_samples`, default 2000, level `ci_level` 0.95). Paired comparison on shared scenarios: delta CI by bootstrap, p-value from a two-sided **sign-flip permutation test, exact when n <= 12**, else `permutation_samples` (default 10,000) draws; all-zero deltas give p=1.0, n<2 gives `insufficient_data`. Holm-Bonferroni across the judges of one family (one variant pair, or one variant across two runs). Verdict `improved`/`regressed` requires `p_adjusted < alpha` and `|delta| >= min_effect`, direction-adjusted by `higher_is_better`. `mde = 2.8 x SE` (80% power). Population metrics (f1, mcc, ...) bootstrap by resampling scenarios and recomputing via the single `compute_population_metric()`; the comparison permutation swaps each scenario's samples between sides; both use `population_bootstrap_samples` (default 1000), so the p floor is about 1/1001. Mean-decomposable metrics (accuracy, MAE, MSE, RMSE) have a vectorized fast path. In-house numpy was chosen over scipy (shifting API, no cluster resampling), statsmodels and pandas. Errored records are excluded rather than imputed as zero (survivorship bias is surfaced via `VariantStats.error_rate`, compare warnings and `gates.max_error_rate`).
5. **Reproducibility.** Every RNG is `default_rng(SeedSequence([stats.seed, crc32(cell_key)]))` with keys like `ci|variant|judge`, so results are order-independent; `run_stats.json` holds no timestamps and is byte-identical on recompute. It embeds the `StatsConfig` used and is reused only when that equals the current config and no scoring input (`results_judged.jsonl`, `results_deterministic.json`, `judge_specs.json`) has a newer mtime.
6. **Single metric function (ADR-4/8).** `compute_population_metric(report_metric, y_true, y_pred, *, probabilities, params)` in `judges/deterministic_metric.py` is the only implementation of each classifier/regression metric; `ClassifierMetric.compute()`, `RegressionMetric.compute()` and the bootstrap in `run_stats.py` all call it, so new metrics get CIs and comparisons for free. `METRIC_DIRECTION` declares direction for every `SKLEARN_METRIC_REGISTRY` key (lower is better for MAE/MSE/RMSE/median AE/MAPE/max_error/log_loss/brier). `metric_params` come from `DeterministicMetric.metric_params_from(cfg)` so judge specs and live metrics cannot diverge. Classifier default `average` stays `weighted`; the regression default `report_metric` is `mean_absolute_error`.
7. **Gates (ADR-7).** `GateStep` runs after `ReportRunnerStep`, never fails the workflow for a quality outcome; `evaluate_gates()` (pure, `core/gates.py`) returns a `GateReport`; `oneshot run`/`compare` map `passed is False` to **exit code 3** (exit 2 is Click's usage error, exit 1 is "gavel broke"). Rules (`GateRule`, exactly one of `min_mean`, `max_mean`, `min_ci_low`, `min_pass_rate`, `max_regression`) plus `gates.max_error_rate` and `gates.baseline` (`milestone` default | `previous` | run id | path), `on_missing_baseline: skip|fail`. **`max_regression` uses the unadjusted `p_value`** (with `require_significance`, default true) and the result says `(unadjusted)`; when it passes but `mde > value` it carries an `underpowered` note. **Gates fail closed**: missing stats, no CI (n<2), or an uncomputable comparison is FAIL; a missing baseline follows `on_missing_baseline`; `*` regression rules emit SKIP rows for cells absent from the baseline (skips never fail). `compare` evaluates the same rules plus `--fail-under` but does not write `gates.json`. `GateRule`/`GatesConfig`/`StatsConfig` use `extra="forbid"` (a typo must not disable a gate); `EvalConfig` stays `extra="ignore"`, so `ValidatorStep` warns (difflib suggestion) on unknown top-level keys.
8. **Scorers are Judges (ADR-5).** `Scorer(Judge)` (sync `score()` wrapped by async `evaluate()`) runs through the existing `JudgeRegistry` -> `JudgeExecutor` lane, so persistence/report/statistics need no new lane. Built-in types: `exact_match`, `contains`, `regex`, `text_similarity`, `json_valid`, `json_schema`. Class attributes `kind` (`llm`/`scorer`/`plugin`/`deterministic`; `external` whenever `protocol` is set), `needs_model`, `default_threshold` are read with `getattr` defaults; `JudgeRegistry.kind_of_class()` falls back to `deterministic` for `DeterministicMetric` subclasses. Effective threshold = `config.config["threshold"]`, else `config.threshold`, else class `default_threshold` (None means no pass/flake rate). Optional `preflight(scenarios)` raises `ConfigError` before any model call (generalizes the GEval expected-output check, now `DeepEvalJudge.preflight`). Scorers never raise on bad output (score 0.0 with reasoning); only bad config/scenario data raises.
9. **Plugin trust model (ADR-6).** `type: "python"` takes `config.callable`: `"rel/path.py:symbol"` (resolved against `_gavel_eval_dir`, confined with `is_relative_to`, loaded as module `gavel_user_judges.<sha1(path)[:10]>`) or `"module:symbol"`; the symbol is a function `(scenario, output, config)` (sync/async) or a `Judge` subclass; out-of-range scores raise `JudgeError` (no clamp). Third-party types arrive via the **`gavel_ai.judges` entry-point group**, loaded lazily once: names must be namespaced (contain `.`), must load to a `Judge` subclass (not `DeterministicMetric`), must not collide with a registered type, and a type offered by two distributions is registered by neither; every rejection is stored in `JudgeRegistry._rejected` and surfaces only when an eval uses the type (`create()` raises `JudgeError`) and in `gavel judges list` (`status: rejected`). **Plugin code runs in-process with full privileges, no sandbox** — the same trust boundary as `protocol: "script"` SUTs. `prepare_judge_configs()` injects reserved keys `_gavel_eval_dir` and `field_mapping` into every in-process judge (not external judges, whose config is sent remotely). `json_schema` resolves only local `$ref`s (no remote retrieval).
10. **`judge_specs.json` (ADR-1/6).** `prepare_judge_configs(context, *, run_preflight=True) -> PreparedJudges` (`core/steps/judge_runner.py`) works on deep copies (the cached eval config is never mutated) and returns `configs`, `resolved` (pre-templating, input of `config_hash`), `external`, `per_record`, `deterministic`, `eval_dir`. `config_hash` = sha256 of the resolved, un-templated config (after `config_ref`/`markdown_path`, before criteria templating) including the content hash of files named inside the eval dir (`callable` targets, `*_path` keys) and excluding `_gavel_*`, `api_key`, `base_url`. Compare warns "judge changed" only when both runs recorded specs.
11. **`results_judged.jsonl` is rewritten whole (ADR-10).** Derived data: each judge pass writes it atomically (`storage/utils.py::atomic_write_text`, temp file + `os.replace`), merging `JudgeExecutor` evaluations with external-judge records on `(scenario_id, variant_id, trial)`; this fixes duplicate entries after `oneshot judge`, missing external judges in reports, and `oneshot report` rendering a poorer report than `run`. `results_raw.jsonl` stays append-once. The report is always rendered from the run directory by `build_report_input`. Readers keep the last entry per record for pre-existing duplicated files.
12. **`model_parameters` passthrough (ADR-9).** `ProviderFactory.create_agent()` builds pydantic-ai `ModelSettings` from `model_parameters` (`to_model_settings`; supported keys `temperature, max_tokens, top_p, seed, presence_penalty, frequency_penalty, stop_sequences, timeout`; others dropped with one WARNING per `(model_id, key)`). Providers silently ignore keys they do not read, so there is no per-provider filtering. Agent-level `model_parameters` are merged over the model's (`{**model, **agent}`), now in `core/variants.py` (then inline `set` overrides on top) for oneshot/autotune and still in the conversational step's own string-variant lookup. All `create_agent` callers (conversational, autotune tuning agent, generate step) now honor the parameters.
13. **Statistics never crash a completed run.** `ReportRunnerStep` wraps `load_or_compute_run_stats(write=True, force=True)`; on failure it logs ERROR with `exc_info`, deletes any stale `run_stats.json` and continues; gates then fail closed. CLI-path code must pass the application logger (`log=`) into `run_stats`/`build_report_input`: module loggers propagating to root crash `CliRunner` under pytest `log_cli`.

### Module summary

| Module | Role |
|--------|------|
| `core/stats.py` | Pure numpy: `cell_rng`, `scenario_means`, bootstrap CI/SE helpers, `paired_bootstrap_delta`, `paired_permutation_pvalue`, `holm_adjust`, `flake_rate`, `within_scenario_std`, `verdict`, `min_detectable_effect` (`MDE_MULTIPLIER = 2.8`). Imports no pipeline code. |
| `core/run_stats.py` | `RunStats`, `VariantStats`, `JudgeStats` (mean, std, CI, pass rate + CI, flake rate, within-scenario std, SE, MDE, `population`), `PairedComparison`, `ScenarioDelta`; `low_power_note()` (n < `stats.low_power_scenarios`, default 20). |
| `core/compare.py` | `compare_runs(baseline_dir, candidate_dir, cfg, *, top_n, baseline_spec, eval_name)` -> `CompareResult` (raises `ConfigError` on zero shared scenarios; both sides restricted to shared scenarios; Holm family = one candidate variant across judges); `render_compare_markdown`, `write_compare_artifacts`. |
| `core/gates.py` | `GateResult`, `GateReport`, `parse_cli_rule` (`JUDGE=VALUE` -> `min_mean`), `evaluate_gates`. |
| `core/baselines.py` | `resolve_baseline`, `list_run_dirs`, `read_manifest`, `display_run_id`; ordering by run id (creation time), never manifest timestamp. |
| `core/steps/gate_step.py` | Reads `run_stats.json` only, resolves baseline, runs compare if a regression rule exists, writes `gates.json`, sets `run_ctx.gate_report` (also on `IterationRunContext`). |
| `cli/stats_tables.py`, `cli/compare_tables.py`, `cli/exit_codes.py` | Rich tables for Scores/Variant comparison/Gates/compare output; `EXIT_OK=0, EXIT_ERROR=1, EXIT_USAGE=2, EXIT_GATE_FAILED=3`. |
| `reporters/report_input.py`, `oneshot_reporter.py`, `templates/oneshot.html`, `_classifier_details.html` | Report shows `mean [lo, hi] . n N` cells, a `#comparison` section and jump bar (only with a comparison; anchors `#summary #comparison #performance #scenarios #deterministic-judges`), per-class table + confusion matrix partial, collapsed other-trials list (trial 0 is the displayed cell; summaries use every trial). |

### Config additions (`models/config.py`)

- `execution.trials` (int, default 1). `stats` (`StatsConfig`: `ci_level` 0.95, `bootstrap_samples` 2000, `population_bootstrap_samples` 1000, `permutation_samples` 10000, `seed` 0, `alpha` 0.05, `min_effect` 0.0, `reference_variant` default `variants[0]` (validated to exist), `low_power_scenarios` 20).
- `gates` (`GatesConfig`: `baseline`, `on_missing_baseline`, `max_error_rate`, `rules: [GateRule]`; `GATE_CONDITIONS` exported). Structural gate errors surface as pydantic `ValidationError` (path `gates.rules.N`) before any model call; unknown judge/variant and `min_pass_rate` without a threshold are `ConfigError`s.
- Classical-ML metrics: classifier `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa`, `roc_auc`, `log_loss`, `brier` (plus existing accuracy/f1/fbeta); regression `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error`, `max_error` (plus existing). Probability metrics need `probability_field` (scalar for binary with `positive_label`, or `{label: p}`; roc_auc is one-vs-rest; `brier` multiclass sum-over-classes). A metric undefined for a sample set returns `population_score=None` with a WARNING (NaN draws are ignored in the bootstrap; CI is None when under 2 draws survive).

### Behavior changes shipped (call out in release notes)

`model_parameters` now take effect in every workflow; classifier labels normalized; deterministic metrics per variant; `variant_id` is the variant key; unregistered judge type, duplicate variant and duplicate judge id are now validation errors; `JudgeStats.mean` is scenario-weighted (record-weighted before; identical at trials=1 with no errors); `context.deterministic_metrics` shape changed (in-memory only).

### Known limitations

- `compare` JSON/markdown carry paired means only, not per-side CIs; `--fail-on-regression` is not recorded in `CompareResult`.
- Generic-path population comparisons are slow (f1 about 5 s per paired comparison at 1,000 scenarios); the 3 s target holds only for cells and decomposable metrics.
- `RunStats` has no inputs hash (mtime check stands in); run ids have one-second resolution (e2e tests sleep 1.1 s between runs).
- `tests/test_project_structure.py` has pre-existing failures in a fresh worktree (empty untracked dirs).

---

## Variant Overrides (inline variants)

Added by the `variant-overrides` initiative (released as 0.5.0; 3 partitions: `feat/variant-resolver`, `feat/variant-execution`, `feat/variant-scaffolds-docs`). Goal: one run can compare models, model parameters, prompt versions or external-subject configurations without an `agents.json` agent per combination, and external subjects can vary at all.

### Why not "studies"

TeamEval (a gavel fork) replaced in-run variants with *studies*: one single-variant run per arm, linked by a manifest, with a comparability fingerprint, child processes, suffixed run ids and resume. Gavel did **not** port this. In-run variants already give comparability by construction (same scenario snapshot, same judges, interleaved execution so no time drift between arms) and paired statistics (`run_stats.json`, `oneshot compare`, gates); most of the studies design exists to recover those properties across independent runs. The one idea taken over is the arm `set:` syntax: dotted-path overrides on a base, validated, with locked areas and rejection of identical arms. Explicitly not wanted: multi-run orchestration, Cartesian grid syntax, per-variant scenarios/judges, per-variant resume (conflicts with append-once `results_raw.jsonl`).

### Key decisions (ADRs)

1. **Closed per-variant view, not generic paths (ADR-1).** `set` paths are interpreted against a small typed view, never against `EvalConfig`: local `model`, `model_parameters.<name>` (`SUPPORTED_MODEL_SETTINGS`), `prompt`; external `config.<key>` / `config.<key>.<subkey>` (map keys only) with per-protocol key sets (`EXTERNAL_KEYS`: http `endpoint, method, trace_header, headers, auth`; script `command, request_filename, response_filename, timeout, env`). Scenarios, judges, stats, gates, error policy, trials and concurrency are unreachable by construction rather than by a deny-list, and every allowed key is one the transport actually reads. A generic deep-setter / JSONPath dependency was rejected for that reason.
2. **One resolver (ADR-2).** `resolve_variants()` is called by `ValidatorStep` (reports problems) and by `ScenarioProcessorStep` (re-resolves rather than trusting a cached result) and by the snapshot, so validation and execution cannot disagree. It keeps the string semantics exactly (`_models` first, then agents, shallow parameter merge) and collects every problem before raising `VariantConfigError`. Side effect: an incomplete `_models` entry now fails in validation instead of mid-run. `ValidatorStep` requires `_models` only for local evals and keeps its own `duplicate variants [...]` check ahead of the resolver; its seed warning reads resolved parameters.
3. **External variants are labels plus a config (ADR-3).** An external string variant resolves to an `ExternalVariant` with the base config and `model_version=None`, even if the string is a `_models`/agent key; inline external variants may not set `agent`/`model`. The old model lookup for external subjects was accidental.
4. **Prompt rendered per distinct prompt ref (ADR-4).** Variants are grouped by resolved `prompt_ref`; each ref is loaded, placeholder-validated and rendered once, all before the first model call. Without prompt overrides a run renders once, as before. An agent's `prompt` field still only labels records (changing that would alter existing agents); an inline `prompt` override labels its records with the configured ref. Autotune rejects `prompt` overrides because `IterationEvalContext.get_prompt` substitutes the iteration's prompt for any ref.
5. **Per-variant external inputs; script `env`/`timeout` honoured (ADR-5).** External inputs are built per variant from its resolved config (`custom_config` = that config); for string variants payloads are byte-identical to before (pinned by `tests/integration/test_string_variant_regression.py`). Script subjects honour `config.env` and `config.timeout` in base and variant configs alike (previously documented but ignored); `args`/`working_dir` remain unsupported and were dropped from docs and error text.
6. **Snapshot + id readers (ADR-6).** `.config/variants.json` records what each variant resolved to and is covered by `config_hash`; `variant_ids()` / `variant_ids_from_snapshot()` replaced the two `_snapshot_variants` copies in `run_stats.py`/`compare.py` and the `list(eval_config.variants)` callers (`report_runner`, `report_input`, `oneshot.py`). Reading the snapshot instead of the live config in `judge`/`report`/`compare` generally is a broader, pre-existing inconsistency left as is.
7. **Identity rules (ADR-7).** A variant's id is the string or `VariantSpec.id`; ids are unique; inline ids use `^[A-Za-z0-9][A-Za-z0-9._:-]*$` (string variants keep old rules so model keys with `/` or `@` still work). Two variants resolving to equal effective configs are rejected only when at least one is inline: two string external labels on one SUT legitimately differ only by the stamped `metadata.variant_id`.

### Run log and errors

One INFO line per variant at processing start (`describe_variant`), e.g. `variant claude-hot: agent claude-standard + model_parameters.temperature=0.9`; values under `headers`/`auth`/`env` are masked as `***`. Validation messages name `variants[i] "id"` and the path, with a `difflib` close-match suggestion, never the secret value. The conversational step rejects inline variants with `variants[i] "id": inline variants are not supported in conversational evals - Use _models or agent keys as variants`.

### Module summary

| Module | Change |
|--------|--------|
| `core/variants.py` (new) | Views, path/value validation, `resolve_variants`, `describe_variant`, `build_variants_snapshot`, `effective_config`, `prompt_ref_of`, `variant_ids_from_snapshot`, `VARIANTS_SNAPSHOT_FILE`. Imports models and `SUPPORTED_MODEL_SETTINGS` only (no steps). |
| `models/config.py` | `VariantSpec` (`extra="forbid"`, `overrides` aliased `set`, `serialize_by_alias`), `VariantEntry`, `variants: List[Union[str, VariantSpec]]`, `EvalConfig.variant_ids()`, `INLINE_VARIANT_ID_PATTERN`. |
| `core/steps/scenario_processor.py` | Loops over `ResolvedVariant`s; per-ref prompt rendering; `build_http_inputs`, `build_script_inputs`, `script_timeout`; per-variant INFO line; `context.model_variant` joins `variant_ids()`. |
| `core/steps/validator.py`, `conversational_processor.py` | Resolver-based validation; id-based duplicate / `stats.reference_variant` / gate `variant` checks; conversational inline-variant rejection. |
| `models/runtime.py`, `processors/script_processor.py` | `ScriptSystemInput.env`; `ProcessorConfig.timeout_seconds: Union[int, float]`; env merged per subprocess. |
| `core/contexts.py`, `core/steps/report_runner.py` | `variants.json` snapshot; `config_hash` coverage; variant order via ids. |
| `core/run_stats.py`, `core/compare.py`, `reporters/report_input.py`, `cli/commands/oneshot.py` | Variant ids via `variant_ids()` / `variant_ids_from_snapshot()`. |
| `cli/scaffolding.py` | External scaffold: label variant `baseline`, `agents.json` with `_models` only. |

Tests: `tests/unit/test_variants.py` (table-driven resolver), `tests/integration/test_variant_overrides_execution.py`, `tests/integration/test_variant_overrides_acceptance.py` (CLI-driven acceptance suite), `tests/integration/test_string_variant_regression.py`; live runbook `scripts/qa/variant_overrides_live.sh` (skips without provider keys).

### Behavior changes shipped (0.5.0 release notes)

External records `model_version: null`; external variants need no model; script `config.env`/`config.timeout` take effect (bad values fail with `ConfigError`); inline `prompt` override labels records; `model_parameters` override values type-checked; `config_hash` covers `variants.json` (new runs hash differently); incomplete `_models` entry fails validation; variant problems reported before prompt-template problems.

### Known limitations / follow-ons

- Per-variant resume/rerun is not supported.
- `manifest.json.processor_type` still says `external_http` for script subjects.
- Candidate follow-on (not built): hard comparability checks in `oneshot compare` (refuse by default when the scenario set or a judge `config_hash` differs); today `compare_runs` pairs on shared scenarios and only warns on judge change.

---

## Open Questions

- **Async Concurrency** — What are the optimal defaults for rate-limit safety across different providers? — ongoing Benchmarking

