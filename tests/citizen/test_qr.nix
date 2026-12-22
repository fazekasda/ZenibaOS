# Checks of the citizen badge's QR codes, see docs/citizen-qr.md.
#
#   nix build --impure -L -f tests/citizen/test_qr.nix
#
# vm:     test_qr.py on the pinned MicroPython, as the unix port of the loader
#         checks and as a Cortex-M33 build in QEMU.
# shell:  test_qr_shell.py, cqr.py imported by a package under the V1 shell.
#
# The arguments default to the flake of this checkout, so the file runs on its
# own. flake.nix can import it with its own pkgs, rust and reference.
{
  flake ? builtins.getFlake ("git+file://" + toString ../..),
  system ? builtins.currentSystem,
  pkgs ? import flake.inputs.nixpkgs {
    inherit system;
    overlays = [ flake.inputs.rust-overlay.overlays.default ];
  },
  # As in flake.nix, so the ports are the ones its checks build.
  rust ? pkgs.rust-bin.stable."1.94.0".minimal.override {
    extensions = [ "rustfmt" ];
    targets = [
      "thumbv8m.main-none-eabihf"
      "thumbv8m.main-none-eabi"
    ];
  },
  reference ? import ../../reference/tufty2350 { inherit pkgs; },
}:
let
  fs = pkgs.lib.fileset;
  ports = import ../../experiment/unix-ports.nix { inherit pkgs rust reference; };
  python = pkgs.python3.withPackages (ps: [
    ps.numpy
    ps.pillow
    ps.pyzbar
    ps.zxing-cpp
  ]);

  # The pinned tree's QEMU port for the Cortex-M33 instruction set, on the
  # closest machine it supports. The heap options are those of the vendor's
  # mpconfigboard.h and the rp2 port, and -O2 is the rp2 port's.
  firmware = pkgs.stdenv.mkDerivation {
    name = "zeniba-qemu-m33-micropython";
    src = reference.sources.micropython;
    nativeBuildInputs = [
      pkgs.python3
      pkgs.gcc-arm-embedded-13
    ];
    dontConfigure = true;
    dontStrip = true;
    dontPatchELF = true;
    buildPhase = ''
      runHook preBuild
      patchShebangs py tools
      board=ports/qemu/boards/ZENIBA_M33
      mkdir $board
      cat > $board/mpconfigboard.mk <<'BOARD'
      QEMU_ARCH = arm
      QEMU_MACHINE = mps3-an547
      CFLAGS += -mthumb -mcpu=cortex-m33 -mfloat-abi=softfp -mfpu=fpv5-sp-d16
      CFLAGS += -DQEMU_SOC_MPS3 -DCPU_FREQ_HZ=32000000
      CFLAGS += -DMICROPY_HW_MCU_NAME='"Cortex-M33"'
      CFLAGS += -DMICROPY_BYTES_PER_GC_BLOCK=32 -DMICROPY_GC_NO_SCAN=1 -DMICROPY_OPT_COMPUTED_GOTO=1
      COPT = -O2 -DNDEBUG
      LDSCRIPT = mcu/arm/mps3.ld
      SRC_BOARD_O = shared/runtime/gchelper_generic.o
      MPY_CROSS_FLAGS += -march=armv7emsp
      SUPPORTS_HARDWARE_FP_SINGLE = 1
      BOARD
      make -C ports/qemu -j"$NIX_BUILD_CORES" BOARD=ZENIBA_M33 FROZEN_MANIFEST= MICROPY_HEAP_SIZE=1572864 \
        MICROPY_VFS_ROM_IOCTL=0 > build-log 2>&1 || { tail -50 build-log; exit 1; }
      runHook postBuild
    '';
    installPhase = ''
      install -Dm444 ports/qemu/build-ZENIBA_M33/firmware.elf "$out/firmware.elf"
    '';
  };

  vm = pkgs.runCommand "citizen-qr-vm-tests" { nativeBuildInputs = [ python ]; } ''
    cp ${./test_qr.py} test_qr.py
    cp ${./test_qr_vm.py} test_qr_vm.py
    python3 ./test_qr.py --cqr ${../../apps/citizen/cqr.py} --upy ${ports.loader}/bin/micropython \
      --qrencode ${pkgs.lib.getExe' pkgs.qrencode "qrencode"} \
      --qemu ${pkgs.qemu}/bin/qemu-system-arm --firmware ${firmware}/firmware.elf | tee test-log
    grep -qx "citizen qr: ok" test-log
    install -Dm444 test-log "$out/test-log"
  '';
  # The shell fixtures' port, modules and stand-ins, as in
  # experiment/refapps/default.nix, with cqr.py for run.py to mutate.
  shell = pkgs.stdenv.mkDerivation {
    name = "citizen-qr-shell-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ../../apps/citizen/cqr.py
        ./test_qr_shell.py
        ./test_qr_shell_mutants.py
        ../../experiment/launcher/main.py
        ../../experiment/launcher/zeniba_shell.py
        ../../experiment/launcher/zeniba_ui.py
        ../../experiment/launcher/test/run.py
        ../../experiment/launcher/test/shellkit.py
        ../../experiment/launcher/test/fake
        ../../experiment/packages/zeniba_packages.py
        ../../experiment/netconfig/zeniba_wifi.py
        ../../experiment/network-service/zeniba_net.py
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
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/{launcher,volumes,storage,usbdisk,packages,netconfig,network-service}/*.py "$src/"
      mkdir -p "$src/apps/citizen"
      cp apps/citizen/cqr.py "$src/apps/citizen/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      python3 -I experiment/launcher/test/run.py --upy ${ports.shell}/bin/micropython \
        --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
        --fixture tests/citizen/test_qr_shell.py --mutants tests/citizen/test_qr_shell_mutants.py \
        --log logs --jobs "$NIX_BUILD_CORES" 2>&1 | tee test-log
      grep -qx "test_qr_shell host tests: ok" test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };
in
{
  inherit firmware vm shell;
}
