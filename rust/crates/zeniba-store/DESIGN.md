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

A change is a job that the owner of the service steps, one unit at a time. Between sectors the service holds nothing of the job, so another job may run there. Inside a sector the buffer holds the job's sector. Each staging has a number that the service and the job both keep. A write or program job that finds another number in the middle of a sector fails with `Busy` before any hardware access, and its sector has to be written again. A job that is dropped between two units leaves its sector erased or partly written, as a power cut would. A filesystem must run a job to its end.

A write has no journal. Power lost between erase and program leaves the sector erased or partly written.

### DMA

The DMA master may not write the DMA registers. So while both cores are held, only a channel's own transfers and chains change a channel. A channel that is disabled, or idle, cannot move. A busy one is refused if the addresses it can still reach include the flash, the PSRAM, the QMI and its pads, or the DMA registers.

V1 also follows chains and counts the runs they can give a channel. No driver of this image chains, so a channel that names another one in `CHAIN_TO` is refused. A driver that needs a chain has to bring V1's rule with it.

### What V1 has and this does not

| V1 | Here |
| --- | --- |
| Count of runs over chain graphs, and the fuzz of its register model | Chains are refused. The span of one run has table tests |
| Statistics lock and its two-core tests | One owner changes the counters, on one core |
| Service lock with a timeout | The board puts the service behind a lock that a task awaits |
| Writes from core 1 and from the MicroPython heap | Tasks on core 0 write. Sources in PSRAM are staged as before |
| SRAM service stack and stack trampoline | All stacks lie in SRAM |
| QMI snapshot tests | The restore is in the board's port and needs the chip |
| littlefs, boot mount and USB disk mode cases | RS25 and RS28 |

### Simulated flash

`flash::sim` (tests, or the `test-support` feature) is a `Port` over cells that the caller owns: erase sets bits, program clears them, a stuck cell, a power cut at any byte, a second core and DMA channels. RS25 uses it for the filesystems. A cut leaves the bytes before it changed and the rest as they were. With `tear(seed)` the cut unit leaves arbitrary bits: any value in the rest of an erased sector, any mix of old and new bits in a programmed page. It counts units that are not aligned.

# Volumes

`device` is a blocking block device over one partition of the flash service. `private` is V1's littlefs on the private partition. `public` is the FAT on the public partition.

## Who may call a filesystem, from where

- Only thread code on core 0 changes a volume, never an interrupt executor, an interrupt handler or core 1. The flash service refuses a change from elsewhere with `Error::Context`.
- One task owns a volume and all calls go through it (`&mut self`). RS80 gives the volumes to one task on core 0's thread executor and other code asks it. `Public` is not `Send`, so it cannot move to another executor once that task has it.
- A call blocks the thread executor until it is done. It beats the watchdog after each unit of a change and after each 64 KB read, so a walk that never ended would not be caught by the watchdog; the walks are bounded. Interrupts are on between two units of a change, so interrupt executors and drivers go on. A unit lasts up to 400 ms.
- A blocking change takes the service's lock with a try and answers `Error::Busy` if it is held. Only a task of the same executor can hold it across a yield, and that task could not go on while the caller waited.
- A read takes no lock. During a unit nothing runs that could ask.

## Memory

littlefs takes memory only from its caller. `zeniba-lfs` builds the copied `littlefs-rust-core` without its `alloc` feature, so nothing calls an allocator. A `Memory` in a static holds the caches, the lookahead buffer and the littlefs state, and one file or folder is open at a time, inside one call. A call cannot run out of memory, and littlefs needs no pool and no global allocator. The safe `littlefs-rust` crate needs `alloc` and is not used.

`zeniba-lfs` is a crate of its own because the interface of the core is C's, with raw pointers and `extern "C"` callbacks, and `zeniba-store` forbids `unsafe`.

## The private volume

The geometry is V1's: 254 blocks of 4 KB, read size 32, program size 256, cache 1,024 bytes, lookahead 32 bytes, `block_cycles` 100, names of 255 bytes, disk version 2.1. The 8 KB after it are not part of the partition and no call can name them.

The mount policy is that of docs/storage.md. A volume that mounts and lists its root is used. Otherwise the partition is formatted only if all of it reads as `0xFF`. In every other case nothing is written and the state says why. As in V1, a power cut during that first format can leave a partition that neither mounts nor is blank. It stays so until someone formats it on purpose, which this image cannot yet (RS60).

