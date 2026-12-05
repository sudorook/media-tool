# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""End-to-end tests for the media-tool rename workflow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

from media_tool.cli import _rollback_failed_rename
from media_tool.naming import (
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
)
from tests.support import needs_shebang_scripts

MODULE = "media_tool.cli"
SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src"


class VidnameCleanupCliTests(unittest.TestCase):
    def run_cleanup(
        self,
        directory: Path,
        answer: str,
        args: Sequence[str] = ("--type", "movie"),
        *,
        extra_path: Path | None = None,
    ) -> subprocess.CompletedProcess:
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        python_path = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            os.pathsep.join((str(SOURCE_ROOT), python_path))
            if python_path
            else str(SOURCE_ROOT)
        )
        if extra_path is not None:
            environment["PATH"] = (
                f"{extra_path}{os.pathsep}{environment.get('PATH', '')}"
            )
        return subprocess.run(
            [sys.executable, "-m", MODULE, *args],
            cwd=directory,
            input=f"{answer}\n",
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

    def make_fake_ffprobe(self, directory: Path) -> Path:
        bin_dir = directory / "bin"
        bin_dir.mkdir()
        payload = {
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
                },
            ]
        }
        script = bin_dir / "ffprobe"
        script.write_text(
            f"#!{sys.executable}\nprint({json.dumps(payload)!r})\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return bin_dir

    def test_requires_media_type(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.en.srt"
            source.write_text("subtitle", encoding="utf-8")

            result = self.run_cleanup(root, "y", args=())

            self.assertEqual(result.returncode, 2)
            self.assertIn("--type", result.stderr)
            self.assertTrue(source.exists())

    def test_reports_missing_target_as_planning_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            result = self.run_cleanup(
                root,
                "y",
                args=("--type", "movie", "missing"),
            )

            self.assertEqual(result.returncode, 1)
            self.assertIn("cannot resolve target", result.stderr)

    def test_tv_mode_does_not_probe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Example.Comedy.S29E04.1080p.mkv"
            source.write_bytes(b"")

            result = self.run_cleanup(root, "y", args=("--type", "tv"))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((root / "Example Comedy S29E04.mkv").exists())
            self.assertFalse(source.exists())

    def test_subtitle_batch_normalizes_complex_languages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            renames = {
                "SW-ara-full.srt": "SW.ar.srt",
                "SW-por-br-full.srt": "SW.pt-BR.srt",
                "SW-por-pt-full.srt": "SW.pt-PT.srt",
                "SW-spa-es-full.srt": "SW.es-ES.srt",
                "SW-spa-419-full.srt": "SW.es-419.srt",
                "SW-zho-yue-full.srt": "SW.yue.srt",
                "SW-zho-cmn-hant-full.srt": "SW.cmn-Hant.srt",
                "SW-zho-cmn-hans-full.srt": "SW.cmn-Hans.srt",
            }
            for source, _ in renames.items():
                (root / source).write_bytes(b"")

            result = self.run_cleanup(
                root,
                "y",
                args=("--type", "movie"),
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            movie = root / "SW"
            for source, destination in renames.items():
                self.assertFalse((root / source).exists())
                self.assertTrue((movie / destination).exists())

            second = self.run_cleanup(
                root,
                "n",
                args=("--type", "movie"),
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("Nothing to rename.", second.stdout)

    def test_tv_mode_assumes_season_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / (
                "Example Anthology.01.(Complete-Multisubs).1080p."
                "BRRip.x264-RELGROUP.mp4"
            )
            source.write_bytes(b"")

            result = self.run_cleanup(root, "y", args=("--type", "tv"))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((root / "Example Anthology S01E01.mp4").exists())
            self.assertFalse(source.exists())

    @needs_shebang_scripts
    def test_movie_version_label_and_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.1080p.mkv"
            source.write_bytes(b"")
            bin_dir = self.make_fake_ffprobe(root)

            first = self.run_cleanup(root, "y", extra_path=bin_dir)

            self.assertEqual(first.returncode, 0, first.stderr)
            destination = root / "Movie (2020)" / "Movie (2020) - 1080p 5.1ch.mkv"
            self.assertTrue(destination.exists())
            self.assertFalse(source.exists())

            second = self.run_cleanup(root, "y", extra_path=bin_dir)

            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("Nothing to rename", second.stdout)
            self.assertTrue(destination.exists())

    def test_decline_then_accept(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.en.srt"
            source.write_text("subtitle contents", encoding="utf-8")
            notes = root / "notes.txt"
            notes.write_text("notes", encoding="utf-8")

            declined = self.run_cleanup(root, "n")
            self.assertEqual(declined.returncode, 0, declined.stderr)
            self.assertTrue(source.exists())
            self.assertEqual(source.read_text(encoding="utf-8"), "subtitle contents")

            accepted = self.run_cleanup(root, "y")
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            destination = root / "Movie (2020)" / "Movie (2020).en.srt"
            self.assertTrue(destination.exists())
            self.assertFalse(source.exists())
            self.assertEqual(
                destination.read_text(encoding="utf-8"), "subtitle contents"
            )
            self.assertEqual(notes.read_text(encoding="utf-8"), "notes")

    def test_second_run_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.en.srt").write_text("subtitle", encoding="utf-8")

            first = self.run_cleanup(root, "y")
            self.assertEqual(first.returncode, 0, first.stderr)

            second = self.run_cleanup(root, "y")
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("Nothing to rename", second.stdout)
            self.assertTrue((root / "Movie (2020)" / "Movie (2020).en.srt").exists())

    def test_existing_destination_fails_before_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.x264.srt"
            destination = root / "Movie (2020).srt"
            source.write_text("source", encoding="utf-8")
            destination.write_text("destination", encoding="utf-8")

            result = self.run_cleanup(root, "y")

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "destination")
            self.assertNotIn("Rename these files?", result.stdout)

    def test_duplicate_destination_fails_before_rename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Movie.2020.x264.srt"
            second = root / "Movie.2020.WEB-DL.srt"
            first.write_text("first", encoding="utf-8")
            second.write_text("second", encoding="utf-8")

            result = self.run_cleanup(root, "y")

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(first.read_text(encoding="utf-8"), "first")
            self.assertEqual(second.read_text(encoding="utf-8"), "second")

    def test_empty_destination_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "720p.srt"
            source.write_text("subtitles", encoding="utf-8")

            result = self.run_cleanup(root, "y")

            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(source.exists())
            self.assertFalse((root / ".srt").exists())

    def test_failed_rename_rollback_removes_created_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.srt"
            source.write_text("original", encoding="utf-8")
            organized = root / "Movie (2020)"
            destination = organized / "Movie (2020).srt"
            organized.mkdir()
            source.rename(destination)
            operation = RenameOperation(
                source=source,
                destination=destination,
            )
            plan = RenamePlan(operations=(operation,), errors=())
            error = RenameExecutionError(
                "simulated failure",
                (operation,),
                created_directories=(organized,),
            )

            stderr = StringIO()
            with redirect_stderr(stderr):
                _rollback_failed_rename(plan, error)

            self.assertIn("Rolled back completed renames.", stderr.getvalue())
            self.assertEqual(source.read_text(encoding="utf-8"), "original")
            self.assertFalse(organized.exists())


if __name__ == "__main__":
    unittest.main()
