---
summary: "`EvalConfig.variants` becomes List[str | VariantSpec]. A new pure module core/variants.py owns resolution: resolve_variants(eval_config, agents, eval_ctx) -> List[ResolvedVariant], each either a LocalVariant (ModelDefinition, prompt_ref, label, model_version) or an ExternalVariant (resolved subject config, label). `set` paths are validated against a closed per-kind schema (local: model, model_parameters.<supported>, prompt; external: config.<transport key>[.<subkey>]); there is no generic deep-setter over EvalConfig. ValidatorStep and ScenarioProcessorStep call the same resolver; the processor renders prompts per distinct prompt_ref and builds external inputs per variant. Script subjects honour config.env and config.timeout. The snapshot gains .config/variants.json (configured values, provider_auth omitted) covered by config_hash; every reader identifies variants through variant_ids(). External variants stop requiring a model."
phase: "tech"
when_to_load:
  - "When implementing or reviewing variant resolution, override validation, per-variant execution, the variants snapshot or variant-id readers."
  - "When checking that changes still conform to the agreed technical approach."
depends_on:
  - "technical-brief.md"
modules:
  - "src/gavel_ai/core/variants.py"
  - "src/gavel_ai/models/config.py"
  - "src/gavel_ai/core/steps/scenario_processor.py"
  - "src/gavel_ai/core/steps/validator.py"
  - "src/gavel_ai/processors/script_processor.py"
  - "src/gavel_ai/core/contexts.py"
index:
  overview: "## Overview & Context"
  stack: "## Tech Stack & Dependencies"
  structure: "## Project / Module Structure"
  adrs: "## Architecture Decisions (ADRs)"
  data_models: "## Data Models"
  interfaces: "## API & Interface Design"
  conventions: "## Implementation Patterns & Conventions"
  security_performance: "## Security & Performance"
  implementation_sequence: "## Implementation Sequence"
next_section: "Complete; awaiting Builder review"
---

# Tech Design: Variant Overrides

## Progress

- [x] Overview & Context
- [x] Tech Stack & Dependencies
- [x] Project / Module Structure
- [x] Architecture Decisions (ADRs)
- [x] Data Models
- [x] API & Interface Design
- [x] Implementation Patterns & Conventions
- [x] Security & Performance
- [x] Implementation Sequence

Grounded against `master` at `c45c39a`. No separate operator-experience document: the
operator surface (config syntax, validation messages, run log line, docs) is specified under
API & Interface Design.

---

## Overview & Context

**Summary:** Variant resolution moves out of `ScenarioProcessorStep` into a pure resolver
that both the validator and the processor call. An inline variant is resolved by applying its
`set` map to a small, typed per-variant view (never to the whole `EvalConfig`), so what a
variant can change is closed by construction. Execution then loops over resolved variants
instead of raw keys: local variants carry their own model and prompt, external variants carry
their own subject config, from which the per-variant inputs are built.

### Cross-Cutting Concerns

1. **One resolver.** Validation and execution cannot disagree about what a variant is.
2. **Strings are unchanged.** A string variant resolves through the same code as today and
   yields byte-identical requests and artifacts.
3. **Comparability stays by construction.** Scenarios, judges, stats, gates and run settings
   are not reachable from `set`.
4. **Self-contained runs.** The resolved variants are in the snapshot and covered by
   `config_hash`.
5. **Variant identity is the id.** Every reader goes through `variant_ids()`; nothing calls
   `str()` on a variant entry.

### Brownfield Notes

- Today's lookup (`scenario_processor.py:332-361`): `_models` first, then agents; agent
  `model_parameters` are shallow-merged over the model's. The validator (`validator.py:327-350`,
  seed warning `:151-175`) and the unused conversational step (`:236-283`, agents first)
  duplicate this with different precedence.
- The prompt is `test_subjects[0].prompt_name`, rendered once for all variants
  (`:210-225`). The agent `prompt` is only the `test_subject` label (`:356`).
- External inputs are built once before the variant loop (`:251-325`); processors are built
  per variant (`:397-417`); `_stamp_variant` copies inputs per variant (`:43-62`).
- External variants must still resolve to a model (`:358`), although the validator skips that
  check for external subjects (`validator.py:327`).
