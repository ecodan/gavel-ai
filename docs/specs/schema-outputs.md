# gavel-ai Output Schema Reference

This document describes all output artifact schemas produced by a gavel-ai evaluation run.

For the request/response payload schemas exchanged with external systems under test or judges
(HTTP and script transports), see [schema-external-runner.md](schema-external-runner.md).

Run artifacts are stored under `.gavel/evaluations/{eval_name}/runs/{run_id}/`.

---

## Directory Layout

```
.gavel/evaluations/{eval_name}/
├── config/
│   ├── eval_config.json
│   ├── agents.json
│   ├── prompts/
│   │   └── {name}.toml
│   └── judges/
│       └── {name}.toml
├── data/
│   └── scenarios.json
└── runs/
    └── {run_id}/
        ├── .config/                    # Snapshot of configs used for this run
        │   ├── eval_config.json
        │   ├── agents.json
        │   ├── variants.json           # What each variant resolved to (configured values)
        │   ├── scenarios.json
        │   ├── prompts/
        │   └── snapshot_metadata.json
        ├── .workflow_status            # Step completion log (JSONL, append-only)
        ├── results_raw.jsonl           # OutputRecord per scenario × variant
        ├── results_judged.jsonl        # One entry per raw record, with judges[] (rewritten on every judge pass)
        ├── results_deterministic.json  # Population metrics (classifier / regression) per variant
        ├── judge_specs.json            # The judges that produced the scores
        ├── run_stats.json              # Per-variant error counts, score CIs and within-run comparisons
        ├── gates.json                  # Gate results (only when gates were evaluated)
        ├── compare_{baseline}.json     # Comparison against a baseline run (regression gates, `oneshot compare`)
        ├── compare_{baseline}.md       # The same comparison as markdown
        ├── manifest.json               # Run summary, milestone flags
        ├── telemetry.jsonl             # TelemetrySpan records
        ├── run_metadata.json           # Run summary
        └── report.html                 # Generated HTML report
```

---

## results_raw.jsonl

One JSON record per line. Each record is an `OutputRecord` — the raw processor output before judging.

| Field | Type | Description |
|-------|------|-------------|
| `test_subject` | `string` | Test subject identifier: the prompt name (or the base agent's `prompt` label; an inline `prompt` override's value, e.g. `assistant:v2`) for local subjects, `system_id` for external ones |
| `variant_id` | `string` | The configured variant id: a string entry of `eval_config.variants`, or an inline variant's `id` (unique per run). Runs written before trials existed hold the model version string here instead. |
| `model_version` | `string \| null` | Model version the variant resolved to (local subjects); always `null` for external subjects, whose variants are labels (older external runs carry the model of the `_models`/agent entry the variant had to name); absent in older runs |
| `trial` | `integer` | Zero-based trial index (`execution.trials`); absent (= 0) in older runs |
| `scenario_id` | `string` | Scenario identifier from scenarios.json |
| `processor_output` | `string` | Raw string output from the model; for external subjects, `result.output` of the response envelope (the whole `result` as JSON when it has no `output` field) |
| `timing_ms` | `integer` | Execution wall-clock time in milliseconds |
| `tokens_prompt` | `integer` | Prompt tokens consumed |
| `tokens_completion` | `integer` | Completion tokens generated |
| `error` | `string \| null` | Error message if execution failed; `null` on success |
| `metadata` | `object` | Additional metadata (e.g., `turn_number` for conversational runs) |
| `timestamp` | `string` | ISO 8601 timestamp of execution |

**`metadata` keys for externally-executed records** (`test_subject_type: "external"`):

