"""Architecture gate auditor: every component wires an architecture check."""

from __future__ import annotations

import json
from pathlib import Path

from mattstack.auditors.base import AuditFinding, AuditType, BaseAuditor, Severity
from mattstack.project import EnvFileError, ResolvedProject, resolve_project

GATE_TOKENS = ("check_architecture", "check-architecture", "check_conventions")
GATE_FILES = ("justfile", "Makefile", ".pre-commit-config.yaml")
MISSING_GATE = (
    "no architecture gate found (expected check_architecture or check_conventions "
    "in justfile, Makefile, .pre-commit-config.yaml, or package.json scripts)"
)


class ArchitectureAuditor(BaseAuditor):
    """Report components that do not wire an architecture gate."""

    audit_type = AuditType.ARCHITECTURE

    def run(self) -> list[AuditFinding]:
        try:
            project = resolve_project(self.config.project_path)
        except EnvFileError as exc:
            self.add_finding(
                Severity.WARNING,
                Path("."),
                0,
                str(exc),
                "Fix .env or mattstack.yml, then rerun the audit",
            )
            return self.findings
        for name, directory, is_frontend in _components(project):
            if _has_gate(project.root, directory, name, is_frontend):
                continue
            self.add_finding(
                Severity.WARNING,
                self._rel(directory),
                0,
                MISSING_GATE,
                f"Add a check_architecture or check_conventions recipe or script to {name}",
            )
        return self.findings


def _components(project: ResolvedProject) -> list[tuple[str, Path, bool]]:
    """Return (name, dir, is_frontend) for existing components, deduped by path."""
    candidates: list[tuple[str, Path, bool]] = []
    if project.backend_framework is not None and project.backend_dir.is_dir():
        candidates.append(("backend", project.backend_dir, False))
    if project.frontend_framework is not None and project.frontend_dir.is_dir():
        candidates.append(("frontend", project.frontend_dir, True))
    seen: set[Path] = set()
    components: list[tuple[str, Path, bool]] = []
    for candidate in candidates:
        resolved = candidate[1].resolve()
        if resolved not in seen:
            seen.add(resolved)
            components.append(candidate)
    return components


def _has_gate(root: Path, directory: Path, name: str, is_frontend: bool) -> bool:
    """A component is gated by its own files, a root file naming it, or its scripts."""
    if any(_file_has_gate(directory / filename) for filename in GATE_FILES):
        return True
    if directory.resolve() != root.resolve() and any(
        _file_has_gate(root / filename, component=name) for filename in GATE_FILES
    ):
        return True
    return is_frontend and _scripts_have_gate(directory / "package.json")


def _file_has_gate(path: Path, component: str | None = None) -> bool:
    """Match a gate token in the file text, scoping monorepo root lines to a component."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if component is None:
        return any(token in text for token in GATE_TOKENS)
    for line in text.splitlines():
        if not any(token in line for token in GATE_TOKENS):
            continue
        if f"{component}/" in line or f"cd {component}" in line:
            return True
    return False


def _scripts_have_gate(path: Path) -> bool:
    """Match a gate token in a package.json scripts value."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return False
    return any(
        isinstance(command, str) and any(token in command for token in GATE_TOKENS)
        for command in scripts.values()
    )
