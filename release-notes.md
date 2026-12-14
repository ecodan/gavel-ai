# Release Notes

## 0.5.1

Token usage is recorded for local subjects.

**Fixes:**

- **Token counts are recorded for local subjects.** `tokens_prompt` / `tokens_completion` on every local record were always 0, because pydantic-ai's `AgentRunResult.usage` is a method and gavel read it as an attribute. Records now carry the provider's reported input/output tokens, so `gavel oneshot analyze` token totals and the telemetry LLM-call metadata are real. Runs made before this fix keep their 0 counts; re-run to get usage.

## 0.5.0

Inline variant overrides (compare models, parameters, prompt versions or external-subject settings in one run) and fixes from early external-subject users.

**New: inline variants.** A `variants` entry can now be an object that derives an arm from a base with a few overrides, so one run (one scenario snapshot, one set of judges, paired statistics) can compare models, parameters, prompt versions or external-subject settings without an `agents.json` agent per combination. String variants work exactly as before.

```json
"variants": [
  "claude-haiku",
  {"id": "haiku-hot", "model": "claude-haiku", "set": {"model_parameters.temperature": 0.9}},
  {"id": "haiku-v2", "model": "claude-haiku", "set": {"prompt": "assistant:v2"}},
  {"id": "sonnet", "agent": "assistant_agent", "set": {"model": "claude-sonnet"}}
]
```

```json
"test_subject_type": "external",
"variants": [
  {"id": "whisper",  "set": {"config.env.ENGINE": "whisper"}},
  {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet", "config.timeout": 600}}
]
```

- `id` is the record `variant_id` and how `stats.reference_variant`, gate rules, reports and `compare` name the variant. Local variants take a base `agent` or `model`; external variants take neither (the base is `test_subjects[0].config`).
- `set` paths are closed per subject: local `model`, `model_parameters.<name>` (the parameters gavel passes to models), `prompt` (`name` or `name:version`); external `config.<key>` / `config.<key>.<subkey>` for the keys the transport reads (http `endpoint`, `method`, `headers`, `auth`, `trace_header`; script `command`, `env`, `timeout`, `request_filename`, `response_filename`). Scenarios, judges, stats, gates and run settings cannot vary.
- Every problem (unknown path, unsupported parameter, wrong-transport key, unknown base, `agent` with `model`, bad value, missing prompt version, two variants resolving to the same configuration) is reported before any model or subject call, naming the variant and path: `variants[1] "haiku-hot": set "model_parameters.temprature": not a supported model parameter (did you mean "temperature"?)`.
- The prompt is rendered per variant (once per distinct prompt version); external requests are built per variant, with `custom_config` = the variant's resolved config.
- Each run records what every variant resolved to in `.config/variants.json` (configured values: secrets stay `{{PLACEHOLDERS}}`, `provider_auth` is omitted). `run.log` lists each variant at the start, masking `headers`/`auth`/`env` values.
- Autotune rejects a `prompt` override; the conversational workflow accepts string variants only.
- `gavel oneshot create --type external` now scaffolds `variants: ["baseline"]` and an `agents.json` with only the judges' models.

