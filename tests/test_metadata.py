# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for metadata-stripping planning and execution."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from media_tool import debugging
from media_tool.metadata import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    StripPlan,
    StripResult,
    _claim_backup_path,
    _image_executable,
    _install_output,
    _run_command,
    build_image_strip_command,
    build_strip_ffmpeg_command,
    build_strip_plan,
    clean_track_title,
    execute_strip_plan,
)
from media_tool.probe import (
    ChapterInfo,
    MediaInfo,
    MediaProbeError,
    StreamInfo,
    StreamPacketCount,
)
from media_tool.staging import temporary_output_path
from tests.support import make_stream, needs_posix_permissions, temp_output


def option_value(command: list[str], option: str) -> str:
    """Return the argument immediately following one FFmpeg option."""

    return command[command.index(option) + 1]


def option_pairs(command: list[str]) -> list[tuple[str, str]]:
    """Return adjacent FFmpeg option/value pairs."""

    return list(zip(command, command[1:]))


def make_plan(
    source: Path,
    *,
    kind: str = "video",
    output_format: str = "matroska",
    streams: tuple[StreamInfo, ...] = (),
    keep: bool = False,
    chapters: tuple[ChapterInfo, ...] = (),
) -> StripPlan:
    return StripPlan(
        source=source,
        kind=kind,
        output_format=output_format,
        streams=streams,
        options=StripOptions(keep=keep),
        chapters=chapters,
    )


