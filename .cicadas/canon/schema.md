# Schema Reference

> Canon document. Authoritative as-implemented file format reference for gavel-ai.
> Updated by the Synthesis agent at the close of each initiative.
>
> **Source of truth**: This document reflects what the code actually reads and writes.
> Where this conflicts with BMAD planning artifacts, the code wins.

---

## Directory Layout

```
.gavel/
└── evaluations/
    └── {eval_name}/
        ├── config/
        │   ├── eval_config.json      ← evaluation config
        │   ├── agents.json           ← model + agent definitions
        │   ├── prompts/
        │   │   └── {name}.toml       ← versioned prompt templates
        │   └── judges/               ← optional external judge configs
        │       └── {name}.json
        ├── data/
        │   └── scenarios.json        ← test scenarios array
        └── runs/
            └── {run_id}/
                ├── .config/          ← immutable config snapshot
                │   ├── eval_config.json
                │   ├── agents.json
                │   ├── variants.json     ← resolved variants (when they resolve; new in 0.5.0)
                │   └── scenarios.json    ← only the selected scenarios under `run --scenarios`
                ├── results_raw.jsonl       ← OutputRecord rows (immutable)
                ├── results_judged.jsonl    ← derived: raw record + judges[] (rewritten whole per judge pass)
                ├── results_deterministic.json ← per-variant classifier/regression results
                ├── judge_specs.json        ← judges that produced the scores
                ├── run_stats.json          ← CIs, pass/flake rates, within-run comparisons
                ├── compare_<baseline>.json/.md ← optional: oneshot compare / regression gates
                ├── gates.json              ← optional: gate outcomes of `oneshot run`
                ├── manifest.json           ← run summary + milestone flags
                ├── report.html             ← rendered report
                ├── telemetry.jsonl         ← OTel spans
                └── run.log                 ← structured execution log
```

---

## Configuration Files

### `eval_config.json`

> `stats` and `gates` blocks (and each `gates.rules[]` item, and each inline `variants[]` object) use `extra="forbid"`: unknown keys fail validation. Each gate rule sets exactly one of `min_mean`, `max_mean`, `min_ci_low`, `min_pass_rate`, `max_regression` (`require_significance` default true); `judge: "*"` only with `max_regression`. Unknown top-level keys in `eval_config.json` log a WARNING with a closest-match suggestion.

Pydantic model: `gavel_ai.models.config.EvalConfig`

```json
{
  "eval_type": "oneshot | conversational | autotune",
  "workflow_type": "oneshot | conversational",
  "eval_name": "string",
  "description": "string (optional)",
  "test_subject_type": "local | remote",
  "test_subjects": [
    {
      "prompt_name": "string (required if local)",
      "system_id": "string (required if remote)",
      "protocol": "acp | open_ai (remote only, optional)",
      "config": {},
      "judges": [
        {
          "name": "string (unique per test subject)",
          "type": "deepeval.geval | deepeval.faithfulness | ...",
          "model": "string (shorthand for config.model, optional)",
          "config": {
            "model": "string (model key from agents.json._models)",
            "criteria": "string (required for geval)",
            "evaluation_steps": ["string"],
            "threshold": 0.7
          },
          "config_ref": "string (path to judges/{name}.json, optional)",
          "threshold": 0.7,
          "criteria": "string (top-level shorthand, optional)",
          "evaluation_steps": ["string"]
        }
      ]
    }
  ],
  "variants": [
    "model-or-agent-key (local) | label (external)",
    {"id": "inline-id", "agent": "agent-key (local, optional)", "model": "_models key (local, optional)",
     "set": {"model_parameters.temperature": 0.9}}
  ],
  "scenarios": {
    "source": "file.local | file.remote | generator",
    "name": "scenarios.json"
  },
  "execution": {
    "max_concurrent": 5,
    "trials": 1
  },
  "stats": {
    "ci_level": 0.95,
    "bootstrap_samples": 2000,
    "population_bootstrap_samples": 1000,
    "permutation_samples": 10000,
    "seed": 0,
    "alpha": 0.05,
    "min_effect": 0.0,
    "reference_variant": "defaults to variants[0]",
    "low_power_scenarios": 20
  },
  "gates": {
    "baseline": "milestone | previous | run-id | path",
    "on_missing_baseline": "skip | fail",
    "max_error_rate": 0.05,
    "rules": [
      {"judge": "correctness", "variant": "optional", "min_mean": 0.8}
    ]
  },
  "async": {
    "num_workers": 8,
    "arrival_rate_per_sec": 20.0,
    "exec_rate_per_min": 100,
    "max_retries": 3,
    "task_timeout_seconds": 300,
    "stuck_timeout_seconds": 600,
    "emit_progress_interval_sec": 10
  },
  "conversational": {
    "max_turns": 10,
    "max_turn_length": 2000,
    "max_duration_ms": 300000,
    "turn_generator": {
      "model_id": "string",
      "temperature": 0.0,
      "max_tokens": 500
    },
    "elaboration": {
      "enabled": false,
      "elaboration_template": "string (optional)",
      "model_id": "string (optional)"
    },
    "retry_config": {
      "max_retries": 3,
      "initial_delay_ms": 1000,
      "max_delay_ms": 30000,
      "backoff_factor": 2.0
    }
  }
}
```

