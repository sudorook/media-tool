# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for Jellyfin-style TV show folder organization."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from media_tool.naming import (
    InvalidFilenameError,
    TitleMetadata,
    build_rename_plan,
)
from media_tool.organization import is_season_directory
from media_tool.tvshow import TvshowOrganizer
from tests.support import needs_literal_names


class DestinationTests(unittest.TestCase):
    def test_builds_show_and_season_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = TvshowOrganizer(root)
            source = root / "Show.S01E02.mkv"

            destination = organizer.destination(
                source,
                "Show (2020) S01E02 - Title.mkv",
            ).path

            self.assertEqual(
                destination,
                root
                / "Show (2020)"
                / "Season 01"
                / "Show (2020) S01E02 - Title.mkv",
            )

    def test_uses_season_00_for_season_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = TvshowOrganizer(root)

            destination = organizer.destination(
                root / "Show.S00E01.mkv",
                "Show S00E01 - Special.mkv",
            ).path

            self.assertTrue(is_season_directory("Specials"))
            self.assertTrue(is_season_directory("specials"))
            self.assertEqual(destination.parent, root / "Show" / "Season 00")

    def test_specials_directory_inherits_show_title_for_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Mystery (1969)"
            specials = root / "Specials"
            specials.mkdir(parents=True)
            source = specials / "S00E01 Pilot.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tvdb", "90008")

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {"Example Mystery (1969) S00E01 Pilot"},
            )
            canonical = parent / "Example Mystery (1969) [tvdbid-90008]"
            self.assertEqual(
                plan.operations[0].destination,
                canonical
                / "Season 00"
                / "Example Mystery (1969) S00E01 Pilot.mkv",
            )

    def test_explicit_special_episode_with_extra_title_word_is_looked_up(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Mystery (1969)"
            specials = root / "Specials"
            specials.mkdir(parents=True)
            source = (
                specials
                / "Example Mystery - S00E04 - Example Interview.mkv"
            )
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(
                    "Example Mystery (1969) S00E04 - Example Interview",
                    "tvdb",
                    "90008",
                )

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {"Example Mystery S00E04 - Example Interview"},
            )
            self.assertEqual(len(plan.operations), 1)
            canonical = parent / "Example Mystery (1969) [tvdbid-90008]"
            self.assertEqual(
                plan.operations[0].destination,
                canonical
                / "Season 00"
                / "Example Mystery (1969) S00E04 - Example Interview.mkv",
            )

    def test_series_directory_inherits_show_title_for_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Minister"
            season = root / "Series 1"
            season.mkdir(parents=True)
            source = season / "S01E01 - Open Example.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tvdb", "90009")

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {"Example Minister S01E01 - Open Example"},
            )
            self.assertEqual(
                plan.operations[0].destination,
                parent
                / "Example Minister [tvdbid-90009]"
                / "Season 01"
                / "Example Minister S01E01 - Open Example.mkv",
            )

    def test_root_part_names_inherit_show_title_for_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Example Explorer (1982)"
            root.mkdir()
            sources = tuple(
                root / f"Example Explorer (1982) Part {part}.mkv"
                for part in (1, 2, 3)
            )
            for source in sources:
                source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tvdb", "90010")

            organizer.analyze(sources, title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {
                    "Example Explorer (1982) S01E01",
                    "Example Explorer (1982) S01E02",
                    "Example Explorer (1982) S01E03",
                },
            )
            canonical = parent / "Example Explorer (1982) [tvdbid-90010]"
            destinations = {
                operation.source.name: operation.destination
                for operation in plan.operations
            }
            for part, source in enumerate(sources, start=1):
                expected_name = f"Example Explorer (1982) S01E0{part}.mkv"
                self.assertEqual(
                    destinations[source.name],
                    canonical / "Season 01" / expected_name,
                )

    @needs_literal_names
    def test_root_episodes_inherit_show_title_for_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            show_name = "Example Family: Life's Still Example (2026)"
            root = parent / show_name
            root.mkdir()
            source = root / "S01E01.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tvdb", "888")

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {f"{show_name} S01E01"},
            )
            canonical = parent / f"{show_name} [tvdbid-888]"
            self.assertEqual(
                plan.operations[0].destination,
                canonical / "Season 01" / f"{show_name} S01E01.mkv",
            )

    def test_episode_separator_is_normalized_before_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            show_name = "Example Family (2000)"
            root = parent / show_name
            season = root / "Season 01"
            season.mkdir(parents=True)
            source = season / f"{show_name} - S01E01 - Pilot.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tvdb", "999")

            organizer.analyze((source,), title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {f"{show_name} S01E01 - Pilot"},
            )
            canonical = parent / f"{show_name} [tvdbid-999]"
            self.assertEqual(
                plan.operations[0].destination,
                canonical / "Season 01" / f"{show_name} S01E01 - Pilot.mkv",
            )

    def test_moves_subtitles_and_audio_with_the_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            organizer = TvshowOrganizer(root)
            source = root / "Show.S01E02.mkv"

            subtitle = organizer.destination(
                source,
                "Show (2020) S01E02 - Title.en.srt",
            ).path
            audio = organizer.destination(
                source,
                "Show (2020) S01E02 - Title.en.flac",
            ).path

            self.assertEqual(subtitle.parent, audio.parent)
            self.assertEqual(
                subtitle.parent,
                root / "Show (2020)" / "Season 01",
            )

    def test_language_only_subtitles_follow_unique_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episode = root / "Example Anthology 1"
            subs = episode / "Subs"
            subs.mkdir(parents=True)
            video = (
                episode
                / (
                    "Example Anthology.01.(Complete-Multisubs)"
                    ".1080p.BRRip.x264-RELGROUP.mp4"
                )
            )
            video.write_bytes(b"video")
            (episode / "Sample 1.mp4").write_bytes(b"sample")
            languages = {
                "ENG": "en",
                "FRE": "fr",
                "GRE": "el",
                "ITA": "it",
                "POR": "pt",
                "SPA": "es",
            }
            for code in languages:
                (subs / f"{code}.srt").write_bytes(b"subtitle")
            sources = tuple(
                sorted(path for path in root.rglob("*") if path.is_file())
            )
            organizer = TvshowOrganizer(root)
            def title_lookup(title: str) -> TitleMetadata:
                return TitleMetadata(
                    "Example Anthology (1988) S01E01",
                    "tvdb",
                    "42",
                )

            organizer.analyze(sources, title_lookup=title_lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
                title_lookup=title_lookup,
            )

            self.assertFalse(plan.errors)
            destinations = {
                operation.source.name: operation.destination
                for operation in plan.operations
            }
            show_root = root / "Example Anthology (1988) [tvdbid-42]"
            for code, language in languages.items():
                self.assertEqual(
                    destinations[f"{code}.srt"],
                    show_root
                    / "Season 01"
                    / f"Example Anthology (1988) S01E01.{language}.srt",
                )

    def test_language_only_vobsub_pair_follows_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            (subs / "ENG.sub").write_bytes(b"subtitle")
            (subs / "ENG.idx").write_bytes(b"index")
            sources = (video, subs / "ENG.sub", subs / "ENG.idx")
            organizer = TvshowOrganizer(root)

            organizer.analyze(sources)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(
                {
                    operation.destination.name
                    for operation in plan.operations
                    if operation.source.suffix in {".sub", ".idx"}
                },
                {"Show S01E01.en.sub", "Show S01E01.en.idx"},
            )

    def test_rejects_ambiguous_language_only_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            videos = (root / "Show.S01E01.mkv", root / "Show.S01E02.mkv")
            for video in videos:
                video.write_bytes(b"video")
            subtitle = subs / "ENG.srt"
            subtitle.write_bytes(b"subtitle")
            sources = (*videos, subtitle)
            organizer = TvshowOrganizer(root)

            organizer.analyze(sources)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
            )

            self.assertTrue(
                any(
                    "has no unique sibling video for a language-only subtitle"
                    in error
                    for error in plan.errors
                ),
                plan.errors,
            )

    def test_reuses_show_root_without_duplicate_year(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            show_root = root / "Show"
            show_root.mkdir()
            source = show_root / "Show.S01E01.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(show_root)
            organizer.analyze((source,))

            destination = organizer.destination(
                source,
                "Show (2020) S01E01.mkv",
            ).path

            self.assertEqual(
                destination,
                root / "Show (2020)" / "Season 01" / "Show (2020) S01E01.mkv",
            )

    def test_reuses_show_parent_from_season_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            season_root = root / "Show (2020)" / "Season 01"
            season_root.mkdir(parents=True)
            source = season_root / "Show.S02E01.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(season_root)
            organizer.analyze((source,))

            destination = organizer.destination(
                source,
                "Show (2020) S02E01.mkv",
            ).path

            self.assertEqual(
                destination,
                root / "Show (2020)" / "Season 02" / "Show (2020) S02E01.mkv",
            )

    def test_reuses_show_parent_from_year_season_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            season_root = parent / "Example Documentary" / "S2026"
            season_root.mkdir(parents=True)
            source = season_root / "S2026E09 Example Episode.mkv"
            source.write_bytes(b"video")
            organizer = TvshowOrganizer(season_root)

            self.assertTrue(is_season_directory("S2026"))
            organizer.analyze((source,))
            plan = build_rename_plan(
                season_root,
                is_tv=True,
                sources=(source,),
                destination_builder=organizer.destination,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors)
            self.assertEqual(organizer.root_source, parent / "Example Documentary")
            self.assertEqual(
                plan.operations[0].destination,
                parent
                / "Example Documentary"
                / "Season 2026"
                / "Example Documentary S2026E09 Example Episode.mkv",
            )

    def test_generic_episode_directories_inherit_show_and_season(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / (
                "Example.Mystery.1969."
                "(TV Series - Horror - S. 03).720p.BRRip.x264-RELGROUP"
            )
            season = root / "season 3"
            sources: list[Path] = []
            for episode in (1, 2):
                episode_dir = season / f"Episode {episode:02d}"
                episode_dir.mkdir(parents=True)
                video = episode_dir / f"Episode {episode:02d}.mkv"
                video.write_bytes(b"video")
                english = episode_dir / f"{episode:02d} ENG.srt"
                portuguese = episode_dir / f"{episode:02d} POR.srt"
                english.write_bytes(b"subtitle")
                portuguese.write_bytes(b"subtitle")
                sources.extend((video, english, portuguese))
            organizer = TvshowOrganizer(root)
            queries: list[str] = []

            def lookup(title: str) -> TitleMetadata:
                queries.append(title)
                return TitleMetadata(title, "tmdb", "123")

            organizer.analyze(sources, title_lookup=lookup)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
                title_lookup=lookup,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                set(queries),
                {
                    "Example Mystery (1969) S03E01",
                    "Example Mystery (1969) S03E02",
                },
            )
            canonical = parent / "Example Mystery (1969) [tmdbid-123]"
            destinations = {
                operation.source: operation.destination
                for operation in plan.operations
            }
            self.assertEqual(len(destinations), 6)
            for episode in (1, 2):
                episode_dir = season / f"Episode {episode:02d}"
                episode_name = f"Example Mystery (1969) S03E{episode:02d}"
                expected = {
                    episode_dir / f"Episode {episode:02d}.mkv": (
                        f"{episode_name}.mkv"
                    ),
                    episode_dir / f"{episode:02d} ENG.srt": (
                        f"{episode_name}.en.srt"
                    ),
                    episode_dir / f"{episode:02d} POR.srt": (
                        f"{episode_name}.pt.srt"
                    ),
                }
                for source, filename in expected.items():
                    self.assertEqual(
                        destinations[source],
                        canonical / "Season 03" / filename,
                    )

    def test_release_root_season_hint_is_not_inferred(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / (
                "Example.Mystery.1969."
                "(TV Series - Horror - S. 03).720p.BRRip.x264-RELGROUP"
            )
            episode = root / "Episode 01"
            episode.mkdir(parents=True)
            video = episode / "Episode 01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(root)

            self.assertIsNone(organizer.episode_context(video).season)

    def test_rejects_titles_without_episode_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            organizer = TvshowOrganizer(Path(directory))

            with self.assertRaisesRegex(
                InvalidFilenameError,
                "no supported SxxEyy",
            ):
                organizer.destination(
                    Path(directory) / "Show.mkv",
                    "Show.mkv",
                )

    def test_rejects_symlinked_destination_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "outside"
            target.mkdir()
            (root / "Show").symlink_to(target, target_is_directory=True)
            organizer = TvshowOrganizer(root)

            with self.assertRaisesRegex(InvalidFilenameError, "symlink"):
                organizer.destination(
                    root / "Show.S01E01.mkv",
                    "Show S01E01.mkv",
                )



    def test_adds_tvdb_id_and_canonicalizes_show_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            organizer.analyze((video,))
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
                title_lookup=lambda title: TitleMetadata(
                    "Show (2020) S01E01",
                    "tvdb",
                    "123",
                ),
            )

            self.assertFalse(plan.errors)
            canonical = parent / "Show (2020) [tvdbid-123]"
            self.assertEqual(
                plan.directory_operations[0].destination,
                canonical,
            )

            organizer.execute(plan)

            self.assertFalse(root.exists())
            self.assertEqual(
                (canonical / "Season 01" / "Show (2020) S01E01.mkv").read_bytes(),
                b"video",
            )

    def test_offline_show_root_id_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show (2020) [tvdbid=123]"
            season = root / "Season 01"
            season.mkdir(parents=True)
            video = season / "Show S01E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            organizer.analyze((video,))

            destination = organizer.destination(
                video,
                "Show S01E01.mkv",
            )

            self.assertEqual(destination.path, video)
            self.assertEqual(destination.directory_operations, ())

    def test_library_root_reuses_existing_tagged_show_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            show = library / "Show (2020) [tvdbid-123]"
            season = show / "Season 01"
            season.mkdir(parents=True)
            video = season / "Show.2020.S01E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(library)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata(title)

            organizer.analyze((video,), title_lookup=lookup)
            plan = build_rename_plan(
                library,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                plan.operations[0].destination,
                show / "Season 01" / "Show (2020) S01E01.mkv",
            )

    def test_library_root_reuses_each_tagged_show_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            shows = {
                "First Show (2020) [tvdbid-111]": "First.Show.2020.S01E01.mkv",
                "Second Show (2021) [tvdbid-222]": (
                    "Second.Show.2021.S01E01.mkv"
                ),
            }
            sources: list[Path] = []
            for show_name, filename in shows.items():
                season = library / show_name / "Season 01"
                season.mkdir(parents=True)
                source = season / filename
                source.write_bytes(b"video")
                sources.append(source)
            organizer = TvshowOrganizer(library)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata(title)

            organizer.analyze(sources, title_lookup=lookup)
            plan = build_rename_plan(
                library,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors, plan.errors)
            destinations = {
                operation.source: operation.destination
                for operation in plan.operations
            }
            self.assertEqual(
                set(destinations),
                set(sources),
            )
            self.assertEqual(
                {
                    destination.parent
                    for destination in destinations.values()
                },
                {
                    library / "First Show (2020) [tvdbid-111]" / "Season 01",
                    library / "Second Show (2021) [tvdbid-222]" / "Season 01",
                },
            )

    def test_library_root_rejects_collision_in_existing_show_folder(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            show = library / "Show (2020) [tvdbid-123]"
            season = show / "Season 01"
            season.mkdir(parents=True)
            video = season / "Show.2020.S01E02.mkv"
            video.write_bytes(b"video")
            destination = season / "Show (2020) S01E02.mkv"
            destination.write_bytes(b"existing")
            organizer = TvshowOrganizer(library)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata(title)

            organizer.analyze((video,), title_lookup=lookup)
            plan = build_rename_plan(
                library,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertTrue(plan.errors)
            self.assertEqual(video.read_bytes(), b"video")
            self.assertEqual(destination.read_bytes(), b"existing")

    def test_season_root_reuses_existing_tagged_show_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            show = parent / "Show (2020) [tvdbid-123]"
            season = show / "Season 01"
            season.mkdir(parents=True)
            video = season / "Show.2020.S02E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(season)
            def lookup(title: str) -> TitleMetadata:
                return TitleMetadata(title)

            organizer.analyze((video,), title_lookup=lookup)
            plan = build_rename_plan(
                season,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
                title_lookup=lookup,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(plan.directory_operations, ())
            self.assertEqual(
                plan.operations[0].destination,
                show / "Season 02" / "Show (2020) S02E01.mkv",
            )

    def test_root_rename_failure_changes_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "Show"
            root.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            organizer.analyze((video,))
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
                title_lookup=lambda title: TitleMetadata(
                    "Show (2020) S01E01",
                    "tvdb",
                    "123",
                ),
            )
            (parent / "Show (2020) [tvdbid-123]").mkdir()

            from media_tool.naming import RenameExecutionError

            with self.assertRaises(RenameExecutionError):
                organizer.execute(plan)

            self.assertEqual(video.read_bytes(), b"video")

class ExecutionTests(unittest.TestCase):
    def test_moves_files_and_removes_emptied_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "Old"
            old.mkdir()
            video = old / "Show.S01E01.mkv"
            subtitle = old / "Show.S01E01.en.srt"
            video.write_bytes(b"video")
            subtitle.write_bytes(b"subtitle")
            organizer = TvshowOrganizer(root)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video, subtitle),
                destination_builder=organizer.destination,
            )

            completed = organizer.execute(plan)

            self.assertEqual(len(completed), 2)
            self.assertFalse(old.exists())
            season = root / "Show" / "Season 01"
            self.assertEqual(
                (season / "Show S01E01.mkv").read_bytes(),
                b"video",
            )
            self.assertEqual(
                (season / "Show S01E01.en.srt").read_bytes(),
                b"subtitle",
            )

    def test_preserves_nonempty_source_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "Old"
            old.mkdir()
            video = old / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            (old / "info.txt").write_text("notes", encoding="utf-8")
            organizer = TvshowOrganizer(root)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
            )

            organizer.execute(plan)

            self.assertTrue(old.is_dir())
            self.assertEqual(
                (old / "info.txt").read_text(encoding="utf-8"),
                "notes",
            )

    def test_never_removes_target_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            organizer = TvshowOrganizer(root)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
            )

            organizer.execute(plan)

            self.assertTrue(root.is_dir())
            self.assertTrue((root / "Show" / "Season 01").is_dir())

    def test_rejects_existing_destination_before_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"video")
            destination = root / "Show" / "Season 01" / "Show S01E01.mkv"
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"existing")
            organizer = TvshowOrganizer(root)

            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=(video,),
                destination_builder=organizer.destination,
            )

            self.assertTrue(plan.errors)
            self.assertEqual(video.read_bytes(), b"video")
            self.assertEqual(destination.read_bytes(), b"existing")


