# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared rename planning and presentation for media CLI workflows."""

from __future__ import annotations

import argparse
import re
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

from .lookup import (
    LookupCancelled,
    MediaLookupError,
    LookupService,
    ProviderMatch,
    create_lookup_service,
)
from .movie import MovieOrganizer
from .naming import (
    EpisodeContext,
    RenamePlan,
    TitleMetadata,
    build_rename_plan,
)
from .organization import FolderOrganizer
from .prepare import MediaTarget
from .probe import format_version_label, probe_media
from .tvshow import TvshowOrganizer, episode_context_for_path


def movie_version_label(path: Path) -> str:
    return format_version_label(probe_media(path))


def preview_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def preview_directory(path: Path, root: Path) -> str:
    if path == root:
        return f"{path.name}/"
    return f"{preview_path(path, root)}/"


def cached_lookup(
    resolver: Callable[[str], TitleMetadata],
) -> Callable[[str], TitleMetadata]:
    cache: dict[str, TitleMetadata] = {}

    def lookup(title: str) -> TitleMetadata:
        if title not in cache:
            cache[title] = resolver(title)
        return cache[title]

    return lookup


def lookup_reporter() -> Callable[[str, str], None]:
    reported: set[tuple[str, str]] = set()

    def report(filename: str, title: str) -> None:
        key = (filename, title)
        if key in reported:
            return
        reported.add(key)
        print(f"Looking up: {filename} -> {title}")

    return report


def select_provider_match(
    matches: tuple[ProviderMatch, ...],
) -> ProviderMatch:
    print("Multiple provider matches:")
    for index, match in enumerate(matches, start=1):
        year = f" ({match.year})" if match.year is not None else ""
        print(
            f"  {index}. {match.title}{year} "
            f"[{match.provider}:{match.identifier}]"
        )
        if match.release_date:
            print(f"     Released: {match.release_date}")
        if match.overview:
            overview_prefix = "     Overview: "
            print(
                textwrap.fill(
                    match.overview,
                    width=80,
                    initial_indent=overview_prefix,
                    subsequent_indent=" " * len(overview_prefix),
                )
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


def lookup_service(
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
        selector=select_provider_match,
    )


def validate_lookup_arguments(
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


def portable_names_requested(arguments: argparse.Namespace) -> bool:
    """Whether to rewrite names for Windows and SMB consumers.

    The literal title is the correct name, so it stays the default
    wherever the filesystem can hold it. Win32 cannot, and neither can
    an SMB client reading a share, so the default follows the running
    platform and ``--names`` overrides it in either direction. It is a
    choice rather than a detection because the restriction belongs to
    whoever reads the library, not to the storage underneath.
    """

    requested = getattr(arguments, "names", None)
    if requested == "portable":
        return True
    if requested == "literal":
        return False
    return sys.platform == "win32"


def build_organization_plan(
    arguments: argparse.Namespace,
    target: MediaTarget,
    provider_name: str | None,
) -> tuple[RenamePlan, FolderOrganizer | None] | None:
    labeler = (
        movie_version_label if arguments.media_type == "movie" else None
    )
    organizer: FolderOrganizer | None = None
    if arguments.media_type == "movie":
        organizer = MovieOrganizer(target.root)
    elif arguments.media_type == "tvshow":
        organizer = TvshowOrganizer(target.root)
    context_fallback = None
    if isinstance(organizer, TvshowOrganizer):
        context_fallback = organizer.episode_context
    elif arguments.media_type == "tv":

        def tv_context(source: Path) -> EpisodeContext:
            if re.match(r"S\d+E\d+", source.name, re.IGNORECASE) is None:
                return EpisodeContext()
            return episode_context_for_path(
                target.root,
                source,
                include_season=False,
            )

        context_fallback = tv_context
    title_lookup = None
    lookup_reporter_callback = None
    if arguments.lookup:
        try:
            service = lookup_service(
                arguments.media_type,
                provider_name or "",
                web_fallback=arguments.web_fallback,
            )
        except MediaLookupError as error:
            print(f"error: cannot configure lookup: {error}", file=sys.stderr)
            return None
        title_lookup = cached_lookup(service.resolve_name)
        lookup_reporter_callback = lookup_reporter()
    try:
        if organizer is not None:
            organizer.analyze(
                target.sources,
                title_lookup=title_lookup,
                lookup_reporter=lookup_reporter_callback,
            )
        plan = build_rename_plan(
            target.root,
            labeler=labeler,
            is_tv=arguments.media_type in {"tv", "tvshow"},
            title_lookup=title_lookup,
            lookup_reporter=lookup_reporter_callback,
            context_fallback=context_fallback,
            sources=target.sources,
            destination_builder=(
                organizer.destination if organizer is not None else None
            ),
            portable_names=portable_names_requested(arguments),
        )
    except OSError as error:
        print(f"error: cannot scan current directory: {error}", file=sys.stderr)
        return None
    except MediaLookupError as error:
        print(f"error: lookup failed: {error}", file=sys.stderr)
        return None

    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return None
    return plan, organizer


def print_rename_plan(
    plan: RenamePlan,
    organizer: FolderOrganizer | None,
    root: Path,
) -> None:
    print("Planned renames:")
    for operation in plan.directory_operations:
        print(
            f"  {preview_directory(operation.source, root)} -> "
            f"{preview_directory(operation.destination, root)}"
        )
    for operation in plan.operations:
        if organizer is None:
            print(
                f"  {operation.source.name} -> {operation.destination.name}"
            )
        else:
            print(
                f"  {preview_path(operation.source, root)} -> "
                f"{preview_path(operation.destination, root)}"
            )


def confirm_rename() -> bool:
    try:
        answer = input("Rename these files? [y/N] ").strip().casefold()
    except EOFError:
        answer = ""
    return answer in {"y", "yes"}
