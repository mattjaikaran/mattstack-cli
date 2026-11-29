"""Implementation of ``mattstack db doctor``: read-only PostgreSQL health checks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 # Required CLI subprocess support.
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from mattstack.auditors.db_health import (
    CHECKS,
    TOP_QUERIES_SQL,
    CheckResult,
    CheckStatus,
    evaluate,
)
from mattstack.utils.console import console, create_table, print_error, write_raw

QUERY_TIMEOUT = 30
_READ_ONLY = "-c default_transaction_read_only=on"
_SCHEMES = ("postgresql", "postgres")
_CREDENTIAL_ENV = ("PGHOST", "PGPORT", "PGUSER", "PGDATABASE", "PGPASSWORD")


@dataclass(frozen=True)
class _Connection:
    host: str
    port: str | None
    user: str | None
    password: str | None
    database: str | None
    target: str


def _parse_dsn(dsn: str) -> _Connection | None:
    """Parse a PostgreSQL DSN and build its redacted display form."""
    try:
        parts = urlsplit(dsn)
        host = parts.hostname
        port = str(parts.port) if parts.port else None
    except ValueError:
        return None
    if parts.scheme not in _SCHEMES or not host:
        return None
    user = unquote(parts.username) if parts.username else None
    password = unquote(parts.password) if parts.password else None
    database = unquote(parts.path.lstrip("/").split("/")[0]) or None
    auth = f"{user}:***@" if user else ""
    return _Connection(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        target=f"{parts.scheme}://{auth}{host}",
    )


def _environment(conn: _Connection) -> dict[str, str]:
    """Return a fresh psql environment; credentials stay out of argv."""
    env = {key: value for key, value in os.environ.items() if key not in _CREDENTIAL_ENV}
    env["PGOPTIONS"] = _READ_ONLY
    env["PGHOST"] = conn.host
    for key, value in (
        ("PGPORT", conn.port),
        ("PGUSER", conn.user),
        ("PGDATABASE", conn.database),
        ("PGPASSWORD", conn.password),
    ):
        if value:
            env[key] = value
    return env


def _query(psql: str, sql: str, env: dict[str, str]) -> tuple[bool, list[list[str]], str]:
    """Run one SQL statement and return (ok, rows, error)."""
    argv = [psql, "-X", "-A", "-t", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql]
    try:
        result = subprocess.run(  # nosec B603 # Argv list, no shell; env holds credentials.
            argv, capture_output=True, text=True, timeout=QUERY_TIMEOUT, env=env, check=False
        )
    except subprocess.TimeoutExpired:
        return False, [], f"psql timed out after {QUERY_TIMEOUT}s"
    except OSError as exc:
        return False, [], str(exc)
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        return False, [], lines[0] if lines else f"psql exited {result.returncode}"
    return True, [line.split("\t") for line in result.stdout.splitlines() if line.strip()], ""


def _run_checks(psql: str, conn: _Connection) -> list[CheckResult]:
    """Run every check in order, stopping after a version failure."""
    results: list[CheckResult] = []
    max_connections: int | None = None
    for name, sql in CHECKS:
        ok, rows, error = _query(psql, sql, _environment(conn))
        if name == "version":
            result = evaluate(name, rows) if ok else CheckResult(name, CheckStatus.FAIL, error)
            results.append(result)
            if result.status is CheckStatus.FAIL:
                break
            if len(rows[0]) > 1:
                try:
                    max_connections = int(rows[0][1])
                except ValueError:
                    max_connections = None
            continue
        if name == "top-queries":
            if not ok or not rows:
                results.append(evaluate(name, []))
            else:
                ok_top, top_rows, top_error = _query(psql, TOP_QUERIES_SQL, _environment(conn))
                results.append(
                    evaluate(name, top_rows)
                    if ok_top
                    else CheckResult(name, CheckStatus.WARN, f"pg_stat_statements: {top_error}")
                )
            continue
        if not ok:
            results.append(CheckResult(name, CheckStatus.FAIL, error))
        elif name == "connections":
            results.append(evaluate(name, rows, max_connections=max_connections))
        else:
            results.append(evaluate(name, rows))
    return results


def _render(target: str, results: list[CheckResult], *, json_output: bool) -> None:
    """Print the report as a table or as JSON."""
    if json_output:
        payload = {
            "target": target,
            "checks": [
                {"name": r.name, "status": r.status.value, "detail": r.detail} for r in results
            ],
            "summary": {
                status.value: sum(1 for r in results if r.status is status)
                for status in CheckStatus
            },
        }
        write_raw(json.dumps(payload, indent=2))
        return
    table = create_table("Database health", ["Check", "Status", "Detail"])
    for result in results:
        table.add_row(result.name, result.status.value, result.detail)
    console.print(table)


def run_doctor(dsn: str, *, json_output: bool) -> int:
    """Run the health checks and return the process exit code."""
    conn = _parse_dsn(dsn)
    if conn is None:
        print_error("invalid --dsn; expected postgresql://user:password@host:port/database")
        return 2
    psql = shutil.which("psql")
    if psql is None:
        results = [
            CheckResult("psql", CheckStatus.FAIL, "psql not found on PATH; install the client")
        ]
    else:
        results = _run_checks(psql, conn)
    _render(conn.target, results, json_output=json_output)
    return 1 if any(result.status is CheckStatus.FAIL for result in results) else 0
