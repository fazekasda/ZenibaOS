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

`_zeniba.register_package(app, root, entry)` registers a package under an app reference, alongside the factories `register()` takes. `root` is an absolute path without a trailing slash, at most 64 bytes, and `entry` names a `.py` (or `.mpy`) file directly under it. Launching the app creates a fresh context for the instance's slot, loads the entry module into it and uses the module as the app object, so `start(ctx)` and `on_event(ctx, kind, arg)` are module-level functions. A context is the package root and a module cache, a dict from full module name to module. Both live in MicroPython root pointers, one pair per slot. Only the slot's own dispatcher writes them.

The board header defines `mp_builtin___import__` as `zeniba_import`, the replacement hook `py/builtin.h` offers ports. The import statement and `__import__()` both reach it. The build fails if the pinned MicroPython lines that hook relies on change. On a thread that the adapter reports as bound to an instance with a context, an import resolves against that instance only, in this order:

1. its module cache,
2. non-extensible built-in modules (`gc`, `sys`, `_zeniba`, ...),
3. `<name>.py`, `<name>.mpy` or a directory `<name>/` under the package root, or under the importing package's `__path__` for a submodule,
4. extensible built-in modules (`json`, `os`, ...), so a package file can shadow them.

Anything else raises `ImportError`. An instance never sees `sys.modules`, `sys.path`, the working directory, frozen Python modules or another instance's cache. Every other import, from system code or an unbound thread, goes to MicroPython's default importer unchanged. Apps registered with `register()` still run under the default importer and share `sys.modules`.

A directory is a package: it gets `__path__` and runs its `__init__` if present. Relative imports work inside a package and fail beyond the top level. A module enters the cache before any of its code runs, so a circular import finds the partly initialised module, as in CPython. If loading raises, that module leaves the cache again and the exception propagates. Modules it imported successfully stay, and the next import runs it again. A failed submodule is not attached to its parent package.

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

The callback object sits in a root-pointer array indexed by slot and entry, set before the operation can complete. Between `run()` passes core 0 finds ready operations and posts each as a supervisor event of kind `ZENIBA_EVENT_OPERATION` (0x8001) with the handle as its argument. The supervisor checks the instance generation, and the slot's dispatcher calls `zo_deliver()` before any guest code runs. Delivery runs the callback only for the event core 0 posted for that live handle, the same slot and the same generation. A cancelled operation, a completion queued before a cancel or stop, a handle of an earlier instance and a forged handle all count as stale and never reach Python. Event kinds from 0x8000 up belong to the adapter, and `_zeniba.post()` refuses them.

## Teardown

A Stop is answered between callbacks. The supervisor sends it after the instance's current callback has returned, and after a failed `start` too. The dispatcher then releases, in this order:

1. every outstanding operation of the slot, through `zo_stop_slot()`. Each handle goes stale first, so nothing can be posted for it any more and anything already queued is dropped at delivery. A registered native service hook hears about each cancelled handle.
2. the operation callbacks,
3. the package context, root and module cache, so the instance's modules and globals become garbage unless something else refers to them,
4. the app object and the ctx tuple.

The slot is reused only after the Stop is acknowledged. A Launch that still finds operations or a context in its slot releases them first and counts the operations in `ops_cancelled`. `_zeniba.roots()` reports a slot as holding roots while any of the four remain.

## Shared contract for native services

P07's network service and later native services complete operations through this table instead of posting events themselves:

- Open the transfer's entry with `zo_open(slot, generation, ZO_KIND_NATIVE, &handle)` for the instance bound to the calling thread, and root its Python callback in the slot's callback array, as `open_operation()` in `zeniba_runtime.c` does for `listen()`. Expose that through the runtime rather than a second table.
- Report a completion with `zo_signal(handle)`. `ZO_STALE` means the instance cancelled or stopped. The service then releases its own resources and reports nothing.
- Register one cancel hook at boot with `zo_set_cancel_hook(fn, ctx)`. `zo_reset()` keeps it. A Stop calls it for each live handle of the stopping slot, on that slot's dispatcher thread, which may be either core, with the table lock released and no guest code running. The hook must not allocate on the MicroPython heap or block. It marks the native work aborted and lets the service release it from its own context.
- Keep transfer data out of the event. The event carries the handle only, and the callback reads results through the service.

The table holds no heap pointers and its lock is the mailbox spin lock, so `zo_signal()` is safe from core 0 system code and service callbacks outside interrupt context.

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

`runtime-host-abi` now runs a fourth program, `host_ops`. It plays core 0's posting loop and both dispatchers against the host build of the supervisor. It covers handle staleness and reuse, one-shot and periodic timers with coalescing, a full event queue that leaves operations ready for the next pass, and a foreground replaced while two completions are queued. The cancel hook sees both handles, the replacement's entry reuses the index with a new handle, a late native signal is detached, posts with the old generation or a forged handle never reach guest code, and the worker's operations keep completing.

`runtime-host-loader` builds the unix port from the pinned MicroPython source with a variant that routes every import through `zeniba_import`, as the badge does, and runs [`test_loader.py`](../firmware/runtime/tests/unix/test_loader.py):

