# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style movie folder organization."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .lookup import LookupCancelled, LookupError, parse_cleaned_title
from .naming import (
    InvalidFilenameError,
    MediaKind,
    PlannedDestination,
    TitleMetadata,
    classify_media,
    is_extra_media,
    normalize_filename_details,
    parse_subtitle_metadata,
    strip_version_label,
)
from .organization import (
    FolderOrganizer,
    existing_provider_tag,
    folder_name,
    title_matches_directory,
    validate_destination_parent,
)


def _organization_title(filename: str) -> str:
    kind = classify_media(filename)
    if kind is None:
        raise InvalidFilenameError(
            f"{filename!r} is not a supported media file"
        )
    stem = Path(filename).stem
    if kind in {MediaKind.AUDIO, MediaKind.SUBTITLE}:
        return parse_subtitle_metadata(stem).title
    return strip_version_label(stem)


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
        for source in sources:
            if (
                not source.is_file()
                or source.name.startswith(".")
                or classify_media(source.name) is not MediaKind.VIDEO
                or is_extra_media(source.name)
            ):
                continue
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
        title = strip_version_label(_organization_title(filename))
        try:
            query = parse_cleaned_title(title, "movie")
        except LookupError as error:
            raise InvalidFilenameError(
                f"cannot organize {source.name!r}: {error}"
            ) from error

        existing_name = (
            self.root_source.name if self.root_source is not None else None
        )
        movie_folder = (
            existing_name
            if (
                metadata is None
                and existing_name is not None
                and existing_provider_tag(existing_name) is not None
            )
            else folder_name(
                query.title,
                query.year,
                metadata=metadata,
                existing_name=existing_name,
            )
        )
        destination = self._destination_root(movie_folder) / filename
        validate_destination_parent(destination.parent)
        return PlannedDestination(
            path=destination,
            directory_operations=self._directory_operations(movie_folder),
        )
