# zeniba-store

Volumes and what is stored on them. No hardware access, no `unsafe`, no allocator.

## Flash

`flash` holds the rules of the [flash service](../../../docs/storage.md). The board gives it a `Port` with the chip's side: clock, DMA registers, the other core and the masked section.

### Guarantees

- Every range is checked against its partition before any hardware access. Firmware, recovery and the reserved tail are never written.
- One masked section holds one sector erase or one 256-byte program.
- The source of a sector is copied into the service's buffer before the sector is erased.
- A unit runs only while the DMA rule holds, checked once with interrupts on and again with them masked. The rule writes no register.
- A unit that cannot run within its deadline changes nothing. Earlier units of the job stay complete and read back.
- Each sector is read back. A failure says how many bytes are complete and whether the next sector was touched.
- A unit gives up in 50 ms for clients and DMA and 100 ms for the other core.

### Jobs

A change is a job that the owner of the service steps, one unit at a time. Between sectors the service holds nothing of the job, so another job may run there. Inside a sector it may not: the buffer holds the sector. A job that is dropped between two units leaves its sector erased or partly written, as a power cut would. A filesystem must run a job to its end.

A write has no journal. Power lost between erase and program leaves the sector erased or partly written.

### DMA

The DMA master may not write the DMA registers. So while both cores are held, only a channel's own transfers and chains change a channel. A channel that is disabled, or idle, cannot move. A busy one is refused if the addresses it can still reach include the flash, the PSRAM, the QMI and its pads, or the DMA registers.

V1 also follows chains and counts the runs they can give a channel. No driver of this image chains, so a channel that names another one in `CHAIN_TO` is refused. A driver that needs a chain has to bring V1's rule with it.

### What V1 has and this does not

| V1 | Here |
| --- | --- |
| Count of runs over chain graphs, and the fuzz of its register model | Chains are refused. The span of one run is tested by table |
| Statistics lock and its two-core tests | One owner changes the counters, on one core |
| Service lock with a timeout | The board puts the service behind a lock that a task awaits |
| Writes from core 1 and from the MicroPython heap | Tasks on core 0 write. Sources in PSRAM are staged as before |
| SRAM service stack and stack trampoline | All stacks lie in SRAM |
| QMI snapshot tests | The restore is in the board's port and needs the chip |
| littlefs, boot mount and USB disk mode cases | RS25 and RS28 |

### Simulated flash

`flash::sim` (tests, or the `test-support` feature) is a `Port` over cells that the caller owns: erase sets bits, program clears them, a stuck cell, a power cut at any byte, a second core and DMA channels. RS25 uses it for the filesystems. It models one erase that is cut as bytes done and bytes not done. A real cut can leave any bits.
