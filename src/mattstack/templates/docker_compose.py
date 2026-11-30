"""Docker Compose dev template for generated projects."""

from __future__ import annotations

from mattstack.config import ProjectConfig
from mattstack.runtime_profiles import TaskProcess, task_processes, task_profile, uv_run
from mattstack.templates.compose_env import (
    MIGRATE_SERVICE,
    ai_services,
    backend_build,
    backend_env,
    db_credentials,
    db_service,
    depends_block,
    redis_service,
    render_anchor,
    render_mapping,
    service_environment,
)
from mattstack.templates.frontend_runtime import (
    DEV_API_SERVICE,
    FRONTEND_PORT,
    browser_env,
    proxy_target_env_var,
    service_origin,
)
from mattstack.templates.pgbouncer_service import pgbouncer_service
from mattstack.templates.read_replica_service import replica_service
from mattstack.templates.realtime_compose import centrifugo_service


def generate_docker_compose(config: ProjectConfig) -> str:
    """Generate docker-compose.yml for development."""
    services: list[str] = []
    volumes: list[str] = []
    header = ""

    if config.has_backend:
        header = render_anchor(backend_env(config, production=False)) + "\n\n"
        services.append(db_service(config, production=False))
        if config.use_pgbouncer:
            services.append(pgbouncer_service(config))
        volumes.append("  postgres_data:")
        if config.use_read_replica:
            services.append(replica_service(config))
            volumes.append("  postgres_replica_data:")

        if config.use_redis:
            services.append(redis_service(config, production=False))
            volumes.append("  redis_data:")

        # A fresh stack must be migrated before anything reads the schema:
        # api-dev would serve errors and celery-beat would exit because its
        # django_celery_beat tables do not exist yet.
        services.append(_migrate_service(config))
        services.append(_api_dev_service(config))
        # Task workers and Centrifugo start only with their profile, so a
        # plain `docker compose up` keeps the same services.
        dev_processes = task_processes(config, production=False)
        services.extend(_task_service(config, process) for process in dev_processes)
        if config.use_realtime:
            services.append(centrifugo_service(production=False))
        extra_services = ai_services(config)
        services.extend(extra_services)
        volumes.extend(
            f"  {name}_data:"
            for name in ("qdrant", "neo4j")
            if any(service.startswith(f"  {name}:") for service in extra_services)
        )

    if config.has_frontend:
        services.append(_frontend_dev_service(config))

    result = header + "services:\n" + "\n\n".join(services)
    if volumes:
        result += "\n\nvolumes:\n" + "\n".join(volumes)
    return result + "\n"


def _migrate_service(config: ProjectConfig) -> str:
    """Apply schema migrations once; app services wait for a zero exit."""
    volumes = "      - ./backend:/app"
    if config.is_nestjs_backend:
        # The bind mount hides the image's node_modules, as it does for api-dev.
        volumes += "\n      - /app/node_modules"
    return f"""\
  {MIGRATE_SERVICE}:
{backend_build(config, "development")}
    command: {_migrate_command(config)}
    volumes:
{volumes}
{service_environment(_migrate_env(config))}
{depends_block(config)}"""


def _migrate_env(config: ProjectConfig) -> dict[str, str]:
    """Keep migrations on the direct database; transaction pooling breaks them.

    Migrations run multi-statement DDL, ``SET``, and advisory locks that need
    one session, so they bypass the pool even when app services use it.
    """
    if not config.use_pgbouncer:
        return {}
    name, user, password = db_credentials(config, production=False)
    scheme = "postgresql+asyncpg" if config.is_fastapi_backend else "postgres"
    return {
        "DB_HOST": "db",
        "DATABASE_URL": f"{scheme}://{user}:{password}@db:5432/{name}",
    }


def _migrate_command(config: ProjectConfig) -> str:
    """Return the backend's migration command without a TTY prompt."""
    if config.is_nestjs_backend:
        return "bun run db:migrate"
    if config.is_fastapi_backend:
        return f"{uv_run(config)} alembic upgrade head"
    return f"{uv_run(config)} python manage.py migrate --noinput"


def _api_dev_service(config: ProjectConfig) -> str:
    port = config.backend_api_port
    if config.is_nestjs_backend:
        command = "bun run start:dev"
        extra: dict[str, str] = {}
        volumes = "      - ./backend:/app\n      - /app/node_modules"
    elif config.is_fastapi_backend:
        command = f"uv run uvicorn app.main:app --host 0.0.0.0 --port {port} --reload"
        extra = {}
        volumes = "      - ./backend:/app"
    else:
        command = f"{uv_run(config)} python manage.py runserver 0.0.0.0:{port}"
        extra = {
            # frontend-dev forwards the browser request with Host: api-dev:8000;
            # Django answers 400 unless that host is allowed. The root .env
            # value wins, and the service host is appended to it.
            "ALLOWED_HOSTS": f"${{ALLOWED_HOSTS:-localhost,127.0.0.1}},{DEV_API_SERVICE}",
        }
        volumes = "      - ./backend:/app"
    return f"""\
  {DEV_API_SERVICE}:
{backend_build(config, "development")}
    command: {command}
    ports:
      - "127.0.0.1:${{API_PORT:-{port}}}:{port}"
    volumes:
{volumes}
{service_environment(extra)}
{depends_block(config, migrate=True, pgbouncer=config.use_pgbouncer)}"""


def _task_service(config: ProjectConfig, process: TaskProcess) -> str:
    """Render a task worker on the backend's Compose profile (celery, huey, ...)."""
    return f"""\
  {process.service}:
{backend_build(config, "development")}
    command: {uv_run(config)} {process.command}
    volumes:
      - ./backend:/app
{service_environment({})}
{depends_block(config, migrate=True, pgbouncer=config.use_pgbouncer)}
    profiles:
      - {task_profile(config)}"""


def _frontend_dev_service(config: ProjectConfig) -> str:
    """Render ``frontend-dev``; the dev server listens on 3000 in every framework."""
    volumes = ["./frontend:/app", "/app/node_modules"]
    if config.is_nextjs:
        volumes.append("/app/.next")
        command = "bun run dev -H 0.0.0.0"
    else:
        command = "bun run dev --host 0.0.0.0"

    lines = [
        "  frontend-dev:",
        "    build:",
        "      context: .",
        "      dockerfile: docker/frontend/Dockerfile.dev",
        f"    command: {command}",
        "    ports:",
        f'      - "127.0.0.1:${{FRONTEND_PORT:-{FRONTEND_PORT}}}:{FRONTEND_PORT}"',
        "    volumes:",
        *(f"      - {volume}" for volume in volumes),
    ]
    if config.has_backend:
        # The browser calls the relative API prefix; the dev server forwards it
        # to the api-dev service, never to the container's own localhost.
        env = browser_env(config)
        env[proxy_target_env_var(config)] = service_origin(config, DEV_API_SERVICE)
        lines.extend(["    environment:", render_mapping(env, indent=6)])
        lines.extend(["    depends_on:", f"      - {DEV_API_SERVICE}"])
    return "\n".join(lines)
