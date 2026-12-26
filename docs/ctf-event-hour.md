# CTF: the hour before the event

A short list for the wearer. The full run is in [the rehearsal guide](ctf-rehearsal.md). **Nothing of the present code has run on a badge.** Do not use the hotspot at the venue unless the [radio steps](ctf-rehearsal.md#8-radio-bench-run-permitted-place-only) 8 and 9 passed and the venue allows it. Otherwise use phone mode.

## After every RESET

This holds for every restart with the slots of [step 6](ctf-rehearsal.md#6-boot-with-citizen-and-the-ctf-worker), also after ejecting the USB drive.

1. **Do not press HOME yet.** Do not delete files or save Wi-Fi settings either. The CTF worker is still loading, and HOME at that moment can break it.
2. In Citizen press B, then DOWN until **Capture the flag** shows, then B.
3. `NO GAME YET` means that the worker is ready. So does `SETTINGS`, which reports a bad settings file. Now HOME is safe. `NO CTF RUNS` means that it is not: wait and press B to ask again.
4. If HOME was pressed too early, press RESET and wait, even if all looks fine.
5. If `NO CTF RUNS` stays, press HOME. If the launcher shows `Worker: CTF Controls failed to start` or `raised`, select **CTF Controls** and press B.

The fault was seen in the emulator only ([what was seen](ctf-stability-performance.md#boot-freeze)). With both slots at `none` no worker loads at a restart, and you can press HOME at once.

## Checklist

1. Battery charged. Cable and a power bank with you.
2. `apps/ctf/settings.json`: the event `season`, `mode`, `channel` and, for phone mode, your real `site`. It must not be a rehearsal season.
3. Season: a new one, or **Reset season** if it has old test scores.
4. **Settings**, **Boot apps**: as tested in [step 6](ctf-rehearsal.md#6-boot-with-citizen-and-the-ctf-worker), or `none`.
5. Restart. With the slots of step 6, Citizen's name card shows: [wait for the worker](#after-every-reset), then press HOME. With `none`, the launcher shows. CTF Controls has no row that is not ready: in the launcher press A with the slots of step 6, since the worker runs already, or B then A with `none`.
6. Messages: PIN set, and `on` only if you want them.
7. Hotspot: **Start game**, A, UP. Join with one phone, open the page, **Stop CTF**. Press HOME, B and A on CTF Controls and start again. Phones must forget the old network, since the key is new.
8. Phone mode: **Start game**, A. Open one round in Citizen and scan its code with a phone on mobile data.
9. You know where **Stop CTF** is: B on CTF Controls, then A. Stop at once if the NOC or anyone with a rule asks.
10. Do not show the join screen to people who are not playing. It shows the key.

## When something fails

| What you see | Do |
| --- | --- |
| Badge frozen, buttons dead | Press RESET and [wait for the worker](#after-every-reset). If it freezes again at boot, see [below](#when-it-freezes-at-every-start). |
| The launcher shows `Worker: CTF Controls failed to start` or `raised` | Select **CTF Controls** and press B |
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

Hold C while the badge starts, until the `RECOVERY` screen shows. No saved app starts. **You cannot change the boot slots from here**: after this start the launcher has no **Settings**, also not through **Open the launcher**. Take the app away instead. You need a computer:

1. Select **USB disk mode** and press A.
2. Copy the folder `apps/ctf` from the drive to the computer. It holds your `settings.json`. Then delete the folder on the drive and eject. The badge restarts without the worker.
3. If Citizen opens, press HOME. In **Settings**, **Boot apps**, set both slots to `none` and save.
4. If it still freezes, do the same with `apps/citizen`. A saved app that is missing opens the launcher, and **Settings** is there again.
5. In **USB disk mode**, copy the folders back and eject. Start the worker with B on CTF Controls.

Without a computer only **Format the app volume** is left: A, then B three times. **It erases all apps and their settings files**, so there is no CTF until you copy them again. Scores and PIN stay. Press RESET afterwards to get **Settings** back.

This way out was tried in the emulator only, on the native image and not the CTF image. USB disk mode was started there, but the folder was deleted in the flash file and not over USB.

## Switch to phone mode

It needs a real site with the phone page, checked before the event ([step 15](ctf-rehearsal.md#15-restart-in-the-middle-of-a-game-then-phone-mode)). The badge's radio stays off.

1. **Stop CTF**, then A. See the hotspot ended. If not, switch off and on.
2. Press HOME, B and A on CTF Controls.
3. **Change settings**, **Mode** to `phone`, B to save, C to leave.
4. **Start game**. Citizen shows the invitation and each round's code.

The live rounds `relay`, `ranges` and `zones` are not playable in phone mode. Without a real site, use `offline`: players take turns on the badge. Changing `season` is not needed. The points stay.
