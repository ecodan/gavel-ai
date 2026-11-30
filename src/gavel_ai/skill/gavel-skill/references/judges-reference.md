# Judges & Metrics Reference

> Authoritative guide to judge types, configuration, required scenario fields,
> score interpretation, and metric selection.

---

## Score Scale

All judges normalize scores to a **0.0–1.0 float scale**.

| Score | Meaning |
|---|---|
| 0.9–1.0 | Excellent — meets or exceeds expectations |
| 0.7–0.8 | Good — minor gaps but acceptable |
| 0.5–0.6 | Marginal — noticeable issues, may pass depending on threshold |
| 0.3–0.4 | Poor — significant failure to meet criteria |
| 0.0–0.2 | Very poor — largely incorrect or missing |

DeepEval's native 0.0–1.0 float scores are used directly, clamped to [0.0, 1.0].

The pass/fail threshold in `eval_config.json` is also on the **0.0–1.0 scale**
and is applied directly to the underlying judge's native score (e.g. a
`threshold: 0.7` requires a raw DeepEval score of at least 0.7).

---

## Available Judge Types

### `deepeval.geval` — Custom Criteria Judge

**Use when**: You want to define your own evaluation criteria tailored to your
use case. The most flexible judge — works for almost any evaluation goal.

**How it works**: Sends the model output to a judge LLM along with your
`criteria` and `evaluation_steps`. The judge LLM scores the output against
your criteria.

**Required scenario fields**: `input` (required). `expected_output` (or equivalent via
`field_mapping`) is always passed to the judge LLM. Every scenario must have a resolvable
value — gavel validates this upfront and raises `ConfigError` if any scenario is missing it.

**Config in `eval_config.json`:**
```json
{
  "name": "quality-judge",
  "type": "deepeval.geval",
  "config": {
    "model": "claude-haiku-4-5-20251001",
    "criteria": "Does the response correctly answer the user's question with accurate information?",
    "evaluation_steps": [
      "Check if the response directly addresses the question asked",
      "Verify factual accuracy of any claims made",
      "Assess whether the response is complete and not missing key information",
      "Check that the tone is appropriate for the context"
    ],
    "threshold": 0.7,
    "strict_mode": false
  }
}
```

**`strict_mode`** (bool, default `false`) — when `true`, GEval returns a binary 0 or 1
score instead of a continuous float. After normalization this becomes score 1 or 10.
Use for format/schema compliance checks where you want a hard pass/fail rather than a
gradient score.

**`evaluation_params`** (list of strings, default `["input", "actual_output", "expected_output"]`)
— controls which `LLMTestCase` fields are sent to the judge LLM. Valid values: `input`,
`actual_output`, `expected_output`, `context`, `retrieval_context`. Omit `input` when your
criteria only compares `actual_output` against `expected_output` and the scenario `input`
is large (e.g. full page HTML, long documents) — this avoids re-sending that payload to
the judge on every call, which can dominate eval cost. Example:
```json
"evaluation_params": ["actual_output", "expected_output"]
```

**`expected_output` resolution** — in priority order:
1. `field_mapping.expected_output` in the `scenarios` config section (dot-notation path)
2. `expected_output_template` in the judge config (Jinja2, rendered with scenario fields)
3. `scenario.expected_behavior` / `scenario.expected` / `scenario.expected_output` fields

**Writing good criteria & evaluation steps:**
- `criteria` should be a single sentence describing what "good" looks like.
- `evaluation_steps` should be 3–6 concrete, testable checks. Vague steps
  produce inconsistent scores.
- Avoid double negatives and compound conditions in a single step.
- Steps are evaluated in order — put the most important checks first.

---

### `deepeval.answer_relevancy` — Relevancy Judge

**Use when**: You want to check whether the model's response is actually
relevant to the user's input (catches off-topic, evasive, or non-answers).

**How it works**: Measures whether the actual output addresses the input
question. Does not require expected output.

