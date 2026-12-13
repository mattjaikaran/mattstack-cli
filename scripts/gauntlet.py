#!/usr/bin/env python3
"""Gauntlet constraint-tools runner for mattstack-cli.

Gates:
    1. FORMAT — ruff format --check
    2. LINT — ruff check (50+ rules)
    3. TYPECHECK — mypy
    4. SECURITY — bandit
    5. ARCH — scripts/check_architecture.py
    6. FILELENGTH — scripts/check_file_length.py (400 lines)
    7. TEST — pytest with coverage
    8. MUTATION — mutmut (skipped in quick mode)
    9. AUDIT — pip-audit (skipped in quick mode)
   10. INSTALL — wheel built from the sdist, installed into a fresh venv, help and --version run,
       then the backend Python pin smoke test

Usage:
    python scripts/gauntlet.py          # full gauntlet
    python scripts/gauntlet.py --quick  # skip mutation + audit
    python scripts/gauntlet.py --gate lint  # run one gate
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
TESTS_DIR = PROJECT_ROOT / "tests"


@dataclass
class Gate:
    name: str
    description: str
    run: Callable[[], bool] = field(repr=False)
    quick: bool = True


# ---------------------------------------------------------------------------
# gate implementations
# ---------------------------------------------------------------------------


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 120) -> tuple[int, str]:
    """Run a command, return (exit_code, combined_output)."""
    try:
        process = subprocess.Popen(
            cmd,
            cwd=cwd or PROJECT_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError:
        return 127, f"Missing tool '{cmd[0]}'. Install it, then retry the gate."
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
        return 124, f"{output}\nGate exceeded {timeout}s; no completed gate result."
    return process.returncode, output


def _gate_ruff_format() -> bool:
    """Gate 1: ruff format --check."""
    bin_ = shutil.which("uv") or "uv"
    code, out = _run([bin_, "run", "ruff", "format", "--check", str(SRC_DIR), str(TESTS_DIR)])
    if code != 0:
        print(out)
    return code == 0


def _gate_ruff_lint() -> bool:
    """Gate 2: ruff check."""
    bin_ = shutil.which("uv") or "uv"
    code, out = _run([bin_, "run", "ruff", "check", str(SRC_DIR), str(TESTS_DIR)])
    if code != 0:
        print(out)
    return code == 0


def _gate_mypy() -> bool:
    """Gate 3: mypy typecheck."""
    bin_ = shutil.which("uv") or "uv"
    code, out = _run([bin_, "run", "mypy", str(SRC_DIR)])
    if code != 0:
        print(out)
    return code == 0


def _gate_bandit() -> bool:
    """Gate 4: bandit security scan."""
    bin_ = shutil.which("uv") or "uv"
    code, out = _run([bin_, "run", "bandit", "-r", str(SRC_DIR), "-c", "pyproject.toml"])
    if code != 0:
        print(out)
    return code == 0


def _gate_arch() -> bool:
    """Gate 5: architecture layer check."""
    arch_script = PROJECT_ROOT / "scripts" / "check_architecture.py"
    code, out = _run([sys.executable, str(arch_script)])
    if code != 0:
        print(out)
    return code == 0


def _gate_file_length() -> bool:
    """Gate 6: file length check."""
    fl_script = PROJECT_ROOT / "scripts" / "check_file_length.py"
    code, out = _run([sys.executable, str(fl_script)])
    if code != 0:
        print(out)
    return code == 0


def _gate_test() -> bool:
    """Gate 7: pytest with coverage."""
    bin_ = shutil.which("uv") or "uv"
    code, out = _run(
        [bin_, "run", "pytest", "--cov", "mattstack", "--cov-report=term-missing", "-x", "-q"],
        timeout=300,
    )
    if code != 0:
        print(out)
    return code == 0


def _project_tool_args(package: str) -> list[str]:
    """Provision a pinned gate tool over the selected project environment."""
    environment = Path(sys.prefix).resolve()
    if environment == Path(sys.base_prefix).resolve():
        raise ValueError("Run gates with `uv run --extra dev python scripts/gauntlet.py`")
    print(f"Project interpreter: {sys.executable}")
    return [
        "uv",
        "run",
        "--no-sync",
        "--python",
        sys.executable,
        "--with",
        package,
        "python",
        "-m",
    ]


def _gate_mutation() -> bool:
    """Gate 8: provision mutmut without replacing project dependencies."""
    code, out = _run(
        [*_project_tool_args("mutmut==3.8.0"), "mutmut", "run", "--max-children", "2"],
        timeout=600,
    )
    print(out)
    return code == 0


def _gate_audit() -> bool:
    """Gate 9: audit only the selected project's installed packages."""
    site_packages = sysconfig.get_path("purelib")
    print(f"Audit target: {site_packages}")
    code, out = _run(
        [
            *_project_tool_args("pip-audit==2.10.1"),
            "pip_audit",
            "--path",
            site_packages,
            "--skip-editable",
        ],
        timeout=300,
    )
    print(out)
    return code == 0


