# Rehearse the CTF on a badge

Numbered steps for the maintainer, from a built image to a finished game. Each step says what to do, what you must see, what to write down and which gate it proves. A gate is a check that has not been passed yet. **Nothing of the present code has run on a badge.** An earlier image did, on 23 December 2026: [the hotspot start failed there](ctf-radio.md). Flash a badge only when you mean to, and keep a way back to V1 ([step 17](#17-go-back-to-v1)).

For the hour before the event, use [the short checklist](ctf-event-hour.md).

## The order, and the rule for the radio

- Steps 1 to 7 keep the radio off. Do them anywhere.
- Steps 8 to 16 may put the badge on the air. **Do them only in a permitted place**: a shielded box or a room away from other users, never at the congress.
- **Nothing goes on the air at the venue before steps 8 and 9 have passed**, and the [venue rules](ctf.md#can-we-run-it-at-congress) and the NOC allow it. Read the rules again shortly before the event.
- If a step fails, stop there. Write down what you saw and do not go on to a step that depends on it.

## Boot apps and restarts

A restart, also by ejecting the USB drive, starts whatever is in **Settings**, **Boot apps**. A worker there starts by itself. The game's worker starts with the radio off, but [step 8](#8-radio-bench-run-permitted-place-only) puts a bench worker in the same folder that goes on the air as soon as it starts. So both slots are `none` at every step except during the boot test of step 6. The screen writes this as `FG: none` and `WK: none (slot free)`.

**With the CTF worker in a boot slot, do not press HOME after a restart until the worker is ready.** Do not delete files or save Wi-Fi settings before that either. In Citizen press B, DOWN until **Capture the flag** shows, then B. `NO GAME YET` means ready. For any other answer, and when it fails, follow [the event list](ctf-event-hour.md#after-every-reset). B on CTF Controls loads the worker, too: wherever a step says B and A, [wait until the worker runs](ctf-event-hour.md#after-b-on-ctf-controls) before you press A. The fault behind this was seen in the emulator only ([what was seen](ctf-stability-performance.md#boot-freeze)).

**If you bring your own app and worker, use files only in the app and not in the worker.** The file systems have no lock, so data can be lost if both use files at the same moment. Use full paths, such as `/notes.txt`, not plain names ([the rules](ctf-event-hour.md#if-your-own-app-or-worker-uses-files)).

## Equipment

| Need | For |
| --- | --- |
| The badge, its cable, a computer with this repository | All steps |
| Two Wi-Fi adapters on the laptop: one in monitor mode, one that joins | Steps 8 and 9. The badge cannot show its own beacon rate. |
| Four phones or laptops and a fifth client | Step 8, H02 step 9 |
| A spectrum analyzer or a calibrated receiver | Step 9. The badge cannot show its transmit power. |
| An iPhone and an Android phone with mobile data | Steps 11, 13 and 16 |
| A laptop with `curl`, `nc` and `dig` | Step 12 |
| A web server for the four phone page files | Step 15 |

Without the equipment of step 9 the gate stays open. A strength compared with another device is an estimate, not a measurement.

## Record sheet

Keep one file per rehearsal, outside the repository. Write the date, the badge's board name, the commit, the UF2 digest, phone models and system versions. **Do not write down the hotspot key, the PIN or anything from your own settings.** Screenshots of the join screen show the key.

## Steps

### 1. Build the image

Do: [build](ctf-install.md#build) the image, the drive folder and V1.

```sh
git rev-parse HEAD
nix build .#tufty2350-ctf -o ctf
nix build .#ctf-drive -o ctf-drive
nix build .#tufty2350-v1-candidate -o v1
sha256sum ctf/*.uf2 v1/*.uf2
```

See: three builds without an error. The CTF UF2 of the documented image is `42460fca61a1ab1d380f10dc8f20f4ac0b2a1c26a3f3615bae1abca5ba119cdc` ([figures](ctf-network.md#figures)). A commit that changes the firmware gives another digest.

Write: the commit and both digests.

Gate: none. This is the host build. CI runs the image audit.

### 2. Flash and copy the apps

Do: on a badge that already runs ZenibaOS, first set both **Boot apps** slots to `none` and save. Then follow [Back up](ctf-install.md#back-up), [Flash](ctf-install.md#flash) and [Copy the apps](ctf-install.md#copy-the-apps). Check that `wifi.json` and `wifi.new` are renamed before you flash.

See: the launcher. It lists **CTF Controls** and **Model Citizens**. **Settings**, **Boot apps** shows `FG: none` and `WK: none (slot free)`. If it does not, set them and save. **Settings**, **System** shows the image `ZenibaOS CTF` and a build that begins `bw-1.29.0-gc-zenibaos-ctf`.

Write: the build line, and that the backup is complete.

Gate: none.

### 3. Put the settings on the drive

Do: in **USB disk mode**, look at `apps/ctf/settings.json`. [Copy the apps](ctf-install.md#copy-the-apps) keeps a file that was there before. If there was one, save a copy on your computer and replace it with [the hotspot example](ctf-hotspot.example.json), which has all six rounds. Set `season` to `rehearsal-1`, so that the event season stays clean. Fields are in [the settings file](ctf-settings.md). Set your name in `apps/citizen/settings.json` ([citizen-app.md](citizen-app.md#settings)). Eject.

See: the badge restarts into the launcher. Boot slots are `none`.

Write: season, mode, channel, SSID.

Gate: none.

### 4. Watch the USB log

Do: connect the cable and keep this open on the computer through all later steps that have a cable:

```sh
nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture ctf-log.txt
```

The port name may differ. After a restart, start the command again.

See: the badge's text lines. **Do not press Ctrl-C or Ctrl-D.** Ctrl-C stops the shell. With the hotspot up, the badge then ends the hotspot after 20 seconds and restarts.

Write: nothing yet. Keep the file and look through it for personal data before you share it. The game prints no key, but the bench worker of step 8 does: remove its `key=` values before the file is shared.

Gate: none.

### 5. First start, radio off

Do: in the launcher press B on **CTF Controls**, which starts the worker. [Wait until it runs](ctf-event-hour.md#after-b-on-ctf-controls), then press A. Do not choose **Start game**.

See: Controls opens. Rows that are not ready come first with a reason. With good settings, `Settings`, `Changes`, `Scores`, `Mode` and `Rounds` are fine, and in hotspot mode `Radio` says `off`. `Rounds` says `6 of 6 can be played`. A message such as `The worker does not answer` must not stay.

Write: how long the worker took to start and Controls to answer, and every row that is not fine.

Gate: worker load time and Controls on a badge ([CTF07, CTF08](ctf-interfaces.md#tasks), [worker](ctf-worker.md#open-badge-evidence), [Controls](ctf-controls.md#open-badge-evidence)).

### 6. Boot with Citizen and the CTF worker

This is the boot that froze on 23 December 2026. The [cause and fix](threaded-vm.md#the-parsers-arena) are in the image. The fix is not confirmed on a badge.

Do: **Settings**, **Boot apps**: `FG: citizen`, `WK: ctf`, save. Press RESET. Wait for `NO GAME YET` under **Capture the flag** in Citizen before you press HOME ([why](#boot-apps-and-restarts)). Repeat at least ten times, and once after the battery and cable were both off.

See: Citizen's name card each time, buttons react, and CTF Controls opens (launcher, A) with the worker answering. No freeze and no panic line in the log.

Write: the number of boots, every `failed to start` in the launcher, and every freeze or restart with its log lines. If the badge restarted by itself, read the [panic record](panic-recovery.md) before anything else restarts it. With the hotspot off, press Ctrl-C and type:

```python
import _zeniba
_zeniba.last_panic()
```

Ctrl-D restarts the shell afterwards, which starts the boot slots. A freeze that only ends with your RESET may leave no record.

Gate: [CTF30](ctf-interfaces.md#tasks). If the badge freezes, stop.

**Afterwards, in every case:** set both boot slots to `none` in **Settings**, **Boot apps** and save. This works as long as the badge starts normally. If it freezes at every start, C held at start opens recovery, but the slots cannot be changed from there. Take the apps off the drive first, as in [the event list](ctf-event-hour.md#when-it-freezes-at-every-start). From here on a restart starts the launcher only.

### 7. Play the badge rounds, radio off

Do: press B on **CTF Controls** in the launcher if no worker runs, then A. **Change settings**, set **Mode** to `offline`, save, press C to leave **Change settings**, **Start game**. Press HOME and set the [PIN](ctf-install.md#set-the-pin). Open **Model Citizens** from the launcher, press B, DOWN to **Capture the flag**, B, take a nickname and solve `lease`, `cache` and `route`. Press HOME, open CTF Controls with A, then press B and A to stop. Then set **Mode** back to `hotspot`: press HOME, B and A on CTF Controls, **Change settings**, save, C, then HOME.

See: each round says `SOLVED` and the total grows by 10. The three live rounds show as not available. **Stop CTF** shows all four parts ended.

Write: time to load and draw, anything unreadable, the points.

Gate: Citizen on a badge ([CTF09, CTF10](ctf-citizen.md#what-still-needs-a-badge)). Stop ends the worker.

### 8. Radio bench run (permitted place only)

**First, before anything is copied:** **Settings**, **Boot apps**, both slots `none`, save. The bench worker starts an access point as soon as it starts. In a boot slot it would go on the air at the restart after the eject, before the capture runs, and at every boot after.

Do: the whole [H02 run](ctf-radio.md#h02-the-bench-run), in one session with its capture running. Start the capture before you launch the worker. H02 step 4 ("then with one") and steps 12 and 14 use a saved Wi-Fi network. [Install and play](ctf-install.md) warns against one on this image, since no saved network path has run on a badge. Leave these out, and record them as not run, unless you decide to try them. Step 9 below is its part with separate equipment: measure the power before the clean-up described here. It uses its own small worker in place of `apps/ctf`. Keep a copy of your settings file. Do not flash another image at H02's end: stay on the CTF image. Afterwards remove the bench folder, copy `ctf` from `ctf-drive`, then your `settings.json` over its example. Check that the launcher shows **CTF Controls** again (not the bench worker) before any boot slot is set. Start from [retry on a badge](ctf-radio.md#retry-on-a-badge) if the start fails.

See: `event=state mode=2 phase=2` and `event=up address=192.168.4.1 channel=9 max_clients=4`. No beacon before a start and none after each end.

Write: all `access point:` lines, also of a start that worked, the `ms` of each call, `stack_peak` and `stack_fault`. The bench worker prints its network's key (`event=start … key=`) to the same log. Remove it before the file is shared. For the stack, with the access point off, press Ctrl-C and type:

```python
import _zeniba
_zeniba.stats()["stack_peak"]
_zeniba.stats()["stack_fault"]
```

Ctrl-D then restarts the shell and begins a new measurement.

Gate: H02, [CTF12](ctf-radio.md#the-list-of-ctf11) and [CTF26](ctf-radio.md#retry-on-a-badge). The station path gate H01 of the [network plan](network-implementation-plan.md) is separate. The game joins no network.

### 9. Check the radio with separate equipment

**Needs equipment the badge does not have.** Do: in the same session, before the clean-up of step 8, H02 steps 3, 4, 6 and 13: capture every channel, and measure the power.

See: channel 9 and 20 MHz only, beacons at 12 Mbit/s, no frame below 12 Mbit/s, beacon interval 102.4 ms, CCMP and PSK, at most 6 dBm. Also the channels that you may use at the venue.

Write: the capture file (keep it out of Git, it holds other people's addresses), the measured power and the instrument.

Gate: [CTF13](ctf-radio.md#radio-profile). Without the measurement the power is unknown and the venue gate is **not** passed.

### 10. Start the game's hotspot

Do: after step 8 no worker runs: press B on **CTF Controls** in the launcher, then A. **Start game**, A, check the name and channel in the question, UP.

See: `Starting the hotspot. This can take 30 seconds.` and then the join screen: the Wi-Fi code. A goes to the page code, then to the name, key and address as text.

Write: the seconds to the join screen, every `access point:` line, and whether the log has `rates, attempt 2`, `attempt 3` or `accepted, but rates(71)`.

Gate: [CTF26](ctf-radio.md#retry-on-a-badge), [CTF19](ctf-interfaces.md#tasks).

If it fails, Controls shows the reason. Find it here:

| Screen or log line | Meaning | Do |
| --- | --- | --- |
| `the radio failed, the USB log says why` and `access point: the radio refused …` or `did not keep …` | The radio did not take a setting, or read it back wrong. Nothing went on the air. | Save the lines. Do not change the rates. |
| `access point: on the air, … got …` | The rates were wrong once the network was up. It was switched off. A few beacons may have gone out. | Save the lines. Stop radio tests until it is explained. |
| `access point: the check reached its time limit` or `out of time` | The radio answered too slowly | Save the lines, switch off and on, try once more |
| `access point: the start failed at …` | A later part failed, named in the line | Save the line |
| `the radio refused` | A radio call raised an error | Wait, start again |
| `the network did not start` | The radio never reported the network as up | Start again, then restart the badge |
| `the server did not start` | Port 80 or a UDP port could not be opened | Stop, start again |
| `cannot read the pages` or `… is missing` | A file in `apps/ctf/www` is bad or gone | Copy the folder from `ctf-drive` again |
| `the radio did not go down` | The radio was not shown to be off | B to Stop, or switch the badge off |
| `hotspot not in this image` (row Mode) | This is not the CTF image | Flash `tufty2350-ctf` |
| `the radio is busy` (row Mode) | Another transfer or Wi-Fi change | Try again in a moment |
| `the radio does not work` (row Mode) | The radio could not be asked | Switch off and on. If it stays, save the log and use phone mode. |
| `The hotspot went down.` | The network ended during the game | Stop, then start again |
| After a restart: `core 0 stopped or a core faulted with the access point up` | A safety cut the radio's power | Save the whole log. A finding. |
| `ZenibaOS: the radio was not shown to be off; rebooting` | As it says | A finding, save the log |

Settings reasons and `cannot read the scores` are in [the worker's states](ctf-worker.md#states).

The automated run [`ctfbench.py`](ctf-bench.md) checks the start, the network, the three phone rounds and every end with a laptop. It needs a season `bench-1` of its own. If you run it, do it after this step: **Stop CTF** first, follow its page for the season, and afterwards put your `rehearsal-1` file back over USB.

### 11. Join with two phones

Do: the [phone test](ctf-bench.md#the-maintainers-test-with-phones), steps 1 to 10 (from step 3 if the game of step 10 still runs), on an iPhone and an Android phone at once, mobile data on.

See: both join, keep the network although it has no internet, and load `http://192.168.4.1/`. Each takes a nickname that is not their name.

Write: what each phone asks, whether it left the network, load time, and any failed step.

Gate: [CTF14](ctf-web.md#what-needs-a-badge-and-real-phones), [CTF22](ctf-bench.md).

### 12. Solve all six rounds

Phones do the first three on the badge's page, in step 11 if you have not yet. Do them as a player and check that the answer goes by itself and says it is saved.

| Round | Points | Lesson |
| --- | --- | --- |
| `lease` Lease Lost | 10 | tap four cards in order |
| `cache` Yesterday's Address | 10 | choose the address at three deliveries |
| `route` Wrong Platform | 10 | pick a desk for each parcel |

For the other three, use the laptop. Both places are taken by the phones of step 11, so first end one phone's session (CTF Controls, **End**, UP). Then join with the laptop in the badge's network, with a new nickname or that phone's to keep its points. The page shows the player's `SEED` for each round. Type the answer into the page.

**`ranges`, Partial Delivery.** The page shows, on macOS and Linux (`curl.exe` on Windows):

```sh
curl -i -H "Range: bytes=0-511" http://192.168.4.1/ranges/SEED
```

To finish, ask for the next parts with `bytes=512-1023` and so on. Watch the `ETag`. Start again when it changes, or add `-H 'If-Match: "THE-ETAG"'` and get `412` when it has. `curl -I` shows the length. The answer is the 16 marks at the ends of the 16 lines.

**`relay`, Relay Desk.**

```sh
echo "HELLO SEED" | nc -u -w 2 192.168.4.1 4210
echo "AGAIN SEED 7" | nc -u -w 2 192.168.4.1 4210
```

The first brings 14 datagrams, such as `7/12 GKV`, with copies and out of order, and `END 12`. One number from 2 to 11 is missing. The second asks for it: replace `7`. The answer is the 12 texts in order. On Windows the page shows a PowerShell command.

**`zones`, Split Jurisdiction.**

```sh
dig @192.168.4.1 -p 5300 _parcel._tcp.SEED.example SRV
dig @192.168.4.1 -p 5301 _parcel._tcp.SEED.example SRV
dig @192.168.4.1 -p 5300 _parcel._tcp.WORD-SEED.example SRV
dig @192.168.4.1 -p 5300 desk-XXXX.WORD-SEED.example TXT
curl http://192.168.4.1/zones/CODE
```

The page shows only the first command, with `nslookup` for Windows. A player finds the others in the replies: a referral to port 5301, a `CNAME`, two `SRV` records of which the lower number goes first, and a `TXT` record with `path=/zones/CODE`. The page text of the receipt is the answer.

See: each solved round shows the flag and the new total. A wrong answer says so, and after three wrong ones there is a wait of 30 seconds. The leaderboard has both players.

Write: every command that did not work on the laptop's system, the points, and a note on how hard each round was for a first-time player.

Gate: live rounds on a badge ([CTF16, CTF25](ctf-interfaces.md#tasks)), [CTF14](ctf-web.md#what-needs-a-badge-and-real-phones). The commands `curl`, `dig` and `nc` were run against the worker on a computer, not against a badge.

### 13. Leave a message and read it

Do: [turn messages on](ctf-install.md#turn-messages-on), send one from a phone, [read it](ctf-install.md#read-messages) on the badge and delete it.

See: the page says the badge has it. The name card shows an envelope. The inbox needs your PIN. C hides the text at once.

Write: the time to open and to delete. For the stack after the unlock, stop the game first, press Ctrl-C and type `import _zeniba`, then `_zeniba.stats()["stack_peak"]`. Ctrl-D restarts the shell, with the radio off. For step 14, press B and A on CTF Controls and start the game again. The key is new, so both phones forget the old network, scan the new code and join with their nicknames.

Gate: [CTF23](ctf-interfaces.md#tasks), [CTF06, CTF10](ctf-citizen.md#what-still-needs-a-badge).

### 14. The host's controls

With two players in the game, on CTF Controls:

1. **End** one player, confirm with UP. After a reload, their page offers to join again. Their points stay.
2. **New players**: A pauses. Now that a place is free, a third browser tries to join and is refused with `No new players at the moment.` A resumes. The ended player joins again with the same nickname and sees the points.
3. **Messages**: pause and resume.
4. B, then A: **Stop CTF**. See all four parts ended, and the network gone from both phones. Write any part that is not verified.
5. Press HOME, B and A on CTF Controls. **Reset season** on the first screen, then UP three times. See `Season rehearsal-1 has no scores now.`

Write: what each showed, and the time from Stop to the network gone.

Gate: [Controls](ctf-controls.md#open-badge-evidence), [CTF08](ctf-interfaces.md#tasks).

### 15. Restart in the middle of a game, then phone mode

**Restart.** Start the game again (the worker still runs after step 14), join both phones with the new key, solve a round, note the points, press RESET. See: no network after the restart, nothing starts by itself, scores stay. With the boot slots at `none` no worker runs after the restart: press B, then A on CTF Controls, and start the game (A, then UP). The key is new, so each phone forgets the old network and joins with the new code. The player joins with the same nickname and sees the points. Sessions and unsaved answers are gone. Write the recovery time.

**Phone mode** uses no radio. Host `index.html`, `rounds.js`, `page.js` and `style.css` from `apps/ctf/www` at an `https://` address that ends in `/` ([hosting](ctf-page.md#hosting)).

1. **Stop CTF** first: B in Controls, then A. **Change settings** shows only with no game.
2. In **USB disk mode**, set `site` to your address in `apps/ctf/settings.json`. Keep the season; the [phone example](ctf-phone.example.json) shows the fields. Eject. The badge restarts and starts nothing.
3. Press B, then A on CTF Controls. **Change settings**, **Mode** to `phone`, B to save, C to leave. **Start game**, A.
4. Press HOME. In Citizen: B, **Capture the flag**, **NEW PLAYER**, B, **WRITE A NAME**, type the same nickname, then a round not yet solved. After **Stop CTF** Citizen lists no name. Scan the code with a phone and solve it there. On the badge press B and enter the six buttons. The badge asks `IS IT THE PHONE'S CODE?`: press B to send it. This is the award with a scan.

See: Controls shows the site address. Citizen shows a QR code with the site and the round's `#name.SEED`. The phone page shows the six buttons, the badge says `SOLVED`, and the leaderboard has the points. The three live rounds are not available. A code from another round or seed gives nothing. With the placeholder site, **Start game** is refused and Controls says that phone mode needs a real site address.

Write: the site, the two phones, whether the code scans from the panel, and whether 15 seconds between presses are enough.

Gate: [CTF29](ctf-interfaces.md#tasks), [phone page](ctf-page.md#what-needs-a-real-phone).

### 16. One hour: battery and heat

Do: stop the phone game (press HOME, open CTF Controls with A, then B and A). Press HOME, B and A on CTF Controls, set **Mode** back to `hotspot` in **Change settings** and save, then C. Charge the badge. Unplug the cable. Start a hotspot game. The key is new, so both phones forget the old network and join with the new code. Keep two phones connected and play now and then, with Citizen in front. Every 10 minutes read **Settings**, **Power** and feel the case, or measure it with a contact thermometer.

See: the hotspot and both phones stay. The badge answers. The Power page reads millivolts and a rough percentage, which are not a runtime estimate. There is no temperature reading in ZenibaOS.

Write: start and end values, the surface temperature, the minute of any stop, and the screen settings used.

Gate: battery drain and heat ([exit criteria](ctf.md#implementation-order-and-exit-criteria)). The radio's safety cuts do not measure either.

### 17. Go back to V1

Do: **Stop CTF**. Check that both **Boot apps** slots are `none`. A V1 file built before [HF16](v1-hardware-fixes.md#hf16--an-app-and-a-worker-can-load-at-the-same-time) (`e14e78a3…` and older) still has the boot fault of step 6, so a CTF worker and Citizen at boot can freeze it. From `3f8092fb…` on the fix is in, but no badge has run it. Then follow [Go back to V1](ctf-install.md#go-back-to-v1).

See: V1 starts, your files are there, saved networks work after the renaming. **Format settings volume** is not needed.

Write: the V1 digest, and that files and networks are back.

Gate: the way back ([what changing images keeps](ctf-install.md#what-changing-images-keeps)). Also check that flashing the CTF image again shows the scores and the PIN. Rename `wifi.json` again before that flash, as in [Back up](ctf-install.md#back-up).

## After the rehearsal

List the gates that passed, failed or were not run, one line each. A gate that was not run stays open. Put the results for others under `docs/evidence/`, without the key, PIN, addresses of other people's devices or your own settings.
