# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Media filename normalization and safe rename planning."""

from .naming import (
    AUDIO_EXTENSIONS,
    SUBTITLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    InvalidFilenameError,
    LanguageTag,
    MediaKind,
    MediaMetadata,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    build_rename_plan,
    classify_media,
    cleanup_title,
    execute_rename_plan,
    normalize_filename,
    parse_subtitle_metadata,
    resolve_language,
)

__all__ = [
    "AUDIO_EXTENSIONS",
    "SUBTITLE_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "InvalidFilenameError",
    "LanguageTag",
    "MediaKind",
    "MediaMetadata",
    "RenameExecutionError",
    "RenameOperation",
    "RenamePlan",
    "build_rename_plan",
    "classify_media",
    "cleanup_title",
    "execute_rename_plan",
    "normalize_filename",
    "parse_subtitle_metadata",
    "resolve_language",
]
