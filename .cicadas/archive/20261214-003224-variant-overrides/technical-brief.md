---
summary: "Let an entry of eval_config.variants be an inline object ({id, agent|model, set}) as well as today's string. `set` holds dotted-path overrides scoped to what a variant may change: for local subjects the model, model_parameters and prompt (name:version); for external subjects keys of test_subjects[0].config (endpoint, headers, command, env, timeout...). Overrides are validated before any call (unknown or unsupported paths, wrong-protocol keys, identical variants), resolved per variant in one place, executed per variant (external inputs built from the variant's config), and recorded in the run snapshot. External variants no longer need to name a model. String variants, run artifacts and the in-run comparison are unchanged. Studies are explicitly not ported."
phase: "clarify"
when_to_load:
  - "When defining or reviewing goals, override scope, validation rules, risks and tests for variant-overrides."
  - "When Tech Design, Approach or Tasks need the approved problem statement and requirements."
depends_on:
  - "requirements.md"
modules:
  - "src/gavel_ai/models/config.py"
  - "src/gavel_ai/core/steps/scenario_processor.py"
  - "src/gavel_ai/core/steps/validator.py"
  - "src/gavel_ai/processors/script_processor.py"
  - "src/gavel_ai/core/contexts.py"
  - "src/gavel_ai/core/run_stats.py"
  - "src/gavel_ai/core/compare.py"
index:
  problem: "## Problem Statement"
  goals_non_goals: "## Goals and Non-Goals"
  affected_modules: "## Affected Modules"
  users_operators: "## Users and Operators Affected"
  success_criteria: "## Success Criteria"
  requirements: "## Functional Requirements and Acceptance Criteria"
  risks_rollback: "## Risks and Rollback"
  observability_testing: "## Observability and Testing Expectations"
  open_questions: "## Open Questions"
next_section: "Complete; awaiting Builder review"
---

# Technical Brief: Variant Overrides

## Progress

- [x] Problem Statement
- [x] Goals and Non-Goals
- [x] Affected Modules
- [x] Users and Operators Affected
- [x] Success Criteria
- [x] Functional Requirements and Acceptance Criteria
- [x] Risks and Rollback
- [x] Observability and Testing Expectations
- [x] Open Questions

Grounded against `master` at `c45c39a` (2026-12-13). Requirements source: `requirements.md`.

## Problem Statement

Gavel compares variants inside one run, which gives comparability by construction: the same
scenario snapshot, the same judges, interleaved execution, and paired statistics. We decided
not to port TeamEval's multi-run *studies* for that reason. But a gavel variant can express
very little:

1. **Local subjects: one agent per combination.** A variant is a key in `agents.json`
   (`_models` or an agent). Three models x two temperatures means six hand-written agents.
2. **No prompt comparison.** The prompt template is always `test_subjects[0].prompt_name`,
   rendered once for every variant (`scenario_processor.py:210-225`). An agent's `prompt`
   field only labels records. Comparing `assistant:v1` with `assistant:v2` in one run is
   impossible.
3. **External subjects cannot vary.** For `test_subject_type: "external"`, inputs are built
   once from `test_subjects[0].config` before the variant loop (`scenario_processor.py:251-325`),
   so every variant hits the same endpoint or command. Request metadata now carries
   `variant_id` (c561513), so the subject's own code has to switch on it.
4. **External variants must name a model anyway.** The validator skips model resolution for
   external subjects, but `ScenarioProcessorStep` raises unless the variant is a `_models` or
   agent key (`scenario_processor.py:358`). That is why every external scaffold ships
   `variants: ["claude_haiku"]` and an `agents.json`. Records then carry an unrelated
   `model_version`.
5. **Script settings that would matter per variant are ignored.** The script subject always
   runs in a temp dir with the parent environment and the run-wide
   `async.task_timeout_seconds`. `config.env`, `config.timeout`, `config.args` and
   `config.working_dir` are mentioned in error text and docs but never read
   (`script_processor.py:113-118`). Overriding them per variant would silently do nothing.

## Goals and Non-Goals

### Goals

- A variant can be an inline object: an `id`, an optional base (`agent` or `model`) for local
  subjects, and a `set` map of dotted paths to values. String variants work exactly as today.