class PlanTests(unittest.TestCase):
    def test_builds_video_plan_with_probe_limits(self) -> None:
        info = MediaInfo(
            streams=(make_stream(0, "video", codec_name="h264"),),
            format_name="matroska,webm",
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.touch()
            with patch(
                "media_tool.metadata.probe_media",
                return_value=info,
            ) as probe:
                plan = build_strip_plan(source)

        self.assertEqual(plan.source, source.resolve())
        self.assertEqual(plan.kind, "video")
        self.assertEqual(plan.output_format, "matroska")
        self.assertEqual(plan.streams, info.streams)
        self.assertFalse(plan.options.keep)
        probe.assert_called_once_with(
            source.resolve(),
            probe_size="1G",
            analyze_duration="1G",
        )

    def test_selects_output_format_from_suffix_and_format_name(self) -> None:
        cases = (
            ("movie.mkv", "matroska,webm", "video", "matroska"),
            ("movie.webm", "matroska,webm", "video", "webm"),
            ("movie.mp4", "mov,mp4,m4a,3gp,3g2,mj2", "video", "mp4"),
            ("movie.m4v", "mov,mp4,m4a,3gp,3g2,mj2", "video", "mp4"),
            ("movie.mov", "mov,mp4,m4a,3gp,3g2,mj2", "video", "mov"),
            ("movie.avi", "avi", "video", "avi"),
            ("poster.jpg", "image2", "image", "image"),
            ("poster.JPEG", "image2", "image", "image"),
        )
        for name, format_name, kind, output_format in cases:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as directory:
                    source = Path(directory, name)
                    source.touch()
                    with patch(
                        "media_tool.metadata.probe_media",
                        return_value=MediaInfo(
                            streams=(),
                            format_name=format_name,
                        ),
                    ):
                        plan = build_strip_plan(
                            source,
                            StripOptions(keep=True),
                        )
                self.assertEqual(plan.kind, kind)
                self.assertEqual(plan.output_format, output_format)
                self.assertTrue(plan.options.keep)

    def test_rejects_missing_unsupported_and_unprobeable_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(MetadataError, "does not exist"):
                build_strip_plan(root / "missing.mkv")

            source = root / "movie.xyz"
            source.touch()
            with patch(
                "media_tool.metadata.probe_media",
                return_value=MediaInfo(
                    streams=(),
                    format_name="unknown",
                ),
            ):
                with self.assertRaisesRegex(MetadataError, "unsupported"):
                    build_strip_plan(source)

            with patch(
                "media_tool.metadata.probe_media",
                side_effect=MediaProbeError("bad probe"),
            ):
                with self.assertRaisesRegex(MetadataError, "bad probe"):
                    build_strip_plan(source)


class TitleTests(unittest.TestCase):
    def test_production_static_encoder_brand_tokens_are_removed(self) -> None:
        # Production matcher tokens only: these names exercise the static
        # denylist in metadata.py, not incidental media filenames.
        source = Path("Movie.2020.mkv")
        cases = (
            ("Main [Kametsu] Audio", "Main Audio"),
            ("Movie [Judas] x264 release", "Movie"),
            ("ISO Media file produced by Google Inc.", ""),
            ("Watch [FFF] here", "Watch here"),
            ("Sujaidr style", "Sujaidr style"),
            ("sujaidr release", ""),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(clean_track_title(title, source), expected)

    def test_production_release_brand_tokens_from_source_are_removed(self) -> None:
        # Production matcher tokens only: YIFY and SARTRE are dynamic
        # denylist entries in metadata.py, not incidental media filenames.
        source = Path("Movie.2020.mkv")
        cases = (
            ("Movie.2020.1080p.BRRip.x264", ""),
            ("Movie.2020 - YIFY", ""),
            ("Movie.2020.GROUP-SARTRE", ""),
            ("Movie.2020.GROUP-WiNTeaM", ""),
            ("movie.2020.anything", "movie.2020.anything"),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(clean_track_title(title, source), expected)

    def test_preserves_unrelated_titles_and_escapes_filename(self) -> None:
        source = Path("Movie+[2020](Final).mkv")
        self.assertEqual(
            clean_track_title("English dialogue", source),
            "English dialogue",
        )
        self.assertEqual(
            clean_track_title("Main Feature", source),
            "Main Feature",
        )
        self.assertEqual(
            clean_track_title("Movie+[2020](Final)", source),
            "",
        )
        self.assertEqual(
            clean_track_title("Movie+[2020](Final) Commentary", source),
            "Movie+[2020](Final) Commentary",
        )

    def test_only_recognizable_source_release_suffixes_are_removed(self) -> None:
        source = Path("Movie.2020.mkv")
        cases = (
            ("Movie.2020", ""),
            ("movie.2020", ""),
            ("Movie.2020.1080p", ""),
            ("Movie.2020.1080p.2.0ch+", ""),
            ("Movie.2020.1080p.BRRip", ""),
            ("Movie.2020.1080p Commentary", "Movie.2020.1080p Commentary"),
            ("Movie.2020 Commentary", "Movie.2020 Commentary"),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(clean_track_title(title, source), expected)


class CommandTests(unittest.TestCase):
    def test_builds_shell_free_ffmpeg_command(self) -> None:
        source = Path("/media/Movie.2020.mkv")
        streams = (
            make_stream(
                0,
                "video",
                codec_name="h264",
                language="eng",
                title="Movie.2020.BRRip",
            ),
            make_stream(
                1,
                "video",
                codec_name="mjpeg",
                title="Poster",
                attached_pic=True,
            ),
            make_stream(2, "audio", language="jpn", title="Main Audio"),
            make_stream(3, "subtitle", language="eng", title="Signs"),
            make_stream(4, "data", title="Menu"),
            make_stream(5, "audio", title="Commentary"),
        )
        plan = make_plan(source, streams=streams)
        output = Path("/media/.Movie.tmp.mkv")

        command = build_strip_ffmpeg_command(plan, output=output)

        self.assertEqual(
            command,
            [
                "ffmpeg",
                "-probesize",
                "1G",
                "-analyzeduration",
                "1G",
                "-v",
                "error",
                "-i",
                f"file:{source}",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "0",
                "-map",
                "0",
                "-c",
                "copy",
                "-map_metadata:s:v:0",
                "-1",
                "-map_metadata:s:v:1",
                "-1",
                "-map_metadata:s:a:0",
                "-1",
                "-map_metadata:s:s:0",
                "-1",
                "-map_metadata:s:d:0",
                "-1",
                "-map_metadata:s:a:1",
                "-1",
                "-metadata:s:v:0",
                "language=eng",
                "-metadata:s:v:0",
                "title=",
                "-metadata:s:v:0",
                "handler_name=",
                "-metadata:s:a:0",
                "language=jpn",
                "-metadata:s:a:0",
                "title=Main Audio",
                "-metadata:s:a:0",
                "handler_name=Main Audio",
                "-metadata:s:s:0",
                "language=eng",
                "-metadata:s:s:0",
                "title=Signs",
                "-metadata:s:s:0",
                "handler_name=Signs",
                "-metadata:s:a:1",
                "title=Commentary",
                "-metadata:s:a:1",
                "handler_name=Commentary",
                "-fflags",
                "+bitexact",
                "-f",
                "matroska",
                "-y",
                f"file:{output}",
            ],
        )
        self.assertNotIn("shell", command)

    def test_preserves_and_infers_attachment_mimetypes(self) -> None:
        source = Path("/media/Movie.2020.mkv")
        streams = (
            make_stream(0, "video", codec_name="h264"),
            make_stream(
                1,
                "attachment",
                codec_name="ttf",
                filename="font.ttf",
            ),
            make_stream(
                2,
                "attachment",
                codec_name="otf",
                mimetype="application/x-custom-font",
                filename="custom.otf",
            ),
            make_stream(3, "attachment", codec_name="bin"),
        )
        plan = make_plan(source, streams=streams)

        command = build_strip_ffmpeg_command(
            plan,
            output=temp_output(plan.source),
        )

        self.assertEqual(
            [
                pair
                for pair in option_pairs(command)
                if pair[0].startswith("-metadata:s:t:")
            ],
            [
                ("-metadata:s:t:0", "filename=font.ttf"),
                ("-metadata:s:t:0", "mimetype=application/x-truetype-font"),
                ("-metadata:s:t:1", "filename=custom.otf"),
                ("-metadata:s:t:1", "mimetype=application/x-custom-font"),
                ("-metadata:s:t:2", "filename=attachment-3.bin"),
                ("-metadata:s:t:2", "mimetype=application/octet-stream"),
            ],
        )
        self.assertIn(("-map", "0"), option_pairs(command))

    def test_preserves_chapter_titles_while_stripping_global_metadata(
        self,
    ) -> None:
        source = Path("/media/Movie.2020.mkv")
        plan = make_plan(
            source,
            chapters=(
                ChapterInfo(title="Chapter One"),
                ChapterInfo(title="Chapter Two"),
            ),
        )

        command = build_strip_ffmpeg_command(
            plan,
            output=temp_output(plan.source),
        )

        pairs = option_pairs(command)
        self.assertIn(("-metadata:c:0", "title=Chapter One"), pairs)
        self.assertIn(("-metadata:c:1", "title=Chapter Two"), pairs)

    def test_non_matroska_output_omits_attachment_mimetypes(self) -> None:
        source = Path("/media/Movie.2020.mp4")
        streams = (
            make_stream(0, "video", codec_name="h264"),
            make_stream(1, "attachment", codec_name="ttf"),
        )
        plan = make_plan(source, output_format="mp4", streams=streams)

        command = build_strip_ffmpeg_command(
            plan,
            output=temp_output(plan.source),
        )

        self.assertFalse(
            any(value.startswith("-metadata:s:t:") for value in command)
        )

    def test_mjpeg_video_is_not_treated_as_cover_art(self) -> None:
        source = Path("/media/Movie.2020.mkv")
        streams = (
            make_stream(
                0,
                "video",
                codec_name="mjpeg",
                title="Main Feature",
            ),
            make_stream(
                1,
                "video",
                codec_name="mjpeg",
                title="Poster",
                attached_pic=True,
            ),
        )
        plan = make_plan(source, streams=streams)

        command = build_strip_ffmpeg_command(
            plan,
            output=temp_output(plan.source),
        )

        pairs = option_pairs(command)
        self.assertIn(("-metadata:s:v:0", "title=Main Feature"), pairs)
        self.assertNotIn(("-metadata:s:v:1", "title=Poster"), pairs)
        self.assertIn("-map_metadata:s:v:1", command)

    def test_writes_to_the_requested_destination(self) -> None:
        source = Path("/media/Movie.2020.mp4")
        plan = make_plan(source, output_format="mp4")
        output = temp_output(source)

        command = build_strip_ffmpeg_command(plan, output=output)

        self.assertEqual(command[-2:], ["-y", f"file:{output}"])
        self.assertEqual(option_value(command, "-f"), "mp4")

    def test_rejects_an_output_equal_to_the_source(self) -> None:
        """The command must never read and write one path.

        ``output`` used to default to ``plan.source``, which combined
        with the unconditional ``-y`` produced a command that truncated
        the file it was reading.
        """

        source = Path("/media/Movie.2020.mp4")
        plan = make_plan(source, output_format="mp4")

        with self.assertRaisesRegex(ValueError, "must differ"):
            build_strip_ffmpeg_command(plan, output=source)

    def test_rejects_wrong_kind_for_command_builders(self) -> None:
        source = Path("/media/file")
        with self.assertRaisesRegex(ValueError, "non-video"):
            build_strip_ffmpeg_command(
                make_plan(source, kind="image"),
                output=temp_output(source),
            )
        with self.assertRaisesRegex(ValueError, "non-image"):
            build_image_strip_command(
                make_plan(source),
                "magick",
                output=Path("/media/out.jpg"),
            )

    def test_builds_image_command(self) -> None:
        plan = make_plan(
            Path("/media/poster.jpg"),
            kind="image",
            output_format="image",
        )

        self.assertEqual(
            build_image_strip_command(
                plan,
                "/bin/magick",
                output=Path("/media/.poster.tmp.jpg"),
            ),
            [
                "/bin/magick",
                str(Path("/media/poster.jpg")),
                "-auto-orient",
                "+profile",
                "!icc,*",
                "-set",
                "comment",
                "",
                str(Path("/media/.poster.tmp.jpg")),
            ],
        )


class CommandExecutionTests(unittest.TestCase):
    def test_run_command_returns_success(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with patch(
            "media_tool.metadata.subprocess.run",
            return_value=completed,
        ) as run:
            result = _run_command(["tool", "arg"], display_path=Path("a.mkv"))

        self.assertIs(result, completed)
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["timeout"], 3600)

    def test_run_command_wraps_timeouts(self) -> None:
        with patch(
            "media_tool.metadata.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["tool"], 120),
        ):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "timed out after 120 seconds",
            ) as raised:
                _run_command(
                    ["tool"],
                    display_path=Path("a.mkv"),
                    timeout=120,
                )

        self.assertEqual(raised.exception.command, ("tool",))

    def test_run_command_wraps_process_failures(self) -> None:
        with patch(
            "media_tool.metadata.subprocess.run",
            side_effect=FileNotFoundError,
        ):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "executable not found",
            ):
                _run_command(["missing"], display_path=Path("a.mkv"))

        with patch(
            "media_tool.metadata.subprocess.run",
            side_effect=OSError("permission denied"),
        ):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "cannot execute",
            ):
                _run_command(["tool"], display_path=Path("a.mkv"))

        completed = subprocess.CompletedProcess(
            [],
            2,
            stdout="",
            stderr=" bad input \n",
        )
        with patch(
            "media_tool.metadata.subprocess.run",
            return_value=completed,
        ):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "bad input",
            ) as raised:
                _run_command(["tool"], display_path=Path("a.mkv"))
        self.assertEqual(raised.exception.command, ("tool",))

    def test_image_executable_prefers_magick_and_reports_missing(self) -> None:
        with patch(
            "media_tool.metadata.shutil.which",
            side_effect=lambda name: f"/bin/{name}" if name == "magick" else None,
        ):
            self.assertEqual(_image_executable(), "/bin/magick")

        # The fallback name is never consulted on Windows, so pin the
        # platform rather than let the host decide what this asserts.
        with patch("media_tool.metadata.sys.platform", "linux"):
            with patch(
                "media_tool.metadata.shutil.which",
                side_effect=lambda name: (
                    f"/bin/{name}" if name == "convert" else None
                ),
            ):
                self.assertEqual(_image_executable(), "/bin/convert")

        with patch("media_tool.metadata.shutil.which", return_value=None):
            with self.assertRaisesRegex(
                MetadataExecutionError,
                "not found",
            ):
                _image_executable()

    def test_convert_is_not_used_on_windows(self) -> None:
        """``convert.exe`` in System32 is the filesystem converter.

        Running that in place of ImageMagick would be far worse than
        reporting the dependency missing, so the ImageMagick 6 fallback
        name is only consulted off Windows.
        """

        queried: list[str] = []

        def which(name: str) -> str | None:
            queried.append(name)
            return f"C:\\\\Windows\\\\System32\\\\{name}.exe"

        with patch("media_tool.metadata.sys.platform", "win32"):
            with patch("media_tool.metadata.shutil.which", side_effect=which):
                self.assertEqual(
                    _image_executable(),
                    "C:\\\\Windows\\\\System32\\\\magick.exe",
                )

        self.assertEqual(queried, ["magick"])

    def test_windows_reports_only_magick_as_missing(self) -> None:
        with patch("media_tool.metadata.sys.platform", "win32"):
            with patch(
                "media_tool.metadata.shutil.which",
                return_value=None,
            ):
                with self.assertRaisesRegex(
                    MetadataExecutionError,
                    r"not found \(magick\)",
                ):
                    _image_executable()