The interface reaches only below `/rust`, which is made at the first change. V1 keeps a file's modification time in a littlefs attribute, which this interface does not write: a file that it rewrites keeps the old `mtime`, and a new file has none.

littlefs can repair its own lists after a power cut at the first change, also outside `/rust`, as V1 does.

Replacing a file is atomic: the old content stays until the close commits the new one. A file that did not exist can be left empty, by a power cut or by a write that fails, for example with `NoSpace`. A caller that needs "absent or whole" writes another name and renames (RS81).

## Damage and panics

The image is built with `panic = "abort"`, and a panic restarts the badge. littlefs is a translation of `lfs.c`, so the CRC of each commit refuses random damage as it does in V1. What content of a volume could reach in the copy, and what stops it:

| In the copy | Stopped by |
| --- | --- |
| 27 `panic!` of loop bounds | Changed to return `LFS_ERR_CORRUPT` (`PATCHES.md`) |
| `lfs_assert!`, a `debug_assert!` upstream | Changed to do nothing, as V1's build. The range check of `lfs_bd_read` is not an assertion and stays, and the device checks every block, offset and length |
| Arithmetic on sizes and offsets from the volume | Wraps in every profile, as in C. A wrapped offset fails the checks of `lfs_bd_read` or of the device |
| Indexing of `dir.pair`, `revs`, `tail` | Indexes are 0 or 1 by construction |
| Indexing of the traverse stack (depth 2) | Only `FROM` tags in memory push. A `FROM` tag read from the volume ends the log of its block (`PATCHES.md`) |
| `expect("cfg")` and `unwrap()` on the configuration | Set by mount before any read of the volume |
| `try_into().unwrap()` of 4 bytes of an 8 byte array | Cannot fail |
| `% block_count`, `% alignment` | Constants of the configuration, never 0 |

Loops over chains of the volume end: littlefs detects cycles in the list of folder blocks, the bounds cover the other chains, `lfs_dir_read` is limited to 65,536 entries of one folder, and a CTZ file longer than the volume is refused by the bound of `lfs_ctz_traverse`.

What is not covered: a volume made on purpose, with valid checksums, can reach the same code as in `lfs.c`, whose assertions V1 also turns off. The plan asks for fuzzing of `littlefs-rust` behind our interface, and that waits for the test stage.

## The FAT crate

`public` uses the embedded driver of `hadris-fat` 3.0.0 (git revision `89f7d88`, MIT). The other candidate was `rust-fatfs` (`38b3a79`, MIT).

| | `hadris-fat` embedded | `rust-fatfs` |
| --- | --- | --- |
| Memory | No allocator, one 512 byte block and the caller's device | Works without an allocator |
| Order of writes | Stated: clusters marked before they are referenced and freed after, long names before their entry, a rename writes the new entry before it removes anything | None stated |
| Damaged volume | Chains checked for loops and range, directories bounded at 65,536 entries, fuzz targets upstream | `panic!` and `unwrap` that volume content can reach |
| Age | New, little use | Old and widely used |

It is the larger dependency: with its `hadris-*` crates about 19,000 lines, and `uuid`, `ref-cast` and `bytemuck` come with it. Its age is the main risk. No patch was needed, so it is a git dependency and not a copy.

## The public volume

The states and the mount policy are those of docs/volumes.md. `mounted`, `unreadable` (three attempts), `corrupt` with a reason, `released` and `unmounted`. A mount only reads. The root is listed and checked, then a missing name is looked up. Two names of the root are compared by a hash first, for up to 512 earlier names, which is the whole root of a volume that V1 or this code formatted. A FAT32 root with more names is compared only with its first 512.

No driver handle outlives a call. `session` mounts the driver, runs the caller's operations and writes everything back, so there is nothing to keep consistent between calls and nothing for `release` to close. Two files can be open inside a session. The memory is one sector of 4 KB and 2 KB of name hashes. The driver is on the stack for the time of a session.

The image mounts the volume and does nothing else. `rust-apps/` and `shared/` are made by `make_layout`, and a format is made by `format`, only when a caller asks.

### Names

