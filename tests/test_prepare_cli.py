# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for the combined prepare workflow."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
from collections.abc import Callable
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from media_tool import debugging
from media_tool.lookup import LookupCancelled
from media_tool.metadata import (
    MetadataExecutionError,
    StripOptions,
    StripPlan,
    StripResult,
)
from media_tool.naming import (
    RenameExecution,
    RenameOperation,
    RenamePlan,
    parse_subtitle_metadata,
)
from media_tool.prepare_cli import _embed_subtitles, _strip, main
from media_tool.prepare_transaction import PrepareTransaction
from media_tool.probe import MediaInfo, StreamInfo
from media_tool.subtitles import (
    EmbedOptions,
    EmbedPlan,
    EmbedResult,
    SubtitleSource,
    build_ffmpeg_command,
)
from tests.support import (
    FakeLookupService as _FakeLookupService,
)
from tests.support import (
    case_sensitive_filesystem,
    cli_io,
    embed_result,
    entry_named,
    present,
    temp_output,
)

_DEFAULT = object()


class FakeLookupService(_FakeLookupService):
    def __init__(
        self,
        replacements=None,
        error=None,
        provider=None,
        identifier=None,
    ) -> None:
        super().__init__(
            replacements,
            error,
            provider,
            identifier,
            strict=False,
        )


class PrepareHarness(unittest.TestCase):
    """Drive the prepare CLI with its stages and lookups stubbed.

    Every one of these is bound by ``run_cli`` before the CLI is
    invoked, so tests can assert on them afterwards.
    """

    strip: MagicMock
    embed: MagicMock
    labeler: MagicMock
    create: MagicMock
    confirm: MagicMock

    def temporary_directory(self) -> str:
        """Create a temp directory cleaned up when the test ends."""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return temporary.name

    def run_cli(
        self,
        root: Path,
        arguments: list[str],
        *,
        cwd: Path | None = None,
        service: FakeLookupService | None = None,
        create_error: Exception | None = None,
        answers: list[str] | None = None,
        strip: Callable[[Path, bool], bool | StripResult] | None = None,
        embed: Callable[[Path, object], bool | EmbedResult] | None = None,
        actual_strip: bool = False,
        actual_embed: bool = False,
        labeler: Callable[[Path], str] | None = None,
    ) -> tuple[int, str, str]:
        """Run the prepare CLI with the two stages optionally stubbed.

        ``actual_strip`` and ``actual_embed`` opt into the real stage
        implementations, so the real ``build_strip_plan`` /
        ``execute_strip_plan`` wiring and the
        ``transaction.record_generated`` branches are exercised rather
        than replaced by a mock.
        """

        if actual_strip and strip is not None:
            raise AssertionError("actual_strip conflicts with strip")
        if actual_embed and embed is not None:
            raise AssertionError("actual_embed conflicts with embed")
        with cli_io(cwd or root) as (stdout, stderr):
            with ExitStack() as stack:
                # wraps= rather than leaving the attribute unset: the
                # real stage runs, and the mock still records the calls,
                # so a test can assert on them in either mode.
                self.strip = stack.enter_context(
                    patch(
                        "media_tool.prepare_cli._strip",
                        wraps=_strip,
                    )
                    if actual_strip
                    else patch(
                        "media_tool.prepare_cli._strip",
                        side_effect=strip or (lambda video, keep: True),
                    )
                )
                embed_callable = embed or (lambda video, options: True)
                self.embed = stack.enter_context(
                    patch(
                        "media_tool.prepare_cli._embed_subtitles",
                        wraps=_embed_subtitles,
                    )
                    if actual_embed
                    else patch(
                        "media_tool.prepare_cli._embed_subtitles",
                        side_effect=(
                            lambda video, options, **kwargs: (
                                embed_callable(video, options)
                            )
                        ),
                    )
                )
                self.labeler = stack.enter_context(
                    patch(
                        "media_tool.rename_workflow.movie_version_label",
                        side_effect=labeler
                        or (lambda path: "1080p 2.0ch"),
                    )
                )
                self.create = stack.enter_context(
                    patch(
                        "media_tool.rename_workflow.create_lookup_service",
                        return_value=service,
                        side_effect=create_error,
                    )
                )
                self.confirm = stack.enter_context(
                    patch(
                        "builtins.input",
                        side_effect=answers or ["y"],
                    )
                )
                status = main(arguments)
        return status, stdout.getvalue(), stderr.getvalue()


class TargetFlowTests(PrepareHarness):
    def test_defaults_to_current_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show s01e01.mkv").write_bytes(b"")
            (root / "Show s01e01 ENG.srt").write_bytes(b"")

            status, stdout, stderr = self.run_cli(root, ["--type", "tv"])

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["Show S01E01.en.srt", "Show S01E01.mkv"],
            )
            self.confirm.assert_called_once()
            self.assertIn("Prepared 1 video(s).", stdout)

    def test_explicit_directory_processes_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            library = parent / "library"
            library.mkdir()
            (library / "Show s01e01.mkv").write_bytes(b"")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tv", str(library)],
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                [path.name for path in library.iterdir()],
                ["Show S01E01.mkv"],
            )

    def test_single_video_leaves_unrelated_media_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "Show s01e01.mkv"
            other = root / "Show s01e02.mkv"
            target.write_bytes(b"target")
            other.write_bytes(b"other")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", target.name],
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["Show S01E01.mkv", "Show s01e02.mkv"],
            )
            self.assertEqual(self.strip.call_count, 1)
            self.assertEqual(self.embed.call_count, 1)
            self.assertEqual(
                self.strip.call_args.args[0].name,
                "Show S01E01.mkv",
            )
            self.assertEqual(other.read_bytes(), b"other")

    def test_bare_quality_target_reports_error_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "1080p.mkv"
            video.write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", video.name],
            )

            self.assertEqual(status, 1)
            self.assertNotIn("Traceback", stderr)
            self.assertIn("error:", stderr)
            self.assertEqual(video.read_bytes(), b"video")

    def test_reports_directory_only_rename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show"
            destination = root / "Show (2020)"
            plan = RenamePlan(
                operations=(),
                errors=(),
                directory_operations=(
                    RenameOperation(source=source, destination=destination),
                ),
            )

            with (
                patch(
                    "media_tool.prepare_cli.build_organization_plan",
                    return_value=(plan, None),
                ),
                patch(
                    "media_tool.prepare_cli.execute_rename_plan",
                    return_value=RenameExecution(completed=()),
                ),
            ):
                status, stdout, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 0, stderr)
            self.assertIn("Renamed 0 file(s).", stdout)
            self.assertIn("Moved 1 directory(ies).", stdout)


