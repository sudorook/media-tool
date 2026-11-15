# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for FFprobe parsing and Jellyfin version-label formatting."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool import (
    MediaInfo,
    MediaProbeError,
    format_version_label,
    probe_media,
)
from media_tool.probe import _PROBE_ENTRIES, _PROBE_TIMEOUT_SECONDS
from tests.support import make_stream


class ProbeMediaTests(unittest.TestCase):
    def run_probe(self, payload: object) -> MediaInfo:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )
        with patch(
            "media_tool.probe.subprocess.run",
            return_value=completed,
        ) as run:
            info = probe_media(Path("Movie.2020.mkv"))
        self.path_argument = run.call_args.args[0][-1]
        self.command = run.call_args.args[0]
        self.kwargs = run.call_args.kwargs
        return info

    def test_builds_argument_list_and_parses_streams(self) -> None:
        info = self.run_probe(
            {
                "streams": [
                    {
                        "index": 0,
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1920,
                        "height": 1080,
                        "field_order": "progressive",
                        "disposition": {"default": 1, "attached_pic": 0},
                    },
                    {
                        "index": 1,
                        "codec_type": "audio",
                        "codec_name": "aac",
                        "channels": 6,
                        "channel_layout": "5.1",
                        "disposition": {"default": 1, "attached_pic": 0},
                        "tags": {"language": "eng", "title": "Main"},
                    },
                ],
                "format": {"format_name": "matroska,webm"},
            }
        )

        self.assertEqual(
            self.command,
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                _PROBE_ENTRIES,
                "-of",
                "json",
                str(Path("Movie.2020.mkv").resolve()),
            ],
        )
        self.assertNotIn("shell", self.kwargs)
        self.assertEqual(self.kwargs["timeout"], _PROBE_TIMEOUT_SECONDS)
        self.assertEqual(self.kwargs["encoding"], "utf-8")
        self.assertEqual(self.kwargs["errors"], "replace")
        self.assertTrue(Path(self.path_argument).is_absolute())
        self.assertEqual(len(info.streams), 2)
        self.assertEqual(info.streams[0].height, 1080)
        self.assertEqual(info.streams[1].channel_layout, "5.1")
        self.assertEqual(info.streams[1].language, "eng")
        self.assertEqual(info.streams[1].title, "Main")
        self.assertTrue(info.streams[1].disposition.default)
        self.assertEqual(info.format_name, "matroska,webm")

    def test_parses_chapter_titles(self) -> None:
        info = self.run_probe(
            {
                "streams": [],
                "chapters": [
                    {
                        "start_time": "0.000000",
                        "end_time": "0.500000",
                        "tags": {"title": "Chapter One"},
                    }
                ],
                "format": {"format_name": "matroska,webm"},
            }
        )

        self.assertEqual(len(info.chapters), 1)
        self.assertEqual(info.chapters[0].start_time, "0.000000")
        self.assertEqual(info.chapters[0].end_time, "0.500000")
        self.assertEqual(info.chapters[0].title, "Chapter One")

    def test_empty_and_mixed_case_tags(self) -> None:
        info = self.run_probe(
            {
                "streams": [
                    {
                        "index": 0,
                        "codec_type": "video",
                        "tags": {"Language": "jpn", "TITLE": ""},
                    }
                ]
            }
        )

        self.assertEqual(info.streams[0].language, "jpn")
        self.assertEqual(info.streams[0].title, "")
        self.assertIsNone(info.format_name)

    def test_parses_attachment_mimetype(self) -> None:
        info = self.run_probe(
            {
                "streams": [
                    {
                        "index": 6,
                        "codec_type": "attachment",
                        "codec_name": "ttf",
                        "tags": {
                            "filename": "font.ttf",
                            "mimetype": "application/x-truetype-font",
                        },
                    }
                ]
            }
        )

        self.assertEqual(
            info.streams[0].mimetype,
            "application/x-truetype-font",
        )
        self.assertEqual(info.streams[0].filename, "font.ttf")

    def test_passes_optional_probe_limits(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"streams": []}),
            stderr="",
        )
        with patch(
            "media_tool.probe.subprocess.run",
            return_value=completed,
        ) as run:
            probe_media(
                Path("Movie.2020.mkv"),
                probe_size="1G",
                analyze_duration=1000,
            )

        self.assertEqual(
            run.call_args.args[0][:5],
            ["ffprobe", "-probesize", "1G", "-analyzeduration", "1000"],
        )

    def test_rejects_invalid_stream_tags(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "invalid tags"):
            self.run_probe(
                {
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "tags": ["language", "eng"],
                        }
                    ]
                }
            )
        with self.assertRaisesRegex(MediaProbeError, "invalid 'language'"):
            self.run_probe(
                {
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "tags": {"language": 3},
                        }
                    ]
                }
            )

    def test_rejects_invalid_format(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "format is not an object"):
            self.run_probe({"streams": [], "format": "matroska"})
        with self.assertRaisesRegex(MediaProbeError, "invalid 'format_name'"):
            self.run_probe(
                {"streams": [], "format": {"format_name": ["matroska"]}}
            )

    def test_rejects_invalid_disposition_flags(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "disposition"):
            self.run_probe(
                {
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "width": 1920,
                            "height": 1080,
                            "disposition": {"default": "0"},
                        }
                    ]
                }
            )

    def test_rejects_failed_probe(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="invalid data",
        )
        with patch(
            "media_tool.probe.subprocess.run",
            return_value=completed,
        ):
            with self.assertRaisesRegex(MediaProbeError, "invalid data"):
                probe_media(Path("Movie.2020.mkv"))

    def test_rejects_missing_ffprobe(self) -> None:
        with patch(
            "media_tool.probe.subprocess.run",
            side_effect=FileNotFoundError,
        ):
            with self.assertRaisesRegex(MediaProbeError, "not found"):
                probe_media(Path("Movie.2020.mkv"))

    def test_rejects_timeout(self) -> None:
        timeout = subprocess.TimeoutExpired(["ffprobe"], _PROBE_TIMEOUT_SECONDS)
        with patch(
            "media_tool.probe.subprocess.run",
            side_effect=timeout,
        ):
            with self.assertRaisesRegex(MediaProbeError, "timed out"):
                probe_media(Path("Movie.2020.mkv"))

    def test_rejects_unresolvable_path(self) -> None:
        with patch.object(
            Path,
            "resolve",
            side_effect=OSError("symlink loop"),
        ):
            with self.assertRaisesRegex(MediaProbeError, "cannot resolve"):
                probe_media(Path("Movie.2020.mkv"))

    def test_rejects_invalid_json_and_missing_streams(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="{not json",
            stderr="",
        )
        with patch(
            "media_tool.probe.subprocess.run",
            return_value=completed,
        ):
            with self.assertRaisesRegex(MediaProbeError, "invalid JSON"):
                probe_media(Path("Movie.2020.mkv"))

        completed.stdout = json.dumps({"format": {}})
        with patch(
            "media_tool.probe.subprocess.run",
            return_value=completed,
        ):
            with self.assertRaisesRegex(MediaProbeError, "no stream list"):
                probe_media(Path("Movie.2020.mkv"))

    def test_rejects_non_object_payload(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "not an object"):
            self.run_probe(["streams"])

    def test_rejects_malformed_stream_entries(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "not an object"):
            self.run_probe({"streams": [[]]})
        with self.assertRaisesRegex(MediaProbeError, "missing index or codec_type"):
            self.run_probe({"streams": [{"index": 0}]})
        with self.assertRaisesRegex(MediaProbeError, "invalid 'index'"):
            self.run_probe(
                {"streams": [{"index": "0", "codec_type": "video"}]}
            )
        with self.assertRaisesRegex(MediaProbeError, "invalid 'width'"):
            self.run_probe(
                {
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "width": "1920",
                        }
                    ]
                }
            )

    def test_rejects_malformed_chapters(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "chapters is not a list"):
            self.run_probe({"streams": [], "chapters": {}})
        with self.assertRaisesRegex(MediaProbeError, "chapter 0 is not an object"):
            self.run_probe({"streams": [], "chapters": [[]]})
        with self.assertRaisesRegex(MediaProbeError, "invalid tags"):
            self.run_probe(
                {"streams": [], "chapters": [{"tags": []}]}
            )
        with self.assertRaisesRegex(MediaProbeError, "chapter start_time"):
            self.run_probe(
                {
                    "streams": [],
                    "chapters": [{"start_time": 1}],
                }
            )


