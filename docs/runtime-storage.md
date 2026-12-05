# Runtimes, parallelism and USB storage

Research snapshot, 4 December 2026. The proposed ZenibaOS design has not been tested on a physical Tufty. Everything below comes from reading published source and documentation. Each claim carries one of three labels.

- Evidence means I read it in the cited source.
- Inference means I derived it from evidence and it still needs a measurement.
- Proposal means a design choice for ZenibaOS, not a fact about anyone's hardware.

Sources are pinned where the host allows it. Tufty firmware links point at commit `ee84772`, which is tag v3.1.1 (the latest stable release, 23 September 2026) and also the tip of `main`. MicroPython links point at Pimoroni's fork, commit `41d1e00` on branch `bw-1.29.0-gc`. That is the branch name the Tufty CI script names as its MicroPython source ([ci/micropython.sh](https://github.com/pimoroni/tufty2350/blob/ee84772/ci/micropython.sh)). The branch tip may have moved since the release was built, so treat fork details as "what that branch does", not "what shipped".

## Short answers

| Question | Answer | Label |
| --- | --- | --- |
| Does stock Badgeware run apps in parallel? | No. Apps are modules imported into one MicroPython VM. Threading is compiled out and core 1 serves the renderer. | Evidence |
| Can MicroPython on RP2350 run two Python threads truly in parallel? | Yes in upstream: one thread per core, no GIL. Both share one heap and one global VM state, with no memory budget and no way to kill one thread. | Evidence |
| Can two isolated MicroPython VMs live in one firmware? | The standard embed interface exposes a single global VM state. Multiple instances would require porting work. | Evidence |
| Can two isolated Lua VMs run, one per core? | Yes by design. Lua has no global state and takes a per-state allocator. A MicroLua project already does one interpreter per core, on RP2040. | Evidence |
| Is Wasm a fit for editable-on-the-drive scripts? | Poor fit. Authors need a compiler. It suits compiled or untrusted guests, not "edit text, eject". | Inference |
| Is the stock USB disk mode safe against bad edits? | It is exclusive and write-through, but it has no validation and no rollback. A bad copy is found when the app launches. | Evidence |
| Can flash writes happen while the other core runs? | Park the other core or ensure it and all active DMA access SRAM only. Flash XIP access can fault. Treat PSRAM as unavailable until verified. | Evidence and inference |
| Is a safe MSC deployment possible? | Yes, with staging and activation outside the host-writable volume. This costs flash and needs a boot-time validator. | Proposal |

## What stock Badgeware does

### Process model

