---
summary: "Make gavel-ai scores trustworthy enough to gate a release on. Adds repeated trials with cluster-bootstrap confidence intervals and paired significance tests between variants; a `compare` command plus config-driven gates that fail CI with a distinct exit code; and a broader scorer library (deterministic text/JSON scorers, a Python plugin path, entry-point discovery, fuller classical-ML metrics). Also fixes the pre-existing defects these features depend on: model_parameters never reach any model call, external-judge scores are never persisted, deterministic results never reach disk and are pooled across variants, classifier metrics are case-sensitive while per-sample matching is not, re-judging a run duplicates results_judged.jsonl and drops its milestone flag, and `oneshot report` renders from a poorer input than `oneshot run`."
phase: "clarify"
when_to_load:
  - "When defining or reviewing initiative goals, users, scope, success criteria, and risks."
  - "When validating that implementation still aligns with the intended problem and outcomes."
depends_on: []
modules:
  - "src/gavel_ai/core/steps (scenario_processor, judge_runner, report_runner)"
  - "src/gavel_ai/core (new stats, score_table, run_stats, compare, gates modules)"
  - "src/gavel_ai/judges (scorers, plugin loader, deterministic_metric)"
  - "src/gavel_ai/providers/factory.py"
  - "src/gavel_ai/cli/commands (oneshot, new judges command)"
  - "src/gavel_ai/reporters (oneshot reporter + templates)"
index:
  executive_summary: "## Executive Summary"
  project_classification: "## Project Classification"
  success_criteria: "## Success Criteria"
  user_journeys: "## User Journeys"
  scope: "## Scope"
  functional_requirements: "## Functional Requirements"
  non_functional_requirements: "## Non-Functional Requirements"
  open_questions: "## Open Questions"
  risk_mitigation: "## Risk Mitigation"
next_section: "Done — awaiting Builder review"
---

# PRD: trustworthy-scores

> Source: `.cicadas/feature_gaps.md` (copied to `requirements.md` in this folder), gaps 1–3.

## Progress

- [x] Executive Summary
- [x] Project Classification
- [x] Success Criteria
- [x] User Journeys
- [x] Scope & Phasing
- [x] Functional Requirements
- [x] Non-Functional Requirements
- [x] Open Questions
- [x] Risk Mitigation

## Executive Summary

Today gavel-ai produces scores, but nobody can tell whether a 0.82 vs 0.79 difference is real, and nothing stops a regressed prompt from shipping. This initiative makes gavel-ai scores **trustworthy enough to gate a release on**. It adds three things: statistical rigor (repeated trials, confidence intervals, paired significance tests), run comparison with CI gating, and a scorer library broad enough to cover common non-LLM checks and classical-ML evaluation.

### What Makes This Special

- **Statistics are the default, not an add-on.** Every score in the CLI, the report and `run_stats.json` carries `n`, a confidence interval, and (for variant pairs) a paired p-value. Most local eval tools show bare means.
- **The regression gate is first-class and offline.** `compare` and `gates` work on plain files in the run directory, so CI needs no server, database, or SaaS account. That fits the product's local-first, git-friendly positioning.
- **One score pipeline for every judge kind.** LLM judges, deterministic scorers, external judges, user Python plugins and sklearn population metrics all feed the same statistics, comparison and gating code.

## Project Classification

**Technical Type:** Developer Tool / Framework (Python library + CLI)
**Domain:** AI/ML evaluation
**Complexity:** High. It touches the run → judge → report pipeline end to end, adds on-disk artifacts and a new CLI exit-code contract, and gets statistical methods right or produces confidently wrong answers.
**Project Context:** Brownfield. Extends the existing `oneshot` workflow (`ValidatorStep → ScenarioProcessorStep → JudgeRunnerStep → ReportRunnerStep`), the `JudgeRegistry`, the `DeterministicMetric` family, and the Jinja2 `OneShotReporter`. Trials, statistics and gates apply to `oneshot` only. One fix is deliberately global: `ProviderFactory.create_agent` is shared by the oneshot prompt processor, the conversational processor and turn generator, the autotune tuning agent and the scenario generator, so the model-parameter fix (FR-1.1) changes behavior in all of them.

---

## Success Criteria

### User Success

A user achieves success when they can:

1. **Tell signal from noise.** For any two variants in a run, they see the score delta, its 95% CI and a p-value, and a verdict of improved / regressed / no significant change. Verified by the report's variant comparison section and `analyze` output.
2. **Block a regression in CI with no custom glue.** Adding a `gates` block to `eval_config.json` and running `gavel oneshot run` in CI fails the job (exit code 3) when a gate fails, and passes otherwise. Verified by an integration test with mocked LLM output.
3. **Score common checks without an LLM.** Exact match, substring, regex, JSON validity, JSON schema and text similarity are available by `type:` name. Custom Python scorers load from a file in the eval directory or from an installed package. Verified by `gavel judges list` and an e2e run.

### Technical Success

The system is successful when:

