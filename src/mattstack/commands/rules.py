"""Rules command: generate/update AI agent configuration files."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape

from mattstack.stack import load_stack, unknown_framework_message
from mattstack.templates.agent_files import agent_files
from mattstack.utils.console import console, print_error, print_info, print_success


def _status(file_path: Path) -> str:
    """Return the dry-run status tag, escaped so Rich prints the brackets."""
    return escape("[overwrite]" if file_path.exists() else "[create]")


def run_rules(
    path: Path,
    gsd: bool = False,
    dry_run: bool = False,
    force: bool = False,
) -> None:
    """Generate/update AI agent configuration files.

    The content describes the project's actual stack: persisted metadata in
    mattstack.yml first, manifest detection second. A backend or frontend
    whose framework cannot be determined stops the command, because wrong
    instructions mislead every agent that reads them.
    """
    path = path.resolve()
    if not path.is_dir():
        print_error(f"Directory not found: {path}")
        raise typer.Exit(code=1)

    stack = load_stack(path)
    if not stack.has_backend and not stack.has_frontend:
        print_error(f"No backend or frontend found in {stack.root}")
        raise typer.Exit(code=1)
    unknown = stack.unknown_components()
    if unknown:
        print_error(unknown_framework_message(unknown))
        raise typer.Exit(code=1)

    root = stack.root
    config = stack.config()
    tools = stack.toolchain()

    files_to_write: list[tuple[Path, str, str]] = [
        (root / relative, content, "AI agent configuration")
        for relative, content in agent_files(config, tools).items()
    ]

    if gsd:
        from mattstack.templates.gsd_project import (
            generate_gsd_config_json,
            generate_gsd_project_md,
            generate_gsd_state_md,
        )

        planning_dir = root / ".planning"
        files_to_write.extend(
            [
                (
                    planning_dir / "PROJECT.md",
                    generate_gsd_project_md(config, tools),
                    "GSD project definition",
                ),
                (
                    planning_dir / "STATE.md",
                    generate_gsd_state_md(config, tools),
                    "GSD project state",
                ),
                (planning_dir / "config.json", generate_gsd_config_json(), "GSD configuration"),
            ]
        )

    if dry_run:
        console.print()
        console.print("[bold cyan]mattstack rules --dry-run[/bold cyan]")
        console.print()
        for file_path, _, desc in files_to_write:
            rel = escape(str(file_path.relative_to(root)))
            console.print(f"  {_status(file_path)} {rel} — {desc}")
        return

    console.print()
    console.print("[bold cyan]mattstack rules[/bold cyan]")
    console.print()

    for file_path, content, _desc in files_to_write:
        rel = str(file_path.relative_to(root))
        if file_path.exists() and not force:
            print_info(f"Skipping {rel} (exists, use --force to overwrite)")
            continue
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        print_success(f"Generated {rel}")

    if gsd:
        print_info("GSD files created in .planning/")
        print_info("Run /gsd:new-project in Claude Code to start planning")


rules_app = typer.Typer(
    name="rules",
    help="Generate AI agent config files.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    invoke_without_command=True,
)


@rules_app.callback()
def _rules_callback(
    ctx: typer.Context,
    path: Annotated[Path | None, typer.Option("--path", "-p", help="Project path")] = None,
    gsd: Annotated[
        bool, typer.Option("--gsd", help="Also generate GSD planning files (.planning/)")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview what would be generated")
    ] = False,
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing files")] = False,
) -> None:
    """Generate AI agent config files when invoked without a subcommand."""
    if ctx.invoked_subcommand is None:
        run_rules(path=path or Path.cwd(), gsd=gsd, dry_run=dry_run, force=force)
