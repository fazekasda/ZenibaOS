# Checks of the citizen badge's QR codes, see docs/citizen-qr.md.
#
#   nix build --impure -L -f tests/citizen/test_qr.nix
#
# vm:     test_qr.py on the pinned MicroPython, as the unix port of the loader
#         checks and as a Cortex-M33 build in QEMU.
# shell:  test_qr_shell.py, cqr.py imported by a package under the V1 shell.
#
# flake.nix imports it with its own pkgs, rust and reference, as the checks
# citizen-qr-vm-tests and citizen-qr-shell-tests. The arguments default to the
# flake of this checkout, so the file also runs on its own.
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

  shell = import ./shell.nix {
    inherit pkgs;
    port = ports.shell;
    name = "citizen-qr-shell-tests";
    fixture = "test_qr_shell";
    app = [ ../../apps/citizen/cqr.py ];
  };
in
{
  inherit firmware vm shell;
}
