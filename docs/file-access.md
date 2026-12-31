# File access from two cores

The shell and the foreground app run on core 0, a worker on core 1. Both read and write the same volumes: `/system` (FAT, with the apps) and `/` (littlefs, with the settings). FatFs and littlefs are not made for two cores at once, and MicroPython's file system layer has no lock of its own.

## The fault

Until 26 December 2026 the cores shared these things without a lock:

| Shared | Where | What a second core does to the first |
| --- | --- | --- |
| The arguments of a block read or write | `extmod/vfs_blockdev.c` | The first core reads the block that the second one asked for, or into its buffer |
| The one sector window | `lib/oofatfs/ff.c` (`fs->win`) | A directory or the file table is read from the wrong sector. A write can put it in the wrong place. |
| The long name buffer | `lib/oofatfs/ff.c` (`fs->lfnbuf`) | FatFs keeps a pointer to a buffer on the caller's stack. One core reads and writes a name in the other core's stack. |
| The path of a relative name on littlefs | `extmod/vfs_lfsx.c` (`cur_dir`) | The first core opens, changes or removes the file that the second one named. No error. |
| The current volume and the mount table | `extmod/vfs.c` | `os.getcwd()` reads through a pointer that is no longer one. Two mounts at once lose an entry or follow a wrong pointer. |

**So the fault can corrupt memory, and not only fail a load. It can also lose data without an error.** A plain name such as `open("notes.txt", "w")` is a relative name on `/`, also without any `os.chdir()`. A write on one core could go into the file that the other core opened for reading.

The loader and the network service shared a lock. The shell's own file access and an app's `open()` did not take it.

It was seen in the emulator: HOME while a worker loads makes the launcher read the packages. The worker then failed with a random `OSError`, `ImportError` or `AttributeError`. A build with counters showed the first three rows of the table in the runs that failed. The other two were found by review, in the source and on MicroPython's unix port.

| Image | State |
| --- | --- |
| `tufty2350-netnative`, `-netnative-full` and their two test images | Fixed by the lock and the patch below |
| `tufty2350-ctf` | Fixed in the same way since 31 December 2026. The build for 40C3 (UF2 `42460fca…`) has the fault. |
| `tufty2350-v1-candidate` and the experiments below it | Open. V1 also loads a worker on core 1. Nobody has looked for a failure there. |

## The lock

