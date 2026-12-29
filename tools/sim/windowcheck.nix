# SPDX-License-Identifier: Apache-2.0
# The emulator's window check (task E08): boots a real image with a window under
# Xvfb and presses keys. See README.md, "The window". The output holds text only.
{
  pkgs,
  images, # name -> firmware package
  screens, # the expected screens of smoke.nix
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  windowPython = pkgs.python3.withPackages (ps: [ ps.pygame-ce ]);
  apps = pkgs.linkFarm "sim-window-apps" { clock = ../../apps/clock; };
  # Only what windowcheck.py imports, where it expects it.
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./windowcheck.py
      ./window.py
      ./badgesim.py
      ./usbip.py
      ./usbserial.py
      ./usbcheck.py
      ./smoke.py
      ./mkflash.py
      ../../experiment/storage/layout.py
    ];
  };

  check =
    name: image: fault:
    pkgs.runCommand
      "check-tufty2350-sim-window-${name}${lib.optionalString (fault != null) "-fault-${fault}"}"
      {
        nativeBuildInputs = with pkgs; [
          python3
          dosfstools
          mtools
        ];
        PYTHONDONTWRITEBYTECODE = 1;
      }
      ''
        mkdir "$out"
        python3 ${source}/tools/sim/windowcheck.py ${
          lib.escapeShellArgs [
            "--emulator"
            (lib.getExe emulator)
            "--board"
            "${./tufty.yaml}"
            "--uf2"
            "${image}/zenibaos-${name}.uf2"
            "--apps"
            "${apps}"
            "--layout"
            "${../../firmware/storage/zeniba_layout.h}"
            "--screens"
            "${screens}"
            "--mpremote"
            (lib.getExe pkgs.mpremote)
            "--window-python"
            (lib.getExe windowPython)
            "--xvfb"
            "${pkgs.xvfb}/bin/Xvfb"
            "--xdotool"
            (lib.getExe pkgs.xdotool)
            "--xwininfo"
            (lib.getExe pkgs.xwininfo)
            "--libx11"
            "${pkgs.libx11}/lib/libX11.so.6"
          ]
        } ${lib.optionalString (fault != null) "--fault ${fault}"} --report "$out"
      '';
in
{
  # The attribute `faults` of a check has the same run with one thing broken on
  # purpose. Nothing builds these. Each must fail.
  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-window-${name}" (
      check name image null
      // {
        faults = lib.genAttrs [
          "wrong-key"
          "c-not-held"
          "no-line"
          "other-reset"
          "other-marker"
        ] (check name image);
      }
    )
  ) images;
}
