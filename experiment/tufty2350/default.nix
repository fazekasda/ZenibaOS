# ZenibaOS P04 experiment image: the pinned Tufty 3.1.1 reference build with
# RP2 threading enabled, PicoVector's core 1 rendering disabled, and the
# ZenibaOS runtime adapter plus Rust supervisor linked in as a MicroPython
# user C module. docs/threaded-vm.md describes the changes and how to test it.
#
# It reuses every pinned source and build step of ../../reference/tufty2350.
# Only the board configuration below and the frozen main.py differ.
{
  pkgs,
  rust,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;

  rustTarget = "thumbv8m.main-none-eabi";

  # The supervisor for the vendor's soft-float calling convention. The crate
  # contains no floating-point code, so the target's lack of FPU instructions
  # costs nothing.
  #
  # A Rust staticlib also carries compiler_builtins, whose weak memcpy, float
  # conversions and libm functions would otherwise satisfy references from the
  # vendor C code. The archive is therefore partially linked into one object
  # that keeps its helpers private and exports only the zeniba_sv_* functions.
  runtimeLib = pkgs.stdenvNoCC.mkDerivation {
    pname = "zenibaos-runtime-${rustTarget}";
    version = "0.1.0-dev";
    src = fs.toSource {
      root = ../../firmware;
      fileset = fs.unions [
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.gcc-arm-embedded-13
    ];
    dontConfigure = true;
    # Host strip would rewrite the Arm archive.
    dontFixup = true;
    buildPhase = ''
      runHook preBuild
      export CARGO_HOME="$TMPDIR/cargo-home"
      cargo build --frozen --release --features vm --target ${rustTarget} --target-dir "$TMPDIR/target"
      staticlib="$TMPDIR/target/${rustTarget}/release/libzenibaos.a"
      arm-none-eabi-nm -g --defined-only "$staticlib" \
        | awk '$2 == "T" && $3 ~ /^zeniba_sv_/ { print $3 }' | sort -u > exports
      test "$(wc -l < exports)" -ge 10
      # Pull in only the archive members the exports need, then hide every
      # other global symbol.
      arm-none-eabi-ld -r $(sed 's/^/-u /' exports) "$staticlib" -o zenibaos.o
      arm-none-eabi-objcopy --keep-global-symbols=exports zenibaos.o
      arm-none-eabi-ar rcsD libzenibaos.a zenibaos.o
      runHook postBuild
    '';
    installPhase = ''
      runHook preInstall
      install -Dm444 libzenibaos.a "$out/lib/libzenibaos.a"
      install -Dm444 exports "$out/share/zenibaos/exports"
      runHook postInstall
    '';
  };

  runtimeSrc = fs.toSource {
    root = ../../firmware/runtime;
    fileset = fs.unions [
      ../../firmware/runtime/micropython.cmake
      ../../firmware/runtime/zeniba_runtime.c
      ../../firmware/runtime/zeniba_supervisor.h
    ];
  };
in
reference.overrideAttrs (old: {
  pname = "tufty2350-zeniba-p04-experiment";

  # Reported as the MicroPython version, so a serial log names this image.
  MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-p04";
  MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-p04";

  passthru = old.passthru // {
    inherit runtimeLib runtimeSrc rustTarget;
  };

  # Every edit fails the build if the vendor file no longer matches.
  postUnpack = ''
    board=tufty2350/board

    # The board header (CRLF, no include guard) defines MICROPY_PY_THREAD (0).
    # Dropping that line restores the rp2 port defaults: MICROPY_PY_THREAD (1)
    # and MICROPY_PY_THREAD_GIL (0).
    h=$board/mpconfigboard.h
    sed -i -E \
      -e 's|^#define MICROPY_PY_THREAD +\(0\)\r?$|// ZenibaOS P04: rp2 port defaults, MICROPY_PY_THREAD (1) and MICROPY_PY_THREAD_GIL (0)|' \
      -e 's|^(#define MICROPY_HW_BOARD_NAME +)"Pimoroni Tufty 2350"(\r?)$|\1"Pimoroni Tufty 2350 (ZenibaOS P04 experiment)"\2|' \
      $h
    ! grep -q '^#define MICROPY_PY_THREAD\b' $h
    grep -q 'ZenibaOS P04 experiment' $h

    # Core 1 belongs to the worker dispatcher, so PicoVector renders on core 0.
    substituteInPlace $board/usermodules.cmake \
      --replace-fail 'set(PV_DUAL_CORE ON)' 'set(PV_DUAL_CORE OFF) # ZenibaOS P04'
    cat >> $board/usermodules.cmake <<EOF

    # ZenibaOS P04 runtime adapter and Rust supervisor.
    set(ZENIBA_RUST_LIB ${runtimeLib}/lib/libzenibaos.a)
    include(${runtimeSrc}/micropython.cmake)
    EOF

    # Freeze the experiment and replace the vendor launcher entry point.
    install -Dm644 ${./zeniba_experiment.py} tufty2350/modules/zeniba/zeniba_experiment.py
    test -f tufty2350/modules/common/main.py
    install -m644 ${./main.py} tufty2350/modules/common/main.py
    printf '\nfreeze("../modules/zeniba/")\n' >> $board/manifest.py
  '';

  # Only the firmware. The ROMFS and FAT images would be the vendor's.
  buildPhase = ''
    runHook preBuild
    cmake --build build-tufty --target firmware -j"$NIX_BUILD_CORES"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    b=build-tufty
    install -Dm444 $b/firmware.elf $out/zenibaos-p04-experiment.elf
    install -Dm444 $b/firmware.elf.map $out/zenibaos-p04-experiment.elf.map
    install -Dm444 $b/firmware.dis $out/zenibaos-p04-experiment.dis
    install -Dm444 $b/firmware.uf2 $out/zenibaos-p04-experiment.uf2
    install -Dm444 ${runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${rustTarget}.a
    install -Dm444 ${../../LICENSE} $out/share/licenses/zenibaos/LICENSE
    cp -R --no-preserve=mode ${reference}/share/licenses/. $out/share/licenses/
    runHook postInstall
  '';

  meta = old.meta // {
    description = "Tufty 2350 v3.1.1 firmware with threaded MicroPython and the ZenibaOS P04 runtime adapter";
  };
})
