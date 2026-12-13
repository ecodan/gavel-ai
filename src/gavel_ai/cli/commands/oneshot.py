"""OneShot evaluation workflow CLI commands."""

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, Tuple

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from gavel_ai.cli.common import resolve_eval_root, run_async
from gavel_ai.cli.compare_tables import print_compare, print_compare_header
from gavel_ai.cli.exit_codes import EXIT_ERROR, EXIT_USAGE, exit_code_for
from gavel_ai.cli.scaffolding import generate_all_templates
from gavel_ai.cli.stats_tables import (
    STATS_UNAVAILABLE,
    print_gates,
    print_scores,
    print_variant_comparison,
)
from gavel_ai.core.baselines import list_run_dirs, read_manifest, resolve_baseline
from gavel_ai.core.compare import CompareResult, compare_runs, write_compare_artifacts
from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext
from gavel_ai.core.exceptions import ConfigError, ResourceNotFoundError, ValidationError
from gavel_ai.core.gates import GateReport, evaluate_gates, parse_cli_rule
from gavel_ai.core.run_metrics import RunMetrics, compute_run_metrics
from gavel_ai.core.run_stats import RunStats, load_or_compute_run_stats
from gavel_ai.core.steps.judge_runner import JudgeRunnerStep
from gavel_ai.core.steps.report_runner import ReportRunnerStep
from gavel_ai.core.workflows.oneshot import OneShotWorkflow
from gavel_ai.log_config import get_application_logger
from gavel_ai.models.config import EvalConfig, GateRule
from gavel_ai.models.runtime import OutputRecord, ReporterConfig
from gavel_ai.reporters.oneshot_reporter import OneShotReporter
from gavel_ai.reporters.report_input import build_report_input
from gavel_ai.storage.utils import atomic_write_text
from gavel_ai.telemetry import get_tracer

tracer = get_tracer(__name__)
app_logger = get_application_logger()

app = typer.Typer(
    name="oneshot",
    help="OneShot evaluation workflow commands",
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)

_EVAL_ROOT_HELP = "Root directory containing evaluations (default: .gavel/evaluations)"
_EvalRootArg = Annotated[
    Optional[str], typer.Option("--eval-root", envvar="GAVEL_EVAL_ROOT", help=_EVAL_ROOT_HELP)
]


def _print_run_error(e: Exception, log_path: Optional[Path] = None) -> None:
    """Print a human-readable error panel to stderr; full trace goes to the log."""
    cause = e.__cause__ or e
    msg = Text(str(cause), style="red")
    hint = f"\n\nSee [bold]{log_path}[/bold] for the full stack trace." if log_path else ""
    err_console.print(
        Panel(
            msg.__str__() + hint,
            title="[bold red]Run failed[/bold red]",
            border_style="red",
            expand=False,
        )
    )


def _get_eval_dir(
    eval_name: Optional[str],
    run_id: Optional[str] = None,
    eval_root: Optional[Path] = None,
) -> tuple[str, Path]:
    """Discover evaluation directory given eval name or run_id."""
    root: Path = eval_root if eval_root is not None else resolve_eval_root(None)

    if eval_name:
        eval_path = root / eval_name
        if not eval_path.exists():
            raise ResourceNotFoundError(f"Evaluation '{eval_name}' not found")
        return eval_name, eval_path

    if not run_id:
        raise ConfigError("Must provide either --eval or --run")

    if not root.exists():
        raise ConfigError("No evaluations found. Use 'gavel oneshot create' first.")

    for eval_dir in root.iterdir():
        if eval_dir.is_dir() and (eval_dir / "runs" / run_id).exists():
            return eval_dir.name, eval_dir

    raise ResourceNotFoundError(f"Run ID '{run_id}' not found in any evaluation")


