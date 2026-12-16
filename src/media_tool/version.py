# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Report which media-tool is running: a release, a commit, or a checkout."""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

_PACKAGE_DIRECTORY = Path(__file__).resolve().parent
_DESCRIBE_RE = re.compile(
    r"v?(?P<release>\d+(?:\.\d+)*)-(?P<distance>\d+)-g(?P<commit>[0-9a-f]+)"
    r"(?P<dirty>-dirty)?"
)


def version_from_describe(described: str) -> str | None:
    """Turn ``git describe --long --dirty`` output into a PEP 440 version.

    Follows setuptools-scm, so a checkout reports what a build of it
    would: the tag on a clean tagged commit, otherwise the next patch
    release as a development version carrying the commit, with
    ``.dirty`` for uncommitted changes.
    """

    match = _DESCRIBE_RE.fullmatch(described.strip())
    if match is None:
        return None
    release = match.group("release")
    distance = int(match.group("distance"))
    dirty = match.group("dirty") is not None
    if distance == 0 and not dirty:
        return release
    parts = release.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    local = f"g{match.group('commit')}" + (".dirty" if dirty else "")
    return f"{'.'.join(parts)}.dev{distance}+{local}"


def _checkout_version() -> str | None:
    """Describe the git checkout this code runs from, if it is one.

    Only this project's own checkout counts: the package must sit at
    ``src/media_tool`` beside ``pyproject.toml`` and ``.git``, so an
    installed copy inside some other repository is not described by
    that repository's history.
    """

    root = _PACKAGE_DIRECTORY.parent.parent
    if _PACKAGE_DIRECTORY.parent.name != "src" or not (
        (root / "pyproject.toml").is_file() and (root / ".git").exists()
    ):
        return None
    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "describe",
                "--tags",
                "--long",
                "--dirty",
                "--match",
                "v[0-9]*",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return version_from_describe(completed.stdout)


def _built_version() -> str | None:
    try:
        from ._version import version  # type: ignore[import-not-found]
    except ImportError:
        return None
    return str(version)


@cache
def version() -> str:
    """Return the running media-tool's version.

    A source checkout is asked directly, since a ``_version.py`` left
    there by an earlier build would be stale. An installed copy reports
    what setuptools-scm wrote at build time. Package metadata is not
    consulted: when ``src/`` runs ahead of an installed copy, as in the
    development shell, it describes the installed copy instead of the
    code that is running.
    """

    return _checkout_version() or _built_version() or "unknown"


__all__ = ["version", "version_from_describe"]
