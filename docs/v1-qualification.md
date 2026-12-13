# V1 qualification (U05)

U05 delivers four things: the V1 candidate image, the integrated host fixture that runs every extension and the reference apps together on one volume, the [author guide](author-guide.md), and the [bench procedure](v1-bench.md) that turns the open hardware gates into recorded runs.

No hardware operation was performed for U05 itself. Every result below comes from a host fixture or an artifact audit, except where a section names a bench session. [Session 2](evidence/v1-hw-session-2.md) ran the candidate on a retail badge; its results are in [Open hardware gates](#open-hardware-gates) and in the power estimate.

## The candidate

`nix build .#tufty2350-v1-candidate` builds the candidate as `result/zenibaos-v1-candidate.uf2`. Plain `nix build` does not: the default package is the LED bring-up image, `result/zenibaos.uf2`, with no MicroPython, shell or Settings pages. The candidate's board name ends in `(ZenibaOS V1 candidate)`, and its version string is `bw-1.29.0-gc-zenibaos-v1-candidate`.

The UF2 SHA-256 identifies the build, and a change to the frozen sources changes it. Session 3 used two builds. The 11 December image remains here for comparison.

- **the current build** below, used for the HF15 recheck on the retail badge
- **the pre-HF15 candidate** `316c8dbd…`, used for the [session 3 P08 runs](evidence/v1-hw-session-3.md)
- **the bench image of 11 December 2026**, which sessions 1 and 2 ran. Its table further down is historical and its digest no longer comes out of the current sources.

To check a build, run:

```sh
nix build .#tufty2350-v1-candidate
sha256sum result/zenibaos-v1-candidate.uf2
nix build .#checks.x86_64-linux.tufty2350-v1-candidate -o v1-audit
grep 'image sha256' v1-audit/report.txt
```

The digest `sha256sum` prints and the one the audit records must match each other and the current build's row. A different digest means different sources: name the commit with the digest wherever you record it.

### Current build

The candidate from `9aabf25` includes the seven Settings pages and HF13 to HF15. [Session 3](evidence/v1-hw-session-3.md) separates the checks on this image from those on the preceding build.

| Item | Value |
| --- | --- |
| Package | `tufty2350-v1-candidate` |
| UF2 sha256 | `26ea7b5e77d4c20dcb8dffdab852c3295ed2c8f5e2f370c77fdfe04f9a7e041a` |
| UF2 size | 3,362,816 bytes |
| Board name string | `Pimoroni Tufty 2350 (ZenibaOS V1 candidate)` |
| `zeniba_shell.py` sha256 | `b660f5869ce81324756588be92bf0980acb8322b0585e16399dc069e3fa8fe85` |
| U01 base image sha256 | `5638e8c0bdb0921a0e1f0a5b96bce15610e04c0169a72b818e4d4e503f3988bf` |
| Frozen settings modules | `zeniba_prefs`, `zeniba_wifi_page`, `zeniba_display`, `zeniba_power_page`, `zeniba_time_page`, `zeniba_profile`, `zeniba_system`, with `zeniba_device` and `zeniba_keyboard` |
| Reference app `apps/clock/main.py` sha256 | `864b73ff46dcbc98c56ce2b0b8a05a9154012730b5ed51545343383cf6bcef20` |
| Reference app `apps/minutely/app.json` sha256 | `c26b38842266c38d122db691b3d6f24d01d6be2f0484772fc473c22d0e75c88e` |
| Reference app `apps/minutely/worker.py` sha256 | `bbf000f32a01fb0b568fbba94eff17700c275165da6485914cb186b21341252c` |
| Image audit | 58 checks, ok |

The bench verifies these digests against `IMAGES` in [phases.py](../tools/hwbench/phases.py) before flashing.

### Bench image, 11 December 2026 (historical)

This is the image sessions [1](evidence/v1-hw-session-1.md) and [2](evidence/v1-hw-session-2.md) ran. It was rebuilt on 11 December 2026 from commit `281a457`, which adds the hardware fixes HF1 to HF9 from the bench sessions ([hardware fixes](v1-hardware-fixes.md)); its audit recorded the image digest, and it matched the value below. It predates UI01 and SET10 and has no System page.

| Item | Value |
| --- | --- |
| Package | `tufty2350-v1-candidate` |
| UF2 sha256 | `b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526` |
| UF2 size | 3,165,184 bytes |
| Board name string | `Pimoroni Tufty 2350 (ZenibaOS V1 candidate)` |
| `zeniba_shell.py` sha256 | `5e0d94bfc8d25aad87997999ccdbfcf1bcc7c566f709d1b2efe200f39a5f727f` |
| U01 base image sha256 | `68592228d39aa9b570fcc24aed11aaa1f31dcc33f39e01e51a6b0fb401423282` |
| Frozen extension `zeniba_procman` (U02) | `experiment/procman/zeniba_procman.py` |
| Frozen extension `zeniba_prefs` (U03) | `experiment/setup/zeniba_prefs.py` |
| Frozen extension `zeniba_files` (U03) | `experiment/setup/zeniba_files.py` |
| Frozen extension `zeniba_netapi` (U04) | `experiment/refapps/zeniba_netapi.py` |
| Frozen extension `zeniba_power` (U04) | `experiment/refapps/zeniba_power.py` |
| Reference app `apps/clock/main.py` sha256 | `a378fa3dd43935f4b81d04ac3ba978a7e07672d5dd936b667e566d3743095970` |
| Reference app `apps/minutely/app.json` sha256 | `c26b38842266c38d122db691b3d6f24d01d6be2f0484772fc473c22d0e75c88e` |
| Reference app `apps/minutely/worker.py` sha256 | `bbf000f32a01fb0b568fbba94eff17700c275165da6485914cb186b21341252c` |

The reference apps are not frozen. Packages are discovered as folders under `/system/apps`, which is the badge's USB drive mounted at `/system`, so a wearer installs the apps over USB the same way the host fixture does. The audit records their digests instead of freezing them, and the fixture's workflow case installs them over USB like the wearer does. The audit also pins the three app digests and fails a check if any of the three files changes.

UI01 redrew the firmware screens and the clock after that build ([console design](console-design.md)). The table above still names the image and the clock the bench session ran. The audit now pins the clock, `apps/clock/main.py` sha256 `864b73ff46dcbc98c56ce2b0b8a05a9154012730b5ed51545343383cf6bcef20`, redrawn by UI01 and given local time by SET09B ([date and time](date-time.md)); the two minutely files are unchanged. Session 3 used the redrawn screens. Observations from sessions 1 and 2 describe the earlier layout.

## Integrated host evidence

`experiment/candidate/test/candidate.py` is a fixture on U01's unix port. It attaches all five shell extensions together in the `EXTENSIONS` order, puts the reference apps from `apps/` on the public volume, and runs the wearer workflow on that one volume across reboots: install over USB, eject, choose and boot the defaults, Home, inspect and stop the worker, delete its package, then break the clock with an interrupted copy, confirm that the recovery gesture starts nothing, and repair it with a fresh copy over USB.

| Stage | What it shows |
| --- | --- |
| attach: all five extensions attach in EXTENSIONS order; rows in order | Every extension attaches, in the `EXTENSIONS` order, and the launcher rows come out in the fixed order |
| coexist: reserved row ranges, one home claimant, distinct screens | Each extension's rows lie in its reserved range, exactly one module claims Home, and no two extensions share a screen |
| coexist: every stop an extension makes goes through the shell | A stop an extension makes is routed through the shell's expect() path, not past it |
| clock: after a hard reset with the timer at 2021, the first worker fetch is not ERR_CLOCK | A hard reset restarts the always-on timer at 2021; `board.init()` copies the PCF85063A time and the minutely worker's first fetch ends OK, while the control boot with an unset chip logs `clock unset` and its fetch ends ERR_CLOCK without a socket |
| power: rear lights, auto brightness and Wi-Fi power saving over Screen off and Sleep (SET07) | With the rear lights on Low, automatic brightness on and power saving saved on, a boot lights the rear, follows the light and sets power saving before the join. Screen off and Sleep turn the rear lights off and stay dark while the light changes; every wake lights both at the level the light gives, and the network service after Sleep saves power too |
| profile: the snapshot beside zeniba_net, new copies after Sleep, gone when sharing ends (SET08) | With sharing on, both apps of a boot get their own `zeniba_wearer` beside the worker's `zeniba_net`. The new instances after Sleep get new objects. Off empties both at once, the fields stay and the network service is untouched ([profile](profile.md)) |
| backlight: every way back lights the saved level; idle over the running apps (SET01) | With 176 saved, a boot, the wakes from Screen off and Sleep and a dark screen left without a key all light 176. Dim and screen off run over the clock and the worker, which keep their instances. Recovery stays at 230, also after the gesture. |
| wifi: the page beside every extension; Sleep ends a join-once and wipes a typed password (SET06) | The Wi-Fi page opens from Settings with every extension attached. A slow scan keeps the panel lit through the Display idle times. A join once to an open network ends at Sleep, and the wake joins the saved network again. A password half typed for a scanned secured network is drawn masked; Sleep wipes the keyboard and drops the flow, and the page opens fresh. No SSID or key reaches the log ([Wi-Fi settings](wifi-settings.md)). |
| system: all seven Settings rows, both resets and Forget all with every extension; apps keep running (SET10) | With the clock and the `minutely` worker running on a live link, all seven Settings rows show at once and each page opens. Reset preferences empties `device.json`, clears the boot apps and revokes the clock's profile; both apps keep their instances and the worker keeps `zeniba_net`; level, power saving and rear lights change at once; `wifi.json`, apps and files stay. Forget all takes the link down while the worker keeps running, and the next boot starts no app and stays offline ([System page](system-page.md)) |
| workflow: install over USB, eject, choose and boot the defaults | A USB install of the two apps, an eject, and the first boot choosing and starting the saved defaults |
| workflow: Boot apps saves clock and minutely | Boot apps saves the clock as foreground and minutely as worker |
| workflow: the reboot starts the defaults | A reboot starts both saved defaults without further input |
| workflow: Home holds the clock and opens the launcher | Home holds the clock and opens the launcher; the worker keeps running |
| workflow: Processes shows both slots and stops the worker | Processes lists both slots and stops its worker through the shell |
| Files: deleting a package stops its running worker first | A delete of the minutely package stops its running worker through the shell before the delete happens, and the worker slot is already free when the first file is removed |
| workflow: Files deletes the minutely package | Files deletes the minutely package from the volume |
| workflow: the next boot starts the clock alone | The next boot starts the clock alone, with no worker |
| workflow: an interrupted copy breaks the clock | An interrupted copy of the clock package breaks the foreground |
| workflow: the recovery gesture starts nothing | The recovery gesture starts nothing while the clock is broken |
| workflow: copying the clock again repairs it | Copying the clock again repairs it and the workflow closes |
| backlight: recovery and USB disk mode at 230, the launcher back at 128 (SET00) | Recovery from the launcher and its erase confirmation run at 230 and the launcher returns to 128. Screen off still darkens the panel and its wake restores 128. A refused USB disk mode lights the disk screen at 230 and the launcher returns to 128. Runs last. |

The mutants in `experiment/candidate/test/candidate_mutants.py` each break one rule and must fail their designated check:

| Mutant | What it removes | The check that catches it |
| --- | --- | --- |
| U04 also claims home | A second home claimant added to `zeniba_power.py`; the shell then drops the power module | `all five extensions attached` |
| Sleep row outside U04's range | `ROW_SLEEP`'s place in U04's reserved range (310 becomes 150) | `each extension's rows lie in its reserved range` |
| the shell accepts a second home claimant | The shell's refusal of a second home claimant | `a second home claimant is refused` |
| Processes stops through the supervisor directly | The shell's stop routing in `zeniba_procman.py` | `every stop routed through the shell's expect()` |
| Boot apps drops the worker | The saved worker in the Boot apps selection | `the pair is saved` |
| U02 claims Home without opening the launcher | The launcher opening in U02's home hook | `Home opens the launcher with the clock held` |
| deleting a package keeps it as the saved worker | The `clear_selection()` call on package delete | `the saved worker is cleared` |
| Files deletes without stopping the package | The stop-before-delete call in `zeniba_files.py` | `the running worker was stopped through the shell before the delete` |
| Files removes the folder before stopping the package | The stop-before-delete order in `zeniba_files.py`: the folder removal moves ahead of the stop call | `the worker slot was already free when the first file was removed` |
| a foreground that fails is not reported | The shell's report of a failed foreground | `the broken clock returns to the launcher with the reason` |
| Display leaves the board's backlight level | The level that `zeniba_display` sets in `attach()` | `the candidate shell runs at backlight 128` |
| Display lights its level without registering it with the shell | `set_level()` replaced by a backlight call | `returning from recovery restores 128` |
| U04 replaces the saved level with its own | U04's check that no level is set yet | `the saved level is in use after a boot` |
| Screen off wakes at 128 | `restore_level()` on the wake press | `the wake from Screen off lights the saved level` |
| Sleep wakes at 128 | `restore_level()` in `wake()` | `the wake from Sleep lights the saved level` |
| the step hook lights 128 when a dark screen is left | `restore_level()` in `slow_poll()` | `a dark screen left without a key lights the saved level` |
| the end of a dim lights a screen that is off on purpose | The check for dark and bright screens when a dim ends | `Screen off from a dimmed launcher stays dark` |
| recovery from the launcher keeps the wearer's level | The shell's 230 when recovery opens | `recovery from the launcher runs at 230` |
| the rear lights stay lit in Screen off and Sleep | U04's dark screens in `zeniba_power_page.py`'s rule for the rear lights | `Screen off turns the rear lights off` |
| auto brightness runs over Screen off and Sleep | U04's dark screens among the pauses of automatic brightness | `Screen off stays dark while the light changes` |
| the saved Wi-Fi power saving is not set before the boot's join | The `set_power_save(True)` in `zeniba_power_page.attach()` | `saves radio power` |
| a new generation keeps the old facade | The per-generation hand-over in `zeniba_profile.hand_over()` | `after Sleep the new apps get zeniba_wearer` |
| the System page is not attached | `zeniba_system` among `zeniba_prefs.PAGES` | `all seven rows on the menu at once` |
| Reset preferences stops the running apps | A `quiesce()` added after the boot apps reset in `zeniba_system.py` | `both apps keep running; the worker keeps zeniba_net` |
| Forget all stops the worker with the link | A `quiesce()` added after `forget_all()` in `zeniba_system.py` | `the worker keeps running without the link` |

### Results

From a run on the build host, 10 December 2026, on `v1/hw-validation` at `19ebbf8`:

```text
80 checks
candidate: ok
mutants: 10 passed of 10
candidate host tests: ok
```

Each of the ten mutants fails its designated check, so all ten `ok   mutant` lines appear in the log.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-v1-candidate` runs [`audit.py`](../experiment/candidate/audit.py). On the current build it runs 58 checks and passes. The 11 December run on the bench image ran 36 checks. The audit inspects the built ELF and UF2 without running them and covers:

- identity: the board name and version string;
- layout: the S02 layout tool on the candidate and the U01, U02, U03 and U04 images, firmware growth of at most 96 KiB and at least 384 KiB left free in the firmware partition ([size budget](size-budget.md));
- the frozen code is the tested source: every string constant of the five extension modules, of `zeniba_shell.py` and of the three P08 gate modules is in the image, and every name in the shell's `EXTENSIONS` tuple is frozen;
- no function changed size and none was added, and static SRAM is U01's;
- the candidate's growth over U01 is the U02, U03 and U04 images' growth added up, within a slack of 256 bytes, so it adds nothing they do not;
- the reference apps the bench installs: each Python file compiles, the worker's `app.json` names its entry and service, and their sha256 digests are pinned;
- glyph coverage: every character the shell and the extensions draw, and every package and manifest name the S04 fixture uses, is a letter, a digit or a glyph of the clockface font.

The figures below describe the 11 December bench image. At `9aabf25` the candidate uses 1,681,112 B of flash, 88,692 B over U01, leaving 416,040 B free. Static SRAM use is 232,472 B on both images.

| Quantity | U01 | Candidate | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,569,076 B | 1,582,336 B | +13,260 B |
| Firmware partition free | 528,076 B | 514,816 B | -13,260 B |
| Static SRAM | 229,976 B | 229,976 B | 0 |

The task growth line records each task image's growth over U01 and their sum: `u02=+2260 u03=+8368 u04=+2592 sum=+13220`. The candidate's +13,260 B is that sum within 256 bytes, so the candidate adds no growth the per-task images did not already carry.

The P08 gate modules `zeniba_p08`, `zeniba_p08_apps` and `zeniba_p08_trace` are still frozen in the image, with all of their string constants in the ELF (183, 14 and 69 respectively), so the bench can repeat P08 on this image.

## Ten-hour power estimate

The project brief sets the planning workload at ten screen-on hours at 50% brightness with one web update per minute, 600 updates over ten hours. The implementation plan gives a 100 mA average ceiling against a nominal 1,000 mAh cell. No input in this first table was measured: each is documented by the vendor or assumed, and the estimate is a planning figure, not a runtime claim. The measured inputs follow it, and they are twice as high.

| Input | Value | Kind | Source |
| --- | --- | --- | --- |
| Nominal cell capacity | 1,000 mAh | Documented, not measured | Pimoroni's specification, [hardware reference](hardware.md) |
| Usable share down to the 3.6 V cutoff | 85%, so 850 mAh | Assumed | Placeholder until the timed run |
| Baseline current: clock in front, backlight at 50%, Wi-Fi associated, worker idle | 70 mA | Assumed: MCU and PSRAM 30, panel and backlight 35, radio associated with power saving 5 | To be measured on the badge |
| Charge per scheduled update: one HTTPS GET with a TLS handshake | 0.05 mAh (about 1.5 s at 120 mA above baseline) | Assumed | To be measured on the badge |
| Scheduled updates | 600 (one a minute for ten hours) | Workload | Project brief |

```text
ceiling        1,000 mAh / 10 h = 100 mA average (nominal); 850 mAh / 10 h = 85 mA (usable)
updates        600 x 0.05 mAh = 30 mAh over ten hours = 3 mA average
average        70 mA + 3 mA = 73 mA
ten hours      73 mA x 10 h = 730 mAh, 120 mAh under the 850 mAh usable
estimate       850 mAh / 73 mA = 11.6 h
budget         baseline may reach (850 - 30) / 10 = 82 mA before ten hours fail
sensitivity    at 0.2 mAh per update: 120 mAh for updates, baseline budget (850 - 120) / 10 = 73 mA
```

### Measured on the badge

[Session 2](evidence/v1-hw-session-2.md#measurements) measured the candidate from USB at 5.1 V, with the LiPo out:

| State | Current | Power | Over |
| --- | --- | --- | --- |
| Clock in front, backlight at the boot level 230, one update a minute | 153 mA | 0.78 W | 60 min |
| Screen off, one update a minute | 86 mA | 0.44 W | 10 min |
| Sleep | 48 mA | 0.24 W | 10 min |

```text
estimate, linear regulator     850 mAh / 153 mA = 5.6 h
estimate, switching regulator  850 mAh x 3.7 V / 0.78 W = 4.0 h
ten hours need                 85 mA on average, 56% of the session 2 current
```

Which of the two applies depends on the badge's regulator, which is not documented. The candidate misses the ten-hour target either way. [HF10](v1-hardware-fixes.md#hf10--ten-hours-on-the-battery-need-less-power) breaks the draw down and lists the changes that would help; the maintainer has put the target aside for now. The charge of a single update is too small for the meter to separate from the baseline.

A runtime claim needs the separate timed whole-board run in [the bench procedure](v1-bench.md#timed-power-run). [Display settings](display-settings.md) now offers five brightness levels. The shell defaults to 128 of 255. [Session 3](evidence/v1-hw-session-3.md) measured about 103 mA at that level over 611 s with clock in front. The run must record the level it used.

## Commands

```sh
nix build .#tufty2350-v1-candidate                          # image; fails on a layout violation
nix build .#checks.x86_64-linux.tufty2350-v1-candidate      # artifact audit against U01-U04
nix build .#checks.x86_64-linux.candidate-host-tests        # integrated fixture and mutants
nix flake check                                             # everything
```

## Open hardware gates

Every earlier task left gates open until an authorized run on a retail badge recorded them. Sessions [1](evidence/v1-hw-session-1.md) and [2](evidence/v1-hw-session-2.md) ran most of them on 10 and 11 December 2026. [Session 3](evidence/v1-hw-session-3.md) repeated selected gates. Rows without a new measurement retain the earlier evidence.

| Task | Where | Items | Summary | Through session 3 |
| --- | --- | --- | --- | --- |
| P02 | [board-services](board-services.md#open-hardware-gates) | 10 | Display, buttons, RTC, PSRAM and Wi-Fi behavior on a backed-up badge: correct picture, TE polarity, frame time, button latency during transfers, RTC across battery removal, PSRAM tests, core resources and display with radio together. | Recorded in sessions 1 and 2, all ten. TE polarity is right: every wait ended on an edge. Display and radio together run in every P08 pass |
| P04 | [threaded-vm](threaded-vm.md#bench-procedure) | 11 | The P04 experiment's eleven phases on a retail badge: core 1 start and stop against forced collections, 40 rapid thread launches, allocation under a 1 ms timer interrupt, raised failures and owner-stopped notices in both slots, a late drain after a 3 s sleep, socket churn with finalisers, and the stack, heap and collection limits. | The experiment's eleven phases were not run. P08 and the candidate cover thread starts and stops, collections across both cores and stops by the owner |
| P05 | [instance-loader](instance-loader.md#bench-procedure) | 6 | The P05 experiment's six phases on a retail badge: per-instance package files and refused escaping names, tree imports on both cores with rollback, twenty foreground replacements against a growing worker, cancelled and stale operations, a start-failed stop, and cleanup that leaves the badge's files alone. | The experiment's six phases were not run. The candidate covers per-package files, replacements and a failed start |
| P07 | [network-service](network-service.md#open-hardware-gates) | 5 | What only a badge shows: CYW43 association and rejoin, DNS through `_zeniba_net`, certificate rejection on an unset clock, handshake blocking of core 0, and the heap cost of two TLS sessions. | Association, DNS, HTTPS to a public server and the service's own refusal on an unset clock are recorded. H7.06 passed both outages and an offline boot (HF11). Open: mbedTLS rejecting a certificate on an unset clock, late DNS callbacks after a cancel, how long a handshake step blocks core 0, and the heap of two TLS sessions |
| P08 | [lifecycle-gate](lifecycle-gate.md#open-hardware-gates) | 5 | P08's whole acceptance is a hardware gate: the `replace` timeline on one monotonic clock, the controls, display with buttons and radio in one image, radio poll gaps, and SRAM and PSRAM under combined load, with two instrument questions left open even after a pass. | Session 3 passed 55/55 with `CORRELATE PASS` on all eight runs after HF11 and before HF15 |
| S01 | [ipc](ipc.md#on-device-steps-deferred) | 5 | The deferred on-device steps: flash the identified candidate, register a worker and foreground pair, record IPC stats and endings, press Home with requests outstanding, and compare memory peaks against P08. | Steps 1 to 4 recorded (H6.12). Step 5, SRAM and PSRAM peaks under this load against P08's, was not measured; only the heap in use was |
| S02 | [storage](storage.md#derived-budgets-and-open-hardware-questions) | 11 | Bench-side storage questions: the real flash part's erase and program stall times, a collection timeout against a long erase, radio and display gaps during a save, PSRAM integrity across flash operations, and electrical behavior the models do not cover. | Recorded: 58.7 ms longest stall, saves overlapping a transfer, no DMA conflict, longest save 2.7 s. Open: brown-out during an erase |
| S03 | [volumes](volumes.md#what-still-needs-a-badge) | 8 | Boot path and volume behavior on the RP2350 port, mount and list timings, Ctrl-C during a mount, power loss during a save or a format on real NOR, and the recovery console over USB serial. | Recorded: boot path, module resolution, format from recovery, ten power cuts during saves. Open: power loss during a format, Ctrl-C during a mount, the serial console with both volumes unusable |
| S04 | [packages](packages.md#what-still-needs-a-badge) | 5 | The frozen package loader on the rp2 port, real host-written file names and cases, scan time and heap with 64 packages, and a launch through `_zeniba.register_package`. | Recorded, all five, with Linux as the host |
| S05 | [usb-disk](usb-disk.md#what-still-needs-a-badge) | 8 | Double-tap RESET into disk mode on retail hardware, the boot ROM path and OTP, the eject's status reaching the host, the radio staying off, desktop OS mount and eject behavior, copy throughput, and power loss during a host write. | Recorded with Linux: double tap, boot ROM, eject, throughput, power loss in a copy, format from the host. Open: macOS and Windows, and the radio's state in disk mode |
| S06 | [network-config](network-config.md#what-still-needs-a-badge) | 6 | The frozen boot reader and a real `disconnect()` then `connect()`, a save's flash stall during a live TLS transfer, power loss during a save, a host-written `wifi.json`, and the patched close on the RP2350 port. | Recorded: boot reader, a `wifi.json` written by Linux, four malformed files. Open: an immediate switch between two networks, and a power cut during a Wi-Fi save |
| U01 | [launcher](launcher.md#what-still-needs-a-badge) | 8 | The frozen shell on the rp2 port, GPIO 10 at reset, real frame and start timings, registration after `run()`, screen legibility, scan time with 64 packages, TLS with the badge's trust anchor, and the disk screen through export, copy and eject. | Recorded but for one: the time to the first frame after a reset was not measured. The scan of 64 packages takes 498 ms |
| U02 | [process-manager](process-manager.md#what-still-needs-a-badge) | 8 | The latch with a long core-1 callback, memory bounded over minutes, IPC endings on the real table, the Home hook against its 20 ms budget, event overflow past 8, Home to drawing delay, Processes legibility, and real stop times. | Recorded but for three. No slow-hook warning after HF13. HOME to the sent frame took 124.8 ms median. Held heap growth was 32 B over ten minutes. A ninth queued event is refused with -5 and the app goes on, in P08's `home-queue-full`. Open: the latch while core 1 runs a long callback (P08 holds core 0), the stop times, and an overflow while the launcher is open |
| U03 | [settings-files](settings-files.md#what-still-needs-a-badge) | 9 | Legibility on the panel, the real RTC and its survival, real-size package deletes, a core-1 guest stopping within 3 s before a delete, the selection surviving a reset, TLS after setting the clock, non-ASCII names, HOME on the extension screens, and delete and launch serialization with real timing. | Recorded but for three. HOME leaves the extension screens (H8.06, pressed at the pin). `Café` displayed as `Caf?` and A requested a rename (HF12). Open: how long a delete takes, a delete while the package's worker runs (it had been stopped before), and a delete and a launch at the same time |
| U04 | [reference-apps](reference-apps.md#what-still-needs-a-badge) | 14 | The whole reference-app workflow on a badge: a real USB copy, HTTPS with the badge's clock and anchor, an hour of per-minute requests, transfers with the backlight off, current draw and wake latency, Wi-Fi leave and rejoin, core-1 facade calls, TLS heap, button response asleep, `ticks_ms` wrap, and the hand-over guard. | Recorded: copy, HTTPS, 59 requests in an hour, screen off, current, wake, the panel staying dark, the RTC. H7.06 passed both outages and an offline boot (HF11). Rejoin after Sleep took 3.2 s in a trial run. Open: TLS heap use, button response while asleep, how long Wi-Fi takes to leave on Sleep, the hand-over guard refusing a worker, and the wrap of `ticks_ms` |

U05's own gates:

| Gate | Status |
| --- | --- |
| [The P08 repeat on this candidate](v1-bench.md) | Three soft runs and one cold run passed on `316c8dbd…`. The HF15 recheck excluded P08 |
| [The integrated workflow on a badge: install, eject, defaults, Home, stop, delete, repair](v1-bench.md) | H5 passed in session 2. In session 3 H5.03 failed twice and passed after HF15 |
| [Button-to-pixel latency](v1-bench.md) | 200/200 DOWN presses counted, 34.4 ms median and 36.1 ms maximum from pin to sent frame. Finger to panel remains open |
| [Callback duration](v1-bench.md) | Session 3 candidate maxima were 1.501 s on core 0 (deliberately held) and 302.107 ms on core 1 |
| [Radio servicing gaps](v1-bench.md) | Session 3 candidate maximum was 105.725 ms between active service polls. Driver servicing remains unmeasured |
| [Flash stalls during a save](v1-bench.md) | Recorded: 58.7 ms |
| [SRAM and PSRAM peaks under the combined workload](v1-bench.md) | Recorded |
| [The ten-hour timed run](v1-bench.md) | Open, deferred by the maintainer. The 4.0 to 5.6 h estimate used the earlier brightness of 230 |
