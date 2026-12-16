# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for subtitle discovery, remux planning, and cleanup."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from media_tool import (
    EmbedOptions,
    EmbedPlan,
    MediaInfo,
    MediaProbeError,
    SubtitleExecutionError,
    SubtitleSource,
    build_embed_plan,
    build_ffmpeg_command,
    clean_subtitle_text,
    decode_subtitle_bytes,
    discover_subtitles,
    execute_embed_plan,
)
from media_tool.probe import StreamPacketCount
from media_tool.staging import temporary_output_path
from media_tool.subtitles import (
    _create_backup_directory,
    _move_to_backup,
    _prepare_sources,
    _unique_backup_directory,
)
from tests.support import (
    language_tag,
    make_stream,
    needs_posix_permissions,
    present,
    temp_output,
)


def option_value(command: list[str], option: str) -> str:
    """Return the argument immediately following one FFmpeg option."""

    return command[command.index(option) + 1]


def option_pairs(command: list[str]) -> list[tuple[str, str]]:
    """Return adjacent FFmpeg option/value pairs."""

    return list(zip(command, command[1:]))


def input_arguments(command: list[str]) -> list[str]:
    """Return the values of all FFmpeg input options."""

    return [
        value
        for option, value in option_pairs(command)
        if option == "-i"
    ]


def video_info(*subtitle_codecs: str) -> MediaInfo:
    streams = [
        make_stream(0, "video", codec_name="h264", default=True),
        make_stream(1, "audio", codec_name="aac", default=True),
    ]
    streams.extend(
        make_stream(index, "subtitle", codec_name=codec)
        for index, codec in enumerate(subtitle_codecs, start=2)
    )
    return MediaInfo(streams=tuple(streams))


def subtitle_info(
    codec: str,
    count: int = 1,
    *,
    languages: tuple[str | None, ...] | None = None,
) -> MediaInfo:
    stream_languages = languages if languages is not None else (None,) * count
    return MediaInfo(
        streams=tuple(
            make_stream(
                index,
                "subtitle",
                codec_name=codec,
                language=language,
            )
            for index, language in enumerate(stream_languages)
        )
    )


def make_source(
    path: Path,
    *,
    language: str = "en",
    flags: tuple[str, ...] = (),
    codec: str = "subrip",
    count: int = 1,
    image: bool = False,
    index_path: Path | None = None,
) -> SubtitleSource:
    return SubtitleSource(
        path=path,
        index_path=index_path,
        language=language_tag(language),
        flags=flags,
        codec_name=codec,
        stream_count=count,
        is_image=image,
    )


def make_plan(
    root: Path,
    sources: tuple[SubtitleSource, ...] = (),
    *,
    output: Path | None = None,
    output_container: str = ".mkv",
    force: bool = False,
    no_default: bool = False,
    existing: int = 0,
    existing_codecs: tuple[str, ...] | None = None,
    default_index: int | None = None,
    primary_video_codec: str | None = None,
    primary_video_output_index: int = 0,
) -> EmbedPlan:
    video = output or root / "Movie.mkv"
    return EmbedPlan(
        video=video,
        output=output or video,
        output_container=output_container,
        options=EmbedOptions(
            force=force,
            no_default=no_default,
            default_language="eng",
        ),
        default_language=language_tag("eng"),
        sources=sources,
        existing_subtitle_count=existing,
        default_source_index=default_index,
        existing_subtitle_codecs=(
            existing_codecs
            if existing_codecs is not None
            else ("subrip",) * existing
        ),
        primary_video_codec=primary_video_codec,
        primary_video_output_index=primary_video_output_index,
    )


