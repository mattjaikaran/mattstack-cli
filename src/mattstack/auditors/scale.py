"""Scale auditor — settings and layout patterns that block more than one web process.

Every finding is WARNING or INFO: the auditor runs on a plain ``mattstack audit``
and must never turn an otherwise passing project into an error exit.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from mattstack.auditors.base import AuditFinding, AuditType, BaseAuditor, Severity
from mattstack.parsers.utils import SKIP_DIRS

LOCMEM_CACHE = "django.core.cache.backends.locmem.LocMemCache"
FILE_SESSIONS = "django.contrib.sessions.backends.file"
S3_STORAGE = "storages.backends.s3boto3"
BACKGROUND_SCHEDULER = "BackgroundScheduler"
SCHEDULER_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+(?:apscheduler|schedule)\b|import\s+(?:apscheduler|schedule)\b)"
)
PROD_SETTINGS_PATTERNS = ("**/settings/prod*.py", "**/settings/production*.py")
# A scheduler under tests/ or migrations/ never runs in the deployed process.
SKIP_PARTS = SKIP_DIRS | {"tests", "migrations"}


def _code_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line number, text)`` for every line that is not a comment."""
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield number, line


class ScaleAuditor(BaseAuditor):
    """Flag single-process production blockers."""

    audit_type = AuditType.SCALE

    def run(self) -> list[AuditFinding]:
        backend = self.config.project_path / "backend"
        prod_settings = self._production_settings(backend)

        if not prod_settings:
            self.add_finding(
                Severity.INFO,
                self._rel(backend),
                0,
                "scale.no_prod_settings: no production settings file under "
                "backend/**/settings/ (prod*.py); single-process checks were skipped",
                "Add production settings (for example backend/api/settings/prod.py) "
                "so deployment settings can be audited",
            )
        for settings in prod_settings:
            self._check_settings(settings)

        if backend.is_dir():
            self._check_schedulers(backend)
            self._check_health_route(backend)

        return self.findings

    def _production_settings(self, backend: Path) -> list[Path]:
        files: set[Path] = set()
        for pattern in PROD_SETTINGS_PATTERNS:
            files.update(backend.glob(pattern))
        return sorted(path for path in files if path.is_file())

    def _check_settings(self, settings: Path) -> None:
        text = settings.read_text(encoding="utf-8", errors="replace")
        lines = list(_code_lines(text))
        rel = self._rel(settings)

        for number, line in lines:
            if LOCMEM_CACHE in line:
                self.add_finding(
                    Severity.WARNING,
                    rel,
                    number,
                    "scale.local_mem_cache: production settings use LocMemCache; every web "
                    "process would get its own cache",
                    "Use a shared cache backend (Redis) in production, for example "
                    "django.core.cache.backends.redis.RedisCache",
                )
                break

        for number, line in lines:
            if FILE_SESSIONS in line:
                self.add_finding(
                    Severity.WARNING,
                    rel,
                    number,
                    "scale.file_sessions: production sessions live in files on one machine; "
                    "other web processes cannot read them",
                    "Use a shared session backend such as django.contrib.sessions.backends.cache",
                )
                break

        if any(S3_STORAGE in line for _, line in lines):
            return
        for number, line in lines:
            if "MEDIA_ROOT" in line:
                self.add_finding(
                    Severity.WARNING,
                    rel,
                    number,
                    "scale.local_media: production settings write media to local disk; "
                    "each web process sees only its own files",
                    "Serve media from shared object storage such as "
                    "storages.backends.s3boto3.S3Boto3Storage",
                )
                break

    def _scanned(self, root: Path, pattern: str) -> Iterator[Path]:
        """Yield project files matching ``pattern``, skipping vendored and test dirs."""
        for path in root.rglob(pattern):
            if not SKIP_PARTS.intersection(path.relative_to(root).parts):
                yield path

    def _check_schedulers(self, backend: Path) -> None:
        for path in sorted(self._scanned(backend, "*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for number, line in _code_lines(text):
                if SCHEDULER_IMPORT_RE.match(line) or BACKGROUND_SCHEDULER in line:
                    self.add_finding(
                        Severity.WARNING,
                        self._rel(path),
                        number,
                        "scale.in_process_scheduler: an in-process scheduler runs one copy per "
                        "web process, so jobs duplicate",
                        "Run the scheduler as a single worker process or use a shared "
                        "queue such as Celery beat",
                    )
                    break

    def _check_health_route(self, backend: Path) -> None:
        candidates: set[Path] = set(self._scanned(backend, "urls*.py"))
        for api_dir in self._scanned(backend, "api"):
            if api_dir.is_dir():
                candidates.update(self._scanned(api_dir, "*.py"))
        for path in candidates:
            text = path.read_text(encoding="utf-8", errors="replace")
            if "health" in text.lower():
                return
        self.add_finding(
            Severity.WARNING,
            self._rel(backend),
            0,
            "scale.no_health_route: no backend urls*.py or api module defines a health route",
            "Add a health endpoint (for example /api/health/) so load balancers can "
            "probe each web process",
        )