_SMOKE_PROGRAM = """
import re
import sys
from pathlib import Path

from typer.testing import CliRunner

from mattstack.cli import app
from mattstack.config import BackendFramework, ProjectConfig
from mattstack.post_processors.customizer import customize_backend

root = Path(sys.argv[1])

help_run = CliRunner().invoke(app, ["audit", "--help"])
assert help_run.exit_code == 0, help_run.output
help_text = re.sub(r"\\x1b\\[[0-9;]*m", "", help_run.output)
for flag in ("--baseline", "--write-baseline"):
    assert flag in help_text, f"audit --help is missing {flag}: {help_text}"

django = root / "django-ninja"
(django / "backend").mkdir(parents=True)
(django / "backend" / "pyproject.toml").write_text(
    '[project]\\nname = "django-ninja-boilerplate"\\nrequires-python = ">=3.13"\\n'
)
customize_backend(
    ProjectConfig(
        name="pin-django", path=django, backend_framework=BackendFramework.DJANGO_NINJA
    )
)
pin = django / "backend" / ".python-version"
assert pin.read_text() == "3.13\\n", f"django pin: {pin.read_text()!r}"

fastapi = root / "fastapi"
(fastapi / "backend").mkdir(parents=True)
(fastapi / "backend" / "pyproject.toml").write_text(
    '[project]\\nname = "fastapi-postgres-boilerplate"\\nrequires-python = ">=3.13"\\n'
)
fastapi_pin = fastapi / "backend" / ".python-version"
fastapi_pin.write_text("3.12\\n")
customize_backend(
    ProjectConfig(
        name="pin-fastapi", path=fastapi, backend_framework=BackendFramework.FASTAPI
    )
)
assert fastapi_pin.read_text() == "3.12\\n", f"fastapi pin: {fastapi_pin.read_text()!r}"

nestjs = root / "nestjs"
(nestjs / "backend").mkdir(parents=True)
customize_backend(
    ProjectConfig(
        name="pin-nestjs", path=nestjs, backend_framework=BackendFramework.NESTJS
    )
)
assert not (nestjs / "backend" / ".python-version").exists(), "nestjs pin"
"""


def _smoke_installed_wheel(venv_python: Path, work: Path, timeout: int) -> bool:
    """Prove the installed wheel exposes the audit baseline flags and writes the Python pin."""
    root = work / "pin-smoke"
    root.mkdir()
    code, out = _run([str(venv_python), "-c", _SMOKE_PROGRAM, str(root)], timeout=timeout)
    if code != 0:
        print(out)
        return False
    return True