1. **One normalized score representation.** Every judge kind (LLM, scorer, external, plugin, deterministic population metric) is loadable from a run directory into a single long-form score table, which all statistics, comparison and gating code consumes.
2. **Reproducible statistics.** With the same seed and run artifacts, `run_stats.json` and compare output are byte-for-byte identical across invocations.
3. **Backward-compatible artifacts.** Runs produced before this initiative still load in `report`, `analyze` and `compare`, with `trial` defaulting to 0 and missing stats recomputed on demand.

### Measurable Outcomes

- A seeded known-difference fixture (two variants whose per-scenario scores differ by a known amount on 50 scenarios) yields p < 0.01. An identical-score fixture yields p ≥ 0.5 and a CI containing 0.
- Statistics for a 1,000-scenario × 3-variant × 3-judge × 3-trial run of per-record judges compute in under 5 s on a dev laptop (B = 2,000 bootstrap, 10,000 permutations). Population metrics, which recompute a metric per resample, add at most 3 s per (variant, metric) at that size.
- `gavel oneshot compare` on two 1,000-scenario runs completes in under 5 s.
- Every existing unit and integration test passes, and new modules reach ≥ 90% line coverage (`core/stats.py` targeted at 100%).

---

## User Journeys

### Journey 1: The Optimizer — "Is v3 of my prompt actually better?"

A prompt engineer has three candidate models and iterates on one prompt, running `gavel oneshot run` after every tweak. Today the report says v3 of the prompt scores 0.81 where v2 scored 0.78, and they ship v3 on gut feel, only to see quality wobble the next day because the difference was sampling noise. With this initiative they set `execution.trials: 3`. Within a run, the report shows `0.81 [0.77, 0.85]` vs `0.78 [0.74, 0.82]` for two models, and the variant comparison says "no significant change (p = 0.21)". For the prompt change they run `gavel oneshot compare --baseline previous`, which pairs the v3 run with the v2 run scenario by scenario and gives the same verdict. Instead of shipping, they add twenty harder scenarios and re-run both, and this time the comparison flags a significant +0.06 with a CI that excludes zero.

(Variants in a run are models or agents. All variants share the test subject's one prompt template today; an agent's own `prompt` is not used. Prompt versions are therefore compared across runs. See Open Question 6.) They also notice a "flaky" count: four scenarios flip pass/fail across trials, which points them at ambiguous instructions in the prompt.

**Requirements Revealed:** repeated trials, per-score confidence intervals, paired variant comparison with verdicts (within a run and across runs), flakiness measurement, report rendering of CIs.

---

### Journey 2: The Architect — "Don't let a model upgrade regress production quality"

An AI evaluation engineer owns a suite of 600 scenarios that runs in CI on every PR touching prompts or model config. They mark the current production run as a milestone and make that run directory available to CI (run directories live under `.gavel/`, which is gitignored, so they commit a copy under `baselines/` and point `gates.baseline` at it). They add a `gates` block requiring `correctness` mean ≥ 0.80 and no statistically significant drop larger than 0.02 on any judge versus the milestone baseline. When a teammate's PR swaps to a cheaper model, `gavel oneshot run` prints a gate table with `correctness: FAIL (-0.05, p = 0.003)` and exits 3. The CI job turns red, and the job artifact `compare_<baseline>.md` lists the ten scenarios that regressed most. The teammate pastes that markdown into the PR, the team agrees to keep the old model for that path, and nobody had to write a script.

**Requirements Revealed:** milestone/baseline resolution, a baseline given as a path (for CI checkouts that have no run history), compare command, per-scenario regression diffs, absolute and regression gates, distinct CI exit code, markdown output for PR comments, compatibility warnings when scenarios or judges differ between runs.

---

### Journey 3: The ML Engineer — "Evaluate my classifier like a classifier"

A data scientist uses gavel to evaluate an LLM-based intent classifier with 12 labels, plus a JSON-output extraction step. Today they get one weighted-F1 number and have to export results to a notebook to see which classes fail. With this initiative the report shows per-class precision, recall and F1, a confusion matrix, and macro F1 with a confidence interval. Because the model also emits a confidence field, they get ROC-AUC and a Brier score too. For the extraction step they add a `json_schema` scorer pointing at `schemas/order.json` and a `python` plugin judge that checks business rules (`judges/order_rules.py:score`) without writing a package. Comparing two classifier versions highlights that macro-F1 improved but the `refund` class recall regressed.

**Requirements Revealed:** per-class breakdown and confusion matrix, averaging modes, probability-based metrics, CIs on population metrics, metric direction awareness (lower-is-better for MAE), JSON schema scorer, Python plugin judges loaded from the eval directory, judge discovery.

---

### Journey 4: The Platform Team — "Ship our house scorers once, use them everywhere"

A platform team maintains an internal package with company-specific scorers (PII leakage, brand-voice regexes). They want every product team's gavel eval to use them by name without copying files. They register the scorers under the `gavel_ai.judges` entry-point group. Product teams `uv add` the package, reference `type: "acme.pii_leak"` in their judge config, and `gavel judges list` shows the scorer with its source package. Name collisions with built-ins fail loudly at startup, not silently mid-run.

