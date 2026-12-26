# SPDX-License-Identifier: Apache-2.0
# The emulator's USB serial check (task E07): boots a real image and uses its
# port with mpremote and hwbench. See README.md, "USB serial". The output holds
# text only; no flash file is stored.
{
  pkgs,
  images, # name -> firmware package
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  apps = pkgs.linkFarm "sim-usb-apps" { clock = ../../apps/clock; };
  # Only what usbcheck.py and hwbench import, where they expect it.
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./usbcheck.py
      ./usbserial.py
      ./usbip.py
      ./badgesim.py
      ./window.py
      ./smoke.py
      ./mkflash.py
      ../../experiment/storage/layout.py
      (lib.fileset.fileFilter (f: f.hasExt "py") ../hwbench)
    ];
  };

  check =
    name: image: fault:
    pkgs.runCommand
      "check-tufty2350-sim-usb-${name}${lib.optionalString (fault != null) "-fault-${fault}"}"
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
        python3 ${source}/tools/sim/usbcheck.py ${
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
            "--mpremote"
            (lib.getExe pkgs.mpremote)
          ]
        } ${lib.optionalString (fault != null) "--fault ${fault}"} --report "$out"
      '';
in
{
  # The attribute `faults` of a check has the same run with one thing broken on
  # purpose. Nothing builds these. Each must fail.
  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-usb-${name}" (
      check name image null
      // {
        faults = lib.genAttrs [
          "nothing-sent"
          "lost-input"
          "no-ctrl-c"
          "no-selection"
        ] (check name image);
      }
    )
  ) images;
}
