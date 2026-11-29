# Feature Gaps: Toward a Rock-Solid Generalized AI/ML Eval Framework

_Written 2026-11-28 from a review of the config/output specs, the product overview, the CLI, and
the core run/judge steps, plus a search of the rest of `src/` for each candidate gap. The
conversational and telemetry internals were not read line by line._

## Summary

The pipeline plumbing (run → judge → analyze → report, external SUTs, error policy) is solid.
What's missing is mostly the layer that makes a result trustworthy and comparable.

Suggested first three: **1, 2 and 3**. They turn "a tool that produces scores" into "a tool whose
scores you can gate a release on". Gap 5 is the next most important for credibility.

## Gaps, in priority order

### 1. Statistical rigor

There are no repeated trials per scenario, no seeds, no confidence intervals, and no significance
tests between variants. Reports show a bare `avg_score` (`src/gavel_ai/reporters/jinja_reporter.py:191`),
so a 0.82 vs 0.79 difference can't be distinguished from noise.

**Add:** `trials: N`, bootstrap confidence intervals, and paired comparisons across variants.

### 2. Run comparison and regression gating

The product overview names "zero-regress detection" as a success criterion, but there is no
`compare` or baseline command. `milestone` only stars a run, and `oneshot run` exits 0 whatever
the scores are.

**Add:** `gavel compare --baseline <milestone>` with per-scenario diffs, plus `--fail-under` /
`--fail-on-regression` exit codes for CI.

### 3. Scorer breadth and a plugin path

Judges are DeepEval LLM metrics plus `classifier` (accuracy/f1/fbeta) and `regression`
(MAE/MSE/R²). There is no exact-match, regex, JSON-schema validation, or embedding/text
similarity. The `JudgeConfig` docstring mentions `custom.my_judge`, but only DeepEval types are
registered (`src/gavel_ai/judges/__init__.py:20`) and nothing loads a user's Python scorer from
config.

For the "ML" half, there is also no confusion matrix, per-class precision/recall, AUC,
calibration, or ranking metrics (NDCG/MRR).

**Add:** built-in deterministic scorers, a config-driven way to load custom Python scorers, and a
fuller classical-ML metric set.

### 4. A real dataset layer

`scenarios.source` is effectively `file.local` only. There are no tags, splits, sampling, or
dataset version hash in the manifest, and no slice breakdowns in reports (score by category or
difficulty).

The `--scenarios` flag on `oneshot run` is declared but never passed to the workflow
(`src/gavel_ai/cli/commands/oneshot.py:180`).

**Add:** tags/splits/sampling, a dataset hash in the manifest, slice breakdowns in reports, more
sources, and a working scenario filter.

### 5. Judge validation

Nothing measures whether the LLM judges are right. Without this, every LLM-judged score is
unanchored.

**Add:** human-label import, judge-vs-human agreement (kappa/correlation), inter-judge agreement,
and a "judge the judge" run against a gold set.

### 6. Resume, caching, and cost

Autotune can resume, but oneshot can't; a crash at scenario 900 of 1000 means starting over.
There is no response cache keyed on prompt, model, and params, so re-judging or tweaking one
judge re-pays for everything. Cost tracking is explicitly zeroed
(`src/gavel_ai/judges/deepeval_judge.py:142`), and `analyze` reports tokens but not dollars.

**Add:** oneshot resume, a response cache, and cost reporting.

### 7. Agent and tool evaluation, and richer inputs

There is no notion of tool calls, trajectories, or intermediate steps, so only final text can be
scored. `PromptInput` is always built with `system=None`
(`src/gavel_ai/core/steps/scenario_processor.py:211`); `.cicadas/todo.md` already flags
system+user prompts. There is no multimodal input and no structured-output SUTs.

**Add:** system+user prompt schema, trajectory/tool-call capture and scoring, multimodal inputs,
structured outputs.

### 8. A true experiment matrix

Only `test_subjects[0]` executes, and variants are models only. Prompt-version × model ×
parameter grids can't be run in one run, and the judge-pooling quirk across subjects is a symptom
of that. This is what delivers the "clear winner" the Optimizer persona wants.

**Add:** first-class multi-subject execution and grid runs, with judges scoped per subject.

### 9. Finish conversational, and expose a Python API

`gavel conv create` prints "Scaffolding implementation pending", there is no `conv run`, and
`ConversationalProcessingStep` isn't wired into any workflow, despite the overview listing
Conversational v2 as shipped.

Separately, `src/gavel_ai/__init__.py` exports nothing, so there is no `evaluate()` entry point
or pytest integration for library users. Its `__version__` also says 0.1.0 while `pyproject.toml`
says 0.3.0.

**Add:** a wired conversational workflow and CLI, a public Python API, and a single version source.
