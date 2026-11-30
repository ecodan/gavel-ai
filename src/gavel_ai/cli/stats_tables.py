"""Rich tables for run statistics: Scores, Variant comparison and the notes around them.

Shared by ``oneshot run`` and ``oneshot analyze`` (and reused by later commands) so
every surface prints the same words and numbers (``ux.md``).
"""

from pathlib import Path
from typing import List, Optional, Sequence

from rich.console import Console
from rich.table import Table

from gavel_ai.core.gates import GateReport
from gavel_ai.core.run_stats import JudgeStats, PairedComparison, RunStats, low_power_note
from gavel_ai.reporters.oneshot_reporter import VERDICT_CHIPS, format_p

STATS_UNAVAILABLE = (
    "Statistics unavailable (see run.log). report.html shows means without confidence intervals."
)

# verdict -> Rich style
_VERDICT_STYLE = {
    "improved": "green",
    "regressed": "red",
    "no_significant_change": "dim",
    "insufficient_data": "yellow",
}


def _interval(low: Optional[float], high: Optional[float]) -> str:
    return "" if low is None or high is None else f" [{low:.2f}, {high:.2f}]"


def _mean_cell(j: JudgeStats) -> str:
    if j.n_scenarios == 0 or j.mean is None:
        return "[yellow]no scored records[/yellow]"
    if j.ci_low is None:
        return f"{j.mean:.2f} [dim]n/a (need ≥2 scenarios)[/dim]"
    return f"{j.mean:.2f}{_interval(j.ci_low, j.ci_high)}"


def _pass_cell(j: JudgeStats) -> str:
    if j.pass_rate is None:
        return "–"
    return f"{j.pass_rate:.2f}{_interval(j.pass_ci_low, j.pass_ci_high)}"


def scores_table(run_stats: RunStats) -> Table:
    """One row per (variant, judge): ``n``, mean with CI, pass rate with CI, flakiness."""
    show_flaky: bool = run_stats.trials > 1
    table = Table(title="Scores")
    table.add_column("Variant", style="cyan", no_wrap=True, min_width=7)
    table.add_column("Judge", no_wrap=True, min_width=5)
    table.add_column("n", justify="right", min_width=1)
    table.add_column("Mean", justify="right", min_width=4)
    table.add_column("Pass rate", justify="right", min_width=9)
    if show_flaky:
        table.add_column("Flaky", justify="right", min_width=5)
    for j in run_stats.judges:
        row: List[str] = [j.variant_id, j.judge_id, str(j.n_scenarios), _mean_cell(j), _pass_cell(j)]
        if show_flaky:
            row.append("–" if j.flake_rate is None else f"{100 * j.flake_rate:.0f}%")
        table.add_row(*row)
    return table


def error_lines(run_stats: RunStats) -> List[str]:
    """``{variant}: {k} of {n} records errored ({pct}%) and are excluded from scores.``"""
    return [
        f"{v.variant_id}: {v.n_errors} of {v.n_records} records errored "
        f"({100.0 * v.error_rate:.1f}%) and are excluded from scores."
        for v in run_stats.variants
        if v.n_errors > 0
    ]


def print_scores(console: Console, run_stats: RunStats) -> None:
    """Print the Scores table, per-variant error lines and the low-power note."""
    if not run_stats.judges:
        console.print("[dim]No judges configured: no scores to summarize.[/dim]")
        return
    console.print(scores_table(run_stats))
    for line in error_lines(run_stats):
        console.print(f"[yellow]{line}[/yellow]", highlight=False)
    note: Optional[str] = low_power_note(run_stats)
    if note:
        console.print(f"[dim]{note}[/dim]", highlight=False)


