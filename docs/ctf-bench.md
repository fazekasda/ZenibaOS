# CTF hotspot bench run (CTF22)

`tools/hwbench/ctfbench.py` joins the laptop to the badge's own hotspot, plays the game over HTTP and checks that the hotspot ends when it should. The host tests run it against fakes. **It has not run on a badge**, and no time below is measured.

## What it needs

- A badge with the image `tufty2350-ctf` that has the radio and web tasks (CTF12, CTF19, CTF14), and the CTF packages with the page installed.
- `settings.json` with mode hotspot, 2 players and the rounds lease, cache and route. Change it in CTF Controls before the backup.
- The badge on USB, and the laptop with a Wi-Fi adapter that NetworkManager manages.
- `sudo` for `iw`, `ip` and `tcpdump`. The run asks for the password at the start. If `sudo` forgets it during the run, the scans fail and the cases are "not checked".
- Optional: a second Wi-Fi adapter with monitor mode. Without it the beacon rate and the frames are "not checked".

## Commands

From the repository root:

```sh
nix develop .#bench
export BENCH=/path/to/private/bench        # mode 700

# 1. Copy both volumes of the badge. The run refuses without this copy.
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
| `--keep-capture` | Keep `$BENCH/ctf-air.pcap`. It holds hardware addresses, so never commit it. |
| `--hands` | A person presses the buttons |
| `--image FILE.uf2` | Record the digest of the file you flashed. The badge cannot confirm it. |
| `--expect-version TEXT` | Part of `os.uname().version` to insist on, `zenibaos-ctf` by default |

The backup covers every file of both volumes. A badge that changed since then needs a new one. A run changes the season's scores, so make a new backup before the next run.

The results are `results.json`, `report.md` and the usual session files in `HWBENCH_SESSION`. Each case is pass, fail or not checked. Exit code 0 means that nothing failed, so read the "not checked" lines too. 1 means a failure or a broken off run. 2 means it refused to start.

## Time and what the person does

About 15 minutes, as an estimate. The backup takes a few minutes more.

By default the laptop presses the buttons itself. It runs the firmware's shell from the console and pulls the button pins low, so a press takes the button's whole path. The person only types the `sudo` password and leaves the badge and the laptop alone.

With `--hands` the badge runs its own `main.py`, and the run prints one numbered instruction at a time and waits for Enter. You press: start a game, read the key off the badge and type it (it is not shown), Stop, Processes stop, open another app, Sleep, wake, USB disk mode. The soft reset, the reset and the stop of core 0 still come from the console. Times of an end then count from your Enter, so press the button first and Enter right after it.

## What it changes on the laptop

- `--iface` leaves its connection for the whole run. **If that is the laptop's way to the internet, the laptop is offline until the run ends.** The dry run says so.
- A temporary NetworkManager connection `zeniba-ctfbench`, which is deleted. The key goes to `nmcli` on standard input and is not stored.
- One host route to `1.1.1.1` through the badge, for a few seconds.
- With `--monitor`, that adapter goes into monitor mode.

It records the state in `$BENCH/ctf-network.json` first and restores it at the end, after an error and after Ctrl-C. After a killed run or a power cut:

```sh
python3 tools/hwbench/ctfbench.py restore
```

No firewall or saved connection is edited.

## What it changes on the badge

Two players named `bench-a-...` and `bench-b-...` stay in the scores of the current season with their points. **Reset season** in Controls removes them, together with every other score of that season. Nothing else is written. The badge is reset many times and ends in its normal start, with no access point.

## Cases

- `prepare.*`: the port of the given serial number, the image version, a backup that matches every file on the badge, the settings, and the recorded laptop state.
- `start.*`: a scan sees no network for 30 s after a reset and before Controls starts one. Then B, A, Start game and UP, and the scan sees it.
- `air.*`: fresh `iw` scans give the name, channel, 20 MHz, WPA2 with AES only, no WPS, the basic and supported rates and the beacon interval. The capture gives the beacon rate and the frames. Signal strength is the laptop's figure and only compares runs at the same place.
- `join.*`: a wrong key does not get in, the key of the join screen does, the lease is 192.168.4.16 to .23 for 24 hours with no router and no DNS server. With a route through the badge, an outside address does not answer, and the badge answers no DNS query.
- `play.*`: the served files are the installed ones. Two players with their own cookies join and solve all three rounds with `rounds.py`, wrong answers bring the wait, a repeat adds nothing, a third player is refused, one player cannot use the other's round, and the leaderboard is right.
- `refuse.*`: a handful of malformed, oversized and slow requests, 8 silent connections, unknown routes, and a wrong Host, Origin or method. After each the game still answers. There is no flood.
- `end.*`: Stop, Processes stop, Sleep, soft reset, reset, core 0 stopped by Ctrl-C, and USB disk mode. Each starts from a network that three scans in a row see. It is gone when three fresh scans in a row do not, within 5 s, or 25 s for the stopped core 0. Then the badge restarts, the network must not come back for 30 s, and the scores must still be in the season file. `end.home` checks that HOME and another app keep the hotspot. USB disk mode runs last, because a soft reset after it can restart the badge.
- `end.fault`: always "not checked". The image has no bench step for a processor fault.

## What still needs phones or radio equipment

- Real phones: joining, the QR codes, mobile data beside a network without internet, and two phones loading the page at once. See the list below.
- The transmit power, the spectrum and whether anything is sent outside the channel: a spectrum analyser. A scan only shows that beacons were heard or not heard at the laptop.
- That nothing at all is transmitted after an end. Three scans without beacons do not prove it. A second receiver with a capture is better evidence.
- Range, and what happens at its edge.

## The maintainer's test with phones

Do it once with an Android phone and once with an iPhone. Keep mobile data on.

1. On the badge, start a game: CTF Controls, **Start game**, A, UP.
2. The join screen shows the Wi-Fi code. Scan it with the phone's camera and join.
3. If the phone says that the network has no internet, choose to stay connected. Note what it asked.
4. On the badge press A. Scan the code of the page. Note whether the page opens at once.
5. Take a nickname that is not your name. Join.
6. Solve the three rounds. Check that each says it is saved and that the points grow.
7. Open the leaderboard. Your nickname and points are there.
8. Lock the phone for one minute, unlock it and reload. You are still the same player.
9. Turn Wi-Fi off, wait, turn it on again. Note whether the phone rejoins by itself and whether the page works.
10. Set the phone's text size to large. Every button and text must still be reachable.
11. With both phones, open the page at the same time and join as two players.
12. On the badge: B, then A (**Stop CTF**). All four parts must show as ended.
13. On the phones: the network disappears from the Wi-Fi list, and the page no longer loads. Remove the saved network.
14. Write down phone model, system version and every step that failed. Do not write down the key.
