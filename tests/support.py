# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Typed helpers shared by the test suite."""

from __future__ import annotations

import io
import os
import sys
import unittest
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TypeVar

from media_tool.naming import LanguageTag, TitleMetadata, resolve_language
from media_tool.probe import StreamDisposition, StreamInfo
from media_tool.subtitles import EmbedPlan, EmbedResult

T = TypeVar("T")


def make_stream(
    index: int,
    codec_type: str,
    *,
    codec_name: str | None = None,
    width: int | None = None,
    height: int | None = None,
    field_order: str | None = None,
    channels: int | None = None,
    channel_layout: str | None = None,
    language: str | None = None,
    title: str | None = None,
    mimetype: str | None = None,
    filename: str | None = None,
    default: bool = False,
    attached_pic: bool = False,
) -> StreamInfo:
    """Create one typed stream for probe-adjacent tests."""

    return StreamInfo(
        index=index,
        codec_type=codec_type,
        codec_name=codec_name,
        width=width,
        height=height,
        field_order=field_order,
        channels=channels,
        channel_layout=channel_layout,
        language=language,
        title=title,
        mimetype=mimetype,
        filename=filename,
        disposition=StreamDisposition(
            default=default,
            attached_pic=attached_pic,
        ),
    )


class FakeLookupService:
    """In-memory lookup service used by CLI workflow tests."""

    def __init__(
        self,
        replacements: dict[str, str] | None = None,
        error: Exception | None = None,
        provider: str | None = None,
        identifier: str | None = None,
        *,
        strict: bool = True,
    ) -> None:
        self.replacements = replacements or {}
        self.error = error
        self.provider = provider
        self.identifier = identifier
        self.strict = strict
        self.calls: list[str] = []

    def resolve_title(self, title: str) -> str:
        self.calls.append(title)
        if self.error is not None:
            raise self.error
        if title in self.replacements:
            return self.replacements[title]
        if self.strict:
            raise AssertionError(f"unexpected lookup for {title!r}")
        return title

    def resolve_name(self, title: str) -> TitleMetadata:
        return TitleMetadata(
            self.resolve_title(title),
            self.provider,
            self.identifier,
        )


def present(value: T | None) -> T:
    """Assert a value is not ``None`` and return it, narrowed.

    ``assertIsNotNone`` does not narrow for a type checker, so a test
    that then uses the value has to state the expectation twice. Wrapping
    the access instead keeps it to one, and a ``None`` names itself
    rather than surfacing as an attribute error.
    """

    if value is None:
        raise AssertionError("expected a value, got None")
    return value


def language_tag(value: str) -> LanguageTag:
    """Resolve a language tag, failing the test if it cannot be.

    ``resolve_language`` returns ``LanguageTag | None`` because an
    unknown tag is a normal outcome in production. Tests pass codes they
    know are valid, so threading the ``None`` through every call site
    only hides which assertion actually failed.
    """

    resolved = resolve_language(value)
    if resolved is None:
        raise AssertionError(f"{value!r} did not resolve to a language")
    return resolved


# Each of these names something Windows cannot do at all, rather than
# something the code under test gets wrong there, so the tests that
# depend on it are skipped instead of reported as failures.
needs_literal_names = unittest.skipIf(
    sys.platform == "win32",
    "Windows reserves ':' in file names",
)
needs_posix_permissions = unittest.skipIf(
    sys.platform == "win32",
    "Windows chmod only toggles the read-only bit",
)
needs_shebang_scripts = unittest.skipIf(
    sys.platform == "win32",
    "Windows does not run the fake tools' shebang scripts",
)


def case_sensitive_filesystem(directory: Path) -> bool:
    """Whether ``directory`` tells two spellings of a name apart.

    Probed rather than inferred from the platform: a Mac can hold a
    case-sensitive volume and a Linux box a case-insensitive one, so the
    filesystem under the fixtures is the only thing worth asking.
    """

    probe = directory / "CaseProbe"
    probe.write_bytes(b"")
    try:
        return not (directory / "caseprobe").exists()
    finally:
        probe.unlink()


def entry_named(directory: Path, name: str) -> bool:
    """Whether ``directory`` holds an entry spelled exactly ``name``.

    Path.exists() cannot answer this where the filesystem folds case: a
    file stored as "Show s01e01.mkv" answers to a query spelled "Show
    S01E01.mkv", so asserting that a renamed name is absent passed on
    Linux and failed on macOS while the code was behaving identically.
    Comparing directory entries asks about the spelling actually on
    disk, which is what those assertions mean.
    """

    return any(child.name == name for child in directory.iterdir())


def alias_case_variant(first: Path, second: Path) -> None:
    """Make one file reachable under both spellings of its name.

    A case-insensitive filesystem does this by itself -- the second
    spelling already names the first file -- so creating one is all that
    is needed. On a case-sensitive one the two are separate names, and a
    hardlink makes them one file, which is what APFS and NTFS give
    natively.

    Calling os.link unconditionally is what broke the macOS run: the
    second spelling already existed, so it raised FileExistsError and
    the tests for case-insensitive behaviour could not run on a
    case-insensitive filesystem.
    """

    if second.exists():
        return
    os.link(first, second)


def temp_output(target: Path) -> Path:
    """Mirror the temporary destination the executors write to.

    The command builders require an explicit output that differs from
    their input, because FFmpeg truncates a file used as both.
    """

    return target.parent / ".media-tool-test" / target.name


ISOLATED_CONFIG_HOME = "/nonexistent/media-tool-test-home"


def credential_env(**overrides: str | None) -> dict[str, str]:
    """Build a hermetic credential environment for ``patch.dict``.

    Credential discovery falls back to ``$XDG_CONFIG_HOME/media-tool``
    and then to ``~/.config/media-tool``, so a test that clears the
    environment without setting them either reads the developer's real
    credentials or, with no ``HOME`` at all, makes ``Path.home()`` raise.
    Both variables therefore default to a path that cannot exist.

    Pass an override to point one variable somewhere real, or ``None`` to
    omit it entirely (to exercise the ``HOME`` fallback, for instance).
    Always use with ``clear=True``.
    """

    environment = {
        "HOME": ISOLATED_CONFIG_HOME,
        "XDG_CONFIG_HOME": ISOLATED_CONFIG_HOME,
    }
    for name, value in overrides.items():
        if value is None:
            environment.pop(name, None)
        else:
            environment[name] = value
    return environment


def embed_result(
    plan: EmbedPlan,
    *,
    backup_dir: Path | None = None,
    completed: tuple[Path, ...] = (),
) -> EmbedResult:
    """Create a real EmbedResult matching an embedding plan."""

    return EmbedResult(
        output=plan.output,
        backup_dir=backup_dir or plan.video.parent / "backup",
        completed=completed,
        command=(),
    )


@contextmanager
def cli_io(cwd: Path) -> Iterator[tuple[io.StringIO, io.StringIO]]:
    """Run CLI code with redirected I/O and guaranteed cwd restoration."""

    stdout = io.StringIO()
    stderr = io.StringIO()
    previous = Path.cwd()
    os.chdir(cwd)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            yield stdout, stderr
    finally:
        os.chdir(previous)


__all__ = [
    "ISOLATED_CONFIG_HOME",
    "FakeLookupService",
    "cli_io",
    "credential_env",
    "embed_result",
    "language_tag",
    "make_stream",
    "needs_literal_names",
    "needs_posix_permissions",
    "needs_shebang_scripts",
    "present",
    "temp_output",
]
