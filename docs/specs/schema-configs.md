# gavel-ai Configuration Schema Reference

This document describes all configuration file schemas used by gavel-ai evaluations.

For the payload schemas exchanged between gavel-ai and external systems under test or judges
(HTTP and script transports), see [schema-external-runner.md](schema-external-runner.md).

---

## eval_config.json

Root evaluation configuration. Located at `config/eval_config.json` within the evaluation directory.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `eval_type` | `string` | required | Evaluation type; one of `"oneshot"`, `"conversational"`, `"autotune"` |
| `workflow_type` | `"oneshot" \| "conversational" \| "autotune"` | `"oneshot"` | Evaluation workflow variant |
| `eval_name` | `string` | required | Evaluation identifier (matches directory name) |
| `description` | `string \| null` | `null` | Human-readable description |
| `test_subject_type` | `"local" \| "in-situ" \| "external"` | required | Whether the subject is a local prompt, remote endpoint, or an external (closed-box) system under test invoked via HTTP or subprocess — see [schema-external-runner.md](schema-external-runner.md) |
| `test_subjects` | `TestSubject[]` | required | One or more test subjects (see below) |
| `variants` | `(string \| VariantSpec)[]` | required | The arms compared in one run. A string is a `_models` or agent key from `agents.json` (local subjects) or a plain label (external subjects); an object is an inline variant — see [Inline variants](#inline-variants) |
| `scenarios` | `ScenariosConfig` | required | Scenario data source configuration |
| `execution` | `ExecutionConfig \| null` | `null` | Concurrency settings |
| `async` | `AsyncConfig \| null` | `null` | Async worker pool settings |
| `conversational` | `ConversationalConfig \| null` | `null` | Required when `workflow_type = "conversational"` |
| `tuning` | `TuningConfig \| null` | `null` | Required when `workflow_type = "autotune"` — see below |
| `stats` | `StatsConfig` | all defaults | Statistics settings (confidence intervals, comparisons) — see below |
| `gates` | `GatesConfig \| null` | `null` | CI gates: a failing gate makes `gavel oneshot run` exit 3 — see below |

Unknown top-level keys are ignored with a WARNING that suggests the closest known key (`eval_config.json: unknown key 'gate' is ignored. Did you mean 'gates'?`). `stats` and `gates` (and each gate rule) are stricter: an unknown key inside them is a validation error, because a misspelled gate must not silently disable a CI check.

### TestSubject

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `prompt_name` | `string \| null` | `null` | Prompt template name (local subjects) |
| `judges` | `JudgeConfig[]` | required | Judges applied to this subject's outputs |
| `system_id` | `string \| null` | `null` | System identifier (in-situ or external subjects) |
| `protocol` | `"http" \| "script" \| null` | `null` | External transport protocol (`test_subject_type: "external"` only) |
| `config` | `object \| null` | `null` | Transport-specific config — `endpoint`/`method`/`headers`/`auth`/`trace_header` for `protocol: "http"`; `command`/`env`/`timeout`/`request_filename`/`response_filename` for `protocol: "script"` (see [schema-external-runner.md](schema-external-runner.md#5-subject-configuration-and-variants)) |

**Note on multiple `test_subjects` entries**: only `test_subjects[0]` is used for SUT
execution (`ScenarioProcessorStep` reads index 0 exclusively) — additional entries are
inert unless promoted to index 0. However, `judges` are pooled across **every**
`test_subjects` entry (`JudgeRunnerStep` sums `subject.judges` for all subjects, not
just index 0), so a non-empty `judges` list on an inactive entry still executes. Keep
`judges: []` on any placeholder/alternate subject to avoid double-judging; when
switching the active subject, move both its position and its `judges` list. This is
exactly the pattern `gavel oneshot create --type external` scaffolds: a script-protocol
subject at index 0 with the real judges, and an http-protocol placeholder at index 1
with `judges: []`.

### Inline variants

A `variants` entry is either a string or an inline object that derives a variant from a base
by overriding a few settings, so models, parameters, prompt versions or external-subject
settings can be compared in one run without writing an agent per combination.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `id` | `string` | required | The variant id: records' `variant_id`, and how `stats.reference_variant`, gate rules, reports and `compare` name the variant. Unique across all variants. Must match `^[A-Za-z0-9][A-Za-z0-9._:-]*$` |
| `agent` | `string` | none | Local subjects: base agent key in `agents.json` (its model plus its `model_parameters`) |
| `model` | `string` | none | Local subjects: base `_models` key |
| `set` | `object` | `{}` | Dotted path → value overrides, applied to the base. Empty means the base unchanged |

Unknown keys on the object are rejected. For local subjects exactly one of `agent` / `model`
is required; for external subjects neither is allowed (the base is `test_subjects[0].config`).
A string variant's id is the string itself and it resolves exactly as before: `_models`
first, then agents, with the agent's `model_parameters` merged over the model's.

**What `set` can change.** Paths are interpreted against a small per-variant view, never the
whole config, so scenarios, judges, stats, gates and run settings cannot be varied:

| Subject | Path | Value |
|---------|------|-------|
| local | `model` | A `_models` key (replaces the base model) |
| local | `model_parameters.<name>` | One parameter gavel passes to models: `temperature`, `top_p`, `presence_penalty`, `frequency_penalty` (numbers), `max_tokens`, `seed` (integers), `timeout` (positive number), `stop_sequences` (list of strings) |
| local | `prompt` | `"name"` (meaning `name:latest`) or `"name:version"`; must exist in `config/prompts/` |
| external | `config.<key>` | A key the transport reads — http: `endpoint`, `method`, `headers`, `auth`, `trace_header`; script: `command`, `env`, `timeout`, `request_filename`, `response_filename` |
| external | `config.<key>.<subkey>` | One entry of a map-valued key (`headers`, `auth`, `env`); `config.<key>` replaces the whole map |

Precedence for local variants: the model's `model_parameters`, then the base agent's, then
`set`. The prompt is rendered per variant from its own prompt ref (once per distinct ref); an
inline `prompt` override labels that variant's records (`test_subject`) with the configured
value. The overridden values must pass the same checks as the base config (`command` a
non-empty list, `timeout` a positive number, `env`/`headers` maps of strings, ...).

```json
"variants": [
  "claude-haiku",
  {"id": "haiku-hot", "model": "claude-haiku", "set": {"model_parameters.temperature": 0.9}},
  {"id": "sonnet", "agent": "assistant_agent", "set": {"model": "claude-sonnet"}},
  {"id": "haiku-v2-prompt", "model": "claude-haiku", "set": {"prompt": "assistant:v2"}}
]
```

For an external example (two engines selected through `config.env`), see
[schema-external-runner.md](schema-external-runner.md#5-subject-configuration-and-variants).
External string variants are labels (`["baseline", "candidate"]`) and need no `agents.json`
entry; their records carry `model_version: null`.

**Workflows.** Autotune rejects a `prompt` override (autotune sets the prompt each
iteration); model and parameter overrides work. The conversational workflow accepts only
string variants.

**Validation** (`ValidatorStep`, before any model or subject call). Every problem is reported
together, each naming the variant index, id and path; values set under `headers`, `auth` and
`env` are never echoed:

```
variants[1] "haiku-hot": set "model_parameters.temprature": not a supported model parameter (did you mean "temperature"?)
variants[2] "x": set "config.endpoint": not a script setting (endpoint is an http setting)
variants[1] "x": "agent" and "model" are mutually exclusive
variants[1] "x": agent "ghost" not found in agents.json
variants[1] "v2": set "prompt": prompt "assistant:v9" not found
variants[0] "a" and variants[3] "d" resolve to the same configuration
```

Two variants that resolve to the same effective configuration are rejected when at least one
of them is inline (two string labels on one external subject stay valid: they differ by the
stamped `metadata.variant_id`). The run log lists each variant at the start of processing
(`variant haiku-hot: model claude-haiku + model_parameters.temperature=0.9`), and
`.config/variants.json` records what each variant resolved to — see
[schema-outputs.md](schema-outputs.md).

### ScenariosConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `source` | `string` | required | Data source type: `"file.local"` |
| `name` | `string` | required | Scenario file name (relative to `data/`) |
| `field_mapping` | `ScenarioFieldMapping \| null` | `null` | Maps scenario file fields to GEval test case params |

### ScenarioFieldMapping

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `input` | `string \| null` | `null` | Dot-notation path to input text in scenario |
| `expected_output` | `string \| null` | `null` | Dot-notation path to expected output |
| `actual_output` | `string \| null` | `null` | Dot-notation path to actual output (overrides processor output) |

### ExecutionConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `max_concurrent` | `integer` | `5` | Maximum concurrent scenario executions |
| `trials` | `integer` | `1` | Independent executions of every (scenario, variant) pair, 1-100. Each record carries a `trial` index (0-based). With no `execution` block a run uses one trial. |

When `trials > 1` and a variant's merged `model_parameters` contain `seed`, validation logs a WARNING: trials may return identical samples.

#### Validation rules (`ValidatorStep`)

These fail the run with a `ConfigError` before any model call:

- `variants` must not list the same id twice (variant ids identify records), and every variant must resolve — see [Inline variants](#inline-variants).
- Judge ids must be unique across every `test_subjects[].judges[]` entry. A judge's id is its `name`; for an external judge (`protocol` set) it is `system_id` or, if absent, `name`.

### StatsConfig

Settings for `run_stats.json`, the report's `mean [CI] · n` cells and the variant comparison. Unknown keys are rejected (a misspelled `ci_level` must not silently fall back to the default).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `ci_level` | `float` | `0.95` | Confidence level of intervals, in (0.5, 1) |
| `bootstrap_samples` | `integer` | `2000` | Bootstrap resamples for per-record judges, 100-100000 |
| `population_bootstrap_samples` | `integer` | `1000` | Resamples for population metrics (f1, MAE, ...) and their comparisons, 100-100000. Each resample recomputes the metric, so this is smaller |
| `permutation_samples` | `integer` | `10000` | Sign-flip permutations per comparison (exact enumeration when 12 or fewer paired scenarios), 100-1000000 |
| `seed` | `integer` | `0` | Base seed; every cell derives its own stream, so results do not depend on computation order |
| `alpha` | `float` | `0.05` | Significance level of verdicts, in (0, 0.5) |
| `min_effect` | `float` | `0.0` | Smallest absolute delta that can be called `improved` / `regressed` |
| `reference_variant` | `string \| null` | `variants[0]` | Variant id every other variant is compared with. Must be one of the configured variant ids, string or inline (validation fails otherwise) |
| `low_power_scenarios` | `integer` | `20` | Below this many scenarios, `run` and `analyze` print a low-power note |

```json
"stats": {"ci_level": 0.9, "reference_variant": "sonnet", "min_effect": 0.02}
```

Method: scenarios are the resampling unit (a scenario's score is the mean over its non-errored trials); intervals are percentile bootstraps; p-values come from a paired sign-flip permutation test and are Holm-adjusted across judges within one variant pair. See [schema-outputs.md](schema-outputs.md#run_statsjson).

### GatesConfig

CI gates, evaluated after the report by `gavel oneshot run` (and by `gavel oneshot compare`). Unknown keys are rejected. See [Gating in CI](../guides/gating-in-ci.md).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `baseline` | `string` | `"milestone"` | Baseline for `max_regression` rules: a run id, a run-directory path (relative to the eval directory, or absolute), `"milestone"` (the newest run marked with `gavel oneshot milestone`) or `"previous"` (the run before this one, ordered by run id) |
| `on_missing_baseline` | `"skip" \| "fail"` | `"skip"` | What `max_regression` rules do when no baseline resolves: `skip` (the rule is `SKIP`, the run can still pass) or `fail` |
| `max_error_rate` | `float \| null` | `null` | Fail any variant whose system-under-test error rate (errored records / records) exceeds this, 0-1. Adds one row per variant |
| `rules` | `GateRule[]` | `[]` | See below |

### GateRule

Each rule sets **exactly one** condition. `variant` limits a rule to one variant (default: every variant).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `judge` | `string` | required | Judge id (`name`; `system_id` for external judges). `"*"` (every judge) is allowed only with `max_regression` |
| `variant` | `string \| null` | `null` | Variant id (a string variant, or an inline variant's `id`); must be one of `variants` |
| `min_mean` | `float` | | Fail when the mean score is below this |
| `max_mean` | `float` | | Fail when the mean score is above this |
| `min_ci_low` | `float` | | Fail when the lower bound of the confidence interval is below this (fails closed with fewer than 2 scenarios) |
| `min_pass_rate` | `float` (0-1) | | Fail when the share of passing scenarios is below this. The judge needs an effective threshold |
| `max_regression` | `float` (>= 0) | | Fail when the score is worse than the baseline's by more than this (direction-aware: a rise of a lower-is-better metric is a regression) |
| `require_significance` | `boolean` | `true` | `max_regression` only: fail only when the drop is also statistically significant (`p_value < stats.alpha`) |

`max_regression` uses the **unadjusted** `p_value` of the paired comparison, so a gate on one judge does not depend on how many other judges are configured. When a regression rule passes but the comparison's minimum detectable effect exceeds the limit, the row carries an `underpowered` note: the run could not have detected a regression of that size. Gates fail closed: missing statistics, a missing confidence interval or an uncomputable comparison fail the rule.

`ValidatorStep` rejects, before any model call: a rule naming a judge or variant that is not configured, a rule with zero or several conditions, `judge: "*"` with an absolute condition, and `min_pass_rate` on a judge with no effective threshold. Messages carry the JSON path (`gates.rules[2].judge: unknown judge 'x'`).

```json
"gates": {
  "baseline": "milestone",
  "on_missing_baseline": "skip",
  "max_error_rate": 0.02,
  "rules": [
    {"judge": "correctness", "min_mean": 0.80},
    {"judge": "*", "max_regression": 0.02}
  ]
}
```

`gavel oneshot run --fail-under correctness=0.8` adds a `min_mean` rule for one run; `--no-gates` skips gate evaluation entirely.

### AsyncConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `num_workers` | `integer` | `8` | Number of async worker tasks |
| `arrival_rate_per_sec` | `float` | `20.0` | Rate at which tasks are enqueued per second |
| `exec_rate_per_min` | `integer` | `100` | Maximum executions per minute |
| `max_retries` | `integer` | `3` | Retries per task on transient failure |
| `task_timeout_seconds` | `integer` | `300` | Per-task timeout in seconds |
| `stuck_timeout_seconds` | `integer` | `600` | Time before a stuck task is aborted |
| `emit_progress_interval_sec` | `integer` | `10` | Progress log interval in seconds |

### ConversationalConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `max_turns` | `integer` | `10` | Maximum conversation turns before termination |
| `max_turn_length` | `integer` | `2000` | Maximum characters per turn |
| `turn_generator` | `TurnGeneratorConfig` | required | Model used to generate user turns |
| `elaboration` | `ElaborationConfig \| null` | `null` | Optional scenario elaboration before execution |
| `max_duration_ms` | `integer` | `300000` | Hard timeout for the full conversation (ms) |
| `retry_config` | `RetryConfig \| null` | `RetryConfig()` | Retry settings for turn failures |

### TurnGeneratorConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `model_id` | `string` | required | Model ID from `agents.json` for turn generation |
| `temperature` | `float` | `0.0` | Sampling temperature (0 = deterministic) |
| `max_tokens` | `integer` | `500` | Max tokens per generated turn |

### TuningConfig

Required when `eval_config.json.workflow_type = "autotune"`. Drives the `AutotuneWorkflow`'s
execute → judge → rewrite loop, which re-runs the prompt against all scenarios each round,
has the `TuningAgent` rewrite the prompt based on judged scores and reasoning, and repeats
until one of the convergence criteria below fires.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `max_rounds` | `integer` | required, `>= 1` | Hard upper bound on optimization iterations |
| `convergence_threshold` | `float` | `0.02` | Stop if `\|current_score - previous_score\| < threshold` (0.0–1.0 scale) |
| `target_score` | `float \| null` | `null` | Stop early once `avg_score` reaches this value (0.0–1.0 scale); omit/null to disable |
| `degradation_tolerance` | `float` | `0.05` | Stop if `avg_score` drops by more than this amount round-over-round (0.0–1.0 scale) |
| `tuning_agent_model` | `string` | required | Model ID from `agents.json._models` — the meta-optimizer LLM that rewrites the prompt; independent of the variant(s) under test |
| `tuning_agent_temperature` | `float` | `0.7` | Sampling temperature for the meta-optimizer's rewrite calls (0.0–2.0) |

**Score scale**: All `avg_score` values compared against `convergence_threshold`, `target_score`,
and `degradation_tolerance` are on the **0.0–1.0** scale — the native scale of every judge type
(DeepEval-backed and deterministic `classifier`/`regression` alike), so no rescaling occurs.

**Convergence priority order** — checked each round after judging completes; the first
criterion to match stops the run and is recorded as `convergence_reason`:

1. `max_rounds_reached`
2. `target_score_achieved`
3. `minimal_improvement`
4. `performance_degraded`

When convergence fires, the `TuneStep` rewrite for that round is skipped (no wasted LLM call
for a prompt version that will never be used).

**Example**:
```json
"tuning": {
  "max_rounds": 5,
  "convergence_threshold": 0.02,
  "target_score": 0.9,
  "degradation_tolerance": 0.05,
  "tuning_agent_model": "claude-haiku",
  "tuning_agent_temperature": 0.7
}
```

---

## agents.json

Agent and model configuration. Located at `config/agents.json`.

### _models section

Each key under `_models` defines a reusable model configuration.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `model_provider` | `string` | required | Provider: `"anthropic"`, `"openai"`, `"ollama"`, `"vertex_ai"` |
| `model_family` | `string` | required | Family: `"claude"`, `"gpt"`, `"gemini"`, `"qwen"` |
| `model_version` | `string` | required | Full model version string (e.g. `"claude-haiku-4-5-20251001"`) |
| `model_parameters` | `object` | `{}` | Provider parameters: `temperature`, `max_tokens`, etc. |
| `provider_auth` | `object` | `{}` | Auth config: `api_key` (supports `{{ENV_VAR}}` expansion) or `base_url` |

### Agent entries

Each non-`_models` key is an agent that references a model.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `model_id` | `string` | required | Key in `_models` to use |
| `prompt` | `string` | required | Prompt reference: `"name:version"` or `"name:latest"` |
| `model_parameters` | `object \| null` | `null` | Override model-level parameters for this agent |
| `custom_configs` | `object \| null` | `null` | Agent-specific custom settings (e.g., logging) |

**Example:**
```json
{
  "_models": {
    "claude-haiku": {
      "model_provider": "anthropic",
      "model_family": "claude",
      "model_version": "claude-haiku-4-5-20251001",
      "model_parameters": {"temperature": 0.3, "max_tokens": 4096},
      "provider_auth": {"api_key": "{{ANTHROPIC_API_KEY}}"}
    }
  },
  "my_agent": {
    "model_id": "claude-haiku",
    "prompt": "assistant:v1"
  }
}
```

---

## scenarios.json

Test scenario data. Located at `data/{scenarios.name}`. Each element in the JSON array is a scenario.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `scenario_id` / `id` | `string` | required | Unique scenario identifier |
| `input` | `string \| object` | required | Input to the model: plain string or structured dict |
| `expected` / `expected_behavior` | `string \| null` | `null` | Expected output string (used by GEval judges) |
| `expected_output` | `any \| null` | `null` | Structured expected output (for field_mapping use) |
| `context` | `string \| null` | `null` | Context string for retrieval-based judges |
| `metadata` | `object` | `{}` | Arbitrary key-value pairs for field resolution and templating |

**Notes:**
- Both `scenario_id` and `id` are accepted (aliases).
- Both `expected` and `expected_behavior` are accepted (aliases).
- `input` as a dict enables dot-notation field resolution in `field_mapping` and `{{key}}` template substitution.

---

## Judge Config Fields

Judges are configured inline within `test_subjects[].judges[]` in `eval_config.json`, or referenced via `config_ref` to a TOML file at `config/judges/{name}.toml`.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `name` | `string` | required | Judge identifier (used in output records) |
| `type` | `string` | required | Judge type (see types below) |
| `threshold` | `float \| null` | `null` | Pass/fail threshold (0.0–1.0); type-specific defaults apply |
| `model` | `string \| null` | `null` | LLM model ID for judge evaluation |
| `config` | `object \| null` | `null` | Judge-specific nested config dict |
| `config_ref` | `string \| null` | `null` | Name of TOML file in `config/judges/` (without `.toml`) |
| `markdown_path` | `string \| null` | `null` | Path (relative to eval dir) of a Markdown config file |
| `criteria` | `string \| null` | `null` | GEval evaluation criteria (supports `{{key}}` templating) |
| `evaluation_steps` | `string[] \| null` | `null` | GEval evaluation steps (each supports `{{key}}` templating) |

### Judge Types

| Type | Class | Notes |
|------|-------|-------|
| `deepeval.answer_relevancy` | `AnswerRelevancyMetric` | Requires `threshold`; optional `model` |
| `deepeval.contextual_relevancy` | `ContextualRelevancyMetric` | Requires `threshold`; optional `model` |
| `deepeval.faithfulness` | `FaithfulnessMetric` | Recommended threshold: 0.65–0.80 |
| `deepeval.hallucination` | `HallucinationMetric` | Recommended threshold: 0.85–0.95 |
| `deepeval.geval` | `GEval` | Requires `model`, `criteria`, `evaluation_steps` in `config` |
| `deepeval.toxicity` | `ToxicityMetric` | Recommended threshold: 0.85–0.95 |
| `deepeval.conversation_completeness` | `ConversationCompletenessMetric` | Recommended threshold: 0.70–0.85 |
| `deepeval.conversational_geval` | `ConversationalGEval` | Requires `model`, `criteria`, `evaluation_steps` in `config` |
| `deepeval.turn_relevancy` | `TurnRelevancyMetric` | Conversational turn-level relevancy |
| `classifier` | `ClassifierMetric` | Deterministic; requires `prediction_field`, `actual_field` |
| `regression` | `RegressionMetric` | Deterministic; requires `prediction_field`, `actual_field` |
| `exact_match` | `ExactMatchScorer` | Scorer; needs an expected value; default threshold 1.0 |
| `contains` | `ContainsScorer` | Scorer; `values` or the expected value; default threshold 1.0 |
| `regex` | `RegexScorer` | Scorer; requires `pattern`; default threshold 1.0 |
| `json_valid` | `JsonValidScorer` | Scorer; output parses as JSON; default threshold 1.0 |
| `json_schema` | `JsonSchemaScorer` | Scorer; requires `schema` or `schema_path`; default threshold 1.0 |
| `text_similarity` | `TextSimilarityScorer` | Scorer; needs an expected value; no default threshold |
| `python` | `PythonJudge` | Plugin; requires `callable` (see "Custom judges") |
| `<namespace>.<name>` | (entry point) | Plugin type from the `gavel_ai.judges` entry-point group |

Run `gavel judges list` (or `--json`) to print every registered type with its kind (`llm`, `scorer`,
`deterministic`, `plugin`), source (`built-in` or the distribution name/version), and a table of
rejected plugins with the reason.

### Scorer config

Scorers run without network or LLM calls and never need a `model`. They score 0.0 (with reasoning)
on bad output and never raise on it; bad config raises `ConfigError` at construction.

Common keys (all scorers):

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `output_field` | `string` | none | Dot path into JSON output; score that field instead of the raw text. A missing field scores 0.0 |
| `expected_field` | `string` | none | Dot path into the scenario for the expected value |

Expected value order: `expected_field` -> `scenarios.field_mapping.expected_output` -> `expected_output`
-> `expected` -> `expected_behavior`. Scorers that need an expected value (`exact_match`,
`text_similarity`, and `contains` without `values`) fail validation with a `ConfigError` listing the scenario ids
that have none (`preflight`). If a scorer still meets a missing expected value at evaluate time it scores 0.0
with reasoning `"no expected value ..."`.

| Type | Key | Default | Description |
|------|-----|---------|-------------|
| `exact_match` | `case_sensitive` | `false` | Compare case-sensitively |
| | `strip` | `true` | Strip surrounding whitespace first |
| | `normalize_whitespace` | `false` | Collapse runs of whitespace |
| `contains` | `values` | none | Strings to look for (else the expected value) |
| | `mode` | `"any"` | `any` or `all` |
| | `case_sensitive` | `false` | |
| `regex` | `pattern` | required | Compiled at construction |
| | `flags` | none | Names (`IGNORECASE`, `"IGNORECASE\|MULTILINE"`) or letters (`"im"`), string or list |
| | `match` | `"search"` | `search` or `fullmatch` |
| | `must_match` | `true` | `false` inverts the score |
| | | | Input is truncated to 1 MB |
| `json_valid` | `extract` | `false` | First pull a fenced/embedded JSON block |
| `json_schema` | `schema` | | Inline JSON Schema (exactly one of `schema`/`schema_path`) |
| | `schema_path` | | File relative to the eval dir; confined to it (`ConfigError` otherwise). Remote `$ref`s are never fetched |
| | `extract` | `true` | First pull a fenced/embedded JSON block. Reasoning lists up to 3 errors with their JSON path |
| `text_similarity` | `method` | `"ratio"` | `ratio` (difflib) or `token_f1` (SQuAD-style) |

### Custom judges (python & entry points)

`type: "python"` loads `config.callable`, one of:

- `"path/to/file.py:name"`: resolved against the eval directory and confined to it. The file is imported under
  `gavel_user_judges.<sha1(path)[:10]>` once per process.
- `"package.module:name"`: any importable module.

`name` is either a function `(scenario, output, config)` (sync or async) returning a `float`, a `dict`
(`JudgeResult` fields) or a `JudgeResult`, or a `Judge` subclass, which receives the `JudgeConfig` and runs
its own `evaluate` (and `preflight`, if defined). Scores outside `[0, 1]` raise `JudgeError`; they are never clamped.
`config` is the judge's `config` dict (including the injected `_gavel_eval_dir` and `field_mapping` keys).

Installed packages register judge types via the `gavel_ai.judges` entry-point group
(`acme.pii_leak = "acme_judges:PiiLeak"`). Entry-point types must contain a `.`, must load to a `Judge`
subclass, and must be unique across distributions. Any violation (un-namespaced name, import error, non-`Judge`
target, two distributions offering one name) is logged at ERROR and the type becomes unavailable; evals using it
fail at run start with the reason, and other types are unaffected. `DeterministicMetric` plugins are not supported.

**Trust boundary:** plugin and `python` judge code runs in-process with full privileges, the same boundary as
`protocol: "script"` SUTs. Only run evals and install packages you trust.

### Reserved config keys

Before a judge runs, gavel injects these keys into `config` of every in-process judge (all types except external `protocol` judges). They are reserved: do not set them yourself, and they are excluded from the judge's `config_hash`.

| Key | Source | Purpose |
|-----|--------|---------|
| `_gavel_eval_dir` | the eval directory (absolute path) | Lets judges resolve and confine files they reference (schemas, plugins) |
| `field_mapping` | `scenarios.field_mapping`, when set | Where the judge finds input / expected / actual values |
| `model`, `model_family`, `api_key`, `base_url` | resolved from `agents.json` when the judge names a model | Existing model-resolution keys |

Judge preparation works on copies of the configuration; the objects loaded from `eval_config.json` are never modified. Judge classes may define an optional `preflight(scenarios)` method; `ValidatorStep` and the judge runner call it before any model call, and a `ConfigError` from it fails the run with the offending scenario ids (for example, `deepeval.geval` requires an expected output on every scenario).

### Markdown Judge Config Format

When `markdown_path` is set, the file is parsed for these sections (h2 headings):

```markdown
## Criteria
Your evaluation criteria text here.

## Evaluation Steps
- Step one
- Step two

## Threshold
0.75

## Guidelines
Additional guidance for the judge.
```

Missing sections are silently ignored. Parsed values are merged into the judge config; `config_ref` values take precedence over markdown values.

### Criteria Templating

`criteria` and `evaluation_steps` support `{{key}}` substitution using scenario context:
- Dict `input` fields are unpacked: `{{field_name}}`
- String `input` is available as `{{input}}`
- `metadata` keys are merged in: `{{metadata_key}}`
- Unknown placeholders pass through unchanged.

A judge's criteria are rendered **once per run, from the first scenario**: a judge is constructed once and every scenario is scored against that single rendered text. A placeholder whose value differs between scenarios would therefore silently score every scenario against the first scenario's value, so `ValidatorStep` rejects it with an error (`placeholder(s) differ across scenarios ... but criteria are rendered once per judge`) before any model call. Use a placeholder only for values that are the same in every scenario, or use `scenarios.field_mapping` / the judge's per-scenario inputs (`expected_output`, `context`) for values that vary.

### ClassifierMetric config

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `prediction_field` | `string` | `"prediction"` | Dot-notation path in JSON processor output |
| `actual_field` | `string` | `"actual"` | Dot-notation path in scenario (input dict or scenario fields) |
| `report_metric` | `string` | `"accuracy"` | `accuracy`, `f1`, `fbeta`, `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa`, `roc_auc`, `log_loss`, `brier` |
| `average` | `string` | `"weighted"` | `weighted`, `macro` or `micro`; applies to `f1`, `fbeta`, `precision`, `recall` |
| `beta` | `float` | `1.0` | Beta for fbeta; required when `report_metric = "fbeta"` |
| `probability_field` | `string` | none | Dot path to the predicted probability in the output: a scalar in [0, 1] (probability of `positive_label`) or an object `{label: probability}` (multiclass, one-vs-rest). Required by `roc_auc`, `log_loss`, `brier`; samples with a missing or invalid probability are skipped (`skip_reason` contains `probability`) |
| `positive_label` | `string` | none | Positive class for scalar probabilities (compared after `strip().lower()`) |

Labels are normalized (`strip().lower()`) before scoring. Direction: `log_loss` and `brier` are lower-is-better; every other classifier metric is higher-is-better. `average`, `beta` (fbeta only) and `positive_label` are recorded in `judge_specs.json` `metric_params`.

### RegressionMetric config

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `prediction_field` | `string` | `"prediction"` | Dot-notation path in JSON processor output |
| `actual_field` | `string` | `"actual"` | Dot-notation path in scenario |
| `report_metric` | `string` | `"mean_absolute_error"` | `mean_absolute_error`, `mean_squared_error`, `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error`, `max_error` (all lower-is-better), `r2_score` (higher-is-better) |
