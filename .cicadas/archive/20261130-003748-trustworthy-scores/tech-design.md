---
summary: "Every judge kind feeds one long-form ScoreTable loaded from run-dir artifacts; the judges that scored a run are persisted in judge_specs.json, and the report is rendered from the run directory by one builder shared by `run` and `report`. Pure numpy functions in core/stats.py compute scenario-cluster percentile-bootstrap CIs, paired sign-flip permutation tests (exact for n≤12) and Holm adjustment, seeded per cell via SeedSequence for reproducibility. run_stats.json is written by ReportRunnerStep. A new GateStep evaluates gates without failing the workflow, and the CLI maps a failed GateReport to exit 3. compare_runs() in core/compare.py pairs two runs by (variant_id, judge_id, scenario_id) and renders JSON and GFM. Scorers are Judge subclasses, so they reuse JudgeExecutor and results_judged.jsonl unchanged. Plugins arrive via type 'python' (eval-dir-confined file or importable module) and the 'gavel_ai.judges' entry-point group. Foundations fix model_parameters passthrough (pydantic-ai ModelSettings, agent-level merge), persist external-judge and per-variant deterministic results, normalize classifier labels, make re-judging idempotent, add trial and model_version to records, and make variant_id the configured variant key."
phase: "tech"
when_to_load:
  - "When implementing or reviewing architecture, interfaces, data models, conventions, and sequencing."
  - "When checking whether changes still conform to the agreed technical approach."
depends_on:
  - "prd.md"
  - "ux.md"
modules:
  - "src/gavel_ai/providers/factory.py"
  - "src/gavel_ai/core/steps/{scenario_processor,judge_runner,report_runner,validator,gate_step}.py"
  - "src/gavel_ai/core/{score_table,judge_specs,stats,run_stats,compare,gates,baselines}.py"
  - "src/gavel_ai/judges/{scorers/,python_judge.py,_fields.py,judge_registry.py,deterministic_metric.py}"
  - "src/gavel_ai/models/{config,runtime}.py"
  - "src/gavel_ai/cli/commands/{oneshot,judges}.py, cli/exit_codes.py"
  - "src/gavel_ai/reporters/{report_input.py,oneshot_reporter.py,templates/oneshot.html,templates/_classifier_details.html}"
index:
  overview: "## Overview & Context"
  stack: "## Tech Stack & Dependencies"
  structure: "## Project / Module Structure"
  adrs: "## Architecture Decisions (ADRs)"
  report_from_artifacts: "### ADR-10: The report is rendered from the run directory by one builder; `results_judged.jsonl` is rewritten whole on each judge pass"
  data_models: "## Data Models"
  interfaces: "## API & Interface Design"
  conventions: "## Implementation Patterns & Conventions"
  security_performance: "## Security & Performance"
  implementation_sequence: "## Implementation Sequence"
next_section: "Done — awaiting Builder review"
---

# Tech Design: trustworthy-scores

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

---

## Overview & Context

**Summary:** The design adds a **read-side statistics layer** over the existing oneshot pipeline, rather than threading statistics through each step. Steps keep producing records (now with `trial` and a stable `variant_id`). `ReportRunnerStep` persists every judge kind to disk, along with a record of the judges that produced the scores (`judge_specs.json`), then a loader normalizes the run directory into a long-form **ScoreTable**. Pure statistics functions, the compare engine and the gate evaluator consume only ScoreTables and config. Because everything reads from artifacts, `analyze`, `report` and `compare` work identically on fresh runs and on runs produced before this initiative. Statistics also stay testable without the pipeline.

The scorer library and the plugin path slot into the **existing** `JudgeRegistry` → `JudgeExecutor` lane by subclassing `Judge`. That gives them `results_judged.jsonl` persistence, report rendering and statistics with no new pipeline lane. Classical-ML work extends the existing `DeterministicMetric` lane, which keeps its population-level semantics.

### Cross-Cutting Concerns

1. **Score direction.** Every score source declares `higher_is_better`. LLM judges and scorers are always `True`. Deterministic metrics come from `METRIC_DIRECTION` in `deterministic_metric.py`. Verdicts, gates and "top regressions" must all consult it; nothing hard-codes "bigger is better".
6. **Judge identity.** A judge's id is the `judge_id` written on its records: `JudgeConfig.name`, except for external judges, where it is `system_id or name` (existing behavior in `_execute_external_judge`). Specs, statistics, compare matching and gate rules all key on that id. Ids must be unique across the judges pooled from every `test_subjects` entry; `ValidatorStep` enforces it.
2. **Reproducibility.** All randomness flows from `stats.seed` via `numpy.random.SeedSequence([seed, crc32(cell_key)])`, so results do not depend on iteration order.
3. **Fail-closed gating.** A gate whose inputs are missing (stats failed, baseline unloadable) is `FAIL` with a reason, never `PASS`.
4. **Backward-compatible artifacts.** All new record fields have defaults (`trial=0`, `model_version=None`), and all new files are optional to readers.
5. **Error display convention.** User-facing failures are a Rich panel on stderr with no stack trace (`_print_run_error`). Exit 1 = error, exit 2 = usage error (Click), exit 3 = gate failure.

### Brownfield Notes

- **Touched:** `ScenarioProcessorStep` (trials loop, record identity, agent-level parameter merge), `JudgeRunnerStep` (config preparation extracted, per-variant deterministic metrics, trial passthrough, config injection), `ReportRunnerStep` (persistence, stats), `ValidatorStep` (judge preflight, uniqueness checks, gate validation), `OneShotWorkflow` (adds `GateStep`), `ProviderFactory.create_agent` (model settings), `DeterministicMetric` family, `OneShotReporter` and `oneshot.html`, `cli/commands/oneshot.py` (`report` reads the run directory through the shared builder).
- **Verified facts the design relies on** (read from the code during review):
  - Run ids are `run-YYYYMMDD-HHMMSS` in local time (`LocalRunContext`), so directory names sort by creation.
  - `RecordDataSource.append` appends bytes. `ReportRunnerStep` appends to `results_judged.jsonl`, so `oneshot judge` on a judged run duplicates every entry today.
  - `ReportRunnerStep` builds `manifest.json` from scratch; `oneshot milestone` stores its flags in the same file.
  - `oneshot judge` builds its contexts with `snapshot=False` and reads the live eval config. The `.config/` snapshot holds `eval_config.json`, `agents.json`, `scenarios.json` and prompts, but not judge TOML or Markdown files.
  - `OneShotReporter` takes its rows from in-memory `evaluation_results` (the `JudgeExecutor` lane only) and stores one result per `(scenario, variant)`; `oneshot report` passes it `results_judged.jsonl` entries with no deterministic results and no raw records.
  - `ScenarioProcessorStep` renders one prompt template for all variants and passes `models[agent.model_id]` to the processor unchanged; the agent's `model_parameters` and `prompt` are not applied.
  - `ProviderFactory.create_agent` is called by the prompt processor, the conversational processor and turn generator, the autotune tuning agent and `generate_step`.
  - `ClassifierMetric` compares `strip().lower()` for `match` but appends the raw strings to the arrays sklearn scores.
  - `EvalConfig.execution` is `Optional[ExecutionConfig]`, default `None`.
  - `context.deterministic_metrics` is read only by `ReportRunnerStep` and `OneShotReporter`. Autotune does not read it.
  - `.gavel/` is in `.gitignore`.
- **Must not change:** the `results_raw.jsonl` immutability invariant (records are appended once); the judge score scale `[0, 1]`; existing judge type names; existing CLI flags and their meanings; the exit-1 error contract. The conversational processor now also merges agent-level `model_parameters` (review fixes); the autotune and generate code paths are not edited, but they do pick up the `create_agent` fix (ADR-9).
- **Patterns to follow:**
  - `Step` subclasses with `safe_execute`;
  - `RecordDataSource`/`StructDataSource` for artifacts where they fit;
  - `create_logger(__name__)`;
  - `Annotated[Optional[str], typer.Option(...)] = None` for CLI options;
  - config models use `ConfigDict(extra="ignore")` (the new `stats` and `gates` blocks are the exception: see Data Models).
- **Autotune shares** `ScenarioProcessorStep`/`JudgeRunnerStep`. `AutotuneIterationStep._write_output_judged` (`autotune_iteration_step.py:243`) joins on `(scenario_id, variant_id)` and must become trial-aware. Autotune evals default to `trials: 1`, so behavior is unchanged.

---

## Tech Stack & Dependencies

| Category | Selection | Rationale |
|----------|-----------|-----------|
| **Language/Runtime** | Python ≥ 3.10 (project floor) | Unchanged |
| **Statistics** | `numpy` (vectorized bootstrap/permutation), implemented in-house | ~150 lines of well-understood algorithms. Vectorized numpy is fast, deterministic and fully testable. |
| **ML metrics** | `scikit-learn` (existing) | Already used by `DeterministicMetric`. Adds `classification_report`, `confusion_matrix`, `roc_auc_score`, `log_loss`, `brier_score_loss`, `matthews_corrcoef`, `cohen_kappa_score`, `balanced_accuracy_score`, regression extras. |
| **JSON Schema** | `jsonschema` | Reference implementation, pure Python. Already in the dev dependency group. |
| **Model settings** | `pydantic_ai.settings.ModelSettings` (existing dependency) | The supported way to pass temperature/max_tokens/seed per agent. |
| **Plugins** | `importlib.metadata.entry_points`, `importlib.util` | Stdlib; the standard Python plugin mechanism. |
| **Testing** | `pytest`, `pytest-asyncio` (existing) | Real tmp dirs per project feedback; patch `ProviderFactory` at the processor boundary as existing e2e tests do. |

**New runtime dependencies introduced:**
- `numpy>=1.26` declared explicitly. It is already installed transitively via scikit-learn (2.4.4 in the current lock), so the install footprint doesn't change. Declaring it makes the direct import honest.
- `jsonschema>=4.0` promoted from the dev group to runtime. It is small and pure Python, with `referencing`/`rpds-py` as transitive dependencies.

**Dependencies explicitly rejected:**
- `scipy.stats` (bootstrap, permutation_test, wilcoxon). It is present transitively, but its API has shifted across versions. Its bootstrap doesn't natively do cluster resampling the way we need, and pinning behavior to our own 150 lines is safer for byte-identical reproducibility.
- `statsmodels`: heavy, and it is only needed for `multipletests` (Holm is 10 lines).
- `pandas`: not needed. The ScoreTable is small and numpy arrays plus dicts suffice, and pandas would be a large new dependency.
- `regex` (the PyPI module, for timeouts): stdlib `re` is sufficient. Patterns are author-supplied (see Security).

---

## Project / Module Structure

