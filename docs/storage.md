# Flash layout and flash service (S02)

Task S02 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) splits the 16 MiB flash into firmware, recovery, a public FAT volume and a private littlefs volume, and puts every erase and program behind one service. This page records how the sizes were chosen, what the build enforces, what the service guarantees, how S03 and S05 call it, what the host tests show and what still needs a badge.

No badge has run this image. Everything below comes from the linked artifacts, the pinned sources and host simulation. The hardware rows at the end stay open until an authorized bench run records them.

## Layout

Offsets are from the start of flash, so `0x10000000 + offset` is the XIP read address. [`firmware/storage/zeniba_layout.h`](../firmware/storage/zeniba_layout.h) is the single source; the linker script, the port configuration, the boot mount and the audit all read or check it.

| Partition | Offset | Size | Contents | Written by |
| --- | --- | --- | --- | --- |
| firmware | `0x000000` | 2 MiB | Code, frozen Python, radio firmware blobs, shell | UF2 only |
| recovery | `0x200000` | 1 MiB | ROMFS: shell, recovery and font assets | UF2 only |
| public | `0x300000` | 12 MiB | FAT volume: `apps/`, assets, Wi-Fi file. USB disk mode exports exactly this. | Flash service |
| private | `0xF00000` | 1016 KiB | littlefs: boot selections, OS state | Flash service |
| reserved | `0xFFE000` | 8 KiB | Nothing. Target of the RP2350-E10 UF2 block. | Never |

### How the sizes follow from the artifacts