def _print_run_summary(run_ctx: LocalRunContext, eval_ctx: LocalFileSystemEvalContext) -> None:
    eval_config = eval_ctx.eval_config.read()
    scenarios = eval_ctx.scenarios.read()

    judge_count = sum(
        len(subject.judges) for subject in (eval_config.test_subjects or []) if subject.judges
    )

    console.print("\n[bold green]✅ Evaluation complete[/bold green]")
    console.print(f"   Run ID: [cyan]{run_ctx.run_id}[/cyan]")
    console.print(f"   Scenarios: [cyan]{len(scenarios)}[/cyan]")
    if judge_count > 0:
        console.print(f"   Judges: [cyan]{judge_count}[/cyan]")
    console.print(f"   Report: {run_ctx.run_dir / 'report.html'}")


def _print_stats(
    run_dir: Path, eval_ctx: LocalFileSystemEvalContext, *, comparison: bool = True
) -> None:
    """Print the Scores table (and Variant comparison) for a run; never raises.

    Reads ``run_stats.json`` when current, else recomputes in memory. A failure prints one
    yellow line (the details are in the log) so the command's own result stands.
    """
    try:
        eval_config = eval_ctx.eval_config.read()
        run_stats = load_or_compute_run_stats(
            run_dir,
            eval_config.stats,
            write=False,
            variants=list(eval_config.variants),
            fallback_eval_config=eval_config,
            log=app_logger,
        )
    except Exception:  # noqa: BLE001 - statistics are best-effort in the CLI
        app_logger.error(f"Could not compute run statistics for {run_dir.name}", exc_info=True)
        console.print(f"[yellow]{STATS_UNAVAILABLE}[/yellow]")
        return
    console.print()
    print_scores(console, run_stats)
    if comparison:
        print_variant_comparison(console, run_stats)


VALID_TEMPLATES = ("default", "classification", "regression", "conversational")
VALID_TYPES = ("local", "in-situ", "external")


@app.command()
def create(
    eval: str = typer.Option(..., "--eval", help="Evaluation name"),
    type: str = typer.Option(
        "local",
        "--type",
        help=(
            "Evaluation type: local, in-situ, or external. "
            "'external' scaffolds a closed-box target driven by an out-of-process "
            "system under test (script and http transport variants both generated)."
        ),
    ),
    template: str = typer.Option(
        "default",
        "--template",
        help=(
            "Scaffold template: default, classification, regression, conversational. "
            "Recommended judge thresholds — "
            "toxicity/hallucination: 0.85-0.95; "
            "answer_relevancy/faithfulness: 0.65-0.80; "
            "conversation_completeness: 0.70-0.85."
        ),
    ),
    eval_root: _EvalRootArg = None,
) -> None:
    """Create a new evaluation scaffold."""
    try:
        if not eval.replace("-", "").replace("_", "").isalnum():
            raise ValidationError(
                f"Invalid evaluation name '{eval}' - "
                "Use only alphanumeric characters, hyphens, and underscores"
            )

        if template not in VALID_TEMPLATES:
            raise ValidationError(
                f"Unknown template '{template}' - Available: {', '.join(VALID_TEMPLATES)}"
            )

        if type not in VALID_TYPES:
            raise ValidationError(
                f"Unknown evaluation type '{type}' - Available: {', '.join(VALID_TYPES)}"
            )

        eval_root_path: Path = resolve_eval_root(eval_root)
        eval_path = eval_root_path / eval

        if eval_path.exists():
            raise ConfigError(
                f"Evaluation '{eval}' already exists - "
                "Use different name or delete existing evaluation"
            )

        generate_all_templates(eval_root_path, eval, type, template)

        app_logger.info(f"Evaluation '{eval}' created at {eval_path}")

        typer.echo(f"✅ Created evaluation '{eval}' at {eval_path}")
        typer.echo(f"   Type: {type}")
        typer.echo(f"   Location: {eval_path.absolute()}")
        typer.echo("\nNext steps:")
        typer.echo(f"  1. Edit config files in {eval_path / 'config'}")
        typer.echo(f"  2. Add scenarios to {eval_path / 'data'}")
        typer.echo(f"  3. Run: gavel oneshot run --eval {eval}")
    except (ConfigError, ValidationError) as e:
        app_logger.error(f"Failed to create evaluation '{eval}': {e}", exc_info=True)
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None


