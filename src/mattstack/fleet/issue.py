"""Fleet issue: open one issue per matching repo, skipping exact-title duplicates."""

from __future__ import annotations

import fnmatch
import json
import os
import shlex
import subprocess  # nosec B404 # Required CLI subprocess support.
from dataclasses import dataclass
from pathlib import Path

from mattstack.fleet.registry import FleetRepo, fleet_repos

GH_TIMEOUT = 60


class IssueListError(Exception):
    """``gh issue list`` failed or returned something other than a title array."""


@dataclass(frozen=True)
class IssueOutcome:
    """One repo's fan-out step: ``created``, ``skipped``, ``would-create`` or ``error``."""

    repo: FleetRepo
    status: str
    detail: str


def select_repos(pattern: str) -> list[FleetRepo]:
    """Return the registry repos whose name matches ``pattern``."""
    return [repo for repo in fleet_repos() if fnmatch.fnmatchcase(repo.name, pattern)]


def list_argv(gh_bin: str, slug: str, title: str) -> list[str]:
    """Build the read-only ``gh issue list`` argv used for the duplicate check."""
    search = f'in:title "{title.replace(chr(34), "")}"'
    return [
        gh_bin,
        "issue",
        "list",
        "--repo",
        slug,
        "--state",
        "open",
        "--search",
        search,
        "--json",
        "title",
        "--limit",
        "200",
    ]


def create_argv(
    gh_bin: str, slug: str, title: str, body_file: Path, labels: list[str]
) -> list[str]:
    """Build the ``gh issue create`` argv for one repo."""
    argv = [
        gh_bin,
        "issue",
        "create",
        "--repo",
        slug,
        "--title",
        title,
        "--body-file",
        str(body_file.resolve()),
    ]
    for label in labels:
        argv.extend(("--label", label))
    return argv


def _titles(payload: object) -> list[str]:
    if not isinstance(payload, list):
        raise IssueListError("gh issue list returned a non-array")
    titles: list[str] = []
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            raise IssueListError("gh issue list returned an item without a title")
        titles.append(item["title"])
    return titles


def open_titles(gh_bin: str, slug: str, title: str) -> list[str]:
    """Return the titles of the repo's open issues that the search matched."""
    try:
        result = subprocess.run(  # nosec B603 # Argv; gh comes from PATH.
            list_argv(gh_bin, slug, title),
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            check=False,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
    except subprocess.TimeoutExpired as error:
        raise IssueListError("gh issue list timed out") from error
    if result.returncode != 0:
        detail = _first_line(result.stderr) or f"exit {result.returncode}"
        raise IssueListError(f"gh issue list failed: {detail}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise IssueListError("gh issue list returned invalid JSON") from error
    return _titles(payload)


def _first_line(text: str) -> str:
    stripped = text.strip()
    return stripped.splitlines()[0] if stripped else ""


def _created_url(stdout: str) -> str:
    for line in reversed(stdout.splitlines()):
        if line.strip().startswith("https://"):
            return line.strip()
    return ""


def run_issue(
    repo: FleetRepo,
    title: str,
    body_file: Path,
    labels: list[str] | None = None,
    *,
    dry_run: bool = False,
    gh_bin: str = "gh",
) -> IssueOutcome:
    """Open ``title`` in ``repo`` unless an open issue already has that exact title."""
    tag = labels or []
    try:
        titles = open_titles(gh_bin, repo.slug, title)
    except FileNotFoundError:
        return IssueOutcome(repo, "error", f"gh CLI not found: {gh_bin}")
    except IssueListError as error:
        return IssueOutcome(repo, "error", str(error))
    if title in titles:
        return IssueOutcome(repo, "skipped", "open issue with this title exists")
    argv = create_argv(gh_bin, repo.slug, title, body_file, tag)
    if dry_run:
        return IssueOutcome(repo, "would-create", shlex.join(argv))
    try:
        result = subprocess.run(  # nosec B603 # Argv; gh comes from PATH.
            argv,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            check=False,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
    except FileNotFoundError:
        return IssueOutcome(repo, "error", f"gh CLI not found: {gh_bin}")
    except subprocess.TimeoutExpired:
        return IssueOutcome(repo, "error", "gh issue create timed out")
    if result.returncode != 0:
        return IssueOutcome(
            repo, "error", _first_line(result.stderr) or f"gh issue create exit {result.returncode}"
        )
    return IssueOutcome(repo, "created", _created_url(result.stdout))
