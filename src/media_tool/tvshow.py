# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style show and season folder organization."""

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
)
from .organization import (
    FolderOrganizer,
    is_season_directory,
    iter_organizable_videos,
    organization_folder,
    organization_title,
    season_directory_number,
    strip_provider_tags,
    title_matches_directory,
)


@dataclass
class TvshowOrganizer(FolderOrganizer):
    """Build and execute sorted TV-show destinations for one target root."""

    def _season_parent(self, source: Path) -> Path | None:
        current = source.parent
        while True:
            if is_season_directory(current.name):
                return current
            if current == self.root or current == current.parent:
                return None
            current = current.parent

    def default_title(self, source: Path) -> str | None:
        """Inherit a show title from the target root or season parent."""

        season_parent = self._season_parent(source)
        if season_parent is not None:
            title_source = season_parent.parent
        elif source.parent == self.root:
            title_source = source.parent
        else:
            return None
        title = strip_provider_tags(title_source.name)
        title = " ".join(title.split()).strip(" .")
        return title or None

    def default_season(self, source: Path) -> int | None:
        """Return the season number of the nearest recognized season parent."""

        season_parent = self._season_parent(source)
        if season_parent is None:
            return None
        return season_directory_number(season_parent.name)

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
            default_title = self.default_title(source)
            default_season = self.default_season(source)
            try:
                offline = normalize_filename_details(
                    source.name,
                    is_tv=True,
                    default_title=default_title,
                    default_season=default_season,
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
                        default_title=default_title,
                        default_season=default_season,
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
        title = organization_title(filename, strip_version=False)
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
        show_folder = organization_folder(
            query.title,
            query.year,
            metadata=metadata,
            existing_name=existing_name,
        )
        return self._planned_destination(
            show_folder,
            filename,
            season=query.season,
        )
