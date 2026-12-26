# File access from two cores

The shell and the foreground app run on core 0, a worker on core 1. Both read and write the same volumes: `/system` (FAT, with the apps) and `/` (littlefs, with the settings). FatFs and littlefs are not made for two cores at once, and MicroPython's file system layer has no lock of its own.

## The fault

Until 26 December 2026 the cores shared three things in each volume without a lock:

| Shared | Where | What a second core does to the first |
| --- | --- | --- |
| The arguments of a block read or write | `extmod/vfs_blockdev.c` | The first core reads the block that the second one asked for, or into its buffer |
| The one sector window | `lib/oofatfs/ff.c` (`fs->win`) | A directory or the file table is read from the wrong sector. A write can put it in the wrong place. |
| The long name buffer | `lib/oofatfs/ff.c` (`fs->lfnbuf`) | FatFs keeps a pointer to a buffer on the caller's stack. One core reads and writes a name in the other core's stack. |

**So the fault can corrupt memory, and not only fail a load.** The loader and the network service shared a lock. The shell's own file access and an app's `open()` did not take it.

It was seen in the emulator: HOME while a worker loads makes the launcher read the packages. The worker then failed with a random `OSError`, `ImportError` or `AttributeError`. A build with counters showed all three rows of the table in the runs that failed.

| Image | State |
| --- | --- |
| `tufty2350-netnative`, `-netnative-full` and their two test images | Fixed by the lock below |
| `tufty2350-ctf` | **Open.** It keeps the image that was tested for 40C3. `ctfRuntime` in `experiment/netnative/default.nix` takes the lock out again, and a comment there says how to end that after the event. |
| `tufty2350-v1-candidate` and the experiments below it | Open. V1 also loads a worker on core 1. Nobody has looked for a failure there. |

## The lock

[`zeniba_fs_guard.c`](../firmware/runtime/zeniba_fs_guard.c) puts one recursive lock around every call into FatFs and littlefs. The linker does it by name (`--wrap`), so MicroPython's sources stay as they are.

- **Order:** the loader's files lock, then this lock, then the [flash service](storage.md#calling-rules-for-s03-s05-and-later-tasks).
- **One lock for all volumes.** A long call on `/` also delays `/system`.
- **Core 0** also locks MicroPython's scheduler during a call. A Timer, pin or `micropython.schedule` callback runs after the call, and so does the VM abort of a [held HOME](launcher.md).
- **Not for interrupt handlers.** A `hard=True` handler could use files before and can still do so, but it may now wait for the other core.

### When the holder does not come back

| Case | What happens |
| --- | --- |
| A call raises, because a block device in Python raised | The exception unwinds the C stack and releases the lock on its way |
| A worker is stopped, on the Processes page or by Sleep, USB disk mode or a format of the app volume | The stop is asked for and the callback ends by itself. `KeyboardInterrupt` for a worker that ignores it arrives at a bytecode, never inside FatFs or littlefs. |
| HOME is held in an app that is inside a call | The interrupt and the abort wait for the end of the call |
| Soft reset | Core 1 is asked to leave first. If it does not within 2 s, the whole chip reboots. Core 1 is never reset alone, so the lock cannot stay with a dead core. |
| Rust panic, watchdog reboot | The chip starts again and the lock is new. The panic handler uses no files. |
| An app's own block device in Python never returns | On its own core, HOME held for 2 s ends an app. If a worker has the lock, the shell waits for it. No timer ends that wait: the watchdog runs only during a network shutdown. HOME held for 10 s and released reboots the badge, also from the shell, because a wait of core 0 counts as a stuck call. |

The flash service itself gives up after 2 s and returns an error, so a call on the badge's own volumes always ends.

### Flash writes

A write parks the other core for each sector. A core that waits for this lock has its interrupts enabled, so it can be parked, and it can stop for a garbage collection. The service takes no lock of the file systems. The network stack and the timers run in interrupts and go on during a wait. They use no files. The network service runs its steps from the shell's loop, so they wait like the shell does.

### What one call covers

One call is atomic, a sequence of calls is not:

- A file position and a directory position are in the caller's own object. Another core's call between two reads changes neither, and FatFs loads its sector again.
- The long name buffer is set at the start of each call and not used after it.
- A listing (`os.ilistdir`) shows changes that the other core makes while it runs.
- `os.rename()` onto an existing file on FAT is several calls. The other core can find the file missing in between.
- `os.chdir()` with relative paths on littlefs changes a path that both cores use. The packages and the shell use absolute paths.
- Unmounting or formatting a volume that the other core uses is not made safe by the lock. The shell stops the apps before it unmounts or formats `/system`.

**Open finding, 26 December 2026:** the settings format (**Format settings volume** in recovery) does not stop a running worker first, the app volume's format does (`confirm_key()` in `zeniba_shell.py`). A worker that has a file open on `/` at that moment keeps an object of the old volume. It is not fixed here.

## Checks

| Check | What it shows |
| --- | --- |
| `netnative-fs-guard-tests` | The lock itself on MicroPython's unix port with two real threads: every call that reaches the block device holds it, one core at a time, exceptions, callbacks and aborts. 12 planted faults must be found. |
| `tufty2350-netnative` | [`fs_guard.py`](../experiment/netnative/fs_guard.py) reads the linked image. No code and no pointer reaches a function of `ff.c`, `lfs2.c` or the disk layer past the lock. A planted call and a planted pointer must fail, and so must V1. |
| `tufty2350-sim-smoke-netnative` | HOME while the worker loads, in the emulator, at a PSRAM delay of 20. **The image without the lock passed at 20 as well**, so this run shows that the lock does no harm, not that it helps. |

## Before and after

26 December 2026, in the emulator, `tufty2350-netnative` with Citizen and the CTF worker in the boot slots. The times are the emulator's, not a badge's. **No badge has run this.**

HOME at 31 moments between 3.0 and 9.7 s after `worker CTF Controls spawned`, and one run without HOME, at a PSRAM delay of 40:

| Image | Worker failed | Both cores in FatFs at once | Swapped block arguments |
| --- | --- | --- | --- |
| Without the lock | 2 of 32: `ImportError at line 20` at 7.0 s, an exception at line 132 at 7.9 s | not counted | not counted |
| With the lock | 0 of 32 | not counted | not counted |
| Build with counters, lock off | 2 of 32, at 7.0 and 7.75 s | in 13 runs | in 4 runs |
| The same build, lock on | 0 of 25, both failing moments among them | in none | in none |

The two images are laid out differently, so the same moment of HOME does not hit the same instruction. The build with counters is one image with a switch, and shows the effect of the lock alone. At a delay of 20 the image with the lock also passed HOME at 27 moments between 0 and 6.5 s.

| Virtual time | PSRAM delay 20, before | after | 40, before | after |
| --- | --- | --- | --- | --- |
| Reset to the boot selection | 0.84 s | 0.84 s | 0.88 s | 0.88 s |
| Reset to the worker running, no HOME | 7.12 s | 7.13 s | 12.95 s | 12.95 s |
| Longest HOME to the complete launcher, Citizen on screen | 0.72 s | 0.73 s | 1.61 s | 1.63 s |

The HOME times contain about 0.5 s of the measurement itself. In the build with counters a core waited at most 1.5 ms for the other, and the longest call took 2.6 ms. These runs only read. While a worker writes, a wait can be as long as its call, which includes sector erases.