```
src/gavel_ai/
├── core/
│   ├── score_table.py         # [NEW] ScoreRow/PopulationSample + load_score_table(run_dir) — the ONE loader
│   ├── stats.py               # [NEW] pure numpy: cluster bootstrap, paired permutation, holm, flake
│   ├── run_stats.py           # [NEW] compute_run_stats(table, specs, cfg) -> RunStats; read/write run_stats.json
│   ├── compare.py             # [NEW] compare_runs(), render_compare_markdown(), write_compare_artifacts()
│   ├── gates.py               # [NEW] evaluate_gates(cfg, run_stats, compare, cli_rules) -> GateReport (pure)
│   ├── baselines.py           # [NEW] resolve_baseline(eval_dir, spec, candidate_run_id) -> Optional[str]
│   ├── judge_specs.py         # [NEW] build_judge_specs(prepared configs) at judge time; read/write judge_specs.json; load_judge_specs(run_dir) with fallbacks
│   ├── workflows/oneshot.py   # [MODIFIED] appends GateStep; execute(gates_enabled, extra_rules)
│   └── steps/
│       ├── base.py            # [MODIFIED] StepPhase.GATING
│       ├── scenario_processor.py  # [MODIFIED] trials loop; variant_id = variant key; model_version
│       ├── judge_runner.py    # [MODIFIED] prepare_judge_configs() extracted (copies, injection, preflight hook); per-variant deterministic; trial passthrough; sets context.judge_specs
│       ├── report_runner.py   # [MODIFIED] trial-aware join; external judges into judges[]; results_judged.jsonl rewritten whole; results_deterministic.json; judge_specs.json; run_stats.json; manifest trials/gavel_version, milestone fields preserved; renders via report_input
│       ├── validator.py       # [MODIFIED] unique variants / judge ids; judge preflight via prepare_judge_configs; trials+seed warning; gates and stats validation; unknown top-level key warning
│       ├── gate_step.py       # [NEW] GateStep: resolve baseline, compare if needed, evaluate, write gates.json
│       └── autotune_iteration_step.py  # [MODIFIED] trial-aware join key
├── judges/
│   ├── _fields.py             # [NEW] resolve_path(), resolve_expected(), extract_output_value(), extract_json_block()
│   ├── base.py                # [MODIFIED] Judge.kind / needs_model / default_threshold ClassVars (defaults "llm", True, None)
│   ├── deepeval_judge.py      # [MODIFIED] default_threshold = 0.5 (the value it already applies internally)
│   ├── scorers/
│   │   ├── __init__.py        # [NEW] SCORER_TYPES map
│   │   ├── base.py            # [NEW] Scorer(Judge): sync score() wrapped by async evaluate()
│   │   ├── text.py            # [NEW] ExactMatch, Contains, Regex, TextSimilarity
│   │   └── json_scorers.py    # [NEW] JsonValid, JsonSchema
│   ├── python_judge.py        # [NEW] PythonJudge(Judge): loads callable/class from file or module
│   ├── judge_registry.py      # [MODIFIED] sources; get_class(); lazy entry-point loading; rejected-plugin record; describe()
│   ├── __init__.py            # [MODIFIED] register scorers + "python"; import deterministic_metric so `classifier`/`regression` are always registered
│   └── deterministic_metric.py # [MODIFIED] compute_population_metric() pure function; label normalization; METRIC_DIRECTION; kind ClassVar; then (P5) averaging, per-class details, probability metrics, regression extras
├── models/
│   ├── config.py              # [MODIFIED] ExecutionConfig.trials; StatsConfig; GatesConfig/GateRule; EvalConfig.stats/gates
│   └── runtime.py             # [MODIFIED] trial/model_version/kind fields; DeterministicRunResult.variant_id/higher_is_better/details
├── providers/factory.py       # [MODIFIED] build ModelSettings from model_def.model_parameters
├── reporters/
│   ├── report_input.py        # [NEW] build_report_input(run_dir, eval_ctx) -> ReportInput: the one way a report gets its data
│   ├── oneshot_reporter.py    # [MODIFIED] consume ReportInput + RunStats: CI cells, comparison rows, per-variant deterministic, trial-safe details
│   └── templates/
│       ├── oneshot.html       # [MODIFIED] CI cells, #comparison section, jump bar, include partial
│       └── _classifier_details.html  # [NEW] per-class table + confusion matrix
└── cli/
    ├── exit_codes.py          # [NEW] EXIT_OK=0, EXIT_ERROR=1, EXIT_GATE_FAILED=3
    ├── main.py                # [MODIFIED] add_typer(judges.app, name="judges")
    └── commands/
        ├── oneshot.py         # [MODIFIED] run flags + summary tables + exit 3; analyze Scores table; compare command; report via build_report_input
        └── judges.py          # [NEW] `gavel judges list`
```

**Key structural decisions:**
- **Statistics never import pipeline code.** `core/stats.py` imports only numpy/stdlib. `run_stats.py` and `compare.py` import `score_table`, `judge_specs`, `stats` and the pure `compute_population_metric` from `judges/deterministic_metric.py`, not steps or contexts. Steps call into them, never the reverse.
- **There is one loader.** Everything that needs scores calls `load_score_table(run_dir)`. Nothing else parses `results_judged.jsonl` for scores. The report's row data comes from `build_report_input(run_dir)`, which reads the same files.
- **Cross-partition contracts are conventions, not shared APIs.** P1 and P4 run in parallel, so neither may call code the other writes. They meet on three conventions, each stated once in this document: the reserved config keys (`_gavel_eval_dir`, `field_mapping`; ADR-6), the class attributes `kind` / `needs_model` / `default_threshold` read with `getattr` and a default (ADR-5), and the optional `preflight(scenarios)` method (ADR-5).
- **Gate logic is pure** (`gates.py`). `GateStep` does I/O (baseline resolution, compare artifacts, `gates.json`) and calls it.

---

## Architecture Decisions (ADRs)

### ADR-1: A long-form ScoreTable loaded from run artifacts is the single input to statistics, compare and gates

**Decision:** `load_score_table(run_dir: Path) -> ScoreTable` reads `results_judged.jsonl`, `results_deterministic.json` and the `.config/` snapshot. It produces:
- (a) `ScoreRow(variant_id, judge_id, scenario_id, trial, score, errored)` for every per-record judge (LLM, scorer, plugin, external);
- (b) `PopulationSample(variant_id, metric_id, scenario_id, trial, y_true, y_pred, prob)` for deterministic metrics.

Judge metadata (kind, effective threshold, direction, metric parameters, config hash) comes from `load_judge_specs(run_dir)`, which reads `judge_specs.json`. `JudgeRunnerStep` builds the specs from the configs it actually scored with (after `config_ref`/`markdown_path` resolution), and `ReportRunnerStep` writes the file on every judge pass.

**Why not the `.config/` snapshot:** `oneshot judge` scores with the live eval config, so after a re-judge the snapshot describes judges that did not produce the scores. Judge TOML and Markdown files are not in the snapshot at all, so a hash of the snapshot cannot see a changed `config_ref`. A plugin type may also be uninstalled when `compare` runs later, which would leave its kind and threshold unknowable.

**Fallback for runs without `judge_specs.json`:** derive specs from `.config/eval_config.json`, then from the current eval config, with a WARNING that thresholds and "judge changed" detection may be stale.

**Scored vs errored:** a `ScoreRow` is `errored` when the record's SUT call errored (`entry["error"]` is not `None`) or when that judge entry carries its own `error` (external judges). Errored rows carry no score for statistics.

**Alternatives considered:**
- *Compute stats in-memory inside the pipeline from `context.evaluation_results`.* Rejected: old runs, `report`, `analyze` and `compare` would need a second code path, and the two would drift.
- *Wide per-variant dicts like the reporter's `judge_sums`.* Rejected: they can't represent trials or pairing.

**Consequences:** stats require artifacts on disk, so `ReportRunnerStep` must persist before computing (a small I/O cost on a few-MB file). `results_judged.jsonl` becomes a derived file that each judge pass rewrites whole (ADR-10), which is what makes a re-judge safe to load.

**Affects:** `core/score_table.py`, `core/judge_specs.py`, `judge_runner.py`, `report_runner.py`, `run_stats.py`, `compare.py`, `gate_step.py`, `analyze`, `report`.

---

### ADR-2: `variant_id` becomes the configured variant key; the model version moves to a new `model_version` field

**Decision:** `_make_output_record` is passed the variant key (the string from `eval_config.variants`) as `variant_id` and the model's `model_version` as a new `OutputRecord.model_version` field. Reports show the variant key, with `model_version` as secondary text.

**Rationale:** today two agent variants on the same model produce identical `variant_id`s. The `(scenario_id, variant_id)` joins in `ReportRunnerStep` and `AutotuneIterationStep`, and judge grouping, then silently merge them. That is a correctness bug, and paired comparison would compound it. The variant key is unique by construction.

**Alternatives considered:** keep `variant_id` and add `variant_key`. That is lower visible churn, but it leaves two identity fields and every consumer must remember which one to use. It is the fallback if the Builder rejects the recommendation.

**Consequences:** the report changes from showing model version strings to showing variant keys. `Executor(variant_id=…)`, which labels progress and telemetry, receives the variant key too. A pre-upgrade baseline has model versions as variant ids and no `model_version` field. `compare` handles it by mapping: if each unmatched baseline variant id equals the `model_version` of exactly one candidate variant, the two are paired and a warning names the mapping. If two candidate variants share that model version, the mapping is ambiguous, the variants are listed as unmatched, and the message says to re-run the baseline. `ValidatorStep` rejects duplicate entries in `variants`, which is what makes the key unique.

**Affects:** `scenario_processor.py`, `runtime.OutputRecord`, `oneshot_reporter.py`, `compare.py`, docs `schema-outputs.md`.

---

### ADR-3: Trials execute as sequential executor passes per variant; `trial` is part of every record key

**Decision:** in `ScenarioProcessorStep`, for each variant, `for trial in range(trials): await executor.execute(inputs, on_result=_spool_result_for(trial))`. `trial` is stamped on the `OutputRecord`. The composite record key becomes `(variant_id, scenario_id, trial)` everywhere: judge grouping, `EvaluationResult.trial`, `JudgedRecord.trial`, the report join, the autotune join.

**Alternatives considered:** expand inputs N× with synthetic ids (`sid#t1`) in one executor pass. That gives better concurrency at the trial boundary, but synthetic ids leak into telemetry (`metadata_collector.record_scenario_start`), progress output and processor metadata, and every consumer then has to parse ids back.

**Consequences:** there is a small concurrency barrier between trials; for typical scenario counts each pass already saturates `num_workers`. Per-scenario telemetry entries are overwritten per trial, which is documented.

**Affects:** `scenario_processor.py`, `judge_runner.py`, `judge_executor.py` (`execute(..., trial=0)`, batch items accept an optional 4th element), `report_runner.py`, `autotune_iteration_step.py`, `runtime` models.

---

### ADR-4: Statistics use a scenario-cluster percentile bootstrap and a paired sign-flip permutation test, with Holm adjustment, in pure numpy

