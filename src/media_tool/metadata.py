# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Safely remove media metadata while preserving streams and disposition."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import debugging
from .ffmpeg import (
    ffmpeg_command_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
)
from .probe import (
    ChapterInfo,
    MediaInfo,
    MediaProbeError,
    StreamInfo,
    copied_stream_mismatch,
    count_stream_packets,
    probe_media,
)

_PROBE_SIZE = "1G"
_ANALYZE_DURATION = "1G"
_FFMPEG_TIMEOUT_SECONDS = 3600
_IMAGE_TIMEOUT_SECONDS = 120
_IMAGE_SUFFIXES = frozenset({".jpeg", ".jpg"})
_TEMPORARY_DIRECTORY_PREFIX = ".media-tool-"
_MP4_FORMATS = frozenset(
    {"3g2", "3gp", "m4a", "m4v", "mj2", "mov", "mp4"}
)
_ATTACHMENT_MIMETYPES = {
    "eot": "application/vnd.ms-fontobject",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "otf": "application/vnd.ms-opentype",
    "png": "image/png",
    "ttf": "application/x-truetype-font",
    "woff": "font/woff",
    "woff2": "font/woff2",
}
_STATIC_TITLE_RULES: tuple[tuple[str, str], ...] = (
    (r"GalaxyRG.*GalaxyRG", ""),
    (r"\[Exiled-Destiny\] ?", ""),
    (r"^\[RH\] (.*) (\[Dual Audio\])* *(\[BDrip\])* *(\[1080p\])*", r"\1"),
    (r"\[Kametsu\] ?", ""),
    (r" \[AnimeRG\]$", ""),
    (r"\[Reaktor\] ?", ""),
    (r"\[Meguca\] ?", ""),
    (r" ?\[Vivid-Watashi\] ?", ""),
    (r"\[CBM\] ?", ""),
    (r"\[gg\] ?", ""),
    (r"\[zza\] ?", ""),
    (r"\[Orphan\] ?", ""),
    (r"\[Doki\] ?", ""),
    (r"\[FFF\] ?", ""),
    (r"\[UQW\] ?", ""),
    (r"\[Mkvking.*\] ?", ""),
    (r"BDRip.*HighCode", ""),
    (r" ?\(Exiled-Destiny\)", ""),
    (r" ?\(Doki\)", ""),
    (r".*FMA1394.*", ""),
    (r"Ganool", ""),
    (r"Encoded by Hunter.*", ""),
    (r"sujaidr.*", ""),
    (r"-Gabe-", ""),
    (r"Presented By EMBER", ""),
    (r"LOKiHD@Telly", ""),
    (r"\.\.\.\.\.::::: TaRa :::::\.\.\.\.\.", ""),
    (r".*GalaxyTV.*", ""),
    (r"\[Judas\] (?:x26[4-5] .*)?", ""),
    (r"Encoded by Sartre", ""),
    (r"H\.26[45]", ""),
    (r".*-EPiC@HDArea", ""),
    (r".*-MkvCage\.com", ""),
    (r"\((?:1280|1920)x(?:720|1080) .*\)", ""),
    (r"(?:720|1080)p \[H264-mp4\]", ""),
    (r" \[BD (?:720|1080)p\]", ""),
    (r"(?:720|1080)p h\.26[45]", ""),
    (r" ?\[(?:720|1080)p[. ]?[xh]\.?26[45]\]", ""),
    (r"\.(?:avi|mkv|mp4)$", ""),
    (r"ISO Media file produced by Google Inc\.", ""),
)
_STATIC_TITLE_PATTERNS = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in _STATIC_TITLE_RULES
)
_STREAM_SPECIFIER_TYPES = {
    "attachment": "t",
    "audio": "a",
    "data": "d",
    "subtitle": "s",
    "video": "v",
}
_DYNAMIC_RELEASE_TOKEN = (
    r"(?:"
    r"\d{3,4}[pi]|"
    r"blu-?ray|bdrip|brrip|web-?dl|webrip|hdtv|dvdrip|hdrip|remux|"
    r"[xh]\.?26[45]|hevc|avc|xvid|divx|"
    r"aac|ac3|eac3|dts(?:-hd)?|truehd|flac|opus|mp3|"
    r"\d(?:\.\d)?ch\+?|\d\.\d"
    r")"
)


class MetadataError(ValueError):
    """Raised when a metadata-stripping plan cannot be built safely."""