**Requirements Revealed:** entry-point plugin discovery, namespaced judge types, collision detection, judge listing with provenance.

---

### Journey Requirements Summary

| User Type | Key Requirements |
|-----------|-----------------|
| **Optimizer** | trials, CIs, paired variant comparison, flakiness, report rendering |
| **Architect** | baseline resolution, compare, regression diffs, gates, exit code 3, markdown export, compatibility warnings |
| **ML Engineer** | per-class metrics, confusion matrix, averaging, probabilistic metrics, metric direction, JSON schema scorer, Python plugins |
| **Platform Team** | entry-point plugins, namespaced types, collision detection, `judges list` |

---

## Scope

### MVP — Minimum Viable Product (v1)

**Core Deliverables:**
- **Foundations (prerequisite fixes):** `model_parameters` applied to model calls (agent-level overrides merged); external judge results persisted into `results_judged.jsonl`; deterministic results persisted to `results_deterministic.json`, computed per variant, with labels normalized the same way for the metric as for per-sample matching; unambiguous variant identity on records (see Open Question 1); re-judging a run is idempotent and keeps its milestone flag; the judges actually used are recorded in `judge_specs.json`; `oneshot report` renders from the same input as `oneshot run`.
- **Trials:** `execution.trials` (default 1), with a `trial` index on raw and judged records.
- **Statistics:** cluster-bootstrap CIs on mean, pass rate and population metrics; paired permutation tests between variants with Holm adjustment; flake rate; per-variant error counts; a low-power note with an approximate minimum detectable effect; persisted `run_stats.json`; surfaced in `oneshot analyze` and the HTML report.
- **Compare:** `gavel oneshot compare` against a run id, a run directory path, the latest milestone, or the previous run. Terminal table, `compare_<baseline>.json` and `compare_<baseline>.md`. Per-scenario top regressions. Compatibility warnings.
- **Gates:** a `gates` config block (absolute and regression rules, plus a maximum SUT error rate), evaluated at the end of `oneshot run` and by `compare`. `--fail-on-regression` and `--fail-under` CLI flags. Exit code 3 on gate failure. `gates.json` artifact.
- **Scorers:** `exact_match`, `contains`, `regex`, `json_valid`, `json_schema`, `text_similarity` (`ratio`, `token_f1`).
- **Plugins:** `type: "python"` judges loaded from the eval directory or an importable module; the `gavel_ai.judges` entry-point group; the `gavel judges list` command.
- **ML metrics:** classifier averaging modes, precision, recall, balanced accuracy, MCC, Cohen's kappa, per-class report and confusion matrix; ROC-AUC, log-loss and Brier via `probability_field`; extra regression metrics (RMSE, median AE, MAPE, max error); a metric-direction registry.
- **Docs:** `schema-configs.md`, `schema-outputs.md`, the CLI reference, the gavel skill references, and CLAUDE.md runtime conventions updated.

**Quality Gates:**
- All existing tests pass. New code meets ≥ 90% line coverage, with `core/stats.py` at 100%.
- Statistical correctness fixtures (known-difference, no-difference, all-identical, n = 1, n = 2) pass.
- An e2e integration test proves `run` → `compare` → gate-fail exit code 3 with mocked LLM output.

### Growth Features (Post-MVP)

**v2: Richer comparison & ML**
- HTML compare report (MVP ships terminal, JSON and markdown).
- Ranking metrics (NDCG@k, MRR, recall@k) as a `ranking` deterministic type.
- Calibration: ECE and reliability diagram.
- Embedding similarity, BLEU and ROUGE scorers.
- Sample-size planning ("you need ~N scenarios to detect a 0.03 change"). MVP only reports the approximate minimum detectable effect of the run you have.
- A compact, committable baseline export (MVP uses a copy of the run directory).
- Custom population metrics from plugins (MVP entry points register per-record judges only).

**v3: Cross-workflow**
- Trials, statistics and gates for conversational and autotune workflows (autotune convergence on CI overlap instead of raw deltas).
- Statistics-aware autotune stopping.

### Vision (Future)

- Sequential testing / early stopping ("stop running trials once the verdict is certain").
- Cost-aware gating (quality-per-dollar gates), which depends on gap 6 cost tracking.

---

## Functional Requirements

### 1. Foundations (prerequisite fixes)

**FR-1.1:** Model parameters configured in `agents.json` MUST be applied to every model call made through `ProviderFactory.create_agent`.
- Today `create_agent` builds `Agent(model=..., output_type=...)` with no settings, and `ScenarioProcessorStep` uses the `_models` entry as-is, so an agent variant's own `model_parameters` are dropped as well. Both are fixed: the agent's `model_parameters` are merged over the model's (agent wins per key) before the call.
- The fix is in the shared factory, so it also takes effect in the conversational workflow, the autotune tuning agent and scenario generation. LLM judges build their own DeepEval model and are not affected.
- Supported keys map to pydantic-ai `ModelSettings` (`temperature`, `max_tokens`, `top_p`, `seed`, `presence_penalty`, `frequency_penalty`, `stop_sequences`, `timeout`; verified against the installed pydantic-ai 1.39.0). Unknown keys log one WARNING per (model, key) naming the key and are not sent.
- Acceptance: a unit test asserts the agent is constructed with the configured settings and that an agent-level value overrides the model-level one. An e2e test with a recording fake model sees `temperature=0.0`.