_FailUnderOption = Annotated[
    Optional[List[str]],
    typer.Option(
        "--fail-under",
        help="Gate: fail (exit 3) when a judge's mean is below the value, as JUDGE=VALUE. Repeatable.",
    ),
]
_NoGatesOption = Annotated[
    bool, typer.Option("--no-gates", help="Do not evaluate gates (configured or --fail-under)")
]


def _parse_fail_under(values: Optional[List[str]]) -> List[GateRule]:
    """Parse ``--fail-under JUDGE=VALUE`` options; malformed input is a usage error (exit 2)."""
    rules: List[GateRule] = []
    for text in values or []:
        try:
            rules.append(parse_cli_rule(text))
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--fail-under") from None
    return rules


def _baseline_line(eval_ctx: LocalFileSystemEvalContext, run_id: str, report: GateReport) -> Optional[str]:
    """``Baseline: run <id> (milestone: "comment")`` for the Gates section, if one was used."""
    if not report.baseline_run:
        return None
    gates = eval_ctx.eval_config.read().gates
    spec: str = gates.baseline if gates else "milestone"
    baseline_dir: Optional[Path] = resolve_baseline(eval_ctx.eval_dir, spec, run_id)
    manifest: Dict[str, Any] = read_manifest(baseline_dir) if baseline_dir else {}
    suffix: str = ""
    if manifest.get("is_milestone"):
        comment: str = manifest.get("milestone_comment") or ""
        suffix = f' (milestone: "{comment}")' if comment else " (milestone)"
    elif spec not in ("milestone", "previous"):
        suffix = f" ({spec})"
    return f"Baseline: run [cyan]{report.baseline_run}[/cyan]{suffix}"


def _print_gate_section(run_ctx: LocalRunContext, eval_ctx: LocalFileSystemEvalContext) -> None:
    """Print baseline line, Gates table, footer and artifact paths for a finished run."""
    report: Optional[GateReport] = run_ctx.gate_report
    if report is None or not report.results:
        return
    console.print()
    skipped_no_baseline = any(r.status == "skip" and r.reason == "no baseline" for r in report.results)
    if skipped_no_baseline:
        console.print(
            "[yellow]! No baseline milestone yet: regression gates skipped. "
            f"Mark a run with: gavel oneshot milestone --run {run_ctx.run_id}[/yellow]",
            highlight=False,
        )
    line: Optional[str] = _baseline_line(eval_ctx, run_ctx.run_id, report)
    if line:
        console.print(line, highlight=False)
    artifacts: List[Path] = [run_ctx.run_dir / "report.html", run_ctx.run_dir / "gates.json"]
    artifacts += sorted(run_ctx.run_dir.glob("compare_*.md"))
    print_gates(console, report, artifacts)


