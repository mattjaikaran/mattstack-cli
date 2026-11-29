"""``mattstack add pgbouncer``: route app database traffic through a pool.

Only the django-ninja backend is supported. The command persists
``backend.pgbouncer`` in ``mattstack.yml`` and regenerates the root files with
the same user-file contract as the other ``add`` components: without
``--force`` an existing ``docker-compose.yml`` stays untouched and the new
render lands beside it as ``.mattstack-new``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import typer

from mattstack.commands.add import _save_metadata, _update_root_files
from mattstack.config import BackendFramework
from mattstack.stack import load_stack, unknown_framework_message
from mattstack.utils.console import console, print_error, print_info, print_success, print_warning


def run_add_pgbouncer(project_path: Path, *, dry_run: bool, force: bool) -> None:
    """Add a transaction-mode PgBouncer in front of the project's database."""
    if not project_path.is_dir():
        print_error(f"Project directory not found: {project_path}")
        raise typer.Exit(code=1)

    stack = load_stack(project_path.resolve())
    if not stack.has_backend:
        print_error("pgbouncer needs a backend; this project has none")
        raise typer.Exit(code=1)
    framework = stack.project.backend_framework
    if framework != BackendFramework.DJANGO_NINJA:
        used = framework.value if framework is not None else "an unknown framework"
        print_error(
            f"pgbouncer needs the django-ninja backend; this project uses {used}. "
            "PgBouncer routing is only supported for django-ninja."
        )
        raise typer.Exit(code=1)
    unknown = stack.unknown_components()
    if unknown:
        print_error(
            f"{unknown_framework_message(unknown)} pgbouncer needs it to regenerate root files."
        )
        raise typer.Exit(code=1)

    config = replace(stack.config(), use_pgbouncer=True)
    if _save_metadata(config, dry_run=dry_run, sources={}) is False:
        raise typer.Exit(code=1)
    if _update_root_files(config, dry_run=dry_run, force=force) is False:
        raise typer.Exit(code=1)

    print_info(
        "PgBouncer runs in transaction mode: app services use DB_HOST=pgbouncer "
        "and DB_POOL_ENABLED=false, while migrate connects to db directly."
    )
    print_warning(
        "The django-ninja boilerplate does not read DISABLE_SERVER_SIDE_CURSORS from the "
        "environment. Before using QuerySet.iterator() through the pool, add "
        "DISABLE_SERVER_SIDE_CURSORS: True to the DATABASES entry in "
        "backend/api/settings/common.py."
    )
    console.print()
    print_success("pgbouncer added")
