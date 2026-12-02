# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Typed FFprobe access and Jellyfin movie-version label formatting."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_PROBE_ENTRIES = (
    "stream=index,codec_type,codec_name,width,height,field_order,"
    "channels,channel_layout:stream_disposition=default,attached_pic:"
    "stream_tags=language,title,mimetype,filename:format=format_name:"
    "chapter=start_time,end_time:chapter_tags=title"
)
_INTERLACED_FIELD_ORDERS = frozenset(
    {"bb", "bt", "bottom_first", "tb", "top_first", "tt"}
)
_CHANNEL_LAYOUT_ALIASES = {
    "mono": "1.0",
    "quad": "4.0",
    "stereo": "2.0",
}
_CHANNELS_BY_COUNT = {
    1: "1.0",
    2: "2.0",
    3: "3.0",
    4: "4.0",
    5: "5.0",
    6: "5.1",
    7: "6.1",
    8: "7.1",
}
_RESOLUTION_TOLERANCE = 1.15
_RESOLUTION_DIMENSION_TOLERANCE = 0.02
_PROBE_TIMEOUT_SECONDS = 30
_RESOLUTION_CLASSES = (
    (426, 240, "240p"),
    (512, 288, "288p"),
    (640, 360, "360p"),
    (854, 480, "480p"),
    (960, 540, "540p"),
    (1024, 576, "576p"),
    (1280, 720, "720p"),
    (1920, 1080, "1080p"),
    (2560, 1440, "1440p"),
    (3840, 2160, "2160p"),
    (7680, 4320, "4320p"),
)


class MediaProbeError(RuntimeError):
    """Raised when media information cannot be probed or interpreted."""


@dataclass(frozen=True)
class StreamDisposition:
    """Relevant FFprobe disposition flags for stream selection."""

    default: bool = False
    attached_pic: bool = False


@dataclass(frozen=True)
class StreamInfo:
    """A typed subset of one FFprobe stream."""

    index: int
    codec_type: str
    codec_name: str | None = None
    width: int | None = None
    height: int | None = None
    field_order: str | None = None
    channels: int | None = None
    channel_layout: str | None = None
    language: str | None = None
    title: str | None = None
    mimetype: str | None = None
    filename: str | None = None
    disposition: StreamDisposition = StreamDisposition()


@dataclass(frozen=True)
class ChapterInfo:
    """Relevant FFprobe chapter metadata."""

    start_time: str | None = None
    end_time: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class MediaInfo:
    """Typed information returned by one FFprobe invocation."""

    streams: tuple[StreamInfo, ...]
    format_name: str | None = None
    chapters: tuple[ChapterInfo, ...] = ()


@dataclass(frozen=True)
class StreamPacketCount:
    """The number of packets FFprobe read from one stream."""

    index: int
    codec_type: str
    codec_name: str | None
    packets: int