**FR-1.2:** Results from externally delegated judges (`JudgeConfig.protocol` set) MUST be written into `results_judged.jsonl` alongside LLM judge results for the same record, and MUST appear in the HTML report.
- Acceptance: an e2e test with the `judge_success.py` fixture shows the external judge's score in `results_judged.jsonl` and the report.

**FR-1.3:** Deterministic metric results (`DeterministicRunResult`, including per-sample predictions/actuals) MUST be persisted to `runs/<id>/results_deterministic.json` so that later commands (`report`, `analyze`, `compare`) can use them without re-running.

**FR-1.4:** Each raw and judged record MUST carry an unambiguous variant identity, so that two configured variants never collide in joins or comparisons, even when they use the same underlying model. (Mechanism: see Open Question 1 and tech-design ADR-2.)

**FR-1.5:** Deterministic metrics MUST be computed **per variant**. Today `JudgeRunnerStep` feeds every record from every variant into a single metric instance, so with two variants the reported accuracy is a blend of both. Results are keyed `(variant_id, metric_name)` in `results_deterministic.json` and the report.
- Acceptance: with two variants where one is always right and one always wrong, accuracy is reported as 1.0 and 0.0 respectively, not 0.5.

**FR-1.6:** Classifier metrics MUST normalize labels (strip, lowercase) before computing the population metric. Today the per-sample `match` flag compares case-insensitively, but sklearn receives the raw strings, so a prediction of `"Yes"` against an actual `"yes"` is a match in the sample table and a miss in the reported accuracy. The normalized label is what is persisted and what a confusion matrix shows.
- Acceptance: predictions `["Yes", "no "]` against actuals `["yes", "No"]` report accuracy 1.0.

