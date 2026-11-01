{pkgs ? import <nixpkgs> {}}: let
  mediaTool = pkgs.python3Packages.buildPythonApplication {
    pname = "media-tool";
    version = "0.1.0";
    pyproject = true;

    src = pkgs.lib.fileset.toSource {
      root = ./.;
      fileset = pkgs.lib.fileset.unions [
        ./pyproject.toml
        ./src
        ./tests/test_media_tool.py
        ./tests/test_metadata.py
        ./tests/test_metadata_cli.py
        ./tests/test_probe.py
        ./tests/test_subtitles.py
        ./tests/test_subtitles_cli.py
        ./tests/test_vidname_cleanup.py
      ];
    };

    build-system = [
      pkgs.python3Packages.setuptools
    ];

    dependencies = [
      pkgs.python3Packages.charset-normalizer
      pkgs.python3Packages.pycountry
    ];

    makeWrapperArgs = [
      "--prefix PATH : ${
        pkgs.lib.makeBinPath [pkgs.ffmpeg-headless pkgs.imagemagick]
      }"
    ];

    checkPhase = ''
      python -m unittest discover -s tests -p 'test_*.py'
    '';

    meta.mainProgram = "vidname-cleanup";
  };
in
  pkgs.mkShell {
    packages = [mediaTool pkgs.ffmpeg-headless pkgs.imagemagick];
  }
