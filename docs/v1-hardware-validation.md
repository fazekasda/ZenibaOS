# V1 hardware validation plan

This plan turns the open hardware gates of the V1 candidate into recorded runs on one retail Tufty 2350. It orders the runs so that each one depends only on runs already passed, says which steps a person must do, and names the evidence each step leaves. [`tools/hwbench`](../tools/hwbench/README.md) runs the host side of every step and stops for the operator at the manual ones.

Session 1 (10 December 2026) ran H0 to H5; its results and findings are in [evidence/v1-hw-session-1.md](evidence/v1-hw-session-1.md). The result of each run goes into an evidence document, as the [implementation plan](v1-implementation-plan.md#dispatch-and-evidence) requires.

## What is being validated

| Item | Value |
| --- | --- |
| Candidate | `tufty2350-v1-candidate`, UF2 sha256 `ebd3ddc000666528e9f3d9fdeeabdef0a383bbad6e184f2dcb64a2553c3e2dfb`, built from `v1/hw-validation` at `19ebbf8`, which adds fixes HF1 to HF4; see [hardware fixes](v1-hardware-fixes.md) and [V1 qualification](v1-qualification.md#the-candidate) |
| P08 image | `tufty2350-p08-lifecycle`, UF2 sha256 `1bc5595cbf13e4e79c9dc417f1a2c68f178e4cdd2207a506770bd712ef3faae8` |
| Board test image | `tufty2350-boardtest`, UF2 sha256 `246d18b17ef1bc8ed954f2fcff33f954af6f3b7914c73a5a8c431df019f54331` |
| Stock firmware for restore | `tufty2350-reference` (`tufty2350-reference.uf2`, sha256 `f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc`) and its `with-filesystem` variant |

Session 1 ran the earlier candidate, UF2 sha256 `608c9f18…ab138`, built from `main` at `9b4b603`; its evidence records those digests.

Scope, as the maintainer chose on 10 December 2026: the board check, the P08 gate, the candidate's wearer workflow, U05's measurements and every per-task item that can run on the candidate image. The per-task experiment images (P04, P05, P07, S02 to S06) are flashed afterwards only for items the candidate runs leave open.

The badge is a spare. Its files are backed up first, but the runs may format both volumes, cut power during writes and end with a stock image and the backed-up files copied back.

## Bench

| Need | Setup |
| --- | --- |
| Badge | Retail Tufty 2350 with its 1,000 mAh LiPo fitted, USB-C data cable |
| Host | This repository and `nix develop .#bench` (Python 3, `mpremote`, `picotool`, OpenSSL, `dosfstools`). The user must be in `dialout` and allowed to mount removable drives with `udisksctl` |
| Network | A 2.4 GHz NetworkManager hotspot on the host's Wi-Fi adapter, sharing the wired uplink so the badge reaches `example.com`. NetworkManager's shared-mode dnsmasq maps `zeniba-fixture.test` to the hotspot address and logs DNS queries. TCP 8443 is open on the hotspot interface for the [paced fixture](paced-transfer-fixture.md) |
| Power meter | Inline USB-C meter between host and badge. It sees the USB input only, so current figures are taken with the LiPo unplugged, then the timed run uses the LiPo alone |
| Camera | Phone slow-motion video at 240 fps or more, for button-to-pixel latency |
| Private directory | `$BENCH`, mode 700, outside the checkout: the Wi-Fi name and key, `wifi.json`, the P08 provisioning, the LittleFS and drive backups. [`bench.sh`](../experiment/lifecycle/bench.sh) works on it as the [lifecycle gate](lifecycle-gate.md#bench-procedure) describes |
| Session directory | `$HWBENCH_SESSION`, mode 700, outside the checkout: image digests, step records, the serial log, photos and correlator output. It holds no credential, so its contents can go into an evidence PR after review |

The serial console is captured for the whole session by `serialmux`, which reopens the port each time the badge resets. Every step marks the log when it starts, so its checks read only what the badge printed during that step.

## How a step runs

Each step has an ID such as `H5.04`, a kind and the gates it gives evidence for.

| Kind | What happens |
| --- | --- |
| auto | The host does it: build, flash through the boot drive, copy files in USB disk mode, send REPL commands, read the log |
| manual | `hwbench` prints the instruction and what the screen should show, then waits. The operator acts and reports what the screen showed. The step's log checks run on what the badge printed after the mark |
| measure | A manual or auto step whose output is a number with its instrument, recorded even when no pass threshold exists |

A step passes when every log check matches and the operator's observation matches the expected screen. A failed step stops the phase. The operator decides whether to repeat it, skip it with a reason or end the session.

## Phases

### H0 · Host preflight (auto)

1. Build the four images and check the digests above. Build the candidate, P08 and board test audits and keep `memory.txt`, `apps.txt` and `uf2-layout.txt`.
2. Run `candidate-host-tests`, `lifecycle-tests` and `hwbench` checks.
3. Create the fixture certificates for `zeniba-fixture.test` and the manifest for the default body.
4. Fetch the certificate chain of `example.com`, keep its root as `$BENCH/ca.der` (at most 4,096 bytes) and check that it validates the chain with `openssl verify`.
5. Write `$BENCH/wifi.json` for the hotspot ([format](network-config.md#the-wi-fi-file)) and `$BENCH/zeniba-net.json` for P08.
6. Bring the hotspot up and check from the host that `zeniba-fixture.test` resolves through its dnsmasq and that the fixture answers on 8443.

### H1 · Identify, back up and set the clocks (stock firmware)

| Step | Kind | Action | Evidence |
| --- | --- | --- | --- |
| H1.01 | manual | Plug the badge in, powered on | Serial port appears |
| H1.02 | auto | `os.uname()`, `gc.mem_free()`, the USB serial number | Stock version, PSRAM heap size |
| H1.03 | manual | Double-press RESET for the stock disk mode | `TUFTY` drive appears |
| H1.04 | auto | Copy the whole drive to `$BENCH/tufty-drive/`, hash every file, eject | File list and digests |
| H1.05 | manual | Press RESET if the eject did not restart the badge | The stock launcher |
| H1.06 | auto | `bench record`: LittleFS root backup, read back twice | `root-before.txt` |
| H1.07 | auto | Set both clocks with the `fixture.py rtc` snippet through the raw REPL, then `rtc --check` and `rtc-state` | `RTC_OK`, `trusted` |
| H1.08 | auto | Stock Wi-Fi: scan, then join the hotspot | The hotspot listed, the join time |
| H1.09 | manual | Hold A for 3 s | A reads pressed while HOME reads released |

H1.02, H1.07, H1.08 and H1.09 are also the P02 checks on stock firmware: PSRAM heap, both clocks, Wi-Fi and buttons.

### H2 · Board services (board test image, P02)

Flash `zenibaos-boardtest.uf2` and run the [board services checks](board-services.md#3-run-the-board-services-image). The host captures the boot report and the 10 s reports and parses `[display]`, `[psram]`, `[clock]`, `[claims]`, `[sram]` and `[input]`. Manual: photograph the screen, press each button short and long during transfers, tap each one as briefly as possible. Ten presses filmed in slow motion give the first button-to-pixel figure on the simplest image. Gates: P02's ten items.

### H3 · P08 lifecycle gate (P08 image)

Follow the [lifecycle gate](lifecycle-gate.md#bench-procedure) as written. P08 reads its provisioning from the stock LittleFS, so this phase runs before the candidate formats it. `bench install` on stock firmware, flash the P08 image, three soft runs and one cold run, each correlated with `correlate.py`. Manual: A and HOME when the log asks, the replug for the cold run, a video of the `replace` screen. Gates: P08's five items, and the P04, P05 and P07 items its scenarios cover.

### H4 · Candidate bring-up

| Step | Kind | Action | Evidence and gates |
| --- | --- | --- | --- |
| H4.01 | auto | Flash the candidate | Digest, boot log: frozen shell on the rp2 port, private volume `unmounted` with the stock reason (S02, S03, U01) |
| H4.02 | manual | Storage and recovery, Format settings volume, three presses of B | Private volume `formatted` then `mounted`, the confirmation screen photographed (S03, U01) |
| H4.03 | manual | Reset with C held | Recovery screen, "C was held at start", nothing started, no radio (U01: GPIO 10) |
| H4.04 | manual | Double-press RESET; the host then hashes the drive against the H1 backup and ejects it | USB disk screen, the stock files unchanged, no radio, status reaches the host, normal boot after (S05) |
| H4.05 | manual | Hold HOME, press RESET | `RP2350` drive still reachable (S05), then reset back |

The first-frame time after a reset (U01) comes from the log timestamps of H4.01 and H5.03.

### H5 · The wearer workflow

The 13 steps of the [V1 bench](v1-bench.md#the-wearer-workflow-on-a-badge), in the order of the host fixture. The host does every copy in USB disk mode, entered with `zeniba_disk.request()` from the REPL, and checks each file's digest after the eject. The operator does every button press. Each step quotes the fixture check it mirrors and the console line that shows it on the badge.

| Step | Kind | Action | Console evidence |
| --- | --- | --- | --- |
| H5.01 | auto | Copy `apps/clock`, `apps/minutely`, `wifi.json` and `ca.der` to `/system`, eject | Digests match after the eject; `launcher: 2 packages` |
| H5.02 | manual | Launcher, Boot apps: foreground clock, worker minutely | `defaults foreground='clock' worker='minutely'` |
| H5.03 | auto | Reset through the REPL | `boot selection foreground='clock' worker='minutely'`, `worker minutely spawned`, `foreground clock launched`, `Wi-Fi join started` in that order |
| H5.04 | manual | Read the clock; wait for the first fetch | The time advances; the worker's first fetch ends OK; dnsmasq logs one `example.com` query |
| H5.05 | manual | HOME | Launcher opens with the clock held; `procman: Home gen=...` |
| H5.06 | manual | Processes, worker slot, B | `stopping ... minutely`, slot free, the clock untouched, no request after the stop |
| H5.07 | manual | Files, `apps/minutely`, B, confirm | `Deleted minutely`; the selection keeps the clock and clears the worker |
| H5.08 | auto | Reset | `boot selection foreground='clock' worker=None`, no worker, no DNS query |
| H5.09 | auto | Disk mode, overwrite `apps/clock/main.py` with its first half, eject | Digest of the truncated file on the badge |
| H5.10 | auto | Reset | `clock failed to start` with the reason; foreground slot free; disk mode and recovery listed |
| H5.11 | manual | Reset with C held | Recovery, nothing started, no radio, no extension attached |
| H5.12 | auto | Disk mode, copy the intact `main.py` back, eject | Digest matches |
| H5.13 | auto | Reset | The repaired clock boots as the default and draws the time |

Gates: U05's integrated workflow, and the U01, U02, U03, U04 and S04 to S06 items it exercises: the shell frozen on the rp2 port, a real USB copy and eject, HTTPS with `/system/ca.der` and the set clock, the Processes and Files screens on the panel, real stop and delete times.

### H6 · Benches from the candidate's REPL

| Step | What | Gates |
| --- | --- | --- |
| H6.1 | P08 repeat on the candidate: a new `$BENCH` record of the candidate's private volume, `bench install`, Ctrl-C out of the shell, `zeniba_p08.main()`, three soft runs and the cold run, correlated. If the gate refuses to start on the candidate, record the message and the fallback to H3's image | U05 P08 repeat, callback duration, radio gaps, memory peaks |
| H6.2 | `zeniba_s02.main()` with the fixture serving `--log-chunks`, correlated with `correlate_s02.py` | U05 flash stalls, S02 |
| H6.3 | S01 IPC steps with two test packages: answers, `PEER_GONE` then `MISSING` after a stop, Home with requests outstanding | S01, U02 queued IPC |
| H6.4 | 64 generated packages copied in disk mode; scan time and heap at 5, 30 and 64 with the launcher open and a worker running | S04, U01 scan time |

### H7 · Measurements under the combined workload

With clock and minutely running:

| Quantity | Instrument | Gate |
| --- | --- | --- |
| Button-to-pixel latency | 10 presses of DOWN in the launcher and 10 of A on the clock, filmed at 240 fps; count frames from contact to the first changed pixel | U05 |
| Home to launcher drawn | The same video, HOME presses | U02 |
| Home hook time | `procman: Home` lines and any `hook ... took` line | U02 |
| Held foreground over 10 minutes | `gc.mem_free()` before and after, `procman: Home` lines | U02 |
| Per-minute requests for one hour | dnsmasq query log on the hotspot, the worker's sequence on its screen | U04 |
| Screen off across a fetch, sleep and wake | Rows 300 and 310: panel dark, fetch completes, wake restarts the defaults with new instance numbers, wake latency on video | U04 |
| Current: awake, screen off, asleep, during a fetch | Inline meter, LiPo unplugged, 60 s average each | U04, U05 power inputs |
| Wi-Fi leave and rejoin | Hotspot stopped for 60 s, then started | U01, U04 |

### H8 · Robustness

| Step | What | Gates |
| --- | --- | --- |
| H8.1 | Power cut during a selection save, LiPo unplugged, repeated 10 times; each boot must print one of the saved pairs | S03, S06 |
| H8.2 | USB unplugged during a large host copy, then repair | S05, U04 |
| H8.3 | `mkfs.fat -S 4096` from the host in disk mode; the selection survives | S05 |
| H8.4 | Names outside ASCII and mixed case written by Linux (`Café`, `CLOCK`) | S04, U03 |
| H8.5 | RTC across a LiPo removal with USB unplugged; the oscillator-stop flag | P02, U03 |
| H8.6 | Malformed `wifi.json` over USB; offline tools still work | S06 |

### H9 · Timed power run

Full charge, then the LiPo alone: clock and minutely, backlight at the boot level 230 of 255. The host pings the badge's hotspot address once a minute and keeps the dnsmasq query log, so it records each completed request and the minute the badge stops answering. Fill the measured inputs into the [ten-hour estimate](v1-qualification.md#ten-hour-power-estimate). Gate: U05's timed run.

### H10 · Restore and report

Flash the stock `with-filesystem` image, copy the H1 drive backup back over USB and the LittleFS backup with `mpremote`, then `bench finish`. `hwbench report` renders the session as Markdown for the evidence PR, with credentials removed.

## Order and duration

| Session | Phases | Time with the badge |
| --- | --- | --- |
| 1 | H0, H1, H2 | About 2 hours |
| 2 | H3 | About 2 hours, mostly waiting on the paced transfers |
| 3 | H4, H5 | About 2 hours |
| 4 | H6, H7 | About 4 hours, one of them the per-minute hour |
| 5 | H8, H9 | About 2 hours, then 10 to 12 unattended hours |
| 6 | H10 and the evidence PR | About 1 hour |

A failure in H1 to H4 stops the campaign until it is understood: every later phase assumes the board, the image and the volumes work. A failure in H5 to H9 is recorded and the next independent step runs.