- The script subprocess runs with `cwd=tmpdir` and the inherited environment
  (`script_processor.py:113-118`); the timeout is `ProcessorConfig.timeout_seconds` from
  `async.task_timeout_seconds` (`scenario_processor.py:391`).
- External `headers`/`auth` values are sent literally; only `provider_auth` in `_models` has
  `{{ENV}}` resolution, inside `ProviderFactory.create_agent`.
- The snapshot writes the parsed `EvalConfig` (`model_dump(mode="json")`), raw `agents.json`,
  scenarios and prompts (`contexts.py:594-649`). `config_hash` covers `.config/agents.json`,
  `.config/eval_config.json` and scenarios (`report_runner.py:215-235`).
- Variant readers that would break on objects: `_snapshot_variants` in `run_stats.py:797` and
  `compare.py:79` (`str(v)`); `list(eval_config.variants)` passed as variant order in
  `report_runner.py:148`, `report_input.py:74`, `oneshot.py:133`, `oneshot.py:577`;
  `context.model_variant = ", ".join(eval_config.variants)` (`scenario_processor.py:478`);
  validator duplicate/reference/gate checks (`validator.py:66-73`, `:138`, `:313-322`).
- `load_judge_specs` re-validates the snapshot through `EvalConfig`, so the snapshot must stay
  loadable by the model.

---

## Tech Stack & Dependencies

| Category | Selection | Rationale |
|----------|-----------|-----------|
| Language/Runtime | Python 3.10+ (project), existing | No change |
| Config models | Pydantic v2, `VariantSpec` with `extra="forbid"` | Matches `StatsConfig`/`GateRule`: a typo must fail loudly |
| Path suggestions | `difflib.get_close_matches` | Already used for unknown top-level keys (`validator.py:88-109`) |
| Testing | pytest, real tmp dirs, patch only `ProviderFactory` | Project convention |

**New dependencies introduced:** none.

**Dependencies explicitly rejected:**
- A generic deep-merge / JSONPath library: the override space is small and closed, and a
  generic setter is exactly what would let a path reach locked areas.

---

## Project / Module Structure

```
src/gavel_ai/
├── core/
│   ├── variants.py              # [NEW] VariantView schemas, path validation, resolve_variants()
│   ├── contexts.py              # [MODIFIED] snapshot .config/variants.json
│   ├── run_stats.py             # [MODIFIED] _snapshot_variants reads ids
│   ├── compare.py               # [MODIFIED] _snapshot_variants reads ids (shared helper)
│   └── steps/
│       ├── scenario_processor.py   # [MODIFIED] loop over ResolvedVariant; per-variant prompt/inputs
│       ├── validator.py            # [MODIFIED] resolve via core/variants; id-based checks; autotune prompt guard
│       ├── report_runner.py        # [MODIFIED] ids for variant order; hash variants.json
│       └── conversational_processor.py  # [MODIFIED] reject inline variants
├── models/
│   ├── config.py                # [MODIFIED] VariantSpec, variants union, variant_ids()
│   └── runtime.py               # [MODIFIED] ScriptSystemInput.env
├── processors/script_processor.py  # [MODIFIED] pass env to the subprocess
├── reporters/report_input.py    # [MODIFIED] ids
├── cli/commands/oneshot.py      # [MODIFIED] ids
└── cli/scaffolding.py           # [MODIFIED] external scaffolds use a label variant
```

**Key structural decisions:**
- `core/variants.py` imports models only (no steps, no I/O beyond the eval context's prompt
  lookup passed in), so it is unit-testable without a run.
- A single `variant_ids_from_snapshot(run_dir)` helper replaces the two `_snapshot_variants`
  copies.

---

## Architecture Decisions (ADRs)

### ADR-1: Overrides apply to a closed per-variant view, not to `EvalConfig`

**Decision:** `set` paths are interpreted against one of two small views:

| View | Paths | Base |
|---|---|---|
| Local | `model`, `model_parameters.<name>`, `prompt` | The base agent or model, plus `test_subjects[0].prompt_name` |
| External | `config.<key>`, `config.<key>.<subkey>` (map-valued keys only) | `test_subjects[0].config` |

Allowed `<name>`: `SUPPORTED_MODEL_SETTINGS`. Allowed external `<key>`s per protocol:

| Protocol | Scalar / list keys | Map keys (subkey allowed) |
|---|---|---|
| http | `endpoint`, `method`, `trace_header` | `headers`, `auth` |
| script | `command`, `request_filename`, `response_filename`, `timeout` | `env` |

