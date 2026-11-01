# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Normalize media filenames in the current directory for Kodi/Jellyfin."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .naming import (
    RenameExecutionError,
    build_rename_plan,
    execute_rename_plan,
)
from .probe import format_version_label, probe_media


def _movie_version_label(path: Path) -> str:
    return format_version_label(probe_media(path))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vidname-cleanup",
        description="Normalize media filenames in the current directory.",
    )
    parser.add_argument(
        "--type",
        dest="media_type",
        required=True,
        choices=("movie", "tv"),
        help="media type; movie adds Jellyfin version labels",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    labeler = (
        _movie_version_label if arguments.media_type == "movie" else None
    )

    try:
        plan = build_rename_plan(
            Path.cwd(),
            labeler=labeler,
            is_tv=arguments.media_type == "tv",
        )
    except OSError as error:
        print(f"error: cannot scan current directory: {error}", file=sys.stderr)
        return 1

    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    if not plan.operations:
        print("Nothing to rename.")
        return 0

    print("Planned renames:")
    for operation in plan.operations:
        print(f"  {operation.source.name} -> {operation.destination.name}")

    try:
        answer = input("Rename these files? [y/N] ").strip().casefold()
    except EOFError:
        answer = ""
    if answer not in {"y", "yes"}:
        print("No files renamed.")
        return 0

    try:
        completed = execute_rename_plan(plan)
    except RenameExecutionError as error:
        for operation in error.completed:
            print(
                f"renamed: {operation.source.name} -> {operation.destination.name}",
                file=sys.stderr,
            )
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Renamed {len(completed)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
