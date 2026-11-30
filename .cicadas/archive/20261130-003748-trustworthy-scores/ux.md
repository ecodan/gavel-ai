---
summary: "Experience for trustworthy-scores across three surfaces: the CLI (run summary with gate table, `analyze` score table, new `compare` and `judges list` commands, exit code 3 for gate failures), the HTML report (mean [CI] cells with n, a Variant comparison section with verdict chips, a classifier detail partial), and the compare markdown artifact for PR comments. Principles: every number carries its uncertainty, verdicts use plain words before p-values, and gate failures are loud but never hide the artifacts."
phase: "ux"
when_to_load:
  - "When implementing CLI output, report template changes, or compare markdown."
  - "When writing copy for verdicts, warnings, gate results, or errors."
depends_on:
  - "prd.md"
modules:
  - "src/gavel_ai/cli/commands/oneshot.py"
  - "src/gavel_ai/cli/commands/judges.py"
  - "src/gavel_ai/reporters/templates/oneshot.html"
  - "src/gavel_ai/reporters/templates/_classifier_details.html"
  - "src/gavel_ai/core/compare.py (markdown renderer)"
index:
  goals: "## Design Goals & Constraints"
  journeys: "## User Journeys & Touchpoints"
  ia: "## Information Architecture"
  flows: "## Key User Flows"
  states: "## UI States"
  copy: "## Copy & Tone"
  visual: "## Visual Design Direction"
  mockups: "## HTML/CSS Mock-Ups"
  patterns: "## UX Consistency Patterns"
  accessibility: "## Responsive & Accessibility"
next_section: "Done — awaiting Builder review"
---

# UX Design: trustworthy-scores

## Progress

- [x] Design Goals & Constraints
- [x] User Journeys & Touchpoints
- [x] Information Architecture
- [x] Key User Flows
- [x] UI States
- [x] Copy & Tone
- [x] Visual Design Direction
- [x] HTML/CSS Mock-Ups
- [x] UX Consistency Patterns
- [x] Responsive & Accessibility

---

## Design Goals & Constraints

**Emotional goal:** confidence without false precision. A user should finish reading output thinking "I know whether this changed, and how sure I am". They should not be left with a list of numbers to interpret.

**Principles:**
1. **Every score carries its uncertainty.** Never print a bare mean where a CI is available. Format: `0.81 [0.77, 0.85]`.
2. **Words before statistics.** The verdict (`improved`, `regressed`, `no significant change`, `insufficient data`) comes first; delta, CI and p follow for those who want them.
3. **Loud failures, intact artifacts.** A gate failure is visually distinct and exits 3, but the run's report, stats and compare files are always written and their paths printed.
4. **No new mental model for existing users.** `run`, `analyze` and `report` keep their current output; new tables are appended, not interleaved.

**Constraints:**
- CLI output uses Rich (already a dependency). The existing `_print_run_error` convention holds: errors are a Rich panel on stderr, with no stack traces.
- The report is a single self-contained HTML file rendered by Jinja2 with the existing green palette. No JS framework; minimal inline JS only for tooltips that are already CSS-capable.
- Compare markdown must render correctly in GitHub PR comments (GFM tables, no HTML beyond `<details>`).

---

## User Journeys & Touchpoints

### Optimizer — "Is v3 actually better?"

- **Arrival:** they add `"execution": {"trials": 3}` and run `gavel oneshot run --eval my-eval`. The progress bar now reads `Processing scenarios | trial 2/3 | …`.
- **First value:** the run summary ends with a **Scores** table. If there are ≥ 2 variants, a **Variant comparison** table follows and says `no significant change` in plain words.
- **First failure:** with 8 scenarios they see a dim note: `Only 8 scenarios: confidence intervals are wide; differences under ~0.15 are unlikely to be detected.`
- **Comparing prompt versions:** variants in one run are models or agents, and they share one prompt. After editing the prompt they run again and use `gavel oneshot compare --baseline previous`.

### Architect — "Don't regress production"

- **Arrival:** they mark a run as a milestone, add a `gates` block, and wire `gavel oneshot run` into CI. Because `.gavel/` is gitignored, they copy the milestone run directory to `baselines/prod` in the eval folder, commit it, and set `"gates": {"baseline": "baselines/prod"}`.
- **First value:** a CI run prints a **Gates** table with all rows PASS and exits 0.
- **First failure:** a teammate's PR prints `✗ 1 of 3 gates failed`, the failing row is in red, and the job exits 3. Below that, the paths to `compare_<baseline>.md` and `report.html` are printed so they can be attached as CI artifacts.
- **First run ever (no milestone):** a yellow note says `No baseline milestone yet: regression gates skipped. Mark a run with: gavel oneshot milestone --run <id>` and the job exits 0.

