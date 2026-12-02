# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for Jellyfin-style movie folder organization."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from media_tool.movie import MovieOrganizer
from media_tool.naming import TitleMetadata, build_rename_plan


class MovieDestinationTests(unittest.TestCase):
    def test_builds_offline_movie_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = MovieOrganizer(root)

            destination = organizer.destination(
                root / "Movie.2020.mkv",
                "Movie (2020).mkv",
            ).path

            self.assertEqual(
                destination,
                root / "Movie (2020)" / "Movie (2020).mkv",
            )

    def test_adds_provider_id_from_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = MovieOrganizer(root)

            destination = organizer.destination(
                root / "Movie.2020.mkv",
                "Movie (2020).mkv",
                TitleMetadata("Movie (2020)", "tmdb", "90011"),
            ).path

            self.assertEqual(
                destination,
                root
                / "Movie (2020) [tmdbid-90011]"
                / "Movie (2020) [tmdbid-90011].mkv",
            )

    def test_preserves_existing_id_offline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Movie (2020) [tmdbid=90011]"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            organizer = MovieOrganizer(root)
            organizer.analyze((source,))

            destination = organizer.destination(
                source,
                "Movie (2020).mkv",
            )

            self.assertEqual(
                destination.path,
                root / "Movie (2020) [tmdbid=90011].mkv",
            )
            self.assertEqual(destination.directory_operations, ())

    def test_inherits_existing_id_offline_for_versions_and_companions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Ghost Story (1987) [tmdbid-90013]"
            root.mkdir()
            source = root / "Example.Ghost.Story.1987.mkv"
            source.write_bytes(b"video")
            organizer = MovieOrganizer(root)
            organizer.analyze((source,))

            video = organizer.destination(
                source,
                "Example Ghost Story (1987) - 1080p 2.0ch.mkv",
            ).path
            subtitle = organizer.destination(
                source,
                "Example Ghost Story (1987) - 1080p 2.0ch.en.srt",
            ).path

            self.assertEqual(
                video,
                root
                / "Example Ghost Story (1987) [tmdbid-90013] "
                "- 1080p 2.0ch.mkv",
            )
            self.assertEqual(
                subtitle,
                root
                / "Example Ghost Story (1987) [tmdbid-90013] "
                "- 1080p 2.0ch.en.srt",
            )

    def test_versioned_companions_share_provider_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = MovieOrganizer(root)
            metadata = TitleMetadata(
                "Example Ghost Story (1987)",
                "tmdb",
                "90013",
            )

            video = organizer.destination(
                root / "Example.Ghost.Story.1987.mkv",
                "Example Ghost Story (1987) - 1080p 2.0ch.mkv",
                metadata,
            ).path
            subtitle = organizer.destination(
                root / "Subs" / "ENG.srt",
                "Example Ghost Story (1987) - 1080p 2.0ch.en.srt",
                metadata,
            ).path

            self.assertEqual(video.parent, subtitle.parent)
            self.assertEqual(
                video.parent,
                root / "Example Ghost Story (1987) [tmdbid-90013]",
            )
            self.assertEqual(
                video.name,
                "Example Ghost Story (1987) [tmdbid-90013] "
                "- 1080p 2.0ch.mkv",
            )
            self.assertEqual(
                subtitle.name,
                "Example Ghost Story (1987) [tmdbid-90013] "
                "- 1080p 2.0ch.en.srt",
            )

    def test_library_tree_inherits_each_movie_parent_id_offline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()
            first_root = root / "First Movie (2020) [tmdbid-111]"
            second_root = root / "Second Movie (2021) [tmdbid-222]"
            first_root.mkdir()
            second_root.mkdir()
            first = first_root / "First.Movie.2020.mkv"
            second = second_root / "Second.Movie.2021.mkv"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            organizer = MovieOrganizer(root)
            organizer.analyze((first, second))

            first_video = organizer.destination(
                first,
                "First Movie (2020) - 1080p 2.0ch.mkv",
            ).path
            first_subtitle = organizer.destination(
                first_root / "Subs" / "ENG.srt",
                "First Movie (2020) - 1080p 2.0ch.en.srt",
            ).path
            second_video = organizer.destination(
                second,
                "Second Movie (2021) - 1080p 2.0ch.mkv",
            ).path

            self.assertEqual(
                first_video,
                first_root
                / "First Movie (2020) [tmdbid-111] - 1080p 2.0ch.mkv",
            )
            self.assertEqual(
                first_subtitle,
                first_root
                / "First Movie (2020) [tmdbid-111] "
                "- 1080p 2.0ch.en.srt",
            )
            self.assertEqual(
                second_video,
                second_root
                / "Second Movie (2021) [tmdbid-222] - 1080p 2.0ch.mkv",
            )

    def test_companions_share_movie_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = MovieOrganizer(root)
            source = root / "Movie.2020.mkv"

            subtitle = organizer.destination(
                source,
                "Movie (2020).en.srt",
            ).path
            audio = organizer.destination(
                source,
                "Movie (2020).en.flac",
            ).path

            self.assertEqual(subtitle.parent, audio.parent)
            self.assertEqual(subtitle.parent, root / "Movie (2020)")