Docs: [schema-configs.md](docs/specs/schema-configs.md#inline-variants), [schema-outputs.md](docs/specs/schema-outputs.md) (`variants.json`), [schema-external-runner.md](docs/specs/schema-external-runner.md) (subject config keys).

**Behaviour changes:**

- **External variants are labels.** An external eval's variants no longer need a `_models` or agent entry, and external records carry `model_version: null` (it used to be the model of whatever entry the variant named, which meant nothing). An external string variant that happens to be an agent key is labelled with the subject's `system_id`, like any other.
- **Script `config.env` and `config.timeout` take effect**, in base configs and variants alike. They were documented but ignored. `env` is merged over the parent environment; `timeout` (seconds, fractional allowed) replaces `async.task_timeout_seconds` for that subject. An `env` with non-string values or a non-positive `timeout` now fails the run with a `ConfigError`. `args` and `working_dir` were never supported and are no longer documented: put arguments in `command`; the working directory is always the per-request temp directory.
- **An inline `prompt` override labels its records** (`test_subject`) with the configured prompt ref (`assistant:v2`).
- **`model_parameters` override values are type-checked** (`temperature` a number, `max_tokens` an integer, ...) instead of failing at the provider.
- **`config_hash` covers `.config/variants.json`.** Every new run's manifest hash therefore differs from pre-upgrade runs of the same config. Informational only: `compare` relies on each judge's `config_hash`.
- **An incomplete `_models` entry fails validation** up front (it used to crash mid-run), and variant problems are reported before prompt-template problems.

**Fixes (from early external-subject users):**

- **External output is `result.output`.** Script and HTTP subjects stored the whole `result` object (`{"output": "..."}`) as `processor_output`, so judges saw JSON instead of the system's text. `result.output` is now stored, as the external-runner schema documents, and the other `result` fields go to `metadata.result_fields`. A `result` without an `output` field is still stored whole, as JSON. Judges written to unwrap the JSON should accept plain text; re-run (not only re-judge) to get plain-text outputs.
- **`oneshot run --scenarios` works.** The option was accepted and ignored, so every scenario ran. It now selects 1-based positions, ranges and scenario ids (`7-8`, `1,3,5-9`, `clip-07`). The run's `.config/scenarios.json` snapshot holds only the selected scenarios and `manifest.json` records `scenario_filter`. An empty, malformed or out-of-range selection exits 2 before a run is created.
- **External requests carry `variant_id`.** Each external request's `metadata` includes the configured variant key, so one script or endpoint can serve several variants and one run can compare them.
- **`httpx` is a declared dependency** (the HTTP transport imports it).

## 0.4.0

Trustworthy scores: confidence intervals, trials, a scorer library, full classical-ML metrics, run comparison and CI gates.

**Behavior changes (re-baseline your milestones after upgrading):**

- **`model_parameters` now apply.** `temperature`, `max_tokens`, `seed`, ... from `agents.json` (agent-level overrides merged over the model's) are now passed to model calls in every workflow. They were previously ignored, so scores may shift.
- **`variant_id` is the variant key.** Records carry the configured variant key as `variant_id` and the model version in the new `model_version` field (two variants on one model used to collide). Reports show variant keys. Baselines from before this change are matched to variants by `model_version` in `compare` (with a warning) when unambiguous, otherwise listed as unmatched: re-run the baseline.
- **Deterministic metrics are per variant.** Classifier/regression metrics are computed and reported per variant instead of pooled.
- **Classifier labels are normalized.** Predicted and actual labels are compared after `strip().lower()`, so the metric agrees with the per-sample match column. The regression default `report_metric` is now `mean_absolute_error` (the old default, `accuracy`, was invalid).
- **`results_judged.jsonl` is rewritten, not appended.** Every judge pass rewrites it atomically; re-judging no longer leaves duplicate entries. Readers collapse legacy duplicates to the last entry.
- **New validation errors** (before any model call): a judge `type` that is not registered (previously a warning), duplicate entries in `variants`, duplicate judge ids, scorers whose scenarios lack an expected value, gate rules naming unknown judges/variants, and judge `criteria` placeholders (`{{key}}`) whose value differs across scenarios. Criteria are rendered once per run from the first scenario; the old behavior silently scored every scenario against the first scenario's values.
- **Judge scores in `report.html`** show scenario-weighted means with `[CI] · n`, not record-weighted averages (identical when `trials` is 1 and nothing errored).
- **New exit code 3** from `oneshot run`/`compare` when a gate fails. Exit 1 remains "gavel error".

**New:**

- `execution.trials`; `stats` config; `run_stats.json` with bootstrap CIs, pass rate, flakiness and paired variant comparisons; Scores and Variant comparison tables in the CLI.
- Scorers `exact_match`, `contains`, `regex`, `json_valid`, `json_schema`, `text_similarity`; `type: "python"` judges and the `gavel_ai.judges` entry-point group; `gavel judges list`.
- Classifier metrics `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa`, `roc_auc`, `log_loss`, `brier` (with `average`, `positive_label`, `probability_field`); regression metrics `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error`, `max_error`; per-class table and confusion matrix in the report.
- `gavel oneshot compare` (`--baseline` run id, run-directory path, `milestone`, `previous`; `--json`, `--top`, `--fail-on-regression`, `--fail-under`, `--no-gates`) writing `compare_<baseline>.json/.md`.
- `gates` config (`min_mean`, `max_mean`, `min_ci_low`, `min_pass_rate`, `max_regression`, `max_error_rate`), `gates.json`, `oneshot run --no-gates --fail-under JUDGE=VALUE`. See `docs/guides/gating-in-ci.md`.
- New artifacts: `judge_specs.json`, `results_deterministic.json`, `run_stats.json`, `gates.json`, `compare_*`. `manifest.json` gains `trials` and `gavel_version`.

## 0.3.0

- **Feature**: `gavel oneshot create --type external` now scaffolds *both* transport variants side by side instead of just HTTP: `scripts/sut_script_scaffold.py` (active, `test_subjects[0]`, `system_id: "sut-script"`) and `scripts/sut_http_scaffold.py` (inert placeholder, `system_id: "sut-http"`). Pick whichever fits your system by reordering `test_subjects` — no separate `closed-box` command group; closed-box remains a config-driven target inside `oneshot`. `--type` help text and validation now cover `local`/`in-situ`/`external` (previously undocumented and unvalidated).
- **Feature**: `gavel oneshot analyze --run <run-id> [--eval <name>]` computes performance metrics from `results_raw.jsonl` — success/error counts, error rate, latency avg/p50/p95, throughput, and token totals. Transport-agnostic (works for prompt-based, script, and HTTP runs alike). Metrics computation lives in `core/run_metrics.py::compute_run_metrics()` as a pure function.
- **Fix**: `ScenarioProcessorStep`'s outbound request payload for both `http` and `script` external transports never matched the `ExternalTaskRequest` schema the scaffold SDK (`gavel_ai.scaffolds`) validates against — required fields `scenario_input`/`rendered_prompt` were never populated, so every external SUT invocation failed schema validation at the SUT boundary regardless of transport. Fixed by building a schema-valid payload (`scenario_input`, `rendered_prompt` falling back to `str(scenario.input)`, `custom_config` passthrough) in both branches.
- **Fix/Docs**: Documented and guarded against a judge-pooling gotcha — `JudgeRunnerStep` sums `judges` across *every* `test_subjects` entry, not just index 0 (only SUT execution reads index 0 exclusively). A non-empty `judges` list on an inactive/alternate subject silently double-runs (and double-bills) every judge; the new external scaffold sets `judges: []` on its inactive placeholder for this reason.
- **Fix**: `gavel oneshot analyze` computed throughput from the raw spread of `OutputRecord.timestamp` values, which inflated results by orders of magnitude for concurrent runs — records finish and get spooled to `results_raw.jsonl` within milliseconds of each other regardless of how long each scenario actually took. `_compute_throughput()` now reconstructs each record's start time (`timestamp - timing_ms`) and measures the true execution window. Also, `RunMetrics` previously counted WARNING-tier (`PROCESS_SUCCESS_WITH_ISSUE`) outcomes the same as hard ERROR-tier failures in `error_rate`; a new `warning_count` field (shown as its own "Warnings" row in the CLI table) now tracks these separately. Found via a live end-to-end test running `ScriptInputProcessor` against a real local Ollama model.
- **Fix**: `analyze` Warnings/Errors classification now keys on `metadata["external_outcome"]` instead of `external_tier`. The tier reflects the abort-on-* halt flags, so `abort_on_exec_failure=False` hid crashes as Warnings (0% error rate on a broken SUT) and `abort_on_process_error=True` counted soft issues as Errors. Also: single-scenario runs now report throughput instead of `n/a`; mixed naive/aware timestamps no longer crash `analyze` (naive treated as UTC); `error=""` now counts as a failure, consistent with `ScenarioProcessorStep`.

## 0.2.3

- **Breaking**: Judge scores (`JudgeResult`, `JudgeEvaluation`, `JudgedRecord.score`) are now `float` on a **0.0-1.0 scale**, replacing the manufactured 1-10 integer scale. DeepEval and external/custom judge scores pass through natively (clamped to [0.0, 1.0]) instead of being remapped via `1 + raw*9`. Anything reading `results_judged.jsonl` or `judge.score` directly should expect 0.0-1.0 floats going forward.
- **Fix**: Fixed a latent double-normalization bug in Autotune — `TuneStep._compute_avg_score()` had its own hardcoded `/10.0` independent of `core/autotune/scoring.py::normalize_score()`, which would have silently produced scores 10x too small once the underlying judge score became native 0.0-1.0.

## 0.2.2

- **Fix**: `gavel --version` now reads the installed package version via `importlib.metadata` instead of a hardcoded string, so it no longer drifts from `pyproject.toml`.

## 0.2.1

- **Feature**: `deepeval.geval` judge config now supports `evaluation_params` — a list restricting which `LLMTestCase` fields (`input`, `actual_output`, `expected_output`, `context`, `retrieval_context`) are sent to the judge LLM. Defaults to all of `input`, `actual_output`, `expected_output` (previous behaviour). Useful for omitting large `input` payloads (e.g. full page HTML) from judge calls when criteria only compares output to golden, reducing judge token cost. Invalid entries raise `JudgeError` with the list of valid options.

## 0.2.0

- **Feature**: Three-tier issue classifier (`ERROR` / `WARNING` / `OK`) and `error_policy` on `EvalConfig`. Set `error_policy.exit_on_error: false` to let scenarios with LLM 4xx/5xx errors be recorded and skipped rather than aborting the run; set `exit_on_warning: true` for fail-fast on schema/config validation issues. Defaults preserve existing behaviour (`exit_on_error: true`, `exit_on_warning: false`). `RunPolicyError` is raised immediately on threshold breach (fail-fast, not batched). New module `core/issue_classifier.py` with `classify(exc)` and `classify_message(msg)`.
- **Feature**: `EvalConfig.error_policy` (`ErrorPolicy` model) wired into `OneShotWorkflow` and threaded to all steps via `safe_execute(error_policy=...)`. `Step.safe_execute()` now re-raises `RunPolicyError` without re-wrapping; `ErrorPolicy.should_halt(tier)` centralises the halt predicate.
- **Feature**: `gavel init [--eval-root DIR] [--force]` command initializes a project by writing `.gavel/config.json` with the chosen eval root. Idempotent; `--force` overwrites. All eval-touching commands emit a soft yellow warning to stderr if config is absent.
- **Feature**: 4-tier eval root resolution via `resolve_eval_root()` in `cli/common.py`: explicit `--eval-root` flag → `GAVEL_EVAL_ROOT` env var → `.gavel/config.json` → `.gavel/evaluations` default. All `oneshot` and `conv` commands accept `--eval-root` (with `GAVEL_EVAL_ROOT` envvar) using the `Annotated` pattern so direct Python calls in tests receive `None` rather than Typer's `OptionInfo` object.
- **Fix**: `pyproject.toml` now declares `[tool.setuptools.packages.find] where = ["src"]` and `[tool.setuptools.package-data] gavel_ai = ["reporters/templates/*"]` so `pip install gavel-ai` / `uv add gavel-ai` from an external project correctly includes all modules and Jinja2 report templates.
- **Fix**: Removed `exc_info=True` from app-logger error calls in `Step.safe_execute()` and `OneShotWorkflow.execute()`. The run-logger already captures the full trace; the duplicate caused stack traces to appear in the terminal.
- **Fix**: Removed unsupported `cost_per_input_token` / `cost_per_output_token` kwargs from `GeminiModel` and `OllamaModel` constructors in `deepeval_judge.py`. Those constructors do not accept cost arguments, causing a `TypeError` on judge runs.
- **Fix**: OTel tracer init in `spans.py` now checks `isinstance(current_global, trace.ProxyTracerProvider)` before calling `set_tracer_provider()`, replacing a broad `try/except`. Prevents the "Overriding of current TracerProvider is not allowed" warning when gavel-ai is used as a library inside a host app that already initialised OTel.

- **Feature**: 4 new DeepEval judge types added to `JUDGE_TYPE_MAP`: `deepeval.toxicity`, `deepeval.conversation_completeness`, `deepeval.conversational_geval`, `deepeval.turn_relevancy`. CLI threshold help text updated with recommended ranges per type.
- **Feature**: Judge config supports `markdown_path` — a path relative to the eval dir pointing to a Markdown file with `## Criteria`, `## Evaluation Steps`, `## Threshold`, and `## Guidelines` sections. Merged after `config_ref` resolution; path traversal rejected with `ConfigError`.
- **Feature**: Judge `criteria` strings and `evaluation_steps` list items support `{{key}}` template substitution using scenario fields, resolved at run time by `JudgeRunnerStep._render_judge_template()`.
- **Feature**: `ScenarioProcessorStep` validates `$var` prompt placeholders against scenario fields at run-start for `local` evals, raising `ConfigError` early rather than sending literal placeholder text to the LLM.
- **Feature**: CLI run failures display a Rich panel to stderr with the human-readable cause and the exact path to `run.log`. Full stack traces remain in `run.log` only.
- **Fix**: Scaffolded prompt templates now use `$var` / `${var}` syntax (Python `string.Template`) instead of `{{var}}`. The previous Jinja-style placeholders were never substituted.
- **Fix**: Scaffolded `eval_config.json` `field_mapping.expected_output` now defaults to `"expected"`, matching the default scenario field name. Previously defaulted to `"expected_behavior"`, causing GEval to fail at judging.
- **Fix**: `ProviderFactory` now reads `response.usage.input_tokens` / `output_tokens` (pydantic-ai `RunUsage` fields) for token counts. Previously read `prompt_tokens`/`completion_tokens` which are not present in pydantic-ai responses, resulting in zero token counts.
- **Fix**: `OutputRecord.timing_ms` now populated from `metadata["total_latency_ms"]` (the key written by `PromptInputProcessor`). Previously read `"latency_ms"`, which is only set at the individual call level before aggregation.
- **Docs**: Added `docs/specs/schema-configs.md` and `docs/specs/schema-outputs.md` with full field-level documentation for all config and output schemas.
- **Feature**: `deepeval.geval` judges now support `scenarios.field_mapping` — an optional object on the `scenarios` config section that maps scenario file fields (using dot notation) to GEval test-case params (`input`, `expected_output`, `actual_output`). Configured once per eval; applies to all GEval judges in the run. Gavel validates all scenarios can resolve `expected_output` before any API call and raises `ConfigError` upfront with scenario IDs if any are missing.
- **Feature**: `deepeval.geval` judge config now supports `strict_mode: true` to return a binary 0/1 score (normalizes to 1 or 10) instead of a continuous score. Useful for hard pass/fail checks (schema compliance, format validation).
- **Model**: `Scenario` now accepts `expected_output` as an explicit field alongside `expected_behavior` / `expected`. Recognized by `_resolve_field` dot-notation traversal and used as a final fallback in `_get_expected_output`.
- **Tests**: Added unit tests for `_resolve_scenario_field`, `_validate_geval_expected_output`, GEval field_mapping resolution, and `strict_mode` forwarding.
- **Tests**: Added end-to-end integration test suite for the OneShot pipeline (`tests/integration/test_oneshot_pipeline_e2e.py`). Covers happy-path scenario processing, prompt version resolution (`latest` and pinned), output record validation, and error cases (missing prompt file, missing variant, empty scenario list).
- **Skills**: Added Claude Code skills `gavel-skill` (gavel-ai evaluation guidance) and `update-docs` (pre-commit documentation sync) under `.claude/skills/`.
- **Chore**: Extended `.gitignore` to exclude `/context.md`, `/ref/`, and `/coverage_reports/`.
- **Cicadas**: Improved `scan_repo.py` SDD tool-state directory exclusion — now also skips SDD installs detected by `SKILL.md` presence, known SDD substrings (`bmad`, `cicadas`, `gsd`, `openspec`) in root-level `.`/`_` dirs, and user-configured `scan_exclude_paths` entries.

## 0.1.0

- Initial release of gavel-ai: provider-agnostic LLM evaluation framework.
- OneShot workflow with `ScenarioProcessorStep`, `PromptInputProcessor`, and `GEval`/`DeepEval` judge adapters.
- Pydantic-AI provider factory supporting Anthropic, OpenAI, Gemini, and Ollama.
- Filesystem-based JSONL artifact storage and Jinja2 HTML/Markdown report generation.
- OpenTelemetry instrumentation for all LLM calls and judge steps.
- CLI commands: `gavel oneshot create`, `run`, `judge`, `report`.
