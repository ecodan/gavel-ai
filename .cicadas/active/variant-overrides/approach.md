---
summary: "Three sequential partitions on initiative/variant-overrides, merged into the initiative branch directly (one initiative PR to master, no feature PRs). P1 feat/variant-resolver: VariantSpec, core/variants.py resolver and path validation, validator integration, id-based readers, variants.json snapshot and config_hash. P2 feat/variant-execution: ScenarioProcessorStep runs resolved variants (per-variant prompt and external inputs), script env/timeout, external variants without a model, conversational/autotune guards. P3 feat/variant-scaffolds-docs: external scaffold labels, docs and skill references, end-to-end tests and a manual live check. Each partition ends with the full suite green; string-variant behaviour is pinned by a regression test written in P1 and re-run after P2."
phase: "approach"
when_to_load:
  - "When starting a variant-overrides partition or reviewing scope, sequencing and dependencies."
depends_on:
  - "technical-brief.md"
  - "tech-design.md"
modules:
  - "src/gavel_ai/core/variants.py"
  - "src/gavel_ai/models/config.py"
  - "src/gavel_ai/core/steps/"
  - "src/gavel_ai/processors/script_processor.py"
  - "src/gavel_ai/cli/scaffolding.py"
  - "docs/specs/"
index:
  strategy: "## Strategy"
  partitions: "## Partitions (Feature Branches)"
  sequencing: "## Sequencing"
  migrations_compat: "## Migrations & Compat"
  risks: "## Risks & Mitigations"
  alternatives: "## Alternatives Considered"
next_section: "Complete; awaiting Builder review"
---

# Approach: Variant Overrides

## Strategy

Bottom-up and sequential. The resolver comes first because both the validator and the
processor depend on it, and it can be fully tested without running anything. Execution changes
come second, on top of a resolver that is already validated. Scaffolds, docs and end-to-end
coverage come last, when the behaviour is real.

Before any execution code changes, P1 adds a regression test that captures the exact external
request payloads and `results_raw.jsonl` fields of a string-variant run. P2 must keep it green
unchanged. That test is the guard for "strings are unchanged".