A path not in its view is rejected with a close-match suggestion. A path that sets a whole map
(`config.env`) replaces it; a subkey path (`config.env.ENGINE`) sets one entry.

**Rationale:** TeamEval's design validates arbitrary paths against the whole model and then
subtracts a lock list. Here the list of things a variant may legitimately change is short and
known, so enumerating it is simpler, closes the locked areas by construction, and lets every
allowed key be one that demonstrably takes effect (brief problem 5). Rejected: generic dotted
paths over `EvalConfig` with a deny-list (larger surface, easy to forget a lock, and it would
admit keys the transports ignore).

**Affects:** `core/variants.py`.

---

### ADR-2: One resolver used by validator and processor

**Decision:** `resolve_variants(eval_config, agents, prompt_exists)` returns
`List[ResolvedVariant]` or raises `VariantConfigError` carrying every problem found (not just
the first). `ValidatorStep` calls it and reports the errors; `ScenarioProcessorStep` calls it
and executes the result. The resolver keeps today's string semantics exactly (`_models` first,
then agents, shallow parameter merge). The validator's seed warning reads the resolved
parameters instead of re-merging.

**Rationale:** Three copies of the lookup already disagree (brownfield notes). One resolver
removes a class of "validated but fails at run time" bugs, including the external-variant one.

**As built (P1):** Resolving also validates each string variant's `_models` entry as a
`ModelDefinition`, so an incomplete entry now fails in `ValidatorStep` (previously it raised
a raw pydantic error in the processor). `ValidatorStep` requires a `_models` section only for
local evals. It keeps its own duplicate-id check (message `duplicate variants [...]`) ahead of
the resolver, which also reports duplicates in the indexed form.

**Affects:** `core/variants.py`, `validator.py`, `scenario_processor.py`.

---

### ADR-3: External variants are labels plus a config; no model

**Decision:** For `test_subject_type: "external"`, a string variant resolves to an
`ExternalVariant` with the base config and `model_version=None`, whether or not the string
happens to be a `_models` or agent key. Inline external variants may not set `agent`/`model`.

**Rationale:** The model lookup for external subjects was accidental (brief problem 4); a
variant names an arm of the system under test, not an LLM.

**As built (P3):** the external scaffold writes `variants: ["baseline"]`, and its
`agents.json` holds only `_models` (the judges' models); no agent entry is needed to execute.

**Affects:** `core/variants.py`, `scenario_processor.py`, `cli/scaffolding.py`.

---

### ADR-4: Prompt rendered per distinct prompt ref

**Decision:** The processor groups variants by resolved `prompt_ref`, loads and validates
placeholders once per distinct ref, and renders inputs once per ref. String variants all use
`test_subjects[0].prompt_name`, so a run without prompt overrides renders once, as today.
Inline `prompt` accepts `name` (meaning `name:latest`) or `name:version`; the resolver checks
the ref exists through the eval context. Autotune rejects `prompt` overrides in the validator
because `IterationEvalContext.get_prompt` substitutes the iteration's prompt for any ref.

**Rationale:** Gives prompt-version comparison without changing what an agent's `prompt`
field means (brief open question).

**As built (P2):** `ScenarioProcessorStep` renders (and placeholder-validates) every
distinct ref before any variant runs, so a bad template on any variant fails the step before
the first model call. Record label: an inline `prompt` override sets the variant's record
`test_subject` to the override value as configured (`"assistant:v2"`, like an agent's `prompt`
field); string variants and inline variants without a `prompt` override keep today's label.

**Affects:** `scenario_processor.py`, `core/variants.py`, `validator.py`.

---

### ADR-5: External inputs built per variant; script honours `env` and `timeout`

**Decision:** The external input builders (`:251-325`) become a function of a resolved
config and are called per variant. `custom_config` in the payload is the variant's resolved
config. `ScriptSystemInput` gains `env: Dict[str, str] = {}`; `_run_subprocess` passes
`env={**os.environ, **env}`. The per-variant `ProcessorConfig.timeout_seconds` is
`config.timeout` when set, else `async.task_timeout_seconds`. `env` values must be strings.
`args` and `working_dir` stay unsupported and the docs/error text that mention them are
corrected.

**Rationale:** Per-variant inputs are what make external variants vary. For string variants the
resolved config is the base config, so payloads are byte-identical to today's (asserted by
test). `env` is the natural way to switch engines in one script without code changes.

