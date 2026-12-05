# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""End-to-end CLI tests driven against real FFmpeg and ImageMagick.

Every other CLI test replaces at least one stage with a mock, so none of
them prove that a ``media-tool`` invocation transforms a real file. These
run the dispatcher against media synthesized by FFmpeg and assert on the
resulting files, and are skipped when the binaries are unavailable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from media_tool.main import main
from media_tool.probe import MediaProbeError
from media_tool.rename_workflow import movie_version_label
from tests.support import cli_io

SRT_BODY = "1\n00:00:00,000 --> 00:00:00,700\nHello\n"


def has_tools(*names: str) -> bool:
    return all(shutil.which(name) is not None for name in names)


class CliIntegrationBase(unittest.TestCase):
    """Shared fixtures for real-binary CLI runs."""

    @classmethod
    def setUpClass(cls) -> None:
        if not has_tools("ffmpeg", "ffprobe"):
            raise unittest.SkipTest("ffmpeg and ffprobe are required")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def make_video(
        self,
        name: str,
        *,
        directory: Path | None = None,
        duration: str = "1",
        channels: int = 2,
        title: str = "RELEASE.GROUP.TAG",
    ) -> Path:
        """Synthesize a small tagged video with one video and audio stream."""

        target = (directory or self.root) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=duration={duration}:size=320x240:rate=10",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:duration={duration}",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-ac",
                str(channels),
                "-metadata",
                f"title={title}",
                "-metadata",
                "comment=encoded by a release group",
                f"file:{target}",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(target.is_file())
        return target

    def probe(self, path: Path) -> dict[str, Any]:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                (
                    "stream=index,codec_type,codec_name:"
                    "stream_tags=title:format_tags=title,comment"
                ),
                "-of",
                "json",
                f"file:{path}",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        assert isinstance(payload, dict)
        return payload

    def stream_types(self, path: Path) -> list[str]:
        return [
            stream["codec_type"]
            for stream in self.probe(path).get("streams", [])
        ]

    def run_cli(
        self,
        arguments: list[str],
        *,
        cwd: Path | None = None,
        answers: list[str] | None = None,
    ) -> tuple[int, str, str]:
        """Dispatch a real ``media-tool`` invocation, nothing mocked."""

        with cli_io(cwd or self.root) as (stdout, stderr):
            with patch("builtins.input", side_effect=answers or ["y"]):
                status = main(arguments)
        return status, stdout.getvalue(), stderr.getvalue()


class StripCliIntegrationTests(CliIntegrationBase):
    def test_strip_removes_container_tags_and_keeps_streams(self) -> None:
        video = self.make_video("Movie.mkv")
        before = self.probe(video)
        self.assertEqual(
            before["format"]["tags"]["title"],
            "RELEASE.GROUP.TAG",
        )

        status, stdout, stderr = self.run_cli(["strip", video.name])

        self.assertEqual(status, 0, stderr)
        self.assertIn("Wrote:", stdout)
        after = self.probe(video)
        self.assertEqual(after.get("format", {}).get("tags", {}), {})
        self.assertEqual(
            self.stream_types(video),
            ["video", "audio"],
        )

    def test_strip_keep_retains_a_timestamped_backup_file(self) -> None:
        video = self.make_video("Movie.mkv")
        original = video.read_bytes()

        status, stdout, stderr = self.run_cli(["strip", "-k", video.name])

        self.assertEqual(status, 0, stderr)
        backups = sorted(self.root.glob("Movie.mkv_*.bak"))
        self.assertEqual(len(backups), 1, sorted(self.root.iterdir()))
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertIn(f"Backup: {backups[0].name}", stdout)

    def test_strip_handles_non_ascii_paths_through_real_ffmpeg(self) -> None:
        """Exercise ``ffmpeg_path``'s ``file:`` prefix with real bytes.

        Content decoding is covered elsewhere, but no other test sends a
        non-ASCII path through an actual FFmpeg invocation.
        """

        names = [
            "Pelicula Española (2020).mkv",
            "日本語の映画 (2021).mkv",
            "Фильм (2022).mkv",
            "Movie 😀 (2023).mkv",
        ]
        for name in names:
            with self.subTest(name=name):
                video = self.make_video(name)

                status, _, stderr = self.run_cli(["strip", name])

                self.assertEqual(status, 0, stderr)
                self.assertTrue(video.is_file())
                self.assertEqual(
                    self.stream_types(video),
                    ["video", "audio"],
                )

    def test_strip_reports_a_non_media_file_without_touching_it(self) -> None:
        junk = self.root / "notes.mkv"
        junk.write_bytes(b"not actually a matroska file")

        status, _, stderr = self.run_cli(["strip", junk.name])

        self.assertEqual(status, 1)
        self.assertNotEqual(stderr, "")
        self.assertEqual(junk.read_bytes(), b"not actually a matroska file")

    def test_debug_writes_a_log_directory_on_failure(self) -> None:
        """``--debug`` must capture a failing run.

        The debug directory is created only for a non-zero exit, so a
        real failure is required to observe it.
        """

        junk = self.root / "broken.mkv"
        junk.write_bytes(b"not actually a matroska file")

        status, _, _ = self.run_cli(["--debug", "strip", junk.name])

        self.assertEqual(status, 1)
        directories = sorted(self.root.glob("debug_*"))
        self.assertEqual(len(directories), 1, sorted(self.root.iterdir()))
        log = directories[0] / "debug.log"
        self.assertTrue(log.is_file(), sorted(directories[0].iterdir()))
        self.assertIn("broken.mkv", log.read_text(encoding="utf-8"))

    def test_successful_debug_run_writes_no_directory(self) -> None:
        """Match the documented-versus-actual behavior deliberately.

        ``debugging.finish`` only materializes the directory for a
        non-zero status, so a successful ``--debug`` run leaves nothing
        behind.
        """

        video = self.make_video("Movie.mkv")

        status, _, stderr = self.run_cli(["--debug", "strip", video.name])

        self.assertEqual(status, 0, stderr)
        self.assertEqual(sorted(self.root.glob("debug_*")), [])


