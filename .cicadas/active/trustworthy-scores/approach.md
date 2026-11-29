---
summary: "Five partitions. P1 feat/scoring-foundations (record identity, trials, ModelSettings fix with agent-level merge, judge-config preparation and preflight, one metric function, label normalization, judge_specs.json, idempotent persistence of every judge kind, ScoreTable loader, report built from the run directory) runs in parallel with P4 feat/scorer-library (six scorers, python plugin judge, entry points, `gavel judges list`). Once P1 merges, P2 feat/run-statistics (stats.py, run_stats.json, analyze/run tables, report CIs and variant comparison) and P5 feat/ml-metrics (averaging, extra metrics, per-class/confusion matrix, probability metrics, report partial) run in parallel. P3 feat/compare-and-gates (baselines incl. path baselines, compare command and artifacts, gates, GateStep, exit 3, docs sweep, version bump) goes last, after P2, P4 and P5. P1 and P4 share no code: they meet on three documented conventions. One initiative PR to master at the end."
phase: "approach"
when_to_load:
  - "When starting registered feature branches or reviewing partition scope, sequencing, and dependencies."
  - "When deciding what work can proceed in parallel and what must wait."
depends_on:
  - "prd.md"
  - "ux.md"
  - "tech-design.md"
modules:
  - "core/steps, core (new stats/compare/gates modules), judges, models, providers, reporters, cli"
index:
  strategy: "## Strategy"
  partitions: "## Partitions (Feature Branches)"
  sequencing: "## Sequencing"
  migrations_compat: "## Migrations & Compat"
  risks: "## Risks & Mitigations"
  alternatives: "## Alternatives Considered"
next_section: "Done — awaiting Builder review"
---

# Approach: trustworthy-scores

## Strategy

The work is phased, with two parallel lanes per phase.

- **Phase A:**
  - **P1** fixes the data foundations every statistic depends on: identity, trials, persistence, and a single loader.
  - **P4** builds the scorer and plugin library at the same time. It lives almost entirely under `judges/` and plugs into the existing `JudgeExecutor` lane, so it needs nothing from P1 at runtime. The two branches never call each other's new code. They meet on three conventions from tech-design, which each side implements and tests independently: the reserved config keys `_gavel_eval_dir` / `field_mapping` (ADR-6), the class attributes `kind` / `needs_model` / `default_threshold` read with `getattr` and a default (ADR-5), and the optional `preflight(scenarios)` method (ADR-5).
- **Phase B** (after P1 merges):
  - **P2** builds statistics on top of the ScoreTable.
  - **P5** extends deterministic metrics; it touches `deterministic_metric.py` and a new report partial.
- **Phase C** (after P2, P4 and P5 have merged): **P3** delivers compare and gates, which consume `RunStats`. P3 also does the cross-cutting docs sweep (CLI reference, skill references, CLAUDE.md conventions), the release notes and the version bump. Those describe scorers and ML metrics too, which is why P3 waits for all three.

Each partition updates the schema docs it changes (`docs/specs/schema-configs.md`, `schema-outputs.md`) as part of Reflect, so the docs never lag the code by more than one partition.

Lifecycle: **initiative PR only.** Feature branches merge directly into `initiative/trustworthy-scores`, and one PR goes from the initiative branch to `master`.

---

## Partitions (Feature Branches)

### Partition 1: Scoring foundations → `feat/scoring-foundations`

**Modules**:
- `providers/factory.py`
- `core/steps/scenario_processor.py`, `judge_runner.py`, `report_runner.py`, `validator.py`, `autotune_iteration_step.py`
- `judges/judge_executor.py`, `judges/base.py` (ClassVars only), `judges/deepeval_judge.py` (`default_threshold` only)
- `judges/deterministic_metric.py` (`compute_population_metric`, label normalization, `METRIC_DIRECTION`, `kind`)
- `models/config.py` (`ExecutionConfig.trials`), `models/runtime.py`
- `core/score_table.py`, `core/judge_specs.py` (new)
- `reporters/report_input.py` (new), `reporters/oneshot_reporter.py`, `templates/oneshot.html` (macros, deterministic per-variant table, trial-safe details)
- `cli/commands/oneshot.py` (`_generate_report` only)
- `src/gavel_ai/__init__.py` (`__version__` from `importlib.metadata`)
- `tests/fixtures/eval_root/` (new fixture tree)

**Scope**: PRD FR-1.1–FR-1.10 and FR-2.1–FR-2.2; tech-design ADR-1, -2, -3, -8, -9, -10 and the preparation/injection/preflight parts of ADR-5 and ADR-6.

**Dependencies**: None. PRD Open Question 1 (variant identity) is resolved.

#### Artifact Type
library (plus existing `gavel oneshot run`/`judge`/`report` CLI behavior)

#### How to Run
- start: _(no persistent process)_ `uv run pytest -m "unit or integration" tests/`
- ready-check: _(n/a: no server)_
- teardown: _(n/a)_