**Decision:**
- **Unit of resampling is the scenario.** Each scenario's score is the mean over its non-errored trials (`m_s`). The point estimate is `mean(m_s)`, so scenarios are equally weighted regardless of trial count. A scenario with no scored trial is absent from the cell. Excluding errors matches the existing report (`skipped_counts`), and its cost is survivorship: a variant that errors on hard scenarios scores higher. The design answers that with visibility and a gate rather than by imputing zeros: `VariantStats.error_rate`, a compare warning when the errored sets differ, and `gates.max_error_rate`.
- **CI:** percentile bootstrap, `B = stats.bootstrap_samples` (default 2000). Resample indices `rng.integers(0, n, (B, n))` and compute `m[idx].mean(axis=1)`. Use the `[α/2, 1−α/2]` percentiles. Pass rate uses `p_s` (share of trials passing) in the same way.
- **Population metrics** (f1, mcc, auc, …): resample scenarios and recompute the metric on all samples of the drawn scenarios, by calling `compute_population_metric(report_metric, y_true, y_pred, probabilities, params)` from `deterministic_metric.py`. That function is the only implementation of each metric: `ClassifierMetric.compute()` and `RegressionMetric.compute()` call it for the point estimate, and `run_stats.py` calls it per resample with the `metric_params` stored in the judge spec. Metrics P5 adds therefore get CIs and comparisons with no change to P2. Labels are integer-encoded once per cell before resampling. Mean-decomposable metrics (accuracy, MAE, MSE, RMSE, brier, log-loss) use a vectorized fast path; the rest use `stats.population_bootstrap_samples` (default 1000) calls.
- **Paired comparison** (within a run across variants, or across runs per variant): `d_s = m_cand_s − m_base_s` on shared scenarios. Delta is `mean(d)` with a bootstrap CI over `d`. The p-value comes from a two-sided sign-flip permutation, `p = (1 + #{|mean(σ·d)| ≥ |mean(d)| − 1e-12}) / (P + 1)`, with `P = stats.permutation_samples` (default 10,000). The test is **exact** (all 2^n sign vectors) when n ≤ 12. If every `d_s == 0`, then `p = 1.0`. If n < 2, the verdict is `insufficient_data`.
- **Population-metric comparison:** a paired bootstrap of `metric(cand) − metric(base)` on resampled shared scenarios. The permutation step swaps each scenario's samples between the two sides. Both use `population_bootstrap_samples` iterations, not `permutation_samples`: 10,000 sklearn calls per comparison would take tens of seconds. The p-value floor is then about 0.001, which is enough for α = 0.05.
- **Multiplicity:** Holm-Bonferroni across judges within one comparison family (one variant pair, or one variant across two runs).
- **Verdict:** `improved`/`regressed` when `p_adj < stats.alpha` (default 0.05) and `|delta| ≥ stats.min_effect` (default 0.0); direction applied via `higher_is_better`. Otherwise `no_significant_change`. Gates read the unadjusted `p_value` (ADR-7).
- **Minimum detectable effect:** `mde = 2.8 × SE` (80% power at two-sided α = 0.05), where SE is the bootstrap standard error of the paired delta, or of the mean when there is no comparison. It is an approximation for display, used by the low-power note and the underpowered-gate note.
- **Determinism of the file:** cells are emitted in config order (variants, then judges), floats are written at full precision, and `run_stats.json` holds no timestamps or durations.
- **RNG:** `default_rng(SeedSequence([seed, zlib.crc32(cell_key.encode())]))`, where `cell_key = "ci|{variant}|{judge}"` etc.

**Rationale:** scenarios, not trials, are the independent units (trials of one scenario are correlated). Resampling records instead would overstate confidence by roughly √trials. The paired design removes between-scenario difficulty variance, which is by far the largest variance component in LLM evals. The permutation test makes no normality assumption and behaves correctly for bounded or binary scores. Holm controls the family-wise error without Bonferroni's over-conservatism.

**Alternatives considered:**
- *Wilson/Clopper-Pearson intervals for binary judges.* Exact but kind-specific; the bootstrap is uniform across score types.
- *Paired t-test / Wilcoxon.* The t-test is poor for bounded or binary data; Wilcoxon is a different estimand (median of differences) than the delta of means we report.
- *BCa bootstrap.* Better coverage in small samples, but more complex and slower. Percentile is acceptable at our n, with a low-power warning when n < 20.

**Affects:** `core/stats.py` (all functions), `run_stats.py`, `compare.py`.

```python
# core/stats.py — interface sketch (pure; no I/O)
def scenario_means(values: Mapping[str, Sequence[float]]) -> np.ndarray: ...
def bootstrap_mean_ci(m: np.ndarray, *, b: int, level: float, rng: np.random.Generator) -> tuple[float, float] | None: ...
def bootstrap_statistic_ci(clusters: Sequence[T], fn: Callable[[Sequence[T]], float], *, b: int, level: float, rng: np.random.Generator) -> tuple[float, float] | None: ...
def paired_permutation_pvalue(d: np.ndarray, *, p: int, rng: np.random.Generator, exact_max_n: int = 12) -> float: ...
def holm_adjust(pvalues: Sequence[float]) -> list[float]: ...
def flake_rate(pass_by_scenario: Mapping[str, Sequence[bool]]) -> float | None: ...
def verdict(delta: float | None, p_adj: float | None, n: int, *, higher_is_better: bool, alpha: float, min_effect: float) -> Verdict: ...
def paired_bootstrap_delta(d: np.ndarray, *, b: int, level: float, rng: np.random.Generator) -> tuple[float, float, float] | None: ...   # (ci_low, ci_high, se)
def within_scenario_std(values: Mapping[str, Sequence[float]]) -> float | None: ...
def min_detectable_effect(se: float | None) -> float | None: ...
def cell_rng(seed: int, cell_key: str) -> np.random.Generator: ...
```

---

### ADR-5: Built-in scorers and Python plugins are `Judge` subclasses that run through the existing `JudgeExecutor` lane

**Decision:**
- `Scorer(Judge)` provides `async evaluate()` → `self.score(scenario, output)` (sync), returning `JudgeResult`.
- The six built-ins subclass `Scorer`.
- `PythonJudge(Judge)` wraps a user function or delegates to a user `Judge` subclass.
- `JudgeRunnerStep`'s partition logic is unchanged: anything that is not `DeterministicMetric` and has no `protocol` goes to `llm_configs` → `JudgeExecutor`.
- **Kind is a class attribute, not registry state.** `Judge.kind: ClassVar[str] = "llm"`, `DeterministicMetric.kind = "deterministic"` (both set in P1); `Scorer.kind = "scorer"`, `PythonJudge.kind = "plugin"` (P4). Every reader uses `getattr(judge_class, "kind", "llm")`, and a judge with `protocol` set is `"external"` regardless of class. `needs_model` (default `True`; `False` on `Scorer`, `PythonJudge`, `DeterministicMetric`) and `default_threshold` (default `None`; `0.5` on `DeepEvalJudge`, which already applies it; `1.0` on the binary scorers; `None` on `TextSimilarityScorer`) work the same way. Neither partition calls an API the other one adds.
- **Effective threshold:** `config.config["threshold"]` if not `None`, else `config.threshold`, else the class `default_threshold`. Pass rate and flake rate exist only when that is not `None`.
- **Preflight hook:** a judge class may define `preflight(self, scenarios: List[Scenario]) -> None` and raise `ConfigError`. `prepare_judge_configs()` (P1) calls it when present, which generalizes today's GEval-only `_validate_geval_expected_output`. Scorers that need an expected value implement it (P4) and list the scenarios that have none.

**Alternatives considered:** a fourth "scorer" lane in `JudgeRunnerStep`. Rejected: it duplicates persistence, report and stats plumbing for no behavioral gain, and it would make P4 depend on P1's `judge_runner` changes.

**Consequences:** scorers inherit `JudgeExecutor`'s sequential, `fail_fast` execution. They are fast enough (≥ 1,000 records/s). A scorer that raises fails the run like an LLM judge; scorers therefore must not raise on bad *output* (unparseable JSON, a missing `output_field` → score 0.0 with reasoning), only on bad *config* (at construction) and on bad *scenario data* (in `preflight`, before any model call). If a scorer still meets a missing expected value at evaluate time, it scores 0.0 with reasoning rather than raising.

**Affects:** `judges/base.py`, `judges/deepeval_judge.py`, `judges/deterministic_metric.py` (ClassVars; P1), `judges/scorers/*`, `judges/python_judge.py`, `judges/__init__.py`, `judge_registry.py` (P4).

---

### ADR-6: Plugin loading via `type: "python"` and the `gavel_ai.judges` entry-point group, with namespacing, rejection of bad entry points and path confinement

**Decision:**
- **`type: "python"`** reads `config.callable`:
  - `"<rel/path>.py:<symbol>"` resolves against `config["_gavel_eval_dir"]`, is confined with `resolved.is_relative_to(eval_dir.resolve())`, and is imported via `spec_from_file_location` under the module name `gavel_user_judges.<sha1(abs_path)[:10]>` (cached per process).
  - `"<module>:<symbol>"` is imported with `importlib.import_module`.
  - The symbol may be a function `(scenario, output, config)` (sync or async) or a `Judge` subclass.
  - A return of `float` becomes `JudgeResult(score=…)`; a `dict` becomes `JudgeResult(**…)`; a `JudgeResult` passes through. Out-of-range scores raise `JudgeError` (no silent clamp).
- **Entry points:** `JudgeRegistry._ensure_plugins_loaded()` runs once, lazily, on first `create()`/`list_available()`/`get_class()`/`describe()`.
  - For each `entry_points(group="gavel_ai.judges")`, the name must contain `.` (else ERROR log + skip).
  - `ep.load()` must return a `Judge` subclass (else ERROR log + skip). `DeterministicMetric` subclasses are not accepted in MVP: `JudgeRunnerStep` partitions on the registry's contents, and the statistics layer can only resample metrics that `compute_population_metric` knows.
  - An import exception is logged at ERROR and the entry point is skipped.
  - Two distributions offering the same type name: both are skipped and logged at ERROR.
  - Every skip is remembered in `JudgeRegistry._rejected: Dict[str, str]` (type → reason). `create()` for a rejected type raises `JudgeError` with that reason, so the failure surfaces only in evals that use the type. `describe()` returns rejected entries with `status: "rejected"`.
  - The registry stores `source = ep.dist.name + " " + ep.dist.version`.
  - `JudgeRegistry.get_class(judge_type)` is the public lookup and triggers the lazy load. `JudgeRunnerStep` reads `JudgeRegistry._registry` directly today; that stays correct because only built-in classes can be `DeterministicMetric` subclasses, and P4 switches the one call site to `get_class` in passing.
- **Eval-dir injection:** `prepare_judge_configs()` (P1) injects `config["_gavel_eval_dir"]` and, when present, `config["field_mapping"]` into **every** judge config. This extends today's GEval-only `field_mapping` injection. `ValidatorStep` and `JudgeRunnerStep` both call it.
- **`prepare_judge_configs(context) -> PreparedJudges`** is today's inline block in `JudgeRunnerStep.execute` (config_ref and markdown merge, model resolution, injection, criteria templating, partition into external / per-record / deterministic), moved to a function that works on **deep copies**. Today the block mutates the `JudgeConfig` objects returned by `eval_config.read()`; calling it from the validator as well would otherwise apply it twice to shared objects. It returns the prepared configs, the partition, and the `JudgeSpec` list.

**Rationale:** entry points are the standard, discoverable Python plugin mechanism. File plugins give a zero-packaging path for eval authors. Namespacing prevents a package from shadowing built-ins.

**Consequences:** plugin code executes in-process with full privileges. This is the same trust boundary as `protocol: "script"` SUTs, and it is documented. The `_gavel_eval_dir` key is a reserved config key, documented alongside the existing injected keys (`model_family`, `api_key`, `field_mapping`).

**Affects:** `python_judge.py`, `judge_registry.py`, `judge_runner.py` (`prepare_judge_configs`; P1), `validator.py` (preflight; P1), `cli/commands/judges.py`.

---

### ADR-7: Gates run in a non-failing `GateStep`; the CLI maps a failed `GateReport` to exit code 3