- **Same-package pair.** Two slots load one package, and its helper module keeps a list. Each slot gets its own helper object and list. The foreground is then replaced 60 times with collections in between. Every new instance starts with an empty helper, the worker's list keeps all 62 values and its module object is unchanged, and the heap does not grow by the 16 KiB each old instance held.
- **Identical names.** Two packages each have `helper.py`, `asset.txt` and `assets/icon.bin`. Each instance imports and reads its own. Nine escaping or malformed names are refused and counted, and reads outside a callback raise.
- **Imports.** Circular imports with a partly initialised module, nested packages, `from` imports of submodules and relative siblings, `__path__` and `__file__`. A module that raises, a syntax error, a failure caught by its importer, a failing circular pair and a relative import beyond the top are all rolled back and rerun on the next import. Non-extensible built-ins win over a package file, a package file shadows an extensible one, and `sys.path` is invisible. Unbound code uses the default importer and `sys.modules`, which hold no instance module. Precompiled `.mpy`, the 64 KiB read limit, entry and root validation. The files lock is never held while module code runs.

## Static evidence

Observed on 6 December 2026 with Nix on x86_64-linux, sandbox enabled, at the head named in the PR. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `zenibaos-p05-experiment.uf2` | `a799e8170e2d6c33b960d38489e60badabc26704e1672a1f527195b0db0ef313` |
| `zenibaos-p05-experiment.elf` | `0fb80d3d97b8378ad33f0b8e210b1efec96bb0cb52ea853c5a64b7aaace7b851` |

The LED image `zenibaos.uf2` is unchanged at `3d38ae8137a87ec97cf88bcf1f13fb9aefa43e175a03720762ab8be3933f7c56`. The P04 image now links the loader too, so its digest changed (see [threaded VM](threaded-vm.md#static-evidence)).

| Fact | P04 experiment at P04 | P05 experiment |
| --- | --- | --- |
| Binary end | `0x101575dc` | `0x10158580`, below ROMFS at `0x10200000` |
| Static SRAM | 485,216 bytes, ends `0x20076760` | 485,768 bytes, ends `0x20076988` |

The 552 added bytes are the operation table, the loader counters and the files mutex. Package roots, module caches and operation callbacks live in `mp_state_ctx` as root pointers.

The `tufty2350-p05-experiment` audit runs every P04 artifact check on the P05 image and adds import routing. `zeniba_import` is defined in the loader and referenced by `runtime.c` and `builtinimport.c`. In the disassembly `mp_import_name` branches to it, and only `zeniba_import` reaches `mp_builtin___import___default`. The frozen module is `zeniba_p05`, and the board name says P05.

## Bench procedure

The procedure needs a retail Tufty 2350 running the stock 3.1.1 firmware, a USB data cable and a Linux host with this repository. Run it only with the maintainer's explicit approval to flash that badge.

1. Build the image and record its digest:
   ```sh
   nix build .#tufty2350-p05-experiment
   sha256sum result/zenibaos-p05-experiment.uf2
   ```
2. Back up the badge's files as for P04: the `TUFTY` drive in disk mode and the LittleFS root with `mpremote connect /dev/ttyACM0 cp -r :/ ./tufty-littlefs-backup/`. The experiment writes its test packages under `/p05` on the LittleFS root and removes the directory at the end. It writes nothing else.
3. Hold HOME (BOOT) and press RESET. Copy `result/zenibaos-p05-experiment.uf2` to the `RP2350` drive. The badge reboots into the experiment and shows nothing on the display.
4. Open the console and capture the log:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture p05-run1.log
   ```
   Press Ctrl-D for a soft reset. The experiment prints one `P05 <ms> ms ...` line per notice, check and statistic, and ends with `P05 ... RESULT PASS n/n checks passed` or lists the failed checks.
5. Repeat Ctrl-D twice more (`p05-run2.log`, `p05-run3.log`), then capture one run after a cold boot. Check that `/p05` is gone afterwards: `mpremote connect /dev/ttyACM0 ls :/`.
6. Restore the stock firmware with the published `tufty-v3.1.1-micropython.uf2` and check that the launcher starts and your files are present.

The experiment registers eight packages and runs six phases. Ticks go to both slots every 10 ms unless a phase says otherwise.

| Phase | Setup | Checks |
| --- | --- | --- |
| 1 | `pkga` as foreground on core 0, `pkgb` as worker on core 1. Both have `helper.py`, `asset.txt` and `assets/icon.bin` with different contents. Each reads its assets on every event for 600 ms. | Each instance got its own helper, asset and path. Five escaping names refused per instance. Distinct module objects. Both cores kept reading their own files concurrently. Both slots release every root after Stop. |
| 2 | The `tree` package as foreground and worker at the same time, each importing the same tree | Every import case of the host test passes on both cores, including rollback and rerun, frozen `zeniba_p05` and `badgeware` invisible, and `sys.modules` untouched. Failed modules are absent from both caches. Each instance has private modules and private mutable state. The loader counters show the rollbacks and refused imports. |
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
- The files mutex serializes both cores' file access. A long read on one core delays the other core's imports and reads. The bench run shows whether that matters for a worker's transfer.
- Operations are posted only while `run()` services the dispatchers, so timer resolution is the system loop's step. Eight operations per slot.
- A Stop runs the native cancel hook on the stopping slot's core. P07 must keep that hook short and non-allocating.
