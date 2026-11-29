#!/usr/bin/env python3
"""Check the AGE image wiring that `mattstack init --graph age` writes.

This is a standalone regression guard, not a gauntlet gate: it renders the
Dockerfile, the ``db`` service, and the env lines, and never builds an image.

Usage:
    python scripts/smoke_graph_age.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from mattstack.config import AiStore, GraphStore, ProjectConfig
from mattstack.templates.compose_env import db_service
from mattstack.templates.postgres_age import age_base, render_dockerfile
from mattstack.templates.root_env import _ai_lines


def _secret(name: str) -> str:
    """Stand in for the generated-secret lookup."""
    return ""


def _checks() -> list[tuple[str, bool]]:
    """Return each check with its result."""
    dockerfile_17 = render_dockerfile(17)
    dockerfile_18 = render_dockerfile(18)
    try:
        age_base(16)
    except ValueError:
        unsupported_major = True
    else:
        unsupported_major = False
    config = ProjectConfig(
        "demo",
        Path("demo"),
        ai_store=AiStore.PGVECTOR,
        graph_store=GraphStore.AGE,
    )
    db = db_service(config, production=False)
    ai_lines = _ai_lines(config, _secret)
    return [
        ("age_base(17)", age_base(17) == "apache/age:release_PG17_1.7.0"),
        ("age_base(18)", age_base(18) == "apache/age:release_PG18_1.8.0"),
        ("age_base(16) raises", unsupported_major),
        ("Dockerfile 17 FROM", "FROM apache/age:release_PG17_1.7.0" in dockerfile_17),
        ("Dockerfile 17 headers", "postgresql-server-dev-17" in dockerfile_17),
        ("Dockerfile 18 FROM", "FROM apache/age:release_PG18_1.8.0" in dockerfile_18),
        ("Dockerfile 18 headers", "postgresql-server-dev-18" in dockerfile_18),
        ("db builds the image", "build:" in db and "dockerfile: Dockerfile" in db),
        ("db has no image", "POSTGRES_IMAGE" not in db),
        (
            "env has no POSTGRES_IMAGE",
            not any(line.startswith("POSTGRES_IMAGE=") for line in ai_lines),
        ),
    ]


def main() -> int:
    failed = [name for name, passed in _checks() if not passed]
    if failed:
        print(f"failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
