# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the strip-metadata command-line interface."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_tool import (
    MetadataError,
    MetadataExecutionError,
    StripOptions,
    StripPlan,
    StripResult,
)
from media_tool.metadata_cli import main


def make_plan(*, keep: bool = False) -> StripPlan:
    return StripPlan(
        source=Path("/media/Movie.mkv"),
        kind="video",
        output_format="matroska",
        streams=(),
        options=StripOptions(keep=keep),
    )


class MetadataCliTests(unittest.TestCase):
    def run_main(
        self,
        arguments: list[str],
        *,
        plan: StripPlan | None = None,
        result: StripResult | None = None,
        build_error: Exception | None = None,
        execute_error: Exception | None = None,
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch(
            "media_tool.metadata_cli.build_strip_plan",
            return_value=plan or make_plan(),
            side_effect=build_error,
        ) as build, patch(
            "media_tool.metadata_cli.execute_strip_plan",
            return_value=result
            or StripResult(
                output=Path("/media/Movie.mkv"),
                backup_path=None,
                command=("ffmpeg",),
            ),
            side_effect=execute_error,
        ) as execute, redirect_stdout(stdout), redirect_stderr(stderr):
            status = main(arguments)
        self.build = build
        self.execute = execute
        return status, stdout.getvalue(), stderr.getvalue()

    def test_success_prints_output_and_passes_options(self) -> None:
        status, stdout, stderr = self.run_main(
            ["--keep", "/media/Movie.mkv"],
        )

        self.assertEqual(status, 0)
        self.assertEqual(stdout, "Wrote:  Movie.mkv\n")
        self.assertEqual(stderr, "")
        self.assertEqual(
            self.build.call_args.args,
            (Path("/media/Movie.mkv"), StripOptions(keep=True)),
        )

    def test_backup_flag_retains_original(self) -> None:
        status, _, _ = self.run_main(
            ["--backup", "/media/Movie.mkv"],
        )

        self.assertEqual(status, 0)
        self.assertEqual(
            self.build.call_args.args,
            (Path("/media/Movie.mkv"), StripOptions(keep=True)),
        )

    def test_success_prints_retained_backup(self) -> None:
        result = StripResult(
            output=Path("/media/Movie.mkv"),
            backup_path=Path("/media/Movie.mkv_20200101-000000.bak"),
            command=("ffmpeg",),
        )
        status, stdout, _ = self.run_main(
            ["-k", "/media/Movie.mkv"],
            result=result,
        )

        self.assertEqual(status, 0)
        self.assertIn("Backup: Movie.mkv_20200101-000000.bak", stdout)

    def test_planning_errors_are_reported(self) -> None:
        for error in (
            MetadataError("unsupported"),
            OSError("permission denied"),
            RuntimeError("bad state"),
        ):
            with self.subTest(error=type(error).__name__):
                status, stdout, stderr = self.run_main(
                    ["/media/Movie.mkv"],
                    build_error=error,
                )
                self.assertEqual(status, 1)
                self.assertEqual(stdout, "")
                self.assertIn("cannot prepare metadata plan", stderr)
                self.assertIn(str(error), stderr)

    def test_execution_error_with_backup_is_reported(self) -> None:
        error = MetadataExecutionError(
            "cannot install output",
            backup_path=Path("/media/Movie.mkv_20200101-000000.bak"),
        )
        status, stdout, stderr = self.run_main(
            ["/media/Movie.mkv"],
            execute_error=error,
        )

        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertIn("backup retained", stderr)
        self.assertIn("Movie.mkv_20200101-000000.bak", stderr)
        self.assertIn("cannot install output", stderr)

    def test_execution_error_without_backup_is_reported(self) -> None:
        status, stdout, stderr = self.run_main(
            ["/media/Movie.mkv"],
            execute_error=MetadataExecutionError("ffmpeg failed"),
        )

        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertNotIn("backup retained", stderr)
        self.assertIn("ffmpeg failed", stderr)

    def test_execution_os_errors_are_reported(self) -> None:
        for error in (
            OSError("temporary directory unavailable"),
            RuntimeError("symlink loop"),
        ):
            with self.subTest(error=type(error).__name__):
                status, stdout, stderr = self.run_main(
                    ["/media/Movie.mkv"],
                    execute_error=error,
                )
                self.assertEqual(status, 1)
                self.assertEqual(stdout, "")
                self.assertIn(str(error), stderr)


if __name__ == "__main__":
    unittest.main()
