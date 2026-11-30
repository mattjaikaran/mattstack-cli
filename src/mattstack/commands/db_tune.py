"""``mattstack db tune``: PostgreSQL settings for a web workload from memory and CPUs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated

import typer

from mattstack.pg_tuning import DbSize, Disk, TuningInput, compute_web_settings
from mattstack.utils.console import print_success, write_raw

_MEMORY_RE = re.compile(r"^(\d+)(MB|GB)$", re.IGNORECASE)
_MIN_PG_VERSION = 10
_MAX_PG_VERSION = 19
_HEADER = "# postgresql.conf fragment for a web workload (pgtune, Linux)"


def _parse_memory(value: str) -> int:
    match = _MEMORY_RE.match(value)
    if match is None:
        raise typer.BadParameter(f"--memory must be a size such as 512MB or 8GB, got {value!r}")
    amount, unit = match.groups()
    return int(amount) * (1024 if unit.upper() == "MB" else 1024 * 1024)


def _fragment(settings: dict[str, str]) -> str:
    lines = [_HEADER, *(f"{key} = {value}" for key, value in settings.items())]
    return "\n".join(lines) + "\n"


def tune(
    memory: Annotated[
        str,
        typer.Option("--memory", help="Server memory, such as 512MB or 8GB"),
    ],
    cpus: Annotated[
        int | None,
        typer.Option("--cpus", help="CPU count; parallel settings need at least 4"),
    ] = None,
    disk: Annotated[
        Disk,
        typer.Option("--disk", help="Storage type"),
    ] = "ssd",
    db_size: Annotated[
        DbSize,
        typer.Option("--db-size", help="Database size"),
    ] = "mid_ram",
    pg_version: Annotated[
        int,
        typer.Option("--pg-version", help="PostgreSQL major version, 10 to 19"),
    ] = _MAX_PG_VERSION,
    connections: Annotated[
        int | None,
        typer.Option("--connections", help="Fixed max_connections instead of the computed one"),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Print the settings as JSON"),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Write the postgresql.conf fragment to this file"),
    ] = None,
) -> None:
    """Print PostgreSQL settings for a web workload, computed with pgtune's formulas."""
    if not _MIN_PG_VERSION <= pg_version <= _MAX_PG_VERSION:
        raise typer.BadParameter(
            f"PostgreSQL version must be {_MIN_PG_VERSION} to {_MAX_PG_VERSION}"
        )

    settings = compute_web_settings(
        TuningInput(
            memory_kb=_parse_memory(memory),
            cpus=cpus,
            disk=disk,
            pg_version=pg_version,
            db_size=db_size,
            connections=connections,
        )
    )

    if as_json:
        write_raw(json.dumps({"settings": settings}, indent=2))
        return
    if output is not None:
        output.write_text(_fragment(settings), encoding="utf-8")
        print_success(f"Wrote PostgreSQL tuning to {output}")
        return
    write_raw(_fragment(settings))
