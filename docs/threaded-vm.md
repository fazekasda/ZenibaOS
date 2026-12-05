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
| Stop-the-world collection | The same CMake file links with `--wrap=gc_collect` | Every caller of the port's `gc_collect()` reaches the adapter, which parks the other core first. See [Garbage collection](#garbage-collection). |
| Experiment instead of launcher | `modules/common/main.py` replaced, `zeniba_experiment.py` frozen | Boot runs the experiment, prints its report and drops to the REPL |
| Identity | Board name `Pimoroni Tufty 2350 (ZenibaOS P04 experiment)`, version `bw-1.29.0-gc-zenibaos-p04` | The REPL banner and `picotool info` name the image |

P02 owns the display, input and RTC drivers. The experiment draws nothing and reads no buttons. The vendor `boot.py` still mounts the filesystems and imports `badgeware`.

### Float ABI

The vendor image uses the soft-float calling convention (ELF flags `0x5000200`) with FPv5 instructions. The LED image uses Rust's hard-float `thumbv8m.main-none-eabihf`, and GNU ld refuses to mix the two. The experiment keeps the vendor convention and builds the Rust supervisor for `thumbv8m.main-none-eabi` instead, so PicoVector and ulab are not rebuilt or retested. The supervisor does no floating-point arithmetic, so that target's lack of FPU instructions costs nothing. Rust 1.94 marks `+fp-armv8d16sp` on that target as an unknown unstable feature, so the build does not enable it.

The audit checks the outcome. The experiment ELF has flags `0x5000200` like the reference, no `Tag_ABI_VFP_args: VFP registers`, and still carries `Tag_FP_arch`. The Rust object has no hard-float flag and no VFP-argument tag. The LED image keeps the hard-float target.

### Keeping Rust's runtime out of the vendor code

A Rust staticlib bundles `compiler_builtins`, which defines weak `memcpy`, `memset`, float conversions and some libm functions. In the first experiment link those definitions won: MicroPython's `binary.c` got Rust's `memcpy`, `machine_timer.c` its `__aeabi_f2ulz`, and littlefs its `__popcountsi2`. The derivation therefore partially links the archive (`ld -r` with `-u` for each `zeniba_sv_*` symbol) and then hides every other global symbol with `objcopy --keep-global-symbols`. The resulting object exports the eleven `zeniba_sv_*` functions and has no undefined symbols. The audit checks that the adapter is the only thing pulling from the Rust library and that `memcpy` comes from newlib's `libg.a`.

## Adapter design