def _optional_int(value: object, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise MediaProbeError(f"FFprobe returned invalid {field!r}: {value!r}")


def _optional_str(value: object, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise MediaProbeError(f"FFprobe returned invalid {field!r}: {value!r}")


def _disposition_flag(
    value: object,
    field: str,
    position: int,
) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise MediaProbeError(
        f"FFprobe stream {position} has invalid disposition {field!r}: "
        f"{value!r}"
    )


def _stream_tags(
    value: object,
    position: int,
) -> tuple[str | None, str | None, str | None, str | None]:
    if value is None:
        return None, None, None, None
    if not isinstance(value, dict):
        raise MediaProbeError(
            f"FFprobe stream {position} has invalid tags"
        )
    tags = {
        str(key).casefold(): tag_value
        for key, tag_value in value.items()
    }
    return (
        _optional_str(tags.get("language"), "language"),
        _optional_str(tags.get("title"), "title"),
        _optional_str(tags.get("mimetype"), "mimetype"),
        _optional_str(tags.get("filename"), "filename"),
    )


def _parse_stream(raw: Any, position: int) -> StreamInfo:
    if not isinstance(raw, dict):
        raise MediaProbeError(f"FFprobe stream {position} is not an object")

    index = _optional_int(raw.get("index"), "index")
    codec_type = _optional_str(raw.get("codec_type"), "codec_type")
    if index is None or codec_type is None:
        raise MediaProbeError(
            f"FFprobe stream {position} is missing index or codec_type"
        )

    disposition_raw = raw.get("disposition")
    if disposition_raw is None:
        disposition_raw = {}
    if not isinstance(disposition_raw, dict):
        raise MediaProbeError(
            f"FFprobe stream {position} has invalid disposition"
        )

    language, title, mimetype, filename = _stream_tags(
        raw.get("tags"),
        position,
    )

    return StreamInfo(
        index=index,
        codec_type=codec_type,
        codec_name=_optional_str(raw.get("codec_name"), "codec_name"),
        width=_optional_int(raw.get("width"), "width"),
        height=_optional_int(raw.get("height"), "height"),
        field_order=_optional_str(raw.get("field_order"), "field_order"),
        channels=_optional_int(raw.get("channels"), "channels"),
        channel_layout=_optional_str(
            raw.get("channel_layout"), "channel_layout"
        ),
        language=language,
        title=title,
        mimetype=mimetype,
        filename=filename,
        disposition=StreamDisposition(
            default=_disposition_flag(
                disposition_raw.get("default"),
                "default",
                position,
            ),
            attached_pic=_disposition_flag(
                disposition_raw.get("attached_pic"),
                "attached_pic",
                position,
            ),
        ),
    )


def _parse_chapter(value: object, position: int) -> ChapterInfo:
    if not isinstance(value, dict):
        raise MediaProbeError(
            f"FFprobe chapter {position} is not an object"
        )
    tags_raw = value.get("tags")
    if tags_raw is not None and not isinstance(tags_raw, dict):
        raise MediaProbeError(
            f"FFprobe chapter {position} has invalid tags"
        )
    tags = (
        {
            str(key).casefold(): tag_value
            for key, tag_value in tags_raw.items()
        }
        if isinstance(tags_raw, dict)
        else {}
    )
    return ChapterInfo(
        start_time=_optional_str(value.get("start_time"), "chapter start_time"),
        end_time=_optional_str(value.get("end_time"), "chapter end_time"),
        title=_optional_str(tags.get("title"), "chapter title"),
    )


def probe_media(
    path: str | Path,
    *,
    probe_size: str | int | None = None,
    analyze_duration: str | int | None = None,
) -> MediaInfo:
    """Run FFprobe and return typed stream information for ``path``."""

    source = Path(path)
    try:
        resolved_path = source.resolve()
    except (OSError, RuntimeError) as error:
        raise MediaProbeError(
            f"cannot resolve media path {source.name!r}: {error}"
        ) from error

    command = ["ffprobe"]
    if probe_size is not None:
        command.extend(["-probesize", str(probe_size)])
    if analyze_duration is not None:
        command.extend(["-analyzeduration", str(analyze_duration)])
    command.extend(
        [
            "-v",
            "error",
            "-show_entries",
            _PROBE_ENTRIES,
            "-of",
            "json",
            str(resolved_path),
        ]
    )
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise MediaProbeError(
            f"ffprobe timed out for {source.name!r}"
        ) from error
    except FileNotFoundError as error:
        raise MediaProbeError("ffprobe executable not found") from error
    except OSError as error:
        raise MediaProbeError(f"cannot execute ffprobe: {error}") from error

    if completed.returncode != 0:
        detail = completed.stderr.strip() or "unknown FFprobe error"
        raise MediaProbeError(f"ffprobe failed for {source.name!r}: {detail}")

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise MediaProbeError(
            f"ffprobe returned invalid JSON for {source.name!r}"
        ) from error

    if not isinstance(payload, dict):
        raise MediaProbeError("ffprobe JSON payload is not an object")
    streams_raw = payload.get("streams")
    if not isinstance(streams_raw, list):
        raise MediaProbeError("ffprobe JSON payload has no stream list")

    streams = tuple(
        _parse_stream(stream, position)
        for position, stream in enumerate(streams_raw)
    )
    chapters_raw = payload.get("chapters")
    if chapters_raw is not None and not isinstance(chapters_raw, list):
        raise MediaProbeError("ffprobe JSON chapters is not a list")
    chapters = tuple(
        _parse_chapter(chapter, position)
        for position, chapter in enumerate(chapters_raw or [])
    )
    format_raw = payload.get("format")
    if format_raw is not None and not isinstance(format_raw, dict):
        raise MediaProbeError("ffprobe JSON format is not an object")
    format_name = (
        _optional_str(format_raw.get("format_name"), "format_name")
        if isinstance(format_raw, dict)
        else None
    )
    return MediaInfo(
        streams=streams,
        format_name=format_name,
        chapters=chapters,
    )


def _packet_count(value: object, position: int) -> int:
    count: int | None = None
    if isinstance(value, bool):
        count = None
    elif isinstance(value, int):
        count = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        count = int(value)
    if count is None or count < 0:
        raise MediaProbeError(
            f"FFprobe stream {position} has invalid packet count: {value!r}"
        )
    return count


def _parse_packet_count(raw: Any, position: int) -> StreamPacketCount:
    if not isinstance(raw, dict):
        raise MediaProbeError(f"FFprobe stream {position} is not an object")
    index = _optional_int(raw.get("index"), "index")
    codec_type = _optional_str(raw.get("codec_type"), "codec_type")
    if index is None or codec_type is None:
        raise MediaProbeError(
            f"FFprobe stream {position} is missing index or codec_type"
        )
    raw_count = raw.get("nb_read_packets")
    if raw_count is None and codec_type.casefold() not in {"audio", "video"}:
        # FFprobe omits the count for streams without packets, such as
        # attachments. Only video and audio counts are compared.
        packets = 0
    else:
        packets = _packet_count(raw_count, position)
    return StreamPacketCount(
        index=index,
        codec_type=codec_type,
        codec_name=_optional_str(raw.get("codec_name"), "codec_name"),
        packets=packets,
    )


def count_stream_packets(
    path: str | Path,
    *,
    probe_size: str | int | None = None,
    analyze_duration: str | int | None = None,
    timeout: int,
) -> tuple[StreamPacketCount, ...]:
    """Run FFprobe and return the packet count read from every stream."""

    source = Path(path)
    try:
        resolved_path = source.resolve()
    except (OSError, RuntimeError) as error:
        raise MediaProbeError(
            f"cannot resolve media path {source.name!r}: {error}"
        ) from error

    command = ["ffprobe"]
    if probe_size is not None:
        command.extend(["-probesize", str(probe_size)])
    if analyze_duration is not None:
        command.extend(["-analyzeduration", str(analyze_duration)])
    command.extend(
        [
            "-v",
            "error",
            "-count_packets",
            "-show_entries",
            "stream=index,codec_type,codec_name,nb_read_packets",
            "-of",
            "json",
            str(resolved_path),
        ]
    )
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise MediaProbeError(
            f"ffprobe timed out counting packets for {source.name!r}"
        ) from error
    except FileNotFoundError as error:
        raise MediaProbeError("ffprobe executable not found") from error
    except OSError as error:
        raise MediaProbeError(f"cannot execute ffprobe: {error}") from error

    if completed.returncode != 0:
        detail = completed.stderr.strip() or "unknown FFprobe error"
        raise MediaProbeError(f"ffprobe failed for {source.name!r}: {detail}")

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise MediaProbeError(
            f"ffprobe returned invalid JSON for {source.name!r}"
        ) from error

    if not isinstance(payload, dict):
        raise MediaProbeError("ffprobe JSON payload is not an object")
    streams_raw = payload.get("streams")
    if not isinstance(streams_raw, list):
        raise MediaProbeError("ffprobe JSON payload has no stream list")
    return tuple(
        _parse_packet_count(stream, position)
        for position, stream in enumerate(streams_raw)
    )


def copied_stream_mismatch(
    source: Sequence[StreamPacketCount],
    output: Sequence[StreamPacketCount],
) -> str | None:
    """Describe the first video/audio difference between two packet counts.

    Streams are copied rather than re-encoded, so every video and audio stream
    must keep its codec and packet count. Other stream types are ignored.
    Returns ``None`` when the streams match.
    """

    kinds = {"audio", "video"}
    expected = [item for item in source if item.codec_type.casefold() in kinds]
    actual = [item for item in output if item.codec_type.casefold() in kinds]
    if len(expected) != len(actual):
        return (
            f"original has {len(expected)} video/audio stream(s) but the "
            f"output has {len(actual)}"
        )
    for position, (before, after) in enumerate(zip(expected, actual)):
        if (
            before.codec_type.casefold() != after.codec_type.casefold()
            or before.codec_name != after.codec_name
            or before.packets != after.packets
        ):
            return (
                f"{before.codec_type} stream {position} differs: original has "
                f"{before.packets} packet(s) ({before.codec_name or 'unknown'}"
                f"), output has {after.packets} packet(s) "
                f"({after.codec_name or 'unknown'}, {after.codec_type})"
            )
    return None


def _default_or_first(streams: list[StreamInfo]) -> StreamInfo | None:
    for stream in streams:
        if stream.disposition.default:
            return stream
    return streams[0] if streams else None


def _primary_video(info: MediaInfo) -> StreamInfo | None:
    videos = [
        stream
        for stream in info.streams
        if stream.codec_type.casefold() == "video"
        and not stream.disposition.attached_pic
    ]
    return _default_or_first(videos)


def _default_audio(info: MediaInfo) -> StreamInfo | None:
    audios = [
        stream
        for stream in info.streams
        if stream.codec_type.casefold() == "audio"
    ]
    return _default_or_first(audios)


def _format_channels(stream: StreamInfo) -> str | None:
    layout = (stream.channel_layout or "").casefold().strip()
    base_layout = layout.split("(", 1)[0].strip()
    if base_layout in _CHANNEL_LAYOUT_ALIASES:
        return f"{_CHANNEL_LAYOUT_ALIASES[base_layout]}ch"

    parts = base_layout.split(".")
    if len(parts) >= 2 and all(part.isdecimal() for part in parts):
        return f"{'.'.join(parts)}ch"

    channels = _CHANNELS_BY_COUNT.get(stream.channels or 0)
    return f"{channels}ch" if channels is not None else None


def _matches_reference_dimension(value: int, reference: int) -> bool:
    return abs(value - reference) <= reference * _RESOLUTION_DIMENSION_TOLERANCE


def _width_matches_higher_resolution(width: int, height: int) -> bool:
    return any(
        candidate_height > height
        and _matches_reference_dimension(width, candidate_width)
        for candidate_width, candidate_height, _ in _RESOLUTION_CLASSES
    )


def _format_resolution(stream: StreamInfo) -> str:
    if stream.width is None or stream.width <= 0:
        raise MediaProbeError("primary video stream has no usable width")
    if stream.height is None or stream.height <= 0:
        raise MediaProbeError("primary video stream has no usable height")

    # Every entry in _RESOLUTION_CLASSES is landscape, so compare the
    # frame's long and short edges rather than its width and height.
    # Taking them literally classified portrait video by the wrong axis:
    # a 1080x1920 phone clip exceeded every class height until 2160 and
    # was labelled 2160p, inventing a 4K version of the file.
    long_edge = max(stream.width, stream.height)
    short_edge = min(stream.width, stream.height)

    for _, height, label in _RESOLUTION_CLASSES:
        if short_edge == height:
            return label

    # Ignore approximate short-edge matches for cropped frames whose long
    # edge belongs to a higher standard class, such as 1280x536 cropped
    # from 720p.
    for _, height, label in _RESOLUTION_CLASSES:
        if (
            _matches_reference_dimension(short_edge, height)
            and not _width_matches_higher_resolution(long_edge, height)
        ):
            return label

    # Fall back to the first class whose bounded frame dimensions fit.
    # The tolerance keeps cropped or slightly tall standard-width variants
    # in their class while 4:3 frames move up to the matching height class.
    for width, height, label in _RESOLUTION_CLASSES:
        if (
            long_edge <= width * _RESOLUTION_TOLERANCE
            and short_edge <= height * _RESOLUTION_TOLERANCE
        ):
            return label
    raise MediaProbeError("video resolution is above the supported 8K class")


def format_version_label(info: MediaInfo) -> str:
    """Build a Jellyfin movie-version label such as ``1080p 5.1ch+``.

    A trailing ``+`` indicates that other audio streams use additional
    channel layouts.
    """

    video = _primary_video(info)
    if video is None:
        raise MediaProbeError("no primary video stream found")

    field_order = (video.field_order or "").casefold()
    scan = "i" if field_order in _INTERLACED_FIELD_ORDERS else "p"
    resolution = _format_resolution(video)[:-1] + scan

    audio = _default_audio(info)
    channels = _format_channels(audio) if audio is not None else None
    if channels is None:
        return resolution

    for stream in info.streams:
        if stream is audio or stream.codec_type.casefold() != "audio":
            continue
        other_channels = _format_channels(stream)
        if other_channels is not None and other_channels != channels:
            return f"{resolution} {channels}+"

    return f"{resolution} {channels}"


__all__ = [
    "MediaInfo",
    "MediaProbeError",
    "StreamDisposition",
    "StreamInfo",
    "copied_stream_mismatch",
    "count_stream_packets",
    "format_version_label",
    "probe_media",
]
