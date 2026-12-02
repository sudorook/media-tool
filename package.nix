# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

{
  lib,
  python3Packages,
  ffmpeg-headless,
  imagemagick,
}:
python3Packages.buildPythonApplication {
  pname = "media-tool";
  version = "0.6.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./README.md
      ./LICENSES
      ./src
      # Every Python file under tests/, so a new test file is picked up
      # automatically. Enumerating them by hand meant a new test silently
      # dropped out of the build and never ran in checkPhase.
      (lib.fileset.fileFilter (file: file.hasExt "py") ./tests)
    ];
  };

  build-system = [
    python3Packages.setuptools
  ];

  dependencies = [
    python3Packages.charset-normalizer
    python3Packages.pycountry
  ];

  # imagemagick is needed at check time too: the JPEG strip path shells
  # out to magick/convert, so without it those tests cannot run.
  nativeCheckInputs = [
    ffmpeg-headless
    imagemagick
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    "${lib.makeBinPath [ffmpeg-headless imagemagick]}"
  ];

  checkPhase = ''
    runHook preCheck
    python -m unittest discover -s tests -p 'test_*.py'
    runHook postCheck
  '';

  meta = {
    description = "Normalize media filenames for Kodi and Jellyfin";
    license = lib.licenses.gpl3Plus;
    mainProgram = "media-tool";
  };
}
