# ZenibaOS S02 partition layout and flash coordination (task S02).
#
# image:     the P08 lifecycle candidate (P04 runtime, P05 loader, P07
#            network service, P02 board services) with the V1 flash layout
#            and the flash service linked in:
#              * firmware/storage as the `_zeniba_flash` user C module, with
#                flash_range_erase/program wrapped and the layout linker
#                assertions;
#              * rp2_flash.c and msc_disk.c routed through the service
#                (c/rp2-flash-service.patch);
#              * rp2.Flash() covering exactly the public and private
#                partitions, and _boot_fat.py mounting the private littlefs
#                at its new size;
#              * the SDK lockout victim's FIFO push forced inline, so a
#                parked core runs no flash code after its echo;
#              * zeniba_s02.py frozen as the on-device bench.
#            The build fails if the ELF or any UF2 block leaves its partition.
# hostTests: the service against a simulated two-core RP2350 (QMI, DMA,
#            lockout, P04 parking), a littlefs settings save under load,
#            the layout/linker consistency check and five mutants.
# check:     artifact audit of the image against P08 (layout.py on this and
#            earlier images, call graph and RAM placement, routing).
#
# docs/storage.md describes the layout, the service and the bench procedure.
{
  pkgs,
  lifecycle,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  p08 = lifecycle.image;

  storageSrc = fs.toSource {
    root = ../../firmware/storage;
    fileset = fs.unions [
      ../../firmware/storage/micropython.cmake
      ../../firmware/storage/modzeniba_flash.c
      ../../firmware/storage/zeniba_flash.c
      ../../firmware/storage/zeniba_flash.h
      ../../firmware/storage/zeniba_flash_dma.h
      ../../firmware/storage/zeniba_flash_port.h
      ../../firmware/storage/zeniba_flash_rp2.c
      ../../firmware/storage/zeniba_layout.h
      ../../firmware/storage/zeniba_layout.ld
    ];
  };
  servicePatch = ./c/rp2-flash-service.patch;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;

  image = p08.overrideAttrs (old: {
    pname = "tufty2350-zeniba-s02-storage";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-s02";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-s02";

    passthru = old.passthru // {
      inherit storageSrc servicePatch;
      p08 = p08;
    };

    nativeBuildInputs = old.nativeBuildInputs ++ [ pkgs.patch ];

    # Runs after the P04, P07 and P08 edits, so every check and patch they
    # make still applies.
    postUnpack = old.postUnpack + ''

      # ZenibaOS S02: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS P08 lifecycle)"|"Pimoroni Tufty 2350 (ZenibaOS S02 storage)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS S02 storage' $board/mpconfigboard.h

      # The layout (firmware/storage/zeniba_layout.h): rp2.Flash() covers the
      # public and private partitions, 0x300000..0xffe000, and ROMFS stays
      # the 1 MiB below it. The reserved 8 KiB tail is outside every block
      # device. zeniba_flash_rp2.c and zeniba_layout.ld check the values.
      c=$board/mpconfigboard.cmake
      grep -qF 'math(EXPR MICROPY_HW_FLASH_STORAGE_BYTES "(14 * 1024 * 1024) - ''${MICROPY_HW_ROMFS_BYTES}")' $c
      sed -i 's|math(EXPR MICROPY_HW_FLASH_STORAGE_BYTES "(14 \* 1024 \* 1024) - \''${MICROPY_HW_ROMFS_BYTES}")|math(EXPR MICROPY_HW_FLASH_STORAGE_BYTES "0xCFE000") # ZenibaOS S02: public + private, zeniba_layout.h|' $c
      grep -qF 'math(EXPR MICROPY_HW_FLASH_STORAGE_BYTES "0xCFE000") # ZenibaOS S02' $c
      grep -qE '^    math\(EXPR MICROPY_HW_ROMFS_BYTES "1 \* 1024 \* 1024"\)' $c
      cat >> $board/mpconfigboard.h <<'EOF'

      // ZenibaOS S02: rp2.Flash() starts at the public partition, not at the
      // end of flash minus its size, so the reserved tail stays outside it.
      #define MICROPY_HW_FLASH_STORAGE_BASE (0x300000)
      EOF

      # The boot mount sizes the private littlefs from the service's layout.
      # A vendor 1 MiB LittleFS has a different block count, fails to mount
      # and is formatted, as _boot_fat.py does for any unmountable volume.
      need tufty2350/modules/common/_boot_fat.py 'LFS_SIZE = 1024 * 1024  # 1MB root filesystem'
      sed -i 's|^LFS_SIZE = 1024 \* 1024  # 1MB root filesystem$|from _zeniba_flash import PRIVATE_BYTES as LFS_SIZE  # ZenibaOS S02: zeniba_layout.h|' \
        tufty2350/modules/common/_boot_fat.py
      need tufty2350/modules/common/_boot_fat.py 'from _zeniba_flash import PRIVATE_BYTES as LFS_SIZE  # ZenibaOS S02: zeniba_layout.h'
      need tufty2350/modules/common/_boot_fat.py 'bdev = rp2.Flash(start=0, len=USER_FLASH_SIZE - LFS_SIZE)'

      # Route the port's erase and program through the service. The patch
      # replaces the vendor critical section, checks block-device ranges
      # and limits USB disk mode to the public partition.
      need $mp/ports/rp2/rp2_flash.c 'static uint32_t begin_critical_flash_section(void) {'
      need $mp/ports/rp2/msc_disk.c '    flash_range_erase(FLASH_BASE_ADDR + lba * BLOCK_SIZE, count * BLOCK_SIZE);'
      patch -d $mp -p1 --forward --no-backup-if-mismatch < ${servicePatch}
      ! grep -q 'begin_critical_flash_section\|end_critical_flash_section\|flash_range_' $mp/ports/rp2/rp2_flash.c
      ! grep -q 'flash_range_\|save_and_disable_interrupts' $mp/ports/rp2/msc_disk.c
      test "$(grep -c '#include "zeniba_flash.h"' $mp/ports/rp2/rp2_flash.c $mp/ports/rp2/msc_disk.c | grep -c ':1$')" -eq 2

      # The lockout victim's handler runs from RAM but called the FIFO push
      # out of line, and the compiler put that copy in flash: after its echo
      # the parked core still fetched `sev; bx lr` from flash while the
      # writer could already be erasing. Force it inline.
      mh=$mp/lib/pico-sdk/src/rp2_common/pico_multicore/include/pico/multicore.h
      need $mh 'static inline void multicore_fifo_push_blocking_inline(uint32_t data) {'
      sed -i 's|^static inline void multicore_fifo_push_blocking_inline(uint32_t data) {$|__force_inline static void multicore_fifo_push_blocking_inline(uint32_t data) { // ZenibaOS S02|' $mh
      need $mh '__force_inline static void multicore_fifo_push_blocking_inline(uint32_t data) { // ZenibaOS S02'

      cat >> $board/usermodules.cmake <<EOF

      # ZenibaOS S02: flash service and layout.
      include(${storageSrc}/micropython.cmake)
      EOF

      install -Dm644 ${./zeniba_s02.py} tufty2350/modules/zeniba/zeniba_s02.py
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      # The layout is part of the build: the ELF must end inside the
      # firmware partition and every UF2 block must land there, apart from
      # the RP2350-E10 block, which must target the reserved tail.
      python3 -I ${./layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-s02-storage.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-s02-storage.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-s02-storage.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-s02-storage.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The P08 image's notices. S02 adds no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${p08}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime, board and network services, V1 flash layout and flash service (S02)";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "storage-host-tests";
    src = fs.toSource {
      root = ../../firmware/storage;
      fileset = fs.unions [
        ../../firmware/storage/tests
        ../../firmware/storage/zeniba_flash.c
        ../../firmware/storage/zeniba_flash.h
        ../../firmware/storage/zeniba_flash_dma.h
        ../../firmware/storage/zeniba_flash_port.h
        ../../firmware/storage/zeniba_layout.h
        ../../firmware/storage/zeniba_layout.ld
      ];
    };
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      sh tests/build.sh ${reference.buildRoot}/micropython/lib/littlefs "$TMPDIR/out" > build-log 2>&1 || { cat build-log; exit 1; }
      status=0
      sh tests/run.sh "$TMPDIR/out" zeniba_layout.ld > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'host_flash: ok' test-log
      grep -qx 'host_layout: ok' test-log
      test "$(grep -c '^ok   mutant ' test-log)" -eq 5
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-s02-storage"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --p08 ${p08} --reference ${reference} \
          --layout ${./layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} --out "$out"
      '';
in
{
  inherit image hostTests check;
}
