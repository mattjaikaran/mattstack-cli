"""Audit baseline: record findings and fail only on new ones.

Identity comes from the existing finding fields. The line is excluded, so moved
code keeps its baseline, and volatile message text is normalized.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from mattstack.auditors.base import AuditFinding

BASELINE_VERSION = 1
_SEPARATOR = "\x1f"
_QUOTED_RE = re.compile(r"""'[^']*'|"[^"]*"|`[^`]*`""")
_DIGITS_RE = re.compile(r"\d+")


def normalize_message(message: str) -> str:
    """Replace quoted text and digit runs, then collapse whitespace."""
    text = _QUOTED_RE.sub("Q", message)
    return " ".join(_DIGITS_RE.sub("N", text).split())


def _relative_file(file: Path, root: Path) -> str:
    """Return ``file`` as a POSIX path relative to ``root`` when it is under it."""
    if file.is_absolute():
        try:
            return file.relative_to(root).as_posix()
        except ValueError:
            return file.as_posix()
    return file.as_posix()


def fingerprint(finding: AuditFinding, root: Path) -> str:
    """Hash the stable identity of ``finding``: category, file and message."""
    key = _SEPARATOR.join(
        (
            finding.category.value,
            _relative_file(finding.file, root),
            normalize_message(finding.message),
        )
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def write_baseline(path: Path, findings: list[AuditFinding], root: Path) -> None:
    """Write ``findings`` as a versioned baseline JSON file."""
    entries: dict[str, dict[str, object]] = {}
    counts: dict[str, int] = {}
    for finding in findings:
        digest = fingerprint(finding, root)
        counts[digest] = counts.get(digest, 0) + 1
        if digest not in entries:
            entries[digest] = {
                "fingerprint": digest,
                "category": finding.category.value,
                "file": _relative_file(finding.file, root),
                "message": normalize_message(finding.message),
            }
    for digest, count in counts.items():
        entries[digest]["count"] = count

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": BASELINE_VERSION, "entries": [entries[key] for key in sorted(entries)]}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_baseline(path: Path) -> dict[str, int]:
    """Load fingerprint counts; raise ``ValueError`` for a missing or invalid file."""
    if not path.is_file():
        raise ValueError(f"Baseline not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid baseline {path}: {error}") from None
    if not isinstance(data, dict) or data.get("version") != BASELINE_VERSION:
        raise ValueError(f"Unsupported baseline version in {path}: expected {BASELINE_VERSION}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"Invalid baseline {path}: entries must be a list")

    counts: dict[str, int] = {}
    for entry in entries:
        digest = entry.get("fingerprint") if isinstance(entry, dict) else None
        if not isinstance(digest, str):
            raise ValueError(f"Invalid baseline {path}: entry without a fingerprint")
        try:
            count = int(entry.get("count", 1))
        except (TypeError, ValueError):
            raise ValueError(f"Invalid baseline {path}: non-numeric count") from None
        counts[digest] = counts.get(digest, 0) + max(count, 0)
    return counts


@dataclass
class BaselineResult:
    """Findings split against a baseline."""

    new: list[AuditFinding] = field(default_factory=list)
    fixed: int = 0
    unchanged: int = 0


def apply_baseline(
    findings: list[AuditFinding], counts: dict[str, int], root: Path
) -> BaselineResult:
    """Split ``findings`` into new and unchanged; leftovers are fixed."""
    remaining = dict(counts)
    result = BaselineResult()
    for finding in findings:
        digest = fingerprint(finding, root)
        available = remaining.get(digest, 0)
        if available:
            remaining[digest] = available - 1
            result.unchanged += 1
        else:
            result.new.append(finding)
    result.fixed = sum(remaining.values())
    return result
