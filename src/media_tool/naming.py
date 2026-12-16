# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Filename normalization and safe rename planning for media files."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any

import pycountry

from .probe import MediaProbeError

VIDEO_EXTENSIONS = frozenset(
    {
        ".avi",
        ".flv",
        ".m2ts",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".ts",
        ".webm",
        ".wmv",
    }
)
AUDIO_EXTENSIONS = frozenset(
    {
        ".aac",
        ".ac3",
        ".dts",
        ".eac3",
        ".flac",
        ".m4a",
        ".mka",
        ".mp3",
        ".oga",
        ".ogg",
        ".opus",
        ".wav",
    }
)
SUBTITLE_EXTENSIONS = frozenset(
    {
        ".ass",
        ".idx",
        ".smi",
        ".srt",
        ".ssa",
        ".sub",
        ".sup",
        ".vtt",
    }
)

_SEPARATORS = " ._-"
_PROVIDER_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PROVIDER_SEPARATOR_RE = re.compile(r"[/\\]")
_TOKEN_RE = re.compile(r"\[[^\]]*\]|\([^()]*\)|[^\s._\-\[\]()]+")
_EPISODE_PREFIX_RE = re.compile(r"^S\d+E\d+(?=\s|$)", re.IGNORECASE)
_YOUTUBE_ID_SUFFIX_RE = re.compile(r"\s*\[[A-Za-z0-9_-]{11}\]\s*$")
# yt-dlp's default template appends the site's video id in brackets. A
# YouTube id has its own shape above; other sites use a long decimal
# number. Six digits or more, so a bracketed year or a short
# release number is not mistaken for one.
_NUMERIC_ID_SUFFIX_RE = re.compile(r"\s*\[\d{6,}\]\s*$")
_YOUTUBE_SEPARATOR = "｜"
_YOUTUBE_DIRECTOR_RE = re.compile(r"\s+[—–]\s+.*$")
_YOUTUBE_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_YOUTUBE_PART_OR_EPISODE_RE = re.compile(
    r"\b(?P<kind>part|episode)\s+"
    r"(?P<value>\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"\b",
    re.IGNORECASE,
)
_YOUTUBE_DUBBING_RE = re.compile(r"\benglish\s+dubb(?:ing|ed)\b", re.IGNORECASE)
_PARENTHETICAL_ANNOTATION_RE = re.compile(r"\([^()]*\)")
_TRAILING_YEAR_PARENTHETICAL_RE = re.compile(
    r"\s*(\((?:19|20)\d{2}\))\s*$"
)
_EXTRA_TAGS = frozenset(
    {
        "behindthescenes",
        "clip",
        "deleted",
        "deletedscene",
        "deletedscenes",
        "extra",
        "featurette",
        "interview",
        "other",
        "sample",
        "scene",
        "short",
        "trailer",
    }
)
_EXTRA_TAG_SEQUENCES = frozenset(
    {"behindthescenes", "deletedscene", "deletedscenes"}
)
_LEADING_RELEASE_GROUPS = frozenset(
    {
        "btc",
        "eztv",
        "ettv",
        "evo",
        "fgt",
        "psa",
        "qxr",
        "rarbg",
        "tgx",
        "torrentgalaxy",
        "yify",
        "yts",
    }
)
_STRUCTURED_PARENTHETICAL_RE = re.compile(
    r"(?:vol(?:ume)?\.?|part|episode)\s+(?:\d+(?:\.\d+)*|[ivxlcdm]+)",
    re.IGNORECASE,
)

_SOURCE_TAGS = frozenset(
    {
        "bdrip",
        "bluray",
        "brrip",
        "dvd",
        "dvd5",
        "dvd9",
        "dvdrip",
        "hdrip",
        "hdtv",
        "nf",
        "remux",
        "webdl",
        "webrip",
    }
)
_CODEC_TAGS = frozenset(
    {
        "av1",
        "avc",
        "h264",
        "h265",
        "hevc",
        "x264",
        "x265",
    }
)
_RESOLUTION_TAGS = frozenset(
    f"{height}{suffix}"
    for height in ("480", "540", "576", "720", "1080", "1440", "2160", "4320")
    for suffix in ("i", "p")
)
# Editions of the film itself: a different cut, rating or master, which
# is a genuinely different thing to watch. Jellyfin needs these in the
# filename to tell two versions of one movie apart, so they are the only
# release tags that survive into the output -- see parse_movie_edition.
#
# The canonical spelling is the value, so "DC" and "Directors.Cut" come
# out agreeing with each other.
_EDITION_DISPLAY: dict[str, str] = {
    "bfi": "BFI",
    "criterion": "Criterion",
    "dc": "Director's Cut",
    "directorscut": "Director's Cut",
    "extended": "Extended",
    "extendedcut": "Extended",
    "remastered": "Remastered",
    "specialedition": "Special Edition",
    "theatricalcut": "Theatrical Cut",
    "uncut": "Uncut",
    "unrated": "Unrated",
}
_EDITION_TAGS = frozenset(_EDITION_DISPLAY)
# Tags that say something about the upload rather than the film: release
# group names, re-issue markers, and processing the uploader applied.
# Stripped like any other release metadata and never surfaced.
#
# These used to sit in _EDITION_TAGS, which meant TV episode titles kept
# them: preserve_edition_titles skips the whole edition category, so
# "Show.S01E02.REPACK.1080p" normalized to "Show S01E02 REPACK".
_UPLOADER_TAGS = frozenset(
    {
        "d77",
        "japanese",
        "limited",
        "proper",
        "radiance",
        "rarbg",
        "repack",
        "silence",
        "upscale",
    }
)
# A Jellyfin version label: " - [<edition> ]<resolution>[ <channels>]".
# Built from _EDITION_DISPLAY rather than spelled out, so adding an
# edition above cannot leave this unable to recognise it -- which would
# make the tool append a second label on a name it had already written.
#
# Longest alternative first, so "Extended" cannot win where "Extended
# Cut" should. The resolution is still required: an edition on its own
# is a title, not a label this tool wrote.
_VERSION_SUFFIX_RE = re.compile(
    r"\s+-\s+(?:(?:"
    + "|".join(
        re.escape(display)
        for display in sorted(set(_EDITION_DISPLAY.values()), key=len, reverse=True)
    )
    + r")\s+)?\d+[pi](?:\s+\d+(?:\.\d+)*ch\+?)?\s*$",
    re.IGNORECASE,
)

_STRUCTURAL_TITLE_MARKERS = frozenset(
    {"book", "chapter", "ep", "episode", "part", "vol", "volume"}
)
_RELEASE_TAG_CATEGORIES: dict[str, str] = {
    **dict.fromkeys(_SOURCE_TAGS, "source"),
    **dict.fromkeys(_CODEC_TAGS, "codec"),
    **dict.fromkeys(_RESOLUTION_TAGS, "resolution"),
    **dict.fromkeys(_EDITION_TAGS, "edition"),
    **dict.fromkeys(_UPLOADER_TAGS, "uploader"),
}
# Characters Win32 refuses anywhere in a path, and the device names it
# reserves regardless of extension. Used only when portable naming is
# requested; see portable_name_component.
_PORTABLE_SUBSTITUTIONS = {
    ":": " - ",
    "|": "-",
    '"': "'",
    "?": "",
    "*": "",
    "<": "",
    ">": "",
}
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)
# Precompiled: these run per token, so the per-call pattern-cache
# lookup showed up in the hot path.
_DECIMAL_EPISODE_NUMBER_RE = re.compile(r"\d+\.\d+")
_RELEASE_REVISION_RE = re.compile(r"v\d+", re.IGNORECASE)
_TRACK_COUNT_RE = re.compile(r"x\d+", re.IGNORECASE)
_SPACED_DASH_GAP_RE = re.compile(r"\s+-\s+")
_LETTER_PLURAL_RE = re.compile(r"[A-Za-z]s")
_ROMAN_NUMERAL_RE = re.compile(r"[ivxlcdm]+", re.IGNORECASE)
_SHORT_NUMBER_RE = re.compile(r"\d{1,3}")
_FIRST_SEPARATED_WORD_RE = re.compile(r"[ ._-]+([^ ._-]+)")
_SIMPLE_FLAGS = frozenset({"cc", "default", "foreign", "forced", "sdh"})
_IGNORED_SUBTITLE_SUFFIXES = frozenset({"full"})
_UPLOAD_LANGUAGE_MARKERS = frozenset(
    {"comm", "multi", "sub", "subs", "subtitle", "subtitles"}
)
_SPECIAL_LANGUAGE_ALIASES: dict[str, tuple[str, str | None, str | None]] = {
    "es-la": ("es", "LA", None),
    "chi(traditional)": ("zh", None, "Hant"),
    "chi(simplified)": ("zh", None, "Hans"),
    "malay": ("ms", None, None),
    "malaysian": ("ms", None, None),
    "bokmal": ("nb", None, None),
    "bokmål": ("nb", None, None),
    "norwegianbokmal": ("nb", None, None),
    "greek": ("el", None, None),
}


