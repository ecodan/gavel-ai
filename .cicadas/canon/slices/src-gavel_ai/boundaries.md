## Input Boundaries

- **Config Files**: `config/agents.json`, `config/eval_config.json` (now with `execution.trials`, `stats`, `gates`, and inline `variants` objects), `config/async_config.json`, judge TOML/Markdown files, and plugin files referenced by `type: python` `config.callable` (confined to the eval dir).
- **Data Files**: `data/scenarios.json` or `data/scenarios.csv`.
- **System Environment**: API keys (e.g., `ANTHROPIC_API_KEY`) loaded via `.env` or system environment variables.
- **LLM Providers**: Responses from Claude, GPT, Gemini, and Ollama via the Pydantic-AI wrapper.
- **Plugins**: Third-party judge types via the `gavel_ai.judges` entry-point group (namespaced names only). Plugin code runs in-process, unsandboxed.
- **External subjects**: script subjects receive `config.env` merged over the parent environment and run under `config.timeout`; both may vary per variant. Requests carry `metadata.variant_id`; responses' `result.output` becomes `processor_output`.
- **CLI selection**: `oneshot run --scenarios` limits the scenarios read (and snapshotted) for a run.
- **Baselines**: Other runs in the same eval's `runs/` directory (`milestone`, `previous`, run id or path).

## Output Boundaries

- **Run Artifacts**:
  - `results_raw.jsonl`: Immutable log of processor outputs.
  - `results_judged.jsonl`: Derived: raw record + `judges[]`; rewritten whole (atomic) on every judge pass.
  - `results_deterministic.json`, `judge_specs.json`, `run_stats.json`: persisted deterministic results, judges behind the scores, statistics.
  - `compare_<baseline>.json/.md`, `gates.json`: comparison and gate outcomes (compare/gates only when requested).
  - `manifest.json`: run summary incl. `trials`, `gavel_version`, milestone fields, `scenario_filter` (with `--scenarios`).
  - `.config/` snapshot: incl. `variants.json` (resolved variants, covered by `config_hash`).
  - `telemetry.jsonl`: Flat log of OpenTelemetry spans.
  - `gavel.log`: Detailed execution and debug logging.
- **Reporting**:
  - `report.html`: Jinja2-rendered HTML dashboard.
- **Metric Surface**:
  - `run_metadata.json`: High-level summary of timing, token usage, and error rates.

## Public Interface

- **CLI Shell**: The `gavel` command hierarchy (built on Typer/Click). Exit codes: 0 ok, 1 error, 2 usage, 3 gate failed (`cli/exit_codes.py`).
- **Plugin contract**: `score(scenario, output, config) -> float | JudgeResult | dict` (sync or async) or a `Judge` subclass.
- **Core Models**: Pydantic models in `gavel_ai.models` (`config`, `runtime`) and `gavel_ai.core` used by plugins and extensions.
