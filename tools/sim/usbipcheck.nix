# SPDX-License-Identifier: Apache-2.0
# The emulator's USB/IP check (task E11): a Linux virtual machine attaches the
# emulated badge and uses its serial port and its drive. See README.md, "USB over
# IP". The emulator runs on the build side. The output holds report.txt only; no
# firmware image, flash file or virtual machine disk is stored.
{
  pkgs,
  images, # name -> firmware package
  screens, # the expected screens of smoke.nix
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  apps = pkgs.linkFarm "sim-usbip-apps" { clock = ../../apps/clock; };
  # Only what badgesim.py imports, where mkflash.py expects it.
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./badgesim.py
      ./usbip.py
      ./usbserial.py
      ./window.py
      ./smoke.py
      ./mkflash.py
      ../../experiment/storage/layout.py
    ];
  };
in
{
  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-usbip-${name}" (
      pkgs.testers.runNixOSTest {
        name = "tufty2350-sim-usbip-${name}";
        nodes.guest =
          { config, pkgs, ... }:
          {
            virtualisation.memorySize = 1024;
            virtualisation.cores = 2;
            boot.kernelModules = [
              "vhci-hcd"
              "cdc-acm"
              "usb-storage"
              "vfat"
            ];
            environment.systemPackages = [
              config.boot.kernelPackages.usbip
              pkgs.mpremote
              pkgs.util-linux
            ];
          };
        testScript = ''
          # badgesim.py and its arguments, the apps of the flash image and the screens.
          BADGE = ${
            builtins.toJSON [
              "${source}/tools/sim/badgesim.py"
              "--emulator"
              (lib.getExe emulator)
              "--board"
              "${./tufty.yaml}"
              "--layout"
              "${../../firmware/storage/zeniba_layout.h}"
              "--image"
              "${image}/zenibaos-${name}.uf2"
              "--apps"
              "${apps}"
            ]
          }
          APPS = "${apps}"
          SCREENS = "${screens}"
          import os
          os.environ["PATH"] += ":${
            lib.makeBinPath [
              pkgs.dosfstools
              pkgs.mtools
            ]
          }"
        ''
        + builtins.readFile ./usbipcheck.py;
      }
    )
  ) images;
}
