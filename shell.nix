{pkgs ? import <nixpkgs> {}}: let
  # The runtime dependencies, importable by a bare `python` so the test
  # suite can run straight from the working tree.
  python = pkgs.python3.withPackages (ps: [
    ps.charset-normalizer
    ps.pycountry
  ]);

  # Runs src/ rather than a built package, so `media-tool` in this shell
  # always means the code currently being edited. Use `nix-build` and
  # ./result/bin/media-tool to exercise the packaged version instead.
  media-tool = pkgs.writeShellScriptBin "media-tool" ''
    exec ${python}/bin/python -m media_tool.main "$@"
  '';
in
  pkgs.mkShell {
    packages = [
      python
      media-tool
      pkgs.ffmpeg-headless
      pkgs.imagemagick
      pkgs.ruff
      pkgs.pyright
    ];

    shellHook = ''
      # src/ goes first. This shell used to provide the built package,
      # whose site-packages shadowed src/, so the obvious
      #   python -m unittest discover -s tests -p 'test_*.py'
      # silently tested the installed copy and never ran local edits.
      export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"
    '';
  }
