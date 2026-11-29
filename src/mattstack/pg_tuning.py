"""PostgreSQL settings for a web workload, ported from pgtune's Linux rules.

Pure module: every value is computed from the inputs in kB and rendered as a
``postgresql.conf`` value. Only pgtune's ``web`` workload is supported.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Disk = Literal["ssd", "hdd", "san", "nvme"]
DbSize = Literal["less_ram", "mid_ram", "greater_ram"]

KB = 1
MB = 1024 * KB
GB = 1024 * MB

MIN_WORK_MEM_KB = 4 * MB
MAINTENANCE_WORK_MEM_CAP_KB = 8 * GB
MAX_PARALLEL_WORKERS = 1024
DEFAULT_PARALLEL_WORKERS = 8
DEFAULT_MAX_CONNECTIONS = 100
DEFAULT_MAX_WORKER_PROCESSES = 8

_IO_CONCURRENCY: dict[str, int] = {"hdd": 2, "ssd": 200, "san": 300, "nvme": 1000}


@dataclass(frozen=True)
class TuningInput:
    """Inputs for the web-workload settings."""

    memory_kb: int
    cpus: int | None
    disk: Disk
    pg_version: int
    db_size: DbSize
    connections: int | None


def render_memory(value_kb: int) -> str:
    """Render a memory value using the largest unit that divides it exactly."""
    if value_kb % GB == 0:
        return f"{value_kb // GB}GB"
    if value_kb % MB == 0:
        return f"{value_kb // MB}MB"
    return f"{value_kb}kB"


def _round_down_to_mb(value_kb: int) -> int:
    return (value_kb // MB) * MB


def _parallel_settings(cpus: int | None, pg_version: int) -> dict[str, str]:
    """pgtune emits parallel settings only when at least 4 CPUs are known."""
    if cpus is None or cpus < 4:
        return {}
    workers = min(cpus, MAX_PARALLEL_WORKERS)
    workers_per_gather = min(math.ceil(workers / 2), 4)
    settings = {
        "max_worker_processes": str(max(workers, DEFAULT_MAX_WORKER_PROCESSES)),
        "max_parallel_workers_per_gather": str(workers_per_gather),
        "max_parallel_workers": str(workers),
    }
    if pg_version >= 11:
        settings["max_parallel_maintenance_workers"] = str(workers_per_gather)
    return settings


def _workers_for_work_mem(cpus: int | None) -> int:
    if cpus is None or cpus < 4:
        return DEFAULT_PARALLEL_WORKERS
    return min(cpus, MAX_PARALLEL_WORKERS)


def _max_connections(inp: TuningInput, shared_buffers: int, workers: int) -> int:
    if inp.connections is not None:
        return inp.connections
    connections_fit = (inp.memory_kb - shared_buffers) // (MIN_WORK_MEM_KB * 3) - workers
    return max(DEFAULT_MAX_CONNECTIONS, min(200, connections_fit))


def _work_mem(
    memory_kb: int, shared_buffers: int, max_connections: int, workers: int, db_size: DbSize
) -> int:
    budget = (memory_kb - shared_buffers) / ((max_connections + workers) * 3)
    if budget < MIN_WORK_MEM_KB:
        return MIN_WORK_MEM_KB
    result = int(budget)
    if db_size == "less_ram":
        result = int(result * 1.3)
    elif db_size == "greater_ram":
        result = int(result * 0.9)
    return max(_round_down_to_mb(result), MIN_WORK_MEM_KB)


def compute_web_settings(inp: TuningInput) -> dict[str, str]:
    """Compute pgtune's web-workload settings, keyed by PostgreSQL setting name."""
    shared_buffers = _round_down_to_mb(inp.memory_kb // 4)
    effective_cache_size = _round_down_to_mb((inp.memory_kb * 3) // 4)
    maintenance_work_mem = min(_round_down_to_mb(inp.memory_kb // 16), MAINTENANCE_WORK_MEM_CAP_KB)
    wal_buffers = min(max((shared_buffers // 8 // 32) * 8, 64), 16 * MB)

    workers = _workers_for_work_mem(inp.cpus)
    max_connections = _max_connections(inp, shared_buffers, workers)
    work_mem = _work_mem(inp.memory_kb, shared_buffers, max_connections, workers, inp.db_size)

    settings: dict[str, str] = {
        "max_connections": str(max_connections),
        "shared_buffers": render_memory(shared_buffers),
        "effective_cache_size": render_memory(effective_cache_size),
        "maintenance_work_mem": render_memory(maintenance_work_mem),
        "checkpoint_completion_target": "0.9",
        "wal_buffers": render_memory(wal_buffers),
        "random_page_cost": "1.1" if inp.db_size == "less_ram" or inp.disk != "hdd" else "4",
        "effective_io_concurrency": str(_IO_CONCURRENCY[inp.disk]),
        "work_mem": render_memory(work_mem),
        "min_wal_size": "1GB",
        "max_wal_size": "4GB",
    }
    if inp.pg_version >= 14:
        del settings["checkpoint_completion_target"]
    if inp.pg_version >= 13:
        settings["maintenance_io_concurrency"] = settings["effective_io_concurrency"]
    settings.update(_parallel_settings(inp.cpus, inp.pg_version))
    return settings
