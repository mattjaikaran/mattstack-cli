"""`mattstack adr`: write and list architecture decision records in docs/adr."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from mattstack.utils.console import print_error

adr_app = typer.Typer(
    name="adr",
    help="Architecture decision records in docs/adr.",
    no_args_is_help=True,
)

ADR_DIR = Path("docs") / "adr"
_ADR_FILE = re.compile(r"^(\d{4})-.+\.md$")
_TITLE_LINE = re.compile(r"^#\s+\d{4}\.\s+(.+)$")
_STATUS_LINE = re.compile(r"^-\s+Status:\s*(.+)$")
_NUMBER_PREFIX = re.compile(r"^\d{4}-")

_TEMPLATE = """# {number:04d}. {title}

- Status: Proposed
- Date: {date}

## Context

## Decision

## Consequences
"""


@dataclass(frozen=True)
class Adr:
    """One ADR file: its number, status, title, and project-relative path."""

    number: int
    status: str
    title: str
    file: str

    def as_dict(self) -> dict[str, int | str]:
        return {
            "number": self.number,
            "status": self.status,
            "title": self.title,
            "file": self.file,
        }


def adr_dir(project: Path) -> Path:
    return project / ADR_DIR


def adr_files(project: Path) -> list[tuple[int, Path]]:
    """Return ``(number, path)`` for every ``NNNN-*.md`` file, in number order."""
    directory = adr_dir(project)
    if not directory.is_dir():
        return []
    found: list[tuple[int, Path]] = []
    for path in directory.iterdir():
        match = _ADR_FILE.match(path.name)
        if match is not None and path.is_file():
            found.append((int(match.group(1)), path))
    return sorted(found, key=lambda item: (item[0], item[1].name))


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60].strip("-")


def validate_title(title: str) -> str:
    """Return the stripped title, or raise ``ValueError`` when it is unusable."""
    cleaned = title.strip()
    if not cleaned or "\n" in title:
        raise ValueError("ADR title must be one non-empty line.")
    return cleaned


def next_number(project: Path) -> int:
    """Return the next free ADR number; numbers are never reused."""
    number = max((found for found, _ in adr_files(project)), default=0) + 1
    if number > 9999:
        raise ValueError("ADR numbers are exhausted above 9999.")
    return number


def create_adr(project: Path, title: str) -> Path:
    """Write the next numbered Nygard-style ADR and return its path."""
    cleaned = validate_title(title)
    slug = slugify(cleaned)
    if not slug:
        raise ValueError(f"Title {cleaned!r} has no usable slug.")
    number = next_number(project)
    directory = adr_dir(project)
    path = directory / f"{number:04d}-{slug}.md"
    text = _TEMPLATE.format(number=number, title=cleaned, date=date.today().isoformat())
    try:
        directory.mkdir(parents=True, exist_ok=True)
        # "x" keeps the scan-then-write race from clobbering an ADR that a
        # concurrent run created after ``next_number`` chose the number.
        with path.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError as exc:
        raise ValueError(f"ADR file already exists: {path}") from exc
    except OSError as exc:
        raise ValueError(f"Cannot write {path}: {exc.strerror or exc}") from exc
    return path


def read_adr(project: Path, number: int, path: Path) -> Adr:
    """Read the title and status of one ADR, falling back to the filename slug."""
    title: str | None = None
    status = "unknown"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        title_match = _TITLE_LINE.match(stripped)
        if title is None and title_match is not None:
            title = title_match.group(1).strip()
            continue
        status_match = _STATUS_LINE.match(stripped)
        if status_match is not None:
            status = status_match.group(1).strip()
    if title is None:
        title = _NUMBER_PREFIX.sub("", path.stem).replace("-", " ")
    return Adr(
        number=number,
        status=status,
        title=title or path.stem,
        file=path.relative_to(project).as_posix(),
    )


def list_adrs(project: Path) -> list[Adr]:
    return [read_adr(project, number, path) for number, path in adr_files(project)]


def _project(path: Path | None) -> Path:
    return (path or Path.cwd()).resolve()


@adr_app.command("new")
def new(
    title: Annotated[str, typer.Argument(help="Decision title.")],
    path: Annotated[Path | None, typer.Option("--path", "-p", help="Project path")] = None,
) -> None:
    """Create the next numbered ADR and print its path."""
    project = _project(path)
    try:
        created = create_adr(project, title)
    except ValueError as exc:
        print_error(str(exc))
        raise typer.Exit(code=2) from exc
    print(created.relative_to(project).as_posix())


@adr_app.command("list")
def list_command(
    path: Annotated[Path | None, typer.Option("--path", "-p", help="Project path")] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the ADRs as a JSON array.")
    ] = False,
) -> None:
    """List ADRs in number order."""
    project = _project(path)
    adrs = list_adrs(project)
    if as_json:
        print(json.dumps([adr.as_dict() for adr in adrs], indent=2))
        return
    if not adrs:
        print("No ADRs in docs/adr.")
        return
    for adr in adrs:
        print(f"{adr.number:04d}  {adr.status}  {adr.title}")