class ConfirmationTests(PrepareHarness):
    def test_one_confirmation_and_all_renames_precede_remuxes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Show s01e01.mkv", "Show s01e02.mkv"):
                (root / name).write_bytes(b"")

            observations: list[tuple[str, set[str]]] = []

            def strip(video: Path, keep: bool) -> bool:
                observations.append(
                    ("strip", {path.name for path in root.iterdir()})
                )
                return True

            def embed(video: Path, options: object) -> bool:
                observations.append(
                    ("embed", {path.name for path in root.iterdir()})
                )
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=strip,
                embed=embed,
            )

            self.assertEqual(status, 0, stderr)
            self.confirm.assert_called_once()
            expected = {"Show S01E01.mkv", "Show S01E02.mkv"}
            for stage, names in observations:
                self.assertEqual(names, expected, stage)
            self.assertEqual(
                [call.args[0].name for call in self.strip.call_args_list],
                ["Show S01E01.mkv", "Show S01E02.mkv"],
            )

    def test_normalized_files_need_no_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show S01E01.mkv").write_bytes(b"")

            status, _, stderr = self.run_cli(root, ["--type", "tv"])

            self.assertEqual(status, 0, stderr)
            self.confirm.assert_not_called()
            self.strip.assert_called_once()
            self.embed.assert_called_once()

    def test_declining_cancels_all_stages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"unchanged")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                answers=["n"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(source.read_bytes(), b"unchanged")
            self.assertIn("No files renamed.", stdout)
            self.strip.assert_not_called()
            self.embed.assert_not_called()

    def test_validation_error_aborts_before_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            if not case_sensitive_filesystem(root):
                raise unittest.SkipTest(
                    "filesystem folds case; two sources differing only by "
                    "case cannot both exist"
                )
            source = root / "Show s01e01.mkv"
            existing = root / "Show S01E01.mkv"
            source.write_bytes(b"source")
            existing.write_bytes(b"existing")

            status, stdout, stderr = self.run_cli(root, ["--type", "tv"])

            self.assertEqual(status, 1)
            self.assertEqual(stdout, "")
            self.assertIn("overwrite existing", stderr)
            self.confirm.assert_not_called()
            self.strip.assert_not_called()
            self.embed.assert_not_called()
            self.assertEqual(source.read_bytes(), b"source")
            self.assertEqual(existing.read_bytes(), b"existing")


class TvshowPrepareTests(PrepareHarness):
    def test_moves_then_strips_and_embeds(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E02.mkv").write_bytes(b"video")
            (root / "Show.S01E02.en.srt").write_bytes(b"subtitle")
            observed: list[tuple[str, Path]] = []

            def strip(video: Path, keep: bool) -> bool:
                observed.append(("strip", video))
                return True

            def embed(video: Path, options: object) -> bool:
                observed.append(("embed", video))
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow"],
                strip=strip,
                embed=embed,
            )

            self.assertEqual(status, 0, stderr)
            season = root / "Show" / "Season 01"
            expected = season / "Show S01E02.mkv"
            self.assertEqual(
                observed,
                [("strip", expected), ("embed", expected)],
            )
            self.assertTrue((season / "Show S01E02.en.srt").exists())
            self.confirm.assert_called_once()

    def test_year_season_directory_inherits_show_title(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season_root = parent / "Example Documentary" / "S2026"
            season_root.mkdir(parents=True)
            (season_root / "S2026E09 Example Episode.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", str(season_root)],
                cwd=parent,
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                service.calls,
                ["Example Documentary S2026E09 Example Episode"],
            )
            expected = (
                parent
                / "Example Documentary"
                / "Season 2026"
                / "Example Documentary S2026E09 Example Episode.mkv"
            )
            self.assertTrue(expected.exists())
            self.assertFalse((season_root / "Example Documentary").exists())

    def test_declining_does_not_create_folders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show.S01E02.mkv"
            source.write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow"],
                answers=["n"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertTrue(source.exists())
            self.assertFalse((root / "Show").exists())
            self.strip.assert_not_called()
            self.embed.assert_not_called()


class MoviePrepareTests(PrepareHarness):
    def test_organizes_then_strips_and_embeds_with_id(self) -> None:
        service = FakeLookupService(
            {"Movie (2020)": "Official Movie (2020)"},
            provider="tmdb",
            identifier="90011",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Movie.2020.1080p"
            root.mkdir()
            (root / "Movie.2020.mkv").write_bytes(b"video")
            (root / "Movie.2020.en.srt").write_bytes(b"subtitle")
            observed: list[Path] = []

            def strip(video: Path, keep: bool) -> bool:
                observed.append(video)
                return True

            status, _, stderr = self.run_cli(
                parent,
                [
                    "--type",
                    "movie",
                    "--lookup",
                    str(root),
                    "--keep",
                ],
                service=service,
                cwd=parent,
                strip=strip,
            )

            self.assertEqual(status, 0, stderr)
            canonical = parent / "Official Movie (2020) [tmdbid-90011]"
            expected = (
                canonical
                / "Official Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv"
            )
            self.assertEqual(observed, [expected])
            self.assertTrue(expected.exists())
            self.assertTrue(
                (
                    canonical
                    / "Official Movie (2020) [tmdbid-90011].en.srt"
                ).exists()
            )

    def test_upload_descriptor_language_list_prepare(self) -> None:
        service = FakeLookupService(
            {"Example Movie (2001)": "Example Movie (2001)"},
            provider="tmdb",
            identifier="90011",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / (
                "Example Movie - Example Actor 2001 Eng Rus Multi Subs "
                "1080p [Hevc10bit-mp4]"
            )
            root.mkdir()
            (root / f"{root.name}.mp4").write_bytes(b"video")
            (root / "INFO.nfo").write_text("metadata", encoding="utf-8")
            subtitles = root / "Subtitles"
            subtitles.mkdir()
            (subtitles / "Example Movie - Thriller 2001 English.srt").write_bytes(
                b"english"
            )
            (subtitles / "Example Movie - Thriller 2001 Russian.srt").write_bytes(
                b"russian"
            )
            plans: list[EmbedPlan] = []

            def probe(path: Path, **_: object) -> MediaInfo:
                if path.suffix.casefold() in {".srt", ".ass", ".vtt"}:
                    return MediaInfo(
                        streams=(
                            StreamInfo(
                                index=0,
                                codec_type="subtitle",
                                codec_name="subrip",
                            ),
                        )
                    )
                return MediaInfo(
                    streams=(StreamInfo(index=0, codec_type="video"),)
                )

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    parent,
                    ["--type", "movie", "--lookup", str(root)],
                    cwd=parent,
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Example Movie (2001)"])
            canonical = parent / "Example Movie (2001) [tmdbid-90011]"
            expected = (
                canonical
                / "Example Movie (2001) [tmdbid-90011] - 1080p 2.0ch.mp4"
            )
            self.assertTrue(expected.exists())
            self.assertTrue((canonical / "INFO.nfo").exists())
            self.assertTrue(
                (
                    canonical / "Example Movie (2001) [tmdbid-90011].en.srt"
                ).exists()
            )
            self.assertTrue(
                (
                    canonical / "Example Movie (2001) [tmdbid-90011].ru.srt"
                ).exists()
            )
            self.assertFalse(root.exists())
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0].video, expected)
            self.assertEqual(
                [source.path.name for source in plans[0].sources],
                [
                    "Example Movie (2001) [tmdbid-90011].en.srt",
                    "Example Movie (2001) [tmdbid-90011].ru.srt",
                ],
            )

    def test_title_year_upload_prepare(self) -> None:
        service = FakeLookupService(
            {"Example Classic (1982)": "Example Classic (1982)"},
            provider="tmdb",
            identifier="90012",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / (
                "Example Classic - Thriller 1982 Eng Rus Multi Subs "
                "1080p [Hevc10bit-mp4]"
            )
            root.mkdir()
            (root / f"{root.name}.mp4").write_bytes(b"video")
            (root / "INFO.nfo").write_text("metadata", encoding="utf-8")
            subtitles = root / "Subtitles"
            subtitles.mkdir()
            (subtitles / "Example Classic - Thriller 1982 English.srt").write_bytes(
                b"english"
            )
            (subtitles / "Example Classic - Thriller 1982 Russian.srt").write_bytes(
                b"russian"
            )
            plans: list[EmbedPlan] = []

            def probe(path: Path, **_: object) -> MediaInfo:
                if path.suffix.casefold() in {".srt", ".ass", ".vtt"}:
                    return MediaInfo(
                        streams=(
                            StreamInfo(
                                index=0,
                                codec_type="subtitle",
                                codec_name="subrip",
                            ),
                        )
                    )
                return MediaInfo(
                    streams=(StreamInfo(index=0, codec_type="video"),)
                )

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    parent,
                    ["--type", "movie", "--lookup", str(root)],
                    cwd=parent,
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Example Classic (1982)"])
            canonical = parent / "Example Classic (1982) [tmdbid-90012]"
            expected = (
                canonical
                / "Example Classic (1982) [tmdbid-90012] - 1080p 2.0ch.mp4"
            )
            self.assertTrue(expected.exists())
            self.assertTrue((canonical / "INFO.nfo").exists())
            self.assertTrue(
                (
                    canonical / "Example Classic (1982) [tmdbid-90012].en.srt"
                ).exists()
            )
            self.assertTrue(
                (
                    canonical / "Example Classic (1982) [tmdbid-90012].ru.srt"
                ).exists()
            )
            self.assertFalse(root.exists())
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0].video, expected)
            self.assertEqual(
                [source.path.name for source in plans[0].sources],
                [
                    "Example Classic (1982) [tmdbid-90012].en.srt",
                    "Example Classic (1982) [tmdbid-90012].ru.srt",
                ],
            )

    def test_prepare_converts_existing_mov_text_for_mkv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.mp4").write_bytes(b"video")
            (root / "Movie.2020.en.srt").write_bytes(b"subtitle")
            plans: list[EmbedPlan] = []
            commands: list[list[str]] = []

            def probe(path: Path, **_: object) -> MediaInfo:
                if path.suffix.casefold() == ".srt":
                    return MediaInfo(
                        streams=(
                            StreamInfo(
                                index=0,
                                codec_type="subtitle",
                                codec_name="subrip",
                            ),
                        )
                    )
                return MediaInfo(
                    streams=(
                        StreamInfo(
                            index=0,
                            codec_type="video",
                            codec_name="h264",
                        ),
                        StreamInfo(
                            index=1,
                            codec_type="audio",
                            codec_name="aac",
                        ),
                        StreamInfo(
                            index=2,
                            codec_type="subtitle",
                            codec_name="mov_text",
                        ),
                    )
                )

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                commands.append(
                    build_ffmpeg_command(
                        plan,
                        output=temp_output(plan.output),
                    )
                )
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "movie", "--container", "mkv"],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            movie = root / "Movie (2020)"
            expected = movie / "Movie (2020) - 1080p 2.0ch.mp4"
            expected_output = movie / "Movie (2020) - 1080p 2.0ch.mkv"
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0].video, expected)
            self.assertEqual(plans[0].output, expected_output)
            self.assertEqual(plans[0].existing_subtitle_codecs, ("mov_text",))
            command = commands[0]
            self.assertEqual(command[command.index("-c:s:0") + 1], "subrip")
            self.assertEqual(command[command.index("-c:s:1") + 1], "copy")

    def test_movie_lookup_removes_radiance_release_label(self) -> None:
        # Production matcher token only: Radiance is an edition tag in
        # naming.py, not an incidental release name.
        service = FakeLookupService(
            {
                "Example Crime (1967)": (
                    "Example Crime (1967)"
                )
            }
        )
        release_name = (
            "Example.Crime.1967.Radiance."
            "1080p.BluRay.x265.HEVC.FLAC.DUAL-RELGROUP"
        )
        extras = {
            "L'esempio di documentario.mkv": b"feature",
            "L'esempio di approfondimento.mkv": b"featurette",
            "Talking About 'Example Crime'.mkv": b"interview",
            "Trailer.mkv": b"trailer",
        }
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / release_name
            root.mkdir()
            (root / f"{release_name}.mkv").write_bytes(b"video")
            (root / "info.txt").write_bytes(b"notes")
            extras_directory = root / "Extras"
            extras_directory.mkdir()
            for name, content in extras.items():
                (extras_directory / name).write_bytes(content)

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "movie", "--lookup", str(root)],
                service=service,
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                service.calls,
                ["Example Crime (1967)"],
            )
            canonical = parent / "Example Crime (1967)"
            expected = (
                canonical
                / "Example Crime (1967) - 1080p 2.0ch.mkv"
            )
            self.assertTrue(expected.exists())
            self.assertFalse(root.exists())
            prepared_extras = canonical / "Extras"
            self.assertEqual(
                {
                    path.name: path.read_bytes()
                    for path in prepared_extras.iterdir()
                },
                extras,
            )

    def test_prepare_maps_unchanged_file_through_root_rename(self) -> None:
        service = FakeLookupService(
            {"Movie (2020)": "Movie (2020)"},
            provider="tmdb",
            identifier="90011",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Movie (2020)"
            root.mkdir()
            (root / "Movie (2020) - 1080p 2.0ch.mkv").write_bytes(b"video")
            observed: list[Path] = []

            def strip(video: Path, keep: bool) -> bool:
                observed.append(video)
                return True

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "movie", "--lookup", str(root)],
                service=service,
                cwd=parent,
                strip=strip,
            )

            self.assertEqual(status, 0, stderr)
            expected = (
                parent
                / "Movie (2020) [tmdbid-90011]"
                / "Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv"
            )
            self.assertEqual(observed, [expected])
            self.assertTrue(expected.exists())
            self.assertFalse(root.exists())


