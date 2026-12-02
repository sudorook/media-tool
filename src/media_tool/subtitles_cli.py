# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Embed external subtitle tracks into a video container."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import debugging
from .subtitles import (
    EmbedOptions,
    SubtitleError,
    SubtitleExecutionError,
    build_embed_plan,
    execute_embed_plan,
)


def _parser(prog: str = "media-tool subtitles") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Embed companion subtitles into a video file.",
    )
    parser.add_argument(
        "-c",
        "--container",
        choices=("m4v", "mkv", "mp4"),
        help="output container; defaults to the input container",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="replace all existing subtitle streams",
    )
    parser.add_argument(
        "-n",
        "--nodefault",
        action="store_true",
        help="do not mark any subtitle stream as default",
    )
    parser.add_argument(
        "-l",
        "--language",
        default="eng",
        help="default subtitle language (default: eng)",
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="retain the original video and subtitles as a backup",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="enable debug logging and preserve failed outputs",
    )
    parser.add_argument("video", type=Path, help="video file to remux")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "media-tool subtitles",
) -> int:
    """Run the subtitle-embedding workflow and return an exit status."""

    arguments = _parser(prog).parse_args(argv)
    debugging.configure_debug(arguments.debug, prog)
    debugging.set_anchor(arguments.video.parent)
    debugging.LOGGER.debug(
        "subtitles: input=%s backup=%s",
        arguments.video,
        arguments.backup,
    )
    try:
        status = _embed(arguments)
    except BaseException:
        debugging.finish(1, "unhandled exception")
        raise
    debugging.finish(status)
    return status


def _embed(arguments: argparse.Namespace) -> int:
    options = EmbedOptions(
        container=arguments.container,
        force=arguments.force,
        no_default=arguments.nodefault,
        default_language=arguments.language,
        keep_backup=arguments.backup,
    )

    try:
        plan = build_embed_plan(arguments.video, options)
    except (OSError, RuntimeError) as error:
        print(f"error: cannot prepare subtitle plan: {error}", file=sys.stderr)
        return 1

    for warning in plan.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    if not plan.sources and not plan.options.force:
        print("No external subtitles found; nothing to do.")
        return 0

    print(f"Input:  {plan.video.name}")
    print(f"Output: {plan.output.name}")
    if plan.sources:
        print("Subtitles:")
        for source in plan.sources:
            qualifiers = " ".join(source.flags)
            suffix = f" [{qualifiers}]" if qualifiers else ""
            print(f"  {source.path.name}{suffix}")
    else:
        print("Subtitles: none external; stripping existing tracks.")

    try:
        result = execute_embed_plan(
            plan,
            warning_reporter=lambda message: print(
                f"warning: {message}",
                file=sys.stderr,
            ),
        )
    except (SubtitleError, SubtitleExecutionError) as error:
        if isinstance(error, SubtitleExecutionError):
            for original in error.completed:
                print(f"backed up: {original.name}", file=sys.stderr)
            if error.backup_dir is not None:
                print(
                    f"backup directory: {error.backup_dir.name}",
                    file=sys.stderr,
                )
        print(f"error: {error}", file=sys.stderr)
        return 1

    if result is None:
        print("No external subtitles found; nothing to do.")
        return 0

    print(f"Wrote:  {result.output.name}")
    if result.backup_dir.exists():
        print(f"Backup: {result.backup_dir.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
