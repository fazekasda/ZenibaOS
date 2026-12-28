# ZenibaOS U03 settings and file browser (task U03).
#
# image:     the U01 launcher image plus zeniba_prefs and zeniba_files, and
#            the settings pages zeniba_prefs brings in: SET06's
#            zeniba_wifi_page with the SET02 keyboard it imports, SET01's
#            zeniba_display and zeniba_device, SET07's zeniba_power_page and
#            SET09B's zeniba_time_page, SET08's zeniba_profile and SET10's
#            zeniba_system, frozen beside zeniba_shell. Nothing else changes; zeniba_wifiscan is
#            already U01's.
# hostTests: on the U01 shell fixtures' unix port (experiment/unix-ports.nix),
#            run.py from experiment/launcher/test with test/wifi.py and
#            test/wifi_mutants.py for the SET06 Wi-Fi page, then
#            test/setup.py and test/setup_mutants.py, test/display.py and
#            test/display_mutants.py for the SET01 menu and Display page,
#            test/keyboard.py and test/keyboard_mutants.py for the SET02
#            keyboard, and test/power.py and test/power_mutants.py for the
#            SET07 Power page, rear lights and automatic brightness,
#            test/timepage.py and test/timepage_mutants.py for the SET09B Date & time
#            page, network time and the local time apps see, and
#            test/profile.py and test/profile_mutants.py for the SET08
#            Profile page and the zeniba_wearer snapshots, and
#            test/system.py and test/system_mutants.py for the SET10 System
#            page and its three resets.
# preview:   not a check: the frames of test/wifi.py, test/keyboard.py,
#            test/profile.py and test/system.py
#            replayed through the badge's font, fill and pixel doubling, as
#            PNG files.
# check:     audit.py against the U01 image.
#
# docs/settings-files.md describes the behaviour and the tests,
# docs/wifi-settings.md the Wi-Fi page, docs/display-settings.md the Display
# page and the preference file, docs/keyboard.md the keyboard and
# docs/power-settings.md the Power page, docs/profile.md the Profile
# page and docs/system-page.md the System page.
{
  pkgs,
  rust,
  launcher,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  ports = import ../unix-ports.nix { inherit pkgs rust reference; };
  u01 = launcher.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  # The modules this task freezes into the image.
  modules = [
    ./zeniba_wifi_page.py
    ./zeniba_keyboard.py
    ./zeniba_prefs.py
    ./zeniba_files.py
    ./zeniba_display.py
    ./zeniba_device.py
    ./zeniba_power_page.py
    ./zeniba_time_page.py
    ./zeniba_profile.py
    ./zeniba_system.py
  ];

  image = u01.overrideAttrs (old: {
    pname = "tufty2350-zeniba-u03-settings";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-u03";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-u03";
    objectSeed = u01.objects;
    passthru = old.passthru // {
      u01 = u01;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS U03: rename the image and freeze the extension modules.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS U01 launcher)"|"Pimoroni Tufty 2350 (ZenibaOS U03 settings)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS U03 settings' $board/mpconfigboard.h
      # The shell is U01's, byte for byte.
      cmp tufty2350/modules/zeniba/zeniba_shell.py ${../launcher/zeniba_shell.py}
      cmp tufty2350/modules/zeniba/zeniba_ui.py ${../launcher/zeniba_ui.py}
      for m in zeniba_wifi_page zeniba_keyboard zeniba_prefs zeniba_files zeniba_display zeniba_device zeniba_power_page zeniba_time_page zeniba_profile zeniba_system; do
        test ! -e tufty2350/modules/zeniba/$m.py
      done
      test -f tufty2350/modules/zeniba/zeniba_wifiscan.py
      install -m644 ${./zeniba_wifi_page.py} tufty2350/modules/zeniba/zeniba_wifi_page.py
      install -m644 ${./zeniba_keyboard.py} tufty2350/modules/zeniba/zeniba_keyboard.py
      install -m644 ${./zeniba_prefs.py} tufty2350/modules/zeniba/zeniba_prefs.py
      install -m644 ${./zeniba_files.py} tufty2350/modules/zeniba/zeniba_files.py
      install -m644 ${./zeniba_display.py} tufty2350/modules/zeniba/zeniba_display.py
      install -m644 ${./zeniba_device.py} tufty2350/modules/zeniba/zeniba_device.py
      install -m644 ${./zeniba_power_page.py} tufty2350/modules/zeniba/zeniba_power_page.py
      install -m644 ${./zeniba_time_page.py} tufty2350/modules/zeniba/zeniba_time_page.py
      install -m644 ${./zeniba_profile.py} tufty2350/modules/zeniba/zeniba_profile.py
      install -m644 ${./zeniba_system.py} tufty2350/modules/zeniba/zeniba_system.py
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-u01-launcher" ] [ "zenibaos-u03-settings" ]
        old.installPhase;
    meta = old.meta // {
      description = "The U01 launcher image with the Settings menu (Wi-Fi, display, power, clock, profile, boot apps, system) and the file browser";
    };
  });

  hostSource = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ./zeniba_wifi_page.py
      ./zeniba_prefs.py
      ./zeniba_files.py
      ./zeniba_display.py
      ./zeniba_device.py
      ./zeniba_keyboard.py
      ./test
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
      ./zeniba_power_page.py
      ./zeniba_time_page.py
      ./zeniba_profile.py
      ./zeniba_system.py
      ../../apps/clock/main.py
    ];
  };
  # $src holds the modules the fixtures import, $fakes the stand-ins for the
  # badge.
  stage = ''
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    # What the U03 image freezes: U01's modules, then this task's.
    cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
      experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
      experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
      experiment/network-service/zeniba_net.py experiment/network-service/zeniba_wifiscan.py \
      experiment/launcher/zeniba_shell.py experiment/launcher/zeniba_ui.py experiment/launcher/zeniba_icons.py experiment/launcher/main.py "$src/"
    cp experiment/setup/zeniba_wifi_page.py experiment/setup/zeniba_prefs.py experiment/setup/zeniba_files.py experiment/setup/zeniba_display.py \
      experiment/setup/zeniba_device.py experiment/setup/zeniba_keyboard.py "$src/"
    cp experiment/setup/zeniba_power_page.py experiment/setup/zeniba_time_page.py experiment/setup/zeniba_profile.py \
      experiment/setup/zeniba_system.py "$src/"
    # The reference clock, which shows the local time the Date & time page hands it.
    mkdir -p "$src/apps/clock"
    cp apps/clock/main.py "$src/apps/clock/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    # This task's fakes, if any, overlay the launcher's.
    for f in experiment/setup/test/fake/*.py; do
      cp "$f" "$fakes/"
    done
  '';

  # Each of `fixtures` has its mutants in <fixture>_mutants.py. Display takes
  # longer than the other seven together, so it is a check of its own that CI can
  # run in another job.
  suite =
    name: fixtures:
    pkgs.stdenv.mkDerivation {
      inherit name;
      src = hostSource;
      PYTHONDONTWRITEBYTECODE = 1;
      nativeBuildInputs = [ pkgs.python3 ];
      dontConfigure = true;
      buildPhase = ''
        runHook preBuild
        ${stage}
        : > test-log
        for fixture in ${toString fixtures}; do
          status=0
          python3 -I experiment/launcher/test/run.py --upy ${ports.shell}/bin/micropython \
            --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
            --fixture "experiment/setup/test/$fixture.py" --mutants "experiment/setup/test/''${fixture}_mutants.py" \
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

  hostTests = suite "setup-host-tests" [
    "wifi"
    "setup"
    "keyboard"
    "power"
    "timepage"
    "profile"
    "system"
  ];
  displayTests = suite "setup-display-tests" [ "display" ];

  # The Wi-Fi and keyboard frames on the contact sheet, in reading order.
  sheet = [
    "wifi"
    "wifi-scan"
    "wifi-scan-waiting"
    "wifi-join-choice"
    "wifi-join-save-warning"
    "wifi-security"
    "wifi-password"
    "wifi-replace"
    "wifi-malformed"
    "wifi-confirm"
    "wifi-confirm-changed"
    "wifi-joining"
    "wifi-joined-once"
    "wifi-once"
    "wifi-saved"
    "wifi-failed"
    "wifi-not-saved"
    "wifi-cancelled"
    "wifi-network"
    "wifi-forget"
    "wifi-open-network"
    "wifi-left-not-saved"
    "kb-key-empty"
    "kb-upper"
    "kb-symbols"
    "kb-key-hidden"
    "kb-key-shown"
    "kb-name-long"
    "kb-ssid-refused"
    "kb-ssid-ready"
    "kb-key-limit"
    "kb-discard"
    "profile-empty"
    "profile-full"
    "profile-long"
    "profile-long-2"
    "profile-keyboard"
    "profile-keyboard-limit"
    "profile-saved"
    "profile-clear"
    "profile-not-saved"
    "profile-share"
    "profile-shared"
    "launcher-settings"
    "settings-seven"
    "system"
    "system-device"
    "system-storage"
    "system-network"
    "system-network-more"
    "system-network-failed"
    "system-reset-display"
    "system-changed"
    "system-reset-all"
    "system-reset-all-done"
    "system-reset-partial"
    "system-forget"
    "system-forget-partial"
  ];
  board = ../board-services;
  preview = pkgs.stdenv.mkDerivation {
    name = "zeniba-keyboard-preview";
    src = hostSource;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      ${stage}
      $CC -std=c11 -Wall -Wextra -Werror -I${board}/include ${../candidate/preview/replay.c} \
        ${board}/src/clockface.c ${board}/src/frame.c ${board}/src/time.c -o replay
      for fixture in wifi keyboard profile system; do
        (cd experiment/setup/test
          MICROPYPATH=.frozen:$PWD/../../launcher/test ZENIBA_SHOTS=1 ${ports.shell}/bin/micropython \
            -X heapsize=96M $fixture.py "$src" "$fakes" "$PWD/../../volumes/test") > $fixture-log 2>&1 \
          || { tail -n 40 $fixture-log; exit 1; }
        grep -qx "$fixture: ok" $fixture-log
      done
      mkdir ppm png
      grep -h '^SHOT' wifi-log keyboard-log profile-log system-log > shots
      ./replay ppm < shots
      python3 -I ${../candidate/preview/sheet.py} ppm png ${lib.concatStringsSep " " sheet}
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp shots png/*.png "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-u03-settings"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --u01 ${u01} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} --s05-audit ${../usbdisk/audit.py} \
          --shell ${../launcher/zeniba_shell.py} \
          --modules ${lib.concatMapStringsSep " " (m: "${m}") modules} \
          --out "$out"
      '';
in
{
  inherit
    image
    hostTests
    displayTests
    preview
    check
    ;
}
