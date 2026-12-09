# Launcher, boot and recovery (U01)

Task U01 of the [V1 plan](v1-implementation-plan.md#3-wearer-workflow-and-v1-acceptance) puts a firmware shell in front of the apps. It decides what a boot starts, lists the installed packages, launches them through the supervisor and takes the display back when an app is missing or fails. The shell, its recovery screen and its USB disk screen are frozen into the firmware partition, so they work whatever the public volume holds.

The U01 image is the first one that combines the storage tasks. It is the S05 image (S03 volumes and exclusive USB disk mode) with S04's package discovery, S06's saved Wi-Fi settings and close patch, and the shell. Its `main.py` runs the shell instead of the P08 lifecycle gate.

No badge has run this image. Everything below comes from the linked image, the pinned sources and host fixtures. [What still needs a badge](#what-still-needs-a-badge) lists the open retail observations.

## Boot

[`main.py`](../experiment/launcher/main.py) calls `zeniba_shell.main()`. The shell checks these in order and stops at the first that applies:

| Order | Condition | What happens |
| --- | --- | --- |
| 1 | Disk-mode boot: double-tap RESET, or a request from the launcher or recovery (S05) | The USB disk screen, then `zeniba_disk.run()`. Nothing else starts: no runtime, no guest, no radio. If the export is refused, the recovery screen opens. |
| 2 | C held while the badge starts | The recovery screen with "C was held at start". The saved worker, foreground and Wi-Fi stay off. |
| 3 | `zeniba_volumes.needs_recovery()`: the public volume is corrupt, unreadable or unmounted (S03) | The recovery screen. No app runs. |
| 4 | Ordinary boot | Saved worker, then saved foreground, then Wi-Fi |

The gesture is read from GPIO 10 with its pull-up before the input service claims the pins. HOME cannot be the gesture: holding HOME/BOOT during RESET enters the RP2350 boot ROM before any firmware runs, and U01 leaves that alone.

An ordinary boot runs in this order:

1. `zeniba_settings.load()` and `zeniba_wifi.boot_read()`, as S03 and S06 do. Both only read.
2. Each saved name is resolved with `zeniba_packages.find()`. A worker that is missing, invalid or unreadable is logged and skipped, and the boot continues with the foreground. Nothing claimed the worker slot, so there is nothing to release.
3. If anything resolved, `_zeniba.init()` and the core 1 dispatcher start. The worker is registered as app reference 2 and the foreground as reference 1, both before the first `run()`.
4. The worker is spawned by system code, so it is independent of any foreground. The shell then runs the dispatchers until the worker's `start()` has returned or failed, for at most 1,000 ms. A failed start comes back as a supervisor notice, and the supervisor frees the slot before the foreground launches.
5. The foreground launches. If it starts, it owns the display and the buttons. If it is missing or its `start()` raises, the launcher opens with the reason.
6. Only now does the network start: `_zeniba_net.init()`, the P07 service with the badge port, `zeniba_wifi.attach(svc, trust)` and `zeniba_wifi.start()`. `start()` returns at once, and the system loop polls the service and `zeniba_wifi.poll()` from then on. Association therefore never delays the first frame.

With no saved foreground the launcher opens with "No default app is chosen yet". With a saved worker and no usable foreground, the worker starts and the launcher opens.

The trust anchor for HTTPS is `/system/ca.der`, a DER certificate of at most 4,096 bytes on the public volume, read once when the network starts. Without it the service still joins, and HTTPS transfers fail certificate validation. S06 left the anchor's location to later tasks. This is U01's choice so a wearer can install one over USB, and U03 or U04 can move it.

## The system loop

After the boot, the shell runs one loop on core 0. Each pass polls the network service and `zeniba_wifi`, reads the buttons, runs the dispatchers for 5 ms and applies the supervisor's notices.

While an app is in front, presses of A, B, C, UP and DOWN go to the foreground as event `0x4201` with the mask of pressed buttons as its argument. HOME never reaches an app. It latches a Home request in the supervisor. The press takes effect once the foreground's current callback has returned, the supervisor holds the foreground, and the launcher opens with "Home". Launching an app from there replaces the held one, and the supervisor stops any worker the held app owned. An independent worker keeps running.

A notice that the foreground stopped for any reason other than replacement opens the launcher with the app's name and the reason, for example:

| Notice | Launcher text |
| --- | --- |
| `start()` raised | `raiser failed to start: ValueError at line 5` |
| A callback raised | `crasher raised: ValueError at line 6` |
| `_zeniba.EXIT` or `SystemExit` | `exiter exited` |
| Saved name not found | `foreground 'ghost' is missing: no package 'ghost' in /system/apps` |

The line number is the innermost traceback line the adapter reports. A worker that stops leaves its reason on the launcher under the title, for example `Worker: badworker failed to start: RuntimeError at line 6`, and the slot is free for another worker.

## Screens

The panel shows 160 × 120 pixels doubled, about 26 characters by 13 lines.

**Launcher.** The first line shows the worker in the slot and the link state. A reason, if any, follows in yellow. Then one row per package from `zeniba_packages.scan()`, in listing order, then "USB disk mode" and "Storage and recovery". Each package row ends with its tag: `FG` (foreground can launch), `WK` (worker can launch), `FG+WK` or `!`. The selected row's detail is at the bottom. For a usable package it says which buttons start which program. For any other it gives the S04 status and reason, for example `incompatible: needs a 296x128 mono1 display; this badge has 160x120 rgb565`.

| Button | Launcher action |
| --- | --- |
| UP, DOWN | Move the selection |
| A | Open the foreground program, or run the system row |
| B | Start the worker program as an independent worker |
| C | Scan the apps folder again |

B on a package while a worker runs shows "Worker slot busy". Stopping a worker is the process manager's job (U02).

**Recovery.** It shows the reason it opened and the S03 state of both volumes, then a menu. "Retry the app volume" appears only while the public volume is unusable. "Format settings volume" appears only while the private volume is unmounted.

| Item | Action |
| --- | --- |
| Retry the app volume | `zeniba_recovery.retry()`. On success the launcher opens. |
| USB disk mode | The [stop](#stopping-before-format-and-disk-mode), then `zeniba_disk.request()` |
| Format the app volume | A confirmation screen, the [stop](#stopping-before-format-and-disk-mode), then `zeniba_recovery.format_public()`. Private settings are kept. |
| Format settings volume | The same for the private volume |
| Open the launcher | The launcher, with whatever the public volume offers |

The confirmation screen erases only after three presses of B. Any other button cancels and writes nothing. In a disk-mode boot the menu leaves out retry, disk mode and the app volume format, because the USB host owns the public volume.

### Stopping before format and disk mode

S03 formats the public volume and S05 releases it only after every guest has stopped and every public file is closed. Recovery can be reached from the launcher while a worker and a held foreground still run, so both the app volume format and USB disk mode, from the launcher or from recovery, first go through `Shell.stop_guests()`:

1. If the runtime is up, it asks the supervisor to stop both slots and runs the dispatchers for up to 3,000 ms (`STOP_MS`) until both are empty.
2. Only if both slots are empty does it shut the network service down (`Service.shutdown()`, which ends every transfer and leaves the association). The network stays off until the next reset.
3. It returns whether both slots are empty.

If a slot is still occupied after 3,000 ms, for example because a callback never returns, nothing touches the volume. The format is refused with "An app did not stop, so nothing was erased." on the recovery screen. Disk mode is refused before `zeniba_disk.request()` releases the volume, with "An app did not stop; USB disk mode was refused.", and the badge does not reset. The app that did not stop and the network keep running, and RESET clears them.

Without a runtime, for example in recovery reached at boot or after a boot with no saved apps, no guest can run. The stop then only shuts down a network service that the boot started, and the format or disk mode goes ahead. Formatting the settings volume needs no stop: guests do not open the private volume.

The stop covers only the wearer menus in the shell. After Ctrl-C at the console, `zeniba_recovery.menu()`, S03's developer path outside the shell, can still format the app volume while core-1 guests are resident.

**USB disk mode.** "USB DISK MODE" with the instructions. The screen is drawn before `zeniba_disk.run()` exports the volume. After the eject it says "Drive ejected; restarting".

## Launching any listed package

Before U01, `_zeniba.register_package()` took app references 1 to 8 and refused every call once `_zeniba.run()` had started. A shell that registered packages at boot could therefore launch at most eight, and none added after the boot.

U01 changes one rule in [`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c). Registration before the first `run()` is unchanged. After it, `register_package()` accepts a call from system code on core 0 between `run()` calls while the supervisor reports no launch pending:

| Caller and state | Result |
| --- | --- |
| Before the first `run()` | Registered, as before |
| A guest, core 1, or inside `run()` | `RuntimeError("register after run(): system code only")` |
| System code while a launch is pending | `OSError(EBUSY)`. Run the dispatchers and try again. |
| System code with no launch pending | Registered |

`launch_pending` is a new supervisor query, [`Supervisor::launch_pending()`](../firmware/src/supervisor/mod.rs), exported as `zeniba_sv_launch_pending()`. It is true while a foreground app is queued, or while any occupant's `Launch` has not been handed to its dispatcher or not yet acknowledged. Those are the only times a dispatcher reads the registry. When it is false, nothing reads the entry being replaced. The next `Launch` reaches core 1 through the relay mailbox's spin lock, which orders the new registry entry before that read. A running instance already has its context and keeps the package it started with. `register()` for factories is unchanged.

The shell uses two references. A foreground launch registers the package as reference 1 and a worker launch as reference 2, each just after `find()` and `launch()` checked the package again. So the launcher can open any of the 64 packages a scan inspects, and a package copied over USB appears after the next scan without a reboot. The P05 and P08 experiments register before `run()` and behave as before.

A guest that spawns an owned worker by app reference gets whatever the reference names at that moment. The shell does not hand references to guests, so guests that spawn workers need a reference from system code first. That belongs to U02 and U04.

## For later tasks

| Task | Where | What to know |
| --- | --- | --- |
| U02 process manager and Home | `Shell.collect()`, `Shell.input()`, `Shell.open_launcher()` | U01 ships hold-on-Home, not stop-on-Home. Home holds the foreground and opens the launcher, and launching another app replaces it. Until then the held foreground, any worker it owns and its `after()` timers stay resident. U02 chooses between pause/resume and stop-on-Home, and owns verifying that a stopped foreground's child is cleaned up. The supervisor's `resume_foreground()` has no Python binding yet. `Shell.fg_gen`, `wk_gen`, `wk_label` and `worker_note` hold what each slot runs. The worker's owner is the supervisor's. A process manager stops through `_zeniba.stop(slot, generation)` as system code. |
| U03 settings and file browser | `zeniba_settings.save()`, `Shell.scan()` | Offer `catalog.foreground()` and `catalog.workers()`, saving `Package.id`. The boot picks up a new selection at the next reset. Deleting a package must not race a launch: the shell launches only from its own loop, so a browser that runs as a shell screen is serialized with it. Install `zeniba_wifi.facade()` into the settings app's module cache after its `start()` returns. |
| U04 reference apps | Event `0x4201`, `/system/ca.der` | Foreground apps receive button masks as event `0x4201`. A worker's HTTPS needs the trust anchor on the public volume. The network service object is `Shell.svc`. Hand a worker its facade as P08 does, through `_zeniba.modules(slot)`. |
| U05 qualification | `Shell.events`, the `ZenibaOS:` console lines | Every boot decision, launch, stop and link change goes to the console. `Shell.events` keeps the last 128 with their times and `Shell.notices` the last 32 supervisor notices. `main.py`'s loop is `Shell.loop()`. |

## Host tests

`nix build .#checks.x86_64-linux.launcher-host-tests` builds the pinned tree's unix port with the S03 storage drivers, S06's close patch, every import routed through the P05 loader (`_zltest`), the S05 `_zeniba_disk` with its hardware hooks simulated, and `_zsv`. `_zsv` exposes the host build of the Rust supervisor through the same `zeniba_sv_*` functions `zeniba_runtime.c` calls. A Python stand-in plays the C adapter around them in [`fake/_zeniba.py`](../experiment/launcher/test/fake/_zeniba.py): the dispatch loop, the registry with the U01 rule, package launches through `zl_context_new()` and `zl_load_entry()`, and `after()` timers on a virtual millisecond clock. Both slots run on one thread. Slot reservation, generations, ownership, stop rules, the Home latch, notices and `launch_pending()` are the real supervisor's.

[`shell.py`](../experiment/launcher/test/shell.py) writes real packages to the public FAT, boots each case through the image's `_boot_fat.py` and runs `zeniba_shell` with the stand-ins for the display and buttons, the network port and `_thread`. Presses go through the board stand-in's `poll()`, as the input service reports them. The clock app reads `rtc()` and redraws every second with `after()`.

- **Registration.** After `run()`, a reference registers with nothing pending. A pending worker launch makes `register_package` raise `EBUSY`, the shell's `register()` waits it out, and the running clock keeps the package it was launched with.
- **No worker selected.** The clock starts with the worker slot free, draws four new times in 3.2 s, and only the foreground was registered, before `run()`. Without a Wi-Fi file the radio never joins.
- **Missing worker.** The skip is logged, nothing claims the slot and the clock runs. Home, then B on Ticker starts an independent worker in the free slot, and A on the clock brings it back with the worker still running.
- **Raising worker.** The worker is spawned and has failed, with `RuntimeError`, before the foreground launches. The slot is free and its timer gone, the launcher shows the reason and the clock runs. The slot is then reclaimed as above.
- **Independent worker.** The worker is spawned and running before the foreground launches, and the launch order is worker, then foreground. Home holds the clock. Replacing it with an app that raises after start shows `crasher raised: ValueError at line 6`. An app that returns `EXIT` shows `exiter exited`. The worker is the same instance throughout and keeps counting.
- **Missing foreground.** The launcher names the missing package. The clock launches from it and ticks.
- **Raising foreground.** `raiser failed to start: ValueError at line 5` is on screen, the slot is free, the worker keeps running and the clock launches.
- **No selection.** The launcher says so, without starting the runtime, and launches the clock.
- **Listing.** 21 packages and the two system rows. Tags `FG`, `WK` and `FG+WK`. An e-paper package and an invalid manifest are marked and explained, and A on the e-paper package launches nothing. Twelve more packages each launch from the launcher and draw their own name, so more than eight distinct packages are registered after `run()`. The boot worker stays the same instance throughout, and B on a second worker is refused while it runs.
- **Recovery and disk mode.** A public volume with an erased boot sector opens recovery with no runtime, launch or radio. One B on the format confirmation writes nothing, another button cancels. "USB disk mode" releases the public volume and requests one disk-mode reset. The next boot, a disk-mode boot, draws the disk screen and exports the volume with no runtime started.
- **Disk mode from the launcher.** Both slots are free before the reset is requested.
- **Format from the launcher.** With the clock, Ticker and a joined network running, Home, "Storage and recovery" and the three-press format. When `zeniba_volumes.format_public()` is first called, both slots are free, the network service has left the association and nothing has been written. The launcher opens on the new volume with nothing restarted.
- **Format refused.** The same, with the worker's stop never completing. No `format_public()` call, no write and a byte-identical public partition. Recovery says nothing was erased, the volume stays mounted, and the worker and network keep running.
- **Disk mode refused.** "USB disk mode" from the launcher with the worker's stop never completing: no reset requested, the volume still mounted, the refusal on screen and the worker still running.
- **Disk mode from recovery without a runtime.** After a boot with no saved apps and a saved network, the launcher, "Storage and recovery", then "USB disk mode". The network service is shut down before the one disk-mode reset.
- **Gesture.** C held starts nothing and opens recovery, from which the launcher opens and the clock launches with no worker.
- **Wi-Fi.** With a saved network and an association that takes 2 s, the service is created and the join starts after the foreground runs. The selection is read before the launch. The clock ticks while joining, the link comes up after 2 s, and both apps keep running. With a network that never answers, the join fails at the service's 30 s deadline and the clock draws at least 30 different times meanwhile.
- **Format.** Three presses of B format a public volume whose boot sector is zero. Nothing is written after one or two. The launcher opens and the private partition is byte-identical.

[`run.py`](../experiment/launcher/test/run.py) then builds 18 mutants, each removing one safeguard from a copy of `zeniba_shell.py`. Each must fail a check that names its reason: foreground before worker, Wi-Fi before the foreground, disk boot not checked first, gesture ignored, unusable volume not sent to recovery, failed foreground keeping the display, a skipped worker ending the boot, launches using only the boot registration, registration not waiting out a pending launch, disk mode without stopping the apps, format without stopping the apps, format with a slot still occupied, disk mode with a slot still occupied, recovery's disk mode without the stop, an incompatible package launched, Home not latched, format after one press, and a worker's stop reason dropped.

The supervisor's own tests add `launch_pending_covers_every_unacknowledged_launch`: reserved, handed out and acknowledged launches, a failed start, a replacement queued behind its stopping foreground and owned worker, and a Home hold. `runtime-host-abi` checks the exported function around a launch and its acknowledgement.

### What the stand-ins do not show

The `_zeniba` stand-in is Python, not `zeniba_runtime.c`. Its register rule mirrors the C. The audit checks the linked C. Both slots run on one thread, so the tests do not show core 1 timing, a worker `start()` that outlasts the 1,000 ms wait while the foreground launches, or a collection during a launch. The display and buttons are stand-ins with the module's names and return values. The radio is a link that comes up after a set delay. No socket, TLS or DNS runs.

### Results

From a run on the build host, 9 December 2026:

```
shell: 150 checks, ok
mutants: 18 of 18 fail the fixture
u01 host tests: ok
supervisor-tests: 38 passed
runtime-host-abi: host_supervisor ok (launch_pending checks included)
```

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-u01-launcher` runs [`audit.py`](../experiment/launcher/audit.py) against the S05 image:

- identity: the version string and board name;
- `layout.py` on both images, and growth of at most 96 KiB;
- every frozen module, and every string constant of the shell and of the S03 to S06 modules it uses, in the ELF, so the frozen code is the tested source. `main.py` has no string constant. The audit checks that the shell's name is linked and S05's boot line is gone;
- every main-flash UF2 block in the firmware partition and none in the public or private partitions, with the shell, recovery, disk and boot modules in the flashed bytes;
- S05's gate: the three `rp2.Flash` block functions call `zd_firmware_access`, the MSC callbacks reach `zd_state`, and `zd_export` checks the boot kind, the FAT mount table, both supervisor slots and the radio;
- S06's fix: `file_obj_ioctl` stores zero to the file's FATFS pointer after a failed `f_close()`, and S05's does not;
- U01's rule: `zeniba_register_package` calls `zeniba_sv_launch_pending` and `mp_raise_OSError`, and the refusal text is linked;
- `file_obj_ioctl` is the only function whose size differs from S05, no function was added and static SRAM is unchanged;
- no synthetic network name or key from the fixtures is in the ELF, UF2 or link map.

The runtime rule is in `firmware/runtime`, so every image from P04 on carries it and their digests moved. Their audits pass unchanged.

For the image built on 9 December 2026 from commit `2f7ccbd` (this change on `main` at `6728b94`, S06), the UF2 SHA-256 was `886c82ef1f3370b48b2c3ba4ce74735f5af508a5bcbc86c2b5c9816dbb0225b7` (3,116,544 bytes), and the audit passed 61 checks. The S05 image it is compared with, rebuilt with the runtime rule, was `07034bab6a63277ecbb9919173de0ca4a0655d0745e98a4e380cde1737cd5f68`.

The bench `zeniba_s02.py`, frozen into S02 and every later image, now waits for core 1 to start before its first save. After that change (`main` at `5119984`), the U01 UF2 SHA-256 is `ffebae00ec94b8ce086f8a690b8515193f8d0406d1dc3150d0ed3667fbbc923d` (3,116,544 bytes) and S05's is `b9585afcdb06bb08f932c51c34d628dd867f0b1ecfeeed800de490c0fbc48e4b`. The audit passes the same 61 checks, and both images grew by 104 bytes of frozen bytecode:

| Quantity | S05 | U01 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,525,296 B | 1,557,980 B | +32,684 B (frozen bytecode, `.text` +8 for the S06 patch) |
| Firmware partition free | | 539,172 B | |
| Static SRAM | 229,976 B | 229,976 B | 0 |

Any change under `firmware/` or `experiment/` changes the digest. Rebuild and compare before a bench run.

## Commands

```sh
nix build .#tufty2350-u01-launcher                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.launcher-host-tests        # shell fixture and mutants
nix build .#checks.x86_64-linux.tufty2350-u01-launcher     # artifact audit against S05
nix flake check                                            # everything
```

For a quicker loop, build the port once and rerun the fixture. `experiment/launcher/default.nix` has the exact steps: the host supervisor library from `cargo build --release --features vm`, a `USER_C_MODULES` directory with links to `firmware/runtime/tests/unix/zeniba`, `firmware/usbdisk/tests/unix/zdisk` and `experiment/launcher/test/unix/zsv`, then `make` with `ZENIBA_RUNTIME_DIR` and `ZENIBA_SV_LIB` set, and `run.py` with the same `--src` and `--fakes` layout.

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have been backed up.

1. Flash `zenibaos-u01-launcher.uf2` and record its digest. With no selection saved, the launcher must appear with "No default app is chosen yet".
2. Enter USB disk mode from the launcher. Copy `apps/clock/main.py`, a worker-only package, a package whose `start()` raises, an e-paper-only package and twelve small foreground apps. Eject. The badge restarts into the launcher.
3. At the REPL, after Ctrl-C, run `import zeniba_settings as s; s.save("clock", None)`. Reset. The clock must appear with the worker slot free. Repeat with a missing worker name, then with the raising worker. Each time the clock must tick, and B on the worker package in the launcher must start a worker.
4. Save the worker and the clock. Reset with a `wifi.json` naming a network and with `/system/ca.der`. Record the console times of `foreground clock launched` and `Wi-Fi join started`. Unplug the access point and repeat: the clock must keep ticking.
5. Press HOME during the clock. The launcher must appear. Launch each of the twelve apps in turn. The worker must keep its instance number in the console log.
6. Save the raising app as the foreground and reset. The launcher must name the error and its line.
7. Hold C while pressing RESET. Recovery must appear and nothing saved may start. Choose USB disk mode, check the drive appears, eject.
8. Overwrite the public boot sector, as in the S03 bench steps. Recovery must appear. Format through the three-press confirmation, and check that the saved selection still loads.
9. Keep the console log, the screen photos and the digest.

## What still needs a badge

| Question | Status |
| --- | --- |
| The shell runs frozen on the rp2 port: imports, draws and reads buttons through the real board services | Frozen bytecode built and audited; host runs use the source with stand-ins |
| GPIO 10 reads low with C held after RESET, before the input service starts | Not run |
| The first frame's time after reset, the worker's 1,000 ms start window and the join starting after the foreground on the real timeline | Host virtual clock only |
| Registration after `run()` on the badge: core 1 picks up the new registry entry at the next launch | Linked and audited; the C path has not run |
| Screen legibility of the 26-character lines and wrapped reasons on the panel | Not seen |
| Scan time for 64 packages on QSPI flash, with the launcher open and a worker running | Not measured |
| Association, DNS and TLS with the trust anchor from `/system/ca.der` | Not run; the fixtures stop at the link state |
| The S05 disk screen staying up through export, copy and eject | Not run |

## Limitations

- Hold-on-Home. Home holds the foreground. It, any worker it owns and its `after()` timers stay resident until another app replaces it. Resume, stop-on-Home and the process manager are U02's.
- The launcher cannot stop a worker. B while one runs reports the slot busy.
- Boot waits up to 1,000 ms for the worker's `start()`. A worker whose `start()` takes longer starts the foreground anyway, and a foreground launch from the launcher waits up to 3,000 ms for registration until the worker's launch is acknowledged.
- A foreground whose `start()` runs longer than 3,000 ms keeps the display. Its stop notice opens the launcher when it ends. A callback that never returns needs RESET, and until then the app volume format and USB disk mode are refused.
- The recovery gesture is read once, before the input service starts. A C press after that is an ordinary button.
- The shell reads `/system/ca.der` once, when the network starts. A changed anchor applies after a reset.
- Safe start through the gesture leaves Wi-Fi off until the next normal boot.