**Notes:**
- `workflow_type` is a code-only field (not in the BMAD spec's JSON example) used for Literal validation. `eval_type` is the user-facing field. Both are stored in the file; `workflow_type` defaults to `"oneshot"`.
- The `"async"` key in the JSON file maps to the `async_config` Python field via Pydantic alias.
- `execution` and `async` are mutually exclusive; `async` takes precedence.
- `conversational` section is required when `workflow_type == "conversational"`.

#### Inline variants (`VariantSpec`, variant-overrides)

Each `variants` entry is a string or an inline object (`gavel_ai.models.config.VariantSpec`, `extra="forbid"`; the Python field is `overrides`, aliased and serialized as `set`). Resolution and validation live in `core/variants.py::resolve_variants`, shared by `ValidatorStep`, `ScenarioProcessorStep` and the run snapshot.

- **String entry** — local: `_models` key first, then agent key (agent `model_parameters` shallow-merged over the model's). External: a label only; never looked up, `model_version` is `null`.
- **Inline `id`** — required, must match `^[A-Za-z0-9][A-Za-z0-9._:-]*$` (checked at parse); unique across string and inline entries. It is the record `variant_id` and the name used by `stats.reference_variant`, `gates.rules[].variant`, reports and `compare`.
- **Base** — local: exactly one of `agent` or `model` (both, or neither, is an error). External: neither is allowed; the base is `test_subjects[0].config`.
- **`set` paths (closed per-variant view, not paths into `EvalConfig`)**:

| Subject | Allowed paths |
|---|---|
| local | `model` (a `_models` key), `model_parameters.<name>` (`SUPPORTED_MODEL_SETTINGS`: `temperature, max_tokens, top_p, seed, presence_penalty, frequency_penalty, stop_sequences, timeout`), `prompt` (`name` = `name:latest`, or `name:version`; must exist) |
| external http | `config.endpoint`, `config.method`, `config.trace_header`, `config.headers[.<k>]`, `config.auth[.<k>]` |
| external script | `config.command`, `config.request_filename`, `config.response_filename`, `config.timeout`, `config.env[.<k>]` |

  A whole-map path (`config.env`) replaces the map; a subkey path (`config.env.ENGINE`) sets one entry. Precedence: model, then agent `model_parameters`, then `set`.
- **Value checks**: `model_parameters` types (numbers / integers / positive `timeout` / list of strings for `stop_sequences`; booleans are not numbers), script `command` a non-empty list, `timeout` a positive number, `env` a map of strings; http `method` in GET/POST/PUT/DELETE/PATCH, `headers` a map of strings, `auth` an object; other keys non-empty strings. Only overridden keys are checked by the resolver; base-config `env`/`timeout` are checked when the step builds inputs.
- **Rejected before any model or subject call** (all problems collected, in variant order, each naming `variants[i] "id"` and the path, with close-match suggestions; values under `headers`/`auth`/`env` are never echoed): unknown/other-transport path, unsupported parameter, unknown base, `agent`+`model`, bad value, missing prompt version, duplicate id, and two variants resolving to the same effective config when at least one is inline (two string variants may still be identical).
- **Workflow limits**: autotune rejects a `prompt` override (autotune owns the prompt per iteration); the conversational step rejects inline variants (string variants only, resolved by its own agents-first lookup).
- **Script subject config** (base and variant alike): `config.env` is merged over the parent environment per subprocess; `config.timeout` (seconds, fractional allowed) replaces `async.task_timeout_seconds` for that subject; invalid values fail the step with a `ConfigError`. `args` / `working_dir` are not supported (the working directory is always the per-request temp dir).

---

### `agents.json`

Pydantic model: No strict top-level model — loaded as raw dict. Model entries validated ad-hoc.

```json
{
  "_models": {
    "model-key": {
      "model_provider": "anthropic | openai | vertex_ai | ollama | bedrock",
      "model_family": "claude | gpt | gemini | qwen",
      "model_version": "claude-haiku-4-5-20251001",
      "model_parameters": {
        "temperature": 0.7,
        "max_tokens": 4096,
        "top_p": 1.0
      },
      "provider_auth": {
        "api_key": "{{ANTHROPIC_API_KEY}}",
        "base_url": "https://... (optional)"
      }
    }
  },
  "agent-name": {
    "model_id": "model-key",
    "prompt": "prompt-name:v1",
    "model_parameters": {},
    "custom_configs": {}
  }
}
```

**Notes:**
- String variants in `eval_config.json "variants": [...]` name a `_models` key or an agent key (local subjects); inline variants reference them through `model` / `agent` / `set.model`. External subjects' variants need no `agents.json` entry (`_models` is required only for local evals and for judge models).
- `{{ENV_VAR}}` placeholders in `provider_auth.api_key` are NOT auto-interpolated by gavel-ai; the literal string is passed to the provider SDK.
- Agent entries (non-`_models`) are used for conversational turn generators and judge model resolution.

---

### `prompts/{name}.toml`

```toml
v1 = '''
System prompt text here.
Use {{input}} for scenario input substitution.
'''

v2 = '''
Updated prompt text.
'''
```

**Notes:**
- Version keys must be `v1`, `v2`, ... (sequential integers).
- Reference format in `agents.json`: `"prompt-name:v1"` or `"prompt-name:latest"` (resolves to highest version). An agent's `prompt` field only labels records; the template rendered is `test_subjects[0].prompt_name`, unless an inline variant sets `prompt` (rendered once per distinct prompt ref).
- `{{input}}` is the standard variable for scenario input injection.

---

### `data/scenarios.json`

Pydantic model: `gavel_ai.models.runtime.Scenario` (per element)

```json
[
  {
    "id": "unique-scenario-id",
    "input": "string or {\"key\": \"value\"}",
    "expected_behavior": "string (optional, used by judges)",
    "context": "string (optional)",
    "metadata": {}
  }
]
```

**Notes:**
- `expected_behavior` alias: also accepted as `"expected"` in JSON.
- `id` alias: also accepted as `"scenario_id"` in JSON.
- `input` can be a string or a dict; dict is JSON-serialized before passing to processors.
- `metadata` is passed through to OutputRecord and judge evaluation context.

---

## Run Output Files

### `results_raw.jsonl`

Pydantic model: `gavel_ai.models.runtime.OutputRecord`

One JSON object per line. Immutable after creation. Written incrementally during processor execution.

```json
{
  "test_subject": "prompt-name or system-id",
  "variant_id": "variant-key",
  "model_version": "claude-haiku-4-5-20251001",
  "trial": 0,
  "scenario_id": "scenario-id",
  "processor_output": "string output from LLM",
  "timing_ms": 1250,
  "tokens_prompt": 45,
  "tokens_completion": 22,
  "error": null,
  "metadata": {},
  "timestamp": "2026-01-10T10:30:45.123456+00:00"
}
```

**Notes:**
- `metadata` is optional (defaults to `{}`). The `OutputRecord` model uses `extra="ignore"`.
- `error` is `null` on success; non-null means execution failed but row is still written.
- `variant_id` is the configured variant id (string entry, or `VariantSpec.id` for inline variants); `model_version` holds the resolved model version (both new; old runs have model versions as `variant_id` and no `model_version`). External records have `model_version: null` (since 0.5.0). `test_subject` is the prompt name or agent `prompt` label (local), the inline `prompt` override value when one is set, or `system_id` (external).
- External subjects: `processor_output` is `result.output` (JSON-encoded if not a string); a `result` without `output` is stored whole as JSON; the other `result` fields go to `metadata.result_fields` (`ExternalResponseEnvelope.output_text()` / `result_fields()`, PR #10). Each external request's `metadata.variant_id` carries the variant id. `trial` defaults to 0 (`execution.trials` > 1 writes one record per trial). The record key is `(variant_id, scenario_id, trial)`.
- Appended once by the processor step; never rewritten (immutability invariant).

> **Spec divergence**: The BMAD `data-schemas-specification.md` lists `metadata` as absent from `OutputRecord`. The code includes it and writes it.

---

### `results_judged.jsonl`

Written by: `ReportRunnerStep` on every judge pass (`oneshot run` and `oneshot judge`). **Derived data**: written whole and atomically (temp file + `os.replace`), never appended, so a re-judge never duplicates entries. Readers keep the last entry per `(scenario_id, variant_id, trial)` for older files.

One JSON object per line. One row per scenario × variant execution. Judges embedded as array.

```json
{
  "test_subject": "prompt-name or system-id",
  "variant_id": "variant-key",
  "model_version": "claude-haiku-4-5-20251001",
  "trial": 0,
  "scenario_id": "scenario-id",
  "processor_output": "string output from LLM",
  "timing_ms": 1250,
  "tokens_prompt": 45,
  "tokens_completion": 22,
  "error": null,
  "timestamp": "2026-01-10T10:30:45.123456+00:00",
  "judges": [
    {
      "judge_id": "judge-name",
      "score": 0.8,
      "reasoning": "Explanation text",
      "evidence": "Supporting evidence (optional)",
      "error": null
    }
  ]
}
```

**Notes:**
- The `judges` array contains one entry per per-record judge (LLM, scorer, plugin and external) that scored the record. `error` is set when an external judge reported an error; such scores are excluded from statistics. Deterministic (`classifier`/`regression`) judges are population-level and live in `results_deterministic.json`.
- `score` is 0.0–1.0 (the judge's native scale, clamped).
- This is a combined format — processor output fields + embedded judge results.

> **Spec divergence**: The BMAD `file-formats-specification.md` describes `results_judged.jsonl` as flat `JudgedRecord` rows (one row per judge, join required with `results_raw.jsonl`). The code instead writes a combined format with `judges: []` embedded in each row. The combined format is authoritative — it avoids join complexity in the reporter.

---

### `manifest.json`

Written by: `ReportRunnerStep` at the end of a run.

Single JSON object. Used by `gavel oneshot list` and `gavel oneshot milestone`.

```json
{
  "timestamp": "2026-01-10T10:32:15.500000+00:00",
  "run_id": "run-20260110-103200",
  "eval_name": "assistant_quality",
  "config_hash": "sha256hex",
  "scenario_count": 50,
  "variant_count": 1,
  "judge_count": 2,
  "processor_type": "prompt_input | closedbox_input",
  "trials": 1,
  "gavel_version": "0.x.y",
  "status": "completed | partial | failed",
  "completed_count": 50,
  "failed_count": 0,
  "start_time_iso": "2026-01-10T10:30:00.000000+00:00",
  "end_time_iso": "2026-01-10T10:32:15.500000+00:00",
  "duration_seconds": 135.5,
  "scenario_filter": "1,3,5-9 (only when run with --scenarios)",
  "variants": ["model-key"],
  "is_milestone": false,
  "milestone_comment": null,
  "milestone_timestamp": null
}
```

**Notes:**
- `is_milestone`, `milestone_comment`, `milestone_timestamp` are set by `gavel oneshot milestone`.
- `config_hash` is SHA256 of the snapshotted config files (`.config/agents.json`, `eval_config.json`, `scenarios.json` and, since 0.5.0, `variants.json` when present) for reproducibility verification. New runs therefore hash differently from pre-0.5.0 runs of the same config; `compare` relies on each judge's `config_hash`, not this one.
- `processor_type` is written as `prompt_input` (local) or `external_http` (every external run, including script subjects; known inaccuracy noted in the variant-overrides tech design).
- `scenario_filter` is present only when the run used `oneshot run --scenarios` (`core/scenario_filter.py`: comma-separated 1-based positions, `A-B` ranges and scenario ids; selected scenarios keep file order). It is preserved on re-judge.
- `scenario_count` is the number of distinct scenario ids; `gavel_version` comes from `importlib.metadata`. On a re-judge the manifest is rewritten but `timestamp`/`duration_seconds` and the milestone fields are preserved.

> **Spec divergence**: The BMAD `file-formats-specification.md` mentions `run_metadata.json` (with `RunMetadata` schema) as the run summary file. The code writes `manifest.json` with a richer schema. `run_metadata.json` is defined in `gavel_ai.telemetry.metadata.RunMetadataSchema` but is not currently written during runs.

---

### `results_deterministic.json`, `judge_specs.json`, `run_stats.json`, `compare_<baseline>.json`, `gates.json`

Added by trustworthy-scores; full field tables live in `docs/specs/schema-outputs.md`. Summary:

- **`results_deterministic.json`**: `{"schema_version": 1, "results": [DeterministicRunResult]}`; one result per `(variant, deterministic judge)` with `population_score`, `higher_is_better`, `details` (`ClassifierDetails`: `labels`, `per_class`, `confusion_matrix`, `average`) and per-sample rows (classifier labels normalized with `strip().lower()`). Always rewritten on a judge pass (empty `results` when none).
- **`judge_specs.json`**: `{"schema_version": 1, "judges": [JudgeSpec]}`; `judge_id`, `type`, `kind` (`llm|scorer|plugin|deterministic|external`), effective `threshold`, `higher_is_better`, `report_metric`/`metric_params` (deterministic), `config_hash`. Missing in older runs: readers fall back to the `.config/` snapshot, then the live config, with a warning.
- **`run_stats.json`**: `schema_version`, `run_id`, `trials`, embedded `stats_config`, `variants[]` (`VariantStats`, SUT error rate), `judges[]` (`JudgeStats`), `comparisons[]` (`PairedComparison` vs `stats.reference_variant`), `warnings[]`. No timestamps; byte-identical on recompute; reused only if `stats_config` matches and no input file is newer.
- **`compare_<baseline>.json/.md`**: `CompareResult` written into the candidate run dir: scenario overlap, `trials_*`, `ci_level`, `warnings`, `comparisons[]`, `unmatched_variants/judges`, `variant_mapping` (legacy baselines), optional `gates`.
- **`gates.json`**: `GateReport` (`run_id`, `baseline_run`, `results[]` of `GateResult` with `status` `pass|fail|skip`, `observed`, `reason`, `note`). Written by `oneshot run` only; `oneshot judge` deletes stale copies; `compare` never writes it.

All of these are written via `atomic_write_text`.

---

### `.config/variants.json`

Written by `LocalRunContext.snapshot_run_config()` from the same resolver output the run executes (`core/variants.py::build_variants_snapshot`). Skipped, with a run-log line, when the variants do not resolve (`ValidatorStep` then fails the run). Old runs have no file; readers must not require it.

```json
{
  "schema_version": 1,
  "variants": [
    {"id": "claude-hot", "kind": "inline", "base": {"agent": "claude-standard"},
     "set": {"model_parameters.temperature": 0.9},
     "resolved": {"model": "claude-standard-model", "model_version": "claude-...",
                  "model_parameters": {"temperature": 0.9, "max_tokens": 4096},
                  "prompt": "assistant:latest"}},
    {"id": "sut-v2", "kind": "inline", "base": null,
     "set": {"config.env.ENGINE": "whisper"},
     "resolved": {"config": {"command": ["python", "sut.py"], "env": {"ENGINE": "whisper"}}}}
  ]
}
```

- `kind` is `string` or `inline`; a string variant has `set: {}` and `base` `{"model": key}` / `{"agent": key}` (local) or `null` (external).
- Values are recorded as configured (`{{PLACEHOLDERS}}` stay unresolved); `provider_auth` is not part of the resolved local view and never appears.
- `.config/eval_config.json` keeps inline variants as objects; `variant_ids_from_snapshot(run_dir)` reads ids from it (strings or objects) for `run_stats` and `compare`.

---

### `telemetry.jsonl`

OpenTelemetry spans. One span per line in OTel JSON format.

```json
{
  "trace_id": "hex",
  "span_id": "hex",
  "parent_span_id": "hex or null",
  "name": "llm_call | judge_evaluation | scenario_processing",
  "start_time": 1704882645123456789,
  "end_time": 1704882646373456789,
  "attributes": {
    "llm.model": "claude-haiku-4-5-20251001",
    "llm.tokens.prompt": 45,
    "llm.tokens.completion": 22,
    "scenario.id": "scenario-id",
    "variant.id": "model-key"
  },
  "status": {"code": "OK"}
}
```

---

## Key Cross-File Relationships

| Reference | From | To |
|-----------|------|----|
| `variants[*]` (string, local) | `eval_config.json` | `agents.json._models` keys, then agent keys |
| `variants[*]` (string, external) | `eval_config.json` | nothing (label only) |
| `variants[*].agent` / `.model` / `.set["model"]` | `eval_config.json` | agent keys / `_models` keys |
| `variants[*].set["prompt"]` | `eval_config.json` | `prompts/{name}.toml` version |
| `variants[*].id` | `.config/variants.json` | `eval_config.variants[*]` id, in config order |
| `test_subjects[].prompt_name` | `eval_config.json` | `prompts/{name}.toml` |
| `test_subjects[].judges[].config.model` | `eval_config.json` | `agents.json._models` keys |
| `agent.model_id` | `agents.json` | `agents.json._models` keys |
| `results_raw.test_subject` | `results_raw.jsonl` | `eval_config.test_subjects[].prompt_name` |
| `results_raw.variant_id` | `results_raw.jsonl` | `eval_config.variants[*]` id (`EvalConfig.variant_ids()`) |
| `results_raw.scenario_id` | `results_raw.jsonl` | `data/scenarios.json[*].id` |
| `results_judged.*` | `results_judged.jsonl` | Superset of `results_raw` fields + `judges[]`, joined on `(scenario_id, variant_id, trial)` |
| `judges[].judge_id` | `results_judged.jsonl` | `judge_specs.json[].judge_id` (and `eval_config` judge `name`, or `system_id` for external judges) |
| `variants[*]` | `run_stats.json` / `compare_*.json` | `results_raw.variant_id` (variant key) |
| `gates.rules[].judge` / `.variant` | `eval_config.json` | judge ids / variant ids (validated before any model call) |
| `stats.reference_variant` | `eval_config.json` | variant id |

---

## Score Normalization

All judge scores are on the **0.0–1.0 float scale** — the native scale of every judge type, so no rescaling occurs at the `JudgeResult`/`JudgedRecord` level.

| Source scale | Normalization formula |
|---|---|
| DeepEval (0.0–1.0 float) | Passed through, clamped to [0.0, 1.0] |
| Custom/external judges | Passed through, clamped to [0.0, 1.0] |

---

## Version History

| Date | Change |
|------|--------|
| 2026-12-13 | variant-overrides (0.5.0): `variants` entries may be inline `VariantSpec` objects (`id`, `agent`/`model`, `set` over a closed per-variant view); new `.config/variants.json`, covered by `config_hash`; external records have `model_version: null`; script `config.env`/`config.timeout` honoured. Also documents PR #10 fixes on master: external `processor_output` = `result.output` with `metadata.result_fields`, `metadata.variant_id` in external requests, `manifest.scenario_filter` for `oneshot run --scenarios`. |
| 2026-11-29 | trustworthy-scores: `variant_id` is the variant key, `model_version` and `trial` on records; `results_judged.jsonl` rewritten whole; new `results_deterministic.json`, `judge_specs.json`, `run_stats.json`, `compare_*`, `gates.json`; manifest gains `trials`/`gavel_version`; config gains `execution.trials`, `stats`, `gates`. Removed references to nonexistent `ResultsExporter`/`ReJudge`. |
| 2026-04-11 | Initial canon document. Documents actual code format, flags two spec divergences in `results_judged.jsonl` and `manifest.json` vs `run_metadata.json`. |
| 2026-07-16 | Judge score scale changed from manufactured 1–10 integer to native 0.0–1.0 float (`normalize-judge-score-scale` tweak). |
