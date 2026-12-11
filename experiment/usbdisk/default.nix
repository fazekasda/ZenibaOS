# ZenibaOS S05 exclusive USB mass storage (task S05).
#
# image:     the S03 volumes image with exclusive USB disk mode:
#              * firmware/usbdisk as the `_zeniba_disk` user C module: who
#                owns the public partition (firmware, USB host, nobody after
#                eject), the export checks and the rp2.Flash gate;
#              * firmware/usbdisk/msc_disk.c replacing the port's file: the
#                disk is NOT READY unless the host owns it, SYNCHRONIZE CACHE
#                passes, eject resets into a normal boot;
#              * rp2.Flash refusing the public partition while the host owns
#                it, and rp2.enable_msc() routed through the export checks
#                (c/rp2-usb-disk.patch);
#              * TinyUSB checking a whole READ10/WRITE10 range before its
#                data stage (c/tinyusb-msc-range.patch);
#              * zeniba_disk.py, main.py (disk-mode boot first) and a vendor
#                _msc.py that asks for disk mode instead of exporting inline.
#            The build fails if the ELF or any UF2 block leaves its partition.
# hostTests: the class driver, msc_disk.c and zeniba_disk.c over the S02
#            flash service on the simulated RP2350, with five mutants.
# bootTests: disk_mode.py and six mutants on the pinned unix port with the
#            badge's zeniba_disk.c built in, then session.py: copy, hash,
#            interrupted copy at every 4 KiB block in two orders, repair and
#            host format through mtools and dosfstools, TinyUSB and the
#            pinned FAT and littlefs.
# check:     artifact audit of the image against S03.
#
# docs/usb-disk.md describes the behaviour, the interfaces and the tests.
{
  pkgs,
  volumes,
  storage,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  s03 = volumes.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;

  diskSrc = fs.toSource {
    root = ../../firmware/usbdisk;
    fileset = fs.unions [
      ../../firmware/usbdisk/micropython.cmake
      ../../firmware/usbdisk/modzeniba_disk.c
      ../../firmware/usbdisk/msc_disk.c
      ../../firmware/usbdisk/zeniba_disk.c
      ../../firmware/usbdisk/zeniba_disk.h
    ];
  };
  portPatch = ./c/rp2-usb-disk.patch;
  tinyusbPatch = ./c/tinyusb-msc-range.patch;

  image = s03.overrideAttrs (old: {
    pname = "tufty2350-zeniba-s05-usbdisk";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-s05";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-s05";
    objectSeed = s03.objects;

    passthru = old.passthru // {
      inherit diskSrc portPatch tinyusbPatch;
      s03 = s03;
    };

    # Runs after the P04, P07, P08, S02 and S03 edits.
    postUnpack = old.postUnpack + ''

      # ZenibaOS S05: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)"|"Pimoroni Tufty 2350 (ZenibaOS S05 USB disk)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS S05 USB disk' $board/mpconfigboard.h

      # main.py: a disk-mode boot runs disk mode and nothing else.
      cmp tufty2350/modules/common/main.py ${../volumes/main.py}
      install -m644 ${./main.py} tufty2350/modules/common/main.py
      install -Dm644 ${./zeniba_disk.py} tufty2350/modules/zeniba/zeniba_disk.py
      # The vendor _msc.py exported the disk on top of the running badge.
      test "$(sha256sum < tufty2350/modules/python/_msc.py | cut -d' ' -f1)" \
        = 757be41e43d5da6507f683955085220bd137deed1f05d08c67483cba4b672300
      install -m644 ${./_msc.py} tufty2350/modules/python/_msc.py

      # msc_disk.c: replace only the S02 file this was written against.
      test "$(sha256sum < $mp/ports/rp2/msc_disk.c | cut -d' ' -f1)" \
        = 7ad94b17ee6262d1c3014c16925dc693a8e5efba8474691d9727915d6930bd3b
      install -m644 ${diskSrc}/msc_disk.c $mp/ports/rp2/msc_disk.c

      # rp2.Flash's gate and rp2.enable_msc().
      patch -d $mp -p1 --forward --no-backup-if-mismatch < ${portPatch}
      test "$(grep -c 'zd_firmware_access(self->flash_base + offset' $mp/ports/rp2/rp2_flash.c)" -eq 3
      grep -q 'return zeniba_disk_enable_msc();' $mp/ports/rp2/modrp2.c
      ! grep -q 'rp2_tud_set_msc_ready()) {' $mp/ports/rp2/modrp2.c

      # TinyUSB: the whole READ10/WRITE10 range before any data moves.
      tu=$mp/lib/tinyusb/src/class/msc/msc_device.c
      patch -d $mp/lib/tinyusb -p1 --forward --no-backup-if-mismatch < ${tinyusbPatch}
      test "$(grep -c 'tud_msc_rdwr10_check_cb' $tu)" -eq 2

      cat >> $board/usermodules.cmake <<EOF

      # ZenibaOS S05: exclusive USB disk mode.
      include(${diskSrc}/micropython.cmake)
      EOF
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      python3 -I ${../storage/layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-s05-usbdisk.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-s05-usbdisk.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-s05-usbdisk.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-s05-usbdisk.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The S03 image's notices; msc_disk.c keeps its MIT header.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${s03}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime and services, V1 flash layout, public volume, boot selections, storage recovery and exclusive USB disk mode (S05)";
    };
  });

  tinyusbTrees = pkgs.runCommand "s05-tinyusb-trees" { nativeBuildInputs = [ pkgs.patch ]; } ''
    for t in s02 s05; do
      cp -R --no-preserve=mode ${reference.buildRoot}/micropython/lib/tinyusb $out-$t 2>/dev/null || true
    done
    mkdir -p $out
    for t in s02 s05; do
      cp -R --no-preserve=mode ${reference.buildRoot}/micropython/lib/tinyusb $out/$t
      patch -s -d $out/$t -p1 < ${storage.image.passthru.tinyusbPatch}
    done
    patch -s -d $out/s05 -p1 < ${tinyusbPatch}
  '';

  hostTests = pkgs.stdenv.mkDerivation {
    name = "usbdisk-host-tests";
    src = fs.toSource {
      root = ../../firmware;
      fileset = fs.unions [
        ../../firmware/usbdisk
        ../../firmware/storage
      ];
    };
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      sh usbdisk/tests/build.sh "$TMPDIR/out" ${tinyusbTrees}/s05/src ${tinyusbTrees}/s02/src > build-log 2>&1 \
        || { cat build-log; exit 1; }
      status=0
      sh usbdisk/tests/run.sh "$TMPDIR/out" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'host_disk: ok' test-log
      test "$(grep -c '^ok   mutant ' test-log)" -eq 5
      grep -qx 'usbdisk host tests: ok' test-log
      cp "$TMPDIR/out/host_disk" host_disk
      runHook postBuild
    '';
    installPhase = ''
      mkdir -p "$out/bin"
      cp test-log "$out/"
      cp host_disk "$out/bin/"
    '';
  };

  bootTests = pkgs.stdenv.mkDerivation {
    name = "usbdisk-boot-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./main.py
        ./zeniba_disk.py
        ./test
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../storage/test/unix-variant
        ../../firmware/storage/zeniba_layout.h
        ../../firmware/storage/zeniba_flash.h
        ../../firmware/usbdisk
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [
      pkgs.python3
      pkgs.mtools
      pkgs.dosfstools
    ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      cp -R --no-preserve=mode ${reference.sources.micropython} mp
      cp -R experiment/storage/test/unix-variant mp/ports/unix/variants/zeniba-storage
      make -C mp/mpy-cross -j"$NIX_BUILD_CORES" > build-log 2>&1 || { cat build-log; exit 1; }
      make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=zeniba-storage \
        USER_C_MODULES="$PWD/firmware/usbdisk/tests/unix" >> build-log 2>&1 || { cat build-log; exit 1; }
      upy=$PWD/mp/ports/unix/build-zeniba-storage/micropython
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_*.py experiment/storage/zeniba_storage.py \
        experiment/usbdisk/main.py experiment/usbdisk/zeniba_disk.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py "$fakes/"
      status=0
      python3 -I experiment/usbdisk/test/run.py --upy "$upy" --src "$src" --fakes "$fakes" \
        --voltest experiment/volumes/test --log logs > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'disk_mode: ok' test-log
      test "$(grep -c '^ok   mutant ' test-log)" -eq 6
      grep -qx 's05 disk_mode tests: ok' test-log
      python3 -I experiment/usbdisk/test/session.py --upy "$upy" --src "$src" --fakes "$fakes" \
        --voltest experiment/volumes/test --host-disk ${hostTests}/bin/host_disk \
        --work "$TMPDIR/session" > session-log 2>&1 || status=$?
      grep -v '^ok ' session-log
      tail -n 2 session-log
      [ "$status" -eq 0 ]
      grep -qx 'session: ok' session-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log session-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-s05-usbdisk"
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
          --modules ${./main.py} ${./zeniba_disk.py} ${../volumes/zeniba_volumes.py} ${../volumes/zeniba_recovery.py} \
          --out "$out"
      '';
in
{
  inherit image hostTests bootTests check;
}
