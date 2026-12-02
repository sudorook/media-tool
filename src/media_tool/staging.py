# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Temporary output staging shared by the metadata and subtitle stages.

Both stages work the same way: build the new file next to the original,
check it, then move it into place. The pieces here were duplicated
verbatim in both modules, differing only in a log prefix, so a fix to
one silently left the other behind.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from . import debugging
from .probe import (
    copied_stream_mismatch,
    count_stream_packets,
)

# Leading dot so the directory is hidden on POSIX while a stage runs.
TEMPORARY_DIRECTORY_PREFIX = ".media-tool-"


def claim_suffixed_path(
    base: Path,
    create: Callable[[Path], None],
    *,
    limit: int = 100,
) -> Path:
    """Claim ``base``, or ``base-01``, ``base-02``, ... and return it.

    ``create`` must raise ``FileExistsError`` when the name is taken and
    otherwise take it, so the name is reserved by the same call that
    tests it. Several timestamped paths -- backups, snapshots, debug
    directories -- collide whenever two runs start in the same second,
    and each had grown its own loop; two of those checked with
    ``exists()`` first and could still lose the name to a concurrent
    run in between.
    """

    for index in range(limit):
        candidate = (
            base
            if index == 0
            else base.with_name(f"{base.name}-{index:02d}")
        )
        try:
            create(candidate)
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError(
        f"cannot find an unused name for {base} after {limit} attempts"
    )


def temporary_output_path(target: Path) -> Path:
    """Reserve a path for a stage's output beside ``target``.

    The private directory keeps the name inside it free without a
    check-then-act race, and placing it in the same parent keeps the
    final ``os.replace`` on one filesystem so it stays atomic.
    """

    directory = Path(
        tempfile.mkdtemp(
            prefix=TEMPORARY_DIRECTORY_PREFIX,
            dir=target.parent,
        )
    )
    return directory / target.name


def discard_temporary_output(path: Path, *, label: str) -> None:
    """Remove a staged output and the directory reserved for it.

    Failures are logged rather than raised: this runs on the way out of
    a stage, including while an earlier exception is propagating, and
    losing a temporary file matters far less than losing that error.
    """

    directory = path.parent
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        debugging.LOGGER.debug(
            "%s: cannot remove temporary output %s: %s",
            label,
            path,
            error,
        )
    if directory.name.startswith(TEMPORARY_DIRECTORY_PREFIX):
        try:
            directory.rmdir()
        except OSError as error:
            debugging.LOGGER.debug(
                "%s: cannot remove temporary directory %s: %s",
                label,
                directory,
                error,
            )


def copied_stream_difference(
    original: Path,
    produced: Path,
    *,
    timeout: int,
    probe_size: str | int | None = None,
    analyze_duration: str | int | None = None,
) -> str | None:
    """Describe how ``produced`` differs from ``original``, or ``None``.

    Both stages copy video and audio rather than re-encoding, so the
    packet counts must match exactly. Raises ``MediaProbeError`` when
    either file cannot be probed; callers wrap that in the execution
    error their own API promises.
    """

    counts = [
        count_stream_packets(
            path,
            probe_size=probe_size,
            analyze_duration=analyze_duration,
            timeout=timeout,
        )
        for path in (original, produced)
    ]
    return copied_stream_mismatch(*counts)


__all__ = [
    "TEMPORARY_DIRECTORY_PREFIX",
    "claim_suffixed_path",
    "copied_stream_difference",
    "discard_temporary_output",
    "temporary_output_path",
]
