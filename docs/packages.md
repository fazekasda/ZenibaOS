# App packages and assets (S04)

Task S04 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) defines what an app folder on the badge must contain, how the firmware finds the folders and how it reads their files. The first half of this page is for app authors. The second half is the interface U01 and U03 build on, the host evidence and what still needs a badge.

No badge has run the S04 image. Everything below comes from the linked sources, the pinned MicroPython tree and host fixtures.

## Writing a package

Each app is a folder under `apps/` on the badge's USB drive. On the badge the drive is mounted at `/system`, so `apps/clock/` is `/system/apps/clock/`.

The smallest package is a folder with a `main.py`. Copying `apps/clock/main.py` makes `clock` a foreground app:

```
apps/
  clock/
    main.py
    digits.bin
```

A package that also runs in the background, offers a service to other apps or needs a particular display adds an `app.json`:

```
apps/
  weather/
    app.json        {"worker": "worker.py", "service": "weather"}
    worker.py
  dash/
    app.json
    ui.py
    bg.py
    assets/icon.bin     optional 24 x 24 launcher icon
```

```json
{
  "v": 1,
  "name": "Dashboard",
  "foreground": "ui.py",
  "worker": "bg.py",
  "service": "dash.feed",
  "display": [
    {"width": 296, "height": 128, "format": "mono1"},
    {"width": 160, "height": 120, "format": "rgb565"}
  ]
}
```

