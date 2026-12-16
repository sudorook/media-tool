# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for shared FFmpeg command fragments."""

from __future__ import annotations

import unittest
from pathlib import Path

from media_tool.ffmpeg import (
    ffmpeg_command_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
    ffmpeg_path,
)


class FfmpegFragmentTests(unittest.TestCase):
    def test_formats_paths_with_file_protocol(self) -> None:
        self.assertEqual(
            ffmpeg_path(Path("/media/Movie (2020).mkv")),
            f"file:{Path('/media/Movie (2020).mkv')}",
        )
        self.assertEqual(
            ffmpeg_path(Path("Movie.mkv")),
            "file:Movie.mkv",
        )

    def test_builds_minimal_command_prefix(self) -> None:
        self.assertEqual(
            ffmpeg_command_args(),
            ["ffmpeg", "-v", "error"],
        )

    def test_adds_optional_probe_and_analysis_limits_in_order(self) -> None:
        self.assertEqual(
            ffmpeg_command_args(
                probe_size="1G",
                analyze_duration="1000",
            ),
            [
                "ffmpeg",
                "-probesize",
                "1G",
                "-analyzeduration",
                "1000",
                "-v",
                "error",
            ],
        )
        self.assertEqual(
            ffmpeg_command_args(analyze_duration="500"),
            ["ffmpeg", "-analyzeduration", "500", "-v", "error"],
        )
        self.assertEqual(
            ffmpeg_command_args(probe_size="2G"),
            ["ffmpeg", "-probesize", "2G", "-v", "error"],
        )

    def test_builds_input_arguments(self) -> None:
        self.assertEqual(
            ffmpeg_input_args(Path("/media/Movie.mkv")),
            ["-i", f"file:{Path('/media/Movie.mkv')}"],
        )

    def test_builds_output_arguments(self) -> None:
        self.assertEqual(
            ffmpeg_output_args(
                output_format="matroska",
                destination=Path("/media/.Movie.tmp.mkv"),
            ),
            [
                "-fflags",
                "+bitexact",
                "-f",
                "matroska",
                "-y",
                f"file:{Path('/media/.Movie.tmp.mkv')}",
            ],
        )


if __name__ == "__main__":
    unittest.main()
