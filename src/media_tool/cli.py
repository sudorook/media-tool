# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Normalize media filenames in the current directory for Kodi/Jellyfin."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import debugging

from .naming import RenameExecutionError, RenamePlan, execute_rename_plan
from .prepare import PrepareError, resolve_media_target
from .prepare_transaction import rollback_renames
from .rename_workflow import (
    build_organization_plan,
    confirm_rename,
    print_rename_plan,
    validate_lookup_arguments,
)


def _parser(prog: str = "media-tool rename") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Normalize media filenames in the current directory tree.",
    )
    parser.add_argument(
        "--type",
        dest="media_type",
        required=True,
        choices=("movie", "tv", "tvshow"),
        help=(
            "media type; movie organizes movies into folders, tv renames "
            "in place, and tvshow organizes episodes into show/season "
            "folders"
        ),
    )
    parser.add_argument(
        "--lookup",
        action="store_true",
        help="correct titles using an online metadata provider",
    )
    parser.add_argument(
        "--provider",
        choices=("tmdb", "tvdb"),
        help=(
            "metadata provider; defaults to tmdb for movies and tvdb for "
            "tv/tvshow; requires --lookup"
        ),
    )
    parser.add_argument(
        "--web-fallback",
        action="store_true",
        help="try static public provider pages when the API is unavailable",
    )
    parser.add_argument(
        "--names",
        choices=("literal", "portable"),
        default=None,
        help=(
            "filename style; literal keeps characters such as ':' that "
            "Windows and SMB clients reject, portable rewrites them. "
            "Defaults to portable on Windows and literal elsewhere"
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="enable debug logging",
    )
    parser.add_argument(
        "target",
        nargs="?",
        type=Path,
        help="directory tree or video to process; defaults to the current directory",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "media-tool rename",
) -> int:
    """Run the rename workflow and return an exit status."""

    parser = _parser(prog)
    arguments = parser.parse_args(argv)
    debugging.configure_debug(arguments.debug, prog)
    try:
        status = _rename(parser, arguments)
    except BaseException:
        debugging.finish(1, "unhandled exception")
        raise
    debugging.finish(status)
    return status


def _rollback_failed_rename(
    plan: RenamePlan,
    error: RenameExecutionError,
) -> None:
    completed_directories = tuple(
        operation
        for operation in plan.directory_operations
        if operation.destination.exists()
        and not operation.source.exists()
    )
    rename_errors = rollback_renames(
        error.completed,
        completed_directories,
        error.created_directories,
    )
    if rename_errors:
        for rename_error in rename_errors:
            print(
                f"error: rollback failed: {rename_error}",
                file=sys.stderr,
            )
    else:
        print("Rolled back completed renames.", file=sys.stderr)


def _rename(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> int:
    provider_name = validate_lookup_arguments(parser, arguments)

    try:
        target = resolve_media_target(arguments.target)
    except (OSError, PrepareError) as error:
        print(f"error: cannot resolve target: {error}", file=sys.stderr)
        return 1

    debugging.set_anchor(target.root.parent)
    debugging.LOGGER.debug(
        "rename: root=%s type=%s sources=%d",
        target.root,
        arguments.media_type,
        len(target.sources),
    )

    built = build_organization_plan(arguments, target, provider_name)
    if built is None:
        return 1
    plan, organizer = built

    debugging.LOGGER.debug(
        "rename: planned files=%d directories=%d",
        len(plan.operations),
        len(plan.directory_operations),
    )
    if not plan.operations and not plan.directory_operations:
        print("Nothing to rename.")
        return 0

    print_rename_plan(plan, organizer, target.root)

    if not confirm_rename():
        print("No files renamed.")
        return 0

    try:
        completed = (
            organizer.execute(plan)
            if organizer is not None
            else execute_rename_plan(plan).completed
        )
    except RenameExecutionError as error:
        for operation in error.completed:
            print(
                f"renamed: {operation.source.name} -> {operation.destination.name}",
                file=sys.stderr,
            )
        _rollback_failed_rename(plan, error)
        print(f"error: {error}", file=sys.stderr)
        return 1

    debugging.LOGGER.debug("rename: completed %d file(s)", len(completed))
    print(f"Renamed {len(completed)} file(s).")
    if plan.directory_operations:
        print(f"Moved {len(plan.directory_operations)} directory(ies).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