**As built (P2):** the builders are module functions in `scenario_processor.py`:
`build_http_inputs(config, scenarios)`, `build_script_inputs(config, scenarios)` (existing
`ConfigError` texts kept) and `script_timeout(config, default)`. Because base configs are
now honoured too, a script `config.env` that is not a map of strings, or a `config.timeout`
that is not a positive number, fails the step with a `ConfigError` naming the key (the
resolver checks these values only on overridden keys). `_run_subprocess` passes
`env={**os.environ, **env}` only when `env` is non-empty; otherwise `env=None` (inherit, as
before). `ProcessorConfig.timeout_seconds` is `Union[int, float]` so a fractional
`config.timeout` is kept (int values, and their messages, are unchanged). The per-variant
INFO line (`describe_variant`) goes to the step logger and the run log.

**Affects:** `scenario_processor.py`, `models/runtime.py`, `processors/script_processor.py`.

---

### ADR-6: The snapshot records resolved variants; readers use ids

**Decision:** `LocalRunContext.snapshot_run_config` writes `.config/variants.json`, built from
the same resolver output. `config_hash` covers it when present. `EvalConfig.variant_ids()`
returns ids in config order; `variant_ids_from_snapshot(run_dir)` returns them from a past
run's `.config/eval_config.json` (strings or objects) and is used by `run_stats` and `compare`.
Live-config callers that pass variant order (`report_runner`, `report_input`, `oneshot.py`)
switch to `variant_ids()`. `context.model_variant` joins ids (done in P2 with the processor
loop; P1 leaves `scenario_processor.py` untouched).

**Rationale:** Required once entries can be objects (`str(v)` would yield a dict repr), and it
keeps past runs self-describing. Reading the snapshot instead of the live config in `judge` /
`report` / `compare` is a broader existing inconsistency; this design fixes only what inline
variants need and leaves the rest as is.

**Affects:** `core/contexts.py`, `report_runner.py`, `run_stats.py`, `compare.py`,
`report_input.py`, `cli/commands/oneshot.py`.

---

### ADR-7: Identity and duplicates

**Decision:** A variant's id is the string, or `VariantSpec.id`. Ids must be unique and match
`^[A-Za-z0-9][A-Za-z0-9._:-]*$` for inline variants (string variants keep today's rules, so
existing model keys with `/` or `@` still work). Two variants whose resolved effective configs
are equal (canonical JSON of the view) are rejected, naming both ids, when at least one of
them is inline: two string variants keep their old meaning (two external labels on one SUT
legitimately differ only by the stamped `metadata.variant_id`; two agents on one model differ
by record label).

The inline id charset and unknown keys are rejected when `EvalConfig` parses; `agent`+`model`
and duplicate ids are rejected by `resolve_variants` (reported by `ValidatorStep`) so the
message can name the variant index.

**Rationale:** Ids become filenames-adjacent labels in reports and gate rules; a conservative
charset for the new form avoids surprises without breaking existing configs. Identical arms
waste money and produce a meaningless comparison, and they usually mean a typo in `set`.

**Affects:** `models/config.py`, `core/variants.py`.

---

## Data Models

### New Models

```python
class VariantSpec(BaseModel):            # models/config.py
    # extra="forbid"; populate_by_name; serialize_by_alias=True (pydantic >= 2.11, installed
    # 2.12.5) so the snapshot's model_dump writes "set", not "overrides".
    id: str
    agent: Optional[str] = None          # local only; agents.json agent key
    model: Optional[str] = None          # local only; _models key
    overrides: Dict[str, Any] = Field(default_factory=dict, alias="set")  # `set` would shadow the builtin

VariantEntry = Union[str, VariantSpec]

@dataclass(frozen=True)
class LocalVariant:                      # core/variants.py
    id: str
    model_key: str                       # _models key the model comes from (snapshot "model")
    model_def: ModelDefinition
    model_version: Optional[str]
    prompt_ref: str                      # "name:version" or "name:latest"
    label: str                           # record test_subject, as today; an inline `prompt`
                                         # override labels with that value (P2)
    source: VariantEntry
    base_agent: Optional[str] = None     # agent whose model_parameters were merged

@dataclass(frozen=True)
class ExternalVariant:
    id: str
    config: Dict[str, Any]               # resolved test_subjects[0].config
    label: str                           # system_id, as today
    source: VariantEntry

ResolvedVariant = Union[LocalVariant, ExternalVariant]

class VariantConfigError(ConfigError):
    problems: List[str]                  # one line each, "variants[i] \"id\": ..."
```

