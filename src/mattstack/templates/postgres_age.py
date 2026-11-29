"""Dockerfile that adds Apache AGE and pgvector to one Postgres image.

Neither published image has both extensions: ``apache/age`` ships AGE and
``pgvector/pgvector`` ships pgvector. An AGE project builds this Dockerfile
instead, so its ``db`` service serves graph queries and vectors in one
database.
"""

from __future__ import annotations

# apache/age publishes one release image per Postgres major.
AGE_RELEASES = {17: "release_PG17_1.7.0", 18: "release_PG18_1.8.0"}
PGVECTOR_TAG = "v0.8.7"


def age_base(major: int) -> str:
    """Return the ``apache/age`` image that ships AGE for Postgres ``major``."""
    release = AGE_RELEASES.get(major)
    if release is None:
        supported = ", ".join(str(item) for item in sorted(AGE_RELEASES))
        raise ValueError(f"no apache/age image for Postgres {major}; supported majors: {supported}")
    return f"apache/age:{release}"


def render_dockerfile(major: int) -> str:
    """Return a Dockerfile that compiles pgvector into the AGE image."""
    return (
        f"FROM {age_base(major)}\n"
        "USER root\n"
        "RUN apt-get update \\\n"
        " && apt-get install -y --no-install-recommends build-essential "
        "ca-certificates git "
        f"postgresql-server-dev-{major} \\\n"
        " && git clone --depth 1 --branch "
        f"{PGVECTOR_TAG} https://github.com/pgvector/pgvector.git /tmp/pgvector \\\n"
        " && make -C /tmp/pgvector \\\n"
        " && make -C /tmp/pgvector install \\\n"
        " && rm -rf /tmp/pgvector /var/lib/apt/lists/*\n"
    )


def render_db_build_block() -> str:
    """Return the Compose ``build:`` lines of the AGE ``db`` service."""
    return """\
    build:
      context: ./docker/postgres-age
      dockerfile: Dockerfile"""
