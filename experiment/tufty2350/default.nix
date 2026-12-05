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
      ../../firmware/runtime/zeniba_relay.c
      ../../firmware/runtime/zeniba_relay.h
      ../../firmware/runtime/zeniba_runtime.c
      ../../firmware/runtime/zeniba_safepoint.h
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
    # Retire core 1 at a safepoint before main.c tears down the services it
    # may be using. zeniba_runtime.c defines the hook.
    cat >> $h <<'EOF'

    // ZenibaOS P04: stop the core 1 thread at a safepoint before a soft reset.
    extern void zeniba_soft_reset_begin(void);
    #define MICROPY_BOARD_START_SOFT_RESET() zeniba_soft_reset_begin()
    EOF

    # The collector in zeniba_runtime.c replaces the port's gc_collect()
    # body and reads the allocation and finaliser tables directly
    # (zeniba_safepoint.h). Fail the build if the pinned sources it relies on
    # change. Each line must appear exactly as written.
    need() {
      grep -qxF -- "$2" "$1" || { echo "pinned source changed: $1 lacks: $2" >&2; exit 1; }
    }
    mp=micropython
    need $mp/ports/rp2/main.c 'void gc_collect(void) {'
    need $mp/ports/rp2/main.c '    gc_collect_start();'
    need $mp/ports/rp2/main.c '    gc_helper_collect_regs_and_stack();'
    need $mp/ports/rp2/main.c '    mp_thread_gc_others();'
    need $mp/ports/rp2/main.c '    gc_collect_end();'
    test "$(sed -n '/^void gc_collect(void) {$/,/^}$/p' $mp/ports/rp2/main.c | wc -l)" -eq 8
    need $mp/ports/rp2/main.c '        MICROPY_BOARD_START_SOFT_RESET();'
    need $mp/ports/rp2/main.c '        mp_thread_deinit();'
    need $mp/py/gc.c '#define AT_HEAD (1)'
    need $mp/py/gc.c '#define BLOCKS_PER_ATB (4)'
    need $mp/py/gc.c '#define BLOCK_SHIFT(block) (2 * ((block) & (BLOCKS_PER_ATB - 1)))'
    need $mp/py/gc.c '#define ATB_GET_KIND(area, block) (((area)->gc_alloc_table_start[(block) / BLOCKS_PER_ATB] >> BLOCK_SHIFT(block)) & 3)'
    need $mp/py/gc.c '#define PTR_FROM_BLOCK(area, block) (((block) * BYTES_PER_BLOCK + (uintptr_t)area->gc_pool_start))'
    need $mp/py/gc.c '#define BLOCKS_PER_FTB (8)'
    need $mp/py/gc.c '#define FTB_GET(area, block) ((area->gc_finaliser_table_start[(block) / BLOCKS_PER_FTB] >> ((block) & 7)) & 1)'
    need $mp/py/gc.c '#define FTB_CLEAR(area, block) do { area->gc_finaliser_table_start[(block) / BLOCKS_PER_FTB] &= (~(1 << ((block) & 7))); } while (0)'
    # The finaliser pass runs __del__ only for unmarked heads, before the
    # sweep frees them. gc_realloc() is the only caller of gc_free() inside
    # gc.c, so wrapping both from outside covers every explicit free.
    need $mp/py/gc.c '    gc_sweep_run_finalisers();'
    need $mp/py/gc.c '                    if (ATB_GET_KIND(area, block) == AT_HEAD) {'
    test "$(grep -cE '^ +gc_free\(' $mp/py/gc.c)" -eq 2
    test "$(grep -cE '^ +gc_free\(ptr_in\);$' $mp/py/gc.c)" -eq 2
    # The thread state of a core 1 thread lives in modthread's thread_entry
    # frame, which retire_inject_here() relies on.
    need $mp/py/modthread.c '    mp_state_thread_t ts;'
    need $mp/py/modthread.c '    mp_thread_init_state(&ts, args->stack_size, args->dict_locals, args->dict_globals);'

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
