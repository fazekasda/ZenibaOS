# ZenibaOS S04 package discovery and assets (task S04).
#
# image:     the S03 volumes image with zeniba_packages frozen beside the
#            S03 modules. Discovery reads /system/apps through the public
#            volume S03 mounts; it writes nothing and runs no package code.
#            No other change: the boot files, the C code, the flash service
#            and the layout are S03's. The build fails if the ELF or any UF2
#            block leaves its partition.
# hostTests: the discovery fixture and its mutants on the pinned unix port's
#            VFS, FAT and littlefs, booted through the exact S03
#            _boot_fat.py on the S02 fake rp2.Flash, with every import
#            routed through the P05 loader so discovered packages are
#            launched by zeniba_loader.c itself.
# check:     artifact audit of the image against S03.
#
# docs/packages.md describes the package format, the interface and the tests.
{
  pkgs,
  volumes,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  s03 = volumes.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  module = ./zeniba_packages.py;

  image = s03.overrideAttrs (old: {
    pname = "tufty2350-zeniba-s04-packages";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-s04";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-s04";
    objectSeed = s03.objects;

    passthru = old.passthru // {
      s03 = s03;
    };

    # Runs after the P04, P07, P08, S02 and S03 edits.
    postUnpack = old.postUnpack + ''

      # ZenibaOS S04: rename the image and freeze the discovery module. The
      # S03 boot files stay as they are; check them, so a change upstream of
      # S04 fails here instead of being carried unseen.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)"|"Pimoroni Tufty 2350 (ZenibaOS S04 packages)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS S04 packages' $board/mpconfigboard.h
      cmp tufty2350/modules/common/_boot_fat.py ${../volumes/_boot_fat.py}
      cmp tufty2350/modules/common/main.py ${../volumes/main.py}
      test ! -e tufty2350/modules/zeniba/zeniba_packages.py
      install -Dm644 ${module} tufty2350/modules/zeniba/zeniba_packages.py
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      python3 -I ${../storage/layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-s04-packages.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-s04-packages.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-s04-packages.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-s04-packages.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The S03 image's notices. S04 adds no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${s03}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime and services, V1 storage and package discovery (S04)";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "packages-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        module
        ./test
        ../volumes/_boot_fat.py
        ../volumes/main.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../../firmware/storage/zeniba_layout.h
        ../../firmware/runtime/zeniba_loader.c
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/zeniba_ipc.c
        ../../firmware/runtime/zeniba_ipc.h
        ../../firmware/runtime/zeniba_ipc_py.c
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/runtime/tests/unix
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      cp -R --no-preserve=mode ${reference.sources.micropython} mp
      cp -R experiment/packages/test/unix-variant mp/ports/unix/variants/zeniba-packages
      make -C mp/mpy-cross -j"$NIX_BUILD_CORES" > build-log 2>&1 || { cat build-log; exit 1; }
      make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=zeniba-packages \
        USER_C_MODULES="$PWD/firmware/runtime/tests/unix" >> build-log 2>&1 || { cat build-log; exit 1; }
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/volumes/_boot_fat.py experiment/volumes/main.py experiment/volumes/zeniba_*.py \
        experiment/storage/zeniba_storage.py experiment/packages/zeniba_packages.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py "$fakes/"
      status=0
      python3 -I experiment/packages/test/run.py --upy mp/ports/unix/build-zeniba-packages/micropython \
        --src "$src" --fakes "$fakes" --harness experiment/volumes/test --log logs > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'ok   fixture discovery' test-log
      grep -qx 'discovery: ok' test-log
      test "$(grep -c '^ok   mutant ' test-log)" -eq 24
      grep -qx 's04 host tests: ok' test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-s04-packages"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --s03 ${s03} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} \
          --module ${module} \
          --s03-modules ${../volumes/_boot_fat.py} ${../volumes/main.py} \
          --out "$out"
      '';
in
{
  inherit image hostTests check;
}
