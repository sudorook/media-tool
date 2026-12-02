# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Focused tests for prepare transaction snapshots and rollback."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool.prepare_transaction import PrepareTransaction


class PrepareTransactionTests(unittest.TestCase):
    """Exercise snapshot and rollback behavior inside a managed temp tree.

    ``root`` is a subdirectory of the temporary directory so that the
    default anchor (``root.parent``) resolves inside the managed tree.
    That matches the real layout, where the backup lands beside the media
    directory, without writing snapshots into the system temp directory.
    """

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.anchor = Path(temporary.name)
        self.root = self.anchor / "Library"
        self.root.mkdir()

    def transaction(self, *, retain: bool = False) -> PrepareTransaction:
        return PrepareTransaction(self.root, retain=retain)

    def test_default_anchor_places_backup_beside_the_media_root(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()

        transaction.backup(((source, source),))

        self.assertEqual(transaction.anchor, self.root.parent)
        directory = transaction.directory
        assert directory is not None
        self.assertEqual(directory.parent, self.anchor)
        self.assertRegex(directory.name, r"^backup_\d{8}-\d{6}$")

    def test_missing_source_during_backup_is_an_error(self) -> None:
        missing = self.root / "Missing.mkv"
        transaction = self.transaction()

        with self.assertRaisesRegex(FileNotFoundError, "missing source"):
            transaction.backup(((missing, missing),))

        self.assertIsNone(transaction.directory)

    def test_missing_backup_during_rollback_is_reported_and_retained(
        self,
    ) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        backup_directory = transaction.directory
        assert backup_directory is not None
        backup = backup_directory / source.name
        backup.unlink()
        source.write_bytes(b"modified")

        errors = transaction.rollback()

        self.assertEqual(len(errors), 1)
        self.assertIn("backup", errors[0])
        self.assertEqual(source.read_bytes(), b"modified")
        self.assertEqual(transaction.directory, backup_directory)
        self.assertTrue(backup_directory.is_dir())
        self.assertFalse(backup.exists())

    def test_failed_restore_leaves_current_and_backup_available(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        backup_directory = transaction.directory
        assert backup_directory is not None
        backup = backup_directory / source.name
        source.write_bytes(b"modified")

        with patch(
            "media_tool.prepare_transaction.os.replace",
            side_effect=OSError("injected restore failure"),
        ):
            errors = transaction.rollback()

        self.assertEqual(len(errors), 1)
        self.assertIn("injected restore failure", errors[0])
        self.assertEqual(source.read_bytes(), b"modified")
        self.assertEqual(backup.read_bytes(), b"original")
        self.assertEqual(transaction.directory, backup_directory)
        self.assertTrue(backup_directory.is_dir())

    def test_rollback_removes_generated_output(self) -> None:
        source = self.root / "Movie.mkv"
        generated = self.root / "Movie (2020).mkv"
        source.write_bytes(b"original")
        generated.write_bytes(b"generated")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        transaction.record_generated(source, generated)

        errors = transaction.rollback()

        self.assertEqual(errors, [])
        self.assertEqual(source.read_bytes(), b"original")
        self.assertFalse(generated.exists())
        self.assertIsNone(transaction.directory)

    def test_backup_deduplicates_resolved_paths(self) -> None:
        source = self.root / "Movie.mkv"
        alias = self.root / "Movie alias.mkv"
        source.write_bytes(b"original")
        alias.symlink_to(source)
        transaction = self.transaction()

        transaction.backup(((source, source), (source, alias)))

        self.assertEqual(len(transaction.records), 1)
        self.assertEqual(
            transaction.protected_paths(),
            frozenset({source.resolve()}),
        )

    def test_generated_outputs_use_resolved_identity(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))

        transaction.record_generated(
            source,
            self.root / "Subs" / ".." / source.name,
        )
        transaction.record_generated(source, source)

        self.assertEqual(transaction.generated, [])

    def test_rollback_skips_untouched_files(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))

        with patch(
            "media_tool.prepare_transaction.os.replace",
        ) as replace:
            errors = transaction.rollback()

        self.assertEqual(errors, [])
        replace.assert_not_called()
        self.assertEqual(source.read_bytes(), b"original")
        self.assertIsNone(transaction.directory)

    def test_retaining_rollback_keeps_backup_until_discarded(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        backup_directory = transaction.directory
        assert backup_directory is not None
        backup = backup_directory / source.name
        source.write_bytes(b"modified")

        errors = transaction.rollback(discard=False)

        self.assertEqual(errors, [])
        self.assertEqual(source.read_bytes(), b"original")
        self.assertEqual(backup.read_bytes(), b"original")
        self.assertEqual(transaction.directory, backup_directory)

        transaction.discard()

        self.assertIsNone(transaction.directory)
        self.assertFalse(backup_directory.exists())

    def test_commit_retains_or_removes_snapshot(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")

        retained = self.transaction(retain=True)
        retained.backup(((source, source),))
        retained_directory = retained.commit()
        assert retained_directory is not None
        self.assertTrue(retained_directory.is_dir())
        self.assertEqual(
            (retained_directory / source.name).read_bytes(),
            b"original",
        )

        removed = self.transaction()
        removed.backup(((source, source),))
        removed_directory = removed.directory
        assert removed_directory is not None
        self.assertIsNone(removed.commit())
        self.assertFalse(removed_directory.exists())


if __name__ == "__main__":
    unittest.main()