class SeasonFolderTests(unittest.TestCase):
    """Season folders follow Jellyfin's documented ``Season NN`` form."""

    def destination_parent(self, root: Path, filename: str) -> Path:
        return (
            TvshowOrganizer(root)
            .destination(root / filename, filename)
            .path.parent
        )

    def test_numbered_seasons_are_padded(self) -> None:
        cases = {
            "Show S00E01.mkv": "Season 00",
            "Show S01E01.mkv": "Season 01",
            "Show S09E01.mkv": "Season 09",
            "Show S10E01.mkv": "Season 10",
            "Show S99E01.mkv": "Season 99",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for filename, season in cases.items():
                with self.subTest(filename=filename):
                    self.assertEqual(
                        self.destination_parent(root, filename),
                        root / "Show" / season,
                    )

    def test_year_numbered_seasons_keep_the_year(self) -> None:
        cases = {
            "Show S1999E01.mkv": "Season 1999",
            "Show S2026E14 - Episode Title.mkv": "Season 2026",
            "Show S00E03.mkv": "Season 00",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for filename, season in cases.items():
                with self.subTest(filename=filename):
                    self.assertEqual(
                        self.destination_parent(root, filename),
                        root / "Show" / season,
                    )

    def test_unpadded_and_specials_folders_move_to_padded_ones(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            show = root / "Show"
            files = {
                show / "Specials" / "Show S00E01.mkv": "Season 00",
                show / "Season 1" / "Show S01E01.mkv": "Season 01",
                show / "Season 1" / "Show S01E01.en.srt": "Season 01",
                show / "Season 2" / "Show S02E01.mkv": "Season 02",
                show / "Season 10" / "Show S10E01.mkv": "Season 10",
                show / "Season 1999" / "Show S1999E01.mkv": "Season 1999",
            }
            for path in files:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(path.name, encoding="utf-8")
            organizer = TvshowOrganizer(root)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=tuple(files),
                destination_builder=organizer.destination,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(
                {operation.source: operation.destination
                 for operation in plan.operations},
                {
                    path: show / season / path.name
                    for path, season in files.items()
                    if path.parent.name != season
                },
            )

            organizer.execute(plan)

            for path, season in files.items():
                with self.subTest(path=path):
                    moved = show / season / path.name
                    self.assertEqual(
                        moved.read_text(encoding="utf-8"),
                        path.name,
                    )
            self.assertEqual(
                sorted(child.name for child in show.iterdir()),
                [
                    "Season 00",
                    "Season 01",
                    "Season 02",
                    "Season 10",
                    "Season 1999",
                ],
            )

    def test_padded_layout_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            show = root / "Show"
            sources = (
                show / "Season 00" / "Show S00E01.mkv",
                show / "Season 01" / "Show S01E01.mkv",
                show / "Season 01" / "Show S01E01.en.srt",
                show / "Season 12" / "Show S12E01.mkv",
                show / "Season 2026" / "Show S2026E14.mkv",
            )
            for path in sources:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"data")
            organizer = TvshowOrganizer(root)
            plan = build_rename_plan(
                root,
                is_tv=True,
                sources=sources,
                destination_builder=organizer.destination,
                context_fallback=organizer.episode_context,
            )

            self.assertFalse(plan.errors, plan.errors)
            self.assertEqual(plan.operations, ())


if __name__ == "__main__":
    unittest.main()
