"""Pure evaluation of read-only PostgreSQL health checks; no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

MIN_VERSION = 130000
WARN_RATIO = 0.8
FAIL_RATIO = 0.95
MAX_LISTED = 5

# Written from memory of the PostgreSQL catalogs; not run against a live server.
CHECKS: tuple[tuple[str, str], ...] = (
    ("version", "SELECT current_setting('server_version_num'), current_setting('max_connections')"),
    ("connections", "SELECT count(*) FROM pg_stat_activity"),
    (
        "long-transactions",
        "SELECT count(*) FROM pg_stat_activity WHERE xact_start IS NOT NULL "
        "AND xact_start < now() - interval '5 minutes' "
        "AND state IN ('active', 'idle in transaction')",
    ),
    (
        "unindexed-fks",
        "SELECT c.conrelid::regclass::text, c.conname FROM pg_constraint c "
        "WHERE c.contype = 'f' AND NOT EXISTS (SELECT 1 FROM pg_index i "
        "WHERE i.indrelid = c.conrelid "
        "AND (i.indkey::int2[])[0:cardinality(c.conkey) - 1] = c.conkey)",
    ),
    (
        "unused-indexes",
        "SELECT s.relname, s.indexrelname FROM pg_stat_user_indexes s "
        "JOIN pg_index i ON i.indexrelid = s.indexrelid "
        "WHERE s.idx_scan = 0 AND NOT i.indisunique AND NOT i.indisprimary",
    ),
    (
        "duplicate-indexes",
        "SELECT i.indrelid::regclass::text, "
        "string_agg(i.indexrelid::regclass::text, ', ') FROM pg_index i "
        "GROUP BY i.indrelid, i.indkey::text, i.indexprs::text, i.indpred::text "
        "HAVING count(*) > 1",
    ),
    (
        "dead-tuples",
        "SELECT relname, n_live_tup, n_dead_tup FROM pg_stat_user_tables "
        "WHERE n_live_tup >= 1000 AND n_dead_tup > 0.2 * n_live_tup",
    ),
    ("top-queries", "SELECT count(*) FROM pg_extension WHERE extname = 'pg_stat_statements'"),
)

TOP_QUERIES_SQL = (
    r"SELECT left(regexp_replace(query, '\s+', ' ', 'g'), 80), calls, "
    "round(total_exec_time::numeric, 2) "
    "FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10"
)

_PASS_DETAIL = {
    "unindexed-fks": "every foreign key has a matching index",
    "unused-indexes": "no unused indexes",
    "duplicate-indexes": "no duplicate indexes",
    "dead-tuples": "no table above 20% dead tuples",
}
_WARN_DETAIL = {
    "unindexed-fks": "foreign key(s) without a matching index",
    "unused-indexes": "index(es) with idx_scan = 0",
    "duplicate-indexes": "table(s) with duplicate indexes",
    "dead-tuples": "table(s) above 20% dead tuples, bloat proxy only (not pgstattuple)",
}
_ROW_FORMAT = {
    "unindexed-fks": "{0}.{1}",
    "unused-indexes": "{0}.{1}",
    "duplicate-indexes": "{0} ({1})",
    "dead-tuples": "{0} ({2}/{1})",
}


class CheckStatus(StrEnum):
    """Outcome of one check."""

    PASS = "pass"  # nosec B105 # Status label, not a credential.
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True)
class CheckResult:
    """One check's status and detail."""

    name: str
    status: CheckStatus
    detail: str


def _cell(rows: list[list[str]], index: int = 0) -> str:
    return rows[0][index] if rows and len(rows[0]) > index else ""


def _count(rows: list[list[str]]) -> int | None:
    try:
        return int(_cell(rows))
    except ValueError:
        return None


def evaluate(
    name: str, rows: list[list[str]], *, max_connections: int | None = None
) -> CheckResult:
    """Return check ``name`` evaluated against tab-separated ``rows``."""
    if name == "version":
        version = _count(rows)
        if version is None:
            return CheckResult(name, CheckStatus.FAIL, "could not read server_version_num")
        status = CheckStatus.WARN if version < MIN_VERSION else CheckStatus.PASS
        return CheckResult(name, status, f"server_version_num {version}")
    if name == "connections":
        used = _count(rows)
        if used is None or not max_connections:
            return CheckResult(name, CheckStatus.WARN, "connection usage unavailable")
        ratio = used / max_connections
        status = CheckStatus.PASS
        if ratio >= FAIL_RATIO:
            status = CheckStatus.FAIL
        elif ratio >= WARN_RATIO:
            status = CheckStatus.WARN
        return CheckResult(name, status, f"{used} of {max_connections} ({ratio:.0%})")
    if name == "long-transactions":
        count = _count(rows) or 0
        status = CheckStatus.WARN if count else CheckStatus.PASS
        return CheckResult(name, status, f"{count} transaction(s) older than 5 minutes")
    if name == "top-queries":
        if not rows:
            return CheckResult(name, CheckStatus.WARN, "pg_stat_statements not installed or empty")
        listed = ", ".join(f"{row[0]} (calls={row[1]})" for row in rows if len(row) >= 2)
        return CheckResult(name, CheckStatus.PASS, f"top queries by total_exec_time: {listed}")
    if not rows:
        return CheckResult(name, CheckStatus.PASS, _PASS_DETAIL[name])
    fmt = _ROW_FORMAT[name]
    listed = ", ".join(fmt.format(*row) for row in rows[:MAX_LISTED])
    more = f" (+{len(rows) - MAX_LISTED} more)" if len(rows) > MAX_LISTED else ""
    detail = f"{len(rows)} {_WARN_DETAIL[name]}: {listed}{more}"
    return CheckResult(name, CheckStatus.WARN, detail)
