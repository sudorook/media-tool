# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Focused tests for prepare transaction snapshots and rollback."""

from __future__ import annotations

import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool.prepare_transaction import PrepareTransaction


class TransactionHarness(unittest.TestCase):
    """Fixtures for transaction tests; holds no test methods itself.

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

    def replace_content(self, path: Path, data: bytes) -> None:
        """Mutate a file the way the real stages do.

        Both executors write a temporary file and ``os.replace`` it into
        position; neither ever truncates an existing source. Writing in
        place here instead would reach the snapshot through its hardlink
        and corrupt it, which is exactly what the transaction must never
        see from a stage.
        """

        temporary = path.with_name(f".{path.name}.stage")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def transaction(self, *, retain: bool = False) -> PrepareTransaction:
        return PrepareTransaction(self.root, retain=retain)

class PrepareTransactionTests(TransactionHarness):
    """Snapshot, rollback and commit behavior."""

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
        self.replace_content(source, b"modified")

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
        self.replace_content(source, b"modified")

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
        self.replace_content(source, b"modified")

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


class SnapshotMechanismTests(TransactionHarness):
    """Cover how the snapshot is taken and why it stays valid."""

    def test_snapshot_is_a_hardlink_when_the_filesystem_allows_it(
        self,
    ) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()

        transaction.backup(((source, source),))

        backup, _ = transaction.records[0]
        self.assertEqual(backup.stat().st_ino, source.stat().st_ino)
        self.assertEqual(backup.stat().st_nlink, 2)

    def test_snapshot_survives_a_replacing_stage(self) -> None:
        """The invariant the hardlink snapshot depends on.

        Both executors build a temporary file and move it into place, so
        the original inode is never written. The snapshot therefore keeps
        the original bytes even though it shares that inode.
        """

        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        backup, _ = transaction.records[0]

        self.replace_content(source, b"remuxed")

        self.assertEqual(source.read_bytes(), b"remuxed")
        self.assertEqual(backup.read_bytes(), b"original")
        self.assertNotEqual(backup.stat().st_ino, source.stat().st_ino)

    def test_a_stage_writing_in_place_is_reported_not_restored(self) -> None:
        """A violated invariant must be loud, never silent.

        If some future stage truncated a source instead of replacing it,
        it would reach the original content through the snapshot's link.
        Restoring then would write the damaged bytes back while claiming
        success, so rollback has to refuse.
        """

        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))

        source.write_bytes(b"clobbered in place")
        errors = transaction.rollback(discard=False)

        self.assertEqual(len(errors), 1)
        self.assertIn("no longer matches the snapshot", errors[0])
        self.assertIsNotNone(transaction.directory)

    def test_a_successful_run_is_not_mistaken_for_corruption(self) -> None:
        """Dropping a link bumps the inode's ctime.

        That happens on the *successful* path, when the stage replaces
        the source and the snapshot keeps the last reference, so the
        corruption check must ignore ctime.
        """

        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        self.replace_content(source, b"remuxed")

        errors = transaction.rollback(discard=False)

        self.assertEqual(errors, [])
        self.assertEqual(source.read_bytes(), b"original")

    def test_falls_back_to_a_copy_across_filesystems(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()

        with patch(
            "media_tool.prepare_transaction.os.link",
            side_effect=OSError(errno.EXDEV, "Invalid cross-device link"),
        ):
            transaction.backup(((source, source),))

        backup, _ = transaction.records[0]
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), b"original")
        self.assertNotEqual(backup.stat().st_ino, source.stat().st_ino)

    def test_a_copied_snapshot_still_restores(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        with patch(
            "media_tool.prepare_transaction.os.link",
            side_effect=OSError(errno.EXDEV, "Invalid cross-device link"),
        ):
            transaction.backup(((source, source),))
        self.replace_content(source, b"remuxed")

        errors = transaction.rollback(discard=False)

        self.assertEqual(errors, [])
        self.assertEqual(source.read_bytes(), b"original")


class RollbackRerunTests(TransactionHarness):
    """Rollback must never consume its own recovery material."""

    def test_restoring_keeps_the_backup_in_place(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        backup, _ = transaction.records[0]
        self.replace_content(source, b"remuxed")

        errors = transaction.rollback(discard=False)

        self.assertEqual(errors, [])
        self.assertEqual(source.read_bytes(), b"original")
        self.assertTrue(backup.is_file(), "backup was consumed by restore")
        self.assertEqual(backup.read_bytes(), b"original")

    def test_rollback_can_be_run_again_after_a_partial_failure(self) -> None:
        """The property the old os.replace restore made impossible.

        It moved each backup out as it went, so a rollback that died
        half way had destroyed the only copy of everything it had
        already restored.
        """

        first = self.root / "A.mkv"
        second = self.root / "B.mkv"
        first.write_bytes(b"first original")
        second.write_bytes(b"second original")
        transaction = self.transaction()
        transaction.backup(((first, first), (second, second)))
        self.replace_content(first, b"first remuxed")
        self.replace_content(second, b"second remuxed")

        # Fail on the first record rollback touches (records are walked
        # in reverse, so that is B).
        calls = {"n": 0}
        real = PrepareTransaction._restore_backup

        def flaky(backup: Path, current: Path) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("injected restore failure")
            real(backup, current)

        with patch.object(
            PrepareTransaction,
            "_restore_backup",
            side_effect=flaky,
        ):
            errors = transaction.rollback(discard=False)

        self.assertEqual(len(errors), 1)
        self.assertIn("injected restore failure", errors[0])

        # Both snapshots survive, so a second attempt completes.
        retry = transaction.rollback(discard=False)

        self.assertEqual(retry, [])
        self.assertEqual(first.read_bytes(), b"first original")
        self.assertEqual(second.read_bytes(), b"second original")


class DiscardReportingTests(TransactionHarness):
    def test_discard_reports_a_failure_and_keeps_the_directory(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        directory = transaction.directory

        with patch(
            "media_tool.prepare_transaction.shutil.rmtree",
            side_effect=OSError("device busy"),
        ):
            errors = transaction.discard()

        self.assertEqual(len(errors), 1)
        self.assertIn("device busy", errors[0])
        # The caller must still be able to tell the user where it is.
        self.assertEqual(transaction.directory, directory)

    def test_discard_is_silent_on_success(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        directory = transaction.directory
        assert directory is not None

        self.assertEqual(transaction.discard(), [])
        self.assertIsNone(transaction.directory)
        self.assertFalse(directory.exists())

    def test_an_empty_generated_directory_is_removed(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        generated = self.root / "Generated"
        generated.mkdir()
        transaction = self.transaction()
        transaction.backup(((source, source),))
        transaction.record_generated(source, generated)

        errors = transaction.rollback(discard=False)

        self.assertEqual(errors, [])
        self.assertFalse(generated.exists())

    def test_a_non_empty_generated_directory_is_reported(self) -> None:
        source = self.root / "Movie.mkv"
        source.write_bytes(b"original")
        generated = self.root / "Generated"
        generated.mkdir()
        (generated / "keep.txt").write_bytes(b"data")
        transaction = self.transaction()
        transaction.backup(((source, source),))
        transaction.record_generated(source, generated)

        errors = transaction.rollback(discard=False)

        self.assertEqual(len(errors), 1)
        self.assertIn("generated directory", errors[0])
        self.assertTrue((generated / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()
