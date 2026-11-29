"""Tests for mattstack rules: stack-specific agent files."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer

from mattstack.commands.rules import run_rules


def _backend(tmp_path: Path, files: dict[str, str]) -> Path:
    backend = tmp_path / "backend"
    backend.mkdir()
    for name, content in files.items():
        (backend / name).write_text(content, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("files", "forbidden"),
    [
        (
            {"pyproject.toml": '[project]\ndependencies = ["fastapi"]\n'},
            ("django-ninja", "manage.py"),
        ),
        (
            {"package.json": '{"dependencies": {"@nestjs/core": "11"}}'},
            ("django-ninja", "manage.py", "uv run"),
        ),
        (
            {"pyproject.toml": '[project]\ndependencies = ["django-matt"]\n'},
            ("django-ninja (",),
        ),
    ],
)
def test_agent_files_never_name_another_backend(
    tmp_path: Path, files: dict[str, str], forbidden: tuple[str, ...]
) -> None:
    _backend(tmp_path, files)
    run_rules(tmp_path, gsd=True)
    for name in ("AGENTS.md", ".planning/PROJECT.md"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        for phrase in forbidden:
            assert phrase not in text, f"{name} mentions {phrase!r}"


def test_agents_md_points_at_existing_component_guidance(tmp_path: Path) -> None:
    _backend(
        tmp_path,
        {
            "pyproject.toml": '[project]\ndependencies = ["django-ninja"]\n',
            "AGENTS.md": "# Backend\n",
            "justfile": "gauntlet-quick:\n    uv run python scripts/gauntlet.py --quick\n",
        },
    )
    run_rules(tmp_path)
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "`backend/AGENTS.md`" in agents
    assert "`cd backend && just gauntlet-quick`" in agents
    # Guidance that is absent on disk is never named.
    assert "backend/.omp/rules" not in agents


def test_agent_files_name_the_lockfile_package_manager(tmp_path: Path) -> None:
    _backend(tmp_path, {"pyproject.toml": '[project]\ndependencies = ["django-ninja"]\n'})
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text('{"devDependencies": {"vite": "6"}}')
    (frontend / "pnpm-lock.yaml").write_text("")
    run_rules(tmp_path)
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "use `pnpm`" in agents


def test_unknown_backend_refuses_to_write(tmp_path: Path) -> None:
    _backend(tmp_path, {"pyproject.toml": "[project]\nname = 'x'\n"})
    with pytest.raises(typer.Exit) as exc:
        run_rules(tmp_path)
    assert exc.value.exit_code == 1
    assert not (tmp_path / "AGENTS.md").exists()


def test_dry_run_shows_status_tags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _backend(tmp_path, {"pyproject.toml": '[project]\ndependencies = ["django-ninja"]\n'})
    (tmp_path / "CLAUDE.md").write_text("mine\n", encoding="utf-8")
    run_rules(tmp_path, dry_run=True)
    out = capsys.readouterr().out
    assert "[create] .cursorrules" not in out
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "mine\n"
