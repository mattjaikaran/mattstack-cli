"""Backend environment shared by the dev and production Compose files.

Every backend service reads its database credentials from one place: the
``POSTGRES_*`` variables that also configure the ``db`` service. The rendered
file defines them once in an ``x-backend-env`` anchor, and each service merges
it, so the API and the Celery workers cannot disagree with the database.
"""

from __future__ import annotations

import json

from mattstack.config import AiStore, GraphStore, MediaStorage, ProjectConfig
from mattstack.runtime_profiles import (
    CENTRIFUGO_CONTAINER_PORT,
    CENTRIFUGO_SERVICE,
    REALTIME_SECRETS,
    celery_env,
    task_backend_env,
)
from mattstack.templates.frontend_runtime import FRONTEND_PORT
from mattstack.templates.postgres_age import render_db_build_block
from mattstack.utils.versions import image_tag, major

ANCHOR = "backend-env"
# The dev compose one-shot that applies schema migrations before app services.
MIGRATE_SERVICE = "migrate"
# Fallbacks when the backend's own Compose file records no tag; they match
# django-ninja-boilerplate's docker-compose.yml.
_IMAGE_DEFAULTS = {
    "postgres": "17-alpine",
    "valkey/valkey": "8-alpine",
    "qdrant/qdrant": "v1.19.2",
    "neo4j": "5.26.31-community",
}
# An empty development password leaves authentication off.
_REDIS_PING = (
    '[ -z "$$REDIS_PASSWORD" ] || export REDISCLI_AUTH="$$REDIS_PASSWORD"; '
    "valkey-cli ping | grep -q PONG"
)


def service_image(config: ProjectConfig, repository: str) -> str:
    """Return ``repository:tag``; the tag comes from the cloned backend first."""
    tag = (
        config.source_pins.get(f"image:{repository}")
        or image_tag(config.path, repository)
        or _IMAGE_DEFAULTS[repository]
    )
    return f"{repository}:{tag}"


def service_major(config: ProjectConfig, repository: str) -> str:
    """Return the major version of the ``repository`` image that Compose renders."""
    tag = service_image(config, repository).split(":", 1)[1]
    return major(tag) or major(_IMAGE_DEFAULTS[repository]) or tag


def pgvector_image(config: ProjectConfig) -> str:
    """Return the pgvector image for the backend's Postgres major version."""
    return f"pgvector/pgvector:pg{service_major(config, 'postgres')}"


def pgvector_env_lines(config: ProjectConfig) -> list[str]:
    """Return the ``POSTGRES_IMAGE`` env line, unless AGE builds the database image."""
    if config.graph_store == GraphStore.AGE:
        return []
    return [f"POSTGRES_IMAGE={pgvector_image(config)}"]


def redis_password(*, production: bool) -> str:
    """Return the Compose reference for ``REDIS_PASSWORD``; production requires it."""
    return required("REDIS_PASSWORD", ".env.production") if production else "${REDIS_PASSWORD:-}"


def redis_url(host: str, *, production: bool) -> str:
    """Return the authenticated Redis base URL that Compose services use."""
    return f"redis://:{redis_password(production=production)}@{host}:6379"


def backend_build(config: ProjectConfig, target: str) -> str:
    """Render a backend ``build:`` block; Python images take ``UV_EXTRAS``.

    The development target also installs the backend's ``dev`` extra, so
    ``docker compose exec api-dev uv run ruff`` and pytest work in the
    container. Production keeps the runtime-only install.
    """
    block = f"""\
    build:
      context: .
      dockerfile: docker/backend/Dockerfile
      target: {target}"""
    if config.is_nestjs_backend:
        return block
    extras = "dev${UV_EXTRAS:+ $UV_EXTRAS}" if target == "development" else "${UV_EXTRAS:-}"
    return block + f'\n      args:\n        UV_EXTRAS: "{extras}"'


