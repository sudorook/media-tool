{
  lib,
  python3Packages,
  ffmpeg-headless,
  imagemagick,
}:
python3Packages.buildPythonApplication {
  pname = "media-tool";
  version = "0.5.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./README.md
      ./LICENSES
      ./src
      ./tests/__init__.py
      ./tests/support.py
      ./tests/test_debugging.py
      ./tests/test_ffmpeg.py
      ./tests/test_integration.py
      ./tests/test_lookup.py
      ./tests/test_lookup_cli.py
      ./tests/test_main_cli.py
      ./tests/test_media_tool.py
      ./tests/test_metadata.py
      ./tests/test_metadata_cli.py
      ./tests/test_movie.py
      ./tests/test_organization.py
      ./tests/test_prepare.py
      ./tests/test_prepare_cli.py
      ./tests/test_prepare_transaction.py
      ./tests/test_probe.py
      ./tests/test_rename_workflow.py
      ./tests/test_subtitles.py
      ./tests/test_subtitles_cli.py
      ./tests/test_tvshow.py
      ./tests/test_vidname_cleanup.py
    ];
  };

  build-system = [
    python3Packages.setuptools
  ];

  dependencies = [
    python3Packages.charset-normalizer
    python3Packages.pycountry
  ];

  nativeCheckInputs = [
    ffmpeg-headless
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    "${lib.makeBinPath [ffmpeg-headless imagemagick]}"
  ];

  checkPhase = ''
    python -m unittest discover -s tests -p 'test_*.py'
  '';

  meta = {
    description = "Normalize media filenames for Kodi and Jellyfin";
    license = lib.licenses.gpl3Plus;
    mainProgram = "media-tool";
  };
}