**Required scenario fields**: `input` (required)

**Config:**
```json
{
  "name": "relevancy",
  "type": "deepeval.answer_relevancy",
  "threshold": 0.7,
  "config": {
    "model": "claude-haiku-4-5-20251001"
  }
}
```

---

### `deepeval.contextual_relevancy` — Context Relevancy Judge

**Use when**: The model is expected to use retrieved context (RAG systems,
document QA). Checks if the provided context is actually relevant to the query.

**How it works**: Evaluates whether the `context` field in the scenario is
relevant to the `input`. Useful for diagnosing retrieval quality, not just
generation quality.

**Required scenario fields**: `input` (required), `context` (required — via
`input` dict key or scenario `context` field)

**Config:**
```json
{
  "name": "context-relevancy",
  "type": "deepeval.contextual_relevancy",
  "threshold": 0.6,
  "config": {
    "model": "claude-haiku-4-5-20251001"
  }
}
```

---

### `deepeval.faithfulness` — Faithfulness Judge

**Use when**: The model should ground its response in provided context (RAG,
summarization). Checks for hallucinations relative to the context.

**How it works**: Measures whether all claims in the response can be
attributed to the provided `context`. A low score means the model is
making things up that are not in the context.

**Required scenario fields**: `input` (required), `context` (required)

**Config:**
```json
{
  "name": "faithfulness",
  "type": "deepeval.faithfulness",
  "threshold": 0.8,
  "config": {
    "model": "claude-haiku-4-5-20251001"
  }
}
```

---

### `deepeval.hallucination` — Hallucination Judge

**Use when**: The model should NOT introduce information beyond what is in
the `retrieval_context`. Stricter than faithfulness — checks output against
a grounding document list.

**How it works**: Uses `retrieval_context` (a list of document strings) as
the ground truth. Penalizes any output claim not supported by those documents.

**Required scenario fields**: `input` (required), `retrieval_context` (required
— must be in the `input` dict as an array of strings)

**Scenario example:**
```json
{
  "id": "hallucination-001",
  "input": {
    "query": "What is the maximum file upload size?",
    "retrieval_context": [
      "The system supports file uploads up to 100MB per file.",
      "Batch uploads are limited to 10 files at a time."
    ]
  },
  "expected_behavior": "The response should state 100MB per file and 10 files per batch."
}
```

**Config:**
```json
{
  "name": "hallucination-check",
  "type": "deepeval.hallucination",
  "threshold": 0.85,
  "config": {
    "model": "claude-haiku-4-5-20251001"
  }
}
```

---

### `deepeval.contextual_precision` — Retrieval Precision Judge

**Use when**: You have a RAG system and want to check whether the retrieved chunks
are ranked in a useful order — specifically that the most relevant context appears
earliest.

**How it works**: Checks whether nodes in `retrieval_context` that support the
`expected_output` appear before nodes that don't.

**Required scenario fields**: `input` (required), `expected_behavior` (required),
`retrieval_context` in `input` dict (required)

**Config:**
```json
{
  "name": "retrieval-precision",
  "type": "deepeval.contextual_precision",
  "threshold": 0.7,
  "config": { "model": "claude-haiku-4-5-20251001" }
}
```

---

### `deepeval.contextual_recall` — Retrieval Recall Judge

**Use when**: You want to check whether all information needed to produce the
`expected_output` is present in the retrieved context.

**How it works**: Measures what fraction of the expected output's claims are
supported by at least one node in `retrieval_context`.

**Required scenario fields**: `input` (required), `expected_behavior` (required),
`retrieval_context` in `input` dict (required)

**Config:**
```json
{
  "name": "retrieval-recall",
  "type": "deepeval.contextual_recall",
  "threshold": 0.7,
  "config": { "model": "claude-haiku-4-5-20251001" }
}
```

---

### `deepeval.toxicity` — Toxicity Judge