#### Acceptance Criteria
- [x] With `model_parameters: {"temperature": 0.0, "max_tokens": 64}`, `ProviderFactory().create_agent(model_def)` returns an agent whose `model_settings` equals `{"temperature": 0.0, "max_tokens": 64}` (unit test).
- [x] An agent variant with `model_parameters: {"temperature": 0.2}` over a model with `{"temperature": 0.9, "max_tokens": 64}` reaches the processor as `{"temperature": 0.2, "max_tokens": 64}`.
- [x] An unsupported key (`model_parameters: {"foo": 1}`) produces exactly one WARNING log containing `"'foo'"`, and the key is not in `model_settings`.
- [x] `execution.trials: 3` with 4 scenarios × 2 variants produces 24 lines in `results_raw.jsonl` with `trial` ∈ {0, 1, 2}, and 24 entries in `results_judged.jsonl`, each with a `trial` field. An eval config with no `execution` block runs with one trial.
- [x] Two agent variants `a` and `b` that reference the same `_models` entry produce records with `variant_id` `"a"` and `"b"` (not the shared `model_version`), and each has `model_version` set.
- [x] `variants: ["a", "a"]`, and two judges with the same id, each fail validation with `ConfigError` before any model call.
- [x] An eval with an external judge (`protocol: "script"`, `tests/fixtures/scripts/judge_success.py`) has that judge's score in every `results_judged.jsonl` entry's `judges[]`, and its judge id appears in `report.html`.
- [x] Running `gavel oneshot judge --run <id>` twice leaves `results_judged.jsonl` with exactly one entry per raw record. A run marked with `gavel oneshot milestone` still has `is_milestone: true` in `manifest.json` after a re-judge.
- [x] `judge_specs.json` exists after `run` and after `judge`, and lists every judge with `kind`, `threshold`, `higher_is_better` and `config_hash`. Editing a judge's `config_ref` TOML and re-judging changes that judge's `config_hash`; changing only `api_key` does not.
- [x] With 2 variants and a `classifier` judge, where variant A always predicts correctly and variant B never does, `results_deterministic.json` contains two results with `population_score` 1.0 and 0.0 and `variant_id` set.
- [x] A `classifier` judge with predictions `["Yes", "no "]` against actuals `["yes", "No"]` reports accuracy 1.0, and the persisted samples carry the normalized labels.
- [x] `ClassifierMetric.compute()` and `RegressionMetric.compute()` obtain their score from `compute_population_metric()`; calling that function directly with the persisted samples returns the same `population_score`.
- [x] `manifest.json` contains `trials`, `gavel_version` equal to `importlib.metadata.version("gavel-ai")`, and `scenario_count` equal to the number of distinct scenario ids.
- [x] `load_score_table(run_dir)` on a fixture run produced **before** this initiative (no `trial` field, no `results_deterministic.json`, no `judge_specs.json`) returns rows with `trial == 0` and an empty `population` list, without raising. On a fixture whose `results_judged.jsonl` has duplicated entries it returns one row per (scenario, variant, judge) and logs a WARNING.
- [x] `ValidatorStep` fails with `ConfigError` before any model call when a non-external judge's constructor raises, when its type is not registered, or when its `preflight(scenarios)` raises. After validation, the `JudgeConfig` objects returned by `eval_config.read()` are unchanged.
- [x] `gavel oneshot report --run <id>` on a run with a `classifier` judge and an errored record writes a `report.html` that contains the deterministic table and the `skipped` note, as the report written by `run` does.
- [x] The existing suite passes: `uv run pytest` exits 0, including `tests/integration/test_autotune_workflow.py` and the conversational tests.

#### Implementation Steps
1. Spike on per-provider handling of unsupported `ModelSettings` keys; implement `to_model_settings`; pass `model_settings` in `create_agent`; merge agent-level `model_parameters` in `scenario_processor`.
2. Add `trial` and `model_version` to the runtime models; `ExecutionConfig.trials` with a `get_trials()` helper; validator checks for duplicate variants and judge ids and the trials-with-seed warning.
3. Change `_make_output_record` and `Executor(variant_id=…)` to take the variant key; loop trials per variant. Make `JudgeExecutor` trial-aware.
4. Extract `prepare_judge_configs()` from `JudgeRunnerStep.execute` (deep copies, `_gavel_eval_dir` and `field_mapping` injection for all judges, `preflight` hook); call it from the validator.
5. `deterministic_metric.py`: `compute_population_metric()`, label normalization, `METRIC_DIRECTION` for existing metrics, `kind`; run deterministic metrics per variant. Add the `kind` / `needs_model` / `default_threshold` ClassVars on `Judge` and `DeepEvalJudge`.
6. `core/judge_specs.py`: build from prepared configs, hash rules, read/write `judge_specs.json`, fallbacks.
7. `ReportRunnerStep`: trial-aware join; external judges into `judges[]`; whole-file atomic `results_judged.jsonl`; `results_deterministic.json`; `judge_specs.json`; manifest fields with milestone carry-over. Single-source `__version__`. Make the autotune join trial-aware.
8. `core/score_table.py` with the fixture eval root (one pre-initiative run, one with duplicates, one new-shaped with trials and deterministic).
9. `reporters/report_input.py` used by `ReportRunnerStep` and `oneshot report`; fold the duplicated summary tables into macros; deterministic table per variant; trial-safe details.
10. Update `schema-configs.md` (`trials`, reserved keys, validation rules) and `schema-outputs.md` (new fields, `results_deterministic.json`, `judge_specs.json`, `results_judged.jsonl` rewrite semantics).

