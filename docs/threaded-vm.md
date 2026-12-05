# Threaded VM and protected dispatch (P04)

Task P04 of the [V1 plan](v1-implementation-plan.md) runs Python on both RP2350 cores in one MicroPython VM, with the Rust [supervisor](supervisor.md) deciding what each core runs. This page covers the experiment image, the C/Rust adapter, the checks that run without a badge and the bench procedure. Nothing here has run on a badge yet. The hardware gate stays open until someone runs the procedure below on a retail Tufty and records the result in a separate evidence PR.

## Commands

```sh
nix build .#tufty2350-p04-experiment
nix build .#checks.x86_64-linux.tufty2350-p04-experiment
nix build .#checks.x86_64-linux.runtime-host-abi
nix flake check
```

`nix build` with no attribute still builds the LED bring-up image, and the [reference audit](reference-build.md) is unchanged.

The experiment package contains:

| File | Contents |
| --- | --- |
| `zenibaos-p04-experiment.uf2` | Firmware only. It writes below `0x10200000` plus picotool's RP2350-E10 block at `0x10ffff00`, the same block the vendor release carries. The badge's ROMFS and FAT volume stay as they are. |
| `zenibaos-p04-experiment.elf`, `.elf.map`, `.dis` | Symbols, link map and disassembly |
| `share/zenibaos/libzenibaos-thumbv8m.main-none-eabi.a` | The Rust supervisor as linked into the image |
| `share/licenses/` | ZenibaOS and the reference build's third-party licenses |

## What the image changes

[`experiment/tufty2350/default.nix`](../experiment/tufty2350/default.nix) overrides the pinned 3.1.1 reference derivation, so every source, compiler and vendor build step stays the same. The build fails if a vendor line it edits no longer matches.

| Change | How | Why |
| --- | --- | --- |
| Threading on | Drops `#define MICROPY_PY_THREAD (0)` from the board header. The rp2 port defaults apply: `MICROPY_PY_THREAD (1)`, `MICROPY_PY_THREAD_GIL (0)`. | Core 1 runs Python. The adapter refuses to compile with a GIL or without threads. |
| Core 1 rendering off | `set(PV_DUAL_CORE OFF)` in `usermodules.cmake` | PicoVector renders on core 0. `pv_core1_entry` and its 4 KiB stack are gone from the ELF. |
| Runtime adapter | `firmware/runtime/micropython.cmake` added as a user C module | Adds the `_zeniba` module and links the Rust supervisor |
| Experiment instead of launcher | `modules/common/main.py` replaced, `zeniba_experiment.py` frozen | Boot runs the experiment, prints its report and drops to the REPL |
| Identity | Board name `Pimoroni Tufty 2350 (ZenibaOS P04 experiment)`, version `bw-1.29.0-gc-zenibaos-p04` | The REPL banner and `picotool info` name the image |

P02 owns the display, input and RTC drivers. The experiment draws nothing and reads no buttons. The vendor `boot.py` still mounts the filesystems and imports `badgeware`.

### Float ABI

The vendor image uses the soft-float calling convention (ELF flags `0x5000200`) with FPv5 instructions. The LED image uses Rust's hard-float `thumbv8m.main-none-eabihf`, and GNU ld refuses to mix the two. The experiment keeps the vendor convention and builds the Rust supervisor for `thumbv8m.main-none-eabi` instead, so PicoVector and ulab are not rebuilt or retested. The supervisor does no floating-point arithmetic, so that target's lack of FPU instructions costs nothing. Rust 1.94 marks `+fp-armv8d16sp` on that target as an unknown unstable feature, so the build does not enable it.

The audit checks the outcome. The experiment ELF has flags `0x5000200` like the reference, no `Tag_ABI_VFP_args: VFP registers`, and still carries `Tag_FP_arch`. The Rust object has no hard-float flag and no VFP-argument tag. The LED image keeps the hard-float target.

### Keeping Rust's runtime out of the vendor code

A Rust staticlib bundles `compiler_builtins`, which defines weak `memcpy`, `memset`, float conversions and some libm functions. In the first experiment link those definitions won: MicroPython's `binary.c` got Rust's `memcpy`, `machine_timer.c` its `__aeabi_f2ulz`, and littlefs its `__popcountsi2`. The derivation therefore partially links the archive (`ld -r` with `-u` for each `zeniba_sv_*` symbol) and then hides every other global symbol with `objcopy --keep-global-symbols`. The resulting object exports the ten `zeniba_sv_*` functions and has no undefined symbols. The audit checks that the adapter is the only thing pulling from the Rust library and that `memcpy` comes from newlib's `libg.a`.

## Adapter design

