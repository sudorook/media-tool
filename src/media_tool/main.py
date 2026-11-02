# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unified command dispatcher for the individual media workflows."""

from __future__ import annotations

import argparse
import sys
from typing import Callable, Sequence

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
    arguments = list(sys.argv[1:] if argv is None else argv)
    command = _parser().parse_args(arguments[:1]).command
    handler = _COMMANDS[command]
    return handler(arguments[1:], prog=f"media-tool {command}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
