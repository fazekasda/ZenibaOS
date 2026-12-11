# ZenibaOS S06 saved network configuration (task S06).
#
# image:     the S03 volumes image with zeniba_wifi frozen in and the S03
#            main.py replaced by one that adds a single call: the boot
#            reader zeniba_wifi.boot_read() reads /system/wifi.json and logs
#            one line without SSIDs or keys. It never writes or joins. The
#            save API, the guest facade and the explicit reconnect are in
#            the same module for U01, U03 and U04. One patch to the pinned
#            vfs_fat_file.c: a FAT file whose close() fails is closed anyway,
#            so no finaliser, collection or soft-reset sweep retries it
#            later. Nothing S03 or an earlier image builds changes.
# hostTests: the four S06 fixtures and fifteen mutants on the pinned unix
#            port with the S03 storage drivers, the pinned mbedTLS and the
#            same patch, plus the late-close fixture on an unpatched build
#            as a control. The network fixture runs the P07 service and
#            badge port against two P06 servers, one per simulated network.
# check:     artifact audit of the image against S03.
#
# docs/network-config.md describes the behaviour, the interfaces and the tests.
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
  # Applied with `patch -p1` inside the pinned micropython tree, by the image
  # build and by the host tests' patched unix port.
  closePatch = ./c/vfs-fat-close-invalidates.patch;

  image = s03.overrideAttrs (old: {
    pname = "tufty2350-zeniba-s06-netconfig";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-s06";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-s06";
    objectSeed = s03.objects;

    passthru = old.passthru // {
      s03 = s03;
    };

    # Runs after the P04, P07, P08, S02 and S03 edits.
    postUnpack = old.postUnpack + ''

      # ZenibaOS S06: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)"|"Pimoroni Tufty 2350 (ZenibaOS S06 netconfig)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS S06 netconfig' $board/mpconfigboard.h

      # main.py gains the boot reader. Replace only the file S03 installed,
      # so a change upstream of S06 fails here instead of being overwritten
      # unseen. zeniba_net, which reconnect() uses, is frozen since P07.
      cmp tufty2350/modules/common/main.py ${../volumes/main.py}
      install -m644 ${./main.py} tufty2350/modules/common/main.py
      cmp tufty2350/modules/zeniba/zeniba_volumes.py ${../volumes/zeniba_volumes.py}
      test -f tufty2350/modules/zeniba/zeniba_net.py
      test ! -e tufty2350/modules/zeniba/zeniba_wifi.py
      install -m644 ${./zeniba_wifi.py} tufty2350/modules/zeniba/zeniba_wifi.py

      # A FAT file whose f_close() fails is closed anyway, so its finaliser,
      # a later collection or the soft-reset sweep never retries the close
      # through a FATFS that vfs_fat_umount() left live. The Wi-Fi save
      # relies on it; docs/network-config.md explains why.
      need $mp/extmod/vfs_fat_file.c '        // if fs==NULL then the file is closed and in that case this method is a no-op'
      patch -d $mp -p1 --forward --no-backup-if-mismatch < ${closePatch}
      need $mp/extmod/vfs_fat_file.c '                // ZenibaOS S06: the file is closed even when f_close() fails.'
      need $mp/extmod/vfs_fat_file.c '                self->fp.obj.fs = NULL;'
      test "$(grep -c 'self->fp.obj.fs = NULL;' $mp/extmod/vfs_fat_file.c)" -eq 1
      cp $mp/extmod/vfs_fat_file.c "$NIX_BUILD_TOP/s06-vfs_fat_file.c"
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      python3 -I ${../storage/layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-s06-netconfig.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-s06-netconfig.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-s06-netconfig.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-s06-netconfig.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      # Provenance of the one C change: the patch and the patched file built.
      install -Dm444 ${closePatch} $out/share/zenibaos/vfs-fat-close-invalidates.patch
      install -Dm444 "$NIX_BUILD_TOP/s06-vfs_fat_file.c" $out/share/zenibaos/vfs_fat_file.c
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The S03 image's notices. S06 adds no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${s03}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime and services, V1 storage and the saved network configuration (S06)";
    };
  });

  # The pinned tree with its submodules, so the unix port builds mbedTLS.
  mpTree = "${reference.buildRoot}/micropython";

  hostTests = pkgs.stdenv.mkDerivation {
    name = "netconfig-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./main.py
        ./zeniba_wifi.py
        ./c
        ./test
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake/zeniba_p08.py
        ../volumes/test/fake/shadowlog.py
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../network-service/zeniba_net.py
        ../network-service/zeniba_net_device.py
        ../../tools/paced-fixture/fixture.py
        ../../firmware/storage/zeniba_layout.h
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [
      pkgs.python3
      pkgs.openssl
    ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      cp -R --no-preserve=mode ${mpTree} mp
      cp -R experiment/netconfig/test/unix-variant mp/ports/unix/variants/zeniba-netcfg
      make -C mp/mpy-cross -j"$NIX_BUILD_CORES" > build-log 2>&1 || { cat build-log; exit 1; }
      # The control: the pinned FAT driver as S03 and earlier images have it.
      make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=zeniba-netcfg BUILD=build-control >> build-log 2>&1 \
        || { cat build-log; exit 1; }
      # The port the fixtures run on carries the image's patch.
      patch -d mp -p1 --forward --no-backup-if-mismatch < experiment/netconfig/c/vfs-fat-close-invalidates.patch
      make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=zeniba-netcfg >> build-log 2>&1 || { cat build-log; exit 1; }
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      tests=$(mktemp -d "$TMPDIR/tests.XXXXXX")
      # The image's boot path: S06 main.py and zeniba_wifi, S03 _boot_fat.py
      # and volumes, S02 zeniba_storage, P07 service and badge port.
      cp experiment/netconfig/main.py experiment/netconfig/zeniba_wifi.py \
        experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py \
        experiment/volumes/zeniba_settings.py experiment/volumes/zeniba_recovery.py \
        experiment/storage/zeniba_storage.py experiment/network-service/zeniba_net.py \
        experiment/network-service/zeniba_net_device.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py "$fakes/"
      cp experiment/netconfig/test/*.py experiment/volumes/test/s03_harness.py "$tests/"
      status=0
      python3 -I "$tests/run.py" --upy mp/ports/unix/build-zeniba-netcfg/micropython \
        --control-upy mp/ports/unix/build-control/micropython \
        --src "$src" --fakes "$fakes" --fixture tools/paced-fixture/fixture.py --log logs > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      for t in wifi_storage wifi_boot wifi_network wifi_deferred_close; do
        grep -qx "ok   fixture $t" test-log
      done
      grep -qx 'ok   control wifi_deferred_close on the unpatched port' test-log
      test "$(grep -c '^ok   mutant ' test-log)" -eq 15
      test "$(grep -c '^ok   server [AB]: ' test-log)" -ge 9
      grep -qx 's06 host tests: ok' test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-s06-netconfig"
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
          --p07-audit ${../network-service/audit.py} --s03-audit ${../volumes/audit.py} \
          --patch ${closePatch} \
          --modules ${./main.py} ${./zeniba_wifi.py} \
          --s03-modules ${../volumes/_boot_fat.py} ${../volumes/zeniba_volumes.py} \
            ${../volumes/zeniba_settings.py} ${../volumes/zeniba_recovery.py} \
          --out "$out"
      '';
in
{
  inherit image hostTests check;
}
