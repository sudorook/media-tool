# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Integration tests for opt-in provider lookup in media-tool rename."""

from __future__ import annotations

import io
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_tool.cli import main
from media_tool.lookup import LookupCancelled, MediaLookupError, ProviderMatch
from media_tool.naming import (
    RenameExecution,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    TitleMetadata,
)
from media_tool.rename_workflow import (
    select_episode_match,
    select_provider_match,
)
from tests.support import FakeLookupService as _FakeLookupService
from tests.support import cli_io, entry_named, needs_literal_names


class FakeLookupService(_FakeLookupService):
    def __init__(self, replacements=None, error=None) -> None:
        super().__init__(replacements, error, strict=True)


class FakeMetadataLookupService(FakeLookupService):
    def __init__(self, replacements, provider, identifier) -> None:
        super().__init__(replacements)
        self.provider = provider
        self.identifier = identifier

    def resolve_name(self, title: str) -> TitleMetadata:
        return TitleMetadata(
            self.resolve_title(title),
            self.provider,
            self.identifier,
        )


class CliHarness(unittest.TestCase):
    def run_cli(
        self,
        root: Path,
        arguments: list[str],
        *,
        service: FakeLookupService | None = None,
        answers: list[str] | None = None,
        create_error: Exception | None = None,
        cwd: Path | None = None,
        labeler: Callable[[Path], str] | None = None,
    ) -> tuple[int, str, str]:
        with cli_io(cwd or root) as (stdout, stderr):
            with patch(
                "media_tool.rename_workflow.movie_version_label",
                side_effect=labeler or (lambda path: "1080p 2.0ch"),
            ) as label, patch(
                "media_tool.rename_workflow.create_lookup_service",
                return_value=service,
                side_effect=create_error,
            ) as create, patch(
                "builtins.input",
                side_effect=answers or ["y"],
            ) as confirm:
                self.create = create
                self.labeler = label
                self.confirm = confirm
                status = main(arguments)
        return status, stdout.getvalue(), stderr.getvalue()


class RenameReportingTests(CliHarness):
    def test_reports_directory_only_rename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show S01E01.mkv").write_bytes(b"video")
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
                    "media_tool.cli.build_organization_plan",
                    return_value=(plan, None),
                ),
                patch(
                    "media_tool.cli.execute_rename_plan",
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

    def test_reports_mixed_directory_and_file_renames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"video")
            destination = root / "Show S01E01.mkv"
            directory_source = root / "Show"
            directory_destination = root / "Show (2020)"
            operation = RenameOperation(
                source=source,
                destination=destination,
            )
            plan = RenamePlan(
                operations=(operation,),
                errors=(),
                directory_operations=(
                    RenameOperation(
                        source=directory_source,
                        destination=directory_destination,
                    ),
                ),
            )

            with (
                patch(
                    "media_tool.cli.build_organization_plan",
                    return_value=(plan, None),
                ),
                patch(
                    "media_tool.cli.execute_rename_plan",
                    return_value=RenameExecution(completed=(operation,)),
                ),
            ):
                status, stdout, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 0, stderr)
            self.assertIn("Renamed 1 file(s).", stdout)
            self.assertIn("Moved 1 directory(ies).", stdout)