def ai_services(config: ProjectConfig) -> list[str]:
    """Render Qdrant (``ai`` profile) and Neo4j (``graph`` profile) for development."""
    services = []
    if config.ai_store == AiStore.QDRANT:
        services.append(f"""\
  qdrant:
    image: {service_image(config, "qdrant/qdrant")}
    ports:
      - "127.0.0.1:${{QDRANT_PORT:-6333}}:6333"
    volumes:
      - qdrant_data:/qdrant/storage
    profiles:
      - ai""")
    if config.graph_store == GraphStore.NEO4J:
        services.append(f"""\
  neo4j:
    image: {service_image(config, "neo4j")}
    environment:
      NEO4J_AUTH: "neo4j/{required("NEO4J_PASSWORD", ".env")}"
    ports:
      - "127.0.0.1:${{NEO4J_HTTP_PORT:-7474}}:7474"
      - "127.0.0.1:${{NEO4J_BOLT_PORT:-7687}}:7687"
    volumes:
      - neo4j_data:/data
    profiles:
      - graph""")
    return services


def required(name: str, env_file: str) -> str:
    """Return a Compose reference that fails when ``name`` is unset or empty."""
    return f"${{{name}:?Set {name} in {env_file}}}"


def db_credentials(config: ProjectConfig, *, production: bool) -> tuple[str, str, str]:
    """Return the Compose references for (database, user, password)."""
    password = (
        required("POSTGRES_PASSWORD", ".env.production")
        if production
        else "${POSTGRES_PASSWORD:-postgres}"
    )
    return (
        f"${{POSTGRES_DB:-{config.python_package_name}}}",
        "${POSTGRES_USER:-postgres}",
        password,
    )


def db_service(config: ProjectConfig, *, production: bool) -> str:
    """Render the ``db`` service; dev publishes ${DB_PORT}, production does not."""
    name, user, password = db_credentials(config, production=production)
    ports = "" if production else '\n    ports:\n      - "127.0.0.1:${DB_PORT:-5432}:5432"'
    restart = "\n    restart: unless-stopped" if production else ""
    # AGE projects build one image with both AGE and pgvector; each published
    # image has only one of the two extensions. Never add a command: override
    # here, because it replaces the upstream CMD that preloads AGE.
    source = (
        render_db_build_block()
        if config.graph_store == GraphStore.AGE
        else f"    image: ${{POSTGRES_IMAGE:-{service_image(config, 'postgres')}}}"
    )
    replication_env = ""
    replication_volume = ""
    if config.use_read_replica and not production:
        replication_env = '\n      REPLICATION_PASSWORD: "${REPLICATION_PASSWORD:-replicator}"'
        replication_volume = (
            "\n      - ./docker/postgres/replica/primary-init.sh"
            ":/docker-entrypoint-initdb.d/10-replication.sh:ro"
        )
    # Check over TCP with the configured user and database. During first
    # boot the init scripts run against a socket-only server, so a socket
    # check reports ready before the database accepts connections.
    return f"""\
  db:
{source}
    environment:
      POSTGRES_DB: "{name}"
      POSTGRES_USER: "{user}"
      POSTGRES_PASSWORD: "{password}"{replication_env}{ports}
    volumes:
      - postgres_data:/var/lib/postgresql/data{replication_volume}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -h 127.0.0.1 -U $${{POSTGRES_USER}} -d $${{POSTGRES_DB}}"]
      interval: 5s
      timeout: 5s
      retries: 10{restart}"""


def replica_env_lines(config: ProjectConfig) -> list[str]:
    """Return the ``.env.example`` lines that point the backend at the replica."""
    if not config.use_read_replica:
        return []
    url = (
        "postgres://${POSTGRES_USER}:${POSTGRES_PASSWORD}"
        "@localhost:${DB_REPLICA_PORT}/${POSTGRES_DB}"
    )
    return [
        "# Read replica: opt-in, start it with `docker compose --profile replica up -d db-replica`",
        "DB_REPLICA_PORT=5433",
        f"# DATABASE_REPLICA_URL={url}",
    ]


def redis_service(config: ProjectConfig, *, production: bool) -> str:
    """Render Valkey as ``redis``; ``REDIS_PASSWORD`` turns on authentication.

    An empty development password leaves authentication off.
    """
    ports = "" if production else '\n    ports:\n      - "127.0.0.1:${REDIS_PORT:-6379}:6379"'
    restart = "\n    restart: unless-stopped" if production else ""
    password = redis_password(production=production)
    return f"""\
  redis:
    image: {service_image(config, "valkey/valkey")}
    command: ["sh", "-c", "exec valkey-server --requirepass \\"$$REDIS_PASSWORD\\""]
    environment:
      REDIS_PASSWORD: "{password}"{ports}
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD-SHELL", {json.dumps(_REDIS_PING)}]
      interval: 5s
      timeout: 5s
      retries: 5{restart}"""


