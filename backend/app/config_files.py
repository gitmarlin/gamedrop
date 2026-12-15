"""Locate the YAML config files shipped with the app."""

import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def resolve_config(env_key: str, filename: str) -> Path | None:
    """The config file, or None when it is not there.

    An environment path wins, including when it does not exist yet — a missing
    override must not silently fall through to the copy in the repository.
    """
    override = os.environ.get(env_key)
    if override:
        path = Path(override)
        return path if path.is_file() else None
    for candidate in (Path("/config") / filename, _REPO_ROOT / "config" / filename):
        if candidate.is_file():
            return candidate
    return None
