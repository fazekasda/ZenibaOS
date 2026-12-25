# Public volume and private defaults (S03)

Task S03 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) makes the [S02 partitions](storage.md#layout) usable. The public FAT volume holds apps, assets and the Wi-Fi file at fixed paths. The private littlefs volume holds the boot selection: a default foreground app and an optional default worker. Both selections are replaced in one atomic commit. A public volume that does not mount sends the wearer to recovery code frozen into the firmware. Formatting it needs an explicit confirmation and leaves the private volume byte-identical.

This page states the behaviour, the interfaces that S04, S05, S06, U01 and U03 build on, the host evidence and what still needs a badge. No badge has run the S03 image. Everything below comes from the linked sources, the pinned MicroPython tree and host fixtures.

## Boot sequence

The S03 image is the S02 image with a new boot path and no C changes. The audit checks this (see [Image audit](#image-audit)).

1. [`_boot_fat.py`](../experiment/volumes/_boot_fat.py) runs first after `mp_init()`, on every power-on and soft reset, with nothing mounted. Before it mounts anything it makes firmware code win over owner files (see [Firmware code is not shadowed](#firmware-code-is-not-shadowed)). It then mounts the private littlefs at `/` through the unchanged S02 [`zeniba_storage.mount_boot()`](storage.md#boot-mount): an erased partition is formatted, and any other volume that fails to mount is left untouched and unmounted. Last, it mounts the public FAT read-write at `/system` through [`zeniba_volumes.mount_boot()`](../experiment/volumes/zeniba_volumes.py). Neither call raises an `Exception`. The public mount runs in a `finally` clause, so an interrupt during the private mount still leaves `/system` covered before it propagates.
2. `boot.py` is P08's (C++ allocation mode).
3. [`main.py`](../experiment/volumes/main.py) checks `zeniba_volumes.needs_recovery()`. If the public volume is unusable it prints the [recovery](#recovery) report and leaves the badge at the REPL; no app runs. Otherwise it loads the boot selection, prints it and runs the P08 lifecycle gate, as the S02 image does, until U01 replaces it with the launcher.

All three files and the modules they import are frozen. The rp2 port runs `boot.py` and `main.py` from the firmware partition even when a volume holds files of those names, because `pyexec_file_if_exists()` prefers a frozen module.

### Firmware code is not shadowed

Running the frozen `main.py` is not enough. Its imports, and those of the recovery and settings modules, go through `sys.path`, which `mp_init()` sets to `["", ".frozen", "/lib"]`. `""` is the current directory `/`, which becomes the private littlefs. So `/zeniba_volumes.py` on the private volume would win over the frozen module. The pinned `py/builtinimport.c` also searches the filesystem before an *extensible* built-in (`MP_REGISTER_EXTENSIBLE_MODULE`: `json`, `os`, `time`, `struct`, `errno`, `io` and 15 others), so `/json.py` would win over the built-in `json`. Built-in modules are not entered in `sys.modules` when imported, so a later `import json` searches again.

`_boot_fat.py` closes both gaps while nothing is mounted, when an import can only find frozen or built-in code:

1. It moves `.frozen` to the front of `sys.path`. Any module the firmware freezes then resolves to the firmware copy, now and after the volumes are mounted.
2. It imports every extensible built-in of the pinned tree and stores each in `sys.modules`, so every later import of those names, by firmware or by an app, finds the built-in. `volumes-boot-tests` greps the pinned `py/`, `extmod/` and `ports/rp2/` for `MP_REGISTER_EXTENSIBLE_MODULE` and fails if `_boot_fat.py` misses one.
3. It imports `zeniba_storage`, `zeniba_volumes`, `zeniba_settings` and `zeniba_recovery` before calling either mount.

Owner files are not touched. An owner module with a name the firmware does not use still imports from `/` as before. Only names the firmware freezes, and the extensible built-ins, are reserved for it. The P05 loader never uses `sys.path` for app instances ([`zeniba_loader.h`](../firmware/runtime/zeniba_loader.h)), so package imports are unaffected.

## Public volume

### Canonical locations

| Constant (`zeniba_volumes`) | Path | Contents | Owner |
| --- | --- | --- | --- |
| `PUBLIC_ROOT` | `/system` | The public FAT, read-write. The same mount point as stock 3.x, so a vendor volume's files keep their paths. | S03 |
| `APPS_DIR` | `/system/apps` | One folder per package | S04 defines packages |
| `ASSETS_DIR` | `/system/assets` | Shared assets | S04 defines loading |
| `WIFI_FILE` | `/system/wifi.json` | The wearer's Wi-Fi configuration, editable over USB | S06 defines its schema and save API ([saved network configuration](network-config.md)) |

The canonical names match with FAT case semantics: the pinned FatFs looks names up case-insensitively, so a volume whose folders are `Apps` and `Assets`, `APPS` and `ASSETS` or any other mix of case already has the layout. The mount finds them by ASCII case folding, keeps their names as stored and writes nothing. `APPS_DIR` reaches the folder whatever its case. Two root entries that differ only in case cannot exist on a FAT volume, so finding them makes the volume `corrupt`.

The boot creates `apps/` and `assets/` when no entry of either name, in any case, exists. It changes nothing else, including a file where a directory is expected: `report()["public_issues"]` names it, and `layout_ok()` is false. Such a volume is still `mounted` and needs no recovery: the Wi-Fi file and owner files are usable, and S04 finds no apps. `main.py` prints the issue and the recovery report says the layout needs attention.

Names are handled as bytes. FatFs stores long names in UTF-16, as hosts write them, and the pinned build returns them in code page 437 (`FF_LFN_UNICODE` 0, code page 437), which is not UTF-8. A host-written `café.txt` comes back as `b"caf\x82.txt"`, and `os.listdir("/system")` raises `UnicodeError` on it. The mount lists the root with `os.ilistdir(b"/system")`, so such names are owner files and are preserved like any other. S03 never writes `WIFI_FILE`. A vendor volume's `main.py`, `secrets.py`, apps and assets stay byte-identical. The boot mounts and lists the volume without writing, and the vendor layout already has both directories.

### Mount policy

`mount_boot()` builds `vfs.VfsFat` over the public partition, mounts it, lists the root as bytes, checks each root entry and looks up each layout entry. If anything fails it unmounts again. Up to `MOUNT_ATTEMPTS` (3) attempts are made for errors that can clear. It never formats.

| Public partition | State | Retried | Flash writes |
| --- | --- | --- | --- |
| A FAT volume that mounts, lists and looks up | `mounted` | | None, unless `apps/` or `assets/` is missing |
| Read errors that clear within three attempts | `mounted`, reason "mounted on attempt n" | Yes | As above |
| Read errors on every attempt (`EIO`, `EBUSY`, `ENOMEM`, `MemoryError`), at the boot sector or in the root directory | `unreadable`, reason "I/O error on 3 attempts" | Yes | None |
| Owner names in code page 437 (`café.txt` from a host) | `mounted` | | None |
| Every byte of the boot sector `0xFF` | `corrupt`, "no FAT volume: the boot sector is erased (0xFF), as on a blank partition" | No | None |
| Boot sector zero, as an interrupted `format_public` leaves it | `corrupt`, "no FAT volume: the boot sector is zero" | No | None |
| Unknown data or an invalid BPB | `corrupt`, "no FAT volume this firmware can read" | No | None |
| Layout folders in any case (`Apps`, `APPS`, `aPpS`) | `mounted`, `layout_ok()` | | None |
| A root entry no FAT implementation writes: a byte below `0x20` or one of `"*/:<>?\|` in its name, two names that differ only in case, or a file larger than the partition | `corrupt`, "invalid root entry…" or "differ only in case" | No | None |

DEL (`0x7f`) is not on that list. The FAT long-name rules allow it and Windows writes it, although FatFs refuses to create such a name itself. A long name containing DEL is an owner file like any other.

Any state other than `mounted` logs one recovery paragraph to the console. It names the state and reason, says that this boot wrote nothing to the volume and that private settings are unaffected, and gives the recovery and format commands. The erased and zero reasons describe the boot sector only; the boot reads nothing else to tell them apart.

The root is checked by lookup as well as by listing. The pinned `extmod/vfs_fat.c` ends a directory listing without an error when `f_readdir` fails, so an unreadable root directory lists as empty. A mount check that trusted the listing would then create `apps/` on top of it. A lookup of a missing name reports the I/O error. S04 must not treat a short listing as proof that a folder is absent. Look a name up with `os.stat` before deciding it is missing.

The root-entry check catches a root directory of random bytes, which FatFs lists without error. Before it, such a root mounted and the boot wrote `apps/` into it.

### Writes never fall through to the private volume

The private volume is mounted at `/`, so with nothing at `/system` a path such as `/system/wifi.json` would resolve into the private littlefs and create a `system` directory there. While the public volume is not mounted (`unreadable`, `corrupt`, `released`, `unmounted`, during a format), `zeniba_volumes` mounts a placeholder at `/system` that fails every file operation with `ENODEV` (19): open, listing, stat, mkdir, remove, rename. Imports from `/system` see a missing module. The fixtures check that nothing reaches flash and that the private volume gains no entry.

The invariant is that `/system` holds the public FAT or the placeholder from before the private volume is mounted until the badge resets:

- **At boot,** `_boot_fat.py` calls `zeniba_volumes.cover()` while nothing is mounted at `/`, so the placeholder is in place before the private mount. A `system` directory an owner left on the private volume is therefore never reachable through `/system`. pyexec runs the frozen boot files with interrupts off (`pyexec_frozen_module(…, false)`), and `boot_context()` makes the public transitions leave them off.
- **In every transition** (`mount_boot`, `retry_public`, `release_public`, `format_public`), everything after entry runs inside `try`/`finally`. The `finally` clause mounts the placeholder unless the FAT this module mounted is in place, before any exception, `KeyboardInterrupt` included, leaves the call. If it finds the state `mounted` with no FAT in place, it sets the state to `unmounted` ("a mount or unmount was interrupted"), so `needs_recovery()` is true. The placeholder is one preallocated object, and mounting it is retried after a collection.
- **A pending interrupt.** An interrupt raised as a transition is called, before its `try` clause, finds `/system` covered as the previous transition or `cover()` left it. One raised at the first statement inside is covered by the `finally` clause.

While a transition runs outside the boot, `micropython.kbd_intr(-1)` makes Ctrl-C an ordinary character, and `kbd_intr(3)` afterwards restores it. In the pinned port, a Ctrl-C byte that arrives over USB CDC (`shared/tinyusb/mp_usbd_cdc.c`) or the UART REPL (`ports/rp2/uart.c`) while the interrupt character is off is put in the stdin buffer as byte `0x03`. It is not raised later as an interrupt. At the friendly REPL prompt it then reads as Ctrl-C and clears the line. A raw-REPL client such as `mpremote` may need to send Ctrl-C again once the call returns. The fixtures inject interrupts at every read and write, at the call's entry and on entering the public mount. A second interrupt arriving inside the `finally` clause itself is the one case this cannot cover.

Callers should still check before writing:

- `public_available()` / `require_public()`: the volume S03 mounted is at `/system` and in state `mounted`. `require_public()` raises `OSError(ENODEV)`.
- `private_available()` / `require_private()`: the S02 state is `mounted` or `formatted` and a `VfsLfs2` is mounted at `/`. With `/` unmounted, a write to `/x` already fails in the VFS. The check turns it into a clear `ENODEV`.

### Formatting

`format_public(CONFIRM)` with `CONFIRM = "ERASE PUBLIC"` erases the public volume and mounts a new empty FAT with `apps/` and `assets/`. Any other argument raises `ValueError` before anything is written. It touches the public partition only. The fixtures compare the private partition and the reserved tail byte for byte and load the saved selection afterwards.

The order makes an interrupted format detectable:

1. Unmount, set state `unmounted` and mount the placeholder.
2. Overwrite the boot sector with zeros. From here the partition does not mount.
3. Run `VfsFat.mkfs` through a wrapper that holds back writes to block 0. The FAT tables and root directory are written in place.
4. Write the new boot sector last, then mount and create the layout directories.

A power cut or refused write before step 4 completes leaves a partition that does not mount. The next boot reports `corrupt` without writing, and `format_public` can run again. A cut inside step 4's directory creation is an ordinary interrupted FAT write and can leave the new volume `corrupt` too. On failure `format_public` raises with the state `corrupt` and the placeholder mounted, and can be called again.

### Release for USB disk mode

`release_public()` unmounts the volume if it is mounted, sets the state `released` and leaves the placeholder at `/system`, so the firmware cannot write while a host owns the partition. It is valid from any state, including a cold boot where `zeniba_volumes.mount_boot()` never ran. Without it, a disk-mode boot that mounted only the private volume would have nothing at `/system`, and firmware writes there would land in private storage. A second call is harmless. `needs_recovery()` is false for `released`. `retry_public()` mounts the volume again. The caller must have stopped every guest and closed every public file first. FAT has no journal, and an open file's unflushed data is lost on unmount.

## Boot selection

[`zeniba_settings`](../experiment/volumes/zeniba_settings.py) stores the selection in the private volume:

| Item | Value |
| --- | --- |
| File | `/zeniba/selection.json`, written through `/zeniba/selection.new` |
| Record | `{"v": 1, "foreground": <name or null>, "worker": <name or null>}`, at most 512 bytes |
| Names | Package folder names under `APPS_DIR`: one path component of 1 to 64 UTF-8 bytes, no `/`, `\`, NUL or control character, not `.` or `..`. `null` means none. A null worker is the "None" boot selector. A null foreground means nothing has been chosen. |
| `load()` | `{"foreground", "worker", "source", "reason"}` with source `saved` or `default`. Never writes, never raises. |
| `save(foreground, worker=None)` | Replaces the record atomically. Raises `ValueError` for a bad name, `OSError(ENODEV)` without the private volume and `OSError` for a failed write. |
| `current()` | The selection last loaded or saved |

`save()` writes the whole record to `selection.new`, closes it and renames it over `selection.json`. In littlefs the rename is one metadata commit that replaces the old file. Power lost at any erase or program before that commit leaves the old record. From the commit on, the new record is in place. Each erase and program is verified by the flash service before it returns (S02), so a save that returns is on flash. A refused unit (`EBUSY` from the service, or `EIO`) makes `save()` raise. The old record still loads on the same mount, and calling `save()` again there succeeds.

`load()` falls back to the defaults, with no foreground and no worker, and gives the reason in these cases:

| Situation | Reason |
| --- | --- |
| Private volume not mounted (legacy, unknown or unreadable, see [S02 boot mount](storage.md#boot-mount)) | "private volume not mounted" |
| No record | "no saved selection" |
| Reads fail three times | "selection unreadable after 3 attempts" |
| More than 512 bytes, not JSON, not an object, version other than 1, bad name | "selection larger than 512 bytes" or "selection malformed: …" |

A transient read failure is retried, up to three reads. `load()` never repairs or rewrites anything: a malformed record stays byte-identical until an explicit `save()`. Whether the named packages exist is for U01 to decide at launch.

## Recovery

[`zeniba_recovery`](../experiment/volumes/zeniba_recovery.py) is frozen into the firmware partition. It never depends on a volume. The audit checks that it is flashed below `0x10200000`, and that the image writes nothing into the public or private partitions, so formatting either volume cannot remove it.

- `lines()` / `show()`: the state of both volumes with reasons and any layout issues. When public is unusable, it also says how to keep its bytes before formatting: in BOOTSEL mode, `picotool save -r 0x10300000 0x10F00000 public.img`. **That command fails as printed**, because `picotool` rejects the file ending `.img`. Use `public.bin` instead. The text in the firmware still has to be corrected.
- `menu(read=input, log=print)`: a console loop. `r` retries the public mount. `p` formats the public volume after the wearer types `ERASE PUBLIC`. `s`, offered only while the private volume is unmounted, formats it after `ERASE PRIVATE`. `q` leaves. Any other answer to a confirmation, including EOF and Ctrl-C at the prompt, cancels and writes nothing. An interrupt during a retry or format leaves the menu with `/system` covered (above).
- `retry()`, `format_public(read, log)`, `format_private(read, log)`: the same steps for U01's screen.

The S03 image, like P08 and S02, has no disk mode: P08's `boot.py` dropped the vendor double-tap `_msc` path. Its recovery text points to `picotool save` in BOOTSEL mode, which needs no firmware support. The S05 image adds [USB disk mode](usb-disk.md). There the menu also offers `d`, which restarts into disk mode, and in a disk-mode boot it refuses `r`, `p` and `d`. `disk_mode(log)` is the same step for U01. The bootrom drive with the vendor `with-filesystem` UF2 remains the last resort.

## For downstream tasks

| Task | Use | Rules |
| --- | --- | --- |
| S04 discovery | `APPS_DIR`, `ASSETS_DIR`, `public_path(rel)`, `public_available()`, `layout_ok()` | Enumerate only when `public_available()`. List with a bytes path, `os.ilistdir(b"/system/apps")`: a text listing raises `UnicodeError` on any code page 437 name and hides the rest. Skip a name that does not decode as UTF-8 or that `public_path()` rejects as a package, and leave it in place; it is an owner file, not corruption. `public_path()` rejects absolute paths, empty, `.` and `..` components, backslashes and NUL. Look names up with `os.stat` rather than trusting a listing (above). |
| S05 disk mode | `release_public()`, `public_state()`, `disk_owned()` | Implemented in [S05](usb-disk.md). The launcher's `zeniba_disk.request()` releases the volume and then resets. A disk-mode boot runs `_boot_fat.py` unchanged: the placeholder covers `/system` before the private volume is mounted. `mount_boot()` then releases the public volume instead of mounting it, because `disk_owned()` is true for the whole boot. In that boot `retry_public()` returns the released state, `format_public()` raises `EBUSY` before touching flash, and recovery refuses `r`, `p` and `d`. The C module `_zeniba_disk` decides `disk_owned()`; images without it, such as S03's, behave as before. While the host owns the partition, `rp2.Flash` refuses it with `-EBUSY` as well. |
| S06 Wi-Fi | `WIFI_FILE`, `require_public()`, `report()["wifi_file"]` (`present`, `absent`, `unavailable`) | S06 owns the schema and the save semantics. FAT has no atomic replace: a save that must survive power loss needs S06's own ordering, and "flushed" means the file was closed or `flush()`ed after `require_public()` succeeded. Do not create the file unless the wearer saves. The vendor `secrets.py` is left in place. |
| U01 boot and recovery | `needs_recovery()`, `report()`, `zeniba_settings.load()`, `zeniba_recovery` | Check `needs_recovery()` before launching anything from `/system`. Start the selected worker first, then the foreground. A `default` source means boot with no worker and the launcher. |
| U03 settings | `zeniba_settings.save()`, `valid_name()` | Save from thread mode with no guest writing the same file. On `OSError`, show the error and keep the previous selection. |

Calls into `zeniba_volumes` mount, unmount and format the shared VFS table. Make them from one thread while no guest uses `/system`: at boot, in recovery or after S05 has stopped guests. Selection saves go through littlefs and the S02 [flash service calling rules](storage.md#calling-rules-for-s03-s05-and-later-tasks). They must run in thread mode, and a refused unit comes back as `EBUSY`/`EIO`.

## Host tests

`nix build .#checks.x86_64-linux.volumes-boot-tests` builds the pinned tree's unix port with its VFS, FAT and littlefs drivers (the S02 variant). It then runs [`test/run.py`](../experiment/volumes/test/run.py) against the exact frozen sources and the S02 fake `rp2.Flash`. The fake also models:

- power loss: after k accepted erases or programs, the next one and every later one write nothing and report `-EIO`; in "half done" mode the operation the cut lands on is left half erased or half programmed;
- transient read failures limited to a block range;
- an exception such as `KeyboardInterrupt` raised from inside the k-th erase or program.

Each fixture boots by re-importing the modules, as a soft reset does, unmounting everything and executing the image's `_boot_fat.py`. `import_shadow.py` instead runs on a second build of the unix port with the boot modules and fakes frozen in ([`build_frozen.sh`](../experiment/volumes/test/build_frozen.sh)), so module resolution follows the pinned `.frozen` rules.

[`public_mount.py`](../experiment/volumes/test/public_mount.py):

- **Vendor volume.** No writes on the boot or the retry, every owner file byte-identical. A write to `WIFI_FILE` changes the public partition only and survives a reboot.
- **Layout.** Missing `apps/` and `assets/` are created, owner files kept, and the second boot writes nothing. A file named `apps` is reported and kept.
- **Erased, unknown data, invalid BPB.** The state is `corrupt`, a boot and a retry write nothing, and the placeholder refuses open, mkdir, listing, stat and remove with `ENODEV`. The private volume gains no `system` entry.
- **Read errors.** Two failed reads mount on the third attempt. Persistent errors give `unreadable`. When they clear, `retry_public()` mounts with every file. An unreadable root directory, whose listing is silently empty, is `unreadable`. Garbage names in the root directory are `corrupt` with nothing written.
- **Legacy private volume** (stock 256-block LittleFS) with a good public volume. Public is mounted, private is untouched and the selection falls back to the defaults. `save()` and a stray write to `/` fail with nothing written.
- **`release_public()`.** Writes are refused, and the retry mounts again.
- **`format_public`.** Wrong tokens and `ERASE PRIVATE` are refused with nothing written. The confirmed format keeps the private partition, the reserved tail and the selection byte-identical. A format refused part-way by the flash service raises, and a second call formats.
- **Power lost at every operation of `format_public`,** whole and half done, until a format completes before the cut. The reboot mounts the old volume intact or the new empty one, never a mixture. Otherwise it is `corrupt` with recovery offered, nothing written, and `format_public` repairs it. The private selection is intact in every case.
- **Code page 437 owner names.** A volume written through the pinned FAT with long names `café.txt`, `apps/Äpfel/main.py` and `assets/résumé.bin` (stored in UTF-16 as a host writes them) mounts with `layout_ok()`, nothing written. Every name and its bytes are preserved across two boots. The test also confirms that a text listing raises `UnicodeError` on the pinned build.
- **Garbage root directory.** A root sector of random bytes is `corrupt` ("invalid root entry"), with nothing written.
- **Case variants.** Volumes whose layout folders are `Apps`/`Assets`, `APPS`/`ASSETS` or `aPpS`/`AsSeTs`, populated, mount on the first attempt with `layout_ok()`, nothing created and nothing written, on two boots. The names are kept as stored, `APPS_DIR` reaches the folder, and recovery reports nothing to do. Files named `APPS` and `Assets` are reported as layout issues, nothing written, the volume usable. An unreadable root directory with mixed-case layout names is still `unreadable`.
- **DEL.** A long name with `0x7f`, written by editing a long-name entry because FatFs will not create one, mounts with nothing written and is listed as stored.
- **Pending interrupts.** An interrupt raised as `retry_public`, `release_public` or `format_public` turns interrupts off leaves `/system` as it was, with nothing written. A boot whose private volume holds `system/wifi.json` is interrupted after the private mount, and again as it calls the public mount. `/system` is the placeholder, reads and writes there are refused, and the private directory is untouched. The boot's own transitions never turn Ctrl-C on, and a transition after the boot restores it.
- **Ctrl-C.** A `KeyboardInterrupt` raised at the first private read of a boot propagates, with the public volume still mounted at `/system`. Raised at every read of a public retry, and at every write of a retry that creates the layout, `/system` holds the FAT or the placeholder afterwards. Raised at every write of `format_public` started from `zeniba_recovery.menu()`, the same holds, and a second format succeeds. After each, writes under `/system` are refused unless the FAT is in place, the private partition is byte-identical, it has no new entries, and the selection loads.
- **Cold release (the S05 entry contract).** With only the private volume mounted, nothing is at `/system` (the hazard). `release_public()` installs the placeholder, writes to `/system/wifi.json` and `/system/apps/x.py` are refused, a second release is harmless, nothing is written anywhere, and `retry_public()` mounts the volume afterwards.

[`selection_commit.py`](../experiment/volumes/test/selection_commit.py):

- **Defaults and validation.** Defaults are returned without writing. Ten invalid names raise `ValueError` with nothing written. A save writes the private partition only and loads after a reboot whose boot wrote nothing.
- **Power lost at every erase and program of a save,** whole and half done. This covers an inline save and a save that erases a block, found by saving until one does. After every cut, a reboot loads the old or the new selection, never the defaults. The mount and load write nothing, and the outcome switches from old to new exactly once. A save that returned is the one that loads, and the next save succeeds and survives another reboot.
- **Refused saves.** The flash service refuses after 0, 1, 2, 4 and 8 operations. The save raises `EBUSY` or `EIO`, the old selection loads on the same mount and the retry there succeeds.
- **Reads.** One failed read is retried. Persistent failures give the defaults with nothing written. When they clear, the selection loads.
- **Malformed records.** Not JSON, a non-object, version 2, an escaping name, a numeric name, an oversized record and an empty file give the defaults with the reason. The file stays byte-identical, and an explicit save replaces it.
- **Private unmounted.** Defaults are returned, and `save()` raises `ENODEV` with nothing written.

[`recovery_boot.py`](../experiment/volumes/test/recovery_boot.py) runs the image's `main.py` with a stand-in for the P08 gate:

- Healthy storage runs the app path with the saved selection.
- A corrupt public volume shows recovery and runs no app. Menu inputs that are not the phrase (`no`, lower case, extra spaces, EOF) cancel with nothing written. A retry stays `corrupt`. `ERASE PUBLIC` formats, keeps the private partition and selection, and the next boot runs the app path.
- Persistent public read errors go to recovery, and a retry from the menu mounts every file once they clear.
- With both volumes unusable (legacy private and corrupt public), recovery runs. The private format is offered and cancels. Formatting public leaves the legacy private bytes alone, and formatting private after `ERASE PRIVATE` leaves public alone. After that the next boot runs the app path.

[`import_shadow.py`](../experiment/volumes/test/import_shadow.py) runs on the frozen build. The private volume holds same-name modules, at `/` and in `/lib`, for the boot and recovery modules, `zeniba_p08`, `main`, `boot`, `_boot_fat` and 15 extensible built-ins. Each records that it ran. It also holds one owner module with its own name. The boot runs as the rp2 port runs it: `sys.path` as `mp_init()` leaves it, nothing mounted, the frozen `_boot_fat.py`, then `main.py`'s code. Then:

- no owner module runs, on the app path, on the recovery path and after a second soft reset;
- every firmware module is the frozen one and `json` and `os` are the built-ins, including on imports made after the boot;
- the owner files are byte-identical and still listed, and the owner module with its own name imports;
- a control on the same port shows the hazard is real: with the default path and the private volume mounted, `import zeniba_settings` and `import json` run the owner's files.

`run.py` then builds 21 mutants, each with one safeguard removed from a copy of the sources, and requires the named fixture to fail. The two `import_shadow` mutants each freeze their modules into the port again. `--jobs` runs that many fixtures and mutants at once, but the frozen builds share a directory and take turns.

- format without the confirmation check;
- no placeholder at `/system`;
- transitions that restore `/system` only when no exception leaves;
- a boot that skips the public mount after an interrupted private mount;
- the root listed as text;
- layout names matched literally, without FAT case folding;
- DEL refused in long names;
- no `cover()` before the private mount;
- the boot's transitions turning Ctrl-C back on;
- root entries not checked;
- no I/O retry;
- layout entries checked only from the listing;
- the boot sector written first;
- a corrupt public volume auto-formatted;
- private writes not guarded;
- a malformed selection rewritten on load;
- a selection read not retried;
- recovery accepting any answer;
- `main.py` running apps with a broken public volume;
- the boot keeping the default module search order;
- extensible built-ins imported but not kept in `sys.modules`.

A pattern that no longer matches exactly once fails the run, so a refactor cannot silently retire a mutant.

The S02 `storage-boot-tests` run on the extended fake unchanged, since the new controls default to off.

### Results

From a run of the check on the build host, 8 December 2026, on the fixes for the review of `c9a7f8d` (PR #14 branch; squash-merged as `850d0de`):

```
public_mount: 449 checks, ok
  transient: mounted on attempt 3 after 2 failed reads; garbage root directory: corrupt (invalid root entry), 0 writes
  Ctrl-C: at each of 2 reads and 8 writes of a retry, and each of 16 writes of format_public from the menu
  format cut outcomes (k: cut before the k-th erase or program, h: left half done):
    0:old 1-7:corrupt 8-15:new 16:no cut
    0h-7h:corrupt 8h-10h:new 11h:corrupt 12h-14h:new 15h:corrupt 16h:no cut
selection_commit: 177 checks, ok
  inline save:     0:old 1:old 2:old 3:no cut         0h:old 1h:old 2h:new 3h:no cut
  erasing save:    0-4:old 5:no cut                   0h-3h:old 4h:new 5h:no cut
recovery_boot: 29 checks, ok
import_shadow: 22 checks, ok (frozen build)
extensible built-ins of the pinned tree: 21, all preloaded by _boot_fat.py
mutants: 21 of 21 fail their fixture
```

In the format sweep, cut 0 lands on the zeroing of the boot sector and leaves the old volume whole, 1 to 7 lie inside `mkfs` before the boot sector is written, and 8 on are the layout directories on the new volume. A half-done write there (11h, 15h) leaves a FAT that reports a corrupt root directory on the next boot, which recovery repairs. In the save sweeps the record is small enough that littlefs keeps it inline: the commit is the third program of the inline save, and the save that erases a block (found after two saves) commits on its fifth operation.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s03-volumes` inspects the linked image against S02 and writes `report.txt`, `layout.txt`, `memory.txt` and `picotool.txt`:

- identity: the version string, the board name and the embedded block devices `picotool` reports, which are S02's;
- `layout.py` on the S03 and S02 ELF and UF2, and the firmware growth between them;
- every frozen module name, and every string constant of `_boot_fat.py`, `main.py` and the three S03 modules, docstrings excluded, present in the ELF. So the frozen code is the tested source;
- recovery availability: every main-flash UF2 block lies in the firmware partition, none in the public or private partitions, and the frozen names `zeniba_recovery.py`, `zeniba_volumes.py`, `main.py` and `_boot_fat.py` and the recovery texts are in the flashed firmware bytes;
- no C change: every flash-service and port symbol (`zf_*`, `rp2_flash_*`, `tud_msc_*`, `msc_*`, the masked section and the lockout) has S02's size, and static SRAM is unchanged.

For the image built on 8 December 2026 from `main` at `79a07a7` with this change and the fixes for the reviews of `e9a4aac` (PR #14 branch; squash-merged as `850d0de`) and `c9a7f8d` (PR #14 branch; squash-merged as `850d0de`), the UF2 SHA-256 was `cf2a38d16cb557edc85c1eda85a16823dea6bc170bd3a1b37265b14f96ee4475` (3,045,376 bytes) and the audit passed 36 checks:

| Quantity | S02 | S03 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,510,728 B | 1,522,348 B | +11,620 B (frozen bytecode, `.rodata` +11,608) |
| Firmware partition free | | 574,804 B | |
| `.text`, `.data`, `.bss` | | | unchanged |
| Static SRAM | 229,932 B | 229,932 B | 0 |
| Flash-service and port symbols compared | | 82 | all the same size |

Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes the digest.

## Commands

```sh
nix build .#tufty2350-s03-volumes                       # image; fails on a layout violation
nix build .#checks.x86_64-linux.volumes-boot-tests      # fixtures, the frozen-port import fixture and mutants
nix build .#checks.x86_64-linux.tufty2350-s03-volumes   # artifact audit against S02
nix build .#checks.x86_64-linux.storage-boot-tests      # S02 boot mount on the extended fake
nix flake check                                         # everything
```

For a quicker loop, build the unix port once from the pinned tree, then rerun only the fixtures:

```sh
mp=$(nix eval --raw .#packages.x86_64-linux.tufty2350-reference.sources.micropython)
cp -R --no-preserve=mode "$mp" /tmp/mp
cp -R experiment/storage/test/unix-variant /tmp/mp/ports/unix/variants/zeniba-storage
nix develop -c sh -c 'make -C /tmp/mp/mpy-cross && make -C /tmp/mp/ports/unix VARIANT=zeniba-storage'
mkdir -p /tmp/s03/src /tmp/s03/fakes
cp experiment/volumes/_boot_fat.py experiment/volumes/main.py experiment/volumes/zeniba_*.py \
   experiment/storage/zeniba_storage.py /tmp/s03/src/
nix develop -c python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h /tmp/s03/fakes/_zeniba_flash.py
cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
   experiment/volumes/test/fake/shadowlog.py /tmp/s03/fakes/
nix develop -c python3 experiment/volumes/test/run.py --upy /tmp/mp/ports/unix/build-zeniba-storage/micropython \
   --mp /tmp/mp --src /tmp/s03/src --fakes /tmp/s03/fakes [--only public_mount] [--jobs 4]
```

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have both been backed up.

1. Flash `zenibaos-s03-volumes.uf2` and record its digest. On a stock badge the private LittleFS stays unmounted (S02). Back it up, then run `zeniba_storage.format_private("ERASE PRIVATE")`. Confirm that the console shows no public recovery paragraph and that `os.listdir("/system")` shows the vendor files.
2. `import zeniba_settings as s; s.save("clock", None)`, reset, and check that `main.py` prints `foreground='clock' worker=None (saved)`. Repeat with a worker, and with power removed during a loop of saves. Every boot must print one of the saved pairs.
3. With the public volume backed up, overwrite its boot sector from the bootrom drive or with a test UF2 for the public partition. Check that the next boot prints the recovery paragraph and runs no app, that `zeniba_recovery.menu()` cancels on a wrong phrase, and that `ERASE PUBLIC` mounts an empty volume while the saved selection still loads.
4. Keep the console log, the digest and the selections seen after each reset.

## What still needs a badge

| Question | Status |
| --- | --- |
| The boot path runs on the RP2350 port: frozen `_boot_fat.py`, the placeholder VFS object at `/system`, the FAT mounted read-write | Host fixtures on the pinned tree's VFS and drivers, audited image; not run |
| A Ctrl-C typed over USB CDC or UART during a mount or format arrives as stdin byte `0x03`, not as an interrupt | Read from the pinned port sources; interrupts injected on the host; not run |
| Module resolution with owner files on `/` | Pinned unix port with the modules frozen; not run on the rp2 port |
| Time to mount and list the public volume, and three attempts on a failing one | Not measured. The fixtures use a fake with 300 µs per flash operation. |
| Power loss during a selection save on real NOR (partial erase or program, brown-out) | Modelled as half-done operations; not observed |
| Power loss during `format_public` | Modelled; not observed |
| Recovery console reachable over USB serial with both volumes unusable | Host only |
| Flash use of the frozen S03 modules | Measured on the linked image: +11,620 bytes |

## Limitations

- FAT has no journal. An interrupted write by an app, S06's Wi-Fi save or a host in disk mode can corrupt the public volume. S03 detects what FatFs reports at mount and root lookup and sends the wearer to recovery. It does not check the whole volume, so a corrupt subdirectory or file shows up later as that file's I/O error.
- Recovery is a console interface; the on-screen recovery is U01's.
- `format_public` creates a volume with `VfsFat.mkfs` defaults (FAT12 at 4 KiB sectors, no label), the same as the vendor's in-firmware format.
- The selection names packages; it does not check that they exist.

## Review of `e9a4aac` (PR #14 branch; squash-merged as `850d0de`)

Four blocking findings, fixed host-only:

- **Code page 437 names.** A healthy FAT with a host-written `café.txt` was classified `corrupt`, because the text listing raised `UnicodeError`. The mount now lists the root as bytes and keeps such names as owner files. Corruption is now judged from root entries no FAT implementation writes, which also keeps a random root sector out of use. The S04 guidance now says to list with bytes paths.
- **Interrupts.** A `KeyboardInterrupt` in a retry or format, after `/system` had been unmounted, left the private volume exposed under `/system`. Every transition now restores the FAT or the placeholder in a `finally` clause and holds Ctrl-C off while it runs. The boot runs the public mount even when the private mount is interrupted.
- **Shadowed imports.** Owner files on `/` with the names of frozen modules or extensible built-ins won over the firmware on the rp2 search path. `_boot_fat.py` now puts `.frozen` first and keeps every extensible built-in in `sys.modules` before mounting anything. A frozen-port fixture proves it, and its control shows the hazard.
- **Disk-mode handoff.** The S05 guidance allowed skipping the public calls in a disk-mode boot, which leaves nothing at `/system`. `release_public()` is now documented and tested as the cold-boot entry: it installs the placeholder from any state. S05 still owns MSC exclusivity.

Also changed: the recovery reasons say what one boot sector shows rather than claiming a whole partition is erased. `layout_ok()` separates a mounted volume with layout issues from a fully usable one. The recovery text gives a backup path available today, `picotool save` in BOOTSEL mode, instead of the S05 disk mode.

## Review of `c9a7f8d` (PR #14 branch; squash-merged as `850d0de`)

One merge blocker and three further findings, fixed host-only:

- **Case of the layout names.** FatFs looks names up case-insensitively, but the mount compared the byte listing with literal `apps` and `assets`. A healthy volume with `Apps` or `APPS` therefore failed with `EIO` after three attempts. The listing is now folded with ASCII case before the comparison, the stored names are kept, and genuine listing and read errors are still detected.
- **DEL.** `0x7f` in a long name no longer makes the volume `corrupt`.
- **Pre-try interrupt.** `/system` is now covered before the private mount. Every statement of a transition after entry is inside its `try`, and the boot keeps Ctrl-C off. The docs now state what happens to a Ctrl-C received over USB CDC or UART while interrupts are off.
- **S05 gating.** S05 must refuse public retry and format while MSC owns the partition.

## S05 changes to this module set

S05 adds `disk_owned()` to `zeniba_volumes` and the disk-mode entry to `zeniba_recovery` (see [USB disk mode](usb-disk.md)). Without `_zeniba_disk` both behave exactly as described above, and every S03 fixture and mutant passes unchanged. The S03 image freezes the new source, so its digest moved. Rebuilt from `850d0de` with S05, it is `7e316ba893a46aa891025911bb6730b10ca92ac951e984a82f3551072b25fe6f` (3,047,936 bytes, firmware use 1,523,556 bytes), and its audit passes 36 checks.
