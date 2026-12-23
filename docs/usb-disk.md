# Exclusive USB disk mode (S05)

Task S05 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) lets a computer copy apps and assets to the badge as a USB drive. Disk mode is a boot of its own: the badge resets into it, and in that boot no guest, board service or radio runs. The computer gets the [S03 public volume](volumes.md) and nothing else, and ejecting the drive resets the badge into its saved apps.

No badge has run this image. Everything below comes from the linked image, the pinned sources and host fixtures. [What still needs a badge](#what-still-needs-a-badge) lists the open retail observations.

## Behaviour

| Gesture | What happens |
| --- | --- |
| Cable plugged in during normal use | Power and the REPL. The drive appears with no medium (NOT READY, MEDIUM NOT PRESENT, no capacity). Apps, the worker and Wi-Fi keep running. Every READ10 and WRITE10 is refused before any data moves. |
| Launcher or recovery asks for disk mode (`zeniba_disk.request()`) | Stops guests through the caller's `stop()`, releases the public volume, then resets with the disk-boot flag set. |
| Double-tap RESET (two presses within one second) | The vendor `powman` constructor sets the same flag. The boot is the same as after a request. |
| Disk-mode boot | `/system` gets the refusing placeholder before `/` is mounted, as in every S03 boot. The private volume is mounted. The public volume is released without being read. `main.py` exports the disk and waits. |
| Eject on the computer | The eject's status goes out, then a watchdog reset 250 ms later boots normally with the saved apps. |
| USB cable unplugged while the battery powers the badge | The badge stays in disk mode. Reconnecting the cable exposes the public drive again. |
| RESET pressed once in disk mode, or power restored after a complete power loss | The badge boots normally. An interrupted write can leave the public FAT inconsistent. S03 attempts to mount it and offers recovery if the mount fails. |
| HOME/BOOT held while tapping RESET | The RP2350 boot ROM's `RP2350` drive, before any firmware runs. S05 links nothing that can change this. |

The badge leaves disk mode only on a real eject: the SCSI START STOP UNIT command with the eject bit set. The file manager's Eject, the `eject` command and UDisks `Drive.Eject` send it. `udisksctl power-off` removes the device on the computer without sending that command, so the badge stays in disk mode.

## Ownership

The public partition has one owner at a time. [`zeniba_disk.h`](../firmware/usbdisk/zeniba_disk.h) holds the state, which only moves forward within a boot:

| State | Firmware (`rp2.Flash`, S03 mounts) | USB host |
| --- | --- | --- |
| `FIRMWARE`, every boot's start | Reads and writes the partition | TEST UNIT READY, READ CAPACITY, READ10, WRITE10 and SYNCHRONIZE CACHE fail with 02/3A/00. Nothing is read or written. |
| `EXPORTED` | Any `rp2.Flash` read, write or erase that touches the partition returns `-EBUSY` | Blocks served, every WRITE10 erased, programmed and read back before its status |
| `EJECTED` | `-EBUSY` until the reset | 02/3A/00 again; the reset is pending |

`zd_export()` is the only way to `EXPORTED`. It refuses, leaving `FIRMWARE`, unless:

1. the boot is a disk-mode boot (`powman_wake_with_doubletap`);
2. no FAT filesystem is in the VFS mount table;
3. both supervisor slots are free (`zeniba_sv_occupant`);
4. the CYW43 driver never brought the radio up (`cyw43_poll` is NULL, so WL_ON was never raised).

`zeniba_disk.enter()` adds two checks in Python: the S03 state is `released`, and the P04 core 1 dispatcher is off. Without a reset nothing returns the state to `FIRMWARE`, so no firmware mount can overlap the host's.

S03 owns the transitions of `/system`; S05 adds one rule there. In a disk-mode boot `zeniba_volumes.disk_owned()` is true, so `mount_boot()` releases the volume instead of mounting it and reads nothing, `retry_public()` returns the released state, and `format_public()` raises `EBUSY` before touching flash. `zeniba_recovery` refuses `r`, `p` and `d` there. These Python checks give clear errors; the `rp2.Flash` gate is what enforces them.

### Stale FAT writers

FatFs can keep a pending writer after a failed close, and the P04 collector defers finalisers, so a FAT file object may try to write late. Three things keep that write off the host's partition:

1. **The handoff is a reset.** `request()` and double-tap RESET both reboot, and a reboot keeps no Python object or FatFs state. Before the reset `request()` releases the public volume, so a write that lands between the release and the reset still reaches a partition the firmware owns. Nothing is exported yet.
2. **The disk-mode boot never mounts the volume.** S03 releases it without reading. No FAT file object for the partition can exist unless other code mounts it, and `zd_export()` refuses while any FAT is mounted.
3. **The gate.** If code mounts the volume, opens a file and unmounts it before the export, the leaked file's close or finaliser reaches `rp2.Flash`, which returns `-EBUSY` while the host owns the partition. FatFs reports `EIO`, and nothing is erased or programmed.

`disk_mode.py` checks case 3 with sentinel data. A writer leaks across the export and is closed explicitly; a second one is dropped and collected. Both flushes are refused by the gate, the public partition stays byte-identical, and the sentinel appears nowhere in it.

What S06 and U01 need from S05 is only the existing contract. Close or flush public files, the Wi-Fi writer included, in the `stop()` passed to `request()`. Data still pending at the reset is lost, as with RESET. A late write cannot reach the host's copy.

### Where the rules live

| Path | Change |
| --- | --- |
| [`firmware/usbdisk/zeniba_disk.c`](../firmware/usbdisk/zeniba_disk.c) | State, export checks, `zd_firmware_access()` gate, statistics |
| [`firmware/usbdisk/msc_disk.c`](../firmware/usbdisk/msc_disk.c) | Replaces the port's `msc_disk.c`. Each TinyUSB callback asks `zd_state()`. The S02 block rules and busy retry are kept. |
| [`firmware/usbdisk/modzeniba_disk.c`](../firmware/usbdisk/modzeniba_disk.c) | `_zeniba_disk` and the badge's port hooks; `rp2.enable_msc()` calls `zeniba_disk_enable_msc()`, which raises unless the export succeeds |
| [`c/rp2-usb-disk.patch`](../experiment/usbdisk/c/rp2-usb-disk.patch) | The gate in `rp2.Flash` `readblocks`, `writeblocks` and erase; `rp2.enable_msc()` |
| [`c/tinyusb-msc-range.patch`](../experiment/usbdisk/c/tinyusb-msc-range.patch) | `tud_msc_rdwr10_check_cb()`: TinyUSB passes a READ10/WRITE10's LBA, block count and length before its data stage. Without it a WRITE10 that starts at the last block and runs past it writes that block before failing. |
| [`zeniba_disk.py`](../experiment/usbdisk/zeniba_disk.py), [`main.py`](../experiment/usbdisk/main.py), [`_msc.py`](../experiment/usbdisk/_msc.py) | The Python interface, the disk-mode boot, and a vendor `_msc` that asks for disk mode instead of exporting on top of a running badge |
| [`zeniba_volumes.py`](../experiment/volumes/zeniba_volumes.py), [`zeniba_recovery.py`](../experiment/volumes/zeniba_recovery.py) | `disk_owned()` and the refusals above; recovery offers `d`. Images without `_zeniba_disk` behave as before. |

### SCSI details

- READ CAPACITY reports 3,072 blocks of 4,096 bytes: the public partition only.
- A READ10/WRITE10 whose range leaves the disk, wraps past 2^32 or straddles the last block fails with 05/21/00 before any data moves. One whose transfer length is not its block count times 4 KiB fails with 05/24/00.
- The device has no write cache. MODE SENSE reports no caching page, a WRITE10's status goes out only after its sectors read back, and SYNCHRONIZE CACHE (10 and 16) passes while the host owns the disk.
- The S02 sense codes (03/0C/00 write error, 03/11/00 read error) and the command-scoped busy budget are unchanged.

## Interfaces

### U01: launcher, boot and recovery

| Call | Use |
| --- | --- |
| `zeniba_disk.request(stop=None, log=print)` | Disk-mode entry for the launcher. `stop()` must stop both slots through the supervisor and close every public file. The call then releases the public volume and resets. Does not return. Raises `OSError(EBUSY)` if the host already owns the volume. |
| `zeniba_recovery.disk_mode(log)` | Recovery's entry. It is also the menu's `d`. |
| `zeniba_disk.disk_boot()`, `state()`, `host_owns()`, `status()` | For a disk-mode screen. `status()` adds the C statistics and the S03 public state. |
| `zeniba_disk.run()` | `main.py` calls it in a disk-mode boot. It returns `False` after printing the reason if the export is refused. |

Check `zeniba_disk.disk_boot()` before anything else at boot and launch nothing when it is true. `main.py` does this today. The disk-mode screen is U01's: the S05 boot draws nothing, because the display service is one of the things it does not start. The [U01 image](launcher.md) draws it before `run()`.

### S04 and S06

Nothing changes for code that follows the S03 contract. In a normal boot the volume is `mounted` or a recovery state. In a disk-mode boot it is `released`, so `public_available()` is false and `require_public()` raises `ENODEV`. S04 discovery and S06 Wi-Fi saves then find no volume and must not retry. Writes to `/system/wifi.json` from the computer take effect on the next normal boot, after the eject.

## Host tests

`nix build .#checks.x86_64-linux.usbdisk-host-tests` builds [`firmware/usbdisk/tests`](../firmware/usbdisk/tests). `host_disk` includes the pinned TinyUSB MSC class driver with the S02 and S05 patches and stubs the USB device stack around it. It links the image's `msc_disk.c` unchanged, plus `zeniba_disk.c` and the S02 flash service on the simulated RP2350. Commands go in as CBWs through `mscd_xfer_cb()`, as the device stack delivers them:

- Normal boot with a cable: TEST UNIT READY, READ CAPACITY, READ10, WRITE10 (first and last block) and SYNCHRONIZE CACHE fail with 02/3A/00. No data moves, no sector is erased and no partition changes. An eject does nothing, and no port hook runs: no USB start, no reset, and guests and radio stay as they were.
- Export refused in a normal boot, and in a disk-mode boot while a FAT is mounted, a slot is occupied or the radio is up. Each refusal leaves the disk NOT READY.
- The export starts USB once, and capacity is 3,072 × 4,096.
- Firmware access refused for the first and last public sector, for ranges straddling either partition boundary and for all of flash. It is allowed for private, recovery and beyond.
- The last block is written and read back. It is on flash when the CSW arrives.
- Straddling and out-of-range requests: 2 blocks from the last, 16 from `last - 7`, past the end, wrapping at 2^32, and lengths that do not match 4 KiB blocks, including one whose 16-bit derived block size truncates to 4,096. Each fails with the right sense, moves no data and erases nothing.
- An 8-block write, then SYNCHRONIZE CACHE, then a read back. The private, reserved and lower partitions are unchanged. INQUIRY passes, and an unknown command fails with 05/20/00.
- The S02 busy retry: a write that stays busy fails with 03/0C/00, and the same command passes once the service is free.
- Eject: the CSW passes. The reset is requested once, from the callback, before the status is queued, with a 250 ms delay. Then TEST UNIT READY, READ10 and WRITE10 fail with 02/3A/00, a load and a second eject change nothing, and a new export is refused.
- After the reset the firmware owns the partition again and the disk is NOT READY.

Five mutants must fail `host_disk`:

- `range`: TinyUSB without the S05 patch. The straddling WRITE10 moves 4 KiB.
- `gate`: `msc_disk.c` serves blocks whatever the owner.
- `firmware`: the gate lets firmware through.
- `eject`: the eject leaves the host in charge.
- `export`: the FAT check is skipped.

`nix build .#checks.x86_64-linux.usbdisk-boot-tests` builds the pinned tree's unix port with the badge's `zeniba_disk.c` and `modzeniba_disk.c` (hardware hooks simulated by `_zeniba_disk._sim`). The S03 VFS, FAT and littlefs drivers are the same ones S03 tests with. The fake `rp2.Flash` asks the real gate, as the patched `rp2_flash.c` does. [`disk_mode.py`](../experiment/usbdisk/test/disk_mode.py) runs the image's `_boot_fat.py`, `main.py` and modules:

- Normal boot: public mounted, export and `rp2.enable_msc()` refused, `main.py` runs the app path, no USB start or reset.
- Launcher request: `stop()` runs first while the volume is still mounted. The volume is released with the placeholder at `/system`, one disk-mode reset follows, and the private partition is unchanged.
- Disk-mode boot: private mounted, public released with zero reads and zero writes of the partition, `/system` refuses with `ENODEV`, and the private volume gains no `system` entry. `main.py` starts no app, exports once and idles.
- While exported: `retry_public()` reads nothing, and `format_public()` raises `EBUSY` before touching flash. A second `mount_boot()` (soft reset) releases again. Recovery's `p` is refused before it asks, and the menu neither offers nor accepts `r`, `p` or `d`. A rogue `VfsFat` mount of the partition fails. `rp2.Flash` reads, writes and erases of the first and last public block return `-EBUSY` while private reads work. `request()` raises `EBUSY`. A soft reset stays in disk mode.
- Eject: `EJECTED`, one reset after 250 ms, export refused, the partition still refused until the reset. The next normal boot mounts with files intact.
- Stale FAT writers across the export: see [Stale FAT writers](#stale-fat-writers).
- Cold disk boot with an owner `system/wifi.json` on the private volume: the placeholder is at `/system`, the private directory is unreachable through it, writes under `/system` are refused, and the private volume is byte-identical.
- Refused disk boots: slot occupied, radio up, a FAT still mounted, core 1 running. Each prints the reason, starts no USB and leaves the volume released and untouched. `main.py` then shows recovery and runs no app.
- Corrupt public volume in a normal boot: the report points to disk mode, and the menu's `d` resets into it. The disk-mode boot exports without a mount attempt.

Six mutants must fail it:

- a disk boot that mounts the volume;
- format allowed while owned;
- `main.py` running apps in a disk boot;
- `request()` resetting without the release;
- recovery offering retry and format;
- no core 1 check.

[`session.py`](../experiment/usbdisk/test/session.py) then plays a computer against the badge's code on both sides of the cable. The badge alternates [`fw_step.py`](../experiment/usbdisk/test/fw_step.py) (boots on the unix port) with `host_disk replay` (TinyUSB, `msc_disk.c`, `zeniba_disk.c`, the flash service) over one flash image. The computer's FAT code is the host's own: mtools for copies, dosfstools for format and repair. It reads the disk through READ10 and edits that view with the tools. Every 4 KiB block they changed goes back as WRITE10 commands of up to 32 blocks, followed by SYNCHRONIZE CACHE and the eject. The cuts of the interruption sweep are independent, so `--jobs` runs that many at once, each on its own copy of the flash image. Each session:

1. **Copy and hash.** Provision (firmware format, saved selection), then the launcher request and a disk-mode boot. Copy `apps/clock/main.py` and a 256 KiB asset, sync and eject. The normal boot reads both with matching SHA-256, the private partition is byte-identical and the selection loads. The computer then reads both back over USB with matching hashes.
2. **Interrupted copy.** From a fresh baseline for every cut, the computer replaces the app and asset and adds `apps/ticker/main.py`. Power is lost after every one of the 83 blocks, in ascending block order (FAT and directories first) and data first. Each cut runs twice: once with the next block intact and once with it erased, as a loss between `zf_write`'s erase and program leaves it. Every outcome boots: the private partition is byte-identical and the selection loads. Repair goes back to disk mode, through recovery's `d` when the volume is unusable and the launcher's request otherwise. The computer runs `fsck.fat -a`, or `mkfs.fat` if needed, copies again and ejects. The next boot reads every file with its new hash.
3. **Host format.** `mkfs.fat -S 4096` from the computer. The volume mounts with `apps/` and `assets/` created by S03, private data and selection intact; a copy after it hashes correctly.
4. **Interrupted host format.** Power is lost as `mkfs.fat` writes block 0, leaving it erased. The badge reports `corrupt`, writes nothing and keeps the private partition. Recovery's `d`, a new format and a copy repair it.

### Results

From the flake check on the build host, 8 December 2026:

```
host_disk: 287 checks, ok; mutants range, gate, firmware, eject, export all fail
disk_mode: 84 checks, ok; 6 of 6 mutants fail
session: 5,057 checks, ok
  copy: 4 WRITE10 commands, 70 blocks
  interrupted copy: 83 blocks; 83 cut points x {intact, erased next block} x {ascending, data first}
  every cut: private byte-identical, selection loads, volume mounts or reports recovery, repair succeeds
  host format: mkfs.fat rewrites 7 blocks; mounts, private intact
```

The check's `session-log` classifies each file at every cut by its hash or read error. With zero blocks written and the next block intact, both write orders preserved the old app and asset. Erasing that next block already damaged the asset. After one completed block in ascending order, the old files survived if the next block was intact, and the app was missing if it was erased. In data-first order, the asset already failed its hash or read at that point. All interrupted copies in this fixture still mounted. The separate interrupted-format case exercised recovery after a failed mount. The exact outcomes depend on where mtools places the files and directory entries.

These are host results. The flash model has no timing or electrical behaviour, and the host tools are not a desktop OS's driver (see below).

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s05-usbdisk` inspects the linked image against S03 and writes `report.txt`, `xref.txt`, `layout.txt`, `memory.txt` and `picotool.txt`:

- identity, and `layout.py` on the S05 and S03 images;
- every frozen module, including `zeniba_disk.py` and the replacement `_msc.py`, with all string constants of `main.py`, `zeniba_disk.py`, `zeniba_volumes.py` and `zeniba_recovery.py` in the image; the vendor `.fsbackup` code is gone;
- every MSC callback is the strong definition from `msc_disk.c` and reaches `zd_state()`. `tud_msc_start_stop_cb` calls `zd_note_eject`, and READ10/WRITE10 keep `zf_msc_read`/`zf_msc_write`. `mscd_xfer_cb` calls `tud_msc_rdwr10_check_cb`. `rp2_tud_set_msc_ready` is gone;
- `rp2_flash_readblocks`, `rp2_flash_writeblocks` and `rp2_flash_ioctl` call `zd_firmware_access`. `rp2_enable_user_msc` calls `zeniba_disk_enable_msc`, which calls `zd_export`;
- `zd_export` calls each check. The guests check reads both slots. The radio check loads `cyw43_poll`'s address and the FAT check `mp_fat_vfs_type`'s. The USB start branches to `mp_usbd_init`;
- gestures: `zd_port_disk_boot` loads `powman_wake_with_doubletap`'s address. `powman_startup` is in the constructor table `runtime_init()` walks and stores that flag. `request()` reaches `powman_reset_into_msc`, which resets through `watchdog_reboot`. The eject's reset calls `watchdog_reboot` and nothing that sets the flag, so the next boot is normal;
- boot ROM: no `pico_bootsel_via_double_reset`, no `boot_double_tap_check` and no OTP write or access function is linked, so the firmware cannot change what BOOT+RESET does;
- no UF2 block writes the public or private partition, and every flash-service symbol has S03's size.

For the image built on 8 December 2026 from `850d0de` with this change, the UF2 SHA-256 was `78dd36ae8aa50edddf363ee99f08a96f497aaefef864c79cfedc9efe7c48fa9b` (3,051,008 bytes) and the audit passed 68 checks:

| Quantity | S03 | S05 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,523,556 B | 1,525,064 B | +1,508 B |
| Firmware partition free | | 572,088 B | |
| `.text` / `.rodata` | | | +1,184 / +320 B |
| Static SRAM (`.data` + `.bss`) | 229,932 B | 229,976 B | +44 B (state and statistics) |

The S03 image's own figures move slightly because S05 adds `disk_owned()` and the recovery entry to the shared S03 modules; rebuild before comparing digests. Any change under `firmware/` or `experiment/` changes them.

## Commands

```sh
nix build .#tufty2350-s05-usbdisk                       # image; fails on a layout violation
nix build .#checks.x86_64-linux.usbdisk-host-tests      # TinyUSB + msc_disk.c + flash service, mutants
nix build .#checks.x86_64-linux.usbdisk-boot-tests      # disk_mode.py, mutants, host sessions
nix build .#checks.x86_64-linux.tufty2350-s05-usbdisk   # artifact audit against S03
nix flake check                                         # everything
```

For a quicker loop, build the unix port with the module once (as in [volumes.md](volumes.md#commands), adding `USER_C_MODULES=$PWD/firmware/usbdisk/tests/unix` to the `make` of the port), then run `experiment/usbdisk/test/run.py` and `session.py` with the same `--src`/`--fakes` layout the check uses (`experiment/usbdisk/default.nix`). `sh firmware/usbdisk/tests/build.sh OUT TINYUSB_S05 TINYUSB_S02` builds `host_disk`.

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have been backed up.

1. Flash `zenibaos-s05-usbdisk.uf2` and record its digest. With apps running, plug the cable into a computer: the drive must appear without a medium, the console must keep printing and the apps must keep running.
2. From the REPL call `import zeniba_disk; zeniba_disk.request()`. The drive must appear with 12 MiB and the vendor files. Copy an app folder and an asset, compute their SHA-256 on the computer, eject. The badge must restart into its apps, and `hashlib` on the badge must give the same digests.
3. On battery power, press RESET twice within one second to enter disk mode. Start a large copy and unplug USB partway through. Reconnect the cable and check that the host sees the public drive again. Once host I/O has stopped, unplug the cable, press RESET once, and reconnect. Read the mount or recovery state with `zeniba_volumes.report()` at the REPL. Enter disk mode again to repair the copy (use recovery's `d` if needed).
4. In disk mode, format the drive from the computer (FAT, 4,096-byte sectors if offered). Eject and check that `zeniba_settings.load()` still returns the saved selection.
5. Hold HOME/BOOT and tap RESET: the `RP2350` boot ROM drive must appear.
6. Keep the console log, `zeniba_disk.status()` before each eject, the computer's OS and version, and the digests.

## What still needs a badge

| Question | Status |
| --- | --- |
| Double-tap RESET reaches disk mode on retail hardware: `powman_startup` timing, the 1 s window, the alarm that clears the flag | Linked and traced; vendor code unchanged; not run |
| HOME/BOOT plus RESET still enters the boot ROM, and no OTP setting (BOOT_FLAGS1 double-tap to BOOTSEL) on retail parts intercepts the double tap first | Image links no OTP or BOOTSEL-on-double-reset code; the parts' OTP was not read |
| `watchdog_reboot(0, SRAM_END, 250)` lets the eject's status reach the host, and the next boot is normal | Host-modelled; not run |
| The radio stays off in disk mode: WL_ON low from `cyw43_init()`, `cyw43_poll` NULL | Read from the pinned driver and the linked check; not measured |
| Desktop OS behaviour: Linux, macOS and Windows mount, copy, flush, eject and format through this MSC; their write order and write cache use | Modelled with mtools/dosfstools and replayed block writes; not observed |
| Copy throughput and erase stalls with the S02 per-sector service | Not measured |
| Power loss during a host write on real NOR | Modelled as whole-block cuts and an erased next block; not observed |
| A normal-mode cable on a host that sends READ10/WRITE10 without TEST UNIT READY | Host test only |

## Limitations

- FAT has no journal. A cable pulled mid-copy can leave lost clusters or a broken file. S05 keeps the private partition safe and keeps disk mode reachable for the repair; it does not repair the FAT itself.
- The S05 image's disk-mode boot shows no screen. The [U01 image](launcher.md) draws one.
- `request()` without a `stop()` relies on the reset to stop guests; files they had open and unflushed are lost, as with RESET.
- `powman.reset_into_msc()` and the vendor `import _msc` both reach the same disk-mode boot; neither stops guests first.
