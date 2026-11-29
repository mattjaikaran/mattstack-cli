"""Fleet status: local git state of each boilerplate clone."""

from __future__ import annotations

import os
import subprocess  # nosec B404 # Required CLI subprocess support.
from dataclasses import dataclass
from pathlib import Path

from mattstack.fleet.registry import FleetRepo, clone_path


@dataclass(frozen=True)
class GitResult:
    """Outcome of one local ``git`` invocation."""

    returncode: int
    stdout: str
    stderr: str


def run_git(cwd: Path, *args: str, timeout: int = 30) -> GitResult:
    """Run ``git`` in ``cwd`` with prompts disabled; never raise."""
    try:
        completed = subprocess.run(  # nosec B603, B607 # Argv; trust project tools and PATH.
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GitResult(-1, "", str(exc))
    return GitResult(completed.returncode, completed.stdout, completed.stderr)


@dataclass(frozen=True)
class RepoStatus:
    """Local state of one fleet repo; counts and branch are ``None`` when unknown."""

    key: str
    name: str
    slug: str
    path: Path
    present: bool
    branch: str | None
    behind: int | None
    ahead: int | None
    dirty: int | None
    note: str


def _first_line(text: str) -> str:
    stripped = text.strip()
    return stripped.splitlines()[0] if stripped else ""


def collect_status(repo: FleetRepo, root: Path, *, fetch: bool) -> RepoStatus:
    """Measure ``repo`` against its local ``origin/main``."""
    path = clone_path(repo, root)
    if not (path / ".git").exists():
        return RepoStatus(
            repo.key,
            repo.name,
            repo.slug,
            path,
            False,
            None,
            None,
            None,
            None,
            f"no clone at {path}",
        )

    note = ""
    if fetch:
        fetched = run_git(path, "fetch", "--prune", "origin")
        if fetched.returncode != 0:
            detail = _first_line(fetched.stderr) or f"exit {fetched.returncode}"
            note = f"fetch failed: {detail}"

    branch_result = run_git(path, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else None

    behind: int | None = None
    ahead: int | None = None
    if run_git(path, "rev-parse", "--verify", "-q", "origin/main").returncode != 0:
        note = "no origin/main; run with --fetch"
    else:
        counts = run_git(path, "rev-list", "--left-right", "--count", "origin/main...HEAD")
        values = counts.stdout.split()
        if counts.returncode == 0 and len(values) == 2:
            try:
                behind, ahead = int(values[0]), int(values[1])
            except ValueError:
                behind, ahead = None, None

    status_result = run_git(path, "status", "--porcelain")
    dirty = None
    if status_result.returncode == 0:
        dirty = sum(1 for line in status_result.stdout.splitlines() if line.strip())

    return RepoStatus(
        repo.key, repo.name, repo.slug, path, True, branch, behind, ahead, dirty, note
    )
