# V1 hardware validation plan

This plan turns the open hardware gates of the V1 candidate into recorded runs on one retail Tufty 2350. It orders the runs so that each one depends only on runs already passed, says which steps a person must do, and names the evidence each step leaves. [`tools/hwbench`](../tools/hwbench/README.md) runs the host side of every step and stops for the operator at the manual ones.

[Session 1](evidence/v1-hw-session-1.md) (10 December 2026) ran H0 to H5 on the candidate before the fixes HF1 to HF4. Session 2 runs H0 and H2 to H10 on the rebuilt one, with the re-checks of the fixes as steps H3.10, H3.11, H4.06, H5.04 and H5.14. The result of each run goes into an evidence document, as the [implementation plan](v1-implementation-plan.md#dispatch-and-evidence) requires.

## What is being validated

These are the current H0.01 pins. No session has run this candidate, which has [HF16](v1-hardware-fixes.md#hf16--an-app-and-a-worker-can-load-at-the-same-time); [what to repeat](v1-bench.md#what-to-repeat-for-hf16). [Session 3](evidence/v1-hw-session-3.md) lists the earlier pair used for the eight P08 runs and the candidate used after HF15.

| Item | Value |
| --- | --- |
| Candidate | `tufty2350-v1-candidate`, UF2 sha256 `1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695` |
| P08 image | `tufty2350-p08-lifecycle`, UF2 sha256 `783b05ba89e52ac522cd64e57f051bdb85dcbca99eeaada7dcfb5d322ffecfb4` |
| Board test image | `tufty2350-boardtest`, UF2 sha256 `caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f` |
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

Follow the [lifecycle gate](lifecycle-gate.md#bench-procedure) as written. P08 reads its provisioning from the stock LittleFS, so this phase runs before the candidate formats it. `bench record` and `bench install` on stock firmware, flash the P08 image, the HF1 tap test (H3.10: one short tap while nothing polls the input service must come back as one press) and the same after a soft reset with taps made at the pin (H3.11, HF5, which also checks that the backlight runs, HF6), three soft runs and one cold run, each correlated with `correlate.py`. Manual: A and HOME when the log asks, the replug for the cold run, a video of the `replace` screen. Gates: P08's five items, and the P04, P05 and P07 items its scenarios cover.

### H4 · Candidate bring-up

| Step | Kind | Action | Evidence and gates |
| --- | --- | --- | --- |
| H4.01 | auto | Flash the candidate | Digest, boot log: frozen shell on the rp2 port, private volume `unmounted` with the stock reason (S02, S03, U01) |
| H4.02 | manual | Storage and recovery, Format settings volume, three presses of B | Private volume `formatted` then `mounted`, the confirmation screen photographed (S03, U01) |
| H4.03 | manual | Reset with C held | Recovery screen, "C was held at start", nothing started, no radio (U01: GPIO 10) |
| H4.04 | manual | Double-press RESET; the host then hashes the drive against the H1 backup and ejects it | USB disk screen, the stock files unchanged, no radio, status reaches the host, normal boot after (S05) |
| H4.05 | manual | Hold HOME, press RESET | `RP2350` drive still reachable (S05), then reset back |
| H4.06 | manual | Select a stock package in the launcher, then open recovery | No solid blocks in `!`, `_`, `( )`, `'` and `,` (HF4) |
| H4.07 | auto | Before H4.04, in disk mode: put the H1 drive backup back and remove everything else | Copy time (S05) |

The first-frame time after a reset (U01) comes from the log timestamps of H4.01 and H5.03.

The emulator does H4.02 and H4.03 on the native image, and no longer on the candidate, which this plan tests ([what it covers](../tools/sim/README.md#recovery-and-the-wearers-workflow)); both still need their badge run, for the panel, the real stock volume and the C button.

### H5 · The wearer workflow

The 13 steps of the [V1 bench](v1-bench.md#the-wearer-workflow-on-a-badge), in the order of the host fixture. The host does every copy in USB disk mode, entered with `zeniba_disk.request()` from the REPL, and checks each file's digest after the eject. The operator does every button press. Each step quotes the fixture check it mirrors and the console line that shows it on the badge.

| Step | Kind | Action | Console evidence |
| --- | --- | --- | --- |
| H5.01 | auto | Copy `apps/clock`, `apps/minutely`, `wifi.json` and `ca.der` to `/system`, eject | Digests match after the eject; `launcher: 2 packages` |
| H5.02 | manual | Launcher, Settings, Boot apps: foreground clock, worker minutely | `boot apps saved foreground='clock' worker='minutely'` |
| H5.03 | auto | Reset through the REPL | `boot selection foreground='clock' worker='minutely'`, `worker Minutely spawned`, `foreground clock launched`, `Wi-Fi join started` in that order |
| H5.04 | manual | Read the clock; wait for the first fetch | The time advances; the worker's first fetch ends OK; dnsmasq logs one `example.com` query |
| H5.05 | manual | HOME | Launcher opens with the clock held; `procman: Home gen=...` |
| H5.06 | manual | Processes, worker slot, B | `worker Minutely stopped`, slot free, the clock untouched, no request after the stop |
| H5.07 | manual | Files, `apps/minutely`, B, confirm | `deleted package minutely`; the selection keeps the clock and clears the worker |
| H5.08 | auto | Reset | `boot selection foreground='clock' worker=None`, no worker, no DNS query |
| H5.09 | auto | Disk mode, overwrite `apps/clock/main.py` with its first half, eject | Digest of the truncated file on the badge |
| H5.10 | auto | Reset | `clock failed to start` with the reason; foreground slot free; disk mode and recovery listed |
| H5.11 | manual | Reset with C held | Recovery, nothing started, no radio, no extension attached |
| H5.12 | auto | Disk mode, copy the intact `main.py` back, eject | Digest matches |
| H5.13 | auto | Reset | The repaired clock boots as the default and draws the time |
| H5.14 | manual | Settings, Date & time, Set manually: one hour later, then set | `clock set to ...`; the PCF85063A and the always-on timer both hold the new time (HF2). The host then sets the right time through `rtc_set()` |

Gates: U05's integrated workflow, and the U01, U02, U03, U04 and S04 to S06 items it exercises: the shell frozen on the rp2 port, a real USB copy and eject, HTTPS with `/system/ca.der` and the set clock, the Processes and Files screens on the panel, real stop and delete times.

An emulator check, `tufty2350-sim-workflow-netnative`, does H5.02, H5.05 to H5.07, H5.10, H5.11 and H5.13 with the same buttons ([what it covers](../tools/sim/README.md#recovery-and-the-wearers-workflow)). It finds regressions early. It passes no step of this plan. Since 25 December 2026 it runs the native image and no longer the candidate. The candidate then has only the [smoke check](../tools/sim/README.md#smoke-check) in the emulator, so a fault in these steps that only the candidate has shows on a badge first. A badge is still needed for the real panel, the Wi-Fi join and the first fetch, the network silence after a stop, real stop and delete times, the copies over USB and the buttons.

### H6 · Benches from the candidate's REPL

The P08 and IPC steps start on the badge's raw REPL after a soft reset that does not run the frozen `main.py`, or after a recovery boot where noted. `$BENCH` must be a private directory of its own here, because `bench record` runs once per directory.

| Step | What | Gates |
| --- | --- | --- |
| H6.01 | `bench record` of the candidate's private volume, then `bench install` | |
| H6.02 to H6.05 | Recovery boot (C held), then three runs of `zeniba_p08.main()` | U05 P08 repeat, callback duration, radio gaps |
| H6.06, H6.07 | Cold boot into recovery, then the cold run. The recovery boot already counts as one start, so `BEGIN` reports `power_on_run=2` | U05 memory peaks |
| H6.08 | Correlate the four runs with the candidate's version string. If the gate refuses to start on the candidate, record the message and fall back to H3's image | U05 P08 repeat |
| H6.09 | `zeniba_s02.main()` with the fixture serving `--log-chunks`, correlated with `correlate_s02.py`. The bench starts core 1 and the saves after the first body bytes and uses longer saves and a slower stream, because the TLS handshake takes 11 s while core 1 allocates (`s02_code()`) | U05 flash stalls, S02 |
| H6.10 | `bench restore` | |
| H6.11, H6.12 | The packages `ipcsrv` and `ipcfg`: answers, `PEER_GONE` then `MISSING` after a stop by system code, a new worker, HOME with four requests outstanding. `ipcsrv` has no `on_event`, so its answers after the Wi-Fi join re-check HF8, and the `MISSING` counter must rise by the refusals the foreground saw, which re-checks HF9 | S01, U02 queued IPC |
| H6.13 | Reinstall `clock` and `minutely` and verify that clock starts | H6.12 saves the pair. If it was skipped, use H5.02 and H5.03 before testing the worker. |
| H6.14 | Generated packages copied in disk mode: scan time and heap at 5, 30 and 64, with clock and minutely among them and running | S04, U01 scan time |

### H7 · Measurements under the combined workload

With clock and minutely running:

| Quantity | Instrument | Gate |
| --- | --- | --- |
| Button-to-pixel latency | 10 presses of DOWN in the launcher and 10 of A on the clock, filmed at 240 fps; count frames from contact to the first changed pixel | U05 |
| Home to launcher drawn | The same video, HOME presses | U02 |
| Home hook time | `procman: Home` lines and any `hook ... took` line | U02 |
| Held foreground over 10 minutes | `gc.mem_free()` and queued events once a minute (H7.08). At least six samples while held; the growth is the median of the last three minus the median of the first three | U02 |
| Per-minute requests for one hour | dnsmasq query log on the hotspot, the worker's sequence on its screen | U04 |
| Screen off across a fetch, sleep and wake | Rows 300 and 310: panel dark, fetch completes, wake restarts the defaults with new instance numbers, wake latency on video | U04 |
| Current: awake, screen off, asleep, during a fetch | Inline meter, LiPo unplugged, 60 s average each | U04, U05 power inputs |
| Wi-Fi leave and rejoin | Scripted (H7.06), three runs: the hotspot off for 60 s, off for 180 s, and off during a soft reset and back 80 s after the shell started. The badge prints the link note, `WLAN.status()`, the worker's `STARTS` and `LATEST` and the network service's `joins` and `retries` when they change. Each run passes when the link left `up` while the hotspot was off, is `up` again within 100 s of the hotspot's return, and a request that started after that ends with status 0 within 150 s. The runs take about 450 s, 570 s and 320 s | U01, U04 |
| DOWN in the launcher to its frame, without the finger and the panel, and presses lost | 200 presses made at the pin with varying gaps, timed with `ticks_us()` (H7.09) | U05, P02 |
| Home press to the launcher's frame, without the button and the panel | Ten presses by system code, timed with `ticks_us()` (H7.07) | U02 |

### H8 · Robustness

| Step | What | Gates |
| --- | --- | --- |
| H8.1 | Power cut during a selection save, LiPo unplugged, repeated 10 times. The loop saves three pairs in turn; after each cut the selection must be the last one printed or the one being saved | S03, S06 |
| H8.2 | USB unplugged during a large host copy, then repair | S05, U04 |
| H8.3 | `mkfs.fat -S 4096` from the host in disk mode; the selection survives | S05 |
| H8.4 | Names outside ASCII and mixed case written by Linux (`Café`, `CLOCK`) | S04, U03 |
| H8.5 | RTC across a LiPo removal with USB unplugged; the oscillator-stop flag | P02, U03 |
| H8.6 | Malformed `wifi.json` over USB; offline tools still work | S06 |

The emulator's [disk mode test](../tools/sim/README.md#disk-mode-test), on the image `tufty2350-netnative`, covers part of H8.2: a copy is cut with `usbip detach`, the badge stays in disk mode, the volume is repaired and the copy is made again. H8.2 still needs a badge for a real cable and the loss of VBUS on LiPo power, for flash timing and for a desktop's way of writing. It also covers part of [H8.3, H8.4 and H8.6](../tools/sim/README.md#host-format-file-names-and-broken-wi-fi-files), with Linux as the computer: `mkfs.fat -S 4096` keeps the saved selection, the badge handles `Café` and `CLOCK`, and two malformed `wifi.json` files are reported and left unchanged. Those steps still need a badge for the format tool and file manager of a desktop or another system, and for real cable and flash timing. No step here counts as passed because of an emulator test.

The emulator's [power cut check](../tools/sim/README.md#power-cuts) covers the flash states behind H8.1: it cuts one selection save, and one that erases a sector, at every erase and program, whole, half done and torn, and finds the old or the new selection each time. H8.1 still needs a badge for a real loss of power, for what a real sector holds after a stopped operation and for timing. It is not passed because of the emulator.

H9 is retired. Its identifier remains reserved for historical power measurements.

### H10 · Restore and report

Flash the stock `with-filesystem` image, copy the H1 drive backup back over USB and the LittleFS backup with `mpremote`, then `bench finish`. `hwbench report` renders the session as Markdown for the evidence PR, with credentials removed.

## Order and duration

| Session | Phases | Time with the badge |
| --- | --- | --- |
| 1 | H0, H1, H2 | About 2 hours |
| 2 | H3 | About 2 hours, mostly waiting on the paced transfers |
| 3 | H4, H5 | About 2 hours |
| 4 | H6, H7 | About 4 hours, one of them the per-minute hour |
| 5 | H8 | About 2 hours |
| 6 | H10 and the evidence PR | About 1 hour |

A failure in H1 to H4 stops the campaign until it is understood: every later phase assumes the board, the image and the volumes work. A failure in H5 to H8 is recorded and the next independent step runs.
