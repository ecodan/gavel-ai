---
summary: "Ordered checklist for variant-overrides: P1 resolver/validation/readers/snapshot with a string-variant regression test (tasks 1-9), P2 per-variant execution, script env/timeout and workflow guards (10-17), P3 scaffolds, docs and release notes, a CLI-level QA acceptance suite and a live QA runbook (20-27), then the initiative PR to master."
phase: "tasks"
when_to_load:
  - "When selecting the next implementation task or reviewing completion state."
depends_on:
  - "technical-brief.md"
  - "tech-design.md"
  - "approach.md"
modules:
  - "src/gavel_ai/core/variants.py"
  - "src/gavel_ai/core/steps/scenario_processor.py"
  - "src/gavel_ai/core/steps/validator.py"
index:
  partition_one: "## Partition: feat/variant-resolver"
  partition_two: "## Partition: feat/variant-execution"
  partition_three: "## Partition: feat/variant-scaffolds-docs"
  initiative_boundary: "## Initiative Boundary"
next_section: "## Partition: feat/variant-resolver"
---

# Tasks: Variant Overrides

## Partition: feat/variant-resolver

- [x] Add the string-variant regression test first: capture external http and script request payloads and `results_raw.jsonl` fields (minus timestamps/timings) for a string-variant run, and a local run's model settings and rendered prompts via a patched `ProviderFactory` (FR-3, FR-4) <!-- id: 1 -->
- [x] `VariantSpec` (`overrides` aliased `set`, `extra="forbid"`, `serialize_by_alias`), `variants: List[Union[str, VariantSpec]]`, `EvalConfig.variant_ids()`, inline id charset (FR-1, ADR-7) <!-- id: 2 -->
- [x] `core/variants.py`: local and external views, allowed paths per protocol, apply `set`, value validation (command list, timeout > 0, env strings, prompt exists), close-match suggestions (FR-2, ADR-1) <!-- id: 3 -->
- [x] `resolve_variants()`: string semantics identical to today (`_models` first, agent merge), inline base `agent`/`model`, external variants without a model, identical-variant rejection, `VariantConfigError` collecting all problems (FR-3, ADR-2, ADR-3) <!-- id: 4 -->
- [x] Unit tests for tasks 2-4: every acceptance and rejection case, table-driven <!-- id: 5 -->
- [x] `ValidatorStep` validates variants through the resolver; duplicates, `stats.reference_variant` and gate `variant` by id; seed warning from resolved parameters; autotune `prompt` override rejection (FR-2, FR-6) <!-- id: 6 -->
- [x] `variant_ids_from_snapshot()` replacing both `_snapshot_variants`; switch `report_runner`, `report_input`, `oneshot.py` variant order to `variant_ids()`; test stats/compare/report on a snapshot with inline variants and on existing fixtures (FR-5, ADR-6) <!-- id: 7 -->
- [x] Snapshot `.config/variants.json` (configured values, `provider_auth` omitted) and include it in `config_hash`; tests (FR-5) <!-- id: 8 -->
- [x] Reflect; full suite green; ruff; mypy shows no new errors <!-- id: 9 -->

## Partition: feat/variant-execution

- [x] Extract the http and script input builders into functions of a resolved config, keeping `ConfigError` texts (FR-4, ADR-5) <!-- id: 10 -->
- [x] `ScenarioProcessorStep` loops over `ResolvedVariant`s: local uses the variant's `model_def` and `prompt_ref`; external builds inputs from the variant's config with `custom_config` = variant config; `model_version` null for external; `context.model_variant` joins ids; per-variant INFO line (FR-3, FR-4, ADR-3) <!-- id: 11 -->
- [x] Render prompts once per distinct `prompt_ref` with placeholder validation per ref (ADR-4) <!-- id: 12 -->
- [x] `ScriptSystemInput.env`; `_run_subprocess` merges it over `os.environ`; per-variant `ProcessorConfig.timeout_seconds` from `config.timeout` (FR-4, ADR-5) <!-- id: 13 -->
- [x] Conversational step rejects inline variants with a named error (FR-6) <!-- id: 14 -->
- [x] Tests: local model/temperature/prompt variants; external script `env` variants with an env-echo fixture; external http endpoint variants; label-only external variants; script timeout; P1 regression test unchanged and green <!-- id: 15 -->
- [x] Update tests that asserted the removed external-variant model requirement, noting each in Reflect <!-- id: 16 -->
- [x] Reflect; full suite green; ruff; mypy shows no new errors <!-- id: 17 -->

## Partition: feat/variant-scaffolds-docs

- [x] External scaffolds (`oneshot create --type external`) use a label variant and no longer depend on `agents.json` for execution; scaffold tests (FR-7) <!-- id: 20 -->
- [x] End-to-end: inline-variant run re-judged, reported and compared against a string-variant baseline, ids in all outputs (FR-5) <!-- id: 21 -->
- [x] Docs: `schema-configs.md` inline variants; `schema-outputs.md` `variants.json` and external `model_version`; `schema-external-runner.md` script `env`/`timeout`, drop `args`/`working_dir`; fix `TestSubject` error text (FR-7) <!-- id: 22 -->
- [ ] Skill: `SKILL.md` and `references/config-schema.md` inline variants, remove "`_models` keys only" claims; `cli-reference.md` if affected (FR-7) <!-- id: 23 -->
- [ ] `release-notes.md` Unreleased entry: inline variants with examples, and a **Behaviour changes** list (external `model_version: null`, external variants no longer need a model, script `config.env`/`config.timeout` honoured, `variants.json` in `config_hash`); `CLAUDE.md` runtime conventions; README feature line; run the `update-docs` skill as the final docs pass <!-- id: 24 -->
- [ ] QA acceptance suite `tests/integration/test_variant_overrides_acceptance.py`, driven through the real CLI (`CliRunner`, real tmp eval dirs, only `ProviderFactory` patched; external subjects as real fixture scripts and `httpx.MockTransport`). One test per brief Success Criterion, plus: string-variant backward compatibility (old fixture runs and old external scaffolds), every validation rejection reaching the CLI as exit 1 with the variant/path message and no run directory, secret redaction in `variants.json`, `config_hash` change on override change, gates and `stats.reference_variant` addressing inline ids, `--scenarios` combined with inline variants, and trials > 1 with inline variants <!-- id: 25 -->
- [ ] Live QA runbook `scripts/qa/variant_overrides_live.sh` (real provider keys from env, skipped when absent): local temperature + prompt-version variants; external script scaffold with two `env` variants; asserts exit codes and inspects `variants.json`, `run_stats.json` and the report. Run it and record the output summary in the PR <!-- id: 27 -->
- [ ] Reflect; Code Review; full suite green (unit + integration, run twice to catch flakes); ruff; mypy shows no new errors <!-- id: 26 -->

## Initiative Boundary

- [ ] Open PR: initiative/variant-overrides -> master and await merge approval before continuing <!-- id: 100 -->