class MovieRootTests(unittest.TestCase):
    def test_plain_file_gets_a_new_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            (root / "Other.2020.mkv").write_bytes(b"other")
            organizer = MovieOrganizer(root)
            organizer.analyze((source, root / "Other.2020.mkv"))

            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=organizer.destination,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                plan.operations[0].destination.parent,
                root / "Movie (2020)",
            )

    def test_matching_uploader_directory_is_canonicalized(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Movie.2020.1080p"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            subtitle = root / "Movie.2020.en.srt"
            notes = root / "notes.txt"
            source.write_bytes(b"video")
            subtitle.write_bytes(b"subtitle")
            notes.write_text("notes", encoding="utf-8")
            organizer = MovieOrganizer(root)
            organizer.analyze((source, subtitle))
            plan = build_rename_plan(
                root,
                sources=(source, subtitle),
                destination_builder=organizer.destination,
                title_lookup=lambda title: TitleMetadata(
                    "Official Movie (2020)",
                    "tmdb",
                    "90011",
                ),
            )

            self.assertFalse(plan.errors)
            canonical = parent / "Official Movie (2020) [tmdbid-90011]"
            self.assertEqual(len(plan.directory_operations), 1)
            self.assertEqual(plan.directory_operations[0].source, root)
            self.assertEqual(plan.directory_operations[0].destination, canonical)

            organizer.execute(plan)

            self.assertFalse(root.exists())
            self.assertEqual(
                (
                    canonical
                    / "Official Movie (2020) [tmdbid-90011].mkv"
                ).read_bytes(),
                b"video",
            )
            self.assertEqual(
                (
                    canonical
                    / "Official Movie (2020) [tmdbid-90011].en.srt"
                ).read_bytes(),
                b"subtitle",
            )
            self.assertEqual(
                (canonical / "notes.txt").read_text(encoding="utf-8"),
                "notes",
            )

    def test_resolved_identity_reuses_existing_movie_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Movie (2020)"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            organizer = MovieOrganizer(root)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata("Example Movie (2020)")

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                plan.operations[0].destination,
                root / "Example Movie (2020).mkv",
            )

    def test_resolved_identity_reuses_tagged_movie_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Movie (2020) [tmdbid-123]"
            root.mkdir()
            source = root / "Movie.2020.mkv"
            source.write_bytes(b"video")
            organizer = MovieOrganizer(root)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata(
                    "Example Movie (2020)",
                    "tmdb",
                    "123",
                )

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                plan.operations[0].destination,
                root / "Example Movie (2020) [tmdbid-123].mkv",
            )

    def test_multiple_movies_do_not_rename_common_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "First.2020.mkv"
            second = root / "Second.2021.mkv"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            organizer = MovieOrganizer(root)
            organizer.analyze((first, second))

            plan = build_rename_plan(
                root,
                sources=(first, second),
                destination_builder=organizer.destination,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                {
                    operation.destination.parent.name
                    for operation in plan.operations
                },
                {"First (2020)", "Second (2021)"},
            )

    def test_versions_of_one_movie_share_a_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Movie.2020.1080p.mkv"
            second = root / "Movie.2020.2160p.mkv"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            organizer = MovieOrganizer(root)
            organizer.analyze((first, second))

            plan = build_rename_plan(
                root,
                sources=(first, second),
                destination_builder=organizer.destination,
                labeler=lambda path: (
                    "1080p" if "1080p" in path.name else "2160p"
                ),
            )

            self.assertFalse(plan.errors)
            self.assertEqual(
                len(
                    {
                        operation.destination.parent
                        for operation in plan.operations
                    }
                ),
                1,
            )

    def test_youtube_cleanup_keeps_distinct_versions_separate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = (
                root / "Example Flight ｜ DRAMA ｜ PART ONE [ExAmPlE0004].mkv",
                root / "Example Flight ｜ DRAMA ｜ PART TWO [ExAmPlE0003].mkv",
                root / "Example Star ｜ WAR MOVIE ｜ FULL MOVIE [ExAmPlE0002].mkv",
                root
                / (
                    "Example Star ｜ WAR MOVIE ｜ ENGLISH DUBBING "
                    "[ExAmPlE0018].mkv"
                ),
            )
            for source in sources:
                source.write_bytes(b"video")
            organizer = MovieOrganizer(root)
            label = "1080p 2.0ch"

            plan = build_rename_plan(
                root,
                sources=sources,
                destination_builder=organizer.destination,
                labeler=lambda _path: label,
            )

            self.assertFalse(plan.errors, plan.errors)
            destinations = {
                operation.source.name: operation.destination
                for operation in plan.operations
            }
            self.assertEqual(
                destinations,
                {
                    sources[0].name: (
                        root
                        / "Example Flight, Part One"
                        / f"Example Flight, Part One - {label}.mkv"
                    ),
                    sources[1].name: (
                        root
                        / "Example Flight, Part Two"
                        / f"Example Flight, Part Two - {label}.mkv"
                    ),
                    sources[2].name: (
                        root / "Example Star" / f"Example Star - {label}.mkv"
                    ),
                    sources[3].name: (
                        root
                        / "Example Star - English Dubbing"
                        / f"Example Star - English Dubbing - {label}.mkv"
                    ),
                },
            )


if __name__ == "__main__":
    unittest.main()