Evidence, [firmware/main.py](https://github.com/pimoroni/tufty2350/blob/ee84772/firmware/main.py) and [badgeware/__init__.py](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/common/badgeware/__init__.py).

- `launch(path)` does `os.chdir`, inserts the app directory into `sys.path` and calls `__import__` on it. The app runs inside that import. When it returns, `launch` deletes every module that was not loaded before.
- The HOME button handler calls the app's optional `on_exit` and then `machine.reset()`. A reset is the only way out of an app that stops responding.
- An uncaught exception goes to `fatal_error`, which draws the traceback, waits for a button and resets.
- `run(update)` is a loop on the caller's stack. There is no scheduler, no second program and no message passing.

So the factory model is "one foreground app, hard reset to leave". Nothing in it contains a runaway app other than the user's button press, and that press arrives through a GPIO interrupt handler.

### Build configuration that matters

Evidence, [mpconfigboard.h](https://github.com/pimoroni/tufty2350/blob/ee84772/board/mpconfigboard.h), [mpconfigboard.cmake](https://github.com/pimoroni/tufty2350/blob/ee84772/board/mpconfigboard.cmake) and [usermodules.cmake](https://github.com/pimoroni/tufty2350/blob/ee84772/board/usermodules.cmake).

- `MICROPY_PY_THREAD` is 0. `_thread` does not exist on this firmware.
- `set(PV_DUAL_CORE ON)` with the comment "Rasterise/blur on core1". The renderer owns core 1.
- `MICROPY_GC_SPLIT_HEAP` is 0 and a comment says the MicroPython heap is in PSRAM. `MICROPY_GC_NO_SCAN` is on, and the GC block size is 32 bytes.
- `MICROPY_HW_VM_IN_RAM` is on, with a comment that it costs about 6 KB of SRAM and that "Tufty's SRAM is nearly full (framebuffer + PicoVector)".
- The C heap is 8 KiB. USB MSC is enabled. Wi-Fi uses the CYW43 driver over PIO SPI with lwIP, and Bluetooth uses BTstack.

The second core is already spoken for. Keeping stock PicoVector and adding a second guest means either giving up the renderer's core 1 mode or finding another core for the guest. The brief already notes this for the C++ framework, whose README says `-DPICOVECTOR_DUAL_CORE=ON` rasterises on core 1 ([badgeware-cpp](https://github.com/pimoroni/badgeware-cpp)).

### Flash layout

Evidence, comments in [filesystem.cmake](https://github.com/pimoroni/tufty2350/blob/ee84772/board/filesystem.cmake) and code in [_boot_fat.py](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/common/_boot_fat.py).

| Region | Size | Contents |
| --- | --- | --- |
| Firmware | 2 MB | MicroPython, frozen modules (`boot.py`, `main.py`, `_msc` and the `badgeware` package) |
| ROMFS | 1 MB | Fonts (`.ppf`), memory-mapped from flash |
| FAT | 12 MB | `/system`, with `apps/`, the menu, `secrets.py`. Python mounts it read-only. |
| LittleFS | 1 MB | `/`, writable by Python. Holds app state and the `.fsbackup` file. |

The USB disk exports the last two regions as one 13 MB logical unit with 4096-byte blocks. `msc_disk.c` sets `BLOCK_COUNT` from `MICROPY_HW_FLASH_STORAGE_BYTES`, which is 13 MB. The FAT image is built with 3072 sectors, which is 12 MB. By arithmetic the last 1 MB of the exported unit sits past the end of the FAT volume and holds the LittleFS data (Inference). A host that repartitions or reformats the whole disk would destroy it.

### Disk mode, step by step

Evidence, [main.py](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/common/main.py), [_msc.py](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/python/_msc.py) and [msc_disk.c](https://github.com/pimoroni/micropython/blob/41d1e00/ports/rp2/msc_disk.c).

1. Double-tapping RESET boots with the wake reason `WAKE_DOUBLETAP`. The power manager keeps a flag in its `CHIP_RESET` register for this ([powman.c](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/c/powman/powman.c)).
2. Frozen `main.py` sees that reason and imports `_msc` before it touches `/system`. A broken user disk cannot stop this path.
3. `_msc` disarms the HOME button, then computes a CRC32 of the first 16 KiB of the FAT region, read through XIP at `0x10300000`. If the CRC differs from the one cached on LittleFS, it writes those 16 KiB to `/.fsbackup` and updates the cached CRC.
4. `rp2.enable_msc()` sets the ready flag. Until then `tud_msc_test_unit_ready_cb` answers "not ready", so the host sees no medium.
5. The screen shows "USB Disk Mode" and lights the case LEDs while `rp2.is_msc_busy()` is true, which means a write happened within the last second.
6. READ10 is a `memcpy` from the XIP window. WRITE10 calls `flash_range_erase` then `flash_range_program` for the whole buffer, with interrupts disabled, before returning. There is no sector cache, no write protection and no check of what the host wrote.
7. When the host sends START STOP UNIT with eject, the callback calls `watchdog_reboot(0, 0, 0)` immediately. The badge then boots normally.

What follows from this:

- The host has exclusive access by construction (Inference). Disk mode is its own boot. Python never mounts the FAT read-write, and `_msc` writes only to LittleFS. There is no concurrent-writer problem on the FAT, which is the corruption cause the MicroPython forum threads discuss.
- Writes are write-through at 4 KiB granularity. Once the device acknowledges a WRITE10, those bytes are in flash. Only the host's own cache can lose data. Microsoft documents that Windows 10 1809 and later default to "Quick removal", which disables write caching, and that the older "Better performance" policy needs Safely Remove ([Microsoft Learn](https://learn.microsoft.com/en-us/windows/client-management/change-default-removal-policy-external-storage-media)). I found no primary source for macOS or Linux caching behaviour.
- The device cannot verify the install at eject. The reboot is immediate, so validation has to happen on the next boot (Inference).
- The device ignores `PREVENT ALLOW MEDIUM REMOVAL`. The handler for it is a no-op. A host asking for a lock gets success and no lock.
- If the user unplugs without ejecting, the badge stays in disk mode and the FAT may be inconsistent. Nothing records that a session was dirty. The CRC of the first 16 KiB is a weak proxy.
- The complete Tufty 3.1.1 source tree mentions `/.fsbackup` only in `_msc.py`. Automatic rollback is not evidenced.
- The recovery path is the frozen `main.py`. If `/system/main` is missing it shows "Could not find main.py. Please double-tap RESET to switch into USB Mass Storage mode and replace it!" ([main.py](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/common/main.py)). If the frozen code and the firmware are intact, the user can always re-enter disk mode. The last resort is the bootrom drive and the `with-filesystem` UF2.
- `msc_disk.c` ignores the `offset` argument and assumes `bufsize` is a multiple of 4096. That is safe only if the TinyUSB endpoint buffer is at least one block. The [fork's TinyUSB configuration](https://github.com/pimoroni/micropython/blob/41d1e00/shared/tinyusb/tusb_config.h) sizes the MSC buffer to the FAT sector size for precisely this reason.
- The WRITE10 path calls the raw SDK erase and program calls with interrupts off and no `multicore_lockout`. Upstream's `rp2_flash.c`, by contrast, locks out the other core when one is running Python. If core 1 is executing renderer code from XIP during disk mode, that is a bus fault risk. I do not know whether core 1 is active in disk mode (Gap).

### The 4.0 IDE preview

Evidence, [release notes for v4.0.0-ide.2](https://github.com/pimoroni/tufty2350/releases/tag/v4.0.0-ide.2), published 23 November 2026.

The preview replaces the user filesystem with LittleFS holding apps in `/apps`, removes USB mass storage and manages files from an IDE over USB serial, with a second serial port for a debugger. It runs "in parallel with the stock 3.x firmware". Pimoroni moved away from MSC in the same quarter this brief is written in. I did not find their stated reason. The fork also has a branch `bw-1.27.0-MSC-RAMFS` whose last commit (16 December 2025) reads "RAM-backed MSC lun for LittleFS mirroring" ([commits](https://github.com/pimoroni/micropython/commits/bw-1.27.0-MSC-RAMFS)). That suggests they tried a RAM-backed FAT image mirrored to LittleFS. I read only the commit titles (Gap). It is worth reading before designing option C below.

## MicroPython on two cores

### What upstream gives

Evidence, [mpconfigport.h](https://github.com/micropython/micropython/blob/master/ports/rp2/mpconfigport.h), [mpthreadport.c](https://github.com/pimoroni/micropython/blob/41d1e00/ports/rp2/mpthreadport.c), [modthread.c](https://github.com/micropython/micropython/blob/master/py/modthread.c), [mpstate.h](https://github.com/micropython/micropython/blob/master/py/mpstate.h) and the [`_thread` page](https://docs.micropython.org/en/latest/library/_thread.html).

- The rp2 port defaults to `MICROPY_PY_THREAD 1` and `MICROPY_PY_THREAD_GIL 0`. Both cores run bytecode at once.
- There are two threads at most. `mp_thread_create` raises `OSError("core1 in use")` for a third. `_thread.get_ident()` returns core number plus one.
- With the GIL off, a recursive `gc_mutex` and a `qstr_mutex` serialise the allocator and string interning. `MICROPY_BEGIN_ATOMIC_SECTION` takes a global recursive mutex while core 1 runs. A collection on either core blocks allocation on the other (Inference from `gc.c` `GC_ENTER`).
- The new thread starts with fresh per-thread state but shares globals, the module table and one heap. There is no heap limit per thread.
- An uncaught exception in the thread prints "Unhandled exception in thread started by" and ends the thread. Nothing tells the other thread.
- The only way to stop core 1 is `multicore_reset_core1`, which `mp_thread_deinit` calls after taking the GC mutex so it does not kill the core mid-allocation. That one primitive is the whole failure-isolation story.
- The docs call `_thread` "highly experimental".
- `mpstate.h` says "The state is a global variable, but in the future it is hoped that the state can become local." One firmware holds one VM.
- PendSV runs at the lowest interrupt priority and preempts the main thread, and `pendsv_suspend` takes a recursive mutex that either core may hold ([pendsv.c](https://github.com/pimoroni/micropython/blob/41d1e00/ports/rp2/pendsv.c)). Network, USB and timer work is scheduled through PendSV dispatch slots (Inference from the slot table). I did not trace each service to its slot.

### Consequences for ZenibaOS

- Two cooperating Python threads would be real parallelism with a shared heap (Inference). Two programs written by different authors would share every module and global. One author's `sys.modules` edit or monkey-patch reaches the other.
- A runaway loop on core 1 can be killed by resetting core 1. Memory it allocated stays allocated, and any lock it held stays held, unless the supervisor releases it. MicroPython handles only the GC lock.
- A runaway loop on core 0 has no remedy but a chip reset, as today.
- Enabling threads and keeping PicoVector's core 1 raster mode conflict directly. Only one of them can own core 1.
- Pimoroni's speed work shows the interpreter is sensitive to the 16 KiB XIP cache. Moving the bytecode loop and six helpers into SRAM gained about 21.7% for about 6 KB ([blog](https://blog.pimoroni.com/make-micropython-go-brrr/)). Two VMs executing the same flash-resident code share one cache and one QSPI bus, so parallel speedup will be below 2x (Inference).

### Where this leaves MicroPython

- Keeping Python as the author language only works if ZenibaOS either stays single-VM with cooperative scheduling, or accepts one shared VM with two threads and no isolation.
- Embedding MicroPython as a library inside a Rust firmware is possible (the repository has an [embed port](https://github.com/micropython/micropython/tree/master/ports/embed)). The global state still limits it to one VM per image. I did not evaluate the embed port's footprint or its fit with Rust (Gap).
- Existing Badgeware apps need the stock API (`screen`, `badge`, `run`, `State`) bound to PicoVector and the display module. Compatibility is a large piece of work whichever runtime runs underneath.

## Lua

Evidence, [Lua 5.4 manual](https://www.lua.org/manual/5.4/manual.html) and [5.5 manual](https://www.lua.org/manual/5.5/manual.html), [MicroLua](https://github.com/MicroLua/MicroLua).

- "The Lua library is fully reentrant: it has no global variables." `lua_newstate(f, ud)` creates "a new independent state" and routes all of its allocation through the allocator `f`. One allocator per guest gives a hard memory ceiling per guest (Inference). Hitting the ceiling gives `LUA_ERRMEM`, which the host can catch.
- `lua_sethook` with `LUA_MASKCOUNT` calls a hook every N instructions. The manual states the count hook "only happens while Lua is executing a Lua function". A long call into C, such as a native binding or a pathological `string.find`, is not interrupted. The hook is a budget for Lua code only. Every native binding needs its own bound (Inference).
- The 5.5 manual changes `lua_newstate` to take a third `seed` argument. Lua 5.5.1 is the latest tag (5 August 2026). Pin one version and a luaconf.
- Nothing in the standard library is forced on. The host chooses which libraries to open per state, so a guest can get no `io`, no `os` and no `debug` (Proposal built on documented behaviour).
- MicroLua runs "a separate Lua interpreter in each core", says they "don't share state except through C libraries", and implements threads as coroutines. It names the SIO FIFOs as the only cross-core path and lists "improve cross-core communication" as unfinished work. It targets RP2040, is MIT licensed and was last pushed 20 May 2026. Its README does not mention RP2350 (Evidence). That is the closest published precedent for the brief's "two independent Lua states, one per core", and it has no RP2350, PSRAM or radio evidence.
- I found no published RAM measurement for Lua 5.4 or 5.5 on RP2350 (Gap). The first prototype needs to measure bytes per state, bytes per table and bytes per closure, with the real allocator in PSRAM.
- Source on the drive stays editable text. Syntax errors can be reported by `luaL_loadbuffer` at install time without running the code (Inference from the API's split between load and call).

## WebAssembly

Evidence, [WAMR README](https://github.com/bytecodealliance/wasm-micro-runtime), [tiered support](https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/tiered_support.md), [security notes](https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/security_need_to_know.md), [XIP notes](https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/xip.md), [wasm_export.h](https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/core/iwasm/include/wasm_export.h) and [wasm3](https://github.com/wasm3/wasm3).

- WAMR 2.4.6 is the latest release (17 November 2026), Apache-2.0. It lists text sizes on a Cortex-M4F of about 58.9 KB for the fast interpreter, 56.3 KB for the classic interpreter and 29.4 KB for the AOT runtime. These are code sizes, not RAM figures, and the chip is not an M33.
- `arm-none-eabi` appears under tier C, "experimental ... may not receive active maintenance". Tier A is Linux, macOS and NuttX targets. A bare-metal RP2350 port would run on tier C support.
- The runtime has `wasm_runtime_terminate` for asynchronous stop and `wasm_runtime_set_instruction_count_limit`. The count limit needs the `WAMR_BUILD_INSTRUCTION_METERING` build flag. Its build doc says metering is "supported only in classic interpreter mode and AOT mode", but that warning sits under a 64-bit-target note I could not tie to this flag with certainty, so check it before relying on it (Gap).
- The WAMR security notes treat `.wasm` as untrusted and `.aot` as trusted. A malformed AOT file "can cause anything". On-device AOT would put compiled machine code on the host-writable drive. Only the interpreter keeps the sandbox claim (Evidence, with a Proposal to follow from it).
- AOT has an "XIP" mode that avoids relocations so the code can run from flash. It still needs `wamrc` on the author's computer and a compile step.
- wasm3 asks for "~64Kb for code and ~10Kb RAM". Its README says it enters "a minimal maintenance phase". It still has a tag from 10 September 2026 (v0.9.1-beta.1). It is an interpreter only.
- Wasm fits guests that already compile (Rust, C, Zig). It does not fit the brief's "edit a text file on the drive" without a tool chain on the author's side. A Lua or Python source on the drive does.
- I found no RP2350 numbers for either runtime. I found two arXiv papers on Wasm on microcontrollers ([2512.00035](https://arxiv.org/abs/2512.00035), [2604.27570](https://arxiv.org/abs/2604.27570)). I read only search snippets, so I draw no conclusion from them (Gap).

## Real parallel execution on RP2350

Evidence, [RP2350 datasheet](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf), build with the 2022-2026 copyright line, 1371 pages.

- Two Cortex-M33 cores share SRAM. The SIO provides two 4-entry, 32-bit FIFOs (one per direction), 8 doorbells each way and 32 hardware spinlocks (sections 3.1.4 to 3.1.6).
- Flash and PSRAM both sit behind one QMI and one 16 KB XIP cache, split in two 8 KB banks. Section 4.4 describes up to 16 MB on the first chip select and a further 16 MB on a second. The two XIP windows are at `0x10000000` and `0x11000000`. Tufty's PSRAM uses CS1 on GPIO8. See the [board reference](hardware.md).
- Both cores' instruction fetches from flash, data reads from flash and every PSRAM heap access go through that single cache and bus (Inference). Two guests whose interpreters live in flash and whose heaps live in PSRAM will contend even when their programs never touch each other.
- The Cortex-M33 has an MPU with 8 secure and 8 non-secure regions per core (sections 3.7 and 10.7.2). Guest stacks could be guarded with it. This is a Proposal, and it is not isolation for a guest that calls a buggy native function.
- The retail board header selects 250 MHz. Pimoroni says most of its tests were at 200 MHz. See the [clock settings](hardware.md#clocks-and-voltage).

## Native I/O scheduling

Evidence plus Inference, mostly from the rp2 port.

- In stock MicroPython on rp2, background work (lwIP polling, the TinyUSB task, timers) runs from PendSV dispatch at the lowest IRQ priority, preempting the main thread between bytecodes. A busy Python loop does not stop the radio driver from being polled (Inference). A GC pause or a long native call that runs with interrupts off does stop it. `pendsv_suspend` is taken in several critical sections.
- Flash erase and program run with interrupts disabled and the other core locked out. In upstream `rp2_flash.c`, `begin_critical_flash_section` also performs an XIP maintenance write sweep over 16 KiB "to commit any dirty writes to PSRAM" before the cache invalidates. So flash writes and PSRAM data are coupled by design in this port (Evidence).
- Datasheet section 5.4.8.10: during erase, "attempting to access XIP from DMA, the debugger or the other core will return a bus fault." PSRAM is in the XIP address space, so I infer PSRAM is unreachable too, including a framebuffer DMA that reads from it (Inference).
- The pico-sdk flash header says its erase and program functions are "unsafe if you are using both cores" without synchronisation, and that interrupt handlers or a vector table in flash make it unsafe unless interrupts are off. `flash_safe_execute` exists to arrange the lockout ([hardware_flash](https://github.com/raspberrypi/pico-sdk/blob/master/src/rp2_common/hardware_flash/include/hardware/flash.h), [pico_flash](https://github.com/raspberrypi/pico-sdk/blob/master/src/rp2_common/pico_flash/include/pico/flash.h)).
- Erase unit is 4096 bytes, program unit is 256 (datasheet 5.4.8.10 and 5.4.8.11). The datasheet does not give erase time, because it depends on the flash part. I did not find the part number, so the stall duration is a measurement to take (Gap).

Proposal for ZenibaOS:

- One flash service owns erase and program. It accepts one sector per call so the worst-case stall is one erase.
- Radio interrupt handlers and the code they call live in SRAM, so a flash operation does not fault them. Anything in a PSRAM-backed buffer that DMA reads during a flash stall needs a plan, such as holding the last frame in SRAM or pausing display DMA first.
- Native bindings run to completion in bounded slices and report their worst-case duration. A binding that waits for hardware hands control back and resumes on an event.
- The radio core services the transport on a timer, independent of the guest. Guests send and receive only through the queues below.

## Bounded IPC

No source covers this for RP2350 beyond the hardware facts above. Everything here is Proposal.

- Use one single-producer single-consumer ring per direction in SRAM, with fixed-size slots. Slot size should be a power of two near the largest small message. A slot holds a header (kind, operation ID, restart epoch, length) and an inline payload. Copy small payloads.
- Signal the other core with a doorbell or the FIFO. The FIFO is four entries deep, so it must carry a wake-up, not data (Evidence for depth, Proposal for use). A lost wake-up is harmless if the receiver also checks the ring on a timer.
- A full ring makes `try_send` return `Busy`. The UI shows it. Nothing blocks and nothing grows.
- A "latest value" mailbox with one slot replaces its content. Signal strength and similar telemetry use it so they cannot fill a ring.
- Requests carry an operation ID. The supervisor, not the guest, owns timeouts and answers `Timeout` for any request that exceeds its deadline. The UI can then tell a timeout from an empty result.
- Large buffers (images, frame data) have a single owner. Ownership moves by message and the old owner drops its pointer. PSRAM buffers go through a small pool so guests cannot exhaust PSRAM.
- Each program has an epoch counter that rises on every restart. Messages from an old epoch are discarded. On restart the supervisor completes every outstanding request with `PeerRestarted`.
- If a guest sits on a slot, it can only hurt its own channel. The supervisor sets a slot-hold limit and reclaims.
- Test plan items are in the table at the end.

## Failure isolation

| Failure | Stock Badgeware | MicroPython, two threads | Two Lua states | Wasm interpreter |
| --- | --- | --- | --- | --- |
| Runaway script loop | Only the HOME interrupt resets the chip (Evidence) | Reset core 1 only. Locks may stay held (Evidence) | Count hook aborts the guest, except inside C calls (Evidence) | Instruction limit or `terminate`, if built in (Evidence, build flags unchecked) |
| Memory exhaustion | One heap, MemoryError or reset | One shared heap, no budget (Evidence) | Allocator ceiling gives `LUA_ERRMEM` (Evidence) | Bounded linear memory. Failed memory.grow returns −1, and out-of-bounds access traps (Inference) |
| Uncaught error | `fatal_error`, then reset (Evidence) | Thread ends, other keeps going (Evidence) | `lua_pcall` returns an error to the supervisor (Evidence) | Trap returns to the host (Inference) |
| Bug in a native binding | Hard fault, whole chip | Hard fault, whole chip | Hard fault, whole chip | Hard fault, whole chip |
| Stack overflow | Stack check in VM, then error | Per-thread stack, minimum 2 KiB (Evidence) | `LUAI_MAXCCALLS` and stack limits in the VM (Inference) | Runtime stack limit (Inference) |
| Deadlock in IPC | Not applicable | Possible with shared locks | Full queues return Busy. Protocols still need timeouts (Proposal) | Full queues return Busy. Protocols still need timeouts (Proposal) |

The "native binding" row is the same everywhere. The M33 has no MMU, and the MPU protects regions per core, not per call. A fault handler that records the core, the active guest and the last binding name, then restarts that guest after a reset of the faulting core, is a Proposal that needs hardware testing. Resetting one core while the other runs needs the flash and GC locks to be free or reclaimable first.

## RAM and assets

Evidence for the stock layout, Proposal for ZenibaOS.

| Item | Size | Source |
| --- | --- | --- |
| SRAM | 520 KB | [RP2350 page](https://www.raspberrypi.com/products/rp2350/) via the brief |
| PSRAM | 8 MB | Pimoroni blog |
| Framebuffer, 320 x 240 RGB565 | 150 KiB | Arithmetic, brief |
| Stock default mode | 160 x 120 (`LORES`), pixel-doubled by the display driver | `badge.mode(LORES \| VSYNC)` in `badgeware/__init__.py`, and the badgeware-cpp README |
| VM in SRAM | about 6 KB | Pimoroni blog, `mpconfigboard.h` |
| C heap | 8 KiB | `mpconfigboard.cmake` |
| MicroPython heap | rest of PSRAM | `mpconfigboard.h`, `main.c` |

How assets reach the screen in stock firmware:

- Images are PNG files inside each app's `assets` directory on the FAT volume. The decode path is in the PicoVector module, which I did not read (Gap).
- Fonts are `.ppf` files in the 1 MB ROMFS. MicroPython's ROMFS runs `.mpy` bytecode directly from memory-mapped flash and references string and bytes constants in place, avoiding a RAM copy ([ROMFS docs](https://docs.micropython.org/en/latest/reference/romfs.html)). Fonts are the one asset class with the zero-copy path.
- `_msc.py` wraps the font load in `try/except OSError`, so disk mode survives a missing font.

Proposals:

- Give each guest a hard budget at launch, enforced by its allocator, drawn from a PSRAM arena. Report peak use for each guest in a debug screen. Keep internal SRAM and PSRAM figures separate.
- Hand assets to guests as handles into a read-only flash blob when the format allows direct use, and as decoded buffers in a bounded cache otherwise. The cache cap is part of the app budget.
- Keep interpreters, queues, radio buffers and hot render loops in SRAM. Keep guest heaps and decoded assets in PSRAM.
- Fix the maximum package size before choosing a partition layout, as the brief says.

## Deploying code and assets over USB

The owner selected exclusive disk mode and a displayed error for a broken boot app. For v1, use a host-writable app volume with firmware-resident recovery and a way to re-enter USB mode. The A/B design below is a future option if recovery requirements change.

### Options

| Option | How it works | Safe against bad copy? | Cost | Label |
| --- | --- | --- | --- | --- |
| A. Stock | Disk mode exposes the live FAT. Eject reboots. | No. Bad files are found at launch. Recovery is another disk-mode session. | None | Evidence |
| B. Staging plus activation | Disk mode exposes only an "inbox" volume. At next boot the firmware validates the package and copies it into a private store, then flips a pointer. | Yes, if validation is thorough and the copy is atomic. | Flash for inbox, current and previous | Proposal |
| C. RAM-backed MSC | The host writes to a RAM disk. The firmware validates and persists after eject. | Yes against power loss during copy. Size limited by RAM. | RAM during install | Proposal, with a lead in the fork |
| D. Bootrom UF2 | Hold BOOTSEL. The ROM drive takes UF2 files. | Partly. Complete valid UF2s reboot into the new code, but "invalid UF2 files might not write at all or only write partially". | Needs a UF2 tool | Evidence |
| E. Serial tool | An IDE or `mpremote`-style tool writes files over USB serial. No MSC. | Yes, the device decides what to accept. | Tool on the host, and it abandons the "drive" experience | Evidence for the preview, Proposal for ZenibaOS |

Option D facts, from the datasheet section 5.5:

- The ROM exposes "a standard 128 MB flash drive named RP2350 formatted as a single partition with FAT16" with two visible files, `INFO_UF2.TXT` and `INDEX.HTM`. Other files written there "aren't stored".
- UF2 destinations depend on the family ID and the partition table. With a partition table, a UF2 goes into one partition.
- The bootrom has A/B partitions, "Try before you buy" and flash-update boot (sections 5.1.7, 5.1.16, 5.1.17). With them, a downloaded image is booted once and the old image is used again if the new one fails validation. This applies to executable images. It does not validate a tree of user files.
- Pimoroni already packs a filesystem image into a UF2 for its `with-filesystem` release, using `dir2uf2` and `ffsmake` ([filesystem.cmake](https://github.com/pimoroni/tufty2350/blob/ee84772/board/filesystem.cmake)). A "package as UF2" route for apps is feasible with their tools (Inference).
- Firmware can reboot into BOOTSEL with the `DISABLE_MSD_INTERFACE` flag, which hides the drive and leaves only the PICOBOOT interface (the `reboot` call in section 5.4.8). Firmware can also reboot into BOOTSEL with the drive enabled. That gives ZenibaOS a software route to the bootrom drive without the BOOT button (Inference from the flag list).

### Proposal: option B in more detail

1. A separate "inbox" flash region holds a small FAT volume. Pick its size from the maximum package size. It is the only region the host can write. The installed store is a different region, in a filesystem the host never sees.
2. Entering disk mode writes a "dirty" marker to the store. Ejecting reboots, as in stock. An unclean unplug leaves the marker set.
3. On every boot, a validator checks the marker and a hash of the inbox against the last validated hash. If either differs it validates the inbox: parse the manifest, check required capabilities against the device, check file count and sizes against the budget, compile each script without running it (`luaL_loadbuffer` for Lua), check that both entry points exist, decode asset headers and bound their dimensions.
4. If validation passes, the firmware writes the package to the inactive slot of the store, verifies it by reading back and hashing, then writes a small commit record that points to it. A two-slot scheme means power loss mid-copy leaves the old slot active.
5. If validation fails, the old package stays active. A built-in screen shows the first error and offers "retry", "disk mode" and "factory app". The inbox is not touched, so the author can fix and re-copy.
6. The validator and the recovery screen live in firmware, not on the host-writable volume. This matches the stock design, where the frozen `main.py` handles the missing-user-code case.

Flash cost, as a worked example with the stock sizes. These numbers are illustrative.

| Region | Stock | With option B |
| --- | --- | --- |
| Firmware and radio blobs | 2 MB | 2 MB, to be sized from the real build |
| ROMFS or built-in assets | 1 MB | 1 MB |
| Inbox FAT | 12 MB (live) | 4 MiB |
| Store, two slots | none | 2 × 4 MiB |
| Journal and state | 1 MB LittleFS | 1 MB |

The example totals 16 MiB. Filesystem overhead leaves less than 4 MiB for one package. The commit record needs redundant, power-fail-safe updates in the journal. An initial trial launch and a confirmation record are also needed if rollback must cover code that validates but repeatedly crashes. A 16 MB part cannot hold the stock 12 MB FAT plus two copies. The package size ceiling has to come down, or the recovery policy must change. The owner accepted error-based recovery for v1.

Open risks in B:

- The inbox FAT is still the host's filesystem and can still be corrupted by an unclean unplug. The consequence is a failed validation, not a bricked badge.
- Copying a package takes erase and program time per sector, with the stall rules above. Do it in disk-free boot context, before the radio starts, or accept a visible "installing" screen.
- The host can format the inbox. Validation must treat an empty or foreign filesystem as "nothing to install", not as "delete the current app".
- Windows, macOS and Linux behave differently around ejection. I found a primary source only for the Windows default. The install test has to run on each desktop OS the owner cares about.

### Flash and XIP rules ZenibaOS must keep

Evidence from the datasheet, SDK and the Pimoroni fork.

- Erase 4096 bytes, program 256 bytes. No validation in the low-level ROM calls.
- During erase or program, XIP faults for the other core, DMA and the debugger. Code running the operation, its stack, the vector table it needs and the interrupt handlers that can fire must be in SRAM.
- After the operation the XIP cache must be flushed and the XIP mode restored. The SDK does both. The Pimoroni fork also restores the PSRAM timing and the flash clock divisor afterwards.
- With PSRAM in use the code must flush dirty PSRAM lines through the maintenance window before the cache is invalidated.
- Both cores must be parked or running SRAM-only code for the duration.
- Treat QMI reconfiguration as part of every flash operation, because PSRAM shares the controller.

## What to measure on a real Tufty

These extend the brief's evidence table.

| Check | Measurement |
| --- | --- |
| Flash stall | Longest time XIP and PSRAM are unreachable for one 4 KiB erase, and for a 256-byte program, at the intended clock. Record the frame drop. |
| Core independence | Two CPU-bound guests for 60 seconds. Per-core progress counters. Same test with both interpreters in flash and with the bytecode loop in SRAM. |
| GC coupling | A guest that allocates heavily on core 1 against a guest on core 0 that allocates lightly. Longest pause on core 0. Do this for MicroPython and for Lua with a PSRAM allocator. |
| Radio gaps | Longest gap between radio service calls while a guest runs a busy loop, a native call and a flash write. |
| Lua cost | Bytes for an empty state, a state with the standard libraries the guests need, 1000 small tables, 1000 closures. |
| Wasm cost | Same for WAMR classic and fast interpreter and for wasm3, built for `thumbv8m.main`. |
| Queue behaviour | Fill a ring to the limit with a stalled consumer. Time `try_send`. Check `Busy` surfaces on screen. |
| Disk mode | On Windows, macOS and Linux: copy a package, copy and eject, copy and unplug, rename during copy, format the inbox. After each, which package runs. |
| Core 1 in disk mode | Whether core 1 executes flash code while `tud_msc_write10_cb` runs in stock firmware. |
| Restore | Whether any stock code reads `/.fsbackup`. |

## Gaps and leads

- No hardware was available, so every Inference above is unmeasured.
- I did not read the PicoVector sources for core 1 behaviour or the PNG decode path, the badgewa.re documentation or the contents of the `bw-1.27.0-MSC-RAMFS` branch.
- WAMR's instruction metering flag and its interpreter support need a direct build test.
- Flash part number and erase time are unknown.
- Pimoroni's reason for dropping MSC in the 4.0 preview is not in the release notes. Their issue tracker and the IDE repository may say.
- The forum reports about FAT corruption under concurrent host and device writes are anecdotal. The official MicroPython documentation states only that FAT is "not tolerant to power failure during writes" ([filesystem reference](https://docs.micropython.org/en/latest/reference/filesystem.html)).
