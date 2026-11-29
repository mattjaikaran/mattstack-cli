"""PgBouncer Compose service for projects with ``backend.pgbouncer``.

PgBouncer sits between the app services and ``db`` in transaction pool mode,
which reuses a server connection per transaction instead of per client. It
publishes no port: only services on the Compose network reach it, and the
one-shot ``migrate`` service deliberately connects to ``db`` directly because
migrations rely on session state.

``AUTH_TYPE=scram-sha-256`` makes the image write the plaintext password from
``DATABASE_URL`` into ``userlist.txt``, which works with Postgres 14+ SCRAM
password storage. ``LISTEN_PORT`` stays 5432 so the app services keep one URL
shape inside the network.
"""

from __future__ import annotations

from mattstack.config import ProjectConfig
from mattstack.templates.compose_env import db_credentials, render_mapping

PGBOUNCER_IMAGE = "edoburu/pgbouncer:v1.26.1-p0"
PGBOUNCER_SERVICE = "pgbouncer"


def pgbouncer_service(config: ProjectConfig) -> str:
    """Render ``pgbouncer`` in front of the ``db`` service."""
    name, user, password = db_credentials(config, production=False)
    env = {
        "DATABASE_URL": f"postgresql://{user}:{password}@db:5432/{name}",
        "AUTH_TYPE": "scram-sha-256",
        "LISTEN_PORT": "5432",
        "POOL_MODE": "transaction",
        "DEFAULT_POOL_SIZE": "20",
        "MAX_CLIENT_CONN": "200",
    }
    return f"""\
  {PGBOUNCER_SERVICE}:
    image: {PGBOUNCER_IMAGE}
    environment:
{render_mapping(env, indent=6)}
    depends_on:
      db:
        condition: service_healthy
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -h 127.0.0.1 -p 5432"]
      interval: 5s
      timeout: 5s
      retries: 10"""
