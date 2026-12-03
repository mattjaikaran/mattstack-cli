"""Vector auditor — pgvector fields, indexes, and opclasses."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from mattstack.auditors.base import AuditConfig, AuditFinding, AuditType, BaseAuditor, Severity
from mattstack.parsers.utils import SKIP_DIRS

DISTANCE_OPCLASSES: dict[str, str] = {
    "CosineDistance": "vector_cosine_ops",
    "L2Distance": "vector_l2_ops",
    "MaxInnerProduct": "vector_ip_ops",
}
OPCLASSES = frozenset(DISTANCE_OPCLASSES.values())
INDEX_CLASSES = frozenset({"HnswIndex", "IvfflatIndex"})
# Migrations recreate the model's indexes; they are not the definition to audit.
SKIP_PARTS = SKIP_DIRS | {"migrations"}


@dataclass(frozen=True)
class _RawIndex:
    line: int
    fields: list[str]
    opclass: str | None


@dataclass(frozen=True)
class _Index:
    """An index seen in a model, kept for the cross-file opclass comparison."""

    path: Path
    line: int
    field: str
    opclass: str


@dataclass(frozen=True)
class _Distance:
    field: str
    distance: str


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _literal_int(node: ast.expr | None) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        if isinstance(node.value, bool):
            return None
        return node.value
    return None


def _literal_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _string_list(node: ast.expr | None) -> list[str]:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return []
    return [value for element in node.elts if (value := _literal_str(element)) is not None]


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _assignment(stmt: ast.stmt) -> tuple[str, ast.expr] | None:
    if isinstance(stmt, ast.Assign):
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                return target.id, stmt.value
        return None
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.value is not None
    ):
        return stmt.target.id, stmt.value
    return None


def _constants(tree: ast.Module) -> dict[str, int]:
    """Module-level int literals, including annotated assignments."""
    values: dict[str, int] = {}
    for stmt in tree.body:
        found = _assignment(stmt)
        if found is None:
            continue
        name, value = found
        literal = _literal_int(value)
        if literal is not None:
            values[name] = literal
    return values


def _distances(tree: ast.Module) -> list[_Distance]:
    """Distance calls whose first argument is a string literal field name."""
    found: list[_Distance] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        distance = _call_name(node)
        if distance not in DISTANCE_OPCLASSES or not node.args:
            continue
        field = _literal_str(node.args[0])
        if field is not None:
            found.append(_Distance(field=field, distance=distance))
    return found


def _indexes(class_node: ast.ClassDef) -> list[_RawIndex]:
    """HNSW and IVFFlat indexes declared in the class's ``Meta.indexes``."""
    meta = next(
        (
            stmt
            for stmt in class_node.body
            if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta"
        ),
        None,
    )
    if meta is None:
        return []
    for stmt in meta.body:
        found = _assignment(stmt)
        if found is None:
            continue
        name, value = found
        if name != "indexes" or not isinstance(value, (ast.List, ast.Tuple)):
            continue
        indexes: list[_RawIndex] = []
        for element in value.elts:
            if _call_name(element) not in INDEX_CLASSES or not isinstance(element, ast.Call):
                continue
            opclasses = _keyword(element, "opclasses")
            first = None
            if isinstance(opclasses, (ast.List, ast.Tuple)) and opclasses.elts:
                first = _literal_str(opclasses.elts[0])
            indexes.append(
                _RawIndex(
                    line=element.lineno,
                    fields=_string_list(_keyword(element, "fields")),
                    opclass=first,
                )
            )
        return indexes
    return []


def _vector_fields(class_node: ast.ClassDef) -> list[tuple[str, int, ast.expr | None]]:
    """``(field name, line, dimensions expression)`` for each ``VectorField``."""
    fields: list[tuple[str, int, ast.expr | None]] = []
    for stmt in class_node.body:
        found = _assignment(stmt)
        if found is None:
            continue
        name, value = found
        if _call_name(value) != "VectorField" or not isinstance(value, ast.Call):
            continue
        fields.append((name, stmt.lineno, _keyword(value, "dimensions")))
    return fields