| Key | Type | Description |
|-----|------|-------------|
| `trace_id` | `string` | The Gavel run ID forwarded as an HTTP header to the external system. Resolvable to a span in `telemetry.jsonl` for the same `run_id` (FR-4.3, ADR-2). **Absent on in-process (`local`) records.** |
| `external_outcome` | `string` | Transport-observed outcome: `"process_failure"` or `"process_success_with_issue"`. Present only when `error` is non-null. |
| `external_tier` | `string` | Pre-computed `IssueTier` (`"ERROR"` or `"WARNING"`) derived by `classify_external_outcome` from `external_outcome` and the `abort_on_*` flags. Used by the pipeline's `should_halt` path without re-deriving the tier. |
| `result_fields` | `object` | Fields of the envelope's `result` other than `output` (e.g. `{"engine": "v2"}`). Present only when `result` has an `output` field and other fields. |

**Record key:** `(scenario_id, variant_id, trial)`

---

## results_judged.jsonl

One JSON record per line: one entry per record of `results_raw.jsonl`, joined on
`(scenario_id, variant_id, trial)`. Each entry is the raw record (without `metadata`) plus
`judges[]`.

| Field | Type | Description |
|-------|------|-------------|
| *(raw record fields)* | | `test_subject`, `variant_id`, `model_version`, `trial`, `scenario_id`, `processor_output`, `timing_ms`, `tokens_prompt`, `tokens_completion`, `error`, `timestamp` |
| `judges` | `object[]` | One element per per-record judge that scored the record (LLM, scorer, plugin and external judges) |

Each `judges[]` element:

| Field | Type | Description |
|-------|------|-------------|
| `judge_id` | `string` | Judge name from eval_config.json; for an external judge, `system_id` or `name` |
| `score` | `float` | Score on the 0.0-1.0 scale |
| `reasoning` | `string \| null` | Judge's explanation |
| `evidence` | `string \| null` | Supporting evidence (LLM judges) |
| `error` | `string \| null` | Set when an external judge reported an error; such a score is excluded from statistics |

**Rewrite semantics:** this file is derived data. Every judge pass (`oneshot run` and `oneshot judge`) rewrites it whole, atomically (temp file + rename). Re-judging therefore never duplicates entries, and old and new judges never mix. Runs judged before this change may contain duplicate entries; readers keep the last one per `(scenario_id, variant_id, trial)` and log a warning.

**Score normalization:** DeepEval's native 0.0-1.0 score is used directly, clamped to [0.0, 1.0]. External/custom judge scores are likewise clamped to [0.0, 1.0].

---

## results_deterministic.json

Population-level results of deterministic judges (`classifier`, `regression`), computed **per variant**.

```json
{"schema_version": 1, "results": [ { ...DeterministicRunResult... } ]}
```

| Field | Type | Description |
|-------|------|-------------|
| `metric_name` | `string` | Judge name (judge id) |
| `judge_type` | `string` | `classifier` or `regression` |
| `report_metric` | `string` | Metric computed (e.g. `accuracy`, `f1`, `mean_absolute_error`) |
| `variant_id` | `string \| null` | Variant the metric was computed for |
| `population_score` | `float \| null` | The metric over all non-skipped samples; `null` when every sample was skipped |
| `higher_is_better` | `boolean` | Score direction of `report_metric` |
| `details` | `object \| null` | `ClassifierDetails` for classifier results (below); `null` for regression or when every sample was skipped |
| `samples` | `object[]` | Per-sample results (below) |

Sample fields: `scenario_id`, `trial`, `prediction`, `actual` (classifier: **normalized** labels, `strip().lower()`; regression: `str(float)`), `match` (classifier), `raw_score` (regression signed error), `probability` (classifier with `probability_field`: scalar, or `{label: probability}` with normalized keys), `skip_reason` (non-null for skipped samples; skipped samples are excluded from the metric).

`details` shape (labels are the normalized labels; matrix rows are actual, columns predicted, both in `labels` order; the matrix total equals the number of non-skipped samples):

```json
{"labels": ["no", "yes"],
 "per_class": {"no": {"precision": 0.5, "recall": 1.0, "f1": 0.67, "support": 1.0}, "yes": {...}},
 "confusion_matrix": [[1, 1], [0, 1]],
 "average": "weighted"}
```