class MetadataExecutionError(OSError):
    """Raised when a validated metadata-stripping plan fails."""

    def __init__(
        self,
        message: str,
        *,
        backup_path: Path | None = None,
        command: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.backup_path = backup_path
        self.command = tuple(command)


@dataclass(frozen=True)
class StripOptions:
    """Options controlling metadata stripping."""

    keep: bool = False


@dataclass(frozen=True)
class StripPlan:
    """A validated metadata-stripping plan."""

    source: Path
    kind: str
    output_format: str
    streams: tuple[StreamInfo, ...]
    options: StripOptions = StripOptions()
    chapters: tuple[ChapterInfo, ...] = ()


@dataclass(frozen=True)
class StripResult:
    """Completed metadata-stripping details."""

    output: Path
    backup_path: Path | None
    command: tuple[str, ...]


def _format_names(info: MediaInfo) -> set[str]:
    return {
        value.casefold()
        for value in (info.format_name or "").split(",")
        if value
    }


def _plan_kind(
    info: MediaInfo,
    source: Path,
) -> tuple[str, str]:
    suffix = source.suffix.casefold()
    formats = _format_names(info)
    if suffix in _IMAGE_SUFFIXES:
        return "image", "image"
    if suffix == ".webm":
        return "video", "webm"
    if suffix == ".mov":
        return "video", "mov"
    if "matroska" in formats:
        return "video", "matroska"
    if "webm" in formats:
        return "video", "webm"
    if formats.intersection(_MP4_FORMATS):
        return "video", "mp4"
    if "avi" in formats:
        return "video", "avi"
    raise MetadataError(
        f"unsupported media format for {source.name!r}: "
        f"{info.format_name or 'unknown'}"
    )


def build_strip_plan(
    source: str | Path,
    options: StripOptions | None = None,
) -> StripPlan:
    """Probe ``source`` and return a validated metadata-stripping plan."""

    path = Path(source).resolve()
    if not path.is_file():
        raise MetadataError(f"input file does not exist: {path}")
    try:
        info = probe_media(
            path,
            probe_size=_PROBE_SIZE,
            analyze_duration=_ANALYZE_DURATION,
        )
    except MediaProbeError as error:
        raise MetadataError(str(error)) from error
    kind, output_format = _plan_kind(info, path)
    debugging.LOGGER.debug(
        "metadata: source=%s kind=%s format=%s streams=%d",
        path,
        kind,
        output_format,
        len(info.streams),
    )
    return StripPlan(
        source=path,
        kind=kind,
        output_format=output_format,
        streams=info.streams,
        options=options or StripOptions(),
        chapters=info.chapters,
    )


def _dynamic_title_patterns(source: Path) -> tuple[tuple[re.Pattern[str], str], ...]:
    name = source.stem.replace(" ", ".")
    release_suffix = (
        rf"^{re.escape(name)}"
        rf"(?:[ ._\-]+{_DYNAMIC_RELEASE_TOKEN})*"
        rf"(?:-[A-Za-z0-9]+)?$"
    )
    return (
        (re.compile(release_suffix, re.IGNORECASE), ""),
        (re.compile(re.escape(name) + r" - YIFY"), ""),
        (re.compile(re.escape(name) + r"\..*-SARTRE"), ""),
        (re.compile(re.escape(name) + r"\..*-WiNTeaM"), ""),
    )


def clean_track_title(title: str, source: Path) -> str:
    """Remove release and encoder branding from one track title."""

    cleaned = title
    for pattern, replacement in _STATIC_TITLE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    for pattern, replacement in _dynamic_title_patterns(source):
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned.strip()


def _is_cover(stream: StreamInfo) -> bool:
    return (
        stream.codec_type.casefold() == "video"
        and stream.disposition.attached_pic
    )


def _stream_specifiers(
    streams: Sequence[StreamInfo],
) -> list[tuple[str, StreamInfo]]:
    counters: dict[str, int] = {}
    specifiers: list[tuple[str, StreamInfo]] = []
    for stream in streams:
        letter = _STREAM_SPECIFIER_TYPES.get(stream.codec_type.casefold())
        if letter is None:
            continue
        counter = counters.get(letter, 0)
        counters[letter] = counter + 1
        specifiers.append((f"{letter}:{counter}", stream))
    return specifiers


def _attachment_mimetype(stream: StreamInfo) -> str:
    if stream.mimetype:
        return stream.mimetype
    return _ATTACHMENT_MIMETYPES.get(
        (stream.codec_name or "").casefold(),
        "application/octet-stream",
    )


def _attachment_filename(stream: StreamInfo) -> str:
    if stream.filename:
        return stream.filename
    codec = (stream.codec_name or "").casefold()
    suffix = codec if re.fullmatch(r"[a-z0-9]+", codec) else "bin"
    return f"attachment-{stream.index}.{suffix}"


def build_strip_ffmpeg_command(
    plan: StripPlan,
    *,
    output: Path,
) -> list[str]:
    """Build a shell-free FFmpeg command for a validated strip plan.

    ``output`` is required. It previously defaulted to ``plan.source``,
    which produced a command reading and writing the same path under
    ``-y`` -- FFmpeg truncates the input in that case. Callers write to a
    temporary file and install it afterwards.
    """

    if plan.kind != "video":
        raise ValueError("FFmpeg command requested for a non-video plan")
    if output == plan.source:
        raise ValueError("strip output must differ from the source")
    destination = output
    command = ffmpeg_command_args(
        probe_size=_PROBE_SIZE,
        analyze_duration=_ANALYZE_DURATION,
    )
    command.extend(ffmpeg_input_args(plan.source))
    command.extend(
        [
            "-map_metadata",
            "-1",
            "-map_chapters",
            "0",
            "-map",
            "0",
            "-c",
            "copy",
        ]
    )

    specifiers = _stream_specifiers(plan.streams)
    for specifier, _ in specifiers:
        command.extend([f"-map_metadata:s:{specifier}", "-1"])

    for specifier, stream in specifiers:
        if stream.codec_type.casefold() not in {
            "audio",
            "subtitle",
            "video",
        } or _is_cover(stream):
            continue
        if stream.language:
            command.extend(
                [
                    f"-metadata:s:{specifier}",
                    f"language={stream.language}",
                ]
            )
        title = clean_track_title(stream.title or "", plan.source)
        command.extend(
            [
                f"-metadata:s:{specifier}",
                f"title={title}",
                f"-metadata:s:{specifier}",
                f"handler_name={title}",
            ]
        )

    if plan.output_format == "matroska":
        attachment_index = 0
        for stream in plan.streams:
            if stream.codec_type.casefold() != "attachment":
                continue
            command.extend(
                [
                    f"-metadata:s:t:{attachment_index}",
                    f"filename={_attachment_filename(stream)}",
                    f"-metadata:s:t:{attachment_index}",
                    f"mimetype={_attachment_mimetype(stream)}",
                ]
            )
            attachment_index += 1

    for index, chapter in enumerate(plan.chapters):
        if chapter.title:
            command.extend(
                [
                    f"-metadata:c:{index}",
                    f"title={chapter.title}",
                ]
            )

    command.extend(
        ffmpeg_output_args(
            output_format=plan.output_format,
            destination=destination,
        )
    )
    return command


def build_image_strip_command(
    plan: StripPlan,
    executable: str,
    *,
    output: Path,
) -> list[str]:
    """Build an ImageMagick command for a validated image plan."""

    if plan.kind != "image":
        raise ValueError("image command requested for a non-image plan")
    return [
        executable,
        str(plan.source),
        "-auto-orient",
        "+profile",
        "!icc,*",
        "-set",
        "comment",
        "",
        str(output),
    ]


def _claim_backup_path(source: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = source.with_name(f"{source.name}_{stamp}.bak")
    suffix = 0
    while True:
        candidate = (
            base
            if suffix == 0
            else base.with_name(f"{base.name}-{suffix:02d}")
        )
        try:
            descriptor = os.open(
                candidate,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError:
            suffix += 1
            continue
        os.close(descriptor)
        return candidate


def _temporary_output_path(source: Path) -> Path:
    directory = Path(
        tempfile.mkdtemp(
            prefix=_TEMPORARY_DIRECTORY_PREFIX,
            dir=source.parent,
        )
    )
    return directory / source.name


def _discard_temporary_output(path: Path) -> None:
    directory = path.parent
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        debugging.LOGGER.debug(
            "metadata: cannot remove temporary output %s: %s",
            path,
            error,
        )
    if directory.name.startswith(_TEMPORARY_DIRECTORY_PREFIX):
        try:
            directory.rmdir()
        except OSError as error:
            debugging.LOGGER.debug(
                "metadata: cannot remove temporary directory %s: %s",
                directory,
                error,
            )


def _image_executable() -> str:
    # "convert" is the ImageMagick 6 name, kept as a fallback. It is
    # skipped on Windows, where convert.exe in System32 is the
    # filesystem conversion utility instead -- running that in place of
    # ImageMagick would be considerably worse than reporting it missing.
    names = ("magick",) if sys.platform == "win32" else ("magick", "convert")
    for name in names:
        executable = shutil.which(name)
        if executable is not None:
            return executable
    raise MetadataExecutionError(
        f"ImageMagick executable not found ({' or '.join(names)})"
    )


def _run_command(
    command: Sequence[str],
    *,
    display_path: Path,
    timeout: int = _FFMPEG_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise MetadataExecutionError(
            f"{command[0]} timed out after {timeout} seconds",
            command=command,
        ) from error
    except FileNotFoundError as error:
        raise MetadataExecutionError(
            f"{command[0]} executable not found",
            command=command,
        ) from error
    except OSError as error:
        raise MetadataExecutionError(
            f"cannot execute {command[0]}: {error}",
            command=command,
        ) from error
    debugging.LOGGER.debug(
        "metadata: command=%s exit=%d stdout=%r stderr=%r",
        shlex.join(command),
        completed.returncode,
        completed.stdout,
        completed.stderr,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "unknown error"
        raise MetadataExecutionError(
            f"{command[0]} failed for {display_path.name!r}: {detail}",
            command=command,
        )
    return completed


def _install_output(
    source: Path,
    temporary_output: Path,
    *,
    keep: bool,
) -> Path | None:
    try:
        backup_path = _claim_backup_path(source)
    except OSError as error:
        raise MetadataExecutionError(
            f"cannot allocate backup for {source.name!r}: {error}"
        ) from error
    try:
        source.rename(backup_path)
    except OSError as error:
        try:
            backup_path.unlink()
        except OSError:
            pass
        raise MetadataExecutionError(
            f"cannot back up {source.name!r}: {error}"
        ) from error

    try:
        os.replace(temporary_output, source)
    except OSError as error:
        try:
            backup_path.rename(source)
        except OSError as restore_error:
            raise MetadataExecutionError(
                f"cannot install output: {error}; cannot restore original: "
                f"{restore_error}; backup retained at {backup_path}",
                backup_path=backup_path,
            ) from error
        raise MetadataExecutionError(
            f"cannot install output: {error}",
        ) from error

    if keep:
        return backup_path
    try:
        backup_path.unlink()
    except OSError:
        return backup_path
    return None


def _verify_output(
    plan: StripPlan,
    temporary_output: Path,
    command: Sequence[str],
) -> None:
    """Require the copied video/audio streams to survive the rewrite intact."""

    try:
        detail = copied_stream_mismatch(
            count_stream_packets(
                plan.source,
                probe_size=_PROBE_SIZE,
                analyze_duration=_ANALYZE_DURATION,
                timeout=_FFMPEG_TIMEOUT_SECONDS,
            ),
            count_stream_packets(
                temporary_output,
                probe_size=_PROBE_SIZE,
                analyze_duration=_ANALYZE_DURATION,
                timeout=_FFMPEG_TIMEOUT_SECONDS,
            ),
        )
    except MediaProbeError as error:
        raise MetadataExecutionError(
            f"output verification failed: {error}",
            command=command,
        ) from error
    if detail is not None:
        raise MetadataExecutionError(
            f"output verification failed: {detail}",
            command=command,
        )


def execute_strip_plan(plan: StripPlan) -> StripResult:
    """Strip metadata and atomically replace the original file."""

    temporary_output: Path | None = None
    command: list[str] = []
    try:
        if plan.kind == "image":
            executable = _image_executable()
            temporary_output = _temporary_output_path(plan.source)
            command = build_image_strip_command(
                plan,
                executable,
                output=temporary_output,
            )
        else:
            temporary_output = _temporary_output_path(plan.source)
            command = build_strip_ffmpeg_command(
                plan,
                output=temporary_output,
            )

        timeout = (
            _IMAGE_TIMEOUT_SECONDS
            if plan.kind == "image"
            else _FFMPEG_TIMEOUT_SECONDS
        )
        _run_command(
            command,
            display_path=plan.source,
            timeout=timeout,
        )
        if (
            not temporary_output.is_file()
            or temporary_output.stat().st_size == 0
        ):
            raise MetadataExecutionError(
                "command completed without creating an output file "
                "(or created an empty one)",
                command=command,
            )
        if plan.kind == "video":
            _verify_output(plan, temporary_output, command)
        try:
            mode = stat.S_IMODE(plan.source.stat().st_mode)
            temporary_output.chmod(mode)
        except OSError as error:
            raise MetadataExecutionError(
                f"cannot preserve permissions for {plan.source.name!r}: {error}",
                command=command,
            ) from error
        backup_path = _install_output(
            plan.source,
            temporary_output,
            keep=plan.options.keep,
        )
    except BaseException:
        if temporary_output is not None and temporary_output.exists():
            debugging.preserve_artifact(
                temporary_output,
                label=f"{plan.source.name}.failed{temporary_output.suffix}",
                anchor=plan.source.parent,
            )
        raise
    finally:
        if temporary_output is not None:
            _discard_temporary_output(temporary_output)

    return StripResult(
        output=plan.source,
        backup_path=backup_path,
        command=tuple(command),
    )


__all__ = [
    "MetadataError",
    "MetadataExecutionError",
    "StripOptions",
    "StripPlan",
    "StripResult",
    "build_image_strip_command",
    "build_strip_ffmpeg_command",
    "build_strip_plan",
    "clean_track_title",
    "execute_strip_plan",
]
