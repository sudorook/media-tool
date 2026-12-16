# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the unified media-tool command dispatcher."""

from __future__ import annotations

import inspect
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from media_tool.main import _COMMANDS, main


class CommandTableTests(unittest.TestCase):
    """Check the command table against independently stated targets.

    Comparing ``_COMMANDS`` to the same four imports ``main.py`` uses is
    self-referential: it can only fail if a key is renamed, not if a
    command is wired to the wrong module. Assert the resolved module and
    function name instead.
    """

    EXPECTED = {
        "prepare": ("media_tool.prepare_cli", "main"),
        "rename": ("media_tool.cli", "main"),
        "strip": ("media_tool.metadata_cli", "main"),
        "subtitles": ("media_tool.subtitles_cli", "main"),
        "version": ("media_tool.main", "version_main"),
    }

    def test_every_command_resolves_to_the_right_module(self) -> None:
        self.assertEqual(set(_COMMANDS), set(self.EXPECTED))
        for command, (module, function) in self.EXPECTED.items():
            with self.subTest(command=command):
                handler = _COMMANDS[command]
                self.assertTrue(callable(handler))
                self.assertEqual(handler.__module__, module)
                self.assertEqual(handler.__name__, function)

    def test_handlers_accept_the_argv_and_prog_contract(self) -> None:
        """``main`` calls every handler as ``handler(argv, prog=...)``.

        ``_COMMANDS`` is typed ``Callable[..., int]``, which erases that
        contract, so nothing else checks the four signatures agree.
        """

        for command, handler in sorted(_COMMANDS.items()):
            with self.subTest(command=command):
                signature = inspect.signature(handler)
                signature.bind([], prog=f"media-tool {command}")
                prog = signature.parameters["prog"]
                self.assertEqual(prog.kind, prog.KEYWORD_ONLY)


class DispatchTests(unittest.TestCase):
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


class RealDispatchTests(unittest.TestCase):
    """Dispatch into the real handlers, with nothing mocked.

    Every other dispatch test replaces the handler with a ``Mock``, so
    none of them prove that ``media-tool strip`` reaches
    ``metadata_cli.main``. Routing ``--help`` through each subcommand
    exercises the real call and identifies the parser that answered.
    """

    USAGE = {
        "prepare": "usage: media-tool prepare",
        "rename": "usage: media-tool rename",
        "strip": "usage: media-tool strip",
        "subtitles": "usage: media-tool subtitles",
    }

    def test_each_subcommand_reaches_its_real_parser(self) -> None:
        for command, usage in sorted(self.USAGE.items()):
            with self.subTest(command=command):
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    with self.assertRaises(SystemExit) as raised:
                        main([command, "--help"])
                self.assertEqual(raised.exception.code, 0)
                self.assertTrue(
                    stdout.getvalue().startswith(usage),
                    stdout.getvalue()[:120],
                )

    def test_global_debug_reaches_the_real_subcommand(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                main(["--debug", "strip", "--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(
            stdout.getvalue().startswith("usage: media-tool strip"),
        )

    def test_subcommand_argument_errors_use_the_subcommand_prog(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                main(["rename"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("media-tool rename", stderr.getvalue())
        self.assertIn("--type", stderr.getvalue())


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
