# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Discover, normalize, and embed external subtitle tracks."""

from __future__ import annotations

import html
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from charset_normalizer import from_bytes

from . import debugging
from .ffmpeg import (
    ffmpeg_command_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
)
from .naming import (
    SUBTITLE_EXTENSIONS,
    LanguageTag,
    MediaKind,
    MediaProbeError,
    classify_media,
    is_extra_media,
    parse_subtitle_metadata,
    resolve_language,
)
from .probe import (
    MediaInfo,
    StreamInfo,
    probe_media,
)
from .staging import (
    copied_stream_difference,
    discard_temporary_output,
    temporary_output_path,
)

_VIDEO_CONTAINERS = frozenset({".avi", ".m4v", ".mkv", ".mp4"})
_CONTAINER_CHOICES = frozenset({"m4v", "mkv", "mp4"})
_FFMPEG_TIMEOUT_SECONDS = 3600
_SUBTITLE_DIRECTORIES = frozenset({"subs", "subtitles"})
_SUBTITLE_SUFFIXES = SUBTITLE_EXTENSIONS | frozenset({".idx"})
_TEXT_CODECS = frozenset(
    {"ass", "microdvd", "sami", "ssa", "subrip", "webvtt"}
)
_IMAGE_CODECS = frozenset(
    {
        "dvb_subtitle",
        "dvd_subtitle",
        "hdmv_pgs_subtitle",
        "xsub",
    }
)
_ENCODING_PREFERENCE = (
    "utf_8",
    "cp1252",
    "iso8859_1",
    "cp1250",
    "cp1251",
    "cp1253",
    "cp1255",
    "cp1256",
    "cp1257",
    "shift_jis",
    "cp932",
    "euc_jp",
    "euc_kr",
    "gb18030",
    "big5",
)
_IGNORED_PIECES = frozenset(
    {
        "compat",
        "directorscut",
        "extended",
        "full",
        "limited",
        "mono",
        "native",
        "proper",
        "remastered",
        "repack",
        "rtl",
        "songs",
        "signs",
        "title",
        "titles",
        "theatrical",
        "uncut",
    }
)
_VERSION_RE = re.compile(r"v\d+", re.IGNORECASE)
_RESOLUTION_RE = re.compile(r"\d{3,4}[pi]", re.IGNORECASE)
_VERSION_LABEL_RE = re.compile(
    r"\s+-\s+\d+[pi](?:\s+\d+(?:\.\d+)*ch\+?)?\s*$",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(r"[\s._()\[\]-]+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(
    r"(?i)(?:"
    r"(?:https?://|www\.)\S+"
    r"|(?:[\w-]+\.)+(?:com|net|org|mx|se|to|cat|sbs)(?:/\S*)?"
    r")"
)
_RELEASE_NAME_RE = re.compile(
    r"(?i)^.*(?:19|20)\d{2}"
    r"(?:[.\s_-]+(?:repack|proper))*"
    r"[.\s_-]+(?:480p|576p|720p|1080p|2160p|bluray|blu-ray|brrip|"
    r"web-dl|webrip|x264|x265|h264|h265|hevc)"
    r".*$"
)
_CREDIT_PREFIX_RE = re.compile(
    r"(?ix)^(?:"
    r"subtitles?\s+(?:by|from|made\s+by|created\s+by|provided\s+by)\b|"
    r"subtitles?\s*[:\-]\s*|"
    r"subtitling\s+by\b|"
    r"(?:re-?)?encoded\s+by\b|"
    r"ripped\s+by\b|uploaded\s+by\b|"
    r"(?:transcribed|translated)\s+by\b|"
    r"translation\s+by\b|adapted\s+by\b|"
    r"(?:sync(?:ed|hroniz(?:ed|ation))?)\s+by\b|"
    r"subtitles\s+synced\s+by\b|"
    r"traducere\s+si\s+adaptare\s*:|"
    r"(?:transcription|transcripts?|traduction|traducere|adaptare|"
    r"adaptation|synchro|synch|sync|relucture)\s+by\b|"
    r"(?:transcription|transcripts?|traduction|traducere|adaptare|"
    r"adaptation|synchro|synch|sync|relucture)\s*[:\-]\s*"
    r")"
)
_BRAND_RE = re.compile(
    r"(?i)(?:"
    r"opensubtitles|anoxmous|thepiratebay|yts\.mx|yify|shaanig|"
    r"tvsubtitles|iptv\.cat|psarips|allsubs|darkdream|crazy4tv|kotuwa|"
    r"dr\.xj|filthyrichfutures|elder_man|elderman|highcode|"
    r"red\s+bee\s+media|zen_bud"
    r")(?:\.(?:com|net|org|mx|se|to|cat|sbs))?[.!]?"
)
_SRT_TIMING_RE = re.compile(
    r"^\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{3}"
)
_VTT_TIMING_RE = re.compile(
    r"^\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s*-->\s*"
    r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}"
)
_ASS_DIALOGUE_RE = re.compile(r"^(Dialogue:\s*)(.*)$", re.IGNORECASE)
_ASS_FORMAT_RE = re.compile(r"^Format:\s*(.*)$", re.IGNORECASE)
_SMI_SYNC_RE = re.compile(
    r"(<sync\b[^>]*>)(.*?)(?=<sync\b|</body>|\Z)",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class _CleanupRule:
    """One direct or credit-continuation subtitle cleanup rule."""

    pattern: re.Pattern[str]
    direct: bool = True
    continuation: bool = False
    full_line: bool = False
    max_length: int | None = None

    def matches(self, plain: str, *, continuation: bool) -> bool:
        if continuation:
            if not self.continuation:
                return False
        elif not self.direct:
            return False
        if self.max_length is not None and len(plain) > self.max_length:
            return False
        if self.full_line:
            return self.pattern.fullmatch(plain) is not None
        return self.pattern.search(plain) is not None


_CLEANUP_RULES = (
    _CleanupRule(re.compile(r"(?i)^advertise your product or brand here")),
    _CleanupRule(re.compile(r"(?i)^downloaded from(?:\s+www\..*)?$")),
    _CleanupRule(re.compile(r"(?i)^official yify movies site")),
    _CleanupRule(re.compile(r"(?i)^please rate this subtitle")),
    _CleanupRule(re.compile(r"(?i)^support us and become vip member")),
    _CleanupRule(re.compile(r"(?i)^watching movies won['’]t make you rich")),
    _CleanupRule(re.compile(r"(?i)^watch movies,")),
    _CleanupRule(re.compile(r"(?i)^for best iptv")),
    _CleanupRule(_CREDIT_PREFIX_RE),
    _CleanupRule(_EMAIL_RE, continuation=True, full_line=True),
    _CleanupRule(_BRAND_RE, continuation=True, full_line=True),
    _CleanupRule(_RELEASE_NAME_RE, continuation=True, full_line=True),
    _CleanupRule(_URL_RE, continuation=True, full_line=True),
    _CleanupRule(
        re.compile(r"[A-Z][\w.'’-]*(?:[ ,]+[A-Z][\w.'’-]*){1,3}"),
        direct=False,
        continuation=True,
        full_line=True,
        max_length=60,
    ),
)


class SubtitleError(ValueError):
    """Raised when a subtitle embedding plan cannot be built safely."""


class SubtitleExecutionError(OSError):
    """Raised when a validated subtitle plan fails during execution."""

    def __init__(
        self,
        message: str,
        *,
        completed: Iterable[Path] = (),
        backup_dir: Path | None = None,
        command: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.completed = tuple(completed)
        self.backup_dir = backup_dir
        self.command = tuple(command)


@dataclass(frozen=True)
class SubtitleCandidate:
    """A discovered external subtitle before stream probing."""

    path: Path
    index_path: Path | None
    language: LanguageTag | None
    flags: tuple[str, ...]


@dataclass(frozen=True)
class SubtitleSource:
    """A probed external subtitle track or VobSub pair."""

    path: Path
    index_path: Path | None
    language: LanguageTag | None
    flags: tuple[str, ...]
    codec_name: str
    stream_count: int
    is_image: bool
    stream_languages: tuple[LanguageTag | None, ...] = ()


@dataclass(frozen=True)
class PreparedSubtitleSource:
    """A subtitle source using a staged path for text preprocessing."""

    source: SubtitleSource
    input_path: Path


@dataclass(frozen=True)
class EmbedOptions:
    """CLI options controlling subtitle embedding."""

    container: str | None = None
    force: bool = False
    no_default: bool = False
    default_language: str = "eng"
    strict_directory_matches: bool = True
    keep_backup: bool = True


@dataclass(frozen=True)
class EmbedPlan:
    """A fully validated subtitle embedding plan."""

    video: Path
    output: Path
    output_container: str
    options: EmbedOptions
    default_language: LanguageTag | None
    sources: tuple[SubtitleSource, ...]
    existing_subtitle_count: int
    default_source_index: int | None
    existing_subtitle_codecs: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    primary_video_codec: str | None = None
    primary_video_output_index: int = 0


@dataclass(frozen=True)
class EmbedResult:
    """Completed subtitle embedding details."""

    output: Path
    backup_dir: Path
    completed: tuple[Path, ...]
    command: tuple[str, ...]


def _strip_version_label(stem: str) -> str:
    match = _VERSION_LABEL_RE.search(stem)
    return stem[: match.start()] if match is not None else stem


def _resolve_language_candidate(value: str) -> LanguageTag | None:
    return resolve_language(value)


def _extract_language_from_parts(
    parts: Sequence[str],
) -> tuple[LanguageTag, int, int] | None:
    best: tuple[LanguageTag, int, int] | None = None
    best_length = 0
    for start in range(len(parts) - 1, -1, -1):
        for end in range(min(len(parts), start + 4), start, -1):
            joined_hyphen = "-".join(parts[start:end])
            language = _resolve_language_candidate(joined_hyphen)
            if language is None:
                joined_space = " ".join(parts[start:end])
                if joined_space != joined_hyphen:
                    language = _resolve_language_candidate(joined_space)
            if language is None:
                continue
            length = end - start
            if length > best_length:
                best = language, start, end
                best_length = length
    return best


def _is_ignored_piece(value: str) -> bool:
    lowered = value.casefold()
    return (
        lowered in _IGNORED_PIECES
        or _VERSION_RE.fullmatch(value) is not None
        or _RESOLUTION_RE.fullmatch(value) is not None
    )


def _is_track_discriminator(parts: Sequence[str]) -> bool:
    if not parts:
        return False
    value = parts[-1]
    if len(value) > 3 or not value.isdecimal():
        return False
    parsed = _extract_language_from_parts(parts)
    return parsed is not None and parsed[2] != len(parts)


def _parse_subtitle_pieces(
    pieces: Sequence[str],
    *,
    strict: bool,
) -> tuple[LanguageTag | None, tuple[str, ...]] | None:
    remaining = list(pieces)
    flags: set[str] = set()

    while remaining:
        key = remaining[-1].casefold()
        if key == "hi":
            if _extract_language_from_parts(remaining[:-1]) is not None:
                flags.add("sdh")
                remaining.pop()
                continue
            break
        if key in {"sdh", "cc"}:
            flags.add("sdh")
            remaining.pop()
            continue
        if key in {"forced", "foreign"}:
            flags.add("forced")
            remaining.pop()
            continue
        if key == "default":
            flags.add("default")
            remaining.pop()
            continue
        if _is_track_discriminator(remaining):
            remaining.pop()
            continue
        if _is_ignored_piece(remaining[-1]):
            remaining.pop()
            continue
        break

    parsed = _extract_language_from_parts(remaining)
    if parsed is None:
        if strict and any(not _is_ignored_piece(part) for part in remaining):
            return None
        return None, tuple(sorted(flags))

    language, start, end = parsed
    if strict:
        if any(not _is_ignored_piece(part) for part in remaining[:start]):
            return None
        if any(not _is_ignored_piece(part) for part in remaining[end:]):
            return None
    return language, tuple(sorted(flags))


def _pieces(value: str) -> list[str]:
    return [part for part in _SPLIT_RE.split(value) if part]


def _subtitle_candidate(
    path: Path,
    *,
    index_path: Path | None,
    stem_value: str,
    strict: bool,
) -> SubtitleCandidate | None:
    parsed = _parse_subtitle_pieces(_pieces(stem_value), strict=strict)
    if parsed is None:
        return None
    language, flags = parsed
    return SubtitleCandidate(
        path=path,
        index_path=index_path,
        language=language,
        flags=flags,
    )


def _directory_entries(directory: Path) -> dict[str, Path]:
    return {
        entry.name.casefold(): entry
        for entry in directory.iterdir()
        if entry.is_file() and not entry.is_symlink()
    }


def _index_for_subtitle(path: Path, entries: dict[str, Path]) -> Path | None:
    if path.suffix.casefold() != ".sub":
        return None
    return entries.get(path.with_suffix(".idx").name.casefold())


def _matched_video_base(
    stem: str,
    bases: set[str],
) -> str | None:
    for base in sorted(bases, key=len, reverse=True):
        if stem.casefold() == base.casefold():
            return base
        prefix = stem[: len(base)]
        remainder = stem[len(base) :]
        if (
            prefix.casefold() == base.casefold()
            and remainder
            and remainder[0] in " ._-"
        ):
            return base
    return None


def _has_primary_sibling_video(video: Path) -> bool:
    resolved_video = video.resolve()
    for entry in video.parent.iterdir():
        if (
            entry.is_symlink()
            or not entry.is_file()
            or classify_media(entry.name) is not MediaKind.VIDEO
            or is_extra_media(entry.name)
        ):
            continue
        if entry.resolve() != resolved_video:
            return True
    return False


def discover_subtitles(
    video: str | Path,
    *,
    default_language: LanguageTag,
    strict_directories: bool = True,
) -> tuple[tuple[SubtitleCandidate, ...], tuple[str, ...]]:
    """Find external subtitles associated with ``video`` without recursion.

    In strict directory mode, subtitle directories only contribute files whose
    names match the video base or contain no title text.
    """

    video_path = Path(video)
    directory = video_path.parent
    entries = _directory_entries(directory)
    bases = {video_path.stem, _strip_version_label(video_path.stem)}
    candidates: list[SubtitleCandidate] = []
    warnings: list[str] = []
    has_primary_sibling = _has_primary_sibling_video(video_path)

    for entry in entries.values():
        suffix = entry.suffix.casefold()
        if suffix not in _SUBTITLE_SUFFIXES or suffix == ".idx":
            continue

        matched_base = _matched_video_base(entry.stem, bases)
        if matched_base is None:
            continue

        if entry.stem.casefold() == matched_base.casefold():
            candidate = SubtitleCandidate(
                path=entry,
                index_path=_index_for_subtitle(entry, entries),
                language=None,
                flags=(),
            )
        else:
            candidate = _subtitle_candidate(
                entry,
                index_path=_index_for_subtitle(entry, entries),
                stem_value=entry.stem[len(matched_base) :].lstrip(" ._-"),
                strict=True,
            )
        if candidate is not None:
            candidates.append(candidate)

    for child in directory.iterdir():
        if (
            child.is_symlink()
            or not child.is_dir()
            or child.name.casefold() not in _SUBTITLE_DIRECTORIES
        ):
            continue
        child_entries = _directory_entries(child)
        for entry in child_entries.values():
            suffix = entry.suffix.casefold()
            if suffix not in _SUBTITLE_SUFFIXES or suffix == ".idx":
                continue
            if strict_directories:
                matched_base = _matched_video_base(entry.stem, bases)
                if matched_base is None:
                    metadata = parse_subtitle_metadata(entry.stem)
                    if (
                        has_primary_sibling
                        or metadata.title
                        or metadata.language is None
                    ):
                        continue
                    candidate = SubtitleCandidate(
                        path=entry,
                        index_path=_index_for_subtitle(entry, child_entries),
                        language=metadata.language,
                        flags=metadata.flags,
                    )
                elif entry.stem.casefold() == matched_base.casefold():
                    candidate = SubtitleCandidate(
                        path=entry,
                        index_path=_index_for_subtitle(entry, child_entries),
                        language=None,
                        flags=(),
                    )
                else:
                    candidate = _subtitle_candidate(
                        entry,
                        index_path=_index_for_subtitle(entry, child_entries),
                        stem_value=entry.stem[len(matched_base) :].lstrip(
                            " ._-"
                        ),
                        strict=True,
                    )
            else:
                candidate = _subtitle_candidate(
                    entry,
                    index_path=_index_for_subtitle(entry, child_entries),
                    stem_value=entry.stem,
                    strict=False,
                )
            if candidate is not None:
                candidates.append(candidate)

    unique: dict[Path, SubtitleCandidate] = {}
    for candidate in candidates:
        resolved = candidate.path.resolve()
        unique.setdefault(resolved, candidate)

    ordered = tuple(
        sorted(
            unique.values(),
            key=lambda item: (
                str(item.path.parent.relative_to(directory)).casefold(),
                item.path.name.casefold(),
            ),
        )
    )
    normalized: list[SubtitleCandidate] = []
    for candidate in ordered:
        if candidate.language is None and candidate.index_path is not None:
            normalized.append(candidate)
            continue
        language = candidate.language or default_language
        if candidate.language is None:
            warnings.append(
                f"could not determine language for {candidate.path.name!r}; "
                f"using {language.code}"
            )
        normalized.append(
            replace(candidate, language=language)
        )
    return tuple(normalized), tuple(warnings)


def _subtitle_streams(info: MediaInfo) -> list[StreamInfo]:
    return [
        stream
        for stream in info.streams
        if stream.codec_type.casefold() == "subtitle"
    ]


def _probe_subtitle(candidate: SubtitleCandidate) -> SubtitleSource:
    probe_path = candidate.index_path or candidate.path
    info = probe_media(probe_path)
    streams = _subtitle_streams(info)
    if not streams:
        raise SubtitleError(
            f"{candidate.path.name!r} has no subtitle streams"
        )

    codecs = {stream.codec_name or "" for stream in streams}
    if len(codecs) != 1:
        raise SubtitleError(
            f"{candidate.path.name!r} contains mixed subtitle codecs"
        )
    codec = next(iter(codecs))
    is_image = codec in _IMAGE_CODECS
    if candidate.index_path is not None:
        is_image = True
    elif candidate.path.suffix.casefold() in {".idx", ".sup"}:
        is_image = True

    if not is_image and codec not in _TEXT_CODECS:
        raise SubtitleError(
            f"{candidate.path.name!r} uses unsupported subtitle codec {codec!r}"
        )
    if (
        candidate.path.suffix.casefold() == ".sub"
        and candidate.index_path is None
        and is_image
    ):
        raise SubtitleError(
            f"{candidate.path.name!r} is a VobSub stream without a matching .idx"
        )

    return SubtitleSource(
        path=candidate.path,
        index_path=candidate.index_path,
        language=candidate.language,
        flags=candidate.flags,
        codec_name=codec,
        stream_count=len(streams),
        is_image=is_image,
        stream_languages=tuple(
            resolve_language(stream.language) if stream.language else None
            for stream in streams
        ),
    )


def _language_matches(left: LanguageTag | None, right: LanguageTag) -> bool:
    if left is None:
        return False
    if left.alpha_2 and right.alpha_2:
        return left.alpha_2.casefold() == right.alpha_2.casefold()
    if left.alpha_3 and right.alpha_3:
        return left.alpha_3.casefold() == right.alpha_3.casefold()
    return left.code.casefold() == right.code.casefold()


def _effective_stream_language(
    source: SubtitleSource,
    stream_index: int,
) -> LanguageTag | None:
    if stream_index < len(source.stream_languages):
        language = source.stream_languages[stream_index]
        if language is not None:
            return language
    return source.language


def _default_stream_index(
    source: SubtitleSource,
    default_language: LanguageTag | None,
) -> int:
    if default_language is not None:
        for stream_index in range(source.stream_count):
            if _language_matches(
                _effective_stream_language(source, stream_index),
                default_language,
            ):
                return stream_index
    return 0


def _choose_default_source(
    sources: Sequence[SubtitleSource],
    default_language: LanguageTag,
    *,
    no_default: bool,
) -> tuple[int | None, tuple[str, ...]]:
    if no_default or not sources:
        return None, ()

    explicit = [
        index
        for index, source in enumerate(sources)
        if "default" in source.flags
    ]
    if len(explicit) > 1:
        names = ", ".join(sources[index].path.name for index in explicit)
        return None, (f"multiple subtitles request default status: {names}",)
    if explicit:
        return explicit[0], ()

    eligible = [
        index
        for index, source in enumerate(sources)
        if any(
            _language_matches(
                _effective_stream_language(source, stream_index),
                default_language,
            )
            for stream_index in range(source.stream_count)
        )
        and "forced" not in source.flags
        and "sdh" not in source.flags
    ]
    return (eligible[-1] if eligible else None), ()


def _is_text_codec_supported_for_mp4(codec: str) -> bool:
    return codec in {"mov_text"}


def _requested_output_container(options: EmbedOptions) -> str:
    requested = (options.container or "").casefold().lstrip(".")
    if requested and requested not in _CONTAINER_CHOICES:
        raise SubtitleError(f"unsupported output container {requested!r}")
    return requested


def _output_container(
    video: Path,
    options: EmbedOptions,
    sources: Sequence[SubtitleSource],
) -> str:
    requested = _requested_output_container(options)
    if not requested:
        requested = video.suffix.casefold().lstrip(".")
        if requested == "avi":
            requested = "mkv"
    if any(source.is_image for source in sources):
        requested = "mkv"
    return f".{requested}"


def _embeds_nothing(
    video_path: Path,
    options: EmbedOptions,
    default_language: LanguageTag | None,
    *,
    warnings: Iterable[str] = (),
    errors: Iterable[str] = (),
) -> EmbedPlan:
    """Build a plan that embeds nothing, leaving the video untouched.

    Planning gives up early in four places -- unusable input, an
    unscannable subtitle directory, nothing found to embed, and a failed
    probe -- and each built this same record, differing only in the
    warnings and errors carried out.
    """

    return EmbedPlan(
        video=video_path,
        output=video_path,
        output_container=video_path.suffix.casefold(),
        options=options,
        default_language=default_language,
        sources=(),
        existing_subtitle_count=0,
        default_source_index=None,
        warnings=tuple(warnings),
        errors=tuple(errors),
    )


def _embed_input_errors(video_path: Path, options: EmbedOptions) -> list[str]:
    """Report everything wrong with the inputs before any probing.

    All of it is checked up front so one run reports every problem,
    rather than making the user fix them one at a time.
    """

    errors: list[str] = []
    if not video_path.is_file():
        errors.append(f"input video does not exist: {video_path}")
    if video_path.suffix.casefold() not in _VIDEO_CONTAINERS:
        errors.append(f"unsupported input container: {video_path.suffix!r}")
    try:
        _requested_output_container(options)
    except SubtitleError as error:
        errors.append(str(error))
    return errors


def _probe_subtitle_sources(
    candidates: Sequence[SubtitleCandidate],
    default_language: LanguageTag,
    warnings: list[str],
    errors: list[str],
) -> list[SubtitleSource]:
    """Probe each discovered subtitle, collecting failures as errors.

    An image subtitle read through its index file may carry no language
    of its own, in which case the default is applied -- and that is
    worth warning about, since it is a guess.
    """

    sources: list[SubtitleSource] = []
    for candidate in candidates:
        try:
            source = _probe_subtitle(candidate)
        except (MediaProbeError, SubtitleError) as error:
            errors.append(str(error))
            continue
        if candidate.index_path is not None and source.language is None:
            unresolved = any(
                _effective_stream_language(source, index) is None
                for index in range(source.stream_count)
            )
            source = replace(source, language=default_language)
            if unresolved:
                warnings.append(
                    "could not determine language for "
                    f"{candidate.path.name!r}; "
                    f"using {default_language.code}"
                )
        sources.append(source)
    return sources


def _mp4_subtitle_conflict(
    existing_subtitles: Sequence[StreamInfo],
) -> str | None:
    """Report existing subtitle codecs that MP4 output cannot carry.

    MP4 only takes a narrow set of text subtitle codecs, so copying an
    existing track into one can fail well into the remux.
    """

    incompatible = sorted(
        {
            stream.codec_name or "unknown"
            for stream in existing_subtitles
            if not _is_text_codec_supported_for_mp4(stream.codec_name or "")
        }
    )
    if not incompatible:
        return None
    return (
        "existing subtitle codecs are incompatible with MP4 output: "
        + ", ".join(incompatible)
        + "; use --force or output Matroska"
    )


def _primary_video_stream(
    streams: Sequence[StreamInfo],
) -> tuple[str | None, int]:
    """Find the real video track's codec and its index among video streams.

    Cover art is carried as a video stream, so the first one is not
    necessarily the picture; attached pictures are passed over, and the
    index counts only the ones before it.
    """

    video_position = 0
    for stream in streams:
        if stream.codec_type.casefold() != "video":
            continue
        if not stream.disposition.attached_pic:
            return stream.codec_name, video_position
        video_position += 1
    return None, 0


def build_embed_plan(
    video: str | Path,
    options: EmbedOptions | None = None,
) -> EmbedPlan:
    """Discover, probe, and validate all subtitle embedding inputs."""

    options = options or EmbedOptions()
    video_path = Path(video).resolve()
    warnings: list[str] = []

    errors = _embed_input_errors(video_path, options)
    default_language = resolve_language(options.default_language)
    if default_language is None:
        errors.append(
            f"unknown default language: {options.default_language!r}"
        )
    if errors or default_language is None:
        return _embeds_nothing(
            video_path,
            options,
            default_language,
            errors=errors,
        )

    try:
        candidates, discovery_warnings = discover_subtitles(
            video_path,
            default_language=default_language,
            strict_directories=options.strict_directory_matches,
        )
    except OSError as error:
        return _embeds_nothing(
            video_path,
            options,
            default_language,
            errors=(f"cannot scan subtitle directory: {error}",),
        )
    warnings.extend(discovery_warnings)

    # --force still rewrites the container when there is nothing to add.
    if not candidates and not options.force:
        return _embeds_nothing(
            video_path,
            options,
            default_language,
            warnings=warnings,
        )

    try:
        video_info = probe_media(video_path)
    except MediaProbeError as error:
        return _embeds_nothing(
            video_path,
            options,
            default_language,
            warnings=warnings,
            errors=[str(error)],
        )

    if not any(
        stream.codec_type.casefold() == "video"
        and not stream.disposition.attached_pic
        for stream in video_info.streams
    ):
        errors.append(f"{video_path.name!r} has no primary video stream")
    sources = _probe_subtitle_sources(
        candidates,
        default_language,
        warnings,
        errors,
    )
    if errors:
        return _embeds_nothing(
            video_path,
            options,
            default_language,
            warnings=warnings,
            errors=errors,
        )

    existing_subtitles = [
        stream
        for stream in video_info.streams
        if stream.codec_type.casefold() == "subtitle"
    ]
    try:
        output_container = _output_container(video_path, options, sources)
    except SubtitleError as error:
        errors.append(str(error))
        output_container = video_path.suffix.casefold()

    output = (
        video_path
        if video_path.suffix.casefold() == output_container
        else video_path.with_suffix(output_container)
    )
    if output != video_path and (output.exists() or output.is_symlink()):
        errors.append(f"output already exists: {output.name!r}")

    if (
        not options.force
        and output_container in {".mp4", ".m4v"}
        and existing_subtitles
        and (conflict := _mp4_subtitle_conflict(existing_subtitles))
    ):
        errors.append(conflict)

    default_source_index, default_errors = _choose_default_source(
        sources,
        default_language,
        no_default=options.no_default,
    )
    errors.extend(default_errors)

    primary_video_codec, primary_video_output_index = _primary_video_stream(
        video_info.streams
    )
    return EmbedPlan(
        video=video_path,
        output=output,
        output_container=output_container,
        options=options,
        default_language=default_language,
        sources=tuple(sources),
        existing_subtitle_count=len(existing_subtitles),
        default_source_index=default_source_index,
        existing_subtitle_codecs=tuple(
            stream.codec_name or "" for stream in existing_subtitles
        ),
        warnings=tuple(warnings),
        errors=tuple(errors),
        primary_video_codec=primary_video_codec,
        primary_video_output_index=primary_video_output_index,
    )
def _ffmpeg_language(language: LanguageTag | None) -> str:
    if language is None:
        return "und"
    return language.alpha_3 or language.code


def _language_title(
    source: SubtitleSource,
    language: LanguageTag | None,
) -> str:
    if language is None:
        title = "Undetermined"
    else:
        title = language.name or language.code
        if language.script:
            title = f"{title} ({language.script})"
        elif language.region:
            title = f"{title} ({language.region})"
    if "sdh" in source.flags:
        title = f"{title} SDH"
    if "forced" in source.flags:
        title = f"{title} Forced"
    return title


def _target_subtitle_codec(source: SubtitleSource, output: str) -> str:
    if source.is_image:
        return "copy"
    if output in {".mp4", ".m4v"}:
        return "mov_text"
    if source.codec_name in {"ass", "ssa", "subrip"}:
        return "copy"
    return "subrip"


def _target_existing_subtitle_codec(
    codec_name: str | None,
    output: str,
) -> str:
    if output == ".mkv" and codec_name == "mov_text":
        return "subrip"
    return "copy"


def _source_dispositions(
    source: SubtitleSource,
    *,
    default: bool,
) -> list[str]:
    dispositions: list[str] = []
    if default:
        dispositions.append("default")
    if "forced" in source.flags:
        dispositions.append("forced")
    if "sdh" in source.flags:
        dispositions.append("hearing_impaired")
    return dispositions


def build_ffmpeg_command(
    plan: EmbedPlan,
    sources: Sequence[PreparedSubtitleSource] | None = None,
    *,
    output: Path,
) -> list[str]:
    """Build a shell-free FFmpeg argument list for a validated plan.

    ``output`` is required. It previously defaulted to ``plan.output``,
    which equals ``plan.video`` whenever the container is unchanged, so
    the command read and wrote the same path under ``-y`` -- FFmpeg
    truncates the input in that case. Callers remux to a temporary file
    and install it afterwards.
    """

    if plan.errors:
        raise ValueError("cannot build a command for a plan with errors")
    if output == plan.video:
        raise ValueError("remux output must differ from the input video")
    destination = output
    prepared = tuple(sources if sources is not None else ())
    if not prepared:
        prepared = tuple(
            PreparedSubtitleSource(source=source, input_path=source.path)
            for source in plan.sources
        )
    if len(prepared) != len(plan.sources):
        raise ValueError("prepared subtitle sources do not match the plan")

    command = ffmpeg_command_args()
    if plan.video.suffix.casefold() != plan.output_container.casefold():
        command.extend(["-fflags", "+genpts"])

    command.extend(ffmpeg_input_args(plan.video))
    input_indexes: list[int] = []
    next_input = 1
    for item in prepared:
        if item.source.index_path is not None:
            command.extend(ffmpeg_input_args(item.source.index_path))
            command.extend(ffmpeg_input_args(item.input_path))
            input_indexes.append(next_input)
            next_input += 2
        else:
            command.extend(ffmpeg_input_args(item.input_path))
            input_indexes.append(next_input)
            next_input += 1

    command.extend(["-map_chapters", "0", "-map_metadata", "0"])
    if plan.options.force:
        command.extend(["-map", "0", "-map", "-0:s?"])
        if (plan.primary_video_codec or "").casefold() == "h264":
            command.extend(
                [
                    f"-bsf:v:{plan.primary_video_output_index}",
                    "filter_units=remove_types=6",
                ]
            )
        command.extend(["-c:t", "copy"])
    else:
        command.extend(["-map", "0", "-c:t", "copy"])

    for input_index in input_indexes:
        command.extend(["-map", f"{input_index}:s"])

    command.extend(["-c:v", "copy", "-c:a", "copy"])

    existing_count = 0 if plan.options.force else plan.existing_subtitle_count
    if not plan.options.force:
        for subtitle_index in range(existing_count):
            codec_name = (
                plan.existing_subtitle_codecs[subtitle_index]
                if subtitle_index < len(plan.existing_subtitle_codecs)
                else None
            )
            codec = _target_existing_subtitle_codec(
                codec_name,
                plan.output_container,
            )
            command.extend([f"-c:s:{subtitle_index}", codec])

    output_subtitle_index = existing_count
    for source in plan.sources:
        for stream_index in range(source.stream_count):
            language = _effective_stream_language(source, stream_index)
            codec = _target_subtitle_codec(source, plan.output_container)
            command.extend([f"-c:s:{output_subtitle_index}", codec])
            command.extend(
                [
                    f"-metadata:s:s:{output_subtitle_index}",
                    f"language={_ffmpeg_language(language)}",
                    f"-metadata:s:s:{output_subtitle_index}",
                    f"handler_name={_language_title(source, language)}",
                ]
            )
            output_subtitle_index += 1

    if plan.options.no_default or plan.default_source_index is not None:
        for subtitle_index in range(existing_count):
            command.extend(
                [
                    f"-disposition:s:{subtitle_index}",
                    "-default",
                ]
            )

    output_subtitle_index = existing_count
    for source_index, source in enumerate(plan.sources):
        default_stream_index = (
            _default_stream_index(source, plan.default_language)
            if plan.default_source_index == source_index
            and not plan.options.no_default
            else None
        )
        for stream_index in range(source.stream_count):
            command.extend(
                [
                    f"-disposition:s:{output_subtitle_index}",
                    "0",
                ]
            )
            selected_default = default_stream_index == stream_index
            dispositions = _source_dispositions(
                source,
                default=selected_default,
            )
            if dispositions:
                command.extend(
                    [
                        f"-disposition:s:{output_subtitle_index}",
                        "+" + "+".join(dispositions),
                    ]
                )
            output_subtitle_index += 1

    output_format = (
        "matroska"
        if plan.output_container == ".mkv"
        else "mp4"
    )
    command.extend(
        ffmpeg_output_args(
            output_format=output_format,
            destination=destination,
        )
    )
    return command


def decode_subtitle_bytes(data: bytes) -> str:
    """Decode subtitle bytes as UTF-8 or a detected legacy encoding."""

    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    matches = from_bytes(data)
    if not matches:
        raise SubtitleError("cannot determine subtitle text encoding")
    best = min(
        matches,
        key=lambda match: (match.chaos, -match.coherence),
    )
    candidates = [
        match
        for match in matches
        if match.chaos <= best.chaos + 0.01
    ]
    by_encoding = {
        match.encoding.casefold(): match
        for match in candidates
        if match.encoding
    }
    match = next(
        (
            by_encoding[encoding]
            for encoding in _ENCODING_PREFERENCE
            if encoding in by_encoding
        ),
        best,
    )
    if not match.encoding:
        raise SubtitleError("cannot determine subtitle text encoding")
    try:
        return data.decode(match.encoding)
    # LookupError here is the builtin, raised for an unknown codec name.
    except (LookupError, UnicodeDecodeError) as error:
        raise SubtitleError(
            f"cannot decode subtitle text as {match.encoding}: {error}"
        ) from error


def _plain_line(line: str) -> str:
    stripped = re.sub(r"\{[^}]*\}", "", line)
    stripped = re.sub(r"<[^>]*>", "", stripped)
    stripped = html.unescape(stripped)
    return re.sub(r"\s+", " ", stripped).strip()


def _looks_like_credit_continuation(line: str) -> bool:
    plain = _plain_line(line)
    if not plain:
        return False
    return any(
        rule.matches(plain, continuation=True) for rule in _CLEANUP_RULES
    )


def _is_ad_or_credit_line(line: str) -> bool:
    plain = _plain_line(line)
    if not plain:
        return False
    return any(
        rule.matches(plain, continuation=False) for rule in _CLEANUP_RULES
    )


def _clean_text_lines(lines: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    in_credit_block = False
    for line in lines:
        if not line.strip():
            cleaned.append(line)
            in_credit_block = False
            continue
        if _is_ad_or_credit_line(line):
            in_credit_block = True
            continue
        if in_credit_block and _looks_like_credit_continuation(line):
            continue
        in_credit_block = False
        cleaned.append(line)

    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return cleaned


def _clean_block(block: str, timing_re: re.Pattern[str]) -> str | None:
    lines = block.splitlines()
    timing_index = next(
        (
            index
            for index, line in enumerate(lines)
            if timing_re.match(line.strip())
        ),
        None,
    )
    if timing_index is None:
        text_lines = _clean_text_lines(lines)
        return "\n".join(text_lines) if text_lines else None
    text_lines = _clean_text_lines(lines[timing_index + 1 :])
    if not text_lines:
        return None
    prefix = lines[: timing_index + 1]
    return "\n".join(prefix + text_lines)


def _clean_srt(text: str) -> str:
    blocks = re.split(r"\r?\n[ \t]*\r?\n", text.strip())
    cleaned: list[str] = []
    # Counted separately from len(cleaned): a block with no timing line
    # is passed through unnumbered, and using the output length as the
    # cue number made every following cue inherit its offset.
    cue_number = 0
    for block in blocks:
        block_cleaned = _clean_block(block, _SRT_TIMING_RE)
        if block_cleaned is None:
            continue
        lines = block_cleaned.splitlines()
        timing_index = next(
            (
                index
                for index, line in enumerate(lines)
                if _SRT_TIMING_RE.match(line.strip())
            ),
            None,
        )
        if timing_index is None:
            cleaned.append(block_cleaned)
            continue
        cue_number += 1
        cleaned.append(
            "\n".join([str(cue_number)] + lines[timing_index:])
        )
    return "\n\n".join(cleaned) + ("\n" if cleaned else "")


def _clean_vtt(text: str) -> str:
    text = re.sub(
        r"(?ims)^STYLE\b[^\n]*\n.*?^\}\s*(?:\r?\n)+",
        "",
        text,
    )
    blocks = re.split(r"\r?\n[ \t]*\r?\n", text.strip())
    cleaned: list[str] = []
    for block in blocks:
        if block.lstrip().startswith("WEBVTT"):
            cleaned.append(block.strip())
            continue
        block_cleaned = _clean_block(block, _VTT_TIMING_RE)
        if block_cleaned is not None:
            cleaned.append(block_cleaned)
    return "\n\n".join(cleaned) + ("\n" if cleaned else "")


def _clean_ass(text: str) -> str:
    field_names: list[str] | None = None
    output: list[str] = []
    for line in text.splitlines():
        format_match = _ASS_FORMAT_RE.match(line.strip())
        if format_match:
            field_names = [
                field.strip().casefold()
                for field in format_match.group(1).split(",")
            ]
            output.append(line)
            continue

        dialogue_match = _ASS_DIALOGUE_RE.match(line)
        if dialogue_match is None or field_names is None:
            output.append(line)
            continue
        if "text" not in field_names:
            output.append(line)
            continue
        text_index = field_names.index("text")
        fields = dialogue_match.group(2).split(",", len(field_names) - 1)
        if len(fields) <= text_index:
            output.append(line)
            continue
        components = re.split(r"\\[Nn]", fields[text_index])
        cleaned = _clean_text_lines(components)
        if not cleaned:
            continue
        fields[text_index] = "\\N".join(cleaned)
        output.append(dialogue_match.group(1) + ",".join(fields))
    return "\n".join(output) + ("\n" if output else "")


def _clean_smi(text: str) -> str:
    def replace_sync(match: re.Match[str]) -> str:
        content = match.group(2)
        cleaned = _clean_text_lines(content.splitlines())
        if not "".join(_plain_line(line) for line in cleaned):
            return ""
        return match.group(1) + "\n" + "\n".join(cleaned)

    cleaned = _SMI_SYNC_RE.sub(replace_sync, text)
    return cleaned if cleaned.endswith("\n") else cleaned + "\n"


def _clean_generic(text: str) -> str:
    cleaned = _clean_text_lines(text.splitlines())
    return "\n".join(cleaned) + ("\n" if cleaned else "")


def clean_subtitle_text(text: str, suffix: str) -> str:
    """Remove advertisements and credits while preserving cue timing."""

    suffix = suffix.casefold()
    if suffix == ".srt":
        return _clean_srt(text)
    if suffix == ".vtt":
        return _clean_vtt(text)
    if suffix in {".ass", ".ssa"}:
        return _clean_ass(text)
    if suffix == ".smi":
        return _clean_smi(text)
    return _clean_generic(text)


def _has_usable_cues(text: str, suffix: str) -> bool:
    suffix = suffix.casefold()
    if suffix == ".srt":
        return _SRT_TIMING_RE.search(text) is not None
    if suffix == ".vtt":
        return _VTT_TIMING_RE.search(text) is not None
    if suffix in {".ass", ".ssa"}:
        return any(
            _ASS_DIALOGUE_RE.match(line.strip()) is not None
            for line in text.splitlines()
        )
    if suffix == ".smi":
        return _SMI_SYNC_RE.search(text) is not None
    return bool(_plain_line(text))


def _prepare_sources(
    plan: EmbedPlan,
    staging_dir: Path,
    warning_reporter: Callable[[str], None] | None = None,
) -> tuple[EmbedPlan, tuple[PreparedSubtitleSource, ...]]:
    prepared: list[PreparedSubtitleSource] = []
    kept_sources: list[SubtitleSource] = []
    skipped: list[str] = []
    for index, source in enumerate(plan.sources):
        if source.is_image:
            prepared.append(
                PreparedSubtitleSource(
                    source=source,
                    input_path=source.path,
                )
            )
            kept_sources.append(source)
            continue
        text = decode_subtitle_bytes(source.path.read_bytes())
        cleaned = clean_subtitle_text(text, source.path.suffix)
        suffix = source.path.suffix.casefold()
        cues_removed = (
            suffix in {".ass", ".ssa"}
            and _has_usable_cues(text, suffix)
            and not _has_usable_cues(cleaned, suffix)
        ) or (
            suffix == ".smi"
            and _SMI_SYNC_RE.search(text) is not None
            and not _has_usable_cues(cleaned, suffix)
        )
        if text.strip() and (not cleaned.strip() or cues_removed):
            skipped.append(source.path.name)
            continue
        staged_path = staging_dir / f"{index}-{source.path.name}"
        # newline="" disables universal-newline translation, which would
        # otherwise rewrite every "\n" as "\r\n" on Windows and turn the
        # cue separators the cleaners emit into blank CRLF pairs. The
        # staged bytes must not depend on the host platform.
        staged_path.write_text(cleaned, encoding="utf-8", newline="")
        prepared.append(
            PreparedSubtitleSource(
                source=source,
                input_path=staged_path,
            )
        )
        kept_sources.append(source)

    if not skipped:
        return plan, tuple(prepared)

    if warning_reporter is not None:
        for name in skipped:
            warning_reporter(
                f"skipping {name!r}: cleaning left no usable subtitle cues"
            )

    default_source_index = plan.default_source_index
    if default_source_index is not None and kept_sources:
        default_source = plan.sources[default_source_index]
        try:
            default_source_index = kept_sources.index(default_source)
        except ValueError:
            if plan.default_language is None:
                raise SubtitleError(
                    "cannot choose a default subtitle language"
                )
            default_source_index, errors = _choose_default_source(
                kept_sources,
                plan.default_language,
                no_default=plan.options.no_default,
            )
            if errors:
                raise SubtitleError("; ".join(errors))
    else:
        default_source_index = None

    active_plan = replace(
        plan,
        sources=tuple(kept_sources),
        default_source_index=default_source_index,
    )
    return active_plan, tuple(prepared)


def _unique_backup_directory(directory: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = directory / f"backup_{stamp}"
    candidate = base
    suffix = 1
    while candidate.exists():
        candidate = directory / f"{base.name}-{suffix:02d}"
        suffix += 1
    return candidate


def _create_backup_directory(directory: Path) -> Path:
    candidate = _unique_backup_directory(directory)
    suffix = 1
    while True:
        try:
            candidate.mkdir()
        except FileExistsError:
            original = candidate
            candidate = original.with_name(
                f"{original.name}-{suffix:02d}"
            )
            suffix += 1
            continue
        return candidate


def _backup_paths(
    video: Path,
    sources: Sequence[SubtitleSource],
) -> tuple[Path, ...]:
    paths: dict[Path, Path] = {video.resolve(): video}
    for source in sources:
        paths.setdefault(source.path.resolve(), source.path)
        if source.index_path is not None:
            paths.setdefault(source.index_path.resolve(), source.index_path)
    return tuple(paths.values())


class _BackupMoveError(OSError):
    """A backup move failed after some paths may have been moved."""

    def __init__(self, message: str, completed: Sequence[Path]) -> None:
        super().__init__(message)
        self.completed = tuple(completed)


def _move_to_backup(
    paths: Sequence[Path],
    video_dir: Path,
    backup_dir: Path,
) -> tuple[Path, ...]:
    completed: list[Path] = []
    try:
        for source in paths:
            try:
                relative = source.relative_to(video_dir)
            except ValueError:
                relative = Path(source.name)
            destination = backup_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.rename(destination)
            completed.append(source)
    except OSError as error:
        _rollback_backup(completed, video_dir, backup_dir)
        raise _BackupMoveError(str(error), completed) from error
    return tuple(completed)


def _rollback_backup(
    completed: Sequence[Path],
    video_dir: Path,
    backup_dir: Path,
) -> list[str]:
    errors: list[str] = []
    for source in reversed(completed):
        try:
            relative = source.relative_to(video_dir)
        except ValueError:
            relative = Path(source.name)
        destination = backup_dir / relative
        try:
            if destination.exists():
                destination.rename(source)
        except OSError as error:
            errors.append(f"cannot restore {source.name!r}: {error}")
    return errors


def _remove_empty_subtitle_directories(
    originals: Sequence[Path],
    video_dir: Path,
) -> None:
    directories: set[Path] = set()
    resolved_video_dir = video_dir.resolve()
    for original in originals:
        parent = original.parent
        if parent.name.casefold() not in _SUBTITLE_DIRECTORIES:
            continue
        try:
            if parent.resolve().parent != resolved_video_dir:
                continue
        except OSError:
            continue
        directories.add(parent)

    for directory in sorted(
        directories,
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass


def _verify_output(
    plan: EmbedPlan,
    temporary_output: Path,
    command: Sequence[str],
) -> None:
    """Require the copied video/audio streams to survive the remux intact."""

    try:
        detail = copied_stream_difference(
            plan.video,
            temporary_output,
            timeout=_FFMPEG_TIMEOUT_SECONDS,
        )
    except MediaProbeError as error:
        raise SubtitleExecutionError(
            f"output verification failed: {error}",
            command=command,
        ) from error
    if detail is not None:
        raise SubtitleExecutionError(
            f"output verification failed: {detail}",
            command=command,
        )


def execute_embed_plan(
    plan: EmbedPlan,
    *,
    warning_reporter: Callable[[str], None] | None = None,
) -> EmbedResult | None:
    """Embed subtitles and back up originals, or return ``None`` for a no-op."""

    if plan.errors:
        raise ValueError("cannot execute a plan containing validation errors")
    if not plan.sources and not plan.options.force:
        return None

    with tempfile.TemporaryDirectory(
        prefix="media-tool-subtitles-"
    ) as staging:
        temporary_output: Path | None = None
        command: list[str] = []
        try:
            try:
                plan, prepared = _prepare_sources(
                    plan,
                    Path(staging),
                    warning_reporter,
                )
                if not plan.sources and not plan.options.force:
                    return None
                temporary_output = temporary_output_path(plan.output)
                command = build_ffmpeg_command(
                    plan,
                    prepared,
                    output=temporary_output,
                )
            except OSError as error:
                raise SubtitleExecutionError(
                    f"cannot prepare subtitle embedding: {error}",
                    command=command,
                ) from error
            debugging.LOGGER.debug(
                "subtitles: video=%s output=%s command=%s",
                plan.video,
                plan.output,
                shlex.join(command),
            )
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    stdin=subprocess.DEVNULL,
                    timeout=_FFMPEG_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired as error:
                raise SubtitleExecutionError(
                    "ffmpeg timed out after "
                    f"{_FFMPEG_TIMEOUT_SECONDS} seconds",
                    command=command,
                ) from error
            except FileNotFoundError as error:
                raise SubtitleExecutionError(
                    "ffmpeg executable not found",
                    command=command,
                ) from error
            except OSError as error:
                raise SubtitleExecutionError(
                    f"cannot execute ffmpeg: {error}",
                    command=command,
                ) from error

            debugging.LOGGER.debug(
                "subtitles: ffmpeg exit=%d stdout=%r stderr=%r",
                completed.returncode,
                completed.stdout,
                completed.stderr,
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or "unknown FFmpeg error"
                raise SubtitleExecutionError(
                    f"ffmpeg failed: {detail}",
                    command=command,
                )
            if (
                not temporary_output.is_file()
                or temporary_output.stat().st_size == 0
            ):
                raise SubtitleExecutionError(
                    "ffmpeg completed without creating an output file "
                    "(or created an empty one)",
                    command=command,
                )
            _verify_output(plan, temporary_output, command)
            try:
                mode = stat.S_IMODE(plan.video.stat().st_mode)
                temporary_output.chmod(mode)
            except OSError as error:
                raise SubtitleExecutionError(
                    f"cannot preserve permissions for {plan.video.name!r}: "
                    f"{error}",
                    command=command,
                ) from error

            backup_dir = _unique_backup_directory(plan.video.parent)
            completed_originals: tuple[Path, ...] = ()
            backup_created = False
            try:
                backup_dir = _create_backup_directory(plan.video.parent)
                backup_created = True
                originals = _backup_paths(plan.video, plan.sources)
                try:
                    completed_originals = _move_to_backup(
                        originals,
                        plan.video.parent,
                        backup_dir,
                    )
                except _BackupMoveError as error:
                    completed_originals = error.completed
                    raise
                os.replace(temporary_output, plan.output)
            except OSError as error:
                rollback_errors = _rollback_backup(
                    completed_originals,
                    plan.video.parent,
                    backup_dir,
                )
                backup_retained = bool(rollback_errors)
                if backup_created and not backup_retained:
                    shutil.rmtree(backup_dir, ignore_errors=True)
                message = f"cannot install embedded output: {error}"
                if rollback_errors:
                    message += "; rollback errors: " + "; ".join(
                        rollback_errors
                    )
                raise SubtitleExecutionError(
                    message,
                    completed=(
                        completed_originals if backup_retained else ()
                    ),
                    backup_dir=backup_dir if backup_retained else None,
                    command=command,
                ) from error

            _remove_empty_subtitle_directories(
                completed_originals,
                plan.video.parent,
            )
            if not plan.options.keep_backup:
                shutil.rmtree(backup_dir, ignore_errors=True)
            debugging.LOGGER.debug(
                "subtitles: installed %s (backup=%s keep=%s)",
                plan.output,
                backup_dir,
                plan.options.keep_backup,
            )
            return EmbedResult(
                output=plan.output,
                backup_dir=backup_dir,
                completed=completed_originals,
                command=tuple(command),
            )
        except BaseException:
            if temporary_output is not None and temporary_output.exists():
                debugging.preserve_artifact(
                    temporary_output,
                    label=f"{plan.output.name}.failed{temporary_output.suffix}",
                    anchor=plan.output.parent,
                )
            raise
        finally:
            if temporary_output is not None:
                discard_temporary_output(temporary_output, label="subtitles")


__all__ = [
    "EmbedOptions",
    "EmbedPlan",
    "EmbedResult",
    "PreparedSubtitleSource",
    "SubtitleCandidate",
    "SubtitleError",
    "SubtitleExecutionError",
    "SubtitleSource",
    "build_embed_plan",
    "build_ffmpeg_command",
    "clean_subtitle_text",
    "decode_subtitle_bytes",
    "discover_subtitles",
    "execute_embed_plan",
]
