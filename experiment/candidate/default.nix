# ZenibaOS V1 candidate image and integrated host evidence (task U05).
#
# image:     the U01 launcher image with all five shell extensions frozen
#            beside zeniba_shell: U02's zeniba_procman, U03's zeniba_prefs
#            and zeniba_files, U04's zeniba_netapi and zeniba_power, and
#            what zeniba_prefs brings in: SET06's zeniba_wifi_page with the
#            SET02 zeniba_keyboard, SET01's zeniba_display and
#            zeniba_device, SET07's zeniba_power_page, SET09B's
#            zeniba_time_page, SET08's zeniba_profile and SET10's
#            zeniba_system. The
#            sources are the ones the per-task images freeze, unchanged.
#            The reference apps are not frozen: a wearer installs them from
#            apps/ over USB, so the check records their digests instead.
#            Its one change to C sources is HF16: the parser takes no shared
#            arena (patches/hf16-parse-arena.patch). The images built on this
#            one inherit it.
# hostTests: run.py from experiment/launcher/test with test/candidate.py and
#            test/candidate_mutants.py on U01's unix port: every extension
#            attached together, apps/clock and apps/minutely in <src>/apps,
#            and the wearer workflow from install to repair. Then the same
#            with test/console.py and test/console_mutants.py: the draw
#            calls of every screen (UI01).
# preview:   not a check: the draw calls of console.py replayed through the
#            badge's font, fill and pixel doubling, as PNG files.
# check:     audit.py against the U01 image and the U02, U03 and U04 images.
#
# docs/v1-qualification.md describes the candidate and the evidence.
{
  pkgs,
  launcher,
  procman,
  setup,
  refapps,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  u01 = launcher.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  # The modules this image freezes, in the shell's EXTENSIONS order.
  modules = [
    ../procman/zeniba_procman.py
    ../setup/zeniba_prefs.py
    ../setup/zeniba_files.py
    ../refapps/zeniba_netapi.py
    ../refapps/zeniba_power.py
  ];
  # Modules the shell does not name: settings pages, which zeniba_prefs
  # attaches, and what they import, in audit.py's LIBS order.
  libs = [
    ../setup/zeniba_display.py
    ../setup/zeniba_wifi_page.py
    ../setup/zeniba_power_page.py
    ../setup/zeniba_time_page.py
    ../setup/zeniba_profile.py
    ../setup/zeniba_system.py
    ../setup/zeniba_keyboard.py
    ../setup/zeniba_device.py
  ];
  # The reference apps the bench installs over USB.
  apps = [
    ../../apps/clock/main.py
    ../../apps/minutely/app.json
    ../../apps/minutely/worker.py
  ];

  image = u01.overrideAttrs (old: {
    pname = "tufty2350-zeniba-v1-candidate";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-v1-candidate";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-v1-candidate";
    # No seed. Compiling everything takes less time than building U01 first.
    objectSeed = null;
    passthru = old.passthru // {
      u01 = u01;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS U05: rename the image and freeze every extension module.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS U01 launcher)"|"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS V1 candidate' $board/mpconfigboard.h
      # HF16: both cores compile, so the parser takes no shared arena.
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/hf16-parse-arena.patch}
      # The shell is U01's, byte for byte.
      cmp tufty2350/modules/zeniba/zeniba_shell.py ${../launcher/zeniba_shell.py}
      cmp tufty2350/modules/zeniba/zeniba_ui.py ${../launcher/zeniba_ui.py}
      for m in zeniba_wifi_page zeniba_keyboard zeniba_procman zeniba_prefs zeniba_files zeniba_netapi zeniba_power zeniba_display zeniba_device zeniba_power_page zeniba_time_page zeniba_profile zeniba_system; do
        test ! -e tufty2350/modules/zeniba/$m.py
      done
      install -m644 ${../setup/zeniba_wifi_page.py} tufty2350/modules/zeniba/zeniba_wifi_page.py
      install -m644 ${../setup/zeniba_keyboard.py} tufty2350/modules/zeniba/zeniba_keyboard.py
      install -m644 ${../procman/zeniba_procman.py} tufty2350/modules/zeniba/zeniba_procman.py
      install -m644 ${../setup/zeniba_prefs.py} tufty2350/modules/zeniba/zeniba_prefs.py
      install -m644 ${../setup/zeniba_files.py} tufty2350/modules/zeniba/zeniba_files.py
      install -m644 ${../setup/zeniba_display.py} tufty2350/modules/zeniba/zeniba_display.py
      install -m644 ${../setup/zeniba_device.py} tufty2350/modules/zeniba/zeniba_device.py
      install -m644 ${../refapps/zeniba_netapi.py} tufty2350/modules/zeniba/zeniba_netapi.py
      install -m644 ${../refapps/zeniba_power.py} tufty2350/modules/zeniba/zeniba_power.py
      install -m644 ${../setup/zeniba_power_page.py} tufty2350/modules/zeniba/zeniba_power_page.py
      install -m644 ${../setup/zeniba_time_page.py} tufty2350/modules/zeniba/zeniba_time_page.py
      install -m644 ${../setup/zeniba_profile.py} tufty2350/modules/zeniba/zeniba_profile.py
      install -m644 ${../setup/zeniba_system.py} tufty2350/modules/zeniba/zeniba_system.py
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-u01-launcher" ] [ "zenibaos-v1-candidate" ]
        old.installPhase;
    meta = old.meta // {
      description = "The U01 launcher image with every V1 shell extension: the V1 candidate";
    };
  });

  # What both the host tests and the preview run on.
  hostSource = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ./test
      ../setup/zeniba_wifi_page.py
      ../setup/zeniba_keyboard.py
      ../procman/zeniba_procman.py
      ../setup/zeniba_prefs.py
      ../setup/zeniba_files.py
      ../setup/zeniba_display.py
      ../setup/zeniba_device.py
      ../refapps/zeniba_netapi.py
      ../refapps/zeniba_power.py
      ../refapps/test/fake
      ../../apps/clock/main.py
      ../../apps/minutely
      ../launcher/main.py
      ../launcher/zeniba_shell.py
      ../launcher/zeniba_ui.py
      ../launcher/zeniba_icons.py
      ../launcher/test/run.py
      ../launcher/test/report_size.py
      ../launcher/test/shellkit.py
      ../launcher/test/fake
      ../packages/zeniba_packages.py
      ../netconfig/zeniba_wifi.py
      ../network-service/zeniba_net.py
      ../network-service/zeniba_wifiscan.py
      ../usbdisk/zeniba_disk.py
      ../usbdisk/test/fake/rp2.py
      ../volumes/_boot_fat.py
      ../volumes/zeniba_volumes.py
      ../volumes/zeniba_settings.py
      ../volumes/zeniba_recovery.py
      ../volumes/test/s03_harness.py
      ../volumes/test/fake
      ../storage/zeniba_storage.py
      ../storage/test/fake/rp2.py
      ../storage/test/gen_layout.py
      ../../firmware/storage/zeniba_layout.h
      ../setup/zeniba_power_page.py
      ../setup/zeniba_time_page.py
      ../setup/zeniba_profile.py
      ../setup/zeniba_system.py
    ];
  };
  # $src holds the modules the candidate image freezes, $fakes the stand-ins
  # for the badge.
  stage = ''
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    # What the candidate image freezes: U01's modules, then all five extensions.
    cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
      experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
      experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
      experiment/network-service/zeniba_net.py experiment/network-service/zeniba_wifiscan.py \
      experiment/launcher/zeniba_shell.py experiment/launcher/zeniba_ui.py experiment/launcher/zeniba_icons.py experiment/launcher/main.py "$src/"
    cp experiment/setup/zeniba_wifi_page.py experiment/setup/zeniba_keyboard.py "$src/"
    cp experiment/procman/zeniba_procman.py experiment/setup/zeniba_prefs.py experiment/setup/zeniba_files.py \
      experiment/setup/zeniba_display.py experiment/setup/zeniba_device.py \
      experiment/refapps/zeniba_netapi.py experiment/refapps/zeniba_power.py "$src/"
    cp experiment/setup/zeniba_power_page.py experiment/setup/zeniba_time_page.py experiment/setup/zeniba_profile.py \
      experiment/setup/zeniba_system.py "$src/"
    # The reference apps, for the fixture to install and for mutants.
    mkdir -p "$src/apps/clock" "$src/apps/minutely"
    cp apps/clock/main.py "$src/apps/clock/"
    cp apps/minutely/app.json apps/minutely/worker.py "$src/apps/minutely/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    # U04's scripted HTTPS stand-in overlays the launcher's.
    for f in experiment/refapps/test/fake/*.py; do
      cp "$f" "$fakes/"
    done
  '';

  hostTests = pkgs.stdenv.mkDerivation {
    name = "candidate-host-tests";
    src = hostSource;
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      ${stage}
      : > test-log
      for pair in candidate:candidate_mutants console:console_mutants; do
        fixture=''${pair%%:*}
        status=0
        python3 -I experiment/launcher/test/run.py --upy ${launcher.port}/bin/micropython \
          --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
          --fixture "experiment/candidate/test/$fixture.py" --mutants "experiment/candidate/test/''${pair#*:}.py" \
          --log "logs/$fixture" --jobs "$NIX_BUILD_CORES" > "$fixture-log" 2>&1 || status=$?
        cat "$fixture-log"
        cat "$fixture-log" >> test-log
        [ "$status" -eq 0 ]
        grep -qx "ok   fixture $fixture" "$fixture-log"
        grep -qx "$fixture: ok" "$fixture-log"
        grep -Eqx 'mutants: ([1-9][0-9]*) passed of \1' "$fixture-log"
        grep -qx "$fixture host tests: ok" "$fixture-log"
      done
      # CI stores this output as one report of at most 2 MiB (ci/results.sh).
      # Keep it within 1 MiB, so pages and mutants still to come have room.
      python3 -I experiment/launcher/test/report_size.py $((1024 * 1024)) test-log logs/* > report-size \
        || { cat report-size; exit 1; }
      cat report-size
      cat report-size >> test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  # The screens on the contact sheet, in reading order.
  sheet = [
    "launcher"
    "launcher-first-boot"
    "launcher-busy"
    "launcher-crowded"
    "launcher-worker-started"
    "launcher-incompatible"
    "launcher-both-failed"
    "launcher-last-row"
    "processes"
    "processes-stopped"
    "processes-refused"
    "processes-long-names"
    "settings"
    "wifi"
    "wifi-network"
    "wifi-hidden-name"
    "display"
    "brightness"
    "brightness-preview"
    "display-timed-out"
    "dim-after"
    "screen-off-after"
    "display-usb"
    "display-error"
    "display-reset"
    "boot-apps"
    "boot-apps-error"
    "set-clock-1"
    "set-clock-6"
    "files-root"
    "files-apps"
    "files-long-name"
    "delete"
    "confirm-apps"
    "confirm-apps-2-of-3"
    "confirm-settings"
    "delete-refused"
    "recovery-gesture"
    "recovery-broken-1"
    "recovery-cancelled"
    "usb-disk"
    "usb-disk-entering"
    "clock"
    "clock-unset"
    "clock-last-second"
    "launcher-home"
    "launcher-deleted"
    "delete-long-name-refused"
    "delete-elided-for-speakers"
    "set-clock-rtc-status"
    "format-apps-failed"
    "format-apps-done"
    "format-settings-in-recovery"
    "display-auto-row"
    "auto-brightness"
    "auto-brightness-refused"
    "auto-brightness-on"
    "power"
    "power-usb"
    "power-saved"
    "power-no-wifi"
    "date-time"
    "date-time-offset"
    "date-time-12h"
    "date-time-auto"
    "date-time-wait"
    "time-sync-asking"
    "time-sync-answer"
    "time-sync-done"
    "time-sync-large"
    "time-sync-failed"
    "clock-local"
    "clock-local-12h"
    "profile"
    "profile-share"
    "system"
    "system-network"
    "system-reset-all"
    "system-forget"
  ];
  board = ../board-services;
  preview = pkgs.stdenv.mkDerivation {
    name = "zeniba-ui-preview";
    src = hostSource;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      ${stage}
      $CC -std=c11 -Wall -Wextra -Werror -I${board}/include ${./preview/replay.c} \
        ${board}/src/clockface.c ${board}/src/frame.c ${board}/src/time.c -o replay
      (cd experiment/candidate/test
        MICROPYPATH=.frozen:$PWD/../../launcher/test ZENIBA_SHOTS=1 ${launcher.port}/bin/micropython \
          -X heapsize=96M console.py "$src" "$fakes" "$PWD/../../volumes/test") > console-log 2>&1 \
        || { tail -n 40 console-log; exit 1; }
      grep -qx 'console: ok' console-log
      mkdir ppm png
      grep '^SHOT' console-log > shots
      ./replay ppm < shots
      python3 -I ${./preview/sheet.py} ppm png ${lib.concatStringsSep " " sheet}
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp shots png/*.png "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-v1-candidate"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --u01 ${u01} \
          --tasks ${procman.image} ${setup.image} ${refapps.image} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} --s05-audit ${../usbdisk/audit.py} \
          --shell ${../launcher/zeniba_shell.py} --ui ${../launcher/zeniba_ui.py} \
          --modules ${lib.concatMapStringsSep " " (m: "${m}") modules} \
          --libs ${lib.concatMapStringsSep " " (m: "${m}") libs} \
          --apps ${lib.concatMapStringsSep " " (m: "${m}") apps} \
          --p08 ${../lifecycle/zeniba_p08.py} ${../lifecycle/zeniba_p08_apps.py} ${../lifecycle/zeniba_p08_trace.py} \
          --font ${../board-services/src/clockface.c} --labels ${../packages/test/discovery.py} \
          --out "$out"
      '';
in
{
  inherit
    image
    hostTests
    preview
    check
    # For the emulator smoke check (tools/sim/smoke.nix).
    hostSource
    stage
    ;
}
