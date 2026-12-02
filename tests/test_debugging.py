# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for debug logging and failed-artifact preservation."""

from __future__ import annotations

import io
import logging
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime as real_datetime
from pathlib import Path
from unittest.mock import patch

from media_tool import debugging


class DebugSessionTests(unittest.TestCase):
    def tearDown(self) -> None:
        debugging.configure_debug(False, "test")

    def test_disabled_session_ignores_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "failed.mkv"
            artifact.write_bytes(b"media")

            debugging.configure_debug(False, "test")

            self.assertFalse(debugging.enabled())
            debugging.set_anchor(root)
            self.assertIsNone(debugging.preserve_artifact(artifact))
            self.assertTrue(artifact.exists())
            debugging.finish(1)
            self.assertEqual(tuple(root.glob("debug_*")), ())

    @patch("sys.stderr", new_callable=io.StringIO)
    def test_preserves_artifact_with_nested_label_and_collision_suffix(
        self,
        _stderr: io.StringIO,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.mkv"
            second = root / "second.mkv"
            escaped = root / "escaped.mkv"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            escaped.write_bytes(b"escaped")

            debugging.configure_debug(True, "test")
            debugging.set_anchor(root)

            preserved = debugging.preserve_artifact(
                first,
                label="nested/artifact.mkv",
            )
            self.assertIsNotNone(preserved)
            assert preserved is not None
            self.assertEqual(preserved.parent.name, "nested")
            self.assertEqual(preserved.read_bytes(), b"first")
            self.assertFalse(first.exists())

            collision = debugging.preserve_artifact(
                second,
                label="nested/artifact.mkv",
            )
            self.assertIsNotNone(collision)
            assert collision is not None
            self.assertEqual(collision.name, "artifact.mkv-01")
            self.assertEqual(collision.read_bytes(), b"second")

            escaped_path = debugging.preserve_artifact(
                escaped,
                label="../../escaped.mkv",
            )
            self.assertIsNotNone(escaped_path)
            assert escaped_path is not None
            self.assertEqual(escaped_path.parent, preserved.parent.parent)
            self.assertEqual(escaped_path.read_bytes(), b"escaped")

            debugging.finish(0)

    @patch("sys.stderr", new_callable=io.StringIO)
    def test_colliding_debug_directories_use_suffix(self, _stderr: io.StringIO) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stamp = real_datetime(2026, 1, 2, 3, 4, 5)
            (root / "debug_20260102-030405").mkdir()
            (root / "debug_20260102-030405-01").mkdir()
            artifact = root / "failed.mkv"
            artifact.write_bytes(b"media")

            with patch("media_tool.debugging.datetime") as mocked_datetime:
                mocked_datetime.now.return_value = stamp
                debugging.configure_debug(True, "test")
                debugging.set_anchor(root)
                preserved = debugging.preserve_artifact(artifact)
                debugging.finish(0)

            self.assertIsNotNone(preserved)
            assert preserved is not None
            self.assertEqual(
                preserved.parent.name,
                "debug_20260102-030405-02",
            )

    @patch("sys.stderr", new_callable=io.StringIO)
    def test_failing_anchor_leaves_artifact_in_place(
        self,
        _stderr: io.StringIO,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            anchor = root / "not-a-directory"
            anchor.write_text("file", encoding="utf-8")
            artifact = root / "failed.mkv"
            artifact.write_bytes(b"media")

            debugging.configure_debug(True, "test")
            debugging.set_anchor(anchor)
            with redirect_stderr(io.StringIO()):
                preserved = debugging.preserve_artifact(artifact)
            debugging.finish(0)

            self.assertIsNone(preserved)
            self.assertTrue(artifact.exists())

    @patch("sys.stderr", new_callable=io.StringIO)
    def test_failure_finish_writes_log_and_resets_logger(
        self,
        _stderr: io.StringIO,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            debugging.configure_debug(True, "test")
            debugging.set_anchor(root)
            debugging.LOGGER.debug("diagnostic detail")
            debugging.finish(2, "boom")

            self.assertFalse(debugging.enabled())
            self.assertEqual(
                debugging.LOGGER.level,
                logging.CRITICAL + 1,
            )
            self.assertEqual(debugging.LOGGER.handlers, [])

            directories = tuple(root.glob("debug_*"))
            self.assertEqual(len(directories), 1)
            log = (directories[0] / "debug.log").read_text(encoding="utf-8")
            self.assertIn("program: test", log)
            self.assertIn("status: 2", log)
            self.assertIn("message: boom", log)
            self.assertIn("diagnostic detail", log)

    def test_success_finish_does_not_create_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            debugging.configure_debug(True, "test")
            debugging.set_anchor(root)
            debugging.finish(0)

            self.assertFalse(debugging.enabled())
            self.assertEqual(tuple(root.glob("debug_*")), ())


if __name__ == "__main__":
    unittest.main()
