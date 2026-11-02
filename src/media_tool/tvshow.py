# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style show and season folder organization."""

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
)
from .organization import (
    FolderOrganizer,
    existing_provider_tag,
    folder_name,
    is_season_directory,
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
    return stem


@dataclass
class TvshowOrganizer(FolderOrganizer):
    """Build and execute sorted TV-show destinations for one target root."""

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
            try:
                offline = normalize_filename_details(
                    source.name,
                    is_tv=True,
                )
                if offline is None:
                    continue
                offline_query = parse_cleaned_title(
                    Path(offline.name).stem,
                    "tv",
                )
                if offline_query.season is None:
                    continue
                root_identities.add(
                    (offline_query.title.casefold(), offline_query.year)
                )
                if title_lookup is None:
                    normalized = offline
                    query = offline_query
                else:
                    normalized = normalize_filename_details(
                        source.name,
                        is_tv=True,
                        title_lookup=title_lookup,
                        lookup_reporter=lookup_reporter,
                    )
                    if normalized is None:
                        continue
                    query = parse_cleaned_title(
                        Path(normalized.name).stem,
                        "tv",
                    )
            except LookupCancelled:
                raise
            except (InvalidFilenameError, LookupError):
                continue
            if query.season is None:
                continue
            identities.add((query.title.casefold(), query.year))

        if len(identities) != 1:
            return
        title, year = next(iter(identities))
        candidates = tuple(root_identities) + ((title, year),)
        if any(
            title_matches_directory(
                self.root.name,
                root_title,
                root_year,
                is_tv=True,
            )
            for root_title, root_year in candidates
        ):
            self._configure_root(self.root)
            return
        if is_season_directory(self.root.name) and any(
            title_matches_directory(
                self.root.parent.name,
                root_title,
                root_year,
                is_tv=True,
            )
            for root_title, root_year in candidates
        ):
            self._configure_root(self.root.parent)

    def destination(
        self,
        source: Path,
        filename: str,
        metadata: TitleMetadata | None = None,
    ) -> PlannedDestination:
        title = _organization_title(filename)
        if not title:
            raise InvalidFilenameError(
                f"cannot organize {source.name!r}: language-only companion "
                "has no unique sibling video"
            )
        try:
            query = parse_cleaned_title(title, "tv")
        except LookupError as error:
            raise InvalidFilenameError(
                f"cannot organize {source.name!r}: {error}"
            ) from error
        if query.season is None:
            raise InvalidFilenameError(
                f"cannot organize {source.name!r}: missing season number"
            )

        existing_name = (
            self.root_source.name if self.root_source is not None else None
        )
        show_folder = (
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
        destination = (
            self._destination_root(show_folder)
            / f"Season {query.season}"
            / filename
        )
        validate_destination_parent(destination.parent)
        return PlannedDestination(
            path=destination,
            directory_operations=self._directory_operations(show_folder),
        )
