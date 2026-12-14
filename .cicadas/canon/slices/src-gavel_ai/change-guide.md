## Change Guide

### Adding a New Workflow (Processor)

1. Create a new subclass of `InputProcessor` in `src/gavel_ai/processors/` (see `prompt_processor.py`, `external_http_processor.py`).
2. Implement `process()`; stamp `trial`/`model_version` on emitted `OutputRecord`s if the workflow supports them.
3. Wire it into the relevant step/workflow in `src/gavel_ai/core/steps/` and `core/workflows/`.
4. Add the command to the Typer app under `src/gavel_ai/cli/commands/`.
5. Add tests under `tests/integration/` (patch only `ProviderFactory`; use `eval_builder`/`fake_llm` from `tests/conftest.py`).

### Adding a New Judge

1. Implement the `Judge` base class in `src/gavel_ai/judges/base.py`.
2. If leveraging DeepEval, wrap their judge in a Gavel-compatible class in `src/gavel_ai/judges/deepeval_judge.py`.
3. Register the judge with a unique type name via `JudgeRegistry.register(type, cls)` (built-ins in `src/gavel_ai/judges/__init__.py::_BUILTIN_TYPES`; third-party types must be namespaced, e.g. `acme.pii_leak`, and ship via the `gavel_ai.judges` entry-point group).
4. Set class attributes `kind`, `needs_model`, `default_threshold` (read with `getattr` defaults). Model-free judges subclass `Scorer` (`judges/scorers/`) and implement a sync `score()`; add `preflight(scenarios)` if they need expected values.
5. Do not add a new lane in `JudgeRunnerStep`; anything that is not a `DeterministicMetric` and has no `protocol` runs through `JudgeExecutor`.

### Modifying Artifact Schema

1. Update the Pydantic models in `src/gavel_ai/models/runtime.py` / `models/config.py` (new fields need defaults so old runs load).
2. Update `RunContext` and `ReportRunnerStep` persistence; write derived files with `storage/utils.py::atomic_write_text`.
3. Teach `core/score_table.py` / `reporters/report_input.py` to read it; the report must be buildable from the run directory alone.
4. Update templates in `src/gavel_ai/reporters/templates/` and `docs/specs/schema-outputs.md`.

### Adding a New Overridable Variant Path

Variant overrides are a closed allow-list by design (see invariants 16-17). To let a new key vary per variant:

1. Confirm the key actually takes effect at execution for every variant (it must be read from the variant's resolved config or `LocalVariant`, not from `test_subjects[0]` or run-level config). If not, wire it first (e.g. how script `env`/`timeout` were wired into `build_script_inputs`/`script_timeout` and `ScriptInputProcessor`).
2. Add it to the view in `src/gavel_ai/core/variants.py`: external keys in `EXTERNAL_KEYS[protocol]` (`True` if map-valued, enabling `config.<key>.<subkey>`); local model parameters come from `SUPPORTED_MODEL_SETTINGS`; another local path needs an entry in `LOCAL_PATHS`, a `_LocalView` field, a branch in `_apply_local_override` and wiring into `LocalVariant`.
3. Add a value check (`_VALUE_CHECKS` for external, `_PARAMETER_CHECKS` for model parameters); default for external keys is "non-empty string". If the value may hold a secret, add the key to `SECRET_KEYS` so logs and messages mask it.
4. Make sure `effective_config()` / `_identity()` include it, so identical-variant rejection and `variants.json` reflect it.
5. Tests: table-driven acceptance and rejection rows in `tests/unit/test_variants.py`; an execution test proving the value reaches the processor; keep `tests/integration/test_string_variant_regression.py` green.
6. Docs: `docs/specs/schema-configs.md` (Inline variants), `docs/specs/schema-external-runner.md` for transport keys, the gavel skill `references/config-schema.md`, release notes.

Never widen scope to scenarios, judges, stats, gates or run settings: vary those across runs, not variants.

### Reading Variants

Use `EvalConfig.variant_ids()` for the live config and `core/variants.py::variant_ids_from_snapshot(run_dir)` for past runs. Do not iterate `eval_config.variants` as strings; entries may be `VariantSpec` objects. To execute or describe variants, call `resolve_variants()` rather than looking up `_models`/agents yourself.

### Observability

Every new significant service or asynchronous loop should be wrapped in a New Span:
```python
from gavel_ai.telemetry import get_tracer
tracer = get_tracer(__name__)

with tracer.start_as_current_span("my.new.operation") as span:
    # operation logic
    span.set_attribute("data.key", value)
```

### Adding a Statistic, Metric, Gate Rule or Compare Field

- **New classifier/regression metric**: add to `SKLEARN_METRIC_REGISTRY` and `METRIC_DIRECTION` in `judges/deterministic_metric.py` (and `REGRESSION_METRICS` if numeric); CIs and comparisons work automatically. Add it to `_DECOMPOSABLE` in `core/run_stats.py` only if it is exactly a mean of per-sample losses.
- **New stats helper**: pure numpy in `core/stats.py` (no pipeline imports), RNG via `cell_rng(seed, key)`; keep 100% coverage.
- **New gate condition**: add to `GateRule`/`GATE_CONDITIONS` (`models/config.py`), implement in `core/gates.py` (pure), validate in `ValidatorStep`; remember fail-closed semantics.
- **Anything in the statistics path invoked from a CLI command**: pass the application logger (`log=`), or `CliRunner` tests crash under pytest `log_cli`.
- **Changing judge config semantics**: it changes `config_hash` and triggers the compare "judge changed" warning by design.