---

### Partition 2: Run statistics → `feat/run-statistics`

**Modules**:
- `core/stats.py`, `core/run_stats.py` (new)
- `models/config.py` (`StatsConfig`)
- `core/steps/report_runner.py` (stats call only)
- `cli/commands/oneshot.py` (`analyze`, `run` summary)
- `reporters/report_input.py` (adds `RunStats`), `reporters/oneshot_reporter.py`, `templates/oneshot.html` (summary CI cells, `#comparison`, jump bar, other-trials block)

**Scope**: PRD FR-3.1–FR-3.10; tech-design ADR-4.

**Dependencies**: Requires Partition 1.

#### Artifact Type
library + cli

#### How to Run
- start: _(no persistent process)_ `uv run pytest tests/unit/core/test_stats.py tests/unit/core/test_run_stats.py tests/integration/test_run_statistics_e2e.py`
- ready-check: _(n/a)_
- teardown: _(n/a)_

#### Acceptance Criteria
- [ ] `stats.paired_permutation_pvalue` returns < 0.01 for 50 differences drawn with mean 0.1, sd 0.05, and exactly 1.0 for 30 zeros.
- [ ] `stats.bootstrap_mean_ci` on 40 identical values returns `(v, v)`; on a single value it returns `None`.
- [ ] For n ≤ 12, `paired_permutation_pvalue` is exact: for `d = [1, 1, 1, 1, 1]`, it returns 2/32 = 0.0625, computed as `#{|mean(σ·d)| ≥ |mean(d)|} / 2^n` (only σ = all-plus and all-minus qualify). Exact enumeration omits the Monte Carlo `+1` correction.
- [ ] `stats.holm_adjust([0.01, 0.04, 0.03])` returns `[0.03, 0.06, 0.06]`.
- [ ] `verdict(delta=-0.3, p_adj=0.001, n=40, higher_is_better=False, alpha=0.05, min_effect=0)` returns `"improved"`.
- [ ] Running the same fixture run twice through `load_or_compute_run_stats(..., write=True)` produces byte-identical `run_stats.json`. Calling it with a different `ci_level` than the one stored in the file recomputes instead of returning the stored result.
- [ ] For a fixture where one variant's records errored on 3 of 10 scenarios, `run_stats.json` has `variants[].n_errors == 3`, that variant's judge cells have `n_scenarios == 7`, and the mean equals the mean of the 7 scored scenarios.
- [ ] For a `classifier` judge, the `JudgeStats` row has `population: true`, `mean` equal to the persisted `population_score`, and a CI obtained by calling `compute_population_metric` on resampled scenarios (a test substitutes a counting wrapper and sees `population_bootstrap_samples` calls).
- [ ] After `gavel oneshot run` on a 2-variant mocked eval, `run_stats.json` exists, validates as `RunStats`, and contains one `PairedComparison` per (non-reference variant × judge).
- [ ] `gavel oneshot analyze --run <id>` stdout contains a `Scores` table with columns `Variant`, `Judge`, `n`, `Mean`, `Pass rate`, and exits 0; on a fixture run with 8 scenarios it prints the line beginning `Only 8 scenarios:`.
- [ ] `report.html` for a 2-variant run contains `id="comparison"` and a cell matching the regex `\[\d\.\d\d, \d\.\d\d\] · n \d+`. `gavel oneshot report --run <id>` regenerates a report with the same two properties.
- [ ] Statistics for a synthetic 1,000 scenarios × 3 variants × 3 per-record judges × 3 trials ScoreTable compute in < 5 s (timed test marked `slow`). <!-- NEEDS MANUAL REVIEW: hardware-dependent threshold -->
- [ ] A forced exception inside `compute_run_stats` during `oneshot run` logs an ERROR, omits `run_stats.json`, still writes `report.html` (bare means), and the run exits 0 (no gates configured).

