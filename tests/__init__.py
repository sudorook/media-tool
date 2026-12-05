# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared test support helpers."""

import tempfile
from pathlib import Path

# Fixture paths get compared against paths the production code resolved,
# and on macOS those disagree: the temporary root is under /var, itself a
# symlink, so resolve() reports /private/var instead. Tests then saw
# PosixPath('/private/var/.../Show.mkv') != PosixPath('/var/.../Show.mkv'),
# and relative_to() raised outright for paths it considered unrelated.
#
# Normalizing the temporary root once, here, puts every mkdtemp in the
# suite on the far side of that symlink, so a fixture path and a resolved
# path are spelled the same. Fixing it per test would mean touching every
# temporary directory in the suite and missing the next one.
tempfile.tempdir = str(Path(tempfile.gettempdir()).resolve())
