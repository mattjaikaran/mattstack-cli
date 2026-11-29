"""Render a Django model that stores one pgvector embedding per row, with an HNSW index."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final

# pgvector indexes `vector` columns with HNSW up to this many dimensions.
MAX_DIMENSIONS: Final = 2000
# Django truncates index names longer than this, so a generated name must fit.
MAX_INDEX_NAME: Final = 30

_OPCLASSES: Final[dict[str, str]] = {
    "cosine": "vector_cosine_ops",
    "l2": "vector_l2_ops",
    "ip": "vector_ip_ops",
}
_DISTANCES: Final[dict[str, str]] = {
    "cosine": "CosineDistance",
    "l2": "L2Distance",
    "ip": "MaxInnerProduct",
}


class EmbeddingMetric(StrEnum):
    """Distance function the generated HNSW index is built for."""

    COSINE = "cosine"
    L2 = "l2"
    IP = "ip"

    @property
    def opclass(self) -> str:
        """pgvector operator class pairing with this distance."""
        return _OPCLASSES[self.value]

    @property
    def distance(self) -> str:
        """pgvector-python expression a query orders rows by."""
        return _DISTANCES[self.value]


def _snake(name: str) -> str:
    """Convert PascalCase or camelCase to snake_case, as the model generator does."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s)
    return s.replace("-", "_").lower()


def index_name(model: str) -> str:
    """Return the HNSW index name generated for *model*; Django allows 30 characters."""
    return f"{_snake(model)}_emb_hnsw"


def render_embedding_model(
    app: str, model: str, module: str, dims: int, metric: EmbeddingMetric
) -> str:
    """Render the model module holding <Model>Embedding and its HNSW index."""
    source = f"{app}.models" if module == "models" else f"{app}.models.{module}"
    return f'''"""Vector embedding for {model}, ordered by {metric.distance} through its index."""

from django.db import models
from pgvector.django import HnswIndex, VectorField

from {source} import {model}


class {model}Embedding(models.Model):
    """One {metric.value} embedding per {model} row."""

    item = models.OneToOneField({model}, on_delete=models.CASCADE, related_name="embedding")
    vector = VectorField(dimensions={dims})

    class Meta:
        indexes = [
            HnswIndex(
                name="{index_name(model)}",
                fields=["vector"],
                m=16,
                ef_construction=64,
                opclasses=["{metric.opclass}"],
            ),
        ]
'''
