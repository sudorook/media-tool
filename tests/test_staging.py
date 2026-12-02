# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for the staging helpers shared by the two stages."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool.staging import (
    TEMPORARY_DIRECTORY_PREFIX,
    claim_suffixed_path,
    discard_temporary_output,
    temporary_output_path,
)


class StagingHarness(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)


class ClaimSuffixedPathTests(StagingHarness):
    """The name must be reserved by the call that tests it."""

    def test_returns_the_base_when_it_is_free(self) -> None:
        claimed = claim_suffixed_path(self.root / "backup", Path.mkdir)

        self.assertEqual(claimed.name, "backup")
        self.assertTrue(claimed.is_dir())

    def test_appends_a_two_digit_suffix_on_collision(self) -> None:
        names = [
            claim_suffixed_path(self.root / "backup", Path.mkdir).name
            for _ in range(3)
        ]

        self.assertEqual(names, ["backup", "backup-01", "backup-02"])

    def test_works_for_exclusive_file_creation(self) -> None:
        def create(path: Path) -> None:
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            os.close(descriptor)

        names = [
            claim_suffixed_path(self.root / "Movie.mkv.bak", create).name
            for _ in range(2)
        ]

        self.assertEqual(names, ["Movie.mkv.bak", "Movie.mkv.bak-01"])

    def test_reports_exhaustion_rather_than_looping(self) -> None:
        def always_taken(path: Path) -> None:
            raise FileExistsError(path)

        with self.assertRaisesRegex(FileExistsError, "after 3 attempts"):
            claim_suffixed_path(self.root / "x", always_taken, limit=3)

    def test_other_errors_are_not_swallowed(self) -> None:
        """Only FileExistsError means "try the next name"."""

        def denied(path: Path) -> None:
            raise PermissionError(path)

        with self.assertRaises(PermissionError):
            claim_suffixed_path(self.root / "x", denied)


class TemporaryOutputTests(StagingHarness):
    def test_reserves_a_private_directory_beside_the_target(self) -> None:
        target = self.root / "Movie.mkv"
        target.write_bytes(b"video")

        staged = temporary_output_path(target)

        self.assertEqual(staged.name, target.name)
        self.assertEqual(staged.parent.parent, self.root)
        self.assertTrue(
            staged.parent.name.startswith(TEMPORARY_DIRECTORY_PREFIX)
        )
        # Same parent, so the final os.replace stays on one filesystem.
        self.assertFalse(staged.exists())

    def test_two_calls_do_not_collide(self) -> None:
        target = self.root / "Movie.mkv"
        target.write_bytes(b"video")

        first = temporary_output_path(target)
        second = temporary_output_path(target)

        self.assertNotEqual(first.parent, second.parent)

    def test_discard_removes_the_output_and_its_directory(self) -> None:
        target = self.root / "Movie.mkv"
        target.write_bytes(b"video")
        staged = temporary_output_path(target)
        staged.write_bytes(b"staged")

        discard_temporary_output(staged, label="test")

        self.assertFalse(staged.exists())
        self.assertFalse(staged.parent.exists())

    def test_discard_tolerates_a_missing_output(self) -> None:
        target = self.root / "Movie.mkv"
        target.write_bytes(b"video")
        staged = temporary_output_path(target)

        discard_temporary_output(staged, label="test")

        self.assertFalse(staged.parent.exists())

    def test_discard_leaves_a_directory_it_did_not_reserve(self) -> None:
        """Only directories carrying the staging prefix are removed."""

        other = self.root / "Season 1"
        other.mkdir()
        staged = other / "Movie.mkv"
        staged.write_bytes(b"staged")

        discard_temporary_output(staged, label="test")

        self.assertFalse(staged.exists())
        self.assertTrue(other.is_dir())

    def test_discard_reports_failures_without_raising(self) -> None:
        """It runs while an earlier exception may be propagating."""

        target = self.root / "Movie.mkv"
        target.write_bytes(b"video")
        staged = temporary_output_path(target)
        staged.write_bytes(b"staged")

        with patch.object(
            Path,
            "unlink",
            side_effect=PermissionError("denied"),
        ):
            discard_temporary_output(staged, label="test")

        self.assertTrue(staged.exists())


if __name__ == "__main__":
    unittest.main()
