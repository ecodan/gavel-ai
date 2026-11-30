"""
OneShot report generator.

Refactored to use the Unified Reporting Specification (Spec 4.1).
Treats OneShot as a conversation of length 1.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from gavel_ai.core.run_stats import JudgeStats, PairedComparison, RunStats
from gavel_ai.models.runtime import (
    DeterministicRunResult,
    ReportData,
    ReporterConfig,
    ScenarioResult,
    Turn,
    VariantResult,
)
from gavel_ai.reporters.jinja_reporter import Jinja2Reporter

INPUT_COLLAPSE_THRESHOLD: int = 200
RESPONSE_TRUNCATE_THRESHOLD: int = 500

# verdict -> (CSS class, glyph, words); color is never the only signal
VERDICT_CHIPS: Dict[str, Tuple[str, str, str]] = {
    "improved": ("improved", "\u25b2", "improved"),
    "regressed": ("regressed", "\u25bc", "regressed"),
    "no_significant_change": ("neutral", "=", "no significant change"),
    "insufficient_data": ("insufficient", "?", "insufficient data"),
}


def format_p(p: Optional[float]) -> str:
    """Display form of a p-value: ``<0.001``, three decimals below 0.01, else two."""
    if p is None:
        return "n/a"
    if p < 0.001:
        return "<0.001"
    return f"{p:.3f}" if p < 0.01 else f"{p:.2f}"


def _signed(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:+.2f}"


def comparison_row(c: PairedComparison) -> Dict[str, Any]:
    """Display fields of one comparison for the ``#comparison`` table."""
    css, glyph, words = VERDICT_CHIPS[c.verdict]
    has_ci: bool = c.delta_ci_low is not None and c.delta_ci_high is not None
    return {
        "variant": c.candidate_variant,
        "reference": c.baseline_variant,
        "judge": c.judge_id,
        "n_paired": c.n_paired,
        "delta": _signed(c.delta),
        "ci": f"[{_signed(c.delta_ci_low)}, {_signed(c.delta_ci_high)}]" if has_ci else "n/a",
        "p_adjusted": format_p(c.p_adjusted),
        "verdict": c.verdict,
        "chip_class": css,
        "chip_text": f"{glyph} {words}",
        "higher_is_better": c.higher_is_better,
    }


def _cell(j: JudgeStats) -> Dict[str, Any]:
    return {
        "mean": j.mean,
        "ci_low": j.ci_low,
        "ci_high": j.ci_high,
        "n": j.n_scenarios,
        "n_errors": j.n_errors,
    }


def stats_context(run_stats: Optional[RunStats]) -> Dict[str, Any]:
    """Template keys derived from ``RunStats`` (all empty when statistics are unavailable)."""
    ctx: Dict[str, Any] = {
        "has_stats": run_stats is not None,
        "stat_cells": {},
        "det_stat_cells": {},
        "variant_errors": [],
        "comparison_rows": [],
        "reference_variant": None,
        "ci_percent": 95,
    }
    if run_stats is None:
        return ctx
    for j in run_stats.judges:
        target = "det_stat_cells" if j.population else "stat_cells"
        ctx[target].setdefault(j.variant_id, {})[j.judge_id] = _cell(j)
    ctx["variant_errors"] = [
        {
            "variant": v.variant_id,
            "n_errors": v.n_errors,
            "n_records": v.n_records,
            "percent": f"{100.0 * v.error_rate:.1f}",
        }
        for v in run_stats.variants
        if v.n_errors > 0
    ]
    ctx["comparison_rows"] = [comparison_row(c) for c in run_stats.comparisons]
    if run_stats.comparisons:
        ctx["reference_variant"] = run_stats.comparisons[0].baseline_variant
    ctx["ci_percent"] = round(run_stats.stats_config.ci_level * 100, 1)
    return ctx


