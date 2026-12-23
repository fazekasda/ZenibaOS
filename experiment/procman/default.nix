# ZenibaOS U02 process manager and Home (task U02).
#
# image:     the U01 launcher image plus zeniba_procman,
#            frozen beside zeniba_shell. Nothing else changes.
# hostTests: on the U01 shell fixtures' unix port (experiment/unix-ports.nix),
#            run.py from experiment/launcher/test with test/procman.py and
#            test/procman_mutants.py.
# check:     audit.py against the U01 image.
#
# docs/process-manager.md describes the behaviour and the tests.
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
    ./zeniba_procman.py
  ];

  image = u01.overrideAttrs (old: {
    pname = "tufty2350-zeniba-u02-procman";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-u02";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-u02";
    objectSeed = u01.objects;
    passthru = old.passthru // {
      u01 = u01;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS U02: rename the image and freeze the extension modules.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS U01 launcher)"|"Pimoroni Tufty 2350 (ZenibaOS U02 procman)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS U02 procman' $board/mpconfigboard.h
      # The shell is U01's, byte for byte.
      cmp tufty2350/modules/zeniba/zeniba_shell.py ${../launcher/zeniba_shell.py}
      cmp tufty2350/modules/zeniba/zeniba_ui.py ${../launcher/zeniba_ui.py}
      test ! -e tufty2350/modules/zeniba/zeniba_procman.py
      install -m644 ${./zeniba_procman.py} tufty2350/modules/zeniba/zeniba_procman.py
    '';
    installPhase = builtins.replaceStrings [ "zenibaos-u01-launcher" ] [ "zenibaos-u02-procman" ] old.installPhase;
    meta = old.meta // {
      description = "The U01 launcher image with the U02 process manager and Home hook";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "procman-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./zeniba_procman.py
        ./test
        ../launcher/main.py
        ../launcher/zeniba_shell.py
        ../launcher/zeniba_ui.py
        ../launcher/zeniba_icons.py
        ../launcher/test/run.py
        ../launcher/test/shellkit.py
        ../launcher/test/fake
        ../packages/zeniba_packages.py
        ../netconfig/zeniba_wifi.py
        ../network-service/zeniba_net.py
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
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      # What the U02 image freezes: U01's modules, then this task's.
      cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
        experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
        experiment/network-service/zeniba_net.py experiment/launcher/zeniba_shell.py experiment/launcher/zeniba_ui.py experiment/launcher/zeniba_icons.py \
        experiment/launcher/main.py "$src/"
      cp experiment/procman/zeniba_procman.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      # This task's fakes, if any, overlay the launcher's.
      for f in experiment/procman/test/fake/*.py; do
        cp "$f" "$fakes/"
      done
      : > test-log
      for pair in procman:procman_mutants; do
        fixture=''${pair%%:*}
        status=0
        python3 -I experiment/launcher/test/run.py --upy ${ports.shell}/bin/micropython \
          --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
          --fixture "experiment/procman/test/$fixture.py" --mutants "experiment/procman/test/''${pair#*:}.py" \
          --log "logs/$fixture" --jobs "$NIX_BUILD_CORES" > "$fixture-log" 2>&1 || status=$?
        cat "$fixture-log"
        cat "$fixture-log" >> test-log
        [ "$status" -eq 0 ]
        grep -qx "ok   fixture $fixture" "$fixture-log"
        grep -qx "$fixture: ok" "$fixture-log"
        grep -Eqx 'mutants: ([1-9][0-9]*) passed of \1' "$fixture-log"
        grep -qx "$fixture host tests: ok" "$fixture-log"
      done
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-u02-procman"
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
  inherit image hostTests check;
}
