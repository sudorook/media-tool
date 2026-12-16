# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for the version report."""

from __future__ import annotations

import io
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import media_tool
from media_tool import version as version_module
from media_tool.main import main
from media_tool.version import version, version_from_describe


class DescribeTests(unittest.TestCase):
    def test_tagged_clean_commit_is_the_release(self) -> None:
        self.assertEqual(version_from_describe("v0.7.2-0-gabc1234\n"), "0.7.2")

    def test_later_commit_is_a_development_version(self) -> None:
        self.assertEqual(
            version_from_describe("v0.7.2-5-gabc1234"),
            "0.7.3.dev5+gabc1234",
        )

    def test_uncommitted_changes_are_marked(self) -> None:
        self.assertEqual(
            version_from_describe("v0.7.2-0-gabc1234-dirty"),
            "0.7.3.dev0+gabc1234.dirty",
        )
        self.assertEqual(
            version_from_describe("v1.9-2-gabc1234-dirty"),
            "1.10.dev2+gabc1234.dirty",
        )

    def test_unrecognized_output_is_rejected(self) -> None:
        for described in ("", "abc1234", "release-x-1-gabc1234"):
            with self.subTest(described=described):
                self.assertIsNone(version_from_describe(described))


class ResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        version.cache_clear()
        self.addCleanup(version.cache_clear)

    def test_checkout_wins_over_a_built_version(self) -> None:
        with patch.object(
            version_module,
            "_checkout_version",
            return_value="0.7.3.dev1+gabc1234",
        ), patch.object(
            version_module,
            "_built_version",
            return_value="0.7.2",
        ):
            self.assertEqual(version(), "0.7.3.dev1+gabc1234")

    def test_built_version_outside_a_checkout(self) -> None:
        with patch.object(
            version_module,
            "_checkout_version",
            return_value=None,
        ), patch.object(
            version_module,
            "_built_version",
            return_value="0.7.2+gabc1234",
        ):
            self.assertEqual(version(), "0.7.2+gabc1234")

    def test_unknown_when_nothing_says(self) -> None:
        with patch.object(
            version_module,
            "_checkout_version",
            return_value=None,
        ), patch.object(version_module, "_built_version", return_value=None):
            self.assertEqual(version(), "unknown")

    def test_git_failure_falls_through(self) -> None:
        for outcome in (
            FileNotFoundError("git"),
            subprocess.TimeoutExpired("git", 10),
            subprocess.CompletedProcess([], 128, "", "fatal"),
        ):
            with self.subTest(outcome=outcome):
                run = (
                    patch.object(
                        version_module.subprocess,
                        "run",
                        side_effect=outcome,
                    )
                    if isinstance(outcome, BaseException)
                    else patch.object(
                        version_module.subprocess,
                        "run",
                        return_value=outcome,
                    )
                )
                with run:
                    self.assertIsNone(version_module._checkout_version())

    def test_package_exposes_dunder_version(self) -> None:
        with patch.object(
            version_module,
            "_checkout_version",
            return_value="1.2.3",
        ):
            self.assertEqual(media_tool.__version__, "1.2.3")
        with self.assertRaises(AttributeError):
            media_tool.not_an_attribute  # noqa: B018


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        version.cache_clear()
        self.addCleanup(version.cache_clear)
        patcher = patch.object(
            version_module,
            "_checkout_version",
            return_value="1.2.3",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_version_command_prints_the_version(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            status = main(["version"])

        self.assertEqual(status, 0)
        self.assertEqual(stdout.getvalue(), "media-tool 1.2.3\n")

    def test_version_flag_prints_and_exits(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as raised:
            main(["--version"])

        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(stdout.getvalue(), "media-tool 1.2.3\n")

    def test_version_command_rejects_arguments(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(
            SystemExit
        ) as raised:
            main(["version", "extra"])

        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
