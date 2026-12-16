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
    LookupResult,
    LookupService,
    MediaLookupError,
    ProviderMatch,
    create_lookup_service,
)
from .movie import MovieOrganizer
from .naming import (
    EpisodeContext,
    RenamePlan,
    TitleMetadata,
    build_rename_plan,
    parse_movie_edition,
)
from .organization import FolderOrganizer
from .prepare import MediaTarget
from .probe import format_version_label, probe_media
from .tvshow import TvshowOrganizer, episode_context_for_path


def movie_version_label(path: Path) -> str:
    """Probe ``path`` and render its Jellyfin version label.

    The edition the release names, if any, leads the technical part, so
    the two cuts of one film land on distinct names instead of colliding
    on identical ones.

    Both go in a single " - " label rather than one each: Jellyfin reads
    the version name off that separator, and a name carrying two would
    depend on whether it splits at the first or the last.

    Raises ``MediaProbeError`` when the file cannot be probed, which is
    what makes a movie rename depend on ffprobe being present.
    """

    technical = format_version_label(probe_media(path))
    edition = parse_movie_edition(path.stem)
    return f"{edition} {technical}" if edition is not None else technical


def preview_path(path: Path, root: Path) -> str:
    """Render ``path`` for display, relative to ``root`` where possible.

    Falls back to the absolute path for anything outside the target, so
    a plan never hides where a file is going.
    """

    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def preview_directory(path: Path, root: Path) -> str:
    """Render a directory for display with a trailing separator."""

    if path == root:
        return f"{path.name}/"
    return f"{preview_path(path, root)}/"


def cached_lookup(
    resolver: Callable[[str], TitleMetadata],
) -> Callable[[str], TitleMetadata]:
    """Wrap a resolver so each distinct title is looked up once.

    Episodes of one series share a title, so without this a season
    would issue the same provider request per file.
    """

    cache: dict[str, TitleMetadata] = {}

    def lookup(title: str) -> TitleMetadata:
        if title not in cache:
            cache[title] = resolver(title)
        return cache[title]

    return lookup


def lookup_reporter() -> Callable[[str, str], None]:
    """Build a reporter that prints each lookup only once."""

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
    """Prompt for one of several provider matches.

    Raises ``LookupCancelled`` on an empty answer or end of input, so a
    non-interactive run declines rather than guessing.
    """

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


def select_episode_match(
    title: str,
    choices: tuple[LookupResult, ...],
) -> LookupResult | None:
    """Prompt for the episode an unnumbered title names.

    Returns ``None`` on an empty answer or end of input, which leaves
    that one file as it is; the rest of the plan goes ahead.
    """

    print(f"Possible episodes for {title!r}:")
    for index, choice in enumerate(choices, start=1):
        print(
            f"  {index}. {choice.display_title} "
            f"[{choice.provider}:{choice.identifier}]"
        )
    while True:
        try:
            answer = input(
                f"Select episode [1-{len(choices)}, empty to skip]: "
            ).strip()
        except EOFError:
            answer = ""
        if not answer:
            return None
        if answer.isdecimal() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]
        print("Invalid selection.", file=sys.stderr)


def lookup_service(
    media_type: str,
    provider_name: str,
    *,
    web_fallback: bool,
) -> LookupService:
    """Build a lookup service wired to the interactive selector."""

    normalized_type = "movie" if media_type == "movie" else "tv"
    normalized_provider = "tmdb" if provider_name == "tmdb" else "tvdb"
    return create_lookup_service(
        normalized_type,
        normalized_provider,
        web_fallback=web_fallback,
        selector=select_provider_match,
        episode_selector=select_episode_match,
    )


def validate_lookup_arguments(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> str | None:
    """Resolve the provider and reject contradictory lookup options.

    Returns the provider to use, defaulting by media type, or ``None``
    when lookup was not requested. Calls ``parser.error`` -- which
    exits -- for combinations that cannot be satisfied.
    """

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


def directory_held_by_working_directory(
    plan: RenamePlan,
    working_directory: Path | None = None,
) -> Path | None:
    """Return the directory a plan would move out from under this process.

    Windows keeps a process's working directory open, so renaming it, or
    any directory above it, fails with a sharing violation. That used to
    surface after the confirmation prompt as "the process cannot access
    the file because it is being used by another process", which names
    neither the process nor the way out. POSIX renames a working
    directory freely, so this is ``None`` everywhere else.
    """

    if sys.platform != "win32":
        return None
    # Resolved so a short 8.3 spelling of the working directory still
    # matches the resolved paths a plan is built from.
    current = working_directory or Path.cwd().resolve()
    for operation in plan.directory_operations:
        if operation.source == current or operation.source in current.parents:
            return operation.source
    return None


def working_directory_message(directory: Path) -> str:
    """Explain why ``directory`` cannot be renamed from inside it."""

    return (
        f"error: cannot rename {directory.name!r} from inside it: Windows "
        "locks the directory a program is running in\n"
        "Run from outside the directory and pass it as the target instead:\n"
        f'  cd "{directory.parent}"\n'
        f'  ... "{directory.name}"'
    )


def build_organization_plan(
    arguments: argparse.Namespace,
    target: MediaTarget,
    provider_name: str | None,
) -> tuple[RenamePlan, FolderOrganizer | None] | None:
    """Build a rename plan and the organizer that shaped it.

    Selects the organizer for the media type, wires up optional provider
    lookup, and returns the plan together with the organizer so callers
    can present and execute directory moves. Returns ``None`` after
    reporting to stderr when the tree cannot be scanned or a lookup
    fails, which the CLI turns into a non-zero exit.
    """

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

    for skipped in plan.skipped:
        print(f"warning: {skipped}", file=sys.stderr)
    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return None
    held =directory_held_by_working_directory(plan)
    if held is not None:
        print(working_directory_message(held), file=sys.stderr)
        return None
    return plan, organizer


def print_rename_plan(
    plan: RenamePlan,
    organizer: FolderOrganizer | None,
    root: Path,
) -> None:
    """Print the plan for confirmation, directory moves first.

    With an organizer the paths are shown relative to the target, since
    files move between folders; without one only names change, so bare
    names are less noisy.
    """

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
    """Ask whether to apply the plan, declining on anything but yes.

    End of input counts as no, so a piped run never renames unasked.
    """

    try:
        answer = input("Rename these files? [y/N] ").strip().casefold()
    except EOFError:
        answer = ""
    return answer in {"y", "yes"}
