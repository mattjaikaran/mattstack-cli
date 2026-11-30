"""``mattstack add read-replica``: opt-in streaming Postgres standby.

The command persists ``backend.read_replica`` in ``mattstack.yml``, writes the
replica's entrypoint and the primary's init script, and regenerates the root
Compose and ``.env.example``. It follows the same user-file contract as the
other ``add`` components: without ``--force`` an existing file that differs
stays untouched and the new content lands beside it as ``.mattstack-new``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import typer

from mattstack.project import save_project_config
from mattstack.stack import load_stack, unknown_framework_message
from mattstack.templates.read_replica_service import primary_init_script, replica_entrypoint
from mattstack.utils.console import console, print_error, print_info, print_success, print_warning

REPLICA_DIR = Path("docker/postgres/replica")
NEW_FILE_SUFFIX = ".mattstack-new"


def _write_script(path: Path, content: str, *, dry_run: bool, force: bool) -> bool:
    """Write ``content``; a differing existing file goes to ``.mattstack-new``."""
    display = path.relative_to(path.parents[len(REPLICA_DIR.parts)])
    exists = path.exists()
    if exists and path.read_text(encoding="utf-8", errors="replace") == content:
        return False
    if dry_run:
        if not exists:
            print_info(f"[dry-run] Would create {display}")
        elif force:
            print_info(f"[dry-run] Would overwrite {display} (--force)")
        else:
            print_info(f"[dry-run] Would keep {display} and write {display}{NEW_FILE_SUFFIX}")
        return False
    if exists and not force:
        (path.parent / f"{path.name}{NEW_FILE_SUFFIX}").write_text(content, encoding="utf-8")
        return True
    if exists:
        print_warning(f"Overwriting {display} (--force)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return False


def _print_next_steps() -> None:
    """Print the manual steps: start the replica, point the app, fix old volumes."""
    console.print()
    print_success("Read replica added")
    console.print()
    console.print("[bold]Next steps:[/bold]")
    console.print("  [cyan]docker compose --profile replica up -d db-replica[/cyan]")
    console.print(
        "  Copy [cyan]DB_REPLICA_PORT=5433[/cyan] and the commented "
        "[cyan]DATABASE_REPLICA_URL[/cyan] line from .env.example into .env, "
        "then uncomment the URL."
    )
    print_warning(
        "An existing postgres_data volume skips the init script, so add the role and "
        "the pg_hba.conf line by hand and reload the primary:"
    )
    console.print(
        "  [cyan]docker compose exec db psql -U postgres -c "
        "\"CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '<password>'\"[/cyan]"
    )
    console.print(
        "  [cyan]docker compose exec db sh -c 'echo \"host replication replicator all "
        'scram-sha-256" >> "$PGDATA/pg_hba.conf"\'[/cyan]'
    )
    console.print(
        "  [cyan]docker compose exec db psql -U postgres -c 'select pg_reload_conf()'[/cyan]"
    )
    console.print()


def run_add_read_replica(project_path: Path, *, dry_run: bool, force: bool) -> None:
    """Add an opt-in streaming replica of the project's Postgres to Compose."""
    if not project_path.is_dir():
        print_error(f"Project directory not found: {project_path}")
        raise typer.Exit(code=1)

    stack = load_stack(project_path.resolve())
    if not stack.has_backend:
        print_error("read-replica needs a backend; this project has none")
        raise typer.Exit(code=1)
    unknown = stack.unknown_components()
    if unknown:
        print_error(
            f"{unknown_framework_message(unknown)} read-replica needs it to regenerate root files."
        )
        raise typer.Exit(code=1)

    config = replace(stack.config(), use_read_replica=True)
    if dry_run:
        print_info("[dry-run] Would record read_replica in mattstack.yml")
    else:
        try:
            save_project_config(config)
        except ValueError as exc:
            print_error(f"Could not update mattstack.yml: {exc}")
            raise typer.Exit(code=1) from None

    replica_dir = config.path / REPLICA_DIR
    staged = [
        script
        for script, content in (
            ("primary-init.sh", primary_init_script()),
            ("entrypoint.sh", replica_entrypoint()),
        )
        if _write_script(replica_dir / script, content, dry_run=dry_run, force=force)
    ]
    if staged:
        print_warning(f"Kept existing {', '.join(staged)}")
        print_info(
            f"Review the regenerated versions in *{NEW_FILE_SUFFIX} files, "
            "or re-run with --force to replace the originals"
        )

    from mattstack.commands.add import _update_root_files

    if _update_root_files(config, dry_run=dry_run, force=force) is False:
        raise typer.Exit(code=1)

    if dry_run:
        print_info("Dry run complete. No files were changed.")
        return
    _print_next_steps()