The file is rewritten on every judge pass, and always present after one (with `"results": []` when no deterministic judge is configured).

---

## judge_specs.json

Describes the judges that produced the scores of a run, written on every judge pass from the configuration the run actually scored with (after `config_ref` / `markdown_path` resolution).

```json
{"schema_version": 1, "judges": [ { ...JudgeSpec... } ]}
```

| Field | Type | Description |
|-------|------|-------------|
| `judge_id` | `string` | The id used on records |
| `type` | `string` | Judge type |
| `kind` | `string` | `llm`, `scorer`, `plugin`, `deterministic` or `external` (read from the judge class' `kind` attribute; `external` whenever `protocol` is set) |
| `threshold` | `float \| null` | Effective pass/fail threshold: `config.threshold`, else `threshold`, else the class `default_threshold`; `null` means pass rate is undefined |
| `higher_is_better` | `boolean` | Score direction (`true` for every per-record judge) |
| `report_metric` | `string \| null` | Deterministic judges only |
| `metric_params` | `object` | Deterministic judges only: parameters the metric needs (e.g. `beta`) |
| `config_hash` | `string` | sha256 of the judge's resolved, un-templated configuration |

`config_hash` covers `type`, effective threshold, `criteria`, `evaluation_steps`, the resolved `model` and `config`, plus the content hash of any file the config names inside the eval directory (`callable` targets and keys ending in `_path`). It excludes `_gavel_*` keys, `api_key` and `base_url`, so rotating a key or moving the repository does not change it, while editing a `config_ref` TOML, Markdown file, schema or plugin does. Scenario edits do not change it.

Readers fall back to the run's `.config/eval_config.json` snapshot, then to the current eval config, when the file is absent (runs from before this change), logging a warning.

---

## run_stats.json

Statistics of a run, written by the report step on every judge pass (`oneshot run` and `oneshot judge`) after the results are persisted and before the report is rendered. If computing it fails, the error is logged, the file is omitted (a stale one is removed), and the report shows bare means. `oneshot report` and `oneshot analyze` read it when it is current and recompute in memory otherwise.

The file holds no timestamps or durations, so recomputing a run is byte-identical. Cells are in config order (variants, then judges). It is reused only while its `stats_config` equals the eval config's `stats` and no scoring input is newer.

| Field | Type | Description |
|-------|------|-------------|
| `schema_version` | `1` | |
| `run_id` | `string` | |
| `trials` | `integer` | Trials per (scenario, variant) |
| `stats_config` | `StatsConfig` | The settings used; a mismatch with the current config means stale |
| `variants[]` | `VariantStats` | `variant_id`, `model_version`, `n_records`, `n_errors`, `error_rate` — SUT errors over the raw records |
| `judges[]` | `JudgeStats` | One per (variant, judge), see below |
| `comparisons[]` | `PairedComparison` | Within-run: every non-reference variant against `stats.reference_variant`, per judge |
| `warnings[]` | `string` | e.g. `a / j: no scored records`, scenarios excluded because one side errored |

`JudgeStats`: `variant_id`, `judge_id`, `kind`, `higher_is_better`, `n_scenarios`, `n_records` (scored trials), `n_errors` (errored records; skipped samples for population metrics), `mean` (mean of per-scenario means; for a population metric, the metric on all samples, equal to `population_score`), `std` (across scenarios), `ci_low`/`ci_high`, `threshold`, `pass_rate` with `pass_ci_low`/`pass_ci_high` (share of trials with `score >= threshold`; `null` without a threshold), `flake_rate` (share of multi-trial scenarios whose trials disagree on pass/fail), `within_scenario_std` (pooled, `ddof=1`), `se` (bootstrap standard error of the mean), `mde` (`2.8 x se`), `population` (`true` for classifier/regression metrics). Errored records never enter a mean; a cell with none has `n_scenarios: 0` and null statistics. Intervals are `null` below 2 scenarios.

`PairedComparison`: `judge_id`, `kind`, `higher_is_better`, `baseline_variant`, `candidate_variant`, `baseline_run`/`candidate_run` (cross-run compare only), `n_paired`, `baseline_mean`, `candidate_mean` (both over the paired scenarios), `delta` (`candidate - baseline`), `delta_ci_low`/`delta_ci_high`, `p_value` (two-sided permutation, unadjusted), `p_adjusted` (Holm across the judges of one variant pair), `se`, `mde` (of the delta), `n_excluded_errors` (scenarios scored on one side only), `verdict` (`improved` | `regressed` | `no_significant_change` | `insufficient_data`), `top_regressions[]` and `top_improvements[]` (up to 5 `{scenario_id, baseline, candidate, delta}`, direction-aware). The verdict applies `higher_is_better`: a lower MAE is `improved`. Fewer than 2 paired scenarios is `insufficient_data`.

---

## compare_{baseline}.json / compare_{baseline}.md

Written into the **candidate** run directory by `gavel oneshot compare` and by the run's `GateStep` when a `max_regression` rule needs a baseline. `{baseline}` is the baseline's run id (its manifest `run_id`, else its directory name), so comparing against several baselines leaves several files. The markdown file holds the same comparison as a GitHub-flavoured table, warnings, a collapsed `Top regressions` block per cell and, when gates were evaluated by `compare`, a Gates table.

| Field | Type | Description |
|-------|------|-------------|
| `schema_version` | `1` | |
| `eval_name`, `candidate_run`, `baseline_run` | `string` | |
| `baseline_spec` | `string` | What was asked for: `milestone`, `previous`, a run id or a path |
| `shared_scenarios`, `only_in_baseline`, `only_in_candidate` | `integer` | Scenario overlap; only shared scenarios are compared |
| `trials_baseline`, `trials_candidate` | `integer` | Trials per scenario on each side |
| `ci_level` | `number` | Confidence level of the delta intervals |
| `warnings[]` | `string` | Scenario sets differ, judge config changed (`config_hash` mismatch), trial counts differ, different `gavel_version`, scenarios errored in one run only, legacy variant mapping |
| `comparisons[]` | `PairedComparison` | One per (variant, judge) present on both sides; same shape as in `run_stats.json`, with `baseline_run`/`candidate_run` set. `p_adjusted` is Holm-adjusted across the judges of one variant |
| `unmatched_variants`, `unmatched_judges` | `{baseline: [], candidate: []}` | Names present on one side only |
| `variant_mapping` | `object` | Legacy baseline variant id -> candidate variant key, when a pre-variant-key baseline (variant ids were model versions) was matched by `model_version`. Ambiguous matches are left unmatched with a "re-run the baseline" warning |
| `gates` | `GateReport` or `null` | Set when `compare` evaluated gates (configured plus `--fail-under`); `compare` never writes `gates.json` |

Population metrics (classifier / regression) are compared with a paired cluster bootstrap and a scenario-swap permutation test on the shared scenarios.

---

## gates.json

Written by `oneshot run` after the report, only when gates are configured (`gates` in `eval_config.json`) or `--fail-under` was given, and not with `--no-gates`. It records what the run decided against its configured baseline. It is written even when every gate fails; a failing gate is a quality outcome, so the run still has its report and statistics, and `oneshot run` exits with code 3.

| Field | Type | Description |
|-------|------|-------------|
| `schema_version` | `1` | |
| `run_id` | `string` | |
| `baseline_run` | `string` or `null` | The resolved baseline; `null` when none was found |
| `results[]` | `GateResult` | One per rule per variant (a `*` rule expands to one row per judge per variant), plus one `max_error_rate` row per variant |

`GateResult`: `judge_id` (`null` for `max_error_rate`), `variant_id`, `rule` (`min_mean 0.80`, `max_regression 0.02`, ...), `status` (`pass` | `fail` | `skip`), `observed` (display string, e.g. `0.76 [0.72, 0.80]` or `Δ -0.05 [-0.08, -0.02], p 0.003 (unadjusted)`), `reason` (why a rule failed closed or was skipped, e.g. `no statistics available: see run.log`, `no baseline`), `note` (e.g. `underpowered: at 40 scenarios this run could only detect changes larger than ~0.03; a smaller regression would pass.`).

A report passes when no row has status `fail`; skipped rows (regression rules with no baseline and `on_missing_baseline: "skip"`) do not fail it. Rules fail closed: missing statistics, a missing confidence interval or a comparison that could not be computed produce `fail`. `max_regression` reads the unadjusted `p_value` of the paired comparison.

---

## manifest.json

Written by the report step on every judge pass.

| Field | Type | Description |
|-------|------|-------------|
| `timestamp`, `run_id`, `eval_name`, `config_hash` | | Identity of the run. `config_hash` is a sha256 over the snapshot's `agents.json`, `eval_config.json`, `scenarios.json` and, when present, `variants.json`: changing a variant override changes it, and runs that have `variants.json` hash differently from older runs of the same config (`compare` relies on each judge's `config_hash`, not this one) |
| `scenario_count` | `integer` | Number of **distinct** scenario ids |
| `scenario_filter` | `string` | The `oneshot run --scenarios` selection (e.g. `"7-8"`); absent when every scenario ran. Kept when the run is re-judged |
| `variant_count` | `integer` | Number of variants |
| `trials` | `integer` | Trials per (scenario, variant) |
| `gavel_version` | `string` | Installed `gavel-ai` version (`importlib.metadata`) |
| `judge_count`, `processor_type`, `status`, `completed_count`, `failed_count`, `duration_seconds` | | Run summary |
| `is_milestone`, `milestone_comment`, `milestone_timestamp` | | Set by `gavel oneshot milestone`; carried over when the manifest is rewritten |