class RenameRollbackTests(CliHarness):
    def test_failed_rename_rolls_back_completed_operation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"episode")

            def fail(plan):
                operation = plan.operations[0]
                operation.source.rename(operation.destination)
                raise RenameExecutionError(
                    "simulated failure",
                    (operation,),
                )

            with patch(
                "media_tool.cli.execute_rename_plan",
                side_effect=fail,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed renames.", stderr)
            self.assertEqual(source.read_bytes(), b"episode")
            self.assertTrue(entry_named(root, "Show s01e01.mkv"))
            self.assertFalse(entry_named(root, "Show S01E01.mkv"))

    def test_failed_rename_removes_created_destination_parents(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"episode")
            organized = root / "Show"
            season = organized / "Season 1"
            destination = season / "Show S01E01.mkv"

            def fail(plan):
                del plan
                season.mkdir(parents=True)
                source.rename(destination)
                operation = RenameOperation(
                    source=source,
                    destination=destination,
                )
                raise RenameExecutionError(
                    "simulated failure",
                    (operation,),
                    created_directories=(organized, season),
                )

            with patch(
                "media_tool.cli.execute_rename_plan",
                side_effect=fail,
            ):
                status, _, stderr = self.run_cli(
                    root,
                    ["--type", "tv"],
                )

            self.assertEqual(status, 1)
            self.assertIn("Rolled back completed renames.", stderr)
            self.assertEqual(source.read_bytes(), b"episode")
            self.assertFalse(organized.exists())


class LookupArgumentTests(CliHarness):
    def test_defaults_to_tvdb_for_tv_lookup(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            status, _, stderr = self.run_cli(
                Path(directory),
                ["--type", "tv", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.create.assert_called_once_with(
            "tv",
            "tvdb",
            web_fallback=False,
            selector=select_provider_match,
            episode_selector=select_episode_match,
        )

    def test_defaults_to_tmdb_for_movie_lookup(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            status, _, stderr = self.run_cli(
                Path(directory),
                ["--type", "movie", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.create.assert_called_once_with(
            "movie",
            "tmdb",
            web_fallback=False,
            selector=select_provider_match,
            episode_selector=select_episode_match,
        )

    def test_requires_lookup_for_provider_and_fallback(self) -> None:
        cases = (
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

    def test_rejects_removed_refresh_option(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit) as raised:
                self.run_cli(
                    Path(directory),
                    ["--type", "tv", "--lookup", "--provider", "tmdb", "--refresh"],
                )
        self.assertEqual(raised.exception.code, 2)
        self.create.assert_not_called()

    def test_rejects_tvdb_movies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit) as raised:
                self.run_cli(
                    Path(directory),
                    ["--type", "movie", "--lookup", "--provider", "tvdb"],
                )
        self.assertEqual(raised.exception.code, 2)
        self.create.assert_not_called()

    def test_offline_mode_needs_no_provider(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie (2020).mkv").write_bytes(b"")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "tv"],
            )

        self.assertEqual(status, 0)
        self.assertIn("Nothing to rename", stdout)
        self.assertEqual(stderr, "")
        self.create.assert_not_called()

    def test_passes_lookup_configuration(self) -> None:
        service = FakeLookupService()
        with tempfile.TemporaryDirectory() as directory:
            status, _, _ = self.run_cli(
                Path(directory),
                [
                    "--type",
                    "tv",
                    "--lookup",
                    "--provider",
                    "tvdb",
                    "--web-fallback",
                ],
                service=service,
            )

        self.assertEqual(status, 0)
        self.create.assert_called_once_with(
            "tv",
            "tvdb",
            web_fallback=True,
            selector=select_provider_match,
            episode_selector=select_episode_match,
        )


class TargetTests(CliHarness):
    def test_explicit_directory_renames_all_direct_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            library = parent / "Example Mystery s02e12"
            library.mkdir()
            for name in (
                "Example Mystery s02e12 ENG.srt",
                "Example Mystery s02e12 POR.srt",
                "Example Mystery s02e12.mkv",
                "Example Mystery s02e13.mkv",
            ):
                (library / name).write_bytes(b"")

            status, stdout, stderr = self.run_cli(
                parent,
                ["--type", "tv", str(library)],
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertIn("Example Mystery S02E12.mkv", stdout)
            self.assertEqual(
                sorted(path.name for path in library.iterdir()),
                [
                    "Example Mystery S02E12.en.srt",
                    "Example Mystery S02E12.mkv",
                    "Example Mystery S02E12.pt.srt",
                    "Example Mystery S02E13.mkv",
                ],
            )
        self.create.assert_not_called()

    def test_single_video_renames_only_its_companions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            library = parent / "Example Mystery s02e12"
            library.mkdir()
            target = library / "Example Mystery s02e12.mkv"
            subtitle = library / "Example Mystery s02e12 ENG.srt"
            other = library / "Example Mystery s02e13.mkv"
            other_subtitle = library / "Example Mystery s02e13 ENG.srt"
            outside = parent / "Other.2020.mkv"
            for path in (target, subtitle, other, other_subtitle, outside):
                path.write_bytes(b"")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tv", str(target)],
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                sorted(path.name for path in library.iterdir()),
                [
                    "Example Mystery S02E12.en.srt",
                    "Example Mystery S02E12.mkv",
                    "Example Mystery s02e13 ENG.srt",
                    "Example Mystery s02e13.mkv",
                ],
            )
            self.assertEqual(outside.read_bytes(), b"")
        self.create.assert_not_called()

    def test_single_video_skips_unrelated_probe_and_lookup(self) -> None:
        service = FakeLookupService({"Movie (2020)": "Movie (2020)"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "Movie.2020.1080p.mkv"
            subtitle = root / "Movie.2020.1080p.en.srt"
            unrelated = root / "Other.2020.1080p.mkv"
            for path in (target, subtitle, unrelated):
                path.write_bytes(b"")

            status, _, stderr = self.run_cli(
                root,
                [
                    "--type",
                    "movie",
                    "--lookup",
                    "--provider",
                    "tmdb",
                    target.name,
                ],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Movie (2020)"])
            self.assertEqual(
                [
                    call.args[0].name
                    for call in self.labeler.call_args_list
                ],
                [target.name],
            )
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["Movie (2020)", "Other.2020.1080p.mkv"],
            )
            self.assertEqual(
                sorted(
                    path.name for path in (root / "Movie (2020)").iterdir()
                ),
                [
                    "Movie (2020) - 1080p 2.0ch.mkv",
                    "Movie (2020).en.srt",
                ],
            )

    def test_recursive_tree_renames_nested_episode_packs(self) -> None:
        for target in ([], ["."]):
            with self.subTest(target=target):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    episode_dirs = (
                        "Example Mystery s02e12",
                        "Example Mystery s02e13",
                    )
                    for episode_dir in episode_dirs:
                        folder = root / episode_dir
                        folder.mkdir()
                        for name in (
                            f"{episode_dir} ENG.srt",
                            f"{episode_dir} POR.srt",
                            f"{episode_dir}.mkv",
                        ):
                            (folder / name).write_bytes(b"")
                    sample = root / "Sample.mkv"
                    sample.write_bytes(b"sample")

                    status, stdout, stderr = self.run_cli(
                        root,
                        ["--type", "tv", *target],
                    )

                    self.assertEqual(status, 0, stderr)
                    self.assertIn("Example Mystery S02E12.mkv", stdout)
                    self.assertIn("Example Mystery S02E13.mkv", stdout)
                    for episode_dir in episode_dirs:
                        episode = episode_dir.rsplit("e", 1)[1]
                        self.assertEqual(
                            sorted(
                                path.name
                                for path in (root / episode_dir).iterdir()
                            ),
                            [
                                f"Example Mystery S02E{episode}.en.srt",
                                f"Example Mystery S02E{episode}.mkv",
                                f"Example Mystery S02E{episode}.pt.srt",
                            ],
                        )
                    self.assertEqual(sample.read_bytes(), b"sample")
                self.create.assert_not_called()

    def test_recursive_lookup_skips_extras_directory(self) -> None:
        service = FakeLookupService(
            {"Example Film (1985)": "Example Film (1985)"}
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Example.Film.1985.1080p.mkv").write_bytes(b"")
            (root / "sample.mkv").write_bytes(b"")
            (root / "info.txt").write_text("notes", encoding="utf-8")
            extras = root / "Extras"
            extras.mkdir()
            for name in (
                "How 'Example Film' Was Filmed.mkv",
                "Interview with Example Cinematographer.mkv",
                "Trailer.mkv",
            ):
                (extras / name).write_bytes(b"extra")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Example Film (1985)"])
            self.confirm.assert_called_once()
            self.assertNotIn("Example Cinematographer", stdout)
            self.assertEqual(
                sorted(path.name for path in extras.iterdir()),
                [
                    "How 'Example Film' Was Filmed.mkv",
                    "Interview with Example Cinematographer.mkv",
                    "Trailer.mkv",
                ],
            )
            self.assertTrue(
                all(
                    path.read_bytes() == b"extra"
                    for path in extras.iterdir()
                )
            )

    def test_multi_season_tree_uses_one_combined_plan(self) -> None:
        service = FakeLookupService(
            {
                "Example Series S01E01 Home": "Example Series (2020) S01E01 - Home",
                "Example Series S02E01 Example Return": (
                    "Example Series (2020) S02E01 - Example Return"
                ),
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for season, episode, title in (
                ("Season 1", "01", "Home"),
                ("Season 2", "01", "Example Return"),
            ):
                folder = root / season
                folder.mkdir()
                number = int(season.rsplit(" ", 1)[1])
                name = (
                    f"Example Series S{number:02}E{episode} {title}.mkv"
                )
                (folder / name).write_bytes(
                    b""
                )
            sample = root / "Sample.mkv"
            sample.write_bytes(b"sample")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "tv", "--lookup", "."],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(stdout.count("Planned renames:"), 1)
            self.confirm.assert_called_once()
            self.assertEqual(
                (
                    root
                    / "Season 1"
                    / "Example Series (2020) S01E01 - Home.mkv"
                ).read_bytes(),
                b"",
            )
            self.assertEqual(
                (
                    root
                    / "Season 2"
                    / "Example Series (2020) S02E01 - Example Return.mkv"
                ).read_bytes(),
                b"",
            )
            self.assertEqual(sample.read_bytes(), b"sample")
            self.assertEqual(
                sorted(service.calls),
                ["Example Series S01E01 Home", "Example Series S02E01 Example Return"],
            )

    def test_invalid_target_fails_before_lookup(self) -> None:
        cases = (
            ("missing.mkv", "target does not exist"),
            ("notes.txt", "target is not a supported video"),
        )
        for target, expected in cases:
            with self.subTest(target=target):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / "notes.txt").write_text("notes", encoding="utf-8")
                    status, stdout, stderr = self.run_cli(
                        root,
                        [
                            "--type",
                            "movie",
                            "--lookup",
                            "--provider",
                            "tmdb",
                            target,
                        ],
                    )

                self.assertEqual(status, 1)
                self.assertEqual(stdout, "")
                self.assertIn(expected, stderr)
                self.create.assert_not_called()


class TvshowTargetTests(CliHarness):
    def test_organizes_single_episode_and_companion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E02.mkv").write_bytes(b"video")
            (root / "Show.S01E02.en.srt").write_bytes(b"subtitle")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "tvshow"],
            )

            self.assertEqual(status, 0, stderr)
            season = root / "Show" / "Season 01"
            self.assertEqual(
                (season / "Show S01E02.mkv").read_bytes(),
                b"video",
            )
            self.assertEqual(
                (season / "Show S01E02.en.srt").read_bytes(),
                b"subtitle",
            )
            self.confirm.assert_called_once()
            self.assertIn("Show/Season 01/Show S01E02.mkv", stdout)

    def test_reuses_existing_show_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            show = root / "Show"
            show.mkdir()
            (show / "Show.S02E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", str(show)],
                cwd=root,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                (show / "Season 02" / "Show S02E01.mkv").read_bytes(),
                b"video",
            )
            self.assertFalse((show / "Show").exists())

    def test_organizes_multiple_seasons_and_removes_emptied_dirs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            loose = root / "Loose"
            loose.mkdir()
            (loose / "Show.S01E01.mkv").write_bytes(b"first")
            (root / "Show.S00E01.mkv").write_bytes(b"special")
            (root / "Show.S02E01.mkv").write_bytes(b"second")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertFalse(loose.exists())
            self.assertEqual(
                (root / "Show" / "Season 00" / "Show S00E01.mkv").read_bytes(),
                b"special",
            )
            self.assertEqual(
                (root / "Show" / "Season 01" / "Show S01E01.mkv").read_bytes(),
                b"first",
            )
            self.assertEqual(
                (root / "Show" / "Season 02" / "Show S02E01.mkv").read_bytes(),
                b"second",
            )
            self.confirm.assert_called_once()

    def test_tv_remains_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                (root / "Show S01E01.mkv").read_bytes(),
                b"video",
            )
            self.assertFalse((root / "Show").exists())

    def test_canonical_layout_needs_no_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            season = root / "Show" / "Season 01"
            season.mkdir(parents=True)
            video = season / "Show S01E01.mkv"
            video.write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", str(season)],
                cwd=root,
            )

            self.assertEqual(status, 0, stderr)
            self.confirm.assert_not_called()
            self.assertEqual(video.read_bytes(), b"video")

    def test_second_run_over_organized_seasons_changes_nothing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S00E01.mkv").write_bytes(b"special")
            (root / "Show.S01E01.mkv").write_bytes(b"first")
            (root / "Show.S2026E14.mkv").write_bytes(b"dated")

            status, _, stderr = self.run_cli(root, ["--type", "tvshow"])
            self.assertEqual(status, 0, stderr)
            show = root / "Show"
            self.assertEqual(
                sorted(child.name for child in show.iterdir()),
                ["Season 00", "Season 01", "Season 2026"],
            )

            status, _, stderr = self.run_cli(root, ["--type", "tvshow"])
            self.assertEqual(status, 0, stderr)
            self.confirm.assert_not_called()
            self.assertEqual(
                (show / "Season 00" / "Show S00E01.mkv").read_bytes(),
                b"special",
            )
            self.assertEqual(
                (show / "Season 01" / "Show S01E01.mkv").read_bytes(),
                b"first",
            )
            self.assertEqual(
                (show / "Season 2026" / "Show S2026E14.mkv").read_bytes(),
                b"dated",
            )

    def test_lookup_corrected_show_name_controls_folder(self) -> None:
        service = FakeLookupService(
            {
                "Show S01E01": "Official Show (2021) S01E01 - Pilot",
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", "--lookup"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(service.calls, ["Show S01E01"])
            self.assertEqual(
                (
                    root
                    / "Official Show (2021)"
                    / "Season 01"
                    / "Official Show (2021) S01E01 - Pilot.mkv"
                ).read_bytes(),
                b"video",
            )

    def test_lookup_adds_tvdb_id_and_canonicalizes_show_root(self) -> None:
        service = FakeMetadataLookupService(
            {"Show S01E01": "Show (2020) S01E01"},
            "tvdb",
            "123",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            (root / "Show.S01E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", str(root)],
                service=service,
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            canonical = parent / "Show (2020) [tvdbid-123]"
            self.assertFalse(root.exists())
            self.assertEqual(
                (
                    canonical
                    / "Season 01"
                    / "Show (2020) S01E01.mkv"
                ).read_bytes(),
                b"video",
            )

    def test_tvshow_defaults_to_tvdb(self) -> None:
        service = FakeLookupService({"Show S01E01": "Show S01E01"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tvshow", "--lookup"],
                service=service,
            )

        self.assertEqual(status, 0, stderr)
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.args, ("tv", "tvdb"))


    def test_year_season_directory_inherits_show_title(self) -> None:
        service = FakeLookupService(
            {
                "Example Documentary S2026E09 Example Episode": (
                    "Example Documentary S2026E09 Example Episode"
                )
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season_root = parent / "Example Documentary" / "S2026"
            season_root.mkdir(parents=True)
            source = season_root / "S2026E09 Example Episode.mkv"
            source.write_bytes(b"video")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tvshow", "--lookup", str(season_root)],
                service=service,
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                service.calls,
                ["Example Documentary S2026E09 Example Episode"],
            )
            self.assertTrue(
                (
                    parent
                    / "Example Documentary"
                    / "Season 2026"
                    / "Example Documentary S2026E09 Example Episode.mkv"
                ).exists()
            )
            self.assertFalse((season_root / "Example Documentary").exists())


    @needs_literal_names
    def test_in_place_tv_inherits_title_for_episode_first_files(self) -> None:
        service = FakeLookupService(
            {
                "Example Review Show S2026E34 Example Game 2": (
                    "Example Review Show S2026E34 Example Game 2"
                ),
                "Example Review Show S2026E43 Example Game: Return": (
                    "Example Review Show S2026E43 Example Game: Return"
                ),
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Review Show"
            root.mkdir()
            (root / "S2026E34 Example Game 2.mkv").write_bytes(b"first")
            (root / "S2026E43 Example Game: Return.mkv").write_bytes(b"second")

            status, _, stderr = self.run_cli(
                parent,
                ["--type", "tv", "--lookup", str(root)],
                service=service,
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                service.calls,
                [
                    "Example Review Show S2026E34 Example Game 2",
                    "Example Review Show S2026E43 Example Game: Return",
                ],
            )
            self.assertEqual(
                (
                    root
                    / "Example Review Show S2026E34 Example Game 2.mkv"
                ).read_bytes(),
                b"first",
            )
            self.assertEqual(
                (
                    root
                    / "Example Review Show S2026E43 Example Game: Return.mkv"
                ).read_bytes(),
                b"second",
            )
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                [
                    "Example Review Show S2026E34 Example Game 2.mkv",
                    "Example Review Show S2026E43 Example Game: Return.mkv",
                ],
            )


class MovieFolderTests(CliHarness):
    def test_offline_movie_gets_a_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.mkv").write_bytes(b"video")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                (
                    root
                    / "Movie (2020)"
                    / "Movie (2020) - 1080p 2.0ch.mkv"
                ).read_bytes(),
                b"video",
            )
            self.assertIn("Movie (2020)/Movie (2020) - 1080p 2.0ch.mkv", stdout)

    def test_offline_movie_repairs_missing_filename_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "Movie (2020) [tmdbid-90011]"
            root.mkdir()
            (root / "Movie.2020.mkv").write_bytes(b"video")
            (root / "Movie.2020.en.srt").write_bytes(b"subtitle")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "movie"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                [
                    "Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv",
                    "Movie (2020) [tmdbid-90011].en.srt",
                ],
            )

            second, second_stdout, second_stderr = self.run_cli(
                root,
                ["--type", "movie"],
            )

            self.assertEqual(second, 0, second_stderr)
            self.assertIn("Nothing to rename", second_stdout)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                [
                    "Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv",
                    "Movie (2020) [tmdbid-90011].en.srt",
                ],
            )

    def test_offline_library_preserves_each_movie_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            first = root / "First Movie (2020) [tmdbid-111]"
            second = root / "Second Movie (2021) [tmdbid-222]"
            first.mkdir(parents=True)
            second.mkdir()
            (first / "First.Movie.2020.mkv").write_bytes(b"first")
            (first / "First.Movie.2020.en.srt").write_bytes(b"subtitle")
            (second / "Second.Movie.2021.mkv").write_bytes(b"second")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "movie"],
            )

            self.assertEqual(status, 0, stderr)
            self.assertFalse((root / "First Movie (2020)").exists())
            self.assertFalse((root / "Second Movie (2021)").exists())
            self.assertEqual(
                sorted(path.name for path in first.iterdir()),
                [
                    "First Movie (2020) [tmdbid-111] - 1080p 2.0ch.mkv",
                    "First Movie (2020) [tmdbid-111].en.srt",
                ],
            )
            self.assertEqual(
                [path.name for path in second.iterdir()],
                ["Second Movie (2021) [tmdbid-222] - 1080p 2.0ch.mkv"],
            )

            second_run, second_stdout, second_stderr = self.run_cli(
                root,
                ["--type", "movie"],
            )

            self.assertEqual(second_run, 0, second_stderr)
            self.assertIn("Nothing to rename", second_stdout)
            self.assertEqual(
                sorted(path.name for path in first.iterdir()),
                [
                    "First Movie (2020) [tmdbid-111] - 1080p 2.0ch.mkv",
                    "First Movie (2020) [tmdbid-111].en.srt",
                ],
            )
            self.assertEqual(
                [path.name for path in second.iterdir()],
                ["Second Movie (2021) [tmdbid-222] - 1080p 2.0ch.mkv"],
            )

    def test_lookup_adds_tmdb_id_to_movie_folder(self) -> None:
        service = FakeMetadataLookupService(
            {"Movie (2020)": "Movie (2020)"},
            "tmdb",
            "90011",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.mkv").write_bytes(b"video")
            (root / "Movie.2020.en.srt").write_bytes(b"subtitle")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            folder = root / "Movie (2020) [tmdbid-90011]"
            self.assertEqual(
                sorted(path.name for path in folder.iterdir()),
                [
                    "Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv",
                    "Movie (2020) [tmdbid-90011].en.srt",
                ],
            )

    def test_matching_uploader_root_is_canonicalized_with_id(self) -> None:
        service = FakeMetadataLookupService(
            {"Movie (2020)": "Movie (2020)"},
            "tmdb",
            "90011",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Movie.2020.1080p"
            root.mkdir()
            (root / "Movie.2020.mkv").write_bytes(b"video")

            status, stdout, stderr = self.run_cli(
                parent,
                ["--type", "movie", "--lookup", str(root)],
                service=service,
                cwd=parent,
            )

            self.assertEqual(status, 0, stderr)
            canonical = parent / "Movie (2020) [tmdbid-90011]"
            self.assertFalse(root.exists())
            self.assertEqual(
                (
                    canonical
                    / "Movie (2020) [tmdbid-90011] - 1080p 2.0ch.mkv"
                ).read_bytes(),
                b"video",
            )
            self.assertIn("Movie.2020.1080p/ ->", stdout)

    def test_tv_lookup_does_not_add_ids(self) -> None:
        service = FakeMetadataLookupService(
            {"Show S01E01": "Show (2020) S01E01"},
            "tvdb",
            "123",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E01.mkv").write_bytes(b"video")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--lookup"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                (root / "Show (2020) S01E01.mkv").read_bytes(),
                b"video",
            )
            self.assertNotIn("tvdbid", " ".join(path.name for path in root.iterdir()))


class LookupExecutionTests(CliHarness):
    def test_corrects_movie_and_companion_subtitle(self) -> None:
        service = FakeLookupService({"Movie (2020)": "Official Movie (2021)"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.1080p.mkv").write_bytes(b"")
            (root / "Movie.2020.en.srt").write_text("", encoding="utf-8")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertIn("Official Movie (2021)", stdout)
            self.assertEqual(
                [path.name for path in root.iterdir()],
                ["Official Movie (2021)"],
            )
            self.assertEqual(
                sorted(
                    path.name
                    for path in (root / "Official Movie (2021)").iterdir()
                ),
                [
                    "Official Movie (2021) - 1080p 2.0ch.mkv",
                    "Official Movie (2021).en.srt",
                ],
            )

        self.assertEqual(service.calls, ["Movie (2020)"])

    def test_corrects_tv_episode(self) -> None:
        service = FakeLookupService(
            {"Show S01E02": "Show (2020) S01E02 - Pilot"}
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show.S01E02.mkv").write_bytes(b"")

            status, _, stderr = self.run_cli(
                root,
                ["--type", "tv", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                [path.name for path in root.iterdir()],
                ["Show (2020) S01E02 - Pilot.mkv"],
            )

    def test_failed_lookup_renames_nothing(self) -> None:
        service = FakeLookupService(error=MediaLookupError("provider unavailable"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"unchanged")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(status, 1)
            self.assertEqual(
                stdout,
                "Looking up: Movie.2020.mkv -> Movie (2020)\n",
            )
            self.assertIn("lookup failed", stderr)
            self.assertEqual(source.read_bytes(), b"unchanged")

    def test_cancelled_movie_lookup_is_not_retried(self) -> None:
        service = FakeLookupService(
            error=LookupCancelled("lookup cancelled")
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"unchanged")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(status, 1)
            self.assertEqual(
                stdout,
                "Looking up: Movie.2020.mkv -> Movie (2020)\n",
            )
            self.assertIn("lookup cancelled", stderr)
            self.assertEqual(service.calls, ["Movie (2020)"])
            self.confirm.assert_not_called()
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
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(status, 0, stderr)
            notice = f"Looking up: {filename} -> Example Original (1960)\n"
            self.assertEqual(stdout.count(notice), 1)
            self.assertEqual(service.calls, ["Example Original (1960)"])

    def test_configuration_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"unchanged")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                create_error=MediaLookupError("missing credentials"),
            )

            self.assertEqual(status, 1)
            self.assertEqual(stdout, "")
            self.assertIn("cannot configure lookup", stderr)
            self.assertEqual(source.read_bytes(), b"unchanged")

    def test_second_run_is_idempotent(self) -> None:
        service = FakeLookupService(
            {
                "Movie (2020)": "Official Movie (2021)",
                "Official Movie (2021)": "Official Movie (2021)",
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"")

            first, _, first_error = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )
            second, second_stdout, second_error = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                service=service,
            )

            self.assertEqual(first, 0, first_error)
            self.assertEqual(second, 0, second_error)
            self.assertIn("Nothing to rename", second_stdout)
            self.assertEqual(
                [path.name for path in root.iterdir()],
                ["Official Movie (2021)"],
            )
            self.assertEqual(
                [
                    path.name
                    for path in (root / "Official Movie (2021)").iterdir()
                ],
                ["Official Movie (2021) - 1080p 2.0ch.mkv"],
            )


class SelectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.matches = (
            ProviderMatch("tmdb", "1", "Other", 1999),
            ProviderMatch("tmdb", "2", "Movie", 2020),
        )

    def test_selects_by_number(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch(
            "builtins.input",
            side_effect=["bad", "2"],
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            selected = select_provider_match(self.matches)

        self.assertEqual(selected, self.matches[1])
        self.assertIn("Multiple provider matches", stdout.getvalue())
        self.assertIn("Invalid selection", stderr.getvalue())

    def test_empty_or_eof_cancels(self) -> None:
        for answers in ([""], [EOFError()]):
            with self.subTest(answers=answers):
                with patch(
                    "builtins.input",
                    side_effect=answers,
                ), redirect_stdout(io.StringIO()):
                    with self.assertRaisesRegex(LookupCancelled, "cancelled"):
                        select_provider_match(self.matches)


if __name__ == "__main__":
    unittest.main()
