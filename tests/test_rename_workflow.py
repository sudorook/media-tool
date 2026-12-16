# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for shared rename workflow helpers."""

from __future__ import annotations

import argparse
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_tool.lookup import (
    EpisodeNotMatched,
    LookupCancelled,
    LookupResult,
    MediaLookupError,
    ProviderMatch,
)
from media_tool.naming import RenameOperation, RenamePlan, TitleMetadata
from media_tool.prepare import MediaTarget
from media_tool.rename_workflow import (
    build_organization_plan,
    cached_lookup,
    confirm_rename,
    directory_held_by_working_directory,
    lookup_reporter,
    lookup_service,
    preview_directory,
    preview_path,
    select_episode_match,
    select_provider_match,
    validate_lookup_arguments,
    working_directory_message,
)


class CachedLookupTests(unittest.TestCase):
    def test_caches_resolved_titles(self) -> None:
        calls: list[str] = []

        def resolver(title: str) -> TitleMetadata:
            calls.append(title)
            return TitleMetadata(f"Resolved: {title}", "tmdb", "42")

        lookup = cached_lookup(resolver)
        first = lookup("Movie (2020)")
        second = lookup("Movie (2020)")
        lookup("Other (2021)")

        self.assertIs(first, second)
        self.assertEqual(calls, ["Movie (2020)", "Other (2021)"])


class ReporterTests(unittest.TestCase):
    def test_deduplicates_reports_by_filename_and_title(self) -> None:
        stdout = io.StringIO()
        reporter = lookup_reporter()

        with redirect_stdout(stdout):
            reporter("Movie.mkv", "Movie (2020)")
            reporter("Movie.mkv", "Movie (2020)")
            reporter("Movie.mkv", "Other (2020)")
            reporter("Other.mkv", "Movie (2020)")

        self.assertEqual(
            stdout.getvalue().splitlines(),
            [
                "Looking up: Movie.mkv -> Movie (2020)",
                "Looking up: Movie.mkv -> Other (2020)",
                "Looking up: Other.mkv -> Movie (2020)",
            ],
        )


class PreviewTests(unittest.TestCase):
    def test_preview_path_uses_relative_posix_paths(self) -> None:
        root = Path("/library")
        self.assertEqual(
            preview_path(root / "Show" / "Episode.mkv", root),
            "Show/Episode.mkv",
        )
        self.assertEqual(
            preview_path(Path("/other/Episode.mkv"), root),
            str(Path("/other/Episode.mkv")),
        )

    def test_preview_directory_marks_directories(self) -> None:
        root = Path("/library")
        self.assertEqual(preview_directory(root, root), "library/")
        self.assertEqual(
            preview_directory(root / "Season 1", root),
            "Season 1/",
        )


