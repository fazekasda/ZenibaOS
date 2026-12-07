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
| firmware | Built on `main` with S01 merged, the S02 image ends at `0x170298`: 1,507,992 bytes, 71.9% of 2 MiB, 575 KiB free. The P08 candidate on the same base uses 1,495,808 bytes and the vendor 3.1.1 image 1,368,128. | Keep the vendor 2 MiB. S02 adds 12,184 bytes. The remaining 575 KiB is the budget for S03 to U05; the shell and recovery assets that grow fastest go in ROMFS instead. |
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
| Stock 3.x LittleFS (256 blocks), unknown data, one stray byte, a read error, an allocation failure, a directory that cannot be listed | `/` left unmounted, state `unmounted` with the reason, recovery text on the console | None, on this boot and on every retry |

The recovery text names the partition and the error, and gives both ways out: flash the previous firmware and back the files up (`mpremote cp -r :/ backup/`), or format explicitly with `zeniba_storage.format_private("ERASE PRIVATE")`. Any other argument raises `ValueError` and writes nothing. Formatting covers the private partition only; the reserved tail, where a stock volume's last two blocks lie, and the public FAT are untouched.

For S03 and U01: `zeniba_storage.private_state()` returns `(state, reason)`, and `format_private(CONFIRM)` is the hook a recovery screen calls after the wearer confirms. With `/` unmounted, anything that reads `/` (the P08 gate's `/zeniba-net.json`, for example) sees no files and must not create them on the posix-less root.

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
| `zf_get_stats(&s)`, `zf_reset_stats()` | | Counters and timing, below |

Status codes are negative: `ZF_EINVAL` (alignment, zero length, NULL source), `ZF_ERANGE` (outside the partition or straddling two), `ZF_EROFS` (firmware, recovery, reserved), `ZF_EBUSY` (the service, DMA or the other core did not become free in time), `ZF_ECONTEXT` (interrupt handler or interrupts masked), `ZF_EVERIFY` (flash does not read back what was written), `ZF_ECLIENT` (a client refused). Validation errors are returned before any hardware access. A busy or verify error mid-call leaves every earlier unit of that call complete and verified, and nothing of later units started.

### Guarantees

For each unit, one sector erase or one page program, the service:

1. copies the source into a static 4 KiB SRAM staging buffer with interrupts enabled. The source may be in PSRAM, in flash or in the very sector being rewritten;
2. calls each registered client's `quiesce()`, then waits with interrupts enabled until DMA is quiet (see [DMA rule](#dma-rule)): no channel that is busy, or that a busy one chains to, reads or writes `0x10000000`-`0x1FFFFFFF` (XIP and PSRAM). SRAM-to-peripheral transfers keep running;
3. parks the other core with the SDK lockout, masks this core's interrupts, checks the DMA rule again, gates (disables) every armed idle channel that points at XIP or PSRAM, and checks once more with those counted as enabled. A channel that started in between makes it back out and retry within the same deadline;
4. switches to a 2 KiB SRAM stack, saves the QMI flash timing and PSRAM window, runs the SDK erase or program (which cleans the XIP cache first, so dirty PSRAM lines reach PSRAM), puts back the saved flash read timing exactly, checks the five PSRAM window registers and rewrites any that differ, and reads the uncached window once so the timing applies;
5. re-enables the gated channels, switches back, unmasks, releases the other core, resumes the clients in reverse order, and compares the flash with the staged bytes (or with `0xFF` after an erase).

So the longest time either core, the display or the radio waits on the flash is one sector erase or one page program plus the restore. The service runs no Python, never allocates and holds no lock while a client callback runs.

### Calling rules for S03, S05 and later tasks

- Call from thread mode with interrupts enabled, on either core. An interrupt handler gets `ZF_ECONTEXT` and nothing is written. Defer the write to thread mode instead.
- Lock order: the loader's files mutex, then the service. The service takes no other lock and never waits for the GC mutex.
- Each call waits at most 2 s for the service, and each unit at most 50 ms for clients and DMA and 500 ms for the other core to park. These are defaults in the header; the host tests shorten them.
- A caller that retries a failed `zf_write` must rewrite whole sectors: `zf_write_ex` says how many were completed and whether the next one was already touched.
- `zf_write` replaces sectors without a journal. Power loss between the erase and the program leaves that sector erased. littlefs survives this by design. A FAT volume does not, which is why S03 surfaces corrupt public media to recovery.
- A client is for a driver whose DMA reads or writes XIP or PSRAM, for example a display presenting straight from a PSRAM framebuffer. Its `quiesce()` stops starting such transfers and may wait for one in flight until the deadline; `resume()` allows them again. Neither may call the service, run Python or take a lock the writer may hold. Register clients before the first write.
- Python reaches the service only through the filesystems: `rp2.Flash` block devices, so littlefs on `/` and any FAT mount. `_zeniba_flash` is read-only: `partitions()`, `stats()`, `reset_stats()` and the layout constants. It has no raw write on purpose.

### Statistics

`zf_get_stats()` and `_zeniba_flash.stats()` report: accepted calls, erased sectors, programmed pages, masked units, the longest and total stall (from the park acknowledgement to the release, which is what the other core, the radio and the display see), the longest wait for the other core to park, units with no other core to park, DMA waits and their longest duration, DMA rechecks after masking, PSRAM window repairs, staged bytes, the peak use of the SRAM service stack, errors by status and the last error.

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
| Chained or paced channels | Anything | A busy channel, or an enabled channel a busy one chains to, with an address in XIP or PSRAM makes the service wait, and fail with `ZF_EBUSY` after 50 ms. |
| Channels armed by anyone, including Python's `rp2.DMA` | Any address | Idle and pointing at XIP or PSRAM: gated for the unit, so no trigger can start them. Busy: waited for as above. No driver has to register for this. |

### DMA rule

[`zeniba_flash_dma.h`](../firmware/storage/zeniba_flash_dma.h) holds the rule; the badge and the host simulation include the same code with different register accessors.

The registers are read one at a time while the channels run, so a single pass can miss a chain handoff. Channel 9 can finish and start channel 3 after channel 3 was read idle and before channel 9 was read, and the pass then sees neither busy. The service therefore takes passes until two consecutive ones agree on the busy bit of every relevant channel. A channel is relevant if it points at XIP or PSRAM, or chains, directly or through others, to an enabled one that does. Any handoff that can create a hazard runs between relevant channels and clears a busy bit the earlier pass saw, so an agreeing pair has seen every relevant busy channel at both reads. Display and radio channels that only move SRAM to a peripheral are not relevant. They restart all the time, and including them would keep any two passes from agreeing. After eight passes without agreement the service treats DMA as busy.

With both cores held, only a chain can start a channel. Gating removes even that for every armed XIP or PSRAM channel for the length of the operation. A trigger aimed at a gated channel would be lost, but the check before gating refuses exactly the case where a busy channel chains to one.

Interrupts on both cores are masked for the unit, so display and radio interrupt handlers, PendSV and lwIP timers run after it. The radio and display see one unit's stall per unit; between units both cores run normally.

### Routed paths

| Path | Before | Now |
| --- | --- | --- |
| `rp2.Flash.writeblocks` (FAT, littlefs) | Vendor critical section, return value ignored | `zf_write` or `zf_program`. Errors come back as `-EBUSY`, `-EROFS`, `-EINVAL` or `-EIO`, never as exceptions: `extmod/vfs_blockdev.c` calls the block protocol from inside littlefs and FAT without catching, so an exception would skip their cleanup. The image build checks that none of the three functions raises. |
| `rp2.Flash.ioctl(6)` (littlefs erase) | Vendor critical section | `zf_erase`; returns `-EBUSY`, `-EINVAL` or `-EIO` |
| `rp2.Flash(start=, len=)` and every read and write range | `start + len` could wrap; block numbers unchecked, a large one wrapped | [`zeniba_blockdev.h`](../firmware/storage/zeniba_blockdev.h): every bound by subtraction from a size already in range; out-of-range accesses return `-EINVAL` |
| USB disk `READ10` / `WRITE10` | The whole 13 MiB storage range including LittleFS; erase and program with interrupts off and core 1 not locked out | The public partition only (3,072 blocks); every request range-checked, including one straddling the last block; writes through `zf_write_ex` in [`zeniba_blockdev.c`](../firmware/storage/zeniba_blockdev.c). A busy service returns 0, which makes TinyUSB call again with the same arguments; the retry rewrites the whole buffer. After 8 consecutive busy returns for one request it fails with a write-error sense. It never returns a partial count: in the pinned TinyUSB, a partial return calls back with the remaining data but the original LBA. |
| Any other caller of `flash_range_erase`/`flash_range_program` | | The linker wraps both; a stray caller is routed through the service and stops the badge with a panic if the service refuses. Nothing calls them today, so the guard is not linked. |
| `machine.freq()` | Lockout, then a new flash divisor | Unchanged: it writes QMI timing, not flash. The service saves and restores whatever divisor is current. |

[`c/rp2-flash-service.patch`](../experiment/storage/c/rp2-flash-service.patch) holds the port changes. USB disk mode as a workflow (entry, eject, exclusivity) belongs to S05; S02 only routes its writes and bounds its range.

## Host tests

`nix build .#checks.x86_64-linux.storage-tests` builds [`firmware/storage/tests`](../firmware/storage/tests) and links the unchanged `zeniba_flash.c` and `zeniba_flash_dma.h` against [`host_sim.c`](../firmware/storage/tests/host_sim.c). The simulation models 16 MiB of NOR flash (program clears bits, a stuck cell on request), the QMI registers, 16 DMA channels with chaining, two cores as threads with interrupt masks, the SDK lockout handshake and the P04 park protocol. Each core takes interrupts only at explicit poll points, as the hardware would at any instruction with interrupts enabled. It counts PSRAM or XIP accesses while the flash is out of XIP mode (by a core or by DMA), a writer on a PSRAM stack, an operation without both cores held or with a hazardous DMA channel, and PSRAM or flash access with the wrong QMI timing.

| Case | Shows |
| --- | --- |
| Layout and resolve | The table, contiguity, straddling at each boundary, wrap-around, the E10 offset |
| Validation | Misalignment, zero length, NULL source, out of range, each read-only partition: rejected, counted, no hardware touched |
| Operations | Multi-sector write from a heap buffer, in-place rewrite from a copy of itself, erase, page programs, programming over data fails verification, first and last sectors of public and private written while reserved and firmware stay erased |
| Calling context | Masked and handler context refused; re-entry on the holding core refused |
| Parking | Two-core write; a peer that never unmasks gives `ZF_EBUSY` after the park timeout with nothing written and no stale request; a peer holding the service gives `ZF_EBUSY` after the lock timeout; core 1 writing from its PSRAM stack |
| DMA | The hazard rule on register tables (flash reads, PSRAM writes, address boundaries, chains, disabled followers); waiting for a 5 ms flash read; a transfer that never ends gives `ZF_EBUSY`; an SRAM transfer that never ends does not delay the write; a chained flash read is waited for; a hazard appearing after the mask is retried |
| QMI | Flash timing restored every unit; PSRAM window repaired when the SDK callback does not restore it |
| Verification | A stuck cell in the second sector stops a two-sector write with the first sector intact |
| Clients | Quiesce in order, resume in reverse, a refusal resumes only those already quiesced |
| DMA handoff | The handoff above, injected between two register reads: the check reports busy, and the write that follows waits for it |
| Restarting SRAM channels | Display and radio channels whose busy bit flips on every read do not hold up a write; one that chains to an armed flash reader does |
| Gating | An armed flash channel triggered from outside the model in the middle of every operation stays idle; its EN bit is restored afterwards |
| Block-device bounds | `rp2.Flash` windows and accesses at the exact end, one byte and one sector past it, oversize aligned lengths, 32-bit wrap, negative and unaligned values |
| USB disk mode | Range at the last block and straddling it; busy before the erase, right after it, in the middle of programming and on the last page, each through TinyUSB's retry semantics, with the number of calls and erases counted; a write that fails after every erase gives up after 8 calls; `zf_write_ex` progress across sectors |
| Stress | 1.5 s of both cores writing (core 0 private, core 1 public from its PSRAM stack) under P04 collections, display refills and radio service on core 0, and a radio-style SRAM transfer chaining into a flash read |
| Live settings save | 40 littlefs write-then-rename saves of 200 to 9,200 bytes with the vendor `_boot_fat.py` geometry, under the same load for at least one second. Each save reads back; a fresh mount sees the last one. |
| Refused save | The other core cannot be parked during the commit: the close fails, a remount shows the previous settings, the next save succeeds |
| Vendor volume | A 256-block LittleFS does not mount as the 254-block private partition |

Every case also requires zero simulated faults and zero collection timeouts. The `nix flake check` run on 7 December 2026, on the S01-merged base, passed all 423 checks. Its load lines, in wall time on a build host busy with parallel builds (calls include core 1's public writes):

```
stress: calls 33, units 765 (erase 45, program pages 720), stall max 1656 us, avg 121 us, park max 5334 us, dma waits 19 (max 1672 us), rechecks 10
load: GC 31 (timeouts 0, writer parked 20), worker writes 21 (errors 0), XIP bursts 25, display chunks 2854 (max gap 16127 us), radio 530432 B (max gap 16934 us)
live save: calls 422, units 1401 (erase 102, program pages 1299), stall max 1654 us, avg 108 us, park max 12388 us, dma waits 15 (max 699 us), rechecks 5
load: GC 88 (timeouts 0, writer parked 6), worker writes 27 (errors 0), XIP bursts 48, display chunks 1056 (max gap 41867 us), radio 220160 B (max gap 41867 us)
```

These numbers describe the model, with a simulated erase of 200 µs and program of 20 µs and host scheduling noise. They are not badge timings.

The check also builds nine mutants of `zeniba_flash.c` and `zeniba_flash_dma.h`, each with one rule removed, and requires every one to fail:

- masked section on the caller's stack: stack faults;
- no lockout of the other core: PSRAM and ordering faults;
- no DMA wait before parking: the masked check alone, caught by the wait counters;
- no DMA check or gating while both cores are held: PSRAM faults;
- one pass over the DMA registers: the handoff is missed;
- agreement on every busy bit: restarting display and radio channels block writes;
- no gating: PSRAM faults;
- no QMI restore: timing faults;
- no read-back: an undetected bad program.

`host_layout` checks the linker assertions against the header.

`nix build .#checks.x86_64-linux.storage-boot-tests` builds the unix port of the pinned MicroPython tree with its VFS, littlefs and FAT drivers. It runs three fixtures against a fake `rp2.Flash` over the public, private and reserved range. That fake returns refused writes as `-EBUSY`, as the patched C does.

- [`boot_mount.py`](../experiment/storage/test/boot_mount.py) executes the image's `_boot_fat.py` for every row of the [Boot mount](#boot-mount) table. Each boot runs twice, the boot and a retry, and must not change a single flash byte or write at all where nothing is formatted. A stock volume still mounts with its own geometry afterwards and its provisioning is byte-identical. `format_private` refuses wrong tokens and spares the reserved tail and the public FAT.
- [`settings_save.py`](../experiment/storage/test/settings_save.py) saves settings with write-then-rename, then makes the service refuse at different points of the next save:
  - at once, with a small file still in the cache;
  - at once, with a file spanning blocks;
  - after one accepted unit;
  - halfway through a program;
  - at the rename.

  Each time the save fails with `EBUSY`, the previous settings read back on the same mount, the next save on the same mount succeeds, and a remount sees it.
- [`bench.py`](../experiment/storage/test/bench.py) runs `zeniba_s02.main()` with a thread for core 1 and stand-ins for the board, the statistics and the network. A complete run gives `PASS`. A digest mismatch, a download that did not overlap any save, missing frames or an idle core 1 each give `FAIL`. No provisioning gives `INCOMPLETE`.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s02-storage` inspects the linked image against P08 and writes `report.txt`, `layout.txt`, `xref.txt`, `ram-closure.txt`, `memory.txt` and `picotool.txt`:

- identity, and the embedded block devices `picotool` reports: ROMFS `0x10200000-0x10300000`, `MicroPython` `0x10300000-0x10FFE000`;
- `layout.py` on S02, P08 and the vendor images, plus the negative control;
- only `zeniba_flash_rp2.c` reaches the SDK erase and program; `rp2_flash.c` and `msc_disk.c` call the service; P08 called the SDK directly; only the service starts a timed lockout;
- every function reachable by direct branches from the masked section and from the lockout victim, followed through linker veneers, is in SRAM, and none of their literal pools points into the flash image (26 functions; the only failure-only exit, `hard_assertion_failure`, follows an SDK range assertion the service's own checks rule out). P08's victim reached flash;
- in the function that enters the masked section the calls run park, mask, SRAM stack, unmask, release; the trampoline sets SP and clears `MSPLIM`; the victim handler makes no calls; the DMA quiesce and gate run from RAM;
- `msc_disk.c` reaches flash only through `zeniba_blockdev.c` and `zf_write_ex`; the frozen boot mount is `zeniba_storage` (its recovery text and confirmation token are in the image);
- the runtime adapter, relay, loader and operation table input sections have exactly P08's sizes;
- memory: static SRAM grows by 8,388 bytes: `.bss` +6,108 (4 KiB staging, 2 KiB stack, service state) and `.data` +2,280 (the code that must run from SRAM: masked section, DMA rule, lockout victim). Flash grows by 12,184 bytes.

For the image built on 7 December 2026 from `main` with S01 merged, the UF2 SHA-256 was `a6a5d2d33c9d036fb649df7dab8889ac423130d0c927764c194a95005cc61414`. Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes it.

## Commands

```sh
nix build .#tufty2350-s02-storage                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.storage-tests            # host tests and mutants
nix build .#checks.x86_64-linux.storage-boot-tests       # boot mount, settings save, bench verdict (pinned unix port)
nix build .#checks.x86_64-linux.tufty2350-s02-storage    # artifact audit
nix flake check                                          # everything
```

For a quicker loop on the host tests, from a dev shell with the reference sources built:

```sh
sh firmware/storage/tests/build.sh "$(nix build --no-link --print-out-paths .#tufty2350-reference.buildRoot)/micropython/lib/littlefs" /tmp/zf
sh firmware/storage/tests/run.sh /tmp/zf firmware/storage/zeniba_layout.ld
```

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS has been backed up (`mpremote cp -r :/ backup/`).

1. Flash `zenibaos-s02-storage.uf2` and record its digest. On a badge with the stock LittleFS the boot leaves it untouched and `/` unmounted (see [Boot mount](#boot-mount)). After the backup, run `zeniba_storage.format_private("ERASE PRIVATE")`, copy `/zeniba-net.json` and `/zeniba-ca.der` back, and run the [P06 fixture](paced-transfer-fixture.md) as for P08.
2. At the REPL: `import zeniba_s02; zeniba_s02.main()`. It fetches the fixture's manifest, starts the paced download, then saves a settings file 50 times on `/` with core 1 allocating and collecting and a frame presented between steps. Every line starts with `S02`; the last is `RESULT`. `PASS` needs every save read back, no verify error, at least one frame per save, core 1 progressing and collecting through the saves, and a download that matched the manifest's size and SHA-256 and overlapped at least one save. Without provisioning the result is `INCOMPLETE`.
3. Record `FLASH` (service counters, `stall_max_us`, `park_max_us`, `stack_peak_bytes`), `LOAD` (core 1's longest loop gap, frames, `frame_us_max`, downloaded bytes) and `RESULT`.
4. Copy a file to the public volume in USB disk mode and back, and check that the host sees 12 MiB.

## Derived budgets and open hardware questions

| Quantity | Status | Value or plan |
| --- | --- | --- |
| Partition sizes and firmware headroom | Derived from linked artifacts | Table above; 575 KiB of firmware headroom |
| UF2 placement of this and earlier images | Checked on artifacts | Build and audit |
| Static SRAM and flash cost | Measured on the linked image | +8,388 B SRAM, +12,184 B flash |
| SRAM service stack depth | Instrumented, not measured | `stack_peak_bytes` from the bench; the stack is 2 KiB; the masked section's own frames, including two 192-byte DMA snapshots, use about 700 B before the SDK and ROM calls |
| Stall per unit | Model only | One erase or one 256-byte program plus restore. The flash part is unidentified ([runtime study](runtime-storage.md)); boot2 is `w25q080`, so assume a Winbond-class part until measured, whose datasheets give roughly 45 ms typical and 400 ms worst for a 4 KiB erase and under 1 ms typical, 3 ms worst for a page program. Measure on the bench. |
| Collection timeout against a long erase | Open | Any erase over 250 ms would make a concurrent collection give up. Compare `stall_max_us` with 250 ms on the bench. |
| Radio service gap and display stretch during a save | Open | `core1_gap_max_us`, `frame_us_max` and the P08 radio gap instrumentation during the bench |
| PSRAM integrity across flash operations | Model plus SDK evidence | The SDK cleans the XIP cache before and restores CS1 through `psram_reinitialize()`'s callback; the service checks the registers. Verify with the bench's read-back under core 1 allocation. |
| Lockout victim frame on a PSRAM stack | Reasoned from the linked handler and the SDK clean | Covered by the bench with core 1 allocating |
| Electrical behaviour (brown-out during erase, power loss mid-sector) | Open | Not modelled. littlefs tolerates a lost sector by design; FAT does not, and S03 handles corrupt public media. |

## Limitations

- The service writes one sector or page per masked section, so a 4 KiB `zf_write` takes 17 parks. That bounds latency, not throughput; USB disk mode with guests and radio stopped could batch later if S05 measures a need.
- Callers see `ZF_EBUSY` if the other core keeps interrupts masked for more than 500 ms. littlefs turns that into `EIO` for the write and keeps the previous state; the caller must retry.
- No wear accounting beyond littlefs's own; FAT has none.
- Clients are registered for the life of the boot; there is no unregister.
- The rp2 port changes are a patch against the pinned MicroPython fork. A new fork revision needs the patch refreshed; the image build fails if it no longer applies.
