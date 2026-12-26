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

Only an ordinary boot (row 4) attaches the shell's [extensions](#extensions), after the board services start and the checks above have chosen it. A recovery boot, through the gesture or an unusable volume, runs no extension code. An extension that fails to attach is left out and the boot carries on. The board services start first, and the shell logs on the console what `board.init()` did with the RP2350 always-on timer that `time.time()` and TLS read — `clock kept`, `clock copied-from-pcf85063a` or `clock unset`, the words `_zeniba_board.clock_sync()` reports.

The gesture is read from GPIO 10 with its pull-up before the input service claims the pins. HOME cannot be the gesture: holding HOME/BOOT during RESET enters the RP2350 boot ROM before any firmware runs, and U01 leaves that alone.

An ordinary boot runs in this order:

1. The extensions attach. Then `zeniba_settings.load()` and `zeniba_wifi.boot_read()` run, as S03 and S06 do. Both only read.
2. Each saved name is resolved with `zeniba_packages.find()`. A worker that is missing, invalid or unreadable is logged and skipped, and the boot continues with the foreground. Nothing claimed the worker slot, so there is nothing to release.
3. If anything resolved, `_zeniba.init()` and the core 1 dispatcher start. The worker is registered as app reference 2 and the foreground as reference 1, both before the first `run()`.
4. The worker is spawned by system code, so it is independent of any foreground. The shell then runs the dispatchers until the worker's `start()` has returned or failed, for at most 1,000 ms. A failed start comes back as a supervisor notice, and the supervisor frees the slot before the foreground launches.
5. The foreground launches. If it starts, it owns the display and the buttons. If it is missing or its `start()` raises, the launcher opens with the reason.
6. Only now does the network start: `_zeniba_net.init()`, the P07 service with the badge port, `zeniba_wifi.attach(svc, trust)` and `zeniba_wifi.start()`. `start()` returns at once, and the system loop polls the service and `zeniba_wifi.poll()` from then on. Association therefore never delays the first frame.

With no saved foreground the launcher opens with "No default app set." With a saved worker and no usable foreground, the worker starts and the launcher opens.

The trust anchor for HTTPS is `/system/ca.der`, a DER certificate of at most 4,096 bytes on the public volume, read once when the network starts. Without it the service still joins, and HTTPS transfers fail certificate validation. S06 left the anchor's location to later tasks. This is U01's choice so a wearer can install one over USB. Neither U03 nor U04 moved it, so `/system/ca.der` is the trust anchor for V1.

## The system loop

After the boot, the shell runs one loop on core 0. Each pass polls the network service and `zeniba_wifi`, reads the buttons, runs the dispatchers for 5 ms and applies the supervisor's notices.

While an app is in front, presses of A, B, C, UP and DOWN go to the foreground as event `0x4201` with the mask of pressed buttons as its argument. HOME never reaches an app. It latches a Home request in the supervisor. The press takes effect once the foreground's current callback has returned, the supervisor holds the foreground, and the launcher opens with "Home". Launching another app from there replaces the held one, and the supervisor stops any worker the held app owned. A on the held app's own row instead shows `RESUME` and resumes that held instance: the same generation, its queued events first and then `EV_RESUMED` (`Shell.resume_row()`, which calls `resume()`), with the worker, B and every other row untouched. An independent worker keeps running.

A notice that the foreground stopped for any reason other than replacement opens the launcher with the app's name and the reason, for example:

| Notice | Launcher text |
| --- | --- |
| `start()` raised | `raiser failed to start: ValueError at line 5` |
| A callback raised | `crasher raised: ValueError at line 6` |
| `_zeniba.EXIT` or `SystemExit` | `exiter exited` |
| Saved name not found | `foreground 'ghost' is missing: no package 'ghost' in /system/apps` |

The line number is the innermost traceback line the adapter reports. A worker that stops leaves its reason on the launcher under the title, for example `Worker: badworker failed to start: RuntimeError at line 6`, and the slot is free for another worker.

## Screens

The panel shows 160 × 120 pixels doubled, 26 characters in a line. Every screen is drawn with [`zeniba_ui.py`](../experiment/launcher/zeniba_ui.py), a module without imports or state that is frozen beside the shell, so recovery and USB disk mode have it too. [Console design](console-design.md) describes the layout, the colours and the preview.

**Launcher.** Home shows six icons per page in a 3 × 2 grid. Packages appear in scan order, then system actions in registration order. Up and Down wrap in reading order. The frame marks the selection and the label below shows its name and role. A warning marks unusable packages. Press Home on the grid to toggle the status and details panel. Settings → Display → Home motion controls the short bounce on selection. A page change or rescan replaces the cached icons.

A rescan (C, Home, the return from an app, recovery or an extension screen) keeps the selected row: the shell finds it again by its package folder name or by its `add_row()` registration, so a delete from Files leaves Files selected. If the selected package is gone, the row number stays, or the first row if the list got shorter. Recovery has its own selection; leaving it, the launcher selects the row it was left on.

| Button | Launcher action |
| --- | --- |
| UP, DOWN | Move the selection |
| A | Open the foreground program, or run the system row; `RESUME` on the row of the foreground Home holds, which resumes that held instance instead of launching a new one |
| B | Start the worker program as an independent worker |
| C | Scan the apps folder again |

B on a package while a worker runs shows "Worker slot busy". Stopping a worker is the process manager's job (U02). A on the row of the foreground Home holds reads `RESUME` and resumes that held instance — the same generation, its queued events first and then `EV_RESUMED` — instead of launching a new one; the worker, B and every other row stay as they are. Inside an open `busy_begin()` section A there is still refused with "Busy; try again".

**Recovery.** It shows the reason it opened and the S03 state of both volumes, then a menu. "Retry the app volume" appears only while the public volume is unusable. "Format settings volume" appears only while the private volume is unmounted.