class VersionLabelTests(unittest.TestCase):
    def test_uses_primary_video_and_default_audio(self) -> None:
        info = MediaInfo(
            streams=(
                make_stream(
                    0,
                    "video",
                    attached_pic=True,
                    width=600,
                    height=600,
                ),
                make_stream(1, "video", width=1920, height=1080),
                make_stream(
                    2,
                    "audio",
                    channels=2,
                    channel_layout="stereo",
                ),
                make_stream(
                    3,
                    "audio",
                    default=True,
                    channels=6,
                    channel_layout="5.1(side)",
                ),
            )
        )

        self.assertEqual(format_version_label(info), "1080p 5.1ch+")

    def test_marks_alternate_channel_layouts(self) -> None:
        cases = (
            (
                "same language with different layouts",
                (
                    make_stream(
                        1,
                        "audio",
                        default=True,
                        channels=2,
                        channel_layout="stereo",
                        language="eng",
                    ),
                    make_stream(
                        2,
                        "audio",
                        channels=6,
                        channel_layout="5.1",
                        language="eng",
                    ),
                ),
                "1080p 2.0ch+",
            ),
            (
                "different languages with the same layout",
                (
                    make_stream(
                        1,
                        "audio",
                        default=True,
                        channels=2,
                        channel_layout="stereo",
                        language="eng",
                    ),
                    make_stream(
                        2,
                        "audio",
                        channels=2,
                        channel_layout="stereo",
                        language="rus",
                    ),
                ),
                "1080p 2.0ch",
            ),
            (
                "different languages and layouts",
                (
                    make_stream(
                        1,
                        "audio",
                        default=True,
                        channels=6,
                        channel_layout="5.1",
                        language="eng",
                    ),
                    make_stream(
                        2,
                        "audio",
                        channels=2,
                        channel_layout="stereo",
                        language="rus",
                    ),
                ),
                "1080p 5.1ch+",
            ),
            (
                "equivalent layout spellings",
                (
                    make_stream(
                        1,
                        "audio",
                        default=True,
                        channels=6,
                        channel_layout="5.1(side)",
                        language="eng",
                    ),
                    make_stream(
                        2,
                        "audio",
                        channels=6,
                        language="rus",
                    ),
                ),
                "1080p 5.1ch",
            ),
            (
                "unrecognized alternate layout",
                (
                    make_stream(
                        1,
                        "audio",
                        default=True,
                        channels=2,
                        channel_layout="stereo",
                        language="eng",
                    ),
                    make_stream(2, "audio", language="rus"),
                ),
                "1080p 2.0ch",
            ),
        )
        for name, audio_streams, expected in cases:
            with self.subTest(name=name):
                info = MediaInfo(
                    streams=(
                        make_stream(0, "video", width=1920, height=1080),
                        *audio_streams,
                    )
                )
                self.assertEqual(format_version_label(info), expected)

    def test_interlaced_video_and_channel_fallback(self) -> None:
        info = MediaInfo(
            streams=(
                make_stream(
                    0,
                    "video",
                    width=1920,
                    height=1080,
                    field_order="top_first",
                ),
                make_stream(1, "audio", channels=8),
            )
        )

        self.assertEqual(format_version_label(info), "1080i 7.1ch")

    def test_less_common_channel_counts_use_speaker_layouts(self) -> None:
        cases = ((3, "3.0ch"), (4, "4.0ch"), (5, "5.0ch"))
        for channels, expected in cases:
            with self.subTest(channels=channels):
                info = MediaInfo(
                    streams=(
                        make_stream(0, "video", width=1920, height=1080),
                        make_stream(1, "audio", channels=channels),
                    )
                )
                self.assertEqual(format_version_label(info), f"1080p {expected}")

    def test_16_10_and_ultrawide_resolutions(self) -> None:
        cases = (
            ((1280, 800), "720p"),
            ((1920, 1200), "1080p"),
            ((2560, 1600), "1440p"),
            ((3440, 1440), "1440p"),
            ((2560, 1080), "1080p"),
        )
        for (width, height), expected in cases:
            with self.subTest(width=width, height=height):
                info = MediaInfo(
                    streams=(
                        make_stream(
                            0,
                            "video",
                            width=width,
                            height=height,
                            field_order="progressive",
                        ),
                    )
                )
                self.assertEqual(format_version_label(info), expected)

    def test_common_resolution_classes_for_cropped_and_old_formats(self) -> None:
        cases = (
            ((1918, 1036, "progressive"), "1080p"),
            ((1904, 1042, "progressive"), "1080p"),
            ((1920, 800, "progressive"), "1080p"),
            ((2048, 1080, "progressive"), "1080p"),
            ((3840, 1600, "progressive"), "2160p"),
            ((2560, 1440, "progressive"), "1440p"),
            ((1440, 1080, "progressive"), "1080p"),
            ((960, 720, "progressive"), "720p"),
            ((1280, 536, "progressive"), "720p"),
            ((720, 576, "progressive"), "576p"),
            ((704, 576, "progressive"), "576p"),
            ((720, 480, "progressive"), "480p"),
            ((640, 480, "progressive"), "480p"),
            ((720, 480, "top_first"), "480i"),
            ((960, 540, "progressive"), "540p"),
            ((720, 540, "top_first"), "540i"),
            ((720, 576, "top_first"), "576i"),
            ((1440, 1080, "top_first"), "1080i"),
        )
        for (width, height, field_order), expected in cases:
            with self.subTest(width=width, height=height, scan=field_order):
                info = MediaInfo(
                    streams=(
                        make_stream(
                            0,
                            "video",
                            width=width,
                            height=height,
                            field_order=field_order,
                        ),
                    )
                )
                self.assertEqual(format_version_label(info), expected)

    def test_four_three_frames_use_height_not_width(self) -> None:
        cases = (
            ((1024, 768), "720p"),
            ((1280, 960), "1080p"),
            ((1600, 900), "1080p"),
        )
        for (width, height), expected in cases:
            with self.subTest(width=width, height=height):
                info = MediaInfo(
                    streams=(
                        make_stream(
                            0,
                            "video",
                            width=width,
                            height=height,
                            field_order="progressive",
                        ),
                    )
                )
                self.assertEqual(format_version_label(info), expected)

    def test_rejects_above_8k_and_invalid_dimensions(self) -> None:
        info = MediaInfo(
            streams=(
                make_stream(
                    0,
                    "video",
                    width=16384,
                    height=8640,
                    field_order="progressive",
                ),
            )
        )
        with self.assertRaisesRegex(MediaProbeError, "above the supported"):
            format_version_label(info)

        for width, height in ((0, 1080), (-1, 1080), (1920, 0), (1920, -1)):
            with self.subTest(width=width, height=height):
                info = MediaInfo(
                    streams=(
                        make_stream(
                            0,
                            "video",
                            width=width,
                            height=height,
                        ),
                    )
                )
                with self.assertRaises(MediaProbeError):
                    format_version_label(info)

    def test_omits_audio_when_absent(self) -> None:
        info = MediaInfo(
            streams=(make_stream(0, "video", width=3840, height=2160),)
        )

        self.assertEqual(format_version_label(info), "2160p")

    def test_rejects_missing_video_or_dimensions(self) -> None:
        with self.assertRaisesRegex(MediaProbeError, "no primary video"):
            format_version_label(MediaInfo(streams=()))
        with self.assertRaisesRegex(MediaProbeError, "usable width"):
            format_version_label(
                MediaInfo(streams=(make_stream(0, "video", height=1080),))
            )
        with self.assertRaisesRegex(MediaProbeError, "usable height"):
            format_version_label(
                MediaInfo(streams=(make_stream(0, "video", width=1920),))
            )