Partitions are feature branches off `initiative/variant-overrides`, merged into it directly.
One PR goes from the initiative branch to `master` (lifecycle: initiative PR only). Partitions
may run in git worktrees: with uv, each worktree gets its own `.venv` (run `uv sync` once in
the worktree; it imports the worktree's `src/`), so the main checkout's editable install is no
obstacle. Always `uv run` from the worktree root and ignore the warning about `VIRTUAL_ENV`
pointing at the main checkout. (P1 was built in a worktree this way.)

## Partitions (Feature Branches)

### Partition 1: Resolver, validation and readers → `feat/variant-resolver`
**Modules**: `src/gavel_ai/models/config.py`, `src/gavel_ai/core/variants.py`,
`src/gavel_ai/core/steps/validator.py`, `src/gavel_ai/core/run_stats.py`,
`src/gavel_ai/core/compare.py`, `src/gavel_ai/reporters/report_input.py`,
`src/gavel_ai/core/steps/report_runner.py`, `src/gavel_ai/cli/commands/oneshot.py`,
`src/gavel_ai/core/contexts.py`
**Scope**: `VariantSpec` and `variant_ids()`; `core/variants.py` (views, path validation,
resolution, identical-variant check, `VariantConfigError`); `ValidatorStep` validates through
the resolver and checks duplicates, `reference_variant` and gate variants by id, and rejects
`prompt` overrides in autotune evals; every reader
uses ids (`variant_ids_from_snapshot` replaces both `_snapshot_variants`); `.config/variants.json`
snapshot and `config_hash` coverage; the string-variant regression test.
**Dependencies**: None

#### Artifact Type
library

#### How to Run
- Unit: `uv run pytest -m unit tests/unit/test_variants.py tests/unit/steps/test_validator*.py`
- Full: `uv run pytest`

#### Acceptance Criteria
- [x] `EvalConfig` accepts string and inline variants; unknown inline keys, `agent`+`model`, and duplicate ids are rejected (unknown keys and bad inline ids at parse time; `agent`+`model` and duplicate ids by `resolve_variants`/`ValidatorStep`, so the messages carry the variant index)
- [x] Every rejection in the tech design's message list is produced by `resolve_variants`, with variant index, id and path, all problems reported together
- [x] String variants resolve to the same `ModelDefinition`, `model_version` and label as today's `scenario_processor` lookup (table test over `_models` keys, agent keys and merged parameters)
- [x] `ValidatorStep` fails an eval with an invalid override before any processor or provider is constructed
- [x] `run_stats`, `compare`, report and gate paths produce identical output for existing fixture runs, and correct ids for a snapshot containing inline variants
- [x] A new run's `.config/variants.json` matches the schema, omits `provider_auth`, and changing one override changes `config_hash`
- [x] The string-variant regression test exists and passes on this branch (`tests/integration/test_string_variant_regression.py`)

#### As built (P1)
- `scenario_processor.py` is untouched: the `context.model_variant` id join is left to P2
  (a mock-based `test_steps.py` test reads `eval_config.variants`), as are the mypy errors
  the `List[Union[str, VariantSpec]]` type surfaces in `scenario_processor.py` (5) and
  `conversational_processor.py` (1); they disappear when P2 loops over `ResolvedVariant`s.
- The regression test pins every external record field except `model_version`, which ADR-3
  turns into `null` in P2.

#### Implementation Steps
1. `VariantSpec`, union type, `variant_ids()`.
2. `core/variants.py`: views, allowed paths, apply, validate, resolve, identity.
3. Validator integration; remove its duplicate lookup and seed-warning merge.
4. `variant_ids_from_snapshot`; switch readers.
5. Snapshot `variants.json`; `config_hash`.
6. Regression test for string-variant payloads and records.

### Partition 2: Per-variant execution → `feat/variant-execution`
**Modules**: `src/gavel_ai/core/steps/scenario_processor.py`, `src/gavel_ai/models/runtime.py`,
`src/gavel_ai/processors/script_processor.py`,
`src/gavel_ai/core/steps/conversational_processor.py`
**Scope**: (carried from P1: `context.model_variant = ", ".join(eval_config.variant_ids())`,
and the mypy errors in `scenario_processor.py`/`conversational_processor.py` from the variants
union type) `ScenarioProcessorStep` loops over `ResolvedVariant`s; prompts rendered per distinct
ref with placeholder validation per ref; external inputs built per variant from the resolved
config (`custom_config` is the variant's config); external variants need no model and record
`model_version: null`; `ScriptSystemInput.env` and per-variant timeout; conversational rejects
inline variants; per-variant INFO log line. (The autotune `prompt` guard is a validator check in P1.)
**Dependencies**: Requires Partition 1

#### Artifact Type
library

#### How to Run
- `uv run pytest -m unit tests/unit/steps tests/unit/processors`
- `uv run pytest -m integration tests/integration/test_oneshot_external_script_e2e.py`
- Full: `uv run pytest`

#### Acceptance Criteria
- [x] The P1 string-variant regression test passes unchanged
- [x] A local run with variants overriding model, temperature and prompt version produces records whose `variant_id`, `model_version` and rendered prompt match each variant (`ProviderFactory` patched to capture model settings and prompts)
- [x] An external script run with two variants differing in `config.env.ENGINE` shows each subprocess received its own value (fixture script echoes env)
- [x] An external http run with two variants differing in `config.endpoint` sends each request to its variant's endpoint (`httpx.MockTransport`)
- [x] An external eval with label variants and no `_models` runs, with `model_version: null`
- [x] `config.timeout` on a script subject terminates a slow fixture script at that timeout
- [x] The conversational step rejects inline variants with the specified error

#### As built (P2)
- Tests: `tests/integration/test_variant_overrides_execution.py` (one test per criterion
  above, plus "every prompt ref validated before any call"), `tests/fixtures/scripts/env_echo.py`,
  builder tests in `tests/unit/core/steps/test_scenario_processor.py`, env/timeout tests in
  `tests/unit/processors/test_script_processor.py`, parameter-type and label tests in
  `tests/unit/test_variants.py`.
- `core/variants.py` (P1 module, authorized extension): `model_parameters` override values are
  type-checked; an inline `prompt` override sets the record label to the override value.
- `context.model_variant` joins `eval_config.variant_ids()`; the mock-based helper in
  `tests/unit/test_steps.py` now builds a real `EvalConfig`. The variants-union mypy errors are
  gone. mypy for the whole package: 370 at the merge base as measured in the P2 worktree
  (the P1 handoff quoted 366) → 324; no file got worse (`scenario_processor.py` 53 → 10).
- Task 16: no existing test asserted the removed external-variant model requirement; none
  changed for it. Test changes outside new tests: the `test_steps.py` helper and one P1 label
  assertion (`"assistant"` → `"assistant:v2"`, the label decision).
- For P3 (release notes / docs): external `model_version` is `null`; base script
  `config.env`/`config.timeout` now take effect, and a non-string `env` value or a
  non-positive `timeout` now fails the run; inline `prompt` overrides label records with the
  prompt ref; `model_parameters` override types are validated.

#### Implementation Steps
1. Extract the external input builders into functions of a resolved config.
2. Loop over resolved variants; group prompt rendering by ref.
3. `ScriptSystemInput.env`, subprocess env merge, per-variant `ProcessorConfig.timeout_seconds`.
4. Conversational guard.
5. Tests.

### Partition 3: Scaffolds, docs and end-to-end → `feat/variant-scaffolds-docs`
**Modules**: `src/gavel_ai/cli/scaffolding.py`, `docs/specs/`, `src/gavel_ai/skill/gavel-skill/`,
`README.md`, `release-notes.md`, `CLAUDE.md`, `tests/integration/`
**Scope**: external scaffolds use a label variant; docs for inline variants, `variants.json`,
script `env`/`timeout`; correct the "variants are `_models` keys only" claims and the
`args`/`working_dir` mentions; end-to-end tests including re-judge and compare of an
inline-variant run; a QA acceptance suite mapping every success criterion to a CLI-level test;
a live QA runbook against real providers; release notes.
**Dependencies**: Requires Partition 2

#### Artifact Type
cli

#### How to Run
- `uv run gavel oneshot create --eval demo --type external && uv run gavel oneshot run --eval demo`
- `uv run pytest -m integration`

#### Acceptance Criteria
- [ ] `oneshot create --type external` followed by `oneshot run` succeeds with label variants, exit 0
- [ ] An inline-variant run can be re-judged (`oneshot judge`), reported and compared against a string-variant baseline, exit 0, with ids in all tables
- [ ] `schema-configs.md`, `schema-outputs.md`, `schema-external-runner.md`, the skill `config-schema.md` and SKILL.md describe inline variants and no longer say variants must be `_models` keys
- [ ] Release notes list the behaviour changes (external `model_version: null`, script `env`/`timeout` honoured)
- [ ] `tests/integration/test_variant_overrides_acceptance.py` covers every brief Success Criterion through the CLI, plus backward compatibility, validation exits, redaction, `config_hash`, gates/reference ids, `--scenarios` and trials with inline variants; all pass twice in a row
- [ ] `scripts/qa/variant_overrides_live.sh` runs green against real providers <!-- NEEDS MANUAL REVIEW -->

#### Implementation Steps
1. Scaffold changes and their tests.
2. Docs and skill references (`update-docs` skill).
3. QA acceptance suite (one test per success criterion, through the CLI).
4. Live QA runbook; run it and record results in the PR.
5. Final `update-docs` pass and release notes.

#### As built (P3)
- Scaffold: `oneshot create --type external` writes `variants: ["baseline"]` and an
  `agents.json` with only `_models` (`generate_agents_config(include_agents=False)`); local,
  conversational, autotune scaffolds unchanged. Tests in `test_scaffold_materialize.py` and
  `test_oneshot_external_script_e2e.py` (runs with an `agents.json` of `{}`).
- Task 21 lives in the acceptance suite as its SC6 test (an agent arm migrated to the
  equivalent inline variant with the same id compares with delta 0; the new arm is listed as
  unmatched).
- Acceptance suite `tests/integration/test_variant_overrides_acceptance.py`: 42 CLI-driven
  tests. Reuses `eval_builder`/`fake_llm`; `http_capture` moved from the P2 test module to
  `tests/conftest.py` (the P1 regression test keeps its own copy, untouched); the
  `eval_builder` `variants` hint widened to `List[Any]`.
- Divergence from task 25's wording "no run directory": a rejected run still creates its run
  directory, which holds `run.log` (the error panel points to it), so the tests assert no
  records, no `variants.json`, no report, no model/subject/http call instead.
- FR-6 autotune `prompt` rejection is also covered through `gavel autotune run`.
- Live runbook `scripts/qa/variant_overrides_live.sh` ran green once (claude-haiku, 9 records;
  external env scaffold, 4 records).
- `models/config.py`: only the authorized `TestSubject` error-text edit. The `JudgeConfig`
  script error text still lists `args/working_dir` (external judges; out of scope).
- Found, not fixed (outside P3 scope, pre-existing): `ProviderFactory.call_agent` reads
  `response.usage` as an attribute, but pydantic-ai's `usage` is a method, so
  `tokens_prompt`/`tokens_completion` are always 0 for local runs.

## Sequencing

Strictly sequential: P2 needs the resolver and the regression test from P1; P3 documents and
end-to-end-tests the behaviour P2 creates.

```mermaid
graph LR
    P1[feat/variant-resolver] --> P2[feat/variant-execution] --> P3[feat/variant-scaffolds-docs]
```

### Partitions DAG

```yaml partitions
- name: feat/variant-resolver
  modules: [src/gavel_ai/models/config.py, src/gavel_ai/core/variants.py, src/gavel_ai/core/steps/validator.py, src/gavel_ai/core/run_stats.py, src/gavel_ai/core/compare.py, src/gavel_ai/reporters/report_input.py, src/gavel_ai/core/steps/report_runner.py, src/gavel_ai/cli/commands/oneshot.py, src/gavel_ai/core/contexts.py]
  depends_on: []

- name: feat/variant-execution
  modules: [src/gavel_ai/core/steps/scenario_processor.py, src/gavel_ai/models/runtime.py, src/gavel_ai/processors/script_processor.py, src/gavel_ai/core/steps/conversational_processor.py]
  depends_on: [feat/variant-resolver]

- name: feat/variant-scaffolds-docs
  modules: [src/gavel_ai/cli/scaffolding.py, docs/specs/, src/gavel_ai/skill/gavel-skill/, README.md, release-notes.md, CLAUDE.md, tests/integration/, scripts/qa/]
  depends_on: [feat/variant-execution]
```

## Migrations & Compat

- Configs: no migration. String variants are valid inline-free configs.
- Runs: old runs have no `variants.json` and string variants in the snapshot; readers handle
  both. Fixture snapshots under `tests/fixtures/eval_root/` must keep loading unchanged.
- External evals created from old scaffolds keep their `claude_haiku` variant and agents file;
  it now resolves as a label (same id, `model_version: null`). Baselines compare by id, so
  gates and `compare` keep matching.
- Behaviour changes, release-noted: external `model_version` becomes `null`; script
  `config.env`/`config.timeout` take effect.

## Risks & Mitigations

| Risk | Mitigation |
|------|------------|
| P2 changes string-variant request payloads | P1 regression test pins payloads and records; P2 cannot merge with it red |
| A reader is missed and calls `str()` on an inline variant | P1 grep-audits `eval_config.variants` / `_snapshot_variants`; a test runs stats, compare and report on a snapshot with inline variants |
| `scenario_processor.py` refactor regresses error messages users rely on | Keep `ConfigError` texts; existing processor tests must pass unchanged |
| Old external baselines (with a model `model_version`) compared to new label runs | Matching is by variant id, which is unchanged; `model_version` difference is informational |

## Alternatives Considered

- **Port TeamEval studies.** Rejected (requirements.md): gavel's in-run variants already give
  comparability and paired statistics; studies mostly recover those across runs.
- **Generic dotted paths over `EvalConfig` with a lock list** (TeamEval ADR-2). Rejected in
  tech-design ADR-1: larger surface, and it admits keys the transports ignore.
- **Make an agent's `prompt` select the template** instead of an inline `prompt` override.
  Deferred: a behaviour change for existing agents (brief, Open Questions).
- **One partition.** Viable given the size, but P1 is independently verifiable and its
  regression test must exist before P2 touches execution, so the split earns its keep.