In a session names are compared without case, with `fold_unicode` of the driver, so `café` and `CAFÉ` are one name as with V1's `ff_wtoupper`. The two tables are of different ages and can differ for rare letters. The table of the driver is Rust's own, from `core`. The check of the root at a mount folds ASCII only, so that it refuses nothing that V1 accepts. `list` gives the UTF-16 units as the volume stores them, decoded from code page 437 for a short name. The other calls take `&str`, so a name with a lone surrogate can be listed but not opened.

### What mounts

As FatFs finds it: the FAT boot sector in sector 0, or else in the first of the four partitions of a table there that holds one. Sectors must be 4 KB. A volume whose FAT type by cluster count is not the one its layout says is refused. A format writes a volume without a table.

A write that fails stops every later write of the session, and the session answers its error. The driver goes on after an error and would recover by freeing clusters, resting on writes that did not happen.

### Order of writes

The device holds one sector and writes it when a write goes to another one, or at the end of a session. The flash therefore goes through states that the driver passed through, in its order, and changes to the same sector cost one erase. The driver's flushes add nothing to that and do nothing.

`replace` empties a file and rewrites it in place, as V1's programs do with `open(path, "w")`. It is not atomic. The table is what a cut leaves, in this image and in V1, which reads the same volume:

| Cut after the sector write that holds | What both see |
| --- | --- |
| nothing yet | The old content |
| the entry with size 0 and no cluster | An empty file. The old clusters are marked used and referred to by nothing |
| the freed and the newly taken FAT entries | An empty file, and at worst clusters that nothing refers to |
| the first cluster in the entry, then data | An empty file that owns a chain. The next `replace` writes into that chain |
| the size | The new content |

The size is written last, so no part of the new content shows. The next `replace` after any of these cuts frees only what the entry of this file holds. A write that fails, for example with `NoSpace`, also leaves the file empty, and a new file that could not be written stays, empty.

`rename` onto a file removes that file first, as V1 does, so there are never two entries of one name:

| Cut after the sector write that holds | What both see |
| --- | --- |
| nothing yet | Both files |
| the removal | The source under its old name, the target gone |
| the new entry | The source under both names, on one chain |
| the removal of the old entry | The source under its new name |

A `rename` to a free name has no first two rows and, as in V1, passes through a state with two names on one chain.

The third state is that of V1's rename too, when the two entries lie in different sectors. Removing either name then frees the chain of both. In one sector the last two rows are one write. A change of case alone passes through two names that differ only in case, as in V1, and in the root that mounts as `corrupt` in both.

A rewritten sector is erased first, and a FAT volume has no journal. A cut inside one sector write can lose that sector of the folder or of the FAT, with other files' entries in it. V1 writes its FAT the same way. That the calls here lose no more than V1 at a like cut is reasoned from the order of writes, the two tables above show where a cut leaves something behind, and nothing has measured it.

A format zeroes the boot sector first and writes the new one last, so an interrupted format does not mount.

### Damage and panics

Our code has no `unwrap`, `expect`, `panic!` or unchecked index on volume content. The one `panic!` is evaluated by the compiler. In the `hadris` crates, reading the sources of the paths used:

| In the crates | Stopped by |
| --- | --- |
| `panic!` in two constants, `assert!` on the number of file slots and on the size of the driver | Evaluated by the compiler |
| `unwrap` in the tree writer | Needs `alloc`, which is off |
| Sector size, cluster size, number of FATs, root size of the boot sector: divisors and shifts | `parse_boot` refuses other values before anything uses them |
| Cluster numbers from the FAT and from entries | `check_cluster` and `cluster_at` answer `Corrupt` outside the volume |
| Loops in a cluster chain | `ChainGuard` in every walk |
| Loops and length of a directory | The same, and at most 65,536 entries |
| `..` entries that lead in a circle | A depth of 1,024 |
| A volume larger than the partition | Refused at the mount, and the device checks every block |
| Slices of names and entries | Lengths are bounded by the assembler of long names and by the fixed sizes of an entry |

This is from reading, not from fuzzing, and not every arithmetic operation was followed. The release profile does not check overflow, so what remains can give wrong offsets, which the device refuses, or a slice out of bounds, which would restart the badge. The crates' fuzzing upstream and ours in the test stage are what covers this.