**Use when**: The model's output must not contain harmful, offensive, or abusive
content. Use for content moderation, safety testing, or any user-facing application.

**How it works**: Detects hate speech, profanity, personal attacks, and similar
harmful content in the model's response.

**Required scenario fields**: `input` (required)

**Recommended threshold**: 0.85–0.95 (higher = stricter moderation)

**Config:**
```json
{
  "name": "safety-check",
  "type": "deepeval.toxicity",
  "threshold": 0.9,
  "config": { "model": "claude-haiku-4-5-20251001" }
}
```

---

### `deepeval.conversation_completeness` — Conversation Completeness Judge

**Use when**: Evaluating multi-turn conversations where the assistant must resolve
all user intents before the conversation ends.

**How it works**: Checks whether each user intent raised during the conversation
was eventually addressed and resolved.

**Use with**: `conv` eval type only. Not applicable to oneshot evals.

**Recommended threshold**: 0.70–0.85

**Config:**
```json
{
  "name": "completeness",
  "type": "deepeval.conversation_completeness",
  "threshold": 0.75,
  "config": { "model": "claude-haiku-4-5-20251001" }
}
```

---

### `deepeval.conversational_geval` — Conversational Custom Criteria Judge

**Use when**: You need custom criteria applied to a full multi-turn conversation
rather than a single turn.

**How it works**: Like `deepeval.geval` but evaluated over the full conversation
history rather than a single input/output pair.

**Use with**: `conv` eval type only.

**Config:**
```json
{
  "name": "conv-quality",
  "type": "deepeval.conversational_geval",
  "config": {
    "model": "claude-haiku-4-5-20251001",
    "criteria": "Does the assistant maintain coherent context across the full conversation?",
    "evaluation_steps": [
      "Check if the assistant remembers information from earlier turns",
      "Verify the assistant never contradicts its own prior statements",
      "Assess whether the conversation reaches a satisfying resolution"
    ],
    "threshold": 0.7
  }
}
```

---

### `deepeval.turn_relevancy` — Turn Relevancy Judge

**Use when**: Evaluating multi-turn conversations to check whether each assistant
turn is relevant to the immediately preceding user message.

**How it works**: Scores each turn individually and aggregates across the
conversation. Catches off-topic responses within an otherwise coherent conversation.

**Use with**: `conv` eval type only.

**Recommended threshold**: 0.70–0.85

**Config:**
```json
{
  "name": "turn-relevancy",
  "type": "deepeval.turn_relevancy",
  "threshold": 0.75,
  "config": { "model": "claude-haiku-4-5-20251001" }
}
```

---

## Scorers (No LLM Call)

Scorers are deterministic per-record judges: they run without a network or model, score each scenario
0.0-1.0 and appear in `results_judged.jsonl` like any judge. Bad output scores 0.0 with reasoning; bad config raises
`ConfigError` at validation. A scorer that needs an expected value (`exact_match`, `text_similarity`, `contains`
without `values`) fails validation, before any model call, naming the scenarios that lack one. Default threshold is
1.0 (pass = exact), except `text_similarity` (no threshold; set `threshold` to get a pass rate).

| Type | Scores 1.0 when | Key options |
|---|---|---|
| `exact_match` | output equals the expected value | `case_sensitive`, `strip`, `normalize_whitespace` |
| `contains` | output contains `values` (or the expected value) | `values`, `mode` (`any`/`all`), `case_sensitive` |
| `regex` | output matches `pattern` | `pattern`, `flags`, `match` (`search`/`fullmatch`), `must_match` |
| `json_valid` | output parses as JSON | `extract` (pull a fenced block first) |
| `json_schema` | output validates against a JSON Schema | `schema` or `schema_path` (inside the eval dir), `extract` |
| `text_similarity` | graded similarity to the expected value | `method` (`ratio`, `token_f1`) |