@app.command()
def run(
    eval_name: str = typer.Option(..., "--eval", help="Evaluation name"),
    scenarios: Optional[str] = typer.Option(
        None,
        "--scenarios",
        help="Run only these scenarios: 1-based positions and ranges (7-8, 1,3,5-9) or scenario ids",
    ),
    no_gates: _NoGatesOption = False,
    fail_under: _FailUnderOption = None,
    eval_root: _EvalRootArg = None,
) -> None:
    """CLI entry point for OneShot evaluation workflow.

    Exits 0 on success, 1 on error and 3 when a gate fails.
    """
    extra_rules: List[GateRule] = _parse_fail_under(fail_under)
    app_logger.info(f"OneShot Evaluation '{eval_name}' started")

    resolved_root: Path = resolve_eval_root(eval_root)
    eval_ctx = LocalFileSystemEvalContext(
        eval_name=eval_name, eval_root=resolved_root, scenario_filter=scenarios
    )
    if scenarios is not None:
        _check_scenario_filter(eval_ctx)

    workflow = OneShotWorkflow(eval_ctx, app_logger)
    try:
        run_ctx = run_async(workflow.execute(gates_enabled=not no_gates, extra_rules=extra_rules))

        typer.echo(f"✓ Created run: {run_ctx.run_id}")
        typer.echo("✓ Completed validation")
        typer.echo("✓ Completed scenario_processing")
        typer.echo("✓ Completed judging")
        typer.echo("✓ Completed reporting")

        _print_run_summary(run_ctx, eval_ctx)
        _print_stats(run_ctx.run_dir, eval_ctx)
        _print_gate_section(run_ctx, eval_ctx)

    except Exception as e:
        log_path = (workflow.run_ctx.run_dir / "run.log") if workflow.run_ctx else None
        _print_run_error(e, log_path)
        raise typer.Exit(code=EXIT_ERROR) from None

    code: int = exit_code_for(run_ctx.gate_report)
    if code:
        raise typer.Exit(code=code)


def _check_scenario_filter(eval_ctx: LocalFileSystemEvalContext) -> None:
    """Resolve ``--scenarios`` before the run starts; a bad filter is a usage error (exit 2)."""
    try:
        selected: List[Any] = eval_ctx.scenarios.read()
    except ValidationError as e:
        err_console.print(f"[bold red]Error:[/bold red] {e}", highlight=False)
        raise typer.Exit(code=EXIT_USAGE) from None
    except (ConfigError, ResourceNotFoundError):
        return  # reported by the workflow's validation step with the usual error panel
    ids: str = ", ".join(s.scenario_id for s in selected)
    console.print(f"Running {len(selected)} selected scenario(s): {ids}", highlight=False)


_STALE_ON_REJUDGE: Tuple[str, ...] = ("gates.json", "compare_*.json", "compare_*.md")
_PRESERVED_MANIFEST_FIELDS: Tuple[str, ...] = ("timestamp", "duration_seconds", "scenario_filter")


def _remove_stale_artifacts(run_dir: Path) -> List[str]:
    """Delete gates/compare artifacts that a re-judge would leave stale; return their names."""
    removed: List[str] = []
    for pattern in _STALE_ON_REJUDGE:
        for path in sorted(run_dir.glob(pattern)):
            path.unlink()
            removed.append(path.name)
    return removed


def _read_manifest_fields(run_dir: Path) -> Dict[str, Any]:
    try:
        data: Dict[str, Any] = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {k: data[k] for k in _PRESERVED_MANIFEST_FIELDS if k in data}


def _restore_manifest_fields(run_dir: Path, fields: Dict[str, Any]) -> None:
    """Keep the original run's ``timestamp`` / ``duration_seconds`` after a re-judge."""
    manifest: Path = run_dir / "manifest.json"
    if not fields or not manifest.exists():
        return
    data: Dict[str, Any] = json.loads(manifest.read_text(encoding="utf-8"))
    data.update(fields)
    atomic_write_text(manifest, json.dumps(data, indent=2))


