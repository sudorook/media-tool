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
from .version import version


def version_main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "media-tool version",
) -> int:
    """Print the version, as ``--version`` does."""

    argparse.ArgumentParser(
        prog=prog,
        description="Print the media-tool version.",
    ).parse_args(list(argv or ()))
    print(f"media-tool {version()}")
    return 0


class _VersionAction(argparse.Action):
    """``--version``, resolved only when asked for.

    argparse's own version action takes the text when the parser is
    built, which would run git on every invocation from a checkout.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        print(f"media-tool {version()}")
        parser.exit()


_COMMANDS: dict[str, Callable[..., int]] = {
    "prepare": prepare_main,
    "rename": rename_main,
    "strip": strip_main,
    "subtitles": subtitles_main,
    "version": version_main,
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
        "--version",
        action=_VersionAction,
        nargs=0,
        help="print the version and exit",
    )
    parser.add_argument(
        "command",
        choices=tuple(_COMMANDS),
        help="workflow to run, or version",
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