| Item | Action |
| --- | --- |
| Retry the app volume | `zeniba_recovery.retry()`. On success the launcher opens with "App volume mounted." |
| USB disk mode | The [stop](#stopping-before-format-and-disk-mode), then `zeniba_disk.request()` |
| Format the app volume | A confirmation screen, the [stop](#stopping-before-format-and-disk-mode), then `zeniba_recovery.format_public()`. Private settings are kept. The launcher then says "Formatted. Copy apps over USB disk mode." If it fails, recovery opens again with "App volume format failed" and the state. |
| Format settings volume | A confirmation screen, then `zeniba_recovery.format_private()`. The native network images, except the CTF image, stop the apps first, see [below](#stopping-before-format-and-disk-mode). The private volume holds the boot selection and, in images with SET01, the device preferences (`/zeniba/device.json`). The confirmation says it erases "the settings volume (boot apps, device preferences)". The launcher then says "Boot apps and preferences erased. Apps kept.", or recovery says "Boot apps and preferences erased." if the app volume is still unusable. If the format fails, recovery opens again with "Settings format failed" and the state. Until UI01 a failed one opened the launcher and claimed success. |
| Open the launcher | The launcher, with whatever the public volume offers |

The confirmation screen has a coral title bar, names the volume in double size and fills one of three boxes for each press. It erases only after three presses of B. A, C, UP or DOWN cancels and writes nothing. In a disk-mode boot the menu leaves out retry, disk mode and the app volume format, because the USB host owns the public volume.

### Stopping before format and disk mode

S03 formats the public volume and S05 releases it only after every guest has stopped and every public file is closed. Recovery can be reached from the launcher while a worker and a held foreground still run, so both the app volume format and USB disk mode, from the launcher or from recovery, first go through `Shell.stop_guests()`:

1. If the runtime is up, it asks the supervisor to stop both slots and runs the dispatchers for up to 3,000 ms (`STOP_MS`) until both are empty.
2. Only if both slots are empty does it shut the network service down (`Service.shutdown()`, which ends every transfer and leaves the association). An exception from `shutdown()` is logged and the service is dropped anyway. The network stays off until `start_defaults()` or the next reset.
3. It returns whether both slots are empty.

If a slot is still occupied after 3,000 ms, for example because a callback never returns, nothing touches the volume. The format is refused with "An app did not stop, so nothing was erased." on the recovery screen. Disk mode is refused before `zeniba_disk.request()` releases the volume, with "An app did not stop; USB disk mode was refused.", and the badge does not reset. The app that did not stop and the network keep running, and RESET clears them.

Without a runtime, for example in recovery reached at boot or after a boot with no saved apps, no guest can run. The stop then only shuts down a network service that the boot started, and the format or disk mode goes ahead. In V1 the settings format does not stop the apps.

The native network images, except the CTF image until after 40C3, add two things:

- The settings format stops both slots too (`Shell.stop_apps()`), and is refused with the same text if one does not stop. The apps are not started again, also when the format fails. The network stays on, because the saved networks are on the app volume.
- Both formats close the files that the stopped apps left open before they erase (`Shell.drop_files()`). Without that, a late close writes into the new volume or erases a part of it, see [Files that a stopped app left open](file-access.md#files-that-a-stopped-app-left-open).

USB disk mode does not need the second step: it resets the chip before the computer gets the volume, so no file object is left. Sleep does not have it either, and there it is missing. A file that a stopped app left open closes late, after the wake. If the restarted app has saved the same file by then, the old data replaces the new. This is an [open finding](file-access.md#open-finding-a-stopped-apps-file-when-the-app-starts-again-or-its-package-is-deleted). In both, data that an app has not saved can be lost.

A worker that is busy in a loop can delay Sleep. In the emulator the first Sleep press was refused in both runs with such a worker, because it took more than 3 s to stop, and the second press worked. It is not known whether a badge does the same.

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

In V1, `launch_pending` is a new supervisor query, [`Supervisor::launch_pending()`](../firmware/src/supervisor/mod.rs), exported as `zeniba_sv_launch_pending()`. It is true while a foreground app is queued, or while any occupant's `Launch` has not been handed to its dispatcher or not yet acknowledged. Those are the only times a dispatcher reads the registry. When it is false, nothing reads the entry being replaced. The next `Launch` reaches core 1 through the relay mailbox's spin lock, which orders the new registry entry before that read. A running instance already has its context and keeps the package it started with. `register()` for factories is unchanged.

The table is the V1 rule. In the native network images a launch blocks only its own reference: a worker starting on reference 2 leaves reference 1 free for a foreground app. `register_package()` there asks `zeniba_sv_launch_pending_for(app)`, which is true while a queued or unacknowledged launch uses that reference, and raises `OSError(EBUSY)` only then. A dispatcher reads an entry only while running a launch of it, so replacing another entry cannot be seen by it. [`launch-pending-runtime.patch`](../experiment/netnative/patches/launch-pending-runtime.patch) makes the change in those builds; V1 does not contain it.

The shell uses two references. A foreground launch registers the package as reference 1 and a worker launch as reference 2, each just after `find()` and `launch()` checked the package again. So the launcher can open any of the 64 packages a scan inspects, and a package copied over USB appears after the next scan without a reboot. The P05 and P08 experiments register before `run()` and behave as before.

Once a launch has been acknowledged, and the shell has taken its started or failed notice, the shell registers the reference it used again with the package root and an empty entry. The loader refuses an empty entry, so a guest that spawns reference 1 or 2 gets a worker that fails to start with `ValueError` and runs no code. In V1 the registration is refused while any launch is pending, and in the native network images while a launch using that reference is pending. Either way it cannot overtake the launch that used the reference. The shell tries again after the next notices. In the native network images it goes on to the other reference first; the V1 shell stops at the first refusal. It also clears reference 1 when it registered a foreground and then gave the launch up. Every shell launch registers its reference just before the launch, so nothing in the shell launches from a cleared reference.

A guest that spawns an owned worker by app reference gets whatever the reference names at that moment. The shell therefore keeps a third reference, `OWNED_REF` (3), pointed at the launching foreground's own worker entry ([owned workers](#reserved-rows-and-owned-workers)).

## A stuck app (native network images)

The native network images (`tufty2350-netnative`, `-netnative-full`, `-ctf`) watch HOME from a 50 ms timer interrupt, so it works while the VM never returns to the shell. The timer counts only while HOME is down and one callback on core 0 has not returned: a foreground callback, a scheduled one (`machine.Timer`, pin, socket and BLE handlers, `micropython.schedule`) or a finaliser of the app. Each is timed on its own, so a chain of short callbacks never adds up, and a callback scheduled inside a foreground one counts as part of it. System work that runs through the scheduler (USB, the network link, Bluetooth, the stop relay) is not timed and is never interrupted. Neither are Python callbacks that this system work calls directly, such as those of an app's own `machine.USBDevice`. A responsive app returns between samples, so a long press keeps its present meaning, and C at start-up and double-tap RESET are unchanged.

| HOME held in one callback | What happens |
| --- | --- |
| 2 s | A `KeyboardInterrupt` in the app. If it leaves the callback, the app is stopped and the launcher says it did not respond. The HOME press of the hold is dropped. An app can catch it. |
| 4 s | A [VM abort](https://github.com/micropython/micropython/blob/v1.29.0/py/scheduler.c), then an ordinary soft reset. No Python runs on the way out, so `except` and `finally` cannot stop it, and open files get what any soft reset gives them. The badge boots as usual. |
| Released after 10 s | A watchdog reboot, for a native call that never returns to the VM or a scheduled callback that catches the interrupt. The next boot prints `Rebooted: an app did not respond while HOME was held`. It is not a [panic record](panic-recovery.md). The reboot waits for the release (two released samples in a row), because HOME is also BOOTSEL. |

The abort waits while the scheduler is locked. That covers the files lock and the [file system lock](file-access.md) of core 0, the finalisers and scheduled callbacks. Block device calls (`rp2.Flash`) raise no pending exception and take no abort, so a FatFs or littlefs operation is never cut between two blocks. A scheduled callback runs with the scheduler locked: the 2 s interrupt reaches it, ends that run only (the scheduler prints the exception, and the app is not stopped), and if it catches that, the 4 s abort is held back and only the 10 s reboot ends it. If a foreground callback is stuck and a scheduled one happens to run inside it at 2 s, the scheduled one takes the interrupt. The stuck app then gets the 4 s abort, without the message in the launcher. Code with interrupts off and `hard=True` handlers that never return are reached only by RESET. A periodic timer that hangs on every run is interrupted each time and never reaches 10 s: press RESET and hold C.

A saved app that hangs in every boot starts again after the reset. Hold C while the badge starts (or during the soft reset) to open recovery, which starts no saved app.

The abort reaches core 0 only. A worker that is still stopping after 3 s gets `KeyboardInterrupt` three times, 500 ms apart. If it still runs, the launcher or recovery screen says `Worker did not stop`, with A to restart the VM and B to go back. Nothing restarts on its own, and core 1 is never reset alone: the soft reset asks its thread to exit and reboots the whole chip if it does not. A live foreground app keeps the display until HOME opens the launcher.

The host checks are `netnative-stuck-app-tests` (timing, reboot record and a real VM abort on the unix port) and `netnative-shell-workflow` (the screens). The runtime glue has no host test, and no badge has run it.

### Bench procedure (not run)

Use a `tufty2350-netnative` badge with the USB console open. Install throwaway apps whose `start()` or `on_event()` does each of these, then hold HOME:

1. `while True: pass`: the launcher says the app did not respond, after about 2 s.
2. A loop inside `try: ... except: pass`: nothing at 2 s, a soft reset at 4 s, then a normal boot.
3. A loop that writes and closes a file on the public volume: after the reset the volume mounts and the last complete file is intact. Repeat 20 times.
4. A responsive app, HOME held 30 s: only the usual Home.
5. `start()` creates a one-shot `machine.Timer` whose callback loops and returns: the callback gets `KeyboardInterrupt` after about 2 s. Repeat with the loop inside `try: ... except: pass` in a `while True`: nothing at 4 s, and releasing HOME after 10 s reboots the badge without entering BOOTSEL.
6. A worker that loops in `try/except`, then stop it: the offer appears in the launcher, A restarts.

## For later tasks

U02, U03 and U04 extend the shell without editing [`zeniba_shell.py`](../experiment/launcher/zeniba_shell.py). Each adds a frozen module under its own `experiment/<dir>/` and the lines in `flake.nix` that freeze it. The interface below is the contract between them. It changes only in a PR that lands before the tasks that depend on the change.

### Extensions

The shell knows five module names, `EXTENSIONS = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")`, and tries them in that order. Only an ordinary boot imports them, once the disk-mode check, the recovery gesture and the volume check have chosen it, and before the saved selection loads. A recovery-gesture boot and a boot into recovery because the public volume is unusable run no extension code, so an `attach()` that raises or never returns cannot keep recovery from opening. Recovery opened later from the launcher shows its core rows only. A module that is not in the image is skipped without a log line. For one that is, the shell calls `mod.attach(shell)`, and `attach()` registers rows, screens and hooks. If the import fails for another reason, or `attach()` raises, the shell logs it, removes everything that module registered and carries on. A broken extension loses its own feature. The saved apps still start, and recovery and USB disk mode still open. `Shell.extensions` lists the modules that attached. A hook or `attach()` that never returns does stop an ordinary boot. Only RESET with the gesture gets past it.

Every hook, row action and screen method runs on the shell's loop on core 0, between `_zeniba.run()` calls. None runs inside a guest callback, and `emit()` refuses to call hooks while an instance is bound. The shell calls each hook at most once per event. A hook that raises is logged and skipped, and the shell applies the event anyway. A hook that takes longer than 20 ms (`HOOK_SLOW_MS`) is logged. Python cannot preempt a hook, so keep each one short. The buttons, the network poll and both dispatchers wait for it. Calls that wait, such as `stop_slot()`, are bounded by their own timeouts and run the dispatchers while they wait. Hooks may nest, for example a `notice` hook that stops a slot, up to four levels. Notices can then be applied out of order. A hook that calls `stop_slot()` from inside `collect()` applies the stop's notice before the shell has finished the notices it was handling, and an outer `notice` or `started` hook can run after an inner one for a later notice. Key any state on `(slot, gen)`, never on arrival order, and treat a notice for a generation that is no longer in `procs` as already handled.

### The interface

| Call | What it does |
| --- | --- |
| `add_row(order, label, action, detail="")` | A launcher row after the packages. Rows sort by `order`, then by registration. A or B on the row calls `action(shell, keys)`. `detail` is a string or `detail(shell)`, shown at the bottom. An action that raises leaves "`label` failed" on the launcher. |
| `say(text, good=False)` | Sets the message the launcher and recovery show. It is drawn as an error unless `good` says that it reports a success. `open_launcher(why, good=False)` takes the same flag for its reason. |
| `add_screen(mode, screen)` | A screen for `shell.mode == mode`. The shell calls `screen.draw(shell)` when `shell.dirty` is set and `screen.key(shell, keys)` for every press, with HOME as bit `0x20`. `open_screen(mode)` shows it. A screen that raises returns the wearer to the launcher with the reason. The modes `app`, `launcher`, `recovery`, `confirm` and `disk` are the shell's own. |
| `on(event, fn)` | Adds a hook. The events are below. |
| `procs` | `{FG: Proc or None, WORKER: Proc or None}`. A `Proc` has `gen`, `pkg_id`, `label`, `role` (`"foreground"` or `"worker"`), `owner_gen` (the owning foreground's generation, 0 for an independent worker) and `held`. The shell updates it from its own launches and from the supervisor's notices. |
| `stop_slot(slot, gen, wait_ms=STOP_MS)` | Asks the supervisor to stop that instance as system code and runs the dispatchers until the slot no longer holds it, for at most 3,000 ms. The shell expects the stop, so its notice opens no error screen. A foreground in front gives way to the launcher with no reason. Stopping a foreground also stops the worker it owns. Returns whether `gen` is gone. |
| `affected(pkg_id)` | `[(slot, gen, why)]` for the package's running instances, foreground first: its foreground, running or held, the worker that foreground owns, and its independent worker. `why` is `"foreground"`, `"held foreground"`, `"worker owned by <label>"` or `"worker"`. |
| `stop_package(pkg_id)` | `stop_slot()` for each entry of `affected()`. True once none is left. |
| `quiesce()` | Stops both slots and then the network service through `stop_guests()`. The service's `shutdown()` ends every transfer and leaves the association. True only with both slots verified empty and the service gone. The stops are expected, so no error screen opens. |
| `start_defaults()` | Reloads the saved selection, starts it with `start_saved()` as a boot does (worker, then foreground) and starts the network again. Each new instance has a higher generation than any before it. If a foreground is still live, the shell points `OWNED_REF` at the new package's worker only after the worker spawn, just before the new foreground launches. After a recovery-gesture boot (`Shell.safe`) it starts the saved apps but not the network, which stays off until the next ordinary boot. No extension is attached in such a boot, so only system code can call it then. Returns False, having done nothing, while a `busy_begin()` section is open, and True otherwise. |
| `busy()` | True while the shell is launching or stopping, while a `busy_begin()` has no matching `busy_end()`, or while a slot is starting or stopping. That covers every moment the supervisor's `launch_pending()` is true. |
| `busy_begin()`, `busy_end()` | Open and close a section, such as U03's deletion. While one is open, `busy()` is true and the shell's own `launch()` and `start_defaults()` refuse with no side effects: no registration, hook, launch or change to the slots. `launch()` returns False and logs the refusal, and A or B on a launcher package shows "Busy; try again". A `busy_end()` without an open section is ignored. |
| `resume()` | `_zeniba.resume()` for the foreground. True for any live foreground, held or not, and False when none is live. A held app is in front again, its queued events run, and then it receives `EV_RESUMED`. |
| `resume_row()` | A on the launcher row of the foreground Home holds (the `RESUME` key): `resume()` for that held instance, and the launcher clears its message. True when the hold ended; "Nothing to resume" when none is live. The worker and every other row stay as they are. |
| `EV_RESUMED` (`0x4202`) | The event kind, argument 0, that a foreground receives when `resume()` ends a Home hold. The shell posts it after resuming, so it arrives after the events queued during the hold. A foreground that keeps its display state in memory should redraw on it, because a shell screen may have drawn over the panel while it was held. A `resume()` of a foreground that was not held posts nothing. |
| `OWNED_REF` (3) | The app reference a foreground passes to `_zeniba.spawn_worker()` for a worker it owns. See below. |

`stop_all()` and `stop_guests()` keep their U01 behavior. Disk mode and the app-volume format still stop through them, and still refuse to touch the volume while a slot is occupied. After `stop_guests()` or `quiesce()` the network stays off until `start_defaults()`, or the next reset.

### Events

| Event | Arguments | When |
| --- | --- | --- |
| `notice` | `n = (kind, slot, gen, reason, detail)` | After the shell has applied each supervisor notice |
| `started` | `slot, gen, proc` | When an instance's `start()` has returned. A worker the shell did not spawn is one a foreground spawned, and its `Proc` takes the owner's package and label. |
| `home` | `gen` | When a Home press has taken effect and the supervisor holds foreground `gen` (0 if none was live). Return True to claim it. |
| `before_launch` | `role, pkg` | Before the shell registers a package for launch, from the launcher or a boot. `pkg` is the S04 `Package`. |
| `step` | none | At the end of every pass of the system loop |
| `blank` | none | When the [auto blank](#input-idle-and-the-backlight-set00) has turned the backlight off |
| `wake` | `why` | When an auto-blanked panel is lit again: `"press"` for the wake press, `"screen"` when the screen or a `keep_awake()` owner no longer allows it dark |

Only one hook may claim `home`. A second `on("home", ...)` raises `ValueError`, and the extension that made it is dropped if it did so in `attach()`. The Home latch itself is unchanged. While an app is in front, HOME calls `_zeniba.press_home()`. The supervisor holds the foreground once its current callback returns, and `take_home()` reports the held generation once. Only then does the shell call the `home` hook, with the foreground already held. The hook may open a screen, stop the app (stop-on-Home) or call `resume()` (pause). The shell marks `procs[FG].held` before the call. If no hook claims the press, or the hook raises, U01's hold-on-Home applies: the foreground stays held and the launcher opens with "Home". The press that a hook answers with a screen is not delivered to that screen again.

### Reserved rows and owned workers

| Range | Owner |
| --- | --- |
| 100–199 | U02 process manager |
| 200–299 | U03 Settings menu (200) and file browser. A new settings page goes [into the menu](settings-files.md#adding-a-settings-page), not here |
| 300–399 | U04 reference apps and power |
| 900 | USB disk mode (shell) |
| 910 | Storage and recovery (shell) |

Before each foreground launch, from the launcher or a boot, the shell points `OWNED_REF` at that package's own worker entry. A boot does this before the first `run()`. When `start_defaults()` replaces a live foreground, it does so after the worker spawn and immediately before the launch, so the old foreground, which keeps running while the new worker starts, cannot spawn the new package's worker. A foreground can then start the worker of its own package with `_zeniba.spawn_worker(OWNED_REF)`, and the supervisor records it as the owner, which `_zeniba.owner(WORKER)` reports. If the package has no worker and the reference still names another package's worker, the shell registers the package root with an empty entry, which the loader refuses. The spawn then fails to start with `ValueError` and runs no code. If the reference has never named a worker, the shell leaves it unregistered and the spawn fails with "no registered app". The supervisor stops an owned worker with its owner, so replacing or stopping the foreground ends it. References 1 and 2 name an empty entry once each shell launch has been acknowledged ([launching](#launching-any-listed-package)), so a guest's `spawn_worker(1)` or `spawn_worker(2)` fails to start and runs no code. A guest can therefore start only its own package's worker. This needs no runtime change. The runtime still accepts a guest's spawn of any reference. Until the clearing registration succeeds, a spawn of 1 or 2 reaches the package the shell has just launched. That is from the launch until the first `collect()` after its acknowledgement, longer only while another launch is pending (V1), or another launch of the same reference (native network images).

### What each task builds on

| Task | Where | What to know |
| --- | --- | --- |
| U02 process manager and Home | `procs`, `affected()`, `stop_slot()`, `on("home")`, `resume()`, `_zeniba.owner()`, `_zeniba.queued()` | Rows 100–199 and one screen. Show both slots from `procs` and the owner from `owner_gen`. Stop through `stop_slot()` only. The `home` hook decides between pause/resume and stop-on-Home. `_zeniba.queued(slot)` counts the events waiting for a held foreground. `_zeniba.stats()["ipc"]` holds the S01 counters for the queued-IPC measurement. |
| U03 settings and file browser | `stop_package()`, `affected()`, `busy()`, `zeniba_settings.save()` | Rows 200–299. Before deleting a package, list `affected()` for the confirmation, check `busy()`, hold `busy_begin()`/`busy_end()` around the deletion and stop with `stop_package()`. A browser that runs as a shell screen is serialized with launches, because the shell launches only from its own loop. Offer `catalog.foreground()` and `catalog.workers()` and save `Package.id`. Set the RTC with `_zeniba_board.rtc_set("YYYY-MM-DD HH:MM:SS")`. |
| U04 reference apps and power | `quiesce()`, `start_defaults()`, `add_screen()`, `OWNED_REF`, events `0x4201` and `0x4202`, `Shell.svc` | Rows 300–399. Sleep is `quiesce()`, then the backlight. Wake is `start_defaults()`, which starts the saved worker and foreground with new generations and joins the network again. Foreground apps receive button masks as event `0x4201` and `EV_RESUMED` (`0x4202`) after a Home hold ends. A worker's HTTPS needs the trust anchor `/system/ca.der`. See the blanking and network facade patterns below. |
| SET01 settings menu and later settings pages | [Input, idle and the backlight](#input-idle-and-the-backlight-set00), `Shell.board`, `Shell.svc`, `Shell.wifi`, `Shell.net_note`, `zeniba_settings` | Pages are extension screens. Opt into repeat with `screen.repeat`, keep a live preview lit with `screen.awake` or `keep_awake()`, register with [`zeniba_prefs.add_page()`](settings-files.md#adding-a-settings-page) and keep choices in [`zeniba_device`](display-settings.md#the-preference-file). `zeniba_display` owns `set_level()`, `set_auto_blank()` and the dim; SET07's automatic brightness in `zeniba_power_page` also calls `set_level()` while it is on. |
| U05 qualification | `Shell.events`, the `ZenibaOS:` console lines, `EV_RESUMED` | Every boot decision, launch, stop, link change and extension failure goes to the console. `Shell.events` keeps the last 128 with their times and `Shell.notices` the last 32 supervisor notices. `main.py`'s loop is `Shell.loop()`. The app author guide documents `0x4201` (buttons) and `0x4202` (`EV_RESUMED`, redraw after a Home hold). |

**Blanking (U04).** Blank the panel with a screen: `add_screen("blank", screen)` in `attach()`, then `open_screen("blank")` and the backlight off. While the mode is not `app`, the screen receives every press, HOME included, through `screen.key(shell, keys)`, and the foreground receives none. The foreground keeps running and its timers keep firing. The shell does not stop its frames reaching the panel, which stays dark only because the backlight is off. The screen consumes the wake press: in `key()`, restore the backlight and call `shell.resume()` or `open_launcher()`. The press is not delivered to the app. Use `quiesce()` instead when the apps must stop.

**Network facade (U04).** The loader shows a worker only its own module cache, so system code hands it the network facade. Do it in the `started` hook for the worker's slot and generation: put the facade into `_zeniba.modules(WORKER)`, then post a start event with `_zeniba.post(WORKER, gen, kind, 0)`. The worker must not use the network before that event arrives. On the badge, core 1 may already be running the worker's callbacks when the shell takes the `started` notice, so the worker can only rely on the facade being there once the event arrives. This is P08's pattern: [`adopt_worker()`](../experiment/lifecycle/zeniba_p08.py) and the worker in [`zeniba_p08_apps.py`](../experiment/lifecycle/zeniba_p08_apps.py), described in [the lifecycle gate](lifecycle-gate.md).

### Input, idle and the backlight (SET00)

SET00 adds what the settings pages need from the shell: held-button repeat for navigation, idle time, an auto blank that keeps everything as it was, and a fixed backlight for recovery and disk mode. It adds no row, screen or setting. With no extension using it, the shell behaves as before: no button repeats, the panel never blanks by itself and the only backlight changes are the 230 of recovery and disk mode, described below.

| Call or attribute | What it does |
| --- | --- |
| `screen.repeat` | A mask on an `add_screen()` screen. Of the buttons it names, only A, C, UP and DOWN (`REPEAT_KEYS`) repeat. While one of them stays held after a press on that screen, the shell calls `screen.key(shell, keys)` again after 400 ms (`REPEAT_DELAY_MS`) and then every 120 ms (`REPEAT_MS`), with `Shell.repeating` true during the call. Without the attribute nothing repeats. |
| `Shell.repeating` | True only inside a repeated `key()` call, so a page can tell a repeat from a press, for example to step faster or to refuse a repeated A. |
| `idle_ms()` | Milliseconds since the last button edge, press or release, repeated key or `touch()`. |
| `touch()` | Counts as wearer activity. The auto blank starts counting again. |
| `set_auto_blank(ms)` | Turns the backlight off after `ms` of idle time. 0, the default, turns the auto blank off. Another value raises `ValueError`. `Shell.auto_blank_ms` holds the setting. |
| `screen.awake` | True, or `awake(shell)` returning True, keeps the panel lit while that screen shows: a live preview, a destructive confirmation or a page that is busy. An `awake()` that raises counts as True and is logged. |
| `keep_awake(owner, on=True)` | Holds the panel lit, and lights it if it is blanked, until `keep_awake(owner, False)`: for work that is not tied to one screen. |
| `Shell.blanked` | True while the auto blank has the panel dark. |
| `set_level(level)` | The wearer's backlight level, 1 to 255. It applies at once unless the panel is blanked or recovery or disk mode shows. Another value raises `ValueError`. `Shell.level` is None until something sets it, and the shell then uses 230. |
| `restore_level()` | Applies the wearer's level again, the saved-level restoration hook. The shell calls it when it leaves recovery or disk mode. An extension calls it after it has changed the backlight itself. |
| `light(level)` | Sets the backlight through `_zeniba_board.backlight()` when the display works, and logs an exception instead of raising it. |
| `BACKLIGHT_BOOT` (230) | The board's own level, which recovery, the erase confirmation and the USB disk screen always use. |

**Repeat.** Only extension screens repeat, and only buttons pressed on that screen. A press on the launcher that opens a page, or a press on a page that opens another page or the same page again, does not repeat on the page it opened, however long the button stays held. B and HOME never repeat, two buttons pressed together do not repeat, and a new press, the release, a blank or another screen ends a repeat. The launcher, recovery and apps get one key per press as before. The shell knows a button is still held from the `held` mask that `_zeniba_board.poll()` returns with every edge.

**Auto blank.** Once `idle_ms()` reaches `auto_blank_ms`, with no button held, the shell turns the backlight off and does nothing else. The mode, the screen object and anything a page has not saved stay as they were, and the shell draws no frame. A running foreground keeps running and drawing behind the dark panel, a held one stays held, and the worker, its transfers and the network carry on. The first press afterwards lights the panel at the wearer's level and goes nowhere else. The app, the screen and the launcher do not receive it, HOME does not hold the app, and a held button does not start a repeat. The panel then shows the last frame, as current as its app or screen kept it. The shell records `auto_blank` and `wake` in `Shell.events` and calls the `blank` and `wake` hooks.

The auto blank never darkens recovery, the erase confirmation, the USB disk screen, U04's `blank` and `sleep` screens, a screen whose `awake` is true, while a `keep_awake()` owner holds it or while a `busy_begin()` section is open. If one of those comes up while the panel is blanked, the panel lights again. Screen off and Sleep (U04) work as before. They set the backlight themselves and their screens take the first press.

**Backlight.** Recovery, its erase confirmation and the USB disk screen set the backlight to 230 on every path: at boot after the gesture or with an unusable volume, from the launcher, after a refused disk mode and in a disk-mode boot. Leaving them for any other screen restores the wearer's level, `set_level()` or 230 until one is set. A wake from the auto blank restores the same level, or 230 when the screen is one of those three. In the candidate the Display page (SET01) registers the saved level, 128 by default, with `set_level()` in `attach()`, so the launcher returns to it after recovery and a refused disk mode. In the U04 image, which has no settings, the power extension registers 128.

**System services for settings pages.** A page uses the shell's own objects and adds no service of its own: `Shell.board` (`_zeniba_board`, for the RTC and the backlight), `Shell.svc` (the network service, None while the network is off), `Shell.wifi` (`zeniba_wifi`, the saved networks), `Shell.net_note` (the link state the status line shows), `Shell.selection` and `zeniba_settings` (the boot selection), `Shell.safe` (a recovery-gesture boot) and the process calls above. Pages run on the shell's loop like every screen, so they are serialized with launches and the network poll.

### Runtime bindings for the seams

This change adds the only `firmware/` code of the wave: two supervisor queries and a Python binding for a third call that already existed.

| Python | Rust export | Who may call |
| --- | --- | --- |
| `_zeniba.owner(slot)` | `zeniba_sv_owner(slot)`: the owning foreground's generation, or 0 | Any caller on core 0, like `occupant()` |
| `_zeniba.queued(slot)` | `zeniba_sv_queued(slot)`: events queued for the occupant and not yet dispatched, 0 when free, `ERR_ARGUMENT` for a bad slot | Any caller on core 0 |
| `_zeniba.resume()` | `zeniba_sv_resume_foreground()`: clears a Home hold | System code only, like `press_home()` |

Both queries read `Supervisor::instance()`. The supervisor test `owner_and_queued_report_instance_data` covers an independent and an owned worker, held events counted and resumed in order, and an owner stop dropping its queue while the worker reports its owner until its own stop completes. `runtime-host-abi` drives the three C functions the same way.

## Host tests

`nix build .#checks.x86_64-linux.launcher-host-tests` builds the pinned tree's unix port with the S03 storage drivers, S06's close patch, every import routed through the P05 loader (`_zltest`), the S05 `_zeniba_disk` with its hardware hooks simulated, and `_zsv`. `_zsv` exposes the host build of the Rust supervisor through the same `zeniba_sv_*` functions `zeniba_runtime.c` calls. A Python stand-in plays the C adapter around them in [`fake/_zeniba.py`](../experiment/launcher/test/fake/_zeniba.py): the dispatch loop, the registry with the U01 rule, package launches through `zl_context_new()` and `zl_load_entry()`, and `after()` timers on a virtual millisecond clock. Both slots run on one thread. Slot reservation, generations, ownership, stop rules, the Home latch, notices, `launch_pending()`, `owner()`, `queued()` and `resume()` are the real supervisor's. [`fake/zeniba_ipc.py`](../experiment/launcher/test/fake/zeniba_ipc.py) stands in for S01's `zeniba_ipc` with its names, limits and statuses, and `_zeniba.stats()["ipc"]` returns its counters. The board stand-in has `rtc_set()` with the C binding's parsing.

Before the fixtures run, [`fake_names.py`](../experiment/launcher/test/fake_names.py) checks that the public names of `_zeniba`, `zeniba_ipc`, `_zeniba_board` and `_zeniba_net` are exactly the keys of their C module tables, read from `zeniba_runtime.c`, `zeniba_ipc_py.c`, `modzeniba_board.c` and `modzeniba_net.c` at build time. A guest that passes the fixtures therefore uses no name the badge lacks. What only a fixture needs is private (`_ticks_ms()`, `_advance()`, `_press()`, `_frames()`, `_state`, `_inits`). Device calls the fixtures do not exercise, such as `_zeniba.listen()` or the DNS calls, raise `NotImplementedError`.

[`shellkit.py`](../experiment/launcher/test/shellkit.py) holds the helpers, the app sources and the stand-in setup. It writes real packages to the public FAT, boots each case through the image's `_boot_fat.py` and runs `zeniba_shell` with the stand-ins for the display and buttons, the network port and `_thread`. Presses go through the board stand-in's `poll()`, as the input service reports them. The clock app reads `rtc()` and redraws every second with `after()`. Later tasks import `shellkit` from their own fixtures. [`shell.py`](../experiment/launcher/test/shell.py) has the U01 cases:

- **Registration.** After `run()`, a reference registers with nothing pending. A pending worker launch makes `register_package` raise `EBUSY`, the shell's `register()` waits it out, and the running clock keeps the package it was launched with.
- **No worker selected.** The clock starts with the worker slot free, draws four new times in 3.2 s, and only the foreground was registered with an entry, before `run()`. The empty-entry registration that clears reference 1 afterwards is left out of this count, and out of the count of packages registered after `run()` in the listing case. Without a Wi-Fi file the radio never joins.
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
- **Wi-Fi.** With a saved network and an association that takes 2 s, the service is created and the join starts after the foreground runs. The selection is read before the launch. The clock ticks while joining, the link comes up after 2 s, and both apps keep running. With a network that never answers, the join fails at the service's 30 s deadline and the clock draws at least 30 different times meanwhile. The service then retries the join by itself (HF11), so the status line may show `N:joining` again. In a second boot the network starts answering after the failure, and the link comes up through the retry 5 s later, without any wearer action.
- **Format.** Three presses of B format a public volume whose boot sector is zero. Nothing is written after one or two. The launcher opens with "Formatted. Copy apps over USB disk mode." and the private partition is byte-identical.
- **Names outside ASCII.** A folder written by a host as `caf\x82` (code page 437) is listed as `café` and drawn as `>caf?` with its reason, one cell per character. Every string the shell draws is printable ASCII, and a string that already is passes through without a copy.
- **Selection after a rescan.** With clock selected, a package listed before it is removed and C pressed: clock stays selected. A new package that lands before it: clock stays selected. "USB disk mode" stays selected when a package is removed. When the selected package itself is removed, the row number stays. Home from the clock keeps the clock row, and "Open the launcher" in recovery returns to "Storage and recovery".
- **Settings format.** With both littlefs superblocks zeroed, recovery offers "Format settings volume". Three presses of B format it, the public partition is byte-identical, and the launcher says "Boot apps and preferences erased. Apps kept."

[`run.py`](../experiment/launcher/test/run.py) runs one fixture (`--fixture`) and then its mutants (`--mutants`, a module defining `MUTANTS`). Each mutant removes one safeguard from a copy of a file in `<src>`, `zeniba_shell.py` unless it names another, and must fail a check that names its reason. A pattern that is not found exactly once fails the run. `--jobs` runs that many of them at once and keeps the output in table order. It prints `mutants: N passed of M`, and the derivation requires N = M. The paths of the temporary `<src>`, `<fakes>` and mutant copies are written as `<src>`, `<fakes>` and `<mutant>` in the output and the saved logs, so `nix build --rebuild` reproduces them. With `--log` the fixture's whole output is saved, and so is the output of any mutant that is not caught as it must be. A caught mutant's log is brief: the cases with a failing check, the first 20 of those checks, any traceback and the last lines. The fixture's log already holds the passing checks, and CI stores each check's logs as one report of at most 2 MiB. [`report_size.py`](../experiment/launcher/test/report_size.py) checks this in `setup-host-tests` and `candidate-host-tests`: each fixture log is whole, each caught mutant's log is brief and under 16 KiB, and the output stays within a 1 MiB budget, half of what CI stores. Later tasks add their own fixture and mutants module to `default.nix`.

[`mutants.py`](../experiment/launcher/test/mutants.py) has the 23 mutants for `shell.py`: foreground before worker, Wi-Fi before the foreground, disk boot not checked first, gesture ignored, unusable volume not sent to recovery, failed foreground keeping the display, a skipped worker ending the boot, launches using only the boot registration, registration not waiting out a pending launch, disk mode without stopping the apps, format without stopping the apps, format with a slot still occupied, disk mode with a slot still occupied, recovery's disk mode without the stop, an incompatible package launched, Home not latched, format after one press, a worker's stop reason dropped, text drawn byte by byte, the settings format reusing the app-volume message, a rescan keeping the index, the rescan taking recovery's selection for the launcher's, and (HF11, in a copy of `zeniba_net.py`) a service that never rejoins by itself. Four patterns were rebased onto the seam refactor without changing what they remove, and the launch-order one again for the `OWNED_REF` fix. The boot launch order now passes the package id, and `start_saved()` has the late `OWNED_REF` registration between the worker spawn and the foreground launch, so the mutant removes the spawn and puts it after the launch, inside the foreground branch. The boot's network start is told apart from `start_defaults()` by the line before it. The two stop-notice patterns moved into `Shell.ended()` one indent left, and the failed-foreground one includes the line before it, because `start_saved()` has an `open_launcher(why)` at the same depth.

[`seams.py`](../experiment/launcher/test/seams.py) checks the interface in [For later tasks](#for-later-tasks), with extension stand-ins put into `sys.modules` under the `EXTENSIONS` names:

- **Extensions.** Two attach, a third whose `attach()` raises after registering a row, a screen and a step hook leaves none of them behind, and the two absent names are skipped quietly. The clock still boots. The rows come out by order (120 before 150, both before 900 and 910), not by attach order. A raising row action and a raising `notice` hook are contained, and the notice is applied anyway. A row opens its screen, which gets UP and HOME. An unclaimed Home holds the clock and opens the launcher. `resume()` brings it back. A claimed Home opens the hook's screen without a launcher, and a second `home` hook is refused. On a recovery-gesture boot and on a boot into recovery because the volume is unusable, with one extension whose `attach()` raises and one that stands in for an `attach()` that never returns by recording its call, recovery opens, neither is called and nothing of either is registered.
- **`stop_slot`.** The worker's notice is `REQUESTED` and the launcher shows no error. Stopping the clock in front opens the launcher with no reason. A worker whose stop never completes returns False after 3,000 ms.
- **`OWNED_REF`.** Owner spawns `OWNED_REF` and gets its own `bg.py`, with `owner(WORKER)` equal to its generation and the shell's `Proc` naming Owner. `affected()` lists the foreground, then the owned worker, and "held foreground" after Home. Replacing Owner with a foreground that has no worker stops the owned worker (`OWNER_STOPPED`), and that foreground's own `spawn_worker(OWNED_REF)` starts nothing of Owner's. It fails to start. An independent worker has owner 0.
- **References 1 and 2.** After a boot with Owner and Ticker both name an empty entry. With the worker slot freed, Owner's `spawn_worker(2)` and `spawn_worker(1)` each fail to start with `ValueError` from an empty entry, running no code, and `spawn_worker(OWNED_REF)` still starts Owner's `bg.py`. A launcher launch registers reference 1 again and clears it after.
- **`busy_begin()`.** While a section is open, `launch()` of a worker and of a foreground and `start_defaults()` return False with no registration, `before_launch` hook, launch or change to the busy count, and A on a launcher package shows "Busy; try again". After `busy_end()` a launch works, and an extra `busy_end()` is ignored.
- **`OWNED_REF` window.** Grabber, a foreground without a worker, is armed to try `spawn_worker(OWNED_REF)` every millisecond from the first `run()` of `start_defaults()`, with Owner and a worker that fails to start saved. Its spawn is accepted once the failed worker leaves the slot, and fails with "no registered app" instead of starting Owner's `bg.py`. Owner then replaces it and gets its own worker.
- **`resume()`.** True for a running foreground, with no `EV_RESUMED`. After Home, it ends the hold and Owner receives `EV_RESUMED` once. False with no foreground.
- **`stop_package`.** On a held Owner with its owned worker, both slots end free, the foreground by request and the worker with its owner, with no error screen.
- **`quiesce` and `start_defaults`.** With the clock, Ticker and a joined network, `quiesce()` empties both slots and leaves the association. `start_defaults()` starts both again with higher generations, joins again and the link comes back. With the worker's stop never completing, `quiesce()` returns False and leaves the worker and network running.
- **`busy()`.** True while a worker launch is pending and inside a launch's `before_launch` hook, False when idle.
- **Format and disk mode with an owned worker.** Both slots are empty before the first format write and before the disk-mode reset.
- **`zeniba_ipc` stand-in.** Round trips copied by value, the counters in `stats()["ipc"]`, `LIMIT` after four outstanding requests, endings held while the client is held (`queued()` counts them) and delivered as `PEER_GONE` after `resume()`, `MISSING` once the server stopped, an oversize value refused, and `TIMEOUT` from a server that does not answer.
- **`rtc_set`.** Sets and reads back the time with its weekday, rolls the date over, accepts `T` and a trailing newline, and refuses malformed or impossible times.

[`settings_shell.py`](../experiment/launcher/test/settings_shell.py) checks [input, idle and the backlight](#input-idle-and-the-backlight-set00) with a stand-in settings extension whose pages count their keys and keep a pending value. `_zeniba_board._hold(mask, ms)` reports a press with its button held and the release at a later poll, as the input service does.

- **Inert.** Without an extension, a minute of idle time changes no backlight and blanks nothing. An app gets one event for a held A and the launcher moves one row for a held DOWN.
- **Repeat.** A page without `repeat` gets one key for a held UP. An opted-in page gets the press, then the first repeat 400 ms or later after it and five or six more in the next 600 ms, each marked with `repeating`, and nothing after the release. B and HOME do not repeat even when the mask names them, and UP with DOWN together does not either. A held on the launcher opens the page without giving it a key. A held A that opens another page, or the same page again, does not repeat there.
- **Idle.** `idle_ms()` grows, a press and `touch()` reset it, and `set_auto_blank()` and `set_level()` refuse bad values.
- **Auto blank over an app.** With the clock, Ticker and a joined network, the backlight goes off after 2 s idle, not before. The mode stays `app`, the shell draws no frame, the clock keeps drawing, the worker keeps counting and the network keeps its link. The wake press lights the panel at 230, the clock receives nothing, and the next press reaches it. After `set_level(100)` a HOME wake press restores 100 and does not hold the clock.
- **Auto blank over a held app.** On the launcher with the clock held, a held UP keeps the panel lit. Once released, it blanks. The wake press moves no row and the clock stays held.
- **Auto blank on a page.** The page blanks in place with its pending value and draws nothing. A held wake press is consumed and does not repeat.
- **Pages that stay lit.** An `awake` page, `blank` and `sleep` screens, an `awake(shell)` page while it returns True, a `keep_awake()` owner and an open `busy_begin()` section keep the panel lit. An awake page and a new `keep_awake()` owner light a blanked panel.
- **Backlight.** With the wearer's level at 90, recovery from the launcher and its erase confirmation are at 230 and never blank, and the launcher returns to 90. A refused USB disk mode lights the disk screen at 230 and the launcher returns to 90. A gesture boot opens recovery at 230.

[`settings_shell_mutants.py`](../experiment/launcher/test/settings_shell_mutants.py) has 21 mutants: every screen repeating, B and HOME repeating, a repeat without the delay, a repeat that outlives the release, a hold carried into the next screen, presses not counted as activity, the wake press delivered, a frame drawn for the blank, the blank leaving the mode, recovery and U04's screens blanking, `awake` ignored, `keep_awake()` ignored, a blank during a deletion, a blank while a button is held, a blanked panel left dark when its screen must not be, a wake at 230 instead of the wearer's level, `set_level()` not applying the level, recovery and disk mode keeping the wearer's level, 230 kept after recovery, and `set_level()` accepting any value.

[`seams_mutants.py`](../experiment/launcher/test/seams_mutants.py) has 9 mutants: `stop_slot` returning without asking the supervisor, `quiesce()` reporting success without checking the slots, `OWNED_REF` left naming another package's worker, launcher rows ignoring their order, references 1 and 2 never cleared, `launch()` ignoring an open `busy_begin()` section, `OWNED_REF` pointed at the new package before the worker spawn while a foreground is live, extensions attached before the recovery decisions, and `resume()` posting no `EV_RESUMED`.

The supervisor's own tests add `launch_pending_covers_every_unacknowledged_launch`: reserved, handed out and acknowledged launches, a failed start, a replacement queued behind its stopping foreground and owned worker, and a Home hold. `runtime-host-abi` checks the exported function around a launch and its acknowledgement. `owner_and_queued_report_instance_data` and the matching part of `host_supervisor` cover the seam bindings ([runtime bindings](#runtime-bindings-for-the-seams)).

### What the stand-ins do not show

The `_zeniba` stand-in is Python, not `zeniba_runtime.c`. Its register rule mirrors the C. The audit checks the linked C. Both slots run on one thread, so the tests do not show core 1 timing, a worker `start()` that outlasts the 1,000 ms wait while the foreground launches, or a collection during a launch. The display and buttons are stand-ins with the module's names and return values. The radio is a link that comes up after a set delay. No socket, TLS or DNS runs. The `zeniba_ipc` stand-in checks types, sizes and limits but does not encode bytes. It does not model single-precision floats, the eight operation entries per instance, the microsecond clock and its wrap, lock contention between the cores, or corrupt messages. Extensions are Python objects in `sys.modules`, not frozen modules.

### Results

From a run on the build host, 9 December 2026, with the shell figures from 12 December 2026 (HF11, after HF12) and the settings shell figures from 12 December 2026 (SET00):

```
fake names: _zeniba, zeniba_ipc, _zeniba_board and _zeniba_net match their C tables
shell: 188 checks, ok
mutants: 23 passed of 23
shell host tests: ok
seams: 131 checks, ok
mutants: 9 passed of 9
seams host tests: ok
settings_shell: 78 checks, ok
mutants: 21 passed of 21
settings_shell host tests: ok
supervisor-tests: 39 passed
runtime-host-abi: host_supervisor ok (launch_pending, owner, queued and resume checks included)
```

The U01 fixture's output is byte-identical to its output before the seam refactor, and each U01 mutant fails the same checks as before.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-u01-launcher` runs [`audit.py`](../experiment/launcher/audit.py) against the S05 image:

- identity: the version string and board name;
- `layout.py` on both images, and growth of at most 96 KiB;
- every frozen module, and every string constant of the shell and of the S03 to S06 modules it uses, in the ELF, so the frozen code is the tested source. `main.py` has no string constant. The audit checks that the shell's name is linked and S05's boot line is gone. `zeniba_ui.py` has none either, so the audit looks for the names of all its functions;
- every main-flash UF2 block in the firmware partition and none in the public or private partitions, with the shell, recovery, disk and boot modules in the flashed bytes;
- S05's gate: the three `rp2.Flash` block functions call `zd_firmware_access`, the MSC callbacks reach `zd_state`, and `zd_export` checks the boot kind, the FAT mount table, both supervisor slots and the radio;
- S06's fix: `file_obj_ioctl` stores zero to the file's FATFS pointer after a failed `f_close()`, and S05's does not;
- U01's rule: `zeniba_register_package` calls `zeniba_sv_launch_pending` and `mp_raise_OSError`, and the refusal text is linked;
- the seam bindings: the Rust library exports `zeniba_sv_owner`, `zeniba_sv_queued` and `zeniba_sv_resume_foreground`, `zeniba_owner`, `zeniba_queued` and `zeniba_resume` call them, and the names `owner`, `queued`, `resume` and the extension module names are linked;
- `file_obj_ioctl` is the only function whose size differs from S05, no function was added and static SRAM is unchanged;
- no synthetic network name or key from the fixtures is in the ELF, UF2 or link map.

The runtime rule and the seam bindings are in `firmware/runtime`, so every image from P04 on carries them and their digests moved. Their audits pass unchanged. The S05 image this audit compares with has the bindings too, so they add no function to the comparison.

For the image built on 9 December 2026 from commit `2f7ccbd` (PR #18 branch; squash-merged as `5119984`) (this change on `main` at `6728b94`, S06), the UF2 SHA-256 was `886c82ef1f3370b48b2c3ba4ce74735f5af508a5bcbc86c2b5c9816dbb0225b7` (3,116,544 bytes), and the audit passed 61 checks. The S05 image it is compared with, rebuilt with the runtime rule, was `07034bab6a63277ecbb9919173de0ca4a0655d0745e98a4e380cde1737cd5f68`.

The bench `zeniba_s02.py`, frozen into S02 and every later image, now waits for core 1 to start before its first save. After that change (commit `23b6c54`, PR #20, on `main` at `5119984`), the U01 UF2 SHA-256 is `ffebae00ec94b8ce086f8a690b8515193f8d0406d1dc3150d0ed3667fbbc923d` (3,116,544 bytes) and S05's is `b9585afcdb06bb08f932c51c34d628dd867f0b1ecfeeed800de490c0fbc48e4b`. The audit passes the same 61 checks, and both images grew by 104 bytes of frozen bytecode:

| Quantity | S05 | U01 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,525,296 B | 1,557,980 B | +32,684 B (frozen bytecode, `.text` +8 for the S06 patch) |
| Firmware partition free | | 539,172 B | |
| Static SRAM | 229,976 B | 229,976 B | 0 |

For the image built on 9 December 2026 from commit `90eb68d` (PR #19 branch; squash-merged as `4618ddc`) (the shell seams and their review fixes, on `main` at `23b6c54`, U01), the UF2 SHA-256 was `c4b0168ccfb84ce500cefcf32614fe2af21ae47a8a209235492c72ae04ae5589` (3,132,928 bytes), and the audit passed 72 checks. The S05 image it is compared with, rebuilt with the same runtime, was `b9271ced0ae0c8c1d4d23398ae03168b38b9f2b01d5b60a77f29718949a3bf20`:

| Quantity | S05 | U01 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,525,712 B | 1,566,116 B | +40,404 B (frozen bytecode, `.text` +8 for the S06 patch) |
| Firmware partition free | | 531,036 B | |
| Static SRAM | 229,976 B | 229,976 B | 0 |

Before the rebase onto `23b6c54`, the same change at commit `24edb21` (PR #19 branch; squash-merged as `4618ddc`) (on `main` at `5119984`) built U01 `7b60bb9181fc1e9882a36762d93ae79c82a195c86ba03538b0908d5f5c569244` (3,132,928 bytes, 1,566,004 B used, 531,148 B free) against S05 `3bd8e5e0868cbda33b63ec8f506a6c07051d5aa33d934ab7df219e05944147c7` (1,525,608 B). The core 1 wait in `zeniba_s02.py` adds 104 B to S05 and, with alignment, 112 B to U01. Its audit also passed 72 checks.

The reviewed U01 image (`886c82ef1f3370b48b2c3ba4ce74735f5af508a5bcbc86c2b5c9816dbb0225b7`, commit `2f7ccbd` (PR #18 branch; squash-merged as `5119984`), 3,116,544 bytes) used 1,557,876 B with 539,276 B free. U01 on `main` at `23b6c54` (`ffebae00ec94b8ce086f8a690b8515193f8d0406d1dc3150d0ed3667fbbc923d`) uses 1,557,980 B with 539,172 B free. Against that, the seams add 8,136 B. That is 7,792 B of `.rodata` for the frozen shell bytecode and strings, and 344 B of `.text` for the three bindings and the two Rust exports in every image. Before the rebase, the review fixes accounted for 808 B of that `.rodata` (reference clearing, the late `OWNED_REF` registration, the `busy_begin()` refusals and `EV_RESUMED`), with no change to `.text` or to any function's size. Static SRAM did not change.

Any change under `firmware/` or `experiment/` changes the digest. Rebuild and compare before a bench run.

## Commands

```sh
nix build .#tufty2350-u01-launcher                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.launcher-host-tests        # shell, seams and settings shell fixtures, mutants
nix build .#checks.x86_64-linux.tufty2350-u01-launcher     # artifact audit against S05
nix flake check                                            # everything
```

For a quicker loop, build the port once and rerun the fixture. `experiment/launcher/default.nix` and the `shell` port in `experiment/unix-ports.nix` have the exact steps: the host supervisor library from `cargo build --release --features vm`, a `USER_C_MODULES` directory with links to `firmware/runtime/tests/unix/zeniba`, `firmware/usbdisk/tests/unix/zdisk` and `experiment/launcher/test/unix/zsv`, then `make` with `ZENIBA_RUNTIME_DIR` and `ZENIBA_SV_LIB` set, and `run.py` with the same `--src` and `--fakes` layout.

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have been backed up.

1. Flash `zenibaos-u01-launcher.uf2` and record its digest. With no selection saved, the launcher must appear with "No default app set."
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
| Screen legibility of the 26-character lines and wrapped reasons on the panel | Not seen in the UI01 layout. [Console design](console-design.md#on-a-badge) lists what to look at |
| Scan time for 64 packages on QSPI flash, with the launcher open and a worker running | Not measured |
| Association, DNS and TLS with the trust anchor from `/system/ca.der` | Not run; the fixtures stop at the link state |
| The S05 disk screen staying up through export, copy and eject | Not run |
| SET00 navigation repeat on the real buttons: the `held` mask arrives with the press, 400 ms and 120 ms feel right, no repeat after a page change | Host stand-in only; the Settings menu and the Display page use it (SET01) |
| SET00 auto blank and wake on the panel: the last frame comes back unchanged, the wake press is swallowed, recovery and the disk screen read at 230 | Host stand-in only; Screen off in Display enables it (SET01) |

## Limitations

- Hold-on-Home. Home holds the foreground. It, any worker it owns and its `after()` timers stay resident until another app replaces it. Resume, stop-on-Home and the process manager are U02's, through the `home` hook.
- References 1 and 2 are cleared only after each launch is acknowledged. Until then a guest that spawns them reaches the package the shell has just launched ([owned workers](#reserved-rows-and-owned-workers)).
- The launcher cannot stop a worker. B while one runs reports the slot busy. `Shell.stop_slot()` exists for U02's process manager, which has no screen yet.
- Boot waits up to 1,000 ms for the worker's `start()`. A worker whose `start()` takes longer starts the foreground anyway, and a foreground launch from the launcher waits up to 3,000 ms for registration until the worker's launch is acknowledged.
- A foreground whose `start()` runs longer than 3,000 ms keeps the display. Its stop notice opens the launcher when it ends. A callback that never returns needs RESET, and until then the app volume format and USB disk mode are refused.
- The recovery gesture is read once, before the input service starts. A C press after that is an ordinary button.
- The shell reads `/system/ca.der` once, when the network starts. A changed anchor applies after a reset.
- Safe start through the gesture leaves Wi-Fi off until the next normal boot.
- The shell learns which buttons are held only from the `held` mask that comes with each button edge. If the input service drops a release (its `lost` count), the button counts as held until its next edge, so its repeat goes on and the auto blank waits.
