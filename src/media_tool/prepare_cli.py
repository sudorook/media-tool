# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Rename, strip metadata, and embed subtitles in one confirmed workflow."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import debugging

from .rename_workflow import (
    build_organization_plan,
    confirm_rename,
    print_rename_plan,
    validate_lookup_arguments,
)
from .metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    build_strip_plan,
    execute_strip_plan,
)
from .naming import (
    RenameExecutionError,
    RenameOperation,
    execute_rename_plan,
    resolve_language,
)
from .prepare import PrepareError, resolve_prepare_target
from .prepare_transaction import PrepareTransaction, rollback_renames
from .subtitles import (
    EmbedOptions,
    EmbedResult,
    SubtitleError,
    SubtitleExecutionError,
    build_embed_plan,
    discover_subtitles,
    execute_embed_plan,
)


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
        "--backup",
        dest="keep",
        action="store_true",
        help="retain a run-level backup after a successful prepare",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="enable debug logging and preserve failed outputs",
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
    debugging.LOGGER.debug("prepare: stripping metadata from %s", video)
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
    debugging.LOGGER.debug("prepare: stripped metadata for %s", video)
    return True


def _embed_subtitles(
    video: Path,
    options: EmbedOptions,
) -> bool | EmbedResult:
    """Embed subtitles and return the generated result on installation."""
    debugging.LOGGER.debug("prepare: embedding subtitles into %s", video)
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
    if result.backup_dir.exists():
        print(f"Backup: {result.backup_dir.name}")
    debugging.LOGGER.debug("prepare: embedded subtitles into %s", video)
    return result


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "prepare",
) -> int:
    parser = _parser(prog)
    arguments = parser.parse_args(argv)
    debugging.configure_debug(arguments.debug, prog)
    try:
        status = _prepare(parser, arguments)
    except BaseException:
        debugging.finish(1, "unhandled exception")
        raise
    debugging.finish(status)
    return status


def _prepare(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> int:
    provider_name = validate_lookup_arguments(parser, arguments)

    try:
        target = resolve_prepare_target(arguments.target)
    except (OSError, PrepareError) as error:
        print(f"error: cannot resolve target: {error}", file=sys.stderr)
        return 1

    debugging.set_anchor(target.root.parent)
    debugging.LOGGER.debug(
        "prepare: root=%s type=%s videos=%d sources=%d target=%s",
        target.root,
        arguments.media_type,
        len(target.videos),
        len(target.sources),
        arguments.target,
    )

    built = build_organization_plan(arguments, target, provider_name)
    if built is None:
        return 1
    plan, organizer = built

    debugging.LOGGER.debug(
        "prepare: planned file operations=%d directory operations=%d",
        len(plan.operations),
        len(plan.directory_operations),
    )
    post_rename: dict[Path, Path] = {}
    completed_renames: tuple[RenameOperation, ...] = ()
    completed_directories: tuple[RenameOperation, ...] = ()
    if plan.operations or plan.directory_operations:
        print_rename_plan(plan, organizer, target.root)

        if not confirm_rename():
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
            completed_directories = tuple(
                operation
                for operation in plan.directory_operations
                if operation.destination.exists()
                and not operation.source.exists()
            )
            rename_errors = rollback_renames(
                error.completed,
                completed_directories,
            )
            if rename_errors:
                for rename_error in rename_errors:
                    print(
                        f"error: rollback failed: {rename_error}",
                        file=sys.stderr,
                    )
            else:
                print("Rolled back completed renames.", file=sys.stderr)
            print(f"error: {error}", file=sys.stderr)
            return 1

        completed_renames = completed
        completed_directories = plan.directory_operations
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
        keep_backup=False,
    )

    def final_path(path: Path) -> Path:
        mapped = post_rename.get(path, path)
        if organizer is not None:
            return organizer.final_path(path, plan, post_rename)
        return mapped

    videos = sorted(
        (final_path(video) for video in target.videos),
        key=lambda path: (str(path.parent), path.name),
    )
    transaction = PrepareTransaction(
        target.root,
        retain=arguments.keep,
        anchor=final_path(target.root).parent,
    )
    try:
        transaction.backup(
            (source, final_path(source)) for source in target.sources
        )
    except (OSError, ValueError) as error:
        content_errors = transaction.rollback()
        if content_errors:
            for content_error in content_errors:
                print(
                    f"error: rollback failed: {content_error}",
                    file=sys.stderr,
                )
            if transaction.directory is not None:
                print(
                    "backup directory retained: "
                    f"{transaction.directory.name}",
                    file=sys.stderr,
                )
        else:
            rename_errors = rollback_renames(
                completed_renames,
                completed_directories,
            )
            for rename_error in rename_errors:
                print(
                    f"error: rollback failed: {rename_error}",
                    file=sys.stderr,
                )
        print(f"error: cannot back up prepare sources: {error}", file=sys.stderr)
        return 1

    def rollback(message: str) -> int:
        debugging.LOGGER.error("prepare: rolling back: %s", message)
        content_errors = transaction.rollback()
        if content_errors:
            for content_error in content_errors:
                print(
                    f"error: rollback failed: {content_error}",
                    file=sys.stderr,
                )
            if transaction.directory is not None:
                print(
                    "backup directory retained: "
                    f"{transaction.directory.name}",
                    file=sys.stderr,
                )
            return 1
        rename_errors = rollback_renames(
            completed_renames,
            completed_directories,
        )
        if rename_errors:
            for rename_error in rename_errors:
                print(
                    f"error: rollback failed: {rename_error}",
                    file=sys.stderr,
                )
            return 1
        print("Rolled back completed prepare stages.", file=sys.stderr)
        return 1

    discovery_language = resolve_language(arguments.language)
    if discovery_language is not None:
        protected = {
            current.resolve() for _, current in transaction.records
        }
        unprotected: list[Path] = []
        seen: set[Path] = set()
        for video in videos:
            try:
                candidates, _ = discover_subtitles(
                    video,
                    default_language=discovery_language,
                    strict_directories=True,
                )
            except OSError as error:
                print(
                    f"error: cannot verify subtitle inputs for "
                    f"{video.name!r}: {error}",
                    file=sys.stderr,
                )
                return rollback(f"subtitle preflight failed for {video}")
            required = {video}
            for candidate in candidates:
                required.add(candidate.path)
                if candidate.index_path is not None:
                    required.add(candidate.index_path)
            for path in required:
                resolved = path.resolve()
                if resolved not in protected and resolved not in seen:
                    unprotected.append(path)
                    seen.add(resolved)
        if unprotected:
            names = ", ".join(repr(path.name) for path in unprotected)
            print(
                "error: refusing to process files not included in the "
                f"prepare backup: {names}",
                file=sys.stderr,
            )
            return rollback("unprotected subtitle inputs discovered")

    for video in videos:
        debugging.LOGGER.debug("prepare: processing video %s", video)
        try:
            if not _strip(video, False):
                return rollback(f"metadata stage failed for {video}")
            outcome = _embed_subtitles(video, subtitle_options)
            if not outcome:
                return rollback(f"subtitle stage failed for {video}")
            if isinstance(outcome, EmbedResult):
                transaction.record_generated(video, outcome.output)
        except Exception as error:
            print(
                f"error: prepare stage failed for {video}: {error}",
                file=sys.stderr,
            )
            return rollback(f"unexpected stage failure for {video}: {error}")

    backup_dir = transaction.commit()
    if backup_dir is not None:
        print(f"Backup: {backup_dir.name}")
    print(f"Prepared {len(videos)} video(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
