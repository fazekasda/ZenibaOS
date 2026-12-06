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
| Stop-the-world collection | The same CMake file links with `--wrap` for `gc_collect`, `gc_free`, `gc_realloc`, `mp_thread_create` and `mp_thread_deinit` | Every caller of those functions reaches the adapter first. See [Garbage collection](#garbage-collection) and [Core 1 life cycle](#core-1-life-cycle). |
| Soft reset safepoint | Inserts a call to `zeniba_soft_reset_begin()` as the first statement after `soft_reset_exit:` in `ports/rp2/main.c`, and declares it in the board header | A soft reset retires the core 1 thread before `main.c` prints its banner, which reaches guest dupterm streams, and before it tears down network, pins and timers |
| Pinned-source checks | `need` lines in the derivation | The build fails if the port's `gc_collect()` body, the allocation and finaliser table macros in `py/gc.c`, the soft reset path in `main.c` (one `soft_reset_exit:` label followed by the banner) or modthread's thread state placement change |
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

**Two persistent loops.** System Python on core 0 calls `_zeniba.init()`, then starts `_zeniba.worker_loop` once with `_thread.start_new_thread`, so MicroPython's own thread entry sets up core 1's thread state and stack. The worker loop returns only when a soft reset retires core 1. It waits with `WFE` for a command in a one-entry mailbox, runs it and posts the acknowledgement. Core 0 calls `_zeniba.run(ms)`, which polls the supervisor, runs foreground commands itself, relays worker commands and acknowledgements through the mailbox, drains notices, runs pending finalisers and samples the heap. The relay itself, [`zeniba_relay.c`](../firmware/runtime/zeniba_relay.c), does not depend on MicroPython, so the host tests run it unchanged. The system code regains control between `run()` calls, which is where the experiment posts ticks and relaunches apps. Ctrl-C leaves `run()` with `KeyboardInterrupt` after the Stop handshakes it caused have completed (see below).

**Seq echo.** Each dispatcher copies kind, slot, generation and seq from the command into its acknowledgement and sets only status and detail. Rust validates every field. The host tests replay old acknowledgements, change the seq, set reserved bytes and use a bad status, and the supervisor rejects each one without changing state.

**Rust stays on core 0.** The supervisor static has no lock. Every `_zeniba` function that reaches Rust calls `require_core0()` first, and Rust is never called from an interrupt. Rust functions never call back into C, so a MicroPython non-local return never crosses a Rust frame.

**Instance identity.** Before a callback the dispatcher stores the slot and generation in its core's state and clears them afterwards. `_zeniba.current()` returns them only when the caller's thread state matches the dispatcher thread recorded for that core, so system code on core 0 sees `None`. Supervisor requests made inside a foreground callback use the bound instance as the requester. That is how a foreground spawns a worker it owns.

**Protected calls.** The launch runs `factory()` and then `app.start(ctx)`. An event runs `app.on_event(ctx, kind, arg)`. `ctx` is the tuple `(slot, generation)`. Both run under `nlr_push`. Returning `_zeniba.EXIT` or raising `SystemExit` gives status Exit. Any other exception gives status Raised with a 32-bit detail: an exception class in bits 31 to 24 and the innermost traceback line in bits 23 to 0, clamped. The header lists the classes, plus four adapter codes reported without running Python: no registered app, event without a context, lock held and wrong core. The type name of the last error per slot is kept as a qstr for `stats()`. The exception object is not kept, so a failed instance's memory can be collected.

**Callbacks outside native locks.** The only native lock is the hardware spin lock around the mailbox copy. Taking it increments a per-core counter. `dispatch()` refuses to call Python when that counter is nonzero, reports `ZENIBA_EXC_LOCK_HELD` and counts a violation. The supervisor is never locked because it is confined to core 0. Python never runs inside a Rust call.

**GC roots.** Three MicroPython root-pointer arrays hold the app factories, each slot's app object and each slot's ctx tuple. A slot's dispatcher sets them at launch and clears them at stop, so a stopped instance's objects become garbage. Stop currently has nothing else to release. Timers, transfers and registrations join the stop path with P05 and P07.

**Registration closes at the first `run()`.** `register()` raises `RuntimeError` once `run()` has started, until the next `init()`. Core 1 reads the registry only for a Launch that `run()` hands it through the mailbox. The mailbox spin lock has full barriers, so every registry write happens before that read, and nothing writes the registry afterwards. Register every app before the first `run()`.

**Stop handshakes finish before an exception leaves `run()`.** A foreground callback that raises `KeyboardInterrupt` (Ctrl-C) is reported as Raised with class 3. The supervisor then stops that foreground and any worker it owns. `run()` raises `KeyboardInterrupt` only after `zr_drain_stops()` has answered those Stops: the foreground's Stop runs at once on core 0, and the worker's Stop goes out when its current callback returns. The same drain runs for any exception that ends `run()`, including a Ctrl-C that arrives while `run()` waits. During the drain nothing but Stops is dispatched, no Python runs on core 0, and a second Ctrl-C stays pending. `_zeniba.phase(slot)` reports the slot phase from Rust (`zeniba_sv_phase`): 0 free, 1 starting, 2 running, 3 held, 4 stopping. The drain waits at most 2 s for a worker callback to return, so a worker that never returns cannot hold the console. In that case `run()` raises anyway and the handshake finishes in the background: from then on every acknowledgement the worker posts schedules a static scheduler node on core 0, and the drain schedules it once itself in case the worker posted just before it could see the flag. The node collects the acknowledgement, sends the worker its Stop, and on the Stop's acknowledgement the supervisor frees the slot and issues the stopped notice. The worker's Stop clears its roots. Nothing has to call `run()` again. Core 0 runs scheduler nodes whenever system code is between bytecodes or waiting, for example in `time.sleep_ms()` or the REPL. `stats()["drains"]` counts drains, late drains and late drains the background finished.

**Worker telemetry is a snapshot.** Each core writes only its own slot statistics and rule counters. Core 1 copies its statistics, stack peak and counters into a shared record under the mailbox lock before every acknowledgement, and `stats()` reads that copy under the same lock. No field of the worker's report is read while core 1 writes it. Core 1 rescans its painted stack every 16th dispatch. The painted stack keeps its deepest mark, so a later scan still finds an earlier peak.

**Soft reset.** A soft reset retires core 1 at a safepoint before anything else (see [Core 1 life cycle](#core-1-life-cycle)), then clears every adapter root and marks the module uninitialized. `init()` refuses to run while core 1 runs a thread, resets the supervisor and the relay and clears every root. Run the experiment once per boot. Ctrl-D runs it again.

### Garbage collection

Upstream rp2 MicroPython collects while the other core keeps running. `mp_thread_gc_others()` scans the other core's whole stack but not its registers, and the other core may move a pointer from an unscanned object into a scanned one during the mark. Either can free a live object. Upstream also runs every finaliser inside the sweep, on the collecting core, with the GC mutex held. The P04 image keeps the port's mark and sweep code and changes when it runs, what else may run meanwhile, and when finalisers run. The architecture records this as a [decision](architecture.md#decision-stop-the-world-collection-with-deferred-finalisers-p04).

The link step wraps `gc_collect()`. The link map's cross-reference table shows that `gc.c` (`gc_alloc` when the heap is full or past its threshold) and `modgc.c` (`gc.collect()`) reference `__wrap_gc_collect` and that nothing references the port's `gc_collect` any more. `__wrap_gc_collect` in [`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) does this:

1. It refuses to run from an interrupt handler (`gc_irq_refused`). The handler may have interrupted this core inside `gc_alloc()`, and the recursive GC mutex would let it in.
2. It takes MicroPython's GC mutex. The other core can no longer allocate, free or start a collection.
3. It decides from core 1's life-cycle state ([`zeniba_safepoint.h`](../firmware/runtime/zeniba_safepoint.h)). If core 1 is off, it collects alone. If core 1 is running, it parks it first. In any other state it collects nothing (`gc_refused`). Core 1 always parks core 0, whose park interrupt is enabled before core 1 starts.
4. To park, it masks its own interrupts, writes a fresh epoch to `park_request[peer]` and rings the peer's SIO doorbell. The mask stays on through the wait, a timeout and its withdrawal, the collection and the release (see [Flash lockout](#garbage-collection)). The doorbell interrupt has the lowest priority, so it enters only from thread mode, after every other handler has returned, and never inside code that masks interrupts.
5. The handler masks every interrupt on the parked core first. The hardware has pushed r0-r3, r12, lr and pc onto the interrupted stack, and `park_here()` stores r4-r11 in a local array on the same stack. It records whether the core was inside a callback (`gc_parked_busy`) and publishes the epoch in `park_ack[peer]`. From then until release nothing runs on that core, including higher-priority handlers and Python hard IRQs.
6. With its interrupts masked (from step 4, or from here when it collects alone), the collector runs the port's collector body in place: `gc_collect_start()`, `gc_helper_collect_regs_and_stack()`, `mp_thread_gc_others()`, then `zs_finish_mark()`, then the finaliser harvest described below, then `gc_collect_end()`. The derivation checks that the port's `gc_collect()` still consists of exactly those four calls. The parked core's registers are in memory on a stack the port scans whole: core 0's linker stack region from core 1, or the GC heap block holding core 1's stack from core 0.
7. It clears `park_request[peer]` and signals the event, and only then unmasks and releases the GC mutex. The peer unmasks and returns from the interrupt. If the harvest queued anything, it schedules the finaliser node on core 0.

Between the mark and the end of the sweep no code but the collector runs on either core. The root graph cannot change under the mark, and no handler can see a block the sweep is about to free. `gc_stopped_max_us` measures that window, which is the interrupt latency a collection adds on the parked core. The collector's own latency also includes the wait for the park, `gc_park_max_us`, which is a few microseconds when the peer parks and at most the 250 ms timeout when it cannot.

**Finalisers run after the collection.** A finaliser may take any lock. A socket's close takes the PendSV/lwIP mutex through `lwip_lock_acquire()`, a file's close may write flash through the SDK's lockout, and a TLS or VFS object may call guest Python that takes a `_thread` lock. Running one inside the collection deadlocks if the parked core holds that lock, or if the other core waits for the GC mutex while holding it. So the collector runs none. In the stopped window `zs_harvest()` walks the finaliser table. Every block with its finaliser bit set that the mark left unmarked is unreachable. It goes into a 32-entry root array, and the collector marks it and everything it references. The port's finaliser pass then finds nothing to run, and the sweep frees nothing a queued object needs. When the queue is full, the object is only marked and a later collection queues it (`finalisers[3]`).

**The root mark finishes before the harvest.** The pinned port's mark stack holds 1,024 blocks. When it overflows, `py/gc.c` sets a flag and finishes the mark later, at the start of `gc_collect_end()`, by rescanning every marked head. Until then an unmarked block may still be reachable. The harvest therefore runs `zs_finish_mark()` first. While the flag is set, it clears it and passes every marked head that is not no-scan to `gc_collect_root()`, as `gc_deal_with_stack_overflow()` does. Each round that overflows again marks at least one more block, so the loop ends, and the harvest always sees a complete mark. A heap whose mark overflows on every collection still gets its finalisers queued, on the first collection that finds them unreachable. Marking the queued objects may overflow again. `gc_collect_end()` finishes that mark before the sweep. `gc_mark_overflows` counts collections whose root mark overflowed. The derivation checks the pinned `gc_collect_root()`, the no-scan skip and the first line of `gc_collect_end()`.

Core 0 runs the queue from system context only: from `run()` between callbacks, or from a static scheduler node outside `run()`. Inside a foreground callback the node does nothing and `run()` picks the queue up after the callback (`finalisers[6]`). For each object it checks under the GC mutex that the block is still an allocated head with its finaliser bit, clears the bit, holds the object in a root, and calls `__del__` the way `gc_sweep_run_finalisers()` does, with the scheduler locked and exceptions caught. No lock is held and both cores run, so a finaliser waiting for a lock simply waits for its owner to release it. The object becomes ordinary garbage and the next collection frees it.

Two wrappers keep the queue exact. `gc_free()` and `gc_realloc()` from outside `py/gc.c` remove a queued object from the queue before the block can be freed or moved. Within `gc.c` only `gc_realloc()` calls `gc_free()`, which the derivation checks. A queued object keeps its finaliser bit until its `__del__` starts, so a soft reset's `gc_sweep_all()` finalises whatever is still queued, and the reset only forgets the queue.

Compared with upstream, finalisers run a little later, on core 0, and may allocate. The pinned image has no Python-level `__del__` for user classes, so every finaliser in the image is a native one. The linked objects with a finaliser are sockets (`modlwip`, `modsocket`), TLS (`modtls_mbedtls`), files (`vfs_fat_file`), I2S, the I2C target, `machine.Timer`, `rp2.DMA` and a few Pimoroni drivers.

**Lock order.** The GC mutex comes first, then the park handshake. The collector takes no other lock between parking the peer and releasing it, because the port's mark and sweep take none and no finaliser runs there. A parked core may hold any mutex, the PendSV/lwIP mutex included, since nothing in the stopped window needs it. It never parks while holding a spin lock or inside an atomic section, because those mask interrupts and the doorbell waits until they unmask. The mailbox spin lock is never held across an allocation, a collection or a Python call. The finaliser runner holds the GC mutex only to take one queue entry, never while it calls `__del__`. Only the holder of the GC mutex rings a doorbell for a park, so the two cores never park each other.

**Concurrent collections.** When both cores need a collection, the first to take the GC mutex parks the other. The second waits for the mutex in `recursive_mutex_nowait_enter_blocking`, which spins with interrupts enabled, so it parks there. After the first collection it takes the mutex and parks the first core in turn. A collection requested during a collection on the same core is refused (`gc_nested`).

**Flash lockout.** A flash write on either core runs the SDK's lockout first: it pushes a request into the other core's SIO FIFO and waits for the other core's FIFO handler to echo it. That handler then spins with interrupts masked until the write ends. A write may start in thread mode, with interrupts enabled while it waits, or from a hard IRQ handler, where neither the park doorbell (lowest priority) nor the FIFO handler (same priority) can preempt the wait. Two hazards follow for a collector that leaves any interrupt enabled while the peer may be parked:

- It becomes the lockout victim of a core that then parks: the collector spins until the write ends, the writer stays parked until the collector releases it, and the park timeout never runs.
- A hard IRQ on the collecting core writes flash: its request goes to the parked core, which cannot answer before its release, and the release never comes because the collector is the one waiting.

So `park_and_collect()` masks every interrupt on the collecting core before it rings and restores the mask only after `release_peer()`, and after the withdrawal when the park times out. The previous image disabled only the FIFO interrupt around the park and restored the mask before the release, which left both the wait and the release open to the second hazard.

While the collector is masked, the system still makes progress. A peer in thread mode with interrupts enabled parks, including while it waits for the GC mutex or for the acknowledgement of a lockout it started itself. That lockout is answered after the unmask. A peer that cannot park, because its interrupts are masked or it is inside a handler such as a hard IRQ waiting for the collector's lockout echo, needs nothing from the collector to keep running, and `park_peer()` withdraws the request after 250 ms. `time_us_32()` reads the timer directly, so the timeout works with interrupts masked. The collector's own pending interrupts, a hard IRQ's flash write included, run after the release, when the peer can answer again. A handler's flash write that finds the lockout mutex held by the other core's thread waits for a FIFO handler that cannot run on its own core. That deadlock is in the vendor code and does not involve the collector.

`host_safepoint` explores every interleaving of two cores whose threads each collect and then write flash, while each core may also take one hard IRQ that writes flash. It finds no stuck state, and it reaches each core waiting for a park while the other core's hard IRQ waits for that core's lockout echo. With hard IRQ writes it finds stuck states for the previous image and for a mask lifted before the release. Without the mask or the FIFO disable, or with the FIFO interrupt back on before the release, thread writes alone get stuck. The audit follows every control-flow path of the linked `park_and_collect()` and `__wrap_gc_collect()`: interrupts are masked on every path into `park_peer()`, the collection and `release_peer()`, PRIMASK is restored only after the release, and no path returns masked. The same check fails on a copy of the function with the restore moved before the release.

**Fallbacks, all counted in `stats()`.** If the other core does not park within 250 ms, for example because guest code allocates inside `machine.disable_irq()`, the collector collects nothing (`gc_timed_out`). `gc_alloc()` then reports `MemoryError` instead of freeing a live object. The experiment requires `gc_refused`, `gc_timed_out`, `gc_nested` and `gc_irq_refused` to stay 0.

### Core 1 life cycle

Upstream's `mp_thread_create()` resets core 1 and starts it with `multicore_launch_core1_with_stack()`. Its `core1_entry_wrapper` clears `core1_entry` as soon as the thread function returns. From then on the port no longer roots core 1's stack, although core 1 still runs on it, rp2_flash.c stops locking core 1 out of flash writes, although core 1 still runs flash code, and the next `mp_thread_create()` may reset core 1 at any point, for example while it holds the GC mutex. A soft reset calls `multicore_reset_core1()` wherever core 1 is. P04 wraps `mp_thread_create()` and `mp_thread_deinit()` and owns core 1's life cycle from launch to reset. One predicate, `zs_core1_reusable()` in [`zeniba_safepoint.h`](../firmware/runtime/zeniba_safepoint.h), decides when core 0 may reset or reuse core 1: core 1 is off and `core1_entry` is clear. A new thread, `init()`, `retire_core1()` and the soft reset all wait for it.

**Launch.** `__wrap_mp_thread_create()` keeps the port's contract: same default and minimum stack size, the 512-byte margin and thread id 2. It raises `OSError("core1 in use")` while a core 1 thread runs, and from the start of a soft reset until `mp_thread_deinit()` has reset core 1. When the previous thread has returned but core 1 is still leaving, it waits up to 100 ms for the departure to finish. It allocates the new stack from the GC heap while core 1 is off, so that collection runs alone and the previous stack is still a root. It then claims the doorbell once per boot, installs the park handler, enables it on core 0, allocates the `SystemExit` a retirement will raise, resets core 1, stores the stack and argument in two adapter roots, writes the usable stack size (the allocation less 512 bytes) back to the caller, sets `core1_entry`, sets core 1's state to starting and launches `zeniba_core1_entry` with the whole allocation as its stack. modthread's `thread_entry` reads the usable size on core 1 for `mp_stack_set_limit()`, so it has to be in place before core 1 starts. The port wrote it after the launch, so a fast thread could take the whole allocation as its limit. The worker loop's stack paint never goes below the allocation either way. The root keeps the whole block alive and scanned, whatever limit the thread uses. That entry does what the port's wrapper did (lockout victim and PendSV setup), enables the park interrupt, sets the state to running and only then calls the thread function, so every core 1 thread can be parked before its first Python instruction. The launch returns once core 1 is running, or after 100 ms (`core1[2]`), in which case collections refuse to run. Core 1's stack and argument stay roots until core 1 is reset, whatever it is doing. The audit checks that only the adapter starts core 1 and that the port's `mp_thread_create` is not linked.

**Departure.** When the thread function returns, `zeniba_core1_entry` follows `ZS_DEPART_*`:

1. It takes the GC mutex, parking normally while it waits.
2. It disables its park interrupt, clears core 1's thread state and sets the state to off. Collectors from now on collect alone, and none can see core 1 leave the running state mid-collection.
3. It masks its interrupts. From here it runs only RAM code.
4. It releases the GC mutex, then clears `core1_entry`. That is its last shared store.
5. It loops in `core1_idle()`, from RAM with interrupts masked, and echoes every FIFO word back. A flash write that saw `core1_entry` set just before it was cleared still gets its lockout acknowledgement.

Until step 4 `core1_entry` is set, so flash writes lock core 1 out while it can still execute flash code, and its FIFO handler is enabled until step 3. Once `core1_entry` is clear, core 1 holds no lock and touches nothing but the FIFO, so core 0 may reset it at once. `host_safepoint` checks every step against what core 0 may do meanwhile (collect, reset core 1, write flash) and fails for the port's order and for the last two stores swapped. The audit checks the order of the calls and stores in the linked code. Experiment phase 0b starts 40 threads, each the moment core 1 has published off for the previous one, while `core1_entry` may still be set, with collections in between.

**Retirement.** Every soft reset path in `main()` joins at `soft_reset_exit`, and the pinned code prints `MPY: soft reboot` there first, before `MICROPY_BOARD_START_SOFT_RESET`. That print goes through `mp_hal_stdout_tx_strn()` to any guest dupterm stream, so guest code would run on core 0 while core 1 still runs. The derivation therefore makes `zeniba_soft_reset_begin()` the first statement after the label, ahead of the banner and before `main.c` deinitializes network, pins, UARTs and timers. It also closes launches, so a dupterm `write()` during the banner cannot start a new core 1 thread. The wrapped `mp_thread_deinit()` repeats the retirement and reopens launches after the reset. Both wait until core 1 is reusable. The audit follows every path through the linked `main()` and checks that the banner's `mp_printf` call comes right after `zeniba_soft_reset_begin()` with no call between them, and that the check fails with the two in the pinned order. The worker loop returns at its next idle point. A thread inside Python gets `SystemExit` at its next pending check: every 10 ms core 0 rings the doorbell with a retire request, and core 1's handler writes the exception into its own thread state. Only core 1 can tell whether that state is still live. It lives in modthread's `thread_entry` frame, so it is live exactly while it lies above the interrupted stack pointer, which the handler computes from the exception frame. A worker callback ends with status Exit. Any other thread ends silently. After the departure core 1 holds no mutex and is in no shared structure, and the port's `mp_thread_deinit()` resets it. `_zeniba.retire_core1()` runs the same retirement without the reset, and returns -1 instead of rebooting.

**Retirement timeout.** If core 1 is still not reusable after 2 s, for example blocked in native code that never checks for pending exceptions, the badge reboots through the watchdog instead of resetting core 1 at an unknown point. `core1_reboot()` masks core 0's interrupts, arms the watchdog with a 100 ms delay, resets core 1 and arms the watchdog again, because guest code on core 1 could feed or reprogram it until the reset. Only then does it write one line straight to the USB CDC FIFO, without MicroPython's console, dupterm or scheduler, and it waits for nothing. No guest code runs on either core between the timeout and the reboot. The audit checks this order in the disassembly.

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
| `drains` | Exceptional exits from `run()` that had Stop handshakes to finish, how many of those ran out of time after 2 s, and how many of those the background finished |
| `gc_parked`, `gc_parked_busy`, `gc_alone` | Collections per collecting core: with the other core parked, those whose parked core was inside a callback when it acknowledged, and with core 1 not running |
| `gc_refused`, `gc_timed_out`, `gc_nested`, `gc_irq_refused` | Collections refused per core: core 1 started but cannot be parked yet, the other core did not park within 250 ms, requested during a collection, or requested from an interrupt handler |
| `gc_max_us`, `gc_park_max_us`, `gc_stopped_max_us` | Longest collection including the park, longest wait for the other core to park, and longest time both cores had interrupts masked, per collecting core |
| `gc_mark_overflows` | Collections per collecting core whose root mark overflowed the mark stack and was finished before the finaliser harvest |
| `finalisers` | Objects queued for their finaliser, finalisers run, still pending, kept for a later collection, forgotten because freed or resized explicitly, skipped as no longer valid, and runs deferred because a foreground callback was active |
| `core1` | Core 1 threads launched and retired since boot, and launches that did not reach the running state in time. A soft reset keeps these. |

`_zeniba.roots()` reports whether each slot still holds roots, `_zeniba.core1_state()` the life-cycle state, `_zeniba.core1_reusable()` whether core 1 has also finished its departure (`zs_core1_reusable()`), and `_zeniba.world_stopped()` whether a collector has the world stopped. The last allocates nothing, so a hard IRQ handler may call it.

## Static evidence

Observed on 6 December 2026 with Nix 2.34.9 on x86_64-linux, sandbox enabled, at the head named in the PR. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `zenibaos-p04-experiment.uf2` | `8680432ea8be70a2b253a5117c2c47579cf15237a00bb83103f88dca35a95ef1` |
| `zenibaos-p04-experiment.elf` | `5562d145e2b3a8e2344963181d1719d68d94a8e8d04e2f561b61fbe3dac2bbba` |

The ELF digest includes the Nix store paths of the runtime sources, so a change to any adapter or supervisor source changes it. The LED image `zenibaos.uf2` is unchanged at `3d38ae81…`.

| Fact | Reference 3.1.1 | P04 experiment |
| --- | --- | --- |
| Binary end | `0x1014e040` | `0x1015752c`, below ROMFS at `0x10200000` |
| Static SRAM | 486,720 bytes, ends `0x20076d40` | 485,216 bytes, ends `0x20076760` |
| Core 0 stack | 12 KiB, `0x2007f000-0x20082000` | unchanged |
| Core 1 | PicoVector, 4 KiB `.bss` stack | Worker dispatcher, 16 KiB stack in the PSRAM GC heap (set by the experiment) |
| Adapter and supervisor SRAM | none | 1,624 bytes: supervisor 464, notice ring 256, park handler and core 1 entry, departure and idle code 402, the rest counters, mailbox, telemetry and life-cycle state. The finaliser queue and the other roots live in `mp_state_ctx`. |

Removing PicoVector's core 1 stack saves more SRAM than the adapter adds. The 300 KiB framebuffer is still the largest object. Shrinking it is P02's work.

The `runtime-host-abi` check runs three host programs:

- `host_supervisor` builds the supervisor for the host with the `vm` feature and drives it from C through `zeniba_supervisor.h` exactly as the adapter does, including `zeniba_sv_phase` through a foreground stop.
- `host_relay` runs [`zeniba_relay.c`](../firmware/runtime/zeniba_relay.c) against that supervisor with a hand-driven worker and a simulated clock. An owner raises `KeyboardInterrupt` while its worker sits in a 3 s callback. The drain gives up at 2 s. With no further `run()`, the worker's return kicks the background, which sends the Stop, frees the slot, clears the worker's roots and issues the owner-stopped notice. Two more cases cover a worker that returns during the drain but answers its Stop late, and one that answers within the bound. Removing the kick or the background service makes the test fail.
- `host_safepoint` runs the collect plan for every core 1 state and the finaliser harvest on synthetic allocation and finaliser tables: queueing order, objects kept alive through a queued object, a full queue and the last-used-block bound. After each harvest no unmarked block has its finaliser bit set. A simulated heap with a one-entry mark stack overflows on every collection: `zs_finish_mark()` completes the mark, reachable objects with a finaliser stay unqueued, garbage is queued on the first collection and freed once finalised, and the previous harvest, which skipped overflowed collections, queues nothing. The departure table checks each `ZS_DEPART_*` step against collections, resets and flash lockouts. The park and lockout model explores both cores collecting and writing flash, from their threads and from one hard IRQ each, in every interleaving.

`supervisor-tests` covers `runtime.rs` with nine tests: echoed commands on both slots, a foreground exception while a worker callback is in flight, a worker start failure freeing the slot, exit, rejected acknowledgements, requests from instances and out-of-range arguments, full or stopping targets, and the phases an interrupted owner and its busy worker pass through until both Stops are answered.

The experiment audit checks the link map's cross-references and the disassembly for every wrapped function. Nothing calls the port's `gc_collect` any more. Only the adapter calls the originals of `gc_free`, `gc_realloc` and `mp_thread_deinit`, apart from `gc_realloc`'s own call to `gc_free`. Nothing calls the port's `mp_thread_create`, which is not linked. Only the adapter's create launches core 1, and core 1 is reset only there, in the port's `mp_thread_deinit` and in `core1_reboot`. `gc.c`, `modgc.c`, `malloc.c`, `mpthreadport.c` and `main.c` reach the wrappers. Nothing calls `multicore_launch_core1` or `multicore_launch_core1_raw`, only the adapter claims a doorbell, and `main.c` calls `zeniba_soft_reset_begin`. In the disassembly the park handler executes `cpsid i` before it acknowledges. Only `park_and_collect` parks and releases, and on every path through it interrupts are masked before `park_peer` and stay masked until after `release_peer` (see [Flash lockout](#garbage-collection)). `main` calls `zeniba_soft_reset_begin` right before the soft reboot banner on every path. Core 1's departure, which runs from SRAM, publishes running, runs the thread, takes the GC mutex, publishes off, masks, releases the mutex and only then clears `core1_entry`, and after masking calls nothing but the RAM mutex release. A retirement timeout masks, arms the watchdog, resets core 1 and rearms before its only other calls, the USB CDC write. Adding a `pyexec.c.o` reference to `gc_collect` in a copy of the link map makes the audit fail.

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
   The first run has usually finished before the console opens. Press Ctrl-D for a soft reset. The experiment runs again for about 35 seconds and prints one `P04 <ms> ms ...` line per notice, check and statistic. It ends with `P04 ... RESULT PASS n/n checks passed` or lists the failed checks. The run leaves the worker loop idle on core 1, so each Ctrl-D also exercises the soft reset's retirement. The `BOOT core1` line of the next run shows the retired count growing, and no `core 1 did not return` line or watchdog reboot may appear.
5. Repeat Ctrl-D twice more (`p04-run2.log`, `p04-run3.log`). Then unplug the badge, wait five seconds, reconnect and capture one run after the cold boot.
6. Restore the stock firmware. Hold HOME and press RESET, then copy the published `tufty-v3.1.1-micropython.uf2`. Check that the launcher starts and your files are present.

The experiment runs eleven phases with ticks posted every 10 ms. Every reservation must return the slot's next generation exactly, starting from 1 after `init()`, and every progress check counts events of that exact generation.

| Phase | Setup | Checks |
| --- | --- | --- |
| 0, 1.5 s | Before the worker loop starts, `_thread` runs a different function on core 1. It allocates, verifies and calls `gc.collect()` every 16th round, then returns. Core 0 forces a collection every 5 ms meanwhile. | Core 1 is off before, running as soon as `start_new_thread` returns, and off again after the function returns. No verification failure. Every core 0 collection parked core 1, except at most the last, which may run after core 1 is off. Core 1's collections parked core 0. None was refused or timed out. |
| 0b | 40 core 1 threads that each allocate a list and return. Core 0 busy-waits without sleep until the previous thread has written its result and core 1 has published off, the first departure step after the thread returned. It then starts the next one at once, while core 1 may still hold the GC mutex and `core1_entry` is still set. Every fourth round core 0 collects. | No `OSError`, all 40 launched and finished with their lists intact, and core 1 off and reusable at the end. The detail reports how many launches found the departure unfinished. |
| 1, 8 s | Independent worker and foreground both run `Allocator`: each event allocates a dict, a 96-byte bytearray, a 24-item list and string garbage, keeps the last 48 objects and verifies all of them, and calls `gc.collect()` every 8th event. A hard `machine.Timer` interrupt fires every millisecond on core 0 and records whether `world_stopped()` is true. | Generations 1 and 1. At least 100 events per instance and 10 forced collections per core, no integrity failures, `current()` equals ctx on every callback, the foreground on core 0 and the worker on core 1. Each core's collections during the phase parked the other core at least as often as that core forced one, none ran alone and none was refused. At least one callback started while the other core was inside a callback. On each core, at least one collection parked the other core while it was inside a callback, as recorded by the parked core when it acknowledged. More than 4,000 timer interrupts ran and none while the world was stopped. `current()` is `None` in system code. |
| 2 | Foreground 1 stopped, `Raiser` launched as foreground 2 and raises `ValueError` on its 20th event | Stop notice with reason raised, class 6 and a nonzero line. Worker 1 completes at least 50 more events in the next 2 s. `Allocator` relaunches as foreground 3. |
| 3 | Worker 1 stopped, `Raiser` spawned as worker 2 | The mirror image. Foreground 3, the relaunched instance, completes at least 50 events in 2 s. |
| 4 | Worker 3 whose `start` raises | Stop notice with reason start-failed and class 6, and no started notice. Worker 4 reserves the slot and completes at least 25 events in 1 s. |
| 5 | Foreground 4 `Owner` spawns worker 5 from `start`, then raises at event 10 | The owner stops with reason raised and its worker with owner-stopped. Worker 6 and foreground 5 relaunch and each completes at least 30 events in 1.5 s. |
| 6 | Foreground 6 `Interrupter` spawns worker 7, then raises `KeyboardInterrupt` at event 10 | `run()` raises `KeyboardInterrupt`. Read before anything runs the dispatchers again, both slots are free, the owner's stop notice has reason raised and class 3, its worker's has owner-stopped, and `drains` shows a drain that finished in time. Worker 8 and foreground 7 relaunch and progress as in phase 5. `register()` now raises `RuntimeError`. Both are then stopped. |
| 7, 4 s | Worker 9 and foreground 8 run `SocketChurn`: `Allocator` plus an lwIP socket created, dropped and collected every other event. Both cores take the PendSV/lwIP mutex for their sockets while the other core's collections run. | Both slots keep running. At least 20 sockets per core. After both stop and three more collections, at least as many finalisers ran as sockets were made, none is pending and none was skipped. Four new sockets can be opened, so the PCBs came back. No collection timed out. |
| 8 | Foreground 9 `LongOwner` spawns worker 10, a `Sleeper` whose first event sleeps 3 s, then raises `KeyboardInterrupt` at event 10 while the worker sleeps | `run()` raises after one late drain, with the foreground free and the worker stopping. The system code then only sleeps. Within 4 s of the raise the worker is free, its roots are released, the late drain counts as finished, the owner's notice has reason raised and class 3, and the worker's has owner-stopped. |
| 9 | Worker 11, a `Sleeper`, is inside its 3 s first event | `retire_core1()` ends it within 500 ms and core 1 is off. A thread that only sleeps is started and retired the same way. A new worker loop starts, receives worker 11's Exit status from the interrupted callback, and the supervisor stops worker 11 with reason exited. Since boot, core 1 has been launched at least four times and retired at least twice. |

After the phases the started notices must equal the expected list exactly: every launch except worker 3, once each. The stopped notices must equal the expected list exactly, with the expected reason for each. An unexpected stop, such as an allocator raising `MemoryError`, fails the run.

Final checks: no rejected acknowledgements, no lock violations and no wrong-core dispatch on either core, no refused core 1 calls, no dropped notices, no refused, timed-out, nested or interrupt-requested collections, exactly one late drain and it finished, no pending or skipped finaliser, stack peaks between 0 and the stack size on both cores, a worker stack limit of exactly the 16 KiB allocation less the 512-byte margin and the port's 256-byte stack check margin, and a heap peak below the heap size.

Record for each run: board revision if visible, firmware commit and UF2 digest, whether it was a soft or cold boot, the full log including every `STAT` line, and `RESULT`. Report `stack_peak`, `heap_peak_used`, `max_callback_us`, `gc_max_us`, `gc_park_max_us` and `gc_stopped_max_us` from the check lines as the stack, heap and collection measurements. `gc_stopped_max_us` is the longest time a collection kept both cores' interrupts masked. Remove nothing except personal data. The experiment uses no credentials.

## Known limits and risks

- Core 0 relays worker commands only between foreground callbacks. A slow foreground callback delays the worker's next command but not a worker callback already running. P05 and later tasks move dispatch to a point that does not depend on foreground callback length, if measurements show it matters.
- A collection masks interrupts on both cores from the mark to the end of the sweep, and on the collecting core from the doorbell to the release. Interrupt latency on the parked core grows by up to `gc_stopped_max_us`, and on the collecting core by up to `gc_park_max_us` plus that. A peer that cannot park keeps the collector masked for the 250 ms timeout. Hardware FIFOs keep their data meanwhile, and the USB controller answers the host with NAKs. If the bench shows the window breaking a service deadline, masking only during the mark keeps the root graph stable, because a pointer moved after the mark cannot point at anything the sweep frees. That change goes back to the architecture decision first.
- Finalisers run after the collection on core 0, from system context. A finaliser of an object that became garbage on core 1 runs on core 0. While a foreground callback runs, they wait until it returns. Up to 32 objects wait at a time. Further unreachable objects with finalisers stay allocated until a later collection has room for them.
- A collection that cannot park the other core within 250 ms collects nothing, so `gc_alloc()` may raise `MemoryError` while the other core keeps interrupts masked that long.
- A soft reset waits up to 2 s for the core 1 thread to return and reboots the badge if it does not, for example when the thread blocks forever in `lock.acquire()` or in a native busy loop. A guest that catches `SystemExit` in a loop gets it again every 10 ms.
- The worker stack lives in the PSRAM GC heap because the adapter's `mp_thread_create`, like the port's, allocates it there. Stack access is slower than SRAM and goes through the QMI that flash writes also use. P02 and S02 measure the effect.
- `gc_info()` sampling holds the GC lock for one table walk every 50 ms, which briefly blocks the other core's allocations.
- The radio is never associated. Phase 7 uses lwIP sockets without a network interface. Network servicing on either core is P07's work.