class SubtitleFlowTests(PrepareHarness):
    def _probe(self, path: Path, **_: object) -> MediaInfo:
        if path.suffix.casefold() in {".srt", ".ass", ".vtt"}:
            return MediaInfo(
                streams=(
                    StreamInfo(
                        index=0,
                        codec_type="subtitle",
                        codec_name="subrip",
                    ),
                )
            )
        return MediaInfo(
            streams=(StreamInfo(index=0, codec_type="video"),)
        )

    def test_post_rename_matching_for_separate_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            for episode in ("01", "02"):
                (root / f"Show s01e{episode}.mkv").write_bytes(b"")
                (subs / f"Show s01e{episode} ENG.srt").write_bytes(b"")

            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(plans), 2)
            by_video = {plan.video.name: plan for plan in plans}
            self.assertEqual(
                set(by_video),
                {"Show S01E01.mkv", "Show S01E02.mkv"},
            )
            for name, plan in by_video.items():
                episode = name.split("E", 1)[1].split(".", 1)[0]
                self.assertEqual(
                    [source.path.name for source in plan.sources],
                    [f"Show S01E{episode}.en.srt"],
                )

    def test_single_video_numeric_subtitle_follows_episode_rename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Episode 01.mkv"
            subtitle = root / "01 ENG.srt"
            video.write_bytes(b"video")
            subtitle.write_bytes(b"subtitle")
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv", video.name],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual((root / "S01E01.mkv").read_bytes(), b"video")
            self.assertFalse(subtitle.exists())
            self.assertEqual(len(plans), 1)
            self.assertEqual(
                [source.path.name for source in plans[0].sources],
                ["S01E01.en.srt"],
            )

    def test_numbered_movie_subtitles_are_inherited_and_embedded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Example.Movie.2023.1080p.mkv"
            video.write_bytes(b"video")
            numbers = {
                "2_English.srt": ("en", "2"),
                "3_English.srt": ("en", "3"),
                "8_Greek.srt": ("el", "8"),
                "10_Spanish.srt": ("es", "10"),
                "11_Finnish.srt": ("fi", "11"),
                "21_Malaysian.srt": ("ms", "21"),
                "22_Bokmal.srt": ("nb", "22"),
            }
            for name in numbers:
                (subs / name).write_bytes(b"subtitle")
            service = FakeLookupService(
                provider="tmdb",
                identifier="90011",
            )
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "movie", "--lookup"],
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Example Movie (2023)"])
            self.assertFalse(subs.exists())
            canonical = root / "Example Movie (2023) [tmdbid-90011]"
            base = "Example Movie (2023) [tmdbid-90011] - 1080p 2.0ch"
            self.assertEqual(len(plans), 1)
            plan = plans[0]
            self.assertEqual(plan.video, canonical / f"{base}.mkv")
            expected = {
                f"{base}.{language}.{number}.srt"
                for language, number in numbers.values()
            }
            self.assertEqual(
                {source.path.name for source in plan.sources},
                expected,
            )
            parsed = {
                source.path.name: parse_subtitle_metadata(source.path.stem)
                for source in plan.sources
            }
            for language, number in numbers.values():
                name = f"{base}.{language}.{number}.srt"
                self.assertEqual(present(parsed[name].language).code, language)
                self.assertEqual(parsed[name].flags[-1], number)

    def test_tvshow_generic_episode_directories_use_season_context(self) -> None:
        service = FakeLookupService(
            provider="tmdb",
            identifier="123",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / (
                "Example.Mystery.1969."
                "(TV Series - Horror - S. 03).720p.BRRip.x264-RELGROUP"
            )
            season = root / "season 3"
            for episode in ("01", "02"):
                episode_dir = season / f"Episode {episode}"
                episode_dir.mkdir(parents=True)
                (episode_dir / f"Episode {episode}.mkv").write_bytes(b"video")
                (episode_dir / f"{episode} ENG.srt").write_bytes(b"subtitle")
                (episode_dir / f"{episode} POR.srt").write_bytes(b"subtitle")
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    parent,
                    [
                        "--type",
                        "tvshow",
                        "--lookup",
                        "--provider",
                        "tmdb",
                        str(root),
                    ],
                    cwd=parent,
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                service.calls,
                [
                    "Example Mystery (1969) S03E01",
                    "Example Mystery (1969) S03E02",
                ],
            )
            canonical = parent / "Example Mystery (1969) [tmdbid-123]"
            self.assertEqual(len(plans), 2)
            for plan in plans:
                episode = plan.video.name.rsplit("E", 1)[1].split(".", 1)[0]
                self.assertEqual(
                    plan.video.parent,
                    canonical / "Season 03",
                )
                self.assertEqual(
                    [source.path.name for source in plan.sources],
                    [
                        f"Example Mystery (1969) S03E{episode}.en.srt",
                        f"Example Mystery (1969) S03E{episode}.pt.srt",
                    ],
                )

    def test_tvshow_moves_language_only_subtitle_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replacements = {}
            for number in ("1", "2"):
                episode = root / f"Example Anthology {number}"
                subs = episode / "Subs"
                subs.mkdir(parents=True)
                (episode / f"Sample {number}.mp4").write_bytes(b"sample")
                name = (
                    f"Example Anthology.{int(number):02d}"
                    ".(Complete-Multisubs).1080p.BRRip.x264-RELGROUP.mp4"
                )
                (episode / name).write_bytes(b"video")
                for code in ("ENG", "FRE", "GRE", "ITA", "POR", "SPA"):
                    (subs / f"{code}.srt").write_bytes(b"subtitle")
                replacements[f"Example Anthology S01E{int(number):02d}"] = (
                    f"Example Anthology (1988) S01E{int(number):02d}"
                )
            service = FakeLookupService(
                replacements,
                provider="tvdb",
                identifier="42",
            )
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tvshow", "--lookup"],
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertNotIn("lookup title is empty", stderr)
            self.assertEqual(len(plans), 2)
            expected_languages = {"en", "fr", "el", "it", "pt", "es"}
            for plan in plans:
                self.assertEqual(
                    plan.video.parent,
                    root / "Example Anthology (1988) [tvdbid-42]" / "Season 01",
                )
                self.assertEqual(
                    {
                        source.path.suffix
                        for source in plan.sources
                    },
                    {".srt"},
                )
                self.assertEqual(len(plan.sources), 6)
                self.assertTrue(
                    all(
                        source.path.stem.rsplit(".", 1)[-1]
                        in expected_languages
                        for source in plan.sources
                    )
                )

    def test_single_tv_video_embeds_language_only_subtitle_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episode = root / "Example Anthology 1"
            subs = episode / "Subs"
            subs.mkdir(parents=True)
            video = (
                episode
                / (
                    "Example Anthology.01.(Complete-Multisubs)"
                    ".1080p.BRRip.x264-RELGROUP.mp4"
                )
            )
            video.write_bytes(b"video")
            (episode / "Sample 1.mp4").write_bytes(b"sample")
            for code in ("ENG", "FRE", "GRE", "ITA", "POR", "SPA"):
                (subs / f"{code}.srt").write_bytes(b"subtitle")
            service = FakeLookupService(
                {
                    "Example Anthology S01E01": (
                        "Example Anthology (1989) S01E01 "
                        "- EXAMPLE ANTHOLOGY, ONE"
                    )
                },
                provider="tvdb",
                identifier="42",
            )
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv", "--lookup", str(video)],
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(plans), 1)
            plan = plans[0]
            self.assertEqual(
                plan.video.name,
                "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.mp4",
            )
            self.assertEqual(len(plan.sources), 6)
            self.assertEqual(
                {
                    source.path.name
                    for source in plan.sources
                },
                {
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.en.srt",
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.es.srt",
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.fr.srt",
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.it.srt",
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.el.srt",
                    "Example Anthology (1989) S01E01 - EXAMPLE ANTHOLOGY, ONE.pt.srt",
                },
            )

    def test_post_tvshow_move_matching_for_separate_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for episode in ("01", "02"):
                (root / f"Show s01e{episode}.mkv").write_bytes(b"")
                (root / f"Show s01e{episode} ENG.srt").write_bytes(b"")

            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tvshow"],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(plans), 2)
            by_video = {plan.video.name: plan for plan in plans}
            self.assertEqual(
                set(by_video),
                {"Show S01E01.mkv", "Show S01E02.mkv"},
            )
            for name, plan in by_video.items():
                episode = name.split("E", 1)[1].split(".", 1)[0]
                self.assertEqual(
                    plan.video.parent,
                    root / "Show" / "Season 01",
                )
                self.assertEqual(
                    [source.path.name for source in plan.sources],
                    [f"Show S01E{episode}.en.srt"],
                )

    def test_versioned_movie_companions_share_folder_and_embed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = (
                root
                / "Example.Ghost.Story.1987.(Example.Site).1080p.BRRip.x264-RELGROUP"
            )
            subs = release / "Subs"
            subs.mkdir(parents=True)
            (
                release
                / (
                    "Example.Ghost.Story.1987.(Example.Site)"
                    ".1080p.BRRip.x264-RELGROUP.mkv"
                )
            ).write_bytes(b"video")
            for code in ("ENG", "FRE", "GRE", "ITA", "POR", "SPA"):
                (subs / f"{code}.srt").write_bytes(b"subtitle")
            service = FakeLookupService(
                {
                    "Example Ghost Story (1987)": (
                        "Example Ghost Story (1987)"
                    )
                },
                provider="tmdb",
                identifier="90013",
            )
            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "movie", "--lookup"],
                    service=service,
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(plans), 1)
            plan = plans[0]
            expected_parent = (
                root / "Example Ghost Story (1987) [tmdbid-90013]"
            )
            self.assertEqual(plan.video.parent, expected_parent)
            self.assertEqual(len(plan.sources), 6)
            self.assertTrue(
                all(
                    source.path.parent == expected_parent
                    for source in plan.sources
                )
            )

    def test_post_rename_matching_for_movie_pack_members(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            for part in ("1", "2"):
                (root / f"Movie.Pack.Part.{part}.2020.1080p.mkv").write_bytes(
                    b""
                )
                (subs / f"Movie.Pack.Part.{part}.2020.en.srt").write_bytes(
                    b""
                )

            plans: list[EmbedPlan] = []

            def execute(
                plan: EmbedPlan,
                **_kwargs: object,
            ) -> EmbedResult:
                plans.append(plan)
                return embed_result(plan)

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=self._probe,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
                side_effect=execute,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "movie"],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(plans), 2)
            by_video = {plan.video.name: plan for plan in plans}
            self.assertEqual(
                set(by_video),
                {
                    "Movie Pack Part 1 (2020) - 1080p 2.0ch.mkv",
                    "Movie Pack Part 2 (2020) - 1080p 2.0ch.mkv",
                },
            )
            for part, plan in zip(
                ("1", "2"),
                sorted(plans, key=lambda item: item.video.name),
            ):
                self.assertEqual(
                    [source.path.name for source in plan.sources],
                    [f"Movie Pack Part {part} (2020).en.srt"],
                )

    def test_no_subtitle_videos_continue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Show s01e01.mkv", "Show s01e02.mkv"):
                (root / name).write_bytes(b"")

            empty_plan = EmbedPlan(
                video=root / "unused.mkv",
                output=root / "unused.mkv",
                output_container="mkv",
                options=EmbedOptions(force=False),
                default_language=None,
                sources=(),
                existing_subtitle_count=0,
                default_source_index=None,
            )
            with patch(
                "media_tool.prepare_cli.build_embed_plan",
                return_value=empty_plan,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan"
            ) as execute:
                status, stdout, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                    actual_embed=True,
                )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(stdout.count("No external subtitles found"), 2)
            self.assertIn("Prepared 2 video(s).", stdout)
            self.assertEqual(self.strip.call_count, 2)
            execute.assert_not_called()


    def test_late_subtitle_input_must_be_backed_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"video")
            subtitle.write_bytes(b"subtitle")
            source = SubtitleSource(
                path=subtitle,
                index_path=None,
                language=None,
                flags=(),
                codec_name="subrip",
                stream_count=1,
                is_image=False,
            )
            plan = EmbedPlan(
                video=video,
                output=video,
                output_container=".mkv",
                options=EmbedOptions(),
                default_language=None,
                sources=(source,),
                existing_subtitle_count=0,
                default_source_index=0,
            )
            stderr = io.StringIO()

            with patch(
                "media_tool.prepare_cli.build_embed_plan",
                return_value=plan,
            ), patch(
                "media_tool.prepare_cli.execute_embed_plan",
            ) as execute, redirect_stderr(stderr):
                result = _embed_subtitles(
                    video,
                    plan.options,
                    protected_paths=frozenset({video.resolve()}),
                )

            self.assertFalse(result)
            execute.assert_not_called()
            self.assertIn(
                "not included in the prepare backup",
                stderr.getvalue(),
            )
            self.assertIn(subtitle.name, stderr.getvalue())