In `variants.json`, a string variant has `kind: "string"`, `set: {}` and `base`
`{"model": key}` or `{"agent": key}` (local) or `null` (external).

`.config/variants.json`:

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

### Modified Models

| Model | Change | Migration Required? |
|-------|--------|-------------------|
| `EvalConfig.variants` | `List[str]` → `List[Union[str, VariantSpec]]`; add `variant_ids()` | No: strings still validate |
| `ScriptSystemInput` | Add `env: Dict[str, str] = {}` | No |
| `ProcessorConfig.timeout_seconds` | `int` → `Union[int, float]` (fractional script `config.timeout`) | No |
| `manifest.json` | `config_hash` also covers `.config/variants.json` | No: new runs only; old hashes unchanged because old runs have no file |
| `OutputRecord.model_version` | `None` for external records | No; documented |

### Schema / Migration Notes

All config changes are additive. Old runs have no `variants.json` and string variants in
their snapshot; every reader handles both. `schema-configs.md` gains the inline variant
section; `schema-outputs.md` gains `variants.json`; `schema-external-runner.md` documents
script `env` and `timeout`.

---

## API & Interface Design

### Config surface

```json
"variants": [
  "claude-standard",
  {"id": "claude-hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}},
  {"id": "sonnet-v2-prompt", "model": "claude-sonnet", "set": {"prompt": "assistant:v2"}}
]
```

```json
"test_subject_type": "external",
"test_subjects": [{"system_id": "asr", "protocol": "script",
                   "config": {"command": ["python", "scripts/asr.py"]}, "judges": [...]}],
"variants": [
  {"id": "whisper", "set": {"config.env.ENGINE": "whisper"}},
  {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet", "config.timeout": 600}}
]
```

### Validation messages (ValidatorStep, ERROR tier, before any call)

```
variants[1] "claude-hot": set "model_parameters.temprature": not a supported model parameter (did you mean "temperature"?)
variants[2] "x": set "config.endpoint": not a script setting (endpoint is an http setting)
variants[0] "a" and variants[3] "d" resolve to the same configuration
variants[1] "claude-hot": "agent" and "model" are mutually exclusive
variants[2] "sut-v2": "agent"/"model" are not allowed for external subjects
variants[1] "v2": set "prompt": prompt "assistant:v9" not found
variants[1] "v2": set "prompt" is not supported in autotune evals (autotune sets the prompt each iteration)
variants[1] "x": set "model_parameters.temperature": temperature must be a number
```

`model_parameters` override values are type-checked (P2): `temperature`, `top_p`,
`presence_penalty`, `frequency_penalty` numbers; `max_tokens`, `seed` integers; `timeout` a
positive number; `stop_sequences` a list of strings (booleans are not numbers).

The conversational step (not the validator) rejects inline variants, naming each:
`variants[1] "hot": inline variants are not supported in conversational evals - Use _models or agent keys as variants`.

All problems are reported together, in variant order.

### Run log

One INFO line per variant at the start of processing:
`variant claude-hot: agent claude-standard + model_parameters.temperature=0.9`.

### Commands

No new commands or options. `oneshot run`, `judge`, `report`, `compare`, `analyze` and gates
work unchanged on inline-variant runs.

### Interface Contracts

```python
def resolve_variants(
    eval_config: EvalConfig,
    agents: Dict[str, Any],
    prompt_exists: Callable[[str], bool],
) -> List[ResolvedVariant]: ...

def variant_ids_from_snapshot(run_dir: Path) -> List[str]: ...

class EvalConfig:
    def variant_ids(self) -> List[str]: ...
```

Also in `core/variants.py` (as built in P1, for P2/P3): `describe_variant(v) -> str` (the
run-log line; masks `headers`/`auth`/`env` values), `build_variants_snapshot(variants) -> dict`
(the `variants.json` document), `effective_config(v) -> dict` (the `resolved` view),
`prompt_ref_of(name) -> str` (`name` -> `name:latest`), `VARIANTS_SNAPSHOT_FILE`.
`LocalRunContext` skips `variants.json` (run-log warning) when variants do not resolve;
`ValidatorStep` then fails the run.