class OneShotReporter(Jinja2Reporter):
    """
    OneShot-specific report generator using Unified Reporting Spec.

    Per Architecture Decision 8: Pluggable report formats with clean abstraction.
    Aligns with Unified Reporting Spec v1.0.
    """

    def __init__(self, config: ReporterConfig):
        """
        Initialize OneShotReporter with configuration.
        """
        super().__init__(config)

    def _build_context(self, run: Any) -> Dict[str, Any]:
        """
        Build context dictionary for OneShot template rendering.
        Converts OneShot results into the Unified ReportData format.
        """
        def get_val(obj: Any, key: str, default: Any = None) -> Any:
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        # Get run metadata
        run_id = get_val(run, "run_id", "unknown")
        title = get_val(run, "metadata", {}).get("eval_name", run_id)

        # Build error set: (scenario_id, variant_id, trial) → the SUT call errored
        error_set: Set[Tuple[str, str, int]] = set()
        raw_results = getattr(run, "raw_results", None) or []
        for raw in [*raw_results, *(get_val(run, "results", []) or [])]:
            sid = raw.get("scenario_id") if isinstance(raw, dict) else getattr(raw, "scenario_id", None)
            vid = raw.get("variant_id") if isinstance(raw, dict) else getattr(raw, "variant_id", None)
            err = raw.get("error") if isinstance(raw, dict) else getattr(raw, "error", None)
            trial_val = raw.get("trial", 0) if isinstance(raw, dict) else getattr(raw, "trial", 0)
            if sid and vid and err is not None:
                error_set.add((sid, vid, int(trial_val or 0)))

        # Build scenarios mapping
        scenario_map: Dict[str, ScenarioResult] = {}

        # Build scenario_input lookup: prefer RunData.scenario_inputs (authoritative),
        # then fall back to raw_results.metadata.scenario_input (legacy/defensive)
        scenario_inputs_lookup: Dict[str, str] = dict(getattr(run, "scenario_inputs", None) or {})
        if not scenario_inputs_lookup:
            for raw in raw_results:
                sid = raw.get("scenario_id") if isinstance(raw, dict) else getattr(raw, "scenario_id", None)
                meta = raw.get("metadata", {}) if isinstance(raw, dict) else getattr(raw, "metadata", {})
                if sid and isinstance(meta, dict) and "scenario_input" in meta:
                    scenario_inputs_lookup[sid] = str(meta["scenario_input"])

        # Extract results from run
        results = get_val(run, "results", [])

        # score accumulators: {variant: {judge: sum}}, {variant: {judge: count}}, {variant: {judge: skipped}}
        judge_sums: Dict[str, Dict[str, float]] = {}
        judge_counts: Dict[str, Dict[str, int]] = {}
        skipped_counts: Dict[str, Dict[str, int]] = {}
        performance_metrics: Dict[str, Dict[str, float]] = {}
        # (scenario, variant) -> trial -> judgments, for the collapsed other-trials block
        trial_judgments: Dict[Tuple[str, str], Dict[int, List[Dict[str, Any]]]] = {}

        # First pass: build scenario map and accumulate judge scores
        for result in results:
            def get_val(obj: Any, key: str, default: Any = None) -> Any:  # noqa: F811
                if isinstance(obj, dict):
                    return obj.get(key, default)
                return getattr(obj, key, default)

            scenario_id = get_val(result, "scenario_id", "unknown")
            variant_id = get_val(result, "variant_id", "unknown")
            trial = int(get_val(result, "trial", 0) or 0)
            subject_id = get_val(result, "subject_id") or get_val(result, "test_subject", "default")

            if scenario_id not in scenario_map:
                # Prefer scenario_inputs lookup (authoritative from scenarios config),
                # then scenario_input from evaluation result, as last resort leave empty
                scenario_input_val: str = scenario_inputs_lookup.get(scenario_id, "")
                if not scenario_input_val:
                    scenario_input_val = str(get_val(result, "scenario_input", "") or "")
                scenario_map[scenario_id] = ScenarioResult(
                    scenario_id=scenario_id,
                    test_subject=subject_id,
                    system_input=scenario_input_val,
                )

            # Create VariantResult for this scenario
            processor_output = get_val(result, "processor_output", "")
            timing_ms = get_val(result, "timing_ms")
            if timing_ms is None:
                timing_ms = get_val(result, "metadata", {}).get("duration_ms", 0.0)

            timestamp = get_val(result, "timestamp")
            if not timestamp:
                timestamp = datetime.now().isoformat()

            # Determine if this (scenario, variant) had a processor error
            is_error = (scenario_id, variant_id, trial) in error_set

            # Map judgments and accumulate scores
            judgments = []
            for j in get_val(result, "judges", []):
                j_id = get_val(j, "judge_id", "unknown")
                j_score = get_val(j, "score", 0)
                j_reasoning = get_val(j, "reasoning", "")
                j_evidence = get_val(j, "evidence", "")
                j_error = get_val(j, "error")

                judgments.append({
                    "judge_id": j_id,
                    "score": j_score,
                    "reasoning": j_reasoning,
                    "evidence": j_evidence
                })

                if not is_error and j_error is None:
                    # Accumulate score (every trial counts toward the summary mean)
                    if variant_id not in judge_sums:
                        judge_sums[variant_id] = {}
                    judge_sums[variant_id][j_id] = judge_sums[variant_id].get(j_id, 0.0) + float(j_score)
                    if variant_id not in judge_counts:
                        judge_counts[variant_id] = {}
                    judge_counts[variant_id][j_id] = judge_counts[variant_id].get(j_id, 0) + 1
                else:
                    # Track skip
                    if variant_id not in skipped_counts:
                        skipped_counts[variant_id] = {}
                    skipped_counts[variant_id][j_id] = skipped_counts[variant_id].get(j_id, 0) + 1

            # Build turns: OneShot is a 1-turn conversation
            turns = []
            scenario_input_str = scenario_inputs_lookup.get(scenario_id, "")
            if not scenario_input_str:
                scenario_input_str = str(get_val(result, "scenario_input", "") or "")
            if scenario_input_str:
                turns.append(Turn(role="user", content=scenario_input_str))
            if processor_output:
                turns.append(Turn(
                    role="assistant",
                    content=str(processor_output),
                    duration_ms=float(timing_ms or 0.0),
                ))

            trial_judgments.setdefault((scenario_id, variant_id), {})[trial] = [
                {
                    "judge_id": j["judge_id"],
                    "score": j["score"],
                    "error": get_val(jr, "error"),
                }
                for j, jr in zip(judgments, get_val(result, "judges", []), strict=True)
            ]

            # Per-scenario detail shows trial 0; the other trials only feed the summaries
            if trial != 0 and variant_id in scenario_map[scenario_id].variants:
                continue
            variant_result = VariantResult(
                variant_id=variant_id,
                turns=turns,
                output=str(processor_output),
                judgments=judgments,
                metrics={},
                timing={"total_time": float(timing_ms or 0.0) / 1000.0}
            )

            scenario_map[scenario_id].variants[variant_id] = variant_result

        # Calculate averages for summary_metrics (per-judge count, excluding errors)
        summary_metrics: Dict[str, Dict[str, float]] = {}
        for variant_id, j_sums in judge_sums.items():
            summary_metrics[variant_id] = {}
            for j_id, total in j_sums.items():
                count = judge_counts.get(variant_id, {}).get(j_id, 1)
                summary_metrics[variant_id][j_id] = total / count if count > 0 else 0.0

        # Populate performance_metrics from every record (all trials)
        variant_counts: Dict[str, int] = {}
        variant_time: Dict[str, float] = {}
        for result in results:
            vid = get_val(result, "variant_id", "unknown")
            timing = get_val(result, "timing_ms")
            if timing is None:
                timing = (get_val(result, "metadata", {}) or {}).get("duration_ms", 0.0)
            variant_counts[vid] = variant_counts.get(vid, 0) + 1
            variant_time[vid] = variant_time.get(vid, 0.0) + float(timing or 0.0) / 1000.0

        for variant, count in variant_counts.items():
            total_timing = variant_time[variant]
            performance_metrics[variant] = {
                "avg_turn_time": total_timing / count if count > 0 else 0.0,
                "total_time": total_timing,
            }

        # Build scenarios_by_subject
        scenarios_by_subject: Dict[str, List[ScenarioResult]] = {}
        for scenario in scenario_map.values():
            subj = scenario.test_subject or "default"
            if subj not in scenarios_by_subject:
                scenarios_by_subject[subj] = []
            scenarios_by_subject[subj].append(scenario)

        # Build deterministic_results from run.deterministic_metrics
        det_results: List[DeterministicRunResult] = []
        det_metrics = getattr(run, "deterministic_metrics", None)
        if det_metrics:
            # variant -> metric -> result
            for per_variant in det_metrics.values():
                for v in per_variant.values():
                    if isinstance(v, DeterministicRunResult):
                        det_results.append(v)
                    elif isinstance(v, dict):
                        det_results.append(DeterministicRunResult(**v))

        # Create ReportData object
        report_data = ReportData(
            title=title,
            run_id=run_id,
            generated_at=datetime.now(),
            summary_metrics=summary_metrics,
            performance_metrics=performance_metrics,
            scenarios=list(scenario_map.values()),
            scenarios_by_subject=scenarios_by_subject,
            deterministic_results=det_results,
        )

        # Return as dict for Jinja2, with extra skipped_counts key
        ctx = report_data.model_dump()
        ctx["skipped_counts"] = skipped_counts

        # New context keys for upgraded report template
        telemetry = getattr(run, "telemetry", None)
        ctx["total_execution_time_s"] = (
            telemetry.get("total_duration_seconds") if isinstance(telemetry, dict) else None
        )

        run_metadata: Dict[str, Any] = getattr(run, "metadata", {}) or {}
        ctx["input_source"] = run_metadata.get("input_source", "")
        ctx["scenario_count"] = run_metadata.get("scenario_count", 0)
        ctx["trials"] = int(run_metadata.get("trials", 1) or 1)

        # subject_names: prefer metadata, fall back to unique subjects from scenario map
        subject_names: List[str] = run_metadata.get("subject_names", [])
        if not subject_names:
            seen: set = set()
            subject_names = []
            for scenario in scenario_map.values():
                subj: str = scenario.test_subject or "default"
                if subj not in seen:
                    seen.add(subj)
                    subject_names.append(subj)
        ctx["subject_names"] = subject_names

        other_trials: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for (sid, vid), by_trial in trial_judgments.items():
            shown: int = min(by_trial)
            rest = [
                {"trial": t, "judgments": by_trial[t]} for t in sorted(by_trial) if t != shown
            ]
            if rest:
                other_trials.setdefault(sid, {})[vid] = rest
        ctx["other_trials"] = other_trials
        ctx.update(stats_context(getattr(run, "run_stats", None)))

        ctx["input_collapse_threshold"] = INPUT_COLLAPSE_THRESHOLD
        ctx["response_truncate_threshold"] = RESPONSE_TRUNCATE_THRESHOLD

        return ctx
