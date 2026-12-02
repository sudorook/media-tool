# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Debug logging and failed-artifact preservation for CLI workflows."""

from __future__ import annotations

import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path

LOGGER = logging.getLogger("media_tool")
LOGGER.propagate = False


class _BufferHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:
            self.handleError(record)


class DebugSession:
    """One run's debug log and preserved artifacts.

    Records are buffered in memory and only written out when the run
    fails, so a successful ``--debug`` run leaves nothing behind. The
    directory is created lazily next to whatever the run is working on.
    """

    def __init__(self, prog: str) -> None:
        self.prog = prog
        self.anchor = Path.cwd()
        self.anchor_set = False
        self.directory: Path | None = None
        self.buffer = _BufferHandler()
        self.buffer.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        self.stream = logging.StreamHandler(sys.stderr)
        self.stream.setFormatter(
            logging.Formatter("%(levelname)s %(message)s")
        )

    def set_anchor(self, path: Path) -> None:
        self.anchor = path
        self.anchor_set = True

    def _ensure_directory(self, anchor: Path | None = None) -> Path | None:
        if self.directory is not None:
            return self.directory
        parent = self.anchor if self.anchor_set else (anchor or self.anchor)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = parent / f"debug_{stamp}"
        candidate = base
        suffix = 1
        while candidate.exists():
            candidate = parent / f"{base.name}-{suffix:02d}"
            suffix += 1
        try:
            candidate.mkdir(parents=True)
        except OSError as error:
            LOGGER.warning("cannot create debug directory: %s", error)
            return None
        self.directory = candidate
        return candidate

    def preserve_artifact(
        self,
        path: Path,
        *,
        label: str | None = None,
        anchor: Path | None = None,
    ) -> Path | None:
        directory = self._ensure_directory(anchor)
        if directory is None:
            return None
        relative = Path(label) if label else Path(path.name)
        parts = [
            part
            for part in relative.parts
            if part not in {"", ".", "..", "/"}
        ]
        destination = directory.joinpath(*parts) if parts else directory / path.name
        suffix = 1
        original = destination
        while destination.exists():
            destination = original.with_name(
                f"{original.name}-{suffix:02d}"
            )
            suffix += 1
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(destination))
        except OSError as error:
            LOGGER.warning(
                "cannot preserve debug artifact %s: %s",
                path,
                error,
            )
            return None
        LOGGER.info("preserved debug artifact: %s", destination)
        return destination

    def finish(self, status: int, message: str | None = None) -> None:
        if status != 0:
            directory = self._ensure_directory()
            if directory is not None:
                lines = [
                    f"program: {self.prog}",
                    f"status: {status}",
                ]
                if message:
                    lines.append(f"message: {message}")
                lines.append("")
                lines.extend(self.buffer.lines)
                try:
                    (directory / "debug.log").write_text(
                        "\n".join(lines).rstrip() + "\n",
                        encoding="utf-8",
                    )
                except OSError as error:
                    LOGGER.warning("cannot write debug log: %s", error)
        _reset_logger()


_SESSION: DebugSession | None = None


def _reset_logger() -> None:
    LOGGER.setLevel(logging.CRITICAL + 1)
    for handler in LOGGER.handlers[:]:
        LOGGER.removeHandler(handler)
        handler.close()


def configure_debug(enabled: bool, prog: str) -> None:
    """Start or clear the debug session for this process.

    Safe to call when debugging is off, which resets the logger and
    discards any previous session.
    """

    global _SESSION
    _reset_logger()
    _SESSION = None
    if not enabled:
        return
    session = DebugSession(prog)
    LOGGER.setLevel(logging.DEBUG)
    LOGGER.addHandler(session.stream)
    LOGGER.addHandler(session.buffer)
    _SESSION = session


def set_anchor(path: Path) -> None:
    """Point the debug directory at the tree being processed.

    Without this it lands in the working directory, which is rarely
    where the user is looking. Ignored when debugging is off.
    """

    if _SESSION is not None:
        _SESSION.set_anchor(path)


def preserve_artifact(
    path: Path,
    *,
    label: str | None = None,
    anchor: Path | None = None,
) -> Path | None:
    """Move a failed output into the debug directory.

    Returns where it was kept, or ``None`` when debugging is off or the
    directory could not be created -- callers treat that as "not
    preserved" and clean the file up themselves.
    """

    if _SESSION is None:
        return None
    return _SESSION.preserve_artifact(path, label=label, anchor=anchor)


def enabled() -> bool:
    """Whether a debug session is active.

    Consulted by code that keeps failed output for inspection instead
    of deleting it.
    """

    return _SESSION is not None


def finish(status: int, message: str | None = None) -> None:
    """End the session, writing the log only if the run failed.

    A zero status discards everything buffered, so a successful
    ``--debug`` run produces no directory at all.
    """

    global _SESSION
    session = _SESSION
    _SESSION = None
    if session is not None:
        session.finish(status, message)


__all__ = [
    "LOGGER",
    "configure_debug",
    "enabled",
    "finish",
    "preserve_artifact",
    "set_anchor",
]