### ML Engineer — "Evaluate my classifier like a classifier"

- **Arrival:** they set `"average": "macro"` and `"probability_field": "confidence"` on the classifier judge.
- **First value:** the report's Deterministic Judges section shows macro-F1 with a CI per variant. An expandable "Per-class & confusion matrix" block then shows which classes fail.
- **First failure:** if `probability_field` is missing from outputs, the metric row says `roc_auc: N/A (no valid probabilities; 40 of 40 samples skipped)` and points to the field name.

### Platform Team — "Ship scorers once"

- **Arrival:** they install their package and run `gavel judges list`. Their types appear under source `acme-gavel-scorers 1.2.0`.
- **First failure:** if they register an un-namespaced name such as `regex`, nothing else breaks. `gavel judges list` shows the entry under **Rejected plugins** with the reason `Entry-point judge types must be namespaced, e.g. 'acme.regex'`, and an eval that references the type fails at validation with the same message.

---

## Information Architecture

### CLI map (new and changed only)

```
gavel
├── oneshot
│   ├── run        [changed]  + --no-gates, --fail-under JUDGE=VALUE (repeatable)
│   │                         + Scores / Variant comparison / Gates tables appended to summary
│   │                         + exit 3 on gate failure
│   ├── judge      [changed]  writes run_stats.json (gates not evaluated)
│   ├── analyze    [changed]  + Scores table after Run metrics
│   ├── compare    [new]      --eval, --run, --baseline <run_id|milestone|previous>,
│   │                         --top N, --json, --fail-on-regression, --fail-under, --no-gates
│   │                         (--baseline also takes a run directory path)
│   └── report     [changed]  now renders the same report `run` wrote; gains CI cells,
│                             Variant comparison, classifier details
└── judges         [new group]
    └── list       [new]      registered judge types, kind, source
```

### Run directory artifacts (new and changed)

```
runs/<run_id>/
├── results_raw.jsonl            [changed] + trial, (+ model_version per ADR-2)
├── results_judged.jsonl         [changed] + trial, + external judge entries in judges[]; rewritten on each judge pass
├── judge_specs.json             [new]     the judges that scored this run: kind, threshold, direction, config hash
├── results_deterministic.json   [new]     per-variant DeterministicRunResult incl. per-class details
├── run_stats.json               [new]     per-variant error counts, per (variant, judge) stats, within-run comparisons
├── gates.json                   [new]     gate results (written by `run` only, when gates evaluated)
├── compare_<baseline>.json      [new]     written by compare (and by run when regression gates ran)
├── compare_<baseline>.md        [new]     PR-comment-ready summary
└── report.html                  [changed]
```

### Report section order

1. Header (unchanged; adds `trials: N` to meta line when N > 1)
2. Eval Summary: LLM/Scorer judges table (mean [CI] · n), Deterministic Metrics table (per variant, with CI)
3. **Variant comparison** [new; only when ≥ 2 variants]
4. Performance Summary (unchanged)
5. Detailed Analysis (per scenario; each variant cell shows trial 1's output, and when trials > 1 a collapsed `2 more trials` block lists the other trials' judge scores)
6. Deterministic Judges (existing) + **Per-class & confusion matrix** partial [new; classifier only]

### Navigation model

The CLI is flat subcommands, consistent with existing groups. The report is one scrolling page with anchored `<section id>`s (`#summary`, `#comparison`, `#performance`, `#details`, `#deterministic`).

---

## Key User Flows

### Flow 1: Run with gates in CI (happy path)

1. The user runs `gavel oneshot run --eval support-bot`.
2. The existing step progress prints (`✓ Completed validation` … `✓ Completed reporting`).
3. The run summary prints (existing), then the **Scores** table, then **Variant comparison** (if ≥ 2 variants).
4. Gates evaluate:
   - The baseline resolves to the latest milestone, which prints `Baseline: run run-20261120-091500 (milestone: "prod 2026-11")`.
   - The **Gates** table prints with one row per rule × variant (a `*` rule expands to one row per judge × variant).
5. `✓ All 3 gates passed` prints in green. Exit 0.