---

## run_metadata.json

Single JSON object. Run-level summary produced after all steps complete.

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | `string` | Run start time (ISO 8601) |
| `config_hash` | `string` | SHA-256 hash of all config files for reproducibility verification |
| `scenario_count` | `integer` | Number of scenarios executed |
| `variant_count` | `integer` | Number of model variants tested |
| `judge_versions` | `object[]` | List of judge version descriptors: `[{"name": ..., "version": ...}]` |
| `status` | `"completed" \| "failed" \| "partial"` | Run completion status |
| `duration` | `float` | Total run time in seconds |
| `metadata` | `object` | Custom key-value metadata pairs |
| `is_milestone` | `boolean` | Whether this run is marked as a milestone |
| `milestone_comment` | `string \| null` | Comment explaining the milestone designation |
| `milestone_timestamp` | `string \| null` | ISO 8601 timestamp when milestone was set |

---

## telemetry.jsonl

One JSON record per line. Each record is a `TelemetrySpan` — an OpenTelemetry-compatible tracing span.

| Field | Type | Description |
|-------|------|-------------|
| `span_id` | `string` | Unique span identifier |
| `trace_id` | `string` | Trace identifier (shared across all spans in one run) |
| `parent_span_id` | `string \| null` | Parent span ID for nested operations |
| `name` | `string` | Operation name (e.g. `"judge.evaluate"`, `"processor.run"`) |
| `start_time` | `string` | ISO 8601 start timestamp |
| `end_time` | `string` | ISO 8601 end timestamp |
| `duration_ms` | `float` | Span duration in milliseconds |
| `status` | `string` | Span status: `"OK"` or `"ERROR"` |
| `attributes` | `object` | Key-value span attributes (e.g. `run_id`, `judge.id`, `scenario.id`) |
| `events` | `object[]` | Span events (exceptions, log messages) |

