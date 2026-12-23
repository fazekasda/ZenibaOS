# ZenibaOS experiment images: the pinned Tufty 3.1.1 reference build with
# RP2 threading enabled, PicoVector's core 1 rendering disabled, and the
# ZenibaOS runtime adapter plus Rust supervisor linked in as a MicroPython
# user C module. docs/threaded-vm.md describes the changes and how to test
# them.
#
# `variant` selects the frozen experiment: "p04" runs the threaded VM
# experiment (zeniba_experiment.py), "p05" the per-instance loader experiment
# (zeniba_p05.py, docs/instance-loader.md). Both link the same runtime.
#
# It reuses every pinned source and build step of ../../reference/tufty2350.
# Only the board configuration below and the frozen main.py differ.
{
  pkgs,
  rust,
  reference,
  variant ? "p04",
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;

  variants = {
    p04 = {
      module = "zeniba_experiment";
      source = ./zeniba_experiment.py;
      main = ./main.py;
      objectSeed = reference.objects;
    };
    p05 = {
      module = "zeniba_p05";
      source = ./zeniba_p05.py;
      main = ./main_p05.py;
      # Only frozen Python and the image's name differ from P04.
      objectSeed = (import ./. { inherit pkgs rust reference; }).objects;
    };
  };
  selected = variants.${variant};
  label = lib.toUpper variant;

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
        # N04 build isolation: this build runs --features vm only, so the
        # opt-in net_native skeleton stays out of its sources.
        (fs.difference ../../firmware/src ../../firmware/src/net)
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
      ../../firmware/runtime/zeniba_loader.c
      ../../firmware/runtime/zeniba_loader.h
      ../../firmware/runtime/zeniba_ipc.c
      ../../firmware/runtime/zeniba_ipc.h
      ../../firmware/runtime/zeniba_ipc_py.c
      ../../firmware/runtime/zeniba_ipc_py.h
      ../../firmware/runtime/zeniba_ops.c
      ../../firmware/runtime/zeniba_ops.h
      ../../firmware/runtime/zeniba_op_open.h
      ../../firmware/runtime/zeniba_relay.c
      ../../firmware/runtime/zeniba_relay.h
      ../../firmware/runtime/zeniba_runtime.c
      ../../firmware/runtime/zeniba_panic.c
      ../../firmware/runtime/zeniba_panic.h
      ../../firmware/runtime/zeniba_heapsample.h
      ../../firmware/runtime/zeniba_safepoint.h
      ../../firmware/runtime/zeniba_supervisor.h
    ];
  };