class VectorAuditor(BaseAuditor):
    """Check pgvector fields, their indexes, and the distance opclass they use."""

    audit_type = AuditType.VECTORS

    def __init__(self, config: AuditConfig) -> None:
        super().__init__(config)
        self._indexes: list[_Index] = []

    def run(self) -> list[AuditFinding]:
        backend = self.config.project_path / "backend"
        if not backend.is_dir():
            return self.findings

        distances: list[_Distance] = []
        for path in sorted(backend.rglob("*.py")):
            if SKIP_PARTS.intersection(path.relative_to(backend).parts):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            distances.extend(_distances(tree))
            constants = _constants(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    self._audit_class(path, node, constants)

        self._compare_distances(distances)
        return self.findings

    def _audit_class(self, path: Path, node: ast.ClassDef, constants: dict[str, int]) -> None:
        indexes = _indexes(node)
        for name, line, dimensions in _vector_fields(node):
            self._check_dimensions(path, name, line, dimensions, constants)
            matching = [index for index in indexes if name in index.fields]
            if not matching:
                self.add_finding(
                    Severity.WARNING,
                    self._rel(path),
                    line,
                    f"vector field {name} has no HNSW or IVFFlat index",
                    f'Add an HnswIndex or IvfflatIndex with fields=["{name}"] to Meta.indexes',
                )
                continue
            allowed = ", ".join(sorted(OPCLASSES))
            for index in matching:
                if index.opclass is None:
                    self.add_finding(
                        Severity.ERROR,
                        self._rel(path),
                        index.line,
                        f"index on {name} has no opclass; expected one of {allowed}",
                        "Set opclasses to the opclass that matches the distance function",
                    )
                    continue
                if index.opclass not in OPCLASSES:
                    self.add_finding(
                        Severity.ERROR,
                        self._rel(path),
                        index.line,
                        f"index on {name} uses opclass {index.opclass}; expected one of {allowed}",
                        "Use the opclass that matches the distance function",
                    )
                    continue
                self._indexes.append(
                    _Index(
                        path=path,
                        line=index.line,
                        field=name,
                        opclass=index.opclass,
                    )
                )

    def _check_dimensions(
        self,
        path: Path,
        name: str,
        line: int,
        node: ast.expr | None,
        constants: dict[str, int],
    ) -> None:
        if node is None:
            self.add_finding(
                Severity.ERROR,
                self._rel(path),
                line,
                f"vector field {name} has no dimensions; set a positive int",
                "Pass dimensions=1536 (or another positive int) to VectorField",
            )
            return
        value = _literal_int(node)
        if value is not None:
            if value <= 0:
                self.add_finding(
                    Severity.ERROR,
                    self._rel(path),
                    line,
                    f"vector field {name} has dimensions {value}; expected a positive int",
                    "Use a positive int for dimensions",
                )
            return
        if isinstance(node, ast.Name):
            if node.id not in constants:
                self.add_finding(
                    Severity.WARNING,
                    self._rel(path),
                    line,
                    f"cannot resolve dimensions for {name}; define it in this module "
                    "or use an int literal",
                    f"Define {node.id} = <positive int> in this module or pass an int literal",
                )
                return
            resolved = constants[node.id]
            if resolved <= 0:
                self.add_finding(
                    Severity.ERROR,
                    self._rel(path),
                    line,
                    f"vector field {name} has dimensions {resolved}; expected a positive int",
                    "Use a positive int for dimensions",
                )
            return
        self.add_finding(
            Severity.ERROR,
            self._rel(path),
            line,
            f"vector field {name} has invalid dimensions; expected a positive int",
            "Pass a positive int literal or a module-level int constant",
        )

    def _compare_distances(self, distances: list[_Distance]) -> None:
        """An index opclass must match the distance function used on its field."""
        for index in self._indexes:
            for distance in distances:
                if distance.field != index.field:
                    continue
                expected = DISTANCE_OPCLASSES[distance.distance]
                if expected == index.opclass:
                    continue
                self.add_finding(
                    Severity.ERROR,
                    self._rel(index.path),
                    index.line,
                    f"index on {index.field} uses {index.opclass} "
                    f"but {distance.distance} is used on it",
                    f"Change the index opclass to {expected} or use {distance.distance} "
                    "consistently",
                )