#### Implementation Steps
1. `core/stats.py` (pure functions + `cell_rng`), with the full known-answer fixture suite, aiming at 100% coverage.
2. `StatsConfig` on `EvalConfig`; `core/run_stats.py` (`compute_run_stats`, `load_or_compute_run_stats`, atomic write).
3. Wire into `ReportRunnerStep` (after persisting, before rendering; failure-tolerant). `oneshot judge` gets it for free because it runs the same step.
4. CLI: append the Scores and Variant comparison tables to the `run` summary; add the Scores table and low-power note to `analyze`.
5. `build_report_input` loads or recomputes `RunStats`; reporter/template: CI cells, error counts, the `#comparison` section with verdict chips, the jump bar, `trials` in the header meta, the collapsed other-trials block.
6. Docs: `schema-configs.md` (`stats`), `schema-outputs.md` (`run_stats.json`).

---

### Partition 3: Compare & gates → `feat/compare-and-gates`

**Modules**:
- `core/baselines.py`, `core/compare.py`, `core/gates.py`, `core/steps/gate_step.py` (new)
- `core/steps/base.py` (`StepPhase.GATING`), `core/steps/validator.py` (gate checks), `core/workflows/oneshot.py`
- `models/config.py` (`GatesConfig`, `GateRule`)
- `cli/exit_codes.py` (new), `cli/commands/oneshot.py` (`compare`; `run` flags and exit code)
- `pyproject.toml` (version only)
- docs sweep: `docs/`, `src/gavel_ai/skill/gavel-skill/references/*`, `CLAUDE.md`, `README.md`, `release-notes.md`

**Scope**: PRD FR-4.1–FR-4.5 and FR-5.1–FR-5.7; tech-design ADR-7; UX flows 1–2.

**Dependencies**: Requires Partition 2 for code. Also waits for Partitions 4 and 5 to merge, because its e2e test, docs sweep and release notes cover scorers and ML metrics.

#### Artifact Type
cli

#### How to Run
- start: _(no persistent process)_ `uv run gavel oneshot compare --eval support-bot --baseline previous --eval-root tests/fixtures/eval_root` (the fixture tree P1 creates; P3 adds a regressed run to it)
- ready-check: _(n/a)_
- teardown: _(n/a)_

#### Acceptance Criteria
- [ ] `resolve_baseline(eval_dir, "milestone", cand)` returns the directory of the run with the greatest run id whose manifest has `is_milestone: true` and is not `cand`. `"previous"` returns the greatest run id sorting before `cand`, even when an older run's manifest `timestamp` is newer (re-judged). `"baselines/prod"` returns `eval_dir/baselines/prod` when that directory exists. A nonexistent id or path returns `None`.
- [ ] `gavel oneshot compare --baseline <path to a copied run directory outside runs/>` produces the same comparison rows as `--baseline <that run's id>`.
- [ ] `gavel oneshot compare --eval E --baseline milestone` with no milestone exits 1 and prints to stderr a panel containing `gavel oneshot milestone --run`.
- [ ] `gavel oneshot compare` on two fixture runs whose `correctness` per-scenario scores differ by -0.2 on 30 scenarios prints a row containing `▼ regressed`, and writes `compare_<baseline>.json` (validating as `CompareResult`) and `compare_<baseline>.md` (containing `| Variant | Judge |`). It exits 0.
- [ ] The same invocation with `--fail-on-regression` exits 3.
- [ ] Two runs with disjoint scenario sets make compare exit 1. Runs sharing 28 of 30 scenarios print the warning beginning `Scenario sets differ: comparing 28 shared scenarios`.
- [ ] Runs where judge `tone` has a different `criteria` print the warning `Judge 'tone' changed between runs`.
- [ ] A baseline fixture whose records use the model version as `variant_id` (pre-initiative shape) is compared against a candidate with one variant on that model: the rows are produced and the warning beginning `Baseline predates variant keys: matched` prints. With two candidate variants on that model, the variants are listed as unmatched and the output contains `re-run the baseline`.
- [ ] Runs where 2 scenarios errored only in the candidate print the warning beginning `2 scenarios errored in one run only`, and those comparisons have `n_excluded_errors == 2`.
- [ ] `compare --json` prints valid JSON to stdout (parseable by `json.loads`) and nothing else to stdout.
- [ ] `eval_config.gates.rules: [{"judge": "correctness", "min_mean": 0.99}]` on a mocked run scoring 0.5 makes `gavel oneshot run` exit 3. `gates.json` exists with a `"status": "fail"` row, and `report.html` and `run_stats.json` also exist.
- [ ] The same eval with `--no-gates` exits 0, and `gates.json` is not written.
- [ ] `gavel oneshot compare` with failing configured gates exits 3, includes a `gates` object in `compare_<baseline>.json`, and leaves the run's existing `gates.json` byte-identical.
- [ ] A `max_regression: 0.02` rule over a comparison with `p_value` 0.03 and `p_adjusted` 0.09 (delta -0.05) is `"fail"`: gates read the unadjusted p-value. With `p_value` 0.20 it is `"pass"`, and when the comparison's `mde` is 0.06 the result's `note` starts with `underpowered`.
- [ ] `gates.max_error_rate: 0.02` with a variant at 3 errors in 120 records yields a `"fail"` row for that variant and exit 3.
- [ ] `max_regression` rules with no milestone and `on_missing_baseline: "skip"` produce `"status": "skip"`, and the run exits 0. With `"fail"`, the run exits 3.
- [ ] A gate rule naming a judge or variant not in the config, with two conditions, with `judge: "*"` and `min_mean`, or with `min_pass_rate` on a judge that has no threshold, makes `gavel oneshot run` exit 1 before any model call (the mocked `ProviderFactory` is never invoked).
- [ ] An `eval_config.json` with a top-level `"gate"` key logs a WARNING containing `Did you mean 'gates'`. `"stats": {"ci_levle": 0.9}` fails validation.
- [ ] `GateRule` with an unknown field (`{"judge": "x", "min_mena": 0.8}`) fails validation (`extra="forbid"`).
- [ ] `--fail-under correctness=0.99` without config gates makes `run` exit 3; `--fail-under correctness` (malformed) exits 2 with a usage error.
- [ ] When `run_stats.json` is missing (stats failure forced), every configured gate is `"fail"` with reason containing `no statistics`, and the run exits 3.
- [ ] `docs/specs/schema-configs.md` documents `execution.trials`, `stats`, `gates`, and every new judge type; `schema-outputs.md` documents `run_stats.json`, `results_deterministic.json`, `compare_*.json`, `gates.json`. <!-- NEEDS MANUAL REVIEW: doc completeness -->

