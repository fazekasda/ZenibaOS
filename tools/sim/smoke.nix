# SPDX-License-Identifier: Apache-2.0
# The emulator's smoke check (task E05): boots the real images, presses buttons
# and compares the screen with our own drawing of it. See README.md, "Smoke
# check". The outputs hold text only; no flash file or picture is stored.
{
  pkgs,
  candidate, # experiment/candidate: the shell's host sources and unix port
  port,
  ctf, # experiment/ctf: the frozen modules of the CTF image
  images, # name -> firmware package
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  board = lib.fileset.toSource {
    root = ../../experiment/board-services;
    fileset = lib.fileset.unions (
      map (f: ../../experiment/board-services + "/${f}") [
        "include"
        "src/clockface.c"
        "src/frame.c"
        "src/time.c"
      ]
    );
  };
  apps = pkgs.linkFarm "sim-smoke-apps" { clock = ../../apps/clock; };

  # The patches that the native image puts on the shell's frozen modules, as the
  # commands of its own build, on the copies in $src. A patch added to the image
  # is in the drawn screens too. Any other new line of the native image that
  # names those modules stops the evaluation: it could change the image's shell
  # and not the drawn one.
  patchNativeShell =
    let
      native = images.netnative;
      v1 = images.v1-candidate;
      added =
        assert lib.hasPrefix v1.postUnpack native.postUnpack;
        lib.removePrefix v1.postUnpack native.postUnpack;
      # What names the modules' folder or one of the modules.
      names = text: lib.hasInfix "tufty2350/modules" text || builtins.match ".*zeniba_[a-z0-9_]+[.]py.*" text != null;
      lines = lib.filter (line: names line && !lib.hasPrefix "#" line) (
        map lib.trim (lib.splitString "\n" added)
      );
      modulePatch = builtins.match "patch -s( --fuzz=0)?( --no-backup-if-mismatch)? tufty2350/modules/zeniba/zeniba_[a-z0-9_]+[.]py < [^ ;&|]+[.]patch";
      patches = lib.filter (line: modulePatch line != null) lines;
      # The other lines that were there when this was written: they remove the
      # modules of the V1 network service, which stageNative does too as far as
      # the shell imports them, and look for leftovers.
      known = [
        "test ! -e tufty2350/modules/zeniba/zeniba_netnative.py"
        ''for m in zeniba_net.py zeniba_net_device.py zeniba_netapi.py zeniba_wifi.py zeniba_wifiscan.py zeniba_p08.py zeniba_s02.py zeniba_net_cases.py zeniba_net_experiment.py zeniba_experiment.py zeniba_p05.py zeniba_p08_apps.py zeniba_p08_trace.py; do''
        ''if [ "$m" = zeniba_net_device.py ]; then rm -f tufty2350/modules/zeniba/$m; continue; fi''
        ''test -f tufty2350/modules/zeniba/$m''
        ''rm tufty2350/modules/zeniba/$m''
        ''for m in zeniba_net_device.py zeniba_netapi.py zeniba_p08.py zeniba_s02.py zeniba_net_cases.py zeniba_net_experiment.py zeniba_experiment.py zeniba_p05.py zeniba_p08_apps.py zeniba_p08_trace.py; do''
        ''if grep -rqE "^[[:space:]]*(import|from) ''${m%.py}( |$)" tufty2350/modules; then''
        ''echo "$m is still imported:"; grep -rnE "^[[:space:]]*(import|from) ''${m%.py}( |$)" tufty2350/modules; false''
        ''grep -q 'import zeniba_netsvc as zn' tufty2350/modules/zeniba/zeniba_shell.py''
        ''grep -q 'def _znet(' tufty2350/modules/zeniba/zeniba_volumes.py''
        ''if grep -rn '_zeniba_net\|zeniba_net_device\|import zeniba_net as' tufty2350/modules/zeniba; then echo 'a frozen module still reaches the V1 service'; false; fi''
      ];
      unknown = lib.subtractLists known (lib.subtractLists patches lines);
      # The same for the other attributes, which have no such line today.
      elsewhere = lib.filter (
        name:
        let
          value = native.drvAttrs.${name};
        in
        name != "postUnpack" && builtins.isString value && value != v1.drvAttrs.${name} or null && lib.hasInfix "tufty2350/modules" value
      ) (lib.attrNames native.drvAttrs);
    in
    assert lib.assertMsg (unknown == [ ] && elsewhere == [ ]) ''
      tools/sim/smoke.nix: the native image does something to the shell's modules that the drawn screens would miss.
      Do the same in stageNative, then add the line to `known`:
      ${lib.concatStringsSep "\n" (unknown ++ elsewhere)}'';
    # The patches that were there when this was written.
    assert lib.all (p: lib.any (lib.hasInfix p) patches) [
      "n45-shell-native-service.patch"
      "n45-volumes-attach.patch"
      "k09-shell-tick.patch"
      "k09-power-message.patch"
      "k16-shell-stuck.patch"
      "launch-pending-shell.patch"
    ];
    # lib.trim drops the string context, which makes the patch files inputs.
    lib.addContextFrom added (
      lib.concatMapStringsSep "\n" (builtins.replaceStrings [ "tufty2350/modules/zeniba/" ] [ "$src/" ]) patches
    );
  # After candidate.stage: the modules that the native image freezes. Its
  # network service, C code on the badge, has a stand-in.
  stageNative = ''
    ${patchNativeShell}
    rm "$src/zeniba_netapi.py"
    cp ${./native_netsvc.py} "$src/zeniba_netsvc.py"
    cat ${../../experiment/netnative/test/shell/k16_fake.py} >> "$fakes/_zeniba.py"
    # The fixtures import the frozen modules by name.
    sed -i 's/"zeniba_netapi"/"zeniba_netsvc"/' experiment/candidate/test/screens.py
    grep -q '"zeniba_netsvc"' experiment/candidate/test/screens.py
  '';

  # The expected screens: our shell's draw calls, replayed through the badge's
  # font and panel conversion. stage: more to do to the shell of the V1
  # candidate before it draws.
  drawScreens =
    stage: name: script: apps:
    pkgs.stdenv.mkDerivation {
      inherit name;
      src = candidate.hostSource;
      nativeBuildInputs = [ pkgs.python3 ];
      dontConfigure = true;
      buildPhase = ''
        runHook preBuild
        ${candidate.stage}
        $CC -std=c11 -Wall -Wextra -Werror -I${board}/include ${../../experiment/candidate/preview/replay.c} \
          ${board}/src/clockface.c ${board}/src/frame.c ${board}/src/time.c -o replay
        cp --no-preserve=mode ${script} experiment/candidate/test/screens.py
        ${stage}
        (cd experiment/candidate/test
          MICROPYPATH=.frozen:$PWD/../../launcher/test ${port}/bin/micropython \
            -X heapsize=96M screens.py "$src" "$fakes" "$PWD/../../volumes/test" ${apps}) > log 2>&1 \
          || { tail -n 40 log; exit 1; }
        grep -q '^[a-z_]*_screens: ok$' log
        mkdir ppm
        grep '^SHOT' log | ./replay ppm
        runHook postBuild
      '';
      installPhase = ''
        mkdir "$out"
        cp ppm/*.ppm "$out/"
      '';
    };
  shellScreens = drawScreens "";
  nativeShellScreens = drawScreens stageNative;
  screens = shellScreens "sim-smoke-screens" ./smoke_screens.py apps;
  nativeScreens = nativeShellScreens "sim-smoke-native-screens" ./smoke_screens.py apps;

  # Task E13b. The walks of workflow.py, drawn by the same shell.
  workflowApps = pkgs.linkFarm "sim-workflow-apps" {
    clock = ../../apps/clock;
    minutely = ../../apps/minutely;
  };
  workflowScreens =
    nativeShellScreens "sim-workflow-screens"
      (pkgs.concatText "workflow-screens.py" [
        ./workflow_walks.py
        ./workflow_screens.py
      ])
      workflowApps;

  # The CTF image's flash holds the two apps as they go on the badge's drive,
  # and its screens come from those files and the shell of that image.
  ctfDrive = import ../../experiment/ctf/drive.nix { inherit pkgs; };
  ctfScreens = pkgs.stdenv.mkDerivation {
    name = "sim-smoke-ctf-screens";
    src = lib.fileset.toSource {
      root = ../..;
      fileset = lib.fileset.unions [
        ../../tests/ctf/fake_znet.py
        ./smoke_ctf_screens.py
        ../../experiment/candidate/preview/replay.c
        ../../experiment/board-services/include
        ../../experiment/board-services/src/clockface.c
        ../../experiment/board-services/src/frame.c
        ../../experiment/board-services/src/time.c
        ../../experiment/ctf/zeniba_ctfstore.py
        ../../experiment/ctf/zeniba_mailbox.py
        ../../experiment/setup/zeniba_wifi_page.py
        ../../experiment/setup/zeniba_keyboard.py
        ../../experiment/setup/zeniba_prefs.py
        ../../experiment/setup/zeniba_files.py
        ../../experiment/setup/zeniba_display.py
        ../../experiment/setup/zeniba_device.py
        ../../experiment/setup/zeniba_power_page.py
        ../../experiment/setup/zeniba_time_page.py
        ../../experiment/setup/zeniba_profile.py
        ../../experiment/setup/zeniba_system.py
        ../../experiment/procman/zeniba_procman.py
        ../../experiment/refapps/zeniba_power.py
        ../../experiment/refapps/test/fake
        ../../experiment/launcher/main.py
        ../../experiment/launcher/zeniba_shell.py
        ../../experiment/launcher/zeniba_ui.py
        ../../experiment/launcher/zeniba_icons.py
        ../../experiment/launcher/test/shellkit.py
        ../../experiment/launcher/test/fake
        ../../experiment/netnative/patches/n45-shell-native-service.patch
        ../../experiment/netnative/patches/k09-shell-tick.patch
        ../../experiment/netnative/patches/k09-power-message.patch
        ../../experiment/netnative/patches/k16-shell-stuck.patch
        ../../experiment/netnative/patches/launch-pending-shell.patch
        ../../experiment/netnative/test/shell/k16_fake.py
        ../../experiment/packages/zeniba_packages.py
        ../../experiment/netconfig/zeniba_wifi.py
        ../../experiment/network-service/zeniba_net.py
        ../../experiment/network-service/zeniba_wifiscan.py
        ../../experiment/usbdisk/zeniba_disk.py
        ../../experiment/usbdisk/test/fake/rp2.py
        ../../experiment/volumes/_boot_fat.py
        ../../experiment/volumes/zeniba_volumes.py
        ../../experiment/volumes/zeniba_settings.py
        ../../experiment/volumes/zeniba_recovery.py
        ../../experiment/volumes/test/s03_harness.py
        ../../experiment/volumes/test/fake
        ../../experiment/storage/zeniba_storage.py
        ../../experiment/storage/test/fake/rp2.py
        ../../experiment/storage/test/gen_layout.py
        ../../firmware/storage/zeniba_layout.h
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    PYTHONDONTWRITEBYTECODE = 1;
    dontConfigure = true;
    # The shell is put together as in tests/ctf/image.nix.
    buildPhase = ''
      runHook preBuild
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/volumes/*.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py experiment/network-service/*.py \
        experiment/launcher/*.py experiment/setup/*.py experiment/procman/zeniba_procman.py \
        experiment/refapps/*.py experiment/ctf/zeniba_*.py "$src/"
      for p in n45-shell-native-service k09-shell-tick k16-shell-stuck launch-pending-shell; do
        patch -s --no-backup-if-mismatch "$src/zeniba_shell.py" < experiment/netnative/patches/$p.patch
      done
      patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_power.py" < experiment/netnative/patches/k09-power-message.patch
      ${ctf.patchShell "$src/zeniba_shell.py"}
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      cp experiment/refapps/test/fake/*.py "$fakes/"
      cat experiment/netnative/test/shell/k16_fake.py >> "$fakes/_zeniba.py"
      cp tools/sim/smoke_ctf_screens.py tests/ctf/
      $CC -std=c11 -Wall -Wextra -Werror -Iexperiment/board-services/include experiment/candidate/preview/replay.c \
        experiment/board-services/src/{clockface,frame,time}.c -o replay
      MICROPYPATH=".frozen:$PWD/experiment/launcher/test" ${port}/bin/micropython -X heapsize=96M \
        tests/ctf/smoke_ctf_screens.py "$src" "$fakes" experiment/volumes/test ${ctfDrive}/apps > log 2>&1 \
        || { grep -v '^SHOT' log; exit 1; }
      grep -qx 'smoke_ctf_screens: ok' log
      mkdir ppm
      grep '^SHOT' log | ./replay ppm
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp ppm/*.ppm "$out/"
    '';
  };

  # The native shell with the same two apps, for its Processes page.
  pairScreens = nativeShellScreens "sim-smoke-pair-screens" ./smoke_pair_screens.py "${ctfDrive}/apps";

  # Only what the runner imports, where mkflash.py expects it.
  runner = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./smoke.py
      ./workflow.py
      ./workflow_walks.py
      ./powercut.py
      ./mkflash.py
      ../../experiment/storage/layout.py
    ];
  };

  arguments =
    name: image: reproduce:
    [
      "--name"
      name
      "--emulator"
      (lib.getExe emulator)
      "--board"
      "${./tufty.yaml}"
      "--uf2"
      "${image}/zenibaos-${name}.uf2"
      "--apps"
      (if name == "ctf" then "${ctfDrive}/apps" else "${apps}")
      "--layout"
      "${../../firmware/storage/zeniba_layout.h}"
      "--screens"
      "${
        {
          v1-candidate = screens;
          netnative = nativeScreens;
          ctf = ctfScreens;
        }
        .${name}
      }"
      "--psram-latency"
      (toString (if name == "ctf" then 20 else 0))
      "--reproduce"
      reproduce
    ]
    # The native image also loads Citizen and the CTF app at boot, one on each
    # core (HF16).
    ++ lib.optionals (name == "netnative") [
      "--pair-apps"
      "${ctfDrive}/apps"
      "--pair-screens"
      "${ctfScreens}"
      "--pair-screens"
      "${pairScreens}"
      "--pair-latency"
      "20"
    ];
  tools = with pkgs; [
    python3
    dosfstools
    mtools
  ];

  # Task E19a: this check and the power cuts run on the release image.
  workflowArguments = [
    "--name"
    "netnative"
    "--emulator"
    (lib.getExe emulator)
    "--board"
    "${./tufty.yaml}"
    "--uf2"
    "${images.netnative}/zenibaos-netnative.uf2"
    "--apps"
    "${workflowApps}"
    "--layout"
    "${../../firmware/storage/zeniba_layout.h}"
    "--screens"
    "${workflowScreens}"
    "--reproduce"
    "nix run .#sim-workflow -- --keep /tmp/sim-workflow"
  ];

  # Task E14. See README.md, "Power cuts".
  powercutArguments = [
    "--emulator"
    (lib.getExe emulator)
    "--board"
    "${./tufty.yaml}"
    "--uf2"
    "${images.netnative}/zenibaos-netnative.uf2"
    "--apps"
    "${apps}"
    "--layout"
    "${../../firmware/storage/zeniba_layout.h}"
    "--screens"
    "${nativeScreens}"
  ];
in
{
  # native*: drawn by the shell of the native image, the others by V1's.
  inherit
    screens
    ctfScreens
    shellScreens
    nativeScreens
    nativeShellScreens
    ;

  workflowApp = pkgs.writeShellApplication {
    name = "sim-workflow";
    runtimeInputs = tools;
    text = ''
      export PYTHONDONTWRITEBYTECODE=1
      exec python3 ${runner}/tools/sim/workflow.py ${lib.escapeShellArgs workflowArguments} \
        --sandbox ${lib.getExe pkgs.bubblewrap} "$@"
    '';
  };

  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-smoke-${name}" (
      pkgs.runCommand "check-tufty2350-sim-smoke-${name}"
        {
          nativeBuildInputs = tools;
          PYTHONDONTWRITEBYTECODE = 1;
        }
        ''
          mkdir "$out"
          python3 ${runner}/tools/sim/smoke.py ${
            lib.escapeShellArgs (
              arguments name image "nix run .#sim-smoke -- ${name} --keep /tmp/sim-smoke/${name}"
            )
          } --keep "$TMPDIR/run" --report "$out"
        ''
    )
  ) images
  // {
    tufty2350-sim-workflow-netnative =
      pkgs.runCommand "check-tufty2350-sim-workflow-netnative"
        {
          nativeBuildInputs = tools;
          PYTHONDONTWRITEBYTECODE = 1;
        }
        ''
          mkdir "$out"
          python3 ${runner}/tools/sim/workflow.py ${lib.escapeShellArgs workflowArguments} \
            --keep "$TMPDIR/run" --report "$out"
        '';
    tufty2350-sim-powercut-netnative =
      pkgs.runCommand "check-tufty2350-sim-powercut-netnative"
        {
          nativeBuildInputs = tools;
          PYTHONDONTWRITEBYTECODE = 1;
        }
        ''
          mkdir "$out"
          python3 ${runner}/tools/sim/powercut.py \
            ${lib.escapeShellArgs powercutArguments} --ci --jobs 2 --keep "$TMPDIR/run" --report "$out"
        '';
  };

  powercutApp = pkgs.writeShellApplication {
    name = "sim-powercut";
    runtimeInputs = tools;
    text = ''
      export PYTHONDONTWRITEBYTECODE=1
      exec python3 ${runner}/tools/sim/powercut.py ${lib.escapeShellArgs powercutArguments} \
        --sandbox ${lib.getExe pkgs.bubblewrap} "$@"
    '';
  };

  # The same runs outside the build, so that the flash file and the pictures
  # can be kept and looked at.
  app = pkgs.writeShellApplication {
    name = "sim-smoke";
    runtimeInputs = tools;
    text = ''
      export PYTHONDONTWRITEBYTECODE=1
      name=''${1:-}
      [ $# -eq 0 ] || shift
      case "$name" in
      ${lib.concatStrings (
        lib.mapAttrsToList (name: image: ''
          ${name}) exec python3 ${runner}/tools/sim/smoke.py ${
            lib.escapeShellArgs (
              arguments name image "nix run .#sim-smoke -- ${name} --keep /tmp/sim-smoke/${name}"
            )
          } --sandbox ${lib.getExe pkgs.bubblewrap} "$@" ;;
        '') images
      )}
      *) echo "usage: sim-smoke ${lib.concatStringsSep "|" (lib.attrNames images)} [--keep DIR] [--fault KIND]" >&2; exit 2 ;;
      esac
    '';
  };
}