class RealStripStageTests(PrepareHarness):
    """Drive the real ``_strip`` stage through the prepare CLI.

    Everywhere else in this file ``_strip`` is replaced by a mock, so the
    real ``build_strip_plan``/``execute_strip_plan`` wiring and the
    ``record_generated`` branch for a retained backup never run.
    """

    def test_unstrippable_input_fails_the_stage_and_restores(self) -> None:
        """A real plan failure must roll the rename back.

        ``build_strip_plan`` probes the file, so a non-media placeholder
        fails inside the real stage rather than in a mock.
        """

        root = Path(self.temporary_directory())
        source = root / "Show.s01e01.1080p.mkv"
        source.write_bytes(b"not a real matroska file")

        status, _, stderr = self.run_cli(
            root,
            ["--type", "tv"],
            actual_strip=True,
        )

        self.assertEqual(status, 1)
        self.assertIn("cannot prepare metadata plan", stderr)
        # The rename is reversed, so the original name is back.
        self.assertTrue(source.is_file(), sorted(root.iterdir()))
        self.assertEqual(source.read_bytes(), b"not a real matroska file")

    def test_actual_strip_conflicts_with_an_explicit_stub(self) -> None:
        """The harness must not silently ignore conflicting options."""

        root = Path(self.temporary_directory())

        with self.assertRaisesRegex(AssertionError, "actual_strip"):
            self.run_cli(
                root,
                ["--type", "tv"],
                actual_strip=True,
                strip=lambda video, keep: True,
            )


