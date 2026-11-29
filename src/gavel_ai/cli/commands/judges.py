"""Judge discovery CLI commands (``gavel judges list``)."""

import json
from typing import Any, Dict, List, Optional

import typer
from rich.console import Console
from rich.table import Table

from gavel_ai.judges import JudgeRegistry

app = typer.Typer(
    name="judges",
    help="Inspect registered judge types",
    add_completion=False,
)


@app.command("list")
def list_judges(
    as_json: bool = typer.Option(False, "--json", help="Print a JSON array instead of tables"),
) -> None:
    """List every judge type with its kind, source and status."""
    rows: List[Dict[str, Any]] = JudgeRegistry.describe()
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return

    console: Console = Console(width=max(Console().width, 120))
    ok_rows: List[Dict[str, Any]] = [r for r in rows if r["status"] == "ok"]
    table: Table = Table(title="Judge types")
    for column in ("Type", "Kind", "Source", "Needs model"):
        table.add_column(column)
    for row in ok_rows:
        needs: Optional[bool] = row["needs_model"]
        table.add_row(row["type"], row["kind"], row["source"], "yes" if needs else "no")
    console.print(table)

    rejected: List[Dict[str, Any]] = [r for r in rows if r["status"] == "rejected"]
    if rejected:
        rej_table: Table = Table(title="Rejected plugins")
        rej_table.add_column("Type")
        rej_table.add_column("Reason", overflow="fold")
        for row in rejected:
            rej_table.add_row(row["type"], row["reason"])
        console.print(rej_table)