| Partition | Measured | Decision |
| --- | --- | --- |
| firmware | Built on `main` with S01 merged, the S02 image ends at `0x170d48`: 1,510,728 bytes, 72.0% of 2 MiB, 572 KiB free. The P08 candidate on the same base uses 1,495,808 bytes and the vendor 3.1.1 image 1,368,128. | Keep the vendor 2 MiB. S02 adds 14,920 bytes. The remaining 572 KiB is the budget for S03 to U05; the shell and recovery assets that grow fastest go in ROMFS instead. |
| recovery | The vendor ROMFS (fonts) writes 419,584 bytes at `0x10200000`. | Keep the vendor 1 MiB and its address, so the vendor ROMFS UF2 stays valid. About 600 KiB remains for launcher and recovery assets. |
| public | The vendor FAT image is 3,072 sectors; its content writes 1,740,800 bytes at `0x10300000`. | Keep the vendor 12 MiB volume and address. A USB-formatted volume, the vendor `with-filesystem` UF2 and `_msc.py`'s CRC of `0x10300000` all still line up. |
| private | littlefs needs a few blocks per directory and file; boot selections and settings are under 1 KiB each. | The vendor 1 MiB LittleFS minus the reserved tail: 254 blocks of 4 KiB, ample for copy-on-write commits and wear levelling at `block_cycles=100`. |
| reserved | Every UF2 in this repository, vendor and ZenibaOS alike, starts with an RP2350-E10 block for `0x10FFFF00`. | picotool marks that block "ignore" for the bootrom, but itself keeps its sector out of partitions when it lies within 4 KiB of the end ([`elf2uf2.cpp`](https://github.com/raspberrypi/picotool/blob/2.3.0/elf2uf2/elf2uf2.cpp), `main.cpp`). The SDK's BTstack flash bank uses the last two sectors by the same convention. Both go here, and the service refuses to write them. |

Bluetooth is outside V1 and the BTstack flash bank is not linked, so nothing uses those two sectors today.

The private volume has 254 blocks where the vendor LittleFS had 256, and littlefs refuses a block-count mismatch (`Invalid block count (256 != 254)`). The S02 boot does not format it: see [Boot mount](#boot-mount). A stock badge's files, including the P08 bench provisioning `/zeniba-net.json` and `/zeniba-ca.der`, stay on flash byte for byte until the wearer chooses to back them up or format.

### What the build enforces

- [`zeniba_layout.h`](../firmware/storage/zeniba_layout.h) asserts at compile time that the partitions are contiguous, whole sectors, cover 16 MiB and put the E10 block in the reserved tail.
- [`zeniba_flash_rp2.c`](../firmware/storage/zeniba_flash_rp2.c) asserts that the port's `PICO_FLASH_SIZE_BYTES`, `MICROPY_HW_FLASH_STORAGE_BASE`/`_BYTES`, `MICROPY_HW_ROMFS_BYTES` and the SDK's DMA register fields match.
- [`zeniba_layout.ld`](../firmware/storage/zeniba_layout.ld) is passed to the linker beside the SDK memmap. It fails the link if `__flash_binary_end` passes `0x10200000`, if the image does not start at `0x10000000`, or if the port's ROMFS or storage sizes differ from the layout. `host_layout` keeps its constants in step with the header.
- The image derivation runs [`layout.py`](../experiment/storage/layout.py) on the linked ELF and UF2 before installing anything. Every UF2 block must land inside the firmware partition. The E10 block is recognised by picotool's own `check_abs_block()` rules and must land in the reserved tail. Any other block, a block straddling two partitions or a malformed block fails `nix build`.
- The S02 audit runs the same tool on the P08 image and on the three vendor UF2s: the code image, the ROMFS image (firmware plus recovery) and the `with-filesystem` image (firmware, recovery and public). It also checks that the tool rejects the `with-filesystem` image when only the firmware partition is allowed.

## Boot mount

The vendor `_boot_fat.py` formatted `/` whenever the mount failed. On an S02 badge that would erase a stock 1 MiB LittleFS, an unknown volume, or a good one that failed to read once. The S02 image replaces it with [`_boot_fat.py`](../experiment/storage/_boot_fat.py), which calls [`zeniba_storage.mount_boot()`](../experiment/storage/zeniba_storage.py) and then mounts the public FAT read-only at `/system` as before:

| Private partition | Outcome | Flash writes |
| --- | --- | --- |
| A littlefs volume that mounts and lists | `/` mounted, state `mounted` | None: mount and listing only read |
| Every byte `0xFF` (blank) | Formatted and mounted, state `formatted` | The format |
| Stock 3.x LittleFS (256 blocks, its last two blocks in the reserved tail), unknown data, one stray byte, a read that raises or reports `-EIO`, an allocation failure while mounting, a directory that cannot be listed | `/` left unmounted, state `unmounted` with the reason, recovery text on the console | None, on this boot and on every retry |
| Erased, but a read during the blank check fails | Not treated as erased: unmounted | None |
| The block device cannot be allocated | Unmounted, reason given, the public FAT still mounts | None |
| Erased, and the format fails at once or part-way, or the new volume does not mount | Unmounted, reason given, the public FAT still mounts. A partition the format touched is no longer erased, so later boots leave it alone. | Whatever the format wrote before it failed |

`mount_boot()` never raises, so a failure in the private volume cannot stop the boot before the public volume and recovery. The blank check counts a block as erased only when its read returns without error and the whole buffer, cleared before every read, comes back `0xFF`.

The recovery text names the partition and the error, and gives both ways out: flash the previous firmware and back the files up (`mpremote cp -r :/ backup/`), or format explicitly with `zeniba_storage.format_private("ERASE PRIVATE")`. Any other argument raises `ValueError` and writes nothing. Formatting covers the private partition only; the reserved tail, where a stock volume's last two blocks lie, and the public FAT are untouched.

For S03 and U01: `zeniba_storage.private_state()` returns `(state, reason)`, and `format_private(CONFIRM)` is the hook a recovery screen calls after the wearer confirms. If the format or the mount after it fails, the state is `unmounted`, the call raises, and it can be called again; it unmounts only what is mounted. With `/` unmounted, anything that reads `/` (the P08 gate's `/zeniba-net.json`, for example) sees no files and must not create them on the posix-less root.

The S03 image keeps this private policy unchanged and replaces the read-only `/system` mount with the read-write public volume, its recovery and the boot selection: see [public volume and private defaults](volumes.md).

## The flash service

[`zeniba_flash.h`](../firmware/storage/zeniba_flash.h) is the contract. Every mutation names a partition and an offset inside it.

| Call | Unit | Use |
| --- | --- | --- |
| `zf_write(part, offset, src, len)` | Whole 4 KiB sectors: erase, then program | FAT block writes, settings files |
| `zf_write_ex(part, offset, src, len, &done, &touched)` | As `zf_write` | Also reports the bytes of whole sectors written and verified, and whether the next sector was already erased or partly programmed when it failed. USB disk mode uses it. |
| `zf_erase(part, offset, len)` | Whole sectors | littlefs `erase` |
| `zf_program(part, offset, src, len)` | Whole 256-byte pages, target erased | littlefs `prog` |
| `zf_read(part, offset, dst, len)` | Any bytes | Bounds-checked read through XIP. Takes no lock. |
| `zf_resolve(flash_offset, len, &part, &offset)` | Any bytes | Maps an absolute range; `ZF_ERANGE` if it straddles partitions |
| `zf_partition(part)` | | Name, offset, size, writable |
| `zf_register_client(&client)` | | Up to four drivers whose DMA may touch XIP or PSRAM |
| `zf_get_stats(&s)`, `zf_reset_stats(&prior)` | | Counters and timing, below; the reset hands back what it cleared |

Status codes are negative: `ZF_EINVAL` (alignment, zero length, NULL source), `ZF_ERANGE` (outside the partition or straddling two), `ZF_EROFS` (firmware, recovery, reserved), `ZF_EBUSY` (the service, DMA or the other core did not become free in time), `ZF_ECONTEXT` (interrupt handler or interrupts masked), `ZF_EVERIFY` (flash does not read back what was written), `ZF_ECLIENT` (a client refused). Validation errors are returned before any hardware access. A busy or verify error mid-call leaves every earlier unit of that call complete and verified, and nothing of later units started.

### Guarantees

For each unit, one sector erase or one page program, the service:

1. copies the source into a static 4 KiB SRAM staging buffer with interrupts enabled. The source may be in PSRAM, in flash or in the very sector being rewritten;
2. calls each registered client's `quiesce()`, then waits with interrupts enabled until the [DMA admission rule](#dma-admission-rule) holds. SRAM-to-peripheral transfers keep running;
3. parks the other core with the SDK lockout, masks this core's interrupts and checks the rule again. If it no longer holds, it backs out and retries within the same deadline; it never writes a DMA register;
4. switches to a 2 KiB SRAM stack, saves the QMI flash timing and PSRAM window, runs the SDK erase or program (which cleans the XIP cache first, so dirty PSRAM lines reach PSRAM), puts back the saved flash read timing exactly, checks the five PSRAM window registers and rewrites any that differ, and reads the uncached window once so the timing applies;
5. switches back, unmasks, releases the other core, resumes the clients in reverse order, and compares the flash with the staged bytes (or with `0xFF` after an erase).

So the longest time either core, the display or the radio waits on the flash is one sector erase or one page program plus the restore. The service runs no Python, never allocates and holds no lock while a client callback runs.

### Calling rules for S03, S05 and later tasks

- Call from thread mode with interrupts enabled, on either core. An interrupt handler gets `ZF_ECONTEXT` and nothing is written. Defer the write to thread mode instead.
- Lock order: the loader's files mutex, then the [file system lock](file-access.md) of the native images, then the service, then the statistics lock. The statistics lock is a leaf held only for a few stores; the service takes no other lock and never waits for the GC mutex.
- Each call waits at most 2 s for the service, and each unit at most 50 ms for clients and DMA and 500 ms for the other core to park. These are defaults in the header; the host tests shorten them.
- A caller that retries a failed `zf_write` must rewrite whole sectors: `zf_write_ex` says how many were completed and whether the next one was already touched.
- `zf_write` replaces sectors without a journal. Power loss between the erase and the program leaves that sector erased. littlefs survives this by design. A FAT volume does not, which is why S03 surfaces corrupt public media to recovery.
- A client is for a driver whose DMA reads or writes XIP or PSRAM, for example a display presenting straight from a PSRAM framebuffer. Its `quiesce()` stops starting such transfers and may wait for one in flight until the deadline; `resume()` allows them again. Neither may call the service, run Python or take a lock the writer may hold. Register clients before the first write.
- Python reaches the service only through the filesystems: `rp2.Flash` block devices, so littlefs on `/` and any FAT mount. `_zeniba_flash` is read-only: `partitions()`, `stats()`, `reset_stats()` (which returns the counters it cleared) and the layout constants. It has no raw write on purpose.

### Statistics

`zf_get_stats()` and `_zeniba_flash.stats()` report: accepted calls, erased sectors, programmed pages, masked units, the longest and total stall (from the park acknowledgement to the release, which is what the other core, the radio and the display see), the longest wait for the other core to park, units with no other core to park, DMA waits and their longest duration, DMA rechecks after masking, PSRAM window repairs, staged bytes, the peak use of the SRAM service stack, whether the DMA ownership guard is in place (`dma_guarded`), DMA refusals by reason (`dma_refused_busy`, `_chained`, `_reprogram`, `_unguarded`), errors by status and the last error.

Both cores update these counters, with and without the service lock: a validation error or a lock timeout is counted before or without the lock, `ZF_ECONTEXT` from an interrupt handler. Every update therefore takes a statistics lock: a byte flag taken with exclusive loads and stores, with the core's interrupts masked, so the holder can be neither interrupted nor parked. Some updates are made together in one critical section: a unit's park, stall, recheck, refusal and QMI accounting; a DMA wait; an error's count with `last_error`. The per-call counters (`calls`, `staged_bytes`, `erased_sectors`, `programmed_pages`) are separate updates made as a call progresses. The contract:

- `zf_get_stats()` is a consistent cut of the updates. Each is in the copy entirely or not at all, whichever core made it. A cut taken while a write runs can fall between that write's per-call counters, for example after a unit is counted and before its erase is.
- `zf_reset_stats(&prior)` copies and clears in the same critical section, so every update lands exactly once, in `prior` or in a later snapshot. `_zeniba_flash.reset_stats()` returns `prior` as a dict. `stats()` followed by `reset_stats()` can miss updates made between the two calls; the dict `reset_stats()` returns cannot.
- Both run on either core, from thread or handler context, while the service writes. They never wait for the service lock or for a unit, only for another core's update group. The lock is never held across a unit, a park, a client call or the masked section, and nothing else is taken under it.
- `stack_peak_bytes` is measured from the SRAM stack after the cut and a reset does not clear it.

`zf_write_ex` no longer reads the erase counter to tell whether it touched a sector, because a reset on the other core could clear it in between. The erase reports that directly.

## Coordination with the rest of the image

### Parking and the P04 collector

The service parks the other core with the SDK lockout, the handshake the vendor `rp2_flash.c` used and that the [P04 collector](threaded-vm.md#garbage-collection) was designed around. The writer waits for the lockout echo with its interrupts enabled, so a collector on the other core can park it meanwhile; the collector never writes flash and runs no finaliser inside a collection, so it never waits for the service. A core waiting for the service lock also keeps interrupts enabled and can be parked. A core parked for a collection while it holds the service lock holds nothing the collector needs. Like the vendor code, the service skips the lockout when core 1 has no `core1_entry`, which the P04 adapter keeps set until core 1 has released every lock and runs only its RAM idle loop (pico-sdk issue 2201).

The P04 rule "one that writes from a handler cannot park, and the collection times out" no longer arises: the service refuses handler context.

One coupling remains and needs a measurement. The collector gives up after 250 ms if the other core does not park. A core inside a masked unit parks only after the unit, so an erase longer than 250 ms would make a concurrent collection collect nothing, and the allocation that triggered it may raise `MemoryError`. Typical sector erase times are far below that; the worst case depends on the flash part (below).

### Two hazards found in the linked P08 candidate

- **The lockout victim ran flash code after its echo.** The SDK's `multicore_lockout_handler` runs from RAM, but in the MinSizeRel build it called an out-of-line copy of `multicore_fifo_push_blocking_inline()` that the compiler placed in flash (`0x100be2bc` in P08). After writing the echo to the FIFO, the parked core still fetched `sev; bx lr` from flash while the writer could already be leaving XIP mode. The S02 image forces that function inline (`__force_inline` in the pinned SDK header), and the audit checks that the handler now makes no calls and that P08's handler did reach flash. Earlier images keep the race; they are bench candidates for the lifecycle gate, not storage images.
- **The core 1 worker's stack is in PSRAM.** The P04 adapter allocates it from the GC heap ([threaded VM notes](threaded-vm.md)), and PSRAM is unreachable while the flash is out of XIP mode. A flash write from the worker through the vendor code would have run the SDK erase with its locals on that stack. The service runs the masked section on a static SRAM stack through a small trampoline that also clears `MSPLIM`, since that stack lies below core 0's stack limit. On the parked side, the patched victim handler pushes its frame before echoing and then spins in registers, and the SDK cleans the XIP cache before the operation, so that frame reaches PSRAM first.

### DMA, display and radio

| Owner | Transfers | During a unit |
| --- | --- | --- |
| P02 display | 8-bit DMA from an SRAM chunk buffer to PIO1; the DMA interrupt refills the chunk from the static SRAM framebuffer | Keeps running to the end of the current chunk, then waits for its refill interrupt. The frame is stretched by the stall, not corrupted. No client is needed. |
| CYW43 radio | PIO SPI with one DMA channel each way between SRAM buffers and PIO | A transfer in flight completes; the next one starts after the unit. The driver's firmware download at association time reads its blobs through `cyw43_write_bytes`; if any transfer reads from flash, the DMA rule waits for it. |
| P02 display at init | Command bytes from `.rodata` | The channel stays enabled and idle, pointing at flash, until the first frame; nothing chains to it, so it is admitted |
| `machine.SPI` and other one-shot users, `rp2.DMA` | Any address, configured by C or by Python | Running with a span that reaches flash, PSRAM or the flash interface (the QMI's `DIRECT_RX` included): waited for. Finished and idle: admitted. Chained to from another enabled channel with such a span, or running with a write span into the DMA registers: refused until reconfigured |
| Control-block DMA (a channel writing DMA registers, e.g. `rp2.DMA` chains that reprogram) | Not supported on this image | From boot the DMA master may not access the DMA registers ([ownership guard](#dma-admission-rule)): such a write raises a bus error and halts that channel, whether or not a flash operation runs. No V1 driver does this; the display, radio, `machine.SPI` and `machine.I2S` program their channels from the CPU. |
| Repeating chains, `TRIGGER_SELF`, `ENDLESS` | A cycle of enabled channels, or a channel that restarts itself | Admitted only if every address of every channel the cycle can start stays fixed or inside a ring window clear of protected regions. A moving, unringed address in a cycle walks on from run to run, so it is refused even over SRAM. |
| `machine.I2S` | Two channels chaining to each other over PSRAM buffers | Refused for as long as it streams: every flash operation fails with `ZF_EBUSY`. Not used in V1. |

### DMA admission rule

[`zeniba_flash_dma.h`](../firmware/storage/zeniba_flash_dma.h) holds the rule; the badge and the host simulation include the same code with different register accessors. It reads each channel's registers once and writes nothing: no channel is disabled, aborted or reconfigured, no trigger is lost and no latched error bit is cleared.

**Ownership: only the CPU writes the DMA registers.** The review of `9b6aaec` (PR #13 branch; squash-merged as `79a07a7`) found an interleaving no reading of the registers can rule out. The scan reads channel X, idle with nothing chaining to it. Then channel W's last write, into X's `CTRL_TRIG`, starts X on flash. By the time the scan reads W, W is idle and unchained, so it is skipped. Every register as read is harmless while X runs. A control block can also rewrite descriptors, rewrite W itself, or trigger through `MULTI_CHAN_TRIGGER`, all between two reads. So the image takes that ability away:

- `zf_dma_guard_init()`, a constructor in `zeniba_flash_rp2.c` that the SDK's `runtime_init()` runs before `main()`, clears `ACCESSCTRL_DMA.DMA`. The DMA master then may not access the DMA register block, and a DMA write there raises a bus error and halts that channel (`CTRL_TRIG.AHB_ERROR`). ACCESSCTRL takes its password (`0xacce` in the upper half) and Secure privileged writes only. `LOCK.DMA` is set out of reset, so the DMA cannot write ACCESSCTRL to undo the guard.
- The rule reads the guard back first, in every check, from RAM. If the DMA bit is set (the write did not take, or something cleared it), the unit is refused with `ZF_DMA_UNGUARDED` and the channels are left alone; the service does not re-apply the guard behind a running guest's back. `stats()` reports `dma_guarded` and the bench fails without it.

With the guard, and both cores held, only a channel's own transfers and chains can change a channel. The pinned SDK's register descriptions (`hardware/regs/dma.h`) fix what those can do:

- CTRL, the reload count (`DBG_TCR`) and an idle channel's addresses and count change only by a write to the DMA register block, which only the CPU can now make.
- An enabled idle channel starts only on a trigger: a CPU write, which cannot happen now, or a chain from an enabled channel that completes. A trigger copies the reload count and its mode into `TRANS_COUNT`. It does not reload the addresses, so each run starts where the last one stopped. A disabled channel ignores triggers, and a busy disabled one is paused.
- Each transfer moves an address up by the transfer size (`INCR`), down by it (`INCR` and `INCR_REV`), up by twice it (`INCR_REV` without `INCR`, RP2350's double stride) or not at all. With `RING_SIZE` n, only the low n bits of the address `RING_SEL` picks change.
- `TRANS_COUNT` counts down as writes complete; `READ_ADDR` moves as reads complete, so reads can run ahead of the count. `TRIGGER_SELF` restarts the channel when it completes; `ENDLESS` never counts down; other mode values are reserved.

The rule bounds every transfer a channel can still make, across all the runs chaining can give it:

- **Starts.** Each enabled channel j that chains to i completes at most 1 + starts(j) more times: once for a run it may be in, or may have been in while the registers were read, and once per start it receives. A channel on a cycle of enabled channels, a self-triggering one and everything downstream of either has unbounded starts.
- **Transfers.** `TRANS_COUNT` (at least one if the channel was busy) plus one reload count per start, a reload of 0 taken as 1. `TRIGGER_SELF` or `ENDLESS` in either register makes it unbounded.
- **Span.** From the address read, in the step's direction, for that many transfers. A ring confines it to its window, and an unbounded or wrapping span covers everything.

A channel that is disabled, or was idle when its CTRL was read with nothing enabled chaining to it, cannot run and is skipped. A unit is refused if the guard is not in place (UNGUARDED), or if any other channel:

- writes anywhere in the DMA register block (REPROGRAM: under the guard the write only faults, but the rule refuses it anyway rather than depend on what a faulting channel does);
- was idle and its read or write span touches a protected region (CHAINED);
- was busy and its span touches one (BUSY).

The protected regions are the XIP and PSRAM windows with all their aliases (`0x10000000`-`0x1fffffff`), the XIP stream FIFOs (`XIP_AUX`), the QMI, XIP control, and the QSPI pad and IO banks. The QMI is protected as a whole because reading it has side effects: a DMA read of `DIRECT_RX` (`0x400d0008`) pops the FIFO the SDK reads flash command responses from. Display and radio channels move between SRAM and PIO FIFOs without chaining (the SDK's default configuration chains a channel to itself, which means no chain) and stay admitted. The P02 display's idle command channel pointing at `.rodata` is admitted because it is idle and nothing chains to it.

**Read order.** The registers are read one at a time while DMA runs, so the order matters. For each channel the rule reads CTRL, then `TRANS_COUNT`, then `READ_ADDR` and `WRITE_ADDR`, then `DBG_TCR`. A channel seen idle can only have started since by a chain the starts bound counts. A count read before an address covers every transfer left from that address: transfers in between, and reads running ahead of the count, only shorten what is left. The previous rule read the address first. A 32-bit read counting down from `0x20000004` with three transfers left could be read as address `0x20000004` and then, after two transfers, count 1: an apparent span of four bytes, while the real last read was at `0x1ffffffc`.

**Starts across runs.** The previous rule took one run, with the larger of the count and the reload. A channel reading down one word per run from `0x20000008`, chained with a fixed-address partner that chains back, passes `0x1ffffffc` on its third run. The cycle now makes its starts unbounded, and the moving address covers everything.

The rule can refuse a harmless table: a count read before its address overstates what is left, and a cycle with a moving address is refused even if it would be stopped by the CPU before it got anywhere. Refusal is always safe, because the service waits and then returns `ZF_EBUSY` with every channel untouched. If the rule does not hold within 50 ms, the call fails with `ZF_EBUSY` and nothing changed. `zf_get_stats()` counts these refusals by reason (busy, chained, reprogramming) and names the offending channels.

Every constant the rule uses (CTRL field positions, the `TRANS_COUNT` mode field, the address map) is checked at compile time against the pinned SDK headers `hardware/regs/dma.h`, `addressmap.h` and `qmi.h` by [`host_dma_regs.c`](../firmware/storage/tests/host_dma_regs.c), and on the badge by static asserts in `zeniba_flash_rp2.c`. The rule's products are 32 x 32 to 64-bit multiplies, which the compiler emits inline, so it needs no library call that could land in flash. The image audit confirms that the rule's call graph stays in RAM.

Earlier versions of this branch scanned the busy bits twice and gated idle channels by clearing EN, and then checked only each channel's current addresses against the flash range. Review showed that a repeating chain can hide from any number of scans, that rewriting CTRL clears latched write-one-to-clear error bits, that a disabled channel drops a trigger, and that a current-address check misses a transfer about to step into flash and a read with side effects on a register. The span rule needs none of that.

Interrupts on both cores are masked for the unit, so display and radio interrupt handlers, PendSV and lwIP timers run after it. The radio and display see one unit's stall per unit; between units both cores run normally.

### Routed paths

| Path | Before | Now |
| --- | --- | --- |
| `rp2.Flash.writeblocks` (FAT, littlefs) | Vendor critical section, return value ignored | `zf_write` or `zf_program`. Errors come back as `-EBUSY`, `-EROFS`, `-EINVAL` or `-EIO`, never as exceptions: `extmod/vfs_blockdev.c` calls the block protocol from inside littlefs and FAT without catching, so an exception would skip their cleanup. The image build checks that none of the three functions raises. |
| `rp2.Flash.ioctl(6)` (littlefs erase) | Vendor critical section | `zf_erase`; returns `-EBUSY`, `-EINVAL` or `-EIO` |
| `rp2.Flash(start=, len=)` and every read and write range | `start + len` could wrap; block numbers unchecked, a large one wrapped | [`zeniba_blockdev.h`](../firmware/storage/zeniba_blockdev.h): every bound by subtraction from a size already in range; out-of-range accesses return `-EINVAL` |
| USB disk `READ10` / `WRITE10` | The whole 13 MiB storage range including LittleFS; erase and program with interrupts off and core 1 not locked out | The public partition only (3,072 blocks); every request range-checked, including one straddling the last block; writes through `zf_write_ex` in [`zeniba_blockdev.c`](../firmware/storage/zeniba_blockdev.c). A busy service returns 0, which makes TinyUSB call again with the same arguments; the retry rewrites the whole buffer. After 8 consecutive busy returns within one command it fails with a write-error sense. The budget belongs to the command, not to the LBA: the S02 image's TinyUSB calls `tud_msc_new_command_cb()` for every valid CBW, on a BOT reset and on a bus reset, and `msc_disk.c` resets the count there. A host that resets the device during a busy WRITE10 and sends the same command again gets all 8 retries. It never returns a partial count: in the pinned TinyUSB, a partial return calls back with the remaining data but the original LBA. The pinned TinyUSB also replaced the sense a callback set with NOT READY, MEDIUM NOT PRESENT (02/3A/00) whenever READ10 or WRITE10 failed; [`c/tinyusb-msc-sense.patch`](../experiment/storage/c/tinyusb-msc-sense.patch) keeps the callback's sense (05/21/00 out of range, 03/0C/00 write error), as the driver's own `fail_scsi_op()` already did, and adds the command-scope callback. |
| Any other caller of `flash_range_erase`/`flash_range_program` | | The linker wraps both; a stray caller is routed through the service and stops the badge with a panic if the service refuses. Nothing calls them today, so the guard is not linked. |
| `machine.freq()` | Lockout, then a new flash divisor | Unchanged: it writes QMI timing, not flash. The service saves and restores whatever divisor is current. |

[`c/rp2-flash-service.patch`](../experiment/storage/c/rp2-flash-service.patch) holds the port changes. USB disk mode as a workflow (entry, eject, exclusivity) belongs to S05; S02 only routes its writes and bounds its range. The S05 image replaces `msc_disk.c` and adds a whole-command range check to TinyUSB ([USB disk mode](usb-disk.md)).

## Host tests

`nix build .#checks.x86_64-linux.storage-tests` builds [`firmware/storage/tests`](../firmware/storage/tests) and links the unchanged `zeniba_flash.c` and `zeniba_flash_dma.h` against [`host_sim.c`](../firmware/storage/tests/host_sim.c). The simulation models 16 MiB of NOR flash (program clears bits, a stuck cell on request), the QMI registers, 16 DMA channels with chaining, two cores as threads with interrupt masks, the SDK lockout handshake and the P04 park protocol. Each core takes interrupts only at explicit poll points, as the hardware would at any instruction with interrupts enabled. It counts PSRAM or XIP accesses while the flash is out of XIP mode (by a core or by DMA), a writer on a PSRAM stack, an operation without both cores held or with a hazardous DMA channel, and PSRAM or flash access with the wrong QMI timing.

| Case | Shows |
| --- | --- |
| Layout and resolve | The table, contiguity, straddling at each boundary, wrap-around, the E10 offset |
| Validation | Misalignment, zero length, NULL source, out of range, each read-only partition: rejected, counted, no hardware touched |
| Operations | Multi-sector write from a heap buffer, in-place rewrite from a copy of itself, erase, page programs, programming over data fails verification, first and last sectors of public and private written while reserved and firmware stay erased |
| Calling context | Masked and handler context refused; re-entry on the holding core refused |
| Parking | Two-core write; a peer that never unmasks gives `ZF_EBUSY` after the park timeout with nothing written and no stale request; a peer holding the service gives `ZF_EBUSY` after the lock timeout; core 1 writing from its PSRAM stack |
| DMA rule against a register model | [`host_dma_model.c`](../firmware/storage/tests/host_dma_model.c) models each channel transfer by transfer, from the pinned SDK's register descriptions: the four address steps (double stride included), rings, count and reload, `TRIGGER_SELF` and `ENDLESS`, chains, and a trigger to a busy channel either ignored or run after the current run. The rule reads its registers through the model, which can let channels transfer between any two reads. After the verdict the model runs the channels on with no CPU and records any transfer that touches a protected region or writes the DMA block. Transfers carry data from a small SRAM area of control blocks, and a write into the DMA block takes effect as `dma.h` lays the block out. Every alias group and its trigger register is decoded (a 0 written to a trigger is a null trigger), as are TRANS_COUNT reload versus trigger, write-one-to-clear error bits and `MULTI_CHAN_TRIGGER`. With the guard such a write raises a bus error and halts the channel instead. The review cases are run with 0 to 3 transfers of each channel before each of its register reads, under both trigger behaviours: a 32-bit read counting down from `0x20000004` with 3 left; a one-word reverse reload chained with a fixed partner, from `0x20000008` and from 1 KiB above XIP; the same with `TRIGGER_SELF`; a channel started twice through a shared predecessor; double-stride reads and writes into XIP and the QSPI pads. Each one's registers as given must be refused, and the channels left alone must reach a protected region. The matching harmless cases, a fixed-address and a ringed cycle, display, radio and the idle display channel, must be admitted. Every scene also runs without the guard, where every placement must be refused as UNGUARDED.

Control-block scenes: W starts an idle flash channel X through `CTRL_TRIG`, rewrites X's whole descriptor through the AL3 group, triggers X again and again in a chain cycle, and starts X through `MULTI_CHAN_TRIGGER`. For each, left alone without the guard the channels reach flash, and with the guard W faults and nothing does. Every placement is refused as UNGUARDED without the guard and sound with it. For the review's interleaving (the first scene), a scan of the registers alone is fooled in 6 placements: it admits, and X then reads flash.

Then a seeded fuzz of 200,000 random tables of up to four channels within 64 bytes of each protected boundary, with random transfers between reads. A quarter of the channels read control blocks, and a quarter write other channels' registers or `MULTI_CHAN_TRIGGER`; one table in eight runs without the guard. No guarded table admitted may reach a protected region, every unguarded one must be refused, both verdicts must occur, and control-block writes must occur and fault. The rule must read the guard first and then each channel's registers once, in order. |
| DMA rule | The verdict on register tables: display, radio and finished guest transfers admitted; busy channels on flash, PSRAM, the XIP FIFOs and the boundary refused; a busy read of the QMI's `DIRECT_RX` into SRAM refused; spans: an SRAM transfer that steps into flash within its count, downward with `INCR_*_REV`, wrapping past 2^32, unbounded in `TRIGGER_SELF` or `ENDLESS` mode, or reaching flash only after a chained reload, refused; a ring that keeps a long transfer inside SRAM admitted; chains into a flash channel from busy and idle channels and a repeating 9-3-9 cycle in every busy phase refused, the same cycle over SRAM admitted; disabled channels ignored; writes to DMA, QMI, QSPI pads and XIP control refused |
| DMA in the service | Waiting for a 5 ms flash read; a transfer that never ends gives `ZF_EBUSY` with the reason and channel; a chain into a flash channel is refused, the channels are not touched, and the chained transfer still starts when its predecessor finishes; a repeating handoff injected between two register reads is refused; latched error bits and every channel's CTRL are identical after a write; display, radio and guest channels restarting on every read do not delay a write; a running channel writing DMA registers is refused, an idle one is not; a running `DIRECT_RX` read is refused; a rule failure after the mask is retried |
| Statistics lock | Deterministic: while core 0's `zf_reset_stats()` holds the statistics lock (a hook in the host lock runs there), core 1 makes an invalid call. Core 1 must be seen spinning on the lock and not finish while core 0 holds it. Its error must be missing from the counters the reset handed back and present afterwards: not lost. `zf_get_stats()`, `zf_reset_stats()` and an error must each take the lock exactly once. A service that skips the lock fails this whatever the scheduling. |
| Statistics under load | Both cores update the counters as fast as they can: invalid calls (counted without the service lock), refusals from handler context and sector writes. Each core takes the statistics with `zf_reset_stats(&prior)` every 13th iteration and snapshots them every 7th. Every update must be counted exactly once across all the takes: 400,000 of each error, and calls, erases, pages, units and staged bytes matching the writes. Every snapshot must be a consistent cut: `last_error` set exactly when some error is counted, and `stall_last` ≤ `stall_max` ≤ `stall_total`, all zero with no units. |
| QMI | Flash timing restored every unit; PSRAM window repaired when the SDK callback does not restore it |
| Verification | A stuck cell in the second sector stops a two-sector write with the first sector intact |
| Clients | Quiesce in order, resume in reverse, a refusal resumes only those already quiesced |
| Block-device bounds | `rp2.Flash` windows and accesses at the exact end, one byte and one sector past it, oversize aligned lengths, 32-bit wrap, negative and unaligned values |
| USB disk mode | Range at the last block and straddling it; busy before the erase, right after it, in the middle of programming and on the last page, each through TinyUSB's retry semantics, with the number of calls and erases counted; a write that fails after every erase gives up after 8 calls in one command; `zf_write_ex` progress across sectors |
| Stress | At least 1.5 s of both cores writing (core 0 private, core 1 public from its PSRAM stack) under P04 collections, display refills and radio service on core 0, guest flash reads and SRAM-only radio chains, and on until every load source has done its minimum share (a 60 s cap ends a hang). Every 23rd park is refused; writers resume after the sectors `zf_write_ex` reports done. Any status other than `ZF_EBUSY` fails the test. |
| Refusal sweep | littlefs with the image's compile flags: for every program or erase of a save, refused whole or after part of its pages. Each time, the previous settings read back on the same mount, retrying on the same mount succeeds, and a remount reads the retried save |
| Recurring refusals | Every 3rd to 97th block operation refused over 40 saves, whole, part-programmed, or as service units: no contract break. Saves always finish when refusals are further apart than one save's operations; closer refusals starve saves without breaking the contract |
| Live settings save | 40 littlefs write-then-rename saves of 200 to 9,200 bytes with the vendor `_boot_fat.py` geometry, under the same load for at least one second, with every 97th park refused. A save that returns 0 must read back the new value on its mount and on a second mount of the device. A save that fails must return `LFS2_ERR_IO` for an operation the service refused with `ZF_EBUSY` (the block device records the status it handed to littlefs, so another writer's refusals cannot stand in), leave the previous settings readable on the same mount and succeed when retried there. Every program and erase that reported success must have left its bytes; a fresh mount sees the last save |
| Contract checker controls | The save contract above, single-threaded with every 47th park refused, against an honest block device and two broken ones: one that reports success for refused operations, one that reports refusals as `LFS2_ERR_NOSPC`. The honest one has no violations; each broken one has some. littlefs reads back every program and relocates on a mismatch, so a false success can pass a save-level check; the block-level check catches it |
| Refused save | The other core cannot be parked during the commit: the close or rename fails with `LFS2_ERR_IO` for an operation refused with `ZF_EBUSY`, a remount shows the previous settings, the next save succeeds |
| Vendor volume | A 256-block LittleFS does not mount as the 254-block private partition |

Every case also requires zero simulated faults, zero collection timeouts and no error other than `ZF_EBUSY`. The live save and stress counts, from a run of the flake check on the build host:

```
stress: calls 1265, units 18073 (erase 1647, program pages 16426), stall max 407 us, avg 75 us, park max 241 us, dma waits 204 (max 407 us), rechecks 50
  823 refusals (every 23rd park), each retried from zf_write_ex progress; errors other than EBUSY: 0
  GC 454 (timeouts 0, writer parked 448), worker writes 60 (errors 0), display chunks 1183, radio 377856 B
live save: 40 saves of 200..9200 bytes, slowest 4544 us, 12 refused with EBUSY and retried on the same mount
  calls 480, units 1781 (erase 132, program pages 1649), stall max 277 us, avg 71 us, dma waits 13 (max 404 us)
  GC 321 (timeouts 0, writer parked 29), worker writes 40 (errors 0), display chunks 2538, radio 465920 B
DMA model fuzz: 200000 tables, 60873 admitted, 113969 refused, 0 unsound; 4751 with a DMA-block write stopped
  by the guard; 25158 without the guard, all refused as UNGUARDED
control blocks: the review's interleaving fools a scan of the registers alone in 6 placements (and
  MULTI_CHAN_TRIGGER in 6); with the guard every placement is sound
statistics: 400000 invalid calls, 400000 handler refusals, 401 writes (1 refused busy),
  30771 takes and 52748 snapshots taken concurrently; every update counted once, no torn snapshot
```

That run of `nix flake check` passed all 965 `host_flash` checks (the count varies by a few with the number of refused saves), 52 `host_msc` checks and `host_dma_regs` (31 constants), and all 20 mutants failed. `storage-boot-tests` passed boot_mount (96), settings_save (32), bench (12) and the 13 tests of `test_bench_net.py`; in its overlap run the correlator proved 2 of 6 saves, with a clock-offset uncertainty of 98 ms.

On one CPU (`taskset -c 0`) both statistics tests pass, and the `stats` mutant fails at the deterministic lock test in each of three runs. The stress test's liveness checks (worker writes, collections) fail on one CPU, on this branch and on `dedd8f2` (PR #13 branch; squash-merged as `79a07a7`) alike: two simulated cores need two host CPUs to make progress inside its 60 s cap. The hosted runner has two.

These numbers describe the model, with a simulated erase of 200 µs and program of 20 µs and host scheduling noise. They are not badge timings.

### The hosted CI failure on `f1ae092` (PR #13 branch; squash-merged as `79a07a7`)

The hosted job failed three checks in the live save, with save error `-5`, the wrong settings read back, and four failed worker writes. The live save and stress tests treated `ZF_EBUSY` as a failure. On a 2-vCPU runner, the simulation's wall-clock lock, park and DMA timeouts expire, so the service correctly refused some units (the slowest save took 1.19 s), and littlefs reported the refusal as `-EIO`. That is the API working, not a protocol error, but the tests did not exercise or check the refusal contract. They now:

- inject refusals deterministically, so the path runs on every host;
- retry writes from the progress `zf_write_ex` reports;
- check after every refused save that the previous settings read back on the same mount, and that the retry there succeeds;
- fail on any other status.

The refusal sweeps showed the contract holds with the image's littlefs flags, including programs refused partway. While building them I also found a test artifact: when refusals came faster than one save's units, the save could never finish, and the old loop then recorded the unsaved text as the previous settings. Six copies of the test suite run at once on two CPUs all pass.

### The review of `36528d7` (PR #13 branch; squash-merged as `79a07a7`)

Four findings, fixed host-only:

- **DMA side effects.** The rule admitted a DMA read of the QMI's `DIRECT_RX` FIFO into SRAM, which consumes the flash responses the SDK reads during the operation, and it checked only current addresses. The rule now computes each channel's whole span and protects the QMI and the other flash-interface blocks as regions (see [DMA admission rule](#dma-admission-rule)). The register constants are checked against the pinned SDK headers.
- **Network evidence.** The bench drained the network before each save and again after it, and counted bytes drained after the save as having arrived during it. Bytes buffered in TLS before t0, or received after t1, satisfied that, and the fixture's 5 s default pause after the first chunk could put every save inside a silent transfer. The bench no longer claims overlap; see [Bench procedure](#bench-procedure-not-run) and the correlator below.
- **Refusal tests.** The live save checked a global EBUSY counter that the other core's writes also raise, and read whole statistics structs while threads ran. The block device now records the status of the operation littlefs saw fail; success is coupled to the new value read through a second mount, and a block-level check catches a device that reports success for a refused operation. Negative controls for false success and the wrong errno must fail. Sixteen copies of `host_flash` run at once on two CPUs (`taskset -c 0,1`) all pass.
- **USB retry budget.** The busy count reset only when the LBA or offset changed, so a host that reset the device during a busy WRITE10 and sent the same command again inherited the old count. It is now scoped to the command through the driver (above), and the test drives a real BOT reset and a bus reset through the class driver.

### The review of `dedd8f2` (PR #13 branch; squash-merged as `79a07a7`)

Four findings, fixed host-only:

- **DMA read order.** The rule read a channel's address before its count, so transfers made in between shrank the count without moving the address the span started from: a reverse read with three transfers left from `0x20000004` could be admitted while its last read hit `0x1ffffffc`. The count is now read first (see [DMA admission rule](#dma-admission-rule)).
- **DMA progress across runs.** The span covered one run. Addresses are not reloaded on a trigger, so a channel restarted again and again by a chain walks on: a one-word reverse reload from `0x20000008`, chained with a fixed-address partner, reaches XIP. The rule now bounds starts over the whole chain graph, makes cycles and self-triggering unbounded, and handles RP2350's double stride (`INCR_REV` without `INCR`), which it had taken as a fixed address. A transfer-level register model now tests the rule under every placement of transfers between its register reads, plus a 200,000-table fuzz. Supported display and radio traffic does not chain and is still admitted.
- **Bench windows.** The bench read the frame, core 1 and flash counters before t0 and after t1, so a frame finishing or a core 1 iteration just outside the window counted as inside. t0 is now read before the first counter and t1 after the last, so every counted event lies inside [t0, t1]. The window also logs the save call's own interval and the sampling time around it (`sample_us`, tens of microseconds in the loopback run). A logical-clock test puts events between every two reads and checks each count against the samples. It also rebuilds the old order from the bench's source and requires that it fail. The correlator now requires the chunk to start inside the save call itself, not just inside the window around it, and says what the combined evidence does and does not establish (see [Bench procedure](#bench-procedure-not-run)).
- **Statistics.** `zf_get_stats()` and `zf_reset_stats()` copied and cleared the counters while the other core updated them, and errors were counted with atomics outside the service lock, so a reset could lose updates and a snapshot could tear. All updates now take a leaf statistics lock in groups, and the reset hands back what it cleared (see [Statistics](#statistics)). The concurrency test counts every update exactly once across 30,000 takes, and the `stats` mutant without the lock lost thousands of updates on the build host, on two CPUs and on one. The hosted runner did not reproduce that race, so the control is now deterministic (next section).

While running the checks, `test_bench_net.py`'s initial-pause scenario failed once with `ERR_TIMEOUT`. Its 15 s fixture pause equalled the P07 service's 15 s idle deadline, so whether the transfer survived the pause depended on when the bench polled. The pause is now 10 s, still far longer than the saves it must cover.

### The review of `9b6aaec` and its hosted CI run (PR #13 branch; squash-merged as `79a07a7`)

- **DMA reprogramming during the scan.** A channel's last write into another channel's registers can start it between two of the scan's reads, after which the writer is idle and unchained and the started channel was already read idle. Counting starts over the chain graph cannot see that, so the image now enforces an ownership rule: only the CPU may write DMA registers (see [DMA admission rule](#dma-admission-rule)). The register model now executes DMA-block writes, reproduces the cited interleaving and shows that the guard closes it. A new `guard` mutant, which skips the guard check, must fail. The audit checks that the guard constructor is in the constructor table `runtime_init()` walks and that the RAM-resident check reads ACCESSCTRL.
- **Statistics comments and Python reset.** The comments said a snapshot never sees half of a unit's accounting; the per-call counters are separate updates, and the comments now say which updates go together. `_zeniba_flash.reset_stats()` returned `None`, so a Python `stats()` then `reset_stats()` could lose updates in between; it now returns what it cleared.
- **The `order` mutant.** It read `TRANS_COUNT` twice instead of moving it. `build.sh`'s `mutate` now takes several replacements, and the mutant reads the count once, after both addresses: the old order. It fails the reverse-read and double-stride scenes and the fuzz, and the explicit read-order check.
- **Hosted CI: `FAIL mutant stats passed the host tests`.** The `stats` mutant (the statistics lock removed) was caught only by a race, which the hosted runner's scheduling did not produce. A deterministic test now runs inside the production reset's critical section through a hook in the host lock (see [Host tests](#host-tests)). The mutant fails it on every run, on two CPUs and on one (`taskset -c 0`), at the hook check; the race-based test stays as functional coverage.

The check also builds 20 mutants, each with one rule removed, and requires every one to fail:

- masked section on the caller's stack: stack faults;
- no lockout of the other core: PSRAM and ordering faults;
- no DMA wait before parking: the masked check alone, caught by the wait counters;
- no DMA check while both cores are held: PSRAM and ordering faults under load;
- busy flash channels admitted: PSRAM faults;
- chains into flash channels ignored: PSRAM faults from the repeating handoff;
- spans ignored (current address only): the span cases;
- the count read after both addresses (the order before the review of `380bf09` (PR #13 branch; squash-merged as `79a07a7`)): the reverse-read and double-stride cases, the fuzz and the read-order check;
- the DMA ownership guard not checked: every scene run without the guard is admitted instead of refused as UNGUARDED;
- one run of the larger of count and reload (the rule before the review of `dedd8f2` (PR #13 branch; squash-merged as `79a07a7`)): the shared-predecessor case and the fuzz;
- chain cycles not unbounded: the cycle 1 KiB above XIP;
- a predecessor's own starts not counted: the shared-predecessor case;
- the double stride taken as a fixed address: the double-stride cases and the fuzz;
- statistics without their lock: the deterministic lock test (the hook never runs inside the reset, and core 1's update is not held off);
- the QMI not protected: the `DIRECT_RX` read admitted;
- DMA-register writers ignored;
- no QMI restore: timing faults;
- no read-back: an undetected bad program;
- the pinned TinyUSB without the sense patch: the host reads 02/3A/00;
- the patched TinyUSB without its command-scope calls: a WRITE10 sent again after a reset gets 3 callbacks instead of 8.

`host_msc` includes the TinyUSB MSC class driver source (`msc_device.c`) with the USB device stack stubbed. It sends Command Block Wrappers through `mscd_xfer_cb()`, clears stalls through `mscd_control_xfer_cb()` as a host does, and drives the driver's own busy-retry events. The command-scope callback lives in its own file, [`host_msc_cb.c`](../firmware/storage/tests/host_msc_cb.c), so it overrides the driver's weak default at link time as `msc_disk.c` does on the badge. A READ10 or WRITE10 past the last block reads back 05/21/00. A write the service refuses twice passes on the third callback with one erase. A write that stays busy fails after 8 callbacks with 03/0C/00, and the next command starts afresh. A WRITE10 that has used 5 callbacks when the host sends a BOT reset (the class request, then clearing both halts), or when the bus resets, is followed by the same WRITE10: it gets the full 8 callbacks before failing, and passes once the service is free.

`host_layout` checks the linker assertions against the header.

`nix build .#checks.x86_64-linux.storage-boot-tests` builds the unix port of the pinned MicroPython tree with its VFS, littlefs and FAT drivers. It runs three fixtures against a fake `rp2.Flash` over the public, private and reserved range, then the bench over the real network service. That fake returns refused writes as `-EBUSY`, as the patched C does.

- [`boot_mount.py`](../experiment/storage/test/boot_mount.py) executes the image's `_boot_fat.py` for every row of the [Boot mount](#boot-mount) table. Each boot runs twice, the boot and a retry, and must not change a single flash byte or write at all where nothing is formatted. The stock volume is filled until both of its blocks in the reserved tail hold data. Afterwards it still mounts with its own geometry, and every file, provisioning included, is byte-identical. Failures inside the policy are injected:
  - a block read that reports `-EIO` and leaves the buffer as it was;
  - a read that raises;
  - a failed block-device allocation;
  - a format refused at once or part-way;
  - a new volume that does not mount;
  - an explicit format refused after it unmounted.

  Each leaves an accurate state and the public FAT mounted, and can be retried without a double unmount. `format_private` refuses wrong tokens and spares the reserved tail and the public FAT.
- [`settings_save.py`](../experiment/storage/test/settings_save.py) saves settings with write-then-rename, then makes the service refuse at different points of the next save:
  - at once, with a small file still in the cache;
  - at once, with a file spanning blocks;
  - after one accepted unit;
  - halfway through a program;
  - at the rename.

  Each time the save fails with `EBUSY`, the previous settings read back on the same mount, the next save on the same mount succeeds, and a remount sees it.
- [`bench.py`](../experiment/storage/test/bench.py) runs `zeniba_s02.main()` with a thread for core 1 and stand-ins for the board, the statistics and the network, and checks the bench's local verdict. Frames finish on wall time, and the fake flash takes time per operation, during which the core 1 thread runs. A busy host can leave that thread unscheduled for a whole save, so after each operation the fake waits, at most 50 ms, for a running thread's next iteration; it never adds iterations, and does not wait for a thread that never started. A run where the local checks pass gives `INCONCLUSIVE`, never `PASS`. A transfer that ended before the saves or stalled through them also gives `INCONCLUSIVE`: the badge cannot judge network timing. Each of these gives `FAIL`:
  - a digest mismatch;
  - frames counted when presented rather than when they finish;
  - an idle core 1 (a thread that never starts, after the bench's bounded wait for core 1's first iteration);
  - a core 1 that never collects.

  No provisioning gives `INCOMPLETE`.

  A second harness runs `main()` on a logical clock. Every clock read and every counter read advances time, and a core 1 iteration and a finished frame (and every third time a collection) happen between every two reads. So there is always an event just before t0, just after t1 and between any two reads. Each counter must be sampled exactly twice inside (t0, t1), once before and once after the save call. Its count must equal the events between those two samples: nothing from outside the window, everything during the save. The same harness, run on the old order rebuilt from the bench's own source, must find violations; it finds 15, one per counter per window.
- [`test_bench_net.py`](../experiment/storage/test/test_bench_net.py) runs the bench over the production P07 service: [`bench_net.py`](../experiment/storage/test/bench_net.py) runs `zeniba_net.Service` with the badge's port, real sockets and mbedTLS under the MicroPython unix port (nixpkgs' build, since the pinned variant has no TLS), against the P06 fixture on loopback with `--log-chunks`. Only the radio and DNS are stand-ins. The service fills its 2 KiB ring and the bench polls it only between saves, as on the badge. Then [`correlate_s02.py`](../experiment/storage/correlate_s02.py) judges the logs:
  - a paced body across the saves: `PASS`, with at least one proven window;
  - the fixture's 10 s pause after the first chunk covering every save: no window proven, the later ones refuted. The bench had read bytes before those saves and the transfer was still open after them, which the old drain check took for overlap.

  Negative controls on the passing run's own logs must give the stated verdict: a digest mismatch at either end, a repeated request and the badge's own `FAIL` give `FAIL`; windows moved after the transfer give `FAIL` (every window refuted); reads moved before the request give `INCONCLUSIVE` (the clock bounds contradict each other); missing `WINDOW`, `READS`, `NET`, `RESULT` or chunk records, a request ID the fixture never saw, windows without local load, a save call outside its window, a loose clock bound and a 100 % drift allowance give `INCONCLUSIVE`. Every WINDOW line of both runs must put the save call inside its window.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s02-storage` inspects the linked image against P08 and writes `report.txt`, `layout.txt`, `xref.txt`, `ram-closure.txt`, `memory.txt` and `picotool.txt`:

- identity, and the embedded block devices `picotool` reports: ROMFS `0x10200000-0x10300000`, `MicroPython` `0x10300000-0x10FFE000`;
- `layout.py` on S02, P08 and the vendor images, plus the negative control;
- only `zeniba_flash_rp2.c` reaches the SDK erase and program; `rp2_flash.c` and `msc_disk.c` call the service; P08 called the SDK directly; only the service starts a timed lockout;
- every function reachable by direct branches from the masked section and from the lockout victim, followed through linker veneers, is in SRAM, and none of their literal pools points into the flash image (25 functions; the only failure-only exit, `hard_assertion_failure`, follows an SDK range assertion the service's own checks rule out). P08's victim reached flash;
- in the function that enters the masked section the calls run park, mask, SRAM stack, unmask, release; the trampoline sets SP and clears `MSPLIM`; the victim handler makes no calls; the DMA admission check runs from RAM;
- the DMA ownership guard: `zf_dma_guard_init` is in the constructor table `runtime_init()` walks (`__init_array_start` to `__init_array_end`), it writes `ACCESSCTRL_DMA` (`0x40060044`), and the RAM-resident admission check reads ACCESSCTRL itself;
- `msc_disk.c` reaches flash only through `zeniba_blockdev.c` and `zf_write_ex`, and its `tud_msc_new_command_cb` is the linked definition, which `msc_device.c` calls; the frozen boot mount is `zeniba_storage` (its recovery text and confirmation token are in the image);
- the runtime adapter, relay, loader and operation table input sections have exactly P08's sizes;
- memory: static SRAM grows by 7,748 bytes: `.bss` +6,124 (4 KiB staging, 2 KiB stack, service state) and `.data` +1,624 (the code that must run from SRAM: masked section, the DMA rule with its chain bound and guard read, lockout victim). Flash grows by 14,920 bytes.

For the image built on 8 December 2026 from `main` with S01 merged and the fixes for the review of `9b6aaec` (PR #13 branch; squash-merged as `79a07a7`), the UF2 SHA-256 was `3d2cd0e993aeb5635a7269a2fd6dcad638f5a8027b77d6e1d825ff8a3c4d2d21` (3,022,336 bytes); the audit passed 105 checks. Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes it.

## Commands

```sh
nix build .#tufty2350-s02-storage                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.storage-tests            # host tests and mutants
nix build .#checks.x86_64-linux.storage-boot-tests       # boot mount, settings save, bench verdict, bench over P07 + fixture
nix build .#checks.x86_64-linux.paced-fixture            # the fixture, its chunk records included
nix build .#checks.x86_64-linux.tufty2350-s02-storage    # artifact audit
nix flake check                                          # everything
```

For a quicker loop on the host tests, from a dev shell with the reference sources built:

```sh
lib="$(nix build --no-link --print-out-paths .#tufty2350-reference.buildRoot)/micropython/lib"
sh firmware/storage/tests/build.sh "$lib/littlefs" /tmp/zf   # add the TinyUSB trees and SDK regs for host_msc and host_dma_regs
sh firmware/storage/tests/run.sh /tmp/zf firmware/storage/zeniba_layout.ld
```

Both scripts take `--jobs N` as their first argument: compilers at once for `build.sh`, mutants at once for `run.sh`. The unmutated tests always run one after another, before any mutant. A mutant counts as caught only when it prints a failed check, so one that cannot start fails the run.

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS has been backed up (`mpremote cp -r :/ backup/`).

1. Flash `zenibaos-s02-storage.uf2` and record its digest. On a badge with the stock LittleFS the boot leaves it untouched and `/` unmounted (see [Boot mount](#boot-mount)). After the backup, run `zeniba_storage.format_private("ERASE PRIVATE")`, copy `/zeniba-net.json` and `/zeniba-ca.der` back, and start the [P06 fixture](paced-transfer-fixture.md) as for P08 but with `serve --log fixture-events.jsonl --log-chunks`. The optional `"s02"` object in `/zeniba-net.json` sets `size` (default 1 MiB), `interval_ms` (20), `first_pause_ms` (0) and `chunk` (1024).
2. At the REPL: `import zeniba_s02; zeniba_s02.main()`, with the output captured to `badge.log`. It fetches the fixture's manifest, starts the paced download, then saves a settings file 50 times on `/` and 3 more times at 128 KiB, with core 1 allocating and collecting. Before the download and the first save it waits up to 500 ms (`core1_start_ms`) for core 1's first loop iteration, so no window opens before core 1 runs; on the badge that takes microseconds, and a core 1 that never starts still fails every window. The badge records only what it can measure on its own clock:
   - `WINDOW` per save: flash units the service ran, core 1 loop iterations and collections, frames that finished, and whether the save read back. Each count is the difference of a counter read before and after the save. t0 is read before the first of those reads and t1 after the last, so every counted event happened inside [t0, t1]. `save_t0_us` and `save_t1_us` bracket the save call inside the window, and `sample_us` is the rest: the counter reads, where a counted event may also have happened. Inside a flash unit both cores are held by design, so this is progress between the units of the save, not during a unit;
   - `NET`: the body request's ID, the time `open()` was called, bytes, the SHA-256 read and whether it matches the manifest;
   - `READS`: when body bytes were read from the service, with the running count. A read shows the bytes were on the badge by then, nothing about when they arrived.

   The badge's `RESULT` covers the local checks: every save read back, the last one intact, no verify error, the DMA ownership guard in place, core 1 progress inside every window, a collection and a finished frame inside at least one window, one window with flash units, core 1 progress and a finished frame at once, and a download matching the manifest. `FAIL` if any fails, `INCOMPLETE` without provisioning, otherwise `INCONCLUSIVE`. It never says `PASS`.
3. On the host: `python3 experiment/storage/correlate_s02.py badge.log fixture-events.jsonl`. It bounds the offset between the fixture's clock and the badge's from pairs whose order causality fixes: the request reached the fixture after `open()`, and a chunk was read on the badge after the fixture started writing it. Fixture times carry 0.05 ms of rounding and the bounds widen by 200 ppm of drift (`--drift-ppm`). A counted save (flash units, core 1 progress and a finished frame in its window) is proven when, for every offset the bounds allow, the badge had read bytes before the save call, the fixture started writing a chunk inside the call [`save_t0`, `save_t1`], and it started another after it. The correlator then prints `PASS`. If every counted save provably had no chunk start inside it, it prints `FAIL`, as it does for a digest mismatch at either end, a repeated or aborted request, or the badge's own `FAIL`. Missing records, a save call outside its window, contradictory bounds or only undecided saves give `INCONCLUSIVE`.

   A `PASS` establishes that the fixture was writing the one digest-verified body while a save call ran, and that in the window around that call the service ran flash units, core 1 iterated and a frame finished. It does not establish that those iterations or that frame fell inside the call rather than in its `sample_us`, which the report prints, nor when bytes arrived on the badge. Every report says both.

   The upper bound comes from `open()`, which precedes the TLS handshake, so the offset uncertainty is about one handshake. On the host with mbedTLS on loopback it is 170 to 320 ms; on the badge it is likely around a second. Short saves then stay undecided; the 128 KiB saves exist to outlast it.
4. Keep `badge.log` whole (`WINDOW`, `NET`, `READS`, `FLASH` with the service counters, `stall_max_us`, `park_max_us`, `stack_peak_bytes` and DMA refusals, `LOAD`, `RESULT`), the fixture log and the correlator's output.
5. Copy a file to the public volume in USB disk mode and back, and check that the host sees 12 MiB.

## Derived budgets and open hardware questions

| Quantity | Status | Value or plan |
| --- | --- | --- |
| Partition sizes and firmware headroom | Derived from linked artifacts | Table above; 572 KiB of firmware headroom |
| UF2 placement of this and earlier images | Checked on artifacts | Build and audit |
| Static SRAM and flash cost | Measured on the linked image | +7,748 B SRAM, +14,920 B flash |
| SRAM service stack depth | Instrumented, not measured | `stack_peak_bytes` from the bench; the stack is 2 KiB; the masked section's own frames, including two 192-byte DMA snapshots, used about 700 B before the SDK and ROM calls; the chain bound adds about 210 B (16 64-bit start counts, chain targets and flags), estimated from the source, not measured |
| Stall per unit | Model only | One erase or one 256-byte program plus restore. The flash part is unidentified ([runtime study](runtime-storage.md)); boot2 is `w25q080`, so assume a Winbond-class part until measured, whose datasheets give roughly 45 ms typical and 400 ms worst for a 4 KiB erase and under 1 ms typical, 3 ms worst for a page program. Measure on the bench. |
| Collection timeout against a long erase | Open | Any erase over 250 ms would make a concurrent collection give up. Compare `stall_max_us` with 250 ms on the bench. |
| Radio service gap and display stretch during a save | Open | `core1_gap_max_us`, `frame_us_max` and the P08 radio gap instrumentation during the bench |
| PSRAM integrity across flash operations | Model plus SDK evidence | The SDK cleans the XIP cache before and restores CS1 through `psram_reinitialize()`'s callback; the service checks the registers. Verify with the bench's read-back under core 1 allocation. |
| Lockout victim frame on a PSRAM stack | Reasoned from the linked handler and the SDK clean | Covered by the bench with core 1 allocating |
| DMA ownership guard takes effect | Linked and audited, not run | The ACCESSCTRL write needs Secure privileged code and `LOCK.CORE0` clear; the boot ROM leaving it clear is assumed from the reset values, not observed. The bench's `FLASH` line reports `dma_guarded`, and `RESULT` fails without it. If the write did not take, every flash write is refused (`dma_refused_unguarded`), failing closed. |
| Electrical behaviour (brown-out during erase, power loss mid-sector) | Open | Not modelled. littlefs tolerates a lost sector by design; FAT does not, and S03 handles corrupt public media. |

## Limitations

- The service writes one sector or page per masked section, so a 4 KiB `zf_write` takes 17 parks. That bounds latency, not throughput; USB disk mode with guests and radio stopped could batch later if S05 measures a need.
- Callers see `ZF_EBUSY` if the other core keeps interrupts masked for more than 500 ms. littlefs turns that into `EIO` for the write and keeps the previous state; the caller must retry.
- No wear accounting beyond littlefs's own; FAT has none.
- Clients are registered for the life of the boot; there is no unregister.
- The rp2 port changes are a patch against the pinned MicroPython fork. A new fork revision needs the patch refreshed; the image build fails if it no longer applies.
