# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Normalize media filenames in the current directory for Kodi/Jellyfin."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, Sequence

from . import debugging

from .lookup import (
    LookupCancelled,
    LookupError,
    LookupService,
    ProviderMatch,
    create_lookup_service,
)
from .naming import (
    RenameExecutionError,
    RenamePlan,
    TitleMetadata,
    build_rename_plan,
    execute_rename_plan,
)
from .movie import MovieOrganizer
from .organization import FolderOrganizer
from .prepare import MediaTarget, PrepareError, resolve_media_target
from .probe import format_version_label, probe_media
from .tvshow import TvshowOrganizer


def _movie_version_label(path: Path) -> str:
    return format_version_label(probe_media(path))


def _preview_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _preview_directory(path: Path, root: Path) -> str:
    if path == root:
        return f"{path.name}/"
    return f"{_preview_path(path, root)}/"


def _cached_lookup(
    resolver: Callable[[str], TitleMetadata],
) -> Callable[[str], TitleMetadata]:
    cache: dict[str, TitleMetadata] = {}

    def lookup(title: str) -> TitleMetadata:
        if title not in cache:
            cache[title] = resolver(title)
        return cache[title]

    return lookup


def _lookup_reporter() -> Callable[[str, str], None]:
    reported: set[tuple[str, str]] = set()

    def report(filename: str, title: str) -> None:
        key = (filename, title)
        if key in reported:
            return
        reported.add(key)
        print(f"Looking up: {filename} -> {title}")

    return report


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


def _validate_lookup_arguments(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> str | None:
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
        parser.error("--provider tvdb supports --type tv or tvshow only")
    return provider_name


def _build_organization_plan(
    arguments: argparse.Namespace,
    target: MediaTarget,
    provider_name: str | None,
) -> tuple[RenamePlan, FolderOrganizer | None] | None:
    labeler = (
        _movie_version_label if arguments.media_type == "movie" else None
    )
    organizer: FolderOrganizer | None = None
    if arguments.media_type == "movie":
        organizer = MovieOrganizer(target.root)
    elif arguments.media_type == "tvshow":
        organizer = TvshowOrganizer(target.root)
    title_lookup = None
    lookup_reporter = None
    if arguments.lookup:
        try:
            service = _lookup_service(
                arguments.media_type,
                provider_name or "",
                web_fallback=arguments.web_fallback,
            )
        except LookupError as error:
            print(f"error: cannot configure lookup: {error}", file=sys.stderr)
            return None
        title_lookup = _cached_lookup(service.resolve_name)
        lookup_reporter = _lookup_reporter()
    try:
        if organizer is not None:
            organizer.analyze(
                target.sources,
                title_lookup=title_lookup,
                lookup_reporter=lookup_reporter,
            )
        plan = build_rename_plan(
            target.root,
            labeler=labeler,
            is_tv=arguments.media_type in {"tv", "tvshow"},
            title_lookup=title_lookup,
            lookup_reporter=lookup_reporter,
            sources=target.sources,
            destination_builder=(
                organizer.destination if organizer is not None else None
            ),
        )
    except OSError as error:
        print(f"error: cannot scan current directory: {error}", file=sys.stderr)
        return None
    except LookupError as error:
        print(f"error: lookup failed: {error}", file=sys.stderr)
        return None

    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return None
    return plan, organizer


def _print_rename_plan(
    plan: RenamePlan,
    organizer: FolderOrganizer | None,
    root: Path,
) -> None:
    print("Planned renames:")
    for operation in plan.directory_operations:
        print(
            f"  {_preview_directory(operation.source, root)} -> "
            f"{_preview_directory(operation.destination, root)}"
        )
    for operation in plan.operations:
        if organizer is None:
            print(
                f"  {operation.source.name} -> {operation.destination.name}"
            )
        else:
            print(
                f"  {_preview_path(operation.source, root)} -> "
                f"{_preview_path(operation.destination, root)}"
            )


def _confirm_rename() -> bool:
    try:
        answer = input("Rename these files? [y/N] ").strip().casefold()
    except EOFError:
        answer = ""
    return answer in {"y", "yes"}


def _parser(prog: str = "vidname-cleanup") -> argparse.ArgumentParser:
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
    prog: str = "vidname-cleanup",
) -> int:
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


def _rename(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> int:
    provider_name = _validate_lookup_arguments(parser, arguments)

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

    built = _build_organization_plan(arguments, target, provider_name)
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

    _print_rename_plan(plan, organizer, target.root)

    if not _confirm_rename():
        print("No files renamed.")
        return 0

    try:
        completed = (
            organizer.execute(plan)
            if organizer is not None
            else execute_rename_plan(plan)
        )
    except RenameExecutionError as error:
        for operation in error.completed:
            print(
                f"renamed: {operation.source.name} -> {operation.destination.name}",
                file=sys.stderr,
            )
        print(f"error: {error}", file=sys.stderr)
        return 1

    debugging.LOGGER.debug("rename: completed %d file(s)", len(completed))
    print(f"Renamed {len(completed)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
