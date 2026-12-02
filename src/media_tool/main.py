# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unified command dispatcher for the individual media workflows."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from .cli import main as rename_main
from .metadata_cli import main as strip_main
from .prepare_cli import main as prepare_main
from .subtitles_cli import main as subtitles_main

_COMMANDS: dict[str, Callable[..., int]] = {
    "prepare": prepare_main,
    "rename": rename_main,
    "strip": strip_main,
    "subtitles": subtitles_main,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="media-tool",
        description=(
            "Prepare media or run one normalization, stripping, or subtitle "
            "workflow."
        ),
    )
    parser.add_argument(
        "command",
        choices=tuple(_COMMANDS),
        help="workflow to run",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch to one workflow and return its exit status."""

    arguments = list(sys.argv[1:] if argv is None else argv)
    global_debug = bool(arguments and arguments[0] == "--debug")
    if global_debug:
        arguments = arguments[1:]
    command = _parser().parse_args(arguments[:1]).command
    command_arguments = arguments[1:]
    if global_debug:
        command_arguments = ["--debug", *command_arguments]
    handler = _COMMANDS[command]
    return handler(command_arguments, prog=f"media-tool {command}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