def _comparison_row(c: PairedComparison) -> List[str]:
    _, glyph, words = VERDICT_CHIPS[c.verdict]
    style: str = _VERDICT_STYLE[c.verdict]
    delta: str = "n/a" if c.delta is None else f"{c.delta:+.2f}"
    ci: str = (
        "n/a"
        if c.delta_ci_low is None or c.delta_ci_high is None
        else f"[{c.delta_ci_low:+.2f}, {c.delta_ci_high:+.2f}]"
    )
    return [
        c.candidate_variant,
        c.judge_id,
        delta,
        ci,
        format_p(c.p_adjusted),
        f"[{style}]{glyph} {words}[/{style}]",
    ]


def comparison_table(run_stats: RunStats) -> Optional[Table]:
    """Variant comparison against the reference variant; ``None`` without comparisons."""
    if not run_stats.comparisons:
        return None
    reference: str = run_stats.comparisons[0].baseline_variant
    level: float = round(run_stats.stats_config.ci_level * 100, 1)
    table = Table(title=f"Variant comparison (vs {reference})")
    table.add_column("Variant", style="cyan", no_wrap=True, min_width=7)
    table.add_column("Judge", no_wrap=True, min_width=5)
    table.add_column(f"Δ vs {reference}", justify="right")
    table.add_column(f"Δ {level:g}% CI", justify="right")
    table.add_column("p (adj)", justify="right", min_width=7)
    table.add_column("Verdict", no_wrap=True)
    for c in run_stats.comparisons:
        table.add_row(*_comparison_row(c))
    return table


def print_variant_comparison(console: Console, run_stats: RunStats) -> None:
    """Print the Variant comparison table when there are at least two variants."""
    table: Optional[Table] = comparison_table(run_stats)
    if table is not None:
        console.print(table)


# ------------------------------------------------------------------- gates

_STATUS_STYLE = {"pass": "bold green", "fail": "bold red", "skip": "bold yellow"}


def gates_table(report: GateReport) -> Table:
    """One row per evaluated rule: judge, variant, rule, observed value and result."""
    table = Table(title="Gates")
    table.add_column("Judge", no_wrap=True)
    table.add_column("Variant", style="cyan", no_wrap=True)
    table.add_column("Rule", no_wrap=True)
    table.add_column("Observed")
    table.add_column("Result", no_wrap=True)
    for g in report.results:
        observed: str = g.observed or ""
        if g.reason:
            observed = f"{observed} ({g.reason})" if observed else g.reason
        style: str = _STATUS_STYLE[g.status]
        table.add_row(
            g.judge_id or "–",
            g.variant_id or "–",
            g.rule,
            observed,
            f"[{style}]{g.status.upper()}[/{style}]",
        )
    return table


def gates_footer(report: GateReport) -> str:
    """The summary line under the Gates table (Rich markup)."""
    total: int = len(report.results)
    failed: int = report.count("fail")
    skipped: int = report.count("skip")
    if failed:
        return f"[bold red]✗ {failed} of {total} gates failed.[/bold red]"
    if skipped == total:
        return f"[yellow]No gates evaluated[/yellow] [dim]({skipped} skipped)[/dim]"
    if skipped:
        return (
            f"[green]✓ All {total - skipped} evaluated gates passed[/green] [dim]({skipped} skipped)[/dim]"
        )
    return f"[green]✓ All {total} gates passed[/green]"


def print_gates(console: Console, report: GateReport, artifacts: Sequence[Path] = ()) -> None:
    """Print the Gates table, underpowered notes, the footer and artifact paths."""
    if not report.results:
        return
    console.print(gates_table(report))
    for g in report.results:
        if g.note:
            console.print(f"[dim]  ↳ {g.judge_id or '–'} / {g.variant_id or '–'}: {g.note}[/dim]", highlight=False)
    footer: str = gates_footer(report)
    if report.count("fail") and artifacts:
        console.print(f"{footer} Artifacts:", highlight=False)
        for path in artifacts:
            console.print(f"  {path}", highlight=False, soft_wrap=True)
    else:
        console.print(footer, highlight=False)
