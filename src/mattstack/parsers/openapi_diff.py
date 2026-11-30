"""Compare two OpenAPI documents and report breaking changes.

Pure functions over parsed JSON: no I/O, no generator, no node. ``kind`` values
are a public contract; `sync check --breaking` prints them verbatim.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_PREFIX = "#/components/schemas/"
_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})


@dataclass(frozen=True)
class Change:
    kind: str
    method: str
    path: str
    detail: str


@dataclass(frozen=True)
class DiffResult:
    breaking: list[Change] = field(default_factory=list)
    non_breaking: int = 0


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class _Document:
    """Resolve local component ``$ref`` values, stopping at cycles."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.paths = _object(document.get("paths"))
        self.schemas = _object(_object(document.get("components")).get("schemas"))

    def resolve(self, node: Any) -> dict[str, Any]:
        seen: set[str] = set()
        while isinstance(node, dict) and isinstance(ref := node.get("$ref"), str):
            if not ref.startswith(_PREFIX) or ref in seen:
                break
            seen.add(ref)
            node = self.schemas.get(ref[len(_PREFIX) :])
        return _object(node)


class _Diff:
    """Accumulate differences between a base and a head document."""

    def __init__(self, base: dict[str, Any], head: dict[str, Any]) -> None:
        self.base, self.head = _Document(base), _Document(head)
        self.breaking: list[Change] = []
        self.non_breaking = 0
        self.label, self.path = "", ""

    def add(self, kind: str, detail: str) -> None:
        self.breaking.append(Change(kind, self.label, self.path, detail))

    def compare_shape(self, before: Any, after: Any, name: str) -> None:
        old, new = self.base.resolve(before), self.head.resolve(after)
        old_type, new_type = old.get("type"), new.get("type")
        if isinstance(old_type, str) and isinstance(new_type, str) and old_type != new_type:
            self.add("type_changed", f"{name}: {old_type} -> {new_type}")
        old_enum, new_enum = old.get("enum"), new.get("enum")
        if isinstance(old_enum, list) and isinstance(new_enum, list):
            removed = [value for value in old_enum if value not in new_enum]
            if removed:
                shown = ", ".join(str(value) for value in removed)
                self.add("enum_value_removed", f"{name}: removed {shown}")

    @staticmethod
    def shape(document: _Document, schema: Any) -> tuple[dict[str, Any], set[str]]:
        node = document.resolve(schema)
        if node.get("type") == "array":
            node = document.resolve(node.get("items"))
        names = {value for value in node.get("required") or [] if isinstance(value, str)}
        return _object(node.get("properties")), names

    @staticmethod
    def json_schema(container: Any) -> Any:
        media = _object(_object(container).get("content")).get("application/json")
        return _object(media).get("schema")

    @staticmethod
    def parameters(
        item: dict[str, Any], operation: dict[str, Any], document: _Document
    ) -> dict[tuple[str, str], dict[str, Any]]:
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for source in (item.get("parameters"), operation.get("parameters")):
            for parameter in source if isinstance(source, list) else []:
                entry = document.resolve(parameter)
                name, location = entry.get("name"), entry.get("in")
                if isinstance(name, str) and isinstance(location, str):
                    merged[(location, name)] = entry
        return merged

    def operation(
        self,
        item: dict[str, Any],
        head_item: dict[str, Any],
        base_op: dict[str, Any],
        head_op: dict[str, Any],
    ) -> None:
        base_params = self.parameters(item, base_op, self.base)
        head_params = self.parameters(head_item, head_op, self.head)
        for (location, name), after in head_params.items():
            before = base_params.get((location, name))
            if after.get("required") is True and (
                before is None or before.get("required") is not True
            ):
                self.add("required_added", f"parameter '{name}' ({location}) is required")
        for key, before in base_params.items():
            head_param = head_params.get(key)
            if head_param is None:
                continue
            if before.get("required") is True and head_param.get("required") is not True:
                self.non_breaking += 1
            name = f"parameter '{key[1]}' ({key[0]})"
            self.compare_shape(before.get("schema"), head_param.get("schema"), name)

        base_props, base_required = self.shape(
            self.base, self.json_schema(base_op.get("requestBody"))
        )
        head_props, head_required = self.shape(
            self.head, self.json_schema(head_op.get("requestBody"))
        )
        for name, after in head_props.items():
            before = base_props.get(name)
            if before is None:
                if name in head_required:
                    self.add("required_added", f"request property '{name}' is required")
                else:
                    self.non_breaking += 1
                continue
            if name in head_required and name not in base_required:
                self.add("required_added", f"request property '{name}' is required")
            elif name in base_required and name not in head_required:
                self.non_breaking += 1
            self.compare_shape(before, after, f"request property '{name}'")

        base_responses = _object(base_op.get("responses"))
        head_responses = _object(head_op.get("responses"))
        for code, base_response in base_responses.items():
            if not code.startswith("2"):
                continue
            head_response = head_responses.get(code)
            if head_response is None:
                self.add("status_removed", f"response {code} removed")
                continue
            old_props, _ = self.shape(self.base, self.json_schema(base_response))
            new_props, _ = self.shape(self.head, self.json_schema(head_response))
            for name in old_props:
                if name not in new_props:
                    self.add("property_removed", f"response {code} property '{name}' removed")
                    continue
                self.compare_shape(
                    old_props[name], new_props[name], f"response {code} property '{name}'"
                )
            self.non_breaking += sum(1 for name in new_props if name not in old_props)
        self.non_breaking += sum(
            1 for code in head_responses if code.startswith("2") and code not in base_responses
        )

    def result(self) -> DiffResult:
        for path, base_item in self.base.paths.items():
            self.path = path
            item = _object(base_item)
            head_item = self.head.paths.get(path)
            if not isinstance(head_item, dict):
                self.label = ""
                self.add("path_removed", "path removed")
                continue
            base_ops = {m: o for m, o in item.items() if m in _METHODS and isinstance(o, dict)}
            head_ops = {m: o for m, o in head_item.items() if m in _METHODS and isinstance(o, dict)}
            for method, base_op in base_ops.items():
                self.label = method.upper()
                head_op = head_ops.get(method)
                if head_op is None:
                    self.add("operation_removed", f"{self.label} operation removed")
                    continue
                self.operation(item, head_item, base_op, head_op)
            self.non_breaking += sum(1 for method in head_ops if method not in base_ops)
        self.non_breaking += sum(1 for path in self.head.paths if path not in self.base.paths)
        return DiffResult(breaking=self.breaking, non_breaking=self.non_breaking)


def breaking_changes(base: dict[str, Any], head: dict[str, Any]) -> DiffResult:
    """Return the breaking changes from ``base`` to ``head``, plus a non-breaking count."""
    return _Diff(base, head).result()
