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

from . import debugging
from .naming import RenameOperation

_CONTENT_COMPARE_LIMIT = 8 * 1024 * 1024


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
        self._snapshot_stats: dict[Path, tuple[int, int, int, int, int]] = {}

    def _ensure_directory(self) -> Path:
        if self.directory is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base = self.anchor / f"backup_{stamp}"
            suffix = 1
            while True:
                candidate = (
                    base
                    if suffix == 1
                    else base.with_name(f"{base.name}-{suffix - 1:02d}")
                )
                try:
                    candidate.mkdir()
                except FileExistsError:
                    suffix += 1
                    continue
                self.directory = candidate
                break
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
            shutil.copy2(current_path, destination)
            current_stat = current_path.stat()
            self.records.append((destination, current_path))
            self._recorded_currents.add(current_path)
            self._snapshot_stats[current_path] = (
                current_stat.st_dev,
                current_stat.st_ino,
                current_stat.st_size,
                current_stat.st_mtime_ns,
                current_stat.st_ctime_ns,
            )
            debugging.LOGGER.debug(
                "snapshotted %s -> %s",
                current_path,
                destination,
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

    def _unchanged_since_snapshot(
        self,
        current: Path,
        backup: Path,
    ) -> bool:
        snapshot = self._snapshot_stats.get(current)
        if snapshot is None:
            return False
        try:
            current_stat = current.stat()
        except OSError:
            return False
        if snapshot != (
            current_stat.st_dev,
            current_stat.st_ino,
            current_stat.st_size,
            current_stat.st_mtime_ns,
            current_stat.st_ctime_ns,
        ):
            return False
        if current_stat.st_size > _CONTENT_COMPARE_LIMIT:
            return False
        try:
            return filecmp.cmp(backup, current, shallow=False)
        except OSError:
            return False

    @staticmethod
    def _restore_backup(
        backup: Path,
        current: Path,
        *,
        keep_backup: bool,
    ) -> None:
        if not keep_backup:
            os.replace(backup, current)
            return

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{current.name}.",
            suffix=".restore",
            dir=current.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copy2(backup, temporary)
            os.replace(temporary, current)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def rollback(self, *, discard: bool = True) -> list[str]:
        errors: list[str] = []
        for generated in reversed(self.generated):
            try:
                if not (generated.exists() or generated.is_symlink()):
                    continue
                if generated.is_dir() and not generated.is_symlink():
                    errors.append(
                        f"cannot remove generated directory {generated.name!r}"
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
                if self._unchanged_since_snapshot(current, backup):
                    continue
                if debugging.enabled() and (
                    current.exists() or current.is_symlink()
                ):
                    self._preserve_failed_current(current)
                current.parent.mkdir(parents=True, exist_ok=True)
                self._restore_backup(
                    backup,
                    current,
                    keep_backup=not discard,
                )
            except OSError as error:
                errors.append(f"cannot restore {current.name!r}: {error}")
        if not errors and discard:
            self.discard()
        return errors

    def discard(self) -> None:
        if self.directory is not None:
            shutil.rmtree(self.directory, ignore_errors=True)
            self.directory = None

    def commit(self) -> Path | None:
        if self.directory is None:
            return None
        if self.retain:
            return self.directory
        self.discard()
        return None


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
            if operation.source.exists() or operation.source.is_symlink():
                errors.append(
                    f"cannot restore {operation.source.name!r}: "
                    "destination already exists"
                )
                continue
            operation.source.parent.mkdir(parents=True, exist_ok=True)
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
            if operation.source.exists() or operation.source.is_symlink():
                errors.append(
                    f"cannot restore {operation.source.name!r}: "
                    "destination already exists"
                )
                continue
            operation.source.parent.mkdir(parents=True, exist_ok=True)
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
