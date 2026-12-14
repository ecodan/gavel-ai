# Gavel Config Schema Reference

> Authoritative field reference derived from canon/schema.md and Pydantic models.
> When this document conflicts with scaffolded file comments, the code wins.

---

## Project Initialization

Run `gavel init` once per project to write `.gavel/config.json`:

```bash
gavel init                      # uses ./evals as eval root
gavel init --eval-root ./evals  # explicit path
gavel init --force              # overwrite existing config
```

`.gavel/config.json` format:
```json
{ "eval_root": "./evals" }
```

All commands resolve the eval root via 4-tier lookup: `--eval-root` flag →
`GAVEL_EVAL_ROOT` env var → `.gavel/config.json["eval_root"]` → `.gavel/evaluations`.

---

## Directory Layout

```
.gavel/
└── config.json                 ← project config (written by `gavel init`)

{eval_root}/{eval_name}/        ← default: .gavel/evaluations/{eval_name}
├── config/
│   ├── eval_config.json        ← evaluation config (required)
│   ├── agents.json             ← model + agent definitions (required)
│   ├── prompts/
│   │   └── {name}.toml         ← versioned prompt templates
│   └── judges/
│       └── {name}.toml         ← optional external judge configs (config_ref)
├── data/
│   └── scenarios.json          ← test scenario array
└── runs/
    └── {run_id}/
        ├── results_raw.jsonl
        ├── results_judged.jsonl
        ├── manifest.json
        └── report.html
```

---

## `eval_config.json`

Pydantic model: `gavel_ai.models.config.EvalConfig`

### Top-level fields

| Field | Type | Required | Description |
|---|---|---|---|
| `eval_type` | `"oneshot" \| "conversational" \| "autotune"` | Yes | Evaluation workflow type |
| `workflow_type` | `"oneshot" \| "conversational"` | Auto | Code-internal field; defaults to `"oneshot"`. Set automatically — do not change manually. |
| `eval_name` | string | Yes | Matches the directory name under `.gavel/evaluations/` |
| `description` | string | No | Human-readable description of this eval |
| `test_subject_type` | `"local" \| "external"` | Yes | `"local"` = prompt-based; `"external"` = drives a real system under test via HTTP or subprocess. **Migration note:** `"in-situ"` is accepted as a deprecated alias — it normalizes internally to `"external"` and emits a `WARNING`-tier deprecation log; update configs still using `"in-situ"` to `"external"`. |
| `test_subjects` | array | Yes | One or more test subjects (see below) |
| `variants` | (string \| object)[] | Yes | The arms compared in one run. A string is a `_models` key or an agent key from `agents.json` (local), or any label (external). An object is an inline variant (see below) |
| `scenarios` | object | Yes | Scenario source config (see below) |
| `execution` | object | No | Simple concurrency config (mutually exclusive with `async`) |
| `async` | object | No | Advanced async config (takes precedence over `execution`) |
| `conversational` | object | Cond. | Required when `eval_type == "conversational"` |
| `error_policy` | object | No | Controls run behaviour on errors (see below). Omit to use defaults. |
| `stats` | object | No | Statistics settings: confidence intervals and variant comparisons (see below) |
| `gates` | object | No | CI gates; a failing gate makes `gavel oneshot run` exit 3 (see below) |

Unknown top-level keys are ignored with a WARNING that suggests the closest key (`Did you mean 'gates'?`). Inside `stats`, `gates` and each gate rule, unknown keys are errors.

### `error_policy`

Controls how the run responds to ERROR and WARNING-tier issues. All fields are optional; omitting the section is equivalent to the defaults.

| Field | Type | Default | Description |
|---|---|---|---|
| `exit_on_error` | bool | `true` | Halt immediately on ERROR-tier issues (LLM 4xx/5xx, rate limits). Set `false` to record the error in `OutputRecord.error` and continue to the next scenario. |
| `exit_on_warning` | bool | `false` | Halt immediately on WARNING-tier issues (schema/config validation failures). Set `true` for fail-fast on validation errors. |

**Example** — tolerate per-scenario LLM failures:
```json
"error_policy": {
  "exit_on_error": false
}
```