class MediaKind(str, Enum):
    """The kind of media a filename extension denotes."""

    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"


class InvalidFilenameError(ValueError):
    """Raised when a supported media filename cannot be normalized safely."""


class SourceSkipped(Exception):
    """Raised to leave one source as it is without rejecting the plan.

    An error rejects the whole plan, which is right when a name is wrong
    in a way the user must fix. A lookup that finds no confident match,
    or one the user declines, says nothing about the other files, so
    those are kept and only this one is reported and left alone.
    """


class RenameExecutionError(OSError):
    """Raised when a validated rename plan fails partway through execution."""

    def __init__(
        self,
        message: str,
        completed: Iterable[RenameOperation] = (),
        *,
        created_directories: Iterable[Path] = (),
    ) -> None:
        super().__init__(message)
        self.completed = tuple(completed)
        self.created_directories = tuple(created_directories)


@dataclass(frozen=True)
class LanguageTag:
    """A language resolved to a Jellyfin-compatible filename tag."""

    code: str
    name: str | None = None
    alpha_2: str | None = None
    alpha_3: str | None = None
    region: str | None = None
    script: str | None = None


@dataclass(frozen=True)
class MediaMetadata:
    """Language, flags, and title information parsed from a media stem."""

    title: str
    language: LanguageTag | None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenameOperation:
    """One planned move, from ``source`` to ``destination``."""

    source: Path
    destination: Path


@dataclass(frozen=True)
class TitleMetadata:
    """Provider metadata retained alongside a normalized title."""

    display_title: str
    provider: str | None = None
    identifier: str | None = None


@dataclass(frozen=True)
class EpisodeContext:
    """Fallback episode context inherited from a source path."""

    title: str | None = None
    season: int | None = None


@dataclass(frozen=True)
class NormalizedFilename:
    """A normalized filename and optional provider metadata."""

    name: str
    metadata: TitleMetadata | None = None


@dataclass(frozen=True)
class PlannedDestination:
    """A destination plus optional directory moves needed to reach it."""

    path: Path
    directory_operations: tuple[RenameOperation, ...] = ()


@dataclass(frozen=True)
class RenameExecution:
    """What executing a plan actually did.

    Mirrors ``RenameExecutionError``, which already carried both of
    these, so the success and failure paths report the same facts.
    """

    completed: tuple[RenameOperation, ...]
    created_directories: tuple[Path, ...] = ()


@dataclass(frozen=True)
class RenamePlan:
    """A validated set of moves, or the reasons there are none.

    ``errors`` being non-empty means the plan was rejected whole:
    ``operations`` and ``directory_operations`` are then empty, so a
    partially valid tree is never half-renamed. ``skipped`` explains the
    sources left as they are, which do not reject the plan.
    """

    operations: tuple[RenameOperation, ...]
    errors: tuple[str, ...]
    directory_operations: tuple[RenameOperation, ...] = ()
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Token:
    text: str
    start: int
    gap_before: str


@dataclass(frozen=True)
class _ReleaseTag:
    category: str
    key: str


@lru_cache(maxsize=1)
def _language_name_index() -> dict[str, Any]:
    index: dict[str, Any] = {}
    for language in pycountry.languages:
        for attribute in ("name", "common_name", "inverted_name"):
            value = getattr(language, attribute, None)
            if value:
                index.setdefault(value.casefold(), language)
    return index


@lru_cache(maxsize=1)
def _bibliographic_index() -> dict[str, Any]:
    index: dict[str, Any] = {}
    for language in pycountry.languages:
        value = getattr(language, "bibliographic", None)
        if value:
            index[value.casefold()] = language
    return index


def _find_language(value: str) -> Any | None:
    candidate = value.casefold()
    if not candidate:
        return None

    if len(candidate) == 2:
        return pycountry.languages.get(alpha_2=candidate)
    if len(candidate) == 3:
        return (
            pycountry.languages.get(alpha_3=candidate)
            or _bibliographic_index().get(candidate)
        )
    return _language_name_index().get(candidate)


def _make_language_tag(
    language: Any,
    *,
    region: str | None = None,
    script: str | None = None,
) -> LanguageTag | None:
    alpha_2 = getattr(language, "alpha_2", None)
    alpha_3 = getattr(language, "alpha_3", None)
    base = (alpha_2 or alpha_3 or "").lower()
    if not base:
        return None

    if script:
        code = f"{base}-{script.title()}"
    elif region:
        code = f"{base}-{region.upper()}"
    else:
        code = base

    return LanguageTag(
        code=code,
        name=getattr(language, "name", None),
        alpha_2=alpha_2,
        alpha_3=alpha_3,
        region=region.upper() if region else None,
        script=script.title() if script else None,
    )


def _is_script_tag(value: str) -> bool:
    return (
        len(value) == 4
        and value.isalpha()
        and pycountry.scripts.get(alpha_4=value.title()) is not None
    )


def _resolve_tag_parts(parts: list[str]) -> LanguageTag | None:
    if len(parts) not in {2, 3}:
        return None

    language = _find_language(parts[0])
    if language is None:
        return None

    suffix_index = 1
    if len(parts) == 3:
        if (
            len(parts[0]) != 3
            or getattr(language, "scope", None) != "M"
        ):
            return None
        extension = parts[1]
        if len(extension) != 3 or not extension.isalpha():
            return None
        language = _find_language(extension)
        if language is None:
            return None
        suffix_index = 2

    suffix = parts[suffix_index]
    if _is_script_tag(suffix):
        return _make_language_tag(language, script=suffix)
    if len(suffix) == 3 and suffix.isdecimal():
        return _make_language_tag(language, region=suffix)
    if (
        len(suffix) == 2
        and suffix.isalpha()
        and pycountry.countries.get(alpha_2=suffix.upper()) is not None
    ):
        return _make_language_tag(language, region=suffix)
    if (
        len(parts) == 2
        and len(parts[0]) == 3
        and getattr(language, "scope", None) == "M"
        and len(suffix) == 3
        and suffix.isalpha()
    ):
        extended = _find_language(suffix)
        if extended is not None:
            return _make_language_tag(extended)
    return None


@lru_cache(maxsize=2048)
def resolve_language(value: str) -> LanguageTag | None:
    """Resolve a language name or code to a canonical filename tag.

    Memoised: it is consulted once per token while scanning for a
    language suffix, so it ran 33k times for 2k normalizations, each
    time through the pycountry indexes. The result is a frozen
    LanguageTag, so sharing one between callers is safe.
    """

    raw = value.strip()
    if not raw:
        return None

    alias_key = "".join(raw.casefold().split())
    alias = _SPECIAL_LANGUAGE_ALIASES.get(alias_key)
    if alias is not None:
        language_code, region, script = alias
        language = _find_language(language_code)
        if language is None:
            return None
        return _make_language_tag(language, region=region, script=script)

    normalized = raw.replace("_", "-")
    if "-" in normalized:
        language = _resolve_tag_parts(normalized.split("-"))
        if language is not None:
            return language

    language = _find_language(raw)
    return _make_language_tag(language) if language is not None else None


def classify_media(filename: str | Path) -> MediaKind | None:
    """Return the supported media kind based on the filename extension."""

    suffix = Path(filename).suffix.casefold()
    if suffix in VIDEO_EXTENSIONS:
        return MediaKind.VIDEO
    if suffix in AUDIO_EXTENSIONS:
        return MediaKind.AUDIO
    if suffix in SUBTITLE_EXTENSIONS:
        return MediaKind.SUBTITLE
    return None