**Decision:** `OneShotWorkflow` appends `GateStep` after `ReportRunnerStep`, when `eval_config.gates` or CLI rules exist and gates are not disabled. `GateStep.execute()`:
1. loads `run_stats.json`;
2. if any regression rule exists, resolves the baseline and calls `compare_runs()` (writing the compare artifacts);
3. calls the pure `evaluate_gates()`;
4. writes `gates.json`;
5. sets `run_ctx.gate_report`.

It **raises only on unexpected internal errors**. Gate failures, missing baselines and missing stats become `GateResult` rows (FAIL or SKIP). `cli/commands/oneshot.py::run` exits `EXIT_GATE_FAILED = 3` when `run_ctx.gate_report.passed is False`.

`compare` calls the same `evaluate_gates()` with the configured rules plus its CLI rules, puts the `GateReport` inside `CompareResult.gates`, and does **not** write `gates.json`: that file records what `oneshot run` decided against its configured baseline, and an ad hoc compare against another baseline must not overwrite it.

**Rule semantics** (all in `gates.py`):
- Absolute rules read `JudgeStats` (for population metrics, the population score). `min_ci_low` with no CI (n < 2) fails closed. `min_pass_rate` on a judge without an effective threshold is rejected by the validator.
- `max_regression` reads the `PairedComparison` for that (variant, judge): it fails when the direction-adjusted delta is worse than `-value` and (`p_value < alpha` or `require_significance` is false). It uses the **unadjusted** `p_value`; `GateResult.observed` says so. When it passes and `mde > value`, the result carries `note: "underpowered"` with the MDE.
- `judge: "*"` (regression rules only) expands over every judge in the comparison. `variant: None` expands over every variant.
- `max_error_rate` yields one result per variant from `VariantStats`.
- Missing stats, or a comparison that could not be computed for a rule that needs one, fails closed. A missing baseline follows `on_missing_baseline`.

**Rationale:** a gate failure is a quality *outcome*, not a step error. Routing it through `safe_execute` failure would surface as `ProcessorError` → exit 1, conflating "gavel broke" with "quality regressed". Library users get a structured `GateReport` on the run context instead of a process exit. Exit 2 is avoided because Click/Typer use it for usage errors.

**Affects:** `core/steps/gate_step.py`, `core/steps/base.py` (`StepPhase.GATING`), `core/workflows/oneshot.py`, `core/gates.py`, `cli/exit_codes.py`, `cli/commands/oneshot.py`.

---

### ADR-8: Deterministic metrics compute per variant, persist to `results_deterministic.json`, and declare direction

**Decision:** `JudgeRunnerStep` creates one `DeterministicMetric` instance per `(variant_id, det_cfg)` (today it is one per config across all variants). `ClassifierMetric` normalizes labels (`strip().lower()`) before appending to the arrays it scores, so the population metric agrees with the per-sample `match` flag; the normalized strings are what `PerSampleDeterministicResult` and the confusion matrix carry. The metric value itself comes from the module-level `compute_population_metric()` (ADR-4). `context.deterministic_metrics` becomes `Dict[str, Dict[str, DeterministicRunResult]]` (variant → metric → result). `DeterministicRunResult` gains `variant_id`, `higher_is_better` (from `METRIC_DIRECTION[report_metric]`) and `details: Optional[ClassifierDetails]` (filled by P5). `PerSampleDeterministicResult` gains `trial` and `probability`. `ReportRunnerStep` writes `results_deterministic.json` as `{"schema_version": 1, "results": [DeterministicRunResult…]}`.

**Rationale:** pooled computation is wrong as soon as there are two variants (PRD FR-1.5), and population CIs and comparisons need per-sample data on disk.

**Consequences:** the report's deterministic table gains a variant dimension, and P1 must update the template minimally (variant column) before P2 adds CIs. This is a **breaking change** to the in-memory `context.deterministic_metrics` shape. Its only consumers are `ReportRunnerStep` and `OneShotReporter` (autotune does not read it), and both are updated in P1. Normalization changes reported accuracy/F1 for evals with mixed-case labels; that goes in the release notes.

**Affects:** `judge_runner.py`, `deterministic_metric.py`, `runtime.py`, `report_runner.py`, `oneshot_reporter.py`, `oneshot.html`.

---

### ADR-9: `model_parameters` map to pydantic-ai `ModelSettings` at agent construction

**Decision:** `ProviderFactory.create_agent()` builds `settings = to_model_settings(model_def.model_parameters)` and passes `Agent(model=model, output_type=output_type, model_settings=settings)`.
- `to_model_settings` keeps keys in `SUPPORTED_MODEL_SETTINGS = {"temperature", "max_tokens", "top_p", "seed", "presence_penalty", "frequency_penalty", "stop_sequences", "timeout"}`.
- Other keys log one WARNING per `(model_id, key)` per process and are dropped.
- Agent-level `model_parameters` are **not** merged today: for an agent variant, `ScenarioProcessorStep` validates `models[agent.model_id]` as the `ModelDefinition` and ignores the agent's own block. P1 merges them there (`{**model_params, **agent_params}`) before validation.
- `create_agent` has five other callers (conversational processor, conversational processing step, turn generator, autotune tuning agent, `generate_step`). They all start honoring `model_parameters` with this change. That is intended, and the release note says so; their tests run in P1's full-suite gate.

**Rationale:** this is the supported pydantic-ai mechanism. Per-call `run(model_settings=…)` would also work, but construction time matches the factory's role.

**Spike (first P1 task):** the installed pydantic-ai is 1.39.0 and its `ModelSettings` keys are `max_tokens`, `temperature`, `top_p`, `timeout`, `parallel_tool_calls`, `seed`, `presence_penalty`, `frequency_penalty`, `logit_bias`, `stop_sequences`, `extra_headers`, `extra_body` (checked during review), so every key in `SUPPORTED_MODEL_SETTINGS` exists. Still to confirm: that unsupported-by-provider keys (e.g. `seed` on Anthropic) are ignored rather than raising. If a provider raises, filter per provider.

**Spike result (P1, task 1):** the installed pydantic-ai 1.39.0 provider models read settings with `model_settings.get(key, default)` (checked in `models/anthropic.py`, `openai.py` which also backs Ollama, and `google.py`). Keys a provider does not read (`seed`, `presence_penalty`, `frequency_penalty` on Anthropic; `top_p` etc. where unused) are silently ignored and never raise. `max_tokens` maps to `max_completion_tokens` on OpenAI-compatible models (Ollama included). **Decision: no per-provider filtering.** `to_model_settings` only drops keys outside `SUPPORTED_MODEL_SETTINGS`.

**Affects:** `providers/factory.py`, `scenario_processor.py` (agent override merge), release notes.

---

### ADR-10: The report is rendered from the run directory by one builder; `results_judged.jsonl` is rewritten whole on each judge pass

**Decision:**
- `reporters/report_input.py::build_report_input(run_dir, eval_ctx) -> ReportInput` reads `results_raw.jsonl`, `results_judged.jsonl`, `results_deterministic.json`, `judge_specs.json`, `run_metadata.json`, `manifest.json` and (P2) `run_stats.json`, and returns everything `OneShotReporter` needs. `ReportRunnerStep` calls it after persisting; `oneshot report` calls it instead of assembling its own `ReportData`.
- `ReportRunnerStep` writes `results_judged.jsonl` with one atomic whole-file write (temp file + `os.replace`), not `append`. Each entry is the raw record plus `judges[]`, which merges the `JudgeExecutor` lane's evaluations with `context.external_judged_records`, joined on `(scenario_id, variant_id, trial)`.
- When it rewrites `manifest.json`, it carries over `is_milestone`, `milestone_comment` and `milestone_timestamp` from the existing file.
- In the report's per-scenario detail, each `(scenario, variant)` cell shows trial 0. When trials > 1, P2 adds a collapsed list of the other trials' judge scores. Summary numbers always use every trial.

**Rationale:** three defects have one cause, which is that the report and the judged file are built from in-memory step outputs.
1. External judges never reach the report, because the reporter reads only `evaluation_results`.
2. `oneshot report` renders a different, poorer report than `oneshot run`, because it has no in-memory state to read.
3. `oneshot judge` appends to `results_judged.jsonl`, so a re-judge leaves two entries per record, old judges beside new ones, and any loader double-counts.

Reading back from disk is the same choice ADR-1 makes for statistics. With trials, the reporter's `scenario.variants[variant_id]` map would also overwrite all but the last trial; the builder owns that grouping.

**Alternatives considered:** keep the in-memory path and patch each symptom (merge external records into `evaluation_results`, teach `oneshot report` to load deterministic results, truncate before appending). Rejected: two input paths for one template is how they drifted apart.

**Consequences:** `results_raw.jsonl` keeps its append-once invariant; `results_judged.jsonl` is explicitly a derived file. A run with no per-record judges still gets a report with its scenarios and outputs (today `evaluation_results` is empty in that case and the detail section is blank).

**Affects:** `reporters/report_input.py`, `report_runner.py`, `oneshot_reporter.py`, `cli/commands/oneshot.py::_generate_report`.

---

## Data Models

### New Models

```python
# models/config.py
class StatsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")    # a misspelled ci_level must not silently become the default
    ci_level: float = Field(0.95, gt=0.5, lt=1.0)
    bootstrap_samples: int = Field(2000, ge=100, le=100_000)
    population_bootstrap_samples: int = Field(1000, ge=100, le=100_000)
    permutation_samples: int = Field(10_000, ge=100, le=1_000_000)
    seed: int = 0
    alpha: float = Field(0.05, gt=0.0, lt=0.5)
    min_effect: float = Field(0.0, ge=0.0)
    reference_variant: Optional[str] = None      # default: variants[0]
    low_power_scenarios: int = Field(20, ge=2)

class GateRule(BaseModel):
    model_config = ConfigDict(extra="forbid")    # typos in gate rules must fail loudly
    judge: str                                   # judge id; "*" only with max_regression
    variant: Optional[str] = None                # default: every variant
    min_mean: Optional[float] = None
    max_mean: Optional[float] = None
    min_ci_low: Optional[float] = None
    min_pass_rate: Optional[float] = Field(None, ge=0.0, le=1.0)
    max_regression: Optional[float] = Field(None, ge=0.0)
    require_significance: bool = True

    @model_validator(mode="after")
    def exactly_one_condition(self) -> "GateRule": ...

class GatesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline: str = "milestone"                  # run_id | run-dir path | "milestone" | "previous"
    on_missing_baseline: Literal["skip", "fail"] = "skip"
    max_error_rate: Optional[float] = Field(None, ge=0.0, le=1.0)   # per-variant SUT error rate
    rules: List[GateRule] = Field(default_factory=list)

# ExecutionConfig gains:
    trials: int = Field(1, ge=1, le=100)
# EvalConfig.execution is Optional and defaults to None. Readers use one helper:
#   def get_trials(eval_config: EvalConfig) -> int: return eval_config.execution.trials if eval_config.execution else 1
# EvalConfig gains:
    stats: StatsConfig = Field(default_factory=StatsConfig)
    gates: Optional[GatesConfig] = None
```

