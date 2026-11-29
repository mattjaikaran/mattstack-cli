"""Fleet command: inspect the boilerplate repos."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from mattstack.fleet.registry import fleet_repos
from mattstack.fleet.status import RepoStatus, collect_status
from mattstack.utils.console import console, create_table

fleet_app = typer.Typer(
    name="fleet",
    help="Inspect and delegate work across the boilerplate repos.",
    no_args_is_help=True,
)


def _default_root() -> Path:
    return Path.home() / "dev" / "boilerplates"


def _cell(value: object) -> str:
    return "n/a" if value is None else str(value)


def _row(status: RepoStatus) -> dict[str, Any]:
    return {
        "key": status.key,
        "name": status.name,
        "slug": status.slug,
        "path": str(status.path),
        "present": status.present,
        "branch": status.branch,
        "behind": status.behind,
        "ahead": status.ahead,
        "dirty": status.dirty,
        "note": status.note,
    }


@fleet_app.command("list")
def list_repos(
    root: Annotated[
        Path | None, typer.Option("--root", help="Directory holding the clones.")
    ] = None,
    fetch: Annotated[bool, typer.Option("--fetch", help="Fetch origin before measuring.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print rows as a JSON array.")] = False,
) -> None:
    """Show local presence, branch, and origin/main drift per fleet repo."""
    base: Path = root if root is not None else _default_root()
    rows = [collect_status(repo, base, fetch=fetch) for repo in fleet_repos()]
    if as_json:
        print(json.dumps([_row(row) for row in rows], indent=2))
        return

    table = create_table("Fleet", ["Repo", "Local", "Branch", "Behind", "Ahead", "Dirty", "Note"])
    for row in rows:
        table.add_row(
            row.name,
            "yes" if row.present else "no",
            _cell(row.branch),
            _cell(row.behind),
            _cell(row.ahead),
            _cell(row.dirty),
            row.note,
        )
    console.print(table)
