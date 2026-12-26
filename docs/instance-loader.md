# Per-instance loader and teardown (P05)

Task P05 of the [V1 plan](v1-implementation-plan.md) gives every process instance its own package, globals, module cache and outstanding operations, and releases all of them between callbacks when the instance stops. It builds on the [threaded VM](threaded-vm.md) of P04: the same image, adapter and supervisor, with a loader and an operation table added to the adapter. This page covers the interfaces, the checks that run without a badge and the bench procedure. Nothing here has run on a badge yet. The hardware gate stays open until someone runs the procedure below on a retail Tufty and records the result in a separate evidence PR.

## Commands

```sh
nix build .#tufty2350-p05-experiment
nix build .#checks.x86_64-linux.tufty2350-p05-experiment
nix build .#checks.x86_64-linux.runtime-host-loader
nix build .#checks.x86_64-linux.runtime-host-abi
nix flake check
```

`nix build` with no attribute still builds the LED bring-up image. `tufty2350-p04-experiment` links the same runtime and still freezes the P04 experiment.

The P05 package has the same layout as the [P04 package](threaded-vm.md#commands) with `p05` in the file names: `zenibaos-p05-experiment.uf2`, `.elf`, `.elf.map`, `.dis`, the Rust library and the licenses. [`experiment/tufty2350/default.nix`](../experiment/tufty2350/default.nix) takes a `variant` argument. Both variants build the same adapter. They differ in the frozen experiment module, the `main.py` that runs it, the version string and the board name.

## Files

| File | Contents |
| --- | --- |
| [`zeniba_loader.c`](../firmware/runtime/zeniba_loader.c), [`.h`](../firmware/runtime/zeniba_loader.h) | Package contexts, the import resolver and package file reads. Depends on MicroPython only, so the unix port runs it on the host. |
| [`zeniba_ops.c`](../firmware/runtime/zeniba_ops.c), [`.h`](../firmware/runtime/zeniba_ops.h) | The outstanding operation table: timers now, native completions such as P07's transfers later. Plain C with a port lock. |
| [`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) | The `_zeniba` bindings, the launch of a package, operation delivery and the teardown at Stop |
| [`zeniba_p05.py`](../experiment/tufty2350/zeniba_p05.py) | The on-device experiment |
| [`tests/host_ops.c`](../firmware/runtime/tests/host_ops.c) | The operation table against the host build of the supervisor |
| [`tests/unix/`](../firmware/runtime/tests/unix) | A unix port variant and test module that run the loader with every import routed through it |

## Packages and imports

`_zeniba.register_package(app, root, entry)` registers a package under an app reference, alongside the factories `register()` takes. Before the first `run()` anyone may register. After it, U01 allows system code on core 0 between `run()` calls to replace a package registration while the supervisor reports no launch pending, and raises `OSError(EBUSY)` otherwise ([launcher](launcher.md#launching-any-listed-package)). Factories still register before `run()` only. `root` is an absolute path without a trailing slash, at most 64 bytes, and `entry` names a `.py` (or `.mpy`) file directly under it. Launching the app creates a fresh context for the instance's slot, loads the entry module into it and uses the module as the app object, so `start(ctx)` and `on_event(ctx, kind, arg)` are module-level functions. A context is the package root and a module cache, a dict from full module name to module. Both live in MicroPython root pointers, one pair per slot. Only the slot's own dispatcher writes them.

The board header defines `mp_builtin___import__` as `zeniba_import`, the replacement hook `py/builtin.h` offers ports. The import statement and `__import__()` both reach it. The build fails if the pinned MicroPython lines that hook relies on change. On a thread that the adapter reports as bound to an instance with a context, an import resolves against that instance only, in this order:

1. its module cache,
2. non-extensible built-in modules (`gc`, `sys`, `_zeniba`, ...),
3. `<name>.py`, `<name>.mpy` or a directory `<name>/` under the package root, or under the importing package's `__path__` for a submodule,
4. extensible built-in modules (`json`, `os`, ...), so a package file can shadow them.

Anything else raises `ImportError`. An instance never sees `sys.modules`, `sys.path`, the working directory, frozen Python modules or another instance's cache. Every other import, from system code or an unbound thread, goes to MicroPython's default importer unchanged. Apps registered with `register()` still run under the default importer and share `sys.modules`.

A directory is a package: it gets `__path__` and runs its `__init__` if present. Relative imports work inside a package and fail beyond the top level. A module enters the cache before any of its code runs, so a circular import finds the partly initialised module, as in CPython. While a submodule is still loading, a circular import of it, such as `from p import child` inside `p/child.py`, returns the partly initialised module without binding it to the parent. The parent gets the submodule only once it has loaded. If loading raises, that module leaves the cache again, and the parent package too if the module is bound there under its name, and the exception propagates. Modules it imported successfully stay, and the next import runs it again.

A package whose `__init__` raises after importing a submodule leaves the cache, but the submodule stays. The next import creates a new package module, and its submodule imports are answered from the cache. Whenever the cache answers a submodule import, the loader binds the cached module to the parent package if the parent has no attribute of that name yet. So after a retry `p.child` is the same `child` module object the first attempt loaded, at every level of a nested package and through circular imports. A name the package binds itself is never overwritten.

A module that bound a failing module during a circular import keeps that binding. After `a` imports `b`, `b` binds the partly initialised `a`, and `a` raises, `b` stays cached and still refers to the detached first `a` after a retry creates a new one. CPython and MicroPython's default importer behave the same way. The detached module's code still runs and may import, and a relative import from it resolves against its own instance. Before a retry, such an import reruns the failed package, as an absolute import would.

Each context gets a new owner token, an empty object compared by identity, and every module the context creates stores it in its globals as `__zeniba_owner__` before any of its code runs. The loader accepts a relative import only from globals that hold the calling instance's token, whether the module is cached or detached. Code of another instance is refused with `ImportError` and loads nothing into the calling instance's cache: another package, a root that is a string prefix of the package's, another instance of the same package, and an earlier instance in the same slot with the same root all hold other tokens. A token lives as long as a module that holds it, so its address is not reused while such code can run, and torn-down contexts with their detached modules are collected like any other garbage. Guest code can read or delete its own module's `__zeniba_owner__`. Deleting it only disables that module's relative imports.

Module names must be identifiers. Each loaded module records `__file__`. Sources and `.mpy` files are read whole into the heap, at most 64 KiB each.

## Package files

| Call | Result |
| --- | --- |
| `_zeniba.read(name)` | The package file `name` as bytes, at most 64 KiB |
| `_zeniba.path(name)` | Its absolute path, for APIs that open files themselves |

Both act on the instance bound to the calling thread and raise `RuntimeError` elsewhere. `name` is package-relative: non-empty components separated by `/`, none of them `.` or `..`, no backslash, not absolute, at most 96 bytes. Anything else raises `ValueError` before the filesystem is touched, so two packages can both read `asset.txt` and each gets its own.

The vendor VFS has no lock of its own, and both dispatchers import and read files. The loader therefore takes a blocking SDK mutex around each `stat`, `open`, read and close, never while guest code runs. A core waiting for it keeps its interrupts enabled and parks for a collection like any other.

## Operations and late completions

An operation is something an instance has outstanding outside a callback. Each slot has eight entries. A handle encodes the slot, the entry and a 24-bit sequence number that changes whenever the entry is freed, so a handle names one use of one entry and goes stale when that use ends.

| Call | Who | Effect |
| --- | --- | --- |
| `_zeniba.after(ms, callback[, period_ms])` | instance | Calls `callback(ctx, handle)` once `ms` have passed, then every `period_ms` if given. Ticks that delivery missed merge into one. Up to 2,000,000 ms. |
| `_zeniba.listen(callback)` | instance | Calls `callback(ctx, handle)` whenever the handle is completed. Completions that arrive before delivery merge into one. |
| `_zeniba.cancel(handle)` | instance | Ends one of its own operations and drops a completion already queued for it. False if the handle is stale or belongs to another instance. |
| `_zeniba.signal(handle)` | system, core 0 | Completes a `listen()` handle. False, and counted, if the handle is stale. |
| `_zeniba.operations(slot)` | system | Live operations of the slot |

The callback object sits in a root-pointer array indexed by slot and entry, set before the operation can complete. A guest owns an operation only once `after()` or `listen()` has returned its handle. On the badge a handle above `0x3fffffff` does not fit a small int, so turning it into a Python int allocates and can raise `MemoryError`. [`zeniba_op_open.h`](../firmware/runtime/zeniba_op_open.h) therefore opens the entry, builds the int, and only then roots the callback and arms a timer. If building the int raises, it closes the entry before the exception leaves the call, so no entry, root or timer outlives a call that returned no handle. Between `run()` passes core 0 finds ready operations and posts each as a supervisor event of kind `ZENIBA_EVENT_OPERATION` (0x8001) with the handle as its argument. The supervisor checks the instance generation, and the slot's dispatcher calls `zo_deliver()` before any guest code runs. Delivery runs the callback only for the event core 0 posted for that live handle, the same slot and the same generation. A cancelled operation, a completion queued before a cancel or stop, a handle of an earlier instance and a forged handle all count as stale and never reach Python. Event kinds from 0x8000 up belong to the adapter, and `_zeniba.post()` refuses them. S01 adds two more kinds that `zo_signal()` completes, `ZO_KIND_IPC_REQUEST` and `ZO_KIND_IPC_SERVICE`. Their events go to the IPC binding instead of straight to the callback ([IPC](ipc.md#how-it-works)).

## Teardown

A Stop is answered between callbacks. The supervisor sends it after the instance's current callback has returned, and after a failed `start` too. The dispatcher then releases, in this order:

1. every outstanding operation of the slot, through `zo_stop_slot()`. Each handle goes stale first, so nothing can be posted for it any more and anything already queued is dropped at delivery. A registered native service hook hears about each cancelled handle.
2. the operation callbacks,
3. the package context, root and module cache, so the instance's modules and globals become garbage unless something else refers to them,
4. the app object and the ctx tuple.

The slot is reused only after the Stop is acknowledged. A Launch that still finds operations or a context in its slot releases them first and counts the operations in `ops_cancelled`. `_zeniba.roots()` reports a slot as holding roots while any of the four remain.

A soft reset ends every instance without a Stop. The operation table closes with the VM, not at the next `_zeniba.init()`. `zeniba_soft_reset_begin()` calls `zo_shutdown()` right after core 1 has stopped, and `mp_thread_deinit()` and `zeniba_vm_ready()` call it again, each before they clear the operation callbacks and the other roots. Under the table lock, `zo_shutdown()` makes every live handle of both slots stale and closes the table. With the lock released it then passes each of those handles to the native cancel hook. As a result:

- a native completion that races the reset, or arrives at any time before the next `init()`, finds a stale handle. `zo_signal()` returns `ZO_STALE` and counts it.
- an event already queued for an old handle is dropped at delivery.
- old-VM Python that still runs, such as a callback that `mp_usbd_deinit()` dispatches, and the hook itself cannot open an operation. `zo_open()` returns `ZO_CLOSED`, and `after()` and `listen()` raise `RuntimeError`.
- the hook hears about each handle once. The later calls find nothing live.

`init()` calls `zo_reset()`, which passes anything still live to the hook, clears the counters and opens the table. The table starts closed at power-on.

## Shared contract for native services

P07's network service and later native services complete operations through this table instead of posting events themselves:

- Open the transfer's entry with `zo_open(slot, generation, ZO_KIND_NATIVE, &handle)` for the instance bound to the calling thread, and root its Python callback in the slot's callback array, in the order `zr_open_operation()` in `zeniba_op_open.h` uses for `listen()`. Expose that through the runtime rather than a second table.
- Report a completion with `zo_signal(handle)`. `ZO_STALE` means the instance cancelled or stopped. The service then releases its own resources and reports nothing.
- Register one cancel hook at boot with `zo_set_cancel_hook(fn, ctx)`. `zo_reset()` keeps it. It runs with the table lock released and no guest code running, once for each live handle that ends without the instance closing it. A Stop calls it for the stopping slot's handles on that slot's dispatcher thread, which may be either core. A soft reset calls it for both slots' handles on core 0 after core 1 has stopped and before the old heap is swept. `init()` calls it for anything still live. The hook must not allocate on the MicroPython heap or block. It marks the native work aborted and lets the service release it from its own context. A completion it reports later gets `ZO_STALE`.
- Keep transfer data out of the event. The event carries the handle only, and the callback reads results through the service.

The table holds no heap pointers and its lock is the mailbox spin lock, so `zo_signal()` is safe from core 0 system code and service callbacks outside interrupt context. Before the first `init()` claims that spin lock, core 1 has never run, and the lock masks core 0's interrupts instead.

## Instrumentation

`_zeniba.stats()` gains these keys:

| Key | Contents |
| --- | --- |
| `ops_cancelled` | Operations a Stop or a Launch cleanup cancelled, per slot |
| `ops_stale` | Operation events dropped without running guest code, per slot |
| `ops` | The table: opened, closed, cancelled, posted, delivered, stale deliveries, stale signals, refused because full, coalesced ticks |
| `loader` | Per slot: contexts created, torn down, modules loaded, cache hits, built-in imports, rollbacks, imports not found, files read, names rejected |

`_zeniba.modules(slot)` returns the slot's module cache, or `None`, for inspection by system code.

## Host tests

`runtime-host-abi` now runs a fourth program, `host_ops`. It plays core 0's posting loop and both dispatchers against the host build of the supervisor. It covers handle staleness and reuse, one-shot and periodic timers with coalescing, a full event queue that leaves operations ready for the next pass, and a foreground replaced while two completions are queued. The cancel hook sees both handles, the replacement's entry reuses the index with a new handle, a late native signal is detached, posts with the old generation or a forged handle never reach guest code, and the worker's operations keep completing. A soft reset with three completions queued passes each of the four live handles to the hook once, with the lock released, while the hook itself tries to open an operation and to complete its handle. Both are refused. Late signals, opens, arms and closes all fail, the queued completions reach no guest code, and repeated shutdowns cancel nothing twice. After the next `init()` the old handles stay stale against the new instance in the same table entry, and an `init()` without a soft reset passes the new live handle to the hook once. The table refuses opens before the first `init()`.

`runtime-host-loader` builds the unix port from the pinned MicroPython source with a variant that routes every import through `zeniba_import`, as the badge does, and runs [`test_loader.py`](../firmware/runtime/tests/unix/test_loader.py):

- **Same-package pair.** Two slots load one package, and its helper module keeps a list. Each slot gets its own helper object and list. The foreground is then replaced 60 times with collections in between. Every new instance starts with an empty helper, the worker's list keeps all 62 values and its module object is unchanged, and the heap does not grow by the 16 KiB each old instance held.
- **Identical names.** Two packages each have `helper.py`, `asset.txt` and `assets/icon.bin`. Each instance imports and reads its own. Nine escaping or malformed names are refused and counted, and reads outside a callback raise.
- **Imports.** Circular imports with a partly initialised module, nested packages, `from` imports of submodules and relative siblings, `__path__` and `__file__`. A module that raises, a syntax error, a failure caught by its importer, a failing circular pair and a relative import beyond the top are all rolled back and rerun on the next import. Non-extensible built-ins win over a package file, a package file shadows an extensible one, and `sys.path` is invisible. Unbound code uses the default importer and `sys.modules`, which hold no instance module. Precompiled `.mpy`, the 64 KiB read limit, entry and root validation. The files lock is never held while module code runs.
- **Failed package retry.** `pfail/__init__.py` imports `.child` and raises on the first attempt only. The package leaves the cache and `pfail.child` stays. Importing `pfail.child` again reruns the package, and `pfail.child` is the module object from the first attempt. A nested and circular variant, where `qfail.sub.leaf` imports its partly initialised ancestor and `qfail/__init__.py` rebinds one of its own submodule names, reattaches `qfail.sub` and keeps the package's own binding.
- **Failed circular retry.** `ca` raises once after `cb` has bound it. After the retry `cb` still holds the detached first `ca` and the new `ca.cb` is the cached `cb`, as in CPython. `rp/__init__.py` defines `late()`, which runs `from . import n` when called, and raises once after `rp.m` has bound the package and `late`. Calling the detached `late()` before the retry reruns the package and returns `rp.n`, and after the retry returns the same module. `sp.k` holds the detached `sp` and imports relative to itself after the retry.
- **Circular submodule failure.** `pc/child.py` runs `from pc import child` and then raises. The circular import gets the partly initialised `pc.child`, `pc` never gains a `child` attribute, and the next `from pc import child` runs the module again and raises again. `pd.child` does the same but succeeds on its second attempt, which binds the new module to `pd`. Forty failed imports of a module holding 8 KiB leave the heap within 16 KiB of where it started.
- **Owner tokens.** The cached and the detached `late()` of `tree` are refused, and load nothing, while bound to another slot whose root is `pkgb`, the string prefix `tre`, or `tree` itself. After the slot is torn down, collected and given a new context with the same root, both are refused again and the new cache stays empty, while the new instance imports its own `rp`. Thirty contexts that each leave a detached 8 KiB module reachable from a cached one are torn down and collected within 24 KiB.

The same unix build runs [`test_op_open.py`](../firmware/runtime/tests/unix/test_op_open.py) against `_zotest`, which compiles `zeniba_ops.c` and the open sequence of `zeniba_op_open.h` unchanged. The unix port's small ints cover every handle, so the test module makes the badge's two mpz allocations itself for every handle above `0x3fffffff`. It raises `MemoryError` in the conversion 24 times in a row for `listen()` and for `after()`, three times as often as a slot has entries, first with small handles and then with every entry's sequence moved past 2^22. After each fault the slot holds no entry, no root and no due timer, and the failed handle is dead to `signal()`. The slot then opens all eight entries and refuses a ninth. A failed handle's entry is reused with a new handle while the old one stays stale. With the heap filled, every `listen()` with a large handle raises from the conversion's own allocation and leaves nothing behind, and after the heap is freed the next one succeeds. The same test fails against the previous order, which rooted and armed before converting.

The same check then runs [`test_p05_fixture.py`](../firmware/runtime/tests/unix/test_p05_fixture.py) against the experiment's package fixture in a scratch directory that already holds an old `p05` with user files and a `p05-deadbeef` whose name the first random draw collides with. The fixture skips the collision, writes every package file into a fresh directory and removes exactly what it wrote. A file someone else put inside its directory survives cleanup together with the directories leading to it. A run that fails part way removes its partial files, and the retry gets its own directory. A run that finds every candidate name taken, or a missing parent, refuses with `OSError` before creating anything, and an existing directory or file at a fixture path is never overwritten. After every case the foreign entries and their contents are unchanged.

## Static evidence

Observed on 6 December 2026 with Nix on x86_64-linux, sandbox enabled, at the head named in the PR. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `zenibaos-p05-experiment.uf2` | `43cf4842f60d93fedbb424bf2b4bfa04e85b1e757f62a4dc757da7ace4aa23cc` |
| `zenibaos-p05-experiment.elf` | `9cb80bb586d5e3061cbb11a7ab7031328068983bed489cd1e95e57ec063f23e2` |
| `zenibaos-p04-experiment.uf2` | `ba06b81d6af7bf7243a0f37e0f92eb9874e39bb130f3bc869b1807ab3b7da83f` |
| `zenibaos-p04-experiment.elf` | `f056c66f599e37eb295995658b74d71f638c61df4e9b1644e2aab18cc4f39402` |
| `zenibaos-p07-experiment.uf2` | `2ac061cda7788f4ffce630ebbfd3d1249f306a9ba2cfa10d080d3a522cb4efb2` |
| `zenibaos-p07-experiment.elf` | `3fc6b5a0e16c03365048fb27362598dbaff4ddb6b05948bdf8dc018f701e0e4b` |

The LED image `zenibaos.uf2` is unchanged at `3d38ae8137a87ec97cf88bcf1f13fb9aefa43e175a03720762ab8be3933f7c56`. The P04 image links the loader too, so it no longer matches the digests recorded at the P04 merge in [threaded VM](threaded-vm.md#static-evidence). Its P04 audit still passes. The P07 network service image extends the P04 image, so it links the loader as well. Its audit compares it with the P04 image above and passes. [Network service](network-service.md#static-evidence) lists those checks. The binary ends come from each audit's `picotool.txt` and the SRAM figures from its `memory.txt`.

| Fact | P04 experiment at the P04 merge | P04 experiment now | P05 experiment |
| --- | --- | --- | --- |
| Binary end | `0x101575dc` | `0x10158f14` | `0x10158dcc`, below ROMFS at `0x10200000` |
| Static SRAM | 485,216 bytes, ends `0x20076760` | 485,784 bytes, ends `0x20076998` | 485,784 bytes, ends `0x20076998` |
| Adapter and supervisor SRAM | 1,627 bytes | 1,660 bytes | 1,660 bytes |

Both images now carry the same runtime, so their SRAM is identical. The 568 bytes added since the P04 merge are the operation table, the loader counters, the files mutex and the root pointers in `mp_state_ctx` that hold package roots, module caches, owner tokens and operation callbacks, plus the loader's two pointers to the modules each slot is loading. The owner tokens and the loading pointers are the last 16 of those bytes.

The `tufty2350-p05-experiment` audit runs every P04 artifact check on the P05 image and adds import routing. `zeniba_import` is defined in the loader and referenced by `runtime.c` and `builtinimport.c`. In the disassembly `mp_import_name` branches to it, and only `zeniba_import` reaches `mp_builtin___import___default`. The frozen module is `zeniba_p05`, and the board name says P05.

## Bench procedure

The procedure needs a retail Tufty 2350 running the stock 3.1.1 firmware, a USB data cable and a Linux host with this repository. Run it only with the maintainer's explicit approval to flash that badge.

1. Build the image and record its digest:
   ```sh
   nix build .#tufty2350-p05-experiment
   sha256sum result/zenibaos-p05-experiment.uf2
   ```
2. Back up the badge's files as for P04: the `TUFTY` drive in disk mode and the LittleFS root with `mpremote connect /dev/ttyACM0 cp -r :/ ./tufty-littlefs-backup/`. The experiment creates a fresh directory `/p05-<8 hex digits>` on the LittleFS root, writes its test packages there and at the end removes only the files and directories it created. It never deletes or overwrites an existing entry: it picks another name if one is taken, and refuses before writing anything if it cannot create a fresh directory. It writes nothing else.
3. Hold HOME (BOOT) and press RESET. Copy `result/zenibaos-p05-experiment.uf2` to the `RP2350` drive. The badge reboots into the experiment and shows nothing on the display.
4. Open the console and capture the log:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture p05-run1.log
   ```
   Press Ctrl-D for a soft reset. The experiment prints one `P05 <ms> ms ...` line per notice, check and statistic, and ends with `P05 ... RESULT PASS n/n checks passed` or lists the failed checks.
5. Repeat Ctrl-D twice more (`p05-run2.log`, `p05-run3.log`), then capture one run after a cold boot. After each run the log ends with `CLEANUP removed the fixture under /p05-...` and the `fixture-removed` check. Check that no new `/p05-...` directory is left: `mpremote connect /dev/ttyACM0 ls :/`. A directory that a run left behind after a crash stays until you remove it. Later runs list it in a `SETUP leaving earlier fixture directories alone` line and do not touch it, nor an old `/p05`.
6. Restore the stock firmware with the published `tufty-v3.1.1-micropython.uf2` and check that the launcher starts and your files are present.

The experiment registers eight packages and runs six phases. Ticks go to both slots every 10 ms unless a phase says otherwise.

| Phase | Setup | Checks |
| --- | --- | --- |
| 1 | `pkga` as foreground on core 0, `pkgb` as worker on core 1. Both have `helper.py`, `asset.txt` and `assets/icon.bin` with different contents. Each reads its assets on every event for 600 ms. | Each instance got its own helper, asset and path. Five escaping names refused per instance. Distinct module objects. Both cores kept reading their own files concurrently. Both slots release every root after Stop. |
| 2 | The `tree` package launched twice in sequence on separate cores: first as foreground on core 0, which imports the whole tree in its `start`, then, once that has run, as worker on core 1, which imports it again from the same files. Both instances stay running for the checks. | Every import case of the host test passes on both cores, including rollback and rerun, frozen `zeniba_p05` and `badgeware` invisible, and `sys.modules` untouched. Failed modules are absent from both caches. Each instance has private modules and private mutable state. The loader counters show the rollbacks and refused imports. |
| 3 | The `pair` package: a worker ticking itself every 10 ms through `after()`, appending to its helper's list and collecting every eighth tick, and a foreground of the same package that allocates and collects. The foreground is replaced 20 times. | Every replacement starts with a fresh helper holding only its own start value. The worker keeps its generation, its list keeps growing, and the old foregrounds' 8 KiB helpers are collected. Twenty replaced notices. |
| 4 | The `ops` package: two zero-delay timers where the first cancels the second, a one-shot, a periodic timer cancelled by an event, a listener signalled twice by system code, and a long timer | A forged cancel and invalid arguments refused. The one-shot ran once, the periodic ticked and stopped, the cancelled timer never ran, and its queued completion counted as stale. Replacing the instance cancels the two live operations, a later signal of the old listener is detached, and an adapter event kind cannot be posted. The replacement sees none of the old completions. |
| 5 | A package whose entry module raises at import | Stop notice with reason start-failed and class 6. The slot is free and holds no roots or context. |
| 6 | The phase 3 worker, after all foreground changes | Its list still holds `0, 1, 2, ...` without a gap and its helper is the same module object. Stopping it releases every root and operation. |

Final checks: no unexpected raised notice, no rejected acknowledgements, lock violations, wrong-core dispatch or dropped notices, no refused, timed-out, nested or interrupt-requested collections, and the operation table never full.

Record for each run: board revision if visible, firmware commit and UF2 digest, soft or cold boot, the full log including every `STAT` line, and `RESULT`. Report `heap_peak_used`, `stack_peak`, `max_callback_us` and `gc_max_us`, and the `loader` and `ops` counters. The experiment uses no credentials.

## Known limits and risks

- This is isolation for correctness, not a security boundary. Built-in modules are shared objects, `_zeniba.modules()` is callable from guest code, and an instance can hand objects to another through any shared built-in.
- Frozen Python modules, including `badgeware`, are not importable from a package. Libraries a package needs must be in the package or built in. S-series tasks decide which firmware libraries packages see.
- An instance that starts its own `_thread` gets the default importer on that thread.
- The whole module source is read into the heap before compiling, so a 64 KiB source needs 64 KiB plus the parse tree. Precompile large modules to `.mpy`.
- The files mutex serializes the loader's file access on both cores. The shell's own reads and an app's `open()` do not take it. The native images have a second lock below it for these ([file access from two cores](file-access.md)); V1 has none. A long read on one core delays the other core's imports and reads. The bench run shows whether that matters for a worker's transfer.
- Operations are posted only while `run()` services the dispatchers, so timer resolution is the system loop's step. Eight operations per slot.
- A Stop runs the native cancel hook on the stopping slot's core, and a soft reset runs it on core 0 during teardown. P07 must keep that hook short and non-allocating. Registering P07's hook is P07's integration work.