class FailureTests(PrepareHarness):
    def test_invalid_language_aborts_before_any_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--language", "not-a-language"],
            )

            self.assertEqual(status, 1)
            self.assertIn("unknown default language", stderr)
            self.assertEqual(source.read_bytes(), b"original")
            self.assertTrue(entry_named(root, "Show s01e01.mkv"))
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))
            self.confirm.assert_not_called()
            self.strip.assert_not_called()
            self.embed.assert_not_called()

    def test_strip_failure_stops_subtitles_and_later_videos(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Show s01e01.mkv", "Show s01e02.mkv"):
                (root / name).write_bytes(b"")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=lambda video, keep: False,
            )

            self.assertEqual(status, 1)
            self.assertEqual(self.strip.call_count, 1)
            self.embed.assert_not_called()

    def test_embed_failure_stops_later_videos(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Show s01e01.mkv", "Show s01e02.mkv"):
                (root / name).write_bytes(b"")

            status, _, _ = self.run_cli(
                root,
                ["--type", "tv"],
                embed=lambda video, options: False,
            )

            self.assertEqual(status, 1)
            self.assertEqual(self.strip.call_count, 1)
            self.assertEqual(self.embed.call_count, 1)

    def test_metadata_failure_reports_retained_backup(self) -> None:
        # Paths are symbolic here because the planner and executor are
        # both mocked, but they still live under a managed temporary
        # directory so a leaked mock cannot touch the real filesystem.
        directory = Path(self.temporary_directory())
        video = directory / "Movie.mkv"
        backup = directory / "Movie.mkv_20260101-000000.bak"
        stderr = io.StringIO()
        strip_plan = StripPlan(
            source=video,
            kind="video",
            output_format="matroska",
            streams=(),
            options=StripOptions(keep=False),
        )
        with patch(
            "media_tool.prepare_cli.build_strip_plan",
            return_value=strip_plan,
        ), patch(
            "media_tool.prepare_cli.execute_strip_plan",
            side_effect=MetadataExecutionError(
                "ffmpeg failed",
                backup_path=backup,
            ),
        ), redirect_stderr(stderr):
            result = _strip(video, False)

        self.assertFalse(result)
        self.assertIn(f"backup retained: {backup.name}", stderr.getvalue())
        self.assertIn("ffmpeg failed", stderr.getvalue())

    def test_subtitle_failure_reports_backup_directory(self) -> None:
        directory = Path(self.temporary_directory())
        video = directory / "Movie.mkv"
        backup = directory / "backup_20260101-000000"
        source = SubtitleSource(
            path=directory / "Movie.en.srt",
            index_path=None,
            language=None,
            flags=(),
            codec_name="subrip",
            stream_count=1,
            is_image=False,
        )
        plan = EmbedPlan(
            video=video,
            output=video,
            output_container=".mkv",
            options=EmbedOptions(force=False, no_default=False),
            default_language=None,
            sources=(source,),
            existing_subtitle_count=0,
            default_source_index=None,
        )
        from media_tool.subtitles import SubtitleExecutionError

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch(
            "media_tool.prepare_cli.build_embed_plan",
            return_value=plan,
        ), patch(
            "media_tool.prepare_cli.execute_embed_plan",
            side_effect=SubtitleExecutionError(
                "ffmpeg failed",
                completed=(video,),
                backup_dir=backup,
            ),
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            result = _embed_subtitles(video, plan.options)

        self.assertFalse(result)
        self.assertIn(f"backed up: {video.name}", stderr.getvalue())
        self.assertIn(
            f"backup directory: {backup.name}",
            stderr.getvalue(),
        )


class RollbackTests(PrepareHarness):
    @staticmethod
    def replace_bytes(path: Path, data: bytes) -> None:
        temporary = path.with_name(f".{path.name}.test-tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def test_later_failure_restores_all_videos_and_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            originals = {
                "Show s01e01.mkv": b"first original",
                "Show s01e02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)

            def strip(video: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(
                    video,
                    b"stripped " + video.name.encode(),
                )
                return True

            def embed(video: Path, options: object) -> bool:
                del options
                if "E02" in video.name:
                    return False
                self.replace_bytes(
                    video,
                    b"embedded " + video.name.encode(),
                )
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=strip,
                embed=embed,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))
            self.assertFalse(tuple(root.parent.glob("backup_*")))

    def test_rollback_removes_retained_strip_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")
            backup = source.with_name("Show S01E01.mkv_20260101.bak")

            def strip(video: Path, keep: bool) -> StripResult:
                del keep
                backup.write_bytes(video.read_bytes())
                self.replace_bytes(video, b"stripped")
                return StripResult(
                    output=video,
                    backup_path=backup,
                    command=(),
                )

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=strip,
                embed=lambda video, options: False,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse(backup.exists())
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))

    def test_interrupt_during_stage_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            def strip(video: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(video, b"partial")
                raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                self.run_cli(
                    root,
                    ["--type", "tv"],
                    strip=strip,
                )

            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))
            self.assertFalse(tuple(root.parent.glob("backup_*")))

    def test_interrupt_during_rename_rolls_back_earlier_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            originals = {
                "Show s01e01.mkv": b"first original",
                "Show s01e02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)
            failed_source = root / "Show s01e02.mkv"
            original_rename = Path.rename
            original_replace = os.replace

            def interrupt_second(
                source: Path,
                destination: Path,
            ) -> None:
                if source == failed_source:
                    raise KeyboardInterrupt
                original_rename(source, destination)

            # Where the filesystem folds case these renames change
            # capitalisation only, and the executor makes those with
            # os.replace rather than Path.rename. Interrupting one call
            # alone left the other filesystem's run uninterrupted.
            def interrupt_second_replace(
                source: str | os.PathLike[str],
                destination: str | os.PathLike[str],
            ) -> None:
                if Path(source) == failed_source:
                    raise KeyboardInterrupt
                original_replace(source, destination)

            with (
                patch.object(Path, "rename", new=interrupt_second),
                patch.object(os, "replace", new=interrupt_second_replace),
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 1)
            self.assertIn("interrupted", stderr)
            self.assertIn("Rolled back completed renames", stderr)
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))
            self.assertFalse(entry_named(root, "Show S01E02.mkv"))

    def test_canonicalized_season_target_uses_stable_backup_anchor(self) -> None:
        service = FakeLookupService(
            {"Show S01E01": "Show (2020) S01E01"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season = parent / "Show" / "S01"
            season.mkdir(parents=True)
            video = season / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", "--keep", str(season)],
                cwd=parent,
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            canonical = parent / "Show (2020) [tvdbid-42]"
            prepared = (
                canonical / "Season 01" / "Show (2020) S01E01.mkv"
            )
            self.assertEqual(prepared.read_bytes(), b"original")
            self.assertFalse((parent / "Show").exists())
            self.assertFalse(tuple(canonical.glob("backup_*")))
            backups = tuple(parent.glob("backup_*"))
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / video.name).is_file())

    def test_backup_outside_media_tree_is_not_reprocessed(self) -> None:
        service = FakeLookupService(
            {"Show S01E01": "Show (2020) S01E01"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season = parent / "Show" / "S01"
            season.mkdir(parents=True)
            video = season / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            first_status, _, first_stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", "--keep", str(season)],
                cwd=parent,
                service=service,
            )
            self.assertEqual(first_status, 0, first_stderr)

            canonical = parent / "Show (2020) [tvdbid-42]"
            prepared = canonical / "Season 01" / "Show (2020) S01E01.mkv"
            second_status, _, second_stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", "--keep", str(canonical)],
                cwd=parent,
                service=service,
            )

            self.assertEqual(second_status, 0, second_stderr)
            self.assertEqual(
                [call.args[0] for call in self.strip.call_args_list],
                [prepared],
            )
            self.assertEqual(prepared.read_bytes(), b"original")

    def test_debug_season_target_rollback_does_not_recreate_source(self) -> None:
        service = FakeLookupService(
            {"Show": "Show (2020)"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season = parent / "Show" / "S01"
            season.mkdir(parents=True)
            video = season / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            def strip(path: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(path, b"generated")
                return True

            status, _, stderr = self.run_cli(
                parent,
                [
                    "--type",
                    "tvshow",
                    "--lookup",
                    "--debug",
                    str(season),
                ],
                cwd=parent,
                service=service,
                strip=strip,
                embed=lambda path, options: False,
            )

            self.assertEqual(status, 1, stderr)
            self.assertEqual(video.read_bytes(), b"original")
            self.assertTrue(season.is_dir())
            self.assertFalse((parent / "Show (2020) [tvdbid-42]").exists())
            self.assertFalse(tuple((parent / "Show").glob("debug_*")))
            self.assertEqual(len(tuple(parent.glob("debug_*"))), 1)

    def test_unexpected_stage_exception_rolls_back_previous_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            originals = {
                "Show S01E01.mkv": b"first original",
                "Show S01E02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)

            def strip(video: Path, keep: bool) -> bool:
                del keep
                if "E02" in video.name:
                    raise OSError("injected unexpected failure")
                self.replace_bytes(video, b"modified first video")
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=strip,
            )

            self.assertEqual(status, 1)
            self.assertIn("injected unexpected failure", stderr)
            self.assertIn("Rolled back completed prepare stages", stderr)
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)

    def test_rollback_removes_generated_container_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            originals = {
                "Show S01E01.mp4": b"first original",
                "Show S01E02.mp4": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)

            def embed(video: Path, options: object) -> bool | EmbedResult:
                del options
                if "E01" not in video.name:
                    return False
                output = video.with_suffix(".mkv")
                output.write_bytes(b"generated")
                video.unlink()
                return EmbedResult(
                    output=output,
                    backup_dir=video.parent / "backup",
                    completed=(video,),
                    command=(),
                )

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--container", "mkv"],
                embed=embed,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))

    def test_mid_file_failure_after_directory_rename_restores_tree(self) -> None:
        service = FakeLookupService(
            {
                "Show S01E01": "Show (2020) S01E01",
                "Show S01E02": "Show (2020) S01E02",
            },
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            originals = {
                "Show.S01E01.mkv": b"first original",
                "Show.S01E02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)
            canonical = parent / "Show (2020) [tvdbid-42]"
            failed_source = canonical / "Show.S01E02.mkv"
            original_rename = Path.rename

            def fail_second_rename(source: Path, target: Path) -> None:
                if source == failed_source:
                    raise OSError("injected rename failure")
                original_rename(source, target)

            with patch.object(Path, "rename", new=fail_second_rename):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tvshow", "--lookup", str(root)],
                    service=service,
                    cwd=parent,
                )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed renames", stderr)
            self.assertIn("injected rename failure", stderr)
            self.assertFalse(canonical.exists())
            self.assertFalse((root / "Season 1").exists())
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)

    def test_failure_restores_external_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show s01e01.mkv"
            subtitle = subs / "ENG.srt"
            video.write_bytes(b"original video")
            subtitle.write_bytes(b"original subtitle")

            def strip(path: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(path, b"generated video")
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
                strip=strip,
                embed=lambda path, options: False,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertEqual(video.read_bytes(), b"original video")
            self.assertEqual(subtitle.read_bytes(), b"original subtitle")
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))
            self.assertFalse(
                (subs / "Show S01E01.en.srt").exists()
            )

    def test_preflight_rejects_sidecar_not_in_transaction(self) -> None:
        service = FakeLookupService(
            {"Show S01E01": "Correct Show S01E01"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E01.mkv"
            subtitle = root / "Correct Show S01E01.en.srt"
            video.write_bytes(b"original video")
            subtitle.write_bytes(b"original subtitle")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--lookup", video.name],
                service=service,
            )

            self.assertEqual(status, 1)
            self.assertIn(
                "not included in the prepare backup",
                stderr,
            )
            self.assertIn(subtitle.name, stderr)
            self.strip.assert_not_called()
            self.embed.assert_not_called()
            self.assertEqual(video.read_bytes(), b"original video")
            self.assertEqual(subtitle.read_bytes(), b"original subtitle")
            self.assertFalse((root / "Correct Show S01E01.mkv").exists())

    def test_failure_restores_base_named_subtitle_from_subs_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show S01E01.mkv"
            subtitle = subs / "Show S01E01.en.srt"
            video.write_bytes(b"original video")
            subtitle.write_bytes(b"original subtitle")

            def embed(video_path: Path, options: object) -> bool:
                del options
                self.replace_bytes(video_path, b"modified video")
                subtitle.unlink()
                return False

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", video.name],
                embed=embed,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertEqual(video.read_bytes(), b"original video")
            self.assertEqual(subtitle.read_bytes(), b"original subtitle")

    def test_windows_refuses_to_rename_the_working_directory(self) -> None:
        service = FakeLookupService(
            {"Show": "Show (2020)"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            with patch("media_tool.rename_workflow.sys.platform", "win32"):
                status, stdout, stderr = self.run_cli(
                    root,
                    ["--type", "tvshow", "--lookup"],
                    service=service,
                )

            self.assertEqual(status, 1)
            self.assertIn("cannot rename 'Show' from inside it", stderr)
            self.assertIn(f'cd "{parent}"', stderr)
            self.assertNotIn("Planned renames", stdout)
            self.confirm.assert_not_called()
            self.strip.assert_not_called()
            self.assertEqual(video.read_bytes(), b"original")
            self.assertFalse(tuple(parent.glob("Show (2020)*")))

    def test_failure_restores_directory_rename(self) -> None:
        service = FakeLookupService(
            {"Show": "Show (2020)"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            def strip(path: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(path, b"generated")
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", "--lookup", "--debug", str(root)],
                service=service,
                strip=strip,
                embed=lambda path, options: False,
                cwd=parent,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertTrue(root.is_dir())
            self.assertFalse((parent / "Show (2020) [tvdbid-42]").exists())
            self.assertEqual((root / "Show.S01E01.mkv").read_bytes(), b"original")
            self.assertFalse((root / "Season 1").exists())
            debug = tuple(parent.glob("debug_*"))
            self.assertEqual(len(debug), 1)
            artifacts = [
                path
                for path in debug[0].rglob("*")
                if path.is_file() and path.name != "debug.log"
            ]
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0].read_bytes(), b"generated")
            self.assertTrue((debug[0] / "debug.log").is_file())

    def test_failure_after_file_moves_removes_created_directories(self) -> None:
        service = FakeLookupService(
            {
                "Show S01E01": "Show (2020) S01E01",
                "Show S01E02": "Show (2020) S01E02",
            },
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            originals = {
                "Show.S01E01.mkv": b"first original",
                "Show.S01E02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)

            def strip(path: Path, keep: bool) -> bool:
                del keep
                if "E02" in path.name:
                    return False
                self.replace_bytes(path, b"modified first video")
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", "--lookup", str(root)],
                service=service,
                strip=strip,
                cwd=parent,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertFalse((parent / "Show (2020) [tvdbid-42]").exists())
            self.assertFalse((root / "Season 1").exists())
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)

    def test_debug_stage_artifact_stays_outside_rolled_back_directory(self) -> None:
        service = FakeLookupService(
            {"Show": "Show (2020)"},
            provider="tvdb",
            identifier="42",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"original")

            def strip(path: Path, keep: bool) -> bool:
                del keep
                temporary = path.with_name(f"{path.name}.tmp{path.suffix}")
                temporary.write_bytes(b"partial output")
                debugging.preserve_artifact(
                    temporary,
                    label="failed.mkv",
                    anchor=path.parent,
                )
                return False

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", "--lookup", "--debug", str(root)],
                service=service,
                strip=strip,
                embed=lambda path, options: False,
                cwd=parent,
            )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed prepare stages", stderr)
            self.assertTrue(root.is_dir())
            self.assertFalse((parent / "Show (2020) [tvdbid-42]").exists())
            self.assertEqual((root / "Show.S01E01.mkv").read_bytes(), b"original")
            self.assertFalse(tuple(root.glob("debug_*")))
            debug = tuple(parent.glob("debug_*"))
            self.assertEqual(len(debug), 1)
            self.assertTrue((debug[0] / "debug.log").is_file())
            artifacts = [
                path
                for path in debug[0].rglob("*")
                if path.is_file() and path.name != "debug.log"
            ]
            self.assertIn(
                b"partial output",
                [path.read_bytes() for path in artifacts],
            )

    def test_backup_failure_restores_renamed_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            originals = {
                "Show s01e01.mkv": b"first original",
                "Show s01e02.mkv": b"second original",
            }
            for name, data in originals.items():
                (root / name).write_bytes(data)
            original_copy = shutil.copy2
            copies = 0

            def copy_with_failure(
                source: Path,
                destination: Path,
            ) -> Path | str:
                nonlocal copies
                copies += 1
                if copies == 2:
                    raise OSError("injected copy failure")
                return original_copy(source, destination)

            with (
                patch(
                    "media_tool.prepare_transaction.os.link",
                    side_effect=OSError("links unavailable"),
                ),
                patch(
                    "media_tool.prepare_transaction.shutil.copy2",
                    side_effect=copy_with_failure,
                ),
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 1)
            self.assertIn("cannot back up prepare sources", stderr)
            self.assertIn("injected copy failure", stderr)
            self.assertFalse(tuple(parent.glob("backup_*")))
            for name, data in originals.items():
                self.assertEqual((root / name).read_bytes(), data)

    def test_rollback_failure_retains_backup_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            def strip(video: Path, keep: bool) -> bool:
                del keep
                # Replace the file rather than truncating it, which is
                # what the real strip stage does. Writing in place would
                # reach the snapshot through its hardlink and the
                # transaction would reject it as corrupt before the
                # injected failure below could be reached.
                temporary = video.with_name(f".{video.name}.stage")
                temporary.write_bytes(b"modified")
                os.replace(temporary, video)
                return True

            # Patch the restore itself, not os.replace: `os` is a shared
            # module object, so patching its attribute through any
            # module reaches every caller -- including the stage above.
            with patch.object(
                PrepareTransaction,
                "_restore_backup",
                side_effect=OSError("injected restore failure"),
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                    strip=strip,
                    embed=lambda video, options: False,
                )

            self.assertEqual(status, 1)
            self.assertIn("rollback failed", stderr)
            self.assertIn("injected restore failure", stderr)
            self.assertIn("backup directory retained:", stderr)
            backups = tuple(parent.glob("backup_*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                (backups[0] / source.name).read_bytes(),
                b"original",
            )

    def test_rename_rollback_failure_retains_content_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            def strip(video: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(video, b"modified")
                return False

            with patch(
                "media_tool.prepare_cli.rollback_renames",
                return_value=["injected rename rollback failure"],
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                    strip=strip,
                )

            self.assertEqual(status, 1)
            self.assertIn("injected rename rollback failure", stderr)
            self.assertIn("backup directory retained:", stderr)
            self.assertFalse(entry_named(root, "Show s01e01.mkv"))
            self.assertEqual(
                (root / "Show S01E01.mkv").read_bytes(),
                b"original",
            )
            backups = tuple(parent.glob("backup_*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                (backups[0] / source.name).read_bytes(),
                b"original",
            )

    def test_backup_is_opt_in_and_retains_original_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--backup"],
            )

            self.assertEqual(status, 0, stderr)
            backups = tuple(parent.glob("backup_*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                (backups[0] / "Show s01e01.mkv").read_bytes(),
                b"original",
            )
            self.assertTrue(entry_named(root, "Show S01E01.mkv"))

    def test_success_without_backup_removes_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            (root / "Show s01e01.mkv").write_bytes(b"original")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertFalse(tuple(parent.glob("backup_*")))

    def test_debug_failure_preserves_outputs_and_writes_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"original")

            def strip(video: Path, keep: bool) -> bool:
                del keep
                self.replace_bytes(video, b"failed output")
                return True

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--debug"],
                strip=strip,
                embed=lambda video, options: False,
            )

            self.assertEqual(status, 1)
            self.assertEqual(source.read_bytes(), b"original")
            self.assertIn("DEBUG prepare:", stderr)
            debug = tuple(parent.glob("debug_*"))
            self.assertEqual(len(debug), 1)
            self.assertTrue((debug[0] / "debug.log").is_file())
            artifacts = [
                path
                for path in debug[0].rglob("*")
                if path.is_file() and path.name != "debug.log"
            ]
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0].read_bytes(), b"failed output")


class ContainerArgumentTests(PrepareHarness):
    def test_avi_output_container_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit) as raised:
                self.run_cli(
                    Path(directory),
                    ["--type", "tv", "--container", "avi"],
                )

        self.assertEqual(raised.exception.code, 2)
        self.strip.assert_not_called()


class LookupTests(PrepareHarness):
    def test_type_is_required(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit) as raised:
                self.run_cli(Path(directory), [])
        self.assertEqual(raised.exception.code, 2)
        self.strip.assert_not_called()

    def test_defaults_to_tvdb_and_shares_one_service(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Show s01e01.mkv", "Show s01e02.mkv"):
                (root / name).write_bytes(b"")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.args, ("tv", "tvdb"))
        self.assertFalse(self.create.call_args.kwargs["web_fallback"])
        self.assertEqual(
            service.calls,
            ["Show S01E01", "Show S01E02"],
        )

    def test_defaults_to_tmdb_for_movies(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.mkv").write_bytes(b"")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.args, ("movie", "tmdb"))

    def test_strips_540p_release_metadata_before_lookup(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = "Example Movie 1998 540p DVDRip H264 GROUP.mp4"
            (root / filename).write_bytes(b"")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.assertEqual(service.calls, ["Example Movie (1998)"])
        notice = f"Looking up: {filename} -> Example Movie (1998)\n"
        self.assertEqual(stdout.count(notice), 1)

    def test_strips_bfi_upscale_release_metadata_before_lookup(self) -> None:
        service = FakeLookupService(
            {"Example Movie (2020)": "Example Movie (2020)"}
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = (
                "Example.Movie.2020.BFI.Upscale."
                "1080p.DVDRip.x265.HEVC.AAC-SARTRE.mkv"
            )
            (root / filename).write_bytes(b"")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.assertEqual(service.calls, ["Example Movie (2020)"])
        notice = f"Looking up: {filename} -> Example Movie (2020)\n"
        self.assertEqual(stdout.count(notice), 1)

    def test_preserves_dotted_acronym_in_lookup(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = "A.B.Cs.1999.x264.DVDRip-GROUP.mkv"
            (root / filename).write_bytes(b"")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.assertEqual(service.calls, ["A.B.Cs (1999)"])
        notice = f"Looking up: {filename} -> A.B.Cs (1999)\n"
        self.assertEqual(stdout.count(notice), 1)

    def test_cancelled_organizer_lookup_is_not_retried(self) -> None:
        cases = (
            ("movie", "Movie.2020.mkv", ["--type", "movie", "--lookup"]),
            ("tvshow", "Show.S01E01.mkv", ["--type", "tvshow", "--lookup"]),
        )
        for media_type, filename, arguments in cases:
            with self.subTest(media_type=media_type):
                service = FakeLookupService(
                    error=LookupCancelled("lookup cancelled")
                )
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = root / filename
                    source.write_bytes(b"unchanged")

                    status, _, stderr = self.run_cli(
                        root,
                        arguments,
                        service=service,
                    )

                    self.assertEqual(status, 1)
                    self.assertIn("lookup cancelled", stderr)
                    self.assertEqual(len(service.calls), 1)
                    self.confirm.assert_not_called()
                    self.strip.assert_not_called()
                    self.embed.assert_not_called()
                    self.assertEqual(source.read_bytes(), b"unchanged")

    def test_reports_source_and_query_once(self) -> None:
        service = FakeLookupService(
            {"Example Original (1960)": "Example Replacement (1960)"}
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = (
                "Example.Original.1960.(Example.Replacement-Example.Director)."
                "1080p.BRRip.x264-RELGROUP.mkv"
            )
            source = root / filename
            source.write_bytes(b"video")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            notice = f"Looking up: {filename} -> Example Original (1960)\n"
            self.assertEqual(stdout.count(notice), 1)
            self.assertEqual(service.calls, ["Example Original (1960)"])

    def test_provider_restrictions_are_preserved(self) -> None:
        cases = (
            ["--type", "movie", "--lookup", "--provider", "tvdb"],
            ["--type", "tv", "--provider", "tmdb"],
            ["--type", "tv", "--web-fallback"],
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(SystemExit) as raised:
                        self.run_cli(Path(directory), arguments)
                self.assertEqual(raised.exception.code, 2)
                self.create.assert_not_called()
                self.strip.assert_not_called()


if __name__ == "__main__":
    unittest.main()