in
reference.overrideAttrs (old: {
  pname = "tufty2350-zeniba-${variant}-experiment";

  # Reported as the MicroPython version, so a serial log names this image.
  MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-${variant}";
  MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-${variant}";

  # Compiled objects to start from, see ../../reference/tufty2350/object-cache.
  inherit (selected) objectSeed;

  passthru = old.passthru // {
    inherit
      runtimeLib
      runtimeSrc
      rustTarget
      variant
      ;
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
      -e 's|^(#define MICROPY_HW_BOARD_NAME +)"Pimoroni Tufty 2350"(\r?)$|\1"Pimoroni Tufty 2350 (ZenibaOS ${label} experiment)"\2|' \
      $h
    ! grep -q '^#define MICROPY_PY_THREAD\b' $h
    grep -q 'ZenibaOS ${label} experiment' $h
    # zeniba_runtime.c defines the soft reset's retirement of core 1 and the
    # point where launches reopen. main.c calls the first at soft_reset_exit
    # and the second right after mp_init() (below).
    cat >> $h <<'EOF'

    // ZenibaOS P04: stop the core 1 thread at a safepoint before a soft reset,
    // and accept core 1 launches again only once the next VM is initialised.
    extern void zeniba_soft_reset_begin(void);
    extern void zeniba_vm_ready(void);

    // ZenibaOS P05: every import goes through the per-instance loader. It
    // resolves imports made inside an instance's callback against that
    // instance's package and passes all others to the default importer.
    #define mp_builtin___import__ zeniba_import

    // ZenibaOS HF15: boot prints about 1.2 KiB before the host reopens the
    // USB console after a reset. Until then mp_usbd_cdc_tx_strn() overwrites
    // the CDC TX FIFO (256 bytes by default), and tinyusb's overwrite reads
    // the data back out of order once it has wrapped. 2048 bytes keeps the
    // whole boot log, in order. tusb_config.h sets the default under #ifndef
    // and reaches this header first, through py/mpconfig.h.
    #define CFG_TUD_CDC_TX_BUFSIZE (2048)
    EOF
    # py/builtin.h lets a port replace the import handler this way, and
    # mp_import_name() calls it for every import statement.
    need() {
      grep -qxF -- "$2" "$1" || { echo "pinned source changed: $1 lacks: $2" >&2; exit 1; }
    }
    need micropython/py/builtin.h '#ifndef mp_builtin___import__'
    need micropython/py/builtin.h '#define mp_builtin___import__ mp_builtin___import___default'
    need micropython/py/runtime.c '    return mp_builtin___import__(5, args);'
    need micropython/py/builtinimport.c 'MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mp_builtin___import___obj, 1, 5, mp_builtin___import__);'

    # The collector in zeniba_runtime.c replaces the port's gc_collect()
    # body and reads the allocation and finaliser tables directly
    # (zeniba_safepoint.h). Fail the build if the pinned sources it relies on
    # change. Each line must appear exactly as written (need(), above).
    mp=micropython
    need $mp/ports/rp2/main.c 'void gc_collect(void) {'
    need $mp/ports/rp2/main.c '    gc_collect_start();'
    need $mp/ports/rp2/main.c '    gc_helper_collect_regs_and_stack();'
    need $mp/ports/rp2/main.c '    mp_thread_gc_others();'
    need $mp/ports/rp2/main.c '    gc_collect_end();'
    test "$(sed -n '/^void gc_collect(void) {$/,/^}$/p' $mp/ports/rp2/main.c | wc -l)" -eq 8
    need $mp/ports/rp2/main.c '        mp_thread_deinit();'
    # Every soft reset path joins at soft_reset_exit, and the first thing
    # there prints a banner through mp_hal_stdout_tx_strn(), which reaches
    # guest dupterm streams. MICROPY_BOARD_START_SOFT_RESET() runs only after
    # it, so core 1 is retired before the banner instead. The audit checks
    # the linked order in main().
    need $mp/ports/rp2/main.c '    soft_reset_exit:'
    need $mp/ports/rp2/main.c '        mp_printf(MP_PYTHON_PRINTER, "MPY: soft reboot\n");'
    test "$(grep -c '^    soft_reset_exit:$' $mp/ports/rp2/main.c)" -eq 1
    test "$(sed -n '/^    soft_reset_exit:$/{n;p;}' $mp/ports/rp2/main.c)" = '        mp_printf(MP_PYTHON_PRINTER, "MPY: soft reboot\n");'
    sed -i 's|^    soft_reset_exit:$|    soft_reset_exit:\n        zeniba_soft_reset_begin(); // ZenibaOS P04|' $mp/ports/rp2/main.c
    test "$(sed -n '/^    soft_reset_exit:$/{n;p;}' $mp/ports/rp2/main.c)" = '        zeniba_soft_reset_begin(); // ZenibaOS P04'
    # Old-VM Python keeps running after mp_thread_deinit(): mp_usbd_deinit()
    # waits 50 ms in mp_hal_delay_ms(), which runs scheduled callbacks, and
    # gc_sweep_all() runs finalisers. Launches therefore stay closed until
    # the next mp_init() has emptied the scheduler's Python callback queue on
    # a swept heap. mp_init() keeps static C nodes queued across the reset
    # and marks them pending, so zeniba_vm_ready() also forgets finaliser
    # queue entries of the old heap. The audit checks the linked order in
    # main() and the clear in zeniba_vm_ready().
    need $mp/py/runtime.c '        // pending callbacks are on the list, eg from before a soft reset'
    need $mp/py/runtime.c '        MP_STATE_VM(sched_state) = MP_SCHED_PENDING;'
    test "$(grep -c '^        mp_init();$' $mp/ports/rp2/main.c)" -eq 1
    test "$(grep -n -e '^        mp_thread_deinit();$' -e '^        soft_timer_deinit();$' \
      -e '^        mp_usbd_deinit();$' -e '^        gc_sweep_all();$' -e '^        mp_deinit();$' \
      $mp/ports/rp2/main.c | cut -d: -f2 | tr -d ' ' | tr '\n' ' ')" \
      = 'mp_thread_deinit(); soft_timer_deinit(); mp_usbd_deinit(); gc_sweep_all(); mp_deinit(); '
    need $mp/shared/tinyusb/mp_usbd_runtime.c '        mp_hal_delay_ms(50);'
    sed -i 's|^        mp_init();$|        mp_init();\n        zeniba_vm_ready(); // ZenibaOS P04|' $mp/ports/rp2/main.c
    test "$(sed -n '/^        mp_init();$/{n;p;}' $mp/ports/rp2/main.c)" = '        zeniba_vm_ready(); // ZenibaOS P04'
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
    # __wrap_mp_thread_create() replaces the port's mp_thread_create() and
    # core1_entry_wrapper(). It keeps their contract (stack sizes, return
    # value, core1_entry set while core 1 may run Python) and the wrapper's
    # per-core setup. The port's mp_thread_gc_others() roots its own
    # core1_stack and core1_arg, which stay NULL; the adapter roots core 1's
    # stack and argument itself.
    t=$mp/ports/rp2/mpthreadport.c
    need $t 'core_entry_func_t core1_entry = NULL;'
    need $t '        *stack_size = 4096; // default stack size'
    need $t '        *stack_size = 2048; // minimum stack size'
    need $t '    *stack_size -= 512;'
    need $t '    return 2; // mp_thread_get_id() result for core 1'
    need $t '    multicore_lockout_victim_init();'
    need $t '    pendsv_init();'
    need $t '        core1_entry(core1_arg);'
    need $t '        gc_collect_root((void **)&core1_stack, 1);'
    need $t '        gc_collect_root((void **)&core1_arg, 1);'
    need $t '    mp_thread_recursive_mutex_lock(&MP_STATE_MEM(gc_mutex), 1);'
    need $t '    multicore_reset_core1();'
    need $mp/py/modthread.c '    return mp_obj_new_int_from_uint(mp_thread_create(thread_entry, th_args, &th_args->stack_size));'
    # Flash writes lock core 1 out only while core1_entry is set. The SDK's
    # lockout handshake happens only at the start, and the victim answers by
    # echoing the request word, which core 1's idle loop after its
    # departure also does. Ending a lockout needs no answer.
    need $mp/ports/rp2/rp2_flash.c '           && core1_entry != NULL'
    mc=$mp/lib/pico-sdk/src/rp2_common/pico_multicore/multicore.c
    need $mc '            multicore_fifo_push_blocking_inline(request_id);'
    need $mc 'static bool multicore_lockout_end_block_until(absolute_time_t until) {'
    test "$(sed -n '/^static bool multicore_lockout_end_block_until/,/^}$/p' $mc | grep -c 'handshake\|fifo')" -eq 0
    # zs_finish_mark() repeats gc_deal_with_stack_overflow() before the
    # harvest: rescan every marked head that is not no-scan through
    # gc_collect_root(). gc_collect_end() still starts with the same loop.
    need $mp/py/gc.c 'void gc_collect_root(void **ptrs, size_t len) {'
    need $mp/py/gc.c '        if (!NTB_GET(area, block))'
    need $mp/py/gc.c '#define BLOCKS_PER_NTB (8)'
    need $mp/py/gc.c '#define NTB_GET(area, block) ((area->gc_no_scan_table_start[(block) / BLOCKS_PER_NTB] >> ((block) & 7)) & 1)'
    test "$(sed -n '/^void gc_collect_end(void) {$/{n;p;}' $mp/py/gc.c)" = '    gc_deal_with_stack_overflow();'

    # Core 1 belongs to the worker dispatcher, so PicoVector renders on core 0.
    substituteInPlace $board/usermodules.cmake \
      --replace-fail 'set(PV_DUAL_CORE ON)' 'set(PV_DUAL_CORE OFF) # ZenibaOS P04'
    cat >> $board/usermodules.cmake <<EOF

    # ZenibaOS P04 runtime adapter and Rust supervisor.
    set(ZENIBA_RUST_LIB ${runtimeLib}/lib/libzenibaos.a)
    include(${runtimeSrc}/micropython.cmake)
    EOF

    # Freeze the experiment and replace the vendor launcher entry point.
    install -Dm644 ${selected.source} tufty2350/modules/zeniba/${selected.module}.py
    test -f tufty2350/modules/common/main.py
    install -m644 ${selected.main} tufty2350/modules/common/main.py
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
    install -Dm444 $b/firmware.elf $out/zenibaos-${variant}-experiment.elf
    install -Dm444 $b/firmware.elf.map $out/zenibaos-${variant}-experiment.elf.map
    install -Dm444 $b/firmware.dis $out/zenibaos-${variant}-experiment.dis
    install -Dm444 $b/firmware.uf2 $out/zenibaos-${variant}-experiment.uf2
    install -Dm444 ${runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${rustTarget}.a
    install -Dm444 ${../../LICENSE} $out/share/licenses/zenibaos/LICENSE
    cp -R --no-preserve=mode ${reference}/share/licenses/. $out/share/licenses/
    runHook postInstall
  '';

  meta = old.meta // {
    description = "Tufty 2350 v3.1.1 firmware with threaded MicroPython and the ZenibaOS runtime adapter, ${label} experiment";
  };
})
