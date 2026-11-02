# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Real FFmpeg integration tests for strip and subtitle remuxing."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from media_tool.metadata import StripOptions, build_strip_plan, execute_strip_plan
from media_tool.subtitles import EmbedOptions, build_embed_plan, execute_embed_plan


class RealRemuxIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise unittest.SkipTest("ffmpeg and ffprobe are required")
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        (cls.root / "existing.srt").write_text(
            "1\n00:00:00,000 --> 00:00:00,700\nExisting\n",
            encoding="utf-8",
        )
        (cls.root / "chapters.txt").write_text(
            ";FFMETADATA1\n"
            "[CHAPTER]\n"
            "TIMEBASE=1/1000\n"
            "START=0\n"
            "END=500\n"
            "title=Chapter One\n",
            encoding="utf-8",
        )
        (cls.root / "notes.txt").write_text(
            "attachment payload\n",
            encoding="utf-8",
        )
        cls.fixture = cls.root / "fixture.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x48:r=10:d=1",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-i",
                "existing.srt",
                "-i",
                "chapters.txt",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-map",
                "2:s:0",
                "-map_chapters",
                "3",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-c:s",
                "srt",
                "-metadata",
                "title=Release.Name.2020.1080p",
                "-metadata",
                "comment=delete me",
                "-metadata:s:v:0",
                "title=Release.Name.2020.1080p",
                "-metadata:s:a:0",
                "title=Main Audio",
                "-metadata:s:s:0",
                "title=English",
                "-metadata:s:s:0",
                "language=eng",
                "-disposition:v:0",
                "default",
                "-disposition:s:0",
                "forced",
                "-attach",
                "notes.txt",
                "-metadata:s:t",
                "mimetype=text/plain",
                "-metadata:s:t",
                "filename=notes.txt",
                "-f",
                "matroska",
                str(cls.fixture),
            ],
            cwd=cls.root,
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def copy_fixture(self, name: str) -> Path:
        destination = self.root / name
        shutil.copy2(self.fixture, destination)
        return destination

    def probe(self, path: Path) -> dict[str, Any]:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_chapters",
                "-show_format",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)

    @staticmethod
    def stream_structure(
        data: dict[str, Any],
    ) -> list[tuple[str, str | None]]:
        return [
            (stream["codec_type"], stream.get("codec_name"))
            for stream in data["streams"]
        ]

    def assert_streams_preserved(
        self,
        before: dict[str, Any],
        after: dict[str, Any],
        *,
        added: int,
    ) -> None:
        expected = self.stream_structure(before)
        actual = self.stream_structure(after)
        self.assertEqual(len(actual), len(expected) + added)
        position = 0
        for stream in expected:
            while position < len(actual) and actual[position] != stream:
                position += 1
            self.assertLess(
                position,
                len(actual),
                f"stream {stream!r} was not preserved",
            )
            position += 1

    @staticmethod
    def stream_by_type(
        data: dict[str, Any],
        codec_type: str,
    ) -> dict[str, Any]:
        return next(
            stream
            for stream in data["streams"]
            if stream["codec_type"] == codec_type
        )

    def test_strip_preserves_streams_attachments_chapters_and_dispositions(
        self,
    ) -> None:
        source = self.copy_fixture(
            "Movie.2020.1080p.BRRip.x264-GROUP.mkv"
        )
        before = self.probe(source)

        execute_strip_plan(
            build_strip_plan(source, StripOptions(keep=False))
        )

        after = self.probe(source)
        self.assertEqual(
            self.stream_structure(after),
            self.stream_structure(before),
        )
        self.assertEqual(after["streams"][0]["disposition"]["default"], 1)
        self.assertEqual(after["streams"][2]["disposition"]["forced"], 1)
        attachment = after["streams"][3]
        self.assertEqual(attachment["tags"]["filename"], "notes.txt")
        self.assertEqual(attachment["tags"]["mimetype"], "text/plain")
        self.assertEqual(
            [
                (chapter["start_time"], chapter["end_time"])
                for chapter in after["chapters"]
            ],
            [
                (chapter["start_time"], chapter["end_time"])
                for chapter in before["chapters"]
            ],
        )
        self.assertEqual(
            after["chapters"][0]["tags"]["title"],
            "Chapter One",
        )
        format_tags = {
            key.casefold(): value
            for key, value in after["format"].get("tags", {}).items()
        }
        self.assertNotIn("title", format_tags)
        self.assertNotIn("comment", format_tags)

    def test_embed_preserves_structure_and_removes_sidecar(self) -> None:
        source = self.copy_fixture("Movie2020.mkv")
        subtitle = self.root / "Movie2020.fr.srt"
        subtitle.write_text(
            "1\n00:00:00,000 --> 00:00:00,600\nExternal\n",
            encoding="utf-8",
        )
        before = self.probe(source)

        plan = build_embed_plan(
            source,
            EmbedOptions(keep_backup=False),
        )

        self.assertFalse(plan.errors)
        result = execute_embed_plan(plan)
        self.assertIsNotNone(result)
        after = self.probe(source)
        self.assert_streams_preserved(before, after, added=1)
        subtitles = [
            stream
            for stream in after["streams"]
            if stream["codec_type"] == "subtitle"
        ]
        self.assertEqual(len(subtitles), 2)
        self.assertIn(
            "fra",
            [stream.get("tags", {}).get("language") for stream in subtitles],
        )
        self.assertEqual(after["streams"][0]["disposition"]["default"], 1)
        self.assertEqual(after["streams"][2]["disposition"]["forced"], 1)
        attachment = self.stream_by_type(after, "attachment")
        self.assertEqual(attachment["tags"]["filename"], "notes.txt")
        self.assertEqual(attachment["tags"]["mimetype"], "text/plain")
        self.assertEqual(
            after["chapters"][0]["tags"]["title"],
            "Chapter One",
        )
        self.assertFalse(subtitle.exists())
        self.assertFalse(tuple(self.root.glob("backup_*")))

    def test_sequential_strip_and_embed_preserve_container_structure(
        self,
    ) -> None:
        stem = "Movie.2020.1080p.BRRip.x264-GROUP"
        source = self.copy_fixture(f"{stem}.mkv")
        subtitle = self.root / f"{stem}.en.srt"
        subtitle.write_text(
            "1\n00:00:00,000 --> 00:00:00,600\nExternal\n",
            encoding="utf-8",
        )
        before = self.probe(source)

        execute_strip_plan(
            build_strip_plan(source, StripOptions(keep=False))
        )
        plan = build_embed_plan(
            source,
            EmbedOptions(keep_backup=False),
        )
        self.assertFalse(plan.errors)
        self.assertIsNotNone(execute_embed_plan(plan))

        after = self.probe(source)
        self.assert_streams_preserved(before, after, added=1)
        self.assertEqual(
            sum(
                stream["codec_type"] == "subtitle"
                for stream in after["streams"]
            ),
            2,
        )
        attachment = self.stream_by_type(after, "attachment")
        self.assertEqual(attachment["tags"]["filename"], "notes.txt")
        self.assertEqual(attachment["tags"]["mimetype"], "text/plain")
        self.assertEqual(len(after["chapters"]), 1)
        format_tags = {
            key.casefold(): value
            for key, value in after["format"].get("tags", {}).items()
        }
        self.assertNotIn("title", format_tags)
        self.assertNotIn("comment", format_tags)
        self.assertFalse(subtitle.exists())


if __name__ == "__main__":
    unittest.main()