### Backward Compatibility

String-variant configs validate, resolve and execute as before. External string variants no
longer need a model entry (strictly more permissive). Script configs that set `env` or
`timeout` now have them applied (release-noted).

### Contracts Owned and Consumed

None — repo-scoped.

---

## Implementation Patterns & Conventions

### Naming Conventions

| Construct | Convention | Example |
|-----------|-----------|---------|
| Inline variant id | `^[A-Za-z0-9][A-Za-z0-9._:-]*$` | `sonnet-t0.9` |
| Override path | lower_snake segments joined by `.` | `model_parameters.temperature` |
| Snapshot file | `.config/variants.json` | |

### Error Handling Pattern

```python
class VariantConfigError(ConfigError):
    """All variant problems found, each naming the variant index, id and path."""
```

**Rules:**
- Collect every problem, then raise once; the validator logs each as an ERROR line.
- Messages never include override values for `headers`/`auth`/`env` (they may hold tokens);
  they name the path only.
- The processor calls the resolver again (cheap) rather than trusting a cached result, so
  `oneshot run` and a direct `ScenarioProcessorStep` call behave the same.

### Testing Pattern

Real tmp eval dirs and real contexts; patch only `ProviderFactory` (project convention).
Resolver tests are table-driven over valid and invalid `set` maps. One regression test captures
the exact request payloads and `results_raw.jsonl` of a string-variant external run before and
after the change (`tests/integration/test_string_variant_regression.py`; external records are
pinned except `model_version`, which ADR-3 makes `null`).

**Coverage expectations:** every rejection branch in `core/variants.py` has a test; script
`env`/`timeout` have subprocess tests with a fixture script that echoes its env.
**Mocking strategy:** `ProviderFactory` only; external subjects use real fixture scripts and
`httpx.MockTransport`.

---

## Security & Performance

### Security

| Concern | Mitigation |
|---------|-----------|
| Tokens in `headers`/`auth`/`env` overrides end up in `variants.json` | Same exposure as `eval_config.json` today (values are configured, not resolved); `provider_auth` is omitted from the resolved local view; error messages print paths, not values; docs repeat "reference secrets via env, never inline" |
| `config.command` / `config.env` overrides run arbitrary code | The eval config is already trusted code (it sets `command`); documented as such |
| Env leakage across variants | `env` is merged per subprocess from a copy; the parent `os.environ` is never mutated |

### Performance

| Concern | Target | Approach |
|---------|--------|---------|
| Resolution cost | Negligible (< 10 ms for 50 variants) | Pure in-memory work |
| Prompt rendering | One render per distinct prompt ref | Grouping in ADR-4 |
| External input building | One build per variant (was once per run) | Same cost as the existing per-variant `_stamp_variant` copy |

### Observability

- **Logs:** per-variant INFO line at processing start; validation errors as ERROR lines.
- **Metrics / Traces:** unchanged.

---

## Implementation Sequence

1. **Model + resolver** *(blocking)* — `VariantSpec`, `variant_ids()`, `core/variants.py`
   with path validation and resolution; unit tests.
2. **Validator + readers** *(depends on 1)* — validator uses the resolver; id-based
   duplicate/reference/gate checks; `variant_ids_from_snapshot`; every reader switched to ids.
3. **Execution** *(depends on 1)* — processor loops over resolved variants; per-variant prompt
   and external inputs; script `env`/`timeout`; conversational and autotune guards.
4. **Snapshot** *(depends on 1)* — `variants.json`, `config_hash`.
5. **Scaffolds, docs, e2e** *(depends on 2-4)*.

**Parallel work opportunities:** 2, 3 and 4 touch disjoint files once 1 lands, but they are
small enough to run in sequence on one branch (see approach).

**Known implementation risks:**
- `scenario_processor.py` mixes input building and execution in one long method; extracting
  the external builders must keep error messages and the `ConfigError` hints identical.
- Fixture snapshots under `tests/fixtures/eval_root/*/runs/*/.config/` must keep loading.
- `processor_type` in the manifest says `external_http` for script subjects (existing bug,
  noted, not fixed here unless trivially adjacent).