class VersionLabelIntegrationTests(CliIntegrationBase):
    """Cover ``movie_version_label`` against real ffprobe output.

    Every in-process CLI test patches this function out, so the real
    ``format_version_label(probe_media(path))`` composition was only ever
    exercised indirectly.
    """

    def test_label_reports_resolution_and_channel_layout(self) -> None:
        stereo = self.make_video("Stereo.mkv", channels=2)
        surround = self.make_video("Surround.mkv", channels=6)

        self.assertEqual(movie_version_label(stereo), "240p 2.0ch")
        self.assertEqual(movie_version_label(surround), "240p 5.1ch")

    def test_label_raises_for_a_non_media_file(self) -> None:
        junk = self.root / "broken.mkv"
        junk.write_bytes(b"not actually a matroska file")

        with self.assertRaises(MediaProbeError):
            movie_version_label(junk)

    def test_label_leads_with_the_edition_the_release_names(self) -> None:
        cut = self.make_video("Film.2011.Directors.Cut.1080p.mkv", channels=2)
        plain = self.make_video("Film.2011.REPACK.1080p.mkv", channels=2)

        # The edition is what keeps two cuts of one film off the same
        # name; the REPACK is uploader detail and contributes nothing.
        self.assertEqual(
            movie_version_label(cut), "Director's Cut 240p 2.0ch"
        )
        self.assertEqual(movie_version_label(plain), "240p 2.0ch")

    def test_label_is_stable_when_applied_twice(self) -> None:
        # A second rename pass must not demote the edition or append a
        # second label; the name it already wrote has to read back.
        already = self.make_video(
            "Film (2011) - Director's Cut 240p 2.0ch.mkv", channels=2
        )

        self.assertEqual(
            movie_version_label(already), "Director's Cut 240p 2.0ch"
        )