def backend_env(config: ProjectConfig, *, production: bool) -> dict[str, str]:
    """Return the environment every backend service shares."""
    name, user, password = db_credentials(config, production=production)
    env_file = ".env.production"

    def secret(key: str, dev_default: str) -> str:
        return required(key, env_file) if production else f"${{{key}:-{dev_default}}}"

    frontend_origin = f"http://localhost:${{FRONTEND_PORT:-{FRONTEND_PORT}}}"
    if config.is_nestjs_backend:
        env = {
            "NODE_ENV": "production" if production else "development",
            "PORT": str(config.backend_api_port),
            "HOST": "0.0.0.0",  # nosec B104 # Container listener; host publishing is separate.
            "DATABASE_URL": f"postgresql://{user}:{password}@db:5432/{name}",
            "JWT_SECRET": secret("JWT_SECRET", "change-me-jwt-secret-at-least-32-chars"),
            "JWT_REFRESH_SECRET": secret(
                "JWT_REFRESH_SECRET", "change-me-refresh-secret-at-least-32-chars"
            ),
            "CORS_ORIGINS": f"${{CORS_ORIGINS:-{frontend_origin}}}",
        }
        if config.use_redis:
            env["REDIS_URL"] = redis_url("redis", production=production)
        return env

    scheme = "postgresql+asyncpg" if config.is_fastapi_backend else "postgres"
    # The pooled host is a development service: docker-compose.prod.yml does
    # not render pgbouncer, so production keeps the direct database host.
    db_host = "pgbouncer" if config.use_pgbouncer and not production else "db"
    env = {
        "DEBUG": "false" if production else "true",
        "DATABASE_URL": f"{scheme}://{user}:{password}@{db_host}:5432/{name}",
        "SECRET_KEY": secret(
            "SECRET_KEY",
            "change-me-dev-secret-key-at-least-32-characters"
            if config.is_fastapi_backend
            else "change-me-in-production",
        ),
    }
    if config.is_fastapi_backend:
        env.update(
            {
                "APP_ENV": "production" if production else "development",
                "APP_DEBUG": "false" if production else "true",
                "JWT_SECRET_KEY": secret(
                    "JWT_SECRET_KEY", "change-me-dev-jwt-key-at-least-32-characters"
                ),
                "CORS_ORIGINS": (
                    required("CORS_ORIGINS", env_file)
                    if production
                    else "${CORS_ORIGINS:-" + json.dumps([frontend_origin]) + "}"
                ),
                "ALLOWED_HOSTS": "${ALLOWED_HOSTS:-" + json.dumps(["localhost", "127.0.0.1"]) + "}",
            }
        )
        if production:
            env.update(
                {key: required(key, env_file) for key in ("WEBAUTHN_RP_ID", "WEBAUTHN_ORIGIN")}
            )
    if config.is_django_backend:
        # The Django settings read discrete DB_* variables, not DATABASE_URL.
        env.update(
            {
                "DJANGO_ENVIRONMENT": "production" if production else "development",
                "DB_NAME": name,
                "DB_USER": user,
                "DB_PASSWORD": password,
                "DB_HOST": db_host,
                "DB_PORT": "5432",
            }
        )
        if config.use_pgbouncer and not production:
            # PgBouncer already pools, so the app must not hold its own pool.
            env["DB_POOL_ENABLED"] = "false"
        if not production:
            # Root .env values win over the defaults, so editing them changes
            # the containers. api-dev appends its service host separately.
            env["ALLOWED_HOSTS"] = "${ALLOWED_HOSTS:-localhost,127.0.0.1}"
            env["CORS_ALLOWED_ORIGINS"] = "${CORS_ALLOWED_ORIGINS:-" + frontend_origin + "}"
        if not config.is_django_matt:
            # Ninja settings read ENVIRONMENT for logging and the S3 media branch.
            env["ENVIRONMENT"] = "production" if production else "development"
            if not production:
                env.update(
                    {
                        "SUPERUSER_EMAIL": f"${{SUPERUSER_EMAIL:-admin@{config.name}.localhost}}",
                        "SUPERUSER_USERNAME": "${SUPERUSER_USERNAME:-admin}",
                        "SUPERUSER_PASSWORD": "${SUPERUSER_PASSWORD:-}",  # nosec B105 # Env reference, not a credential.
                        "SUPERUSER_FIRST_NAME": "${SUPERUSER_FIRST_NAME:-Admin}",
                        "SUPERUSER_LAST_NAME": "${SUPERUSER_LAST_NAME:-User}",
                    }
                )
            if production:
                # prod.py refuses to import without TLS and rejects an empty
                # Centrifugo API key, even when realtime is not selected.
                env["USE_TLS"] = "true"
                env["NINJA_JWT_SIGNING_KEY"] = secret("NINJA_JWT_SIGNING_KEY", "")
                env["CENTRIFUGO_TOKEN_SECRET"] = secret("CENTRIFUGO_TOKEN_SECRET", "")
                env["CENTRIFUGO_API_KEY"] = secret("CENTRIFUGO_API_KEY", "")
    if config.use_redis:
        redis = redis_url("redis", production=production)
        env["REDIS_URL"] = f"{redis}/0"
        env.update(celery_env(config, redis))
    env.update(task_backend_env(config))
    env.update(_optional_service_env(config, production=production))
    return env


