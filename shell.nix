{pkgs ? import <nixpkgs> {}}: let
  mediaTool = pkgs.python3Packages.buildPythonApplication {
    pname = "media-tool";
    version = "0.1.0";
    pyproject = true;

    src = ./.;

    build-system = [
      pkgs.python3Packages.setuptools
    ];

    dependencies = [
      pkgs.python3Packages.pycountry
    ];

    checkPhase = ''
      export PYTHONPATH="$PWD/src:$PYTHONPATH"
      python -m unittest discover -s tests -p 'test_*.py'
    '';

    meta.mainProgram = "vidname-cleanup";
  };
in
  pkgs.mkShell {
    packages = [mediaTool];
  }
