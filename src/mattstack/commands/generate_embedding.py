"""`generate embedding`: add a pgvector embedding model with an HNSW index."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Annotated, Any

import typer

from mattstack.commands.codegen.backend_layout import GenerateError
from mattstack.commands.codegen.fields import (
    FieldSpecError,
    to_pascal,
    to_snake,
    validate_model_name,
)
from mattstack.commands.codegen.plan import FilePlan
from mattstack.commands.generate_crud import (
    AppOption,
    DryRunOption,
    ForceOption,
    PathOption,
    finish,
    resolve_dirs,
)
from mattstack.templates.embedding_model import (
    MAX_DIMENSIONS,
    MAX_INDEX_NAME,
    EmbeddingMetric,
    index_name,
    render_embedding_model,
)
from mattstack.utils.console import print_error, print_info, print_success

DEFAULT_DIMENSIONS = 1536
DimsOption = Annotated[
    int, typer.Option("--dims", help=f"Vector dimensions (1-{MAX_DIMENSIONS}, default 1536)")
]
MetricOption = Annotated[
    EmbeddingMetric,
    typer.Option("--metric", help="Distance metric the HNSW index is built for"),
]
EMBEDDING_FIELD_RE = re.compile(r"^\s+embedding\s*[:=]")


def _find_model(models_dir: Path, model: str) -> tuple[str, str]:
    """Return the module and source that define *model* under *models_dir*."""
    class_re = re.compile(rf"^class {re.escape(model)}\(", re.MULTILINE)
    for path in sorted(models_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if class_re.search(source):
            module = "models" if path.name == "__init__.py" else path.stem
            return module, source
    raise GenerateError(f"model {model} not found in {models_dir.parent.name}/models")


def _defines_embedding(source: str, model: str) -> bool:
    """Whether the class *model* declares an `embedding` field already."""
    lines = source.splitlines()
    for start, line in enumerate(lines):
        if not re.match(rf"^class {re.escape(model)}\(", line):
            continue
        indent = len(line) - len(line.lstrip())
        for body_line in lines[start + 1 :]:
            if not body_line.strip():
                continue
            if len(body_line) - len(body_line.lstrip()) <= indent:
                return False
            if EMBEDDING_FIELD_RE.match(body_line):
                return True
        return False
    return False


def _ai_extra(manifest: Path) -> list[str]:
    """Return the backend's `ai` extra requirements, empty when it has none."""
    try:
        data: dict[str, Any] = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise GenerateError(f"{manifest} is not valid TOML: {exc}") from exc
    project = data.get("project")
    extras = project.get("optional-dependencies") if isinstance(project, dict) else None
    ai = extras.get("ai") if isinstance(extras, dict) else None
    return [str(dep) for dep in ai] if isinstance(ai, list) else []


def _check_requirements(backend_dir: Path, model: str, dims: int) -> None:
    """Refuse dimensions, index names, or a backend that cannot index vectors."""
    if not 1 <= dims <= MAX_DIMENSIONS:
        raise GenerateError(
            f"--dims must be between 1 and {MAX_DIMENSIONS}: "
            f"pgvector HNSW indexes support vector up to {MAX_DIMENSIONS} dimensions"
        )
    name = index_name(model)
    if len(name) > MAX_INDEX_NAME:
        raise GenerateError(
            f"Index name {name!r} is {len(name)} characters; Django allows "
            f"{MAX_INDEX_NAME}. Choose a shorter model name."
        )
    manifest = backend_dir / "pyproject.toml"
    if not manifest.is_file():
        raise GenerateError(f"{manifest} not found; add the backend manifest first")
    if not any(dep.startswith("pgvector") for dep in _ai_extra(manifest)):
        raise GenerateError(
            "backend pyproject has no pgvector in the 'ai' extra; "
            "add it before generating an embedding model"
        )


def embedding(
    name: Annotated[str, typer.Argument(help="Model to embed, e.g. Product")],
    app: AppOption = None,
    dims: DimsOption = DEFAULT_DIMENSIONS,
    metric: MetricOption = EmbeddingMetric.COSINE,
    path: PathOption = None,
    dry_run: DryRunOption = False,
    force: ForceOption = False,
) -> None:
    """Add a <Model>Embedding model with a VectorField and an HNSW index.

    The generated file links one-to-one to the model and registers itself in the
    app's models package. Query-side code is not generated; order by the metric's
    pgvector-python distance expression through the new index.
    """
    if app is None:
        raise typer.BadParameter("--app is required to locate the Django app", param_hint="--app")
    try:
        model = to_pascal(name)
        validate_model_name(model)
        root, backend_dir = resolve_dirs(path)[:2]
        models_dir = backend_dir / app / "models"
        module, source = _find_model(models_dir, model)
        if _defines_embedding(source, model):
            raise GenerateError(
                f"{model} already defines an 'embedding' field; the generated related_name "
                "would clash"
            )
        _check_requirements(backend_dir, model, dims)
        init_file = models_dir / "__init__.py"
        if not init_file.is_file():
            raise GenerateError(f"{init_file} not found; create the models package first")
        snake = to_snake(model)
        target = models_dir / f"{snake}_embedding.py"
        plan = FilePlan(root)
        plan.create(target, render_embedding_model(app, model, module, dims, metric))
        plan.append_import(
            init_file, f"from {app}.models.{snake}_embedding import {model}Embedding  # noqa: F401"
        )
        finish(plan, dry_run=dry_run, force=force)
    except (GenerateError, FieldSpecError) as exc:
        print_error(str(exc))
        raise typer.Exit(code=1) from None
    relative = target.relative_to(root)
    if dry_run:
        print_info(f"Dry run: {relative} not written.")
    else:
        print_success(f"Generated {relative} and registered it in {app}/models/__init__.py.")
