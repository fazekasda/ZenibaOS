# CTF: the hour before the event

A short list for the wearer. The full run is in [the rehearsal guide](ctf-rehearsal.md). **Nothing of the present code has run on a badge.** Do not use the hotspot at the venue unless the [radio steps](ctf-rehearsal.md#8-radio-bench-run-permitted-place-only) 8 and 9 passed and the venue allows it. Otherwise use phone mode.

## After every RESET

This holds for every restart with the slots of [step 6](ctf-rehearsal.md#6-boot-with-citizen-and-the-ctf-worker), also after ejecting the USB drive. It also holds after waking from **Sleep**, which starts the saved apps again.

1. **Do not press HOME yet.** Do not delete files or save Wi-Fi settings either. The CTF worker is still loading, and HOME at that moment can break it.
2. In Citizen press B, then DOWN until **Capture the flag** shows, then B.
3. Wait for `NO GAME YET`. Then the worker is ready and HOME is safe. `SETTINGS` also means ready, but the settings file is missing or bad.
4. `NOT READY`: it asks again by itself for a few seconds only. After that press B. `NO CTF RUNS` or `NO REPLY`: wait, then press B to ask again. The worker may still be loading.
5. Not ready after 1 minute: do not press HOME. Press RESET and wait again. If that does not help either, [take the apps away](#when-it-freezes-at-every-start) and copy them again.
6. HOME pressed too early: press RESET and wait, even if all looks fine.
7. The launcher already shows `Worker: CTF Controls failed to start` or `raised`: select **CTF Controls**, press B and [wait until the worker runs](#after-b-on-ctf-controls).

The minute is a guess. Nobody has measured the load on a badge. The fault was seen in the emulator only ([what was seen](ctf-stability-performance.md#boot-freeze)). With both slots at `none` no worker loads at a restart, and you can press HOME at once.

### After B on CTF Controls

The worker loads now, too. Where this guide or the rehearsal says B and A on CTF Controls, **wait between the two**:

1. Press nothing until `Worker CTF Controls running` shows. It comes only if the load ends within 1 second.
2. If it does not come, wait 1 minute. Then press DOWN until **Processes** is selected, and press A. Do not use UP. **With more than five folders in `apps` do not go there**: Processes is on another page, and the change reads the drive. Press RESET instead. With the slots of step 6, [wait for the worker](#after-every-reset) first; with `none` go on at once. Then take the extra folders off in **USB disk mode**, eject and start again.
3. Wait until `WK` shows `running`. Only then leave the page or press anything else. If `WK` shows `free`, the worker has failed: go back and press B on CTF Controls again.

A and C in the launcher read the drive, and so can a change to another page of icons. **Processes** itself does not, but leaving it does. This comes from the source and was not run.

### If your own app or worker uses files

1. **Use files only in the app, not in a worker.** A worker may read its own package with `_zeniba.read()` until its `start()` has returned, and nothing after that. The app and the worker run on two cores, and the file systems have no lock. If both use files at the same moment, reads can be wrong and data can be lost, **also with full paths**.

   An import is file use, too: the loader looks in the package before it takes a built-in module such as `json`. So import every module the worker needs at the top of its file, not later in an event handler. The exceptions are the objects that the system hands over, `zeniba_net`, `zeniba_wearer` and, for the CTF worker only, `zeniba_ctfstore`. Import each once its event has arrived ([Frozen services](ctf-interfaces.md#frozen-services)).
2. **Use full paths, such as `/notes.txt`, not plain names such as `notes.txt`.** This holds for every call that takes a file or folder name. It prevents one more fault: both cores build a plain name's path in the same memory, so a call can open, change or delete the wrong file, with no error ([what was seen](ctf-stability-performance.md#plain-file-names)). Do not use `os.chdir()`: it also moves the plain names of the other core. Names for `_zeniba.read()` stay as they are.
3. **Leave the drive (`/system`) alone until your worker answers.** Workers load from there. `/notes.txt` is on the settings volume, which loading does not use. No answer after 1 minute: do not press HOME, because the launcher reads the drive. Press RESET and wait again.
4. **Save with `with open(...)`. If you keep a file open, call `flush()` right after `open()` and after each write, in the same callback.** Save to the settings volume, for example `/notes.txt`. An app can be stopped at any time, also by Sleep, and its file stays open. The old file can later overwrite what the app saved after its restart, with no error ([example](author-guide.md#saving-files), there with a file on the drive).

## Checklist

1. Battery charged. Cable and a power bank with you.
2. At most five folders in `apps` on the drive. Citizen and CTF Controls are two of them. Then **Processes** is on the first page ([why](#after-b-on-ctf-controls)).
3. `apps/ctf/settings.json`: the event `season`, `mode`, `channel` and, for phone mode, your real `site`. It must not be a rehearsal season.
4. Season: a new one, or **Reset season** if it has old test scores.
5. **Settings**, **Boot apps**: as tested in [step 6](ctf-rehearsal.md#6-boot-with-citizen-and-the-ctf-worker), or `none`.
6. Restart. With the slots of step 6, Citizen's name card shows: [wait for the worker](#after-every-reset), then press HOME. With `none`, the launcher shows. CTF Controls has no row that is not ready: in the launcher press A with the slots of step 6, since the worker runs already, or with `none` press B, [wait until the worker runs](#after-b-on-ctf-controls), then press A.
7. Messages: PIN set, and `on` only if you want them.
8. Hotspot: **Start game**, A, UP. Join with one phone, open the page, **Stop CTF**. Press HOME, B and A on CTF Controls and start again. Phones must forget the old network, since the key is new.
9. Phone mode: **Start game**, A. Open one round in Citizen and scan its code with a phone on mobile data.
10. You know where **Stop CTF** is: B on CTF Controls, then A. Stop at once if the NOC or anyone with a rule asks.
11. Do not show the join screen to people who are not playing. It shows the key.

## When something fails

| What you see | Do |
| --- | --- |
| Badge frozen, buttons dead | Press RESET and [wait for the worker](#after-every-reset). If it freezes again at boot, see [below](#when-it-freezes-at-every-start). |
| The launcher shows `Worker: CTF Controls failed to start` or `raised` | Select **CTF Controls**, press B and [wait until the worker runs](#after-b-on-ctf-controls) |
| `The worker does not answer` | Press HOME, then B and A on CTF Controls. Or stop `WK` in **Processes**, then press B and A again. |
| Row `Settings` or state `invalid` | Read the field and reason. Fix `settings.json` over USB ([reasons](ctf-settings.md#when-the-file-is-refused)). |
| `cannot read the scores` | Try **Start game** again, or take the next season |
| `This season has scores with other points` | Take the next season or reset this one |
| Hotspot does not start | Read the reason on the screen. One more try. Then use [phone mode](#switch-to-phone-mode). The reasons and log lines are in [step 10](ctf-rehearsal.md#10-start-the-games-hotspot). |
| `The hotspot went down` | **Stop CTF**, then start again. If it happens twice, switch to phone mode. |
| Stop does not verify every part | **Processes**, stop `WK`, or switch the badge off |
| A phone does not stay connected | Choose to stay on the network without internet. Turn mobile data off if the page does not load. |
| A phone asks for the old password | Forget the network and scan the new code |
| A third player cannot join | Two players at once is the limit. End a finished session in Controls. |
| A player lost their session | They join with the same nickname. Points stay. If the page says `Somebody plays with this nickname now`, end that session first. |

## When it freezes at every start

Hold C while the badge starts, until the `RECOVERY` screen shows. No saved app starts. **You cannot change the boot slots from here**: after this start the launcher has no **Settings**, also not through **Open the launcher**. Take the apps away instead. You need a computer:

1. Select **USB disk mode** and press A.
2. Copy the folders `apps/ctf` and `apps/citizen` from the drive to the computer. They hold your settings. Check the copies, then always delete **both** folders on the drive, and eject.
3. The badge restarts into the launcher. In **Settings**, **Boot apps**, set **both** slots to `none` and save. **Do this before you copy anything back**, or the badge starts the same apps again.
4. In **USB disk mode**, copy the folders back and eject. Start the worker with B on CTF Controls.

Without a computer only **Format the app volume** is left: A, then B three times. **It erases every file on the drive**: all apps and their settings, assets, `wifi.json` and anything else you put there. There is no CTF until you copy the apps again. Scores and PIN stay. Afterwards press RESET and do step 3 before you copy.

What was tried of this, in the emulator only, on the native image and not the CTF image, one run each: C held at start, recovery, the start of USB disk mode (the folder was then deleted in the flash file, not over USB), and **Format the app volume** with the buttons. The eject over USB was not run there.

## Switch to phone mode

It needs a real site with the phone page, checked before the event ([step 15](ctf-rehearsal.md#15-restart-in-the-middle-of-a-game-then-phone-mode)). The badge's radio stays off.

1. **Stop CTF**, then A. See the hotspot ended. If not, switch off and on.
2. Press HOME, B and A on CTF Controls.
3. **Change settings**, **Mode** to `phone`, B to save, C to leave.
4. **Start game**. Citizen shows the invitation and each round's code.

The live rounds `relay`, `ranges` and `zones` are not playable in phone mode. Without a real site, use `offline`: players take turns on the badge. Changing `season` is not needed. The points stay.