def _optional_service_env(config: ProjectConfig, *, production: bool) -> dict[str, str]:
    """Return Centrifugo and S3 keys for the opt-in realtime and media choices.

    Realtime secrets have no default anywhere: Compose refuses to start until
    the env file sets them, so Django and Centrifugo cannot disagree.
    """
    env_file = ".env.production" if production else ".env"
    env: dict[str, str] = {}
    if config.use_ai:
        env["AI_ENABLED"] = "${AI_ENABLED:-true}"
    if config.use_realtime:
        env["CENTRIFUGO_URL"] = f"http://{CENTRIFUGO_SERVICE}:{CENTRIFUGO_CONTAINER_PORT}"
        env.update({key: required(key, env_file) for key in REALTIME_SECRETS})
    if production and config.media_storage == MediaStorage.S3:
        # Ninja enables S3 media only in production; static files stay local.
        for key in ("AWS_STORAGE_BUCKET_NAME", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            env[key] = required(key, env_file)
        env["AWS_S3_REGION_NAME"] = "${AWS_S3_REGION_NAME:-us-east-1}"
    return env


def render_anchor(env: dict[str, str]) -> str:
    """Render the ``x-backend-env`` extension field."""
    return f"x-{ANCHOR}: &{ANCHOR}\n" + render_mapping(env, indent=2)


def render_mapping(env: dict[str, str], *, indent: int) -> str:
    pad = " " * indent
    return "\n".join(f"{pad}{key}: {json.dumps(value)}" for key, value in env.items())


def service_environment(extra: dict[str, str]) -> str:
    """Render an ``environment:`` block that merges the shared anchor."""
    lines = ["    environment:", f"      <<: *{ANCHOR}"]
    if extra:
        lines.append(render_mapping(extra, indent=6))
    return "\n".join(lines)


def depends_block(config: ProjectConfig, *, migrate: bool = False, pgbouncer: bool = False) -> str:
    """Render ``depends_on``; dev app services wait for the one-shot migration.

    ``migrate`` is off by default because production services use the image
    entrypoint's ``migrate`` mode instead of a separate Compose service.
    ``pgbouncer`` adds the pool for app services that route through it.
    """
    deps = ["db", "redis"] if config.use_redis else ["db"]
    if pgbouncer:
        deps.append("pgbouncer")
    lines = ["    depends_on:"]
    for dep in deps:
        lines.extend([f"      {dep}:", "        condition: service_healthy"])
    if migrate:
        lines.extend(
            [f"      {MIGRATE_SERVICE}:", "        condition: service_completed_successfully"]
        )
    return "\n".join(lines)
