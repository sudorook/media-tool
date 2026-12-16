# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for shared folder-organization helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool.naming import (
    InvalidFilenameError,
    RenameExecutionError,
    RenameOperation,
    RenamePlan,
    TitleMetadata,
)
from media_tool.organization import (
    FolderOrganizer,
    existing_identity_directory,
    existing_provider_tag,
    folder_name,
    is_season_directory,
    organization_folder,
    provider_tag,
    season_directory_number,
    season_folder_name,
    strip_provider_tags,
    title_matches_directory,
    validate_destination_parent,
)


class ProviderTagTests(unittest.TestCase):
    def test_builds_supported_provider_tags(self) -> None:
        self.assertEqual(
            provider_tag(TitleMetadata("Show", "tmdb", "90011")),
            "[tmdbid-90011]",
        )
        self.assertEqual(
            provider_tag(TitleMetadata("Show", "tvdb-extended", "42")),
            "[tvdbid-42]",
        )

    def test_rejects_unsafe_provider_identifiers(self) -> None:
        for identifier in ("", "  ", "../escape", "id with space"):
            with self.subTest(identifier=identifier):
                with self.assertRaisesRegex(
                    InvalidFilenameError,
                    "unsafe identifier",
                ):
                    provider_tag(
                        TitleMetadata("Show", "tmdb", identifier)
                    )

    def test_ignores_missing_or_unsupported_provider_metadata(self) -> None:
        self.assertIsNone(provider_tag(None))
        self.assertIsNone(provider_tag(TitleMetadata("Show")))
        self.assertIsNone(provider_tag(TitleMetadata("Show", "imdb", "tt1")))


class ExistingTagTests(unittest.TestCase):
    def test_returns_first_existing_tag_and_strips_all(self) -> None:
        name = "Show (2020) [tmdbid-1] [tvdbid-2]"

        self.assertEqual(existing_provider_tag(name), "[tmdbid-1]")
        self.assertEqual(strip_provider_tags(name), "Show (2020)")
        self.assertIsNone(existing_provider_tag("Show (2020)"))


class FolderNameTests(unittest.TestCase):
    def test_metadata_tag_takes_precedence_over_existing_tag(self) -> None:
        metadata = TitleMetadata("Resolved (2020)", "tmdb", "111")

        self.assertEqual(
            folder_name(
                "Resolved",
                2020,
                metadata=metadata,
                existing_name="Old (2019) [tvdbid-999]",
            ),
            "Resolved (2020) [tmdbid-111]",
        )

    def test_builds_names_with_and_without_year_or_tag(self) -> None:
        self.assertEqual(
            folder_name("Show", None, metadata=None),
            "Show",
        )
        self.assertEqual(
            folder_name("Show", 2020, metadata=None),
            "Show (2020)",
        )
        self.assertEqual(
            folder_name(
                "Show",
                2020,
                metadata=None,
                existing_name="Show [tvdbid=42]",
            ),
            "Show (2020) [tvdbid=42]",
        )

    def test_preserves_tagged_existing_folder_only_offline(self) -> None:
        self.assertEqual(
            organization_folder(
                "Show",
                2020,
                metadata=None,
                existing_name="Show (2019) [tvdbid=42]",
            ),
            "Show (2019) [tvdbid=42]",
        )
        self.assertEqual(
            organization_folder(
                "Show",
                2020,
                metadata=None,
                existing_name="Show (2019)",
            ),
            "Show (2020)",
        )
        self.assertEqual(
            organization_folder(
                "Show",
                2020,
                metadata=TitleMetadata("Show (2020)", "tmdb", "90011"),
                existing_name="Show (2019) [tvdbid=42]",
            ),
            "Show (2020) [tmdbid-90011]",
        )


class DirectoryIdentityTests(unittest.TestCase):
    def test_matches_years_and_numeric_tv_titles(self) -> None:
        self.assertTrue(
            title_matches_directory("Show (2020)", "Show", 2020, is_tv=False)
        )
        self.assertTrue(
            title_matches_directory("Show", "Show", 2020, is_tv=False)
        )
        self.assertFalse(
            title_matches_directory("Show (2019)", "Show", 2020, is_tv=False)
        )
        self.assertTrue(
            title_matches_directory(
                "The 500 (2014)",
                "The 500",
                2014,
                is_tv=True,
            )
        )

    def test_finds_matching_ancestor_below_target_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            source = (
                root
                / "Show (2020) [tvdbid=42]"
                / "Season 1"
                / "Show.2020.S01E01.mkv"
            )
            outside = Path(directory) / "outside" / "Other.mkv"

            self.assertEqual(
                existing_identity_directory(
                    root,
                    source,
                    "Show",
                    2020,
                    is_tv=True,
                ),
                "Show (2020) [tvdbid=42]",
            )
            self.assertIsNone(
                existing_identity_directory(
                    root,
                    outside,
                    "Other",
                    None,
                    is_tv=True,
                )
            )