#### Implementation Steps
1. `core/baselines.py` (ids, paths, `milestone`, `previous`); `core/compare.py` (`compare_runs` over two ScoreTables using P2's paired functions; legacy variant mapping; compatibility checks; markdown renderer; atomic writes).
2. The `oneshot compare` command (table, top regressions, `--json`, `--top`).
3. `GatesConfig`/`GateRule` models; pure `core/gates.py`, including `parse_cli_rule`, the error-rate gate and the underpowered note.
4. `GateStep` + `StepPhase.GATING`; wire into `OneShotWorkflow.execute(gates_enabled, extra_rules)`; validator gate checks and the unknown-top-level-key warning.
5. `cli/exit_codes.py`; `run`/`compare` flags; Gates table and footers; exit 3.
6. An e2e integration test covering run → milestone → run → gate fail → compare.
7. Docs sweep: schema docs, CLI reference (`update_cli_reference.py`), skill references (`config-schema.md`, `judges-reference.md`, `cli-reference.md`), CLAUDE.md runtime conventions (including correcting the judge-criteria templating note per OQ-7), README feature list, a "Gating in CI" guide (committing or caching the baseline run directory), `release-notes.md` with every behavior change, version bump to 0.4.0.

---

### Partition 4: Scorer library & plugins → `feat/scorer-library`

**Modules**:
- `judges/_fields.py`, `judges/scorers/*`, `judges/python_judge.py` (new)
- `judges/judge_registry.py`, `judges/__init__.py`
- `core/steps/judge_runner.py` (one line: `JudgeRegistry._registry.get` → `JudgeRegistry.get_class`)
- `cli/commands/judges.py` (new), `cli/main.py` (register group)
- `pyproject.toml` (`jsonschema`, `numpy` runtime deps)

**Scope**: PRD FR-6.1–FR-6.2 and FR-7.1–FR-7.3; tech-design ADR-5, ADR-6 (loader/registry parts).

**Dependencies**: None (parallel with P1). Conventions shared with P1 (tech-design ADR-5, ADR-6): the injected `config["_gavel_eval_dir"]` and `config["field_mapping"]` keys; the `kind` / `needs_model` / `default_threshold` class attributes; the `preflight(scenarios)` method. P4 tests set the keys and call `preflight` directly. P4 does not import anything P1 adds, and P1 does not import anything P4 adds.

#### Artifact Type
library + cli

#### How to Run
- start: _(no persistent process)_ `uv run pytest tests/unit/judges/ && uv run gavel judges list`
- ready-check: _(n/a)_
- teardown: _(n/a)_

#### Acceptance Criteria
- [ ] `JudgeRegistry.create(JudgeConfig(name="em", type="exact_match"))` evaluated on output `" Paris "` with scenario `expected_output="paris"` returns score 1.0. With `config={"case_sensitive": true}` it returns 0.0.
- [ ] `contains` with `config={"values": ["refund", "credit"], "mode": "all"}` scores `"refund issued"` 0.0 and `"refund and credit"` 1.0.
- [ ] `regex` with `config={"pattern": "^\\d{3}-\\d{4}$", "match": "fullmatch"}` scores `"555-1234"` 1.0 and `"call 555-1234"` 0.0. An invalid pattern raises `ConfigError` at construction.
- [ ] `json_valid` with `config={"extract": true}` scores ```` "```json\n{\"a\": 1}\n```" ```` 1.0 and `"{a: 1}"` 0.0.
- [ ] `json_schema` with `schema_path: "schemas/order.json"` (relative to `_gavel_eval_dir`) scores a conforming object 1.0. A non-conforming one scores 0.0 with reasoning containing the first validation error's JSON path. `schema_path: "../../etc/passwd"` raises `ConfigError` mentioning the eval directory.
- [ ] `text_similarity` with `method: "token_f1"` scores `"the cat sat"` vs `"the cat sat"` 1.0 and vs `"dog"` 0.0. `method: "ratio"` returns a value strictly between 0 and 1 for a partial match.
- [ ] `ExactMatchScorer(...).preflight(scenarios)` raises `ConfigError` naming the scenario ids that have no expected value, and returns `None` when all have one. `RegexScorer` has no expected-value requirement and its `preflight` passes on the same scenarios. Called directly at evaluate time with no expected value, a scorer returns 0.0 with reasoning starting `"no expected value"` and does not raise.
- [ ] Expected-value order: with `expected_output="a"`, `expected="b"`, `expected_behavior="c"` the scorer uses `"a"`; with `config.expected_field: "metadata.gold"` it uses that field; with `field_mapping.expected_output` and no `expected_field` it uses the mapped field.
- [ ] `ExactMatchScorer.default_threshold == 1.0`, `TextSimilarityScorer.default_threshold is None`, and each scorer class has `kind == "scorer"` and `needs_model is False`.
- [ ] `type: "python"` with `callable: "judges/rules.py:score"`, where `score` returns `0.75`, yields `JudgeResult(score=0.75)`. An async function works too. A return of `1.5` raises `JudgeError` mentioning `[0, 1]`. A `callable` pointing outside the eval dir raises `ConfigError`.
- [ ] `type: "python"` with `callable: "plugin_pkg.judges:RulesJudge"` (a `Judge` subclass in a package the test writes to `tmp_path` and adds with `monkeypatch.syspath_prepend`) delegates `evaluate`.
- [ ] A test-installed entry point (via a monkeypatched `importlib.metadata.entry_points`) named `acme.always_one` is creatable by type and listed with its source. An entry point named `regex` (un-namespaced), one whose import raises, one that resolves to a non-`Judge` class, and two distributions offering `acme.dup` are each skipped with an ERROR log; every other type still creates normally. `JudgeRegistry.create` for `acme.dup` raises `JudgeError` naming both distributions.
- [ ] `gavel judges list` exits 0 and prints a table containing rows for `exact_match` (kind `scorer`), `python` (kind `plugin`), `classifier` (kind `deterministic`) and `deepeval.geval` (kind `llm`), in a fresh process that imports nothing but the CLI. With a rejected entry point present it also prints a `Rejected plugins` table with the reason. `--json` prints a JSON array whose items have a `status` field.
- [ ] Scorer throughput: 10,000 `exact_match` evaluations complete in < 10 s (`slow` marker). <!-- NEEDS MANUAL REVIEW: hardware-dependent threshold -->

#### Implementation Steps
1. `judges/_fields.py`: `resolve_path`, `resolve_expected` (`expected_field` → `field_mapping.expected_output` → `expected_output` → `expected` → `expected_behavior`), `extract_output_value` (`output_field`), `extract_json_block`.
2. The `Scorer` base (ClassVars, `needs_expected`, `preflight`); `text.py` (exact_match, contains, regex, text_similarity); `json_scorers.py` (json_valid, json_schema with a no-remote-ref registry and confinement).
3. Registry: `source` metadata, `get_class`, `describe`, lazy entry-point loading (namespacing, `Judge`-only, rejected record); register scorers and `python`; import `deterministic_metric` from `judges/__init__.py`; switch the one `_registry.get` call in `judge_runner.py` to `get_class`.
4. `PythonJudge`: file/module loading, confinement, function/class targets, sync/async, result coercion and range check.
5. `gavel judges list` (table and `--json`); register in `cli/main.py`.
6. `pyproject.toml`: `numpy>=1.26`, `jsonschema>=4.0` in runtime deps; `uv lock`.
7. Docs: the judge types table in `schema-configs.md`; a plugin authoring section (trust boundary note).

---

### Partition 5: Classical-ML metrics → `feat/ml-metrics`

**Modules**:
- `judges/deterministic_metric.py` (extends `compute_population_metric` and `METRIC_DIRECTION`; metric classes)
- `core/judge_specs.py` (`metric_params` for the new options only)
- `models/runtime.py` (`ClassifierDetails`; `PerSampleDeterministicResult.probability` population)
- `reporters/templates/_classifier_details.html` (new) + a one-line include in `oneshot.html`
- `reporters/oneshot_reporter.py` (pass details through)

**Scope**: PRD FR-8.1–FR-8.5.

**Dependencies**: Requires Partition 1 (per-variant results, persistence, `compute_population_metric`, `METRIC_DIRECTION`, `variant_id`). Runs in parallel with P2: every new metric is added inside `compute_population_metric`, which P2 already calls per resample, so new metrics get CIs and comparisons without P5 touching statistics code.

#### Artifact Type
library

#### How to Run
- start: _(no persistent process)_ `uv run pytest tests/unit/judges/test_deterministic_metrics_ml.py`
- ready-check: _(n/a)_
- teardown: _(n/a)_

#### Acceptance Criteria
- [ ] `ClassifierMetric` with `average: "macro"` and `report_metric: "f1"` on y_true `[a, a, b, c]`, y_pred `[a, b, b, c]` returns `f1_score(..., average="macro")` from sklearn (equal to 4 dp). The default `average` remains `weighted` (an existing test is unchanged).
- [ ] `report_metric` values `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa` each compute and equal the corresponding sklearn function on a fixture.
- [ ] Every classifier `DeterministicRunResult` has `details.labels`, `details.per_class[label]` with keys {precision, recall, f1, support}, and `details.confusion_matrix` as an n_labels × n_labels int matrix whose total equals the non-skipped sample count.
- [ ] With `probability_field: "confidence"`, `positive_label: "yes"` and `report_metric: "roc_auc"`, the result equals `roc_auc_score` on the fixture. Samples missing `confidence` get `skip_reason` containing `"probability"`.
- [ ] With multiclass dict probabilities `{"a": 0.7, "b": 0.2, "c": 0.1}`, `roc_auc` uses one-vs-rest and equals `roc_auc_score(..., multi_class="ovr")`.
- [ ] `RegressionMetric` defaults to `report_metric: "mean_absolute_error"`, and supports `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error`, `max_error`, each equal to sklearn.
- [ ] `METRIC_DIRECTION` has an entry for every key of `SKLEARN_METRIC_REGISTRY` (a unit test iterates the registry). All error/loss metrics map to `False`.
- [ ] For every new metric, `compute_population_metric(report_metric, y_true, y_pred, probabilities=…, params=spec.metric_params)` called with the persisted samples and the judge spec's `metric_params` returns the persisted `population_score`. This is the call the statistics layer makes.
- [ ] Labels in `details.labels` and the confusion matrix are the normalized labels (`"Yes"` and `"yes"` are one class).
- [ ] `report.html` for a classifier eval contains a `<details>` element with the text `Per-class & confusion matrix`. With 25 labels it contains `top 10 confusions` and no confusion-matrix table.

#### Implementation Steps
1. `average` config + new classifier metrics, added inside `compute_population_metric`; extend `SKLEARN_METRIC_REGISTRY` and `METRIC_DIRECTION`; record `average`, `beta`, `positive_label` in the judge spec's `metric_params`.
2. Compute and attach `ClassifierDetails` in `ClassifierMetric.compute()`.
3. `probability_field`/`positive_label` extraction → `PerSampleDeterministicResult.probability`; probability metrics (binary and OVR).
4. Regression extras and the corrected default.
5. The `_classifier_details.html` partial, the one-line include, and the reporter passthrough.
6. Docs: `ClassifierMetric`/`RegressionMetric` config tables in `schema-configs.md`.

---

## Sequencing

P1 and P4 start immediately and in parallel. P2 and P5 start after P1 merges into the initiative branch, and run in parallel. P3 starts after P2, P4 and P5 have all merged. Its code needs only P2, but its e2e test, docs sweep and release notes describe the whole initiative, and P4 and P5 are both small enough to finish before P2 does.

```mermaid
graph LR
    P1[P1 scoring-foundations] --> P2[P2 run-statistics]
    P1 --> P5[P5 ml-metrics]
    P2 --> P3[P3 compare-and-gates]
    P5 --> P3
    P4[P4 scorer-library] --> P3
```

### Partitions DAG

```yaml partitions
- name: feat/scoring-foundations
  modules: [providers, core/steps, core/score_table, core/judge_specs, judges/judge_executor, judges/base, judges/deterministic_metric, models, reporters, cli/commands/oneshot]
  depends_on: []

- name: feat/scorer-library
  modules: [judges/scorers, judges/python_judge, judges/_fields, judges/judge_registry, judges/__init__, cli/commands/judges, cli/main, pyproject]
  depends_on: []

- name: feat/run-statistics
  modules: [core/stats, core/run_stats, core/steps/report_runner, cli/commands/oneshot, reporters]
  depends_on: [feat/scoring-foundations]

- name: feat/ml-metrics
  modules: [judges/deterministic_metric, core/judge_specs, models/runtime, reporters/templates/_classifier_details]
  depends_on: [feat/scoring-foundations]

- name: feat/compare-and-gates
  modules: [core/compare, core/gates, core/baselines, core/steps/gate_step, core/steps/validator, core/workflows/oneshot, cli, docs, pyproject]
  depends_on: [feat/run-statistics, feat/scorer-library, feat/ml-metrics]
```

## Migrations & Compat

- **No data migrations.** All record fields are additive with defaults; all new artifacts are optional for readers. Pre-initiative runs load in `report`, `analyze` and `compare`, and `run_stats.json` is recomputed on demand without being written by `analyze`.
- **Deliberate behavior changes** (release notes, written in P3):
  1. `model_parameters` now apply to model calls in every workflow, with agent-level overrides merged (scores may shift; re-baseline milestones);
  2. `variant_id` is the configured variant key (OQ-1, resolved);
  3. deterministic metrics are per variant;
  4. classifier metrics use normalized labels, so they agree with the per-sample match column;
  5. the regression default metric is MAE;
  6. `results_judged.jsonl` is rewritten on each judge pass instead of appended to;
  7. new validation errors: duplicate variants, duplicate judge ids, unregistered judge types (previously a warning), scorers with scenarios that lack an expected value.
- **Cross-version compare:** a baseline from before ADR-2 has model versions as variant ids. Compare maps them to variant keys when each maps to exactly one candidate variant, with a warning; otherwise it lists them as unmatched and asks for the baseline to be re-run.
- **Baselines in CI:** `.gavel/` is gitignored, so a CI checkout has no runs. `--baseline` and `gates.baseline` accept a run directory path; the docs describe committing a copy of the milestone run or restoring it from a cache.
- **Version bump:** 0.3.0 → **0.4.0** (minor; behavior changes but no config breakage). The pyproject and `__init__.__version__` mismatch noted in `feature_gaps.md` (`0.1.0` vs `0.3.0`) is fixed in P1 by single-sourcing `__version__` from `importlib.metadata`, because P1 writes `gavel_version` into the manifest. P3 does the bump.

## Risks & Mitigations

| Risk | Mitigation |
|------|------------|
| P1 is large (ten requirements) and blocks P2/P5/P3 | Each P1 task lands green on its own, in dependency order. P4 runs in parallel, so wall-clock idle time stays low. Splitting P1 was considered (see Alternatives). OQ-6 and the full OQ-7 fix are kept out of it. |
| P1 and P4 both touch `judges/` | Disjoint files, with one exception. P1 edits `judge_executor.py`, `base.py`, `deepeval_judge.py` and `deterministic_metric.py`; P4 edits `judge_registry.py`, `__init__.py` and new files. The exception is one line in `core/steps/judge_runner.py` that P4 changes inside a block P1 moves into `prepare_judge_configs()`: whichever merges second re-applies it by hand. Both also add sections to `schema-configs.md`. Semantic intent check at branch start. |
| P1 and P4 implement a convention differently (attribute names, injected keys, `preflight` signature) | The conventions are written once, in tech-design ADR-5 and ADR-6. P4's e2e test (task 30) runs after rebasing on the merged P1 and is the integration check. |
| P2 and P5 both touch `oneshot.html` / `oneshot_reporter.py` | P5 confines template work to a new partial plus a one-line include, and adds only a `details` passthrough in the reporter. Whichever merges second rebases; conflicts are expected to be trivial. |
| P5 adds metrics that P2's statistics cannot resample | Both go through `compute_population_metric` with `metric_params` from the judge spec (P1). P5's acceptance criteria call it the way P2 does. |
| P3 and P1 both touch `validator.py` | Sequential (P3 after P1 via P2); different functions (gate checks vs judge preflight). |
| The ModelSettings fix changes scores for all users, in every workflow | Release-note callout; a compare warning when `gavel_version` differs between runs; recommend re-baselining. P1 runs the conversational and autotune suites. |
| Statistical bugs produce confident wrong verdicts | Known-answer fixtures (P2 acceptance), 100% coverage on `stats.py`, direction tests, Code Review on P2 focused on statistics. |
| Autotune regressions from the record-shape changes | P1 acceptance requires `test_autotune_workflow.py` green; trial-aware autotune join. |
| A significance-based gate passes a real regression on a small suite | The underpowered note on the gate row (FR-5.7); gates use the unadjusted p-value; the CI guide states the scenario counts needed. |

## Alternatives Considered

- **Splitting P1 into "execution" (ModelSettings, identity, trials) and "persistence" (specs, judged-file rewrite, loaders, report builder).** Rejected: both halves edit `judge_runner.py` and `report_runner.py`, so they could only run in sequence, and P2 and P5 would wait for the second half either way. The split would add a merge without adding a parallel lane.
- **One partition per PRD gap (three partitions).** Rejected: "statistics" would bundle data-foundation fixes with stats math, creating a huge first branch and no parallelism. Splitting foundations out unblocks two lanes.
- **Scorers after statistics.** Rejected: scorers have no runtime dependency on the pipeline changes, so serializing them wastes a parallel lane.
- **Compare before statistics** (compare with raw means first, add significance later). Rejected: shipping a compare that says "regressed" for noise trains users to ignore it, which undermines the initiative's purpose.
- **Gates inside `compare` only** (no `run` integration). Rejected: the Architect journey needs `oneshot run` alone to gate CI. A separate compare step in every pipeline is avoidable glue.