class DiscoveryTests(unittest.TestCase):
    def test_matches_base_and_strict_suffixes_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.mkv").write_bytes(b"")
            expected = (
                root / "Movie.en.srt",
                root / "Movie.hi.srt",
                root / "Movie.en.forced.srt",
            )
            ignored = (
                root / "Movie.2.en.srt",
                root / "Movie.trailer.en.srt",
                root / "Movie.sample.srt",
                root / "Other.en.srt",
            )
            for path in (*expected, *ignored):
                path.write_bytes(b"")

            candidates, warnings = discover_subtitles(
                root / "Movie.mkv",
                default_language=language_tag("eng"),
            )

            self.assertEqual(
                [candidate.path.name for candidate in candidates],
                sorted(path.name for path in expected),
            )
            self.assertEqual(warnings, ())

    def test_matches_jellyfin_version_label_base(self) -> None:
        for name in (
            "Movie (2020) - 1080p 5.1ch.mkv",
            "Movie (2020) - 1080p 5.1ch+.mkv",
        ):
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    video = root / name
                    video.write_bytes(b"")
                    subtitle = root / "Movie (2020).en.srt"
                    subtitle.write_bytes(b"")

                    candidates, _ = discover_subtitles(
                        video,
                        default_language=language_tag("eng"),
                    )

                    self.assertEqual(
                        [item.path for item in candidates],
                        [subtitle],
                    )
                    self.assertEqual(present(candidates[0].language).code, "en")

    def test_keeps_complete_regional_and_script_tags(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            expected = {
                "Movie.pt-BR.srt": ("pt-BR", "por"),
                "Movie.pt-PT.srt": ("pt-PT", "por"),
                "Movie.es-ES.srt": ("es-ES", "spa"),
                "Movie.es-419.srt": ("es-419", "spa"),
                "Movie.cmn-Hant.srt": ("cmn-Hant", "cmn"),
            }
            for name in expected:
                (root / name).write_bytes(b"")

            candidates, warnings = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )

            self.assertEqual(warnings, ())
            parsed = {
                candidate.path.name: (
                    present(candidate.language).code,
                    present(candidate.language).alpha_3,
                )
                for candidate in candidates
            }
            self.assertEqual(parsed, expected)

    def test_searches_subtitle_directories_beside_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            subs = root / "Subs"
            subs.mkdir()
            names = (
                "SW-eng-sdh-native.srt",
                "SW-spa-419-full.srt",
                "SW-zho-cmn-hant-full.srt",
                "SW-fra-titles.srt",
                "SW-fra-alien-35mm.srt",
            )
            for name in names:
                (subs / name).write_bytes(b"")

            candidates, warnings = discover_subtitles(
                video,
                default_language=language_tag("eng"),
                strict_directories=False,
            )

            self.assertEqual(warnings, ())
            parsed = {
                candidate.path.name: (
                    present(candidate.language).code,
                    present(candidate.language).alpha_3,
                    candidate.flags,
                )
                for candidate in candidates
            }
            self.assertEqual(parsed["SW-eng-sdh-native.srt"], ("en", "eng", ("sdh",)))
            self.assertEqual(parsed["SW-spa-419-full.srt"], ("es-419", "spa", ()))
            self.assertEqual(parsed["SW-zho-cmn-hant-full.srt"], ("cmn-Hant", "cmn", ()))
            self.assertEqual(parsed["SW-fra-titles.srt"], ("fr", "fra", ()))
            self.assertEqual(parsed["SW-fra-alien-35mm.srt"], ("fr", "fra", ()))

    def test_strict_directories_match_only_the_supplied_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E02.mkv"
            video.write_bytes(b"")
            subs = root / "Subs"
            subs.mkdir()
            names = (
                "Show.S01E01.en.srt",
                "Show.S01E02.en.srt",
                "Show.S01E02.pt-BR.srt",
            )
            for name in names:
                (subs / name).write_bytes(b"")

            strict, _ = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )
            legacy, _ = discover_subtitles(
                video,
                default_language=language_tag("eng"),
                strict_directories=False,
            )

            self.assertEqual(
                [candidate.path.name for candidate in legacy],
                list(names),
            )
            self.assertEqual(
                [candidate.path.name for candidate in strict],
                ["Show.S01E02.en.srt", "Show.S01E02.pt-BR.srt"],
            )

    def test_safe_directory_matching_keeps_language_only_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"")
            subs = root / "Subs"
            subs.mkdir()
            names = (
                "Show.S01E01.en.srt",
                "Show.S01E02.en.srt",
                "ENG.srt",
            )
            for name in names:
                (subs / name).write_bytes(b"")

            candidates, _ = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )

            self.assertEqual(
                [candidate.path.name for candidate in candidates],
                ["ENG.srt", "Show.S01E01.en.srt"],
            )

    def test_safe_directory_matching_keeps_numeric_discriminators(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie (2023) - 1080p 5.1ch.mkv"
            video.write_bytes(b"")
            subs = root / "Subs"
            subs.mkdir()
            names = (
                "Movie (2023).en.2.srt",
                "Movie (2023).en.3.srt",
                "Movie (2023).es.10.srt",
            )
            for name in names:
                (subs / name).write_bytes(b"")

            candidates, warnings = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )

            self.assertEqual(warnings, ())
            self.assertEqual(
                [
                    (
                        candidate.path.name,
                        present(candidate.language).code,
                        candidate.flags,
                    )
                    for candidate in candidates
                ],
                [
                    ("Movie (2023).en.2.srt", "en", ()),
                    ("Movie (2023).en.3.srt", "en", ()),
                    ("Movie (2023).es.10.srt", "es", ()),
                ],
            )

    def test_language_only_directory_file_rejects_multiple_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Show.S01E01.mkv"
            second = root / "Show.S01E02.mkv"
            first.write_bytes(b"")
            second.write_bytes(b"")
            subs = root / "Subs"
            subs.mkdir()
            (subs / "ENG.srt").write_bytes(b"")

            candidates, _ = discover_subtitles(
                first,
                default_language=language_tag("eng"),
            )

            self.assertEqual(candidates, ())

    def test_skips_symlinked_subtitles_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            outside = parent / "outside"
            outside.mkdir()
            real_subtitle = outside / "Movie.en.srt"
            real_subtitle.write_bytes(b"")
            os.symlink(real_subtitle, root / "Movie.en.srt")
            outside_subs = outside / "Subs"
            outside_subs.mkdir()
            (outside_subs / "ENG.srt").write_bytes(b"")
            os.symlink(outside_subs, root / "Subs")

            candidates, _ = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )

            self.assertEqual(candidates, ())

    def test_unknown_language_uses_default_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            subs = root / "Subtitles"
            subs.mkdir()
            (subs / "blahblah.srt").write_bytes(b"")

            candidates, warnings = discover_subtitles(
                video,
                default_language=language_tag("eng"),
                strict_directories=False,
            )

            self.assertEqual(present(candidates[0].language).code, "en")
            self.assertIn("could not determine language", warnings[0])

    def test_case_insensitive_extensions_and_vobsub_pair(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            subtitle = root / "Movie.en.SRT"
            subtitle.write_bytes(b"")
            vobsub = root / "Movie.en.sub"
            vobsub.write_bytes(b"")
            index = root / "Movie.en.idx"
            index.write_bytes(b"")

            candidates, _ = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )

            by_name = {candidate.path.name: candidate for candidate in candidates}
            self.assertTrue(by_name["Movie.en.SRT"].index_path is None)
            self.assertEqual(by_name["Movie.en.sub"].index_path, index)

    def test_rejects_ambiguous_root_default_states(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.mkv").write_bytes(b"")
            (root / "Movie.2.en.srt").write_bytes(b"")

            candidates, _ = discover_subtitles(
                root / "Movie.mkv",
                default_language=language_tag("eng"),
            )

            self.assertEqual(candidates, ())


class PlanningTests(unittest.TestCase):
    def test_no_sources_without_force_is_noop_without_probe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")

            with patch("media_tool.subtitles.probe_media") as probe:
                plan = build_embed_plan(video)

            probe.assert_not_called()
            self.assertFalse(plan.errors)
            self.assertEqual(plan.sources, ())
            self.assertEqual(plan.output, video)

    def test_records_primary_video_codec_and_output_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            cover_first = MediaInfo(
                streams=(
                    make_stream(
                        0,
                        "video",
                        codec_name="mjpeg",
                        attached_pic=True,
                    ),
                    make_stream(1, "video", codec_name="h264", default=True),
                    make_stream(2, "audio", codec_name="aac", default=True),
                )
            )
            video_first = MediaInfo(
                streams=(
                    make_stream(0, "video", codec_name="hevc", default=True),
                    make_stream(1, "audio", codec_name="aac", default=True),
                    make_stream(
                        2,
                        "video",
                        codec_name="png",
                        attached_pic=True,
                    ),
                )
            )

            with patch(
                "media_tool.subtitles.probe_media",
                return_value=cover_first,
            ):
                first = build_embed_plan(video, EmbedOptions(force=True))
            with patch(
                "media_tool.subtitles.probe_media",
                return_value=video_first,
            ):
                second = build_embed_plan(video, EmbedOptions(force=True))

            self.assertFalse(first.errors)
            self.assertEqual(first.primary_video_codec, "h264")
            self.assertEqual(first.primary_video_output_index, 1)
            self.assertFalse(second.errors)
            self.assertEqual(second.primary_video_codec, "hevc")
            self.assertEqual(second.primary_video_output_index, 0)

    def test_invalid_output_container_fails_before_noop_return(self) -> None:
        for container in ("avi", "webm"):
            with self.subTest(container=container):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    video = root / "Movie.mkv"
                    video.write_bytes(b"")

                    with patch("media_tool.subtitles.probe_media") as probe:
                        plan = build_embed_plan(
                            video,
                            EmbedOptions(container=container),
                        )

                    probe.assert_not_called()
                    self.assertTrue(
                        any(
                            "unsupported output container" in error
                            for error in plan.errors
                        )
                    )
                    self.assertEqual(plan.output, video)
                    self.assertEqual(plan.output.suffix, ".mkv")

    def test_probes_srt_and_selects_mov_text_for_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            subtitle = root / "Movie.en.srt"
            subtitle.write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".srt":
                    return subtitle_info("subrip")
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(
                    video,
                    EmbedOptions(container="mp4"),
                )

            self.assertFalse(plan.errors)
            self.assertEqual(plan.output.suffix, ".mp4")
            self.assertEqual(plan.sources[0].codec_name, "subrip")
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertIn("-c:s:0", command)
            self.assertEqual(option_value(command, "-c:s:0"), "mov_text")

    def test_explicit_mkv_converts_existing_mov_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mp4"
            video.write_bytes(b"")
            (root / "Movie.en.srt").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".srt":
                    return subtitle_info("subrip")
                return video_info("mov_text")

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(
                    video,
                    EmbedOptions(container="mkv"),
                )

            self.assertFalse(plan.errors)
            self.assertEqual(plan.output.suffix, ".mkv")
            self.assertEqual(plan.existing_subtitle_codecs, ("mov_text",))
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertEqual(option_value(command, "-c:s:0"), "subrip")
            self.assertEqual(option_value(command, "-c:s:1"), "copy")

    def test_vobsub_preserves_stream_languages_and_default(self) -> None:
        languages = ("da", "nl", "en", "fi", "fr", "de", "no", "pt", "ru", "es")
        expected_codes = (
            "dan",
            "nld",
            "eng",
            "fin",
            "fra",
            "deu",
            "nor",
            "por",
            "rus",
            "spa",
        )
        expected_titles = (
            "Danish",
            "Dutch",
            "English",
            "Finnish",
            "French",
            "German",
            "Norwegian",
            "Portuguese",
            "Russian",
            "Spanish",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            (root / "Movie.sub").write_bytes(b"")
            (root / "Movie.idx").write_bytes(b"")

            candidates, discovery_warnings = discover_subtitles(
                video,
                default_language=language_tag("eng"),
            )
            self.assertIsNone(candidates[0].language)
            self.assertEqual(discovery_warnings, ())

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".idx":
                    return subtitle_info(
                        "dvd_subtitle",
                        languages=languages,
                    )
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(video)

            self.assertFalse(plan.errors)
            self.assertEqual(plan.warnings, ())
            self.assertEqual(
                tuple(
                    language.code if language is not None else None
                    for language in plan.sources[0].stream_languages
                ),
                languages,
            )
            self.assertEqual(plan.default_source_index, 0)
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            for index, (code, title) in enumerate(
                zip(expected_codes, expected_titles)
            ):
                self.assertEqual(
                    option_value(command, f"-metadata:s:s:{index}"),
                    f"language={code}",
                )
                self.assertIn(f"handler_name={title}", command)
            pairs = option_pairs(command)
            self.assertIn(("-disposition:s:2", "+default"), pairs)
            self.assertNotIn(("-disposition:s:0", "+default"), pairs)

    def test_vobsub_without_english_has_no_automatic_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            (root / "Movie.sub").write_bytes(b"")
            (root / "Movie.idx").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".idx":
                    return subtitle_info(
                        "dvd_subtitle",
                        languages=("da", "nl"),
                    )
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(video)

            self.assertFalse(plan.errors)
            self.assertEqual(plan.warnings, ())
            self.assertIsNone(plan.default_source_index)
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertNotIn("+default", command)

    def test_vobsub_unknown_stream_uses_default_language_only_for_it(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            (root / "Movie.sub").write_bytes(b"")
            (root / "Movie.idx").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".idx":
                    return subtitle_info(
                        "dvd_subtitle",
                        languages=("da", None),
                    )
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(video)

            self.assertFalse(plan.errors)
            self.assertTrue(
                any("could not determine language" in item for item in plan.warnings)
            )
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertEqual(
                option_value(command, "-metadata:s:s:0"),
                "language=dan",
            )
            self.assertEqual(
                option_value(command, "-metadata:s:s:1"),
                "language=eng",
            )
            pairs = option_pairs(command)
            self.assertIn(("-disposition:s:1", "+default"), pairs)
            self.assertNotIn(("-disposition:s:0", "+default"), pairs)

    def test_vobsub_automatically_converts_existing_mov_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mp4"
            video.write_bytes(b"")
            (root / "Movie.en.sub").write_bytes(b"")
            (root / "Movie.en.idx").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".idx":
                    return subtitle_info("dvd_subtitle", count=2)
                return video_info("mov_text")

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(video)

            self.assertFalse(plan.errors)
            self.assertEqual(plan.output.suffix, ".mkv")
            self.assertTrue(plan.sources[0].is_image)
            self.assertEqual(plan.existing_subtitle_codecs, ("mov_text",))
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertEqual(option_value(command, "-c:s:0"), "subrip")
            self.assertEqual(option_value(command, "-c:s:1"), "copy")
            self.assertEqual(option_value(command, "-c:s:2"), "copy")

    def test_image_subtitle_forces_matroska(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mp4"
            video.write_bytes(b"")
            subtitle = root / "Movie.en.sup"
            subtitle.write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".sup":
                    return subtitle_info("hdmv_pgs_subtitle")
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(
                    video,
                    EmbedOptions(container="mp4"),
                )

            self.assertFalse(plan.errors)
            self.assertEqual(plan.output.suffix, ".mkv")
            self.assertTrue(plan.sources[0].is_image)
            self.assertEqual(plan.output_container, ".mkv")

    def test_avi_input_defaults_to_matroska(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.avi"
            video.write_bytes(b"")
            (root / "Movie.en.srt").write_bytes(b"")

            with patch(
                "media_tool.subtitles.probe_media",
                side_effect=lambda path: (
                    subtitle_info("subrip")
                    if Path(path).suffix == ".srt"
                    else video_info()
                ),
            ):
                plan = build_embed_plan(video)

            self.assertEqual(plan.output.name, "Movie.mkv")
            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )
            self.assertIn("-fflags", command)
            self.assertEqual(option_value(command, "-fflags"), "+genpts")

    def test_mp4_rejects_incompatible_existing_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            (root / "Movie.en.srt").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".srt":
                    return subtitle_info("subrip")
                return video_info("subrip")

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(
                    video,
                    EmbedOptions(container="mp4"),
                )

            self.assertTrue(plan.errors)
            self.assertIn("incompatible with MP4", plan.errors[0])

    def test_existing_output_and_multiple_defaults_are_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")
            (root / "Movie.mp4").write_bytes(b"")
            (root / "Movie.en.default.srt").write_bytes(b"")
            (root / "Movie.fr.default.srt").write_bytes(b"")

            def fake_probe(path: Path) -> MediaInfo:
                if Path(path).suffix == ".srt":
                    return subtitle_info("subrip")
                return video_info()

            with patch("media_tool.subtitles.probe_media", side_effect=fake_probe):
                plan = build_embed_plan(
                    video,
                    EmbedOptions(container="mp4"),
                )

            self.assertTrue(
                any("output already exists" in error for error in plan.errors)
            )
            self.assertTrue(
                any("multiple subtitles request default" in error for error in plan.errors)
            )

    def test_invalid_default_language_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            video.write_bytes(b"")

            plan = build_embed_plan(
                video,
                EmbedOptions(default_language="not-a-language"),
            )

            self.assertTrue(plan.errors)
            self.assertIn("unknown default language", plan.errors[0])


class CommandTests(unittest.TestCase):
    def test_basic_mkv_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie (2020) - 1080p 2.0ch.mkv"
            subtitle = root / "Movie (2020).en.srt"
            source = make_source(subtitle)
            plan = make_plan(
                root,
                (source,),
                output=video,
                existing=0,
                default_index=0,
            )

            output = temp_output(plan.output)

            command = build_ffmpeg_command(plan, output=output)

            self.assertEqual(
                command,
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    f"file:{video}",
                    "-i",
                    f"file:{subtitle}",
                    "-map_chapters",
                    "0",
                    "-map_metadata",
                    "0",
                    "-map",
                    "0",
                    "-c:t",
                    "copy",
                    "-map",
                    "1:s",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "copy",
                    "-c:s:0",
                    "copy",
                    "-metadata:s:s:0",
                    "language=eng",
                    "-metadata:s:s:0",
                    "handler_name=English",
                    "-disposition:s:0",
                    "0",
                    "-disposition:s:0",
                    "+default",
                    "-fflags",
                    "+bitexact",
                    "-f",
                    "matroska",
                    "-y",
                    f"file:{output}",
                ],
            )

    def test_rejects_an_output_equal_to_the_input_video(self) -> None:
        """The remux must never read and write one path.

        ``output`` used to default to ``plan.output``, which equals
        ``plan.video`` whenever the container is unchanged, so the
        command truncated the video it was reading.
        """

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie (2020) - 1080p 2.0ch.mkv"
            video.write_bytes(b"video")
            subtitle = root / "Movie (2020) - 1080p 2.0ch.en.srt"
            subtitle.write_bytes(b"subtitle")
            source = make_source(subtitle)
            plan = make_plan(
                root,
                (source,),
                output=video,
                existing=0,
                default_index=0,
            )

            with self.assertRaisesRegex(ValueError, "must differ"):
                build_ffmpeg_command(plan, output=video)

    def test_vobsub_pair_maps_from_idx_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subtitle = root / "Movie.en.sub"
            index = root / "Movie.en.idx"
            source = make_source(
                subtitle,
                codec="dvd_subtitle",
                count=2,
                image=True,
                index_path=index,
            )
            plan = make_plan(root, (source,), existing=0)

            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

            self.assertEqual(
                input_arguments(command)[1:],
                [f"file:{index}", f"file:{subtitle}"],
            )
            self.assertIn("1:s", command)
            self.assertIn("-c:s:0", command)
            self.assertIn("-c:s:1", command)
            self.assertEqual(option_value(command, "-c:s:0"), "copy")
            self.assertIn("language=eng", command)

    def test_force_replaces_existing_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            plan = make_plan(
                root,
                (),
                output=video,
                force=True,
                existing=2,
            )

            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

            self.assertIn("0", command)
            self.assertIn("-0:s?", command)
            self.assertFalse(
                any(value.startswith("-bsf") for value in command)
            )
            self.assertFalse(
                any("filter_units" in value for value in command)
            )
            self.assertIn("-c:t", command)
            self.assertFalse(any(value.startswith("-c:s:") for value in command))
            self.assertNotIn(("-map", "0:v"), zip(command, command[1:]))
            self.assertNotIn(("-map", "0:a?"), zip(command, command[1:]))
            self.assertNotIn(("-map", "0:t?"), zip(command, command[1:]))
            self.assertIn(("-map", "0"), zip(command, command[1:]))
            self.assertIn(("-map_chapters", "0"), zip(command, command[1:]))
            self.assertIn(("-map_metadata", "0"), zip(command, command[1:]))

    def force_command(
        self,
        codec: str | None,
        *,
        force: bool = True,
        output_index: int = 0,
    ) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            plan = make_plan(
                Path(directory),
                (),
                force=force,
                existing=1,
                primary_video_codec=codec,
                primary_video_output_index=output_index,
            )
            return build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

    def test_force_strips_sei_only_from_h264(self) -> None:
        command = self.force_command("h264")

        self.assertIn(("-bsf:v:0", "filter_units=remove_types=6"), option_pairs(command))
        self.assertEqual(
            [value for value in command if value.startswith("-bsf")],
            ["-bsf:v:0"],
        )
        self.assertNotIn("filter_units=remove_types=6|39", command)

    def test_force_codec_match_ignores_case(self) -> None:
        command = self.force_command("H264")

        self.assertIn(("-bsf:v:0", "filter_units=remove_types=6"), option_pairs(command))

    def test_force_leaves_other_video_codecs_unfiltered(self) -> None:
        for codec in ("hevc", "av1", "mpeg4", "vp9", "", None):
            with self.subTest(codec=codec):
                command = self.force_command(codec)

                self.assertFalse(
                    any(value.startswith("-bsf") for value in command)
                )
                self.assertFalse(
                    any("filter_units" in value for value in command)
                )
                self.assertIn(("-map", "0"), option_pairs(command))
                self.assertIn(("-map", "-0:s?"), option_pairs(command))
                self.assertIn(("-c:t", "copy"), option_pairs(command))

    def test_force_targets_primary_video_output_index(self) -> None:
        command = self.force_command("h264", output_index=1)

        self.assertIn(("-bsf:v:1", "filter_units=remove_types=6"), option_pairs(command))
        self.assertNotIn("-bsf:v:0", command)

    def test_non_force_h264_has_no_bitstream_filter(self) -> None:
        command = self.force_command("h264", force=False)

        self.assertFalse(any(value.startswith("-bsf") for value in command))
        self.assertFalse(any("filter_units" in value for value in command))

    def test_default_replaces_existing_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subtitle = root / "Movie.en.srt"
            plan = make_plan(
                root,
                (make_source(subtitle),),
                existing=1,
                default_index=0,
            )

            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

            self.assertIn(
                ("-disposition:s:0", "-default"),
                option_pairs(command),
            )
            self.assertIn("+default", command)
            self.assertIn("language=eng", command)
            self.assertIn("-c:s:1", command)

    def test_nodefault_clears_defaults_without_selecting_new(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = make_source(root / "Movie.en.srt", flags=("default",))
            plan = make_plan(
                root,
                (source,),
                existing=1,
                no_default=True,
                default_index=0,
            )

            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

            self.assertIn("-default", command)
            self.assertNotIn("+default", command)

    def test_forced_and_sdh_dispositions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = make_source(
                root / "Movie.en.sdh.forced.srt",
                flags=("forced", "sdh"),
            )
            plan = make_plan(root, (source,), default_index=None)

            command = build_ffmpeg_command(
                plan,
                output=temp_output(plan.output),
            )

            self.assertIn("+forced+hearing_impaired", command)
            self.assertIn("handler_name=English SDH Forced", command)


class SrtRenumberingTests(unittest.TestCase):
    """Cue numbers must restart at 1 and stay contiguous.

    A block with no timing line is passed through untouched, so using
    the output length as the next cue number made every following cue
    inherit its offset.
    """

    @staticmethod
    def block_heads(text: str) -> list[str]:
        return [
            block.splitlines()[0]
            for block in text.strip().split("\n\n")
            if block.strip()
        ]

    def test_renumbers_cues_from_one(self) -> None:
        source = (
            "5\n00:00:01,000 --> 00:00:02,000\nA\n\n"
            "9\n00:00:03,000 --> 00:00:04,000\nB\n"
        )

        cleaned = clean_subtitle_text(source, ".srt")

        self.assertEqual(self.block_heads(cleaned), ["1", "2"])

    def test_a_leading_non_cue_block_does_not_shift_numbering(self) -> None:
        source = (
            "Downloaded from BestSubs.example\n\n"
            "1\n00:00:01,000 --> 00:00:02,000\nFirst\n\n"
            "7\n00:00:03,000 --> 00:00:04,000\nSecond\n\n"
            "9\n00:00:05,000 --> 00:00:06,000\nThird\n"
        )

        cleaned = clean_subtitle_text(source, ".srt")

        self.assertEqual(
            self.block_heads(cleaned),
            ["Downloaded from BestSubs.example", "1", "2", "3"],
        )

    def test_interleaved_non_cue_blocks_do_not_shift_numbering(self) -> None:
        source = (
            "Banner\n\n"
            "1\n00:00:01,000 --> 00:00:02,000\nA\n\n"
            "Mid-file note\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nB\n"
        )

        cleaned = clean_subtitle_text(source, ".srt")

        self.assertEqual(
            self.block_heads(cleaned),
            ["Banner", "1", "Mid-file note", "2"],
        )


class CleanupTests(unittest.TestCase):
    def test_decodes_utf8_bom_and_legacy_text(self) -> None:
        self.assertEqual(decode_subtitle_bytes(b"\xef\xbb\xbfHello"), "Hello")
        encoded = "Café déjà vu".encode("cp1252")
        self.assertEqual(decode_subtitle_bytes(encoded), "Café déjà vu")
        cyrillic = (
            "Привет, как дела? Это длинное предложение на русском языке."
        ).encode("cp1251")
        self.assertEqual(decode_subtitle_bytes(cyrillic), cyrillic.decode("cp1251"))

    def test_removes_ads_and_credits_without_touching_dialogue(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
<font color=#FF0000>Sync: Example Syncer</font>
<font color=#0000FF>Example.Ghost.Story.1987.1080p.BluRay.x264.FINAL.REPACK-RELGROUP</font>

2
00:00:03,000 --> 00:00:04,000
<font color=#FF8080>Traducere si adaptare: EXAMPLE TRANSLATOR</font>
person@example.invalid

3
00:00:05,000 --> 00:00:06,000
<font color=#00FF00>Hello there.</font>
How are you?

4
00:00:07,000 --> 00:00:08,000
Subtitles by Example Translator

5
00:00:09,000 --> 00:00:10,000
- Synchro. Toujours le même plan.
Allons-y.
"""
        expected = """1
00:00:05,000 --> 00:00:06,000
<font color=#00FF00>Hello there.</font>
How are you?

2
00:00:09,000 --> 00:00:10,000
- Synchro. Toujours le même plan.
Allons-y.
"""
        self.assertEqual(clean_subtitle_text(source, ".srt"), expected)
        self.assertEqual(
            clean_subtitle_text(expected, ".srt"),
            expected,
        )

    def test_mixed_cue_keeps_dialogue(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
Subtitles by Example Translator
Hello there.
"""
        cleaned = clean_subtitle_text(source, ".srt")
        self.assertNotIn("Subtitles by", cleaned)
        self.assertIn("Hello there.", cleaned)

    def test_credit_continuation_is_removed(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
Traduction : Example Group
Paris, Example Name
"""
        self.assertEqual(clean_subtitle_text(source, ".srt"), "")

    def test_removes_each_direct_credit_category(self) -> None:
        # OpenSubtitles is a production matcher token in subtitles.py, not
        # an incidental subtitle-site fixture.
        cases = {
            "ad phrase": "Advertise your product or brand here",
            "credit prefix": "Subtitles by Example Translator",
            "email": "person@example.invalid",
            "brand": "OpenSubtitles",
            "brand domain": "OpenSubtitles.org",
            "release name": (
                "Example.Ghost.Story.1987.1080p.BluRay.x264.FINAL.REPACK-RELGROUP"
            ),
            "short URL": "https://example.invalid/subtitles",
        }
        for category, line in cases.items():
            with self.subTest(category=category):
                source = (
                    "1\n00:00:01,000 --> 00:00:02,000\n"
                    f"{line}\n"
                )
                self.assertEqual(clean_subtitle_text(source, ".srt"), "")

    def test_release_like_dialogue_with_year_is_preserved(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
In 1999 the proper thing to do was wait.

2
00:00:03,000 --> 00:00:04,000
In 1999 we switched to x264.
"""
        cleaned = clean_subtitle_text(source, ".srt")

        self.assertIn("In 1999 the proper thing to do was wait.", cleaned)
        self.assertIn("In 1999 we switched to x264.", cleaned)

    def test_standalone_advertising_block_is_removed(self) -> None:
        source = """Advertise your product or brand here

1
00:00:01,000 --> 00:00:02,000
Hello.
"""
        self.assertEqual(
            clean_subtitle_text(source, ".srt"),
            "1\n00:00:01,000 --> 00:00:02,000\nHello.\n",
        )

    def test_ass_overrides_do_not_hide_credits(self) -> None:
        source = """[Script Info]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8}Subtitles by Example Translator
Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,{\\an8}Subtitles by Example Translator\\nHello
"""
        cleaned = clean_subtitle_text(source, ".ass")

        self.assertNotIn("Subtitles by Example Translator\n", cleaned)
        self.assertIn(",,Hello", cleaned)

    def test_ambiguous_dialogue_is_preserved(self) -> None:
        # OpenSubtitles is a production matcher token in subtitles.py; this
        # verifies a brand mention inside dialogue is not removed.
        lines = (
            "Subtitles are ready.",
            "Sync is off.",
            "OpenSubtitles is down.",
            "Traduction is hard.",
            "Please open https://example.invalid/subtitles before we start.",
            "Email me at person@example.invalid.",
            "Synchro. Toujours le même plan.",
        )
        cues = "\n\n".join(
            f"{index}\n00:00:0{index},000 --> 00:00:0{index + 1},000\n{line}"
            for index, line in enumerate(lines, start=1)
        )

        cleaned = clean_subtitle_text(cues + "\n", ".srt")

        for line in lines:
            with self.subTest(line=line):
                self.assertIn(line, cleaned)

    def test_credit_continuation_requires_a_name_like_line(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
Subtitles by Example Translator
Example Name, come here.
"""
        cleaned = clean_subtitle_text(source, ".srt")

        self.assertNotIn("Subtitles by", cleaned)
        self.assertIn("Example Name, come here.", cleaned)

    def test_credit_continuation_url_is_removed(self) -> None:
        source = """1
00:00:01,000 --> 00:00:02,000
Subtitles by Example Translator
https://example.invalid/team
"""
        self.assertEqual(clean_subtitle_text(source, ".srt"), "")

    def test_long_non_ad_url_is_preserved(self) -> None:
        url = "https://example.invalid/" + "a" * 120
        line = f"Dialogue about {url}"
        source = f"""1
00:00:01,000 --> 00:00:02,000
{line}
"""
        cleaned = clean_subtitle_text(source, ".srt")
        self.assertIn(line, cleaned)

    def test_ass_dialogue_events_are_cleaned(self) -> None:
        source = """[Script Info]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Subtitles by Example Translator
Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,Subtitles by Example Translator\\NHello
Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,Allons-y.
"""
        cleaned = clean_subtitle_text(source, ".ass")

        self.assertNotIn("Subtitles by Example Translator\n", cleaned)
        self.assertIn(",,Hello", cleaned)
        self.assertIn("Allons-y.", cleaned)
        self.assertEqual(clean_subtitle_text(cleaned, ".ass"), cleaned)

    def test_vtt_style_and_production_brand_token_are_removed(self) -> None:
        # Production matcher token only: tvsubtitles.net is a subtitle-site
        # brand removed by subtitles.py, not an incidental site fixture.
        source = """WEBVTT

STYLE
::cue {
  color: red;
}

1
00:00:01.000 --> 00:00:02.000
<font color="#00FF00">www.tvsubtitles.net</font>

2
00:00:03.000 --> 00:00:04.000
Hello there.
"""
        cleaned = clean_subtitle_text(source, ".vtt")

        self.assertNotIn("STYLE", cleaned)
        self.assertNotIn("tvsubtitles", cleaned)
        self.assertIn("Hello there.", cleaned)
        self.assertIn("00:00:03.000 --> 00:00:04.000", cleaned)


class ExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.packet_counts = (
            StreamPacketCount(0, "video", "h264", 25),
            StreamPacketCount(1, "audio", "aac", 40),
        )
        patcher = patch(
            "media_tool.staging.count_stream_packets",
            return_value=self.packet_counts,
        )
        self.count_packets = patcher.start()
        self.addCleanup(patcher.stop)

    def test_success_moves_originals_into_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
            source = make_source(subtitle)
            plan = make_plan(root, (source,), output=video, default_index=0)

            def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ) as run:
                result = execute_embed_plan(plan)

            self.assertIsNotNone(result)
            assert result is not None
            self.assertIs(
                run.call_args.kwargs["stdin"],
                subprocess.DEVNULL,
            )
            self.assertEqual(run.call_args.kwargs["timeout"], 3600)
            self.assertEqual(video.read_bytes(), b"new video")
            self.assertTrue(
                (result.backup_dir / "Movie.mkv").exists()
            )
            self.assertTrue(
                (result.backup_dir / "Movie.en.srt").exists()
            )
            self.assertFalse(subtitle.exists())
            self.assertEqual(list(root.glob(".media-tool-*")), [])

    @needs_posix_permissions
    def test_preserves_video_permissions_after_embedding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            video.chmod(0o640)
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
                encoding="utf-8",
            )
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
                default_index=0,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                del kwargs
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"new video")
            self.assertEqual(video.stat().st_mode & 0o777, 0o640)

    def test_successful_ffmpeg_without_output_preserves_originals(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )
            completed = subprocess.CompletedProcess([], 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                return_value=completed,
            ):
                with self.assertRaisesRegex(
                    SubtitleExecutionError,
                    "without creating an output file",
                ):
                    execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old video")
            self.assertEqual(
                subtitle.read_text(encoding="utf-8"),
                "subtitle",
            )
            self.assertFalse(any(root.glob("backup_*")))
            self.assertEqual(list(root.glob(".media-tool-*")), [])

    def test_success_removes_empty_subtitle_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitles = root / "Subs"
            subtitles.mkdir()
            subtitle = subtitles / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
                encoding="utf-8",
            )
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
                default_index=0,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                result = execute_embed_plan(plan)

            assert result is not None
            self.assertFalse(subtitles.exists())
            self.assertTrue(
                (result.backup_dir / "Subs" / "Movie.en.srt").exists()
            )

    def test_success_keeps_nonempty_subtitle_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitles = root / "Subtitles"
            subtitles.mkdir()
            subtitle = subtitles / "Movie.en.srt"
            note = subtitles / "notes.txt"
            video.write_bytes(b"old video")
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
                encoding="utf-8",
            )
            note.write_text("keep", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
                default_index=0,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                result = execute_embed_plan(plan)

            assert result is not None
            self.assertTrue(subtitles.is_dir())
            self.assertEqual(note.read_text(encoding="utf-8"), "keep")
            self.assertFalse(subtitle.exists())
            self.assertTrue(
                (result.backup_dir / "Subtitles" / "Movie.en.srt").exists()
            )

    def test_skips_cleaned_empty_subtitle_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            advertisement = root / "Movie.en.srt"
            dialogue = root / "Movie.fr.srt"
            video.write_bytes(b"old video")
            advertisement.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\n"
                "Advertise your product or brand here\n",
                encoding="utf-8",
            )
            dialogue.write_text(
                "1\n00:00:03,000 --> 00:00:04,000\nBonjour\n",
                encoding="utf-8",
            )
            plan = make_plan(
                root,
                (
                    make_source(advertisement),
                    make_source(dialogue, language="fr"),
                ),
                output=video,
                default_index=0,
            )
            warnings: list[str] = []

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                del kwargs
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                result = execute_embed_plan(
                    plan,
                    warning_reporter=warnings.append,
                )

            self.assertIsNotNone(result)
            self.assertEqual(len(warnings), 1)
            self.assertIn("Movie.en.srt", warnings[0])
            self.assertTrue(advertisement.exists())
            self.assertFalse(dialogue.exists())

    def test_all_inputs_skipped_is_noop_after_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\n"
                "Advertise your product or brand here\n",
                encoding="utf-8",
            )
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )
            warnings: list[str] = []

            with patch("media_tool.subtitles.subprocess.run") as run:
                result = execute_embed_plan(
                    plan,
                    warning_reporter=warnings.append,
                )

            self.assertIsNone(result)
            self.assertEqual(len(warnings), 1)
            run.assert_not_called()
            self.assertEqual(video.read_bytes(), b"old video")
            self.assertTrue(subtitle.exists())

    def test_noop_does_not_run_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = make_plan(root, ())

            with patch("media_tool.subtitles.subprocess.run") as run:
                result = execute_embed_plan(plan)

            self.assertIsNone(result)
            run.assert_not_called()

    def test_source_preparation_failure_is_wrapped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )

            with patch(
                "media_tool.subtitles._prepare_sources",
                side_effect=OSError("read failed"),
            ):
                with self.assertRaisesRegex(
                    SubtitleExecutionError,
                    "cannot prepare subtitle embedding: read failed",
                ):
                    execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old")
            self.assertEqual(subtitle.read_text(encoding="utf-8"), "subtitle")
            self.assertFalse(any(root.glob(".Movie.*")))

    def test_command_build_failure_cleans_temporary_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )
            created: list[Path] = []

            def make_output(path: Path) -> Path:
                temporary = temporary_output_path(path)
                created.append(temporary)
                return temporary

            with (
                patch(
                    "media_tool.subtitles.temporary_output_path",
                    side_effect=make_output,
                ),
                patch(
                    "media_tool.subtitles.build_ffmpeg_command",
                    side_effect=ValueError("bad command"),
                ),
            ):
                with self.assertRaisesRegex(ValueError, "bad command"):
                    execute_embed_plan(plan)

            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())
            self.assertEqual(video.read_bytes(), b"old")
            self.assertEqual(subtitle.read_text(encoding="utf-8"), "subtitle")
            self.assertEqual(list(root.glob(".media-tool-*")), [])

    def test_ffmpeg_failure_leaves_originals_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )

            failed = subprocess.CompletedProcess([], 1, "", "boom")
            with patch("media_tool.subtitles.subprocess.run", return_value=failed):
                with self.assertRaisesRegex(SubtitleExecutionError, "boom"):
                    execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old")
            self.assertEqual(subtitle.read_text(encoding="utf-8"), "subtitle")
            self.assertFalse(any(root.glob("backup_*")))

    def test_install_failure_rolls_back_backups(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitles = root / "Subs"
            subtitles.mkdir()
            subtitle = subtitles / "Movie.en.srt"
            video.write_bytes(b"old")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )

            def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("media_tool.subtitles.subprocess.run", side_effect=fake_run):
                with patch(
                    "media_tool.subtitles.os.replace",
                    side_effect=OSError("replace failed"),
                ):
                    with self.assertRaisesRegex(
                        SubtitleExecutionError,
                        "replace failed",
                    ):
                        execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old")
            self.assertEqual(subtitle.read_text(encoding="utf-8"), "subtitle")
            self.assertTrue(subtitles.is_dir())
            self.assertFalse(any(root.glob("backup_*")))

    def test_failed_restore_retains_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                del kwargs
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            original_rename = Path.rename

            def fail_backup_restore(
                source: Path,
                destination: Path,
            ) -> Path:
                if source.parent.name.startswith("backup_"):
                    raise OSError("injected restore failure")
                return original_rename(source, destination)

            with (
                patch(
                    "media_tool.subtitles.subprocess.run",
                    side_effect=fake_run,
                ),
                patch(
                    "media_tool.subtitles.os.replace",
                    side_effect=OSError("replace failed"),
                ),
                patch.object(Path, "rename", new=fail_backup_restore),
            ):
                with self.assertRaises(SubtitleExecutionError) as raised:
                    execute_embed_plan(plan)

            error = raised.exception
            self.assertIn("rollback errors", str(error))
            self.assertIsNotNone(error.backup_dir)
            assert error.backup_dir is not None
            self.assertTrue(error.backup_dir.is_dir())
            self.assertEqual(
                (error.backup_dir / video.name).read_bytes(),
                b"old video",
            )
            self.assertEqual(
                (error.backup_dir / subtitle.name).read_text(encoding="utf-8"),
                "subtitle",
            )
            self.assertFalse(video.exists())
            self.assertFalse(subtitle.exists())

    def test_move_to_backup_rolls_back_partial_move(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first"
            missing = root / "missing"
            first.write_text("first", encoding="utf-8")
            backup = root / "backup"

            with self.assertRaises(OSError):
                _move_to_backup((first, missing), root, backup)

            self.assertEqual(first.read_text(encoding="utf-8"), "first")

    def test_ffmpeg_timeout_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
            )

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["ffmpeg"], 3600),
            ):
                with self.assertRaisesRegex(
                    SubtitleExecutionError,
                    "timed out after 3600 seconds",
                ):
                    execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old video")
            self.assertTrue(subtitle.exists())

    def test_backup_directories_are_unique(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = _unique_backup_directory(root)
            first.mkdir()
            second = _unique_backup_directory(root)

            self.assertNotEqual(first, second)

    def test_backup_directory_creation_retries_races(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = _create_backup_directory(root)
            second = _create_backup_directory(root)

            self.assertNotEqual(first, second)
            self.assertTrue(first.is_dir())
            self.assertTrue(second.is_dir())

    def assert_verification_failure(
        self,
        side_effect: Callable[[Path], Callable[..., object]],
        message: str,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
                default_index=0,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                del kwargs
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            self.count_packets.side_effect = side_effect(video)
            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                with self.assertRaisesRegex(
                    SubtitleExecutionError,
                    f"output verification failed: {message}",
                ):
                    execute_embed_plan(plan)

            self.assertEqual(video.read_bytes(), b"old video")
            self.assertEqual(
                subtitle.read_text(encoding="utf-8"),
                "subtitle",
            )
            self.assertFalse(any(root.glob("backup_*")))
            self.assertEqual(list(root.glob(".media-tool-*")), [])

    def test_packet_count_mismatch_preserves_originals(self) -> None:
        dropped = (
            StreamPacketCount(0, "video", "h264", 13),
            StreamPacketCount(1, "audio", "aac", 40),
        )

        def counts(video: Path) -> Callable[..., object]:
            def fake_count(path: Path, **kwargs: object) -> object:
                del kwargs
                return self.packet_counts if Path(path) == video else dropped

            return fake_count

        self.assert_verification_failure(counts, "video stream 0 differs")

    def test_verification_probe_error_preserves_originals(self) -> None:
        def counts(video: Path) -> Callable[..., object]:
            def fake_count(path: Path, **kwargs: object) -> object:
                del kwargs
                if Path(path) == video:
                    return self.packet_counts
                raise MediaProbeError("ffprobe failed for 'Movie.mkv': boom")

            return fake_count

        self.assert_verification_failure(counts, ".*boom")

    def test_verification_counts_original_before_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.mkv"
            subtitle = root / "Movie.en.srt"
            video.write_bytes(b"old video")
            subtitle.write_text("subtitle", encoding="utf-8")
            plan = make_plan(
                root,
                (make_source(subtitle),),
                output=video,
                default_index=0,
            )

            def fake_run(
                command: list[str],
                **kwargs: object,
            ) -> subprocess.CompletedProcess:
                del kwargs
                output = Path(command[-1].removeprefix("file:"))
                output.write_bytes(b"new video")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "media_tool.subtitles.subprocess.run",
                side_effect=fake_run,
            ):
                execute_embed_plan(plan)

            self.assertEqual(self.count_packets.call_count, 2)
            first, second = self.count_packets.call_args_list
            self.assertEqual(first.args[0], video)
            self.assertNotEqual(second.args[0], video)
            self.assertEqual(second.args[0].name, "Movie.mkv")
            self.assertEqual(first.kwargs["timeout"], 3600)
            self.assertEqual(second.kwargs["timeout"], 3600)


class StagedSubtitleNewlineTests(unittest.TestCase):
    """Staged subtitle bytes must not depend on the host platform.

    ``write_text`` with the default ``newline=None`` rewrites every
    "\n" as the platform separator, so on Windows the cue separators
    the cleaners emit would become blank CRLF pairs. This cannot be
    reproduced on POSIX -- ``TextIOWrapper`` captures the separator when
    CPython is built, and patching ``os.linesep`` has no effect -- so
    the keyword is asserted directly as well as the resulting bytes.
    """

    def stage(self, body: str) -> tuple[Path, str]:
        root = Path(self.temporary())
        video = root / "Movie.mkv"
        video.write_bytes(b"video")
        subtitle = root / "Movie.en.srt"
        subtitle.write_text(body, encoding="utf-8", newline="")
        source = make_source(subtitle)
        plan = make_plan(
            root,
            (source,),
            output=video,
            existing=0,
            default_index=0,
        )
        staging = root / "staging"
        staging.mkdir()
        _, prepared = _prepare_sources(plan, staging)
        self.assertEqual(len(prepared), 1)
        staged = prepared[0].input_path
        # Decoded from bytes rather than read_text(newline=""):
        # read_text only grew that keyword in 3.13, and this
        # project supports 3.10. Decoding does no translation.
        return staged, staged.read_bytes().decode("utf-8")

    def temporary(self) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def test_staged_bytes_contain_no_carriage_returns(self) -> None:
        staged, text = self.stage(
            "1\n00:00:01,000 --> 00:00:02,000\nFirst\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nSecond\n"
        )

        raw = staged.read_bytes()

        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw, text.encode("utf-8"))

    def test_crlf_input_is_normalized_not_doubled(self) -> None:
        staged, _ = self.stage(
            "1\r\n00:00:01,000 --> 00:00:02,000\r\nFirst\r\n\r\n"
            "2\r\n00:00:03,000 --> 00:00:04,000\r\nSecond\r\n"
        )

        self.assertNotIn(b"\r", staged.read_bytes())

    def test_staging_disables_newline_translation(self) -> None:
        """Pin the keyword, since POSIX cannot observe its absence."""

        root = Path(self.temporary())
        video = root / "Movie.mkv"
        video.write_bytes(b"video")
        subtitle = root / "Movie.en.srt"
        subtitle.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nHi\n",
            encoding="utf-8",
            newline="",
        )
        plan = make_plan(
            root,
            (make_source(subtitle),),
            output=video,
            existing=0,
            default_index=0,
        )
        staging = root / "staging"
        staging.mkdir()
        recorded: list[object] = []
        real = Path.write_text

        def spy(self, data, encoding=None, errors=None, newline=None):  # type: ignore[no-untyped-def]
            if self.parent == staging:
                recorded.append(newline)
            return real(self, data, encoding, errors, newline)

        with patch.object(Path, "write_text", spy):
            _prepare_sources(plan, staging)

        self.assertEqual(recorded, [""])


if __name__ == "__main__":
    unittest.main()
