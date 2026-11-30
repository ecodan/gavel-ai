"""Rich output for ``oneshot compare``: header, warnings, comparison table, top regressions."""

from typing import Any, Dict, List, Optional

from rich.console import Console
from rich.table import Table

from gavel_ai.core.compare import CompareResult, delta_ci_text, verdict_text
from gavel_ai.core.run_stats import PairedComparison

_VERDICT_STYLE = {
    "improved": "green",
    "regressed": "red",
    "no_significant_change": "dim",
    "insufficient_data": "yellow",
}


def _fmt(value: Optional[float], signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}" if signed else f"{value:.2f}"


def print_compare_header(
    console: Console,
    result: CompareResult,
    candidate_manifest: Dict[str, Any],
    baseline_manifest: Dict[str, Any],
) -> None:
    """Candidate and baseline lines (id, timestamp, how the baseline was resolved)."""

    def stamp(manifest: Dict[str, Any]) -> str:
        raw: str = str(manifest.get("timestamp") or "")
        return (raw[:16].replace("T", " ") + " UTC") if raw else ""

    console.print(f"Candidate  [cyan]{result.candidate_run}[/cyan]  {stamp(candidate_manifest)}".rstrip())
    resolved: str = f"  (resolved from '{result.baseline_spec}')" if result.baseline_spec else ""
    console.print(
        f"Baseline   [cyan]{result.baseline_run}[/cyan]  {stamp(baseline_manifest)}{resolved}".rstrip(),
        highlight=False,
    )
    console.print()


def comparison_table(result: CompareResult, narrow: bool = False) -> Table:
    """One row per (variant, judge): baseline, candidate, delta, interval, p and verdict."""
    level: float = round(result.ci_level * 100, 1)
    table = Table(collapse_padding=narrow, pad_edge=not narrow)
    table.add_column("Variant", style="cyan", overflow="fold", min_width=7)
    table.add_column("Judge", overflow="fold", min_width=5)
    table.add_column("Baseline", justify="right", no_wrap=True, min_width=8)
    table.add_column("Candidate", justify="right", no_wrap=True, min_width=9)
    table.add_column("Δ", justify="right", no_wrap=True, min_width=5)
    table.add_column(f"Δ {level:g}% CI", justify="right", min_width=8)
    table.add_column("p (adj)", justify="right", min_width=7)
    table.add_column("Verdict", min_width=11)
    for c in result.comparisons:
        style: str = _VERDICT_STYLE[c.verdict]
        table.add_row(
            c.candidate_variant,
            f"{c.judge_id}{'' if c.higher_is_better else ' ↓'}",
            _fmt(c.baseline_mean),
            _fmt(c.candidate_mean),
            _fmt(c.delta, True),
            delta_ci_text(c),
            "n/a" if c.p_adjusted is None else f"{c.p_adjusted:.3g}",
            f"[{style}]{verdict_text(c)}[/{style}]",
        )
    return table


def print_compare(console: Console, result: CompareResult) -> None:
    """Warnings (yellow), the comparison table, unmatched names and top regressions."""
    for warning in result.warnings:
        console.print(f"[yellow]! {warning}[/yellow]", highlight=False)
    if result.warnings:
        console.print()
    if result.comparisons:
        console.print(comparison_table(result, narrow=console.width < 110))
        if any(not c.higher_is_better for c in result.comparisons):
            console.print("[dim]↓ lower is better[/dim]")
    else:
        console.print("[yellow]No (variant, judge) pair is present in both runs.[/yellow]")
    for side, title in (("baseline", "Only in baseline"), ("candidate", "Only in candidate")):
        names: List[str] = [
            *result.unmatched_variants.get(side, []),
            *result.unmatched_judges.get(side, []),
        ]
        if names:
            console.print(f"{title}: {', '.join(names)}", highlight=False)
    for c in result.comparisons:
        _print_regressions(console, c)


def _print_regressions(console: Console, c: PairedComparison) -> None:
    if not c.top_regressions:
        return
    console.print(f"\n[bold]Top regressions: {c.candidate_variant} / {c.judge_id}[/bold]", highlight=False)
    for r in c.top_regressions:
        console.print(
            f"  {r.scenario_id:<16}{r.baseline:.2f} → {r.candidate:.2f}   {r.delta:+.2f}",
            highlight=False,
        )