@app.command()
def judge(
    run_id: str = typer.Option(..., "--run", help="Run ID to judge"),
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name"),
    eval_root: _EvalRootArg = None,
) -> None:
    """Judge evaluation results using pipeline steps."""
    try:
        resolved_root: Path = resolve_eval_root(eval_root)
        real_eval_name, eval_dir = _get_eval_dir(eval_name, run_id, resolved_root)
        eval_ctx = LocalFileSystemEvalContext(eval_name=real_eval_name, eval_root=resolved_root)
        run_ctx = LocalRunContext(
            eval_ctx=eval_ctx,
            base_dir=eval_dir / "runs",
            run_id=run_id,
            snapshot=False,
        )

        console.print(f"Loading processor outputs from run '{run_id}'")

        records: List[OutputRecord] = list(run_ctx.results_raw.read())
        if not records:
            raise ResourceNotFoundError(
                f"No results found for run '{run_id}'. Did it finish processing?"
            )

        run_ctx.processor_results = records

        removed: List[str] = _remove_stale_artifacts(run_ctx.run_dir)
        if removed:
            console.print(
                f"Removed stale artifacts from the previous judging ({', '.join(removed)}); "
                "re-run `gavel oneshot compare` / gates to regenerate them."
            )
        original: Dict[str, Any] = _read_manifest_fields(run_ctx.run_dir)

        run_async(JudgeRunnerStep(app_logger).execute(run_ctx))
        run_async(ReportRunnerStep(app_logger).execute(run_ctx))
        _restore_manifest_fields(run_ctx.run_dir, original)

        console.print(
            f"[bold green]✓ Completed judging ({len(records)} results processed)[/bold green]"
        )

    except (ConfigError, ResourceNotFoundError) as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None
    except Exception as e:
        typer.secho(f"Execution Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None


class _LiveStderrHandler(logging.StreamHandler):
    """Stderr handler that looks ``sys.stderr`` up at emit time (safe under CliRunner)."""

    def __init__(self) -> None:
        super().__init__()

    @property
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, value: Any) -> None:
        pass


def _compare_logger() -> logging.Logger:
    """Logger for ``compare``: stderr only, so ``--json`` keeps stdout clean."""
    log = logging.getLogger("gavel-ai.compare")
    if not log.handlers:
        handler = _LiveStderrHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] <%(filename)s:%(lineno)s> %(message)s")
        )
        log.addHandler(handler)
        log.setLevel(logging.WARNING)
        log.propagate = False
    return log


def _print_compare_error(title: str, body: str) -> None:
    err_console.print(Panel(body, title=f"[bold red]{title}[/bold red]", border_style="red", expand=False))


@app.command()
def compare(  # noqa: C901
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name"),
    run_id: Optional[str] = typer.Option(None, "--run", help="Candidate run id (default: latest)"),
    baseline: str = typer.Option(
        "milestone",
        "--baseline",
        help="Baseline: a run id, a run-directory path, 'milestone' or 'previous'",
    ),
    top: int = typer.Option(5, "--top", min=1, help="Scenarios listed under top regressions"),
    json_out: bool = typer.Option(False, "--json", help="Print the comparison as JSON on stdout"),
    fail_on_regression: bool = typer.Option(
        False, "--fail-on-regression", help="Exit 3 when any comparison regressed"
    ),
    no_gates: _NoGatesOption = False,
    fail_under: _FailUnderOption = None,
    eval_root: _EvalRootArg = None,
) -> None:
    """Compare a run with a baseline run (paired, per scenario).

    Writes compare_<baseline>.json and .md into the candidate run directory. Exits 0, 1 on
    error (no baseline, no shared scenarios) and 3 when a gate fails or --fail-on-regression
    sees a regression.
    """
    extra_rules: List[GateRule] = _parse_fail_under(fail_under)
    log: logging.Logger = _compare_logger()
    try:
        resolved_root: Path = resolve_eval_root(eval_root)
        real_eval_name, eval_dir = _get_eval_dir(eval_name, run_id, resolved_root)
        eval_ctx = LocalFileSystemEvalContext(eval_name=real_eval_name, eval_root=resolved_root)
        eval_config: EvalConfig = eval_ctx.eval_config.read()

        candidate_dir: Optional[Path] = None
        if run_id:
            candidate_dir = eval_dir / "runs" / run_id
        else:
            runs = list_run_dirs(eval_dir)
            candidate_dir = runs[-1] if runs else None
        if candidate_dir is None or not candidate_dir.is_dir():
            raise ResourceNotFoundError(
                f"Run '{run_id}' not found in evaluation '{real_eval_name}'"
                if run_id
                else f"No runs found for evaluation '{real_eval_name}'"
            )

        baseline_dir: Optional[Path] = resolve_baseline(eval_dir, baseline, candidate_dir.name)
        if baseline_dir is None:
            _print_compare_error(
                "No baseline run",
                f"Could not resolve baseline '{baseline}' for eval '{real_eval_name}'. "
                "Mark a run as a milestone with: gavel oneshot milestone --run <id>, "
                "or pass --baseline <run_id>.",
            )
            raise typer.Exit(code=EXIT_ERROR)

        result: CompareResult = compare_runs(
            baseline_dir, candidate_dir, eval_config.stats, top_n=top,
            baseline_spec=baseline, eval_name=real_eval_name,
        )

        if not no_gates:
            result.gates = _evaluate_compare_gates(
                eval_config, extra_rules, candidate_dir, result, log
            )
        json_path, md_path = write_compare_artifacts(result, candidate_dir)

        if json_out:
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
            for warning in result.warnings:
                err_console.print(f"! {warning}", highlight=False)
        else:
            print_compare_header(
                console, result, read_manifest(candidate_dir), read_manifest(baseline_dir)
            )
            print_compare(console, result)
            if result.gates is not None and result.gates.results:
                console.print()
                print_gates(console, result.gates)
            console.print("\nWrote:")
            console.print(f"  {json_path}", highlight=False, soft_wrap=True)
            console.print(f"  {md_path}", highlight=False, soft_wrap=True)
    except typer.Exit:
        raise
    except (ConfigError, ResourceNotFoundError, ValidationError) as e:
        _print_compare_error("Compare failed", str(e))
        raise typer.Exit(code=EXIT_ERROR) from None
    except Exception as e:
        app_logger.error(f"compare failed: {e}", exc_info=True)
        _print_compare_error("Compare failed", str(e))
        raise typer.Exit(code=EXIT_ERROR) from None

    regressed: bool = fail_on_regression and any(c.verdict == "regressed" for c in result.comparisons)
    code: int = exit_code_for(result.gates, regressed)
    if code:
        raise typer.Exit(code=code)