class SeasonDirectoryTests(unittest.TestCase):
    def test_parses_supported_season_directory_names(self) -> None:
        cases = {
            "Season 1": 1,
            "season_02": 2,
            "S03": 3,
            "Series 4": 4,
            "S2026": 2026,
            "Specials": 0,
            "Season 00": 0,
            "Season 01": 1,
            "Season 10": 10,
            "Season 1999": 1999,
        }
        for name, number in cases.items():
            with self.subTest(name=name):
                self.assertTrue(is_season_directory(name))
                self.assertEqual(season_directory_number(name), number)

        for name in ("Season One", "Season", "Episode 1"):
            with self.subTest(name=name):
                self.assertFalse(is_season_directory(name))
                self.assertIsNone(season_directory_number(name))

    def test_season_folder_names_are_padded_to_two_digits(self) -> None:
        cases = {
            0: "Season 00",
            1: "Season 01",
            9: "Season 09",
            10: "Season 10",
            99: "Season 99",
            100: "Season 100",
            1999: "Season 1999",
            2026: "Season 2026",
        }
        for season, name in cases.items():
            with self.subTest(season=season):
                self.assertEqual(season_folder_name(season), name)

    def test_season_folder_names_parse_back_to_their_season(self) -> None:
        for season in (*range(100), 1969, 1999, 2000, 2026):
            with self.subTest(season=season):
                name = season_folder_name(season)
                self.assertTrue(is_season_directory(name))
                self.assertEqual(season_directory_number(name), season)

    def test_season_folder_names_sort_in_season_order(self) -> None:
        # Padding lets plain name sorting, as in file browsers, list
        # Season 02 before Season 10.
        seasons = list(range(100))
        names = [season_folder_name(season) for season in seasons]
        self.assertEqual(sorted(names), names)
        years = [1999, 2000, 2015, 2026]
        self.assertEqual(
            sorted(season_folder_name(year) for year in years),
            [season_folder_name(year) for year in years],
        )


class ExecutionSafetyTests(unittest.TestCase):
    def test_rejects_plan_with_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            organizer = FolderOrganizer(Path(directory))
            plan = RenamePlan(
                operations=(),
                errors=("invalid plan",),
            )

            with self.assertRaisesRegex(ValueError, "validation errors"):
                organizer.execute(plan)

    def test_interrupted_directory_rename_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Show"
            destination = root / "Show (2020)"
            source.mkdir()
            organizer = FolderOrganizer(source)
            plan = RenamePlan(
                operations=(),
                errors=(),
                directory_operations=(
                    RenameOperation(source=source, destination=destination),
                ),
            )

            with patch.object(
                Path,
                "rename",
                side_effect=KeyboardInterrupt,
            ):
                with self.assertRaises(RenameExecutionError) as context:
                    organizer.execute(plan)

            self.assertIn("interrupted", str(context.exception))


class FinalPathTests(unittest.TestCase):
    def test_rebases_paths_after_directory_rename(self) -> None:
        root = Path("/library")
        source = root / "Show"
        destination = root / "Show (2020)"
        operation = RenameOperation(source=source, destination=destination)
        plan = RenamePlan(
            operations=(),
            errors=(),
            directory_operations=(operation,),
        )
        organizer = FolderOrganizer(root)
        source_file = source / "Season 1" / "Show.S01E01.mkv"

        self.assertEqual(
            organizer.final_path(source_file, plan, {}),
            destination / "Season 1" / "Show.S01E01.mkv",
        )
        self.assertEqual(
            organizer.final_path(root / "notes.txt", plan, {}),
            root / "notes.txt",
        )

    def test_applies_post_rename_mapping_without_directory_operations(
        self,
    ) -> None:
        root = Path("/library")
        source = root / "Show.S01E01.mkv"
        destination = root / "Show S01E01.mkv"
        organizer = FolderOrganizer(root)
        plan = RenamePlan(operations=(), errors=())

        self.assertEqual(
            organizer.final_path(
                source,
                plan,
                {source: destination},
            ),
            destination,
        )


class DestinationParentTests(unittest.TestCase):
    def test_accepts_existing_directory_or_missing_chain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.mkdir(exist_ok=True)

            validate_destination_parent(root / "Missing" / "Season 1")

    def test_rejects_symlinked_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside"
            outside.mkdir()
            (root / "Show").symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(InvalidFilenameError, "symlink"):
                validate_destination_parent(root / "Show" / "Season 1")

    def test_rejects_non_directory_parent_chain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Show").write_text("not a directory", encoding="utf-8")

            with self.assertRaisesRegex(
                InvalidFilenameError,
                "not a directory",
            ):
                validate_destination_parent(root / "Show" / "Season 1")


if __name__ == "__main__":
    unittest.main()