```python
# core/score_table.py
@dataclass(frozen=True)
class ScoreRow:
    variant_id: str; judge_id: str; scenario_id: str; trial: int
    score: Optional[float]; errored: bool

@dataclass(frozen=True)
class PopulationSample:
    variant_id: str; metric_id: str; scenario_id: str; trial: int
    y_true: Optional[str]; y_pred: Optional[str]; probability: Optional[Any]; skipped: bool
    # Strings as persisted in PerSampleDeterministicResult (classifier: normalized labels; regression: str(float)).
    # compute_population_metric() converts by judge type.

@dataclass
class ScoreTable:
    run_id: str
    rows: List[ScoreRow]
    population: List[PopulationSample]
    trials: int
    def by_cell(self) -> Dict[Tuple[str, str], Dict[str, List[float]]]: ...   # (variant, judge) -> scenario -> trial scores
```

```python
# core/judge_specs.py
class JudgeSpec(BaseModel):                # persisted in judge_specs.json: {"schema_version": 1, "judges": [...]}
    judge_id: str; type: str
    kind: str                              # "llm" | "scorer" | "plugin" | "deterministic" | "external" (open set: plugins may declare others)
    threshold: Optional[float]             # effective threshold (ADR-5)
    higher_is_better: bool
    report_metric: Optional[str] = None    # deterministic only
    metric_params: Dict[str, Any] = {}     # deterministic only: what compute_population_metric needs (average, beta, positive_label, labels)
    config_hash: str
```

```python
# core/run_stats.py — persisted as run_stats.json
class VariantStats(BaseModel):
    variant_id: str; model_version: Optional[str]
    n_records: int; n_errors: int; error_rate: float       # SUT errors over raw records

class JudgeStats(BaseModel):
    variant_id: str; judge_id: str; kind: str; higher_is_better: bool
    n_scenarios: int; n_records: int; n_errors: int
    mean: Optional[float]; std: Optional[float]
    ci_low: Optional[float]; ci_high: Optional[float]
    threshold: Optional[float]
    pass_rate: Optional[float]; pass_ci_low: Optional[float]; pass_ci_high: Optional[float]
    flake_rate: Optional[float]; within_scenario_std: Optional[float]
    se: Optional[float]; mde: Optional[float]
    population: bool = False              # True for deterministic population metrics (mean = population score)

class PairedComparison(BaseModel):
    judge_id: str; kind: str; higher_is_better: bool
    baseline_variant: str; candidate_variant: str
    baseline_run: Optional[str] = None; candidate_run: Optional[str] = None   # set for cross-run compare
    n_paired: int
    baseline_mean: Optional[float]; candidate_mean: Optional[float]
    delta: Optional[float]; delta_ci_low: Optional[float]; delta_ci_high: Optional[float]
    p_value: Optional[float]; p_adjusted: Optional[float]
    se: Optional[float] = None; mde: Optional[float] = None
    n_excluded_errors: int = 0             # scenarios scored on one side only because the other side errored
    verdict: Literal["improved", "regressed", "no_significant_change", "insufficient_data"]
    top_regressions: List["ScenarioDelta"] = []; top_improvements: List["ScenarioDelta"] = []

class ScenarioDelta(BaseModel):
    scenario_id: str; baseline: float; candidate: float; delta: float

class RunStats(BaseModel):
    schema_version: Literal[1] = 1
    run_id: str; trials: int
    stats_config: StatsConfig              # the settings used; a mismatch with the current config means "stale, recompute"
    variants: List[VariantStats]
    judges: List[JudgeStats]
    comparisons: List[PairedComparison]    # within-run, vs reference variant
    warnings: List[str] = []
```

```python
# core/compare.py — persisted as compare_<baseline>.json
class CompareResult(BaseModel):
    schema_version: Literal[1] = 1
    eval_name: str
    candidate_run: str; baseline_run: str
    baseline_spec: str                      # what the user asked for ("milestone", "previous", or the id)
    shared_scenarios: int; only_in_baseline: int; only_in_candidate: int
    warnings: List[str]
    comparisons: List[PairedComparison]
    unmatched_variants: Dict[str, List[str]]   # {"baseline": [...], "candidate": [...]}
    unmatched_judges: Dict[str, List[str]]
    variant_mapping: Dict[str, str] = {}       # legacy baseline variant id -> candidate variant key (ADR-2)
    gates: Optional["GateReport"] = None       # set when compare evaluated gates (ADR-7)

# core/gates.py — persisted as gates.json
class GateResult(BaseModel):
    judge_id: Optional[str]; variant_id: Optional[str]; rule: str   # e.g. "min_mean 0.80"; judge_id None for max_error_rate
    status: Literal["pass", "fail", "skip"]
    observed: Optional[str]                                       # display string
    reason: Optional[str] = None
    note: Optional[str] = None                                    # e.g. "underpowered: cannot detect changes under ~0.06 at n 24"

class GateReport(BaseModel):
    schema_version: Literal[1] = 1
    run_id: str; baseline_run: Optional[str]
    results: List[GateResult]
    @property
    def passed(self) -> bool: return all(r.status != "fail" for r in self.results)
```