- Local variants can override the model, individual `model_parameters`, and the prompt
  (`name:version`), so models, parameters and prompt versions can be compared in one run.
- External variants can override keys of `test_subjects[0].config`, and every overridable key
  takes effect, including `env` and `timeout` for script subjects.
- External variants need no model: any string is a valid label.
- Overrides are validated before any model or subject call, with errors that name the variant
  and the path.
- The resolved per-variant configuration is recorded in the run snapshot, so the run stays
  self-contained.

### Non-Goals

- TeamEval-style studies: multi-run orchestration, child processes, run-id suffixes, study
  manifests.
- Cartesian grid syntax. Variants are listed explicitly.
- Varying scenarios, judges, stats, gates, error policy, trials, concurrency, or anything
  else run-level, per variant.
- Varying anything outside `test_subjects[0]`. Inactive subjects stay inert.
- Per-variant resume or rerun.
- Inline variants in the conversational step. It is not wired into any workflow today
  (`core/steps/conversational_processor.py` is exported but unused); it gets a clear error,
  not support.
- Changing what an `agents.json` agent's `prompt` field does. It stays a label. Honouring it is
  a separate behaviour change (see Open Questions).
- `config.args` and `config.working_dir` for script subjects. `command` is already a list, and
  the temp-dir cwd is the request/response file contract. The docs and error text that
  mention them are corrected instead.
- Hard comparability checks in `oneshot compare`. Deferred to a follow-on.

## Affected Modules

| Module / Path | Expected Change | Notes |
|---------------|-----------------|-------|
| `src/gavel_ai/models/config.py` | Add `VariantSpec`; `variants: List[Union[str, VariantSpec]]`; `variant_ids()` helper | `EvalConfig` is `extra="ignore"`; `VariantSpec` is `extra="forbid"` like stats/gates |
| `src/gavel_ai/core/variants.py` (new) | Resolve each variant to an effective local or external subject; validate override paths | Single resolver replacing inline lookup in `scenario_processor` |
| `src/gavel_ai/core/steps/scenario_processor.py` | Use resolved variants; render the prompt per variant; build external inputs per variant | Biggest change |
| `src/gavel_ai/core/steps/validator.py` | Validate variants via the resolver; duplicates, reference and gate refs by id; reject `prompt` overrides in autotune evals | Resolution errors move before any call |
| `src/gavel_ai/processors/script_processor.py`, `models/runtime.py` | Honour `env` and `timeout` on `ScriptSystemInput` | Additive fields |
| `src/gavel_ai/core/contexts.py` | Snapshot the resolved variants (`.config/variants.json`) | Secrets never resolved into the snapshot |
| `src/gavel_ai/core/run_stats.py`, `core/compare.py`, `reporters/report_input.py`, `cli/commands/oneshot.py`, `core/steps/report_runner.py` | Read variant ids, not raw entries | Today `str(v)` would turn an object into its repr |
| `src/gavel_ai/core/steps/conversational_processor.py` | Reject inline variants with a clear error | Unwired step; guard only |
| `src/gavel_ai/cli/scaffolding.py` | External scaffolds stop shipping a model-named variant | Scaffold change only; existing evals keep working |
| `docs/specs/schema-configs.md`, `schema-outputs.md`, `schema-external-runner.md`, skill references, `release-notes.md`, `CLAUDE.md` | Document inline variants, `variants.json`, script `env`/`timeout`; fix the "variants are `_models` keys only" claims | Docs are authoritative |

## Users and Operators Affected

| Operator / User | Impact |
|-----------------|--------|
| Eval author comparing models, parameters or prompt versions | Writes one variant per combination inline instead of one agent each; can compare prompt versions in one run for the first time |
| Eval author testing an external system | Compares two endpoints, builds, engines (via `env`) or commands in one run and one report, with no dispatch code in the subject |
| Coding agent driving gavel (gavel skill) | Gets precise validation errors naming the variant and path; the skill docs describe inline variants |
| CI pipeline using gates | No change; gates refer to variants by id |
| Existing users with string variants | No change in behaviour, artifacts or exit codes |