# Memoised because the pipeline re-derives the same token list many
# times over: normalizing one filename called this fourteen times for
# two distinct strings, since each helper takes a str and tokenizes it
# again. _Token is frozen and the result is a tuple, so callers cannot
# disturb a shared value. The redundancy is within one filename, so a
# small cache captures nearly all of it. 2048 held the whole working
# set for a 680-name corpus; unbounded measured no faster, and a bound
# keeps memory predictable over a large library.
@lru_cache(maxsize=2048)
def _tokenize(value: str) -> tuple[_Token, ...]:
    tokens: list[_Token] = []
    previous_end = 0
    for match in _TOKEN_RE.finditer(value):
        tokens.append(
            _Token(
                text=match.group(0),
                start=match.start(),
                gap_before=value[previous_end : match.start()],
            )
        )
        previous_end = match.end()
    return tuple(tokens)


# The single most-called function here: the generator inside it ran
# 161k times for 2k normalizations. Keys repeat heavily both within and
# across filenames ("1080p", "x264", "bluray"), so a larger cache pays.
@lru_cache(maxsize=4096)
def _token_key(value: str) -> str:
    return "".join(
        character for character in value.casefold() if character.isalnum()
    )


def _has_identity_anchor(value: str) -> bool:
    for token in _tokenize(value):
        if _is_parenthetical(token) and _is_year_text(
            _parenthetical_content(token)
        ):
            return True
        if not _is_parenthetical(token) and (
            _is_year_text(token.text)
            or _parse_episode(token.text) is not None
            or _is_decimal_episode(token.text)
        ):
            return True
    return False


def is_extra_media(filename: str) -> bool:
    """Whether a name marks a bonus feature rather than the feature.

    Extras are skipped by the organizers. After a year or episode anchor
    any extras word counts; without one the whole name must read as a
    marker, since otherwise a title containing an ordinary word such as
    "short" or "interview" would be discarded.
    """

    tokens = _tokenize(Path(filename).stem)
    if not tokens:
        return False
    if any(
        not _is_parenthetical(token)
        and _parse_episode(token.text) is not None
        for token in tokens
    ):
        return False

    anchor_index = next(
        (
            index
            for index, token in enumerate(tokens)
            if (
                _is_parenthetical(token)
                and _is_year_text(_parenthetical_content(token))
            )
            or (
                not _is_parenthetical(token)
                and (
                    _is_year_text(token.text)
                    or _parse_episode(token.text) is not None
                    or _is_decimal_episode(token.text)
                )
            )
        ),
        None,
    )
    keys = [
        _token_key(token.text)
        for token in tokens[
            (anchor_index + 1) if anchor_index is not None else 0 :
        ]
    ]
    joined_keys = "".join(keys)
    in_sequence = any(
        sequence in joined_keys for sequence in _EXTRA_TAG_SEQUENCES
    )

    if anchor_index is None:
        # Without a year or episode anchor there is nothing separating
        # the title from trailing release metadata, so every token looks
        # like a title token. Matching any one of them against
        # _EXTRA_TAGS silently discards real films whose titles contain
        # an ordinary word such as "short", "clip" or "interview".
        # Require the whole name to read as a marker instead, allowing a
        # numeric discriminator so "Sample 1" still counts.
        return in_sequence or all(
            key in _EXTRA_TAGS or key.isdecimal()
            for key in keys
            if key
        )

    return any(key in _EXTRA_TAGS for key in keys) or in_sequence


def parse_movie_edition(stem: str) -> str | None:
    """Read the film edition a movie release names, if it names one.

    Jellyfin tells two versions of one movie apart by the " - <version>"
    label at the end of the filename, so an edition has to survive into
    the name or a director's cut and a theatrical cut become the same
    file. Returns the canonical spelling, or ``None``.

    Only the film's own release counts. Re-issue markers, release-group
    names and whatever the uploader did to the file are not editions and
    never come back -- see _UPLOADER_TAGS.

    Movies only. TV keeps its release metadata out of the title by a
    different route, and an episode has no edition.
    """

    # Deliberately not stripped of an existing version label first: a
    # name this tool already wrote carries its edition inside that
    # label, and dropping the label would discard the edition with it,
    # so a second run would quietly demote a director's cut to no
    # edition at all. The technical part scans harmlessly -- a
    # resolution is not an edition.
    tokens = _tokenize(stem)
    if not tokens:
        return None

    # Scanning starts after the year, because an edition word can open a
    # title ("Extended Family") and there is no way to tell the two
    # apart without that boundary. A release with no year is left alone.
    anchors = _locate_title_anchors(stem, tokens, is_tv=False)
    if not anchors.anchor_end:
        return None

    for index in range(anchors.anchor_end, len(tokens)):
        tag = _release_tag_at(tokens, index)
        if tag is None:
            continue
        display = _EDITION_DISPLAY.get(tag.key)
        if display is not None:
            # First edition wins. A name claiming two ("Special Edition
            # Uncut") gets the one it leads with, since the label is for
            # telling versions apart, not for cataloguing them.
            return display
    return None


def strip_version_label(stem: str) -> str:
    """Remove a trailing " - 1080p 5.1ch" style version label."""

    match = _VERSION_SUFFIX_RE.search(stem)
    return stem[: match.start()] if match is not None else stem


def _is_bracket(token: _Token) -> bool:
    return token.text.startswith("[") and token.text.endswith("]")


def _is_parenthetical(token: _Token) -> bool:
    return token.text.startswith("(") and token.text.endswith(")")


def _parenthetical_content(token: _Token) -> str:
    return token.text[1:-1].strip() if _is_parenthetical(token) else ""


def _is_year_text(value: str) -> bool:
    value = value.strip()
    return (
        len(value) == 4
        and value.isdecimal()
        and value.startswith(("19", "20"))
    )


def _is_numeric_title(value: str) -> bool:
    value = value.strip()
    return len(value) <= 3 and value.isdecimal()


def _is_structured_title_parenthetical(value: str) -> bool:
    return _STRUCTURED_PARENTHETICAL_RE.fullmatch(value.strip()) is not None


def _parse_episode(value: str) -> tuple[int, int] | None:
    lowered = value.casefold()
    if not lowered.startswith("s"):
        return None
    season, separator, episode_and_version = lowered[1:].partition("e")
    if not separator or not season.isdecimal():
        return None
    episode, version_separator, version = episode_and_version.partition("v")
    if not episode.isdecimal():
        return None
    if version_separator and (not version or not version.isdecimal()):
        return None
    return int(season), int(episode)


def _is_decimal_episode(value: str) -> bool:
    prefix, separator, number = value.partition(" ")
    return (
        bool(separator)
        and _token_key(prefix) in {"ep", "episode"}
        and _DECIMAL_EPISODE_NUMBER_RE.fullmatch(number) is not None
    )


def _merge_decimal_episodes(tokens: tuple[_Token, ...]) -> tuple[_Token, ...]:
    merged: list[_Token] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (
            _token_key(token.text) in {"ep", "episode"}
            and index + 2 < len(tokens)
        ):
            number = tokens[index + 1]
            fraction = tokens[index + 2]
            if (
                number.text.isdecimal()
                and fraction.text.isdecimal()
                and fraction.gap_before == "."
            ):
                merged.append(
                    _Token(
                        text=f"{token.text} {number.text}.{fraction.text}",
                        start=token.start,
                        gap_before=token.gap_before,
                    )
                )
                index += 3
                continue
        merged.append(token)
        index += 1
    return tuple(merged)


def _is_release_revision(token: _Token) -> bool:
    return _RELEASE_REVISION_RE.fullmatch(token.text) is not None


def _release_tag_at(tokens: tuple[_Token, ...], index: int) -> _ReleaseTag | None:
    key = ""
    for length in range(1, 4):
        if index + length > len(tokens):
            break
        key += _token_key(tokens[index + length - 1].text)
        category = _RELEASE_TAG_CATEGORIES.get(key)
        if category is not None:
            return _ReleaseTag(category=category, key=key)
    return None


def _find_language_suffix(value: str) -> tuple[str, LanguageTag] | None:
    tokens = _tokenize(value)
    if not tokens:
        return None

    first_start = max(0, len(tokens) - 4)
    for start in range(first_start, len(tokens)):
        token = tokens[start]
        candidate = value[token.start :].strip()
        language = resolve_language(candidate)
        if language is not None:
            title = _text_before(value, token.start)
            return title, language
    return None