The entry files are ordinary package modules for the [P05 loader](instance-loader.md#packages-and-imports): module-level `start(ctx)` and, optionally, `on_event(ctx, kind, arg)`, imports from the package folder, and `_zeniba.read(name)` for the package's own files.

### Launcher icon

A package may ship `assets/icon.bin`, a 24 x 24 picture of 296 bytes. It is optional and needs no field in `app.json`. Make it from a PNG with `nix develop -c python3 tools/launcher_icons/icon.py convert icon.png apps/dash/assets/icon.bin`, then copy the whole folder to the badge. Without the file, or with one that cannot be used, the launcher shows a generic icon and the app runs as before. The [launcher icon notes](launcher-icons.md) give the format and the colours. The list launcher of V1 draws no icons; the graphical Home that will is [planned](graphical-launcher-plan.md).

### `app.json` fields

Every field is optional. The firmware reads the file as JSON and never runs it.

| Field | Value | Absent |
| --- | --- | --- |
| `v` | `1` | Version 1 |
| `name` | Label shown by the launcher, 1 to 32 UTF-8 bytes, no control characters | The folder name |
| `foreground` | Entry file of the foreground program, or `null` for none | `main.py` if the folder has one, else none |
| `worker` | Entry file of the background program, or `null` | No worker |
| `service` | The name the worker registers with [`zeniba_ipc`](ipc.md): 1 to 16 characters of `a`–`z`, `0`–`9`, `_`, `-` and `.`, starting with a letter. Needs `worker`. | No service |
| `display` | One display layout or a list of 1 to 4. The foreground runs if any layout matches the badge. | No requirement |

An entry file is a name directly in the package folder: a Python identifier followed by `.py` or `.mpy`, at most 32 bytes. `../clock/main.py`, `/system/apps/clock/main.py`, `lib/main.py` and `main.txt` are refused. Use imports for code in subfolders.

A display layout is an object with an integer `width` and `height` (1 to 4096) and a `format` string. Tufty 2350 matches exactly `{"width": 160, "height": 120, "format": "rgb565"}`, the surface the [board service](board-services.md) doubles to its 320 × 240 panel. A layout with any other key, such as `"touch": true`, asks for something this firmware does not know, so it never matches. The display requirement applies to the foreground only. A combined package whose layouts all miss can still run its worker.

A field that is not in the table makes the manifest invalid, so a typo such as `"foregound"` is reported instead of silently ignored. The file may start with a UTF-8 byte-order mark, as Windows Notepad writes it.

Some combinations:

| Folder contains | Result |
| --- | --- |
| `main.py` | Foreground app |
| `app.json` `{"worker": "w.py"}` and `w.py` | Worker only |
| `app.json` `{"worker": "w.py"}`, `w.py` and `main.py` | Both: the foreground is `main.py` by default |
| `app.json` `{"foreground": null, "worker": "w.py"}`, `w.py` and `main.py` | Worker only; `main.py` is just a module |
| `app.json` with neither entry, and no `main.py` | Invalid |
| `__init__.py` only (a stock Badgeware app) | Invalid: no `main.py` or `app.json` |

### Names and case

FAT compares names without regard to ASCII case. The firmware does the same: `Clock`, `CLOCK` and `clock` are one folder, and `MAIN.PY` written by a host that stores short names in upper case is `main.py`. The launcher shows a folder name as it is stored.

Use ASCII letters, digits, `-`, `_` and `.` in folder names, at most 51 bytes. The loader takes package roots of at most 64 bytes, and `/system/apps/` uses 13 of them. A longer name is listed with that reason.

The badge's FAT driver returns non-ASCII names in code page 437, not UTF-8. A host-written `café` reaches the firmware as the bytes `caf\x82`. The loader takes text paths, so such a folder cannot be launched. The launcher labels it `café` with a request to rename it, and nothing on the drive changes. The font has printable ASCII only, so the launcher draws each other character as one `?`: the row reads `caf?` on the badge.

### Limits

| Limit | Value | Why |
| --- | --- | --- |
| `app.json` | 1,024 bytes | Checked from the file size before reading |
| Folder name | 51 bytes | Loader root limit, 64 bytes |
| Entry file name | 32 bytes | |
| Entry file and any package or shared file read through these APIs | 64 KiB | The loader's per-file read limit (`ZL_FILE_MAX`) |
| File name inside a package | 96 bytes, and at most 123 bytes for the whole path | Loader name limit and the rp2 port's 128-byte path buffer, less 5 for a `.mpy` suffix |
| Display layouts | 4 | |
| Packages inspected per scan | 64 package folders | Hidden entries and plain files do not count. Later package folders are counted, not inspected, and the catalog is `truncated`. A boot selection beyond them is still found. |
| Skipped entries named in a catalog | 32 | The rest are counted |

Entries whose names start with `.`, such as the `._clock` file and `.Trashes` folder macOS writes, are skipped. So are plain files in `apps/`. Neither counts toward the 64.

## Discovery

[`zeniba_packages`](../experiment/packages/zeniba_packages.py) is frozen into the S04 image. It runs only on request; `main.py` and the boot files are S03's and unchanged.

`scan()` walks the whole listing of `/system/apps` with a bytes path, as [S03 requires](volumes.md#for-downstream-tasks). It keeps the first 64 package folders, at most 32 names of skipped entries and counters for the rest, so its memory does not grow with the number of entries; its time does. After the walk it inspects each kept folder:

1. The folder name must decode as UTF-8, pass `zeniba_settings.valid_name()` and fit 51 bytes.
2. `app.json` is looked up with `os.stat`. If it exists, its size must be at most 1,024 bytes before it is opened. The read asks for that size and refuses a file that changed in between (see [Assets](#assets)), so a manifest costs its own size in heap.
3. The manifest is decoded and checked field by field, as above.
4. Without a `foreground` field, `main.py` is looked up.
5. Each declared entry is looked up. It must be a file of at most 64 KiB.
6. The foreground's display layouts are compared with the badge's.

Every existence decision is an `os.stat` lookup, which FAT answers case-insensitively and which reports I/O errors. A missing name in a directory listing is never taken as proof of absence, because the pinned `extmod/vfs_fat.c` ends a listing without an error when a directory sector cannot be read.

Discovery writes nothing to either volume and imports nothing. Each folder is inspected inside its own `try`, so an `OSError`, `MemoryError` or bad manifest in one package becomes that package's status. A `KeyboardInterrupt` propagates.

### Package status

Each folder becomes a `Package`. `status()` is one of:

| Status | Meaning | Example reason from `reason()` |
| --- | --- | --- |
| `ok` | Every declared program can launch | |
| `partial` | One of two programs can launch | `worker entry gone.py is missing` |
| `invalid` | The author must fix the package | `unknown field 'foregound' in app.json` |
| `incompatible` | Well formed, but this badge or firmware lacks something | `needs a 296x128 mono1 display; this badge has 160x120 rgb565` |
| `unreadable` | I/O or memory error; may clear on a retry | `read error OSError(5,)` |
| `missing` | `find()` only: no such folder | `no package 'clock' in /system/apps` |
| `unavailable` | The public volume or the apps folder is not usable | `public volume corrupt: no FAT volume ...` |

`reason(role)` explains one program. `invalid`, `incompatible` and `unreadable` apply to the whole package when the manifest or folder fails, and to one program when only its entry or display fails.

## Interface for U01 and U03

```python
import zeniba_packages as zp

cat = zp.scan()                 # never raises an Exception
cat.state, cat.reason           # see the table below
cat.packages                    # the inspected folders (at most 64), whatever their status
cat.skipped                     # [(name bytes, reason)], the first 32 entries not inspected
cat.counts                      # {"hidden": n, "files": n, "uninspected": n}, all of them
cat.entries                     # entries the listing returned
cat.foreground(), cat.workers() # packages whose program of that role can launch
cat.get("clock")                # by name, case-insensitive, from this scan

p = zp.find(selection["worker"]) # one package by a saved name; a checked lookup
p.status(), p.reason("worker")
root, entry = p.launch("worker")   # ValueError with the reason if it cannot launch
_zeniba.register_package(app, root, entry)
```

| `cat.state` | Meaning |
| --- | --- |
| `scanned` | The listing ended normally and every package folder was inspected |
| `truncated` | The listing ended normally; `counts["uninspected"]` package folders past the first 64 were not inspected |
| `unreadable` | The listing ended with an error after `entries` entries. What it returned is kept and inspected. The reason names the error. |
| `unavailable` | No mounted public volume, or no `apps` folder |

| `Package` attribute | Value |
| --- | --- |
| `name` | Folder name as stored, `bytes` |
| `id` | The same as `str`, or `None` if not UTF-8. Save this in `zeniba_settings`. |
| `label` | `name` from `app.json`, else the folder name. Code page 437 names are decoded for display. |
| `root` | `/system/apps/<id>`, or `None` when the name cannot be a root |
| `manifest` | `True` if the folder has an `app.json` |
| `foreground`, `worker` | Declared entry files, or `None` |
| `service` | Declared service name, or `None` |
| `display` | Declared layouts as dicts, or `None` |
| `kind()` | `"foreground"`, `"worker"`, `"combined"` or `None` |
| `can(role)`, `can_foreground()`, `can_worker()` | Whether `launch(role)` succeeds |

`role` is `zp.FOREGROUND` (`"foreground"`) or `zp.WORKER` (`"worker"`).

Rules for the callers:

- **Boot (U01).** Check `zeniba_volumes.needs_recovery()` first. Resolve each saved name with `find()`, not with a scan. `find()` decides existence with `os.stat`, so a saved `clock` still finds a folder renamed `Clock`, and a folder hidden by a short listing is `unreadable`, not `missing`. It then walks the whole listing, keeping only names that match, to get the stored spelling. A spelling that no stored FAT name can have is `invalid` before any lookup: a character from `"*:<>?|`, a leading space, or a trailing dot or space, which FAT would trim and so reach another folder. A lookup that succeeds only through a long name's 8.3 alias, such as `NNNNNN~1`, is `invalid` too. Valid saved names, including those `zeniba_settings` allows beyond 51 bytes, keep their real result (`incompatible` for a long one). A worker that is `missing`, `invalid` or `unreadable` releases nothing, because nothing launched; continue with the foreground, as the [brief](project-brief.md#first-app-and-process-lifetimes) requires. Call `launch()` immediately before `register_package` and launch only what it returns.
- **Registration.** `_zeniba.register_package(app, root, entry)` takes app references 1 to 8; `_zeniba.init()` clears the registry. S04 shipped with registration refused once `_zeniba.run()` had started. U01 lets system code register again between `run()` calls while no launch is pending, and the launcher registers each package just before it launches it, so every listed package can launch. See [launching any listed package](launcher.md#launching-any-listed-package).
- **Launcher list (U01).** Show `cat.packages` with `label` and, for anything not `ok`, `reason()`. Offer `cat.foreground()` as foreground choices.
- **Settings (U03).** Offer `cat.foreground()` and `cat.workers()`, plus None for the worker. Save `p.id`, the stored spelling.
- **Service names.** `service` is declarative. The worker still registers it from `start()`. U01 can show it, and a later task can check that the worker registered what it declared.
- **Calls.** Discovery reads the public volume and needs no flash-service lock. Run it from thread mode while no transition from `zeniba_volumes` is in progress, for example after the boot or after `retry_public()`. A scan of a package changed over USB is out of date after S05's eject; scan again after reboot.

### Assets

| Call | Reads |
| --- | --- |
| `read_asset(pkg, rel, limit=65536)` | `pkg.root/rel` as bytes |
| `read_asset_into(pkg, rel, buf)` | into `buf`, returns the byte count |
| `read_shared(rel, limit=65536)` | `/system/assets/rel` |
| `read_shared_into(rel, buf)` | into `buf` |
| `asset_path(pkg, rel)`, `shared_path(rel)` | the checked absolute path |

`rel` follows the loader's rule: non-empty components separated by `/`, none of them `.` or `..`, no backslash or NUL, not absolute, at most 96 bytes, and the whole path within 123 bytes. Anything else raises `ValueError` before the volume is touched. A file over the limit raises `OSError(EFBIG)`, a folder `EISDIR`, a missing file `ENOENT` and a missing public volume `ENODEV`.

Both kinds check the size the file system reports before opening the file, and both still refuse a file that grew after that check:

- `read_asset` and `read_shared` ask for exactly the reported size, `read(size)`. The pinned `py/stream.c` allocates the requested length before reading, so a stable file costs its own size, not the limit: a 10-byte asset needs about 10 bytes of heap for its data. Reads that return fewer bytes are continued, and each continuation allocates a new joined `bytes`, so a short-reading stream can cost about twice the size. A last `read(1)` checks that nothing follows. A file that holds more than it reported, because it changed after the size check, raises `OSError(EAGAIN)`: read it again, and the next size check applies the limit. A file that shrank returns what it now holds. `app.json` goes through the same read, so a manifest that changes while it is read makes the package `unreadable`, not `invalid`.
- `read_asset_into` and `read_shared_into` write at most `min(len(buf), 65536)` bytes into `buf`, whatever the file does. Reads that return fewer bytes are continued. When that many bytes have arrived, one `read(1)` checks for more, and `EFBIG` follows if there is. A buffer larger than 64 KiB is written only in its first 64 KiB. The return value is the byte count. They allocate no buffer for the data, but they do allocate small objects: the `memoryview` of `buf` and one slice per read, the open file and the 1-byte end check.
- `buf` must be a writable buffer of single bytes: a `bytearray`, a writable `memoryview` of one (a slice writes into that slice only) or an `array` of typecode `B` or `b`. `bytes`, read-only views, wider arrays such as typecode `H`, and other objects raise `TypeError` before the volume is touched.

A running app reads its own files with `_zeniba.read()`, which has the same 64 KiB limit and path rule. These functions are for the launcher and settings, which run outside any package.

## Host tests

`nix build .#checks.x86_64-linux.packages-host-tests` builds the pinned tree's unix port with its VFS, FAT and littlefs drivers and with every import routed through the P05 loader, `zeniba_loader.c` unchanged with its `_zltest` bindings. It then runs [`test/run.py`](../experiment/packages/test/run.py). The fixture [`discovery.py`](../experiment/packages/test/discovery.py) builds FAT volumes on the S02 fake `rp2.Flash`, boots each through the exact S03 `_boot_fat.py` with the [S03 harness](../experiment/volumes/test/s03_harness.py) and calls `zeniba_packages` as frozen.

- **Mixed volume.** One volume holds 35 package folders and three other entries: a lone `main.py`; worker only, in a mixed-case folder; combined with a label, a service and two layouts; `MAIN.PY` in upper case; a manifest with a byte-order mark; the 51-byte name; a manifest of exactly 1,024 bytes. Invalid: bad JSON, four escaping entries (`../`, absolute, subfolder, backslash), a `.txt` entry, manifests of 1,025 bytes and 200 KB, 400 nested lists, versions 2 and `true`, an unknown field, a bad service name, a service without a worker, non-UTF-8 bytes, a null foreground, a string width, a stock `__init__.py` app, `app.json` and `main.py` as folders, an empty manifest. Incompatible: an e-paper layout, a layout requiring touch, a 64 KiB + 1 entry, a 52-byte name, a code page 437 name. Partial: a missing worker beside a good `main.py`, and a display mismatch beside a good worker. Each package has the expected status, kind, entries and reason, and the foreground and worker choices are exactly the launchable ones. A plain file and two hidden entries are skipped with reasons.
- **Nothing written.** Scan, lookups, asset reads and launches perform no erase or program, and every owner file under `/system`, the code page 437 names included, is byte-identical as bytes.
- **Lookup.** `find()` resolves `clock`, `Clock` and `CLOCK` to the stored `clock`, `weather` to `Weather` and `loud` to `LOUD`. A missing name, an escaping name, `None`, the empty name and `café` (the UTF-8 spelling of a code page 437 folder) give the right status. `clock.`, `clock `, ` clock`, `cl*ck`, `cl"ock` and the alias `NNNNNN~1` are `invalid` with no read-error reason, while `Weather`, the 51-byte name (`ok`) and the 52-byte name (`incompatible`) keep their results. The 200 KB manifest is refused in 9 block reads.
- **Assets.** Exact 64 KiB is read; 64 KiB + 1 is refused with `EFBIG` in 4 block reads. A caller's smaller limit, a buffer of exactly the size and one byte short, upper-case names, shared assets, `ENOENT` and `EISDIR`. Twelve escaping or malformed paths are refused for both package and shared assets with zero block reads. Path lengths stop at the rp2 buffer for the longest root.
- **Growing files and buffers.** A stat that reports a smaller size than the file holds stands in for a file that grows between check and read. A 70 KB package asset and a shared one read into an 80,000-byte buffer raise `EFBIG`, and nothing past byte 65,536 changes. A file that outgrew a 1,024-byte buffer is refused by the end check, and `read_asset`/`read_shared` refuse their grown files with `EAGAIN`, also when the growth is a single byte under the limit; a manifest that grew makes its package `unreadable`. Files that shrank return their current bytes. A limit equal to the size reads the file and one byte less refuses it. A reader that returns 333 bytes at a time fills an oversized buffer with exactly 64 KiB. With 64-byte reads, counted, a shared asset fills a buffer in 6 calls, `read_asset` assembles a 1 KiB file from 17, `read_shared` a 300-byte file from 6, and `app.json` still parses.
- **Little heap.** The fixture reserves a contiguous 48 KiB hole, fills the rest of the pinned port's heap down to 16-byte blocks and releases the hole, leaving 49,536 bytes free, where a 65,538-byte allocation fails as a control. Default `read_asset` and `read_shared` of 10-byte files, a mixed-case shared name, `find()` reading an `app.json` and `read_shared_into` all succeed. The implementation reviewed at `8f950a6` (PR #15 branch; squash-merged as `7035762`) fails exactly this check with `MemoryError` allocating 65,538 bytes; a mutant restores it and must fail here. An `array('B')` and a `memoryview` slice receive the file, with nothing outside the slice written. `array('H')`, `bytes`, a read-only view, a `str` and `None` raise `TypeError` for both helpers with zero block reads.
- **Loader.** Every launchable program, ten in all, is launched from the `(root, entry)` that `launch()` returns: `zl_context_new(root)` and `zl_load_entry(entry)`, as a Launch does. Each `start()` returns its own marker, including `MAIN.PY` under `/system/apps/LOUD` and the 64-byte root. The combined package runs in both slots at once and `_zeniba.read()` returns what `read_asset()` returned. The loader refuses the 65-byte root and the 64 KiB + 1 entry that discovery called incompatible, so the two sets of limits agree.
- **Isolation.** `EIO` on one manifest, `EIO` on one `main.py` lookup, `MemoryError` on one folder and `EBUSY` on one worker entry each affect only that package, and the rest stay launchable. A listing that fails after three entries keeps them and reports the catalog `unreadable`. Two folders that differ only in case are both refused. A folder dropped from the listing is `unreadable` to `find()`, not `missing`. With every public read failing after the mount, nothing raises, nothing is offered and nothing is written.
- **Volume states.** A corrupt public volume, a file named `apps` and a volume released for disk mode give an `unavailable` catalog and `find()` result; shared reads fail with `ENODEV`. After `retry_public()` the packages are back.
- **S05 disk-mode boot.** With a stand-in for S05's `_zeniba_disk` reporting a disk-mode boot, the merged `zeniba_volumes` releases the volume at boot. `scan()` and `find()` are `unavailable` and offer nothing, shared reads fail with `ENODEV`, package reads are refused, and discovery reads and writes no block of the partition. `retry_public()` leaves the volume released, and S04 never calls it.
- **Mixed listings.** Volumes whose `apps` folder holds 10 hidden folders and 10 plain files before the packages, 5 of each between the two halves and 5 of each after them. With 60 packages, one named `MiXed`, the catalog is `scanned` with all 60, counts 20 hidden and 20 files over 100 entries, names the first 32 skipped entries in listing order, and `find()` agrees with it on every package and keeps `MiXed`. A listing failing after 50 entries is `unreadable` with the packages it returned. With exactly 64 packages the catalog is complete. With 65 it is `truncated`, 64 inspected, 1 uninspected over all 105 entries, and `find()` launches the one left out. A case twin of an inspected folder that appears after the limit still disqualifies it. With 70 package folders and nothing else, 64 are inspected and the other 6 are named in `skipped`, and `find()` reaches the 70th.

`run.py` then builds 24 mutants, each with one safeguard removed from a copy of `zeniba_packages.py`, and requires the fixture to fail: the folder listed as text; a listing error that aborts the scan; the package limit counting every entry (the reviewed defect); a case twin past the limit ignored; a package error that escapes isolation; entry paths not validated; sizes not checked before reading; asset paths not checked; folder name length, entry size, display requirements, unknown fields and service names not checked; `find()` matching case literally; `find()` deciding from the listing; impossible FAT spellings looked up; a short-name alias reported as a read error; `_into` reads not capped at 64 KiB; the end check skipped; short reads not continued; buffer types not checked; the previous bounded read that reserved `limit + 1` bytes, which must fail the little-heap check itself; growth during a bounded read ignored; and a bounded read stopping at a short read.

### Results

From a run on the build host, 8 December 2026:

```
discovery: 273 checks, ok
mutants: 24 of 24 fail the fixture
s04 host tests: ok
```

## Image audit

`nix build .#tufty2350-s04-packages` builds the S03 image with `zeniba_packages.py` added to the frozen modules. The build checks that the S03 `_boot_fat.py` and `main.py` it inherits are unchanged. `nix build .#checks.x86_64-linux.tufty2350-s04-packages` runs [`audit.py`](../experiment/packages/audit.py) against S03:

- identity: version string, board name and the S02 block devices `picotool` reports;
- `layout.py` on both images, and growth of at most 24 KiB;
- every frozen module, and every string constant of `zeniba_packages.py`, `_boot_fat.py` and `main.py`, docstrings excluded, present in the ELF, so the frozen code is the tested source;
- every main-flash UF2 block in the firmware partition, `zeniba_packages.py` among the flashed bytes, none in the public or private partitions;
- 138 flash-service, port, loader, IPC and operation symbols with S03's sizes, and `.text`, `.data`, `.bss` and static SRAM unchanged.

For the image built on 9 December 2026 from this change merged with `main` at `ff2605c` (S05), the UF2 SHA-256 was `8df09a001b47dbb72dfd4fdbc29cd0a348986b86e2b62679f051a019ae3470ad` (3,071,488 bytes) and the audit passed 33 checks. The S03 image it is compared with includes S05's changes to the shared volume modules, with SHA-256 `7e316ba893a46aa891025911bb6730b10ca92ac951e984a82f3551072b25fe6f`, as [S05 recorded](volumes.md#s05-changes-to-this-module-set).

| Quantity | S03 | S04 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,523,556 B | 1,535,472 B | +11,916 B (frozen bytecode, `.rodata` +11,912) |
| Firmware partition free | | 561,680 B | |
| `.text`, `.data`, `.bss` | | | unchanged |
| Static SRAM | 229,932 B | 229,932 B | 0 |

Any change under `firmware/` or `experiment/` changes the digest; rebuild and compare before a bench run.

## Commands

```sh
nix build .#tufty2350-s04-packages                        # image; fails on a layout violation
nix build .#checks.x86_64-linux.packages-host-tests       # fixture and mutants
nix build .#checks.x86_64-linux.tufty2350-s04-packages    # artifact audit against S03
nix flake check                                           # everything
```

For a quicker loop, build the port once, then rerun the fixture:

```sh
mp=$(nix eval --raw .#packages.x86_64-linux.tufty2350-reference.sources.micropython)
cp -R --no-preserve=mode "$mp" /tmp/mp
cp -R experiment/packages/test/unix-variant /tmp/mp/ports/unix/variants/zeniba-packages
nix develop -c sh -c "make -C /tmp/mp/mpy-cross && make -C /tmp/mp/ports/unix VARIANT=zeniba-packages USER_C_MODULES=$PWD/firmware/runtime/tests/unix"
mkdir -p /tmp/s04/src /tmp/s04/fakes
cp experiment/volumes/_boot_fat.py experiment/volumes/main.py experiment/volumes/zeniba_*.py \
   experiment/storage/zeniba_storage.py experiment/packages/zeniba_packages.py /tmp/s04/src/
nix develop -c python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h /tmp/s04/fakes/_zeniba_flash.py
cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
   experiment/volumes/test/fake/shadowlog.py /tmp/s04/fakes/
nix develop -c python3 experiment/packages/test/run.py --upy /tmp/mp/ports/unix/build-zeniba-packages/micropython \
   --src /tmp/s04/src --fakes /tmp/s04/fakes --harness experiment/volumes/test
```

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have both been backed up, after the S03 bench steps.

1. Flash `zenibaos-s04-packages.uf2` and record its digest.
2. With the public volume exported from BOOTSEL or by S05 disk mode once it exists, copy a lone `apps/clock/main.py`, a worker-only package, a combined package, `apps/Café/main.py` and a package with a bad `app.json`. Eject, reset and confirm the volume mounts.
3. At the REPL, `import zeniba_packages as zp; [(p.label, p.status(), p.reason()) for p in zp.scan().packages]`. Compare with the copied set. Check `zp.find("CLOCK").id`.
4. Back up the public volume again and compare it with the first backup. Discovery must have changed nothing.
5. Time `zp.scan()` with 5, 30 and 64 packages, and record the heap before and after with `gc.mem_free()`.

## What still needs a badge

| Question | Status |
| --- | --- |
| `zeniba_packages` imports and runs frozen on the rp2 port | Frozen bytecode built and audited; host runs use the source on the unix port |
| Code page 437 and mixed-case names as Windows, macOS and Linux hosts write them to the real volume | Written through the pinned FatFs on the host; no host OS wrote them |
| Scan time and heap use with 64 packages on QSPI flash | Not measured |
| A launch from a discovered `(root, entry)` through `_zeniba.register_package` and the supervisor | The loader half runs on the host; the supervisor launch path is P05's and not repeated here |
| Flash use of the frozen module | Measured on the linked image: +11,916 bytes |

## Limitations

- A scan is a snapshot. A package edited over USB after the scan, or a file that changes between the size check and the read, is caught at launch or read time by the loader's own limits, not by the catalog.
- Discovery checks that entry files exist and fit, not that they compile. A syntax error shows up when the loader imports the entry, as a P05 start failure.
- Only the declared service name is checked. Nothing yet ensures the worker registers that name.
- A short directory listing caused by an unreadable sector can hide packages from `scan()`; `find()` is not affected.
- `scan()` and `find()` walk the whole `apps` listing. Memory stays bounded, but a folder with thousands of entries takes proportionally longer.
- A package registered with the runtime keeps that registration until system code replaces it; see [Interface for U01 and U03](#interface-for-u01-and-u03).
- Two folders whose names differ only in case cannot be created on FAT. If a damaged directory lists both, discovery refuses both.

## Review of `d71b7e5` (PR #15 branch; squash-merged as `7035762`)

Fixed host-only:

- **Scan limit.** The listing stopped after 65 raw entries, hidden folders and plain files included, so 60 packages beside 10 hidden folders gave a `scanned` catalog of 55. The walk now reads the whole listing and the limit counts package folders only. A catalog with more is `truncated`, with exact counts and the first 32 skipped names.
- **Buffer reads.** `read_asset_into` with a buffer over 64 KiB could write a growing file past 64 KiB. Every write now stops at `min(len(buf), 65536)` and the end check refuses the rest. Buffer types are checked.
- **`find()` reasons.** Spellings FAT cannot store and 8.3 aliases were reported as read errors. They are now `invalid`.
- **Docs.** Allocation per call and the register-before-`run()` contract are stated.

## Review of `8f950a6` (PR #15 branch; squash-merged as `7035762`)

Fixed host-only:

- **Allocation for small files.** `read_asset` and `read_shared` called `read(65537)` by default, and the pinned `py/stream.c` allocates that before reading, so a 10-byte asset needed 64 KiB of contiguous heap. They now ask for the reported size, continue short reads and refuse growth with `EAGAIN`. A heap-constrained fixture shows the difference.
- **Docs.** The allocations of the `_into` helpers are listed in full.

## Merge with S05

S05 (`ff2605c`) changed the shared S03 modules: in a disk-mode boot `zeniba_volumes.mount_boot()` releases the public volume, and `retry_public()` and `format_public()` refuse. S04 needed no code change. It already finds no volume when `public_available()` is false and never remounts. A fixture case now checks that in a disk-mode boot. S04 and S05 both extend the S03 image separately. The S04 image does not link S05's disk mode, and the merge leaves the S03 and S05 images and the S05 checks identical to `main`.
