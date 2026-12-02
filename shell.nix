# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

{pkgs ? import <nixpkgs> {}}: let
  # The runtime dependencies, importable by a bare `python` so the test
  # suite can run straight from the working tree.
  #
  # Python tools belong in here rather than in `packages` below. Listed
  # separately, pkgs.yamllint -- which is a Python application -- pulls
  # in its own bare interpreter, that interpreter wins on PATH, and the
  # dependencies in this env stop being importable. Same shadowing this
  # shell was rewritten to avoid.
  python = pkgs.python3.withPackages (ps: [
    ps.charset-normalizer
    ps.pycountry
    ps.yamllint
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
      # A Go binary, so it cannot shadow the Python env.
      pkgs.actionlint
    ];

    shellHook = ''
      # src/ goes first. This shell used to provide the built package,
      # whose site-packages shadowed src/, so the obvious
      #   python -m unittest discover -s tests -p 'test_*.py'
      # silently tested the installed copy and never ran local edits.
      export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"
    '';
  }