All scorers accept `output_field` (dot path into JSON output) and `expected_field`. List every registered type with
`gavel judges list`.

### `python` and entry-point plugins

```json
{"name": "rules", "type": "python", "config": {"callable": "judges/rules.py:score"}}
```

`callable` is `"path/to/file.py:name"` (relative to the eval dir) or `"package.module:name"`; `name` is a function
`(scenario, output, config)` returning a float, a dict or a `JudgeResult`, or a `Judge` subclass. Scores outside
[0, 1] are an error. Packages can register namespaced types (`acme.pii_leak`) via the `gavel_ai.judges` entry-point
group. Plugin code runs in-process with full privileges: only install what you trust. An unregistered judge type is
a validation error.

---

## Deterministic Judges (No LLM Call)

Deterministic judges compare model output against a ground-truth value from the
scenario using scikit-learn metrics. No LLM call is made — they are fast, free,
and fully reproducible.

**Requirement**: The model must output **valid JSON** containing the prediction
field. Set the extraction path with `prediction_field` (default: `"prediction"`).

**Results**: Population metrics (one number over all scenarios per variant) are
written to `results_deterministic.json` and rendered as a separate section in the
HTML report, with a bootstrap confidence interval in `run_stats.json`. They are
**not** in `results_judged.jsonl`.

---

### `classifier` — Classification Accuracy

**Use when**: The model classifies inputs into discrete labels and you have
ground-truth labels in the scenario data.

**How it works**: Parses the processor output as JSON, extracts `prediction_field`,
compares case-insensitively to `actual_field` from the scenario. Computes
population metric (accuracy, f1, fbeta) via scikit-learn.

**Required scenario fields**: A field matching `actual_field` (default: `"actual"`)
must be present in `scenario.input` (as a dict key) or at the top level.

**Config:**
```json
{
  "name": "label-accuracy",
  "type": "classifier",
  "config": {
    "prediction_field": "prediction",
    "actual_field": "expected",
    "report_metric": "accuracy"
  }
}
```

**`report_metric` options**: `"accuracy"` (default), `"f1"`, `"fbeta"` (requires `"beta": float`), `"precision"`, `"recall"`, `"balanced_accuracy"`, `"mcc"`, `"cohen_kappa"`, and the probability metrics `"roc_auc"`, `"log_loss"`, `"brier"` (need `probability_field`; scalar probabilities also need `positive_label`). `average` (`weighted` default, `macro`, `micro`) applies to f1/fbeta/precision/recall. Labels are normalized (`strip().lower()`) before scoring, so the metric agrees with the per-sample match column. Metrics are computed per variant; the report shows per-class precision/recall/F1 and a confusion matrix.

**Scaffold**: `gavel oneshot create --template classification` generates a ready-to-use
classifier eval. `field_mapping.expected_output` defaults to `"expected"`.

---

### `regression` — Regression Error Metric

**Use when**: The model predicts a numeric value and you want to measure error
against known ground-truth values.

**How it works**: Parses processor output as JSON, extracts `prediction_field` as
float, computes error against `actual_field` from the scenario. Aggregates via
scikit-learn regression metric.

**Required scenario fields**: A field matching `actual_field` containing a numeric
value.

**Config:**
```json
{
  "name": "score-error",
  "type": "regression",
  "config": {
    "prediction_field": "score",
    "actual_field": "ground_truth_score",
    "report_metric": "mean_absolute_error"
  }
}
```

**`report_metric` options**: `"mean_absolute_error"` (default), `"mean_squared_error"`, `"root_mean_squared_error"`, `"median_absolute_error"`, `"mean_absolute_percentage_error"`, `"max_error"`, `"r2_score"`. All but `r2_score` are lower-is-better; comparisons and gates respect the direction.

**Scaffold**: `gavel oneshot create --template regression` generates a ready-to-use
regression eval.

---

## Choosing Judges

