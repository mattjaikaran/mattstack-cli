"""Conformance rules evaluated against a clone's ``origin/main`` tree."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mattstack.fleet.status import run_git

SKILLS_PREFIX = ".agents/skills/"
HARNESS_ADAPTERS = frozenset({".cursorrules", "GEMINI.md"})
HARNESS_DIR = ".cursor/rules/"
CLAUDE_DIR = re.compile(r"(^|/)\.claude/")


@dataclass(frozen=True)
class TreeEntry:
    """One tracked path in a tree listing."""

    mode: str
    sha: str
    path: str

    @property
    def is_blob(self) -> bool:
        """True for a regular file, false for a symlink, submodule, or tree."""
        return self.mode.startswith("100")

    @property
    def is_symlink(self) -> bool:
        """True when the entry is a symlink blob."""
        return self.mode == "120000"


@dataclass(frozen=True)
class TreeSnapshot:
    """Paths tracked by one clone's ``origin/main``, read without a checkout."""

    path: Path
    sha: str
    entries: dict[str, TreeEntry]

    @classmethod
    def load(cls, path: Path) -> TreeSnapshot | str:
        """Read ``origin/main`` under ``path``; return an error string when absent."""
        resolved = run_git(path, "rev-parse", "--verify", "-q", "origin/main^{commit}")
        if resolved.returncode != 0:
            return "no origin/main; run with --fetch"
        listing = run_git(path, "ls-tree", "-r", "-z", "--full-tree", "origin/main")
        if listing.returncode != 0:
            detail = listing.stderr.strip().splitlines()
            return detail[0] if detail else f"git ls-tree failed with exit {listing.returncode}"
        entries: dict[str, TreeEntry] = {}
        for record in listing.stdout.split("\0"):
            if not record:
                continue
            meta, _, entry_path = record.partition("\t")
            mode, _kind, sha = meta.split(" ", 2)
            entries[entry_path] = TreeEntry(mode, sha, entry_path)
        return cls(path, resolved.stdout.strip(), entries)

    def blob(self, entry_path: str) -> str:
        """Return the decoded content of the tracked file at ``entry_path``."""
        entry = self.entries[entry_path]
        return run_git(self.path, "cat-file", "blob", entry.sha).stdout


@dataclass(frozen=True)
class RuleOutcome:
    """Violations and notes for one rule against one tree; FAIL when violated."""

    violations: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def status(self) -> str:
        """``FAIL`` when the rule found a violation, otherwise ``PASS``."""
        return "FAIL" if self.violations else "PASS"


@dataclass(frozen=True)
class Rule:
    """One conformance rule and the tree check that evaluates it."""

    rule_id: str
    summary: str
    evaluate: Callable[[TreeSnapshot], RuleOutcome]


def _agents_md(snapshot: TreeSnapshot) -> RuleOutcome:
    entry = snapshot.entries.get("AGENTS.md")
    if entry is None or not entry.is_blob:
        return RuleOutcome(("AGENTS.md missing",))
    return RuleOutcome()


def _no_claude_md(snapshot: TreeSnapshot) -> RuleOutcome:
    if "CLAUDE.md" in snapshot.entries:
        return RuleOutcome(("CLAUDE.md present",))
    return RuleOutcome()


def _no_harness_adapters(snapshot: TreeSnapshot) -> RuleOutcome:
    hits = sorted(
        path
        for path in snapshot.entries
        if path in HARNESS_ADAPTERS or path.startswith(HARNESS_DIR)
    )
    return RuleOutcome(tuple(f"tracked harness adapter: {path}" for path in hits))


def _no_tracked_claude_dir(snapshot: TreeSnapshot) -> RuleOutcome:
    hits = sorted(path for path in snapshot.entries if CLAUDE_DIR.search(path))
    violations = [f"tracked .claude path: {path}" for path in hits[:5]]
    if len(hits) > 5:
        violations.append(f"{len(hits)} tracked .claude paths")
    return RuleOutcome(tuple(violations))


def _frontmatter_fields(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, separator, value = line.partition(":")
        if separator and value.strip():
            fields[key.strip()] = value.strip()
    return fields


def _skills_frontmatter(snapshot: TreeSnapshot) -> RuleOutcome:
    names = sorted(
        {
            path.split("/")[2]
            for path in snapshot.entries
            if path.startswith(SKILLS_PREFIX) and path.count("/") >= 3
        }
    )
    violations: list[str] = []
    notes: list[str] = []
    for name in names:
        skill_path = f"{SKILLS_PREFIX}{name}/SKILL.md"
        entry = snapshot.entries.get(skill_path)
        if entry is None:
            violations.append(f"{name}: SKILL.md missing")
            continue
        if entry.is_symlink:
            notes.append(f"{name}: SKILL.md is a symlink; frontmatter not checked")
            continue
        fields = _frontmatter_fields(snapshot.blob(skill_path))
        for field in ("name", "description"):
            if not fields.get(field):
                violations.append(f"{name}: frontmatter missing {field}")
    return RuleOutcome(tuple(violations), tuple(notes))


RULES: tuple[Rule, ...] = (
    Rule("agents-md", "Root AGENTS.md is a blob.", _agents_md),
    Rule("no-claude-md", "No root CLAUDE.md.", _no_claude_md),
    Rule("no-harness-adapters", "No tracked Cursor or Gemini adapters.", _no_harness_adapters),
    Rule("no-tracked-claude-dir", "No tracked paths under .claude/.", _no_tracked_claude_dir),
    Rule(
        "skills-frontmatter", "Every SKILL.md declares name and description.", _skills_frontmatter
    ),
)
