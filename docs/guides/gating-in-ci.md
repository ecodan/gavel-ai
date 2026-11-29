# Gating in CI

Use gates to fail a CI job when an evaluation gets worse. A gate is a rule in `eval_config.json` (`gates`); `gavel oneshot run` evaluates the rules after the report is written and **exits with code 3 when any gate fails**. Exit code 1 still means gavel itself failed (bad config, provider error), and 2 is a usage error, so a pipeline can tell "quality regressed" from "the tooling broke".

## 1. Absolute gates

No baseline needed. Fail the job when a judge's mean is too low or the system under test errors too often:

```json
"gates": {
  "max_error_rate": 0.02,
  "rules": [
    {"judge": "correctness", "min_mean": 0.80},
    {"judge": "correctness", "min_pass_rate": 0.90},
    {"judge": "tone", "min_ci_low": 0.75}
  ]
}
```

`min_ci_low` gates on the lower bound of the confidence interval, so a lucky small sample does not pass. For a quick one-off check use `--fail-under correctness=0.8` (a `min_mean` rule; repeatable) with no config.

## 2. Regression gates

A `max_regression` rule compares the run with a baseline run, scenario by scenario:

```json
"gates": {
  "baseline": "milestone",
  "rules": [{"judge": "*", "max_regression": 0.02}]
}
```

The rule fails when a judge is worse than the baseline by more than 0.02 **and** the drop is statistically significant (`require_significance`, on by default; the unadjusted p-value is compared with `stats.alpha`). `judge: "*"` covers every judge. Direction is respected: for a lower-is-better metric such as MAE, a rise is a regression.

Mark a good run as the baseline once:

```bash
gavel oneshot milestone --run run-20261120-091500 --comment "prod 2026-11"
```

`baseline` accepts a run id, `"milestone"` (the newest milestone run), `"previous"` (the run before this one) or a **path to a run directory**. With no baseline, regression rules are skipped (`on_missing_baseline: "skip"`, the default) or fail (`"fail"`; use this once a baseline is committed so a missing one cannot pass silently).

## 3. A baseline in CI

`.gavel/` is normally gitignored, so a fresh CI checkout has no runs and nothing to compare with. Give CI the baseline run directory some other way, and point `gates.baseline` at it:

- **Commit a copy** of the milestone run directory, for example `.gavel/evaluations/support-bot/baselines/prod/` (copy `runs/<run-id>/`; it needs `results_judged.jsonl`, `results_raw.jsonl`, `judge_specs.json`, `manifest.json` and, if you use classifier or regression metrics, `results_deterministic.json`). Then:

  ```json
  "gates": {"baseline": "baselines/prod", "on_missing_baseline": "fail",
            "rules": [{"judge": "*", "max_regression": 0.02}]}
  ```

  A relative path is resolved against the eval directory (then the working directory); an absolute path works too.
- **Or restore it from a cache or artifact store** into that path before the run, and refresh it from the default branch after a green run.

To move the baseline forward, copy the new run directory over the old one and commit it.

## 4. Scenario counts: can a gate catch the regression?

A regression gate can only fire if the suite is large enough to see the drop. With few scenarios the confidence interval of the difference is wide and a real regression of 0.02 is indistinguishable from noise. The Scores output prints a low-power note under 20 scenarios, and a gate that **passes** while the comparison could not have detected a regression of the configured size carries a note on its row:

```
↳ correctness / haiku: underpowered: at 40 scenarios this run could only detect changes larger than ~0.03; a smaller regression would pass.
```

As a rule of thumb the smallest detectable change shrinks with the square root of the scenario count: if the note appears, either raise the limit to what the suite can detect, add scenarios, or raise `execution.trials` (more trials reduce noise within a scenario, but not scenario-to-scenario variation). Compare the `mde` in `compare_<baseline>.json` with the limit you set.

## 5. In a pipeline

```bash
uv run gavel oneshot run --eval support-bot
status=$?
# 0 = passed, 3 = a gate failed, anything else = gavel error
if [ $status -eq 3 ]; then echo "Quality gate failed"; fi
exit $status
```

The run still writes `report.html`, `run_stats.json`, `gates.json` and (for regression rules) `compare_<baseline>.json` / `.md`, so upload the run directory as a CI artifact. `gates.json` lists each rule with its observed value, so the failing row is visible without opening the report.

To compare two runs ad hoc, without re-running, use `gavel oneshot compare --eval support-bot --baseline previous` (`--json` for machines, `--fail-on-regression` to exit 3 on any regressed verdict). `compare` evaluates the configured gates against the baseline you pass and records the result in the compare files; it never touches the run's `gates.json`.

## Reference

- Gate and rule fields: [schema-configs.md](../specs/schema-configs.md#gatesconfig)
- `gates.json` and `compare_*.json`: [schema-outputs.md](../specs/schema-outputs.md#gatesjson)
- Exit codes: 0 ok, 1 error, 2 usage error, 3 gate failed.
