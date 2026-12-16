# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared safe execution for movie and show folder organization."""

from __future__ import annotations

import errno
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .naming import (
    InvalidFilenameError,
    MediaKind,
    PlannedDestination,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    TitleMetadata,
    classify_media,
    cleanup_title,
    execute_rename_plan,
    is_extra_media,
    parse_subtitle_metadata,
    strip_version_label,
)

_PROVIDER_TAG_RE = re.compile(
    r"\s*\[(?P<provider>tmdb|tvdb)id[-=](?P<identifier>[^\]]+)\]",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$")
_SEASON_DIRECTORY_RE = re.compile(
    r"(?:"
    r"season[ ._-]*(?P<season>\d+)"
    r"|s[ ._-]*(?P<short_season>\d{1,4})"
    r"|series[ ._-]*(?P<series_season>\d{1,4})"
    r"|(?P<specials>specials)"
    r")",
    re.IGNORECASE,
)


def provider_tag(metadata: TitleMetadata | None) -> str | None:
    """Return a Jellyfin provider ID tag from lookup metadata."""

    if metadata is None or metadata.provider is None:
        return None
    if metadata.identifier is None:
        return None
    provider = metadata.provider.casefold().split("-", 1)[0]
    if provider not in {"tmdb", "tvdb"}:
        return None
    identifier = metadata.identifier.strip()
    if not identifier or re.fullmatch(r"[A-Za-z0-9_-]+", identifier) is None:
        raise InvalidFilenameError(
            f"provider returned an unsafe identifier: {identifier!r}"
        )
    return f"[{provider}id-{identifier}]"


def existing_provider_tag(name: str) -> str | None:
    """Return the first existing provider tag from a directory name."""

    match = _PROVIDER_TAG_RE.search(name)
    return match.group(0).strip() if match is not None else None


def strip_provider_tags(name: str) -> str:
    """Remove provider ID tags before comparing directory identities."""

    return _PROVIDER_TAG_RE.sub("", name).strip()


def folder_name(
    title: str,
    year: int | None,
    *,
    metadata: TitleMetadata | None,
    existing_name: str | None = None,
) -> str:
    """Build a movie/show folder name with at most one provider ID."""

    base = f"{title} ({year})" if year is not None else title
    tag = provider_tag(metadata)
    if tag is None and existing_name is not None:
        tag = existing_provider_tag(existing_name)
    return f"{base} {tag}" if tag is not None else base


def organization_folder(
    title: str,
    year: int | None,
    *,
    metadata: TitleMetadata | None,
    existing_name: str | None,
) -> str:
    """Select a folder name, preserving an existing provider-tagged root."""

    if (
        metadata is None
        and existing_name is not None
        and existing_provider_tag(existing_name) is not None
    ):
        return existing_name
    return folder_name(
        title,
        year,
        metadata=metadata,
        existing_name=existing_name,
    )


def organization_title(filename: str, *, strip_version: bool) -> str:
    """Extract an organization title from a media filename."""

    kind = classify_media(filename)
    if kind is None:
        raise InvalidFilenameError(
            f"{filename!r} is not a supported media file"
        )
    stem = Path(filename).stem
    if kind in {MediaKind.AUDIO, MediaKind.SUBTITLE}:
        return parse_subtitle_metadata(stem).title
    return strip_version_label(stem) if strip_version else stem


def iter_organizable_videos(sources: Iterable[Path]) -> Iterator[Path]:
    """Yield visible, non-extra video files from a source collection."""

    for source in sources:
        if (
            not source.is_file()
            or source.name.startswith(".")
            or classify_media(source.name) is not MediaKind.VIDEO
            or is_extra_media(source.name)
        ):
            continue
        yield source


def title_matches_directory(
    directory_name: str,
    title: str,
    year: int | None,
    *,
    is_tv: bool,
) -> bool:
    """Compare a cleaned directory identity with a resolved title/year."""

    cleaned = cleanup_title(
        strip_provider_tags(directory_name),
        is_tv=is_tv,
    )
    match = _YEAR_RE.fullmatch(cleaned)
    if match is None:
        return False
    directory_title = match.group("title").strip()
    directory_year = match.group("year")
    if directory_title.casefold() != title.casefold():
        return False
    return (
        directory_year is None
        or year is None
        or int(directory_year) == year
    )


def existing_identity_directory(
    root: Path,
    source: Path,
    title: str,
    year: int | None,
    *,
    is_tv: bool,
) -> str | None:
    """Return a matching source ancestor below the target root."""

    try:
        source.relative_to(root)
    except ValueError:
        return None
    for parent in source.parents:
        if parent == root:
            break
        if title_matches_directory(
            parent.name,
            title,
            year,
            is_tv=is_tv,
        ):
            return parent.name
    return None


def season_folder_name(season: int) -> str:
    """Return the Jellyfin season folder name for ``season``.

    Jellyfin's documentation names specials ``Season 00`` and asks for
    season numbers padded to the same width. Two digits covers numbered
    seasons; year-numbered seasons, like ``Season 2026``, are already
    four.
    """

    return f"Season {season:02d}"


def is_season_directory(name: str) -> bool:
    """Whether a directory name denotes a season, including Specials."""

    return _SEASON_DIRECTORY_RE.fullmatch(name) is not None


def season_directory_number(name: str) -> int | None:
    """Return the season a directory name denotes, or ``None``.

    "Specials" is season 0, as Jellyfin shows that season.
    """

    match = _SEASON_DIRECTORY_RE.fullmatch(name)
    if match is None:
        return None
    if match.group("specials") is not None:
        return 0
    season = (
        match.group("season")
        or match.group("short_season")
        or match.group("series_season")
    )
    return int(season) if season is not None else None


@dataclass
class FolderOrganizer:
    """Shared root canonicalization and execution for folder workflows."""

    root: Path
    root_source: Path | None = None
    canonicalize_root: bool = False
    created_directories: tuple[Path, ...] = ()

    def _configure_root(self, source: Path) -> None:
        self.root_source = source
        self.canonicalize_root = True

    def _destination_root(self, folder: str) -> Path:
        if self.canonicalize_root and self.root_source is not None:
            return self.root_source.parent / folder
        return self.root / folder

    def _directory_operations(self, folder: str) -> tuple[RenameOperation, ...]:
        if not self.canonicalize_root or self.root_source is None:
            return ()
        destination = self.root_source.parent / folder
        if self.root_source == destination:
            return ()
        return (
            RenameOperation(
                source=self.root_source,
                destination=destination,
            ),
        )

    def _planned_destination(
        self,
        folder: str,
        filename: str,
        *,
        season: int | None = None,
    ) -> PlannedDestination:
        destination = self._destination_root(folder)
        if season is not None:
            destination = destination / season_folder_name(season)
        destination = destination / filename
        validate_destination_parent(destination.parent)
        return PlannedDestination(
            path=destination,
            directory_operations=self._directory_operations(folder),
        )

    def execute(self, plan: RenamePlan) -> tuple[RenameOperation, ...]:
        if plan.errors:
            raise ValueError(
                "cannot execute a plan containing validation errors"
            )
        execution_root = self.root
        self.created_directories = ()
        try:
            for operation in plan.directory_operations:
                if (
                    operation.destination.exists()
                    or operation.destination.is_symlink()
                ):
                    raise RenameExecutionError(
                        f"refusing to overwrite "
                        f"{operation.destination.name!r}"
                    )
                try:
                    operation.source.rename(operation.destination)
                except OSError as error:
                    raise RenameExecutionError(
                        f"failed to rename {operation.source.name!r}: {error}"
                    ) from error
                try:
                    relative_root = self.root.relative_to(operation.source)
                except ValueError:
                    continue
                execution_root = operation.destination / relative_root
        except KeyboardInterrupt as error:
            raise RenameExecutionError(
                "directory rename interrupted",
                (),
                created_directories=self.created_directories,
            ) from error

        rebased: list[tuple[RenameOperation, RenameOperation]] = []
        for operation in plan.operations:
            source = operation.source
            for directory_operation in plan.directory_operations:
                try:
                    relative = source.relative_to(directory_operation.source)
                except ValueError:
                    continue
                source = directory_operation.destination / relative
                break
            rebased_operation = RenameOperation(
                source=source,
                destination=operation.destination,
            )
            if source != operation.destination:
                rebased.append((operation, rebased_operation))

        try:
            execution = execute_rename_plan(
                RenamePlan(
                    operations=tuple(operation for _, operation in rebased),
                    errors=(),
                ),
                create_parents=True,
            )
        except RenameExecutionError as error:
            self.created_directories = error.created_directories
            original_completed = tuple(
                original
                for original, _ in rebased[: len(error.completed)]
            )
            raise RenameExecutionError(
                str(error),
                original_completed,
                created_directories=error.created_directories,
            ) from error
        self.created_directories = execution.created_directories
        original_completed = tuple(
            original
            for original, _ in rebased[: len(execution.completed)]
        )
        try:
            self._remove_empty_source_directories(
                execution.completed,
                execution_root,
                original_completed,
            )
        except KeyboardInterrupt as error:
            raise RenameExecutionError(
                "directory cleanup interrupted",
                original_completed,
                created_directories=self.created_directories,
            ) from error
        except RenameExecutionError as error:
            raise RenameExecutionError(
                str(error),
                error.completed,
                created_directories=self.created_directories,
            ) from error
        return original_completed

    def final_path(
        self,
        path: Path,
        plan: RenamePlan,
        post_rename: dict[Path, Path],
    ) -> Path:
        mapped = post_rename.get(path, path)
        for operation in plan.directory_operations:
            try:
                relative = mapped.relative_to(operation.source)
            except ValueError:
                continue
            return operation.destination / relative
        return mapped

    def _remove_empty_source_directories(
        self,
        completed: tuple[RenameOperation, ...],
        root: Path,
        original_completed: tuple[RenameOperation, ...],
    ) -> None:
        candidates: set[Path] = set()
        for operation in completed:
            try:
                operation.source.parent.relative_to(root)
            except ValueError:
                continue
            current = operation.source.parent
            while current != root:
                candidates.add(current)
                current = current.parent

        for directory in sorted(
            candidates,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            try:
                directory.rmdir()
            except FileNotFoundError:
                continue
            except OSError as error:
                if error.errno in {errno.ENOTEMPTY, errno.EEXIST}:
                    continue
                raise RenameExecutionError(
                    f"cannot remove empty directory {directory.name!r}: "
                    f"{error}",
                    original_completed,
                ) from error


def validate_destination_parent(directory: Path) -> None:
    """Reject a destination whose parents are not plain directories.

    Raises ``InvalidFilenameError`` for a symlink or a non-directory
    anywhere above the destination, so a move cannot be redirected out
    of the library through one.
    """

    current = directory
    while True:
        if current.is_symlink():
            raise InvalidFilenameError(
                f"destination directory is a symlink: {current}"
            )
        if current.exists():
            if not current.is_dir():
                raise InvalidFilenameError(
                    f"destination parent is not a directory: {current}"
                )
            return
        if current == current.parent:
            return
        current = current.parent
