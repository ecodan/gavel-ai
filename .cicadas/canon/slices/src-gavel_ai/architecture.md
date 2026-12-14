## System Architecture

The core of Gavel-AI follows a **Service-Oriented Design** utilizing abstract base classes to define clear contracts for different evaluation activities.

### Component Map

- **Workflows (`core/workflows/`)**: Top-level orchestrators per evaluation mode.
  - `OneShotWorkflow`: Composes Validator → ScenarioProcessor → JudgeRunner → ReportRunner → GateStep (GateStep only when `eval_config.gates` or `--fail-under` rules exist and gates are enabled).
  - Conversational workflow: Composes similar steps with multi-turn, multi-variant execution.
- **Steps (`core/steps/`)**: Discrete, composable units of work. Each implements `safe_execute(ctx) -> bool`.
  - `ScenarioProcessorStep` (loops over `ResolvedVariant`s from `core/variants.py::resolve_variants` x trials: local variants run their own `model_def` with inputs rendered once per distinct `prompt_ref`; external variants get inputs built from their own resolved config via `build_http_inputs`/`build_script_inputs`, script timeout via `script_timeout`; one INFO line per variant), `JudgeRunnerStep` (`prepare_judge_configs()`), `ReportRunnerStep` (persists artifacts, computes stats, renders), `ValidatorStep`, `GateStep`.
  - `ConversationalProcessorStep`: Executes multi-turn conversations with `max_turns`/`max_duration_ms` enforcement.
- **Processors (`processors/`)**: Lower-level domain logic invoked by Steps.
  - `PromptProcessor`: Single-turn LLM invocation with retry backoff.
  - `ScenarioProcessor`: Deep-copies input scenarios to prevent mutation.
  - `ExternalHttpProcessor` / `ScriptInputProcessor`: external (closed-box) SUT transports; outcomes are classified into tiers rather than raised.
- **Judging Layer (`judges/`)**: A registry of evaluation algorithms (DeepEval, `Scorer` subclasses, `PythonJudge`, `DeterministicMetric`, external). Judges are decoupled from the models being tested; re-judging is `gavel oneshot judge`, which rewrites `results_judged.jsonl` whole and refreshes `judge_specs.json`/`run_stats.json`. `JudgeRegistry.get_class()` is the public lookup and lazily loads `gavel_ai.judges` entry points.
- **Variant resolver (`core/variants.py`)**: pure (models only, no steps, no I/O beyond an injected `prompt_exists`). The single variant lookup for oneshot/autotune, shared by `ValidatorStep` (reports `VariantConfigError` problems), `ScenarioProcessorStep` (executes) and `LocalRunContext.snapshot_run_config` (`.config/variants.json`). The conversational step keeps its own string-only lookup and rejects inline variants.
- **Storage Layer (`storage/`)**: Abstracts filesystem interactions. `RunContext`/`LocalRunContext` is the primary interface for saving and loading run artifacts.
- **Statistics layer (`core/`)**: read-side only. `score_table.py` (single loader) -> `run_stats.py` (+ `stats.py` pure numpy) -> `compare.py` / `gates.py`; `baselines.py` resolves baseline runs; `judge_specs.py` persists the judges behind a run's scores. Steps call into these; they never import steps.
- **Reporters (`reporters/`)**: `report_input.py::build_report_input(run_dir, eval_ctx)` builds `ReportInput` from the run directory (shared by `run` and `report`); `OneShotReporter` extends `Jinja2Reporter` and renders it with `RunStats` (CI cells, `#comparison` section).

### Inversion of Control

- **ProviderFactory**: Decouples the core engine from specific LLM providers. All LLM calls pass through Pydantic-AI wrapper classes created by this factory.
- **Registry Pattern**: Judges are registered and looked up by `type` field via `JudgeRegistry`.

### Key Data Flow (OneShot)

```
CLI run → OneShotWorkflow.execute()
  → LocalRunContext (creates run_id, sets up dirs)
  → LocalRunContext.snapshot_run_config (.config/: eval_config, agents, scenarios [--scenarios selection], prompts, variants.json)
  → ValidatorStep (reads eval_config.json + scenarios; resolve_variants → errors before any call)
  → ScenarioProcessorStep (resolve_variants again; per ResolvedVariant x trial: prompt or external processor per scenario, appends results_raw.jsonl)
  → JudgeRunnerStep (prepare_judge_configs; JudgeExecutor lane / deterministic per variant / external judges)
  → ReportRunnerStep (writes results_judged.jsonl whole, results_deterministic.json, judge_specs.json, manifest.json,
                      run_stats.json; build_report_input → OneShotReporter → report.html)
  → GateStep (optional: baseline → compare_runs → evaluate_gates → gates.json; CLI exits 3 on failure)
```

### Error Handling

- `conversational/errors.py`: `ConversationalError` hierarchy with `classify_error(e) -> (type, is_transient)`.
- `core/execution/retry_logic.py`: `retry_with_backoff(fn, max_retries, base_delay)` — async exponential backoff for transient LLM errors.

### Key Decisions (variant-overrides)

- Arms are compared as variants inside one run (comparability by construction); multi-run studies were not adopted.
- `set` applies to a closed per-variant view (local `model`/`model_parameters.*`/`prompt`; external transport keys of `config`), never to `EvalConfig`.
- One resolver for validator, processor and snapshot; the processor re-resolves instead of caching.
- External variants are labels plus a config (`model_version: null`); external inputs are built per variant.
- `variants.json` snapshot + `config_hash` coverage keep a run self-describing; readers use ids, never `str(entry)`.

### Key Decisions (trustworthy-scores)

- Statistics read artifacts, not in-memory step state, so old runs, `analyze`, `report` and `compare` share one path (ScoreTable loader).
- Scorers and plugins are `Judge` subclasses on the existing JudgeExecutor lane; no fourth lane in `JudgeRunnerStep`.
- A gate failure is a quality outcome (`GateReport`, exit 3), not a step failure (exit 1).
- Gates read the unadjusted p-value and fail closed; verdicts use Holm-adjusted p.
- Deterministic metrics are computed per variant through one `compute_population_metric()` shared by point estimates and bootstrap.
