# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the unified media-tool command dispatcher."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from media_tool.cli import main as rename_main
from media_tool.main import _COMMANDS, main
from media_tool.metadata_cli import main as strip_main
from media_tool.prepare_cli import main as prepare_main
from media_tool.subtitles_cli import main as subtitles_main


class DispatchTests(unittest.TestCase):
    def test_command_table_uses_real_entry_points(self) -> None:
        self.assertEqual(
            _COMMANDS,
            {
                "prepare": prepare_main,
                "rename": rename_main,
                "strip": strip_main,
                "subtitles": subtitles_main,
            },
        )

    def test_dispatches_prepare(self) -> None:
        handler = Mock(return_value=9)
        with patch.dict("media_tool.main._COMMANDS", {"prepare": handler}):
            status = main(["prepare", "--type", "tv"])
        self.assertEqual(status, 9)
        handler.assert_called_once_with(
            ["--type", "tv"],
            prog="media-tool prepare",
        )

    def test_global_debug_flag_reaches_subcommand(self) -> None:
        handler = Mock(return_value=0)
        with patch.dict("media_tool.main._COMMANDS", {"prepare": handler}):
            status = main(["--debug", "prepare", "--type", "tv"])
        self.assertEqual(status, 0)
        handler.assert_called_once_with(
            ["--debug", "--type", "tv"],
            prog="media-tool prepare",
        )

    def test_dispatches_rename(self) -> None:
        handler = Mock(return_value=7)
        with patch.dict("media_tool.main._COMMANDS", {"rename": handler}):
            status = main(["rename", "--type", "movie"])
        self.assertEqual(status, 7)
        handler.assert_called_once_with(
            ["--type", "movie"],
            prog="media-tool rename",
        )

    def test_dispatches_strip(self) -> None:
        handler = Mock(return_value=3)
        with patch.dict("media_tool.main._COMMANDS", {"strip": handler}):
            status = main(["strip", "--keep", "Movie.mkv"])
        self.assertEqual(status, 3)
        handler.assert_called_once_with(
            ["--keep", "Movie.mkv"],
            prog="media-tool strip",
        )

    def test_dispatches_subtitles(self) -> None:
        handler = Mock(return_value=4)
        with patch.dict(
            "media_tool.main._COMMANDS",
            {"subtitles": handler},
        ):
            status = main(["subtitles", "--force", "Movie.mkv"])
        self.assertEqual(status, 4)
        handler.assert_called_once_with(
            ["--force", "Movie.mkv"],
            prog="media-tool subtitles",
        )


class ArgumentTests(unittest.TestCase):
    def test_top_level_help_lists_commands(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        output = stdout.getvalue()
        self.assertIn("prepare", output)
        self.assertIn("rename", output)
        self.assertIn("strip", output)
        self.assertIn("subtitles", output)

    def test_missing_command_is_an_error(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                main([])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("command", stderr.getvalue())

    def test_invalid_command_is_an_error(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                main(["invalid"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("invalid", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
