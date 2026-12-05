# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Run-level snapshots and rollback for the prepare workflow."""

from __future__ import annotations

import errno
import filecmp
import os
import shutil
import tempfile
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from . import debugging
from .naming import RenameOperation, is_case_only_rename
from .staging import claim_suffixed_path

_CONTENT_COMPARE_LIMIT = 8 * 1024 * 1024


class _FileIdentity(NamedTuple):
    """Enough of a stat to notice a file was replaced or rewritten."""

    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def of(cls, path: Path) -> _FileIdentity:
        info = path.stat()
        return cls(
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    @property
    def content(self) -> tuple[int, int, int, int]:
        """The fields that change only when the bytes change.

        ``ctime`` is excluded deliberately: removing a link decrements
        the inode's link count and so bumps its ctime, and that happens
        on the *successful* path, when a stage replaces the source path
        and leaves the snapshot holding the last reference. Comparing
        ctime would report every successful run as a corrupt snapshot.
        """

        return (self.device, self.inode, self.size, self.mtime_ns)


def _fsync_directory(path: Path) -> None:
    """Flush a directory entry so a new link survives a crash.

    Attempted rather than gated on the platform: Windows cannot open a
    directory handle this way and raises, which disables the call on its
    own. Failing to flush is not an error -- the snapshot is still
    present, just not guaranteed durable.
    """

    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError as error:
        debugging.LOGGER.debug("cannot flush directory %s: %s", path, error)
    finally:
        os.close(descriptor)


def _fsync_file(path: Path) -> None:
    """Flush a copied file's contents to storage."""

    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError as error:
        debugging.LOGGER.debug("cannot flush %s: %s", path, error)
    finally:
        os.close(descriptor)


def _link_or_copy(source: Path, destination: Path) -> bool:
    """Hardlink ``source`` to ``destination``, copying if that fails.

    Returns ``True`` when a link was made. A link costs no space and no
    time, and the snapshot it produces is already durable because the
    bytes are the caller's existing file. Whether a link is possible is
    discovered by attempting it, which covers cross-device anchors,
    filesystems without hardlinks such as exFAT, and network shares,
    without having to identify any of them.

    This is safe only because no stage writes into an existing source
    inode: both executors build a temporary file and then rename or
    ``os.replace`` it into position, so the snapshot keeps the original
    content. ``test_snapshot_survives_a_replacing_stage`` pins that.
    """

    try:
        os.link(source, destination)
        return True
    except OSError as error:
        debugging.LOGGER.debug(
            "cannot link %s, copying instead: %s",
            source,
            error,
        )
        shutil.copy2(source, destination)
        _fsync_file(destination)
        return False


class PrepareTransaction:
    """Snapshot source files before stages and restore them on failure."""

    def __init__(
        self,
        root: Path,
        *,
        retain: bool,
        anchor: Path | None = None,
    ) -> None:
        self.root = root
        self.retain = retain
        self.anchor = anchor if anchor is not None else root.parent
        self.directory: Path | None = None
        self.records: list[tuple[Path, Path]] = []
        self.generated: list[Path] = []
        self._recorded_currents: set[Path] = set()
        self._snapshot_stats: dict[Path, _FileIdentity] = {}
        self._backup_stats: dict[Path, _FileIdentity] = {}

    def _ensure_directory(self) -> Path:
        if self.directory is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.directory = claim_suffixed_path(
                self.anchor / f"backup_{stamp}",
                Path.mkdir,
            )
            debugging.LOGGER.debug(
                "prepare transaction directory: %s",
                self.directory,
            )
        return self.directory

    def protected_paths(self) -> frozenset[Path]:
        """Return the resolved paths covered by snapshot records."""

        return frozenset(current for _, current in self.records)

    def record_generated(self, source: Path, output: Path) -> None:
        """Register a stage-created output that rollback must remove."""

        source_path = source.resolve()
        output_path = output.resolve()
        if output_path == source_path:
            return
        protected = self.protected_paths()
        if output_path in protected or output_path in self.generated:
            return
        self.generated.append(output_path)
        debugging.LOGGER.debug(
            "recorded generated output: %s",
            output_path,
        )

    def backup(self, paths: Iterable[tuple[Path, Path]]) -> None:
        """Snapshot ``(original_path, current_path)`` pairs."""

        for original, current in paths:
            current_path = current.resolve()
            if current_path in self._recorded_currents:
                continue
            if not current_path.is_file():
                raise FileNotFoundError(
                    f"cannot back up missing source {current_path}"
                )
            relative = self._relative_to_root(
                original.resolve(),
                self.root.resolve(),
            )
            directory = self._ensure_directory()
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            linked = _link_or_copy(current_path, destination)
            _fsync_directory(destination.parent)
            self.records.append((destination, current_path))
            self._recorded_currents.add(current_path)
            self._snapshot_stats[current_path] = _FileIdentity.of(
                current_path
            )
            self._backup_stats[destination] = _FileIdentity.of(destination)
            debugging.LOGGER.debug(
                "snapshotted %s -> %s (%s)",
                current_path,
                destination,
                "link" if linked else "copy",
            )

    @staticmethod
    def _relative_to_root(path: Path, root: Path) -> Path:
        try:
            return path.relative_to(root)
        except ValueError:
            return Path(path.name)

    def _preserve_failed_current(self, current: Path) -> None:
        relative = self._relative_to_root(current, self.root)
        directory = self._ensure_directory()
        source = directory / f".failed-{relative.name}"
        suffix = 1
        while source.exists():
            source = directory / f".failed-{relative.name}-{suffix:02d}"
            suffix += 1
        try:
            shutil.copy2(current, source)
            preserved = debugging.preserve_artifact(
                source,
                label=relative.as_posix(),
                anchor=self.anchor,
            )
            if preserved is None:
                debugging.LOGGER.warning(
                    "cannot preserve failed output %s",
                    current,
                )
        except OSError as error:
            debugging.LOGGER.warning(
                "cannot preserve failed output %s: %s",
                current,
                error,
            )

    def _discard(self, path: Path, label: str) -> None:
        if debugging.enabled():
            preserved = debugging.preserve_artifact(
                path,
                label=label,
                anchor=self.anchor,
            )
            if preserved is None:
                raise OSError(f"cannot preserve failed output {path}")
            return
        path.unlink()

    def _snapshot_corruption(self, backup: Path) -> str | None:
        """Describe how the snapshot changed since it was taken, if at all.

        A snapshot is normally a hardlink to the original file, which
        costs nothing and is safe because every stage replaces files
        rather than writing into the existing inode. Should some stage
        ever truncate or rewrite a source in place, it would reach the
        original content through that link and the snapshot would no
        longer hold what it promised. Restoring it would then overwrite
        the output with the same damaged bytes while reporting success,
        so compare against the identity recorded at snapshot time and
        refuse instead.
        """

        expected = self._backup_stats.get(backup)
        if expected is None:
            return None
        try:
            identity = _FileIdentity.of(backup)
        except OSError as error:
            return f"cannot stat backup: {error}"
        if identity.content == expected.content:
            return None
        return (
            "backup no longer matches the snapshot taken at the start of "
            f"the run (size {expected.size} -> {identity.size}, modified "
            f"{expected.mtime_ns} -> {identity.mtime_ns}); the original "
            "content is not recoverable from it"
        )

    def _unchanged_since_snapshot(
        self,
        current: Path,
        backup: Path,
    ) -> bool:
        snapshot = self._snapshot_stats.get(current)
        if snapshot is None:
            return False
        try:
            identity = _FileIdentity.of(current)
        except OSError:
            return False
        if snapshot != identity:
            return False
        if identity.size > _CONTENT_COMPARE_LIMIT:
            return False
        try:
            return filecmp.cmp(backup, current, shallow=False)
        except OSError:
            return False

    @staticmethod
    def _restore_backup(backup: Path, current: Path) -> None:
        """Put the snapshot's content back, keeping the snapshot.

        The backup is never moved out of the snapshot directory. It used
        to be, via ``os.replace(backup, current)``, which meant a
        rollback that failed part way had already destroyed the only
        copy of everything it had restored so far -- a second attempt
        was impossible. Staging a link instead costs nothing and leaves
        rollback safe to re-run.

        The staging directory is created fresh by ``mkdtemp``, so the
        name inside it cannot already be taken; that keeps the link
        race-free without a retry loop.
        """

        staging = Path(
            tempfile.mkdtemp(
                prefix=f".{current.name}.",
                suffix=".restore",
                dir=current.parent,
            )
        )
        try:
            temporary = staging / current.name
            _link_or_copy(backup, temporary)
            os.replace(temporary, current)
            _fsync_directory(current.parent)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def rollback(self, *, discard: bool = True) -> list[str]:
        errors: list[str] = []
        for generated in reversed(self.generated):
            try:
                if not (generated.exists() or generated.is_symlink()):
                    continue
                if generated.is_dir() and not generated.is_symlink():
                    # Remove it only when empty. A recorded output is
                    # never a directory today, so this branch is
                    # defensive, and recursively deleting a path taken
                    # from bookkeeping is how bookkeeping bugs turn into
                    # data loss.
                    try:
                        generated.rmdir()
                    except OSError as error:
                        errors.append(
                            f"cannot remove generated directory "
                            f"{generated.name!r}: {error}"
                        )
                    continue
                self._discard(generated, generated.name)
            except OSError as error:
                errors.append(
                    f"cannot remove generated output {generated.name!r}: "
                    f"{error}"
                )
        for backup, current in reversed(self.records):
            try:
                if not backup.is_file():
                    errors.append(
                        f"cannot restore {current.name!r}: backup is missing"
                    )
                    continue
                corruption = self._snapshot_corruption(backup)
                if corruption is not None:
                    errors.append(
                        f"cannot restore {current.name!r}: {corruption}"
                    )
                    continue
                if self._unchanged_since_snapshot(current, backup):
                    continue
                if debugging.enabled() and (
                    current.exists() or current.is_symlink()
                ):
                    self._preserve_failed_current(current)
                current.parent.mkdir(parents=True, exist_ok=True)
                self._restore_backup(backup, current)
            except OSError as error:
                errors.append(f"cannot restore {current.name!r}: {error}")
        if not errors and discard:
            errors.extend(self.discard())
        return errors

    def discard(self) -> list[str]:
        """Remove the snapshot directory, reporting what went wrong.

        Previously this swallowed every failure via
        ``ignore_errors=True`` and cleared ``directory`` regardless, so
        a snapshot left on disk was indistinguishable from a clean
        removal and the caller told the user there was no backup to find.
        """

        if self.directory is None:
            return []
        try:
            shutil.rmtree(self.directory)
        except OSError as error:
            return [
                f"cannot remove backup directory {self.directory}: {error}"
            ]
        self.directory = None
        return []

    def commit(self) -> Path | None:
        if self.directory is None:
            return None
        if self.retain:
            return self.directory
        for error in self.discard():
            debugging.LOGGER.warning("%s", error)
        return self.directory


def _rebase_destination(
    path: Path,
    directories: Sequence[RenameOperation],
) -> Path:
    for operation in directories:
        try:
            relative = path.relative_to(operation.destination)
        except ValueError:
            continue
        return operation.source / relative
    return path


def _remove_empty_created_directories(
    directories: Iterable[Path],
) -> list[str]:
    errors: list[str] = []
    candidates = {
        directory
        for directory in directories
        if directory.exists()
        and directory.is_dir()
        and not directory.is_symlink()
    }
    for directory in sorted(
        candidates,
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except FileNotFoundError:
            continue
        except OSError as error:
            if error.errno in {errno.ENOTEMPTY, errno.EEXIST}:
                continue
            errors.append(
                f"cannot remove created directory {directory}: {error}"
            )
    return errors


def rollback_renames(
    files: Sequence[RenameOperation],
    directories: Sequence[RenameOperation],
    created_directories: Iterable[Path] = (),
) -> list[str]:
    """Reverse completed directory moves, then rebase and reverse file moves."""

    errors: list[str] = []
    for operation in reversed(directories):
        try:
            if not operation.destination.exists():
                continue
            # A case-only rename resolves to this very directory on a
            # case-insensitive filesystem, so the guard below would read
            # it as something already occupying the name and refuse to
            # undo the move.
            case_only = is_case_only_rename(
                operation.destination,
                operation.source,
            )
            if (
                operation.source.exists() or operation.source.is_symlink()
            ) and not case_only:
                errors.append(
                    f"cannot restore {operation.source.name!r}: "
                    "destination already exists"
                )
                continue
            operation.source.parent.mkdir(parents=True, exist_ok=True)
            if case_only:
                os.replace(operation.destination, operation.source)
            else:
                operation.destination.rename(operation.source)
        except OSError as error:
            errors.append(f"cannot restore {operation.source.name!r}: {error}")
    for operation in reversed(files):
        try:
            destination = _rebase_destination(
                operation.destination,
                directories,
            )
            if not destination.exists():
                continue
            case_only = is_case_only_rename(destination, operation.source)
            if (
                operation.source.exists() or operation.source.is_symlink()
            ) and not case_only:
                errors.append(
                    f"cannot restore {operation.source.name!r}: "
                    "destination already exists"
                )
                continue
            operation.source.parent.mkdir(parents=True, exist_ok=True)
            if case_only:
                os.replace(destination, operation.source)
            else:
                destination.rename(operation.source)
        except OSError as error:
            errors.append(f"cannot restore {operation.source.name!r}: {error}")
    created = set(created_directories)
    rebased_created = [
        _rebase_destination(directory, directories)
        for directory in created
    ]
    created.update(rebased_created)
    errors.extend(_remove_empty_created_directories(created))
    return errors


__all__ = ["PrepareTransaction", "rollback_renames"]
