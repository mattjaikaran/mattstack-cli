"""Fleet command: inspect the boilerplate repos."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.markup import escape

from mattstack.fleet.issue import IssueOutcome, run_issue, select_repos
from mattstack.fleet.registry import FleetRepo, clone_path, fleet_repos
from mattstack.fleet.rules import RULES, RuleOutcome, TreeSnapshot
from mattstack.fleet.status import RepoStatus, collect_status, run_git
from mattstack.utils.console import console, create_table, print_error

fleet_app = typer.Typer(
    name="fleet",
    help="Inspect and delegate work across the boilerplate repos.",
    no_args_is_help=True,
)


def _default_root() -> Path:
    return Path.home() / "dev" / "boilerplates"


def _cell(value: object) -> str:
    return "n/a" if value is None else str(value)


def _issue_line(outcome: IssueOutcome) -> str:
    parts = [outcome.status, outcome.repo.slug]
    if outcome.detail:
        parts.append(outcome.detail)
    return "  ".join(parts)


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


@fleet_app.command("issue")
def issue(
    title: Annotated[
        str, typer.Option("--title", help="Issue title; an exact match counts as a duplicate.")
    ],
    body_file: Annotated[
        Path,
        typer.Option(
            "--body-file",
            help="Markdown file used verbatim as the issue body.",
            exists=True,
            dir_okay=False,
            readable=True,
        ),
    ],
    repos: Annotated[
        str, typer.Option("--repos", help="Glob matched against the fleet repo names.")
    ],
    labels: Annotated[
        list[str] | None, typer.Option("--label", help="Label to add; repeat for several.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the create argv without creating anything.")
    ] = False,
) -> None:
    """Open one issue per matching repo, skipping the repos that already have it open."""
    if not title.strip() or "\n" in title or "\r" in title:
        print_error("--title must be non-empty and on one line")
        raise typer.Exit(code=2)
    selected = select_repos(repos)
    if not selected:
        print_error(f"No fleet repo matches: {repos}")
        raise typer.Exit(code=2)
    if shutil.which("gh") is None:
        print_error("gh CLI not found: gh")
        raise typer.Exit(code=1)

    outcomes = [run_issue(repo, title, body_file, labels, dry_run=dry_run) for repo in selected]
    counts = {"created": 0, "skipped": 0, "would-create": 0, "error": 0}
    for outcome in outcomes:
        counts[outcome.status] += 1
        if outcome.status == "would-create":
            console.print(f"would-create  {escape(outcome.repo.slug)}", soft_wrap=True)
            console.print(f"  {escape(outcome.detail)}", soft_wrap=True)
        else:
            console.print(escape(_issue_line(outcome)), soft_wrap=True)
    summary = ", ".join(f"{counts[status]} {status}" for status in counts)
    console.print(escape(f"Summary: {summary}"), soft_wrap=True)
    if counts["error"]:
        raise typer.Exit(code=1)