def _evaluate_compare_gates(
    eval_config: EvalConfig,
    extra_rules: List[GateRule],
    candidate_dir: Path,
    result: CompareResult,
    log: logging.Logger,
) -> Optional[GateReport]:
    """Evaluate configured gates plus CLI rules against this comparison (fail closed)."""
    gates = eval_config.gates
    rules: List[GateRule] = [*(gates.rules if gates else []), *extra_rules]
    max_error_rate: Optional[float] = gates.max_error_rate if gates else None
    if not rules and max_error_rate is None:
        return None
    run_stats: Optional[RunStats] = None
    try:
        run_stats = load_or_compute_run_stats(
            candidate_dir,
            eval_config.stats,
            write=False,
            variants=list(eval_config.variants),
            fallback_eval_config=eval_config,
            log=log,
        )
    except Exception:  # noqa: BLE001 - gates fail closed without statistics
        log.error(f"Could not compute run statistics for {candidate_dir.name}", exc_info=True)
    return evaluate_gates(
        rules,
        run_stats,
        result,
        run_id=result.candidate_run,
        baseline_run=result.baseline_run,
        baseline_missing=False,
        on_missing_baseline="skip",
        alpha=eval_config.stats.alpha,
        max_error_rate=max_error_rate,
    )


def _print_run_metrics(run_id: str, metrics: RunMetrics) -> None:
    table = Table(title=f"Run metrics: {run_id}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right")

    def _fmt(value: Optional[float], suffix: str = "") -> str:
        return f"{value:.1f}{suffix}" if value is not None else "n/a"

    table.add_row("Scenarios", str(metrics.scenario_count))
    table.add_row("Success", str(metrics.success_count))
    table.add_row("Warnings", str(metrics.warning_count))
    table.add_row("Errors", str(metrics.error_count))
    table.add_row("Error rate", f"{metrics.error_rate * 100:.1f}%")
    table.add_row("Latency avg", _fmt(metrics.latency_avg_ms, " ms"))
    table.add_row("Latency p50", _fmt(metrics.latency_p50_ms, " ms"))
    table.add_row("Latency p95", _fmt(metrics.latency_p95_ms, " ms"))
    table.add_row("Throughput", _fmt(metrics.throughput_per_sec, " records/sec"))
    table.add_row("Prompt tokens", str(metrics.tokens_prompt_total))
    table.add_row("Completion tokens", str(metrics.tokens_completion_total))

    console.print(table)


