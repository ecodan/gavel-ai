# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**gavel-ai** is a Python project using the BMAD (Blended Methodology for Agentic Development) system. BMAD is an AI-assisted development framework that orchestrates multiple specialized agents to guide teams through product development phases: Analysis → Solutioning → Planning → Implementation.

The project uses Python 3.13+ with a minimal dependency footprint at the outset.

## Project Structure

- **pyproject.toml**: Python project metadata and dependencies (uses uv/pip for package management)
- **.python-version**: Specifies Python 3.13
- **_bmad/**: Contains the BMAD system configuration and workflows (do not edit directly)
  - `_bmad/bmm/config.yaml`: BMM module configuration with project metadata
  - `_bmad/core/config.yaml`: Core module configuration
  - `_bmad/_config/`: IDE and agent customizations for Claude Code
- **.claude/commands/**: Claude Code command definitions that expose BMAD workflows and agents
- **_bmad-output/**: Generated artifacts from BMAD workflows (planning, implementation docs)
- **docs/**: Project knowledge and documentation (referenced by BMAD for context)

## Development Commands

### Environment Setup
```bash
# Install dependencies
uv sync

# Install in dev mode
pip install -e .
```

### Python Development
```bash
# Format code
uv run black src/

# Lint
uv run ruff check src/

# Type checking
uv run mypy src/

# Run tests
uv run pytest

# Run a single test
uv run pytest path/to/test.py::test_function
```

### BMAD Workflows (via Claude Code)

This project integrates with Claude Code skills to execute BMAD workflows:

- `/create-prd`: Develop product requirements document
- `/create-architecture`: Design system architecture
- `/create-epics-and-stories`: Break down requirements into implementation stories
- `/dev-story`: Execute a user story with implementation, tests, and validation
- `/sprint-planning`: Organize stories into sprints
- `/sprint-status`: Track sprint progress
- `/dev-story`: Implement a story from epics-and-stories output
- `/code-review`: Adversarial code review that finds 3-10 specific issues
- `/testarch-framework`: Initialize production-ready test framework (Playwright/Cypress)
- `/testarch-atdd`: Generate acceptance tests before implementation (TDD)
- `/testarch-automate`: Expand test automation coverage
- `/testarch-test-review`: Review test quality
- `/testarch-ci`: Scaffold CI/CD pipeline
- `/quick-dev`: Execute tech-specs or direct instructions with optional planning
- `/party-mode`: Multi-agent discussion orchestration

Detailed documentation exists in `.claude/commands/` for each skill.

## Code Style and Standards

Follow the global Python preferences in `/Users/dan/.claude/CLAUDE.md`:

### Imports and Type Hints
- All imports at the top of the file unless there's a strong reason for in-method imports
- Always add type hints in method signatures and variable declarations

### Logging
Use the standard log format:
```python
LOG_FORMAT = "%(asctime)s [%(levelname)s] <%(filename)s:%(lineno)s> %(message)s"
```

Create a centralized `log_config.py` with a module-level logger name and a `create_logger()` function that all modules can import:
```python
# log_config.py
import logging

LOGGER_NAME = "gavel-ai"

def create_logger(name: str = LOGGER_NAME) -> logging.Logger:
    logger = logging.getLogger(name)
    # Configure handlers (stdout, optional rotating file)
    return logger
```

## BMAD Workflow Outputs

BMAD artifacts are generated in `_bmad-output/`:
- **planning-artifacts/**: PRDs, architectures, epics, stories, tech specs
- **implementation-artifacts/**: Generated code, test frameworks, CI/CD configs

These documents are reference material for development and should inform implementation decisions.

## Git Workflow

- Only commit when explicitly requested by the user
- No proactive commits of code changes or file edits
- This maintains user control over version control

## Testing Strategy

BMAD includes comprehensive test architecture workflows:
- Use ATDD (Acceptance Test-Driven Development) for new features
- Leverage test frameworks (Playwright for UI, pytest for unit/integration)
- Test quality reviews are part of the development process
- CI/CD pipelines are scaffolded before implementation

### Test Layout

- `tests/unit/` — fast, no external dependencies; marked `@pytest.mark.unit`
- `tests/integration/` — real filesystem + mocked LLM calls; marked `@pytest.mark.integration`
  - `test_oneshot_pipeline_e2e.py` — end-to-end `ScenarioProcessorStep` coverage (happy path, prompt version resolution, error cases)
  - `test_variant_overrides_acceptance.py` — CLI-level acceptance suite for inline variants (one test per technical-brief success criterion, rejections, redaction, gates, trials)
- `scripts/qa/variant_overrides_live.sh` — live QA runbook against real providers (keys from the environment; the local part skips without `ANTHROPIC_API_KEY`); costs well under a cent

Run with:
```bash
uv run pytest -m unit          # unit tests only
uv run pytest -m integration   # integration tests only
```

## Agent Customizations

Claude Code integrates with BMAD agents through `.claude/_config/agents/`:
- **bmm-dev**: Development-focused agent
- **bmm-architect**: Architecture and design decisions
- **bmm-pm**: Product and requirements
- **bmm-sm**: Scrum master for sprint coordination
- **bmm-tea**: Test and QA automation
- **bmm-tech-writer**: Documentation generation
- **bmm-ux-designer**: UX/UI design
- **bmm-analyst**: Requirements and analysis
- **quick-flow-solo-dev**: Streamlined solo development flow

Each agent is configured with specific prompts and model parameters in customization files.

## Key Architectural Patterns

This project follows BMAD's phase-driven development:

1. **Analysis Phase**: Understand requirements and domain
2. **Solutioning Phase**: Design architecture and data models
3. **Planning Phase**: Create epics, stories, and sprints
4. **Implementation Phase**: Develop stories with tests and reviews

Each phase produces artifacts that feed into subsequent phases, ensuring alignment between requirements, design, and implementation.

## Common Tasks

- **Adding a new feature**: Start with `/create-epics-and-stories` to decompose requirements, then use `/dev-story` to implement
- **Reviewing code**: Use `/code-review` for adversarial review that identifies specific issues
- **Setting up tests**: Use `/testarch-framework` for scaffolding, then `/testarch-atdd` for test-first development
- **Performance optimization**: Profile first, then implement targeted optimizations
- **Documentation**: Use `/tech-writer` agent for generating comprehensive docs

## References

- BMAD Documentation: `_bmad/bmm/docs/`
- Project Knowledge: `docs/`
- BMAD Configuration: `_bmad/bmm/config.yaml`, `_bmad/core/config.yaml`

## Runtime Conventions

- **Prompt templates**: Use `{{var}}` syntax in `.toml` prompt files. Placeholders are validated against scenario fields at run-start for `local` evals. The renderer is a lightweight regex substitution — literal `{` and `}` in prompt text (JSON examples, code snippets) are passed through unchanged.
- **Judge criteria templating**: `criteria` strings and `evaluation_steps` items support `{{key}}` substitution using scenario fields. A judge is constructed once, so placeholders are rendered **once per run from the first scenario**; they are not per-scenario. `ValidatorStep` raises an ERROR (via `find_varying_placeholders`) when a placeholder's value differs across scenarios, so a judge can no longer silently score every scenario against the first one's value.
- **Trials**: `execution.trials` (default 1) runs every (scenario, variant) pair N times; records carry `trial` (0-based). A scenario's score is the mean over its non-errored trials. `get_trials(eval_config)` is the reader.
- **Stats**: `EvalConfig.stats` (`StatsConfig`, `extra="forbid"`) drives `core/run_stats.py` (cluster bootstrap CIs, paired permutation comparisons, Holm per variant pair). `run_stats.json` is written by `ReportRunnerStep` (failure-tolerant) and reused only when its `stats_config` matches and no scoring input is newer. Pass the application logger (not `logging.getLogger(__name__)`) into `log=` arguments on CLI paths: module loggers break `CliRunner` tests under pytest `log_cli`.
- **ScoreTable**: `core/score_table.py::load_score_table(run_dir)` is the single loader of persisted scores (judged records, `results_deterministic.json`); stats, compare and gates consume it rather than re-parsing artifacts. `judge_specs.json` (`core/judge_specs.py`) records the judges that scored a run (kind, effective threshold, direction, `config_hash`); read it, not the live config.
- **Variant identity**: `OutputRecord.variant_id` is the configured variant id (a string entry, or an inline variant's `id`); the model version is `model_version` (`null` for external subjects). Duplicate variant ids and duplicate judge ids fail validation. `compare` maps pre-variant-key baselines (variant id = model version) by `model_version` with a warning, or lists them unmatched. Never `str()` a variant entry: use `EvalConfig.variant_ids()` for the live config and `core/variants.py::variant_ids_from_snapshot(run_dir)` for a past run.
- **Variants (string and inline)**: `core/variants.py::resolve_variants(eval_config, agents, prompt_exists)` is the single resolver used by `ValidatorStep`, `ScenarioProcessorStep` and the run snapshot; it returns `LocalVariant`/`ExternalVariant` or raises `VariantConfigError` listing every problem (`variants[i] "id": set "<path>": ...`). Inline `VariantSpec` (`id`, `agent`|`model`, `set`; `extra="forbid"`) overrides a closed per-subject view: local `model`, `model_parameters.<SUPPORTED_MODEL_SETTINGS>`, `prompt`; external `config.<key>[.<subkey>]` per transport (`EXTERNAL_KEYS`). String variants resolve exactly as before (`_models` first, then agents); external string variants are labels needing no `agents.json` entry. Prompts render once per distinct prompt ref; external inputs are built per variant (`build_http_inputs`/`build_script_inputs`). `.config/variants.json` records configured values (never resolved secrets, no `provider_auth`) and is part of `config_hash`. The conversational step rejects inline variants; autotune rejects `prompt` overrides.
- **Script subjects**: `config.env` is merged over the parent environment per subprocess (`ScriptSystemInput.env`); `config.timeout` (positive number of seconds) replaces `async.task_timeout_seconds` (`script_timeout()`). The subprocess cwd is always a per-request temp dir; `args`/`working_dir` are not supported.
- **`results_judged.jsonl`** is derived data, rewritten atomically on every judge pass (never appended); readers keep the last entry per `(scenario, variant, trial)`.
- **Scorers & plugins**: model-free `Scorer` judges (`exact_match`, `contains`, `regex`, `json_valid`, `json_schema`, `text_similarity`), `type: "python"` and the `gavel_ai.judges` entry-point group register through `JudgeRegistry` (`get_class`, `describe`, `kind_of`); an unregistered type is a validation error. `gavel judges list` shows them. Scorers needing expected values fail in `preflight` before any model call.
- **Compare**: `core/baselines.py::resolve_baseline(eval_dir, spec, candidate_id)` resolves a run id, a run-directory path, `milestone` or `previous` (ordered by run id, never manifest timestamp). `core/compare.py::compare_runs` writes `compare_<baseline>.json/.md` into the candidate run dir; `gavel oneshot compare` prints it (`--json` keeps stdout pure).
- **Gates / exit code 3**: `EvalConfig.gates` (`GatesConfig`/`GateRule`, `extra="forbid"`) is evaluated by `GateStep` (phase `GATING`, after reporting) into `gates.json` and `run_ctx.gate_report`; the step never fails on quality outcomes. `cli/exit_codes.py`: 0 ok, 1 error, 2 usage, 3 gate failed (`oneshot run` and `compare`). Gates read the **unadjusted** `p_value`, fail closed on missing stats, and `--no-gates` / `--fail-under JUDGE=VALUE` override. `ValidatorStep` checks gate judges/variants/thresholds before any model call. See `docs/guides/gating-in-ci.md`.
- **Error display**: Failed runs print a Rich panel to stderr with the human-readable cause and path to `run.log`. Never print stack traces to the terminal.
- **Error policy**: `EvalConfig.error_policy` (`ErrorPolicy` model, defaults `exit_on_error=True`, `exit_on_warning=False`) controls fail-fast behaviour. `core/issue_classifier.py::classify(exc)` and `classify_message(str)` map to `ERROR`/`WARNING`/`OK`. `Step.safe_execute()` raises `RunPolicyError` immediately when policy threshold is exceeded; it never re-wraps an already-raised `RunPolicyError`. Use `error_policy.should_halt(tier)` for the halt predicate — do not duplicate the expression inline.
- **Token fields**: `providers/factory.py::usage_tokens(result)` reads `input_tokens`/`output_tokens` from pydantic-ai `RunUsage`; `AgentRunResult.usage` is a **method** (`result.usage()`), never read it as an attribute. Test token handling with a real `Agent(FunctionModel(...))` returning `RequestUsage`, not a `MagicMock` response (a mock hides the method/attribute difference). `OutputRecord.timing_ms` maps to `metadata["total_latency_ms"]`.
- **Scenario selection**: `oneshot run --scenarios` is resolved by `core/scenario_filter.py` (1-based positions/ranges or scenario ids). `LocalFileSystemEvalContext(scenario_filter=...)` wraps `scenarios` in a read-only `SelectedScenarioSource`, so every step and the `.config/` snapshot see only the selection; `manifest.json` records `scenario_filter`. A bad filter exits 2 before the run directory is created.
- **Eval root resolution**: `cli/common.py::resolve_eval_root()` applies 4-tier lookup: `--eval-root` flag → `GAVEL_EVAL_ROOT` env var → `.gavel/config.json["eval_root"]` → `.gavel/evaluations`. Run `gavel init` to write the config file.
- **CLI option pattern**: Use `Annotated[Optional[str], typer.Option("--eval-root", envvar="GAVEL_EVAL_ROOT", ...)] = None` for options that must also work when the function is called directly in tests. The `= None` default prevents Typer's `OptionInfo` object from being passed instead of `None`.
- **Packaging (library use)**: `pyproject.toml` declares `[tool.setuptools.packages.find] where = ["src"]` and `[tool.setuptools.package-data] gavel_ai = ["reporters/templates/*"]` so external projects installing gavel-ai via `pip install` or `uv add` get all modules and Jinja2 templates.
- **Closed-box (external SUT) evals**: `test_subject_type: "external"` is a config-driven target inside `oneshot` (`create/run/judge/analyze/report`), not a separate command group. `gavel oneshot create --type external` scaffolds both transport variants: `scripts/sut_script_scaffold.py` (active, `test_subjects[0]`, `system_id: "sut-script"`) and `scripts/sut_http_scaffold.py` (inert placeholder, `system_id: "sut-http"`, `judges: []`), with the label variant `["baseline"]` and an `agents.json` holding only the judges' `_models`. `ScenarioProcessorStep` reads only `test_subjects[0]` for SUT execution, but `JudgeRunnerStep` pools `judges` across every `test_subjects` entry — keep `judges: []` on any inactive subject or it silently double-judges. External payloads (`scenario_input`, `rendered_prompt`, `custom_config`) must satisfy `ExternalTaskRequest`; `rendered_prompt` falls back to `str(scenario.input)` since external subjects have no prompt template. Responses: `ExternalResponseEnvelope.output_text()` / `result_fields()` are the single rule both transports use — `result.output` becomes `processor_output`, other `result` keys go to `metadata.result_fields`; requests carry `metadata.variant_id`.
- **`gavel oneshot analyze`**: computes performance metrics (success/warning/error counts, error rate, latency avg/p50/p95, throughput, token totals) from `results_raw.jsonl` via `core/run_metrics.py::compute_run_metrics()` — a pure function reading `OutputRecord` fields directly. Transport-agnostic — works for prompt-based and external runs alike. Soft outcomes (`metadata["external_outcome"] == "process_success_with_issue"`) are counted as Warnings and excluded from `error_rate`; every other non-`None` `error` (including `error=""` and `process_failure`) is an Error. Classification deliberately ignores `external_tier`, which reflects the abort-on-* halt flags, not severity. A single record yields a throughput value; naive timestamps are treated as UTC. Throughput is derived from each record's reconstructed execution window (`timestamp - timing_ms`), not the raw spread of completion timestamps — concurrent scenarios spool to `results_raw.jsonl` within milliseconds of each other regardless of actual duration.

## Schema Reference

- [Config Schemas](docs/specs/schema-configs.md) — `eval_config.json`, `agents.json`, `scenarios.json`, judge config fields
- [Output Schemas](docs/specs/schema-outputs.md) — `results_raw.jsonl`, `results_judged.jsonl`, `run_metadata.json`, telemetry, `.config/` snapshot
- [External Runner Schemas](docs/specs/schema-external-runner.md) — `ExternalTaskRequest`/`ExternalResponseEnvelope` payloads for the http/script transports, plus `oneshot create --type external` scaffolding and `oneshot analyze`
