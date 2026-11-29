"""Fleet registry: the boilerplate repos fleet commands cover."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from mattstack.config import REPO_URLS, source_env_var

FLEET_EXTRA_REPOS: dict[str, str] = {
    "django-api-b2b": "https://github.com/mattjaikaran/django-api-b2b.git",
    "django-api-starter": "https://github.com/mattjaikaran/django-api-starter.git",
    "django-matt-b2b": "https://github.com/mattjaikaran/django-matt-b2b.git",
    "fullstack-b2b": "https://github.com/mattjaikaran/fullstack-b2b.git",
    "nextjs-b2b-boilerplate": "https://github.com/mattjaikaran/nextjs-b2b-boilerplate.git",
    "react-vite-b2b": "https://github.com/mattjaikaran/react-vite-b2b.git",
}


@dataclass(frozen=True)
class FleetRepo:
    """One fleet repository, keyed like ``REPO_URLS`` for env overrides."""

    key: str
    url: str

    @property
    def name(self) -> str:
        """Repository name from the URL's last path segment."""
        return self.url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")

    @property
    def slug(self) -> str:
        """``owner/name`` from the URL path."""
        return "/".join(self.url.rstrip("/").removesuffix(".git").rsplit("/", 2)[-2:])


def fleet_repos() -> tuple[FleetRepo, ...]:
    """Return ``REPO_URLS`` entries, then the extra B2B repos, in order."""
    repos = [FleetRepo(key, url) for key, url in (*REPO_URLS.items(), *FLEET_EXTRA_REPOS.items())]
    seen: set[str] = set()
    for repo in repos:
        if repo.name in seen:
            raise ValueError(f"duplicate fleet repo name: {repo.name}")
        seen.add(repo.name)
    return tuple(repos)


def clone_path(repo: FleetRepo, root: Path) -> Path:
    """Return the clone root for ``repo``, honouring ``MATTSTACK_SOURCE_<KEY>``."""
    override = os.environ.get(source_env_var(repo.key), "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_dir():
            return candidate
    return root / repo.name