[`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) is the `_zeniba` module. [`zeniba_supervisor.h`](../firmware/runtime/zeniba_supervisor.h) declares the Rust side, and [`runtime.rs`](../firmware/src/runtime.rs) implements it over the P03 supervisor. All three use the 16-byte command, acknowledgement and notice structs with compile-time size and offset checks on both sides.

**Two persistent loops.** System Python on core 0 calls `_zeniba.init()`, then starts `_zeniba.worker_loop` once with `_thread.start_new_thread`, so MicroPython's own thread entry sets up core 1's thread state and stack. The worker loop never returns. It waits with `WFE` for a command in a one-entry mailbox, runs it and posts the acknowledgement. Core 0 calls `_zeniba.run(ms)`, which polls the supervisor, runs foreground commands itself, relays worker commands and acknowledgements through the mailbox, drains notices and samples the heap. The system code regains control between `run()` calls, which is where the experiment posts ticks and relaunches apps. Ctrl-C leaves `run()` with `KeyboardInterrupt` after the Stop handshakes it caused have completed (see below).

**Seq echo.** Each dispatcher copies kind, slot, generation and seq from the command into its acknowledgement and sets only status and detail. Rust validates every field. The host tests replay old acknowledgements, change the seq, set reserved bytes and use a bad status, and the supervisor rejects each one without changing state.

**Rust stays on core 0.** The supervisor static has no lock. Every `_zeniba` function that reaches Rust calls `require_core0()` first, and Rust is never called from an interrupt. Rust functions never call back into C, so a MicroPython non-local return never crosses a Rust frame.

**Instance identity.** Before a callback the dispatcher stores the slot and generation in its core's state and clears them afterwards. `_zeniba.current()` returns them only when the caller's thread state matches the dispatcher thread recorded for that core, so system code on core 0 sees `None`. Supervisor requests made inside a foreground callback use the bound instance as the requester. That is how a foreground spawns a worker it owns.

**Protected calls.** The launch runs `factory()` and then `app.start(ctx)`. An event runs `app.on_event(ctx, kind, arg)`. `ctx` is the tuple `(slot, generation)`. Both run under `nlr_push`. Returning `_zeniba.EXIT` or raising `SystemExit` gives status Exit. Any other exception gives status Raised with a 32-bit detail: an exception class in bits 31 to 24 and the innermost traceback line in bits 23 to 0, clamped. The header lists the classes, plus four adapter codes reported without running Python: no registered app, event without a context, lock held and wrong core. The type name of the last error per slot is kept as a qstr for `stats()`. The exception object is not kept, so a failed instance's memory can be collected.

**Callbacks outside native locks.** The only native lock is the hardware spin lock around the mailbox copy. Taking it increments a per-core counter. `dispatch()` refuses to call Python when that counter is nonzero, reports `ZENIBA_EXC_LOCK_HELD` and counts a violation. The supervisor is never locked because it is confined to core 0. Python never runs inside a Rust call.

**GC roots.** Three MicroPython root-pointer arrays hold the app factories, each slot's app object and each slot's ctx tuple. A slot's dispatcher sets them at launch and clears them at stop, so a stopped instance's objects become garbage. Stop currently has nothing else to release. Timers, transfers and registrations join the stop path with P05 and P07.

**Registration closes at the first `run()`.** `register()` raises `RuntimeError` once `run()` has started, until the next `init()`. Core 1 reads the registry only for a Launch that `run()` hands it through the mailbox. The mailbox spin lock has full barriers, so every registry write happens before that read, and nothing writes the registry afterwards. Register every app before the first `run()`.

**Stop handshakes finish before an exception leaves `run()`.** A foreground callback that raises `KeyboardInterrupt` (Ctrl-C) is reported as Raised with class 3. The supervisor then stops that foreground and any worker it owns. `run()` raises `KeyboardInterrupt` only after `drain_stops()` has answered those Stops: the foreground's Stop runs at once on core 0, and the worker's Stop goes out when its current callback returns. The same drain runs for any exception that ends `run()`, including a Ctrl-C that arrives while `run()` waits. During the drain nothing but Stops is dispatched, no Python runs on core 0, and a second Ctrl-C stays pending. `_zeniba.phase(slot)` reports the slot phase from Rust (`zeniba_sv_phase`): 0 free, 1 starting, 2 running, 3 held, 4 stopping. The drain waits at most 2 s for a worker callback to return. A worker that never returns would otherwise leave the console without a way to soft-reset. In that case `run()` raises anyway, `stats()["drains"]` counts the abandoned drain, and the next `run()` completes the handshake.

**Worker telemetry is a snapshot.** Each core writes only its own slot statistics and rule counters. Core 1 copies its statistics, stack peak and counters into the mailbox under the mailbox lock with every acknowledgement, and `stats()` reads that copy under the same lock. No field of the worker's report is read while core 1 writes it. Core 1 rescans its painted stack every 16th dispatch. The painted stack keeps its deepest mark, so a later scan still finds an earlier peak.

**Soft reset.** MicroPython's soft reset stops core 1. `init()` refuses to run while `core1_entry` shows a live thread, releases the mailbox spin lock in case core 1 died holding it, clears core 1's park state, resets the supervisor and clears every root. Run the experiment once per boot. Ctrl-D runs it again.

### Garbage collection

Upstream rp2 MicroPython collects while the other core keeps running. `mp_thread_gc_others()` scans the other core's whole stack, but not its registers, and the other core may move a pointer from an unscanned object into a scanned one during the mark. Both can free a live object: a pointer that only sits in a register of the other core, for example the result of an allocation that has not been stored yet, or one that the other core moves while the collector marks. The P04 image makes every collection stop the world.

The link step wraps `gc_collect()`. The link map's cross-reference table shows that `gc.c` (`gc_alloc` when the heap is full or past its threshold) and `modgc.c` (`gc.collect()`) reference `__wrap_gc_collect`, and that only the adapter references the port's `gc_collect`. The audit checks both and checks the disassembly for direct branches. `__wrap_gc_collect` in [`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) does this:

1. It takes MicroPython's GC mutex. The other core can no longer allocate, and a second collector waits for the mutex.
2. If the other core runs a dispatcher, the collector writes a fresh epoch to `park_request[peer]` and rings that core's SIO doorbell. The doorbell interrupt has the lowest priority, so it enters only from thread mode after every other handler has returned.
3. On entry the hardware pushes r0-r3, r12, lr and pc onto the interrupted stack. `park_here()` then stores r4-r11 into a local array with the port's `gc_helper_get_regs_and_sp`. Each callee-saved value is now either in that array or in a frame that saved it on the way in. The core publishes the epoch in `park_ack[peer]` and waits with `WFE`.
4. The collector sees the epoch and runs the port's collector. The other core's registers are now in memory on a stack the port scans whole: core 0's linker stack region from core 1, or the GC heap block holding core 1's stack from core 0. The other core changes nothing until released.
5. After the sweep the collector clears `park_request[peer]`, sends an event and releases the GC mutex. The other core returns from the interrupt.

The collector keeps the other core parked through the sweep, because the port's `gc_collect_end()` both finishes the mark and runs finalisers. Higher-priority interrupts still run on the parked core, so the SDK's flash lockout (FIFO interrupt, default priority) preempts a parked core if a finaliser writes flash.

**Lock order.** The GC mutex comes first, then the park handshake. The mailbox spin lock is never held across an allocation, a collection or a Python call, so it is outside this order. Only the holder of the GC mutex rings a doorbell, so the two cores never park each other. A parked core keeps any lock it held when the interrupt arrived. It never parks inside code that masks interrupts, because the interrupt waits until that code unmasks them.

**Concurrent collections.** When both cores need a collection, the first to take the GC mutex parks the other. The second waits for the mutex in `recursive_mutex_nowait_enter_blocking`, which spins with interrupts enabled, so it parks there. After the first collection it takes the mutex and parks the first core in turn. A collection requested from a finaliser during a collection is refused and counted as `gc_nested`. The port's collector does not nest, and the other core is already parked.

**Reset.** `mp_thread_deinit()` takes the GC mutex before it resets core 1, so a soft reset never stops core 1 while it collects or while core 0 collects with core 1 parked. `init()` refuses while core 1 is live and clears core 1's park state. The doorbell is claimed once per boot and its handler stays installed. A reset core 1 has the doorbell interrupt disabled again until the next worker loop enables it.

**Fallbacks, all counted in `stats()`.** A collection with core 1 not running parks nothing (`gc_alone`). A core 1 thread that has not enabled the park interrupt cannot be parked, so the collection runs as upstream does (`gc_unparked`). That window covers only modthread's thread entry before `worker_loop` starts, which holds its arguments in the rooted `core1_arg`. If the other core does not park within 250 ms, for example because guest code allocates inside `machine.disable_irq()`, the collector collects nothing (`gc_timed_out`). `gc_alloc()` then reports `MemoryError` instead of freeing a live object. The experiment requires `gc_unparked`, `gc_timed_out` and `gc_nested` to stay 0.

This changes the port's collection behaviour without patching MicroPython sources. The architecture's shared VM and two dispatch loops stay as they are. Per the [V1 plan](v1-implementation-plan.md), the main agent should still record this port-level change in the architecture decision before shell or storage integration starts.

### Instrumentation

`_zeniba.stats()` returns these counters.