**Alt 4a. No milestone exists:** a yellow note says regression gates were skipped (copy below). Absolute gates still evaluate. Exit 0 if they pass.
**Alt 4b. A gate fails:** `✗ 1 of 3 gates failed` prints in red, followed by artifact paths. Exit 3.
**Alt 4d. A regression rule passed but the suite is too small to have caught it:** the row stays `PASS` and gains a dim note (copy below). Exit 0.
**Alt 4c. Stats failed to compute:** affected rules print `FAIL (no statistics available: see run.log)`. Exit 3 (fail closed).
**Alt 1a. Invalid gate config:** `ValidatorStep` fails before any model calls. Red error panel. Exit 1.

### Flow 2: Compare two runs locally

1. The user runs `gavel oneshot compare --eval support-bot --baseline previous`.
2. The header prints: candidate (id, timestamp), baseline (id, timestamp, how it was resolved).
3. Compatibility warnings print, if any (scenario overlap, judge changed, trial count).
4. The comparison table prints (one row per variant × judge).
5. A **Top regressions** block prints per (variant, judge) that has any regression: up to 5 scenarios with baseline → candidate scores.
6. If gates were evaluated, the **Gates** table prints (same format as `run`).
7. The artifact paths print. Exit 0, or 3 if `--fail-on-regression`, `--fail-under` or configured gates fail. `compare` does not write `gates.json`; its gate results are in the compare JSON and markdown.

**Alt 3a. Zero scenario overlap:** red error panel, exit 1.
**Alt 1a. `--baseline milestone` with no milestone:** red error panel with the `milestone` command hint, exit 1.
**Alt 1b. `--json`:** steps 2–7 are replaced by the JSON document on stdout. Warnings go to stderr. The exit code is unchanged.
**Alt 1c. Baseline from before variant keys:** a yellow warning names the mapping (copy below) and the comparison proceeds; if the mapping is ambiguous the variants appear under `Only in baseline` / `Only in candidate`.

### Flow 3: Discover judge types

1. The user runs `gavel judges list`.
2. A table prints, sorted by kind then type: `type | kind | source | needs model`.
3. If any entry point was rejected, a second table **Rejected plugins** prints: `type | source | reason`.
4. A footer explains how to add custom judges: `type: "python"` or the `gavel_ai.judges` entry point.

---

## UI States

### CLI Scores table (`run` summary and `analyze`)

| State | Display |
|-------|---------|
| **Populated** | One row per (variant, judge): `variant · judge · n · mean [CI] · pass rate [CI] · flaky`. The `flaky` column is shown only when trials > 1. Pass rate is `–` for a judge with no threshold. |
| **SUT errors present** | A line under the table per affected variant: `haiku: 3 of 120 records errored (2.5%) and are excluded from scores.` |
| **No judges** | The table is omitted. A dim note says `No judges configured: no scores to summarize.` |
| **n = 1 scenario** | The CI column shows `n/a (need ≥2 scenarios)`. |
| **All records errored for a judge** | The row shows `n 0` and `no scored records` in yellow. |
| **Low power (n < 20)** | Table renders, followed by a single dim note (copy below). |
| **Stats error** | Table replaced with a yellow line: `Statistics unavailable (see run.log). report.html shows means without confidence intervals.` |

### CLI Gates table

| State | Display |
|-------|---------|
| **All pass** | Green `PASS` per row; footer `✓ All N gates passed`. |
| **Some fail** | Failing rows: red `FAIL` plus the observed value vs the limit; footer `✗ K of N gates failed`. |
| **Skipped rules** | Yellow `SKIP` with a reason (`no baseline`). With `--no-gates` nothing is evaluated and no table prints. |
| **Underpowered pass** | Green `PASS` with a dim note on the next line. |
| **Error-rate gate** | A row with judge `–`: `– · haiku · max_error_rate 0.02 · 0.025 (3 of 120) · FAIL`. |
| **No gates configured** | The table is omitted entirely. No noise. |

### Compare table

| State | Display |
|-------|---------|
| **Populated** | Columns: `variant · judge · baseline · candidate · Δ · Δ 95% CI · p (adj) · verdict`. |
| **Verdict values** | `▲ improved` (green), `▼ regressed` (red), `= no significant change` (dim), `? insufficient data` (yellow). |
| **Unmatched** | A trailing block: `Only in baseline: …` / `Only in candidate: …`. |
| **Warnings** | A yellow block above the table, one line each. |

### Report: summary cell

| State | Display |
|-------|---------|
| **With CI** | `0.81` large, with `[0.77, 0.85] · n 40` small and muted on a second line. |
| **No CI (n < 2)** | `0.81`, with `n 1` muted. |
| **Skipped/errored records** | The existing `(N skipped)` note is retained. |

