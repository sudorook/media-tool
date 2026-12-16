# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for the declared entry point and the package export surface."""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
import unittest
from pathlib import Path

import media_tool
import media_tool.lookup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = PROJECT_ROOT / "pyproject.toml"

# The one console script the project installs. Stated here rather than
# read from pyproject.toml so a mistake in either is caught.
EXPECTED_SCRIPTS = {"media-tool": "media_tool.main:main"}


def parse_scripts(text: str) -> dict[str, str]:
    """Extract ``[project.scripts]`` without requiring ``tomllib``.

    ``tomllib`` is 3.11+, and the project supports 3.10.
    """

    section = re.search(
        r"^\[project\.scripts\]\s*$(.*?)(?=^\[|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if section is None:
        return {}
    entries = re.findall(
        r'^\s*([\w.-]+)\s*=\s*"([^"]+)"\s*$',
        section.group(1),
        re.MULTILINE,
    )
    return dict(entries)


class EntryPointTests(unittest.TestCase):
    """Verify the declared console script resolves and runs.

    A typo in ``[project.scripts]`` produces an installed script that
    fails at launch, which no in-process test can detect.
    """

    @unittest.skipUnless(PYPROJECT.is_file(), "pyproject.toml is not present")
    def test_declared_scripts_match_expectations(self) -> None:
        scripts = parse_scripts(PYPROJECT.read_text(encoding="utf-8"))

        self.assertEqual(scripts, EXPECTED_SCRIPTS)

    def test_every_declared_target_resolves_to_a_callable(self) -> None:
        for name, target in sorted(EXPECTED_SCRIPTS.items()):
            with self.subTest(script=name):
                module_name, _, attribute = target.partition(":")
                module = importlib.import_module(module_name)
                handler = getattr(module, attribute, None)
                self.assertTrue(
                    callable(handler),
                    f"{target} is not callable",
                )

    def test_module_invocation_reports_version_independent_help(self) -> None:
        """Run the entry point in a fresh interpreter.

        Invoked as ``python -m media_tool.main`` rather than by bare
        script name so the test cannot pick up an unrelated executable
        from ``PATH``.
        """

        completed = subprocess.run(
            [sys.executable, "-m", "media_tool.main", "--help"],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(completed.stdout.startswith("usage: media-tool"))
        for command in ("prepare", "rename", "strip", "subtitles", "version"):
            self.assertIn(command, completed.stdout)

    def test_module_invocation_propagates_the_exit_status(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "media_tool.main", "not-a-command"],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        self.assertIn("not-a-command", completed.stderr)

    def test_removed_scripts_are_not_declared(self) -> None:
        """The three standalone scripts were folded into ``media-tool``."""

        for removed in ("add-subtitles", "strip-metadata", "vidname-cleanup"):
            with self.subTest(script=removed):
                self.assertNotIn(removed, EXPECTED_SCRIPTS)


class PackageSurfaceTests(unittest.TestCase):
    """Guard ``media_tool.__all__``.

    The package re-exports 60+ names. A name dropped from a submodule or
    left behind in ``__all__`` surfaces only as an ``ImportError`` or an
    ``AttributeError`` at runtime, since no other test imports the
    package façade.
    """

    def test_all_is_free_of_duplicates(self) -> None:
        names = list(media_tool.__all__)
        duplicates = sorted(
            {name for name in names if names.count(name) > 1}
        )

        self.assertEqual(duplicates, [])

        # Ordering follows ruff's RUF022 grouping (constants, then
        # classes, then functions), so it is left to the linter.

    def test_every_exported_name_is_importable(self) -> None:
        for name in media_tool.__all__:
            with self.subTest(name=name):
                self.assertTrue(
                    hasattr(media_tool, name),
                    f"media_tool.__all__ lists missing {name!r}",
                )

    def test_star_import_yields_exactly_the_declared_names(self) -> None:
        namespace: dict[str, object] = {}
        exec("from media_tool import *", namespace)  # noqa: S102
        exported = {
            name for name in namespace if not name.startswith("__")
        }

        self.assertEqual(exported, set(media_tool.__all__))

    def test_exception_exports_are_exception_types(self) -> None:
        for name in media_tool.__all__:
            if not name.endswith(("Error", "Cancelled")):
                continue
            with self.subTest(name=name):
                exported = getattr(media_tool, name)
                self.assertTrue(issubclass(exported, BaseException))


class ExceptionNamingTests(unittest.TestCase):
    """The lookup error must not shadow the builtin ``LookupError``.

    ``bytes.decode`` raises the builtin for an unknown codec name, and
    both ``lookup`` and ``subtitles`` rely on catching exactly that. A
    domain exception sharing the name meant the two were
    indistinguishable by spelling, and any module importing it lost the
    builtin for its whole body.
    """

    def test_media_lookup_error_is_distinct_from_the_builtin(self) -> None:
        self.assertIsNot(media_tool.MediaLookupError, LookupError)
        self.assertFalse(
            issubclass(media_tool.MediaLookupError, LookupError),
        )
        self.assertTrue(
            issubclass(media_tool.MediaLookupError, ValueError),
        )

    def test_the_package_does_not_export_the_builtin_name(self) -> None:
        self.assertNotIn("LookupError", media_tool.__all__)

    def test_lookup_subclasses_derive_from_the_renamed_error(self) -> None:
        for name in ("LookupCancelled", "ProviderRequestError"):
            with self.subTest(name=name):
                exported = getattr(media_tool.lookup, name)
                self.assertTrue(
                    issubclass(exported, media_tool.MediaLookupError),
                )

    def test_no_module_shadows_the_builtin_lookup_error(self) -> None:
        """Importing a module must leave the builtin reachable."""

        for name in (
            "lookup",
            "subtitles",
            "prepare",
            "movie",
            "tvshow",
            "rename_workflow",
        ):
            with self.subTest(module=name):
                module = importlib.import_module(f"media_tool.{name}")
                shadow = getattr(module, "LookupError", LookupError)
                self.assertIs(shadow, LookupError)


if __name__ == "__main__":
    unittest.main()
