# V1 bench procedure (deferred)

Nothing on this page has been run. No hardware operation was performed for U05. Each run needs the maintainer's explicit request for that badge, a backup of its files first, and a separate evidence PR that records the board, the candidate commit and image digest, the setup, expected and observed behavior, and traces with credentials removed.

The candidate's identity, digests and host evidence are in [V1 qualification](v1-qualification.md). The runs below turn its open hardware gates into recorded runs. Sessions 1 and 2 ran the 11 December 2026 bench image, UF2 SHA-256 `b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526`; that digest is historical. The current sources build a different image. [V1 qualification](v1-qualification.md#the-candidate) names both, and every run records the digest it flashed.

## Before any run

1. Build the image and record its digest:
   ```sh
   nix build .#tufty2350-v1-candidate
   sha256sum result/zenibaos-v1-candidate.uf2
   ```
   Use the `.#tufty2350-v1-candidate` package. Plain `nix build` makes the LED bring-up image, `result/zenibaos.uf2`, which has no shell and no Settings pages: do not flash it for these runs. Compare the digest with the current build in the [candidate table](v1-qualification.md#current-build-host-only). At commit `951aaac6bcbe2ded03891efab2403eb92d241514`, the seven-page candidate with the System page, it is `2e14f8a54df8f47e339b426473650a365149854e0c91a2ee6174158693134699`, from a host build no badge has run. A newer commit gives another digest; record it with the commit. The 11 December bench image, `b07fa13c…`, is not what the current sources build.

   `bench` (`tools/hwbench`) still pins `b07fa13c…` and refuses any other image. Before a run on a newer image, move that pin in its own change.
2. Build the audit and record its `memory.txt` and `apps.txt`:
   ```sh
   nix build .#checks.x86_64-linux.tufty2350-v1-candidate -o v1-audit
   cat v1-audit/memory.txt v1-audit/apps.txt
   ```
   On the current build the audit runs 57 checks (36 on the 11 December bench image). Check that every check line in `v1-audit/report.txt` reads `ok` and that its `image sha256` line matches step 1. It pins the three reference app digests (`APP_SHA256` in `experiment/candidate/audit.py`) and records them in `apps.txt`. The audit also checks that the P08 gate modules are still frozen in the image, so the repeat below can run on it.
3. Back up the badge as in [board services](board-services.md#1-back-up-the-badge), then record the private volume with `bench record` as in [the lifecycle gate](lifecycle-gate.md#bench-procedure). `record` writes `root-before.txt`, copies every root entry and reads each copy back, and once complete it refuses to run again.
4. Flash: hold HOME (BOOT), press RESET and copy `result/zenibaos-v1-candidate.uf2` to the `RP2350` drive. The candidate boots the shell directly; the `COLD BOOT` screen belongs to the P08 image's own `main.py` and does not appear here.
5. On a badge that last ran stock 3.x firmware, open Storage and recovery (launcher row 910), choose Format settings volume and confirm. The candidate leaves a stock LittleFS volume [unmounted](storage.md#boot-mount), and the confirmation screen erases only after three presses of B, as described in [the launcher](launcher.md#screens). Until the format, Boot apps reports `Not saved` and `bench install` has no volume to write. After this format, the owner's stock files come back from the board backup taken in step 3 ([board services](board-services.md#1-back-up-the-badge)), reflashed with the stock firmware, not through `bench restore`, which would stop at its `root-before.txt` comparison. Record that the format was done.

## Repeat P08 on the candidate

The candidate keeps the P08 gate modules frozen: the audit checks that `zeniba_p08.py`, `zeniba_p08_apps.py` and `zeniba_p08_trace.py` have all of their string constants in the image. But the gate does not start by itself. On P08's own image, `main.py` runs `zeniba_p08.main()` at boot; the candidate's `main.py` runs the shell. Start the gate by hand:

1. Provision as in [the lifecycle gate](lifecycle-gate.md#bench-procedure): the fixture's certificates and server, `bench record`, then `bench install`. `bench install` runs after the format in [Before any run](#before-any-run), step 5. P08 reads `/zeniba-net.json` (`CONFIG` in `experiment/lifecycle/zeniba_p08.py`) and the trust anchor `/zeniba-ca.der`; both live on the private volume, which the candidate mounts at `/` (`PRIVATE_ROOT` in `experiment/volumes/zeniba_volumes.py`).
2. Boot with C held at start. The host fixture shows this starts recovery and nothing else: `C held at start: recovery, nothing started, no radio`, and a recovery boot attaches no extension.
3. At the console press Ctrl-C, which leaves the shell (`experiment/launcher/main.py`), then run the gate:
   ```text
   import zeniba_p08; zeniba_p08.main()
   ```
4. Capture the run and correlate it as in [the lifecycle gate](lifecycle-gate.md#bench-procedure) steps 7 to 9: `mpremote connect "$DEV" repl --capture <name>.log`, press A and HOME when the run asks, then correlate with `experiment/lifecycle/correlate.py` once the fixture's `aborted` record for the `owned` transfer arrives. The `COLD BOOT` screen and its `power_on_run=1` first-run rule belong to the P08 image's own `main.py`; on the candidate the gate starts from the REPL after the shell has booted, so record what `BEGIN` reports.

Session 2 passed P08 four times from the candidate's REPL. Two more runs failed through the bench: one began before the operator was ready, one with a clock that had been set without a reset. If the gate refuses to start because the shell or the volumes already hold a resource, record the message and fall back to the `tufty2350-p08-lifecycle` image of the same commit, and record that the candidate itself was not the image tested.

## The wearer workflow on a badge

The order follows the workflow of the host fixture `experiment/candidate/test/candidate.py`. Each item says what to do and quotes the check the fixture makes for the same step; the badge evidence records what you saw against that check. The fixture's attach and coexist cases run on the host only and have no badge step.

1. In USB disk mode, copy `apps/clock` and `apps/minutely` from this repository to `/system/apps`, and copy `wifi.json` ([the Wi-Fi file](network-config.md#the-wi-fi-file)) to `/system/`. Enter USB disk mode from launcher row 900, "USB disk mode", the recovery menu's "USB disk mode", or a double-tap of RESET, as [the USB disk doc](usb-disk.md) describes. Copy, over USB disk mode, a DER root certificate (at most 4,096 bytes) that validates the server named by `URL` in `apps/minutely/worker.py` to `/system/ca.der`. P08 reads its anchor from `/zeniba-ca.der` on the private volume, installed by `bench install`, while the shell and its workers read `/system/ca.der` on the public volume. The fixture's install case checks `clock is installed as a foreground app`, `minutely is installed as a worker with service minutely` and `the installed clock is byte-identical`.
2. Eject the badge from the host. The fixture performs the eject inside the same case, and its boot afterwards finds both packages, as in item 1's checks.
3. Choose Settings, then Boot apps, select clock as the foreground and minutely as the worker. The fixture checks `Boot apps opens its screen`, `FG clock and WK minutely chosen` and `the pair is saved`.
4. Reset. The fixture checks `the boot log shows the saved pair`, `both defaults run after the reboot`, `the reference clock draws the time` and `the worker got the network and its first fetch ended OK`.
5. Press HOME. The fixture checks `Home opens the launcher with the clock held` and `U02's Home hook recorded the held clock`.
6. Open Processes, move to the worker slot and press B. The fixture checks `Processes shows the held clock`, `Processes shows minutely running independent`, `the worker stopped by request`, `worker stop: slot free, no error screen`, `the held clock is untouched`, `the one stop routed through the shell` and `no request and no hand-over after the stop`.
7. Open Files, go to `apps/minutely`, press B and confirm the delete. The fixture checks `B on minutely asks first`, `the launcher says Deleted minutely`, `the folder is gone and the clock stays listed` and `the saved worker is cleared, the clock kept`.
8. Reset. The fixture checks `the boot log shows worker None` and `the clock runs, the worker slot is free, no request`.
9. In USB disk mode, copy a deliberately truncated `apps/clock/main.py` over the installed one, the way an interrupted copy would leave it.
10. Reset. The fixture checks `the broken clock returns to the launcher with the reason`, `the foreground slot is free` and `disk mode and recovery stay listed`.
11. Hold C at start. The fixture checks `C held at start: recovery, nothing started, no radio` and `a recovery boot attaches no extension`.
12. In USB disk mode, copy the intact `apps/clock/main.py` back over the broken one.
13. Reset. The fixture checks `the repaired clock boots as the default`.

## Measurements under the combined workload

Run these with the candidate flashed and the workload above active, so the measurement matches what the fixture exercises. The status column quotes [session 2](evidence/v1-hw-session-2.md#measurements).

| Quantity | Instrument | Where it is recorded | Status |
| --- | --- | --- | --- |
| Button-to-pixel latency | None in the image. The P08 trace stamps the time the input service first observed the edge, and board services' `input latency_us_*` starts at the observation, not at the pin or the pixel. Needs an instrument: an external camera filming the button and the panel, or a GPIO probe. | An external recording kept with the evidence PR, not the badge log | Partly: 22 ms median from the pin to the sent frame (H7.09). Open with a camera |
| Callback duration | The P08 `RADIO` line: `callback0_us_max`, `callback1_us_max`, the longest guest callback on each core since `init()` | The P08 run log | 1.50 s on core 0 (held on purpose), 476 ms on core 1 |
| Radio servicing gaps | The P08 `RADIO` line: `gap_us_max`, `gap_active_us_max`, `gaps_over_20ms`, `gaps_over_50ms`, `gaps_over_100ms`. The `LIMIT radio-gap unmeasured` line applies: the CYW43 driver is serviced from its own interrupt and background work, which nothing here times. | The P08 run log | `gap_active_us_max` 119 to 149 ms |
| Flash stalls | `zeniba_s02.main()`, the S02 bench the image carries from the S02 storage base. Its `WINDOW` lines count the flash units per save window, and the log carries `stall_max_us`. Start it from the candidate's REPL as for P08, with the fixture serving and provisioning in place, and correlate with `experiment/storage/correlate_s02.py`. | `badge.log` and the correlator's output | `stall_max_us` 58,695, `CORRELATE RESULT PASS`. H6.09 runs the bench with the changes of `s02_code()` in `tools/hwbench/badgecode.py`: core 1 and the saves start after the first body bytes, one chunk per 100 ms, long saves of 160 KiB |
| SRAM and PSRAM peaks | The P08 `MEM` lines: `sram static`, `malloc_live_max`, `arena_max_since_power_on`, `gc_used_max`, the stack watermarks. Quote the cold run: only the first run after a cold boot has arena numbers that start clean, and record `power_on_run` with every `MEM` line. | The P08 run log | Static 229,964 B, arena 3,220 B in the cold run; highest of four runs: heap 8,131,136 B, stacks 4,840 and 2,088 B |
| Queued IPC and launcher-open memory | U02's console line `procman: Home gen=%d queued=%d free=%d alloc=%d`, printed when Home holds the foreground | The badge log of a run that presses Home with requests outstanding | Five events queued while held, at least four endings delivered after the resume; 76,000 B in use at the launcher, measured after the `gc.collect()` the hook ran until HF13. Without it `alloc` also counts garbage not yet collected, so the same run can read higher. Since the second HF13 fix both figures are the runtime's last heap sample, up to about 2 s old |

- Flash stalls: the S02 bench samples core 1's loop counter just outside each save call (`l0, c0` before and `l1, c1` after, in `experiment/storage/zeniba_s02.py`), so a core 1 that is blocked for the whole save can still show progress. Only the "a collection ran during a save" rule catches that case. Read the flash-stall result with that in mind. The fix is deferred to the hardware bench phase.

## Timed power run

The planning workload is ten screen-on hours with the clock displayed and one web update per minute.

1. Start on a full charge.
2. Boot the candidate, choose clock as the foreground and minutely as the worker through Boot apps, and let it run for ten hours with one request a minute.
3. Log the completed requests, their lateness, the screen-on time and the elapsed time until the badge shuts down or the battery empties.
4. Brightness. The board starts the backlight at 230 of 255 (`BACKLIGHT_DEFAULT` in `experiment/board-services/src/display.c`). The shell runs at the level saved in Settings, Display, 128 until one is saved ([display settings](display-settings.md)). For this run leave it at 3/5, with Dim after and Screen off at Never. Screen off and Sleep set the backlight to 0, and waking from either restores the saved level. Recovery and the USB disk screen run at 230, and leaving them returns the launcher to 128. There is no wearer brightness setting, so the planning estimate's "50% brightness" has no setting on this image. Record the level actually used for the whole run.
5. The battery is a 1,000 mAh LiPo per Pimoroni's specification ([hardware](hardware.md)). That is a specification, not a measurement.
6. Fill the measured inputs, the baseline current, the charge per request, the usable capacity assumption and the brightness level, into the [ten-hour estimate](v1-qualification.md#ten-hour-power-estimate).

## Restore

As in [the lifecycle gate](lifecycle-gate.md#bench-procedure), in the order the gate lists them:

1. Flash the stock firmware: hold HOME and press RESET to get the `RP2350` drive, then copy `tufty2350-reference.uf2` or the published `tufty-v3.1.1-micropython.uf2` to it (step 10).
2. `bench restore <every capture of the session, including partial ones>` (step 11). It puts the original provisioning files back, deletes only entries it can prove came from the runs, and compares the root listing with `root-before.txt`.
3. Only after the restore ends with `restore verified`, `bench finish` (step 12), which deletes the private directory holding the owner's provisioning, the backup and the Wi-Fi key.