def _text_before(value: str, start: int) -> str:
    """Return ``value`` truncated at ``start``, without trailing separators.

    The recurring "cut the string where this token begins" operation.
    Spelled out at seven sites before, each repeating the rstrip.
    """

    return value[:start].rstrip(_SEPARATORS)


def _keep_tokens(value: str, tokens: tuple[_Token, ...], end: int) -> str:
    """Return ``value`` truncated to its first ``end`` tokens.

    The tail shared by the trailing-token scans. Three outcomes, each of
    which the scans previously spelled out for themselves: nothing was
    consumed, so the value is unchanged; everything was consumed, so
    nothing is left; or the value is cut where the first dropped token
    began.
    """

    if end == len(tokens):
        return value
    if end == 0:
        return ""
    return _text_before(value, tokens[end].start)


def _strip_trailing_subtitle_qualifiers(value: str) -> str:
    tokens = _tokenize(value)
    end = len(tokens)
    while end:
        key = _token_key(tokens[end - 1].text)
        if key not in _SIMPLE_FLAGS and key not in _IGNORED_SUBTITLE_SUFFIXES:
            break
        end -= 1
    return _keep_tokens(value, tokens, end)


def _prefix_has_language(value: str) -> bool:
    return (
        _find_language_suffix_relaxed(
            _strip_trailing_subtitle_qualifiers(value)
        )
        is not None
    )


def _split_metadata_suffix(
    stem: str,
    *,
    parse_flags: bool,
) -> tuple[str, LanguageTag | None, tuple[str, ...]]:
    tokens = _tokenize(stem)
    end = len(tokens)
    flags: list[str] = []

    if parse_flags:
        while end:
            token = tokens[end - 1]
            key = _token_key(token.text)
            if key in _SIMPLE_FLAGS:
                flags.append(key)
                end -= 1
                continue
            if key in _IGNORED_SUBTITLE_SUFFIXES and end > 1:
                end -= 1
                continue
            if key == "hi":
                prefix = _text_before(stem, token.start)
                if _prefix_has_language(prefix):
                    flags.append("sdh")
                    end -= 1
                    continue
            if (
                _is_numeric_title(token.text)
                and end > 1
                and _prefix_has_language(
                    _text_before(stem, token.start)
                )
                and not (
                    token.gap_before == "-"
                    and _find_language_suffix(
                        stem[: token.start + len(token.text)].strip()
                    )
                    is not None
                )
            ):
                flags.append(token.text)
                end -= 1
                continue
            break

    title_and_language = (
        _text_before(stem, tokens[end].start)
        if end < len(tokens)
        else stem
    )
    parsed_language = _find_language_suffix_relaxed(title_and_language)
    if parsed_language is None:
        title = title_and_language
        language = None
    else:
        title, language = parsed_language

    normalized_flags = tuple(reversed(dict.fromkeys(flags)))
    return title, language, normalized_flags


def parse_subtitle_metadata(stem: str) -> MediaMetadata:
    """Parse subtitle language, accessibility, and external-track flags."""

    title, language, flags = _split_metadata_suffix(stem, parse_flags=True)
    return MediaMetadata(title=title, language=language, flags=flags)


def _drop_leading_release_groups(tokens: tuple[_Token, ...]) -> set[int]:
    dropped: set[int] = set()
    index = 0
    while index < len(tokens) and _is_bracket(tokens[index]):
        if _token_key(tokens[index].text) not in _LEADING_RELEASE_GROUPS:
            break
        dropped.add(index)
        index += 1
    return dropped


def _release_cut(
    tokens: tuple[_Token, ...],
    anchor_end: int,
    *,
    preserve_edition_titles: bool = False,
) -> int:
    for index in range(anchor_end, len(tokens)):
        if anchor_end and _is_release_revision(tokens[index]):
            return index
        tag = _release_tag_at(tokens, index)
        if tag is None:
            continue
        if preserve_edition_titles and tag.category == "edition":
            continue
        if anchor_end or (
            tag.category in {"codec", "resolution", "source"} and tag.key != "nf"
        ):
            return index
    return len(tokens)


def _upload_language_run_end(
    tokens: tuple[_Token, ...],
    anchor_end: int,
) -> int | None:
    end = _release_cut(tokens, anchor_end)
    if end <= anchor_end:
        return None
    languages = 0
    saw_track_count = False
    saw_multi = False
    for token in tokens[anchor_end:end]:
        key = _token_key(token.text)
        if key in _UPLOAD_LANGUAGE_MARKERS:
            saw_multi = saw_multi or key == "multi"
            continue
        if _TRACK_COUNT_RE.fullmatch(token.text) is not None:
            saw_track_count = True
            continue
        if resolve_language(token.text) is not None:
            languages += 1
            continue
        return None
    if languages or (saw_track_count and saw_multi):
        return end
    return None


def _upload_year_index(
    value: str,
    tokens: tuple[_Token, ...],
) -> int | None:
    parsed_language = _find_language_suffix(value)
    trailing_language_index = (
        len(_tokenize(parsed_language[0]))
        if parsed_language is not None
        else None
    )
    for index in range(len(tokens) - 1, -1, -1):
        token = tokens[index]
        if _is_parenthetical(token) or not _is_year_text(token.text):
            continue
        if _upload_language_run_end(tokens, index + 1) is not None:
            return index
        if (
            trailing_language_index is not None
            and index + 1 < trailing_language_index
            and all(
                tokens[candidate].text.casefold() in {"4k", "8k", "uhd"}
                or _release_tag_at(tokens, candidate) is not None
                for candidate in range(index + 1, trailing_language_index)
            )
        ):
            return index
    return None


def _strip_upload_title_descriptor(value: str) -> str:
    tokens = _tokenize(value)
    if not tokens:
        return value
    year_index = _upload_year_index(value, tokens)
    if year_index is None:
        return value
    descriptor_index = next(
        (
            index
            for index in range(year_index - 1, 0, -1)
            if _SPACED_DASH_GAP_RE.fullmatch(tokens[index].gap_before) is not None
        ),
        None,
    )
    if descriptor_index is None:
        return value
    if _token_key(tokens[descriptor_index].text) in _STRUCTURAL_TITLE_MARKERS:
        return value

    prefix = _text_before(value, tokens[descriptor_index].start)
    if not prefix:
        return value
    year = tokens[year_index]
    if _upload_language_run_end(tokens, year_index + 1) is not None:
        remainder = value[year.start + len(year.text) :].strip()
    else:
        parsed_language = _find_language_suffix(value)
        if parsed_language is None:
            return value
        language_index = len(_tokenize(parsed_language[0]))
        remainder = value[tokens[language_index].start :].strip()
    return f"{prefix} ({year.text}) {remainder}"


def _render_gap(gap: str) -> str:
    if "-" in gap:
        return "-" if gap == "-" else " - "
    return " "


def _is_dotted_acronym_component(value: str) -> bool:
    return (
        len(value) == 1 and value.isalpha()
    ) or _LETTER_PLURAL_RE.fullmatch(value) is not None


