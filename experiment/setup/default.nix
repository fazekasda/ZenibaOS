# ZenibaOS U03 settings and file browser (task U03).
#
# image:     the U01 launcher image plus zeniba_prefs and zeniba_files,
#            frozen beside zeniba_shell. Nothing else changes.
# port:      the U01 shell fixtures' unix port (the same build steps as
#            experiment/launcher/default.nix), built once and reused by
#            every fixture run.
# hostTests: run.py from experiment/launcher/test with test/setup.py and
#            test/setup_mutants.py.
# check:     audit.py against the U01 image.
#
# docs/settings-files.md describes the behaviour and the tests.
{
  pkgs,
  rust,
  launcher,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  u01 = launcher.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  # The modules this task freezes into the image.
  modules = [
    ./zeniba_prefs.py
    ./zeniba_files.py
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
      for m in zeniba_prefs zeniba_files; do
        test ! -e tufty2350/modules/zeniba/$m.py
      done
      install -m644 ${./zeniba_prefs.py} tufty2350/modules/zeniba/zeniba_prefs.py
      install -m644 ${./zeniba_files.py} tufty2350/modules/zeniba/zeniba_files.py
    '';
    installPhase = builtins.replaceStrings [ "zenibaos-u01-launcher" ] [ "zenibaos-u03-settings" ] old.installPhase;
    meta = old.meta // {
      description = "The U01 launcher image with the U03 boot selectors, clock setting and file browser";
    };
  });

  port = pkgs.stdenv.mkDerivation {
    name = "zeniba-shell-unix-port";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ../launcher/test/unix-variant
        ../launcher/test/unix
        ../netconfig/c/vfs-fat-close-invalidates.patch
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
        ../../firmware/storage/zeniba_layout.h
        ../../firmware/storage/zeniba_flash.h
        ../../firmware/usbdisk
        ../../firmware/runtime/zeniba_supervisor.h
        ../../firmware/runtime/zeniba_loader.c
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/tests/unix/zeniba
      ];
    };
    nativeBuildInputs = [
      pkgs.python3
      rust
    ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      export CARGO_HOME="$TMPDIR/cargo-home"
      cargo build --offline --locked --release --features vm --manifest-path firmware/Cargo.toml \
        --target-dir "$TMPDIR/target" > build-log 2>&1 || { cat build-log; exit 1; }
      cp -R --no-preserve=mode ${reference.sources.micropython} mp
      cp -R experiment/launcher/test/unix-variant mp/ports/unix/variants/zeniba-shell
      patch -d mp -p1 --forward --no-backup-if-mismatch < experiment/netconfig/c/vfs-fat-close-invalidates.patch
      mods=$(mktemp -d "$TMPDIR/mods.XXXXXX")
      ln -s "$PWD/firmware/runtime/tests/unix/zeniba" "$mods/zeniba"
      ln -s "$PWD/firmware/usbdisk/tests/unix/zdisk" "$mods/zdisk"
      ln -s "$PWD/experiment/launcher/test/unix/zsv" "$mods/zsv"
      make -C mp/mpy-cross -j"$NIX_BUILD_CORES" >> build-log 2>&1 || { cat build-log; exit 1; }
      make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=zeniba-shell USER_C_MODULES="$mods" \
        ZENIBA_RUNTIME_DIR="$PWD/firmware/runtime" ZENIBA_SV_LIB="$TMPDIR/target/release/libzenibaos.a" \
        >> build-log 2>&1 || { cat build-log; exit 1; }
      runHook postBuild
    '';
    installPhase = ''
      install -Dm755 mp/ports/unix/build-zeniba-shell/micropython "$out/bin/micropython"
    '';
  };

  hostTests = pkgs.stdenv.mkDerivation {
    name = "setup-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./zeniba_prefs.py
        ./zeniba_files.py
        ./test
        ../launcher/main.py
        ../launcher/zeniba_shell.py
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
      # What the U03 image freezes: U01's modules, then this task's.
      cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
        experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
        experiment/network-service/zeniba_net.py experiment/launcher/zeniba_shell.py experiment/launcher/main.py "$src/"
      cp experiment/setup/zeniba_prefs.py experiment/setup/zeniba_files.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      # This task's fakes, if any, overlay the launcher's.
      for f in experiment/setup/test/fake/*.py; do
        cp "$f" "$fakes/"
      done
      : > test-log
      for pair in setup:setup_mutants; do
        fixture=''${pair%%:*}
        status=0
        python3 -I experiment/launcher/test/run.py --upy ${port}/bin/micropython \
          --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
          --fixture "experiment/setup/test/$fixture.py" --mutants "experiment/setup/test/''${pair#*:}.py" \
          --log "logs/$fixture" > "$fixture-log" 2>&1 || status=$?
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
  inherit image port hostTests check;
}
