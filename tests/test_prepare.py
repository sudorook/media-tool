# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for non-recursive rename and prepare target resolution."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_tool.prepare import (
    PrepareError,
    resolve_media_target,
    resolve_prepare_target,
)


def write_files(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")


class CurrentDirectoryTests(unittest.TestCase):
    def test_default_target_uses_visible_directory_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Show.S01E01.mkv",
                "Show.S01E01.en.srt",
                "notes.txt",
                ".hidden.mkv",
                "nested/Other.S01E01.mkv",
                "nested/Other.S01E01.en.srt",
                ".hidden-dir/Hidden.S01E01.mkv",
            )

            with patch("media_tool.prepare.Path.cwd", return_value=root):
                target = resolve_media_target()

            self.assertEqual(target.root, root.resolve())
            self.assertEqual(
                [path.name for path in target.videos],
                ["Show.S01E01.mkv", "Other.S01E01.mkv"],
            )
            self.assertEqual(
                {path.name for path in target.sources},
                {
                    "Show.S01E01.mkv",
                    "Show.S01E01.en.srt",
                    "notes.txt",
                    "Other.S01E01.mkv",
                    "Other.S01E01.en.srt",
                },
            )

    def test_directory_target_is_recursive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            library = parent / "library"
            write_files(
                library,
                "Movie.2020.mkv",
                "Movie.2020.en.srt",
                "nested/Other.2020.mkv",
                "nested/Other.2020.en.srt",
                ".hidden/Hidden.2020.mkv",
            )

            target = resolve_media_target(library)

            self.assertEqual(target.root, library.resolve())
            self.assertEqual(
                {path.name for path in target.sources},
                {
                    "Movie.2020.mkv",
                    "Movie.2020.en.srt",
                    "Other.2020.mkv",
                    "Other.2020.en.srt",
                },
            )
            self.assertEqual(
                [path.name for path in target.videos],
                ["Movie.2020.mkv", "Other.2020.mkv"],
            )

    def test_recursive_tree_skips_symlinked_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "library"
            root.mkdir()
            outside = parent / "outside"
            outside.mkdir()
            real_video = outside / "Movie.mkv"
            real_video.write_bytes(b"")
            real_subtitle = outside / "Movie.en.srt"
            real_subtitle.write_bytes(b"")
            os.symlink(real_video, root / "Movie.mkv")
            os.symlink(real_subtitle, root / "Movie.en.srt")
            outside_subs = outside / "Subs"
            outside_subs.mkdir()
            (outside_subs / "ENG.srt").write_bytes(b"")
            os.symlink(outside_subs, root / "Subs")

            target = resolve_media_target(root)

            self.assertEqual(target.videos, ())
            self.assertEqual(target.sources, ())

    def test_recursive_tree_skips_extras_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Example.Film.1985.mkv",
                "info.txt",
                "sample.mkv",
                "Extras/Interview with Example Cinematographer.mkv",
                "Extras/How 'Example Film' Was Filmed.mkv",
                "eXtRaS/Nested Bonus Clip.mkv",
                "Featurettes/Featurette.mkv",
                "Behind.The.Scenes/Making Of.mkv",
                "Deleted-Scenes/Deleted Scene.mkv",
                "Interviews/Cast Interview.mkv",
                "Samples/clip.mov",
                "Trailers/Trailer.mkv",
            )

            target = resolve_media_target(root)

            self.assertEqual(
                target.videos,
                ((root / "Example.Film.1985.mkv").resolve(),),
            )
            self.assertEqual(
                {path.name for path in target.sources},
                {"Example.Film.1985.mkv", "info.txt", "sample.mkv"},
            )

    def test_multi_season_tree_selects_episodes_but_not_extras(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Sample.mkv",
                "Season 1/Example Series S01E01 Home.mkv",
                "Season 1/Example Series S01E01 Home ENG.srt",
                "Season 2/Example Series S02E01 Example Return.mkv",
                "Season 2/Example Series S02E01 Example Return POR.srt",
            )

            target = resolve_media_target(root)

            self.assertEqual(
                [
                    (path.parent.name, path.name)
                    for path in target.videos
                ],
                [
                    ("Season 1", "Example Series S01E01 Home.mkv"),
                    ("Season 2", "Example Series S02E01 Example Return.mkv"),
                ],
            )
            self.assertNotIn(
                "Sample.mkv",
                {path.name for path in target.videos},
            )
            self.assertIn(
                "Example Series S02E01 Example Return POR.srt",
                {path.name for path in target.sources},
            )


