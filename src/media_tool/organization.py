# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared safe execution for movie and show folder organization."""

from __future__ import annotations

import errno
import re
from dataclasses import dataclass
from pathlib import Path

from .naming import (
    InvalidFilenameError,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    TitleMetadata,
    cleanup_title,
    execute_rename_plan,
)

_PROVIDER_TAG_RE = re.compile(
    r"\s*\[(?P<provider>tmdb|tvdb)id=(?P<identifier>[^\]]+)\]",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$")
_SEASON_DIRECTORY_RE = re.compile(
    r"season[ ._-]*\d+",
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
    return f"[{provider}id={identifier}]"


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


def is_season_directory(name: str) -> bool:
    return _SEASON_DIRECTORY_RE.fullmatch(name) is not None


@dataclass
class FolderOrganizer:
    """Shared root canonicalization and execution for folder workflows."""

    root: Path
    root_source: Path | None = None
    canonicalize_root: bool = False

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

    def execute(self, plan: RenamePlan) -> tuple[RenameOperation, ...]:
        execution_root = self.root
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
            completed = execute_rename_plan(
                RenamePlan(
                    operations=tuple(operation for _, operation in rebased),
                    errors=(),
                ),
                create_parents=True,
            )
        except RenameExecutionError as error:
            original_completed = tuple(
                original
                for original, _ in rebased[: len(error.completed)]
            )
            raise RenameExecutionError(
                str(error),
                original_completed,
            ) from error
        original_completed = tuple(
            original for original, _ in rebased[: len(completed)]
        )
        self._remove_empty_source_directories(
            completed,
            execution_root,
            original_completed,
        )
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