**Key field decisions:**
- `GateRule`, `GatesConfig` and `StatsConfig` use `extra="forbid"`, unlike the rest of the config models, which use `extra="ignore"`. A misspelled `min_mena` silently disabling a CI gate is exactly the failure gates exist to prevent. `EvalConfig` itself stays `extra="ignore"`, so a misspelled block name (`"gate"`) would still vanish; `ValidatorStep` therefore compares the raw top-level keys of `eval_config.json` with the model's fields and logs a WARNING with the closest match for each unknown key.
- `JudgeStats.mean` is the scenario-weighted mean. The legacy report average was record-weighted; the two are identical when trials = 1 and no records errored.
- `config_hash` is the sha256 of the canonical JSON of the judge's **resolved, un-templated** configuration:
  - taken after `config_ref` and `markdown_path` are merged, so an edited TOML or Markdown file changes it;
  - taken before criteria templating (which today substitutes the first scenario's fields), so changing scenarios does not;
  - including `type`, the effective threshold, `criteria`, `evaluation_steps`, the resolved judge `model` version, and `config`;
  - excluding `_gavel_*` keys, `api_key` and `base_url`, so moving a repo or rotating keys doesn't trigger "judge changed" (`field_mapping` is kept);
  - plus, for any config value that names a file inside the eval dir (`callable` file targets, and keys ending in `_path`), the sha256 of that file's contents, so an edited plugin or schema is detected without the hash code knowing any scorer by name.

### Modified Models

| Model | Change | Migration Required? |
|-------|--------|-------------------|
| `OutputRecord` | + `trial: int = 0`, + `model_version: Optional[str] = None`; `variant_id` semantics → variant key (ADR-2) | No: defaults; old files load |
| `EvaluationResult` | + `trial: int = 0` | No |
| `JudgedRecord` | + `trial: int = 0` | No |
| `JudgeEvaluation` | + `error: Optional[str] = None` (set for external judges that returned an error). Kind is not stored per entry; it lives in `judge_specs.json`. | No |
| `DeterministicRunResult` | + `variant_id: Optional[str] = None`, + `higher_is_better: bool = True`, + `details: Optional[ClassifierDetails] = None` | No |
| `PerSampleDeterministicResult` | + `trial: int = 0`, + `probability: Optional[Any] = None`; classifier `prediction`/`actual` now hold normalized labels | No |
| `ExecutionConfig` | + `trials` | No (default 1) |
| `EvalConfig` | + `stats`, + `gates` | No |
| manifest.json (dict) | + `trials`, + `gavel_version` (from `importlib.metadata`, not the stale `gavel_ai.__version__`); `scenario_count` = distinct scenario ids; milestone fields carried over on rewrite | No |
| `results_judged.jsonl` | Written whole and atomically per judge pass, not appended (ADR-10) | No: same line format |
| `RunContext` | + `judge_specs: List[JudgeSpec]`, + `gate_report: Optional[GateReport]` | In-memory only |
| `context.deterministic_metrics` | `Dict[str, DRR]` → `Dict[str, Dict[str, DRR]]` | In-memory only; consumers updated in P1 |

```python
# models/runtime.py — P5
class ClassifierDetails(BaseModel):
    labels: List[str]
    per_class: Dict[str, Dict[str, float]]   # label -> {precision, recall, f1, support}
    confusion_matrix: List[List[int]]        # rows=actual, cols=predicted, in `labels` order
    average: Literal["weighted", "macro", "micro"]
```

### Schema / Migration Notes

- No data migration is needed. Readers treat absent fields with defaults and absent files as "recompute" (`run_stats.json`) or "no data" (`results_deterministic.json`; pre-initiative runs have no persisted deterministic results, so compare lists those metrics as unmatched).
- `results_judged.jsonl` entries already carry `error` from `OutputRecord.model_dump()`; `ScoreTable` uses it, and each judge entry's own `error`, to mark rows `errored`.
- A `results_judged.jsonl` written before this initiative may hold duplicate entries from a re-judge. `load_score_table` keeps the **last** entry per `(scenario_id, variant_id, trial)` and logs a WARNING with the count.
- All new artifacts are written via temp file + `os.replace` for atomicity.

---

## API & Interface Design

### New / Changed Commands

```
gavel oneshot run --eval NAME [--scenarios F] [--eval-root DIR]
                  [--no-gates] [--fail-under JUDGE=VALUE]...
  stdout: existing step lines + run summary, then Scores table, Variant comparison (≥2 variants), Gates table (if any)
  exit:   0 ok | 1 error | 3 gate failed

gavel oneshot compare --eval NAME [--run ID] [--baseline ID|PATH|milestone|previous]
                      [--top N=5] [--json] [--fail-on-regression]
                      [--fail-under JUDGE=VALUE]... [--no-gates] [--eval-root DIR]
  stdout: header, warnings, comparison table, top regressions, artifact paths  (or JSON with --json)
  files:  runs/<run>/compare_<baseline>.json, .md
  exit:   0 ok | 1 error (no baseline, zero overlap, bad args) | 3 gate failed

gavel oneshot analyze --run ID [--eval NAME]      # + Scores table (recomputes run_stats.json if absent or stale; does not rewrite it)
gavel oneshot judge --run ID [--eval NAME]        # rewrites results_judged.jsonl; writes results_deterministic.json, judge_specs.json, run_stats.json (no gates)
gavel oneshot report --run ID [--eval NAME]       # same report as `run` wrote, via build_report_input
gavel judges list [--json]                        # type, kind, source, needs_model
```

`--fail-under` parsing: `JUDGE=VALUE`, where `JUDGE` is a judge id and `VALUE` is a float. Malformed input raises `typer.BadParameter` (Click exit 2, which is the usage-error contract).

### Interface Contracts

```python
# core/score_table.py
def load_score_table(run_dir: Path) -> ScoreTable: ...

# core/judge_specs.py
def build_judge_specs(prepared: "PreparedJudges", eval_dir: Path) -> List[JudgeSpec]: ...     # at judge time, from resolved configs
def write_judge_specs(run_dir: Path, specs: List[JudgeSpec]) -> None: ...                     # atomic
def load_judge_specs(run_dir: Path, fallback_eval_config: Optional[EvalConfig] = None) -> Dict[str, JudgeSpec]: ...
#   judge_specs.json -> .config/eval_config.json -> fallback_eval_config; the last two log a WARNING

# core/steps/judge_runner.py
def prepare_judge_configs(context: RunContext) -> "PreparedJudges": ...   # deep copies; see ADR-6

# judges/deterministic_metric.py
def compute_population_metric(report_metric: str, y_true: Sequence[Any], y_pred: Sequence[Any], *,
                              probabilities: Optional[Sequence[Any]] = None, params: Optional[Dict[str, Any]] = None) -> float: ...

# reporters/report_input.py
def build_report_input(run_dir: Path, eval_ctx: EvalContext) -> "ReportInput": ...

# core/run_stats.py
def compute_run_stats(table: ScoreTable, specs: Dict[str, JudgeSpec], variants: List[str], cfg: StatsConfig) -> RunStats: ...
def load_or_compute_run_stats(run_dir: Path, cfg: StatsConfig, *, write: bool) -> RunStats: ...
#   reuses run_stats.json only when its embedded stats_config equals cfg; otherwise recomputes

# core/compare.py
def compare_runs(baseline_dir: Path, candidate_dir: Path, cfg: StatsConfig, *, top_n: int = 5, baseline_spec: str = "") -> CompareResult: ...
def render_compare_markdown(result: CompareResult) -> str: ...
def write_compare_artifacts(result: CompareResult, candidate_dir: Path) -> Tuple[Path, Path]: ...

# core/baselines.py
def resolve_baseline(eval_dir: Path, spec: str, candidate_run_id: str) -> Optional[Path]: ...   # a run directory
#   "milestone": the is_milestone run with the greatest run id, excluding the candidate
#   "previous":  the greatest run id that sorts before the candidate's
#   a spec containing a path separator, or naming an existing directory: that directory (relative to eval_dir)
#   otherwise:   eval_dir/runs/<spec> if it exists
#   Ordering is by run id (creation time), never by manifest timestamp, which a re-judge rewrites.
#   The baseline's display id is its manifest run_id, else the directory name; compare_<id> file names use it.

# core/gates.py
def parse_cli_rule(text: str) -> GateRule: ...           # "correctness=0.8" -> GateRule(judge="correctness", min_mean=0.8)
def evaluate_gates(rules: List[GateRule], run_stats: Optional[RunStats], compare: Optional[CompareResult],
                   *, run_id: str, baseline_run: Optional[str], baseline_missing: bool,
                   on_missing_baseline: Literal["skip", "fail"], alpha: float,
                   max_error_rate: Optional[float] = None) -> GateReport: ...

# judges/scorers/base.py
class Scorer(Judge):
    kind: ClassVar[str] = "scorer"
    needs_model: ClassVar[bool] = False
    default_threshold: ClassVar[Optional[float]] = 1.0                        # None on TextSimilarityScorer
    needs_expected: ClassVar[bool] = False                                    # True on exact_match, text_similarity, contains-without-values
    def preflight(self, scenarios: List[Scenario]) -> None: ...               # ConfigError listing scenarios with no expected value
    def score(self, scenario: Scenario, output: str) -> JudgeResult: ...     # sync, pure
    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        return self.score(scenario, subject_output)

# judges/judge_registry.py (additions)
class JudgeRegistry:
    @classmethod
    def register(cls, judge_type: str, judge_class: Type[Any], *, source: str = "built-in") -> None: ...
    @classmethod
    def get_class(cls, judge_type: str) -> Optional[Type[Any]]: ...   # public lookup; triggers the lazy plugin load
    @classmethod
    def describe(cls) -> List[Dict[str, str]]: ...       # type, kind, source, needs_model, status ("ok" | "rejected"), reason

# Python plugin contract (user code)
def score(scenario: Scenario, output: str, config: dict) -> float | JudgeResult | dict: ...   # or async def
```

### Backward Compatibility

- Old runs load in `report`/`analyze`/`compare` (defaults; stats recomputed; duplicate judged entries de-duplicated). `compare` across the ADR-2 boundary maps variant ids when that is unambiguous and otherwise asks for a re-run baseline.
- Existing configs are unchanged in meaning, with these deliberate behavior changes, all called out in release notes and `docs/`: `model_parameters` now take effect in every workflow (ADR-9); classifier metrics use normalized labels (ADR-8); deterministic metrics are per variant (ADR-8); `variant_id` is the variant key (ADR-2); a judge type that is not registered, a duplicate variant and a duplicate judge id are now validation errors rather than a warning or silent merge.
- The `classifier` default `average` stays `weighted`, so existing `f1`/`fbeta` scores are unchanged. The regression default `report_metric` changes from the invalid `accuracy` to `mean_absolute_error`. Any existing config that relied on the default was already broken.
- Python API: `JudgeRegistry.register(type, cls)` keeps working (`source` is keyword-only with a default).

---

## Implementation Patterns & Conventions

### Naming Conventions

| Construct | Convention | Example |
|-----------|-----------|---------|
| Functions | snake_case, verb-first | `compute_run_stats()`, `resolve_baseline()` |
| Classes | PascalCase; scorers end in `Scorer` | `ExactMatchScorer`, `GateReport` |
| Judge type strings | snake_case; plugins namespaced `pkg.name` | `json_schema`, `acme.pii_leak` |
| Artifact files | snake_case `.json`/`.jsonl` | `run_stats.json`, `compare_<baseline_run_id>.md` |
| RNG cell keys | `"{purpose}\|{variant}\|{judge}[\|{baseline_run}]"` | `"ci\|haiku\|correctness"` |
| Run ids | `run-YYYYMMDD-HHMMSS` (existing) | `run-20261128-140233` |
| Constants | UPPER_SNAKE | `EXIT_GATE_FAILED`, `METRIC_DIRECTION` |

### Error Handling Pattern

```python
# Config problems: fail at ValidatorStep with an actionable ConfigError (→ exit 1, Rich panel).
raise ConfigError(
    f"gates.rules[{i}]: set exactly one of min_mean, max_mean, min_ci_low, "
    f"min_pass_rate, max_regression (got: {', '.join(set_fields) or 'none'})"
)

# Scenario-data problems: caught before any model call, in preflight.
raise ConfigError(
    f"Judge '{self.config.name}' ({self.config.type}) needs an expected value but {len(missing)} scenario(s) have none "
    f"(checked expected_field, field_mapping.expected_output, expected_output, expected, expected_behavior): {preview}"
)

# Output problems inside scorers: never raise — score 0.0 with reasoning.
if value is None:
    return JudgeResult(score=0.0, reasoning=f"output has no field '{output_field}'")

# Statistics failures inside the pipeline: log + continue; gates fail closed.
try:
    run_stats = compute_run_stats(...)
except Exception as e:  # noqa: BLE001 — statistics must never crash a completed run
    self.logger.error(f"Statistics computation failed: {e}", exc_info=True)
    run_stats = None
```

**Rules:**
- Never swallow exceptions silently. Log at ERROR with `exc_info=True` to `run.log`; the terminal shows only the human message.
- User-facing messages name the config path (`test_subjects[0].judges[2].config.schema_path`) and the fix.
- Gate evaluation never raises for a quality outcome; only programming errors propagate.

### Testing Pattern

```python
# tests/unit/core/test_stats.py
import numpy as np
import pytest
from gavel_ai.core import stats

@pytest.mark.unit
def test_paired_permutation_detects_known_shift() -> None:
    rng = stats.cell_rng(0, "test")
    d = np.full(50, 0.1) + np.random.default_rng(1).normal(0, 0.05, 50)
    assert stats.paired_permutation_pvalue(d, p=10_000, rng=rng) < 0.01

@pytest.mark.unit
def test_identical_runs_give_p_one_and_zero_ci() -> None:
    assert stats.paired_permutation_pvalue(np.zeros(30), p=1000, rng=stats.cell_rng(0, "x")) == 1.0
```

```python
# tests/integration/test_trustworthy_scores_e2e.py — real tmp eval dir, ProviderFactory patched
# at gavel_ai.processors.prompt_processor.ProviderFactory (existing pattern in test_oneshot_pipeline_e2e.py)
@pytest.mark.integration
async def test_run_compare_gate_fails_with_exit_3(tmp_path: Path) -> None: ...
```

**Coverage expectations:** ≥ 90% line coverage on every new module; 100% on `core/stats.py` and `core/gates.py`.
**Fixtures:** `tests/` is not a package (no `__init__.py`), so tests never import fixture code as `tests.fixtures.…`. Plugin modules and packages are written into `tmp_path` and made importable with `monkeypatch.syspath_prepend`. Run-directory fixtures live under `tests/fixtures/eval_root/<eval>/runs/<run-id>/` (created in P1), so the same tree serves loader tests and `--eval-root tests/fixtures/eval_root` CLI tests.
**Mocking strategy:** per project feedback, prefer real tmp dirs and real contexts. Patch only the LLM boundary (`ProviderFactory` in `prompt_processor`) and DeepEval metric calls. Statistics, compare and gates tests build run directories on disk from fixtures (`tests/fixtures/eval_root/…`) and never mock.
**Statistical fixtures (required):** known shift (p < 0.01); no difference (p ≥ 0.5, CI ∋ 0); all identical (p = 1.0, zero-width CI); n = 1 (CI None, insufficient_data); n = 2; lower-is-better metric decreasing → `improved`; reproducibility (two invocations → byte-identical `run_stats.json`).

---

## Security & Performance

### Security

| Concern | Mitigation |
|---------|-----------|
| Plugin code execution | Documented as the same trust boundary as `protocol: "script"` SUTs; no sandbox. `gavel judges list` shows provenance. |
| Plugin path traversal | `Path(eval_dir, rel).resolve().is_relative_to(eval_dir.resolve())`, else `ConfigError` (also applies to `json_schema.schema_path`). |
| Entry-point shadowing | Names must be namespaced (`.`), so a package cannot replace a built-in. A type offered by two distributions is registered by neither, and using it fails with both named. |
| Regex DoS | Patterns are author-supplied config, not runtime input, so the risk is documented. Patterns compile once at construction (fail fast). Outputs over 1 MB are truncated for regex matching, with a reasoning note. |
| JSON Schema remote refs | `jsonschema` is configured with a `referencing.Registry` that does **not** retrieve remote `$ref`s; only local/inline refs resolve. |
| Secrets in artifacts | The `config_hash` canonicalization drops `api_key`/`base_url`; `run_stats.json`, `compare_*.json` and `gates.json` never contain judge configs, only names and hashes. |

### Performance

| Concern | Target | Approach |
|---------|--------|---------|
| Stats (per-record judges) | 1,000 scen × 3 var × 3 judges × 3 trials < 5 s total | Vectorized `(B, n)` index gathers; one RNG per cell |
| Population metric CIs and comparisons | ≤ 3 s per (variant, metric) at 1,000 scen; not part of the 5 s figure above | Fast path for mean-decomposable metrics; labels integer-encoded once; recompute capped at `population_bootstrap_samples` (1000) for both the bootstrap and the permutation |
| Permutation | 10,000 × 1,000 per comparison < 0.2 s | Sign matrix in chunks of 2,000 rows to bound memory (~16 MB per chunk) |
| Compare two runs | < 5 s at 1,000 scenarios | Reuses ScoreTable + stats; JSONL streamed |
| Scorers | ≥ 1,000 records/s | Pure Python; regex/schema compiled once per judge instance |
| Memory | < 200 MB extra at 1,000 × 3 × 3 × 3 | Long-form rows (~27k) are small; chunked permutation |

### Observability

- **Logs:**
  - INFO `Computed statistics for {n} judge cells in {s:.2f}s`;
  - INFO per gate result;
  - WARNING for unknown model parameters, low power, and compare compatibility issues;
  - ERROR (with `exc_info`) for statistics failures and plugin load failures.
- **Traces:** `GateStep` is a `Step`, so it gets the standard `safe_execute` span. `compute_run_stats` and `compare_runs` emit spans `stats.compute` and `stats.compare` with attributes `n_cells` and `n_scenarios`.
- **Artifacts:** `run_stats.json` embeds the `StatsConfig` it was computed with (seed, sample counts, levels), for auditability and staleness checks. It deliberately omits timings; the duration goes to the log.

---

## Implementation Sequence

1. **Foundations** *(blocking; P1)*:
   - ModelSettings spike + fix, including the agent-level merge;
   - record identity (`variant_id` key, `model_version`, `trial`) and uniqueness validation;
   - trials loop;
   - `prepare_judge_configs()` extraction with injection (`_gavel_eval_dir`, `field_mapping`) and the preflight hook; validator preflight;
   - `compute_population_metric()`, label normalization, per-variant deterministic metrics, `METRIC_DIRECTION`, `kind` ClassVars;
   - `JudgeSpec` build + `judge_specs.json`;
   - persistence in `ReportRunnerStep`: trial-aware join, external judges in `judges[]`, whole-file `results_judged.jsonl`, `results_deterministic.json`, manifest fields with milestone carry-over;
   - trial-aware autotune join;
   - `ScoreTable` loader with the fixture eval root;
   - `build_report_input()` shared by `run` and `report`, per-variant deterministic table, trial-safe details.
2. **Scorers & plugins** *(parallel with 1; P4)*: `_fields.py`, `Scorer` base + six scorers, `PythonJudge`, registry kinds/sources/entry points, `gavel judges list`, `jsonschema` dependency. Tests construct `JudgeConfig.config` with `_gavel_eval_dir` directly and call `preflight` directly (the conventions from ADR-5 and ADR-6), so they don't wait on P1.
3. **Run statistics** *(depends on 1; P2)*: `stats.py`, `run_stats.py`, `StatsConfig`, `run_stats.json` written in `ReportRunnerStep` and `judge`, `analyze` Scores table, run-summary Scores/Variant-comparison tables, report CI cells + `#comparison` section.
4. **ML metrics** *(depends on 1; parallel with 3; P5)*: averaging, extra classifier/regression metrics, `ClassifierDetails`, probability metrics, direction entries, `_classifier_details.html` partial + one-line include.
5. **Compare & gates** *(depends on 3 for code, and on 2 and 4 being merged for the e2e test and docs sweep; P3)*: `baselines.py`, `compare.py` + markdown, `compare` command, `GatesConfig`, `gates.py`, `GateStep`, validator gate checks, `--fail-under`/`--no-gates`/`--fail-on-regression`, exit codes, e2e gate test, docs/skill/CLI reference sweep.

**Parallel work opportunities:** P1 ∥ P4 from the start; P2 ∥ P5 after P1 merges.

**Known implementation risks:**
- **pydantic-ai `ModelSettings` behavior per provider** (unsupported keys raising vs being ignored). Spike first in P1.
- **P1 is the largest partition and everything statistical waits on it.** Its tasks are ordered so that each lands green on its own.
- **`create_agent` has six callers.** The ModelSettings change must run the conversational and autotune suites (`test_autotune_workflow.py`, `test_conversational_*`), not just oneshot.
- **`prepare_judge_configs` must not mutate the cached eval config.** The current inline code does; a test asserts the config object read from the context is unchanged after preparation.
- **Template contention** on `oneshot.html` across P1/P2/P5. Keep P1's edit minimal; P5 uses a separate partial. The Eval Summary block exists twice in the template today (the per-subject branch and the flat branch); P1 folds the judge and deterministic tables into Jinja macros first, so later partitions edit one copy.
- **Permutation p-value floor:** with `P = 10,000` the smallest p is ~1e-4, so Holm-adjusted p for many judges can be floored. This is documented, and adequate for α = 0.05.

---

## Reflect: P4 `feat/scorer-library` (implementation notes)

- `JudgeRegistry.kind_of_class()` falls back to `"deterministic"` for any class whose MRO contains `DeterministicMetric` when no `kind` ClassVar is declared (P1 has not merged yet); `getattr(cls, "kind", "llm")` otherwise. Added `JudgeRegistry.kind_of(type)`.
- A rejected entry point with a built-in name (e.g. un-namespaced `regex`) is recorded in `_rejected`, but `create()` checks `_registry` first, so the built-in still works. `describe()` lists the rejected row with `status: "rejected"` (kind/source/needs_model are `None`).
- Scorer config keys (`schema_path` confinement, `callable` confinement) read `_gavel_eval_dir` from the judge's `config` dict, which P1's `prepare_judge_configs()` injects into every judge config.
- `json_schema` with an unresolvable `$ref` (remote retrieval is disabled) scores 0.0 with reasoning and logs ERROR rather than raising.
- `PythonJudge.preflight` forwards to a delegated `Judge` subclass's `preflight` if it defines one (function targets have none).
- `tests/integration/test_oneshot_e2e.py` registered a dummy `exact_match`; it now registers `dummy.exact_match`, because `exact_match` is a real built-in.
- Deferred to after P1 merges (task 30): drop the test's own `_gavel_eval_dir` injection and add the "scenario lacks expected value fails validation before any model call" case.

## Reflect: Partition 1 (feat/scoring-foundations)

Divergences and additions made while building P1; later partitions should read these as the final contracts.

- **`prepare_judge_configs(context, *, run_preflight=True) -> PreparedJudges`** lives in `core/steps/judge_runner.py`. `PreparedJudges` has `configs` (prepared copies), `resolved` (the same judges before criteria templating, the input of `config_hash`), `external`, `per_record`, `deterministic` and `eval_dir`. `ValidatorStep` calls it with `run_preflight=False` and constructs every in-process judge itself; `JudgeRunnerStep` calls it with the default, which constructs only the judge classes that define `preflight` and runs the hook.
- **External judges are not injected** with `_gavel_eval_dir` / `field_mapping` (their config is sent to the remote system as `custom_config`; a local path means nothing there). Every in-process judge is injected.
- **GEval's expected-output check** moved to `DeepEvalJudge.preflight` (via `judges/_preflight.py`, which holds `resolve_scenario_field` and `validate_geval_expected_output`; the old private names are still importable from `judge_runner`). Consequence: DeepEval judges are constructed once more at preflight, so a missing API key now surfaces as a `ConfigError` naming the judge.
- **OQ-7 guard** is `find_varying_placeholders(judge_config, scenarios)` in `judge_runner.py`, called by `ValidatorStep` on the `resolved` configs.
- **`JudgeConfig.judge_id`** (property): `system_id or name` for external judges, else `name`. Use it everywhere a judge id is needed.
- **`get_trials(eval_config)`** is in `models/config.py` (not exported from `gavel_ai.models`).
- **Executor progress label** for trials is passed as `variant_id="a trial 2/3"`; `core/executor.py` is unchanged.
- **`core/score_table.py`** also exposes `read_judged_entries(run_dir)` (last entry per record, warns on duplicates); `build_report_input` uses it so the report and the table agree.
- **`results_deterministic.json` is always written** on a judge pass (empty `results` when none), so a re-judge that removed a metric does not leave a stale file.
- **`storage/utils.py::atomic_write_text`** is the shared temp-file + `os.replace` writer (used for judged results, deterministic results, manifest, judge specs).
- **`RunData`** in `report_runner.py` is now an alias of `reporters.report_input.ReportInput`.
- **`DeterministicRunResult.details`** is `Optional[Any]` until P5 types it as `ClassifierDetails`.
- **`JudgeRegistry`** is untouched in P1; `judge_runner` reads `JudgeRegistry._registry.get(...)` in one helper (`_judge_class`) and `judge_specs.py` does the same. P4's `get_class` should replace both call sites when the branches merge.
- **Test infrastructure:** `tests/conftest.py` gained `eval_builder` (real on-disk eval dir) and `fake_llm` (patches `ProviderFactory` in `prompt_processor`); `tests/fixtures/eval_root/support-bot/runs/` holds three fixture runs.

## Reflect: P5 `feat/ml-metrics` (implementation notes)

- **Metrics added** (all in `SKLEARN_METRIC_REGISTRY` and `METRIC_DIRECTION`): classifier `precision`, `recall`, `balanced_accuracy`, `mcc`, `cohen_kappa`, `roc_auc`, `log_loss` (lower), `brier` (lower); regression `root_mean_squared_error`, `median_absolute_error`, `mean_absolute_percentage_error`, `max_error` (all lower). `f1`, `fbeta`, `precision`, `recall` read `params["average"]` (default `weighted`).
- **`metric_params`** are produced by `DeterministicMetric.metric_params_from(cfg)` (classmethod; base returns `{}`), used by both `ClassifierMetric.compute()` and `judge_specs._spec_for`, so the two cannot diverge. Classifier specs always record `average`; `beta` only for `fbeta`; `positive_label` (normalized) when set. The existing P1 test now expects `{"average": "weighted", "beta": 2.0}`.
- **`DeterministicMetric.default_report_metric`** ClassVar (`accuracy`; `mean_absolute_error` for `RegressionMetric`); `_spec_for` reads it, so specs match the live default.
- **Probabilities:** scalar (binary; needs `positive_label`, else `ConfigError` at compute) or dict `{label: p}` with keys normalized; multiclass columns are the sorted keys of the first sample, `roc_auc` is OVR, `brier` is the multiclass sum-over-classes form (sklearn has none). Probabilities outside [0, 1] or non-numeric are "invalid"; only probability metrics skip samples for a bad probability, other metrics just store `probability=None`. `report_metric` in {roc_auc, log_loss, brier} without `probability_field` raises `ConfigError` at construction.
- **Undefined scores:** `compute()` returns `population_score=None` (WARNING logged) when the metric is not computable (e.g. `roc_auc` with one class, which sklearn returns as NaN or raises ValueError). The bootstrap layer can still get NaN from `compute_population_metric` on a degenerate resample.
- **`ClassifierDetails`** lives in `models/runtime.py`; `DeterministicRunResult.details` is typed `Optional[ClassifierDetails]`; `None` when every sample is skipped. `per_class[...]["support"]` is a float.
- **Reporter passthrough** needed no code change: `ReportData.model_dump()` already carries typed `details` into the template. `oneshot.html` has a single added line (`{% include "_classifier_details.html" %}` inside the classifier branch of the deterministic loop, after the sample table). The partial uses inline styles (no new CSS in `oneshot.html`) and shows the "No scorable samples" line when every sample was skipped.
- `tests/test_project_structure.py` has two pre-existing failures in a fresh worktree (empty `docs/cli-reference` and `.github/workflows` directories are untracked); unrelated.


## Reflect: P2 `feat/run-statistics` (implementation notes)

Final contracts for P3 and divergences from the design above.

- **`core/stats.py`** matches the ADR-4 sketch, plus: `percentile_summary(samples, level) -> (lo, hi, se) | None` (ignores non-finite draws; `None` below 2 finite draws), `bootstrap_means`, `bootstrap_mean_ci_se` and `bootstrap_statistic_ci_se` (return `(lo, hi, se)`; the `*_ci` functions are thin wrappers returning `(lo, hi)`), `MDE_MULTIPLIER = 2.8`. A zero-variance input returns `(v, v, 0.0)` without resampling. `within_scenario_std` is the pooled (root-mean) std of per-scenario `ddof=1` standard deviations. `flake_rate` is the share of scenarios with at least 2 trials whose pass/fail differs. `verdict` also returns `no_significant_change` when `delta == 0`. 100% line coverage.
- **`core/run_stats.py` public API** (all re-usable by `compare.py`):
  - `compute_run_stats(table, specs: Mapping[str, JudgeSpec], variants, cfg, *, raw_records=None, log=None) -> RunStats`. `specs` is the dict `load_judge_specs` returns (insertion order = judge order). `raw_records` supplies SUT error counts; without it they are approximated from the table.
  - `load_or_compute_run_stats(run_dir, cfg, *, write=True, variants=None, force=False, fallback_eval_config=None, log=None) -> RunStats`. Reuses `run_stats.json` only when it validates, its `stats_config == cfg`, and no scoring input (`results_judged.jsonl`, `results_deterministic.json`, `judge_specs.json`) has a newer mtime (an addition to the config-equality rule, so a re-judge never serves stale numbers). `variants` defaults to the run's `.config/eval_config.json` snapshot, then first appearance in raw records. Specs are only loaded for runs that have judged results (an unjudged run has none, and asking would warn).
  - `compare_record_cells(baseline, candidate, *, judge_id, kind, higher_is_better, baseline_variant, candidate_variant, cfg, baseline_run=None, candidate_run=None) -> PairedComparison` takes `scenario -> [trial scores]` mappings on each side; `compare_population_cells(baseline_samples, candidate_samples, spec, *, baseline_variant, candidate_variant, cfg, baseline_run=None, candidate_run=None)` takes `PopulationSample` lists. Both leave `p_adjusted=None` and `verdict="insufficient_data"`; `finalize_comparisons(comparisons, cfg) -> list` applies Holm across the list given (one family) and sets verdicts (never mutates its input). Cross-run compare passes the run ids so the RNG key differs from a within-run call. RNG keys: `ci|variant|judge`, `pass|variant|judge`, `delta|...` and `perm|...` over `[baseline_run, baseline_variant, candidate_run, candidate_variant, judge]`.
  - `low_power_note(run_stats) -> str | None` is the UX copy: smallest `n_scenarios` below `stats_config.low_power_scenarios`, with the largest `mde` of the comparisons (or of the judge means when there are none). `PairedComparison.baseline_mean`/`candidate_mean` are over the paired (shared) scenarios, so `delta == candidate_mean - baseline_mean` exactly.
- **Models** (`RunStats`, `VariantStats`, `JudgeStats`, `PairedComparison`, `ScenarioDelta`) are exactly the tech-design field lists; `PairedComparison.verdict` defaults to `insufficient_data`; `top_regressions`/`top_improvements` hold at most `TOP_N = 5` rows, direction-aware (a regression of a lower-is-better metric is a positive delta). `warnings` carries `"{variant} / {judge}: no scored records"`, `"{variant} vs {ref}: {k} scenarios errored on one side only ..."` and an undefined-metric line.
- **Population metrics**: samples with `skipped` or a missing `y_true`/`y_pred` are excluded; `n_errors` of a population cell counts the skipped samples. Classification labels are integer-encoded once per cell (and `positive_label` / `labels` params are mapped through the same codes), except when every sample has a probability, in which case labels stay strings so probability dicts keep their keys. A metric undefined on a resample (raises) is a NaN draw and ignored; the CI is `None` when fewer than 2 draws survive. Vectorized fast path: `accuracy`, `mean_absolute_error`, `mean_squared_error`, `root_mean_squared_error` (the table `_DECOMPOSABLE`). brier/log-loss/etc. deliberately use the generic path because their probability semantics belong to P5; P5 may add entries to `_DECOMPOSABLE` if a metric is exactly a mean of per-sample losses. Population comparison: delta on shared scenarios, paired bootstrap and scenario-swap permutation, both `population_bootstrap_samples` iterations (the p floor is about 1/1001). Measured on 1,000 scenarios: accuracy cells and comparisons take 0.05 s; f1 (generic path) takes about 1.3 s per CI and about 5 s per paired comparison, so the "3 s per (variant, metric)" target holds for cells but not for generic-path comparisons.
- **Where stats are written/read**: `ReportRunnerStep._write_run_stats` calls `load_or_compute_run_stats(write=True, force=True)` after the manifest/run_metadata writes and just before rendering; on failure it logs ERROR with `exc_info`, deletes any stale `run_stats.json` and carries on. `build_report_input(run_dir, eval_ctx, log=None)` sets `ReportInput.run_stats` (read-only; recomputes in memory if the file is absent or stale; `None` on failure). `oneshot judge` gets it through `ReportRunnerStep`. `oneshot run` (after the summary) and `oneshot analyze` (after Run metrics; Scores only, no comparison table) print through `cli/stats_tables.py` (`print_scores`, `print_variant_comparison`, `scores_table`, `comparison_table`, `error_lines`, `STATS_UNAVAILABLE`), which P3 can reuse for Gates output.
- **Logging in CLI paths**: records from module loggers (`logging.getLogger(__name__)`) that propagate to the root logger crash `CliRunner` tests under pytest's `log_cli = true` (the live-log handler swaps `sys.stdout`, so the runner's captured stream is closed). `run_stats` and `build_report_input` therefore accept a `log` logger and the step/CLI pass the application logger. New CLI-path code must do the same.
- **Report**: `OneShotReporter` context gains `has_stats`, `stat_cells` (variant -> judge -> `{mean, ci_low, ci_high, n, n_errors}`), `det_stat_cells` (population cells), `variant_errors`, `comparison_rows` (display strings), `reference_variant`, `ci_percent`, `other_trials` (scenario -> variant -> `[{trial, judgments}]`, trial 0 is the displayed one). Helpers `format_p`, `comparison_row`, `stats_context`, `VERDICT_CHIPS` are module-level in `oneshot_reporter.py`. Template: cells render `mean` plus `[lo, hi] · n N` (the middle dot is the literal character, not an entity); the LLM table heading is now "LLM & Scorer Judges". The jump bar appears only with a comparison and links `#summary`, `#comparison`, `#performance`, `#scenarios`, `#deterministic-judges` (existing section ids are kept rather than the `#details`/`#deterministic` names in `ux.md`). The classifier-details include for P5 is untouched.
- **Validator**: `stats.reference_variant` not in `variants` fails validation. `tests/unit/test_steps.py` mock configs now set `stats.reference_variant = None` (a bare `MagicMock` config otherwise yields a truthy mock).
- **Deferred**: `RunStats` carries no inputs hash (the mtime check stands in); the Code Review and merge step of task 48 is left to the caller.


