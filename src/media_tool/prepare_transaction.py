# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Run-level snapshots and rollback for the prepare workflow."""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path

from . import debugging
from .naming import RenameOperation


def _unique_directory(parent: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = parent / f"backup_{stamp}"
    candidate = base
    suffix = 1
    while candidate.exists():
        candidate = parent / f"{base.name}-{suffix:02d}"
        suffix += 1
    return candidate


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

    def _ensure_directory(self) -> Path:
        if self.directory is None:
            self.directory = _unique_directory(self.anchor)
            self.directory.mkdir()
            debugging.LOGGER.debug(
                "prepare transaction directory: %s",
                self.directory,
            )
        return self.directory

    def record_generated(self, source: Path, output: Path) -> None:
        """Register a stage-created output that rollback must remove."""

        if output == source:
            return
        protected = {current for _, current in self.records}
        if output in protected or output in self.generated:
            return
        self.generated.append(output)
        debugging.LOGGER.debug(
            "recorded generated output: %s",
            output,
        )

    def backup(self, paths: Iterable[tuple[Path, Path]]) -> None:
        """Snapshot ``(original_path, current_path)`` pairs."""

        for original, current in paths:
            if not current.is_file():
                raise FileNotFoundError(
                    f"cannot back up missing source {current}"
                )
            relative = original.relative_to(self.root)
            directory = self._ensure_directory()
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(current, destination)
            self.records.append((destination, current))
            debugging.LOGGER.debug("snapshotted %s -> %s", current, destination)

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

    def rollback(self) -> list[str]:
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
                if debugging.enabled() and (
                    current.exists() or current.is_symlink()
                ):
                    self._preserve_failed_current(current)
                current.parent.mkdir(parents=True, exist_ok=True)
                os.replace(backup, current)
            except OSError as error:
                errors.append(f"cannot restore {current.name!r}: {error}")
        if not errors and self.directory is not None:
            shutil.rmtree(self.directory, ignore_errors=True)
            self.directory = None
        return errors

    def commit(self) -> Path | None:
        if self.directory is None:
            return None
        if self.retain:
            return self.directory
        shutil.rmtree(self.directory, ignore_errors=True)
        self.directory = None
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
