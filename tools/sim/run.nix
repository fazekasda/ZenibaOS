# SPDX-License-Identifier: Apache-2.0
# `nix run .#sim` (tasks E06, E08): the emulated badge of badgesim.py. It refers to no
# firmware image: badgesim.py builds the one that is asked for from `flake`.
{ pkgs, flake }:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  # The window (task E08) runs under this one, so only it needs pygame.
  windowPython = pkgs.python3.withPackages (ps: [ ps.pygame-ce ]);
  # Only what badgesim.py imports, where mkflash.py expects it.
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./badgesim.py
      ./smoke.py
      ./mkflash.py
      ./usbserial.py
      ./usbip.py
      ./window.py
      ../../experiment/storage/layout.py
    ];
  };
  apps = pkgs.linkFarm "sim-default-apps" {
    clock = ../../apps/clock;
    minutely = ../../apps/minutely;
  };
in
pkgs.writeShellApplication {
  name = "sim-run";
  runtimeInputs = with pkgs; [
    python3
    dosfstools
    mtools
  ];
  text = ''
    export PYTHONDONTWRITEBYTECODE=1
    exec python3 ${source}/tools/sim/badgesim.py ${
      lib.escapeShellArgs [
        "--emulator"
        (lib.getExe emulator)
        "--board"
        "${./tufty.yaml}"
        "--layout"
        "${../../firmware/storage/zeniba_layout.h}"
        "--default-apps"
        "${apps}"
        "--flake"
        flake
        "--bwrap"
        (lib.getExe pkgs.bubblewrap)
        "--window-python"
        (lib.getExe windowPython)
      ]
    } "$@"
  '';
}
