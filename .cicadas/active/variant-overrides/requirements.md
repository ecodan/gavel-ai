# Requirements source: variant-overrides

Compiled 2026-12-13 from the Builder conversation that evaluated porting TeamEval's
"experiment studies" (`.cicadas/temp/20261201-053950-experiment-studies/`) and from an early
external user's findings (fixed in PR #10).

## Decision context

- TeamEval forked from gavel and moved from in-run variants to *studies*: one single-variant run
  per arm, linked by a manifest, with a comparability fingerprint, child processes, suffixed run
  ids, resume and a study report.
- Decision: **do not port studies.** Gavel already compares variants inside one run (variants,
  `execution.trials`, `run_stats.json` with paired permutation tests and Holm, `oneshot compare`,
  gates with exit 3). In-run variants give comparability by construction (same scenario snapshot,
  same judges) and interleaved execution (no time drift between arms). Most of the studies spec
  exists to recover those properties across independent runs.
- What *is* worth taking from studies: the arm `set:` syntax — dotted-path overrides on a base
  config, validated against declared fields, with locked prefixes and rejection of arms that
  resolve to identical configs (studies tech design ADR-2, brief FR-2).

## Problems to solve

1. **Combinatorics for local subjects.** A variant must be a named agent in `agents.json`.
   Three models x two temperatures means six hand-written agents that must be kept in step.
2. **External subjects cannot vary.** For `test_subject_type: "external"`, a variant is only a
   label. It cannot change the endpoint, script command/args, env, or anything in
   `test_subjects[0].config`. The current workaround (c561513) stamps `variant_id` into request
   metadata, so the subject's own code must switch on it. The early user had to run one eval per
   engine before that; even now, comparing two builds/endpoints of a subject needs custom
   dispatch code in the subject.

## Desired capability

A variant can be either the existing string (agent name, or label for external subjects) or an
inline object with an id, an optional base agent, and a `set` map of dotted paths to values:

```json
"variants": [
  "claude-standard",
  {"id": "claude-hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}},
  {"id": "sut-v2", "set": {"test_subjects[0].config.endpoint": "http://localhost:8081"}}
]
```

(Exact path grammar is a tech-design decision; the example is illustrative.)

## Requirements gathered

- Plain string variants keep working unchanged (backward compatible configs and run artifacts).
- Overrides are validated before any model/subject call: unknown paths are rejected (including
  misspelt keys under models that otherwise allow extra keys), locked areas are rejected, and two
  variants that resolve to identical effective configs are rejected. Errors name the variant and
  the path.
- Locked (not overridable per variant): scenarios, judges, stats, gates, error policy, and other
  run-level settings — anything that would make the in-run comparison unfair or the run
  ill-defined.
- The run stays self-contained: the resolved per-variant config is recorded in the run's
  `.config/` snapshot so re-judging, reporting and comparing a past run do not depend on the live
  config.
- Variant identity rules stay as they are: `variant_id` is the configured key (the `id` for
  inline variants); duplicates are rejected; `model_version` stays separate.
- Works for both external transports (http and script). Request metadata keeps carrying
  `variant_id`.
- Gates (`GateRule.variant`) and `stats.reference_variant` refer to variants by id, as today.
- Docs: config schema, skill references, release notes.

## Explicitly not wanted

- Studies / multi-run orchestration, child processes, run-id suffixes, study manifests.
- Cartesian grid syntax (list variants explicitly).
- Varying scenarios or judges per variant.
- Per-variant resume/rerun (noted as a possible later need; conflicts with append-once
  `results_raw.jsonl`).

## Candidate follow-on (from the same analysis, may be folded in or deferred)

- Hard comparability checks in `oneshot compare`: refuse by default when the scenario set or a
  judge `config_hash` differs, with an explicit flag to downgrade to a warning. Today
  `compare_runs` pairs on shared scenarios and only warns on judge change.
