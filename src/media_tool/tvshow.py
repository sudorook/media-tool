# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Jellyfin-style show and season folder organization."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .lookup import LookupError, parse_cleaned_title
from .naming import (
    InvalidFilenameError,
    MediaKind,
    NormalizedFilename,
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

    _companion_destinations: dict[
        Path, tuple[str, TitleMetadata | None]
    ] = field(default_factory=dict, init=False, repr=False)

    def analyze(
        self,
        sources: Iterable[Path],
        *,
        title_lookup: Callable[[str], TitleMetadata] | None = None,
    ) -> None:
        source_items = tuple(sources)
        self._companion_destinations = {}
        identities: set[tuple[str, int | None]] = set()
        root_identities: set[tuple[str, int | None]] = set()
        resolved_videos: list[tuple[Path, NormalizedFilename]] = []
        for source in source_items:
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
                    )
                    if normalized is None:
                        continue
                    query = parse_cleaned_title(
                        Path(normalized.name).stem,
                        "tv",
                    )
            except (InvalidFilenameError, LookupError):
                continue
            if query.season is None:
                continue
            identities.add((query.title.casefold(), query.year))
            resolved_videos.append((source, normalized))

        self._associate_language_only_subtitles(
            source_items,
            resolved_videos,
        )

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

    def _associate_language_only_subtitles(
        self,
        sources: tuple[Path, ...],
        videos: list[tuple[Path, NormalizedFilename]],
    ) -> None:
        videos_by_directory: dict[
            Path, list[tuple[Path, NormalizedFilename]]
        ] = {}
        for video, normalized in videos:
            videos_by_directory.setdefault(video.parent, []).append(
                (video, normalized)
            )

        for source in sources:
            if (
                not source.is_file()
                or classify_media(source.name) is not MediaKind.SUBTITLE
            ):
                continue
            subtitle_metadata = parse_subtitle_metadata(source.stem)
            if subtitle_metadata.title or subtitle_metadata.language is None:
                continue
            parent = source.parent
            video_directory = (
                parent.parent
                if parent.name.casefold() in {"subs", "subtitles"}
                else parent
            )
            candidates = videos_by_directory.get(video_directory, [])
            if len(candidates) != 1:
                continue
            _, normalized_video = candidates[0]
            companion = normalize_filename_details(source.name)
            if companion is None:
                continue
            companion_stem = Path(companion.name).stem
            video_stem = Path(normalized_video.name).stem
            self._companion_destinations[source] = (
                f"{video_stem}.{companion_stem}{source.suffix}",
                normalized_video.metadata,
            )

    def destination(
        self,
        source: Path,
        filename: str,
        metadata: TitleMetadata | None = None,
    ) -> PlannedDestination:
        if not _organization_title(filename):
            companion = self._companion_destinations.get(source)
            if companion is not None:
                filename, companion_metadata = companion
                if metadata is None:
                    metadata = companion_metadata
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
