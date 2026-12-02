# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Remove release, encoder, and provenance metadata from media files."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import debugging
from .metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    build_strip_plan,
    execute_strip_plan,
)


def _parser(prog: str = "media-tool strip") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Remove metadata while preserving media streams.",
    )
    parser.add_argument(
        "-k",
        "--keep",
        "--backup",
        dest="keep",
        action="store_true",
        help="retain the original file as a timestamped backup",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="enable debug logging and preserve failed outputs",
    )
    parser.add_argument("input", type=Path, help="media or image file to strip")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "media-tool strip",
) -> int:
    """Run the metadata-stripping workflow and return an exit status."""

    arguments = _parser(prog).parse_args(argv)
    debugging.configure_debug(arguments.debug, prog)
    debugging.set_anchor(arguments.input.parent)
    debugging.LOGGER.debug("strip: input=%s keep=%s", arguments.input, arguments.keep)
    try:
        status = _strip(arguments)
    except BaseException:
        debugging.finish(1, "unhandled exception")
        raise
    debugging.finish(status)
    return status


def _strip(arguments: argparse.Namespace) -> int:
    try:
        plan = build_strip_plan(
            arguments.input,
            StripOptions(keep=arguments.keep),
        )
    except (MetadataError, OSError, RuntimeError) as error:
        print(f"error: cannot prepare metadata plan: {error}", file=sys.stderr)
        return 1

    try:
        result = execute_strip_plan(plan)
    except (MetadataExecutionError, OSError, RuntimeError) as error:
        backup_path = (
            error.backup_path
            if isinstance(error, MetadataExecutionError)
            else None
        )
        if backup_path is not None:
            print(
                f"backup retained: {backup_path.name}",
                file=sys.stderr,
            )
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Wrote:  {result.output.name}")
    if result.backup_path is not None:
        print(f"Backup: {result.backup_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
