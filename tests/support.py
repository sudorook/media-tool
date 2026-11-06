# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Typed helpers shared by the test suite."""

from __future__ import annotations

import io
import os
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

from media_tool.naming import TitleMetadata
from media_tool.probe import StreamDisposition, StreamInfo
from media_tool.subtitles import EmbedPlan, EmbedResult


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


def fake_lookup_service(
    replacements: dict[str, str] | None = None,
    error: Exception | None = None,
    provider: str | None = None,
    identifier: str | None = None,
    *,
    strict: bool = False,
) -> FakeLookupService:
    """Create a fake lookup service that defaults to lenient resolution."""

    return FakeLookupService(
        replacements,
        error,
        provider,
        identifier,
        strict=strict,
    )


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
    "FakeLookupService",
    "cli_io",
    "embed_result",
    "fake_lookup_service",
    "make_stream",
]
