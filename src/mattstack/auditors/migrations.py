"""Static auditor for unsafe Django migration files."""

from __future__ import annotations

import ast
from pathlib import Path

from mattstack.auditors.base import AuditFinding, AuditType, BaseAuditor, Severity

SKIP_PARTS = frozenset({".venv", "node_modules", "__pycache__"})
CONCURRENT_INDEX_OPS = frozenset({"AddIndexConcurrently", "RemoveIndexConcurrently"})


class MigrationsAuditor(BaseAuditor):
    """Lint Django migrations for patterns that break deploys.

    Opt-in only: ``--type migrations`` runs it. The scan sees every migration
    in the project, so only rules that are unsafe regardless of history are
    errors; the rest are review prompts.
    """

    audit_type = AuditType.MIGRATIONS

    def run(self) -> list[AuditFinding]:
        for path in self._migration_files():
            self._audit_file(path)
        return self.findings

    def _migration_files(self) -> list[Path]:
        root = self.config.project_path
        return sorted(
            path
            for path in root.rglob("migrations/[0-9]*.py")
            if path.is_file() and not SKIP_PARTS.intersection(path.parts)
        )

    def _audit_file(self, path: Path) -> None:
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            self._emit(
                set(),
                "parse",
                Severity.WARNING,
                path,
                exc.lineno or 1,
                f"Cannot parse migration file: {exc.msg}",
                "Fix the syntax error so the audit can inspect this migration",
            )
            return

        migration = _migration_class(tree)
        operations = _operations(migration)
        created = _created_models(operations)
        emitted: set[str] = set()

        if "merge" in path.name.lower() or _duplicate_app_dependencies(migration, operations):
            self._emit(
                emitted,
                "no-merge",
                Severity.ERROR,
                path,
                _line(migration),
                "Merge migrations are banned",
                "Rebase onto the target branch and regenerate the migration",
            )

        if any(_call_name(op) in CONCURRENT_INDEX_OPS for op in operations) and not (
            _sets_atomic_false(migration)
        ):
            self._emit(
                emitted,
                "SM018",
                Severity.ERROR,
                path,
                _line(migration),
                "Concurrent index operation requires atomic = False",
                "Set atomic = False on the Migration class",
            )

        for op in operations:
            violation = _operation_violation(op, created)
            if violation is None:
                continue
            rule, message, suggestion = violation
            self._emit(emitted, rule, Severity.WARNING, path, _line(op), message, suggestion)

    def _emit(
        self,
        emitted: set[str],
        rule: str,
        severity: Severity,
        path: Path,
        line: int,
        message: str,
        suggestion: str = "",
    ) -> None:
        if rule in emitted:
            return
        emitted.add(rule)
        self.add_finding(severity, self._rel(path), line, f"[{rule}] {message}", suggestion)


def _operation_violation(op: ast.Call, created: set[str]) -> tuple[str, str, str] | None:
    name = _call_name(op)
    if name == "AddField":
        return _add_field_violation(op)
    if name == "AddIndex":
        return _index_violation(op, created)
    if name == "AddConstraint":
        return _constraint_violation(op, created)
    if name == "RunPython":
        return _run_python_violation(op)
    if name == "RenameField":
        return (
            "SM006",
            "RenameField renames the column immediately",
            "Add the new column, dual-write, then remove the old one in a later release",
        )
    if name == "RenameModel":
        return (
            "SM014",
            "RenameModel renames the table immediately",
            "Copy the table and switch reads, then drop the old table in a later release",
        )
    if name == "RemoveField":
        return (
            "SM002",
            "RemoveField drops the column and its data immediately",
            "Stop using the field in one release, then drop it in the next",
        )
    return None


def _add_field_violation(op: ast.Call) -> tuple[str, str, str] | None:
    field = _keyword(op, "field")
    if not isinstance(field, ast.Call):
        return None
    if _call_name(field) == "ManyToManyField":
        return None
    if _keyword(field, "default") is not None or _keyword(field, "db_default") is not None:
        return None
    null = _keyword(field, "null")
    if isinstance(null, ast.Constant) and null.value is True:
        return None
    return (
        "SM001",
        "AddField without a default or null=True fails on a non-empty table",
        "Add default= or db_default=, or make the field null=True and backfill it",
    )


def _index_violation(op: ast.Call, created: set[str]) -> tuple[str, str, str] | None:
    model = _constant_str(_keyword(op, "model_name"))
    if model is None or model.lower() in created:
        return None
    return (
        "SM010",
        f"AddIndex on existing table '{model}' builds the index under lock",
        "Use AddIndexConcurrently with atomic = False",
    )


def _constraint_violation(op: ast.Call, created: set[str]) -> tuple[str, str, str] | None:
    if _call_name(_keyword(op, "constraint")) != "UniqueConstraint":
        return None
    model = _constant_str(_keyword(op, "model_name"))
    if model is None or model.lower() in created:
        return None
    return (
        "SM011",
        f"AddConstraint of UniqueConstraint on existing table '{model}' builds an index under lock",
        "Add the constraint concurrently on PostgreSQL, or accept a maintenance window",
    )


def _run_python_violation(op: ast.Call) -> tuple[str, str, str] | None:
    if len(op.args) >= 2 or _keyword(op, "reverse_code") is not None:
        return None
    return (
        "SM016",
        "RunPython has no reverse function",
        "Pass migrations.RunPython.noop as the reverse, or define reverse_code",
    )


def _migration_class(tree: ast.Module) -> ast.ClassDef | None:
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if any(
            (isinstance(base, ast.Name) and base.id == "Migration")
            or (isinstance(base, ast.Attribute) and base.attr == "Migration")
            for base in node.bases
        ):
            return node
    return None


def _operations(migration: ast.ClassDef | None) -> list[ast.Call]:
    if migration is None:
        return []
    value = _assignment_value(migration, "operations")
    if not isinstance(value, (ast.List, ast.Tuple)):
        return []
    return [item for item in value.elts if isinstance(item, ast.Call)]


def _created_models(operations: list[ast.Call]) -> set[str]:
    created: set[str] = set()
    for op in operations:
        if _call_name(op) != "CreateModel":
            continue
        name = _constant_str(_keyword(op, "name"))
        if name is not None:
            created.add(name.lower())
    return created


def _duplicate_app_dependencies(migration: ast.ClassDef | None, operations: list[ast.Call]) -> bool:
    if migration is None or operations:
        return False
    dependencies = _assignment_value(migration, "dependencies")
    if not isinstance(dependencies, (ast.List, ast.Tuple)):
        return False
    counts: dict[str, int] = {}
    for dependency in dependencies.elts:
        if isinstance(dependency, ast.Tuple) and dependency.elts:
            app = _constant_str(dependency.elts[0])
            if app is not None:
                counts[app] = counts.get(app, 0) + 1
    return any(count >= 2 for count in counts.values())


def _sets_atomic_false(migration: ast.ClassDef | None) -> bool:
    if migration is None:
        return False
    value = _assignment_value(migration, "atomic")
    return isinstance(value, ast.Constant) and value.value is False


def _assignment_value(node: ast.ClassDef, name: str) -> ast.expr | None:
    for statement in node.body:
        if isinstance(statement, ast.Assign):
            if any(
                isinstance(target, ast.Name) and target.id == name for target in statement.targets
            ):
                return statement.value
        elif (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == name
        ):
            return statement.value
    return None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _call_name(node: ast.AST | None) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _constant_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _line(node: ast.AST | None) -> int:
    if node is None:
        return 1
    lineno = getattr(node, "lineno", 1)
    return lineno if isinstance(lineno, int) else 1
