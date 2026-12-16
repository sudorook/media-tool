# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for media_tool parsing and rename planning."""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool import (
    EpisodeContext,
    InvalidFilenameError,
    MediaLookupError,
    MediaProbeError,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    build_rename_plan,
    execute_rename_plan,
    naming,
    normalize_filename,
    resolve_language,
)
from media_tool.naming import (
    PlannedDestination,
    SourceSkipped,
    TitleMetadata,
    is_case_only_rename,
    is_extra_media,
    normalize_filename_details,
    portable_name_component,
)
from media_tool.prepare_transaction import rollback_renames
from media_tool.rename_workflow import portable_names_requested
from tests.support import (
    alias_case_variant,
    case_sensitive_filesystem,
    language_tag,
    needs_literal_names,
    present,
)


class LanguageResolutionTests(unittest.TestCase):
    def test_iso_639_1(self) -> None:
        self.assertEqual(language_tag("en").code, "en")
        self.assertEqual(language_tag("HI").code, "hi")

    def test_iso_639_2_and_bibliographic_codes(self) -> None:
        self.assertEqual(language_tag("eng").code, "en")
        self.assertEqual(language_tag("ger").code, "de")
        self.assertEqual(language_tag("fre").code, "fr")
        self.assertEqual(language_tag("hin").code, "hi")

    def test_language_names(self) -> None:
        self.assertEqual(language_tag("English").code, "en")
        self.assertEqual(language_tag("english").code, "en")
        self.assertIsNone(resolve_language("English HI"))
        aliases = {
            "Malay": "ms",
            "Malaysian": "ms",
            "Bokmal": "nb",
            "Bokmål": "nb",
            "Norwegian Bokmal": "nb",
            "Greek": "el",
        }
        for name, code in aliases.items():
            with self.subTest(name=name):
                self.assertEqual(language_tag(name).code, code)

    def test_regional_and_script_tags(self) -> None:
        self.assertEqual(language_tag("pt-BR").code, "pt-BR")
        self.assertEqual(language_tag("EN-us").code, "en-US")
        self.assertEqual(language_tag("CHI(traditional)").code, "zh-Hant")
        self.assertEqual(language_tag("CHI (simplified)").code, "zh-Hans")
        self.assertEqual(language_tag("zh-Hant").code, "zh-Hant")
        self.assertEqual(language_tag("es-LA").code, "es-LA")

    def test_validated_scripts_regions_and_extended_languages(self) -> None:
        self.assertIsNone(resolve_language("ara-Full"))
        self.assertEqual(language_tag("spa-419").code, "es-419")
        self.assertEqual(language_tag("zho-yue").code, "yue")
        self.assertEqual(language_tag("zho-cmn-hant").code, "cmn-Hant")
        self.assertEqual(language_tag("zho-cmn-hans").code, "cmn-Hans")

    def test_unknown_language(self) -> None:
        self.assertIsNone(resolve_language("not-a-language"))


