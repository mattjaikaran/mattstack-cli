"""Opt-in streaming Postgres replica for ``backend.read_replica``.

The replica streams from the project's ``db`` service and lives in its own
Compose profile, so a plain ``docker compose up`` never starts it. The
primary allows the replication connection through a ``docker-entrypoint-initdb.d``
script, which only runs on a fresh data volume.
"""

from __future__ import annotations

from mattstack.config import ProjectConfig
from mattstack.templates.compose_env import service_image

REPLICA_SERVICE = "db-replica"
REPLICA_PROFILE = "replica"


def replica_service(config: ProjectConfig) -> str:
    """Render the ``db-replica`` service: a standby of the project's Postgres."""
    return f"""\
  {REPLICA_SERVICE}:
    image: {service_image(config, "postgres")}
    profiles: ["{REPLICA_PROFILE}"]
    depends_on:
      db:
        condition: service_healthy
    entrypoint: ["/bin/sh", "/replica/entrypoint.sh"]
    environment:
      REPLICATION_USER: "replicator"
      REPLICATION_PASSWORD: "${{REPLICATION_PASSWORD:-replicator}}"
    volumes:
      - postgres_replica_data:/var/lib/postgresql/data
      - ./docker/postgres/replica:/replica:ro
    ports:
      - "127.0.0.1:${{DB_REPLICA_PORT:-5433}}:5432"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -h 127.0.0.1 -U $${{POSTGRES_USER}} -d $${{POSTGRES_DB}}"]
      interval: 5s
      timeout: 5s
      retries: 10"""


def primary_init_script() -> str:
    """Return the primary's init script: replication role and ``pg_hba`` line."""
    return """\
#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \\
  -c "CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '$REPLICATION_PASSWORD'"
echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
"""


def replica_entrypoint() -> str:
    """Return the replica's entrypoint: base backup on first boot, then start."""
    return """\
#!/bin/sh
set -eu

export PGPASSWORD="$REPLICATION_PASSWORD"
if [ ! -f "$PGDATA/PG_VERSION" ]; then
  until pg_isready -h db >/dev/null 2>&1; do
    sleep 1
  done
  rm -rf "$PGDATA"/*
  gosu postgres pg_basebackup -h db -U replicator -D "$PGDATA" -X stream -R
fi
exec docker-entrypoint.sh postgres
"""
