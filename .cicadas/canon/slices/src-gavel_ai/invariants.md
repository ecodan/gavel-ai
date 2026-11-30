## Core Invariants

All changes to this slice must honor these fundamental system rules:

1. **Immutable Raw Results**: Once `results_raw.jsonl` is written and the run has exited, its contents must never be modified. All subsequent evaluation (judging) happens in `results_judged.jsonl`, which is derived data: every judge pass rewrites it whole and atomically (never append).
2. **Standard Score Scale**: All judges must output a score on a 0.0-1.0 float scale. This is a fundamental assumption for the reporting and analysis layer.
3. **Trace-per-Run**: Every evaluation run must have exactly one unique `trace_id` provided by the `TelemetryManager`. all nested scopes (llm calls, judge calls) must use this ID as their parent.
4. **Provider Neutrality**: No business logic in the `processors/` or `judges/` should depend on provider-specific response formats. All responses must be normalized by the `ProviderFactory` layer.
5. **No Blind Retries**: Retries must only be applied to transient network or rate-limit errors (e.g., HTTP 429). Logic errors or configuration errors must fail immediately to avoid token waste.
6. **Record Identity**: A record is keyed by `(variant_id, scenario_id, trial)`; `variant_id` is the configured variant key (unique, validated), never the model version. Variants and judge ids must be unique.
7. **Scenario is the Statistical Unit**: Resample scenarios, not records or trials. Errored records are excluded from means (never imputed as zero) and surfaced via error rates.
8. **Direction Awareness**: Every score source declares `higher_is_better`; verdicts, gates and top-regression lists must consult it.
9. **Determinism**: All randomness derives from `stats.seed` via `SeedSequence([seed, crc32(cell_key)])`; `run_stats.json` has no timestamps and recomputes byte-identically.
10. **Fail Closed**: A gate whose inputs are missing (no stats, no CI, no comparison) fails; only a missing baseline follows `on_missing_baseline`. Gates read the unadjusted p-value.
11. **One Loader, One Metric Function**: Scores are read only through `load_score_table`; each classifier/regression metric is implemented only in `compute_population_metric`.
12. **Statistics Never Crash a Run**: Stats failures are logged, `run_stats.json` is removed, the run completes; gates then fail closed. Gate failures never raise from `GateStep`.
13. **Scorers Don't Raise on Bad Output**: Score 0.0 with reasoning; bad config raises at construction, bad scenario data in `preflight` before any model call.
14. **`prepare_judge_configs` Does Not Mutate** the cached eval config (works on deep copies).
