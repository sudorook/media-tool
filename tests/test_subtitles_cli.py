# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""End-to-end tests for the media-tool subtitles workflow."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_tool.subtitles import EmbedOptions, EmbedPlan
from media_tool.subtitles_cli import _parser
from media_tool.subtitles_cli import main as subtitles_main
from tests.support import needs_shebang_scripts

MODULE = "media_tool.subtitles_cli"
SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src"


class AddSubtitlesCliTests(unittest.TestCase):
    def make_fake_tools(self, directory: Path) -> tuple[Path, Path]:
        bin_dir = directory / "bin"
        bin_dir.mkdir()
        probe = bin_dir / "ffprobe"
        probe.write_text(
            f"""#!{sys.executable}
import json
import sys
from pathlib import Path

path = Path(sys.argv[-1].removeprefix("file:"))
suffix = path.suffix.casefold()
if suffix in {{".avi", ".m4v", ".mkv", ".mp4"}}:
    streams = [
        {{"index": 0, "codec_type": "video", "codec_name": "h264",
          "width": 1920, "height": 1080, "field_order": "progressive",
          "disposition": {{"default": 1, "attached_pic": 0}}}},
        {{"index": 1, "codec_type": "audio", "codec_name": "aac",
          "channels": 2, "channel_layout": "stereo",
          "disposition": {{"default": 1, "attached_pic": 0}}}},
    ]
elif suffix == ".idx":
    streams = [
        {{"index": 0, "codec_type": "subtitle", "codec_name": "dvd_subtitle",
          "disposition": {{"default": 0, "attached_pic": 0}}}},
    ]
elif suffix == ".sup":
    streams = [
        {{"index": 0, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle",
          "disposition": {{"default": 0, "attached_pic": 0}}}},
    ]
else:
    codec = {{
        ".ass": "ass", ".ssa": "ass", ".smi": "sami", ".vtt": "webvtt",
    }}.get(suffix, "subrip")
    streams = [
        {{"index": 0, "codec_type": "subtitle", "codec_name": codec,
          "disposition": {{"default": 0, "attached_pic": 0}}}},
    ]
if "-count_packets" in sys.argv:
    for stream in streams:
        stream["nb_read_packets"] = "10"
print(json.dumps({{"streams": streams}}))
""",
            encoding="utf-8",
        )
        probe.chmod(0o755)

        ffmpeg = bin_dir / "ffmpeg"
        ffmpeg.write_text(
            f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

log = os.environ.get("FAKE_FFMPEG_LOG")
if log:
    Path(log).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
if os.environ.get("FAKE_FFMPEG_FAIL"):
    print("fake ffmpeg failure", file=sys.stderr)
    raise SystemExit(1)
output = Path(sys.argv[-1].removeprefix("file:"))
output.write_bytes(b"remuxed media")
""",
            encoding="utf-8",
        )
        ffmpeg.chmod(0o755)
        return bin_dir, probe

    def run_cleanup(
        self,
        directory: Path,
        args: Sequence[str],
        *,
        bin_dir: Path,
        log: Path,
        fail: bool = False,
    ) -> subprocess.CompletedProcess:
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        python_path = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            os.pathsep.join((str(SOURCE_ROOT), python_path))
            if python_path
            else str(SOURCE_ROOT)
        )
        environment["PATH"] = f"{bin_dir}{os.pathsep}{environment.get('PATH', '')}"
        environment["FAKE_FFMPEG_LOG"] = str(log)
        if fail:
            environment["FAKE_FFMPEG_FAIL"] = "1"
        return subprocess.run(
            [sys.executable, "-m", MODULE, *args],
            cwd=directory,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

    @needs_shebang_scripts
    def test_embeds_subtitle_and_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie (2020) - 1080p 2.0ch.mkv"
            subtitle = root / "Movie (2020).en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nSubtitles by Example Translator\n\n"
                "2\n00:00:03,000 --> 00:00:04,000\nHello\n",
                encoding="utf-8",
            )
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                ["--backup", video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(video.read_bytes(), b"remuxed media")
            self.assertFalse(subtitle.exists())
            backups = tuple(root.glob("backup_*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / video.name).read_bytes(), b"old video")
            self.assertTrue((backups[0] / subtitle.name).exists())
            self.assertIn("Backup: ", result.stdout)
            self.assertIn(f"Backup: {backups[0].name}", result.stdout)

            command = json.loads(log.read_text(encoding="utf-8"))
            self.assertIn("language=eng", command)
            self.assertIn("+default", command)
            self.assertIn("file:" + str(video), command)

    @needs_shebang_scripts
    def test_regional_subtitle_uses_complete_language_tag(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.pt-BR.srt"
            video.write_bytes(b"old video")
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nOlá\n",
                encoding="utf-8",
            )
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                [video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            command = json.loads(log.read_text(encoding="utf-8"))
            self.assertIn("language=por", command)
            self.assertIn("handler_name=Portuguese (BR)", command)
            self.assertNotIn("language=bre", command)

    @needs_shebang_scripts
    def test_shared_subtitle_directory_does_not_consume_other_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Show.S01E01.mkv"
            second = root / "Show.S01E02.mkv"
            first.write_bytes(b"first video")
            second.write_bytes(b"second video")
            subs = root / "Subs"
            subs.mkdir()
            first_subtitle = subs / "Show.S01E01.en.srt"
            second_subtitle = subs / "Show.S01E02.en.srt"
            first_subtitle.write_text("first subtitle", encoding="utf-8")
            second_subtitle.write_text("second subtitle", encoding="utf-8")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                [first.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(first.read_bytes(), b"remuxed media")
            self.assertEqual(second.read_bytes(), b"second video")
            self.assertFalse(first_subtitle.exists())
            self.assertTrue(second_subtitle.exists())
            self.assertEqual(
                second_subtitle.read_text(encoding="utf-8"),
                "second subtitle",
            )

    @needs_shebang_scripts
    def test_success_removes_backup_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                [video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(tuple(root.glob("backup_*")))

    def test_no_subtitles_is_noop_without_probe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"old")
            bin_dir, probe = self.make_fake_tools(root)
            log = root / "ffmpeg.json"
            probe.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
            probe.chmod(0o755)

            result = self.run_cleanup(
                root,
                [video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("nothing to do", result.stdout)
            self.assertFalse(log.exists())
            self.assertEqual(video.read_bytes(), b"old")

    @needs_shebang_scripts
    def test_force_without_external_subtitles_remuxes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"old")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                ["--force", "--backup", video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(video.read_bytes(), b"remuxed media")
            command = json.loads(log.read_text(encoding="utf-8"))
            self.assertIn("filter_units=remove_types=6", command)
            self.assertNotIn("filter_units=remove_types=6|39", command)
            self.assertEqual(len(tuple(root.glob("backup_*"))), 1)

    @needs_shebang_scripts
    def test_ffmpeg_failure_preserves_everything(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                [video.name],
                bin_dir=bin_dir,
                log=log,
                fail=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("fake ffmpeg failure", result.stderr)
            self.assertEqual(video.read_bytes(), b"old")
            self.assertEqual(subtitle.read_text(encoding="utf-8"), "subtitle")
            self.assertFalse(tuple(root.glob("backup_*")))

    def test_invalid_language_fails_before_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"old")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                ["--language", "not-a-language", video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unknown default language", result.stderr)
            self.assertFalse(log.exists())

    def test_requires_video_argument(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(root, [], bin_dir=bin_dir, log=log)

            self.assertEqual(result.returncode, 2)
            self.assertIn("video", result.stderr)

    def test_rejects_unsupported_input_container(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.webm"
            video.write_bytes(b"old")
            bin_dir, _ = self.make_fake_tools(root)
            log = root / "ffmpeg.json"

            result = self.run_cleanup(
                root,
                [video.name],
                bin_dir=bin_dir,
                log=log,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported input container", result.stderr)

    def test_rejects_avi_output_container(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                _parser().parse_args(
                    ["--container", "avi", "Movie.mkv"]
                )

        self.assertEqual(raised.exception.code, 2)
        self.assertIn("invalid choice", stderr.getvalue())

    def test_reports_plan_errors_without_running_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"old")
            plan = EmbedPlan(
                video=video,
                output=video,
                output_container="mkv",
                options=EmbedOptions(),
                default_language=None,
                sources=(),
                existing_subtitle_count=0,
                default_source_index=None,
                errors=("unsupported subtitle stream",),
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch(
                "media_tool.subtitles_cli.build_embed_plan",
                return_value=plan,
            ), patch(
                "media_tool.subtitles_cli.execute_embed_plan"
            ) as execute, redirect_stdout(stdout), redirect_stderr(stderr):
                status = subtitles_main([str(video)])

            self.assertEqual(status, 1)
            self.assertIn("unsupported subtitle stream", stderr.getvalue())
            execute.assert_not_called()
            self.assertEqual(video.read_bytes(), b"old")

    def test_reports_path_resolution_failure(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch(
            "media_tool.subtitles_cli.build_embed_plan",
            side_effect=RuntimeError("symlink loop"),
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            status = subtitles_main(["/media/Movie.mkv"])

        self.assertEqual(status, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("cannot prepare subtitle plan", stderr.getvalue())
        self.assertIn("symlink loop", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
