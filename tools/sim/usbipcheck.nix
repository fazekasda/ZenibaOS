# SPDX-License-Identifier: Apache-2.0
# The emulator's USB/IP check (tasks E11 and E12): a Linux virtual machine
# attaches the emulated badge and uses its serial port and its drive
# (usbipcheck.py), then copies an app to the drive and pulls the cable during a
# copy (diskcheck.py), then formats the drive and writes unusual names and
# broken Wi-Fi files (hostcheck.py). See README.md, "USB over IP". The emulator runs on the
# build side. The output holds report.txt only; no firmware image, flash file,
# screenshot or virtual machine disk is stored.
{
  pkgs,
  images, # name -> firmware package
  screens, # the expected screens of smoke.nix
  shellScreens, # smoke.nix: name, fixture and apps -> expected screens
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  apps = pkgs.linkFarm "sim-usbip-apps" { clock = ../../apps/clock; };
  # What the test copies to the badge's drive: an app that the flash image does
  # not hold, and a large asset, so that a copy takes long enough to be cut.
  payload = pkgs.runCommand "sim-disktest-payload" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    mkdir -p "$out/apps/disktest/assets" "$out/assets"
    cp ${./disktest}/app.json ${./disktest}/main.py ${./disktest}/sums.py "$out/apps/disktest/"
    python3 -I -c 'import random, sys
    r = random.Random(12)
    for name, size in [("apps/disktest/assets/data%d.bin" % i, 60 << 10) for i in range(4)] + [
            ("assets/disktest.bin", 1536 << 10)]:
        with open(sys.argv[1] + "/" + name, "wb") as f:
            f.write(r.randbytes(size))' "$out"
  '';
  diskScreens = shellScreens "sim-disktest-screens" ./disk_screens.py (
    pkgs.linkFarm "sim-disktest-apps" {
      clock = ../../apps/clock;
      disktest = "${payload}/apps/disktest";
    }
  );
  # The screens of the host tests (hostcheck.py).
  hostScreens =
    shellScreens "sim-hosttest-screens"
      (pkgs.writeText "host_screens.py" (
        builtins.readFile ./host_walks.py + builtins.readFile ./host_screens.py
      ))
      (
        pkgs.linkFarm "sim-hosttest-apps" {
          clock = ../../apps/clock;
          disktest = "${payload}/apps/disktest";
        }
      );
  # Only what badgesim.py imports, where mkflash.py expects it.
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./badgesim.py
      ./usbip.py
      ./usbserial.py
      ./window.py
      ./panelbuttons.py
      ./smoke.py
      ./mkflash.py
      ../../experiment/storage/layout.py
    ];
  };

  # What a run can break on purpose, each at the FAULT == line of its script.
  faults = {
    disk = [
      "copy-byte"
      "reset-after-pull"
      "private-file"
      "reset-to-disk"
      "double-reset"
      "no-reset-line"
      "not-red"
    ];
    # These leave the disk tests out, to save time.
    host = [
      "no-format"
      "private-after-format"
      "cafe-without-accent"
      "clock-lower-case"
      "wifi-valid"
      "wifi-byte"
      "no-reader"
    ];
  };

  check =
    name: image: fault:
    pkgs.testers.runNixOSTest {
      name = "tufty2350-sim-usbip-${name}${lib.optionalString (fault != "") "-fault-${fault}"}";
      # A process stuck in the guest's kernel (state D) ignores `timeout`, and
      # the driver's own limits wait for the guest's shell. This limit ends
      # the whole check with a failure. It takes 5 minutes when it passes, and
      # took 16 on a runner of CI that built other checks beside it. A set of
      # ci/sim-repeat.py must have room for it (SET_MINUTES).
      globalTimeout = 40 * 60;
      nodes.guest =
        { config, pkgs, ... }:
        {
          virtualisation.memorySize = 1024;
          virtualisation.cores = 2;
          # Puts the stack of a stuck process into the log before the limit.
          boot.kernel.sysctl."kernel.hung_task_timeout_secs" = pkgs.lib.mkForce 180;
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
            pkgs.dosfstools
          ];
          environment.etc.disktest.source = payload;
          environment.etc.sim-apps.source = apps;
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
        SCREENS = ["${screens}", "${diskScreens}", "${hostScreens}"]
        PAYLOAD = "${payload}"
        def planted_fault() -> str:  # a type of its own: str, not this text
            return "${fault}"
        FAULT = planted_fault()
        HOST_FAULTS = ${builtins.toJSON faults.host}
        BUTTONS = "${source}/tools/sim/panelbuttons.py"
        import os
        os.environ["PATH"] += ":${
          lib.makeBinPath [
            pkgs.dosfstools
            pkgs.mtools
          ]
        }"
      ''
      + builtins.readFile ./host_walks.py
      + builtins.readFile ./diskcheck.py
      + builtins.readFile ./hostcheck.py
      + builtins.readFile ./usbipcheck.py;
    };
in
{
  # The attribute `faults` of a check has the same run with one thing broken on
  # purpose. Nothing builds these. Each must fail.
  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-usbip-${name}" (
      check name image ""
      // {
        faults = lib.genAttrs (faults.disk ++ faults.host) (check name image);
      }
    )
  ) images;
}