class ProviderSelectionTests(unittest.TestCase):
    MATCHES = (
        ProviderMatch("tmdb", "1001", "First", 2020),
        ProviderMatch("tmdb", "1002", "Second"),
    )

    def test_invalid_selection_is_retried(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("builtins.input", side_effect=["0", "2"]), redirect_stdout(
            stdout
        ), redirect_stderr(stderr):
            selected = select_provider_match(self.MATCHES)

        self.assertEqual(selected, self.MATCHES[1])
        self.assertIn("Multiple provider matches:", stdout.getvalue())
        self.assertIn("1. First (2020)", stdout.getvalue())
        self.assertIn("2. Second", stdout.getvalue())
        self.assertIn("Invalid selection.", stderr.getvalue())

    def test_displays_release_date_and_overview(self) -> None:
        matches = (
            ProviderMatch(
                "tmdb",
                "1001",
                "Example Feature",
                2026,
                release_date="2026-01-10",
                overview="A synthetic overview for the first release.",
            ),
            ProviderMatch(
                "tmdb",
                "1002",
                "Example Feature",
                2026,
                release_date="2026-02-20",
                overview="A synthetic overview for the second release.",
            ),
        )
        stdout = io.StringIO()
        with patch("builtins.input", return_value="2"), redirect_stdout(stdout):
            selected = select_provider_match(matches)

        self.assertEqual(selected, matches[1])
        output = stdout.getvalue()
        self.assertIn("Released: 2026-01-10", output)
        self.assertIn("Released: 2026-02-20", output)
        self.assertIn(
            "Overview: A synthetic overview for the first release.",
            output,
        )
        self.assertIn(
            "Overview: A synthetic overview for the second release.",
            output,
        )

    def test_empty_selection_cancels(self) -> None:
        with patch("builtins.input", return_value=""), redirect_stdout(
            io.StringIO()
        ):
            with self.assertRaises(LookupCancelled):
                select_provider_match(self.MATCHES)

    def test_eof_cancels(self) -> None:
        with patch("builtins.input", side_effect=EOFError), redirect_stdout(
            io.StringIO()
        ):
            with self.assertRaises(LookupCancelled):
                select_provider_match(self.MATCHES)


class EpisodeSelectionTests(unittest.TestCase):
    CHOICES = (
        LookupResult("tvdb", "100", "tv", "Example Docs", 1983, 2020, 1, "Night"),
        LookupResult("tvdb", "200", "tv", "Example Docs", 1994, 1, 1, "Night"),
    )

    def test_lists_episodes_and_retries_invalid_selection(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("builtins.input", side_effect=["3", "2"]), redirect_stdout(
            stdout
        ), redirect_stderr(stderr):
            selected = select_episode_match(
                "Example Docs - Night",
                self.CHOICES,
            )

        self.assertEqual(selected, self.CHOICES[1])
        output = stdout.getvalue()
        self.assertIn("Possible episodes for 'Example Docs - Night':", output)
        self.assertIn(
            "1. Example Docs (1983) S2020E01 - Night [tvdb:100]",
            output,
        )
        self.assertIn("Invalid selection.", stderr.getvalue())

    def test_empty_answer_skips(self) -> None:
        with patch("builtins.input", return_value=""), redirect_stdout(
            io.StringIO()
        ):
            self.assertIsNone(select_episode_match("Example", self.CHOICES))

    def test_eof_skips(self) -> None:
        with patch("builtins.input", side_effect=EOFError), redirect_stdout(
            io.StringIO()
        ):
            self.assertIsNone(select_episode_match("Example", self.CHOICES))


class ServiceTests(unittest.TestCase):
    def test_lookup_service_normalizes_provider_and_media_type(self) -> None:
        with patch(
            "media_tool.rename_workflow.create_lookup_service"
        ) as create:
            returned = object()
            create.return_value = returned

            result = lookup_service(
                "tvshow",
                "other",
                web_fallback=True,
            )

        self.assertIs(result, returned)
        create.assert_called_once_with(
            "tv",
            "tvdb",
            web_fallback=True,
            selector=select_provider_match,
            episode_selector=select_episode_match,
        )

    def test_lookup_service_keeps_known_provider(self) -> None:
        with patch(
            "media_tool.rename_workflow.create_lookup_service"
        ) as create:
            lookup_service("movie", "tmdb", web_fallback=False)

        create.assert_called_once_with(
            "movie",
            "tmdb",
            web_fallback=False,
            selector=select_provider_match,
            episode_selector=select_episode_match,
        )


class ValidationTests(unittest.TestCase):
    def parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--lookup", action="store_true")
        parser.add_argument("--provider")
        parser.add_argument("--web-fallback", action="store_true")
        return parser

    def arguments(self, **values: object) -> argparse.Namespace:
        defaults = {
            "lookup": False,
            "provider": None,
            "web_fallback": False,
            "media_type": "movie",
        }
        defaults.update(values)
        return argparse.Namespace(**defaults)

    def test_defaults_provider_by_media_type(self) -> None:
        self.assertEqual(
            validate_lookup_arguments(
                self.parser(),
                self.arguments(lookup=True, media_type="movie"),
            ),
            "tmdb",
        )
        self.assertEqual(
            validate_lookup_arguments(
                self.parser(),
                self.arguments(lookup=True, media_type="tv"),
            ),
            "tvdb",
        )

    def test_explicit_provider_is_returned(self) -> None:
        self.assertEqual(
            validate_lookup_arguments(
                self.parser(),
                self.arguments(
                    lookup=True,
                    provider="tvdb",
                    media_type="tv",
                ),
            ),
            "tvdb",
        )

    def test_rejects_invalid_argument_combinations(self) -> None:
        cases = (
            {"provider": "tmdb"},
            {"web_fallback": True},
            {"lookup": True, "provider": "tvdb", "media_type": "movie"},
        )
        for values in cases:
            with self.subTest(values=values):
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        validate_lookup_arguments(
                            self.parser(),
                            self.arguments(**values),
                        )
                self.assertEqual(raised.exception.code, 2)
                self.assertTrue(stderr.getvalue())


class ConfirmationTests(unittest.TestCase):
    def test_confirm_rename_accepts_yes_variants(self) -> None:
        for answer in ("y", "Y", "yes", " YES "):
            with self.subTest(answer=answer):
                with patch("builtins.input", return_value=answer):
                    self.assertTrue(confirm_rename())

    def test_confirm_rename_declines_other_answers(self) -> None:
        for answer in ("", "n", "no", "maybe"):
            with self.subTest(answer=answer):
                with patch("builtins.input", return_value=answer):
                    self.assertFalse(confirm_rename())

    def test_confirm_rename_handles_eof(self) -> None:
        with patch("builtins.input", side_effect=EOFError):
            self.assertFalse(confirm_rename())


class OrganizationPlanningTests(unittest.TestCase):
    def arguments(self, **values: object) -> argparse.Namespace:
        defaults = {
            "media_type": "movie",
            "lookup": True,
            "provider": "tmdb",
            "web_fallback": False,
        }
        defaults.update(values)
        return argparse.Namespace(**defaults)

    def test_lookup_configuration_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = MediaTarget(Path(directory), (), ())
            stderr = io.StringIO()
            with patch(
                "media_tool.rename_workflow.lookup_service",
                side_effect=MediaLookupError("missing credentials"),
            ), redirect_stderr(stderr):
                result = build_organization_plan(
                    self.arguments(),
                    target,
                    "tmdb",
                )

        self.assertIsNone(result)
        self.assertIn("cannot configure lookup", stderr.getvalue())
        self.assertIn("missing credentials", stderr.getvalue())

    def test_unmatched_episode_is_reported_and_others_planned(self) -> None:
        class Service:
            def resolve_name(self, title: str) -> TitleMetadata:
                if "Unknown" in title:
                    raise EpisodeNotMatched("no tvdb episode matches")
                return TitleMetadata(f"{title} - Pilot", "tvdb", "100")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            matched = root / "Example Show S01E01.mkv"
            unmatched = root / "Example Show - Unknown [1234567890].mkv"
            for path in (matched, unmatched):
                path.write_text("video", encoding="utf-8")
            target = MediaTarget(root, (matched, unmatched), (matched, unmatched))
            stderr = io.StringIO()
            with patch(
                "media_tool.rename_workflow.lookup_service",
                return_value=Service(),
            ), redirect_stderr(stderr), redirect_stdout(io.StringIO()):
                result = build_organization_plan(
                    self.arguments(media_type="tv", provider="tvdb"),
                    target,
                    "tvdb",
                )

        self.assertIsNotNone(result)
        assert result is not None
        plan, _ = result
        self.assertEqual(
            [operation.destination.name for operation in plan.operations],
            ["Example Show S01E01 - Pilot.mkv"],
        )
        self.assertIn(
            "warning: 'Example Show - Unknown [1234567890].mkv' left as is: "
            "no tvdb episode matches",
            stderr.getvalue(),
        )


class WorkingDirectoryTests(unittest.TestCase):
    """Windows cannot rename the directory a process is running in."""

    @staticmethod
    def plan(source: Path) -> RenamePlan:
        return RenamePlan(
            operations=(),
            errors=(),
            directory_operations=(
                RenameOperation(
                    source=source,
                    destination=source.with_name("Show (2020)"),
                ),
            ),
        )

    def test_windows_reports_a_rename_of_the_working_directory(self) -> None:
        show = Path("/library/Show")
        with patch("media_tool.rename_workflow.sys.platform", "win32"):
            self.assertEqual(
                directory_held_by_working_directory(self.plan(show), show),
                show,
            )

    def test_windows_reports_a_rename_above_the_working_directory(self) -> None:
        show = Path("/library/Show")
        with patch("media_tool.rename_workflow.sys.platform", "win32"):
            self.assertEqual(
                directory_held_by_working_directory(
                    self.plan(show),
                    show / "Season 1",
                ),
                show,
            )

    def test_windows_allows_a_rename_from_outside(self) -> None:
        show = Path("/library/Show")
        with patch("media_tool.rename_workflow.sys.platform", "win32"):
            for outside in (show.parent, Path("/library/Other")):
                with self.subTest(outside=outside):
                    self.assertIsNone(
                        directory_held_by_working_directory(
                            self.plan(show),
                            outside,
                        )
                    )

    def test_other_platforms_rename_the_working_directory_freely(self) -> None:
        show = Path("/library/Show")
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform):
                with patch("media_tool.rename_workflow.sys.platform", platform):
                    self.assertIsNone(
                        directory_held_by_working_directory(
                            self.plan(show),
                            show,
                        )
                    )

    def test_message_shows_how_to_run_from_outside(self) -> None:
        show = Path("/library/Show")
        message = working_directory_message(show)
        self.assertIn("cannot rename 'Show' from inside it", message)
        self.assertIn(f'cd "{show.parent}"', message)
        self.assertIn('"Show"', message.splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
