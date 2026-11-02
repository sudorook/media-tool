# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared FFmpeg command fragments for media workflows."""

from __future__ import annotations

from pathlib import Path


def ffmpeg_path(path: Path) -> str:
    """Format a path for an FFmpeg file protocol argument."""

    return f"file:{path}"


def ffmpeg_command_args(
    *,
    probe_size: str | None = None,
    analyze_duration: str | None = None,
) -> list[str]:
    """Build the common FFmpeg executable prefix."""

    command = ["ffmpeg"]
    if probe_size is not None:
        command.extend(["-probesize", probe_size])
    if analyze_duration is not None:
        command.extend(["-analyzeduration", analyze_duration])
    command.extend(["-v", "error"])
    return command


def ffmpeg_input_args(path: Path) -> list[str]:
    """Build input arguments for one media path."""

    return ["-i", ffmpeg_path(path)]


def ffmpeg_output_args(
    *,
    output_format: str,
    destination: Path,
) -> list[str]:
    """Build output arguments for one media path."""

    return [
        "-f",
        output_format,
        "-y",
        ffmpeg_path(destination),
    ]