**Common attributes:**

| Attribute | Description |
|-----------|-------------|
| `run_id` | Current run identifier |
| `judge.id` | Judge name |
| `judge.name` | DeepEval metric type |
| `judge.score` | Normalized score (0.0–1.0) |
| `scenario.id` | Scenario identifier |

---

## .config/ Snapshot Directory

Created by `snapshot_run_config()` at the start of each run. Captures the exact configs used for reproducibility.

```
.config/
├── eval_config.json          # Copy of config/eval_config.json at run time
├── agents.json               # Copy of config/agents.json at run time
├── variants.json             # Resolved variants (see below)
├── scenarios.json            # The scenarios this run used (after --scenarios)
├── prompts/                  # Copy of all prompt files used
│   └── {name}.toml
└── snapshot_metadata.json    # Snapshot metadata
```

`eval_config.json` is the parsed config: inline variants stay objects, written with `set`.

### variants.json

What each variant resolved to, in config order, built by the same resolver that validated and
executed the run (`core/variants.py`). Values are recorded **as configured**: a
`"{{API_TOKEN}}"` header stays a placeholder, and a local model's `provider_auth` is not part of
the resolved view, so it never appears. Not written when the variants do not resolve (the run
then fails validation). Runs from before inline variants have no `variants.json`; readers
identify their variants from `eval_config.json`.

