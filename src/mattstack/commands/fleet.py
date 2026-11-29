"""Fleet command: inspect the boilerplate repos."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.markup import escape

from mattstack.fleet.registry import FleetRepo, clone_path, fleet_repos
from mattstack.fleet.rules import RULES, RuleOutcome, TreeSnapshot
from mattstack.fleet.status import RepoStatus, collect_status, run_git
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


@dataclass(frozen=True)
class CheckResult:
    """Rule outcomes for one fleet repo's ``origin/main`` tree."""

    repo: FleetRepo
    path: Path
    status: str
    skip_reason: str | None
    sha: str | None
    results: dict[str, RuleOutcome]

    @property
    def failed(self) -> int:
        """Number of rules that FAILed for this repo."""
        return sum(1 for outcome in self.results.values() if outcome.status == "FAIL")


def _first_line(text: str) -> str:
    stripped = text.strip()
    return stripped.splitlines()[0] if stripped else ""


def _check_repo(repo: FleetRepo, root: Path, *, fetch: bool) -> CheckResult:
    path = clone_path(repo, root)
    skip = CheckResult(
        repo, path, "skipped", "no clone", None, {rule.rule_id: RuleOutcome() for rule in RULES}
    )
    if not (path / ".git").exists():
        return skip
    if fetch:
        fetched = run_git(path, "fetch", "--prune", "origin")
        if fetched.returncode != 0:
            detail = _first_line(fetched.stderr) or f"exit {fetched.returncode}"
            return CheckResult(repo, path, "skipped", f"fetch failed: {detail}", None, skip.results)
    snapshot = TreeSnapshot.load(path)
    if isinstance(snapshot, str):
        return CheckResult(repo, path, "skipped", snapshot, None, skip.results)
    results = {rule.rule_id: rule.evaluate(snapshot) for rule in RULES}
    return CheckResult(repo, path, "checked", None, snapshot.sha, results)


def _result_payload(result: CheckResult) -> dict[str, Any]:
    return {
        "key": result.repo.key,
        "name": result.repo.name,
        "path": str(result.path),
        "status": result.status,
        "skip_reason": result.skip_reason,
        "sha": result.sha,
        "results": {
            rule_id: {
                "status": outcome.status if result.status == "checked" else "SKIPPED",
                "violations": list(outcome.violations),
                "notes": list(outcome.notes),
            }
            for rule_id, outcome in result.results.items()
        },
    }


def _print_details(results: list[CheckResult]) -> None:
    for result in results:
        if result.skip_reason is not None:
            console.print(f"{escape(result.repo.name)}: SKIPPED: {escape(result.skip_reason)}")
            continue
        for rule_id, outcome in result.results.items():
            for violation in outcome.violations:
                console.print(f"{escape(result.repo.name)}: {rule_id}: {escape(violation)}")
            for note in outcome.notes:
                console.print(f"{escape(result.repo.name)}: {rule_id}: note: {escape(note)}")


@fleet_app.command("check")
def check_repos(
    root: Annotated[
        Path | None, typer.Option("--root", help="Directory holding the clones.")
    ] = None,
    fetch: Annotated[
        bool, typer.Option("--fetch", help="Fetch origin before reading each tree.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the matrix as JSON.")] = False,
) -> None:
    """Evaluate conformance rules against each clone's origin/main tree."""
    base: Path = root if root is not None else _default_root()
    results = [_check_repo(repo, base, fetch=fetch) for repo in fleet_repos()]
    failed = sum(result.failed for result in results)
    if as_json:
        print(
            json.dumps(
                {
                    "ref": "origin/main",
                    "rules": [{"id": rule.rule_id, "summary": rule.summary} for rule in RULES],
                    "repos": [_result_payload(result) for result in results],
                    "failed": failed,
                },
                indent=2,
            )
        )
    else:
        table = create_table("Fleet check", ["Repo", *(rule.rule_id for rule in RULES)])
        for column in table.columns:
            column.overflow = "fold"
        for result in results:
            table.add_row(
                result.repo.name,
                *[
                    outcome.status if result.status == "checked" else "SKIPPED"
                    for outcome in result.results.values()
                ],
            )
        console.print(table)
        _print_details(results)
    if failed:
        raise typer.Exit(code=1)