def replace_failing_at(
    source: Path,
    temporary: Path,
    *stages: str,
) -> Callable[[str | Path, str | Path], None]:
    """Stand in for os.replace, failing only at the named stages.

    _install_output makes three moves -- source to backup, temporary
    output over source, backup back over source -- and all three go
    through os.replace, so a test has to say which one it is breaking.
    They are told apart by what is being moved, not by call order, so
    adding a move elsewhere cannot silently retarget a test.
    """

    real_replace = os.replace

    def replace(src: str | Path, dst: str | Path) -> None:
        origin = Path(src)
        if origin == source:
            stage = "backup"
        elif origin == temporary:
            stage = "install"
        else:
            stage = "restore"
        if stage in stages:
            raise OSError(f"{stage} failed")
        real_replace(src, dst)

    return replace


class InstallTests(unittest.TestCase):
    def test_backup_path_claim_never_clobbers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.mkv"
            source.write_bytes(b"original")
            first = root / "Movie.mkv_20200101-000000.bak"
            second = root / "Movie.mkv_20200101-000000.bak-01"
            first.write_bytes(b"first")
            second.write_bytes(b"second")

            with patch(
                "media_tool.metadata.datetime",
            ) as clock:
                clock.now.return_value.strftime.return_value = "20200101-000000"
                claimed = _claim_backup_path(source)

            self.assertEqual(
                claimed,
                root / "Movie.mkv_20200101-000000.bak-02",
            )
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(second.read_bytes(), b"second")
            self.assertEqual(claimed.read_bytes(), b"")

    def test_install_replaces_source_and_removes_backup_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            temporary = Path(directory, "temporary.mkv")
            source.write_bytes(b"original")
            temporary.write_bytes(b"stripped")

            backup = _install_output(source, temporary, keep=False)

            self.assertIsNone(backup)
            self.assertEqual(source.read_bytes(), b"stripped")
            self.assertFalse(temporary.exists())
            self.assertEqual(list(Path(directory).glob("*.bak")), [])

    def test_install_keep_preserves_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            temporary = Path(directory, "temporary.mkv")
            source.write_bytes(b"original")
            temporary.write_bytes(b"stripped")

            backup = _install_output(source, temporary, keep=True)

            assert backup is not None
            self.assertEqual(source.read_bytes(), b"stripped")
            self.assertEqual(backup.read_bytes(), b"original")
            self.assertTrue(backup.name.endswith(".bak"))

    def test_install_restores_source_when_replacement_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            temporary = Path(directory, "temporary.mkv")
            source.write_bytes(b"original")
            temporary.write_bytes(b"stripped")

            with patch(
                "media_tool.metadata.os.replace",
                new=replace_failing_at(source, temporary, "install"),
            ):
                with self.assertRaisesRegex(
                    MetadataExecutionError,
                    "cannot install output",
                ) as raised:
                    _install_output(source, temporary, keep=False)

            self.assertIsNone(raised.exception.backup_path)
            self.assertEqual(source.read_bytes(), b"original")
            self.assertTrue(temporary.exists())

    def test_install_retains_backup_when_restore_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            temporary = Path(directory, "temporary.mkv")
            source.write_bytes(b"original")
            temporary.write_bytes(b"stripped")

            with patch(
                "media_tool.metadata.os.replace",
                new=replace_failing_at(
                    source,
                    temporary,
                    "install",
                    "restore",
                ),
            ):
                with self.assertRaisesRegex(
                    MetadataExecutionError,
                    "backup retained",
                ) as raised:
                    _install_output(source, temporary, keep=False)

            backup = raised.exception.backup_path
            assert backup is not None
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_bytes(), b"original")

    def test_install_reports_source_backup_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            temporary = Path(directory, "temporary.mkv")
            source.write_bytes(b"original")
            temporary.write_bytes(b"stripped")

            with patch(
                "media_tool.metadata.os.replace",
                new=replace_failing_at(source, temporary, "backup"),
            ):
                with self.assertRaisesRegex(
                    MetadataExecutionError,
                    "cannot back up",
                ):
                    _install_output(source, temporary, keep=False)

            self.assertEqual(source.read_bytes(), b"original")


class ExecuteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.packet_counts = (
            StreamPacketCount(0, "video", "h264", 25),
            StreamPacketCount(1, "audio", "aac", 40),
        )
        patcher = patch(
            "media_tool.staging.count_stream_packets",
            return_value=self.packet_counts,
        )
        self.count_packets = patcher.start()
        self.addCleanup(patcher.stop)

    def run_execute(
        self,
        plan: StripPlan,
        *,
        write_output: bool = True,
    ) -> tuple[StripResult, list[list[str]]]:
        commands: list[list[str]] = []

        def fake_run(
            command: list[str],
            *,
            display_path: Path,
            timeout: int,
        ) -> subprocess.CompletedProcess[str]:
            del display_path, timeout
            commands.append(command)
            output = Path(command[-1].removeprefix("file:"))
            if write_output:
                output.write_bytes(b"stripped")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch("media_tool.metadata._run_command", side_effect=fake_run):
            result = execute_strip_plan(plan)
        return result, commands

    def test_executes_ffmpeg_and_atomically_replaces_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(
                source,
                streams=(make_stream(0, "video", language="eng"),),
            )

            result, commands = self.run_execute(plan)

            self.assertEqual(source.read_bytes(), b"stripped")
            self.assertEqual(result.output, source)
            self.assertIsNone(result.backup_path)
            self.assertEqual(len(commands), 1)
            temporary = Path(commands[0][-1].removeprefix("file:"))
            self.assertEqual(temporary.parent.parent, source.parent)
            self.assertTrue(temporary.parent.name.startswith(".media-tool-"))
            self.assertNotEqual(temporary, source)
            self.assertFalse(temporary.exists())
            self.assertEqual(
                list(Path(directory).glob("*.tmp*")),
                [],
            )

    @needs_posix_permissions
    def test_preserves_source_permissions_after_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            source.chmod(0o640)
            plan = make_plan(
                source,
                streams=(make_stream(0, "video", language="eng"),),
            )

            self.run_execute(plan)

            self.assertEqual(source.read_bytes(), b"stripped")
            self.assertEqual(source.stat().st_mode & 0o777, 0o640)

    def test_keep_option_retains_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(source, keep=True)

            result, _ = self.run_execute(plan)

            assert result.backup_path is not None
            self.assertEqual(result.backup_path.read_bytes(), b"original")
            self.assertEqual(source.read_bytes(), b"stripped")

    def test_executes_image_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "poster.jpg")
            source.write_bytes(b"original")
            plan = make_plan(
                source,
                kind="image",
                output_format="image",
            )

            with patch(
                "media_tool.metadata._image_executable",
                return_value="/bin/magick",
            ):
                result, commands = self.run_execute(plan)

            self.assertEqual(
                commands[0][:6],
                [
                    "/bin/magick",
                    str(source),
                    "-auto-orient",
                    "+profile",
                    "!icc,*",
                    "-set",
                ],
            )
            self.assertNotIn("-strip", commands[0])
            self.assertEqual(source.read_bytes(), b"stripped")
            self.assertEqual(result.command[0], "/bin/magick")

    def test_command_build_failure_cleans_temporary_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(source)
            created: list[Path] = []

            def make_output(path: Path) -> Path:
                temporary = temporary_output_path(path)
                created.append(temporary)
                return temporary

            with (
                patch(
                    "media_tool.metadata.temporary_output_path",
                    side_effect=make_output,
                ),
                patch(
                    "media_tool.metadata.build_strip_ffmpeg_command",
                    side_effect=ValueError("bad command"),
                ),
            ):
                with self.assertRaisesRegex(ValueError, "bad command"):
                    execute_strip_plan(plan)

            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())
            self.assertEqual(source.read_bytes(), b"original")

    def test_command_failure_preserves_source_and_cleans_temporary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(source)

            with patch(
                "media_tool.metadata._run_command",
                side_effect=MetadataExecutionError("ffmpeg failed"),
            ):
                with self.assertRaisesRegex(
                    MetadataExecutionError,
                    "ffmpeg failed",
                ):
                    execute_strip_plan(plan)

            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).glob("*.tmp*")), [])

    def test_missing_output_preserves_source_and_cleans_temporary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(source)

            with self.assertRaisesRegex(
                MetadataExecutionError,
                "without creating an output",
            ):
                self.run_execute(plan, write_output=False)

            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).glob("*.tmp*")), [])
            self.assertEqual(list(Path(directory).glob("*.bak")), [])
            self.assertEqual(list(Path(directory).glob(".media-tool-*")), [])

    def assert_verification_failure(
        self,
        fake_count: Callable[..., object],
        message: str,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(
                source,
                streams=(make_stream(0, "video", language="eng"),),
            )
            self.count_packets.side_effect = fake_count

            with self.assertRaisesRegex(
                MetadataExecutionError,
                f"output verification failed: {message}",
            ):
                self.run_execute(plan)

            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).glob("*.bak")), [])
            self.assertEqual(list(Path(directory).glob(".media-tool-*")), [])
            self.assertEqual(
                sorted(path.name for path in Path(directory).iterdir()),
                ["Movie.mkv"],
            )

    def test_packet_count_mismatch_preserves_source(self) -> None:
        dropped = (
            StreamPacketCount(0, "video", "h264", 13),
            StreamPacketCount(1, "audio", "aac", 40),
        )

        def fake_count(path: Path, **kwargs: object) -> object:
            del kwargs
            if path.parent.name.startswith(".media-tool-"):
                return dropped
            return self.packet_counts

        self.assert_verification_failure(fake_count, "video stream 0 differs")

    def test_verification_probe_error_preserves_source(self) -> None:
        def fake_count(path: Path, **kwargs: object) -> object:
            del kwargs
            if not path.parent.name.startswith(".media-tool-"):
                return self.packet_counts
            raise MediaProbeError("ffprobe failed for 'Movie.mkv': boom")

        self.assert_verification_failure(fake_count, ".*boom")

    def test_video_plans_verify_source_then_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.write_bytes(b"original")
            plan = make_plan(source)

            self.run_execute(plan)

            self.assertEqual(self.count_packets.call_count, 2)
            first, second = self.count_packets.call_args_list
            self.assertEqual(first.args[0], source)
            self.assertTrue(second.args[0].parent.name.startswith(".media-tool-"))
            for call in (first, second):
                self.assertEqual(call.kwargs["probe_size"], "1G")
                self.assertEqual(call.kwargs["analyze_duration"], "1G")
                self.assertEqual(call.kwargs["timeout"], 3600)

    def test_image_plans_skip_packet_verification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "poster.jpg")
            source.write_bytes(b"original")
            plan = make_plan(source, kind="image", output_format="image")

            with patch(
                "media_tool.metadata._image_executable",
                return_value="/bin/magick",
            ):
                self.run_execute(plan)

            self.count_packets.assert_not_called()
            self.assertEqual(source.read_bytes(), b"stripped")

    def test_debug_preserves_failed_temporary_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.mkv"
            source.write_bytes(b"original")
            plan = make_plan(source)

            def fail(
                command: list[str],
                *,
                display_path: Path,
                timeout: int,
            ) -> subprocess.CompletedProcess[str]:
                del display_path, timeout
                temporary = Path(command[-1].removeprefix("file:"))
                temporary.write_bytes(b"partial output")
                raise MetadataExecutionError("ffmpeg failed")

            with redirect_stderr(io.StringIO()):
                debugging.configure_debug(True, "test-strip")
                debugging.set_anchor(root)
                try:
                    with patch(
                        "media_tool.metadata._run_command",
                        side_effect=fail,
                    ):
                        with self.assertRaisesRegex(
                            MetadataExecutionError,
                            "ffmpeg failed",
                        ):
                            execute_strip_plan(plan)
                finally:
                    debugging.finish(1, "ffmpeg failed")

            self.assertEqual(source.read_bytes(), b"original")
            debug = tuple(root.glob("debug_*"))
            self.assertEqual(len(debug), 1)
            artifacts = [
                path
                for path in debug[0].rglob("*")
                if path.is_file() and path.name != "debug.log"
            ]
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0].read_bytes(), b"partial output")
            self.assertIn(
                "status: 1",
                (debug[0] / "debug.log").read_text(encoding="utf-8"),
            )

    def test_temporary_output_stays_beside_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.touch()

            temporary = temporary_output_path(source)

            self.assertEqual(temporary.parent.parent, source.parent)
            self.assertTrue(temporary.parent.name.startswith(".media-tool-"))
            self.assertEqual(temporary.suffix, ".mkv")
            self.assertFalse(temporary.exists())
            temporary.parent.rmdir()

    def test_backup_names_are_unique(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "Movie.mkv")
            source.touch()
            first = Path(directory, "Movie.mkv_20200101-000000.bak")
            second = Path(
                directory,
                "Movie.mkv_20200101-000000.bak-01",
            )
            first.touch()
            second.touch()

            with patch(
                "media_tool.metadata.datetime",
            ) as clock:
                clock.now.return_value.strftime.return_value = "20200101-000000"
                candidate = _claim_backup_path(source)

            self.assertEqual(
                candidate,
                Path(
                    directory,
                    "Movie.mkv_20200101-000000.bak-02",
                ),
            )
            # Unlike a plain exists() check, claiming the name creates it.
            self.assertTrue(candidate.is_file())


if __name__ == "__main__":
    unittest.main()