| Key | Meaning |
| --- | --- |
| `launches`, `events`, `stops`, `raised`, `exits` | Per slot, as `(foreground, worker)` |
| `max_callback_us` | Longest `start` or `on_event` per slot |
| `last_error`, `last_error_type` | Last Raised detail and exception type name per slot |
| `stack_size`, `stack_peak` | Per core. `init()` and the worker loop paint their unused stack with `0x5aa5c33c` below the current frame. The peak is the deepest overwritten word, measured from the stack top. Core 1 measures its own stack. |
| `stack_core1_base` | Address of the core 1 stack, which `mp_thread_create` allocates from the GC heap and therefore puts in PSRAM |
| `heap_total`, `heap_peak_used` | `gc_info()` sampled every 50 ms in `run()` and at each `stats()` call. Short peaks between samples are missed. |
| `acks_rejected` | Count and last error of acknowledgements Rust refused. 0 means every seq echo was accepted. |
| `lock_violations`, `wrong_core` | Adapter rule violations per core |
| `core1_refused` | Core-0-only calls refused on core 1 |
| `notices_dropped` | Adapter ring and supervisor ring overflows |
| `drains` | Exceptional exits from `run()` that had Stop handshakes to finish, and how many of those gave up after 2 s |
| `gc_parked`, `gc_alone`, `gc_unparked` | Collections per collecting core: with the other core parked, with core 1 not running, and with a core 1 thread that could not be parked |
| `gc_timed_out`, `gc_nested` | Collections refused per core: the other core did not park within 250 ms, or a finaliser asked during a collection |
| `gc_max_us`, `gc_park_max_us` | Longest collection including the park, and longest wait for the other core to park, per collecting core |

## Static evidence

Observed on 5 December 2026 with Nix 2.34.9 on x86_64-linux, sandbox enabled. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `zenibaos-p04-experiment.uf2` | `ae6b05eda72c613ddd063adccfc1ea72964082acd9ff69f07aea44ddac0c6d44` |
| `zenibaos-p04-experiment.elf` | `d90abd12dffa92ed21539532d00b4d2a468db8c478635ec2675a6eb80b9a8b2c` |

The ELF digest includes the Nix store paths of the runtime sources, so a change to any adapter or supervisor source changes it.

| Fact | Reference 3.1.1 | P04 experiment |
| --- | --- | --- |
| Binary end | `0x1014e040` | `0x10154e40`, below ROMFS at `0x10200000` |
| Static SRAM | 486,720 bytes, ends `0x20076d40` | 484,488 bytes, ends `0x20076488` |
| Core 0 stack | 12 KiB, `0x2007f000-0x20082000` | unchanged |
| Core 1 | PicoVector, 4 KiB `.bss` stack | Worker dispatcher, 16 KiB stack in the PSRAM GC heap (set by the experiment) |
| Adapter and supervisor SRAM | none | 1,066 bytes: supervisor 464, notice ring 256, mailbox with worker telemetry 96, core state 88, slot stats 72, GC counters 56, park state 34, lock pointer 4 |

Removing PicoVector's core 1 stack saves more SRAM than the adapter adds. The 300 KiB framebuffer is still the largest object. Shrinking it is P02's work.

The `runtime-host-abi` check builds the supervisor for the host with the `vm` feature and drives it from C through `zeniba_supervisor.h` exactly as the adapter does. It also checks `zeniba_sv_phase` through a foreground stop. `supervisor-tests` covers `runtime.rs` with nine tests: echoed commands on both slots, a foreground exception while a worker callback is in flight, a worker start failure freeing the slot, exit, rejected acknowledgements, requests from instances and out-of-range arguments, full or stopping targets, and the phases an interrupted owner and its busy worker pass through until both Stops are answered.

The experiment audit also checks the collection hook: the cross-reference table and the disassembly show that only `__wrap_gc_collect` calls the port's `gc_collect`, that `gc.c` and `modgc.c` call the wrapper, and that the park handler, the doorbell claim and the register helper are linked. Adding a `pyexec.c.o` reference to `gc_collect` in a copy of the link map makes that check fail.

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

The experiment runs six phases with ticks posted every 10 ms. Every reservation must return the slot's next generation exactly, starting from 1 after `init()`, and every progress check counts events of that exact generation.

