# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Remove release, encoder, and provenance metadata from media files."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    build_strip_plan,
    execute_strip_plan,
)


def _parser(prog: str = "strip-metadata") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Remove metadata while preserving media streams.",
    )
    parser.add_argument(
        "-k",
        "--keep",
        action="store_true",
        help="retain the original file as a timestamped backup",
    )
    parser.add_argument("input", type=Path, help="media or image file to strip")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "strip-metadata",
) -> int:
    arguments = _parser(prog).parse_args(argv)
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
    except MetadataExecutionError as error:
        if error.backup_path is not None:
            print(
                f"backup retained: {error.backup_path.name}",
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