**FR-1.7:** `gavel oneshot judge` on a run that was already judged MUST replace that run's judged results, not add to them, and MUST keep the run's milestone fields.
- Today `results_judged.jsonl` is opened in append mode, so a re-judge leaves two entries per record (the old judges' scores next to the new ones), and the manifest is rebuilt from scratch, which drops `is_milestone`, `milestone_comment` and `milestone_timestamp`.
- Acceptance: judging the same run twice leaves `results_judged.jsonl` with one entry per raw record, and a run marked as a milestone is still a milestone afterwards.

**FR-1.8:** Each judged run MUST record the judges that actually scored it in `runs/<id>/judge_specs.json`: judge id, type, kind, effective threshold, direction, metric parameters, and a hash of the resolved configuration.
- The run's `.config/` snapshot is not sufficient. `oneshot judge` scores with the *current* eval config, and judge TOML (`config_ref`) and Markdown (`markdown_path`) files are not snapshotted.
- Readers fall back to the snapshot, then the current config, for runs that predate this file, and say so in a warning.

**FR-1.9:** `gavel oneshot report` MUST render the same report as the one written at the end of `oneshot run` for the same run. Today it builds its input from `results_judged.jsonl` alone and loses deterministic results, error handling and timing. Both paths MUST build their input from the run directory through one function.

**FR-1.10:** Config validation MUST reject, at run start: duplicate entries in `variants`; two judges that resolve to the same judge id (judges are pooled across all `test_subjects`; an external judge's id is its `system_id` when set, else its `name`); `stats.reference_variant` naming a variant that is not configured; and judge `criteria` / `evaluation_steps` placeholders whose value differs across scenarios (today they are rendered once from the first scenario; the error tells the author to use `field_mapping`).

### 2. Trials

**FR-2.1:** `eval_config.execution.trials` (integer, 1–100, default 1) MUST cause every (variant, scenario) pair to execute `trials` times.
- `OutputRecord`, judged records and evaluation results gain `trial: int` (0-based, default 0 for backward compatibility).
- Judging runs once per trial record.
- `execution` is optional in `eval_config.json`; an absent block means `trials: 1`.
- When `trials > 1` and the variant's merged `model_parameters` contain `seed`, validation logs a WARNING: a fixed provider seed makes trials near-identical, so they measure nothing.
- Acceptance: `trials: 3` with 4 scenarios and 2 variants produces 24 raw records with trial values {0, 1, 2}.

**FR-2.2:** The run summary and manifest MUST record `trials`, and the scenario count MUST stay the number of distinct scenarios, not records.

### 3. Statistics

**FR-3.1:** For each (variant, judge) the system MUST compute `n_scenarios`, `n_records`, mean, standard deviation, and a confidence interval at `stats.ci_level` (default 0.95), using a percentile bootstrap that resamples **scenarios** (trials stay clustered within their scenario).
- Records whose SUT call errored are excluded from scores, as the report does today, and are counted in `n_errors`. A judge-level error (an external judge that returned an error) is excluded the same way. A scenario with no scored trial drops out of that cell's `n_scenarios`.
- Excluding errors can flatter a variant that fails on hard scenarios. That is why error counts are always shown next to scores (FR-3.10), compare warns when the errored sets differ (FR-4.4), and gates can cap the error rate (FR-5.1).

**FR-3.2:** When a judge has a threshold, the system MUST compute pass rate (`score ≥ threshold`) with a CI computed the same way.

**FR-3.3:** For deterministic population metrics (accuracy, F1, MAE, …) the system MUST compute a bootstrap CI by recomputing the metric on scenario-resampled samples.

**FR-3.4:** When a run has ≥ 2 variants, the system MUST compute a paired comparison of each variant against the reference variant (`stats.reference_variant`, default `variants[0]`) for each judge. The comparison covers:
- scenarios present in both;
- per-scenario means across trials;
- mean delta, a bootstrap CI of the delta, and a two-sided paired sign-flip permutation p-value;
- Holm-adjusted p-values across the judges in that comparison;
- a verdict: `improved`, `regressed`, `no_significant_change`, or `insufficient_data` (fewer than 2 paired scenarios).
- Direction-aware: for lower-is-better metrics, a decrease counts as improved.

**FR-3.5:** When `trials > 1`, the system MUST report flake rate per (variant, judge): the share of scenarios whose pass/fail outcome differs across trials (thresholded judges only). It MUST also report mean within-scenario standard deviation.

**FR-3.6:** Statistics MUST be reproducible. The bootstrap and permutation RNG is seeded from `stats.seed` (default 0), and the seed is recorded in `run_stats.json`.

**FR-3.7:** Statistics MUST be persisted to `runs/<id>/run_stats.json` at the end of `oneshot run` and `oneshot judge`. When the file is missing (older runs), or was computed with different statistics settings than the current `stats` block, `analyze`, `report` and `compare` MUST recompute it from run artifacts. The file contains no wall-clock values, so that it is reproducible byte for byte.

**FR-3.8:** `gavel oneshot analyze` MUST print a score table (variant, judge, n, mean, CI, pass rate, flake rate) after the existing performance table. When `n_scenarios < stats.low_power_scenarios` (default 20) it MUST print a low-power note that includes the approximate minimum detectable effect (2.8 × the standard error of the paired difference when a comparison exists, else of the mean).

**FR-3.9:** The HTML report MUST show each summary score as mean with CI and n. It MUST add a "Variant comparison" section (delta, CI, adjusted p, verdict) when ≥ 2 variants exist. If statistics are unavailable the report still renders, with bare means as today.

**FR-3.10:** For each variant the system MUST report `n_records`, `n_errors` and the SUT error rate, in `run_stats.json`, the CLI Scores output and the report.

### 4. Compare

**FR-4.1:** `gavel oneshot compare --eval E [--run CANDIDATE] [--baseline BASELINE]` MUST compare two runs of the same eval.
- `--run` defaults to the latest run.
- `--baseline` accepts a run id, a path to a run directory (anything containing a path separator or naming an existing directory; relative paths resolve against the eval directory), `milestone` (the latest milestone run other than the candidate), or `previous` (the run immediately before the candidate). It defaults to `milestone`.
- "Latest" and "before" mean run-id order. Run ids are `run-YYYYMMDD-HHMMSS`, stamped at creation, so they sort by creation time. The manifest `timestamp` is not used for ordering because a re-judge rewrites it.
- A path baseline exists for CI: `.gavel/` is gitignored, so a fresh checkout has no run history. The directory needs `results_judged.jsonl` and `manifest.json`, plus `results_deterministic.json` and `judge_specs.json` when present.
- If no baseline resolves, it MUST exit 1 with a message naming how to set one (`gavel oneshot milestone --run …`).

**FR-4.2:** Compare MUST match variants by variant identity and judges by judge name. It MUST compute paired per-judge deltas exactly as FR-3.4, but across runs, and print a table with baseline mean [CI], candidate mean [CI], delta, delta CI, adjusted p, and verdict. Unmatched variants and judges are listed, not silently dropped.
- A baseline produced before variant ids became variant keys (FR-1.4) carries the model version as its variant id. When every baseline variant id equals the `model_version` of exactly one candidate variant, compare maps them and prints a warning naming the mapping. When the mapping is ambiguous it lists them as unmatched and says the baseline must be re-run.

**FR-4.3:** Compare MUST list, per (variant, judge), up to `--top N` (default 5) scenarios with the largest regression and the largest improvement, with both scores.

**FR-4.4:** Compare MUST warn (not fail) when:
- scenario sets differ (it reports the overlap count and compares only the intersection);
- a judge's configuration hash differs between runs ("judge 'x' changed between runs; deltas may reflect the judge, not the subject");
- trial counts differ;
- the two runs were produced by different gavel versions;
- scenarios errored in one run and not the other (it reports how many are excluded from each delta for that reason).

It MUST fail with exit 1 when the overlap is zero.

**FR-4.5:** Compare MUST write `runs/<candidate>/compare_<baseline>.json` (machine-readable) and `compare_<baseline>.md` (GitHub-flavored, PR-comment ready). `--json` prints the JSON to stdout instead of the table. When compare evaluates gates, their results are included in the compare JSON and markdown. Compare never writes `gates.json`, which belongs to `oneshot run`.

### 5. Gates

**FR-5.1:** `eval_config.gates` MUST support rules with fields `judge` (a judge id), optional `variant` (default: all), and exactly one condition:
- `min_mean`, `max_mean`, `min_ci_low`, `min_pass_rate` (absolute rules);
- `max_regression` (regression rule; fails when the score worsens by more than the value **and** the unadjusted p < `stats.alpha`, unless `require_significance: false`, in which case the point estimate alone decides). "Worsens" respects metric direction.
- `judge: "*"` is allowed only with `max_regression` and expands to every judge in the run. Absolute thresholds mean different things for different judges, so they must name one.
- Gates use the **unadjusted** p-value. A rule is a hypothesis the author fixed in advance, and its sensitivity must not drop because unrelated judges were added to the eval. The comparison table keeps showing Holm-adjusted p-values, and the gate row labels its p-value as unadjusted.
- `gates.max_error_rate` (optional, 0–1) fails any variant whose SUT error rate exceeds it. Scores exclude errored records, so without this a variant that crashes on hard scenarios could pass every score gate.

**FR-5.2:** `gates.baseline` (default `milestone`; same forms as `--baseline`, including a path) selects the baseline for regression rules during `oneshot run`. `gates.on_missing_baseline` (`skip` default, or `fail`) controls behavior when no baseline exists. `skip` prints a warning and leaves regression rules unevaluated, so the first CI run passes.

**FR-5.3:** Gates MUST be evaluated at the end of `oneshot run` (after artifacts are written) and by `oneshot compare`. Gate results are printed as a PASS/FAIL table. `oneshot run` writes them to `runs/<id>/gates.json`; `oneshot compare` puts them in its compare artifacts instead (FR-4.5).

**FR-5.4:** The process MUST exit with code **3** when any gate fails. Run artifacts are still fully written. Exit code 1 keeps its meaning (tool/config/run error). `--no-gates` disables evaluation.

**FR-5.5:** Ad hoc CLI gates MUST be available without config:
- `--fail-under JUDGE=VALUE` (repeatable; equivalent to `min_mean` on that judge for every variant) on `run` and `compare`;
- `--fail-on-regression` on `compare` (any significant regression on any judge fails).

**FR-5.6:** Gate config MUST be validated at run start (by `ValidatorStep`). It fails fast with exit 1 when a rule names a judge or variant that is not configured, sets zero or more than one condition, uses `*` with an absolute condition, or uses `min_pass_rate` on a judge with no threshold. Unknown fields inside `gates` and `stats` are errors, not ignored. An unknown top-level key in `eval_config.json` logs a WARNING with the closest known key, so that `"gate": {...}` cannot silently disable gating.

**FR-5.7:** When a `max_regression` rule passes but the comparison could not have detected a regression of that size (minimum detectable effect > the rule's value), the gate row MUST carry a note saying so. A small suite must not read as proof of no regression.

### 6. Scorer library

**FR-6.1:** The following judge types MUST be available and produce per-record scores in [0, 1] with human-readable reasoning:

| Type | Behavior |
|------|----------|
| `exact_match` | 1.0 when the output equals the expected value. Configurable `case_sensitive`, `strip`, `normalize_whitespace`. |
| `contains` | 1.0 when the output contains `any`/`all` of `values` (or the expected value). |
| `regex` | 1.0 when `pattern` matches (`search` default, or `fullmatch`). `must_match: false` inverts. |
| `json_valid` | 1.0 when the output parses as JSON. `extract: true` first pulls the first fenced/embedded JSON block. |
| `json_schema` | 1.0 when the output validates against `schema` (inline) or `schema_path` (relative to the eval dir). Reasoning lists up to 3 validation errors. |
| `text_similarity` | Continuous score using `method: ratio` (difflib sequence ratio) or `token_f1` (SQuAD-style token F1) against the expected value. |

- The expected value resolves in this order: `config.expected_field` dot path, `scenarios.field_mapping.expected_output`, then the scenario's `expected_output`, `expected`, `expected_behavior`. (GEval reads `expected` first; scorers prefer `expected_output` because it is the literal answer, and `expected_behavior` is usually prose.)
- A scorer that needs an expected value checks every scenario before any model call and fails with a `ConfigError` listing the scenarios that have none, as GEval judges already do. A missing expected value is an authoring error, and scoring it 0.0 would hide it inside the mean.
- Pass/fail uses the judge's `threshold` when set. Binary scorers default to a threshold of 1.0; `text_similarity` has no default threshold, so it reports a pass rate only when one is configured.
- `output_field` (optional dot path) scores a field of JSON output instead of the raw text.

**FR-6.2:** Scorers MUST run without network or LLM calls and MUST NOT require a `model`.

### 7. Plugins & discovery

**FR-7.1:** `type: "python"` judges MUST load a callable from `config.callable`. The value is either `"path/to/file.py:name"` (relative to the eval dir) or `"package.module:name"` (importable).
- The target may be a function `(scenario, output, config) -> float | JudgeResult | dict` (sync or async), or a `Judge` subclass.
- Load errors fail at run start (`ValidatorStep`) with a message naming the file/module and symbol.

**FR-7.2:** Installed packages MUST be able to register judge types via the `gavel_ai.judges` entry-point group (`type_name = "module:Class"`).
- Entry points register per-record judges (`Judge` subclasses). Population metrics from plugins are post-MVP: the statistics layer must be able to recompute a metric on resampled data, which needs a contract that does not exist yet.
- Entry-point types MUST contain a `.` namespace (e.g. `acme.pii_leak`), so a package can never shadow a built-in.
- A bad entry point MUST NOT break runs that do not use it. An un-namespaced name, a failed import, a non-`Judge` target, or two distributions registering the same type are each logged at ERROR, and the type is unavailable. A config that references such a type fails at run start with the reason (for a collision, naming both distributions). `gavel judges list` shows rejected entry points and why.

**FR-7.3:** `gavel judges list` MUST print every registered judge type with its kind (llm, scorer, deterministic, plugin) and its source (built-in or the distribution name).

### 8. Classical-ML metrics

**FR-8.1:** Classifier metrics MUST support:
- `average: weighted | macro | micro` (default `weighted`, preserving current behavior);
- report metrics `accuracy`, `f1`, `fbeta`, `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa`;
- always computing and persisting a per-class report (precision, recall, F1, support), a confusion matrix, and the label order, all on normalized labels (FR-1.6).

**FR-8.2:** When `probability_field` is configured, classifier metrics MUST additionally support `roc_auc`, `log_loss` and `brier`.
- Binary: requires `positive_label` and a scalar probability.
- Multiclass: a `{label: prob}` dict; `roc_auc` uses one-vs-rest.
- Samples with a missing or invalid probability are skipped with a skip reason.

**FR-8.3:** Regression metrics MUST add `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error` and `max_error`. The regression default `report_metric` MUST be `mean_absolute_error` (the current default of `accuracy` is invalid for regression).

**FR-8.4:** Every metric MUST declare direction (`higher_is_better`), and statistics, comparison and gates MUST respect it.

**FR-8.5:** The HTML report MUST render the per-class table and the confusion matrix for classifier metrics.

---

## Non-Functional Requirements

- **Performance:**
  - Statistics for 1,000 scenarios × 3 variants × 3 per-record judges × 3 trials compute in < 5 s (B = 2,000, 10,000 permutations, vectorized numpy). Each population metric adds ≤ 3 s per (variant, metric) at 1,000 resamples.
  - Compare of two such runs completes in < 5 s.
  - Trials add no per-record overhead beyond the extra model calls.
  - Scorers process ≥ 1,000 records/s.
- **Reliability:**
  - Statistics never crash a run. A statistics failure logs an ERROR and the run still completes with `run_stats.json` omitted. Gates that need missing statistics then fail closed (FAIL with reason), never open.
  - All new artifacts, and `results_judged.jsonl` (now rewritten whole on each judge pass), are written atomically (temp file + rename).
- **Security:**
  - `python` plugin judges and entry points execute arbitrary code. That is the same trust boundary as `protocol: "script"` SUTs, and it is documented as such. No sandbox is provided.
  - Plugin file paths resolve relative to the eval dir and are rejected if they escape it (reusing the path-confinement approach from the script processor).
  - Regex scorers compile patterns once and are documented as not protected against catastrophic backtracking from untrusted patterns. Patterns come from the eval author.
- **Maintainability:**
  - Statistics live in pure functions (`core/stats.py`) with no I/O.
  - One score-table loader feeds stats, compare and gates.
  - New code is fully type-hinted, uses the `create_logger()` convention, and passes `ruff`, `black` and `mypy` under the project's config.
  - Coverage: ≥ 90% on new modules, 100% on `core/stats.py`.

---

## Open Questions

All nine were resolved by the Builder, who accepted every recommendation. For 7, that means the P1 guard only (the per-record fix is a follow-up). For 6, prompt-version variants are out of scope.

1. **RESOLVED (Builder approved the recommendation). Variant identity.** `OutputRecord.variant_id` is currently the model's `model_version` (e.g. `claude-haiku-4-5-20251001`), not the variant's config name. Two agents on the same model collide in the existing `(scenario_id, variant_id)` joins today.
   - **Recommendation:** make `variant_id` the configured variant key (the string in `eval_config.variants`) and add a new `model_version` field.
   - This changes the value shown in reports and stored in new records. Old runs keep loading, and compare maps an old baseline's ids automatically when that is unambiguous (FR-4.2).
   - The alternative is to keep `variant_id` as-is and add a `variant_key` field. That avoids the visible change but leaves two "variant" fields forever.
2. **RESOLVED (Builder approved the recommendation). Gate exit code.** I recommend **3**. Click/Typer already use 2 for usage errors, and 1 means run/config error in this CLI. CI scripts can then tell "gavel broke" (1) from "quality gate failed" (3).
3. **RESOLVED (Builder approved the recommendation). Default baseline for `compare`.** I recommend `milestone`, falling back to an error that says how to create one. The alternative is `previous`, which is friendlier on day one but makes CI baselines drift with every run.
4. **RESOLVED (Builder approved the recommendation). Provider seed passthrough.** With FR-1.1, users can set `seed` in `model_parameters` (honored by providers that support it, e.g. OpenAI). Gavel will **not** auto-inject a seed per trial, because a fixed provider seed makes trials identical and defeats their purpose. `stats.seed` only seeds the statistics RNG. Confirm this split.
5. **RESOLVED (Builder approved the recommendation). Pre-existing duplicates.** There are three dot-path field resolvers today (`judge_runner._resolve_scenario_field`, `DeepEvalJudge._resolve_field`, `deterministic_metric._resolve_path`). New scorers get one shared resolver. Should P4 also migrate the existing three, or leave that as a follow-up? I recommend a follow-up, to keep P4's diff contained.
6. **RESOLVED (Builder approved the recommendation). Prompt versions as variants.** All variants in a run share `test_subjects[0].prompt_name`; an agent variant's `prompt` only labels its records. So two prompt versions cannot be compared inside one run, only across runs with `compare`. I recommend leaving this out of the initiative (it changes input rendering per variant) and logging it as the next gap. The alternative is to add it to P1, which makes P1 larger still.
7. **RESOLVED (Builder approved the recommendation). LLM judge criteria templating (pre-existing defect).** `JudgeRunnerStep` renders `{{key}}` placeholders in `criteria` and `evaluation_steps` once, with the *first* scenario's fields, and every record is then judged against that text. CLAUDE.md describes this as per-run substitution, but any eval whose criteria reference a per-scenario field is scored against scenario 1's value. I recommend a small guard in P1 (a validation ERROR when a criteria placeholder resolves to different values across scenarios, telling the author to use `field_mapping` instead) and a proper per-record fix as a follow-up. Resolved: guard in P1 (task 7), full fix deferred.
8. **RESOLVED (Builder approved the recommendation). Baseline availability in CI.** Recommended for MVP: `--baseline`/`gates.baseline` accept a run directory path, and the docs show committing a copy of the milestone run or restoring it from a CI cache. The alternative, a compact baseline export file, is cleaner to commit but is another format to maintain. Confirm path-only for MVP.
9. **RESOLVED (Builder approved the recommendation). Gate significance uses the unadjusted p-value (FR-5.1).** This makes gates stricter than the comparison table's verdict column: a row can read "no significant change" (adjusted) while its gate fails (unadjusted). I recommend it, with the gate row labelled. The alternative is adjusted everywhere, which is consistent but weakens every gate each time a judge is added.

---

## Risk Mitigation

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Statistically wrong results (wrong resampling unit, sign errors, direction bugs) produce confidently wrong verdicts | Med | High | Pure-function stats module with known-answer fixtures; scenario-level cluster bootstrap fixed in an ADR; direction registry with tests for lower-is-better metrics; 100% coverage target on `stats.py` |
| Trials multiply LLM cost by N | High | Med | Default `trials: 1`; docs state the cost multiplier; `analyze` shows record counts; CIs are still produced at trials = 1 (scenario-level variance) |
| The variant-identity change surprises users reading reports | Med | Low | Builder decision (OQ-1); release note; old runs still load; `model_version` remains visible as its own column |
| The model-parameter fix changes scores for every existing eval (temperature was silently ignored before) | High | Med | Call it out prominently in the release notes as a behavior change; recommend re-baselining milestones after upgrade; compare warns when run versions differ (version recorded in manifest) |
| Plugin code execution is a supply-chain/abuse vector | Low | High | Same trust model as script SUTs, documented; path confinement for file plugins; entry points only from installed distributions; `judges list` shows provenance |
| P2 and P5 both edit `oneshot.html`, causing merge conflicts | Med | Low | P5 adds a separate included partial (`_classifier_details.html`) with a one-line include; P2 owns summary/comparison sections |
| Users gate on noisy small suites and get flapping CI | Med | Med | Regression rules require significance by default; low-power note when n < 20; docs recommend `min_ci_low` over `min_mean` for small suites |
| A small suite cannot detect a real regression, and the gate reads as "passed" | High | High | FR-5.7 note on any regression rule whose threshold is below the minimum detectable effect; docs state that a significance-based gate needs enough scenarios; `require_significance: false` available for teams that prefer false alarms |
| Scores exclude errored records, so a variant that fails on hard scenarios looks better | Med | High | Error counts shown beside every score (FR-3.10); compare warning when errored sets differ; `gates.max_error_rate` |
| P1 carries ten fixes and blocks every other statistics partition | High | Med | Tasks are ordered so each lands with its own tests; P4 runs in parallel; OQ-6 and the full OQ-7 fix are kept out |
| The classifier label normalization (FR-1.6) changes reported accuracy/F1 for evals with mixed-case labels | Med | Med | Release-note callout; the new value agrees with the per-sample match column the report already showed |