## Success Criteria

- A local eval with three inline variants differing in model, temperature and prompt version
  runs in one `oneshot run` with no new `agents.json` entries, and the report compares them.
- An external script eval with two variants differing only in `config.env.ENGINE` runs both
  engines in one run; each request's subprocess sees its own `ENGINE`.
- An external eval whose variants are plain labels (`["baseline", "candidate"]`) with no
  `agents.json` models runs, and its records carry `model_version: null`.
- Every invalid override (unknown path, unsupported model parameter, wrong-protocol key,
  unknown base agent or model, both `agent` and `model`, identical resolved variants) fails
  before any model or subject call, naming the variant and the path.
- Every existing test passes unchanged, apart from tests that asserted the removed
  external-variant model requirement.
- A run with inline variants can be re-judged, reported and compared like any other run.

## Functional Requirements and Acceptance Criteria

### FR-1: Inline variant schema

- **Requirement:** An entry of `variants` is a string or an object
  `{id, agent?, model?, set?}`.
- **Acceptance criteria:**
  - `id` is required, non-empty, and unique across all variants, string or inline.
  - Unknown keys on the object are rejected (`extra="forbid"`).
  - `agent` and `model` are mutually exclusive. For local subjects exactly one is required;
    for external subjects neither is allowed.
  - `set` defaults to empty. An inline variant with an empty `set` is the base unchanged.
  - `variant_id` on records is the `id`. A string variant's id is the string itself.

### FR-2: Override scope and path validation

- **Requirement:** `set` keys are dotted paths into a per-variant view, not into the whole
  `EvalConfig`. Each path sets one value.
- **Acceptance criteria:**
  - Local view: `model` (a `_models` key), `model_parameters.<name>`, and `prompt`
    (`name` or `name:version`). A `model_parameters` name must be one gavel passes to models
    (`SUPPORTED_MODEL_SETTINGS`); others are rejected, not silently dropped.
  - External view: `config.<key>` and, for map-valued keys, `config.<key>.<subkey>`. Allowed
    keys are those the transport actually uses (http: `endpoint`, `method`, `headers`, `auth`,
    `trace_header`; script: `command`, `request_filename`, `response_filename`, `env`,
    `timeout`). Keys of the other transport are rejected, as today's `TestSubject` validator
    does.
  - Every other path is rejected. In particular nothing reaches scenarios, judges, stats,
    gates or run settings. The scope is closed by construction, not by a deny-list.
  - The resolved value must pass the same validation as the base config (for example
    `command` must be a list, `timeout` a positive number, `prompt` must name an existing
    prompt version).
  - Two variants whose resolved effective configs are identical are rejected, naming both.

### FR-3: Resolution

- **Requirement:** One resolver turns each variant into an effective local subject
  (model definition, merged parameters, prompt ref, label) or external subject (config,
  label).
- **Acceptance criteria:**
  - String variants resolve exactly as today for local subjects, including `_models`-first
    lookup and agent parameter merging.
  - External variants never require a `_models` or agent entry; `model_version` is `null`.
  - Override precedence: model, then agent `model_parameters`, then `set`.
  - The validator and the processor use the same resolver; there is no second resolution
    path that can disagree.

### FR-4: Execution

- **Requirement:** Each variant executes with its resolved configuration.
- **Acceptance criteria:**
  - Local: the prompt is rendered per variant from that variant's prompt ref, and
    placeholder validation runs for each distinct prompt.
  - External: inputs (endpoint, method, headers, auth, command, filenames) are built per
    variant from its resolved config. The request's `custom_config` is the variant's config,
    and `metadata.variant_id` is still stamped.
  - Script subjects honour `config.env` (merged over the parent environment) and
    `config.timeout` (seconds; falls back to `async.task_timeout_seconds`), for base and
    variant configs alike.
  - Trials, concurrency, error policy and judging behave as today.

### FR-5: Run snapshot and readers

- **Requirement:** The run records each variant's resolved configuration, and readers of a
  past run identify variants by id.