def _check_agent_docs() -> bool:
    """Prove the agent-docs check passes here and rejects a broken copy."""
    script = Path(__file__).resolve().parent / "check_agent_docs.py"
    spec = importlib.util.spec_from_file_location("check_agent_docs", script)
    if spec is None or spec.loader is None:
        print(f"agent-docs: cannot load {script}")
        return False
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = Path(__file__).resolve().parent.parent

    problems = module.check(root)
    if problems:
        print("\n".join(problems))
        return False

    heading = module.REQUIRED_HEADINGS[0]
    with tempfile.TemporaryDirectory(prefix="mattstack-agent-docs-") as tmp:
        broken = Path(tmp)
        for name in ("AGENTS.md",):
            shutil.copy(root / name, broken / name)
        agents = broken / "AGENTS.md"
        kept = [
            line
            for line in agents.read_text(encoding="utf-8").splitlines(keepends=True)
            if heading not in line
        ]
        agents.write_text("".join(kept), encoding="utf-8")
        rejected = [problem for problem in module.check(broken) if heading in problem]

    if not rejected:
        print(f"agent-docs: broken copy without {heading!r} still passed")
        return False

    with tempfile.TemporaryDirectory(prefix="mattstack-agent-docs-") as tmp:
        readded = Path(tmp)
        shutil.copy(root / "AGENTS.md", readded / "AGENTS.md")
        (readded / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        claude_rejected = [p for p in module.check(readded) if p.startswith("CLAUDE.md:")]

    if not claude_rejected:
        print("agent-docs: copy with a re-added CLAUDE.md still passed")
        return False
    print("agent-docs: repo passes; broken copy and re-added CLAUDE.md rejected")
    return True


def _smoke_fleet(executable: str, work: Path, timeout: int) -> bool:
    """Prove the installed wheel lists clones and fails a conformance rule."""
    base = work / "fleet"
    seed = base / "seed" / "django-ninja-boilerplate"
    root = base / "root"
    origin = base / "origin.git"
    next_seed = base / "seed" / "nextjs-starter"
    next_origin = base / "origin-next.git"
    seed.mkdir(parents=True)
    root.mkdir()
    env = ["env", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_COUNT=0"]
    identity = ["-c", "user.name=fleet", "-c", "user.email=fleet@example.com"]

    def git(cwd: Path, *args: str) -> bool:
        code, output = _run([*env, "git", *args], cwd=cwd, timeout=timeout)
        if code != 0:
            print(output)
        return code == 0

    if not git(base, "init", "-q", "-b", "main", str(seed)):
        return False
    (seed / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    if not git(seed, "add", "AGENTS.md"):
        return False
    if not git(seed, *identity, "commit", "-qm", "init"):
        return False
    if not git(base, "clone", "-q", "--bare", str(seed), str(origin)):
        return False
    if not git(base, "clone", "-q", str(origin), str(root / seed.name)):
        return False

    if not git(base, "init", "-q", "-b", "main", str(next_seed)):
        return False
    (next_seed / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (next_seed / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
    if not git(next_seed, "add", "AGENTS.md", "CLAUDE.md"):
        return False
    if not git(next_seed, *identity, "commit", "-qm", "init"):
        return False
    if not git(base, "clone", "-q", "--bare", str(next_seed), str(next_origin)):
        return False
    if not git(base, "clone", "-q", str(next_origin), str(root / next_seed.name)):
        return False

    code, out = _run([executable, "fleet", "list", "--root", str(root), "--json"], timeout=timeout)
    if code != 0:
        print(out)
        return False
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        print(f"fleet list: output is not JSON\n{out}")
        return False
    if len(rows) != 16:
        print(f"fleet list: expected 16 rows, got {len(rows)}\n{out}")
        return False
    present = [row for row in rows if row.get("name") == seed.name]
    if len(present) != 1 or present[0].get("present") is not True:
        print(f"fleet list: fixture clone not reported present\n{out}")
        return False
    print("fleet list: installed wheel reports 16 rows and the fixture clone")

    code, out = _run([executable, "fleet", "check", "--root", str(root), "--json"], timeout=timeout)
    if code != 1:
        print(f"fleet check: expected exit 1, got {code}\n{out}")
        return False
    try:
        report = json.loads(out)
    except json.JSONDecodeError:
        print(f"fleet check: output is not JSON\n{out}")
        return False
    by_name = {repo.get("name"): repo for repo in report.get("repos", [])}
    for name, expected in (
        ("nextjs-starter", "FAIL"),
        ("django-ninja-boilerplate", "PASS"),
    ):
        results = by_name.get(name, {}).get("results", {})
        status = results.get("no-claude-md", {}).get("status")
        if status != expected:
            print(f"fleet check: {name} no-claude-md is {status}, want {expected}\n{out}")
            return False
    print("fleet check: nextjs-starter fails no-claude-md; django-ninja passes")

    gh_fake = base / "gh"
    gh_fake.write_text(
        '#!/bin/sh\necho "$*" >> "$FAKE_GH_LOG"\n'
        'if [ "$1 $2" = "issue list" ]; then printf "[]"; '
        'else echo "https://github.com/x/issues/1"; fi\n',
        encoding="utf-8",
    )
    gh_fake.chmod(0o755)
    gh_log = base / "gh.log"
    gh_log.write_text("", encoding="utf-8")
    body = base / "body.md"
    body.write_text("Smoke body\n", encoding="utf-8")
    # _run has no env parameter, so pass the variables by prefixing with env.
    issue_env = [
        "env",
        f"PATH={gh_fake.parent}:{os.environ.get('PATH', '')}",
        f"FAKE_GH_LOG={gh_log}",
    ]
    code, out = _run(
        [
            *issue_env,
            executable,
            "fleet",
            "issue",
            "--title",
            "Smoke title",
            "--body-file",
            str(body),
            "--repos",
            "nextjs-*",
            "--dry-run",
        ],
        timeout=timeout,
    )
    if code != 0:
        print(f"fleet issue: expected exit 0, got {code}\n{out}")
        return False
    if "issue create" in gh_log.read_text(encoding="utf-8"):
        print(f"fleet issue: dry-run ran gh issue create\n{out}")
        return False
    print("fleet issue: dry-run lists open titles and creates nothing")
    return True


def _strip_ansi(text: str) -> str:
    """Drop ANSI escape sequences so flag checks survive rich-formatted output."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _gate_install() -> bool:
    """Gate 10: build a wheel from the sdist and smoke-test it in a fresh venv."""
    if not _check_agent_docs():
        return False
    bin_ = shutil.which("uv") or "uv"
    timeout = 600
    with tempfile.TemporaryDirectory(prefix="mattstack-install-") as tmp:
        work = Path(tmp)
        code, out = _run([bin_, "build", "--sdist", "-o", str(work)], timeout=timeout)
        if code != 0:
            print(out)
            return False
        sdists = sorted(work.glob("*.tar.gz"))
        if len(sdists) != 1:
            print(f"Expected one sdist in {work}, found {[path.name for path in sdists]}")
            return False
        code, out = _run(
            [bin_, "build", "--wheel", "-o", str(work), str(sdists[0])], timeout=timeout
        )
        if code != 0:
            print(out)
            return False
        wheels = sorted(work.glob("*.whl"))
        if len(wheels) != 1:
            print(f"Expected one wheel in {work}, found {[path.name for path in wheels]}")
            return False
        venv = work / "venv"
        code, out = _run([bin_, "venv", str(venv)], timeout=timeout)
        if code != 0:
            print(out)
            return False
        code, out = _run(
            [bin_, "pip", "install", "--python", str(venv / "bin" / "python"), str(wheels[0])],
            timeout=timeout,
        )
        if code != 0:
            print(out)
            return False
        executable = str(venv / "bin" / "mattstack")
        code, out = _run([executable, "--version"], timeout=timeout)
        wheel_version = wheels[0].name.split("-")[1]
        if code != 0 or out.strip() != f"mattstack {wheel_version}":
            print(out)
            return False
        for command in ([executable, "--help"], [executable, "sync", "--help"]):
            code, out = _run(command, timeout=timeout)
            if code != 0:
                print(out)
                return False
        code, out = _run([executable, "sync2"], timeout=timeout)
        if code == 0 or "Did you mean" not in out:
            print(out)
            return False
        # The --breaking check needs real help text, so like the checks below
        # it runs only when the console script exists (a recorded run in
        # tests/test_gauntlet_script.py answers every step with empty output).
        if Path(executable).is_file():
            code, out = _run([executable, "sync", "check", "--help"], timeout=timeout)
            out = _strip_ansi(out)
            if code != 0 or "--breaking" not in out:
                print(out)
                return False
        # The flag check needs real help text, so like the fleet smoke below
        # it runs only when the console script exists (a recorded run in
        # tests/test_gauntlet_script.py answers every step with empty output).
        if Path(executable).is_file():
            code, out = _run([executable, "audit", "--help"], timeout=timeout)
            out = _strip_ansi(out)
            if code != 0 or "--baseline" not in out or "--write-baseline" not in out:
                print(out)
                return False
        # The smoke drives the console script the wheel installed (#178).
        if Path(executable).is_file() and not _smoke_fleet(executable, work, timeout):
            return False
        return _smoke_installed_wheel(venv / "bin" / "python", work, timeout)


# ---------------------------------------------------------------------------
# gate registry
# ---------------------------------------------------------------------------

GATES: list[Gate] = [
    Gate("format", "ruff format --check", quick=True, run=_gate_ruff_format),
    Gate("lint", "ruff check (50+ rules)", quick=True, run=_gate_ruff_lint),
    Gate("typecheck", "mypy strict", quick=True, run=_gate_mypy),
    Gate("security", "bandit scan", quick=True, run=_gate_bandit),
    Gate("arch", "layer enforcement", quick=True, run=_gate_arch),
    Gate("filelength", "400-line limit", quick=True, run=_gate_file_length),
    Gate("test", "pytest + coverage", quick=True, run=_gate_test),
    Gate("mutation", "mutmut", quick=False, run=_gate_mutation),
    Gate("audit", "pip-audit", quick=False, run=_gate_audit),
    Gate("install", "wheel build + installed smoke test", quick=True, run=_gate_install),
]


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="mattstack-cli gauntlet runner")
    parser.add_argument("--quick", action="store_true", help="Skip mutation and audit gates")
    parser.add_argument("--gate", type=str, help="Run a single gate by name")
    args = parser.parse_args()

    if args.gate:
        gate_map = {g.name: g for g in GATES}
        if args.gate not in gate_map:
            print(f"Unknown gate: {args.gate}")
            print(f"Available: {', '.join(gate_map)}")
            sys.exit(2)
        gates = [gate_map[args.gate]]
    else:
        gates = [g for g in GATES if not args.quick or g.quick]

    print(
        f"Running {'quick ' if args.quick and not args.gate else ''}gauntlet — {len(gates)} gates\n"
    )

    passed = 0
    failed = 0
    for gate in gates:
        try:
            status = "PASS" if gate.run() else "FAIL"
        except ValueError as error:
            print(f"Prerequisite error: {error}")
            status = "FAIL"
        if status == "PASS":
            passed += 1
        else:
            failed += 1
        print(f"  [{status}] {gate.name}: {gate.description}")

    print(f"\n{passed} passed, {failed} failed, {len(gates)} total")

    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
