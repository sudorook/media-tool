# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Normalize media filenames in the current directory for Kodi/Jellyfin."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .lookup import (
    LookupCancelled,
    LookupError,
    LookupService,
    ProviderMatch,
    create_lookup_service,
)
from .naming import (
    RenameExecutionError,
    build_rename_plan,
    execute_rename_plan,
)
from .prepare import PrepareError, resolve_media_target
from .probe import format_version_label, probe_media


def _movie_version_label(path: Path) -> str:
    return format_version_label(probe_media(path))


def _select_provider_match(
    matches: tuple[ProviderMatch, ...],
) -> ProviderMatch:
    print("Multiple provider matches:")
    for index, match in enumerate(matches, start=1):
        year = f" ({match.year})" if match.year is not None else ""
        print(
            f"  {index}. {match.title}{year} "
            f"[{match.provider}:{match.identifier}]"
        )
    while True:
        try:
            answer = input(
                f"Select match [1-{len(matches)}, empty to cancel]: "
            ).strip()
        except EOFError:
            answer = ""
        if not answer:
            raise LookupCancelled("lookup cancelled")
        if answer.isdecimal() and 1 <= int(answer) <= len(matches):
            return matches[int(answer) - 1]
        print("Invalid selection.", file=sys.stderr)


def _lookup_service(
    media_type: str,
    provider_name: str,
    *,
    web_fallback: bool,
) -> LookupService:
    normalized_type = "movie" if media_type == "movie" else "tv"
    normalized_provider = "tmdb" if provider_name == "tmdb" else "tvdb"
    return create_lookup_service(
        normalized_type,
        normalized_provider,
        web_fallback=web_fallback,
        selector=_select_provider_match,
    )


def _parser(prog: str = "vidname-cleanup") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Normalize media filenames in the current directory tree.",
    )
    parser.add_argument(
        "--type",
        dest="media_type",
        required=True,
        choices=("movie", "tv"),
        help="media type; movie adds Jellyfin version labels",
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
            "metadata provider; defaults to tmdb for movies and tvdb for tv; "
            "requires --lookup"
        ),
    )
    parser.add_argument(
        "--web-fallback",
        action="store_true",
        help="try static public provider pages when the API is unavailable",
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
    prog: str = "vidname-cleanup",
) -> int:
    parser = _parser(prog)
    arguments = parser.parse_args(argv)
    provider_name = arguments.provider
    if arguments.lookup and provider_name is None:
        provider_name = "tmdb" if arguments.media_type == "movie" else "tvdb"
    if arguments.provider is not None and not arguments.lookup:
        parser.error("--provider requires --lookup")
    if arguments.web_fallback and not arguments.lookup:
        parser.error("--web-fallback requires --lookup")
    if (
        arguments.lookup
        and provider_name == "tvdb"
        and arguments.media_type == "movie"
    ):
        parser.error("--provider tvdb supports --type tv only")

    try:
        target = resolve_media_target(arguments.target)
    except (OSError, PrepareError) as error:
        print(f"error: cannot resolve target: {error}", file=sys.stderr)
        return 1

    labeler = (
        _movie_version_label if arguments.media_type == "movie" else None
    )
    title_lookup = None
    if arguments.lookup:
        try:
            service = _lookup_service(
                arguments.media_type,
                provider_name or "",
                web_fallback=arguments.web_fallback,
            )
        except LookupError as error:
            print(f"error: cannot configure lookup: {error}", file=sys.stderr)
            return 1
        title_lookup = service.resolve_title

    try:
        plan = build_rename_plan(
            target.root,
            labeler=labeler,
            is_tv=arguments.media_type == "tv",
            title_lookup=title_lookup,
            sources=target.sources,
        )
    except OSError as error:
        print(f"error: cannot scan current directory: {error}", file=sys.stderr)
        return 1
    except LookupError as error:
        print(f"error: lookup failed: {error}", file=sys.stderr)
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