- **Acceptance criteria:**
  - `.config/variants.json` lists, per variant in config order, the id, the kind (string or
    inline), the base, the `set` map and the resolved effective config. Secrets are recorded as
    configured (for example `{{API_KEY}}`), never resolved, and `provider_auth` is omitted.
  - `.config/eval_config.json` keeps inline variants as objects.
  - Variant order and labels in `run_stats.json`, reports, `compare` and gates use ids.
    Runs written before this change read exactly as before.
  - `config_hash` covers `variants.json`, so changing an override changes the hash.

### FR-6: Workflow boundaries

- **Requirement:** Features that cannot support inline variants fail clearly.
- **Acceptance criteria:**
  - Autotune rejects a `prompt` override (autotune owns the prompt per iteration). Model and
    parameter overrides work.
  - The conversational step rejects inline variants with an error that names the variant.

### FR-7: Scaffolds and docs

- **Requirement:** New external evals do not need a fake model variant, and the docs describe
  inline variants accurately.
- **Acceptance criteria:**
  - `oneshot create --type external` scaffolds `variants` as a plain label and no longer
    depends on `agents.json` for execution.
  - Schema docs, the gavel skill references and `CLAUDE.md` describe inline variants,
    `variants.json` and script `env`/`timeout`, and stop claiming that variants must be
    `_models` keys.

## Risks and Rollback

| Risk | Likelihood | Impact | Mitigation | Rollback |
|------|------------|--------|------------|----------|
| `List[Union[str, VariantSpec]]` breaks code that assumes strings | High | Med | Route every reader through `variant_ids()` or the resolver; grep-audited list in tech design; type checks | Inline variants are opt-in; string configs take the old code paths |
| Per-variant external input building changes request payloads for existing evals | Low | High | For string variants the resolved config equals the base config, so payloads are byte-identical; test asserts it | Revert the input-building change |
| Script `env`/`timeout` start taking effect for configs that set them and relied on them being ignored | Low | Med | Release-note it as a behaviour change | Remove the keys from the config |
| Secrets leak into `variants.json` | Med | High | Record configured values, never resolved env; omit `provider_auth`; test asserts no resolved secret appears | Delete the file from the snapshot |
| Prompt-per-variant breaks the "render once" assumption (placeholder checks, autotune) | Med | Med | Validate placeholders per distinct prompt; autotune rejects `prompt` overrides | Disallow `prompt` overrides |
| Removing the external model requirement changes `model_version` on external records to `null` | Med | Low | It was meaningless; release-note it | n/a |

The feature is additive for string variants. An eval that uses no inline variants and sets
no script `env`/`timeout` behaves exactly as before, apart from external variants no longer
needing a model entry.

## Observability and Testing Expectations

- **Observability:** The run log lists each variant with its id and overrides at start.
  Validation errors name the variant id and the path, for example
  `variants[2] "claude-hot": set "model_parameters.temprature": unknown model parameter (did you mean "temperature"?)`.
- **Tests:** Unit tests for the schema, path validation (every rejection case), resolution
  precedence and identical-variant rejection, script `env`/`timeout`, snapshot redaction and
  id readers. Integration tests with real temp dirs (patching only `ProviderFactory`): a local
  run with model, parameter and prompt overrides; an external script run with two `env`
  variants; an external http run with two endpoints; re-judge and compare of an inline-variant
  run; and a regression check that string-variant payloads and artifacts are unchanged.
- **Manual verification:** One live local run with a temperature and a prompt-version
  variant, and the external script scaffold with two `env` variants.

## Open Questions

- **Should an agent's `prompt` field select the template?** Today it is only a label. Honouring
  it would make string variants able to compare prompts too, but it changes behaviour for
  existing agents whose `prompt` differs from `prompt_name`. Proposed: not in this initiative;
  inline `prompt` covers the need. Owner: Builder.
- **Bracket or dotted index syntax?** `test_subjects[0]` never appears in a path because the
  external view is scoped to `test_subjects[0].config`. Proposed: plain dotted paths only, no
  list indexing. Owner: Tech Design.
- **Should `oneshot judge` / `report` / `compare` read variants from the snapshot instead of
  the live config?** They read the live config today (an existing inconsistency). Proposed:
  they read ids from the snapshot when present, which is required anyway once variants can be
  objects. Owner: Tech Design.