class ImageStripCliIntegrationTests(CliIntegrationBase):
    """Cover the JPEG branch, which shells out to ImageMagick."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if not (has_tools("magick") or has_tools("convert")):
            raise unittest.SkipTest("ImageMagick is required")

    def make_jpeg(self, name: str) -> Path:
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
                "color=c=blue:s=64x64",
                "-frames:v",
                "1",
                "-metadata",
                "comment=camera metadata",
                f"file:{target}",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return target

    def test_strip_rewrites_a_jpeg_and_keeps_it_decodable(self) -> None:
        image = self.make_jpeg("Poster.jpg")

        status, stdout, stderr = self.run_cli(["strip", image.name])

        self.assertEqual(status, 0, stderr)
        self.assertIn("Wrote:", stdout)
        self.assertTrue(image.is_file())
        self.assertGreater(image.stat().st_size, 0)
        streams = self.probe(image).get("streams", [])
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["codec_type"], "video")


class SubtitlesCliIntegrationTests(CliIntegrationBase):
    def test_subtitles_embeds_a_sidecar_and_removes_it(self) -> None:
        video = self.make_video("Movie.mkv")
        sidecar = self.root / "Movie.en.srt"
        sidecar.write_text(SRT_BODY, encoding="utf-8")

        status, stdout, stderr = self.run_cli(["subtitles", video.name])

        self.assertEqual(status, 0, stderr)
        self.assertIn("Subtitles:", stdout)
        self.assertEqual(
            self.stream_types(video),
            ["video", "audio", "subtitle"],
        )
        self.assertFalse(sidecar.exists())

    def test_subtitles_backup_retains_the_original_and_sidecar(self) -> None:
        video = self.make_video("Movie.mkv")
        sidecar = self.root / "Movie.en.srt"
        sidecar.write_text(SRT_BODY, encoding="utf-8")

        status, _, stderr = self.run_cli(
            ["subtitles", "--backup", video.name],
        )

        self.assertEqual(status, 0, stderr)
        backups = sorted(self.root.glob("backup_*"))
        self.assertEqual(len(backups), 1, sorted(self.root.iterdir()))
        retained = sorted(path.name for path in backups[0].iterdir())
        self.assertIn("Movie.en.srt", retained)
        self.assertIn("Movie.mkv", retained)

    def test_subtitles_without_sidecars_leaves_the_video_alone(self) -> None:
        video = self.make_video("Movie.mkv")
        original = video.read_bytes()

        status, stdout, stderr = self.run_cli(["subtitles", video.name])

        self.assertEqual(status, 0, stderr)
        self.assertEqual(video.read_bytes(), original)
        self.assertIn("no external subtitles found", stdout.casefold())


class PrepareCliIntegrationTests(CliIntegrationBase):
    """Run ``prepare`` with both real stages, nothing mocked.

    ``tests/test_prepare_cli.py`` always replaces ``_strip`` and usually
    replaces ``_embed_subtitles``, so the real
    ``build_strip_plan``/``execute_strip_plan`` wiring and the
    ``record_generated`` branches never run there.
    """

    def test_prepare_renames_strips_and_embeds_in_one_run(self) -> None:
        library = self.root / "movies"
        self.make_video(
            "Example.Movie.2020.1080p.BluRay.x264-RELGROUP.mkv",
            directory=library,
        )
        sidecar = library / (
            "Example.Movie.2020.1080p.BluRay.x264-RELGROUP.en.srt"
        )
        sidecar.write_text(SRT_BODY, encoding="utf-8")

        status, stdout, stderr = self.run_cli(
            ["prepare", "--type", "movie", "movies"],
            answers=["y"],
        )

        self.assertEqual(status, 0, stderr)
        self.assertIn("Prepared 1 video(s).", stdout)

        folder = library / "Example Movie (2020)"
        self.assertTrue(folder.is_dir(), sorted(library.iterdir()))
        videos = sorted(folder.glob("*.mkv"))
        self.assertEqual(len(videos), 1, sorted(folder.iterdir()))

        # Renamed, with the version label from the real ffprobe output.
        self.assertTrue(
            videos[0].name.startswith("Example Movie (2020) - "),
            videos[0].name,
        )
        # Stripped: the release tag is gone from the container.
        after = self.probe(videos[0])
        self.assertEqual(after.get("format", {}).get("tags", {}), {})
        # Embedded: the sidecar became a subtitle stream.
        self.assertEqual(
            self.stream_types(videos[0]),
            ["video", "audio", "subtitle"],
        )
        self.assertFalse(sidecar.exists())
        self.assertEqual(sorted(library.glob("backup_*")), [])

    def test_declined_rename_runs_no_later_stage(self) -> None:
        library = self.root / "movies"
        original_video = self.make_video(
            "Example.Movie.2020.1080p.BluRay.x264-RELGROUP.mkv",
            directory=library,
        )
        original = original_video.read_bytes()

        status, stdout, stderr = self.run_cli(
            ["prepare", "--type", "movie", "movies"],
            answers=["n"],
        )

        self.assertEqual(status, 0, stderr)
        self.assertIn("No files renamed.", stdout)
        self.assertEqual(original_video.read_bytes(), original)
        self.assertEqual(sorted(library.glob("backup_*")), [])

    def test_prepare_keep_retains_the_run_backup(self) -> None:
        library = self.root / "movies"
        self.make_video(
            "Example.Movie.2020.1080p.BluRay.x264-RELGROUP.mkv",
            directory=library,
        )

        status, stdout, stderr = self.run_cli(
            ["prepare", "--type", "movie", "-k", "movies"],
            answers=["y"],
        )

        self.assertEqual(status, 0, stderr)
        backups = sorted(self.root.glob("backup_*"))
        self.assertEqual(len(backups), 1, sorted(self.root.iterdir()))
        self.assertIn("Backup:", stdout)


if __name__ == "__main__":
    unittest.main()