def _recover_mixed_annotation_year(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        content = match.group(0)[1:-1]
        if "," not in content or _is_year_text(content):
            return match.group(0)
        year = _YOUTUBE_YEAR_RE.search(content)
        return f"({year.group(1)})" if year is not None else match.group(0)

    return _PARENTHETICAL_ANNOTATION_RE.sub(replace, value)


def _format_youtube_marker(match: re.Match[str]) -> str:
    kind = match.group("kind").capitalize()
    value = match.group("value")
    if not value.isdecimal():
        value = (
            value.upper()
            if _ROMAN_NUMERAL_RE.fullmatch(value) is not None
            else value.capitalize()
        )
    return f"{kind} {value}"


def _prepare_youtube_title(value: str, *, is_tv: bool = False) -> str:
    if is_tv:
        value = _NUMERIC_ID_SUFFIX_RE.sub("", value)
    has_youtube_id = _YOUTUBE_ID_SUFFIX_RE.search(value) is not None
    has_separator = _YOUTUBE_SEPARATOR in value
    if not has_separator and not has_youtube_id:
        return value

    stripped = _YOUTUBE_ID_SUFFIX_RE.sub("", value)
    sections = [
        section.strip() for section in stripped.split(_YOUTUBE_SEPARATOR)
    ]
    if is_tv:
        # A web series puts the episode and the series on either side of
        # the separator, in whichever order the channel prefers, as in
        # "Episode Title ｜ Series". Keeping only the first section, as
        # for a film, would drop one of the two, and a lookup needs both
        # to find the episode.
        kept = [section for section in sections if section]
        return " - ".join(kept) if kept else value
    # Dropping everything after an em/en dash removes the trailing
    # "— Director Name" of a YouTube upload, but it would equally
    # destroy a dash-separated subtitle. Only the separator identifies a
    # name as a YouTube title; an 11-character bracket on its own is
    # just as likely to be a release group tag of the same width.
    base = sections[0]
    if has_separator:
        base = _YOUTUBE_DIRECTOR_RE.sub("", base)
    base = base.strip()
    remainder = " ".join(section for section in sections[1:] if section)
    if not base:
        return value

    base = _recover_mixed_annotation_year(base)
    if not _has_identity_anchor(base):
        year = _YOUTUBE_YEAR_RE.search(remainder)
        if year is not None:
            base = f"{base} ({year.group(1)})"

    marker = _YOUTUBE_PART_OR_EPISODE_RE.search(remainder)
    if marker is not None:
        formatted_marker = _format_youtube_marker(marker)
        # Necessarily built per call, since the marker comes from the
        # title. Runs at most once per name, not per token.
        if re.search(
            rf"\b{re.escape(formatted_marker)}\b",
            base,
            re.IGNORECASE,
        ) is None:
            trailing_year = _TRAILING_YEAR_PARENTHETICAL_RE.search(base)
            if trailing_year is None:
                base = f"{base}, {formatted_marker}"
            else:
                title = base[: trailing_year.start()].rstrip()
                base = (
                    f"{title}, {formatted_marker} "
                    f"{trailing_year.group(1)}"
                )

    if (
        _YOUTUBE_DUBBING_RE.search(remainder) is not None
        and _YOUTUBE_DUBBING_RE.search(base) is None
    ):
        base = f"{base} - English Dubbing"

    return base


@dataclass(frozen=True)
class _TitleAnchors:
    """Where the structural landmarks sit in a tokenized title.

    `year_format_index` is the token to re-render as `(YYYY)`, which is
    unset when the title already carries a parenthetical year.
    `anchor_end` is one past the last landmark: everything after it is
    release metadata, and brackets beyond it are dropped.
    """

    year_format_index: int | None
    first_year_index: int | None
    episode_index: int | None
    anchor_end: int


def _first_index(
    tokens: tuple[_Token, ...],
    predicate: Callable[[_Token], bool],
) -> int | None:
    return next(
        (index for index, token in enumerate(tokens) if predicate(token)),
        None,
    )


def _locate_title_anchors(
    value: str,
    tokens: tuple[_Token, ...],
    *,
    is_tv: bool,
) -> _TitleAnchors:
    """Find the year and episode landmarks in a tokenized title.

    A year can be written three ways -- `(2001)`, `2001`, `[2001]` --
    and which one was used decides both where the title ends and whether
    the year needs re-rendering into parentheses.
    """

    parenthetical_year_index = _first_index(
        tokens,
        lambda token: _is_parenthetical(token)
        and _is_year_text(_parenthetical_content(token)),
    )
    plain_year_index = _first_index(
        tokens,
        lambda token: not _is_parenthetical(token)
        and _is_year_text(token.text),
    )
    bracketed_year_index = _first_index(
        tokens,
        lambda token: _is_bracket(token) and _is_year_text(token.text[1:-1]),
    )

    # An upload-dated title ("... 2019 06 21") names its year outside any
    # bracket, so that reading wins over whatever the scans above found.
    upload_year_index = None if is_tv else _upload_year_index(value, tokens)
    if upload_year_index is not None:
        parenthetical_year_index = None
        plain_year_index = upload_year_index
        bracketed_year_index = None

    episode_index = _first_index(
        tokens,
        lambda token: not _is_parenthetical(token)
        and (
            _parse_episode(token.text) is not None
            or _is_decimal_episode(token.text)
        ),
    )

    if parenthetical_year_index is not None:
        # Already parenthesized, so nothing needs re-rendering.
        year_format_index = None
        first_year_index = parenthetical_year_index
    elif plain_year_index is not None and not (
        bracketed_year_index is not None
        and bracketed_year_index < plain_year_index
    ):
        year_format_index = plain_year_index
        first_year_index = plain_year_index
    else:
        year_format_index = bracketed_year_index
        first_year_index = bracketed_year_index

    anchor_end = max(
        (
            index + 1
            for index in (first_year_index, episode_index)
            if index is not None
        ),
        default=0,
    )
    return _TitleAnchors(
        year_format_index=year_format_index,
        first_year_index=first_year_index,
        episode_index=episode_index,
        anchor_end=anchor_end,
    )


def _find_seasonless_episode(
    kept: tuple[_Token, ...],
    dropped: set[int],
    *,
    default_season: int | None,
) -> tuple[int | None, int]:
    """Read a bare trailing number as an episode, for TV without `SxxEyy`.

    Returns the token index to render as an episode and the season to
    pair it with, or `(None, 1)` when the trailing number is more likely
    part of the title. Mutates `dropped` to swallow a preceding `Part` or
    `Episode` marker word.

    Only the last surviving token is considered: a number anywhere else
    reads as title text.
    """

    for candidate_index in range(len(kept) - 1, -1, -1):
        if candidate_index in dropped:
            continue
        candidate = kept[candidate_index]
        if _is_parenthetical(candidate):
            content = _parenthetical_content(candidate)
            if not (
                _is_year_text(content)
                or _is_numeric_title(content)
                or _is_structured_title_parenthetical(content)
            ):
                # A dropped parenthetical, so keep scanning past it.
                continue
        if (
            _is_bracket(candidate)
            or _is_parenthetical(candidate)
            or _SHORT_NUMBER_RE.fullmatch(candidate.text) is None
            # A leading number is the title, not an episode.
            or not any(
                index not in dropped for index in range(candidate_index)
            )
        ):
            break

        marker = (
            _token_key(kept[candidate_index - 1].text)
            if candidate_index > 0
            else ""
        )
        is_marked = marker in {"part", "episode", "ep"}
        zero_padded = len(candidate.text) > 1 and candidate.text.startswith(
            "0"
        )
        # A bare unpadded number ("Title 2") stays title text; "08" or an
        # explicit "Episode 2" is an episode.
        if not zero_padded and not is_marked:
            break

        season = 1
        if is_marked:
            dropped.add(candidate_index - 1)
            if marker in {"episode", "ep"} and default_season is not None:
                season = default_season
        return candidate_index, season
    return None, 1


def _render_title_tokens(
    kept: tuple[_Token, ...],
    dropped: set[int],
    anchors: _TitleAnchors,
    *,
    seasonless_episode_index: int | None,
    seasonless_season: int,
) -> list[tuple[int, str]]:
    """Render each surviving token, pairing it with its index in `kept`.

    The index is carried through because joining needs the original
    spacing, which is only recoverable from the token it came from.
    """

    rendered: list[tuple[int, str]] = []
    for index, token in enumerate(kept):
        if index in dropped:
            continue
        if index == anchors.year_format_index:
            year_text = (
                token.text[1:-1].strip() if _is_bracket(token) else token.text
            )
            text = f"({year_text})"
        elif _is_bracket(token):
            # Brackets past the last landmark are release metadata.
            if anchors.anchor_end and index >= anchors.anchor_end:
                continue
            text = token.text
        elif _is_parenthetical(token):
            content = _parenthetical_content(token)
            if not (
                _is_year_text(content)
                or _is_numeric_title(content)
                or _is_structured_title_parenthetical(content)
            ):
                continue
            text = token.text
        elif (episode := _parse_episode(token.text)) is not None:
            text = f"S{episode[0]:02d}E{episode[1]:02d}"
        elif index == seasonless_episode_index:
            text = f"S{seasonless_season:02d}E{int(token.text):02d}"
        else:
            text = token.text
        rendered.append((index, text))
    return rendered


def _join_title_tokens(
    value: str,
    kept: tuple[_Token, ...],
    rendered: list[tuple[int, str]],
    *,
    episode_index: int | None,
) -> str:
    """Join rendered tokens, reusing the separators from the input.

    Original spacing is preserved so a dotted title stays dotted, except
    across a gap where tokens were dropped, which becomes a space.
    """

    first_index, first_text = rendered[0]
    # A title may legitimately open with a dash; other leading punctuation
    # is release noise.
    prefix = value[: kept[first_index].start]
    leading = prefix if prefix.strip() and set(prefix.strip()) <= {"-"} else ""
    result = f"{leading}{first_text}"

    previous_index = first_index
    previous_text = first_text
    for index, text in rendered[1:]:
        gap = kept[index].gap_before if index == previous_index + 1 else " "
        if index == episode_index:
            gap = " "
        if (
            gap == "."
            and _is_dotted_acronym_component(previous_text)
            and _is_dotted_acronym_component(text)
        ):
            separator = "."
        else:
            separator = _render_gap(gap)
        result = f"{result}{separator}{text}"
        previous_index = index
        previous_text = text
    return result.strip()


def cleanup_title(
    value: str,
    *,
    is_tv: bool = False,
    default_season: int | None = None,
) -> str:
    """Normalize release metadata while preserving legitimate title text."""

    value = _prepare_youtube_title(value, is_tv=is_tv)
    value = _strip_upload_title_descriptor(value)
    tokens = _merge_decimal_episodes(_tokenize(value))
    if not tokens:
        return ""

    anchors = _locate_title_anchors(value, tokens, is_tv=is_tv)

    kept = tokens[
        : _release_cut(
            tokens,
            anchors.anchor_end,
            preserve_edition_titles=is_tv and anchors.episode_index is not None,
        )
    ]
    # A run of language names after a movie's year is upload metadata.
    if not is_tv and anchors.first_year_index is not None:
        language_end = _upload_language_run_end(
            kept,
            anchors.first_year_index + 1,
        )
        if language_end is not None:
            kept = kept[: anchors.first_year_index + 1]

    dropped = _drop_leading_release_groups(kept)
    seasonless_episode_index: int | None = None
    seasonless_season = 1
    if is_tv and anchors.episode_index is None:
        seasonless_episode_index, seasonless_season = _find_seasonless_episode(
            kept,
            dropped,
            default_season=default_season,
        )

    rendered = _render_title_tokens(
        kept,
        dropped,
        anchors,
        seasonless_episode_index=seasonless_episode_index,
        seasonless_season=seasonless_season,
    )
    if not rendered:
        return ""
    return _join_title_tokens(
        value,
        kept,
        rendered,
        episode_index=anchors.episode_index,
    )


def _strip_trailing_release_metadata(value: str) -> str:
    tokens = _tokenize(value)
    end = len(tokens)
    while end:
        matched = False
        for length in range(1, min(3, end) + 1):
            start = end - length
            key = "".join(
                _token_key(token.text) for token in tokens[start:end]
            )
            if key in _RELEASE_TAG_CATEGORIES:
                end = start
                matched = True
                break
        if matched:
            continue
        if _is_release_revision(tokens[end - 1]):
            end -= 1
            continue
        break

    return _keep_tokens(value, tokens, end)


def _find_language_suffix_relaxed(
    value: str,
) -> tuple[str, LanguageTag] | None:
    """Find a language suffix before or after removable release metadata."""

    parsed = _find_language_suffix(value)
    if parsed is not None:
        return parsed

    trimmed = _strip_trailing_release_metadata(value)
    if trimmed != value:
        parsed = _find_language_suffix(trimmed)
        if parsed is not None:
            return parsed

    cleaned = cleanup_title(value)
    if cleaned == value:
        return None
    return _find_language_suffix(cleaned)


def _video_language_suffix_is_metadata(stem: str, title: str) -> bool:
    if not stem.startswith(title):
        return False
    match = _FIRST_SEPARATED_WORD_RE.match(stem[len(title) :])
    if match is None:
        return False
    token = match.group(1)
    return token.islower() or token.isupper()


def _sanitize_lookup_title(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidFilenameError("provider title is not text")
    title = " ".join(value.split())
    title = _PROVIDER_CONTROL_RE.sub("", title)
    title = _PROVIDER_SEPARATOR_RE.sub("-", title)
    title = title.strip(" .")
    if not title or title in {".", ".."}:
        raise InvalidFilenameError("provider title has no usable characters")
    return title


def normalize_filename_details(
    filename: str,
    *,
    version_label: str | None = None,
    is_tv: bool = False,
    episode_context: EpisodeContext | None = None,
    title_lookup: Callable[[str], str | TitleMetadata] | None = None,
    lookup_reporter: Callable[[str, str], None] | None = None,
) -> NormalizedFilename | None:
    """Return a normalized filename and any provider metadata."""

    context = episode_context or EpisodeContext()
    kind = classify_media(filename)
    if kind is None:
        return None

    if version_label is not None:
        version_label = version_label.strip()
        if not version_label:
            raise ValueError("version label must not be empty")

    path = Path(filename)
    suffix = path.suffix
    stem = path.stem
    if kind is MediaKind.VIDEO and version_label is not None:
        stem = strip_version_label(stem)
    stem = _strip_upload_title_descriptor(stem)

    subtitle_version_suffix = ""
    if kind is MediaKind.SUBTITLE:
        metadata = parse_subtitle_metadata(stem)
        version_match = _VERSION_SUFFIX_RE.search(metadata.title)
        if version_match is not None:
            subtitle_version_suffix = version_match.group(0)
            metadata = MediaMetadata(
                title=metadata.title[: version_match.start()].rstrip(),
                language=metadata.language,
                flags=metadata.flags,
            )
    elif kind is MediaKind.AUDIO:
        title, language, _ = _split_metadata_suffix(stem, parse_flags=False)
        metadata = MediaMetadata(title=title, language=language)
    else:
        title, language, _ = _split_metadata_suffix(stem, parse_flags=False)
        if (
            language is not None
            and _has_identity_anchor(title)
            and _video_language_suffix_is_metadata(stem, title)
        ):
            metadata = MediaMetadata(title=title, language=None)
        else:
            metadata = MediaMetadata(title=stem, language=None)

    lookup_metadata: TitleMetadata | None = None
    if metadata.title:
        title = cleanup_title(
            metadata.title,
            is_tv=is_tv,
            default_season=context.season,
        )
        if not title:
            raise InvalidFilenameError(
                f"{filename!r} has no usable title after cleanup"
            )
        if is_tv and context.title is not None:
            fallback_title = cleanup_title(context.title, is_tv=True)
            if fallback_title and _EPISODE_PREFIX_RE.match(title):
                title = f"{fallback_title} {title}"
        if title_lookup is not None:
            if lookup_reporter is not None:
                lookup_reporter(filename, title)
            resolved = title_lookup(title)
            if isinstance(resolved, TitleMetadata):
                lookup_metadata = resolved
                title = _sanitize_lookup_title(resolved.display_title)
            else:
                title = _sanitize_lookup_title(resolved)
    else:
        title = ""

    if title and subtitle_version_suffix:
        title = f"{title}{subtitle_version_suffix}"
    if title and version_label is not None and kind is MediaKind.VIDEO:
        title = f"{title} - {version_label}"

    parts: list[str] = []
    if title:
        parts.append(title)
    if metadata.language is not None:
        parts.append(metadata.language.code)
    parts.extend(metadata.flags)

    if not parts:
        raise InvalidFilenameError(f"{filename!r} produces an empty filename")

    return NormalizedFilename(
        name=f"{'.'.join(parts)}{suffix}",
        metadata=lookup_metadata,
    )


def normalize_filename(
    filename: str,
    *,
    version_label: str | None = None,
    is_tv: bool = False,
    title_lookup: Callable[[str], str | TitleMetadata] | None = None,
) -> str | None:
    """Return a normalized filename or ``None`` for unsupported media."""

    normalized = normalize_filename_details(
        filename,
        version_label=version_label,
        is_tv=is_tv,
        title_lookup=title_lookup,
    )
    return normalized.name if normalized is not None else None


def _plannable_kind(source: Path) -> MediaKind | None:
    """Return the media kind to plan for, or ``None`` to skip the path.

    Directories, dotfiles, unrecognised extensions and extras (trailers,
    sample clips, behind-the-scenes) are all passed over. Three scans
    needed this same test.
    """

    if not source.is_file() or source.name.startswith("."):
        return None
    kind = classify_media(source.name)
    if kind is None or is_extra_media(source.name):
        return None
    return kind


def _language_only_subtitle_companions(
    selected: list[Path],
    normalized_videos: dict[Path, NormalizedFilename],
    *,
    is_tv: bool,
) -> tuple[dict[Path, NormalizedFilename], set[Path], set[Path]]:
    video_paths_by_directory: dict[Path, list[Path]] = {}
    for source in selected:
        if _plannable_kind(source) is not MediaKind.VIDEO:
            continue
        video_paths_by_directory.setdefault(source.parent, []).append(source)

    companions: dict[Path, NormalizedFilename] = {}
    ambiguous: set[Path] = set()
    mismatched: set[Path] = set()
    for source in selected:
        if (
            not source.is_file()
            or source.name.startswith(".")
            or classify_media(source.name) is not MediaKind.SUBTITLE
        ):
            continue
        metadata = parse_subtitle_metadata(source.stem)
        if metadata.language is None:
            continue
        if metadata.title and not _is_numeric_title(metadata.title):
            continue
        parent = source.parent
        video_directory = (
            parent.parent
            if parent.name.casefold() in {"subs", "subtitles"}
            else parent
        )
        candidates = video_paths_by_directory.get(video_directory, [])
        if len(candidates) != 1:
            ambiguous.add(source)
            continue
        normalized_video = normalized_videos.get(candidates[0])
        if normalized_video is None:
            ambiguous.add(source)
            continue
        video_stem = Path(normalized_video.name).stem
        companion_parts = [metadata.language.code, *metadata.flags]
        if metadata.title:
            if is_tv:
                episode = next(
                    (
                        parsed
                        for token in _tokenize(video_stem)
                        if (parsed := _parse_episode(token.text)) is not None
                    ),
                    None,
                )
                if episode is None or int(metadata.title) != episode[1]:
                    mismatched.add(source)
                    continue
            else:
                companion_parts.append(metadata.title)
        companion_stem = ".".join(companion_parts)
        companions[source] = NormalizedFilename(
            name=f"{video_stem}.{companion_stem}{source.suffix}",
            metadata=normalized_video.metadata,
        )
    return companions, ambiguous, mismatched


@dataclass(frozen=True)
class _Normalizer:
    """The normalization settings for one ``build_rename_plan`` call.

    Normalization happens twice -- once up front to resolve videos, so a
    language-only subtitle can be matched to its sibling, and once per
    source -- and both calls passed the same five settings.
    """

    labeler: Callable[[Path], str] | None
    title_lookup: Callable[[str], str | TitleMetadata] | None
    lookup_reporter: Callable[[str, str], None] | None
    context_fallback: Callable[[Path], EpisodeContext] | None
    is_tv: bool

    def __call__(
        self,
        source: Path,
        *,
        label: bool = True,
    ) -> NormalizedFilename | None:
        """Normalize one source name. ``label`` is off for non-videos."""

        return normalize_filename_details(
            source.name,
            version_label=(
                self.labeler(source)
                if label and self.labeler is not None
                else None
            ),
            is_tv=self.is_tv,
            episode_context=(
                self.context_fallback(source)
                if self.context_fallback is not None
                else None
            ),
            title_lookup=self.title_lookup,
            lookup_reporter=self.lookup_reporter,
        )


def _selected_sources(
    directory: Path,
    sources: Iterable[Path] | None,
) -> list[Path]:
    """List the paths to plan, in a stable order.

    An explicit selection can span directories, so it sorts by parent
    first to keep sibling files adjacent.
    """

    if sources is None:
        return sorted(directory.iterdir(), key=lambda path: path.name)
    return sorted(sources, key=lambda path: (str(path.parent), path.name))


def _normalize_videos(
    selected: list[Path],
    normalizer: _Normalizer,
) -> tuple[dict[Path, NormalizedFilename], dict[Path, str], dict[Path, str]]:
    """Normalize the videos up front, keeping failures and skips aside.

    Subtitle companion matching needs every video's episode number
    before any single source can be planned. Failures and skips are held
    rather than raised so they surface in source order with everything
    else.
    """

    normalized_videos: dict[Path, NormalizedFilename] = {}
    errors: dict[Path, str] = {}
    skipped: dict[Path, str] = {}
    for source in selected:
        if _plannable_kind(source) is not MediaKind.VIDEO:
            continue
        try:
            normalized = normalizer(source)
        except (InvalidFilenameError, MediaProbeError) as error:
            errors[source] = str(error)
            continue
        except SourceSkipped as skip:
            skipped[source] = _skip_message(source, skip)
            continue
        if normalized is not None:
            normalized_videos[source] = normalized
    return normalized_videos, errors, skipped


def _skip_message(source: Path, skip: SourceSkipped) -> str:
    return f"{source.name!r} left as is: {skip}"


def _normalized_for_source(
    source: Path,
    kind: MediaKind,
    *,
    normalizer: _Normalizer,
    normalized_videos: dict[Path, NormalizedFilename],
    companions: tuple[dict[Path, NormalizedFilename], set[Path], set[Path]],
) -> NormalizedFilename | None:
    """Pick the normalized name for one source.

    A language-only subtitle ("Title.en.srt") carries no episode number
    of its own and takes its sibling video's, which is why the companion
    resolution overrides the normalizer here.
    """

    overrides, ambiguous, mismatched = companions
    override = overrides.get(source)
    if override is not None:
        return override
    if source in mismatched:
        raise InvalidFilenameError(
            f"{source.name!r} does not match the sibling episode number"
        )
    if source in ambiguous:
        raise InvalidFilenameError(
            f"{source.name!r} has no unique sibling video for a "
            "language-only subtitle"
        )
    normalized = normalized_videos.get(source)
    if normalized is not None:
        return normalized
    return normalizer(source, label=kind is MediaKind.VIDEO)


def _plan_destination(
    planned: Path | PlannedDestination,
    *,
    directory: Path,
    portable_names: bool,
    directory_candidates: dict[str, RenameOperation],
) -> Path:
    """Resolve a planned destination, collecting any directory renames.

    Directory renames are shared -- every episode of a season names the
    same season folder -- so they accumulate keyed by source, and two
    sources disagreeing about one folder is an error.
    """

    if not isinstance(planned, PlannedDestination):
        return _portable_path(planned, directory, portable_names)

    for directory_operation in planned.directory_operations:
        operation = RenameOperation(
            source=directory_operation.source,
            destination=_portable_path(
                directory_operation.destination,
                directory,
                portable_names,
            ),
        )
        previous = directory_candidates.get(str(operation.source))
        if (
            previous is not None
            and previous.destination != operation.destination
        ):
            raise InvalidFilenameError(
                f"conflicting directory renames for {operation.source.name!r}"
            )
        directory_candidates[str(operation.source)] = operation
    return _portable_path(planned.path, directory, portable_names)


def _validate_directory_operations(
    directory_candidates: dict[str, RenameOperation],
    errors: list[str],
) -> list[RenameOperation]:
    """Keep the directory renames that can actually be carried out.

    Appends to ``errors`` for a vanished source, an occupied
    destination, or two folders mapping onto one name.
    """

    keys: dict[str, RenameOperation] = {}
    operations: list[RenameOperation] = []
    for operation in directory_candidates.values():
        if not operation.source.is_dir():
            errors.append(
                f"directory source does not exist: {operation.source.name!r}"
            )
            continue
        if operation.source == operation.destination:
            continue
        if operation.destination.exists() or operation.destination.is_symlink():
            errors.append(
                f"{operation.source.name!r} would overwrite existing "
                f"{operation.destination.name!r}"
            )
            continue
        key = str(operation.destination).casefold()
        previous = keys.get(key)
        if previous is not None:
            errors.append(
                f"{operation.source.name!r} and {previous.source.name!r} "
                f"both map to {operation.destination.name!r}"
            )
            continue
        keys[key] = operation
        operations.append(operation)
    return operations


def build_rename_plan(
    directory: Path,
    *,
    labeler: Callable[[Path], str] | None = None,
    is_tv: bool = False,
    title_lookup: Callable[[str], str | TitleMetadata] | None = None,
    lookup_reporter: Callable[[str, str], None] | None = None,
    context_fallback: Callable[[Path], EpisodeContext] | None = None,
    sources: Iterable[Path] | None = None,
    destination_builder: (
        Callable[[Path, str, TitleMetadata | None], Path | PlannedDestination]
        | None
    ) = None,
    portable_names: bool = False,
) -> RenamePlan:
    """Validate selected renames before anything is moved."""

    normalizer = _Normalizer(
        labeler=labeler,
        title_lookup=title_lookup,
        lookup_reporter=lookup_reporter,
        context_fallback=context_fallback,
        is_tv=is_tv,
    )
    selected = _selected_sources(directory, sources)
    normalized_videos, normalization_errors, video_skips = _normalize_videos(
        selected,
        normalizer,
    )
    companions = _language_only_subtitle_companions(
        selected,
        normalized_videos,
        is_tv=is_tv,
    )

    candidates: list[RenameOperation] = []
    errors: list[str] = []
    skipped: list[str] = []
    destinations: dict[str, Path] = {}
    directory_candidates: dict[str, RenameOperation] = {}

    for source in selected:
        kind = _plannable_kind(source)
        if kind is None:
            continue
        if source in normalization_errors:
            errors.append(normalization_errors[source])
            continue
        if source in video_skips:
            skipped.append(video_skips[source])
            continue

        try:
            normalized = _normalized_for_source(
                source,
                kind,
                normalizer=normalizer,
                normalized_videos=normalized_videos,
                companions=companions,
            )
            if normalized is None:
                continue
            destination = _plan_destination(
                destination_builder(
                    source,
                    normalized.name,
                    normalized.metadata,
                )
                if destination_builder is not None
                else source.with_name(normalized.name),
                directory=directory,
                portable_names=portable_names,
                directory_candidates=directory_candidates,
            )
        except (InvalidFilenameError, MediaProbeError) as error:
            errors.append(str(error))
            continue
        except SourceSkipped as skip:
            skipped.append(_skip_message(source, skip))
            continue

        # Compared as text: PurePath equality folds case on Windows, so
        # a case-only rename would be dismissed as a no-op there and the
        # capitalisation would never be corrected.
        if str(destination) == str(source):
            continue
        if (
            destination.exists() or destination.is_symlink()
        ) and not is_case_only_rename(source, destination):
            errors.append(
                f"{source.name!r} would overwrite existing "
                f"{destination.name!r}"
            )
            continue
        key = str(destination).casefold()
        previous = destinations.get(key)
        if previous is not None:
            errors.append(
                f"{source.name!r} and {previous.name!r} both map to "
                f"{destination.name!r}"
            )
            continue
        destinations[key] = source
        candidates.append(
            RenameOperation(source=source, destination=destination)
        )

    directory_operations = _validate_directory_operations(
        directory_candidates,
        errors,
    )
    if errors:
        return RenamePlan(
            operations=(),
            errors=tuple(errors),
            directory_operations=(),
            skipped=tuple(skipped),
        )
    return RenamePlan(
        operations=tuple(candidates),
        errors=(),
        directory_operations=tuple(directory_operations),
        skipped=tuple(skipped),
    )
def portable_name_component(component: str) -> str:
    """Rewrite one path component so Windows and SMB can store it.

    The literal title is the correct name and stays the default on
    POSIX: ``Avengers: Endgame`` is exactly what the film is called, and
    ext4, APFS and ZFS store it happily. Win32 refuses ``: * ? " < > |``
    in any path, drops trailing dots and spaces, and reserves a handful
    of device names, so a library meant to be read from Windows -- or
    over SMB, where the restriction is the client's rather than the
    server's -- needs them rewritten.

    That makes this a policy the caller chooses rather than something to
    detect: the constraint belongs to whoever reads the library, which
    the filesystem underneath cannot report. Substitutions favour
    legibility over reversibility, since the provider identifier in the
    folder name is what identifies the title.
    """

    text = component
    for character, replacement in _PORTABLE_SUBSTITUTIONS.items():
        text = text.replace(character, replacement)
    if text != component:
        # Collapse only when a substitution ran, so an untouched name is
        # never reformatted as a side effect.
        text = " ".join(text.split())

    # Windows silently discards trailing dots and spaces, so the planned
    # name would differ from the name actually stored.
    trimmed = text.rstrip(". ")
    if trimmed:
        text = trimmed

    stem, dot, rest = text.partition(".")
    if stem.casefold() in _WINDOWS_RESERVED_NAMES:
        text = f"{stem}_{dot}{rest}"
    return text


def _portable_path(path: Path, root: Path, enabled: bool) -> Path:
    """Apply portable naming to the components below ``root``.

    Only the parts this tool chose are rewritten; the directory the user
    pointed at is left exactly as given, since it already exists.
    """

    if not enabled:
        return path
    try:
        relative = path.relative_to(root)
    except ValueError:
        return path.with_name(portable_name_component(path.name))
    if not relative.parts:
        return path
    return root.joinpath(
        *(portable_name_component(part) for part in relative.parts)
    )


def is_case_only_rename(source: Path, destination: Path) -> bool:
    """Whether ``destination`` is ``source`` spelled with other case.

    On a case-insensitive filesystem -- APFS and NTFS by default --
    ``Film (2020).mkv`` resolves to the same file as
    ``FILM (2020).mkv``, so testing ``destination.exists()`` reports the
    source as conflicting with itself. Because any validation error
    discards the entire plan, one capitalised filename stopped a whole
    run from renaming anything.

    Both conditions are required. The spellings must differ only by
    case, and they must be the same file, so a genuinely different
    ``Film (2020).mkv`` on a case-sensitive filesystem is still treated
    as a conflict rather than silently replaced.
    """

    if str(source) == str(destination):
        return False
    if str(source).casefold() != str(destination).casefold():
        return False
    try:
        return source.samefile(destination)
    except OSError:
        return False


def _create_parent_directories(directory: Path) -> list[Path]:
    """Create the missing parents of ``directory`` and return them.

    Returned rather than appended to a caller-supplied list: rollback
    needs to know exactly which directories this call made, and an
    out-parameter made that an invisible side effect.
    """

    missing: list[Path] = []
    current = directory
    while not current.exists():
        missing.append(current)
        if current == current.parent:
            break
        current = current.parent
    created: list[Path] = []
    for candidate in reversed(missing):
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        created.append(candidate)
    return created


def execute_rename_plan(
    plan: RenamePlan,
    *,
    create_parents: bool = False,
) -> RenameExecution:
    """Execute a validated plan, stopping on the first filesystem failure.

    Returns the operations completed and any parent directories created,
    so a caller can undo both. On failure the same two are carried by
    ``RenameExecutionError``.
    """

    if plan.errors:
        raise ValueError("cannot execute a plan containing validation errors")
    if plan.directory_operations:
        raise ValueError(
            "directory operations require an organization executor"
        )

    completed: list[RenameOperation] = []
    created: list[Path] = []
    try:
        for operation in plan.operations:
            case_only = is_case_only_rename(
                operation.source,
                operation.destination,
            )
            if (
                operation.destination.exists()
                or operation.destination.is_symlink()
            ) and not case_only:
                raise RenameExecutionError(
                    f"refusing to overwrite {operation.destination.name!r}",
                    completed,
                    created_directories=created,
                )
            try:
                if create_parents:
                    created.extend(
                        _create_parent_directories(
                            operation.destination.parent,
                        )
                    )
                if case_only:
                    # The destination resolves to this very file, so
                    # rename() would refuse it as already existing on
                    # Windows. Replacing a file with itself is harmless
                    # and is what corrects the stored capitalisation.
                    os.replace(operation.source, operation.destination)
                else:
                    operation.source.rename(operation.destination)
            except OSError as error:
                raise RenameExecutionError(
                    f"failed to rename {operation.source.name!r}: {error}",
                    completed,
                    created_directories=created,
                ) from error
            completed.append(operation)
    except KeyboardInterrupt as error:
        raise RenameExecutionError(
            "rename interrupted",
            completed,
            created_directories=created,
        ) from error

    return RenameExecution(
        completed=tuple(completed),
        created_directories=tuple(created),
    )
