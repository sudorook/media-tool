# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests that interrupted or unwritable runs leave originals intact.

Both executors replace a file in place via a temporary output. Nothing
else covers what happens when the run is interrupted part-way or when
the working directory cannot be written, which are precisely the cases
where a bug destroys the user's media.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool import debugging
from media_tool.metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    build_strip_plan,
    execute_strip_plan,
)
from media_tool.subtitles import (
    EmbedOptions,
    SubtitleError,
    build_embed_plan,
    execute_embed_plan,
)

TEMPORARY_PREFIX = ".media-tool-"
SRT_BODY = "1\n00:00:00,000 --> 00:00:00,700\nHello\n"


class RealMediaBase(unittest.TestCase):
    """Build a real one-video/one-audio file for executor tests."""

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise unittest.SkipTest("ffmpeg and ffprobe are required")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.restore_modes)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.restore: list[tuple[Path, int]] = []

    def restore_modes(self) -> None:
        """Re-grant write access so cleanup can remove the tree."""

        for path, mode in reversed(self.restore):
            try:
                path.chmod(mode)
            except OSError:
                pass

    def deny_writes(self, directory: Path) -> None:
        mode = stat.S_IMODE(directory.stat().st_mode)
        self.restore.append((directory, mode))
        directory.chmod(stat.S_IRUSR | stat.S_IXUSR)

    def make_video(self, name: str = "Movie.mkv") -> Path:
        target = self.root / name
        completed = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=1:size=320x240:rate=10",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-metadata",
                "title=RELEASE.GROUP",
                f"file:{target}",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return target

    def assert_no_temporary_directories(self, directory: Path) -> None:
        leftovers = [
            path.name
            for path in directory.iterdir()
            if path.name.startswith(TEMPORARY_PREFIX)
        ]
        self.assertEqual(leftovers, [], f"leftover temp dirs: {leftovers}")


def cannot_deny_directory_writes() -> str | None:
    """Return why this platform cannot make a directory unwritable.

    ``os.geteuid`` is Unix-only, so it must not be called at import
    time, and Windows ignores ``chmod`` for directory write access.
    """

    if sys.platform == "win32":
        return "Windows chmod cannot deny directory writes"
    if getattr(os, "geteuid", lambda: 1)() == 0:
        return "root bypasses permission checks"
    return None


@unittest.skipIf(
    cannot_deny_directory_writes() is not None,
    cannot_deny_directory_writes() or "",
)
class UnwritableDirectoryTests(RealMediaBase):
    """A read-only parent must fail cleanly, not half-way."""

    def test_strip_reports_an_unwritable_directory(self) -> None:
        video = self.make_video()
        original = video.read_bytes()
        plan = build_strip_plan(video, StripOptions(keep=False))
        self.deny_writes(self.root)

        with self.assertRaises((MetadataError, MetadataExecutionError, OSError)):
            execute_strip_plan(plan)

        self.restore_modes()
        self.assertEqual(video.read_bytes(), original)
        self.assert_no_temporary_directories(self.root)

    def test_embed_reports_an_unwritable_directory(self) -> None:
        video = self.make_video()
        (self.root / "Movie.en.srt").write_text(SRT_BODY, encoding="utf-8")
        original = video.read_bytes()
        plan = build_embed_plan(
            video,
            EmbedOptions(force=False, no_default=False),
        )
        self.deny_writes(self.root)

        with self.assertRaises((SubtitleError, OSError)):
            execute_embed_plan(plan)

        self.restore_modes()
        self.assertEqual(video.read_bytes(), original)
        self.assert_no_temporary_directories(self.root)

    def test_debug_directory_failure_does_not_raise(self) -> None:
        """A failing debug run on a read-only tree must not raise.

        The directory is materialized only for a non-zero status, so
        ``finish(1)`` is required to reach the ``mkdir``. When it fails,
        ``_ensure_directory`` degrades to a warning and no artifacts.
        """

        # sys.StringIO must be in place before configure_debug: the
        # logging StreamHandler binds sys.stderr when it is created.
        stderr = io.StringIO()
        with patch("sys.stderr", stderr):
            debugging.configure_debug(True, "test")
            debugging.set_anchor(self.root)
            self.deny_writes(self.root)

            debugging.LOGGER.debug("message that cannot be written")
            debugging.finish(1, "forced failure")

        self.restore_modes()
        self.assertEqual(sorted(self.root.glob("debug_*")), [])
        self.assertIn(
            "cannot create debug directory",
            stderr.getvalue(),
        )


class InterruptedRunTests(RealMediaBase):
    """A ``KeyboardInterrupt`` mid-run must preserve the original."""

    def test_strip_interrupt_keeps_the_original_and_cleans_up(self) -> None:
        video = self.make_video()
        original = video.read_bytes()
        plan = build_strip_plan(video, StripOptions(keep=False))

        with patch(
            "media_tool.metadata._run_command",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                execute_strip_plan(plan)

        self.assertEqual(video.read_bytes(), original)
        self.assert_no_temporary_directories(self.root)

    def test_embed_interrupt_keeps_the_original_and_cleans_up(self) -> None:
        video = self.make_video()
        sidecar = self.root / "Movie.en.srt"
        sidecar.write_text(SRT_BODY, encoding="utf-8")
        original = video.read_bytes()
        plan = build_embed_plan(
            video,
            EmbedOptions(force=False, no_default=False),
        )

        with patch(
            "media_tool.subtitles.subprocess.run",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                execute_embed_plan(plan)

        self.assertEqual(video.read_bytes(), original)
        self.assertTrue(sidecar.is_file(), "sidecar was consumed on failure")
        self.assert_no_temporary_directories(self.root)

    def test_strip_failure_keeps_the_original_and_cleans_up(self) -> None:
        """A non-zero FFmpeg exit must not replace the source."""

        video = self.make_video()
        original = video.read_bytes()
        plan = build_strip_plan(video, StripOptions(keep=False))

        with patch(
            "media_tool.metadata._run_command",
            side_effect=MetadataExecutionError("ffmpeg failed"),
        ):
            with self.assertRaises(MetadataExecutionError):
                execute_strip_plan(plan)

        self.assertEqual(video.read_bytes(), original)
        self.assert_no_temporary_directories(self.root)

    def test_empty_ffmpeg_output_is_rejected_against_real_media(self) -> None:
        """The zero-byte guard must trigger on a real plan.

        Elsewhere this is covered only by injecting a mocked result.
        """

        video = self.make_video()
        original = video.read_bytes()
        plan = build_strip_plan(video, StripOptions(keep=False))

        def truncate(command: list[str], **_: object) -> None:
            Path(command[-1].removeprefix("file:")).write_bytes(b"")

        with patch(
            "media_tool.metadata._run_command",
            side_effect=truncate,
        ):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "empty",
            ):
                execute_strip_plan(plan)

        self.assertEqual(video.read_bytes(), original)
        self.assert_no_temporary_directories(self.root)


if __name__ == "__main__":
    unittest.main()
