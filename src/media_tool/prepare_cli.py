# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Rename, strip metadata, and embed subtitles in one confirmed workflow."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .cli import (
    _cached_lookup,
    _lookup_service,
    _movie_version_label,
    _preview_directory,
    _preview_path,
)
from .lookup import LookupError
from .movie import MovieOrganizer
from .metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    build_strip_plan,
    execute_strip_plan,
)
from .naming import (
    RenameExecutionError,
    build_rename_plan,
    execute_rename_plan,
)
from .prepare import PrepareError, resolve_prepare_target
from .subtitles import (
    EmbedOptions,
    SubtitleError,
    SubtitleExecutionError,
    build_embed_plan,
    execute_embed_plan,
)
from .tvshow import TvshowOrganizer


def _parser(prog: str = "prepare") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Rename media, strip metadata, and embed companion subtitles."
        ),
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
        "-k",
        "--keep",
        action="store_true",
        help="retain timestamped metadata-stripping backups",
    )
    parser.add_argument(
        "-c",
        "--container",
        choices=("avi", "m4v", "mkv", "mp4"),
        help="subtitle output container; defaults to the input container",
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
        "target",
        nargs="?",
        type=Path,
        help="directory tree or video to prepare; defaults to the current directory",
    )
    return parser


def _strip(video: Path, keep: bool) -> bool:
    try:
        plan = build_strip_plan(video, StripOptions(keep=keep))
    except (MetadataError, OSError, RuntimeError) as error:
        print(f"error: cannot prepare metadata plan: {error}", file=sys.stderr)
        return False

    try:
        result = execute_strip_plan(plan)
    except MetadataExecutionError as error:
        if error.backup_path is not None:
            print(
                f"backup retained: {error.backup_path.name}",
                file=sys.stderr,
            )
        print(f"error: {error}", file=sys.stderr)
        return False

    print(f"Wrote:  {result.output.name}")
    if result.backup_path is not None:
        print(f"Backup: {result.backup_path.name}")
    return True


def _embed_subtitles(video: Path, options: EmbedOptions) -> bool:
    try:
        plan = build_embed_plan(video, options)
    except (OSError, SubtitleError) as error:
        print(f"error: cannot prepare subtitle plan: {error}", file=sys.stderr)
        return False

    for warning in plan.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if plan.errors:
        for error in plan.errors:
            print(f"error: {error}", file=sys.stderr)
        return False

    if not plan.sources and not plan.options.force:
        print("No external subtitles found; nothing to do.")
        return True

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
        result = execute_embed_plan(plan)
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
        return False

    if result is None:
        print("No external subtitles found; nothing to do.")
        return True

    print(f"Wrote:  {result.output.name}")
    print(f"Backup: {result.backup_dir.name}")
    return True


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "prepare",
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
        parser.error("--provider tvdb supports --type tv or tvshow only")

    try:
        target = resolve_prepare_target(arguments.target)
    except (OSError, PrepareError) as error:
        print(f"error: cannot resolve target: {error}", file=sys.stderr)
        return 1

    labeler = (
        _movie_version_label if arguments.media_type == "movie" else None
    )
    organizer = None
    if arguments.media_type == "movie":
        organizer = MovieOrganizer(target.root)
    elif arguments.media_type == "tvshow":
        organizer = TvshowOrganizer(target.root)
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
        title_lookup = _cached_lookup(service.resolve_name)
    if organizer is not None:
        organizer.analyze(target.sources, title_lookup=title_lookup)

    try:
        plan = build_rename_plan(
            target.root,
            labeler=labeler,
            is_tv=arguments.media_type in {"tv", "tvshow"},
            title_lookup=title_lookup,
            sources=target.sources,
            destination_builder=(
                organizer.destination if organizer is not None else None
            ),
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

    post_rename: dict[Path, Path] = {}
    if plan.operations or plan.directory_operations:
        print("Planned renames:")
        for operation in plan.directory_operations:
            print(
                f"  {_preview_directory(operation.source, target.root)} -> "
                f"{_preview_directory(operation.destination, target.root)}"
            )
        for operation in plan.operations:
            if organizer is None:
                print(
                    f"  {operation.source.name} -> "
                    f"{operation.destination.name}"
                )
            else:
                print(
                    f"  {_preview_path(operation.source, target.root)} -> "
                    f"{_preview_path(operation.destination, target.root)}"
                )

        try:
            answer = input("Rename these files? [y/N] ").strip().casefold()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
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
                    f"renamed: {operation.source.name} -> "
                    f"{operation.destination.name}",
                    file=sys.stderr,
                )
            print(f"error: {error}", file=sys.stderr)
            return 1

        post_rename = {
            operation.source: operation.destination
            for operation in completed
        }
        print(f"Renamed {len(completed)} file(s).")

    subtitle_options = EmbedOptions(
        container=arguments.container,
        force=arguments.force,
        no_default=arguments.nodefault,
        default_language=arguments.language,
        strict_directory_matches=True,
    )
    videos = sorted(
        (
            organizer.final_path(video, plan, post_rename)
            if organizer is not None
            else post_rename.get(video, video)
            for video in target.videos
        ),
        key=lambda path: (str(path.parent), path.name),
    )
    for video in videos:
        if not _strip(video, arguments.keep):
            return 1
        if not _embed_subtitles(video, subtitle_options):
            return 1

    print(f"Prepared {len(videos)} video(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