@app.command()
def analyze(
    run_id: str = typer.Option(..., "--run", help="Run ID to analyze"),
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name"),
    eval_root: _EvalRootArg = None,
) -> None:
    """Compute performance metrics (latency, throughput, error rate, tokens) for a run.

    Transport-agnostic — works for prompt-based, script, and http external SUT runs alike,
    since all populate the same OutputRecord fields in results_raw.jsonl.
    """
    try:
        resolved_root: Path = resolve_eval_root(eval_root)
        real_eval_name, eval_dir = _get_eval_dir(eval_name, run_id, resolved_root)
        eval_ctx = LocalFileSystemEvalContext(eval_name=real_eval_name, eval_root=resolved_root)
        run_ctx = LocalRunContext(
            eval_ctx=eval_ctx,
            base_dir=eval_dir / "runs",
            run_id=run_id,
            snapshot=False,
        )

        records: List[OutputRecord] = list(run_ctx.results_raw.read())
        if not records:
            raise ResourceNotFoundError(
                f"No results found for run '{run_id}'. Did it finish processing?"
            )

        metrics = compute_run_metrics(records)
        _print_run_metrics(run_id, metrics)
        _print_stats(run_ctx.run_dir, eval_ctx, comparison=False)

    except (ConfigError, ResourceNotFoundError, ValidationError) as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None
    except Exception as e:
        typer.secho(f"Execution Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None


def _generate_report(
    run_id: str,
    eval_name: Optional[str],
    template: Optional[str],
    eval_root: Optional[Path] = None,
) -> None:
    resolved_root: Path = eval_root if eval_root is not None else resolve_eval_root(None)
    real_eval_name, eval_dir = _get_eval_dir(eval_name, run_id, resolved_root)

    eval_ctx = LocalFileSystemEvalContext(eval_name=real_eval_name, eval_root=resolved_root)
    run_ctx = LocalRunContext(
        eval_ctx=eval_ctx,
        base_dir=eval_dir / "runs",
        run_id=run_id,
        snapshot=False,
    )

    if not run_ctx.run_dir.exists():
        raise ResourceNotFoundError(f"Run directory not found: {run_ctx.run_dir}")

    typer.echo(f"Generating report for run '{run_id}' in evaluation '{real_eval_name}'...")

    if not (run_ctx.results_judged.exists() or run_ctx.results_raw.exists()):
        raise ConfigError(f"No results found for run {run_id}")

    report_input = build_report_input(run_ctx.run_dir, eval_ctx, app_logger)

    templates_dir = Path(__file__).parent.parent.parent / "reporters" / "templates"
    reporter_config = ReporterConfig(
        template_path=str(templates_dir),
        output_format="html",
    )
    reporter = OneShotReporter(reporter_config)

    template_name = template if template else "oneshot.html"

    report_content = run_async(reporter.generate(report_input, template_name))

    report_path = run_ctx.run_dir / "report.html"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report_content)

    typer.echo(f"✅ Report generated: {report_path.absolute()}")