class FilenameNormalizationTests(unittest.TestCase):
    def assert_normalizes(
        self,
        source: str,
        expected: str,
        *,
        is_tv: bool = False,
    ) -> None:
        self.assertEqual(normalize_filename(source, is_tv=is_tv), expected)
        self.assertEqual(normalize_filename(expected, is_tv=is_tv), expected)

    def test_dashed_upload_descriptor_and_language_list(self) -> None:
        video = (
            "Example Movie - Example Actor 2001 Eng Rus Multi Subs "
            "1080p [Hevc10bit-mp4].mp4"
        )
        self.assert_normalizes(video, "Example Movie (2001).mp4")

        queries: list[str] = []
        normalized = normalize_filename_details(
            video,
            title_lookup=lambda title: queries.append(title) or title,
        )
        self.assertEqual(present(normalized).name, "Example Movie (2001).mp4")
        self.assertEqual(queries, ["Example Movie (2001)"])

        subtitles = {
            "Example Movie - Thriller 2001 English.srt": "Example Movie (2001).en.srt",
            "Example Movie - Thriller 2001 Russian.srt": "Example Movie (2001).ru.srt",
        }
        for source, expected in subtitles.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)
                queries = []
                normalized = normalize_filename_details(
                    source,
                    title_lookup=(
                        lambda title: queries.append(title) or title
                    ),
                )
                self.assertEqual(present(normalized).name, expected)
                self.assertEqual(queries, ["Example Movie (2001)"])

    def test_upload_variants_preserve_release_year_and_languages(self) -> None:
        cases = (
            (
                (
                    "Example Classic - Thriller 1982 Eng Rus Multi Subs "
                    "1080p [Hevc10bit-mp4].mp4"
                ),
                "Example Classic (1982).mp4",
                "Example Classic (1982)",
            ),
            (
                "Example Classic - Thriller 1982 English.srt",
                "Example Classic (1982).en.srt",
                "Example Classic (1982)",
            ),
            (
                "Example Classic - Thriller 1982 Russian.srt",
                "Example Classic (1982).ru.srt",
                "Example Classic (1982)",
            ),
            (
                (
                    "Example Echo - Horror 1999 Eng Rus Comm Multi Subs "
                    "1080p [Hevc10bit-mp4].mp4"
                ),
                "Example Echo (1999).mp4",
                "Example Echo (1999)",
            ),
            (
                "Example Echo - Horror 1999 4k English.srt",
                "Example Echo (1999).en.srt",
                "Example Echo (1999)",
            ),
            (
                "Example Echo - Horror 1999 4k Russian.srt",
                "Example Echo (1999).ru.srt",
                "Example Echo (1999)",
            ),
            (
                "Example Decision - Example Actor 1996 x10 Multi.idx",
                "Example Decision (1996).idx",
                "Example Decision (1996)",
            ),
            (
                "Example Decision - Example Actor 1996 x10 Multi.sub",
                "Example Decision (1996).sub",
                "Example Decision (1996)",
            ),
        )
        for source, expected, query in cases:
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)
                queries: list[str] = []
                normalized = normalize_filename_details(
                    source,
                    title_lookup=(
                        lambda title: queries.append(title) or title
                    ),
                )
                self.assertEqual(present(normalized).name, expected)
                self.assertEqual(queries, [query])

    def test_bracketed_release_year_is_lookup_anchor(self) -> None:
        video = (
            "Example Cartoon [2026] BluRay x264 DolbyD 5.1 + ExampleUploader.mp4"
        )
        subtitle = (
            "Example Cartoon [2026] BluRay x264 DolbyD 5.1 + ExampleUploader.bg.srt"
        )
        self.assert_normalizes(video, "Example Cartoon (2026).mp4")
        self.assert_normalizes(subtitle, "Example Cartoon (2026).bg.srt")

        cases = (
            (video, "Example Cartoon (2026).mp4"),
            (subtitle, "Example Cartoon (2026).bg.srt"),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                queries: list[str] = []
                normalized = normalize_filename_details(
                    source,
                    title_lookup=lambda title: (
                        queries.append(title) or "Example Cartoon (2026)"
                    ),
                )
                self.assertIsNotNone(normalized)
                assert normalized is not None
                self.assertEqual(present(normalized).name, expected)
                self.assertEqual(queries, ["Example Cartoon (2026)"])

    def test_dashed_title_without_language_list_is_preserved(self) -> None:
        self.assert_normalizes(
            "Movie - Part Two 2020 1080p.mkv",
            "Movie - Part Two (2020).mkv",
        )
        self.assert_normalizes(
            "Example Movie - Thriller 2001.mkv",
            "Example Movie - Thriller (2001).mkv",
        )

    def test_dashed_structural_title_with_language_is_preserved(self) -> None:
        cases = {
            "Movie - Part Two 2020 English.srt": (
                "Movie - Part Two (2020).en.srt"
            ),
            "Movie - Episode IV 2020 English.srt": (
                "Movie - Episode IV (2020).en.srt"
            ),
            "Movie - Volume 1 2020 English.srt": (
                "Movie - Volume 1 (2020).en.srt"
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

    def test_companion_subtitle_languages(self) -> None:
        self.assert_normalizes("Movie.2020.en.srt", "Movie (2020).en.srt")
        self.assert_normalizes("Movie.2020-en.srt", "Movie (2020).en.srt")
        self.assert_normalizes("Movie-en.srt", "Movie.en.srt")
        self.assert_normalizes("Movie.English.srt", "Movie.en.srt")
        self.assert_normalizes("Movie.ger.srt", "Movie.de.srt")

    def test_numbered_language_only_subtitles_are_idempotent(self) -> None:
        for source in (
            "Movie.en.2.srt",
            "Movie.es.10.srt",
            "Movie (2020) - 1080p 5.1ch.en.2.srt",
        ):
            with self.subTest(source=source):
                self.assert_normalizes(source, source)

    def test_language_discriminator_separator_variants(self) -> None:
        cases = {
            "Movie.en.full.2.srt": "Movie.en.2.srt",
            "Movie.en.2.full.srt": "Movie.en.2.srt",
            "Movie.en-2.srt": "Movie.en.2.srt",
            "Movie.es-419.srt": "Movie.es-419.srt",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

    def test_subtitle_full_qualifiers_and_complex_languages(self) -> None:
        cases = {
            "SW-ara-full.srt": "SW.ar.srt",
            "SW-por-br-full.srt": "SW.pt-BR.srt",
            "SW-por-pt-full.srt": "SW.pt-PT.srt",
            "SW-spa-es-full.srt": "SW.es-ES.srt",
            "SW-spa-419-full.srt": "SW.es-419.srt",
            "SW-zho-yue-full.srt": "SW.yue.srt",
            "SW-zho-cmn-hant-full.srt": "SW.cmn-Hant.srt",
            "SW-zho-cmn-hans-full.srt": "SW.cmn-Hans.srt",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)
        self.assert_normalizes("full.srt", "full.srt")

    def test_language_after_release_metadata_is_idempotent(self) -> None:
        self.assert_normalizes(
            "Movie.2020.en.720p.srt", "Movie (2020).en.srt"
        )
        self.assert_normalizes(
            "Movie.2020.(Extended).en.720p.srt", "Movie (2020).en.srt"
        )
        self.assert_normalizes(
            "Movie.2020.en.720p.hi.srt", "Movie (2020).en.sdh.srt"
        )

    def test_standalone_subtitle_stems(self) -> None:
        self.assert_normalizes("English.srt", "en.srt")
        self.assert_normalizes("English HI.srt", "en.sdh.srt")
        self.assert_normalizes("CHI(traditional).srt", "zh-Hant.srt")
        self.assert_normalizes("PT-BR.srt", "pt-BR.srt")

    def test_hearing_impaired_parsing(self) -> None:
        self.assert_normalizes("Movie.hi.srt", "Movie.hi.srt")
        self.assert_normalizes("Movie.hi.hi.srt", "Movie.hi.sdh.srt")
        self.assert_normalizes("Movie.2020.en.hi.srt", "Movie (2020).en.sdh.srt")
        self.assert_normalizes("Movie.sdh.srt", "Movie.sdh.srt")
        self.assert_normalizes("sdh.srt", "sdh.srt")

    def test_audio_hi_is_hindi_not_sdh(self) -> None:
        self.assert_normalizes("Movie.hi.aac", "Movie.hi.aac")

    def test_parenthetical_cleanup(self) -> None:
        self.assert_normalizes("Movie.2020.(Extended).srt", "Movie (2020).srt")
        self.assert_normalizes("Movie.2020.(Uncut).srt", "Movie (2020).srt")
        self.assert_normalizes("Movie.2020.(DUAL).srt", "Movie (2020).srt")
        self.assert_normalizes("(500) Examples.2020.srt", "(500) Examples (2020).srt")

    def test_structured_title_parentheticals_are_preserved(self) -> None:
        self.assert_normalizes(
            "Example Feature (Vol. 1).mkv", "Example Feature (Vol. 1).mkv"
        )
        self.assert_normalizes(
            "Movie.2020.(Part 2).mkv", "Movie (2020) (Part 2).mkv"
        )
        self.assert_normalizes(
            "Example Space (Episode IV).1977.mkv",
            "Example Space (Episode IV) (1977).mkv",
        )

    def test_non_title_parenthetical_annotations_are_removed(self) -> None:
        self.assert_normalizes(
            "Example.Ghost.Story.1987.(Example.Site).1080p.BRRip.x264-RELGROUP.mkv",
            "Example Ghost Story (1987).mkv",
        )
        self.assert_normalizes(
            "Example.Film.1967.(Example.Director).1080p.BRRip.x264-RELGROUP.mkv",
            "Example Film (1967).mkv",
        )

    def test_dash_subtitle_survives_an_eleven_character_release_tag(
        self,
    ) -> None:
        """An 11-character bracket alone must not trigger YouTube rules.

        The YouTube path drops everything after an em/en dash to remove a
        trailing "- Director Name". Any bracket 11 characters wide also
        entered that path, so a release-group tag of that width took the
        subtitle and the year with it.
        """

        cases = {
            "Example Road – The Second Part (2015) [ExAmPlE0101].mkv": (
                "Example Road – The Second Part (2015).mkv"
            ),
            "Example Road — The Second Part (2015) [ExAmPlE0101].mkv": (
                "Example Road — The Second Part (2015).mkv"
            ),
            "Example Film – The Subtitle (2019) [ExAmPlE_012].mkv": (
                "Example Film – The Subtitle (2019).mkv"
            ),
        }

        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

    def test_youtube_uploader_boilerplate_is_removed(self) -> None:
        cases = {
            (
                "Example Upload ｜ DRAMA ｜ FULL MOVIE [ExAmPlE0005].mkv"
            ): "Example Upload.mkv",
            (
                "Example Epic ｜ DRAMA ｜ FULL MOVIE ｜ "
                "by Example Director [ExAmPlE0006].mkv"
            ): "Example Epic.mkv",
            (
                "Example Guys!.. (1981) — Example Director ｜ Drama ｜ "
                "Example Studio 4K [ExAmPlE0007].mkv"
            ): "Example Guys! (1981).mkv",
            (
                "Example Dancer (4K) An Example of Stage Dance [ExAmPlE0008].mkv"
            ): "Example Dancer An Example of Stage Dance.mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

    def test_youtube_years_and_meaningful_subtitles_are_preserved(self) -> None:
        cases = {
            (
                "Example City ｜ DRAMA ｜ FULL MOVIE (2021) [ExAmPlE0009].mkv"
            ): "Example City (2021).mkv",
            (
                "Example Tiger ｜ WAR MOVIE ｜ FULL MOVIE (2012) ｜ "
                "by Example Director [ExAmPlE0010].mkv"
            ): "Example Tiger (2012).mkv",
            (
                "Example Height (FullHD, melodrama, directed by "
                "Example Director, 1957) [ExAmPlE0011].mkv"
            ): "Example Height (1957).mkv",
            (
                "Example Saga, Film 1： The Example Fire ｜ WAR MOVIE ｜ "
                "FULL MOVIE [ExAmPlE0012].mkv"
            ): "Example Saga, Film 1： The Example Fire.mkv",
            (
                "Example Sport, You Are Joy! ｜ 1980 Example Games "
                "documentary [ExAmPlE0013].mkv"
            ): "Example Sport, You Are Joy! (1980).mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

    def test_youtube_identity_markers_and_version_labels_are_preserved(
        self,
    ) -> None:
        cases = {
            (
                "Example Flight ｜ DRAMA ｜ PART ONE [ExAmPlE0014].mkv"
            ): "Example Flight, Part One.mkv",
            (
                "Example Flight ｜ DRAMA ｜ PART TWO [ExAmPlE0015].mkv"
            ): "Example Flight, Part Two.mkv",
            (
                "Example Flight ｜ DRAMA ｜ PART IV [ExAmPlE0016].mkv"
            ): "Example Flight, Part IV.mkv",
            (
                "Example Sisters (1957) ｜ Episode 1 of ＂The Example Road＂ "
                "Trilogy ｜ DRAMA ｜ with english subtitles "
                "[ExAmPlE0017].mkv"
            ): "Example Sisters, Episode 1 (1957).mkv",
            (
                "Example Star ｜ WAR MOVIE ｜ ENGLISH DUBBING [ExAmPlE0018].mkv"
            ): "Example Star - English Dubbing.mkv",
            (
                "Example Star ｜ WAR MOVIE ｜ FULL MOVIE [ExAmPlE0019].mkv"
            ): "Example Star.mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected)

        label = "1080p 2.0ch"
        source = "Example Upload ｜ DRAMA ｜ FULL MOVIE [ExAmPlE0005].mkv"
        expected = "Example Upload - 1080p 2.0ch.mkv"
        self.assertEqual(
            normalize_filename(source, version_label=label),
            expected,
        )
        self.assertEqual(
            normalize_filename(expected, version_label=label),
            expected,
        )

    def test_video_language_metadata_is_removed(self) -> None:
        self.assert_normalizes("Movie.2020.en.1080p.mkv", "Movie (2020).mkv")
        self.assert_normalizes("Movie.2020.en.mkv", "Movie (2020).mkv")
        self.assert_normalizes("Movie.2020.EN.1080p.mkv", "Movie (2020).mkv")
        self.assert_normalizes("Movie.2020.ENG.mkv", "Movie (2020).mkv")
        # Title-case language token, not a reference to a specific series.
        self.assert_normalizes("The.English.mkv", "The English.mkv")

    def test_title_case_language_words_are_preserved(self) -> None:
        self.assert_normalizes(
            "Example.Show.S04E09.Example.Rider.Takes.the.Bus.mkv",
            "Example Show S04E09 Example Rider Takes the Bus.mkv",
            is_tv=True,
        )
        self.assert_normalizes(
            "Example.Show.S04E09.Example.Rider.Takes.the.Bus.mkv",
            "Example Show S04E09 Example Rider Takes the Bus.mkv",
            is_tv=True,
        )
        self.assert_normalizes(
            "Show.S01E01.English.mkv",
            "Show S01E01 English.mkv",
            is_tv=True,
        )

    def test_episode_titles_that_look_like_edition_tags_are_preserved(
        self,
    ) -> None:
        # An edition word can open a real episode title, so title context
        # has to keep it. Silence and Radiance used to be tested here as
        # well, on the assumption that they were plausible episode
        # titles; they are uploader names, and are dropped instead.
        cases = {
            "Show.S01E01.Extended.Family.1080p.mkv": (
                "Show S01E01 Extended Family.mkv"
            ),
            "Show.S01E01.Uncut.Diamonds.1080p.mkv": (
                "Show S01E01 Uncut Diamonds.mkv"
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected, is_tv=True)

        self.assert_normalizes(
            "Show.S01E01.1080p.WEB-DL.x264-GROUP.mkv",
            "Show S01E01.mkv",
            is_tv=True,
        )

    def test_uploader_tags_are_dropped_from_episode_titles(self) -> None:
        # The counterpart to the test above: these are re-issue markers
        # and release-group names that no episode would be titled, so
        # title context is no reason to keep them. They used to survive
        # because they shared the edition category with real editions.
        cases = {
            "Show.S01E01.REPACK.1080p.mkv": "Show S01E01.mkv",
            "Show.S01E01.PROPER.720p.mkv": "Show S01E01.mkv",
            "Show.S01E01.RARBG.1080p.mkv": "Show S01E01.mkv",
            "Show.S01E01.Radiance.1080p.mkv": "Show S01E01.mkv",
            "Show.S01E01.Silence.1080p.mkv": "Show S01E01.mkv",
            "Show.S01E01.UPSCALE.1080p.mkv": "Show S01E01.mkv",
            "Show.S01E01.LIMITED.1080p.mkv": "Show S01E01.mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected, is_tv=True)

    def test_episode_first_tv_titles_use_fallback_title(self) -> None:
        normalized = normalize_filename_details(
            "S2026E09 Example Episode.mkv",
            is_tv=True,
            episode_context=EpisodeContext(title="Example Documentary"),
        )
        assert normalized is not None
        self.assertEqual(
            present(normalized).name,
            "Example Documentary S2026E09 Example Episode.mkv",
        )

        titled = normalize_filename_details(
            "Example Documentary.S2026E09.Example Episode.mkv",
            is_tv=True,
            episode_context=EpisodeContext(title="Wrong Show"),
        )
        assert titled is not None
        self.assertEqual(
            titled.name,
            "Example Documentary S2026E09 Example Episode.mkv",
        )

    def test_movie_version_labels(self) -> None:
        label = "1080p 5.1ch"
        self.assertEqual(
            normalize_filename("Movie.2020.1080p.mkv", version_label=label),
            "Movie (2020) - 1080p 5.1ch.mkv",
        )
        self.assertEqual(
            normalize_filename(
                "Movie (2020) - 1080p 5.1ch.mkv",
                version_label=label,
            ),
            "Movie (2020) - 1080p 5.1ch.mkv",
        )
        self.assertEqual(
            normalize_filename(
                "Movie (2020) - 720p 2.0ch.mkv",
                version_label=label,
            ),
            "Movie (2020) - 1080p 5.1ch.mkv",
        )
        self.assertEqual(
            normalize_filename(
                "Example.Space.1977.D+77.v2.4.1080p.UHD.BluRay."
                "x265.HEVC.DTS-RELGROUP.mkv",
                version_label=label,
            ),
            "Example Space (1977) - 1080p 5.1ch.mkv",
        )

    def test_movie_version_label_with_alternate_audio_marker_is_idempotent(
        self,
    ) -> None:
        label = "1080p 5.1ch+"
        expected = "Movie (2020) - 1080p 5.1ch+.mkv"
        self.assertEqual(
            normalize_filename("Movie.2020.1080p.mkv", version_label=label),
            expected,
        )
        self.assertEqual(
            normalize_filename(
                "Movie (2020) - 720p 2.0ch.mkv",
                version_label=label,
            ),
            expected,
        )
        self.assertEqual(
            normalize_filename(expected, version_label=label),
            expected,
        )

    def test_year_normalization(self) -> None:
        self.assert_normalizes("Movie.2012.2013.srt", "Movie (2012) 2013.srt")
        self.assert_normalizes("Movie (2012) 2013.srt", "Movie (2012) 2013.srt")
        self.assert_normalizes("Movie2001.2020.srt", "Movie2001 (2020).srt")

    def test_release_tags_and_episode_format(self) -> None:
        self.assert_normalizes(
            "Movie.2020.WEB-DL.x264-GROUP.mkv", "Movie (2020).mkv"
        )
        self.assert_normalizes("Movie.2020.s01e02.mkv", "Movie (2020) S01E02.mkv")

    def test_release_revision_metadata_is_removed(self) -> None:
        self.assert_normalizes(
            "Example.Space.1977.D+77.v2.4.1080p.UHD.BluRay."
            "x265.HEVC.DTS-RELGROUP.mkv",
            "Example Space (1977).mkv",
        )
        self.assert_normalizes("Movie.2020.v2.4.1080p.mkv", "Movie (2020).mkv")

    def test_episode_uploader_revisions_are_removed(self) -> None:
        self.assert_normalizes(
            "Show.S01E03v2.1080p.mkv", "Show S01E03.mkv"
        )
        self.assert_normalizes(
            "Show.S01E03.v2.1080p.mkv", "Show S01E03.mkv"
        )

    def test_tv_seasonless_episodes_assume_season_one(self) -> None:
        self.assert_normalizes(
            "Example Anthology.01.(Complete-Multisubs).1080p.BRRip.x264-RELGROUP.mp4",
            "Example Anthology S01E01.mp4",
            is_tv=True,
        )
        self.assert_normalizes(
            "Example Anthology.01.en.srt",
            "Example Anthology S01E01.en.srt",
            is_tv=True,
        )
        self.assert_normalizes(
            "Show.S02E03.1080p.mkv",
            "Show S02E03.mkv",
            is_tv=True,
        )

    def test_tv_web_upload_keeps_series_and_episode_sections(self) -> None:
        cases = {
            "Example Episode ｜ Example Series [ExAmPlE0001].mkv": (
                "Example Episode - Example Series.mkv"
            ),
            "Example Series ｜ Example Game 6 [ExAmPlE0002].mkv": (
                "Example Series - Example Game 6.mkv"
            ),
            "Example Series ｜ Episode 3 [ExAmPlE0003].mkv": (
                "Example Series S01E03.mkv"
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected, is_tv=True)

    def test_tv_drops_numeric_download_id(self) -> None:
        self.assert_normalizes(
            "EXAMPLE SERIES - Example Episode [1234567890].mp4",
            "EXAMPLE SERIES - Example Episode.mp4",
            is_tv=True,
        )
        # A short bracketed number is not a site id and stays.
        self.assert_normalizes(
            "Example Series - Example Episode [12345].mkv",
            "Example Series - Example Episode [12345].mkv",
            is_tv=True,
        )

    def test_movie_upload_keeps_first_section_and_numeric_brackets(
        self,
    ) -> None:
        self.assertEqual(
            normalize_filename(
                "Example Episode ｜ Example Series [ExAmPlE0001].mkv"
            ),
            "Example Episode.mkv",
        )
        self.assertEqual(
            normalize_filename("Example Film [1234567890].mp4"),
            "Example Film [1234567890].mp4",
        )

    def test_numeric_tv_titles_are_not_seasonless_episodes(self) -> None:
        cases = {
            "The 500.mkv": "The 500.mkv",
            "Example's 11.mkv": "Example's 11.mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected, is_tv=True)

    def test_tv_generic_episode_markers_use_context(self) -> None:
        self.assert_normalizes(
            "Episode 01.mkv",
            "S01E01.mkv",
            is_tv=True,
        )
        self.assert_normalizes(
            "Ep 02.mkv",
            "S01E02.mkv",
            is_tv=True,
        )

        normalized = normalize_filename_details(
            "Episode 01.mkv",
            is_tv=True,
            episode_context=EpisodeContext(
                title="Example Horror (1969)",
                season=3,
            ),
        )
        assert normalized is not None
        self.assertEqual(
            normalized.name,
            "Example Horror (1969) S03E01.mkv",
        )

        bare = normalize_filename_details(
            "Example Anthology.01.mkv",
            is_tv=True,
            episode_context=EpisodeContext(season=3),
        )
        assert bare is not None
        self.assertEqual(bare.name, "Example Anthology S01E01.mkv")

        part = normalize_filename_details(
            "Example Explorer (1982) Part 1.mkv",
            is_tv=True,
            episode_context=EpisodeContext(season=3),
        )
        assert part is not None
        self.assertEqual(part.name, "Example Explorer (1982) S01E01.mkv")

    def test_decimal_episode_numbers_are_preserved(self) -> None:
        self.assert_normalizes("Show.Ep.1.5.1080p.mkv", "Show Ep 1.5.mkv")
        self.assert_normalizes(
            "Show.Episode.12.5.1080p.mkv", "Show Episode 12.5.mkv"
        )

    def test_tv_part_numbers_become_season_one_episodes(self) -> None:
        cases = {
            "Example Explorer (1982) Part 1.mkv": "Example Explorer (1982) S01E01.mkv",
            "Example Explorer (1982) Part 2.mkv": "Example Explorer (1982) S01E02.mkv",
            "Example Explorer (1982) Part 3.mkv": "Example Explorer (1982) S01E03.mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assert_normalizes(source, expected, is_tv=True)

        self.assert_normalizes(
            "Example Explorer (1982) Part 1.mkv",
            "Example Explorer (1982) Part 1.mkv",
        )

    def test_common_release_tag_variants(self) -> None:
        self.assert_normalizes(
            "Movie.2020.Blu-Ray.2160p.mkv", "Movie (2020).mkv"
        )
        self.assert_normalizes("Movie.2020.WEBDL.mkv", "Movie (2020).mkv")
        self.assert_normalizes("Movie.2020.DVD9.mkv", "Movie (2020).mkv")
        self.assert_normalizes("Movie.2020.H.264.mkv", "Movie (2020).mkv")
        self.assert_normalizes(
            "raw.video.1080p.abcd.mkv", "raw video.mkv"
        )
        self.assert_normalizes(
            "Example.Crime.1967.Radiance."
            "1080p.BluRay.x265.HEVC.FLAC.DUAL-RELGROUP.mkv",
            "Example Crime (1967).mkv",
        )
        self.assert_normalizes(
            "Example.Movie.2020.BFI.Upscale."
            "1080p.DVDRip.x265.HEVC.AAC-SARTRE.mkv",
            "Example Movie (2020).mkv",
        )
        self.assert_normalizes(
            "Movie.2020.Upscale.1080p.mkv", "Movie (2020).mkv"
        )

    def test_540p_release_metadata_is_removed(self) -> None:
        self.assert_normalizes(
            "Example Movie 1998 540p DVDRip H264 GROUP.mp4",
            "Example Movie (1998).mp4",
        )

    def test_dotted_plural_acronym_is_preserved(self) -> None:
        self.assert_normalizes(
            "A.B.Cs.1999.x264.DVDRip-GROUP.mkv",
            "A.B.Cs (1999).mkv",
        )

    def test_production_tag_tokens_can_be_title_words(self) -> None:
        # Production matcher tokens only: Silence, Japanese, Radiance, BFI,
        # Upscale, and NF are edition/source tags in naming.py, not incidental
        # media titles.
        self.assert_normalizes("Silence.2016.mkv", "Silence (2016).mkv")
        self.assert_normalizes("Japanese.2010.mkv", "Japanese (2010).mkv")
        self.assert_normalizes("Radiance.2020.mkv", "Radiance (2020).mkv")
        self.assert_normalizes("BFI.2020.mkv", "BFI (2020).mkv")
        self.assert_normalizes("Upscale.2020.mkv", "Upscale (2020).mkv")
        self.assert_normalizes(
            "Example.Collection.2020.mkv", "Example Collection (2020).mkv"
        )
        self.assert_normalizes("[ABC].2007.mkv", "[ABC] (2007).mkv")
        self.assert_normalizes(
            "[ABC] 2.2009.mkv", "[ABC] 2 (2009).mkv"
        )
        self.assert_normalizes(
            "The.NF.Story.2020.mkv", "The NF Story (2020).mkv"
        )

    def test_production_leading_group_token_is_removed(self) -> None:
        # Matcher token only: YTS is a production denylist entry in
        # `_LEADING_RELEASE_GROUPS`, not an incidental media filename.
        self.assert_normalizes("[YTS].Movie.2020.mkv", "Movie (2020).mkv")

    def test_external_track_flags_are_preserved(self) -> None:
        self.assert_normalizes("Movie.en.forced.srt", "Movie.en.forced.srt")
        self.assert_normalizes("Movie.en.default.srt", "Movie.en.default.srt")
        self.assert_normalizes("Movie.en.foreign.srt", "Movie.en.foreign.srt")
        self.assert_normalizes("Movie.en.cc.srt", "Movie.en.cc.srt")
        self.assert_normalizes(
            "Movie.en.hi.forced.srt", "Movie.en.sdh.forced.srt"
        )

    def test_leading_hyphen(self) -> None:
        self.assert_normalizes("-n.2020.srt", "-n (2020).srt")

    def test_extension_filtering(self) -> None:
        self.assertIsNone(normalize_filename("notes.txt"))
        self.assertIsNone(normalize_filename("movie.nfo"))
        self.assert_normalizes("Movie.2020.MKV", "Movie (2020).MKV")

    def test_empty_stem_is_rejected(self) -> None:
        with self.assertRaises(InvalidFilenameError):
            normalize_filename("720p.srt")
        with self.assertRaises(InvalidFilenameError):
            normalize_filename("x264.en.srt")

    def test_provider_title_lookup_preserves_flags_and_version_label(self) -> None:
        seen: list[str] = []

        def lookup(title: str) -> str:
            seen.append(title)
            return "Official: Title (2021)"

        self.assertEqual(
            normalize_filename(
                "Movie.2020.1080p.en.srt",
                title_lookup=lookup,
            ),
            "Official: Title (2021).en.srt",
        )
        self.assertEqual(
            normalize_filename(
                "Movie.2020.1080p.mkv",
                version_label="1080p 2.0ch",
                title_lookup=lookup,
            ),
            "Official: Title (2021) - 1080p 2.0ch.mkv",
        )
        self.assertEqual(seen, ["Movie (2020)", "Movie (2020)"])

    def test_canonical_episode_separators_are_idempotent(self) -> None:
        self.assert_normalizes(
            "Show (2020) S01E02 - Episode Title.mkv",
            "Show (2020) S01E02 - Episode Title.mkv",
            is_tv=True,
        )
        self.assert_normalizes(
            "Example Family (2000) - S01E01 - Pilot.mkv",
            "Example Family (2000) S01E01 - Pilot.mkv",
            is_tv=True,
        )
        self.assert_normalizes(
            "Example-Man.2020.mkv",
            "Example-Man (2020).mkv",
        )

    def test_provider_titles_bypass_release_cleanup(self) -> None:
        self.assertEqual(
            normalize_filename(
                "Movie.2020.mkv",
                title_lookup=lambda title: "Title (Director's Cut) (2021)",
            ),
            "Title (Director's Cut) (2021).mkv",
        )
        self.assertEqual(
            normalize_filename(
                "Show.S01E02.en.srt",
                is_tv=True,
                title_lookup=lambda title: (
                    "Show (2020) S01E02 - Episode Title"
                ),
            ),
            "Show (2020) S01E02 - Episode Title.en.srt",
        )
        self.assertEqual(
            normalize_filename(
                "Show (2020) S01E02 - Episode Title.mkv",
                is_tv=True,
                title_lookup=lambda title: (
                    "Show (2020) S01E02 - Episode Title"
                ),
            ),
            "Show (2020) S01E02 - Episode Title.mkv",
        )

    def test_provider_titles_are_sanitized(self) -> None:
        self.assertEqual(
            normalize_filename(
                "Movie.2020.mkv",
                title_lookup=lambda title: "A / B \\ C",
            ),
            "A - B - C.mkv",
        )
        for value in ("", "   ", ".", "..", "\x00"):
            with self.subTest(value=value):
                with self.assertRaises(InvalidFilenameError):
                    normalize_filename(
                        "Movie.2020.mkv",
                        title_lookup=lambda title, value=value: value,
                    )


class ExtraMediaClassificationTests(unittest.TestCase):
    def test_title_words_before_parenthesized_year_are_not_extras(self) -> None:
        filenames = (
            "The Other Example (2014).mkv",
            "Interview with Example: The Example Chronicles (1994).mkv",
            "A Short Example (2015).mkv",
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                self.assertFalse(is_extra_media(filename))

    def test_extra_markers_after_parenthesized_year_are_still_extras(
        self,
    ) -> None:
        filenames = (
            "Movie (2020) sample.mkv",
            "Movie (2020) featurette.en.srt",
            "Movie (2020) - Interview.mkv",
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                self.assertTrue(is_extra_media(filename))

    def test_title_words_without_any_anchor_are_not_extras(self) -> None:
        """A yearless title must not be discarded for one common word.

        Without a year or episode there is nothing marking where the
        title ends, so matching any single token against the extras tags
        silently dropped real films from the rename plan.
        """

        filenames = (
            "Example Short Story.mkv",
            "The Example Clip.mkv",
            "A Scene by the Example Sea.mkv",
            "Other Example People.mkv",
            "Trailer Example Park.mkv",
            "Interview with an Example.mkv",
            "Scenes from an Example.mkv",
            "Example Shorts.mkv",
            # A bare number is not an anchor, so this must not become an
            # extra on the strength of one word either.
            "Example Feature 3.mkv",
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                self.assertFalse(is_extra_media(filename))

    def test_anchorless_names_that_are_only_a_marker_are_extras(self) -> None:
        filenames = (
            "trailer.mkv",
            "sample.mkv",
            "featurette.mkv",
            "clip.mkv",
            "Behind the Scenes.mkv",
            "behind-the-scenes.mkv",
            "Deleted Scenes.mkv",
            "deleted scene.mkv",
            # A numeric discriminator still reads as a marker.
            "Sample 1.mp4",
            "Trailer 2.mkv",
            "Featurette 03.mkv",
            "sample-01.mkv",
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                self.assertTrue(is_extra_media(filename))

    def test_explicit_episode_titles_with_extra_words_are_not_extras(
        self,
    ) -> None:
        filenames = (
            "Example Mystery - S00E04 - First Example Interview.mkv",
            "Example Mystery - S00E05 - Second Example Interview.mkv",
            "Example Mystery - S00E06 - Third Example Interview.mkv",
            (
                "Example Mystery - S00E35 - Fourth Example Interview for 2016 "
                "Example Commercial.mkv"
            ),
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                self.assertFalse(is_extra_media(filename))


class RenamePlanTests(unittest.TestCase):
    def test_skipped_source_is_left_and_the_rest_planned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Example Show S01E01.mkv").write_text("a", encoding="utf-8")
            (root / "Example Show - Unknown Episode [1234567890].mkv").write_text(
                "b", encoding="utf-8"
            )
            (root / "Example Show - Unknown Episode [1234567890].en.srt").write_text(
                "c", encoding="utf-8"
            )

            def lookup(title: str) -> str:
                if "Unknown" in title:
                    raise SourceSkipped("no episode matches")
                return f"{title} - Pilot"

            plan = build_rename_plan(root, is_tv=True, title_lookup=lookup)

            self.assertEqual(plan.errors, ())
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                ["Example Show S01E01 - Pilot.mkv"],
            )
            self.assertEqual(
                plan.skipped,
                tuple(
                    f"'Example Show - Unknown Episode [1234567890]{suffix}' "
                    "left as is: no episode matches"
                    for suffix in (".en.srt", ".mkv")
                ),
            )

    def test_rejects_existing_destination_before_rename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.x264.srt"
            destination = root / "Movie (2020).srt"
            source.write_text("source", encoding="utf-8")
            destination.write_text("destination", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "destination")

    def test_rejects_duplicate_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Movie.2020.x264.srt"
            second = root / "Movie.2020.WEB-DL.srt"
            first.write_text("first", encoding="utf-8")
            second.write_text("second", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertEqual(first.read_text(encoding="utf-8"), "first")
            self.assertEqual(second.read_text(encoding="utf-8"), "second")

    def test_rejects_case_insensitive_duplicate_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            if not case_sensitive_filesystem(root):
                raise unittest.SkipTest(
                    "filesystem folds case; the second write would land "
                    "on the first file instead of colliding with it"
                )
            (root / "Movie.2020.en.srt").write_text("first", encoding="utf-8")
            (root / "movie.2020.en.srt").write_text("second", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())

    def test_destination_builder_moves_unchanged_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie (2020).mkv"
            source.write_bytes(b"video")
            destination = root / "Organized" / "Movie (2020).mkv"

            plan = build_rename_plan(
                root,
                destination_builder=lambda path, name, metadata: (
                    root / "Organized" / name
                ),
            )

            self.assertFalse(plan.errors)
            self.assertEqual(
                plan.operations,
                (RenameOperation(source=source, destination=destination),),
            )

    def test_destination_metadata_and_directory_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "uploader"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            canonical = parent / "Movie (2020)"
            seen: list[TitleMetadata | None] = []

            def destination_builder(
                path: Path,
                name: str,
                metadata: TitleMetadata | None,
            ) -> PlannedDestination:
                seen.append(metadata)
                return PlannedDestination(
                    path=canonical / name,
                    directory_operations=(
                        RenameOperation(source=root, destination=canonical),
                    ),
                )

            plan = build_rename_plan(
                root,
                title_lookup=lambda title: TitleMetadata(
                    "Movie (2020)",
                    "tmdb",
                    "90011",
                ),
                destination_builder=destination_builder,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(
                seen,
                [TitleMetadata("Movie (2020)", "tmdb", "90011")],
            )
            self.assertEqual(
                plan.directory_operations,
                (RenameOperation(source=root, destination=canonical),),
            )
            self.assertEqual(
                plan.operations,
                (
                    RenameOperation(
                        source=source,
                        destination=canonical / "Movie (2020).mkv",
                    ),
                ),
            )

    def test_rejects_conflicting_directory_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "uploader"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            first = parent / "Movie (2020)"
            second = parent / "Movie (2021)"

            def destination_builder(
                path: Path,
                name: str,
                metadata: TitleMetadata | None,
            ) -> PlannedDestination:
                del path, metadata
                return PlannedDestination(
                    path=first / name,
                    directory_operations=(
                        RenameOperation(source=root, destination=first),
                        RenameOperation(source=root, destination=second),
                    ),
                )

            plan = build_rename_plan(
                root,
                destination_builder=destination_builder,
            )

            self.assertTrue(plan.errors)
            self.assertIn("conflicting directory renames", plan.errors[0])
            self.assertEqual(plan.operations, ())
            self.assertEqual(source.read_bytes(), b"video")

    def test_rejects_missing_directory_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "uploader"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            missing = parent / "missing"
            destination_root = parent / "Movie (2020)"

            def destination_builder(
                path: Path,
                name: str,
                metadata: TitleMetadata | None,
            ) -> PlannedDestination:
                del path, metadata
                return PlannedDestination(
                    path=destination_root / name,
                    directory_operations=(
                        RenameOperation(
                            source=missing,
                            destination=destination_root,
                        ),
                    ),
                )

            plan = build_rename_plan(
                root,
                destination_builder=destination_builder,
            )

            self.assertTrue(plan.errors)
            self.assertIn("directory source does not exist", plan.errors[0])
            self.assertEqual(plan.operations, ())

    def test_rejects_existing_directory_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "uploader"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            destination_root = parent / "Movie (2020)"
            destination_root.mkdir()

            def destination_builder(
                path: Path,
                name: str,
                metadata: TitleMetadata | None,
            ) -> PlannedDestination:
                del path, metadata
                return PlannedDestination(
                    path=destination_root / name,
                    directory_operations=(
                        RenameOperation(
                            source=root,
                            destination=destination_root,
                        ),
                    ),
                )

            plan = build_rename_plan(
                root,
                destination_builder=destination_builder,
            )

            self.assertTrue(plan.errors)
            self.assertIn("would overwrite existing", plan.errors[0])
            self.assertEqual(plan.operations, ())
            self.assertEqual(source.read_bytes(), b"video")

    def test_execute_rename_plan_rejects_directory_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "uploader"
            source.mkdir()
            destination = root / "Movie (2020)"
            plan = RenamePlan(
                operations=(),
                errors=(),
                directory_operations=(
                    RenameOperation(
                        source=source,
                        destination=destination,
                    ),
                ),
            )

            with self.assertRaisesRegex(
                ValueError,
                "directory operations require an organization executor",
            ):
                execute_rename_plan(plan)

    def test_rejects_broken_symlink_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            destination = root / "Movie (2020).mkv"
            destination.symlink_to(root / "missing.mkv")

            plan = build_rename_plan(root)

            self.assertTrue(plan.errors)
            self.assertIn("would overwrite existing", plan.errors[0])
            self.assertEqual(plan.operations, ())
            self.assertEqual(source.read_bytes(), b"video")

    def test_ignores_hidden_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hidden = root / ".Movie.2020.mkv"
            hidden.write_bytes(b"hidden")

            plan = build_rename_plan(root)

            self.assertFalse(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertEqual(hidden.read_bytes(), b"hidden")

    def test_rejects_empty_cleaned_stem(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "720p.srt"
            source.write_text("subtitles", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertTrue(source.exists())
            self.assertFalse((root / ".srt").exists())

    def test_ignores_unrelated_files_and_unchanged_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "notes.txt").write_text("notes", encoding="utf-8")
            (root / "Movie (2020).en.srt").write_text("subs", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertFalse(plan.errors)
            self.assertEqual(plan.operations, ())

    def test_movie_labels_skip_extras(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            movie = root / "Movie.2020.1080p.mkv"
            sample = root / "Sample.mkv"
            featurette = root / "featurette.mkv"
            for source in (movie, sample, featurette):
                source.write_bytes(b"")

            calls: list[str] = []

            def labeler(path: Path) -> str:
                calls.append(path.name)
                return "1080p 5.1ch"

            plan = build_rename_plan(root, labeler=labeler)

            self.assertFalse(plan.errors)
            self.assertEqual(calls, [movie.name])
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                ["Movie (2020) - 1080p 5.1ch.mkv"],
            )

    def test_extra_marker_before_technical_suffix_skips_companions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            feature = root / "Movie.2020.1080p.mkv"
            feature_subtitle = root / "Movie.2020.1080p.en.srt"
            sample = root / "Movie.2020.sample.1080p.mkv"
            sample_subtitle = root / "Movie.2020.sample.1080p.en.srt"
            trailer = root / "Movie.2020.1080p.trailer.srt"
            for source in (
                feature,
                feature_subtitle,
                sample,
                sample_subtitle,
                trailer,
            ):
                source.write_bytes(b"")

            calls: list[str] = []

            def labeler(path: Path) -> str:
                calls.append(path.name)
                return "1080p 5.1ch"

            plan = build_rename_plan(root, labeler=labeler)

            self.assertFalse(plan.errors)
            self.assertEqual(calls, [feature.name])
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                [
                    "Movie (2020).en.srt",
                    "Movie (2020) - 1080p 5.1ch.mkv",
                ],
            )
            for source in (sample, sample_subtitle, trailer):
                self.assertTrue(source.exists())

    def test_movie_labels_distinguish_versions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            labels = {
                "Movie.2020.1080p.mkv": "1080p 5.1ch",
                "Movie.2020.2160p.mkv": "2160p 7.1ch",
            }
            for name in labels:
                (root / name).write_bytes(b"")

            plan = build_rename_plan(
                root,
                labeler=lambda path: labels[path.name],
            )

            self.assertFalse(plan.errors)
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                [
                    "Movie (2020) - 1080p 5.1ch.mkv",
                    "Movie (2020) - 2160p 7.1ch.mkv",
                ],
            )

    def test_movie_probe_error_aborts_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.1080p.mkv"
            source.write_bytes(b"")

            def labeler(path: Path) -> str:
                raise MediaProbeError(f"cannot probe {path.name}")

            plan = build_rename_plan(root, labeler=labeler)

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertTrue(source.exists())

    def test_tv_mode_omits_technical_labels(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Example.Comedy.S29E04.1080p.mkv").write_bytes(b"")

            plan = build_rename_plan(root, is_tv=True)

            self.assertFalse(plan.errors)
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                ["Example Comedy S29E04.mkv"],
            )

    def test_movie_numbered_subtitles_follow_unique_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Example.Movie.2023.1080p.mkv"
            subtitles = (
                subs / "2_English.srt",
                subs / "3_English.srt",
                subs / "8_Greek.srt",
                subs / "10_Spanish.srt",
                subs / "21_Malay.srt",
                subs / "22_Bokmal.srt",
            )
            video.write_bytes(b"")
            for subtitle in subtitles:
                subtitle.write_bytes(b"subtitle")
            calls: list[str] = []

            def lookup(title: str) -> str:
                calls.append(title)
                return "Example Movie (2023)"

            plan = build_rename_plan(
                root,
                title_lookup=lookup,
                sources=(video, *subtitles),
            )

            self.assertFalse(plan.errors)
            self.assertEqual(calls, ["Example Movie (2023)"])
            self.assertEqual(
                {
                    operation.source.name: operation.destination.name
                    for operation in plan.operations
                },
                {
                    "Example.Movie.2023.1080p.mkv": (
                        "Example Movie (2023).mkv"
                    ),
                    "2_English.srt": "Example Movie (2023).en.2.srt",
                    "3_English.srt": "Example Movie (2023).en.3.srt",
                    "8_Greek.srt": "Example Movie (2023).el.8.srt",
                    "10_Spanish.srt": "Example Movie (2023).es.10.srt",
                    "21_Malay.srt": "Example Movie (2023).ms.21.srt",
                    "22_Bokmal.srt": "Example Movie (2023).nb.22.srt",
                },
            )

    def test_tv_language_only_subtitles_follow_unique_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show.S01E01.mkv"
            subtitle = subs / "ENG.srt"
            video.write_bytes(b"")
            subtitle.write_bytes(b"")
            calls: list[str] = []

            def lookup(title: str) -> str:
                calls.append(title)
                return "Show (2020) S01E01 - Pilot"

            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video, subtitle),
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(calls, ["Show S01E01"])
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                [
                    "Show (2020) S01E01 - Pilot.mkv",
                    "Show (2020) S01E01 - Pilot.en.srt",
                ],
            )

    def test_numeric_subtitle_prefixes_follow_unique_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Episode 01.mkv"
            english = root / "01 ENG.srt"
            portuguese = root / "01 POR.srt"
            for source in (video, english, portuguese):
                source.write_bytes(b"")
            calls: list[str] = []

            def lookup(title: str) -> str:
                calls.append(title)
                return "Example Horror (1969) S03E01"

            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video, english, portuguese),
                title_lookup=lookup,
                context_fallback=lambda _: EpisodeContext(
                    title="Example Horror (1969)",
                    season=3,
                ),
            )

            self.assertFalse(plan.errors)
            self.assertEqual(calls, ["Example Horror (1969) S03E01"])
            self.assertEqual(
                {
                    operation.destination.name
                    for operation in plan.operations
                },
                {
                    "Example Horror (1969) S03E01.mkv",
                    "Example Horror (1969) S03E01.en.srt",
                    "Example Horror (1969) S03E01.pt.srt",
                },
            )

    def test_mismatched_numbered_tv_subtitle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E01.mkv"
            subtitle = root / "02 ENG.srt"
            video.write_bytes(b"")
            subtitle.write_bytes(b"")
            calls: list[str] = []

            def lookup(title: str) -> str:
                calls.append(title)
                return "Example Show (2020) S01E01"

            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video, subtitle),
                title_lookup=lookup,
            )

            self.assertTrue(plan.errors)
            self.assertIn("does not match the sibling episode number", plan.errors[0])
            self.assertEqual(calls, ["Show S01E01"])

    def test_title_lookup_corrects_companions_consistently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Movie.2020.1080p.mkv").write_bytes(b"")
            (root / "Movie.2020.en.srt").write_text("", encoding="utf-8")
            calls: list[str] = []

            def lookup(title: str) -> str:
                calls.append(title)
                return "Official Movie (2021)"

            plan = build_rename_plan(
                root,
                labeler=lambda path: "1080p 2.0ch",
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(calls, ["Movie (2020)", "Movie (2020)"])
            self.assertEqual(
                [operation.destination.name for operation in plan.operations],
                [
                    "Official Movie (2021) - 1080p 2.0ch.mkv",
                    "Official Movie (2021).en.srt",
                ],
            )

    def test_lookup_failure_aborts_without_renames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"")

            def lookup(title: str) -> str:
                raise MediaLookupError("provider unavailable")

            with self.assertRaisesRegex(MediaLookupError, "provider unavailable"):
                build_rename_plan(root, title_lookup=lookup)

            self.assertTrue(source.exists())

    def test_explicit_sources_exclude_unrelated_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "Movie.2020.mkv"
            unrelated = root / "Other.2020.mkv"
            selected.write_bytes(b"selected")
            unrelated.write_bytes(b"unrelated")

            plan = build_rename_plan(root, sources=(selected,))

            self.assertFalse(plan.errors)
            self.assertEqual(
                [operation.source.name for operation in plan.operations],
                [selected.name],
            )
            self.assertEqual(selected.read_bytes(), b"selected")
            self.assertEqual(unrelated.read_bytes(), b"unrelated")

    def test_explicit_sources_keep_collision_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.x264.srt"
            destination = root / "Movie (2020).srt"
            source.write_text("source", encoding="utf-8")
            destination.write_text("destination", encoding="utf-8")

            plan = build_rename_plan(root, sources=(source,))

            self.assertTrue(plan.errors)
            self.assertEqual(plan.operations, ())
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "destination",
            )

    def test_explicit_unchanged_source_produces_no_operation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie (2020).mkv"
            source.write_bytes(b"")

            plan = build_rename_plan(root, sources=(source,))

            self.assertFalse(plan.errors)
            self.assertEqual(plan.operations, ())

    def test_recursive_sources_allow_same_name_in_different_directories(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Season 1" / "Movie.2020.srt"
            second = root / "Season 2" / "Movie.2020.srt"
            for path in (first, second):
                path.parent.mkdir()
                path.write_text("", encoding="utf-8")

            plan = build_rename_plan(root, sources=(second, first))

            self.assertFalse(plan.errors)
            self.assertEqual(
                [
                    operation.destination.relative_to(root).as_posix()
                    for operation in plan.operations
                ],
                [
                    "Season 1/Movie (2020).srt",
                    "Season 2/Movie (2020).srt",
                ],
            )

    def test_recursive_sources_are_ordered_by_parent_and_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = (
                root / "Season 2" / "B.2020.srt",
                root / "Season 1" / "B.2020.srt",
                root / "Season 1" / "A.2020.srt",
            )
            for path in paths:
                path.parent.mkdir(exist_ok=True)
                path.write_text("", encoding="utf-8")

            plan = build_rename_plan(root, sources=reversed(paths))

            self.assertFalse(plan.errors)
            self.assertEqual(
                [
                    (operation.source.parent.name, operation.source.name)
                    for operation in plan.operations
                ],
                [
                    ("Season 1", "A.2020.srt"),
                    ("Season 1", "B.2020.srt"),
                    ("Season 2", "B.2020.srt"),
                ],
            )

    def test_renames_vobsub_pair_together(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subtitle = root / "Movie.2020.en.sub"
            index = root / "Movie.2020.en.idx"
            subtitle.write_bytes(b"subtitle")
            index.write_text("index", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertFalse(plan.errors)
            self.assertEqual(
                [
                    (operation.source.name, operation.destination.name)
                    for operation in plan.operations
                ],
                [
                    ("Movie.2020.en.idx", "Movie (2020).en.idx"),
                    ("Movie.2020.en.sub", "Movie (2020).en.sub"),
                ],
            )

    def test_builds_deterministic_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Z.2020.srt").write_text("z", encoding="utf-8")
            (root / "A.2020.srt").write_text("a", encoding="utf-8")

            plan = build_rename_plan(root)

            self.assertFalse(plan.errors)
            self.assertEqual(
                [operation.source.name for operation in plan.operations],
                ["A.2020.srt", "Z.2020.srt"],
            )


class RenameExecutionTests(unittest.TestCase):
    def test_executes_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.srt"
            destination = root / "Movie (2020).srt"
            source.write_text("subtitle", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(source=source, destination=destination),
                ),
                errors=(),
            )

            execution = execute_rename_plan(plan)

            self.assertEqual(execution.completed, plan.operations)
            self.assertEqual(execution.created_directories, ())
            self.assertFalse(source.exists())
            self.assertEqual(
                destination.read_text(encoding="utf-8"), "subtitle"
            )

    def test_creates_destination_parents_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.srt"
            destination = (
                root / "Organized" / "Season 1" / "Movie (2020).srt"
            )
            source.write_text("subtitle", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(source=source, destination=destination),
                ),
                errors=(),
            )

            execution = execute_rename_plan(plan, create_parents=True)

            self.assertEqual(execution.completed, plan.operations)
            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "subtitle",
            )

    def test_partial_failure_tracks_and_removes_created_parents(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first_source = root / "A.2020.srt"
            first_destination = (
                root / "Organized" / "Season 1" / "A (2020).srt"
            )
            missing_source = root / "B.2020.srt"
            second_destination = (
                root / "Organized" / "Season 1" / "B (2020).srt"
            )
            first_source.write_text("first", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(
                        source=first_source,
                        destination=first_destination,
                    ),
                    RenameOperation(
                        source=missing_source,
                        destination=second_destination,
                    ),
                ),
                errors=(),
            )
            with self.assertRaises(RenameExecutionError) as context:
                execute_rename_plan(plan, create_parents=True)

            error = context.exception
            self.assertEqual(error.completed, (plan.operations[0],))
            self.assertEqual(
                error.created_directories,
                (root / "Organized", root / "Organized" / "Season 1"),
            )
            self.assertTrue(first_destination.is_file())

            errors = rollback_renames(
                error.completed,
                (),
                error.created_directories,
            )

            self.assertEqual(errors, [])
            self.assertEqual(first_source.read_text(encoding="utf-8"), "first")
            self.assertFalse((root / "Organized").exists())

    def test_rollback_restores_a_case_only_rename(self) -> None:
        """Rollback must undo a case-only rename, not refuse it.

        The guard against clobbering whatever now occupies the original
        name could not tell that apart from the renamed file itself when
        the filesystem folds case, so every rollback after a case-only
        rename failed with "destination already exists" and left the
        file renamed.

        Directory entries are left unasserted for the same reason the
        execution test gives: a case-insensitive volume holds one entry
        and respells it, while the hardlink that stands in for one here
        leaves two, since POSIX rename on two links to a single inode is
        defined to do nothing.
        """

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show s01e01.mkv"
            source.write_bytes(b"episode")
            destination = root / "Show S01E01.mkv"
            alias_case_variant(source, destination)

            operation = RenameOperation(
                source=source,
                destination=destination,
            )
            errors = rollback_renames((operation,), ())

            self.assertEqual(errors, [])
            self.assertTrue(source.exists())
            self.assertEqual(source.read_bytes(), b"episode")

    def test_refuses_destination_created_after_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.srt"
            destination = root / "Movie (2020).srt"
            source.write_text("source", encoding="utf-8")
            destination.write_text("destination", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(source=source, destination=destination),
                ),
                errors=(),
            )

            with self.assertRaises(RenameExecutionError) as context:
                execute_rename_plan(plan)

            self.assertEqual(context.exception.completed, ())
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(
                destination.read_text(encoding="utf-8"), "destination"
            )

    def test_interruption_reports_completed_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first_source = root / "A.2020.srt"
            first_destination = root / "A (2020).srt"
            second_source = root / "B.2020.srt"
            second_destination = root / "B (2020).srt"
            first_source.write_text("first", encoding="utf-8")
            second_source.write_text("second", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(
                        source=first_source,
                        destination=first_destination,
                    ),
                    RenameOperation(
                        source=second_source,
                        destination=second_destination,
                    ),
                ),
                errors=(),
            )
            original_rename = Path.rename

            def interrupt_second(
                source: Path,
                destination: Path,
            ) -> None:
                if source == second_source:
                    raise KeyboardInterrupt
                original_rename(source, destination)

            with patch.object(Path, "rename", new=interrupt_second):
                with self.assertRaises(RenameExecutionError) as context:
                    execute_rename_plan(plan)

            self.assertEqual(
                context.exception.completed,
                (plan.operations[0],),
            )
            self.assertIn("interrupted", str(context.exception))

    def test_reports_completed_operations_after_partial_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first_source = root / "A.2020.srt"
            first_destination = root / "A (2020).srt"
            second_source = root / "B.2020.srt"
            second_destination = root / "B (2020).srt"
            first_source.write_text("first", encoding="utf-8")
            plan = RenamePlan(
                operations=(
                    RenameOperation(
                        source=first_source,
                        destination=first_destination,
                    ),
                    RenameOperation(
                        source=second_source,
                        destination=second_destination,
                    ),
                ),
                errors=(),
            )

            with self.assertRaises(RenameExecutionError) as context:
                execute_rename_plan(plan)

            self.assertEqual(
                context.exception.completed,
                (plan.operations[0],),
            )
            self.assertFalse(first_source.exists())
            self.assertTrue(first_destination.exists())

    def test_rejects_plan_with_validation_errors(self) -> None:
        plan = RenamePlan(operations=(), errors=("invalid plan",))

        with self.assertRaisesRegex(ValueError, "validation errors"):
            execute_rename_plan(plan)


class CaseOnlyRenameTests(unittest.TestCase):
    """Cover case-only renames on case-insensitive filesystems.

    APFS and NTFS resolve "FILM (2020).mkv" and "Film (2020).mkv" to one
    file, so testing the destination with exists() reported the source
    as conflicting with itself. Because any validation error discards the
    whole plan, one capitalised filename stopped a run renaming
    anything.

    The condition is reproduced on a case-sensitive filesystem by
    hardlinking the two spellings, which makes them the same file
    exactly as a case-insensitive filesystem would.
    """

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_recognizes_one_file_under_two_capitalizations(self) -> None:
        upper = self.root / "FILM (2020).mkv"
        upper.write_bytes(b"video")
        lower = self.root / "Film (2020).mkv"
        alias_case_variant(upper, lower)

        self.assertTrue(is_case_only_rename(upper, lower))
        self.assertTrue(is_case_only_rename(lower, upper))

    def test_rejects_distinct_files_differing_only_by_case(self) -> None:
        """A case-sensitive filesystem may hold both spellings.

        Replacing one with the other would destroy a real file, so this
        must still be treated as a conflict.

        Skipped where the filesystem folds case, since two distinct
        files differing only by case cannot exist there to begin with.
        """

        if not case_sensitive_filesystem(self.root):
            raise unittest.SkipTest(
                "filesystem folds case; the two spellings are one file"
            )
        upper = self.root / "FILM (2020).mkv"
        upper.write_bytes(b"first")
        lower = self.root / "Film (2020).mkv"
        lower.write_bytes(b"second")

        self.assertFalse(is_case_only_rename(upper, lower))

    def test_rejects_a_hardlink_alias_under_another_name(self) -> None:
        source = self.root / "Film (2020).mkv"
        source.write_bytes(b"video")
        alias = self.root / "Alias.mkv"
        os.link(source, alias)

        self.assertFalse(is_case_only_rename(source, alias))

    def test_rejects_an_identical_path_and_a_missing_destination(self) -> None:
        source = self.root / "Film (2020).mkv"
        source.write_bytes(b"video")

        self.assertFalse(is_case_only_rename(source, source))
        self.assertFalse(
            is_case_only_rename(source, self.root / "Absent.mkv")
        )

    def test_plan_does_not_report_a_case_only_rename_as_a_conflict(
        self,
    ) -> None:
        upper = self.root / "FILM (2020).mkv"
        upper.write_bytes(b"video")
        lower = self.root / "Film (2020).mkv"
        alias_case_variant(upper, lower)

        plan = build_rename_plan(
            self.root,
            sources=(upper,),
            destination_builder=lambda source, name, metadata: lower,
        )

        self.assertEqual(plan.errors, ())
        self.assertEqual(len(plan.operations), 1)
        self.assertEqual(plan.operations[0].destination, lower)

    def test_one_case_only_rename_does_not_discard_the_whole_plan(
        self,
    ) -> None:
        """The blast radius that made this worth fixing."""

        upper = self.root / "FILM (2020).mkv"
        upper.write_bytes(b"video")
        lower = self.root / "Film (2020).mkv"
        alias_case_variant(upper, lower)
        other = self.root / "Other.2021.1080p.BluRay.x264-RELGROUP.mkv"
        other.write_bytes(b"video")

        def destination(source: Path, name: str, metadata: object) -> Path:
            del metadata
            return lower if source == upper else source.with_name(name)

        plan = build_rename_plan(
            self.root,
            sources=(upper, other),
            destination_builder=destination,
        )

        self.assertEqual(plan.errors, ())
        renamed = {operation.source for operation in plan.operations}
        self.assertIn(other, renamed)

    def test_a_real_conflict_is_still_refused(self) -> None:
        source = self.root / "Movie.2020.1080p.BluRay.x264-RELGROUP.mkv"
        source.write_bytes(b"video")
        occupied = self.root / "Movie (2020).mkv"
        occupied.write_bytes(b"different file")

        plan = build_rename_plan(self.root, sources=(source,))

        self.assertEqual(plan.operations, ())
        self.assertTrue(
            any("would overwrite" in error for error in plan.errors),
            plan.errors,
        )

    def test_executing_a_case_only_rename_succeeds_and_keeps_content(
        self,
    ) -> None:
        """Execution must complete rather than refuse to overwrite.

        How many directory entries remain afterwards is a property of
        the filesystem, not of this code: a case-insensitive volume has
        only ever had one entry, while the hardlink pair used to
        reproduce the condition here is genuinely two. POSIX also allows
        rename to do nothing when both names resolve to one file, so the
        guarantee asserted is that the run completes with the content
        intact -- not that the stored capitalisation changed.
        """

        upper = self.root / "FILM (2020).mkv"
        upper.write_bytes(b"video")
        lower = self.root / "Film (2020).mkv"
        alias_case_variant(upper, lower)
        plan = RenamePlan(
            operations=(
                RenameOperation(source=upper, destination=lower),
            ),
            errors=(),
        )

        execution = execute_rename_plan(plan)

        self.assertEqual(len(execution.completed), 1)
        self.assertTrue(lower.is_file())
        self.assertEqual(lower.read_bytes(), b"video")

    def test_executing_a_real_conflict_still_refuses(self) -> None:
        source = self.root / "A.mkv"
        source.write_bytes(b"first")
        occupied = self.root / "B.mkv"
        occupied.write_bytes(b"second")
        plan = RenamePlan(
            operations=(
                RenameOperation(source=source, destination=occupied),
            ),
            errors=(),
        )

        with self.assertRaisesRegex(
            RenameExecutionError,
            "refusing to overwrite",
        ):
            execute_rename_plan(plan)

        self.assertEqual(occupied.read_bytes(), b"second")


class PortableNameTests(unittest.TestCase):
    """Cover the Windows/SMB naming policy.

    The literal title is the correct name and stays the default on
    POSIX. Win32 refuses ``: * ? " < > |`` anywhere in a path, discards
    trailing dots and spaces, and reserves device names, so a library
    read from Windows -- or over SMB, where the restriction is the
    client's rather than the server's -- needs them rewritten.
    """

    def test_substitutes_characters_windows_refuses(self) -> None:
        cases = {
            "Example: The Sequel (2019).mkv": (
                "Example - The Sequel (2019).mkv"
            ),
            "Who? What? (2020).mkv": "Who What (2020).mkv",
            'He Said "Hello" (1999).mkv': "He Said 'Hello' (1999).mkv",
            "A*B<C>D|E (2020).mkv": "ABCD-E (2020).mkv",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(portable_name_component(source), expected)

    def test_leaves_an_acceptable_name_untouched(self) -> None:
        """No reformatting as a side effect.

        Runs of spaces are collapsed only when a substitution actually
        ran, so a name that needed nothing is returned verbatim.
        """

        for name in (
            "Movie (2020).mkv",
            "Movie  with   spaces (2020).mkv",
            "Movie (2020) [tmdbid-123]",
            "Movie (2020) - 1080p 5.1ch+.mkv",
        ):
            with self.subTest(name=name):
                self.assertEqual(portable_name_component(name), name)

    def test_drops_trailing_dots_and_spaces(self) -> None:
        """Windows discards them silently, so plan what will be stored."""

        self.assertEqual(portable_name_component("Movie... "), "Movie")
        self.assertEqual(portable_name_component("Movie "), "Movie")

    def test_escapes_reserved_device_names(self) -> None:
        cases = {
            "con.mkv": "con_.mkv",
            "NUL.mkv": "NUL_.mkv",
            "com1.mkv": "com1_.mkv",
            "lpt9.en.srt": "lpt9_.en.srt",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(portable_name_component(source), expected)

    def test_does_not_escape_names_that_merely_start_that_way(self) -> None:
        for name in ("Conan (2011).mkv", "Nullified (2005).mkv"):
            with self.subTest(name=name):
                self.assertEqual(portable_name_component(name), name)

    def test_plan_keeps_literal_names_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Example.Sequel.2019.1080p.BluRay.x264-RELGROUP.mkv"
            source.write_bytes(b"video")

            def destination(path: Path, name: str, metadata: object) -> Path:
                del name, metadata
                return path.with_name("Example: The Sequel (2019).mkv")

            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=destination,
            )

            self.assertEqual(
                plan.operations[0].destination.name,
                "Example: The Sequel (2019).mkv",
            )

    def test_plan_rewrites_names_when_portable_is_requested(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Example.Sequel.2019.1080p.BluRay.x264-RELGROUP.mkv"
            source.write_bytes(b"video")

            def destination(path: Path, name: str, metadata: object) -> Path:
                del name, metadata
                return path.with_name("Example: The Sequel (2019).mkv")

            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=destination,
                portable_names=True,
            )

            self.assertEqual(
                plan.operations[0].destination.name,
                "Example - The Sequel (2019).mkv",
            )

    def test_portable_naming_rewrites_planned_directories_too(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Example.Sequel.2019.1080p.BluRay.x264-RELGROUP.mkv"
            source.write_bytes(b"video")

            def destination(
                path: Path,
                name: str,
                metadata: object,
            ) -> PlannedDestination:
                del name, metadata
                folder = root / "Example: The Sequel (2019)"
                return PlannedDestination(
                    path=folder / "Example: The Sequel (2019).mkv",
                )

            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=destination,
                portable_names=True,
            )

            planned = plan.operations[0].destination
            self.assertEqual(planned.parent.name, "Example - The Sequel (2019)")
            self.assertEqual(planned.name, "Example - The Sequel (2019).mkv")

    @needs_literal_names
    def test_the_target_directory_itself_is_never_rewritten(self) -> None:
        """The directory the user named already exists as spelled."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "Films: Archive"
            root.mkdir()
            source = root / "Example.Film.2019.1080p.BluRay.x264-RELGROUP.mkv"
            source.write_bytes(b"video")

            plan = build_rename_plan(
                root,
                sources=(source,),
                portable_names=True,
            )

            self.assertEqual(
                plan.operations[0].destination.parent,
                root,
            )


class PortableNamePolicyTests(unittest.TestCase):
    """The default follows the platform; --names overrides it."""

    @staticmethod
    def namespace(value: str | None) -> argparse.Namespace:
        return argparse.Namespace(names=value)

    def test_explicit_choices_win_on_every_platform(self) -> None:
        for platform in ("linux", "darwin", "win32"):
            with self.subTest(platform=platform):
                with patch.object(sys, "platform", platform):
                    self.assertTrue(
                        portable_names_requested(self.namespace("portable"))
                    )
                    self.assertFalse(
                        portable_names_requested(self.namespace("literal"))
                    )

    def test_default_follows_the_platform(self) -> None:
        with patch.object(sys, "platform", "win32"):
            self.assertTrue(portable_names_requested(self.namespace(None)))
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform):
                with patch.object(sys, "platform", platform):
                    self.assertFalse(
                        portable_names_requested(self.namespace(None))
                    )

    def test_a_namespace_without_the_flag_falls_back_to_platform(self) -> None:
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(
                portable_names_requested(argparse.Namespace())
            )


class MemoisationTests(unittest.TestCase):
    """Guard the caching on the filename-parsing hot path.

    The pipeline re-derives the same token list repeatedly -- one
    normalization tokenized fourteen times across two distinct strings
    -- so the tokenizer, the token-key helper and the language resolver
    are memoised. That is only sound because every cached value is
    immutable; these tests pin both halves of that.
    """

    CACHED = ("_tokenize", "_token_key", "resolve_language")

    def test_the_hot_path_functions_are_memoised(self) -> None:
        for name in self.CACHED:
            with self.subTest(function=name):
                self.assertTrue(
                    hasattr(getattr(naming, name), "cache_info"),
                    f"{name} is no longer memoised",
                )

    def test_repeated_calls_hit_the_cache(self) -> None:
        naming._tokenize.cache_clear()
        value = "Example.Film.2019.1080p.BluRay.x264-RELGROUP"

        naming._tokenize(value)
        first = naming._tokenize.cache_info()
        naming._tokenize(value)
        second = naming._tokenize.cache_info()

        self.assertEqual(first.misses, 1)
        self.assertEqual(second.hits, first.hits + 1)
        self.assertEqual(second.misses, first.misses)

    def test_cached_values_are_immutable(self) -> None:
        """A shared cached value must not be modifiable by a caller."""

        tokens = naming._tokenize("Example Film 2019")
        self.assertIsInstance(tokens, tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            tokens[0].text = "mutated"  # type: ignore[misc]

        tag = language_tag("eng")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            tag.code = "xx"  # type: ignore[misc]

    def test_cold_and_warm_results_match(self) -> None:
        """Memoisation must be invisible in the output.

        Each name is normalized with the caches cleared and again with
        them warm; the two must agree exactly.
        """

        names = (
            "Example.Film.2019.1080p.BluRay.DDP5.1.x265-RELGROUP.mkv",
            "Example.Show.S01E02.1080p.WEB-DL.mkv",
            "Example (2020).en.forced.srt",
            "Example.Anthology.Ep 2.5.720p.HDTV-RELGROUP.mkv",
            "Example.Title.2020.English.srt",
        )
        for name in names:
            with self.subTest(name=name):
                for cached in self.CACHED:
                    getattr(naming, cached).cache_clear()
                cold = naming.normalize_filename(name)
                warm = naming.normalize_filename(name)

                self.assertEqual(cold, warm)


if __name__ == "__main__":
    unittest.main()
