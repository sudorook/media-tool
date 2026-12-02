# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Direct tests for exported helpers that only had indirect coverage.

``cleanup_title``, ``classify_media``, ``strip_version_label``,
``organization_title``, ``iter_organizable_videos``,
``print_rename_plan`` and the season-directory helpers are all public but
were previously reached only through larger workflows, so a behavior
change in any of them surfaced far from its cause.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from media_tool.naming import (
    MediaKind,
    RenameOperation,
    RenamePlan,
    classify_media,
    cleanup_title,
    parse_movie_edition,
    strip_version_label,
)
from media_tool.organization import (
    FolderOrganizer,
    is_season_directory,
    iter_organizable_videos,
    organization_title,
    season_directory_number,
)
from media_tool.rename_workflow import print_rename_plan


class CleanupTitleTests(unittest.TestCase):
    """Cover ``cleanup_title`` directly.

    It is a 200-line pipeline reached everywhere through
    ``normalize_filename``, so a regression showed up as a renamed file
    rather than as a parsing failure.
    """

    def test_strips_release_metadata_after_the_year(self) -> None:
        cases = {
            "Some.Movie.2020.1080p.BluRay.x264-GROUP": "Some Movie (2020)",
            "Movie (2020) [1080p] [RELGROUP]": "Movie (2020)",
            "A.Film.2001.EXTENDED.1080p": "A Film (2001)",
            "Mr. Robot 2015 1080p": "Mr Robot (2015)",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(cleanup_title(value), expected)

    def test_keeps_the_episode_code_for_tv(self) -> None:
        cases = {
            "Show.S01E02.1080p.WEB-DL": "Show S01E02",
            "Show.2020.S01E02.HDTV.x264-GRP": "Show (2020) S01E02",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(cleanup_title(value, is_tv=True), expected)

    def test_is_idempotent_on_already_clean_titles(self) -> None:
        """A second pass must not erode a normalized name.

        Every workflow re-reads names it previously wrote, so cleanup has
        to be a fixed point on its own output.
        """

        for value in (
            "Some.Movie.2020.1080p.BluRay.x264-GROUP",
            "Show.2020.S01E02.HDTV.x264-GRP",
        ):
            with self.subTest(value=value):
                is_tv = "S01E02" in value
                once = cleanup_title(value, is_tv=is_tv)
                twice = cleanup_title(once, is_tv=is_tv)
                self.assertEqual(twice, once)


class EditionTagTests(unittest.TestCase):
    """Guard the ``dc`` edition tag added in bf1bd54.

    That commit added ``"dc"`` to ``_EDITION_TAGS`` and touched no test.
    Edition tags are elided only in the release-metadata run after the
    year, so a ``DC`` belonging to the title must survive -- the exact
    regression an untested tag addition risks.
    """

    def test_edition_tags_after_the_year_are_elided(self) -> None:
        cases = {
            "Movie.2019.DC.720p.BluRay.x264-GRP": "Movie (2019)",
            "Movie.2019.Directors.Cut.720p.BluRay-GRP": "Movie (2019)",
            "Movie.2019.Extended.720p.BluRay-GRP": "Movie (2019)",
            "Movie 2019 DC 1080p": "Movie (2019)",
            "Movie.2019.DC": "Movie (2019)",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(cleanup_title(value), expected)

    def test_dc_inside_the_title_is_preserved(self) -> None:
        cases = {
            "DC.Example.League.2022.1080p.BluRay-RELGROUP": (
                "DC Example League (2022)"
            ),
            "Example.Capital.DC.2019.1080p": "Example Capital DC (2019)",
            "Example.Hero.DC.2013.1080p": "Example Hero DC (2013)",
            "DC.2019.1080p": "DC (2019)",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(cleanup_title(value), expected)


class ClassifyMediaTests(unittest.TestCase):
    def test_classifies_each_media_kind(self) -> None:
        cases = {
            "a.mkv": MediaKind.VIDEO,
            "a.mp4": MediaKind.VIDEO,
            "a.srt": MediaKind.SUBTITLE,
            "a.sup": MediaKind.SUBTITLE,
            "a.flac": MediaKind.AUDIO,
            "a.mp3": MediaKind.AUDIO,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertIs(classify_media(name), expected)

    def test_extension_matching_ignores_case(self) -> None:
        self.assertIs(classify_media("a.MKV"), MediaKind.VIDEO)
        self.assertIs(classify_media("a.SrT"), MediaKind.SUBTITLE)

    def test_unknown_and_missing_extensions_are_unclassified(self) -> None:
        for name in ("a.txt", "a.nfo", "noextension", "a."):
            with self.subTest(name=name):
                self.assertIsNone(classify_media(name))

    def test_accepts_a_path_and_uses_only_the_name(self) -> None:
        self.assertIs(classify_media(Path("dir/b.mp4")), MediaKind.VIDEO)
        self.assertIs(
            classify_media(Path("/abs/dir.mkv/b.srt")),
            MediaKind.SUBTITLE,
        )


class ParseMovieEditionTests(unittest.TestCase):
    def test_reads_the_edition_a_release_names(self) -> None:
        cases = {
            "Film.2011.Directors.Cut.1080p.BluRay.x264-GROUP": (
                "Director's Cut"
            ),
            "Film.2011.DC.1080p": "Director's Cut",
            "Film.2011.Extended.Edition.1080p": "Extended",
            "Film.2011.Theatrical.Cut.720p": "Theatrical Cut",
            "Film.2011.UNRATED.1080p": "Unrated",
            "Film.2011.REMASTERED.1080p": "Remastered",
            "Film.2011.Special.Edition.1080p": "Special Edition",
            "Film.2011.Criterion.1080p": "Criterion",
            # Order within the release metadata is not fixed.
            "Film.2011.1080p.BluRay.Directors.Cut-GROUP": "Director's Cut",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_movie_edition(value), expected)

    def test_spellings_of_one_edition_agree(self) -> None:
        self.assertEqual(
            parse_movie_edition("Film.2011.DC.1080p"),
            parse_movie_edition("Film.2011.Directors.Cut.1080p"),
        )

    def test_uploader_detail_is_not_an_edition(self) -> None:
        # The user-facing distinction: these describe the upload, not the
        # film, so they must never reach a filename.
        for value in (
            "Film.2011.REPACK.1080p",
            "Film.2011.PROPER.1080p",
            "Film.2011.PROPER.REMUX.1080p",
            "Film.2011.RARBG.1080p",
            "Film.2011.UPSCALE.1080p",
            "Film.2011.LIMITED.1080p",
            "Film.2011.1080p.BluRay.x264-GROUP",
        ):
            with self.subTest(value=value):
                self.assertIsNone(parse_movie_edition(value))

    def test_an_edition_word_in_the_title_is_not_an_edition(self) -> None:
        # Scanning starts after the year for exactly this reason.
        for value in (
            "Extended.Family.2011.1080p",
            "Extended Family",
            "Uncut.Invented.Title.2011.1080p",
            "",
        ):
            with self.subTest(value=value):
                self.assertIsNone(parse_movie_edition(value))

    def test_reads_back_a_label_it_already_wrote(self) -> None:
        # Regression: the edition lives inside the version label once
        # written, so stripping the label before scanning lost it and a
        # second run demoted the file to no edition at all.
        cases = {
            "Film (2011) - Director's Cut 1080p 2.0ch": "Director's Cut",
            "Film (2011) - Theatrical Cut 1080p 2.0ch": "Theatrical Cut",
            "Film (2011) - Unrated 720p": "Unrated",
            "Film (2011) - Special Edition 2160p 7.1ch+": "Special Edition",
            "Film (2011) - 1080p 2.0ch": None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_movie_edition(value), expected)


class StripVersionLabelTests(unittest.TestCase):
    def test_removes_a_trailing_version_label(self) -> None:
        cases = {
            "Movie (2020) - 1080p 5.1ch": "Movie (2020)",
            "Movie (2020) - 1080p 5.1ch+": "Movie (2020)",
            "Movie (2020) - 720p": "Movie (2020)",
            "Movie (2020) - 2160p 7.1.4ch": "Movie (2020)",
            # An edition may lead the technical part.
            "Movie (2020) - Director's Cut 1080p 5.1ch": "Movie (2020)",
            "Movie (2020) - Unrated 720p": "Movie (2020)",
            "Movie (2020) - Special Edition 2160p 7.1.4ch": "Movie (2020)",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(strip_version_label(value), expected)

    def test_leaves_unlabeled_titles_untouched(self) -> None:
        for value in (
            "Movie (2020)",
            "Movie",
            "Show S01E02 - Title",
            # An edition with no resolution is a title, not a label this
            # tool wrote, so it stays.
            "Movie (2020) - Director's Cut",
        ):
            with self.subTest(value=value):
                self.assertEqual(strip_version_label(value), value)


class OrganizationTitleTests(unittest.TestCase):
    def test_strips_the_version_label_when_requested(self) -> None:
        name = "Movie (2020) - 1080p 5.1ch.mkv"

        self.assertEqual(
            organization_title(name, strip_version=True),
            "Movie (2020)",
        )
        self.assertEqual(
            organization_title(name, strip_version=False),
            "Movie (2020) - 1080p 5.1ch",
        )

    def test_drops_subtitle_language_suffixes(self) -> None:
        self.assertEqual(
            organization_title("Movie (2020).en.srt", strip_version=True),
            "Movie (2020)",
        )
        self.assertEqual(
            organization_title(
                "Movie (2020).en.forced.srt",
                strip_version=True,
            ),
            "Movie (2020)",
        )


class IterOrganizableVideosTests(unittest.TestCase):
    """``iter_organizable_videos`` stats each path, so files must exist."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def create(self, *names: str) -> list[Path]:
        paths = []
        for name in names:
            path = self.root / name
            path.write_bytes(b"data")
            paths.append(path)
        return paths

    def test_yields_only_videos_and_preserves_order(self) -> None:
        sources = self.create(
            "Movie (2020).mkv",
            "Movie (2020).en.srt",
            "Movie (2020).flac",
            "notes.txt",
            "Other (2021).mp4",
        )

        self.assertEqual(
            list(iter_organizable_videos(sources)),
            [self.root / "Movie (2020).mkv", self.root / "Other (2021).mp4"],
        )

    def test_skips_hidden_files(self) -> None:
        sources = self.create(".hidden (2020).mkv", "Movie (2020).mkv")

        self.assertEqual(
            list(iter_organizable_videos(sources)),
            [self.root / "Movie (2020).mkv"],
        )

    def test_skips_extras(self) -> None:
        sources = self.create(
            "Movie (2020).mkv",
            "Movie (2020) trailer.mkv",
        )

        self.assertEqual(
            list(iter_organizable_videos(sources)),
            [self.root / "Movie (2020).mkv"],
        )

    def test_skips_directories_and_missing_paths(self) -> None:
        (self.root / "Season 1.mkv").mkdir()
        sources = [
            self.root / "Season 1.mkv",
            self.root / "absent (2020).mkv",
        ]

        self.assertEqual(list(iter_organizable_videos(sources)), [])

    def test_returns_an_iterator_not_a_list(self) -> None:
        result = iter_organizable_videos(self.create("a.mkv"))

        self.assertIs(iter(result), result)

    def test_accepts_an_empty_sequence(self) -> None:
        self.assertEqual(list(iter_organizable_videos([])), [])


class SeasonDirectoryTests(unittest.TestCase):
    def test_recognizes_season_directory_spellings(self) -> None:
        cases = {
            "Season 1": 1,
            "season 02": 2,
            "S3": 3,
            "s 4": 4,
            "Series 5": 5,
            "Specials": 0,
        }
        for name, number in cases.items():
            with self.subTest(name=name):
                self.assertTrue(is_season_directory(name))
                self.assertEqual(season_directory_number(name), number)

    def test_rejects_other_directory_names(self) -> None:
        for name in ("Extras", "Season", "Featurettes", "Show (2020)", ""):
            with self.subTest(name=name):
                self.assertFalse(is_season_directory(name))
                self.assertIsNone(season_directory_number(name))


class PrintRenamePlanTests(unittest.TestCase):
    """Cover both preview branches of ``print_rename_plan``.

    The only prior assertion anywhere counted the header line, so the
    organizer-aware branch and the directory previews were unverified.
    """

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def render(
        self,
        plan: RenamePlan,
        organizer: FolderOrganizer | None,
    ) -> list[str]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            print_rename_plan(plan, organizer, self.root)
        return stdout.getvalue().splitlines()

    def operation(self, source: str, destination: str) -> RenameOperation:
        return RenameOperation(
            source=self.root / source,
            destination=self.root / destination,
        )

    def test_without_an_organizer_prints_bare_file_names(self) -> None:
        plan = RenamePlan(
            operations=(self.operation("old.mkv", "Movie (2020).mkv"),),
            errors=(),
            directory_operations=(),
        )

        lines = self.render(plan, None)

        self.assertEqual(
            lines,
            ["Planned renames:", "  old.mkv -> Movie (2020).mkv"],
        )

    def test_with_an_organizer_prints_paths_relative_to_root(self) -> None:
        plan = RenamePlan(
            operations=(
                self.operation(
                    "old.mkv",
                    "Movie (2020)/Movie (2020).mkv",
                ),
            ),
            errors=(),
            directory_operations=(),
        )

        lines = self.render(plan, FolderOrganizer(self.root))

        self.assertEqual(lines[0], "Planned renames:")
        self.assertEqual(
            lines[1],
            "  old.mkv -> Movie (2020)/Movie (2020).mkv",
        )

    def test_directory_operations_are_listed_before_files(self) -> None:
        plan = RenamePlan(
            operations=(
                self.operation(
                    "Show/S01E01.mkv",
                    "Show (2020)/S01E01.mkv",
                ),
            ),
            errors=(),
            directory_operations=(
                self.operation("Show", "Show (2020)"),
            ),
        )

        lines = self.render(plan, FolderOrganizer(self.root))

        self.assertEqual(len(lines), 3)
        # preview_directory marks directories with a trailing slash.
        self.assertEqual(lines[1], "  Show/ -> Show (2020)/")
        self.assertIn("S01E01.mkv", lines[2])

    def test_an_empty_plan_prints_only_the_header(self) -> None:
        plan = RenamePlan(operations=(), errors=(), directory_operations=())

        self.assertEqual(self.render(plan, None), ["Planned renames:"])


if __name__ == "__main__":
    unittest.main()