@app.command()
def report(
    run_id: str = typer.Option(..., "--run", help="Run ID to report"),
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name"),
    template: Optional[str] = typer.Option(None, "--template", help="Custom report template"),
    eval_root: _EvalRootArg = None,
) -> None:
    """Generate evaluation report."""
    try:
        _generate_report(run_id, eval_name, template, resolve_eval_root(eval_root))
    except ConfigError as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None
    except Exception as e:
        typer.secho(f"Execution Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None


@app.command(name="list")
def list_runs(
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name to filter"),
    eval_root: _EvalRootArg = None,
) -> None:
    """List evaluation runs."""
    try:
        resolved_root: Path = resolve_eval_root(eval_root)
        evals_to_check: List[Path] = []
        if eval_name:
            _, eval_dir = _get_eval_dir(eval_name, eval_root=resolved_root)
            evals_to_check = [eval_dir]
        else:
            if not resolved_root.exists():
                raise ConfigError("No evaluations found. Use 'gavel oneshot create' first.")
            evals_to_check = [d for d in resolved_root.iterdir() if d.is_dir()]

        table = Table(title="Evaluation Runs")
        table.add_column("Run ID", style="cyan", no_wrap=True)
        table.add_column("Eval", style="magenta", no_wrap=True)
        table.add_column("Timestamp", style="green")
        table.add_column("Scenarios", justify="right")
        table.add_column("Milestone", justify="center", no_wrap=True)

        has_runs = False
        for eval_dir in evals_to_check:
            runs_dir = eval_dir / "runs"
            if not runs_dir.exists():
                continue

            for run_dir in sorted(runs_dir.iterdir(), key=lambda d: d.name, reverse=True):
                if not run_dir.is_dir():
                    continue
                has_runs = True

                metadata_file = run_dir / "manifest.json"
                timestamp = "Unknown"
                scenarios = "Unknown"
                milestone = ""

                if metadata_file.exists():
                    try:
                        with open(metadata_file, "r") as f:
                            data = json.load(f)
                        timestamp = data.get("timestamp", "").split(".")[0].replace("T", " ")
                        scenarios = str(data.get("scenario_count", "Unknown"))
                        is_milestone = data.get("is_milestone", False)
                        comment = data.get("milestone_comment", "")
                        if is_milestone:
                            milestone = f"⭐ {comment}" if comment else "⭐"
                    except Exception:
                        pass

                table.add_row(run_dir.name, eval_dir.name, timestamp, scenarios, milestone)

        if not has_runs:
            if eval_name:
                console.print(f"No runs found for evaluation '{eval_name}'")
            else:
                console.print("No runs found")
        else:
            console.print(table)

    except (ConfigError, ResourceNotFoundError) as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None


@app.command()
def milestone(
    run_id: str = typer.Option(..., "--run", help="Run ID to mark as milestone"),
    eval_name: Optional[str] = typer.Option(None, "--eval", help="Evaluation name"),
    comment: Optional[str] = typer.Option(None, "--comment", help="Milestone comment"),
    remove: bool = typer.Option(False, "--remove", help="Remove milestone status"),
    eval_root: _EvalRootArg = None,
) -> None:
    """Mark run as milestone."""
    try:
        resolved_root: Path = resolve_eval_root(eval_root)
        eval_name, eval_dir = _get_eval_dir(eval_name, run_id, resolved_root)
        run_dir = eval_dir / "runs" / run_id
        metadata_file = run_dir / "manifest.json"

        if not metadata_file.exists():
            raise ResourceNotFoundError(f"Manifest not found for run '{run_id}'")

        with open(metadata_file, "r") as f:
            data = json.load(f)

        if remove:
            data["is_milestone"] = False
            data["milestone_comment"] = None
            data["milestone_timestamp"] = None
            action = "removed from milestones"
        else:
            data["is_milestone"] = True
            data["milestone_comment"] = comment
            data["milestone_timestamp"] = datetime.now(timezone.utc).isoformat()
            action = f"marked as milestone{f' ({comment})' if comment else ''}"

        with open(metadata_file, "w") as f:
            json.dump(data, f, indent=2)

        console.print(f"[bold green]✅ Run {run_id}[/bold green] {action}")

    except (ConfigError, ResourceNotFoundError) as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from None
