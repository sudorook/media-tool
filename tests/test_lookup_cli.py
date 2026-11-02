# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Integration tests for opt-in provider lookup in vidname-cleanup."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_tool.cli import _select_provider_match, main
from media_tool.lookup import LookupCancelled, LookupError, ProviderMatch


class FakeLookupService:
    def __init__(self, replacements=None, error=None) -> None:
        self.replacements = replacements or {}
        self.error = error
        self.calls: list[str] = []

    def resolve_title(self, title: str) -> str:
        self.calls.append(title)
        if self.error is not None:
            raise self.error
        try:
            return self.replacements[title]
        except KeyError as error:
            raise AssertionError(f"unexpected lookup for {title!r}") from error


class CliHarness(unittest.TestCase):
    def run_cli(
        self,
        root: Path,
        arguments: list[str],
        *,
        service: FakeLookupService | None = None,
        answers: list[str] | None = None,
        create_error: Exception | None = None,
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        previous = Path.cwd()
        os.chdir(root)
        try:
            with patch(
                "media_tool.cli._movie_version_label",
                return_value="1080p 2.0ch",
            ), patch(
                "media_tool.cli.create_lookup_service",
                return_value=service,
                side_effect=create_error,
            ) as create, patch(
                "builtins.input",
                side_effect=answers or ["y"],
            ), redirect_stdout(stdout), redirect_stderr(stderr):
                self.create = create
                status = main(arguments)
        finally:
            os.chdir(previous)
        return status, stdout.getvalue(), stderr.getvalue()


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
            selector=_select_provider_match,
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
            selector=_select_provider_match,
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
            selector=_select_provider_match,
        )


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
                sorted(path.name for path in root.iterdir()),
                [
                    "Official Movie (2021) - 1080p 2.0ch.mkv",
                    "Official Movie (2021).en.srt",
                ],
            )

        self.assertEqual(service.calls, ["Movie (2020)", "Movie (2020)"])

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
        service = FakeLookupService(error=LookupError("provider unavailable"))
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
            self.assertEqual(stdout, "")
            self.assertIn("lookup failed", stderr)
            self.assertEqual(source.read_bytes(), b"unchanged")

    def test_configuration_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"unchanged")

            status, stdout, stderr = self.run_cli(
                root,
                ["--type", "movie", "--lookup", "--provider", "tmdb"],
                create_error=LookupError("missing credentials"),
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
            selected = _select_provider_match(self.matches)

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
                        _select_provider_match(self.matches)


if __name__ == "__main__":
    unittest.main()
