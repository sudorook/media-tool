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

# One AAC frame at 44.1 kHz: the largest shift FFmpeg's timestamp
# normalization can introduce for the fixture's audio track.
_MAX_CHAPTER_SHIFT = 1024 / 44100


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
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:s=32x32",
                "-frames:v",
                "1",
                "cover.png",
            ],
            cwd=cls.root,
            check=True,
            capture_output=True,
            text=True,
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
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=16x16:r=10:d=0.2",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-map",
                "2:s:0",
                "-map",
                "4:v:0",
                "-map_chapters",
                "3",
                "-c:v:0",
                "mpeg4",
                "-c:v:1",
                "mjpeg",
                "-c:a",
                "aac",
                "-c:s",
                "srt",
                "-metadata",
                "title=Release.Name.2020.1080p",
                "-metadata",
                "comment=delete me",
                "-metadata",
                "creation_time=2020-01-01T00:00:00Z",
                "-metadata:s:v:0",
                "title=Release.Name.2020.1080p",
                "-metadata:s:v:0",
                "custom=video-custom",
                "-metadata:s:v:0",
                "encoder=evil-video",
                "-metadata:s:v:1",
                "title=MJPEG Video",
                "-metadata:s:v:1",
                "custom=mjpeg-custom",
                "-metadata:s:a:0",
                "title=Main Audio",
                "-metadata:s:a:0",
                "custom=audio-custom",
                "-metadata:s:a:0",
                "encoder=evil-audio",
                "-metadata:s:s:0",
                "title=English",
                "-metadata:s:s:0",
                "language=eng",
                "-metadata:s:s:0",
                "custom=subtitle-custom",
                "-disposition:v:0",
                "default",
                "-disposition:v:1",
                "0",
                "-disposition:s:0",
                "forced",
                "-attach",
                "notes.txt",
                "-metadata:s:t",
                "mimetype=text/plain",
                "-metadata:s:t",
                "filename=notes.txt",
                "-metadata:s:t",
                "custom=attachment-custom",
                "-f",
                "matroska",
                str(cls.fixture),
            ],
            cwd=cls.root,
            check=True,
            capture_output=True,
            text=True,
        )
        cls.cover_fixture = cls.root / "cover-fixture.mp4"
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
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=16x16:r=10:d=0.2",
                "-i",
                "cover.png",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-map",
                "2:v:0",
                "-map",
                "3:v:0",
                "-c:v:0",
                "mpeg4",
                "-c:v:1",
                "mjpeg",
                "-c:v:2",
                "png",
                "-c:a",
                "aac",
                "-disposition:v:2",
                "attached_pic",
                "-metadata",
                "title=Release.Name.2020.1080p",
                "-metadata",
                "comment=delete me",
                "-metadata",
                "creation_time=2020-01-01T00:00:00Z",
                "-metadata:s:v:0",
                "title=Release.Name.2020.1080p",
                "-metadata:s:v:0",
                "custom=video-custom",
                "-metadata:s:v:0",
                "encoder=evil-video",
                "-metadata:s:v:1",
                "title=MJPEG Video",
                "-metadata:s:v:1",
                "custom=mjpeg-custom",
                "-metadata:s:v:1",
                "encoder=evil-mjpeg",
                "-metadata:s:a:0",
                "title=Main Audio",
                "-f",
                "mp4",
                str(cls.cover_fixture),
            ],
            cwd=cls.root,
            check=True,
            capture_output=True,
            text=True,
        )
        cls.data_fixture = cls.root / "data-fixture.mov"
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
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-timecode",
                "01:00:00:00",
                "-metadata",
                "title=Release.Name.2020.1080p",
                "-metadata",
                "comment=delete me",
                "-metadata",
                "creation_time=2020-01-01T00:00:00Z",
                "-metadata:s:v:0",
                "title=Release.Name.2020.1080p",
                "-metadata:s:v:0",
                "encoder=evil-video",
                "-metadata:s:a:0",
                "title=Main Audio",
                "-metadata:s:a:0",
                "encoder=evil-audio",
                "-f",
                "mov",
                str(cls.data_fixture),
            ],
            cwd=cls.root,
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def assert_no_muxer_identity(self, format_tags: dict[str, str]) -> None:
        """No date, and no FFmpeg build beyond Matroska's bare "Lavf".

        FFmpeg writes that one tag into every Matroska file it muxes;
        only the version after it identifies the build.
        """

        self.assertNotIn("creation_time", format_tags)
        self.assertIn(format_tags.get("encoder"), {None, "Lavf"})

    def copy_fixture(
        self,
        name: str,
        *,
        source: Path | None = None,
    ) -> Path:
        destination = self.root / name
        shutil.copy2(source or self.fixture, destination)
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

    def assert_chapters_preserved(
        self,
        before: dict[str, Any],
        after: dict[str, Any],
    ) -> None:
        """Require the chapter marks to survive a remux.

        Count, order, titles and span are compared exactly. Start times
        are allowed to move by up to one audio frame, because FFmpeg 8
        shifts a remuxed file's timestamps by the encoder delay on the
        first audio packet -- 1024 samples at 44.1 kHz for the AAC track
        in the fixture -- and carries the chapters along with them,
        where FFmpeg 9 leaves them alone. The strip command asks for
        neither behaviour; it passes -c copy and takes what the muxer
        does, so pinning the marks to one FFmpeg's choice tests the
        muxer rather than this code.

        A dropped, reordered, retitled or genuinely moved chapter still
        fails.
        """

        original = before["chapters"]
        stripped = after["chapters"]
        self.assertEqual(len(stripped), len(original))
        self.assertEqual(
            [
                chapter.get("tags", {}).get("title")
                for chapter in stripped
            ],
            [
                chapter.get("tags", {}).get("title")
                for chapter in original
            ],
        )
        for was, now in zip(original, stripped, strict=True):
            was_start = float(was["start_time"])
            now_start = float(now["start_time"])
            self.assertAlmostEqual(
                float(now["end_time"]) - now_start,
                float(was["end_time"]) - was_start,
                places=3,
            )
            self.assertLessEqual(
                abs(now_start - was_start),
                _MAX_CHAPTER_SHIFT,
                f"chapter moved from {was_start} to {now_start}",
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
        subtitle = self.stream_by_type(after, "subtitle")
        self.assertEqual(subtitle["disposition"]["forced"], 1)
        attachment = self.stream_by_type(after, "attachment")
        self.assertEqual(attachment["tags"]["filename"], "notes.txt")
        self.assertEqual(attachment["tags"]["mimetype"], "text/plain")
        mjpeg = next(
            stream
            for stream in after["streams"]
            if stream.get("codec_name") == "mjpeg"
        )
        self.assertEqual(mjpeg["tags"]["title"], "MJPEG Video")
        for stream in after["streams"]:
            tags = {
                key.casefold(): value
                for key, value in stream.get("tags", {}).items()
            }
            self.assertNotIn("custom", tags)
            self.assertNotIn("encoder", tags)
        self.assert_chapters_preserved(before, after)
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
        self.assert_no_muxer_identity(format_tags)

    def test_strip_preserves_attached_cover_and_mjpeg_video(self) -> None:
        source = self.copy_fixture(
            "Cover.2020.1080p.BRRip.x264-GROUP.mp4",
            source=self.cover_fixture,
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
        cover = next(
            stream
            for stream in after["streams"]
            if stream["disposition"]["attached_pic"]
        )
        self.assertEqual(cover["codec_name"], "png")
        self.assertNotIn("title", cover.get("tags", {}))
        mjpeg = next(
            stream
            for stream in after["streams"]
            if stream.get("codec_name") == "mjpeg"
        )
        self.assertFalse(mjpeg["disposition"]["attached_pic"])
        for stream in after["streams"]:
            tags = {
                key.casefold(): value
                for key, value in stream.get("tags", {}).items()
            }
            self.assertNotIn("custom", tags)
            self.assertNotIn("encoder", tags)
        format_tags = {
            key.casefold(): value
            for key, value in after["format"].get("tags", {}).items()
        }
        self.assertNotIn("title", format_tags)
        self.assertNotIn("comment", format_tags)
        self.assert_no_muxer_identity(format_tags)

    def test_strip_preserves_data_streams(self) -> None:
        source = self.copy_fixture(
            "Data.2020.1080p.BRRip.x264-GROUP.mov",
            source=self.data_fixture,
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
        data = self.stream_by_type(after, "data")
        self.assertEqual(data["codec_tag_string"], "tmcd")
        data_tags = {
            key.casefold(): value
            for key, value in data.get("tags", {}).items()
        }
        self.assertNotIn("language", data_tags)
        self.assertNotIn("custom", data_tags)
        format_tags = {
            key.casefold(): value
            for key, value in after["format"].get("tags", {}).items()
        }
        self.assertNotIn("title", format_tags)
        self.assertNotIn("comment", format_tags)
        self.assert_no_muxer_identity(format_tags)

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
        forced = [
            stream
            for stream in subtitles
            if stream["disposition"]["forced"]
        ]
        self.assertEqual(len(forced), 1)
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
        self.assert_no_muxer_identity(format_tags)
        self.assertFalse(subtitle.exists())


class RealForceEmbedIntegrationTests(unittest.TestCase):
    """Forced subtitle replacement must keep every copied video packet."""

    def setUp(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg and ffprobe are required")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def make_fixture(self, name: str, video_encoder: str) -> Path:
        path = self.root / name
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
                "-c:v",
                video_encoder,
                "-c:a",
                "aac",
                "-shortest",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return path

    @staticmethod
    def packet_counts(path: Path) -> dict[str, int]:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-count_packets",
                "-show_entries",
                "stream=codec_type,nb_read_packets",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return {
            stream["codec_type"]: int(stream["nb_read_packets"])
            for stream in json.loads(result.stdout)["streams"]
        }

    def force_embed(self, video: Path) -> None:
        plan = build_embed_plan(
            video,
            EmbedOptions(force=True, keep_backup=False),
        )
        self.assertFalse(plan.errors)
        self.assertIsNotNone(execute_embed_plan(plan))
        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(video), "-f", "null", "-"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(decoded.stderr.strip(), "")
        self.assertFalse(tuple(self.root.glob("backup_*")))
        self.assertEqual(list(self.root.glob(".media-tool-*")), [])

    def test_force_keeps_mpeg4_video_unfiltered(self) -> None:
        video = self.make_fixture("Movie.mkv", "mpeg4")
        before = self.packet_counts(video)

        self.force_embed(video)

        after = self.packet_counts(video)
        self.assertGreater(before["video"], 0)
        self.assertEqual(after["video"], before["video"])
        self.assertEqual(after["audio"], before["audio"])

    def test_force_strips_h264_sei_and_keeps_packets(self) -> None:
        encoders = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        if "libx264" not in encoders:
            self.skipTest("ffmpeg was built without libx264")
        video = self.make_fixture("Movie.mkv", "libx264")
        before = self.packet_counts(video)
        # x264 writes its encoder settings into an SEI unit.
        self.assertIn(b"x264 - core", video.read_bytes())

        self.force_embed(video)

        after = self.packet_counts(video)
        self.assertNotIn(b"x264 - core", video.read_bytes())
        self.assertGreater(before["video"], 0)
        self.assertEqual(after["video"], before["video"])
        self.assertEqual(after["audio"], before["audio"])


if __name__ == "__main__":
    unittest.main()
