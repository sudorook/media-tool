# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style movie folder organization."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .lookup import LookupCancelled, LookupError, parse_cleaned_title
from .naming import (
    InvalidFilenameError,
    PlannedDestination,
    TitleMetadata,
    normalize_filename_details,
    strip_version_label,
)
from .organization import (
    FolderOrganizer,
    existing_provider_tag,
    iter_organizable_videos,
    organization_folder,
    organization_title,
    provider_tag,
    title_matches_directory,
)


@dataclass
class MovieOrganizer(FolderOrganizer):
    """Build and execute Jellyfin movie folder destinations."""

    def analyze(
        self,
        sources: Iterable[Path],
        *,
        title_lookup: Callable[[str], TitleMetadata] | None = None,
        lookup_reporter: Callable[[str, str], None] | None = None,
    ) -> None:
        identities: set[tuple[str, int | None]] = set()
        root_identities: set[tuple[str, int | None]] = set()
        for source in iter_organizable_videos(sources):
            filename = f"{strip_version_label(source.stem)}{source.suffix}"
            try:
                offline = normalize_filename_details(filename)
                if offline is None:
                    continue
                offline_query = parse_cleaned_title(
                    Path(offline.name).stem,
                    "movie",
                )
                root_identities.add(
                    (offline_query.title.casefold(), offline_query.year)
                )
                if title_lookup is None:
                    identities.add(
                        (offline_query.title.casefold(), offline_query.year)
                    )
                    continue
                normalized = normalize_filename_details(
                    filename,
                    title_lookup=title_lookup,
                    lookup_reporter=lookup_reporter,
                )
                if normalized is None:
                    continue
                query = parse_cleaned_title(
                    Path(normalized.name).stem,
                    "movie",
                )
                identities.add((query.title.casefold(), query.year))
            except LookupCancelled:
                raise
            except (InvalidFilenameError, LookupError):
                continue

        if len(identities) != 1:
            return
        title, year = next(iter(identities))
        if any(
            title_matches_directory(
                self.root.name,
                root_title,
                root_year,
                is_tv=False,
            )
            for root_title, root_year in root_identities
        ):
            self._configure_root(self.root)

    def destination(
        self,
        source: Path,
        filename: str,
        metadata: TitleMetadata | None = None,
    ) -> PlannedDestination:
        title = strip_version_label(
            organization_title(filename, strip_version=True)
        )
        try:
            query = parse_cleaned_title(title, "movie")
        except LookupError as error:
            raise InvalidFilenameError(
                f"cannot organize {source.name!r}: {error}"
            ) from error

        existing_name = (
            self.root_source.name if self.root_source is not None else None
        )
        if existing_name is None:
            for parent in source.parents:
                if parent == self.root:
                    break
                if title_matches_directory(
                    parent.name,
                    query.title,
                    query.year,
                    is_tv=False,
                ):
                    existing_name = parent.name
                    break
        movie_folder = organization_folder(
            query.title,
            query.year,
            metadata=metadata,
            existing_name=existing_name,
        )
        tag = provider_tag(metadata)
        if tag is None and existing_name is not None:
            tag = existing_provider_tag(existing_name)
        if tag is not None:
            filename = f"{title} {tag}{filename[len(title):]}"
        return self._planned_destination(movie_folder, filename)
