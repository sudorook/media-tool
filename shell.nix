{pkgs ? import <nixpkgs> {}}: let
  mediaTool = import ./default.nix {inherit pkgs;};
in
  pkgs.mkShell {
    packages = [mediaTool pkgs.ffmpeg-headless pkgs.imagemagick];
  }