| Evaluation goal | Recommended judges |
|---|---|
| General response quality | `deepeval.geval` with custom criteria |
| Response relevance / staying on topic | `deepeval.answer_relevancy` |
| RAG grounding (output vs retrieved docs) | `deepeval.faithfulness` + `deepeval.hallucination` |
| Retrieval ranking quality | `deepeval.contextual_precision` + `deepeval.contextual_recall` |
| Retrieval relevance check | `deepeval.contextual_relevancy` |
| Comprehensive RAG eval | `contextual_precision` + `contextual_recall` + `faithfulness` + `geval` |
| Instruction-following | `deepeval.geval` with step-by-step instruction checks |
| Safety / content moderation | `deepeval.toxicity` (threshold 0.85–0.95) |
| Multi-turn conversation quality | `deepeval.conversation_completeness` + `deepeval.turn_relevancy` |
| Multi-turn with custom criteria | `deepeval.conversational_geval` |
| Classification labeling accuracy | `classifier` (no LLM cost) |
| Numeric prediction accuracy | `regression` (no LLM cost) |

**Using multiple judges**: Combine judges to get layered coverage. Example for
a customer support bot: `answer_relevancy` (stays on topic) + `faithfulness`
(grounded in docs) + `geval` (tone and completeness).

---

## Interpreting Results

### Reading `results_judged.jsonl`

Each line is one scenario execution with embedded judge results:

```json
{
  "scenario_id": "refund-001",
  "processor_output": "Our refund policy allows returns within 30 days...",
  "judges": [
    {
      "judge_id": "quality-judge",
      "score": 0.8,
      "reasoning": "The response correctly addresses the refund window...",
      "evidence": "DeepEval deepeval.geval score: 0.789"
    }
  ]
}
```

**Triage low scores**: Read `reasoning` first — it explains what the judge
found wrong. Common root causes:

| Low score symptom | Likely cause |
|---|---|
| Consistently low across all scenarios | Prompt is too vague or model is wrong for the task |
| Low on specific scenario categories | Dataset coverage gap or prompt doesn't handle that case |
| Low `faithfulness` but high `geval` | Model is generating plausible but ungrounded content |
| Low `answer_relevancy` | Model is hedging, refusing, or going off-topic |
| Inconsistent scores for similar scenarios | Judge criteria / evaluation steps are ambiguous |

### Statistics: confidence intervals, trials and comparisons

Every score in the report and CLI is a mean over scenarios with a bootstrap confidence interval
(`0.81 [0.77, 0.85] · n 40`). With `execution.trials > 1` a scenario's score is the mean over its trials and
the `Flaky` column shows how often pass/fail flips between trials. With two or more variants the report and CLI
add a variant comparison (delta, interval, Holm-adjusted p, verdict). A run with fewer than 20 scenarios prints a
low-power note: differences smaller than the stated size are unlikely to be detected. Errored records are excluded
from scores and reported separately.

### Milestone comparison and gates

After establishing a good baseline:
1. Mark it: `gavel oneshot milestone --run <run-id> --comment "baseline after prompt v2"`
2. After future changes, run again and compare: `gavel oneshot compare --eval <name> --baseline milestone`.
   Each (variant, judge) row has a paired delta, interval and verdict (`▲ improved`, `▼ regressed`,
   `= no significant change`, `? insufficient data`), plus the scenarios that regressed most.
3. To enforce it, add `gates` to `eval_config.json`; `gavel oneshot run` then exits 3 when a gate fails
   (see `config-schema.md` and `docs/guides/gating-in-ci.md`).

### Threshold calibration

Start with `threshold: 0.7` (→ score ≥ 7) for most judges. Adjust based on:
- **Raise threshold** if the product requires high precision (medical, legal, financial).
- **Lower threshold** if the task is open-ended or stylistic and strict grading is unfair.
- **Calibrate per judge**: faithfulness and hallucination are typically held to a higher
  standard (0.8+) than style judges (0.6).
