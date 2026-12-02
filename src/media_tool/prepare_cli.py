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
from .metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    StripResult,
    build_strip_plan,
    execute_strip_plan,
)
from .naming import (
    LanguageTag,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    execute_rename_plan,
    resolve_language,
)
from .prepare import PrepareError, resolve_prepare_target
from .prepare_transaction import PrepareTransaction, rollback_renames
from .rename_workflow import (
    build_organization_plan,
    confirm_rename,
    print_rename_plan,
    validate_lookup_arguments,
)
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
        "--names",
        choices=("literal", "portable"),
        default=None,
        help=(
            "filename style; literal keeps characters such as ':' that "
            "Windows and SMB clients reject, portable rewrites them. "
            "Defaults to portable on Windows and literal elsewhere"
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="enable debug logging and preserve failed outputs",
    )
    parser.add_argument(
        "-c",
        "--container",
        choices=("m4v", "mkv", "mp4"),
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


def _strip(video: Path, keep: bool) -> bool | StripResult:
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
    return result


def _embed_subtitles(
    video: Path,
    options: EmbedOptions,
    *,
    protected_paths: frozenset[Path] | None = None,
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

    if protected_paths is not None:
        required: set[Path] = set()
        for source in plan.sources:
            required.add(source.path.resolve())
            if source.index_path is not None:
                required.add(source.index_path.resolve())
        unprotected = sorted(
            path for path in required if path not in protected_paths
        )
        if unprotected:
            names = ", ".join(repr(path.name) for path in unprotected)
            print(
                "error: refusing to embed files not included in the "
                f"prepare backup: {names}",
                file=sys.stderr,
            )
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
        result = execute_embed_plan(
            plan,
            warning_reporter=lambda message: print(
                f"warning: {message}",
                file=sys.stderr,
            ),
        )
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
    prog: str = "media-tool prepare",
) -> int:
    """Run the combined prepare workflow and return an exit status."""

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


def _report_rename_failure(
    error: RenameExecutionError,
    plan: RenamePlan,
) -> int:
    """Report a partial rename, undo it, and return the exit status.

    No file contents have been rewritten at this point -- only names --
    so putting the names back restores the starting state outright, with
    no backup needed.
    """

    for operation in error.completed:
        print(
            f"renamed: {operation.source.name} -> "
            f"{operation.destination.name}",
            file=sys.stderr,
        )
    # Which directories actually moved is read back off the filesystem:
    # the executor raised partway through and does not report them.
    completed_directories = tuple(
        operation
        for operation in plan.directory_operations
        if operation.destination.exists() and not operation.source.exists()
    )
    rename_errors = rollback_renames(
        error.completed,
        completed_directories,
        error.created_directories,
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


def _unprotected_subtitle_inputs(
    videos: list[Path],
    protected: frozenset[Path],
    discovery_language: LanguageTag,
) -> tuple[list[Path], Path | None]:
    """Find inputs the backup does not cover, before anything is written.

    Returns the unprotected paths, plus the video discovery failed on if
    it did. A file outside the backup cannot be restored if a later
    stage fails, so the run has to refuse it rather than touch it.
    """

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
            return unprotected, video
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
    return unprotected, None


def _process_video(
    video: Path,
    transaction: PrepareTransaction,
    subtitle_options: EmbedOptions,
    protected: frozenset[Path],
) -> str | None:
    """Run the strip and embed stages for one video.

    Returns ``None`` on success, or the message to roll back with.
    Generated outputs are recorded as each stage produces them, so a
    failure in a later video can still undo this one.
    """

    stripped = _strip(video, False)
    if not stripped:
        return f"metadata stage failed for {video}"
    if (
        isinstance(stripped, StripResult)
        and stripped.backup_path is not None
    ):
        transaction.record_generated(video, stripped.backup_path)
    outcome = _embed_subtitles(
        video,
        subtitle_options,
        protected_paths=protected,
    )
    if not outcome:
        return f"subtitle stage failed for {video}"
    if isinstance(outcome, EmbedResult):
        transaction.record_generated(video, outcome.output)
    return None


def _prepare(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> int:
    discovery_language = resolve_language(arguments.language)
    if discovery_language is None:
        print(
            f"error: unknown default language: {arguments.language!r}",
            file=sys.stderr,
        )
        return 1

    provider_name = validate_lookup_arguments(parser, arguments)

    try:
        target = resolve_prepare_target(arguments.target)
    except (OSError, PrepareError) as error:
        print(f"error: cannot resolve target: {error}", file=sys.stderr)
        return 1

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
    root_source = organizer.root_source if organizer is not None else None
    stable_anchor = (
        root_source.parent if root_source is not None else target.root.parent
    )
    debugging.set_anchor(stable_anchor)

    debugging.LOGGER.debug(
        "prepare: planned file operations=%d directory operations=%d",
        len(plan.operations),
        len(plan.directory_operations),
    )
    post_rename: dict[Path, Path] = {}
    completed_renames: tuple[RenameOperation, ...] = ()
    completed_directories: tuple[RenameOperation, ...] = ()
    created_directories: tuple[Path, ...] = ()
    if plan.operations or plan.directory_operations:
        print_rename_plan(plan, organizer, target.root)

        if not confirm_rename():
            print("No files renamed.")
            return 0

        try:
            completed = (
                organizer.execute(plan)
                if organizer is not None
                else execute_rename_plan(plan).completed
            )
        except RenameExecutionError as error:
            return _report_rename_failure(error, plan)

        completed_renames = completed
        completed_directories = plan.directory_operations
        created_directories = (
            organizer.created_directories if organizer is not None else ()
        )
        post_rename = {
            operation.source: operation.destination
            for operation in completed
        }
        print(f"Renamed {len(completed)} file(s).")
        if plan.directory_operations:
            print(f"Moved {len(plan.directory_operations)} directory(ies).")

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
        anchor=stable_anchor,
    )

    def rollback(message: str) -> int:
        debugging.LOGGER.error("prepare: rolling back: %s", message)
        content_errors = transaction.rollback(discard=False)
        rename_errors = rollback_renames(
            completed_renames,
            completed_directories,
            created_directories,
        )
        if not content_errors and not rename_errors:
            transaction.discard()
        for content_error in content_errors:
            print(
                f"error: rollback failed: {content_error}",
                file=sys.stderr,
            )
        for rename_error in rename_errors:
            print(
                f"error: rollback failed: {rename_error}",
                file=sys.stderr,
            )
        if transaction.directory is not None:
            print(
                f"backup directory retained: {transaction.directory}",
                file=sys.stderr,
            )
        if not content_errors and not rename_errors:
            print(
                "Rolled back completed prepare stages.",
                file=sys.stderr,
            )
        return 1

    try:
        transaction.backup(
            (source, final_path(source)) for source in target.sources
        )
    except KeyboardInterrupt:
        rollback("prepare interrupted while backing up sources")
        raise
    except (OSError, ValueError) as error:
        rollback(f"cannot back up prepare sources: {error}")
        print(f"error: cannot back up prepare sources: {error}", file=sys.stderr)
        return 1

    protected = transaction.protected_paths()
    try:
        unprotected, failed_video = _unprotected_subtitle_inputs(
            videos,
            protected,
            discovery_language,
        )
    except KeyboardInterrupt:
        rollback("prepare interrupted during subtitle preflight")
        raise
    if failed_video is not None:
        return rollback(f"subtitle preflight failed for {failed_video}")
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
            failure = _process_video(
                video,
                transaction,
                subtitle_options,
                protected,
            )
        except KeyboardInterrupt:
            rollback(f"prepare interrupted while processing {video}")
            raise
        except Exception as error:
            print(
                f"error: prepare stage failed for {video}: {error}",
                file=sys.stderr,
            )
            return rollback(f"unexpected stage failure for {video}: {error}")
        if failure is not None:
            return rollback(failure)

    backup_dir = transaction.commit()
    if backup_dir is not None:
        print(f"Backup: {backup_dir.name}")
    print(f"Prepared {len(videos)} video(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
