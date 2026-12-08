# Public volume and private defaults (S03)

Task S03 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) makes the [S02 partitions](storage.md#layout) usable. The public FAT volume holds apps, assets and the Wi-Fi file at fixed paths. The private littlefs volume holds the boot selection: a default foreground app and an optional default worker. Both selections are replaced in one atomic commit. A public volume that does not mount sends the wearer to recovery code frozen into the firmware. Formatting it needs an explicit confirmation and leaves the private volume byte-identical.

This page states the behaviour, the interfaces that S04, S05, S06, U01 and U03 build on, the host evidence and what still needs a badge. No badge has run the S03 image. Everything below comes from the linked sources, the pinned MicroPython tree and host fixtures.

## Boot sequence

The S03 image is the S02 image with a new boot path and no C changes. The audit checks this (see [Image audit](#image-audit)).

1. [`_boot_fat.py`](../experiment/volumes/_boot_fat.py), which the rp2 port runs before anything else, mounts the private littlefs at `/` through the unchanged S02 [`zeniba_storage.mount_boot()`](storage.md#boot-mount). An erased partition is formatted, and any other volume that fails to mount is left untouched and unmounted. It then mounts the public FAT read-write at `/system` through [`zeniba_volumes.mount_boot()`](../experiment/volumes/zeniba_volumes.py). Neither call raises.
2. `boot.py` is P08's (C++ allocation mode).
3. [`main.py`](../experiment/volumes/main.py) checks `zeniba_volumes.needs_recovery()`. If the public volume is unusable it prints the [recovery](#recovery) report and leaves the badge at the REPL; no app runs. Otherwise it loads the boot selection, prints it and runs the P08 lifecycle gate, as the S02 image does, until U01 replaces it with the launcher.

All three files and the modules they import are frozen, so the rp2 port runs them from the firmware partition even when a volume holds a `boot.py` or `main.py` of its own: `pyexec_file_if_exists()` prefers a frozen module.

## Public volume

### Canonical locations

| Constant (`zeniba_volumes`) | Path | Contents | Owner |
| --- | --- | --- | --- |
| `PUBLIC_ROOT` | `/system` | The public FAT, read-write. The same mount point as stock 3.x, so a vendor volume's files keep their paths. | S03 |
| `APPS_DIR` | `/system/apps` | One folder per package | S04 defines packages |
| `ASSETS_DIR` | `/system/assets` | Shared assets | S04 defines loading |
| `WIFI_FILE` | `/system/wifi.json` | The wearer's Wi-Fi configuration, editable over USB | S06 defines its schema and save API |

The boot creates `apps/` and `assets/` when they are missing. It changes nothing else, including a file where a directory is expected: `report()["public_issues"]` names it. S03 never writes `WIFI_FILE`. A vendor volume's `main.py`, `secrets.py`, apps and assets stay byte-identical. The boot mounts and lists the volume without writing, and the vendor layout already has both directories.

### Mount policy

`mount_boot()` builds `vfs.VfsFat` over the public partition, mounts it, lists the root and looks up each layout entry. If anything fails it unmounts again. Up to `MOUNT_ATTEMPTS` (3) attempts are made for errors that can clear. It never formats.

| Public partition | State | Retried | Flash writes |
| --- | --- | --- | --- |
| A FAT volume that mounts, lists and looks up | `mounted` | | None, unless `apps/` or `assets/` is missing |
| Read errors that clear within three attempts | `mounted`, reason "mounted on attempt n" | Yes | As above |
| Read errors on every attempt (`EIO`, `EBUSY`, `ENOMEM`, `MemoryError`), at the boot sector or in the root directory | `unreadable`, reason "I/O error on 3 attempts" | Yes | None |
| Every byte of the boot sector `0xFF` | `corrupt`, "the partition is erased" | No | None |
| Boot sector zeroed, as an interrupted `format_public` leaves it | `corrupt`, "the boot sector is blank" | No | None |
| Unknown data, an invalid BPB, a root directory whose names do not decode (`UnicodeError`) | `corrupt`, with the error | No | None |

Any state other than `mounted` logs one recovery paragraph to the console. It names the state and reason, says that nothing was written and that private settings are unaffected, and gives the recovery and format commands.

The root is checked by lookup as well as by listing. The pinned `extmod/vfs_fat.c` ends a directory listing without an error when `f_readdir` fails, so an unreadable root directory lists as empty. A mount check that trusted the listing would then create `apps/` on top of it. A lookup of a missing name reports the I/O error. S04 must not treat a short listing as proof that a folder is absent. Look a name up with `os.stat` before deciding it is missing.

### Writes never fall through to the private volume

The private volume is mounted at `/`, so with nothing at `/system` a path such as `/system/wifi.json` would resolve into the private littlefs and create a `system` directory there. While the public volume is not mounted (`unreadable`, `corrupt`, `released`, during a format), `zeniba_volumes` mounts a placeholder at `/system` that fails every file operation with `ENODEV` (19): open, listing, stat, mkdir, remove, rename. Imports from `/system` see a missing module. The fixtures check that nothing reaches flash and that the private volume gains no entry.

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

`release_public()` unmounts the volume, sets the state `released` and mounts the placeholder, so the firmware cannot write while a host owns the partition. `needs_recovery()` is false for `released`. `retry_public()` mounts it again. The caller must have stopped every guest and closed every public file first. FAT has no journal, and an open file's unflushed data is lost on unmount.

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

- `lines()` / `show()`: the state of both volumes with reasons and any layout issues, plus how to keep files (copy them off in USB disk mode) when public is unusable.
- `menu(read=input, log=print)`: a console loop. `r` retries the public mount. `p` formats the public volume after the wearer types `ERASE PUBLIC`. `s`, offered only while the private volume is unmounted, formats it after `ERASE PRIVATE`. `q` leaves. Any other answer to a confirmation, including EOF and Ctrl-C, cancels and writes nothing.
- `retry()`, `format_public(read, log)`, `format_private(read, log)`: the same steps for U01's screen.

USB disk mode itself arrives with S05. The S03 image, like P08 and S02, does not yet enter it: P08's `boot.py` dropped the vendor double-tap `_msc` path. Until S05 lands, the repair-by-copy advice is for the next image, and the bootrom drive with the vendor `with-filesystem` UF2 remains the last resort.

## For downstream tasks

| Task | Use | Rules |
| --- | --- | --- |
| S04 discovery | `APPS_DIR`, `ASSETS_DIR`, `public_path(rel)`, `public_available()` | Enumerate only when `public_available()`. `public_path()` rejects absolute paths, empty, `.` and `..` components, backslashes and NUL. Look names up with `os.stat` rather than trusting a listing (above). |
| S05 disk mode | `release_public()`, `retry_public()`, `public_state()`; S02's `zeniba_blockdev` range | Stop guests and close files, then `release_public()`, then export. In the disk-mode boot, call `zeniba_storage.mount_boot()` and skip `zeniba_volumes.mount_boot()`, or release right after it. Writes from the firmware then fail with `ENODEV`. |
| S06 Wi-Fi | `WIFI_FILE`, `require_public()`, `report()["wifi_file"]` (`present`, `absent`, `unavailable`) | S06 owns the schema and the save semantics. FAT has no atomic replace: a save that must survive power loss needs S06's own ordering, and "flushed" means the file was closed or `flush()`ed after `require_public()` succeeded. Do not create the file unless the wearer saves. The vendor `secrets.py` is left in place. |
| U01 boot and recovery | `needs_recovery()`, `report()`, `zeniba_settings.load()`, `zeniba_recovery` | Check `needs_recovery()` before launching anything from `/system`. Start the selected worker first, then the foreground. A `default` source means boot with no worker and the launcher. |
| U03 settings | `zeniba_settings.save()`, `valid_name()` | Save from thread mode with no guest writing the same file. On `OSError`, show the error and keep the previous selection. |

Calls into `zeniba_volumes` mount, unmount and format the shared VFS table. Make them from one thread while no guest uses `/system`: at boot, in recovery or after S05 has stopped guests. Selection saves go through littlefs and the S02 [flash service calling rules](storage.md#calling-rules-for-s03-s05-and-later-tasks). They must run in thread mode, and a refused unit comes back as `EBUSY`/`EIO`.

## Host tests

`nix build .#checks.x86_64-linux.volumes-boot-tests` builds the pinned tree's unix port with its VFS, FAT and littlefs drivers (the S02 variant). It then runs [`test/run.py`](../experiment/volumes/test/run.py) against the exact frozen sources and the S02 fake `rp2.Flash`. The fake now also models power loss: after k accepted erases or programs, the next one and every later one write nothing and report `-EIO`. In "half done" mode the operation the cut lands on is left half erased or half programmed. It also models transient read failures limited to a block range. Each fixture boots by re-importing the modules, as a soft reset does, unmounting everything and executing the image's `_boot_fat.py`.

[`public_mount.py`](../experiment/volumes/test/public_mount.py):

- **Vendor volume.** No writes on the boot or the retry, every owner file byte-identical. A write to `WIFI_FILE` changes the public partition only and survives a reboot.
- **Layout.** Missing `apps/` and `assets/` are created, owner files kept, and the second boot writes nothing. A file named `apps` is reported and kept.
- **Erased, unknown data, invalid BPB.** The state is `corrupt`, a boot and a retry write nothing, and the placeholder refuses open, mkdir, listing, stat and remove with `ENODEV`. The private volume gains no `system` entry.
- **Read errors.** Two failed reads mount on the third attempt. Persistent errors give `unreadable`. When they clear, `retry_public()` mounts with every file. An unreadable root directory, whose listing is silently empty, is `unreadable`. Garbage names in the root directory are `corrupt` with nothing written.
- **Legacy private volume** (stock 256-block LittleFS) with a good public volume. Public is mounted, private is untouched and the selection falls back to the defaults. `save()` and a stray write to `/` fail with nothing written.
- **`release_public()`.** Writes are refused, and the retry mounts again.
- **`format_public`.** Wrong tokens and `ERASE PRIVATE` are refused with nothing written. The confirmed format keeps the private partition, the reserved tail and the selection byte-identical. A format refused part-way by the flash service raises, and a second call formats.
- **Power lost at every operation of `format_public`,** whole and half done, until a format completes before the cut. The reboot mounts the old volume intact or the new empty one, never a mixture. Otherwise it is `corrupt` with recovery offered, nothing written, and `format_public` repairs it. The private selection is intact in every case.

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

`run.py` then builds 11 mutants, each with one safeguard removed from a copy of the sources, and requires the named fixture to fail:

- format without the confirmation check;
- no placeholder at `/system`;
- no I/O retry;
- layout entries checked only from the listing;
- the boot sector written first;
- a corrupt public volume auto-formatted;
- private writes not guarded;
- a malformed selection rewritten on load;
- a selection read not retried;
- recovery accepting any answer;
- `main.py` running apps with a broken public volume.

A pattern that no longer matches exactly once fails the run, so a refactor cannot silently retire a mutant.

The S02 `storage-boot-tests` run on the extended fake unchanged, since the new controls default to off.

### Results

From a run of the check on the build host, 8 December 2026:

```
public_mount: 234 checks, ok
  transient: mounted on attempt 3 after 2 failed reads; garbage root directory: corrupt (UnicodeError), 0 writes
  format cut outcomes (k: cut before the k-th erase or program, h: left half done):
    0:old 1-7:corrupt 8-15:new 16:no cut
    0h-7h:corrupt 8h-10h:new 11h:corrupt 12h-14h:new 15h:corrupt 16h:no cut
selection_commit: 177 checks, ok
  inline save:     0:old 1:old 2:old 3:no cut         0h:old 1h:old 2h:new 3h:no cut
  erasing save:    0-4:old 5:no cut                   0h-3h:old 4h:new 5h:no cut
recovery_boot: 28 checks, ok
mutants: 11 of 11 fail their fixture
```

In the format sweep, cut 0 lands on the zeroing of the boot sector and leaves the old volume whole, 1 to 7 lie inside `mkfs` before the boot sector is written, and 8 on are the layout directories on the new volume. A half-done write there (11h, 15h) leaves a FAT that reports a corrupt root directory on the next boot, which recovery repairs. In the save sweeps the record is small enough that littlefs keeps it inline: the commit is the third program of the inline save, and the save that erases a block (found after two saves) commits on its fifth operation.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s03-volumes` inspects the linked image against S02 and writes `report.txt`, `layout.txt`, `memory.txt` and `picotool.txt`:

- identity: the version string, the board name and the embedded block devices `picotool` reports, which are S02's;
- `layout.py` on the S03 and S02 ELF and UF2, and the firmware growth between them;
- every frozen module name, and every string constant of `_boot_fat.py`, `main.py` and the three S03 modules, docstrings excluded, present in the ELF. So the frozen code is the tested source;
- recovery availability: every main-flash UF2 block lies in the firmware partition, none in the public or private partitions, and the frozen names `zeniba_recovery.py`, `zeniba_volumes.py`, `main.py` and `_boot_fat.py` and the recovery texts are in the flashed firmware bytes;
- no C change: every flash-service and port symbol (`zf_*`, `rp2_flash_*`, `tud_msc_*`, `msc_*`, the masked section and the lockout) has S02's size, and static SRAM is unchanged.

For the image built on 8 December 2026 from `main` at `79a07a7` with this change, the UF2 SHA-256 was `53a9c3c27f5b9dc77be3edca79ac2ae70f8ae5cdce83f5b830f7c95ef9759b49` (3,041,280 bytes) and the audit passed 36 checks:

| Quantity | S02 | S03 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,510,728 B | 1,520,340 B | +9,612 B (frozen bytecode, `.rodata` +9,600) |
| Firmware partition free | | 576,812 B | |
| `.text`, `.data`, `.bss` | | | unchanged |
| Static SRAM | 229,932 B | 229,932 B | 0 |
| Flash-service and port symbols compared | | 82 | all the same size |

Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes the digest.

## Commands

```sh
nix build .#tufty2350-s03-volumes                       # image; fails on a layout violation
nix build .#checks.x86_64-linux.volumes-boot-tests      # fixtures and mutants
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
cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py /tmp/s03/fakes/
nix develop -c python3 experiment/volumes/test/run.py --upy /tmp/mp/ports/unix/build-zeniba-storage/micropython \
   --src /tmp/s03/src --fakes /tmp/s03/fakes [--only public_mount]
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
| Time to mount and list the public volume, and three attempts on a failing one | Not measured. The fixtures use a fake with 300 µs per flash operation. |
| Power loss during a selection save on real NOR (partial erase or program, brown-out) | Modelled as half-done operations; not observed |
| Power loss during `format_public` | Modelled; not observed |
| Recovery console reachable over USB serial with both volumes unusable | Host only |
| Flash use of the frozen S03 modules | Measured on the linked image: +9,612 bytes |

## Limitations

- FAT has no journal. An interrupted write by an app, S06's Wi-Fi save or a host in disk mode can corrupt the public volume. S03 detects what FatFs reports at mount and root lookup and sends the wearer to recovery. It does not check the whole volume, so a corrupt subdirectory or file shows up later as that file's I/O error.
- Recovery is a console interface; the on-screen recovery is U01's.
- `format_public` creates a volume with `VfsFat.mkfs` defaults (FAT12 at 4 KiB sectors, no label), the same as the vendor's in-firmware format.
- The selection names packages; it does not check that they exist.
