# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared target resolution for rename and prepare workflows."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .lookup import MediaLookupError, parse_cleaned_title
from .naming import (
    InvalidFilenameError,
    MediaKind,
    classify_media,
    is_extra_media,
    normalize_filename_details,
    parse_subtitle_metadata,
    resolve_language,
    strip_version_label,
)
from .subtitles import discover_subtitles

_PREPARE_VIDEO_CONTAINERS = frozenset({".avi", ".m4v", ".mkv", ".mp4"})
_EXTRA_DIRECTORIES = frozenset(
    {
        "behindthescene",
        "behindthescenes",
        "deletedscene",
        "deletedscenes",
        "extra",
        "extras",
        "featurette",
        "featurettes",
        "interview",
        "interviews",
        "sample",
        "samples",
        "trailer",
        "trailers",
    }
)


def _directory_key(name: str) -> str:
    return "".join(character for character in name.casefold() if character.isalnum())


class PrepareError(ValueError):
    """Raised when a rename or prepare target cannot be used safely."""


@dataclass(frozen=True)
class MediaTarget:
    """Resolved recursive target paths for a media workflow."""

    root: Path
    videos: tuple[Path, ...]
    sources: tuple[Path, ...]


def _visible_files(directory: Path) -> tuple[Path, ...]:
    return tuple(
        sorted(
            (
                entry
                for entry in directory.iterdir()
                if entry.is_file()
                and not entry.is_symlink()
                and not entry.name.startswith(".")
            ),
            key=lambda path: path.name,
        )
    )


def _raise_walk_error(error: OSError) -> None:
    raise error


def _visible_tree_files(directory: Path) -> tuple[Path, ...]:
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(
        directory,
        followlinks=False,
        onerror=_raise_walk_error,
    ):
        current_path = Path(current)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and _directory_key(name) not in _EXTRA_DIRECTORIES
            and not (current_path / name).is_symlink()
        )
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = current_path / name
            if path.is_file() and not path.is_symlink():
                files.append(path)
    return tuple(
        sorted(
            files,
            key=lambda path: (
                str(path.parent.relative_to(directory)),
                path.name,
            ),
        )
    )


def _primary_videos(sources: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(
        source
        for source in sources
        if classify_media(source.name) is MediaKind.VIDEO
        and not is_extra_media(source.name)
    )


def _video_episode_number(video: Path) -> int | None:
    try:
        normalized = normalize_filename_details(video.name, is_tv=True)
    except InvalidFilenameError:
        return None
    if normalized is None:
        return None
    stem = Path(normalized.name).stem
    try:
        query = parse_cleaned_title(stem, "tv")
    except MediaLookupError:
        try:
            query = parse_cleaned_title(f"Video {stem}", "tv")
        except MediaLookupError:
            return None
    return query.episode


def _language_only_subtitles(video: Path) -> tuple[Path, ...]:
    directory = video.parent
    other_videos = [
        entry
        for entry in _visible_files(directory)
        if entry != video
        and classify_media(entry.name) is MediaKind.VIDEO
        and not is_extra_media(entry.name)
    ]
    if other_videos:
        return ()

    candidates = list(_visible_files(directory))
    for child in sorted(directory.iterdir(), key=lambda path: path.name):
        if (
            child.name.casefold() in {"subs", "subtitles"}
            and child.is_dir()
            and not child.is_symlink()
        ):
            candidates.extend(_visible_files(child))

    episode_number = _video_episode_number(video)
    found: list[Path] = []
    for entry in candidates:
        if entry == video or classify_media(entry.name) is not MediaKind.SUBTITLE:
            continue
        metadata = parse_subtitle_metadata(entry.stem)
        if metadata.language is None:
            continue
        if metadata.title:
            if not (
                metadata.title.isdecimal()
                and len(metadata.title) <= 3
                and (
                    episode_number is None
                    or int(metadata.title) == episode_number
                )
            ):
                continue
        found.append(entry)
    return tuple(found)


def _matches_base(stem: str, base: str) -> bool:
    if stem.casefold() == base.casefold():
        return True
    prefix = stem[: len(base)]
    remainder = stem[len(base) :]
    return (
        prefix.casefold() == base.casefold()
        and bool(remainder)
        and remainder[0] in " ._-"
    )


def _subtitle_directory_companions(video: Path) -> tuple[Path, ...]:
    language = resolve_language("eng")
    if language is None:
        return ()
    candidates, _ = discover_subtitles(
        video,
        default_language=language,
        strict_directories=True,
    )
    bases = {video.stem, strip_version_label(video.stem)}
    found: list[Path] = []
    for candidate in candidates:
        if candidate.path.parent == video.parent:
            continue
        if not any(_matches_base(candidate.path.stem, base) for base in bases):
            continue
        found.append(candidate.path)
        if candidate.index_path is not None:
            found.append(candidate.index_path)
    return tuple(found)


def resolve_media_target(target: str | Path | None = None) -> MediaTarget:
    """Resolve cwd, a directory tree, or one video and its companions."""

    path = Path.cwd() if target is None else Path(target)
    path = path.resolve()
    if not path.exists():
        raise PrepareError(f"target does not exist: {path}")

    if path.is_dir():
        sources = _visible_tree_files(path)
        return MediaTarget(
            root=path,
            videos=_primary_videos(sources),
            sources=sources,
        )

    if not path.is_file():
        raise PrepareError(f"target is not a file or directory: {path}")
    if classify_media(path.name) is not MediaKind.VIDEO:
        raise PrepareError(f"target is not a supported video: {path.name!r}")
    if is_extra_media(path.name):
        raise PrepareError(f"target is an extra: {path.name!r}")

    base = strip_version_label(path.stem)
    companions = [
        entry
        for entry in _visible_files(path.parent)
        if entry != path
        and not is_extra_media(entry.name)
        and classify_media(entry.name) in {MediaKind.AUDIO, MediaKind.SUBTITLE}
        and _matches_base(entry.stem, base)
    ]
    companions.extend(_language_only_subtitles(path))
    companions.extend(_subtitle_directory_companions(path))
    sources = tuple(
        sorted(
            {path, *companions},
            key=lambda item: (str(item.parent), item.name),
        )
    )
    return MediaTarget(root=path.parent, videos=(path,), sources=sources)


def resolve_prepare_target(target: str | Path | None = None) -> MediaTarget:
    """Resolve a target and require containers supported by both remux stages."""

    media_target = resolve_media_target(target)
    unsupported = [
        video
        for video in media_target.videos
        if video.suffix.casefold() not in _PREPARE_VIDEO_CONTAINERS
    ]
    if unsupported:
        names = ", ".join(repr(video.name) for video in unsupported)
        raise PrepareError(
            f"unsupported prepare container for {names}; "
            "supported containers are .avi, .m4v, .mkv, and .mp4"
        )
    return media_target
