## Purpose

Core logic of the Gavel-AI framework. This slice contains the business logic for evaluation workflows, judging mechanisms, storage abstractions, and the CLI presentation layer. Most feature development and bug fixes will touch this slice.

## Included Paths

- `src/gavel_ai/`

## Common Neighbor Slices

- `tests/`: Integration and unit tests for this core logic.
- `_bmad/`: Orchestration and dev-time infrastructure.

## First Files To Inspect

- `src/gavel_ai/core/executor.py`: The main orchestration hub.
- `src/gavel_ai/cli/main.py`: CLI entry point and command registration.
- `src/gavel_ai/core/contexts.py`: Artifact lifecycle management (incl. `.config/` snapshot and `variants.json`).
- `src/gavel_ai/core/variants.py`: The variant resolver (string and inline variants) shared by validator, processor and snapshot.
- `src/gavel_ai/core/steps/report_runner.py`: Persists judged/deterministic/spec/stats artifacts, then renders.
- `src/gavel_ai/core/score_table.py` and `core/stats.py`: Single score loader and the pure statistics functions.
- `src/gavel_ai/core/compare.py`, `core/gates.py`, `core/steps/gate_step.py`: Cross-run comparison and CI gates (exit 3).
- `src/gavel_ai/judges/judge_registry.py`: Judge types, kinds, sources, entry-point plugins.
