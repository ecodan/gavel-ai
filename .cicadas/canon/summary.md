# Canon Summary

> Agent-optimized snapshot. Updated at close of each initiative (last: variant-overrides). Details: tech-overview.md, schema.md, slices/.

## Purpose
Provider-agnostic, local-first LLM eval framework (Python 3.10+, Typer CLI). Modes: OneShot, Conversational, Autotune (execute->judge->rewrite loop), plus external (closed-box) SUTs via `protocol: http|script`. Scores carry CIs, paired compare, and CI gates.

## Architecture
- Step pipeline: Validator -> ScenarioProcessor -> JudgeRunner -> ReportRunner -> GateStep (only if gates/`--fail-under`). `Step.safe_execute()` handles errors/spans/`.workflow_status`; `ErrorPolicy` fail-fast (`RunPolicyError`).
- Statistics are a read-side layer: `core/score_table.py::load_score_table(run_dir)` is the only score loader; `stats.py` (pure numpy), `run_stats.py` -> `run_stats.json`, `compare.py`, `gates.py`, `baselines.py`. Report built from disk by `reporters/report_input.py::build_report_input`.
- Judges: DeepEval (LLM), `Scorer` subclasses (exact_match, contains, regex, text_similarity, json_valid, json_schema), `PythonJudge` (`type: python`, entry-point group `gavel_ai.judges`, in-process = trusted), `DeterministicMetric` (classifier/regression, per variant, single `compute_population_metric()`), external judges. `JudgeRegistry` + `judge_specs.json` (judges that produced the scores).
- Providers: pydantic-ai via `ProviderFactory`; `model_parameters` -> `ModelSettings`.
- Variants: `variants` entries are strings (`_models`/agent key; external = label) or inline `VariantSpec` `{id, agent|model, set}`. One resolver `core/variants.py::resolve_variants` (validator, processor, snapshot) applies `set` to a closed per-variant view: local `model`, `model_parameters.<SUPPORTED>`, `prompt`; external `config.<transport key>[.<subkey>]`. Scenarios/judges/stats/gates unreachable. External variants have no model (`model_version: null`); script subjects honour `config.env`/`config.timeout`.

## Modules (`src/gavel_ai/`)
cli (init, oneshot create/run/judge/compare/analyze/report/list/milestone, conv, autotune, judges list, skill), core (steps, workflows, variants resolver, scenario_filter for `run --scenarios`, stats, compare, gates), processors (prompt, external_http, script), judges, reporters, storage, providers, scaffolds (no core imports), telemetry, models.

## Conventions / invariants
- `results_raw.jsonl` append-once; `results_judged.jsonl` derived, atomically rewritten whole each judge pass. Record key `(variant_id, scenario_id, trial)`; `variant_id` = variant id (string or `VariantSpec.id`), `model_version` separate. Read ids via `EvalConfig.variant_ids()` / `variant_ids_from_snapshot()`, never `str(entry)`.
- Run snapshot `.config/` is self-contained: `variants.json` (resolved variants, configured secrets, no `provider_auth`) is in `config_hash`. External output = `result.output`; other `result` fields -> `metadata.result_fields`.
- Scores 0.0-1.0; every judge declares `higher_is_better`. Errored records excluded from means, never imputed.
- Stats: scenario-cluster percentile bootstrap, paired sign-flip permutation (exact n<=12), Holm across judges; seeded per cell (`SeedSequence([seed, crc32(key)])`); `run_stats.json` byte-reproducible.
- Gates use unadjusted p, fail closed, never fail the step; exit 0 ok / 1 error / 2 usage / 3 gate failed.
- Config models `extra="ignore"` except stats/gates/`VariantSpec` (`forbid`). Snake_case, `{{var}}` templates, OTel spans, `Annotated[Optional[str], typer.Option(...)] = None`, pass app logger into CLI-path stats code.
- Tests: `uv run pytest -m unit|integration`; real tmp dirs, patch only `ProviderFactory`.
