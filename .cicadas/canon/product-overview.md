# Product Overview

> Canon document. Updated by the Synthesis agent at the close of each initiative.

## What This Is

Gavel-AI is an open-source, provider-agnostic AI evaluation framework designed for testing LLM applications locally and in production. It enables developers to run structured evaluations across multiple AI providers (Claude, GPT, Gemini, Ollama) using consistent workflows and "LLM-as-a-judge" scoring.

## Why It Exists

Measuring the quality of LLM outputs is notoriously difficult due to non-deterministic behavior and the lack of traditional assertions. Gavel-AI provides a structured, git-friendly, and local-first alternative to proprietary evaluation platforms, allowing teams to build authoritative benchmarks and catch regressions before deployment.

---

## Users & Journeys

### AI Evaluation Engineer — The Architect

**Who they are:** A developer or data scientist responsible for the overall quality and safety of an LLM application. They care about scalability, reproducibility, and robust statistical evidence.

**Their journey:** They integrate Gavel-AI into their CI/CD pipeline or local dev workflow. They define large sets of scenarios, configure multiple judges, and analyze performance across model variants to make data-driven decisions about model upgrades.

**Key needs:**
- Parallel execution of large scenario batches.
- Reproducible runs with immutable artifacts.
- Integration with standard observability tools (OpenTelemetry).
- CI gating on regressions against a milestone baseline, with confidence intervals and significance rather than raw mean differences.

---

### Prompt/Product Engineer — The Optimizer

**Who they are:** A developer focused on iterating on the specific behavior and tone of an AI agent. They care about speed of iteration and qualitative feedback.

**Their journey:** They use Gavel's CLI to scaffold new evaluations and quickly test system prompt variations. Success for them is seeing a "clear winner" indicated in a Jinja2-generated report after a 5-minute local run. With inline variants they compare models, parameters (e.g. temperature) and prompt versions (`assistant:v1` vs `assistant:v2`) side by side in one run, declaring each arm in `eval_config.json` instead of a hand-written agent per combination; teams testing an external system compare two endpoints, builds, commands or engines (via script `env`) in one run with no dispatch code in the subject.

**Key needs:**
- Simple CLI for scaffolding and execution.
- Human-readable artifacts (JSON/YAML/Markdown).
- Clear, visual reporting of judge reasoning.

---

## Core Features (Current)

| Feature | Description | Status |
|---------|-------------|--------|
| OneShot Workflow | Batch processing of single-turn prompts against scenarios. | Shipped |
| Conversational v2 | Multi-turn interaction evaluation support. | Shipped |
| Provider Agnostic | Support for Claude, GPT, Gemini, and Ollama via Pydantic-AI. | Shipped |
| DeepEval Judges | 11 judge types including toxicity, conversational completeness, and turn relevancy. Markdown-based judge config loading and `{{key}}` criteria templating. | Shipped |
| Local-First Storage | Filesystem-based artifact storage for human-readable run history. | Shipped |
| OpenTelemetry | Native instrumentation for distributed tracing and performance metrics. | Shipped |
| Autotune v3 | Automated optimization of prompts and model parameters. | Beta |
| Trustworthy Scores | Every score carries uncertainty: scenario-cluster bootstrap CIs, repeat `trials`, paired variant comparison (delta, CI, permutation p-value, Holm-adjusted verdict), low-power and flake-rate notes, shown in the console and HTML report. | Shipped |
| Run Compare | `gavel oneshot compare` pairs a run against a baseline (`milestone`, `previous`, run id or path), writes JSON + GitHub-flavoured markdown, lists top regressions. | Shipped |
| CI Gates | `gates` in `eval_config.json` and `--fail-under JUDGE=VALUE` fail a run with **exit code 3** on absolute or regression rules; gates fail closed and flag underpowered passes. | Shipped |
| Scorer Library & Plugins | Model-free judges (`exact_match`, `contains`, `regex`, `text_similarity`, `json_valid`, `json_schema`), `type: "python"` custom judges (in-process, same trust as script SUTs) and `gavel_ai.judges` entry-point plugins; `gavel judges list`. | Shipped |
| Classical-ML Metrics | Per-variant classifier/regression population metrics (precision, recall, MCC, kappa, ROC AUC, log loss, Brier, RMSE, ...), confusion matrix and per-class table, with CIs and comparisons. | Shipped |
| Inline Variants | A `variants` entry can be `{id, agent or model, set}` overriding the model, `model_parameters.*` or prompt version (local) or transport keys of the subject config (external: http endpoint/method/headers/auth, script command/env/timeout). One run, one scenario snapshot, one set of judges, paired statistics. Overrides validated before any call; resolved variants recorded in `.config/variants.json`. Multi-run "studies" intentionally not adopted. | Shipped (0.5.0) |
| External Runner | Delegate task execution and judging to systems outside gavel's process via `test_subject_type: "external"` with `protocol: "http"` (HTTP endpoint) or `protocol: "script"` (subprocess). Two-tier failure model with configurable abort-on-failure flags. Scaffold base classes (`RemoteSystemUnderTest`, `ScriptSystemUnderTest`) for building compliant external systems. External variants are labels (no model needed); each request carries `metadata.variant_id`; `processor_output` is the subject's `result.output`. | Shipped |

## Out of Scope (Intentional)

- **Proprietary SaaS Platform** — Gavel is intentionally local-first and open-source to ensure data privacy and tool portability.
- **Production Monitoring (Live)** — While Gavel uses OTel, its primary focus is pre-deployment evaluation and benchmarking, not real-time production traffic monitoring.
- **Model Training/Fine-tuning** — Gavel evaluates model behavior but does not handle the training process itself.
- **Multi-run experiment "studies"** — arms are compared as variants inside one run (comparability by construction, interleaved execution); cartesian grid syntax and per-variant scenarios/judges are also out of scope.

---

## Success Criteria

- **Zero-regress detection**: Successfully identifying performance drops in model upgrades, statistically (paired, significance-tested, direction-aware) and automatically (CI gates, exit code 3).
- **Trustworthy numbers**: no score is presented without its uncertainty; runs are reproducible byte-for-byte for a given `stats.seed`.
- **Evaluation Speed**: Running local benchmarks in < 5 minutes for typical scenario sets.
- **Artifact Portability**: Run results remaining human-readable and versionable in Git.

---

## Open Questions

- **Hard comparability checks in compare** — refuse by default when the scenario set or a judge `config_hash` differs (today: shared scenarios + warning). — Candidate follow-on
- **Per-side CIs in compare output** — `compare` JSON/markdown carry paired means only. — Deferred
- **Faster population-metric comparisons** — generic-path metrics (e.g. f1) take seconds per comparison at 1,000 scenarios. — Deferred
- **Cloud Storage** — When will S3/Database storage adapters be required for team collaboration? — Post-v1
- **Real-world Parity** — How much does local evaluation performance correlate with production user experience? — ongoing research