[`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) is the `_zeniba` module. [`zeniba_supervisor.h`](../firmware/runtime/zeniba_supervisor.h) declares the Rust side, and [`runtime.rs`](../firmware/src/runtime.rs) implements it over the P03 supervisor. All three use the 16-byte command, acknowledgement and notice structs with compile-time size and offset checks on both sides.

**Two persistent loops.** System Python on core 0 calls `_zeniba.init()`, then starts `_zeniba.worker_loop` once with `_thread.start_new_thread`, so MicroPython's own thread entry sets up core 1's thread state and stack. The worker loop never returns. It waits with `WFE` for a command in a one-entry mailbox, runs it and posts the acknowledgement. Core 0 calls `_zeniba.run(ms)`, which polls the supervisor, runs foreground commands itself, relays worker commands and acknowledgements through the mailbox, drains notices and samples the heap. The system code regains control between `run()` calls, which is where the experiment posts ticks and relaunches apps. Ctrl-C leaves `run()` with `KeyboardInterrupt` and the supervisor stays consistent.

**Seq echo.** Each dispatcher copies kind, slot, generation and seq from the command into its acknowledgement and sets only status and detail. Rust validates every field. The host tests replay old acknowledgements, change the seq, set reserved bytes and use a bad status, and the supervisor rejects each one without changing state.

**Rust stays on core 0.** The supervisor static has no lock. Every `_zeniba` function that reaches Rust calls `require_core0()` first, and Rust is never called from an interrupt. Rust functions never call back into C, so a MicroPython non-local return never crosses a Rust frame.

**Instance identity.** Before a callback the dispatcher stores the slot and generation in its core's state and clears them afterwards. `_zeniba.current()` returns them only when the caller's thread state matches the dispatcher thread recorded for that core, so system code on core 0 sees `None`. Supervisor requests made inside a foreground callback use the bound instance as the requester. That is how a foreground spawns a worker it owns.

**Protected calls.** The launch runs `factory()` and then `app.start(ctx)`. An event runs `app.on_event(ctx, kind, arg)`. `ctx` is the tuple `(slot, generation)`. Both run under `nlr_push`. Returning `_zeniba.EXIT` or raising `SystemExit` gives status Exit. Any other exception gives status Raised with a 32-bit detail: an exception class in bits 31 to 24 and the innermost traceback line in bits 23 to 0, clamped. The header lists the classes, plus four adapter codes reported without running Python: no registered app, event without a context, lock held and wrong core. The type name of the last error per slot is kept as a qstr for `stats()`. The exception object is not kept, so a failed instance's memory can be collected.

**Callbacks outside native locks.** The only native lock is the hardware spin lock around the mailbox copy. Taking it increments a per-core counter. `dispatch()` refuses to call Python when that counter is nonzero, reports `ZENIBA_EXC_LOCK_HELD` and counts a violation. The supervisor is never locked because it is confined to core 0. Python never runs inside a Rust call.

**GC roots.** Three MicroPython root-pointer arrays hold the app factories, each slot's app object and each slot's ctx tuple. A slot's dispatcher sets them at launch and clears them at stop, so a stopped instance's objects become garbage. Stop currently has nothing else to release. Timers, transfers and registrations join the stop path with P05 and P07.

**Soft reset.** MicroPython's soft reset stops core 1. `init()` refuses to run while `core1_entry` shows a live thread, releases the mailbox spin lock in case core 1 died holding it, resets the supervisor and clears every root. Run the experiment once per boot. Ctrl-D runs it again.

### Instrumentation

`_zeniba.stats()` returns these counters.

| Key | Meaning |
| --- | --- |
| `launches`, `events`, `stops`, `raised`, `exits` | Per slot, as `(foreground, worker)` |
| `max_callback_us` | Longest `start` or `on_event` per slot |
| `last_error`, `last_error_type` | Last Raised detail and exception type name per slot |
| `stack_size`, `stack_peak` | Per core. `init()` and the worker loop paint their unused stack with `0x5aa5c33c` below the current frame. The peak is the deepest overwritten word, measured from the stack top. |
| `stack_core1_base` | Address of the core 1 stack, which `mp_thread_create` allocates from the GC heap and therefore puts in PSRAM |
| `heap_total`, `heap_peak_used` | `gc_info()` sampled every 50 ms in `run()` and at each `stats()` call. Short peaks between samples are missed. |
| `acks_rejected` | Count and last error of acknowledgements Rust refused. 0 means every seq echo was accepted. |
| `lock_violations`, `wrong_core`, `core1_refused` | Adapter rule violations |
| `notices_dropped` | Adapter ring and supervisor ring overflows |

## Static evidence

Observed on 5 December 2026 with Nix 2.34.9 on x86_64-linux, sandbox enabled. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `zenibaos-p04-experiment.uf2` | `20fabd9f82daa13193730e676f527dd0cfb9bde9893c087d7d017cd944540671` |
| `zenibaos-p04-experiment.elf` | `99771a904042767afcb7c060b358937a53edacec3c35a347741a9b9f924f9ba8` |

The ELF digest includes the Nix store paths of the runtime sources, so a change to any adapter or supervisor source changes it.

| Fact | Reference 3.1.1 | P04 experiment |
| --- | --- | --- |
| Binary end | `0x1014e040` | `0x10154210`, below ROMFS at `0x10200000` |
| Static SRAM | 486,720 bytes, ends `0x20076d40` | 484,316 bytes, ends `0x200763dc` |
| Core 0 stack | 12 KiB, `0x2007f000-0x20082000` | unchanged |
| Core 1 | PicoVector, 4 KiB `.bss` stack | Worker dispatcher, 16 KiB stack in the PSRAM GC heap (set by the experiment) |
| Adapter and supervisor SRAM | none | 888 bytes: supervisor 464, notice ring 256, slot stats 72, core state 56, mailbox 36, lock pointer 4 |

Removing PicoVector's core 1 stack saves more SRAM than the adapter adds. The 300 KiB framebuffer is still the largest object. Shrinking it is P02's work.

The `runtime-host-abi` check builds the supervisor for the host with the `vm` feature and drives it from C through `zeniba_supervisor.h` exactly as the adapter does. `supervisor-tests` also covers `runtime.rs` with eight tests: echoed commands on both slots, a foreground exception while a worker callback is in flight, a worker start failure freeing the slot, exit, rejected acknowledgements, requests from instances and out-of-range arguments, and full or stopping targets.

## Bench procedure

The procedure needs a retail Tufty 2350 running the stock 3.1.1 firmware, a USB data cable and a Linux host with this repository. Run it only with the maintainer's explicit approval to flash that badge.

1. Build the image and record its digest:
   ```sh
   nix build .#tufty2350-p04-experiment
   sha256sum result/zenibaos-p04-experiment.uf2
   ```
2. Back up the badge's files. Double-tap RESET to open the `TUFTY` drive and copy everything from it. The experiment UF2 does not write the FAT or LittleFS regions, but keep a backup anyway.
3. Hold HOME (BOOT) and press RESET. Copy `result/zenibaos-p04-experiment.uf2` to the `RP2350` drive. The badge reboots into the experiment and shows nothing on the display.
4. Open the console and capture the log:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture p04-run1.log
   ```
   The first run has usually finished before the console opens. Press Ctrl-D for a soft reset. The experiment runs again for about 20 seconds and prints one `P04 <ms> ms ...` line per notice, check and statistic. It ends with `P04 ... RESULT PASS n/n checks passed` or lists the failed checks.
5. Repeat Ctrl-D twice more (`p04-run2.log`, `p04-run3.log`). Then unplug the badge, wait five seconds, reconnect and capture one run after the cold boot.
6. Restore the stock firmware. Hold HOME and press RESET, then copy the published `tufty-v3.1.1-micropython.uf2`. Check that the launcher starts and your files are present.

The experiment runs five phases with ticks posted every 10 ms:

| Phase | Setup | Checks |
| --- | --- | --- |
| 1, 8 s | Independent worker and foreground both run `Allocator`: each event allocates a dict, a 96-byte bytearray, a 24-item list and string garbage, keeps the last 48 objects and verifies all of them, and calls `gc.collect()` every 8th event. | At least 100 events and 10 forced collections per core, no integrity failures, `current()` equals ctx on every callback, the foreground on core 0 and the worker on core 1, at least one overlap where one callback starts while the other core is inside a callback, `current()` is `None` in system code |
| 2 | Foreground replaced by `Raiser`, which raises `ValueError` on its 20th event | Stop notice with reason raised, class 6 (ValueError) and a nonzero line. The same worker generation completes at least 50 more events in the next 2 s. A new foreground gets a higher generation. |
| 3 | Worker replaced by `Raiser` | The mirror image: the foreground keeps progressing on core 0 |
| 4 | Worker whose `start` raises | Stop notice with reason start-failed and class 6. A new worker reserves the slot. |
| 5 | Foreground `Owner` spawns a worker from `start`, then raises at event 10 | The spawn returns a generation, the owner stops with reason raised and its worker with owner-stopped. Both slots accept new instances. |

Final checks: no rejected acknowledgements, no lock violations, no wrong-core dispatch, no dropped notices, stack peaks between 0 and the stack size on both cores, and a heap peak below the heap size.

Record for each run: board revision if visible, firmware commit and UF2 digest, whether it was a soft or cold boot, the full log including every `STAT` line, and `RESULT`. Report `stack_peak`, `heap_peak_used`, `max_callback_us` and `gc_max_us` from the check lines as the stack and heap measurements. Remove nothing except personal data. The experiment uses no credentials.

## Known limits and risks

- Core 0 relays worker commands only between foreground callbacks. A slow foreground callback delays the worker's next command but not a worker callback already running. P05 and later tasks move dispatch to a point that does not depend on foreground callback length, if measurements show it matters.
- With the GIL off, a collection on one core scans the other core's stack while that core keeps running. It does not see the other core's registers. An object held only in a register of the other core during a collection could be freed. This comes from the upstream rp2 design (`mp_thread_gc_others` in `ports/rp2/mpthreadport.c`). The `Allocator` integrity checks in phase 1 are meant to expose it. A failure there is a reason to bring an interpreter change back to the architecture decision, not to patch the GC inside P04.
- The worker stack lives in the PSRAM GC heap because `mp_thread_create` allocates it there. Stack access is slower than SRAM and goes through the QMI that flash writes also use. P02 and S02 measure the effect.
- `gc_info()` sampling holds the GC lock for one table walk every 50 ms, which briefly blocks the other core's allocations.
- The radio is never started. Network servicing on either core is P07's work.