### Report: Variant comparison

| State | Display |
|-------|---------|
| **≥ 2 variants** | A table vs the reference variant, with verdict chips. |
| **1 variant** | The section is omitted. |
| **Insufficient data** | A yellow chip, and the Δ column shows `n/a`. |

### Report: Per-class & confusion matrix (classifier)

| State | Display |
|-------|---------|
| **Populated** | `<details>` (collapsed by default) holding a per-class table and a confusion matrix with heat-shaded cells (diagonal green, off-diagonal red intensity by share). |
| **> 20 labels** | The confusion matrix is replaced by the top-10 confusions list. The per-class table is still shown. |
| **All samples skipped** | `No scorable samples (40 skipped: missing 'prediction' field).` |

---

## Copy & Tone

**Voice:** precise, calm and plain. No exclamation marks, and no emoji beyond the existing `✓`, `✗` and `⭐`. Statistics terms appear only after the plain-word verdict.

| Moment | Copy |
|--------|------|
| Low-power note | `Only {n} scenarios: confidence intervals are wide; differences under ~{mde:.2f} are unlikely to be detected.` (`mde` = 2.8 × SE of the paired difference when a comparison exists, else of the mean; the largest across judges is shown) |
| No baseline (run, skip mode) | `No baseline milestone yet: regression gates skipped. Mark a run with: gavel oneshot milestone --run {run_id}` |
| No baseline (compare / fail mode) | Panel title `No baseline run`; body `Could not resolve baseline '{spec}' for eval '{eval}'. Mark a run as a milestone with: gavel oneshot milestone --run <id>, or pass --baseline <run_id>.` |
| Gate failure footer | `✗ {k} of {n} gates failed. Artifacts: {run_dir}/report.html, {run_dir}/gates.json` |
| Gate row (regression) | `correctness · haiku · max_regression 0.02 · Δ -0.05 [-0.08, -0.02], p 0.003 (unadjusted) · FAIL` |
| Underpowered gate note | `  ↳ at {n} scenarios this run could only detect changes larger than ~{mde:.2f}; a smaller regression would pass.` |
| Errors excluded (run/analyze) | `{variant}: {k} of {n} records errored ({pct:.1f}%) and are excluded from scores.` |
| Errors differ (compare) | `{k} scenarios errored in one run only and are excluded from deltas ({a} baseline, {b} candidate).` |
| Legacy baseline mapping | `Baseline predates variant keys: matched baseline '{old}' to candidate '{new}' by model version.` |
| Legacy baseline ambiguous | `Baseline predates variant keys and '{old}' matches more than one candidate variant: re-run the baseline.` |
| Versions differ (compare) | `Runs were produced by different gavel versions (baseline {a}, candidate {b}).` |
| Fixed seed with trials | `Variant '{variant}' sets seed in model_parameters with trials {n}: trials will be near-identical.` |
| Missing expected value | Panel title `Scorer needs expected values`; body `Judge '{name}' ({type}) needs an expected value but {k} scenario(s) have none: {ids}. Set expected_output on each scenario or scenarios.field_mapping.expected_output.` |
| Unknown config key | `eval_config.json: unknown key '{key}' is ignored. Did you mean '{suggestion}'?` |
| Gate row (absolute) | `correctness · haiku · min_mean 0.80 · 0.76 [0.72, 0.80] · FAIL` |
| Scenario overlap warning | `Scenario sets differ: comparing {k} shared scenarios ({a} only in baseline, {b} only in candidate).` |
| Judge changed warning | `Judge '{name}' changed between runs: deltas may reflect the judge, not the subject.` |
| Trials differ | `Trial counts differ (baseline {a}, candidate {b}): per-scenario means are compared.` |
| Model-parameter behavior change (release note) | `Model parameters in agents.json (temperature, max_tokens, …) are now applied to system-under-test calls. They were previously ignored. Scores may shift: re-baseline milestones after upgrading.` |
| Unknown model parameter | `Model parameter '{key}' for '{model_id}' is not supported and was ignored. Supported: temperature, max_tokens, top_p, seed, …` |
| Plugin load error | Panel title `Judge plugin failed to load`; body `Could not load '{callable}' for judge '{name}': {reason}. Paths are relative to the eval directory ({eval_dir}).` |
| Entry point not namespaced | `Judge type '{type}' from {dist} was not registered. Entry-point judge types must be namespaced, e.g. 'acme.{type}'.` |
| Entry-point collision | `Judge type '{type}' is offered by both {dist} and {other}; neither was registered. Uninstall one of them.` |