## Reflect: P3 `feat/compare-and-gates` (implementation notes)

- **Module homes**: `GateResult`/`GateReport` live in `core/gates.py` and `compare.py` imports them (so `CompareResult.gates` needs no forward reference); `gates.py` imports `CompareResult` only under `TYPE_CHECKING`. `GATE_CONDITIONS` (tuple of condition names) is exported from `models/config.py`.
- **`CompareResult`** gained `trials_baseline`, `trials_candidate` and `ci_level` (additive; the renderer needs them). `compare_runs(baseline_dir, candidate_dir, cfg, *, top_n=5, baseline_spec="", eval_name=None)`; raises `ConfigError` on zero shared scenarios. Both sides are restricted to shared scenarios before comparing, so `n_excluded_errors` counts exactly the shared scenarios scored on one side only. Holm family = one candidate variant across judges. Legacy mapping reads the candidate's `results_raw.jsonl` `model_version`s; the candidate-side variant order comes from `.config/eval_config.json`.
- **`resolve_baseline`**: a spec with a path separator resolves against `eval_dir`, then the cwd (absolute paths as is); a bare name tries `runs/<name>` then a directory of that name. Helpers `list_run_dirs`, `read_manifest`, `display_run_id` are public.
- **Gates**: `evaluate_gates` rows for `*`/unset-variant expand from `run_stats.variants` (absolute) or the comparison's candidate variants (regression). A drop beyond the limit with `p_value is None` and `require_significance` fails closed ("cannot assess significance"). `observed` ends with `(unadjusted)` for regression rows. Underpowered note text: `underpowered: at {n} scenarios this run could only detect changes larger than ~{mde:.2f}; a smaller regression would pass.` A run whose gates are all skipped prints `No gates evaluated (k skipped)`.
- **`GateStep(logger, extra_rules)`** reads `run_stats.json` only (missing or invalid means `None`, fail closed). `OneShotWorkflow.execute(gates_enabled=True, extra_rules=())` appends it only when `eval_config.gates` or extra rules exist. `RunContext.gate_report` added to the ABC, `LocalRunContext` and `IterationRunContext`. `StepPhase.GATING = "gating"`.
- **Validator**: structural gate errors (zero/many conditions, `*` with an absolute condition, unknown keys) surface as pydantic `ValidationError`s from `EvalConfig` parsing (path `gates.rules.N`), exit 1 before any model call; unknown judge/variant and `min_pass_rate` without a threshold are `ConfigError`s with `gates.rules[N].field` paths. Unknown top-level keys: WARNING with `difflib` suggestion (cutoff 0.7).
- **CLI**: `compare` uses a dedicated stderr-only logger so `--json` stdout is pure and CliRunner stays safe. `typer.Exit(3)` is raised outside the broad `except Exception` in `run`. `compare` evaluates gates against the baseline passed on the command line, not `gates.baseline`. The compare table collapses padding on terminals narrower than 110 columns (CI logs are 80).
- **Tests**: scorer judges log per scenario through `judges.judge_executor`'s module logger, which crashes `CliRunner` under pytest `log_cli`; `tests/integration/test_trustworthy_scores_e2e.py` sets that logger's `propagate=False`. Run ids have one-second resolution, so the e2e sleeps 1.1 s between runs. Shared on-disk run builder: `tests/run_dir_builder.py`.
- **Not done**: `compare` JSON/markdown do not carry per-side confidence intervals (only paired means); `--fail-on-regression` is not reflected in `CompareResult`.

## Reflect: review fixes (`feat/review-fixes`)

- Underpowered note (FR-5.7) now also fires when the exact permutation test cannot reach significance (`2/2**n >= alpha`, `n <= 12`, significance-required rules) and when the bootstrap SE is 0 with a nonzero delta (the `ptp == 0` shortcut yields `se = mde = 0`).
- `oneshot judge` re-runs delete the stale `gates.json` and `compare_*.json/.md` (with a notice) and keep the manifest's original `timestamp` / `duration_seconds`.
- Conversational variants merge agent-level `model_parameters` like `ScenarioProcessorStep`, so FR-1.1 holds in every workflow.
- A `*` regression rule emits a SKIP row ("not in baseline") per candidate variant/judge cell without a comparison; skips never fail the gate. A NaN delta now reads "metric is undefined", not "no paired scenarios".
- The "judge changed" warning only fires when both runs have a recorded `judge_specs.json`; fallback-derived specs hash differently from resolved ones.
- sklearn warnings are suppressed on degenerate resamples; the "Computed statistics" line is DEBUG.