| Phase | Setup | Checks |
| --- | --- | --- |
| 1, 8 s | Independent worker and foreground both run `Allocator`: each event allocates a dict, a 96-byte bytearray, a 24-item list and string garbage, keeps the last 48 objects and verifies all of them, and calls `gc.collect()` every 8th event. | Generations 1 and 1. At least 100 events per instance and 10 forced collections per core, no integrity failures, `current()` equals ctx on every callback, the foreground on core 0 and the worker on core 1. Each core's collections during the phase parked the other core at least as often as that core forced one, and none ran alone. At least one callback started while the other core was inside a callback, and at least one forced collection ran while the other core was inside an allocating callback. `current()` is `None` in system code. |
| 2 | Foreground 1 stopped, `Raiser` launched as foreground 2 and raises `ValueError` on its 20th event | Stop notice with reason raised, class 6 and a nonzero line. Worker 1 completes at least 50 more events in the next 2 s. `Allocator` relaunches as foreground 3. |
| 3 | Worker 1 stopped, `Raiser` spawned as worker 2 | The mirror image. Foreground 3, the relaunched instance, completes at least 50 events in 2 s. |
| 4 | Worker 3 whose `start` raises | Stop notice with reason start-failed and class 6, and no started notice. Worker 4 reserves the slot and completes at least 25 events in 1 s. |
| 5 | Foreground 4 `Owner` spawns worker 5 from `start`, then raises at event 10 | The owner stops with reason raised and its worker with owner-stopped. Worker 6 and foreground 5 relaunch and each completes at least 30 events in 1.5 s. |
| 6 | Foreground 6 `Interrupter` spawns worker 7, then raises `KeyboardInterrupt` at event 10 | `run()` raises `KeyboardInterrupt`. Read before anything runs the dispatchers again, both slots are free, the owner's stop notice has reason raised and class 3, its worker's has owner-stopped, and `drains` shows one finished drain. Worker 8 and foreground 7 relaunch and progress as in phase 5. `register()` now raises `RuntimeError`. Both are then stopped. |

After the phases the started notices must equal the expected list exactly: every launch except worker 3, once each. The stopped notices must equal the expected list exactly, with the expected reason for each. An unexpected stop, such as an allocator raising `MemoryError`, fails the run.

Final checks: no rejected acknowledgements, no lock violations and no wrong-core dispatch on either core, no refused core 1 calls, no dropped notices, no unparked, timed-out or nested collections, no abandoned drains, stack peaks between 0 and the stack size on both cores, and a heap peak below the heap size.

Record for each run: board revision if visible, firmware commit and UF2 digest, whether it was a soft or cold boot, the full log including every `STAT` line, and `RESULT`. Report `stack_peak`, `heap_peak_used`, `max_callback_us`, `gc_max_us` and `gc_park_max_us` from the check lines as the stack, heap and collection measurements. Remove nothing except personal data. The experiment uses no credentials.

## Known limits and risks

- Core 0 relays worker commands only between foreground callbacks. A slow foreground callback delays the worker's next command but not a worker callback already running. P05 and later tasks move dispatch to a point that does not depend on foreground callback length, if measurements show it matters.
- Every collection parks the other core, so a collection pauses both cores. `gc_max_us` and `gc_park_max_us` measure it. The finalisers of the collecting core run while the other core is parked. A finaliser that waits for a lock the parked core holds, such as a `_thread` lock, would deadlock. P04 apps create no objects with finalisers. P05 and P07 must keep finalisers from waiting on guest locks.
- Hard IRQ handlers written in Python still run on a parked core, as they can during a collection on the same core upstream. They cannot allocate. P04 registers none.
- The worker stack lives in the PSRAM GC heap because `mp_thread_create` allocates it there. Stack access is slower than SRAM and goes through the QMI that flash writes also use. P02 and S02 measure the effect.
- `gc_info()` sampling holds the GC lock for one table walk every 50 ms, which briefly blocks the other core's allocations.
- The 2 s drain bound means a worker stuck in a callback can still leave its owner's Stop handshake for the next `run()` after Ctrl-C. `drains` reports it.
- The radio is never started. Network servicing on either core is P07's work.