[`zeniba_fs_guard.c`](../firmware/runtime/zeniba_fs_guard.c) puts one recursive lock around every call into FatFs and littlefs. The linker does it by name (`--wrap`). [`fs-shared-path.patch`](../experiment/netnative/patches/fs-shared-path.patch) changes MicroPython for [what the cores share above these calls](#above-the-lock).

- **Order:** the loader's files lock, then this lock, then the [flash service](storage.md#calling-rules-for-s03-s05-and-later-tasks).
- **One lock for all volumes.** A long call on `/` also delays `/system`.
- **Core 0** also locks MicroPython's scheduler during a call. A Timer, pin or `micropython.schedule` callback runs after the call, and so does the VM abort of a [held HOME](launcher.md).
- **Not for interrupt handlers.** A `hard=True` handler could use files before and can still do so, but it may now wait for the other core. While a handler on core 0 waits, core 0 cannot be parked, so a flash write of core 1 can fail with a busy error.
- **Not with interrupts disabled.** Such a call does not wait. It raises `OSError(EBUSY)`, see [below](#with-interrupts-disabled).
- **The USB console and Ctrl-C wait** for the end of a call on core 0, because TinyUSB's task is a scheduled callback. One large write is one call and can erase many sectors.

### When the holder does not come back

| Case | What happens |
| --- | --- |
| A call raises, because a block device in Python raised | The exception unwinds the C stack and releases the lock on its way |
| A worker is stopped, on the Processes page or by Sleep, USB disk mode or a format of the app volume, in the native and CTF images also of the settings volume | The stop is asked for and the callback ends by itself. `KeyboardInterrupt` for a worker that ignores it arrives at a bytecode, never inside FatFs or littlefs. |
| HOME is held in an app that is inside a call | The interrupt and the abort wait for the end of the call |
| Soft reset | Core 1 is asked to leave first. If it does not within 2 s, the whole chip reboots. Core 1 is never reset alone, so the lock cannot stay with a dead core. |
| Rust panic, watchdog reboot | The chip starts again and the lock is new. The panic handler uses no files. |
| An app's own block device in Python never returns | On its own core, HOME held for 2 s ends an app. If a worker has the lock, the shell waits for it. No timer ends that wait: the watchdog runs only during a network shutdown. HOME held for 10 s and released reboots the badge, also from the shell, because a wait of core 0 counts as a stuck call. |
| An app's own block device in Python imports a module or calls `_zeniba.read()` | It takes the files lock under this lock, the wrong way round. If the other core loads a module at that moment, each core waits for the other. HOME held for 10 s and released reboots the badge. The badge's own volumes never do this. |

The flash service itself gives up after 2 s and returns an error, so a call on the badge's own volumes always ends.

### Flash writes

A write parks the other core for each sector. A core that waits for this lock has its interrupts enabled, so it can be parked, and it can stop for a garbage collection. The service takes no lock of the file systems. The network stack and the timers run in interrupts and go on during a wait. They use no files. The network service runs its steps from the shell's loop, so they wait like the shell does.

### What one call covers

One call is atomic, a sequence of calls is not:

- A file position and a directory position are in the caller's own object. Another core's call between two reads changes neither, and FatFs loads its sector again.
- The long name buffer is set at the start of each call and not used after it.
- A listing (`os.ilistdir`) shows changes that the other core makes while it runs.
- `os.rename()` onto an existing file on FAT is several calls. The other core can find the file missing in between.
- Unmounting or formatting a volume that the other core uses is not made safe by the lock. The shell stops the apps first, see [below](#files-that-a-stopped-app-left-open).

### With interrupts disabled

`machine.disable_irq()` also takes the port's atomic mutex, which both cores use. If core 1 waited for the lock like that while core 0 is in a file call, a USB or timer interrupt on core 0 could wait for that mutex in its handler. Neither core would go on, and only RESET would help. The same holds with the cores exchanged.

So a call that would have to wait with interrupts disabled raises `OSError` 16 (`EBUSY`), and the library has done nothing. A call that gets the lock at once works. An operation of several calls can stop after its first ones:

| Operation | After EBUSY |
| --- | --- |
| `open()`, `read()`, `write()`, `seek()`, `flush()`, `stat()`, `listdir()`, `mkdir()`, `chdir()`, `import` | The files have not changed. `open(..., "a")` on FAT may have made an empty file. On littlefs, `write()` sets the modification time in the file object before it asks for the lock. If the file has other data that is not saved yet, the next `flush()` or `close()` saves that later time with it. |
| `read()` of a whole file, `print()` to a file | A part may be done, and the file position has moved. Seek before a second try. |
| `readline()`, `readlines()`, `for line in file` | They read byte by byte. The part of the line that was read is lost, and the file position has moved. Note the position with `tell()` before, and seek back to it. |
| `rename()` onto an existing file on FAT | The old destination may be gone. The source is still there, and a second `rename()` works. |
| `os.sync()`, `mkfs()` | A part may be done. Repeat it. |

An exception, and not an error code, because much of the code above ignores a code: MicroPython's import takes a read error for the end of the file and would run half a module, a FAT listing would end early, a littlefs listing would show an entry that is not there, FAT's `seek()` would report success, and PicoVector would draw a part of an image. Only `lfs2_file_opencfg` returns a code (`-EBUSY`, the same `OSError` for the app). MicroPython then marks the new file object as closed. A new object of the other opens is still empty, and its finaliser does nothing.

**Open: these calls wait also with interrupts disabled**, and can still hang as above:

| Call | Why it cannot give up |
| --- | --- |
| `lfs2_file_close`, `lfs2_dir_close` | littlefs keeps a pointer to the object. The finaliser of a file or listing would lose its error, and the memory would be used again. |
| `f_close` | FatFs leaves the file open if it cannot save the last data, so an app could call `close()` again. The finaliser of a forgotten file cannot: its error goes nowhere, the memory is used again, and the data is lost. |
| `lfs2_unmount` | The volume is out of the mount table already. |
| `lfs2_mount` | `vfs.mount()` takes an error here for another file system and tries FAT. With `mkfs=True` it would format the volume. |
| `lfs2_file_tell` | It is the second half of a `seek()` that has moved the position. |

The loader's files lock, which an import from a package takes first, also waits.

**The best rule is still no file access with interrupts disabled**: read before, or after. `EBUSY` alone does not prevent the hang. An exception, this one or any other, skips a plain `machine.enable_irq()` further down. The core then goes on with interrupts disabled, and with the atomic mutex if a worker or thread runs, and the other core stops at its next use of the mutex. So always enable them in a `finally`:

```python
state = machine.disable_irq()
try:
    ...
finally:
    machine.enable_irq(state)
```

The check is only for disabled interrupts, not for a `hard=True` handler. A handler that waits today gets the lock in the end.

### Above the lock

MicroPython's file system layer keeps state of its own above the calls that the lock covers. This is all of it, from `vfs.c`, `vfs_lfsx.c`, `vfs_lfsx_file.c`, `vfs_fat.c`, `vfs_fat_file.c` and `vfs_blockdev.c`.

| Shared | Answer |
| --- | --- |
| littlefs: the path of a relative name (`make_path()`) | **Closed.** Each operation gets its own copy. It is garbage afterwards, as long as the path. |
| littlefs: the current directory (`cur_dir`), read by `getcwd()`, `ilistdir()` and every relative name | **Closed.** `chdir()` builds a new string and puts it in place with one store. A reader has the old directory or the new one, never a mix. `rename()` reads it once for both names. |
| littlefs: a file object whose open ran out of memory for the path | **Closed.** The collector closed a file that had never opened. The path now comes before the object. Not a matter of two cores, found on the way. |
| FAT: relative names and the current directory | Closed by the lock. FatFs does both inside the call, and `f_rename` both names in one call. |
| The current volume (`vfs_cur`) | **Closed** for memory: a name lookup and `getcwd()` load it once. |
| The mount table | **Closed** for memory: `mount()` and `umount()` change it in an atomic section. A reader on the other core follows the old list or the new one. |
| One current directory for the whole badge | **Open, by design of MicroPython.** An `os.chdir()` in the app also moves the worker's relative names. Use absolute paths. Of two `chdir()` at once the last one counts. |
| Unmounting a volume in use | **Open.** A core that looked the volume up before the `umount()` still uses it. The shell stops the apps before it unmounts or formats `/system`, and in the native and CTF images before it formats `/` too. |
| One file or listing object used by both cores | **Open.** Each library call is locked. The checks around it are not: if one core closes a littlefs file while the other reads it, the read can go through a null pointer or a closed file. Give each core its own object. |
| `stat()` on littlefs, `remove()`, `rename()` and `rmdir()` on FAT, `seek()` | **Open, no memory at risk.** Each is several library calls. The other core can change the file in between, so the time can be another file's, or the second step fails with an error. `remove()` on FAT can delete the wrong thing: it looks whether the name is a file, and if the other core then puts an empty directory in its place, that directory is removed. |
| A block device's arguments (`vfs_blockdev.c`) | Closed by the lock, which every read, write and control call of a mounted volume holds. |
| A block device that `vfs.mount()` probes for its file system | Closed for the arguments, which are on the caller's stack. The probe itself runs without the lock, so a device in Python that is also mounted can be called by both cores. |
| Mounting one volume object a second time with `readonly=True` | **Open.** It takes the write method away without the lock, while the other core may be about to call it. Only a [format](#files-that-a-stopped-app-left-open) in the native and CTF images does this, after both apps have stopped. |

A lock around the whole operation would also have closed the relative names. It would have needed a change in each of the ten operations and a new entry into the lock from MicroPython's sources, and `getcwd()` would wait for a flash write. The copy needs neither.

### Files that a stopped app left open

Stopping an app does not close its files. The garbage collector closes them at some later moment, or a soft reset does, such as the one before `mpremote exec`. If a format came in between, that late close wrote the file's last data and its directory entry into the new volume, at places that belonged to the old one. Found in the source on 26 December 2026, and then seen in the emulator on the image without the fix: a worker had a file open in `/system/apps`, the app volume was formatted, four new files were written there from the prompt, and a soft reset followed. One of the four then had the old file's length and another new file's data, and `fsck.fat` found a lost cluster. With the fix the same steps end with an `OSError` on the console, and the volume is byte for byte that of a run whose worker opened no file. No badge has run this.

| Format in recovery | The fault | How to reach it |
| --- | --- | --- |
| **Format the app volume** | It stopped the apps, but did not close their files | With the buttons: an app or worker has data in a file on `/system` that it has not saved, and runs or is held while the wearer formats |
| **Format settings volume** | It did not even stop the apps | Only with a developer's console. Recovery offers this format only while `/` counts as unmounted, and then an app has no file there. The exception is a format that Ctrl-C interrupted after its mount. |

| Image | State |
| --- | --- |
| `tufty2350-netnative`, `-netnative-full` and their two test images | **Both closed** by [`format-stops-apps.patch`](../experiment/netnative/patches/format-stops-apps.patch) and [`readonly-erase.patch`](../experiment/netnative/patches/readonly-erase.patch) |
| `tufty2350-ctf` | **Both closed** by the same patches since 31 December 2026. In the build for 40C3 both are open. |
| `tufty2350-v1-candidate` | **Both open.** |

Both formats now do the same: stop both apps, or refuse and erase nothing. Then close what they left open (`Shell.drop_files()`). Then format. The second step is two things:

1. **A garbage collection, and one pass of the dispatcher.** The collection itself closes nothing. It puts up to 32 unreachable files in a queue, and the pass closes all of them. An error in one close is printed, and the others still run.
2. **The old volume object becomes read-only.** The collector takes everything that looks like a pointer for one, also in the unused part of core 1's stack. **In the emulator the worker's file survived two collections in every run**, because an old word on that stack still pointed to its timer callback. So for a worker this second step is the one that protects the volume. More than 32 files also need a second collection. A late close of such a file now gets an error in place of a write or an erase. The same holds for an app's own `machine.Timer` that still writes to its old file.

MicroPython's read-only state stops writes only, and littlefs erases through another call. On the unix port that lost data: the settings format was interrupted after its mount, one small file on `/` was written 14 times, and a file with unsaved data stayed open. After the second format, a new file was saved. The late close then failed with an error, but only after it had erased one sector, and the new file was gone. `readonly-erase.patch` makes a read-only volume refuse an erase as well. Only littlefs asks a block device to erase. FAT never does, and `mkfs()` and a mount make a new volume object, which can write. An ordinary read-only littlefs mount refused every write before, but could still lose a sector to an erase, and no longer does.

**What is left:** Ctrl-C at the console between the read-only step and the unmount ends the format before it erases anything. The old volume then stays mounted and read-only. For the app volume that lasts until a reset, and its state still says "mounted". For the settings volume the state can say "unmounted" when an earlier format was interrupted too. Recovery then offers the settings format again, and a completed one makes `/` writable without a reset.

### Open finding: a stopped app's file, when the app starts again or its package is deleted

**Open in every image. Accepted on 26 December 2026 as a known limit of the release candidate; the fix comes after it.** The fix above covers the two formats only. After any other stop the file of the old instance stays open on a volume that stays in use, and its late close writes the old data and the old directory entry over whatever is there by then. No error is raised. It needs a file with any change that is not flushed when the app is stopped. **Opening a file for writing already counts as one:** in host tests on FAT and littlefs, the late close after `open(path, "w")` without a write emptied the newly saved file. `"a"` without a write brought the old content back on littlefs. `open()` followed by `flush()` was safe.

A normal stop and Sleep let the running callback finish, so `with` has closed the file by then. `KeyboardInterrupt` and `SystemExit` close it too. The forced stop by holding HOME for 4 s runs no Python, but the soft reset after it closes the file before the app starts again, so it cannot overwrite a later save.

**The app starts again.** Seen in the emulator with `tufty2350-netnative`, using the buttons only:

1. A worker has `/system/note.txt` open with 2,910 bytes that it has not saved.
2. The wearer selects **Sleep** and wakes the badge, or stops the worker in **Processes** and starts it again.
3. The new instance opens the same file, writes 9,000 bytes and closes it.
4. The new instance calls `gc.collect()`. The file then has 2,910 bytes with the old content, and `fsck.fat` finds three lost clusters.

It happened in all ten runs that got as far as the new save: with the file in a module global, in a local of the running function and in a reference cycle, and with and without a timer. The first collection after the save was enough each time. While nothing new runs, an old word on core 1's stack can keep the file open. The new instance uses that stack again, and the file is then found.

**The package is deleted.** Found by reading the source, not tried:

1. An app or worker opens a file in its own package folder on `/system` and writes data that it does not save.
2. The wearer deletes that package in **Files**. The shell stops the app and removes the folder (`delete_package()` in `zeniba_files.py`). It does not close the file. FatFs keeps no list of open files, so nothing refuses the delete.
3. Something else saves a new file, which can get the same clusters and the same place in a directory.
4. The old file closes late, by a garbage collection or a soft reset. The new file can then have a wrong length or another file's data, as after the format above.

The volume cannot become read-only here, and a collection right after the stop does not reliably find a worker's file. Until this is fixed:

- In an app, follow the [rule for saving files](author-guide.md#saving-files).
- After deleting the package of a running app that keeps a file open, press RESET before anything new is saved. A soft reset closes the old file and is not enough.

**Planned fix, not designed in detail or tried:** each file object remembers the instance that opened it, and a close, flush or write by a file whose instance is gone writes nothing. That covers stop and start, Sleep, the package delete and both formats, by a first estimate in about 40 lines of C across FAT, littlefs and the runtime. Risks:

- Today a late close can also save data, as after `open(p, "w").write(x)` without a close. With the fix that data is lost if the app stops first.
- Files that system code or an app's own `machine.Timer` opens carry no instance, so they need a rule of their own.
- A soft reset closes every file while the instances end, so the order there decides what is still saved.

## Checks

| Check | What it shows |
| --- | --- |
| `netnative-fs-guard-tests` | The lock itself on MicroPython's unix port with two real threads: every call that reaches the block device holds it, one core at a time, exceptions, callbacks and aborts. Then the closed rows of [the table above](#above-the-lock): core 1 makes another name while core 0 waits with its own, for every operation. Also calls with interrupts disabled. The test decides when the other core comes in, at each allocation, at the atomic section or while core 0 waits for the lock, so the result does not depend on the speed of the machine. A race between two instructions, with none of these places between them, is covered only by chance, by one short loop of `getcwd()` against `chdir()`. 25 planted faults must be found, three of them the source without the patch. Automatic collection is off except in one case, where both cores make garbage and collect. The unix port stops the other thread in another way than the badge does, so the badge's own collector is covered by reasoning only. |
| `tufty2350-netnative` | [`fs_guard.py`](../experiment/netnative/fs_guard.py) reads the linked image. No code and no pointer reaches a function of `ff.c`, `lfs2.c` or the disk layer past the lock. An instruction that has the bytes of such a pointer by chance is named in the result and does not fail. A planted call and three planted pointers must fail, and so must V1. |
| `tufty2350-ctf` | The same program reads the linked CTF image. |
| `tufty2350-sim-smoke-netnative` | HOME while the worker loads, in the emulator, at a PSRAM delay of 20. **The image without the lock passed at 20 as well**, so this run shows that the lock does no harm, not that it helps. |

## Before and after

26 December 2026, in the emulator, `tufty2350-netnative` with Citizen and the CTF worker in the boot slots. The times are the emulator's, not a badge's. **No badge has run this.**

HOME at 31 moments between 3.0 and 9.7 s after `worker CTF Controls spawned`, and one run without HOME, at a PSRAM delay of 40. The list of moments had 7.0 s twice, so a full sweep started 33 runs for its 32 settings:

| Image | Runs started | Runs completed | Worker failed | Both cores in FatFs at once | Swapped block arguments |
| --- | --- | --- | --- | --- | --- |
| Without the lock | 33 | 33 | 3: `ImportError at line 20` at 7.0 s in both runs, an exception at line 132 at 7.9 s | not counted | not counted |
| With the lock | 33 | 32 | 0 | not counted | not counted |
| Build with counters, lock off | 33 | 33 | 3: at 7.0 s in both runs, and at 7.75 s | in 14 runs | in 5 runs |
| The same build, lock on | 25 | 25 | 0, both failing moments among them | in none | in none |

The two runs at 7.0 s in a row of the table are repeats of one moment, not two findings. A sweep of 21 completed runs is not in the table: it was meant to have the lock on, but the lock was off by mistake. It failed at the same moments as the row with the lock off, 7.0 and 7.75 s.

The run with the lock that did not complete is one of the two at 7.0 s. They ran at the same time and shared a folder, and one ended with an emulator error, which says nothing about the lock. The other one completed and passed.

The two images are laid out differently, so the same moment of HOME does not hit the same instruction. The build with counters is one image with a switch, and shows the effect of the lock alone. At a delay of 20 the image with the lock also passed HOME at 27 moments between 0 and 6.5 s.

| Virtual time | PSRAM delay 20, before | after | 40, before | after |
| --- | --- | --- | --- | --- |
| Reset to the boot selection | 0.84 s | 0.84 s | 0.88 s | 0.88 s |
| Reset to the worker running, no HOME | 7.12 s | 7.13 s | 12.95 s | 12.95 s |
| Longest HOME to the complete launcher, Citizen on screen | 0.72 s | 0.73 s | 1.61 s | 1.63 s |

The HOME times contain about 0.5 s of the measurement itself. In the build with counters a core waited at most 1.5 ms for the other, and the longest call took 2.6 ms. These runs only read. While a worker writes, a wait can be as long as its call, which includes sector erases.