**Example** — strict mode, halt on any issue:
```json
"error_policy": {
  "exit_on_error": true,
  "exit_on_warning": true
}
```

### `test_subjects[]`

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt_name` | string | If local | Name of prompt in `prompts/` (without `.toml`) |
| `system_id` | string | If external | Identifier for the external system under test |
| `protocol` | `"http" \| "script"` | If external | Transport for driving the external system. `Literal`, required when `test_subject_type == "external"`. `"http"` = call an HTTP endpoint; `"script"` = invoke a subprocess (CLI/script). |
| `abort_on_exec_failure` | bool | No (default `True`) | Halt the run when the external invocation itself fails (process crash, non-2xx transport error, timeout) — i.e. a `PROCESS_FAILURE`-tier outcome. Set `false` to record the failure on the scenario's `OutputRecord` and continue. |
| `abort_on_process_error` | bool | No (default `False`) | Halt the run when the external system executes but reports an application-level issue (`status: "error"` / non-empty `issue` in its response envelope) — i.e. a `PROCESS_SUCCESS_WITH_ISSUE`-tier outcome. Set `true` for fail-fast on application errors. |
| `adapter` | `string \| null` | No (default `"gavel"`) | Wire-format/envelope identity, orthogonal to `protocol` (the transport axis). Reserved for future front-door (native-protocol) adapters; only `"gavel"` (Gavel's own `ExternalTaskRequest`/`ExternalResponseEnvelope` glue) is implemented today. Omitting it preserves current behavior exactly. |
| `config` | object | No | Additional subject config; shape depends on `protocol` (see below) |
| `judges` | array | No | Judges applied to this subject's output |

**Only `test_subjects[0]` executes.** The engine reads a single active subject
for SUT execution — any additional entries are inert unless promoted to index 0.
**But `judges` are pooled across *every* `test_subjects` entry**, not just index
0 — `JudgeRunnerStep` sums `subject.judges` for the whole list. If you keep a
second (inactive) subject around for reference or as an alternate transport,
give it `judges: []`, or its judges will still execute — and double-judge —
against every run. This is exactly what `gavel oneshot create --type external`
scaffolds: an active `sut-script` subject with the real judges, and an inert
`sut-http` placeholder with `judges: []`.

### `variants[]` — string and inline variants

A **string** variant is a `_models` key or an agent key (`_models` is checked first; an
agent's `model_parameters` merge over its model's). For **external** subjects a string is just
a label (`["baseline", "candidate"]`): no `agents.json` entry is needed and records carry
`model_version: null`.

An **inline** variant derives an arm from a base with a few overrides, so one run can compare
models, parameters, prompt versions, or external-subject settings without hand-writing an
agent per combination:

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | string | Yes | Unique variant id; used as `variant_id` in records and by `stats.reference_variant`, gate rules, reports, `compare`. Charset `^[A-Za-z0-9][A-Za-z0-9._:-]*$` |
| `agent` | string | Local: one of `agent`/`model` | Base agent key (its model + its `model_parameters`) |
| `model` | string | Local: one of `agent`/`model` | Base `_models` key |
| `set` | object | No (default `{}`) | Dotted path → value overrides. External variants take no `agent`/`model` |

Allowed `set` paths (anything else is rejected, so scenarios, judges, stats and gates can't vary):

| Subject | Path | Value |
|---|---|---|
| local | `model` | a `_models` key |
| local | `model_parameters.<name>` | `temperature`, `top_p`, `presence_penalty`, `frequency_penalty` (numbers), `max_tokens`, `seed` (ints), `timeout` (> 0), `stop_sequences` (list of strings) |
| local | `prompt` | `"name"` (= `name:latest`) or `"name:version"`; must exist. Not allowed in autotune evals. The variant's records get `test_subject` = this value |
| external http | `config.endpoint`, `config.method`, `config.trace_header`, `config.headers[.<name>]`, `config.auth[.<key>]` | as the base config |
| external script | `config.command`, `config.timeout`, `config.request_filename`, `config.response_filename`, `config.env[.<NAME>]` | as the base config |

```json
"variants": [
  "claude-haiku",
  {"id": "haiku-hot", "model": "claude-haiku", "set": {"model_parameters.temperature": 0.9}},
  {"id": "haiku-v2", "model": "claude-haiku", "set": {"prompt": "assistant:v2"}},
  {"id": "gpt", "agent": "assistant_agent", "set": {"model": "gpt-5-mini"}}
]
```

```json
"variants": [
  {"id": "whisper",  "set": {"config.env.ENGINE": "whisper"}},
  {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet", "config.timeout": 600}}
]
```

Precedence (local): model params → base agent params → `set`. Two variants resolving to the
same configuration are rejected (when either is inline). All problems are reported before any
model call, naming the variant and path, e.g.
`variants[1] "haiku-hot": set "model_parameters.temprature": not a supported model parameter (did you mean "temperature"?)`.
Conversational evals accept string variants only. Each run records what every variant
resolved to in `runs/<id>/.config/variants.json` (configured values; `provider_auth` omitted).

#### `test_subjects[].config` for `protocol: "http"`

| Field | Type | Required | Description |
|---|---|---|---|
| `endpoint` | string | Yes | URL of the HTTP endpoint to call |
| `method` | string | No | HTTP method (e.g. `"POST"`) |
| `headers` | object | No | Static headers to send with each request |
| `auth` | object | No | Authentication config (e.g. bearer token, API key) |
| `trace_header` | string | No | Header name used to round-trip a `trace_id` for request/response correlation |

#### `test_subjects[].config` for `protocol: "script"`

| Field | Type | Required | Description |
|---|---|---|---|
| `command` | string[] | Yes | Argument-list invocation (e.g. `["python", "/abs/path/run.py"]`) — never a shell string. Put every argument here; use absolute paths (the subprocess runs in a per-request temp directory) |
| `env` | object (string values) | No | Environment variables merged over the parent environment for each subprocess. Non-string values fail the run |
| `timeout` | number | No | Seconds the subprocess may run (> 0, fractional allowed); default `async.task_timeout_seconds`. A timed-out request is a process failure |
| `request_filename` / `response_filename` | string | No | Filenames (not paths) used to exchange the request/response payloads in the per-invocation temp directory |

`args` and `working_dir` are **not** supported: the working directory is always the
per-request temp directory (it holds the request/response files).

### `test_subjects[].judges[]`

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Unique judge name within this test subject |
| `type` | string | Yes | Judge type identifier (e.g., `"deepeval.geval"`) |
| `model` | string | No | Shorthand for `config.model` |
| `threshold` | float | No | Pass/fail threshold (0.0–1.0). Defaults to `0.7`. |
| `criteria` | string | No | Top-level shorthand for `config.criteria` (geval) |
| `evaluation_steps` | string[] | No | Top-level shorthand for `config.evaluation_steps` (geval) |
| `config` | object | No | Judge-specific config (see below and `references/judges-reference.md`) |
| `config_ref` | string | No | Name key for external judge config in `config/judges/{name}.toml` (loaded and merged at run time) |

#### `judges[].config` for `classifier` and `regression`

| Field | Type | Default | Description |
|---|---|---|---|
| `prediction_field` | string | `"prediction"` | Dot-notation path into the JSON processor output for the predicted value |
| `actual_field` | string | `"actual"` | Dot-notation path into the scenario (`input` dict first, then top-level) for the ground-truth value |
| `report_metric` | string | `"accuracy"` / `"mean_absolute_error"` | scikit-learn metric. Classifier: `accuracy`, `f1`, `fbeta`. Regression: `mean_absolute_error`, `mean_squared_error`, `r2_score`. |
| `beta` | float | `1.0` | Required when `report_metric == "fbeta"` (classifier only) |

Results appear in the HTML report under a separate **Deterministic Metrics** section.
They are **never** written to `results_raw.jsonl` or `results_judged.jsonl`.

#### `judges[].config` for `deepeval.geval`

| Field | Type | Default | Description |
|---|---|---|---|
| `model` | string | — | Model key from `agents.json` |
| `criteria` | string | — | One sentence describing what "good" looks like |
| `evaluation_steps` | string[] | — | 3–6 concrete checks evaluated in order |
| `threshold` | float | `0.7` | Pass/fail cutoff (0.0–1.0 raw DeepEval scale) |
| `strict_mode` | bool | `false` | Return binary 0/1 score instead of continuous. Normalizes to score 0.0 or 1.0. |
| `expected_output_template` | string | — | Jinja2 template rendered with `scenario.input` fields + `scenario.metadata` |
| `evaluation_params` | string[] | `["input", "actual_output", "expected_output"]` | Which `LLMTestCase` fields to send to the judge LLM. Valid values: `input`, `actual_output`, `expected_output`, `context`, `retrieval_context`. Omit `input` to avoid re-sending large scenario inputs (e.g. full page HTML) when criteria only compares output to golden. |

Retained `evaluation_params` values are resolved from `scenarios.field_mapping` or `scenario.expected_behavior` — see `scenarios.field_mapping` above.

### `scenarios`

| Field | Type | Required | Description |
|---|---|---|---|
| `source` | `"file.local" \| "file.remote" \| "generator"` | Yes | Where scenarios come from |
| `name` | string | Yes | Filename (e.g., `"scenarios.json"`) |
| `field_mapping` | object | No | Maps scenario file fields → GEval test-case params (see below) |

#### `scenarios.field_mapping`

Declares how to extract GEval test-case params from each scenario record using **dot-notation paths**.
Configured once per eval; applies to every `deepeval.geval` judge in the run.

| Sub-field | Type | Description |
|---|---|---|
| `input` | string | Dot-notation path to input text (e.g., `"input.query"`). Defaults to `input.text` → `input.query` → `str(input)`. |
| `expected_output` | string | Dot-notation path to expected/golden output (e.g., `"expected_output"`, `"metadata.golden"`). Defaults to `scenario.expected_behavior`. |
| `actual_output` | string | Dot-notation path to pre-generated output (overrides live processor output). Only needed for offline re-judging. |

**Validation**: If any GEval judge is configured and a scenario cannot resolve `expected_output`
(via `field_mapping.expected_output` or the `expected_behavior` fallback), gavel raises
`ConfigError` before any API call.

**Example** (scenario file uses `"expected_output"` field):
```json
"scenarios": {
  "source": "file.local",
  "name": "scenarios.json",
  "field_mapping": {
    "expected_output": "expected_output"
  }
}
```

**Example** (expected output nested in metadata):
```json
"scenarios": {
  "source": "file.local",
  "name": "scenarios.json",
  "field_mapping": {
    "input": "input.query",
    "expected_output": "metadata.golden_schema"
  }
}
```

### `execution` (simple concurrency)

| Field | Type | Default | Description |
|---|---|---|---|
| `max_concurrent` | int | 5 | Max parallel scenario executions |
| `trials` | int | 1 | Independent executions of every (scenario, variant) pair (1-100). Scores average over trials; `run_stats.json` reports flakiness. Setting `seed` in a variant's `model_parameters` with `trials > 1` logs a warning (identical samples) |

### `stats`

| Field | Type | Default | Description |
|---|---|---|---|
| `ci_level` | float | 0.95 | Confidence level of intervals |
| `bootstrap_samples` | int | 2000 | Resamples for per-record judges |
| `population_bootstrap_samples` | int | 1000 | Resamples for classifier / regression metrics |
| `permutation_samples` | int | 10000 | Permutations per paired comparison |
| `seed` | int | 0 | Base seed (results are reproducible) |
| `alpha` | float | 0.05 | Significance level of verdicts and of `max_regression` gates |
| `min_effect` | float | 0.0 | Smallest absolute delta that can be a verdict |
| `reference_variant` | string | `variants[0]` | Variant id the others are compared with; must be a configured variant id (string or inline `id`) |
| `low_power_scenarios` | int | 20 | Below this many scenarios a low-power note prints |

### `gates`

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

| Field | Type | Default | Description |
|---|---|---|---|
| `baseline` | string | `"milestone"` | Run id, run-directory path, `"milestone"` or `"previous"` |
| `on_missing_baseline` | `"skip"` \| `"fail"` | `"skip"` | What regression rules do without a baseline |
| `max_error_rate` | float | none | Per-variant ceiling on system-under-test errors (0-1) |
| `rules[]` | object | `[]` | `judge` (id, or `"*"` with `max_regression` only), optional `variant` (a variant id), and **exactly one** of `min_mean`, `max_mean`, `min_ci_low`, `min_pass_rate` (judge needs a threshold), `max_regression`. `require_significance` (default true) applies to `max_regression` |

`max_regression` compares with the baseline using the unadjusted p-value. Rules fail closed when statistics are missing. `ValidatorStep` rejects unknown judges/variants and malformed rules (`gates.rules[0].judge: unknown judge 'x'`) before any model call. CLI: `--fail-under JUDGE=VALUE` adds a `min_mean` rule; `--no-gates` disables gates. Full guide: `docs/guides/gating-in-ci.md`.

### `async` (advanced, takes precedence)

| Field | Type | Default | Description |
|---|---|---|---|
| `num_workers` | int | 8 | Worker pool size |
| `arrival_rate_per_sec` | float | 20.0 | Scenario arrival rate |
| `exec_rate_per_min` | int | 100 | Max executions per minute |
| `max_retries` | int | 3 | Retry attempts on transient failure |
| `task_timeout_seconds` | int | 300 | Timeout per scenario (5 min) |
| `stuck_timeout_seconds` | int | 600 | Global stuck detection timeout |
| `emit_progress_interval_sec` | int | 10 | Progress log interval |

### `conversational` (required for conv evals)

| Field | Type | Default | Description |
|---|---|---|---|
| `max_turns` | int | 10 | Maximum conversation turns |
| `max_turn_length` | int | 2000 | Max characters per turn |
| `max_duration_ms` | int | 300000 | Max conversation duration (5 min) |
| `turn_generator.model_id` | string | — | Model key for the turn generator |
| `turn_generator.temperature` | float | 0.0 | Turn generator temperature |
| `turn_generator.max_tokens` | int | 500 | Max tokens per generated turn |
| `elaboration.enabled` | bool | false | Enable turn elaboration |

### `tuning` (required when `workflow_type: "autotune"`)

All numeric score fields are on the **0.0–1.0 scale** — the native scale of
every judge type (GEval/DeepEval-backed and deterministic `classifier`/
`regression` alike), so no rescaling occurs.

| Field | Type | Default | Description |
|---|---|---|---|
| `max_rounds` | int | — (required, ≥ 1) | Hard upper bound on optimization iterations |
| `convergence_threshold` | float | 0.02 | Stop if `\|current_score - previous_score\| < threshold` (0.0–1.0) |
| `target_score` | float \| null | null | Stop early once `avg_score` reaches this value (0.0–1.0); omit/null to disable |
| `degradation_tolerance` | float | 0.05 | Stop if `avg_score` drops by more than this amount round-over-round (0.0–1.0) |
| `tuning_agent_model` | string | — (required) | Model ID — must match a key under `_models` in `agents.json`; this is the meta-optimizer LLM, independent of the variant(s) being tuned |
| `tuning_agent_temperature` | float | 0.7 | Temperature for the meta-optimizer's rewrite calls (0.0–2.0) |

Convergence is checked in priority order each round: `max_rounds_reached` →
`target_score_achieved` → `minimal_improvement` → `performance_degraded`. The
first criterion that matches stops the run and is recorded as
`convergence_reason` in `run_summary.json` and the HTML report.

---

## `agents.json`

No strict top-level Pydantic model. Validated ad-hoc.

### `_models` section

Each key under `_models` is a **model ID** referenced by `eval_config.json "variants"` (string variants, or an inline variant's `model` / `set.model`), by agent entries and by judges.

| Field | Type | Required | Description |
|---|---|---|---|
| `model_provider` | `"anthropic" \| "openai" \| "vertex_ai" \| "ollama" \| "bedrock"` | Yes | Provider |
| `model_family` | `"claude" \| "gpt" \| "gemini" \| "qwen"` | Yes | Used for DeepEval model routing |
| `model_version` | string | Yes | Provider-specific model ID (e.g., `"claude-haiku-4-5-20251001"`) |
| `model_parameters.temperature` | float | No | Default: 0.7 |
| `model_parameters.max_tokens` | int | No | Default: 4096 |
| `model_parameters.top_p` | float | No | Default: 1.0 |
| `provider_auth.api_key` | string | Cond. | API key or `"{{ENV_VAR}}"` / `"${ENV_VAR}"` template |
| `provider_auth.base_url` | string | Ollama | Required for Ollama (`"http://localhost:11434"`) |

**Note on API key resolution**: `{{ANTHROPIC_API_KEY}}` and `${ANTHROPIC_API_KEY}` templates
ARE auto-resolved from environment variables in DeepEval judge model creation. However,
the main LLM call path does NOT auto-resolve them — set real keys or environment variables directly.

### Agent entries (non-`_models`)

Used for conversational turn generators and judge model resolution.

| Field | Type | Required | Description |
|---|---|---|---|
| `model_id` | string | Yes | Key into `_models` |
| `prompt` | string | Yes | `"prompt-name:v1"` or `"prompt-name:latest"` |
| `model_parameters` | object | No | Overrides for this agent |
| `custom_configs` | object | No | Arbitrary agent-specific config |

---

## `prompts/{name}.toml`

```toml
v1 = '''
System prompt text here.
Use {{input}} for scenario input substitution.
'''

v2 = '''
Updated prompt text.
'''
```

**Rules:**
- Version keys must be `v1`, `v2`, … (sequential integers, no gaps)
- Reference format in `agents.json`: `"prompt-name:v1"` or `"prompt-name:latest"`
- `"latest"` resolves to the highest numbered version at runtime
- `{{input}}` is the standard variable for scenario `input` field injection
- Prompts are TOML triple-quoted strings — avoid unescaped triple quotes in content

### `runs/<run_id>/prompts.toml` (autotune runtime, not a config file)

Autotune writes its own per-run `prompts.toml` inside `runs/<run_id>/` —
distinct from the eval's permanent `config/prompts/{name}.toml`. `v1` is
seeded from the eval's current prompt at run start; each subsequent version is
appended by `TuneStep` after a judged iteration:

```toml
[v1]
prompt = "Original seed prompt text..."

[v2]
prompt = "LLM-rewritten prompt text..."
iteration = 1
avg_score = 0.742
```

| Field | Present on | Description |
|---|---|---|
| `prompt` | all versions | The full prompt text used for that iteration |
| `iteration` | `v2+` | The 1-based iteration number that produced this version |
| `avg_score` | `v2+` | The judged score (0.0–1.0, normalized) that triggered this rewrite |

This file is what you copy from when promoting a winning version — see the
autotune skill section (§13, Stage 6) for the promotion steps.

---

## Key Cross-File Relationships

```
eval_config.json variants[] (local)  →  agents.json _models keys or agent keys
                                        (inline: agent / model / set.model)
eval_config.json variants[] (external) →  labels; no agents.json entry needed
eval_config.json test_subjects[].prompt_name  →  prompts/{name}.toml
eval_config.json judges[].config.model        →  agents.json _models keys
agents.json agent.model_id           →  agents.json _models keys
```

---

## Common Mistakes

| Mistake | Fix |
|---|---|
| `eval_config.json` references a model key not in `agents.json._models` | Add the model entry to `_models` |
| A local string variant is neither a `_models` key nor an agent key | Match the name exactly to a `_models` or agent key, or use an inline variant `{"id": ..., "model": ...}` |
| Writing one agent per model × temperature × prompt combination | Use inline variants with `set` overrides instead |
| Prompt version gap (e.g., v1, v3) | Rename to sequential versions |
| `{{ENV_VAR}}` in api_key not resolving for main LLM calls | Export the env var or hardcode the key (dev only) |
| `execution` and `async` both set | Remove `execution`; `async` takes precedence |
| `conversational` section missing for conv eval | Add the full `conversational` block to `eval_config.json` |
