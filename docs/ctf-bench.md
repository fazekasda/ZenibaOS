# CTF hotspot bench run (CTF22)

`tools/hwbench/ctfbench.py` joins the laptop to the badge's own hotspot, plays the game over HTTP and checks that the hotspot ends when it should. The host tests run it against fakes. **It has not run on a badge**, and no time below is measured.

## What it needs

- A badge with the image `tufty2350-ctf` (its version is `zenibaos-ctf` with a release date, such as `zenibaos-ctf-20261223.1`, not `zenibaos-ctf-badge`) that has the radio and web tasks (CTF12, CTF19, CTF14), and the CTF packages with the page installed.
- No saved Wi-Fi network on the badge: `wifi.json` renamed as in [Install and play](ctf-install.md#back-up). The game needs none, and the run is written for a badge that joins nothing.
- `settings.json` as [below](#set-the-badge-for-a-run): mode hotspot, 2 players, at least the rounds lease, cache and route, and a season of its own. The run plays only those three.
- **Boot apps**, in Settings, with the worker slot at `None`. Another boot worker would hold the slot that CTF Controls needs, and a CTF worker started at each boot changes what the run sees after a restart.
- The badge on USB, and the laptop with a Wi-Fi adapter that NetworkManager manages.
- `sudo` for `iw`, `ip` and `tcpdump`. The run asks for the password at the start. If `sudo` forgets it during the run, the scans fail and the cases are "not checked".
- Optional: a second Wi-Fi adapter with monitor mode and no connection. Without it the beacon rate and the frames are "not checked".

## Set the badge for a run

The run adds two players with points to the season in `settings.json`. It refuses a season whose name does not begin with `bench-`, and one that already has scores. It never writes or removes a season file itself.

**First run.** Prepare the terminal, from the repository root:

```sh
nix develop .#bench
mkdir -m 700 "$HOME/ctf-bench"      # once; outside of every Git repository
export BENCH="$HOME/ctf-bench"
ls /dev/serial/by-id                # the badge is usb-..._SERIAL-if00
```

Make a backup with your own settings in place and keep it:

```sh
python3 tools/hwbench/ctfbench.py backup --serial SERIAL --go
```

Then select **USB disk mode** on the badge. The desktop may mount the drive by itself. If not:

```sh
lsblk -o PATH,LABEL,TRAN,SERIAL,MOUNTPOINTS    # the USB disk with the badge's serial number
udisksctl mount -b /dev/sdX                  # it prints the mount point
```

In `apps/ctf/settings.json` on the drive set `"season": "bench-1"`, `"mode": "hotspot"`, `"maxPlayers": 2` and at least the three phone rounds. Eject the drive (the file manager's eject, or `eject /dev/sdX`), which restarts the badge. Then make another backup: the run compares the badge with the newest one.

**Another run.** The season now has scores. In CTF Controls, **Change settings**, select **Season** and press A, so that `bench-1` becomes `bench-2`, then B to save. Or edit the file over USB as above. Then make a new backup. The badge keeps at most 8 seasons with scores. **Reset season**, while the settings name a bench season, removes that one.

**Afterwards, your own settings back.** Select USB disk mode, copy the file from the first backup to the drive, and eject:

```sh
cp "$BENCH/ctf-backup-SERIAL-FIRSTSTAMP/public/apps/ctf/settings.json" MOUNTPOINT/apps/ctf/settings.json
eject /dev/sdX
```

**The desktop and the drive.** A desktop may mount the badge's drive whenever it is in USB disk mode, also during `end.disk`, and may write its own files to it (a trash folder, an index). The run unmounts and ejects the drive itself. Do not open files on it then. Files that the desktop wrote make the next backup check fail, so make a new backup.

## Commands

From the repository root:

```sh
nix develop .#bench
export BENCH="$HOME/ctf-bench"             # made with mkdir -m 700, outside of every Git repository
ls /dev/serial/by-id                       # SERIAL is in usb-..._SERIAL-if00

# 0. Before the first run: keep a backup with your own settings, then set the
#    bench season over USB. See "Set the badge for a run" above.

# 1. Copy both volumes of the badge, after the season edit. The run refuses
#    without this copy.
python3 tools/hwbench/ctfbench.py backup --serial SERIAL --go

# 2. Look at what the run will do. Without --go nothing is touched.
python3 tools/hwbench/ctfbench.py run --serial SERIAL --iface wlan0

# 3. Run it.
export HWBENCH_SESSION=/path/to/new/empty/directory
python3 tools/hwbench/ctfbench.py run --serial SERIAL --iface wlan0 --go
```

Options of `run`:

| Option | Meaning |
| --- | --- |
| `--monitor wlan1` | The second adapter, for a capture |
| `--keep-capture` | Keep `$BENCH/ctf-air.pcap` |
| `--hands` | A person presses the buttons |
| `--image FILE.uf2` | Record the digest of the file you flashed. The badge cannot confirm it. |
| `--expect-version NAME` | The image name in `os.uname().version` to insist on, `zenibaos-ctf` by default. A release date after the name is accepted |

The backup covers every file of both volumes and says how many files and bytes each gave. It fails if a volume is not mounted or gives nothing. A badge that changed since then needs a new one.

The results are `results.json`, `report.md` and the usual session files in `HWBENCH_SESSION`. They do not hold the serial number, the Wi-Fi key or the cookies. Each case is pass, fail or not checked. Exit code:

| Code | Meaning |
| --- | --- |
| 0 | Every required case passed |
| 1 | A case failed, or the run broke off |
| 2 | It refused to start, or a required case was not checked |

All cases are required, except `air.beacon-rate` and `air.capture` without `--monitor`.

## Time and what the person does

About 15 minutes, as an estimate. The backup takes a few minutes more.

By default the laptop presses the buttons itself. It runs the firmware's shell from the console and pulls the button pins low, so a press takes the button's whole path. The person only types the `sudo` password and leaves the badge and the laptop alone.

With `--hands` the badge runs its own `main.py`, and the run prints one numbered instruction at a time and waits for Enter. You press: start a game, read the key off the badge and type it (it is not shown), Stop, Processes stop, open another app, Sleep, wake, USB disk mode, and you say whether the screen was dark and whether the launcher came back. The soft reset, the reset, the stop of core 0 and the hard fault still come from the console. Times of an end then count from your Enter, so press the button first and Enter right after it.

## What it changes on the laptop

- `--iface` leaves its connection for the whole run and stays idle between the steps, so no saved network comes back. **If that is the laptop's way to the internet, the laptop is offline until the run ends.** The dry run says so.
- A temporary NetworkManager connection `zeniba-ctfbench`, which is deleted. The key goes to `nmcli` on standard input and is not stored.
- One host route to `1.1.1.1` through the badge, for a few seconds.
- With `--monitor`, that adapter goes into monitor mode.

Every socket of the test is tied to `--iface` (`SO_BINDTODEVICE`), and nothing is sent if that fails. The run refuses a route on another interface that covers `192.168.4.1`, wider prefixes included, and after joining it also asks `ip route get`, which follows policy routing. A VPN that takes over all addresses has to be off.

It records the state in `$BENCH/ctf-network.json` first and restores it at the end, after an error and after Ctrl-C. After a killed run or a power cut, **the badge's hotspot can still be on: press RESET on the badge.** Then restore the laptop. A new terminal needs `nix develop .#bench` and `BENCH` set again:

```sh
export BENCH="$HOME/ctf-bench"
python3 tools/hwbench/ctfbench.py restore
```

That also deletes a capture that the killed run left. No firewall or saved connection is edited.

**The capture** holds every frame on the channel, from everybody near: hardware addresses, network names and encrypted traffic. It is deleted at the end unless `--keep-capture`. Never commit it. The check reads only the frames that name the badge as their sender. ACK and CTS frames name only their receiver, so **the capture does not show at which rates the badge sends ACK and CTS**. Look at those by hand in a kept capture.

## What it changes on the badge

Two players named `bench-a-...` and `bench-b-...` stay in the scores of the bench season with their points. Nothing else is written. The badge is reset many times and ends in its normal start, with no access point.

## Cases

- `prepare.*`: the port of the given serial number, the image version, a backup that matches every file on the badge, the settings and the season, and the recorded laptop state.
- `start.*`: a scan sees no network for 30 s after a reset and before Controls starts one. Then B, A, Start game and UP, and the scan sees it. The run confirms the selected row and the question before each press.
- `air.*`: fresh `iw` scans give the name, channel, 20 MHz, WPA2 with AES only, no WPS, the basic and supported rates and the beacon interval. The capture gives the beacon rate and the frames. Signal strength is the laptop's figure and only compares runs at the same place.
- `join.*`: the key of the join screen gets in. A wrong key then fails to authenticate, and the right one gets in again. NetworkManager says "Secrets were required" for a refused key. Any other failure of the wrong key is "not checked". The lease is 192.168.4.16 to .23 for 24 hours with no router and no DNS server, and only `--iface` leads to the badge. With a route through the badge, an outside address does not answer, and the badge answers no DNS query.
- `play.*`: the served files are the installed ones. Two players with their own cookies join and solve all three rounds with `rounds.py`, wrong answers bring the wait, a repeat adds nothing, a third player is refused, one player cannot use the other's round, and the leaderboard is right.
- `refuse.*`: a handful of malformed, oversized and slow requests, 8 silent connections, unknown routes, and a wrong Host, Origin or method. After each the game still answers. There is no flood.
- `end.*`: Stop, Processes stop, Sleep, soft reset, reset, core 0 stopped, a hard fault and USB disk mode. Each starts from a network that three scans in a row see. It is gone when three fresh scans in a row do not. Then the badge restarts, the network must not come back for 30 s, and the scores must still be in the season file. `end.home` checks that HOME and another app keep the hotspot. A hotspot that came up before and does not for a later case is a failure. USB disk mode runs last, because a soft reset after it can restart the badge.

| Case | How | Pass |
| --- | --- | --- |
| Most ends | The action itself | Gone within 5 s |
| `end.stall` | Ctrl-C on the console, then nothing | The badge restarts (the serial port goes and comes back) and the network is gone after 18 to 25 s. The boot line of the guard is recorded if it was seen, and only noted if not. |
| `end.fault` | Ctrl-C, then at once a read of `0x30000000` from the console, as `/fault` of the H02 worker does | The badge restarts and the network is gone within 5 s of the read, so before the 20 s timer. "Not checked" if the line returns without a fault, or the Ctrl-C took too long to tell the two apart. |

- `restore.*`: the badge restarts into its own start, and the laptop's adapter is as before. Either failing is a failure.

## What still needs phones or radio equipment

- Real phones: joining, the QR codes, mobile data beside a network without internet, and two phones loading the page at once. See the list below.
- The transmit power, the spectrum and whether anything is sent outside the channel: a spectrum analyser. A scan only shows that beacons were heard or not heard at the laptop.
- That nothing at all is transmitted after an end. Three scans without beacons do not prove it. A second receiver with a capture is better evidence.
- Range, and what happens at its edge.

## The maintainer's test with phones

Use an Android phone and an iPhone together. Keep mobile data on. Do each phone step on both.

1. On the badge, in the launcher, press B on **CTF Controls** to start the worker, then A to open it.
2. Select **Start game**, press A, then UP. Wait for the join screen.
3. Scan the Wi-Fi code with the camera and join. If the phone says that the network has no internet, choose to stay connected. Note what it asked.
4. On the badge press A. Scan the code of the page on both phones at the same time. Note whether the page opens at once.
5. On each phone take a different nickname that is not your name, and join. Both must get in.
6. Solve the three rounds. Check that each says it is saved and that the points grow.
7. Open the leaderboard. Both nicknames and their points are there.
8. Lock the phone for one minute, unlock it and reload. You are still the same player.
9. Turn Wi-Fi off, wait, turn it on again. Note whether the phone rejoins by itself and whether the page works.
10. Set the phone's text size to large. Every button and text must still be reachable.
11. On the badge: B, then A (**Stop CTF**). All four parts must show as ended.
12. The network disappears from the phone's Wi-Fi list, and the page no longer loads. Remove the saved network.
13. Write down phone model, system version and every step that failed. Do not write down the key.
