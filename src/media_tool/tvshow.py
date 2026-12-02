# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style show and season folder organization."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .lookup import LookupCancelled, MediaLookupError, parse_cleaned_title
from .naming import (
    EpisodeContext,
    InvalidFilenameError,
    PlannedDestination,
    TitleMetadata,
    normalize_filename_details,
)
from .organization import (
    FolderOrganizer,
    existing_identity_directory,
    is_season_directory,
    iter_organizable_videos,
    organization_folder,
    organization_title,
    season_directory_number,
    strip_provider_tags,
    title_matches_directory,
)


def _season_parent(root: Path, source: Path) -> Path | None:
    current = source.parent
    while True:
        if is_season_directory(current.name):
            return current
        if current == root or current == current.parent:
            return None
        current = current.parent


def episode_context_for_path(
    root: Path,
    source: Path,
    *,
    include_season: bool = True,
) -> EpisodeContext:
    """Return inherited show title and optional season for a source path."""

    season_parent = _season_parent(root, source)
    season = (
        season_directory_number(season_parent.name)
        if include_season and season_parent is not None
        else None
    )
    if season_parent is not None:
        title_source = season_parent.parent
    elif source.parent == root:
        title_source = source.parent
    else:
        return EpisodeContext(season=season)
    title = strip_provider_tags(title_source.name)
    title = " ".join(title.split()).strip(" .")
    return EpisodeContext(title=title or None, season=season)


@dataclass
class TvshowOrganizer(FolderOrganizer):
    """Build and execute sorted TV-show destinations for one target root."""

    def episode_context(self, source: Path) -> EpisodeContext:
        """Return inherited show title and season for a source path."""

        return episode_context_for_path(self.root, source)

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
            context = self.episode_context(source)
            try:
                offline = normalize_filename_details(
                    source.name,
                    is_tv=True,
                    episode_context=context,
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
                        episode_context=context,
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
            except (InvalidFilenameError, MediaLookupError):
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
        except MediaLookupError as error:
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
        if existing_name is None:
            existing_name = existing_identity_directory(
                self.root,
                source,
                query.title,
                query.year,
                is_tv=True,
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
