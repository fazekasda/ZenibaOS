# Compare the badge with the emulator (E21)

**State on 25 December 2026: prepared and rehearsed on the emulator only. No step here has run on a badge.** No result in this document or in a rehearsal passes a hardware step.

The same steps run once on a badge and once in the emulator, both with the same UF2 of `tufty2350-netnative`. [`simrecord.py`](../tools/hwbench/simrecord.py) records both sides with the same code and compares the two records. The maintainer judges the screens. The result goes into a copy of [the evidence template](evidence/emulator-comparison-template.md). The run is meant for the bench session of H01, with the station RC image, [frozen on 28 December 2026](network-implementation-plan.md#rc1--verify-and-freeze-the-image).

- [How it works](#how-it-works)
- [The steps](#the-steps)
- [What cannot be compared](#what-cannot-be-compared)
- [Before the session](#before-the-session)
- [At the bench](#at-the-bench)
- [Extra parts for the badge only](#extra-parts-for-the-badge-only)
- [After the session](#after-the-session)
- [The buttons of each step](#the-buttons-of-each-step)

## How it works

**The record.** Each step keeps the console lines and reads, at the Python prompt, the boot selection with its source and reason, the volume states, the two slots, the counts of starts and stops, and the SHA-256 of every file on both volumes. The badge's side goes through hwbench's serial multiplexer to the USB port. The emulator's side uses the same multiplexer on the terminal that `nix run .#sim` makes. Lines that belong to the recorder's own work at the prompt, and the first boot after a change of the drive, are kept in the record and not compared. The report names and counts them. How often the port closed is compared in every part, also in the parts whose lines are not compared. A planned restart closes it once. In any other part it must not close, so a restart that nobody asked for shows, also when both sides have it. Three parts are only noted: the start of the recording, the pulled cable of H8.2, and the restart that brings a side back after SOFT.

**The same start.** The recorder reads back the flash ranges that the UF2 writes and compares their SHA-256 with that of the file. It stops if they differ. The report names these ranges. The block at 0x10FFFF00, which `picotool` adds for the erratum RP2350-E10, is left out. The comparer refuses records with another UF2, flash digest, version or machine. The drive then gets `apps/clock` and `apps/minutely` from this checkout and nothing else, so use the same commit for both records. The settings volume is erased. Both clocks are set to 12:00 on 25 December 2026 before each boot that is compared.

**The verdicts.**

| Verdict | Meaning |
| --- | --- |
| `agreed` | Both sides are the same, and both show what the step must show |
| `same failure` | Both sides are the same, and both miss something that the step must show: a wrong value, a missing line, missing evidence, an unplanned restart or a crash |
| `different` | At least one line or value differs or is on one side only, or one side stopped or has no record, or only one side has a crash in the lines that are not compared |
| `not comparable` | Neither side has a record of the step |

What each step must show is written in `EXPECT` in [`simsteps.py`](../tools/hwbench/simsteps.py). The report prints both sides of each difference, and what was missed. No step may show a crash: a traceback, a panic, a halt or a forced reboot, in any line that was kept. The list is `CRASHES` in the same file. The one exception is the `KeyboardInterrupt` that answers the recorder's own Ctrl-C: one for each, and only before the prompt came back. `compare` ends with code 0 only if every step agreed and the person said no to no screen. **In the two emulator recordings of the image `6dfdeed9…` the step SOFT is `same failure`**, so the code is 1. The RC has the fix. Two emulator recordings of the RC commit `2976126d` agree in 23 of 23 steps. The badge's side is still to be recorded, in the January session. See [below](#the-soft-reset-after-recovery).

An agreed step can still have a part that is not compared. The report names it beside the verdict. A person's "no" to a screen changes no verdict. The headline counts it, and the report says which screen it was and why.

**What the comparer changes or leaves out.** Three things, each named and counted in the report: the time of day in the line `time settings HH:MM`, the side's own serial number, and the free memory, at the prompt and in the line that HOME prints. Instance numbers did not vary between two recordings, so they are compared.

**The buttons.** On the badge a person presses them. In the emulator the recorder sends the same presses to the board model through the socket that the window uses.

**The drive.** On the badge the recorder changes files over USB disk mode, through `udisksctl`. The emulator's terminal has no drive, and an attached one needs root and a kernel module. So on that side the image goes into disk mode in the same way, then the emulator ends, the recorder changes the FAT volume in the flash file with `mtools` or `mkfs.fat`, and the emulator starts again. What the badge then finds on its drive is the same, and that is compared. The way over USB is not, and neither are the lines of the first boot after it: the emulated clock is unset when the emulator starts again. The record keeps these lines, and the recorder restarts once more and compares that boot. A virtual machine with USB/IP would add only a comparison of the computer's own driver, which the [disk mode check](../tools/sim/README.md#disk-mode-test) covers without a badge.

## The steps

They run in this order, so that each start state is made once. The times are estimates. None was measured on a badge.

| Step | What | Presses | Cable | Badge time |
| --- | --- | --- | --- | --- |
| SMOKE.1 | First boot on an erased settings volume, the clock, HOME | 2 | 0 | 60 s |
| SMOKE.2 | Restart and second boot: what was saved is there | 0 | 0 | 30 s |
| USB.1 | USB serial: 256 KiB each way, Ctrl-C stops endless output | 0 | 0 | 30 s |
| H4.02a | Format settings volume: two presses of B and C erase nothing | 8 | 0 | 75 s |
| H4.02b | Format settings volume: three presses of B | 8 | 0 | 60 s |
| H5.02 | Boot apps: clock and minutely | 12 | 0 | 75 s |
| H4.03 | H4.03 and H5.11: C held at reset, nothing starts | 2 | 0 | 40 s |
| SOFT | EXTRA: a soft reset after a recovery boot | 0 | 0 | 40 s |
| H5.03 | Both saved apps start | 0 | 0 | 20 s |
| H5.07b | H5.07 with the worker running: delete minutely | 11 | 0 | 65 s |
| H5.01 | Copy minutely back to the drive | 0 | 0 | 50 s |
| H5.05 | HOME, the clock held | 1 | 0 | 15 s |
| H5.06 | Processes stops the worker | 5 | 0 | 35 s |
| H5.07 | Files deletes the minutely package | 9 | 0 | 60 s |
| H5.08 | Restart: the clock alone | 0 | 0 | 20 s |
| H5.09 | H5.09 and H5.10: a clock cut in half | 2 | 0 | 80 s |
| H5.12 | H5.12 and H5.13: the clock repaired | 0 | 0 | 60 s |
| H8.3 | The computer formats the drive | 0 | 0 | 50 s |
| H8.4 | Café, CLOCK and a malformed wifi.json | 17 | 0 | 150 s |
| H8.6 | A wifi.json with an unknown field | 0 | 0 | 50 s |
| H8.2 | The cable pulled during a copy, then the copy made again | 0 | 2 | 130 s |
| PAIR | Two apps that load at the same time, one on each core | 0 | 0 | 60 s |
| H8.1 | Power cut during selection saves | 0 | 6 | 150 s |
| Total | | 77 | 8 | 23 min |

A press is one button, and C held at RESET counts as two. "Cable" is the USB cable pulled out or plugged in. The recorder prints the step table and [the buttons](#the-buttons-of-each-step) with `simrecord.py steps`.

How each step is done, and what is compared besides the console lines:

| Step | Badge | Emulator | Compared |
| --- | --- | --- | --- |
| SMOKE.1, SMOKE.2 | The settings volume is erased at the prompt, then a restart. A file and a selection are saved, then a second restart | The same | The first format, the file kept over the restart |
| USB.1 | 256 KiB each way over the port, with digests, then Ctrl-C into endless output | The same | Digests and byte counts |
| H4.02a, H4.02b | The first 8 KiB of the settings partition are written at the prompt, so that it does not mount. Then the buttons | The same | The whole partition is the same after B, B, C. It is formatted after B, B, B |
| H5.02 | Buttons | Same presses | The line `boot apps saved`, the saved selection |
| H4.03, H5.11 | A person holds C and presses RESET | The board model holds C over a reset | Nothing starts, both volumes are listed |
| SOFT | Ctrl-D at the prompt after the recovery boot, wait 60 s | The same | Whether it answers, and the lines until then. See [below](#the-soft-reset-after-recovery) |
| H5.03, H5.05, H5.06, H5.07b, H5.07, H5.08 | Restarts at the prompt, buttons | The same | Start and stop lines, slots, counts, files, selection |
| H5.01, H5.09, H5.10, H5.12, H5.13 | Files copied in USB disk mode, eject | Files copied while the emulator is off | Boot lines, the reason of the failed start, file digests |
| H8.3 | UDisks formats the drive | `mkfs.fat -S 4096` | The boot without a package, the settings partition unchanged |
| H8.4, H8.6 | Files copied in USB disk mode, in H8.4 buttons too | Files copied while the emulator is off, same presses | Package list, lines about `wifi.json`, no Wi-Fi key in any line that was kept |
| H8.2 | The cable is pulled during a copy, then the same file is copied again over what is left | The file is copied once | The digest of the file on the badge, the boot and the other files |
| PAIR | The apps of `.#ctf-drive`, one for each core | The same | Both start, slots |
| H8.1 | Three times the cable is pulled while the badge saves, without a battery | RESET while it saves | After each cut the last selection or the one being saved is there, and the volume mounts |

### The soft reset after recovery

SOFT is an extra comparison and no step of the hardware plan. A soft reset (Ctrl-D, also sent by `mpremote exec`) follows a recovery boot, in which the network service was never started. What was seen in each recording: no answer came within 60 s, and the emulator's port was gone, because the emulator ends itself when a core halts. It reported `core0 halted` with "execution from unmapped bootrom address 0x00000000". The likely cause is a call through a null pointer in `firmware/net/scan_service.c`. That is known from the source and the emulator's trace. No badge has done this step with this image.

[#347](https://github.com/fazekasda/ZenibaOS/pull/347) is meant to fix this. It was merged on 26 December 2026 and is in the RC. The description above is of the image before it. Two emulator recordings of the RC commit `2976126d` agree in 23 of 23 steps, SOFT among them. No badge has been recorded with it. That is for the January session.

A badge with the same fault can behave in another way: its port can stay, or it can restart. So `different` in this step does not show by itself that the badge is free of the fault. Read both sides.

The recorder waits 60 s and writes down whether an answer came, whether the port closed and whether it is there at the end, so that a hang and a vanished port are two results. For the emulator it also notes why it ended. Then it brings the side back. On the badge that takes one press of RESET. The step agrees only when both sides answer. No other step makes a soft reset.

## What cannot be compared

| Item | Why |
| --- | --- |
| H8.1, the cut itself | A badge loses its power and can stop in the middle of a flash operation, at a moment nobody chooses. The emulator gets a RESET between two operations. Only the rule for what may be there afterwards is compared. The emulator's own [power cut check](../tools/sim/README.md#power-cuts) has cuts inside an operation |
| H8.2, the cut itself | There is no cable in this set-up. The badge's record notes whether it restarted, how often the port closed and how far the copy came. The same file copied again is compared |
| Copies over USB, eject, speed, mount and format by the desktop | See [The drive](#how-it-works) |
| The Wi-Fi page in H8.6 | No one looks at it. H8.4 shows the page with another malformed file |
| Screens | A person compares them with the sheet. Colours, brightness and tearing are the panel's |
| Times | The emulator's processor and flash are not cycle exact |
| Radio | The emulator has none. The steps run without `wifi.json`, so the badge joins nothing |

**Network steps.** If the H01 session does H5.03, H5.08 and the network steps with a real `wifi.json`, do them outside this recording. Their lines `boot selection`, `worker Minutely spawned`, `foreground clock launched` and their order can be read beside the emulator's H5.03 and H5.08 by a person. `Wi-Fi join started`, everything the network service prints after it, the worker's first fetch, the DNS queries and the silence after a stop have nothing to compare with.

**Emulator checks with no equivalent on a badge:**

- The window: its keys, picture and end.
- USB/IP and the USB host socket themselves, and the faults they inject.
- Cuts at a chosen flash write, and cuts inside an erase or a program operation.
- The chosen PSRAM delay of the start check with an app on each core. PAIR compares only an ordinary start.
- The reports of flash access during an erase.
- Save and load of the machine's state.

## Before the session

At a desk, without a badge. Do this with the image that H01 will use.

1. Take the commit of the RC, `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`, and enter its shell. Read this document on `main`, because the RC's own copy is older. Keep all files of the comparison outside of every Git checkout, because the pictures and the logs come from the image and may not be published:

   ```sh
   nix develop .#bench
   umask 077
   export CMP="$HOME/badge-comparison"
   mkdir -p "$CMP"
   nix build .#sim-run -o "$CMP/sim-run"
   nix build .#ctf-drive -o "$CMP/ctf-drive"
   ```

2. Set `UF2` to the RC's file and `SHA` to the digest that [the freeze](network-implementation-plan.md#rc1--verify-and-freeze-the-image) recorded. The recorder refuses another file:

   ```sh
   export UF2=/path/to/zenibaos-netnative.uf2 SHA=...
   ```

3. Record the emulator twice. Each recording takes about 16 minutes on a desktop PC, with no window:

   ```sh
   rec() { python3 tools/hwbench/simrecord.py "$@"; }
   rec emulator --uf2 "$UF2" --sha256 "$SHA" --work "$CMP/emu1" --program "$CMP/sim-run/bin/sim-run" --pair-drive "$CMP/ctf-drive"
   rec emulator --uf2 "$UF2" --sha256 "$SHA" --work "$CMP/emu2" --program "$CMP/sim-run/bin/sim-run" --pair-drive "$CMP/ctf-drive"
   rec compare "$CMP/emu1/emulator.json" "$CMP/emu2/emulator.json"
   ```

   All steps must be `agreed`, SOFT too, because the RC has its fix. If a step is not, find out why before the session.

4. Make the sheet and open it in a browser, on a screen that stands beside the badge:

   ```sh
   rec sheet "$CMP/emu1/emulator.json" --out "$CMP/sheet.html"
   ```

5. Try the sound: `python3 -c "import sys; sys.path.insert(0, 'tools/hwbench'); import simsides; simsides.Person().beep()"`.

## At the bench

You need the badge with its battery, a USB cable that carries data, this computer with the sheet open and its sound on, and about an hour. The recording is about 25 minutes of it. All times are estimates.

**The buttons.** The instructions use the names A, B, C, UP, DOWN, HOME and RESET. Find all seven on the badge before you start. HOME is also the BOOT button. This document does not say where each one is, because no source in the repository does: write it into the evidence document at the first session.

**How a timed step goes.** The recorder prints what to do and waits. Read it, put your fingers in place, type `ready` and press Enter. Act when you hear the sound. The sound repeats every 2 seconds until the badge has registered your action, and then the terminal prints `registered`. For a list of buttons there is no hurry: press them one after the other, compare the screen after each press with the sheet, and type `done` after the last one. Then answer `y` or `n`. After `n`, type the numbers of the screens that differ, and for each one what differs.

If you press a wrong button, stop the recorder with Ctrl-C and go on as under [If something stops](#if-something-stops).

### 1. Prepare

1. Close every program that uses the badge's serial port, also `hwbench.py mux`.
2. Open a new terminal in the checkout, at the commit of the desk part, and set everything that the commands below need. `UF2`, `SHA` and `CMP` are those of the desk part:

   ```sh
   nix develop .#bench
   umask 077
   export CMP="$HOME/badge-comparison"
   export UF2=/path/to/zenibaos-netnative.uf2 SHA=...
   rec() { python3 tools/hwbench/simrecord.py "$@"; }
   bak() { python3 tools/hwbench/simbackup.py "$@"; }
   ls "$CMP/emu1/emulator.json" "$CMP/ctf-drive" "$UF2"
   ```

3. Connect the badge. Find its serial number, 16 characters, in `ls /dev/serial/by-id`. `picotool` compares the serial number with case. The boot ROM has it in upper case and MicroPython in lower case, so keep both:

   ```sh
   export SERIAL=...
   export BOOTSERIAL="$(echo "$SERIAL" | tr a-f A-F)"
   ```

   This was read in the sources of `picotool` 2.3.1, of the boot ROM and of MicroPython. It was not tried on a badge.

### 2. Back up

**If the last session did not end with [Restore](#5-restore), use its backup and do not make a new one.** The badge still holds what the comparison wrote. Set `BACKUP` to that folder and do the check in step 3 only.

The recording erases both volumes. No hwbench step can put both back: H1.04 and H10.03 are for the drive of the stock firmware, and `ctfbench.py backup` copies files but does not restore them. So [`simbackup.py`](../tools/hwbench/simbackup.py) copies the flash with `picotool`, as the H01 sessions did.

1. Hold HOME, press and release RESET, then release HOME. The screen goes dark, and the computer shows a drive `RP2350`. Do not open it.
2. Read the firmware and both volumes. Use a new folder name for each session:

   ```sh
   bak save --serial "$SERIAL" --out "$CMP/backup-session-1" --go
   ```

   It reads every part twice and compares the two reads and the sizes. Only then the backup gets its name, read-only files and `manifest.json` with the serial number, the ranges, the sizes and the digests. It writes nothing to the badge. It refuses if the folder has a backup of this badge already, or if it is in a Git checkout.
3. It ends with `Backup: FOLDER`. If it ends in another way, stop here. Set the folder and check it:

   ```sh
   export BACKUP=...
   bak check "$BACKUP" --serial "$SERIAL"
   ```

   It must print `good`. The files hold the Wi-Fi key of the badge, so keep them private.

### 3. Flash, only with a separate yes

**Ask the maintainer: "Shall I flash this UF2 onto this badge now?" Go on only after a clear yes to this question.** A yes to the session or to the backup is not enough.

If H01 has flashed the same file already, or the answer is no, do not flash. Press RESET once: the badge leaves the boot ROM and shows the launcher or an app. The recorder checks the flash and stops if it holds another image.

1. The badge is still in the boot ROM. If not, do step 1 of the backup again.
2. Check the file and write it:

   ```sh
   echo "$SHA  $UF2" | sha256sum -c && picotool load -v -x "$UF2" --ser "$BOOTSERIAL"
   ```

3. The badge restarts and shows the launcher or an app.

### 4. Record

1. Start the recorder. It checks the backup first, its badge, its sizes and its digests, and erases nothing if the backup is not good. `--go` says that it may erase both volumes:

   ```sh
   rec badge --uf2 "$UF2" --sha256 "$SHA" --work "$CMP/badge" --serial "$SERIAL" --pair-drive "$CMP/ctf-drive" --backup "$BACKUP" --go
   ```

2. It checks the image, empties the drive and copies two apps. A file manager may open the drive. Close it and write nothing there.
3. Follow the terminal. These are all the things that it asks for:

   | When | What you do | What the badge then shows | When to answer |
   | --- | --- | --- | --- |
   | `Look at the badge` | Nothing | The screen on the sheet with the same step | `y` or `n` at once |
   | `Press these buttons` | Press the list, one after the other | The screen named beside each button | `done` after the last press |
   | H4.03 | Hold C. While you hold it, press and release RESET. Keep C held | The recovery screen. Then let C go | `ready` before you act |
   | After SOFT, only if the badge does not answer | Press RESET once | The launcher or the clock | `ready` before you act |
   | H8.2, first sound | Pull the USB cable out of the badge within about 10 seconds. The battery stays in | USB DISK MODE or another screen: the recorder notes a restart by itself | `ready` before you act |
   | H8.2, second sound | Plug the cable in | USB DISK MODE | `ready` before you act |
   | Before H8.1 | Disconnect the battery. The cable stays in | No change | `ready` when it is out |
   | H8.1, three times, first sound | Pull the USB cable | Before: `CUT n` and `PULL USB NOW`. After: dark | `ready` before you act |
   | H8.1, three times, second sound | Plug the cable in | The badge starts | `ready` before you act |

   A USB plug that bounces can close the port twice, and H8.1 then counts two restarts for one cut. If the report of step 5 shows `2` for `saves, cut and boot`, repeat with `--from H8.1` and move the plug in one firm motion. If it is `2` again, treat it as a restart of the badge.

   **The badge must go dark at each pull of H8.1.** The recorder prints `registered` when the serial port closes. That does not show that the power went. If only the data contact opens and the screen stays lit, it was no cut. The recorder then waits for a start of the badge and stops after 2 minutes without one. But if the badge restarts later for another reason, for example RESET, the recorder counts a cut. So do not press RESET to help it. If the screen stayed lit, that cut does not count, whatever the report says: stop the recorder with Ctrl-C, go on as under [If something stops](#if-something-stops) and repeat the step with `--from H8.1`. That makes all three cuts again. Write down that you repeated it.

4. The recorder ends with `recorded in ...`. Connect the battery again.
5. Compare now, before the restore. The first file is the emulator's:

   ```sh
   rec compare "$CMP/emu1/emulator.json" "$CMP/badge/badge.json" --out "$CMP/report.md"
   ```

   If a step has to be repeated, do it now as under [If something stops](#if-something-stops), and compare again. A repeat after the restore would erase both volumes again.
6. If the [extra parts](#extra-parts-for-the-badge-only) are planned, do them now, before the restore.

### 5. Restore

1. Hold HOME, press and release RESET, then release HOME. The screen goes dark.
2. Put both volumes back:

   ```sh
   bak restore "$BACKUP" --serial "$SERIAL" --go
   ```

   It checks the backup before it writes, writes both volumes, reads both back and compares both with the digests that it checked. If it does not end with `Both volumes are as before`, leave the badge in the boot ROM and do not go on. Run the same command again, but not if it says that the backup is no longer good. Then keep the whole folder and every other copy of it, and restore from a copy that `bak check` calls good.
3. Only if the maintainer wants the earlier firmware back: this is flashing too and needs its own yes. The badge is still in the boot ROM. If the firmware stays, go to step 4:

   ```sh
   bak check "$BACKUP" --serial "$SERIAL" && picotool load -v "$BACKUP/firmware.bin" -t bin -o 0x10000000 --ser "$BOOTSERIAL"
   ```

4. Press RESET once. The badge starts with its own apps and settings. The recorder has set its clock to UTC.

### If something stops

The recorder saves after every step. If it stops, also by Ctrl-C, it prints the step and the reason, and both are in the record. It unmounts the drive. It never tries a step again by itself. To go on:

1. Connect the battery, if it is out, and the USB cable.
2. Press RESET once and wait for the launcher or an app. Do this also when the badge still answers: in USB disk mode it does, but it refuses to enter that mode again.
3. Start the same command with the `--from STEP` that the message names. After a stop before the first step that is `--from SMOKE.1`. If the message says that nothing was recorded yet, start the command without `--from`. The recorder refuses to go on with the record of another side or another badge. It begins again at the first step of that step's group, because each group sets its own start state. The earlier attempts stay in the record, and the report shows them.
4. Write down in the evidence document that a step was repeated, and why.

If the badge does not answer after RESET, go to [Restore](#5-restore): the boot ROM does not need the firmware.

## Extra parts for the badge only

The maintainer decided on 26 December 2026 that the bench session with H01 and E21, planned for early January 2027 with the RC image, gets three more parts. **They are no steps of the comparison.** `simrecord.py` does not know them, no emulator recording stands beside them, and they are in none of its counts. Their results are badge evidence only and go into [a table of their own](evidence/emulator-comparison-template.md#extra-parts-for-the-badge-only). An emulator run fills no cell there.

| Part | What | Needs in the image | Badge time |
| --- | --- | --- | --- |
| X1 | A real Wi-Fi scan at boot, after Sleep and from a worker | [#347](https://github.com/fazekasda/ZenibaOS/pull/347), merged | 10 min |
| X2 | HOME while a worker loads | The file lock fix, [#364](https://github.com/fazekasda/ZenibaOS/pull/364), merged | 15 min |
| X3 | Format settings volume while a worker runs. Always the last one | The fix that stops the apps first, [#372](https://github.com/fazekasda/ZenibaOS/pull/372), merged | 10 min |

The times are estimates. **The RC has all three fixes.** With another image, look first whether it has the fix that a part needs. If not, leave the part out and write "not run: the fix is not in the image".

Do them after step 5 of [Record](#4-record) and before [Restore](#5-restore). They write to both volumes, and only the restore brings the badge's own apps, Wi-Fi networks and settings back. If they run in a session without the comparison, do [Prepare](#1-prepare), [Back up](#2-back-up) and [Flash](#3-flash-only-with-a-separate-yes) first, with the same separate yes, and [Restore](#5-restore) after them.

The recorder does not guide you here, so there is no sound. The screen says when to press. If somebody reads the steps to you, that person waits for your "ready" before each step.

Two small apps do the work. They are in [`tools/hwbench/packages`](../tools/hwbench/packages):

- **Scan test** scans from `start()`, without a wait, and then tries again twice a second until a scan ends. It shows the first answer, the number of tries, how many were refused as `busy`, other reasons, the longest time that one call to start a scan took, and how many networks it found. It never shows or prints the name of a network. When its worker runs, the app shows the worker's scan and does not scan itself.
- **Load test** has a worker that takes about 8 seconds to load. It imports eight modules, reads their files again and again, and compares every byte. An error or a wrong byte ends the load, and the worker does not start. The app counts the seconds and then shows `LOADED` or, after 30 s, `NOT LOADED`. It uses no radio.

[`simextra.py`](../tools/hwbench/simextra.py) prepares the drive and judges the console log.

### Three things that every part uses

**Go to the launcher.** The launcher shows a grid of pictures and has `ZenibaOS` or `ZenibaOS Home` in its title. Look at the screen first:

| What you see | What you do |
| --- | --- |
| The launcher | Nothing. **Do not press HOME here**: it opens the status panel |
| `STATUS` at the top right: this is the status panel. UP, DOWN, A and B do nothing here | Press HOME once. It closes the panel |
| An app, for example Load test, Scan test or a clock | Press HOME once |
| A page such as SETTINGS, BOOT APPS, WI-FI or PROCESSES | Press HOME once |
| RECOVERY. HOME does nothing here | Press DOWN until `Open the launcher` is selected, then A |
| ERASE? | Press A. It cancels. You are then in RECOVERY |
| A dark screen | Press C once. It only wakes the badge. Then look again |
| Anything else, or no change | Press RESET once and wait for a screen. HOME must not be held during RESET: it starts the boot ROM |

**Select** something: press DOWN until its name stands behind the `>`. The list goes round, so UP is the short way to the last entries.

**Set the boot apps.** The part says which two names.

1. Go to the launcher. Select `Settings` and press A.
2. Select `Boot apps` and press A.
3. The row `FG` is selected. Press A until it shows the first name. A goes round.
4. Press DOWN. The row `WK` is selected. Press A until it shows the second name or `none`.
5. Press DOWN. `Save` is selected. Press A. The screen says `Saved; applies at the next boot.`, or `Unchanged; nothing written.` if both were set already.

### X0. Prepare the drive

1. Press RESET once and wait for a screen. The recorder may have left the badge at its prompt, where no button works.
2. Go to the launcher. Select `USB disk mode` and press A. The badge restarts and shows USB DISK MODE.
3. Look at the drive. This changes nothing:

   ```sh
   extra() { python3 tools/hwbench/simextra.py "$@"; }
   extra apps --serial "$SERIAL" --backup "$BACKUP"
   ```

   It must say that the backup is good, and which drive belongs to the badge with this serial number, with what is on it. If it does not, stop here.
4. **Ask the maintainer: "The backup is good and this is the badge's own drive. Shall I delete everything on it now?" Go on only after a clear yes to this question.** Ask it also when the badge was not flashed in this session. A yes to the session, to the backup or to the flash is not enough. After a no, leave out all the X parts: eject the drive and go to [Restore](#5-restore).
5. Delete everything and copy the two apps:

   ```sh
   extra apps --serial "$SERIAL" --backup "$BACKUP" --go
   ```

   The badge restarts. Go to the launcher. It has Load test and Scan test.
6. Choose a new log file for this session. An old log must never stand in for today's run:

   ```sh
   export XLOG="$CMP/extra-$(date +%Y%m%d-%H%M%S).jsonl"
   echo "export XLOG='$XLOG'"
   ```

7. Open a second terminal with the same settings as in [Prepare](#1-prepare), and also enter the line there that the last command printed. Keep a log of the console there. It goes on over a restart. Ctrl-C ends it, and the same command later in this session adds to the same file:

   ```sh
   python3 tools/hwbench/serialmux.py --device "/dev/serial/by-id/*$SERIAL*" --log "$XLOG" --sock "$CMP/extra.sock"
   ```

### X1. A real Wi-Fi scan

Be where at least one 2.4 GHz network is in reach. The badge has no saved network here.

1. Set the boot apps: `FG: scantest`, `WK: none`.
2. **At boot.** Press RESET. The badge shows `SCAN TEST app`. Wait until the last line is green and says `FOUND`, or until it says `NO SCAN ENDED WELL`, at most 60 s.
   - Expect: `first try busy`, `other none`, `FOUND` with 1 or more. The network service starts after the app, so the first try is too early.
   - Write down all six lines.
3. **After Sleep.** Go to the launcher. Select `Sleep` and press A. The screen goes dark. Wait 5 seconds. Press C once. The app starts again and scans again.
   - Expect the same as in step 2. Write down all six lines.
4. **From a worker at boot.** Set the boot apps: `FG: scantest`, `WK: scantest`. Press RESET and wait as in step 2. The title now says `SCAN TEST worker`.
   - Expect the same as in step 2. Write down all six lines.
5. **From a worker after Sleep.** Do step 3 again. The title must say `SCAN TEST worker`. Write down all six lines.
6. **The Wi-Fi page.** Go to the launcher. Select `Settings` and press A. `Wi-Fi` is selected: press A. Select `Join a network` and press A.
   - Expect: a list of networks within about 10 s. Press B: it scans again, and the list comes again.
   - Write down whether both lists came, and how many networks. Write no names. Join none.
7. Go to the launcher.

**How to read it.** `other` with a word in it, `NO SCAN ENDED WELL`, a badge that stops or restarts, or a Wi-Fi page without a list is a failure. A first try that is `accepted` is no failure if the scan then ends with `FOUND`: the service was already up. But that run does not show that a scan that comes too early is refused. Write "early refusal not shown". The slowest call has never been measured on a badge, so any number is of use.

### X2. HOME while a worker loads

**Only with the file lock fix in the image. The RC has it.** The apps only read the drive.

1. Set the boot apps: `FG: loadtest`, `WK: loadtest`.
2. Do each run of this table. Each begins with RESET. The screen shows LOAD TEST and counts the seconds. At the moment of the table, press HOME once. The launcher opens and reads the drive. Load test is the first app and is selected: press A once, and the count is back.

   | Run | When to press HOME, then A |
   | --- | --- |
   | 1 | Not at all |
   | 2 | At once, when LOAD TEST appears |
   | 3 | At 1 |
   | 4 | At 3 |
   | 5 | At 5 |
   | 6 | HOME, A, HOME, A and so on. After each press wait until the screen has changed. Stop when the app shows `LOADED` or `NOT LOADED`, or after 30 seconds |

   - Expect: `LOADED` in every run, after about 10 seconds.
   - Write down for each run: `LOADED` or `NOT LOADED`, the number of reads, and in run 6 how often you pressed HOME.
   - Press RESET for the next run only after `LOADED` or `NOT LOADED`. If you pressed it earlier by mistake, write that down.
   - If the count stands still, or the screen does not change for 10 seconds after a press, the badge does not answer. **That is a failure of X2.** Write down the run, the press and what stands on the screen. Wait until 30 seconds have passed since the start of the run, so that the log shows it too. Then press RESET, do step 3 and end this part.
3. Let the log say which runs count:

   ```sh
   extra log "$XLOG"
   ```

   It has one line for each start, in the order of your runs, with the date and time. Check that the date is today. A run with HOME counts only if the launcher read the drive before the worker was loaded.

   | The line says | What it means | What you do |
   | --- | --- | --- |
   | `GOOD` | The worker loaded, and the launcher read the drive during the load | Write it down |
   | `INCONCLUSIVE ... did not read the drive in that time` | **Run 1: right, because it has no HOME. Do not repeat it.** Any other run: HOME came too late | Repeat runs 2 to 6 with HOME 1 second earlier, runs 2 and 3 as fast as you can |
   | `FAILED`, also `NOT LOADED` or a crash | X2 has failed | Write it down. Never repeat it to get another result |
   | `INCONCLUSIVE ... NO END: the port closed`, or any line with `The screen decides` | The log does not show how the load ended | Repeat the run if the screen said `LOADED`, to get a whole log, or if you pressed RESET yourself before 30 seconds while the count was still moving. If the screen said `NOT LOADED`, the count stood still or the badge did not answer, X2 has failed: write it down and do not repeat it, whatever the log says |
   | Any other `INCONCLUSIVE` | The log is cut or does not fit the run | Write it down. Repeat the run only if the screen said `LOADED` |

   The screen and the log must agree. If the screen said `NOT LOADED`, X2 has failed, whatever the log says.
4. Do runs 2 to 6 a second time, and step 3 again.

One `NOT LOADED` is a failure of the part, on the screen or in the log. The log has the error.

The app can show the fault. In the emulator, on the image of 26 December without the fix, the worker failed in two of four runs with HOME, once with an `OSError` and once with a wrong byte. With the fix it loaded in all four. This is no result for a badge.

### X3. Format settings volume while a worker runs

**Only with the fix that stops the apps before this format, which the RC has, and always last.** It erases the boot apps and preferences. It does not erase the Wi-Fi networks, which are on the app volume. The recovery screen offers this format only when the settings volume cannot be mounted, so step 2 breaks that volume first. A worker can then have no file open on it. These steps show that the badge stops the worker first and that the new volume is good.

1. **Ask the maintainer: "Shall I erase the settings of this badge now? The backup is good."** Go on only after a yes. After a no, go to step 10.
2. End the log in the second terminal with Ctrl-C. Break the settings volume in the first one:

   ```sh
   python3 -c "import sys; sys.path.insert(0, 'tools/hwbench'); import simsteps; print(simsteps.SPOIL_SETTINGS)" > "$CMP/spoil.py"
   mpremote connect /dev/serial/by-id/*"$SERIAL"* resume run "$CMP/spoil.py"
   ```

   It prints `spoiled`. The badge is now at its prompt, and no button works. Start the log in the second terminal again.
3. Press RESET. The launcher opens and says `No default app set.`
4. Select `Load test` and press B. The worker loads. Wait 15 seconds. Press A.
   - Expect: `LOADED`. So the worker runs.
5. Go to the launcher. Select `Storage and recovery` and press A.
   - Expect: RECOVERY, with `Settings: unmounted`.
6. Select `Format settings volume` and press A. The screen says `ERASE?` and `SETTINGS`. Press B three times.
   - Expect: the launcher with `Boot apps and preferences erased. Apps kept.`
   - If it says that an app did not stop and nothing was erased, write that down. That is the refusal of the fix, and the format did not run. Go to step 10.
7. Go to the launcher. Select `Processes` and press A.
   - Expect: the worker's slot, `WK`, is free. Write down what stands there.
8. Set the boot apps: `FG: loadtest`, `WK: none`. Press RESET.
   - Expect: LOAD TEST counts the seconds, so the new volume kept the setting over a restart. No worker runs now, so `NOT LOADED` after 30 s is right. You need not wait for it.
9. Run `extra log "$XLOG"` again. Look at the line of the format, with the time of today. Write down two separate things:
   - **The worker stopped first.** Expect `GOOD ... the worker was stopped first`. `FAILED` is a failure, also when the screen looked right. `INCONCLUSIVE` proves nothing: write it down. You may then do steps 2 to 9 again in this session, before the restore. Ask the question of step 1 again first. Do not repeat a `FAILED`.
   - **The format finished.** The log cannot show this, because the badge prints its line before it begins. It finished if the screen said `Boot apps and preferences erased` in step 6 and Load test started by itself after the RESET in step 8.
10. End the log with Ctrl-C and go on with [Restore](#5-restore).

`Format the app volume` is not tried here. Without its fix, a file that a stopped app left open is closed after that format and writes into the new volume. The author of the fix has shown this in the emulator: a worker had a file open, the volume was formatted, four new files were written from the prompt, and a soft reset followed. One of the new files was damaged, and there was a lost cluster. A shorter trial for this document, with a RESET in place of the new files and the soft reset, showed nothing on the image without the fix. So the short steps would prove nothing on a badge, and the steps that show the fault need the prompt and a check of the volume. The emulator run and the host test of the fix cover it.

## After the session

1. The report of [Record](#4-record), step 5, is `$CMP/report.md`. If there is no report yet, run that command now.
2. Copy [the template](evidence/emulator-comparison-template.md) to `docs/evidence/` under a new name and fill it in from the report. For each step that is not `agreed`, add the cause: a limit of the emulator that its [README](../tools/sim/README.md) names, a fault of its model that was fixed, or a fault of the firmware.
3. Fill in the table of the [extra parts](#extra-parts-for-the-badge-only) from what you wrote down. It stays apart from the results of the comparison.
4. Commit no picture, no log, no backup and no JSON record. Leave out the serial number.

## The buttons of each step

The recorder prints the same lists. The words are short descriptions. The sheet has the exact screens.

**SMOKE.1**

1. A: the clock, 12:00 or a little later
2. HOME: the launcher, clock selected, A RESUME at the bottom

**H4.02a**

1. UP: the launcher, page 2, Storage and recovery selected
2. A: RECOVERY, with Settings: unmounted, USB disk mode selected
3. DOWN: Format the app volume selected
4. DOWN: Format settings volume selected
5. A: ERASE? SETTINGS 0/3
6. B: 1/3
7. B: 2/3
8. C: RECOVERY: Cancelled: nothing was written.

**H4.02b**

1. UP: the launcher, page 2, Storage and recovery selected
2. A: RECOVERY, USB disk mode selected
3. DOWN: Format the app volume selected
4. DOWN: Format settings volume selected
5. A: ERASE? SETTINGS 0/3
6. B: 1/3
7. B: 2/3
8. B: the launcher: Boot apps and preferences erased. Apps kept.

**H5.02**

1. DOWN: Minutely selected
2. DOWN: Processes selected
3. DOWN: Settings selected
4. A: SETTINGS, Wi-Fi selected
5. UP: System selected
6. UP: Boot apps selected
7. A: BOOT APPS, FG: none selected
8. A: FG: clock
9. DOWN: WK: none selected
10. B: WK: minutely
11. DOWN: Save selected
12. A: Saved; applies at the next boot.

**H5.07b**

1. HOME: the launcher, clock selected, A RESUME at the bottom
2. DOWN: Minutely selected
3. DOWN: Processes selected
4. DOWN: Settings selected
5. DOWN: Files selected
6. A: FILES, apps/ selected
7. A: /system/apps, the row .. selected
8. DOWN: clock/ selected
9. DOWN: minutely/ selected
10. B: DELETE? minutely, Stops first: worker
11. A: the launcher: Deleted minutely

**H5.05**

1. HOME: the launcher, clock selected, A RESUME at the bottom

**H5.06**

1. DOWN: Minutely selected
2. DOWN: Processes selected
3. A: PROCESSES: FG clock held, WK Minutely running
4. DOWN: WK Minutely selected
5. B: WK free, Stopped #1

**H5.07**

1. HOME: the launcher, Processes selected
2. DOWN: Settings selected
3. DOWN: Files selected
4. A: FILES, apps/ selected
5. A: /system/apps, the row .. selected
6. DOWN: clock/ selected
7. DOWN: minutely/ selected
8. B: DELETE? minutely, Nothing of it is running.
9. A: the launcher: Deleted minutely

**H5.09**

1. UP: the launcher, page 2, Storage and recovery selected
2. UP: USB disk mode selected

**H8.4**

1. HOME: the launcher, Caf? selected, incompatible
2. A: Rename this folder
3. DOWN: CLOCK selected
4. DOWN: Disk test selected
5. A: a green bar, DISK TEST and 3cf6043b
6. HOME: the launcher, Disk test selected
7. DOWN: Processes selected
8. DOWN: Settings selected
9. A: SETTINGS, Wi-Fi selected
10. A: WI-FI, Status selected
11. DOWN: Saved file malformed selected, wifi.json: not JSON
12. HOME: the launcher, Settings selected
13. DOWN: Files selected
14. A: FILES, apps/ selected, wifi.json in the list
15. A: /system/apps, the row .. selected
16. DOWN: Caf?/ selected
17. A: Name not readable