class SingleVideoTests(unittest.TestCase):
    def test_includes_only_matching_companions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Movie (2020) - 1080p 5.1ch.mkv",
                "Movie (2020).en.srt",
                "Movie (2020).en.idx",
                "Movie (2020).eng.flac",
                "Movie (2020) featurette.mkv",
                "Movie (2020) featurette.en.srt",
                "Other (2020).mkv",
                "Other (2020).en.srt",
                "notes.txt",
            )
            target_path = root / "Movie (2020) - 1080p 5.1ch.mkv"

            target = resolve_media_target(target_path)

            self.assertEqual(target.videos, (target_path.resolve(),))
            self.assertEqual(
                [path.name for path in target.sources],
                [
                    "Movie (2020) - 1080p 5.1ch.mkv",
                    "Movie (2020).en.idx",
                    "Movie (2020).en.srt",
                    "Movie (2020).eng.flac",
                ],
            )

    def test_includes_base_named_subtitles_and_vobsub_from_subtitles_dir(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"")
            names = (
                "Show.S01E01.en.idx",
                "Show.S01E01.en.srt",
                "Show.S01E01.en.sub",
                "Show.S01E02.en.srt",
            )
            for name in names:
                (subs / name).write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(
                {
                    path.relative_to(root).as_posix()
                    for path in target.sources
                },
                {
                    "Show.S01E01.mkv",
                    "Subs/Show.S01E01.en.idx",
                    "Subs/Show.S01E01.en.srt",
                    "Subs/Show.S01E01.en.sub",
                },
            )

    def test_includes_numeric_subtitles_matching_video_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Episode 01.mkv"
            video.write_bytes(b"")
            names = (
                "01 ENG.srt",
                "01 POR.srt",
                "02 ENG.srt",
                "Subs/01 FRE.srt",
                "Subs/02 POR.srt",
            )
            for name in names:
                (root / name).write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(
                {
                    path.relative_to(root).as_posix()
                    for path in target.sources
                },
                {
                    "Episode 01.mkv",
                    "01 ENG.srt",
                    "01 POR.srt",
                    "Subs/01 FRE.srt",
                },
            )

    def test_includes_numbered_language_only_subtitles_for_movie(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Movie.2023.mkv"
            video.write_bytes(b"")
            names = ("2_English.srt", "3_English.srt", "10_Spanish.srt")
            for name in names:
                (subs / name).write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(
                {
                    path.relative_to(root).as_posix()
                    for path in target.sources
                },
                {
                    "Movie.2023.mkv",
                    "Subs/2_English.srt",
                    "Subs/3_English.srt",
                    "Subs/10_Spanish.srt",
                },
            )

    def test_includes_language_only_subtitles_for_unique_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show.S01E01.mkv"
            video.write_bytes(b"")
            (root / "Sample 1.mp4").write_bytes(b"")
            names = ("ENG.srt", "FRE.srt", "ENG.idx", "ENG.sub")
            for name in names:
                (subs / name).write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(
                {
                    path.relative_to(root).as_posix()
                    for path in target.sources
                },
                {
                    "Show.S01E01.mkv",
                    "Subs/ENG.idx",
                    "Subs/ENG.sub",
                    "Subs/ENG.srt",
                    "Subs/FRE.srt",
                },
            )

    def test_excludes_ambiguous_language_and_numeric_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subs = root / "Subs"
            subs.mkdir()
            video = root / "Show.S01E01.mkv"
            other = root / "Show.S01E02.mkv"
            video.write_bytes(b"")
            other.write_bytes(b"")
            (subs / "ENG.srt").write_bytes(b"")
            (root / "01 ENG.srt").write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(
                [path.name for path in target.sources],
                ["Show.S01E01.mkv"],
            )

    def test_already_normalized_video_is_still_a_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie (2020).mkv"
            video.write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(target.videos, (video.resolve(),))
            self.assertEqual(target.sources, (video.resolve(),))

    def test_movie_titles_with_extra_words_are_valid_targets(self) -> None:
        titles = (
            "The Other Example (2014)",
            "Interview with Example: The Example Chronicles (1994)",
            "A Short Example (2015)",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for title in titles:
                video = root / f"{title}.mkv"
                video.write_bytes(b"")

                with self.subTest(title=title):
                    target = resolve_media_target(video)

                    self.assertEqual(target.videos, (video.resolve(),))

    def test_episode_scope_excludes_other_episodes_and_prefix_collisions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Show S01E01.mkv",
                "Show S01E01.en.srt",
                "Show S01E02.mkv",
                "Show S01E02.en.srt",
                "Show S01E010.en.srt",
            )
            target_path = root / "Show S01E02.mkv"

            target = resolve_media_target(target_path)

            self.assertEqual(
                [path.name for path in target.sources],
                ["Show S01E02.en.srt", "Show S01E02.mkv"],
            )

    def test_rejects_non_video_and_extra_targets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notes = root / "notes.txt"
            extra = root / "Movie.2020.sample.mkv"
            notes.write_text("notes", encoding="utf-8")
            extra.write_bytes(b"")

            with self.assertRaisesRegex(PrepareError, "supported video"):
                resolve_media_target(notes)
            with self.assertRaisesRegex(PrepareError, "extra"):
                resolve_media_target(extra)
            with self.assertRaisesRegex(PrepareError, "does not exist"):
                resolve_media_target(root / "missing.mkv")

    def test_bare_quality_name_does_not_crash_target_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "1080p.mkv"
            video.write_bytes(b"")

            target = resolve_media_target(video)

            self.assertEqual(target.root, root.resolve())
            self.assertEqual(target.videos, (video.resolve(),))
            self.assertEqual(target.sources, (video.resolve(),))


class PrepareContainerTests(unittest.TestCase):
    def test_rename_accepts_more_containers_than_prepare(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Movie.2020.webm"
            video.write_bytes(b"")

            target = resolve_media_target(video)
            self.assertEqual(target.videos, (video.resolve(),))
            with self.assertRaisesRegex(PrepareError, "unsupported prepare"):
                resolve_prepare_target(video)

    def test_prepare_rejects_unsupported_directory_video(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(
                root,
                "Good.2020.mkv",
                "Extra.2020.sample.mov",
            )

            target = resolve_prepare_target(root)
            self.assertEqual(
                [path.name for path in target.videos],
                ["Good.2020.mkv"],
            )

        for unsupported in ("Bad.2020.mov", "Bad.2020.webm"):
            with self.subTest(unsupported=unsupported):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    write_files(
                        root,
                        "Season 1/Good.2020.mkv",
                        "Season 1/Extra.2020.sample.webm",
                        f"Season 2/{unsupported}",
                    )
                    with self.assertRaisesRegex(
                        PrepareError,
                        re.escape(unsupported),
                    ):
                        resolve_prepare_target(root)

    def test_prepare_accepts_supported_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_files(root, "Movie.2020.mkv", "Movie.2020.avi")

            target = resolve_prepare_target(root)

            self.assertEqual(
                [path.name for path in target.videos],
                ["Movie.2020.avi", "Movie.2020.mkv"],
            )


if __name__ == "__main__":
    unittest.main()
