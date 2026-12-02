# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

{pkgs ? import <nixpkgs> {}}:
pkgs.callPackage ./package.nix {}