**Compare markdown skeleton** (GFM):

```markdown
### gavel compare: support-bot
**Candidate** `run-20261128-140233` vs **baseline** `run-20261120-091500` (milestone: "prod 2026-11") · 600 shared scenarios · trials 1

| Variant | Judge | Baseline | Candidate | Δ | Δ 95% CI | p (adj) | Verdict |
|---|---|---|---|---|---|---|---|
| haiku | correctness | 0.84 [0.82, 0.86] | 0.79 [0.77, 0.81] | -0.05 | [-0.08, -0.02] | 0.003 | ▼ regressed |
| haiku | tone | 0.91 [0.89, 0.93] | 0.92 [0.90, 0.94] | +0.01 | [-0.01, 0.03] | 0.41 | = no significant change |

<details><summary>Top regressions: haiku / correctness</summary>

| Scenario | Baseline | Candidate | Δ |
|---|---|---|---|
| refund-07 | 1.00 | 0.20 | -0.80 |
</details>
```

---

## Visual Design Direction

- **Reuse the existing palette:** header gradient `#2d6a4f → #1b4332`, table header `#d8f3dc`, borders `#95d5b2`. New semantic colors: improved `#2d6a4f` on `#d8f3dc`; regressed `#9d0208` on `#ffe5e5`; neutral `#555` on `#eef0f2`; insufficient `#7a5b00` on `#fff4d6`.
- **Typography:** the existing system font stack. Numbers use `font-variant-numeric: tabular-nums` so CIs align in columns.
- **Density:** the report stays dense (13px base). CIs are secondary text at 0.85em in muted `#6b7280`.
- **CLI:** Rich `Table` with the same column order as the report. Verdict and PASS/FAIL cells are colored. Numeric columns are right-aligned.

---

## HTML/CSS Mock-Ups

### Mock-Up 1: Report summary + Variant comparison + classifier details

**File:** `.cicadas/drafts/trustworthy-scores/mockups/report-scores.html`

**Covers:** the Eval Summary with mean [CI] · n cells, the deterministic metrics per variant with CI, the new Variant comparison section with verdict chips, and the collapsed per-class/confusion-matrix partial.

### Mock-Up 2: CLI output (terminal-style)

**File:** `.cicadas/drafts/trustworthy-scores/mockups/cli-run-gates.html`

**Covers:** the `oneshot run` summary tail (Scores with the errors line, Gates with failures and an underpowered pass, footer, exit code), the first run with no milestone, `oneshot compare` output with warnings and top regressions, and `judges list` with a rejected plugin.

---

## UX Consistency Patterns

### Button Hierarchy

N/A: the CLI and static report have no buttons. The only interactive control is the native `<details>` disclosure.

### Feedback Patterns

- **Success:** green `✓` line (existing convention).
- **Failure:** red `✗` line in the summary; red Rich panel on stderr for errors (existing `_print_run_error` convention). Exit 1 means error; exit 3 means a gate failed.
- **Warning:** yellow single line, prefixed `!`, printed before the table it qualifies.
- **Info/low-signal:** dim single line after the table.

### Form Patterns

Config is the "form". Gate and scorer config errors are reported by `ValidatorStep` with a JSON path (`gates.rules[2]: set exactly one of min_mean, max_mean, min_ci_low, min_pass_rate, max_regression`). Unknown keys inside `gates` and `stats` are errors; unknown top-level keys are warnings with a suggestion.

### Navigation Patterns

Every CLI command that writes artifacts ends by printing their absolute paths, one per line. In the report, section anchors are linked from a compact jump bar under the header when the Variant comparison section is present.

### Modal & Overlay Patterns

None. Long content uses `<details>` disclosure (existing pattern for collapsible inputs).

---

## Responsive & Accessibility

- **Report:** the existing `max-width: 1400px` container. Comparison and confusion-matrix tables get `overflow-x: auto` wrappers so narrow screens scroll the table, not the page.
- **Color is never the only signal.** Verdicts always include the glyph and the word (`▼ regressed`), and PASS/FAIL is text. Confusion-matrix cells always show the count.
- **Contrast:** all chip colors meet WCAG AA (≥ 4.5:1) for their text sizes.
- **CLI:** honors Rich's `NO_COLOR` / non-TTY detection. In CI logs without color, glyphs and words carry the meaning. `--json` is offered for machine consumers.
- **Screen readers:** tables use `<th scope>`, and the CI is in the same cell as the mean, so it is read in context.