| Field | Type | Description |
|-------|------|-------------|
| `schema_version` | `integer` | `1` |
| `variants[].id` | `string` | Variant id (records' `variant_id`) |
| `variants[].kind` | `"string" \| "inline"` | How the variant was configured |
| `variants[].base` | `object \| null` | Local: `{"model": key}` or `{"agent": key}`; external: `null` |
| `variants[].set` | `object` | The inline `set` map as configured (`{}` for string variants) |
| `variants[].resolved` | `object` | Local: `model` (the `_models` key), `model_version`, `model_parameters` (merged), `prompt` (`name:version` or `name:latest`). External: `config` (the resolved `test_subjects[0].config`) |

```json
{
  "schema_version": 1,
  "variants": [
    {"id": "claude-hot", "kind": "inline", "base": {"agent": "claude-standard"},
     "set": {"model_parameters.temperature": 0.9},
     "resolved": {"model": "claude-standard-model", "model_version": "claude-haiku-4-5-20251001",
                  "model_parameters": {"temperature": 0.9, "max_tokens": 4096},
                  "prompt": "assistant:latest"}},
    {"id": "sut-v2", "kind": "inline", "base": null,
     "set": {"config.env.ENGINE": "whisper"},
     "resolved": {"config": {"command": ["python", "sut.py"], "env": {"ENGINE": "whisper"}}}}
  ]
}
```

(The two entries come from different evals — local and external — and are shown together for
brevity; one run's variants are all local or all external.)

### snapshot_metadata.json

| Field | Type | Description |
|-------|------|-------------|
| `snapshot_time` | `string` | ISO 8601 timestamp when snapshot was created |
| `eval_name` | `string` | Evaluation name |
| `run_id` | `string` | Run identifier this snapshot belongs to |
| `files_copied` | `string[]` | List of file paths included in the snapshot |

---

## .workflow_status

Append-only JSONL file recording step completions. Each line is a JSON object:

| Field | Type | Description |
|-------|------|-------------|
| `step` | `string` | Step phase name: `"prepare"`, `"validation"`, `"scenario_processing"`, `"judging"`, `"reporting"` |
| `completed_at` | `string` | ISO 8601 timestamp of completion |

Steps are written in execution order. A run is complete when all five phases appear.

For autotune runs, `step` additionally includes `"autotune_iteration"` and `"tuning"`
(`StepPhase.AUTOTUNE_ITERATION` / `StepPhase.TUNING`).

---

## Autotune Run Artifacts

Produced by `AutotuneWorkflow` (`workflow_type = "autotune"`) in addition to the standard
run artifacts above. Each run executes an iterative execute → judge → rewrite loop; every
iteration gets its own subdirectory plus a top-level prompt-version ledger and run summary.

```
runs/{run_id}/
├── prompts.toml                # Run-local prompt version ledger (v1, v2, v3, ...)
├── run_summary.json            # AutotuneRunSummary — overall run result
├── report.html                 # AutotuneReporter output (Score Progression, Per-Judge
│                               #   Detail, Best Prompt Version, Run Summary sections)
└── iterations/
    └── iteration_{N}/
        ├── output_raw.jsonl    # OutputRecord per scenario for this iteration
        ├── output_judged.jsonl # JudgedRecord per scenario × judge for this iteration
        └── metadata.json       # IterationMetadata — this iteration's scored result
```

### prompts.toml

Run-local prompt version ledger — **not** the eval's permanent `config/prompts/{name}.toml`.
`v1` is seeded from the eval's current prompt by the `PrepareStep` at run start; each
subsequent version is appended by `TuneStep` after a judged iteration. The eval's permanent
prompt file is never modified during a run (keeps the eval directory immutable/race-free
across concurrent runs).

```toml
[metadata]
name = "my_prompt"
run_id = "run-20260607-173100"

[v1]
prompt = "Original seed prompt text with {{variable}}..."

[v2]
prompt = "LLM-rewritten prompt text with {{variable}}..."
iteration = 1
avg_score = 0.742
```

| Field | Present on | Type | Description |
|-------|-----------|------|-------------|
| `prompt` | all versions | `string` | Full prompt text used for that iteration (`{{var}}` syntax) |
| `iteration` | `v2+` | `integer` | 1-based iteration number that produced this version |
| `avg_score` | `v2+` | `float` | Judged score (0.0–1.0, normalized) that triggered this rewrite |

To promote a winning version permanently, copy its `prompt` text into
`config/prompts/{name}.toml` as a new version — this is a manual Builder step (the HTML
report shows the exact source path and a ready-to-copy `pre` block).

### iterations/iteration_{N}/metadata.json

One `IterationMetadata` object per completed iteration.

| Field | Type | Description |
|-------|------|-------------|
| `iteration` | `integer` | 1-based iteration number |
| `prompt_version` | `string` | Prompt version used this iteration, e.g. `"v1"`, `"v2"` |
| `score` | `float` | Mean normalized score across all scenarios and LLM judges (0.0–1.0) |
| `improvement` | `float` | `current_score - previous_score` (`0.0` for iteration 1) |
| `judge_scores` | `object` | `{judge_name: mean_score}` per-judge breakdown (drives the report's Per-Judge Detail section) |
| `converged` | `boolean` | Whether this iteration triggered convergence |
| `convergence_reason` | `string \| null` | One of `"max_rounds_reached"`, `"target_score_achieved"`, `"minimal_improvement"`, `"performance_degraded"`, or `null` |

**Score normalization:** All judges (DeepEval-backed and deterministic `classifier`/`regression`)
natively produce scores on the 0.0–1.0 scale, so `score`/`judge_scores` are a plain average
with no rescaling.

### run_summary.json

Single `AutotuneRunSummary` JSON object — the overall result of the autotune run, consumed
by `AutotuneReporter` to render `report.html`.

| Field | Type | Description |
|-------|------|-------------|
| `eval_name` | `string` | Evaluation name |
| `run_id` | `string` | Run identifier |
| `total_iterations` | `integer` | Number of iterations executed |
| `best_iteration` | `integer` | 1-based number of the highest-scoring iteration |
| `best_score` | `float` | Score of the best iteration (0.0–1.0, normalized) |
| `final_score` | `float` | Score of the last completed iteration (0.0–1.0, normalized) |
| `converged` | `boolean` | Whether the run converged before exhausting `max_rounds` |
| `convergence_reason` | `string \| null` | Same enum as `IterationMetadata.convergence_reason` |
| `iterations` | `IterationMetadata[]` | Full per-iteration history, in order |
