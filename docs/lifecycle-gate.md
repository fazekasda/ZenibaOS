# Retail lifecycle gate (P08)

Task P08 of the [V1 plan](v1-implementation-plan.md#1-reference-build-and-lifecycle-experiment) runs the [prototype evidence matrix](prototype-plan.md#evidence-to-collect) on one integrated image. This page covers that image, what it runs, how to provision a bench, the commands, what a passing run looks like and how to line the badge's trace up with the fixture's log.

No badge has run this image. This change prepares the hardware run. The gate stays pending until an authorized run on a retail Tufty 2350 records the observations below in a separate evidence PR. Nothing here claims a hardware result.

## The candidate image

`nix build .#tufty2350-p08-lifecycle` builds `zenibaos-p08-lifecycle.uf2` with its ELF, link map and disassembly. It is the [P07 image](network-service.md) with three changes, so it carries P04's threaded runtime, P05's loader and operation table and P07's network service unchanged:

| Change | How | Why |
| --- | --- | --- |
| P02 board services linked in | [`experiment/lifecycle/c`](../experiment/lifecycle/c) adds `_zeniba_board`, a binding of the display, input, RTC and diagnostics services from [`experiment/board-services`](../experiment/board-services) | The clock draws the PCF85063A time and the button app handles presses through the tested P02 drivers |
| Vendor `st7789` module removed | `include(modules/c/st7789/micropython)` dropped from `usermodules.cmake` | It drives the same PIO1 state machine, DMA channel and pins, and reserves a 300 KiB framebuffer |
| `boot.py` without badgeware | The frozen vendor `boot.py` imports `badgeware`, which constructs `st7789.ST7789()`. The P08 one keeps only the `cppmem` mode. | The panel has one owner |
| P08 experiment as `main.py` | `zeniba_p08.py`, `zeniba_p08_apps.py`, `zeniba_p08_trace.py` and P05's `zeniba_p05.py` frozen | Runs the gate at boot and drops to the REPL |
| Identity | Board name `Pimoroni Tufty 2350 (ZenibaOS P08 lifecycle)`, version `bw-1.29.0-gc-zenibaos-p08` | The banner, `os.uname()` and `picotool info` name the image |

The candidate prepared for the first bench run is `zenibaos-p08-lifecycle.uf2` with SHA-256 `72b066c9f5d4074c8d3d1e7e184c99f72c3a9b57a5d3c9e3e0ccff6b1366bec8` (1,495,808 bytes of firmware at `0x10000000`, plus the 256-byte RP2350-E10 block). It includes the S01 IPC runtime ([IPC](ipc.md)). The P08 image before S01 had SHA-256 `72733ce2a0f2e411bc8468d3a7ee60c7f34334099c1cfe2ab2bed03aba5aec6c`. The image does not depend on `docs/`, so this page can name its own candidate. Rebuild and compare before flashing. Any change under `experiment/` or `firmware/` produces a new digest, which the evidence PR must record.

Like the earlier experiment images, the UF2 writes only the firmware range below `0x10200000` plus the RP2350-E10 block at `0x10ffff00`. ROMFS, the FAT volume and LittleFS stay as they are.

One runtime change lands with P08: the supervisor's Home latch was not reachable from C. `zeniba_sv_press_home()` and `zeniba_sv_take_home()` expose it, and `_zeniba.press_home()` and `_zeniba.take_home()` bind them for system code. Every image built from the shared runtime gains the two functions. The P04, P05 and P07 audits still pass.

## Interfaces

### `_zeniba_board`

Every call runs on core 0 only and raises `RuntimeError` elsewhere, so the foreground may draw and the worker may not. The framebuffer is static SRAM and never reaches Python.

| Call | Result |
| --- | --- |
| `init()` | `(rtc_status, display_status)`. RTC first (it raises POWER_EN), then display, then buttons. Call before the radio starts. Later calls return the first result. Every call enables the button edge interrupts and puts the backlight back to its boot level, both of which a soft reset takes away, turns the rear lights off if a soft reset froze them on, and copies a valid PCF85063A time (status 0, year 2025 or later) into the always-on timer when the timer reads a year before 2025, as P08's `sync_clock()` does; `clock_sync()` reports what the last call did. |
| `fill(x, y, w, h, color)`, `text(x, y, s, scale, color)` | Draw into the 160 × 120 RGB565 framebuffer. Each waits for the previous frame to leave the DMA engine and raises `OSError(ETIMEDOUT)` after 200 ms. |
| `present(vsync=False)` | 0, or 1 while a frame is still pending or on the wire |
| `poll()` | `None` or `(pressed, released, held, first_edge_us, now_us, lost, queued)`. Runs the TE fallback too. |
| `rtc()`, `rtc_set("YYYY-MM-DD HH:MM:SS")` | PCF85063A status (0 ok, 1 unset, 2 invalid, 3 I/O error, 4 not initialised) and time. `rtc_set()` verifies the PCF85063A, then sets the always-on timer that `time.time()` and TLS read to the same UTC time |
| `clock_sync()` | `'kept'`, `'copied-from-pcf85063a'` or `'unset'`: what the last `init()` did with the always-on timer |
| `stats()` | Display, input and RTC counters, static SRAM, malloc's live bytes now, the largest malloc arena seen since power-on, the SRAM heap region, PSRAM size, claimed DMA and PIO resources, and `inits`: `init()` calls since power-on, 1 on the first run after a cold boot |
| `mem()` | `(malloc_live, malloc_arena)` from one `mallinfo()`. Cheap enough for the system loop to sample every 100 ms. |
| `usb()` | `True` while VBUS_DETECT (GPIO12) reports USB power. Not a data connection, not charging (SET04) |
| `battery()` | `(millivolts, percent)` by the vendor formula and curve. The percentage is approximate. `OSError(EBUSY)` if the ADC is busy, `OSError(EIO)` on an implausible reference ([board services](board-services.md#power-sensing-and-rear-lights)) |
| `light()` | Raw LIGHT_SENSE reading, 0 to 65535 in `machine.ADC.read_u16()` scale, uncalibrated. Errors as `battery()` |
| `lights()`, `lights(level)`, `lights(cl0, cl1, cl2, cl3)` | Rear white LEDs, brightness 0 to 255 each. Returns the four levels. All 0 at boot, and every `init()` turns them off |
| `rgb(r, g, b)`, `WIDTH`, `HEIGHT`, `HOME`, `A`, `B`, `C`, `UP`, `DOWN` | Helpers and the vendor button bits |

The driver sources compile into the firmware target, not as user-module sources, because MicroPython's qstr scan preprocesses every user-module source before pioasm has generated the display's PIO header.

### Home

`_zeniba.press_home()` latches a Home press in the supervisor. It takes effect once the foreground has no callback outstanding, before any queued foreground event, and a full queue cannot discard it. `_zeniba.take_home()` then returns the held foreground's generation once, or `None`. Both refuse guest callbacks. System code reads the buttons, so a press during a long foreground callback waits in the button service's edge queue, and system code latches it as soon as the callback returns.

### Network events through operation handles

`Service.open(url, ..., callback=cb)` completes a P05 operation handle instead of posting READABLE and END events. `open()` takes a `listen()` handle for the calling instance before the transfer exists, `poll()` completes it with `signal()`, and the runtime calls `cb(ctx, handle)` on the owner's dispatcher. The owner reads `Transfer.ended`, `result()` and `readinto()`. Completions merge, and the runtime keeps a ready completion until the owner's queue has room, so a full queue delays a completion and never drops it. `Transfer.close()` from the owner also cancels its handle, which drops a completion already queued.

A transfer ends without telling anyone when its owner is gone. Three paths lead there:

- the stopped notice, which system code passes to `instance_stopped()`,
- `poll()` finding another occupant in the owner's slot,
- `signal()` reporting a stale handle (`signals_stale`).

Each closes the TLS object and socket, releases DNS and counts `stopped`. The cancel hook of the [shared contract](instance-loader.md#shared-contract-for-native-services) is a C callback that must not allocate. The service is Python, so it relies on these three paths instead. Transfers opened without a callback keep the P07 event contract.

`open()` publishes a transfer by appending it to the service's list, as its last step. Any exception before that point, including `MemoryError` from the receive ring or from growing the list, cancels the `listen()` handle, which drops its callback root, and leaves no transfer behind. `test_failed_open_unwinds_before_publication` injects those faults more times than an owner has handles, checks that no handle, root or transfer is left after each, and then completes a transfer.

### Handing the service to a worker

The loader shows an instance only its module cache, built-in modules and its own package files, not frozen modules. System code therefore puts a `NetFacade` into the worker's module cache as `zeniba_net` after the worker's `start()` has returned and before its first event, and the worker imports it inside that event. The facade offers `open(url, callback)`, the URL and the request ID, nothing else. This is a P08 bench mechanism. S01 added guest-to-guest discovery and request/reply ([`zeniba_ipc`](ipc.md)) to the shared runtime. It carries small values by copy and cannot hand out a streaming transfer, so the facade stays until a task publishes the network API to guests.

## Scenarios

The guest packages live in [`zeniba_p08_apps.py`](../experiment/lifecycle/zeniba_p08_apps.py). The experiment writes them into a fresh `/p08-<8 hex digits>` directory on LittleFS with P05's fixture code, registers them with `register_package()`, and removes exactly what it wrote at the end.

| Package | Slot | Behavior |
| --- | --- | --- |
| `clock` | foreground | Draws the PCF85063A time every second from its own periodic timer |
| `buttons` | foreground | Shows `PRESS A`, records when it handled each press, allocates garbage on every tick |
| `worker` | worker | Downloads `/paced/<run>-<name>` through the facade, hashes it incrementally, records first and final bytes |
| `raiser` | foreground | Raises `ValueError` on its first event |
| `owner` | foreground | Spawns a `worker` it owns from `start()` |
| `badboot` | worker | Raises `ValueError` in `start()` |
| `long` | foreground | One callback per event that allocates about 1 MiB in small blocks for 1.5 s |

| Scenario | Matrix row | Passing checks |
| --- | --- | --- |
| `replace` | Replace foreground during download | First bytes before the replacement, a physical press after the replacement that the new foreground handles before the final bytes, same worker generation and token, 65,536 bytes with the manifest digest and the header digest, one server request, and the service's link counters unchanged with no poll finding the link down. Collections every 500 ms and a garbage-allocating tick every 20 ms run throughout. |
| `raise` | Foreground raises an ordinary exception | Stopped notice with reason `raised` and class `ValueError` while the transfer is between its first and final bytes, the independent worker completes with the right digest and one request, a new foreground starts |
| `owned` | Replace the owner of a spawned worker | The child stops with reason `owner-stopped`, its transfer ends `stopped` with socket, TLS and DNS released, its operation handles and roots are gone, a late `signal()` on its handle is dropped and counted, a post to its generation is `STALE`, a new worker claims the slot and hears nothing of the old transfer, the server saw one request and later logs the transfer `aborted` |
| `badboot` | Worker fails at boot | Stopped notice `start-failed`, the clock keeps drawing, another worker claims the slot |
| `home` | Long callbacks, latched Home, full queue, allocation pressure | Eight queued events and a ninth refused `FULL`. A HOME press during a long callback is taken after that callback returns, no queued event runs after it, the foreground is `held`, a clock replaces it (stop on Home) |

At the end the experiment checks the adapter (no rejected acknowledgements, lock violations or dropped notices), the collector (no refused, timed out, nested or interrupt collections), the operation table (never full), the network service (no double end, nothing open) and the display (frames presented).

Without `/zeniba-net.json` the experiment runs only `badboot` and `home` and ends with `RESULT INCOMPLETE`. With the file present, a failed join or manifest request fails the `join` or `manifest` check, so the run cannot end in `PASS` on the offline controls alone. A worker that cannot be handed its facade fails `<scenario>-worker-adopted`.

## Timeline and measurements

Every observation is one line on the badge's monotonic clock, in microseconds since the run started ([`zeniba_p08_trace.py`](../experiment/lifecycle/zeniba_p08_trace.py)):

```text
P08 TL 905000 replace app=buttons from_gen=1
```

Guests record `time.ticks_us()` themselves, and system code places those stamps on the same axis. Button presses carry the time the input service first observed the edge. `ticks_us()` wraps after 2^30 µs, so the clock accumulates differences and needs a sample at least every nine minutes, which the system loop provides every few milliseconds.

Each event name has a fixed set of typed fields (`SCHEMA` in the trace module). Generations and handles are positive integers, worker tokens are 8 hex digits and stay text even when every digit is numeric, digests are 64 hex digits. The badge parses each line it prints and runs its own checks on the parsed event, so the badge and the correlator judge exactly what the log says. A malformed or unknown event fails `replace-typed` on the badge and `timeline-typed` in the correlator.

| Line | Contents |
| --- | --- |
| `BEGIN`, `END` | First and last line of a run, with the same run ID. `BEGIN` also has `power_on_run` (1 after a cold boot, one more per soft reset) and `os.uname()`. `END` prints even when the run raises. The first run after power-on prints `BEGIN` only after A is pressed on its `COLD BOOT` screen, so a capture started after power-on still holds the whole run. |
| `IMAGE`, `CLOCK`, `BOARD init` | `os.uname()` release and version, system clock, init statuses, PCF85063A time, what happened to the always-on timer. The `board-init` check needs both statuses 0, the PCF85063A readable with a 2025 or later time, and the always-on timer at 2025 or later. |
| `SETUP`, `CLEANUP` | The run's fixture directory: the files written under it, and that it was removed with nothing left |
| `RUN` | Run ID, fixture host and port, body size, the three pauses and two chunk intervals the run asks the fixture for, synthetic mode. Nothing from the Wi-Fi settings. |
| `P08 TL ...` | The timeline |
| `CHECK PASS`, `CHECK FAIL`, `CHECK SKIP` | One line per check. `SKIP` appears only in synthetic runs. |
| `STAT`, `BOARD` | Adapter, network, DNS, display, input and RTC counters |
| `RADIO`, `MEM` | Measurements, below |
| `LIMIT` | What the measurements do not cover, below |
| `RESULT` | `PASS`, `FAIL` with the failed checks, or `INCOMPLETE` with the reason |

### What each measurement covers

Every number belongs to this run unless its name ends in `since_power_on`. "This run" means since the experiment started (the system loop's own samples) or since `_zeniba.init()` (the runtime's counters and the stack watermarks, which `init()` repaints). Both restart on a soft reset. `power_on_run` tells which values a soft run inherits.

| Line and field | Meaning | Scope |
| --- | --- | --- |
| `RADIO service polls` | `Service.poll()` calls by the system loop | run |
| `gap_us_max`, `gap_active_us_max` | Longest time between two service polls, and the same while a transfer was open. Core 0 spends that time in a foreground callback, a collection or the rest of the loop. | run |
| `gaps_over_20ms`, `_50ms`, `_100ms` | How many poll gaps exceeded each limit | run |
| `poll_us_max`, `join_ms` | Longest single poll, time to associate | run |
| `RADIO dispatch callback0_us_max`, `callback1_us_max` | Longest guest callback on core 0 and core 1 | since `init()` |
| `gc_stopped0_us_max`, `gc_stopped1_us_max` | Longest stopped-world collection started on each core | since `init()` |
| `MEM sram static` | `.data` and `.bss` | image |
| `malloc_live_begin`, `_max`, `_end` | Bytes malloc had handed out, sampled every `sample_ms` (100 ms) by `_zeniba_board.mem()`, `samples` times. A peak between two samples is missed. | run, sampled |
| `arena_begin`, `arena_end` | The region malloc holds. It grows and never shrinks, so it is a footprint, not live usage. | run |
| `arena_max_since_power_on` | Largest arena any `stats()` or `mem()` call saw | power-on |
| `heap_region` | SRAM between `.bss` and the heap limit that malloc may use | image |
| `stack0_watermark` | Deepest use of core 0's stack, from the paint that `init()` lays down | since `init()` |
| `MEM psram size`, `gc_heap` | PSRAM size and the GC heap in it | image |
| `gc_used_begin`, `_max`, `_end` | `gc.mem_alloc()` at every loop step, `samples` times. An allocation freed between two steps is missed. | run, sampled |
| `gc_used_after_collect` | After one final collection: what the run left live | run |
| `runtime_gc_used_max` | The runtime's own maximum of used GC heap: `heap_peak_used` of `_zeniba.stats()`, from one `gc_info()` sample at `init()` and at most one every 2 s in `run()`. It misses a peak shorter than 2 s and any use since the last sample, so `gc_used_max`, sampled at every loop step, is the closer figure. | since `init()`, sampled |
| `stack1_watermark` | Deepest use of core 1's thread stack, a GC heap block in PSRAM | since `init()` |

The first run after a cold boot is the only one whose arena numbers start clean. Record `power_on_run` with every `MEM` line you quote, and quote the cold run for arena growth.

The `LIMIT` lines state two things the measurements cannot show:

- `radio-gap unmeasured`. The `RADIO` numbers time core 0's service polls and callbacks. The CYW43 driver is serviced from its own interrupt and background work, which nothing here times. A long poll gap tells you the service was starved; it does not tell you the radio was.
- `association sampled`. The service reads the CYW43 link state at each poll and counts a loss when it finds the link down. `replace-link-counters-unchanged` checks that the counters at `link_check` equal those at `link_up`, that `down` (polls that found the link not up) is 0 and that `samples` is positive. It reports `sample_gap_us_max`, the longest time between two looks. A drop and recovery shorter than that gap leaves no trace, so the check shows the link was up at every look, not that association was continuous.

These are limits of this instrument, recorded in every log. They are separate from the hardware gates at the end of this page, which stay open until a bench run supplies the evidence.

## Provisioning

Credentials and the trust anchor stay on the badge and out of the repository and the image. The experiment reads the [P07 provisioning file](network-service.md#test-provisioning) and an optional `p08` block:

```json
{"ssid": "...", "key": "...", "host": "zeniba-fixture.test",
 "ports": {"good": 8443}, "ca": "/zeniba-ca.der",
 "p08": {"first_pause_ms": 20000, "size": 65536, "control_pause_ms": 4000,
         "long_callback_ms": 1500, "synthetic_input": false}}
```

`first_pause_ms` is how long the fixture holds the main download after its first chunk. Twenty seconds leave time to see `PRESS A` and press it. `synthetic_input: true` posts a synthetic press and Home when nobody presses within the window. Those runs show that the plumbing works, mark the physical checks skipped and end with `INCOMPLETE`, never `PASS`.

The `owned` download always asks for a 120 s pause and a 100 ms chunk interval. The badge stops that worker during the pause. The fixture notices only when it writes again after the pause, and the interval keeps it from handing the rest of the body to its kernel before the badge's reset arrives, so the fixture logs `aborted` instead of `complete`. The other downloads use the fixture's default interval of 20 ms and say so in the URL.

The badge must reach the fixture by the name in its certificate. [Reaching the server from the badge](paced-transfer-fixture.md#reaching-the-server-from-the-badge) covers the local DNS entry for `zeniba-fixture.test`, or a certificate for a name your network already resolves.

TLS reads the RP2350 always-on timer, which a hard reset sets to 2021. The stock `boot.py` copies the PCF85063A into it through badgeware. This image does not import badgeware, so the experiment copies the PCF85063A into the always-on timer itself when the timer is unset and the PCF85063A holds a valid 2025 or later time. It never writes the PCF85063A.

The run writes nothing to the badge except its own fixture directory, which it removes. Earlier `/p05-*` and `/p08-*` directories and every user file stay.

## Bench procedure

Flashing a badge needs the maintainer's explicit approval for that badge. The steps below are for that run. Use a retail Tufty 2350 on stock 3.1.1, a USB data cable, a Linux host with this repository and a 2.4 GHz test network shared by both.

The badge may already hold a `/zeniba-net.json` or `/zeniba-ca.der` from earlier work. [`bench.sh`](../experiment/lifecycle/bench.sh) does every step that touches the badge's files. Each of its commands stops at the first failure, prints `bench: STOP:` and the reason, and leaves the private directory alone. It never prints a file's contents: it compares copies with `cmp -s` and lists names only. Everything that holds a secret lives in that one private directory outside the checkout:

```sh
umask 077
export BENCH=$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/zeniba-p08.XXXXXX")
export DEV=/dev/ttyACM0
bench() { nix shell nixpkgs#mpremote nixpkgs#python3 -c experiment/lifecycle/bench.sh "$@"; }
```

`$BENCH` is mode 700, and `bench.sh` refuses any other mode. Never put the provisioning file, the LittleFS backup or the Wi-Fi key under the repository, and never attach them to an issue or PR. The badge's log and the fixture's log hold no credentials: the badge prints only the fixture host and port, and the fixture records the peer's LAN address.

1. Build the image and the audit, and record the digests:
   ```sh
   nix build .#tufty2350-p08-lifecycle
   sha256sum result/zenibaos-p08-lifecycle.uf2
   nix build .#checks.x86_64-linux.tufty2350-p08-lifecycle -o p08-audit
   cat p08-audit/uf2-layout.txt p08-audit/memory.txt
   ```
2. On the host, inside `nix develop`, create certificates for the fixture name, set up its [DNS entry](paced-transfer-fixture.md#reaching-the-server-from-the-badge) and serve the good variant. Leave it running for the whole session. Its log appends, and each start gets its own `session`.
   ```sh
   python3 tools/paced-fixture/fixture.py certs --hostname zeniba-fixture.test
   python3 tools/paced-fixture/fixture.py serve --variant good --port 8443 --log p08-good.jsonl
   python3 tools/paced-fixture/fixture.py manifest --size 65536
   ```
   The manifest digest for the default body is `ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f`.
3. Back up the badge on stock firmware. Copy the whole `TUFTY` drive in disk mode to `$BENCH/tufty-drive/` as in the [board services procedure](board-services.md#1-back-up-the-badge). Then record the LittleFS root:
   ```sh
   bench record
   ```
   It writes the sorted root listing to `$BENCH/root-before.txt` and copies every root entry into `$BENCH/littlefs/`. Mount points that `vfs.mount()` reports, `/rom` and `/system` on stock 3.1.1, are not the LittleFS volume and are left out of the listing, the backup and every later comparison. It reads each entry off the badge a second time and compares the two copies. It copies any `/zeniba-net.json` and `/zeniba-ca.der` to `$BENCH/original-<name>` and reads each one off the badge a second time to compare byte for byte. Only then does it write `$BENCH/record-complete`, which `install` and `restore` require. A failure stops it before anything on the badge has changed and leaves no `record-complete`. Fix the cause and run `bench record` again: it discards its partial copies and starts over. Once the record is complete, `record` refuses to run again.
4. Write the provisioning file as `$BENCH/zeniba-net.json` (mode 600 through the `umask`), copy the fixture's `ca.der` to `$BENCH/zeniba-ca.der` and check it against `ca_sha256` in `certs.json`. Install both, still on stock firmware:
   ```sh
   bench install
   ```
   Its first act is to delete `$BENCH/restored`, before any check that can stop it, including the check that `DEV` is set. It refuses without a complete record, copies both files and reads each back byte for byte. From here on, finish with step 11 whatever happens, even if `install` stopped.
5. Set both clocks with `fixture.py rtc` ([Setting the Tufty clocks](paced-transfer-fixture.md#setting-the-tufty-clocks)) and confirm with `fixture.py rtc --check`.
6. Hold HOME (BOOT), press RESET and copy `result/zenibaos-p08-lifecycle.uf2` to the `RP2350` drive. The badge reboots into the image, which waits on a `COLD BOOT` screen before its first run.
7. Capture one soft run per file:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect "$DEV" repl --capture p08-run1.log
   ```
   The first time, press Ctrl-C to leave the waiting cold boot for the REPL. Press Ctrl-D for a soft reset. When the log says `ACTION press A` and the screen shows `PRESS A`, press A once. When it says `ACTION press HOME`, press HOME once while the badge is busy. The run ends with `RESULT` and `END`. Leave the REPL with Ctrl-X so the next run goes to a new file. Repeat twice (`p08-run2.log`, `p08-run3.log`).
8. Capture the cold run. A cold boot starts the run before the host can open the USB console, and output written before then is lost once it passes the 2 KiB the console holds ([HF15](v1-hardware-fixes.md#hf15--boot-lines-survive-until-the-host-opens-the-usb-console)). So the first run after power-on waits on a `COLD BOOT` screen for A before it prints `BEGIN`. It is still the cold run: nothing resets, and `BEGIN` reports `power_on_run=1`. Start a capture that keeps retrying until the port appears, then unplug and replug the badge:
   ```sh
   nix shell nixpkgs#mpremote -c sh -c \
     'until mpremote connect "$DEV" repl --capture p08-run4.log; do sleep 0.5; done'
   ```
   Once the capture shows `Connected` and the screen says `COLD BOOT`, press A. Press A and HOME when the log asks, as in step 7, and leave with Ctrl-X after `END`. Do not press Ctrl-D in this capture: a soft reset would make it a soft run. A capture that holds two runs, or part of one, fails `run-bounded`, and one whose `BEGIN` does not say `power_on_run=1` is not the cold run.

   The PCF85063A keeps the time only while the LiPo or USB powers the badge. After a cut of both, even for a few seconds, it reports the time as unset, TLS refuses to run and the run skips `replace`, `raise` and `owned`. With the LiPo fitted, unplugging USB does not cut the power. So for the cold run: remove the LiPo, unplug USB for at least 5 s and plug it back in. At `COLD BOOT` press Ctrl-C, set the clock with `_zeniba_board.rtc_set("YYYY-MM-DD HH:MM:SS")` in UTC, and run `machine.reset()`. The badge shows `COLD BOOT` again, every counter and static starts from zero, and `BEGIN` reports `power_on_run=1`.
9. Correlate each run once the fixture has logged the end of its `owned` transfer. That record, `aborted`, arrives about 120 s after the `owned` scenario's first chunk, which is after the badge prints `END`. The fixture notices the closed connection only if the badge still answers on the network. After the last run of a session, join the network again from the REPL, or the record takes up to 15 minutes. Wait for it, then correlate:
   ```sh
   RUN=$(sed -n 's/.* BEGIN run=\(p8[0-9a-f]*\) .*/\1/p' p08-run1.log)
   grep "\"$RUN-owned\"" p08-good.jsonl | grep -q '"aborted"' && \
     python3 experiment/lifecycle/correlate.py --badge p08-run1.log --fixture p08-good.jsonl --out p08-run1-merged.txt
   ```
   Stop the fixture only after the last run's `aborted` record is in the log.
10. Hold HOME and press RESET to get the `RP2350` drive, and flash the stock firmware: `tufty2350-reference.uf2` or the published `tufty-v3.1.1-micropython.uf2`.
11. Restore the badge. This step also ends a failed or abandoned session, from any point after step 4. Pass every capture of the session, including partial ones:
    ```sh
    bench restore p08-run*.log
    ```
    If `install` stopped before any run there is no capture. Run `bench restore` with no arguments; it then deletes no run directory.

    `restore` deletes `$BENCH/restored` before anything else, including the `DEV` check and the checks of its own arguments, so a failed attempt never leaves an earlier success standing, even one that stopped on a capture file that does not exist. It puts each original provisioning file back and reads it off the badge to compare byte for byte. A provisioning file the badge did not have before is deleted only if it still matches what `install` put there. Then it lists the root again. An entry that was not in `root-before.txt` is deleted only if it has the form `/p08-<8 hex digits>` and a `SETUP wrote ... under` line of one of the captures names it, which makes it the directory of a run that was cut off. It reports every other new entry and leaves it alone. Finally it lists the root once more and compares the listing with `root-before.txt`. Any failure or difference stops it with `$BENCH` kept: compare with `$BENCH/littlefs/`, put back what the owner had, and run `bench restore` again.
12. Only after `bench restore` ends with `restore verified`, delete the private directory, which holds the owner's provisioning, the backup and the Wi-Fi key:
    ```sh
    bench finish
    ```
    It refuses unless `$BENCH/restored` exists, which only the end of a verified restore writes and every later `install` or `restore` attempt deletes first, whether or not that attempt gets past its checks.

## Expected observations

| Step | Expected | Where |
| --- | --- | --- |
| Boot | The cold run waits on `COLD BOOT` until A is pressed. `BEGIN run=p8... power_on_run=1 ... version=bw-1.29.0-gc-zenibaos-p08 ...` on the cold run and 2 or more on soft runs, `BOARD init rtc=0 display=0 ... status=0`, `CLOCK always-on timer kept` or `copied-from-pcf85063a`, utc year 2025 or later, `CHECK PASS board-init` | log, screen |
| Screen | `CLOCK <gen>` with the time advancing each second, white text on black, 2 × 2 pixels | photo |
| Join | `CHECK PASS join`, `MANIFEST` with the digest above | log |
| `replace` | Clock, then `PRESS A` while the download pauses. After the press `GOT 10` and `input 1 handled`. The `replace-*` checks pass, the timeline reads `first_bytes`, `replace`, `fg_started`, `input_handled`, `final_bytes`, `digest` in that order, with `press` after `replace` and before `input_handled`. | log, screen |
| `raise`, `owned`, `badboot` | Their checks pass | log |
| `home` | The badge stops redrawing for up to 12 s while `long` runs. One HOME press brings back the clock after the current callback. `home-*` checks pass. | log, screen |
| End | `CLEANUP removed the fixture under /p08-...` with nothing left, `RADIO`, `LIMIT` and `MEM` lines, `RESULT PASS n/n checks passed`, `END` with the run ID of `BEGIN` | log |
| Fixture | For each of the run's three request IDs: one `request` with count 1, `first_chunk`, `pause`, then `complete` for `-main` and `-raise`, `aborted` for `-owned` | `p08-good.jsonl` |
| Correlation | `CORRELATE PASS` | `correlate.py` |

Record for each run: board revision if visible, firmware commit, UF2 SHA-256, soft or cold boot and `power_on_run`, the full log, the fixture log, the correlator output, a photo or video of the screen during `replace`, and the `RADIO`, `LIMIT` and `MEM` lines. Remove the Wi-Fi name from anything shared. The log never prints it.

### Correlating the traces

`correlate.py` takes one capture and the fixture logs and passes the run only when every check below holds. Anything missing, repeated, untyped or contradictory fails it. The `--version` option names the expected image tag and defaults to the candidate's.

**One bounded run of the candidate.** `run-bounded`: exactly one `BEGIN` and one `END` with the same run ID, and no P08 line before `BEGIN` or after `END`. `image-identity`: the version's first word is the candidate's tag, `IMAGE` agrees, `power_on_run` is positive. `run-config`: one `RUN` line for this run ID, every pause and interval positive, `synthetic=0`. `manifest-line`: one `MANIFEST` with the run's size and a 64-hex digest.

**Every scenario and control.** `badge-scenarios`: `replace`, `raise`, `owned`, `badboot`, `home`, each once and in that order, with no timeline event outside them. `badge-checks`: every check a passing run reports, each exactly once and `PASS`, and no other check name, so a `FAIL`, a `SKIP`, a duplicate or a check from another build fails. `badge-result`: one `RESULT PASS n/n`, where n is the number of `CHECK` lines. `run-metrics`: one each of the four `RADIO` and `MEM` lines with every field a non-negative integer, polls and samples above zero, `power_on_run` equal to `BEGIN`'s, both `LIMIT` lines and the `CLEANUP` line.

**The records behind the badge's summaries.** A `CHECK PASS` line is the badge's own verdict. Where the log holds the underlying record, the correlator reads that too. `board-record`: one `BOARD init` line with `rtc=0`, `display=0`, `status=0` and a PCF85063A time in 2025 or later, one `CLOCK always-on timer` line saying `kept` or `copied-from-pcf85063a` with a UTC year of 2025 or later, and one `BOARD frames=` counter above zero. `cleanup-record`: one `SETUP wrote ... under /p08-<8 hex digits>` line, no `SETUP refused`, and one `CLEANUP` line naming the same directory with nothing left. `scenario-boundaries`: every scenario has timeline events, none of a scenario's events comes before the last event of the one before it, and every generation a scenario brings into a slot (a foreground or worker start, a reclaimed worker, a worker that failed at boot) is newer than any generation that slot had earlier in the run.

**Identities.** `timeline-typed`: every event matches the schema. `input-physical-all`: there was at least one press, and every A press and HOME press is physical. The `replace-*` checks recompute the badge's own, including `replace-original-foreground` (the replaced generation started as the clock, before the worker), `replace-replacement-foreground` (the buttons app, with a newer generation) and `replace-events-unique` (one each of the worker's events, the replacement, the server count and both link events, two foreground starts). `replace-replaced-notice` requires exactly one stopped notice for the original foreground, saying `replaced`, between `replace` and the new foreground's `fg_started`. `replace-end-order` requires `digest`, `server_count` and `link_check` in that order, with neither the worker nor the new foreground stopped before the link check.

**Lifecycle script.** `<scenario>-lifecycle` (one per scenario) compares the records system code writes with its own clock (`link_up`, `link_check`, `worker_started`, `worker_reclaimed`, `replace`, `fg_started`, `fg_failed`, every `notice`, `server_count`, `digest` and `home_taken`) with the exact sequence `zeniba_p08.py` and the supervisor produce on a passing run (`lifecycle_script` in the correlator). The records must appear in that order in the file, with times that never fall, each once, and nothing else. Each launch writes the previous foreground's `replaced` notice, if one is running, then the new one's `started` notice, then `fg_started`. Each worker start writes its `started` notice before `worker_started` or `worker_reclaimed`. Each scenario stops its worker at its end. The foreground carries over: `raise` must stop `replace`'s buttons app, `owned` must stop `raise`'s clock, `badboot` leaves `owned`'s clock alone, `home` must replace that same clock, and the run's end stops `home`'s clock as `requested` after which nothing follows. Generations are matched by identity across the whole run, and two instances of one slot never share one. The supervisor orders two things either way, and the script allows both orders: the `owned` child's `started` notice against its owner's, and the child's `owner-stopped` notice against the owner's `replaced` one. Both come before the next clock starts, because the supervisor admits it only after both left. A `raised` or `start-failed` notice must carry class 6 (`ValueError`); every other notice carries no class or line. The replace scenario's worker records (`open`, `first_bytes`, `final_bytes`), presses and `input_handled` carry the guests' timestamps and are checked by the identity checks instead.

Every scenario's records must be complete, once each and in the order the badge's system loop writes them. `raise-identity` and `owned-identity` check that the worker's generation and token stay the same across `open`, `first_bytes` and, for `raise`, `final_bytes` and `digest`; that the first foreground started before the worker, and the worker's `open` and `first_bytes` follow in order; that `open` carries the run's request ID and an operation handle; and that there is exactly one `server_count`, for the run's request, of 1. For `raise`: one stopped notice of the raiser (`raised`, between first and final bytes), `digest` after `final_bytes`, the count after the digest, the next clock after the count, no `replace` event and the worker not stopped before the clock. For `owned`: one `replace` of the owner's generation after the child's first bytes; one owner notice saying `replaced` between `replace` and the next clock; one child notice (`owner-stopped`) after the replacement; no final bytes; a newer worker reclaiming the slot after the child stopped; and the count after the reclaim. `badboot-identity` checks the `start-failed` notice, the newer worker after it with no other worker stop before it, no server count, and that the scenario stopped, replaced or started no foreground. `home-identity` checks that Home took the `long` foreground's generation after a physical press during it, that the held foreground then stopped once, as `replaced`, that one newer clock started after that, and no server count.

**One fixture session.** `fixture-session`: every record has a `session`, the run's records all come from one session, and that session starts with one `listening` record for the `good` variant. `fixture-monotonic`: the session's times never go backwards in file order. `run-requests`: the run's ID prefix appears on exactly the three expected request IDs, once each, in all the logs given.

**Each transfer** (`replace`, `raise`, `owned`): `server-request`, one `request` with count 1, `repeat` false, no `repeat_detected`, and the size, seed, pause and interval the `RUN` line asked for. The request also names its `chunk` size, a positive integer. `server-first-chunk`, one first chunk of exactly one whole chunk, no smaller than the badge's first read. `server-pause`, one pause of the requested length. The fixture logs `pause` just before its second write, so both need a body longer than one chunk: a `pause` next to a first chunk of the whole body (`chunk` ≥ size) fails both, and `server-order` with them. `server-terminal`, exactly one terminal record: `complete` with count 1, the full size, a `duration_ms` and the manifest's digest, equal to the worker's, and final bytes of the full size on the badge; for `owned`, `aborted` with count 1 after whole chunks, at least the first chunk and fewer bytes than the body, and no final bytes or digest on the badge. `server-order`, request, first chunk, pause and terminal in that order, and no sooner than the fixture's write loop allows. That loop logs `pause`, sleeps the pause before chunk 1 and the interval before every later chunk, and `time.sleep()` never returns early. A body of n chunks therefore completes at least the pause plus (n − 2) intervals after the `pause` record, and an abort after k chunks comes at least the pause plus (k − 1) intervals after it, both less 0.1 ms for rounding. `duration_ms` must cover the same sleeps and fit between the request and the complete. With the default 1,024-byte chunks the 65,536-byte main body needs 21.24 s after its pause; with 1-byte chunks it would need 1,330.68 s.

**One clock.** The badge and the fixture keep independent clocks, and the correlator never assumes a fixed latency between them. It models the badge time of each fixture instant as a function g of the fixture's true time. Three stated assumptions limit g, and nothing else widens a constraint:

- The crystals run at rates within 100 ppm of each other (`DRIFT_PPM`), so g rises at least 0.9999 and at most 1.0001 µs per µs.
- The fixture rounds `t_ms` to 0.1 ms, so each true stamp lies within 50 µs of the logged one (`ROUND_US`).
- The fixture stamps `first_chunk` and `complete` up to 5 ms after the write they report (`TOLERANCE_US`). Only upper bounds come from such writes.

Causality gives each transfer these constraints, each at the fixture instant where it holds:

- The fixture logged the request after it arrived, so after `open`: g(`request` + 50 µs) ≥ `open`.
- It logged the request before it wrote the first chunk, which the worker read at `first_bytes`: g(`request` − 50 µs) ≤ `first_bytes`.
- It wrote the first chunk before the worker read it: g(`first_chunk` − 5 ms − 50 µs) ≤ `first_bytes`. The same for the last chunk: g(`complete` − 5 ms − 50 µs) ≤ `final_bytes`.
- For `owned`, the write that failed came after the badge closed the socket, which it did after `replace`: g(`aborted` + 50 µs) ≥ `replace`.

The earliest badge time of a fixture instant x on any clock that meets every lower bound is the largest lower bound carried to x at the slowest rate forward and the fastest rate backward. That floor is itself such a clock, and every other one lies on or above it. So the constraints have a solution exactly when the floor meets every upper bound, and the floor at x is the earliest badge time x can have on any feasible clock. The arithmetic is exact (Python fractions). A lower bound L at fixture instant a and an upper bound U at b conflict when the badge gap between them needs more drift than 100 ppm of the fixture time between them allows.

`<scenario>-causal-order` fails when the constraints of one transfer have no solution. `fixture-common-offset` requires one clock for all three transfers together, so records shifted or taken from another clock fail here even when each transfer looks consistent alone. In the test run, moving the `owned` records 115.5 ms earlier puts the owned request's lower bound 9.69 s of fixture time after the `raise` complete's upper bound, with 1,400 µs more badge time between them than fixture time. 100 ppm of 9.69 s allows 969 µs, so the run fails. The edges of the test run lie between 115.0 and 115.1 ms earlier and between 105.6 and 105.7 ms later.

`replace-server-paused-across-input` runs only when the run's constraints have a solution. The fixture held the body from its first-chunk write, which came before the worker's `first_bytes` and so before `replace`, until its next write. That write came no sooner than the pause after the `pause` record, so at fixture time `pause` − 50 µs + `ms` or later. The check passes when `input_handled` is no later than the floor at that instant: on every feasible clock the hold then spans the handled press. The floor comes from lower bounds, which trail the true clock: the request's by the DNS lookup, TCP connect and TLS handshake. So press A within the first 15 s of the 20 s pause. A later press can fail this check on a good run.

The merged timeline places each fixture record at the latest badge time any feasible clock allows for it.

## Host evidence

`nix flake check` runs these checks without a badge:

| Check | What it covers |
| --- | --- |
| `tufty2350-p08-lifecycle` | Audit of the image against P07: UF2 layout and digest, soft-float flags, the board services and Home entry points linked, no vendor `ST7789` symbols, only the binding calls the drivers, only the adapter calls the Home functions, the framebuffer in `.bss`, frozen modules, and every runtime, loader and network function identical to P07 after normalization. Two qstr loads whose encoding depends on the qstr number (`__path__` in `zeniba_import`, `__del__` in `finalise_pending`) are compared by name. |
| `lifecycle-tests` | The schema, the replace checks and the correlator against one complete passing run and its fixture log, and a mutation of it for each way the gate fails: a replace-only capture with `RESULT PASS`, two runs in one capture, scenarios spliced in from another run, fixture records from two sessions or without one, output outside the run, the wrong image, a failed, skipped, missing or extra check, a verdict that does not count the checks, missing metrics or limits, synthetic presses, broken generations and tokens, a request with count 2, a `complete` of 1 byte, reversed timestamps, a missing `complete` or `aborted`, an owned transfer that completed or was unpaced, owned records shifted by 2 s, a request timed against causality, a pause that ended before the press, and wrong request parameters. Each of the following passed the previous correlator and fails now: a failed board init, an unset clock, no frames, a fixture directory left behind or never named, Home without the held foreground's stop or the clock after it, an owned child stopped before its first bytes or before its owner's replacement, a badboot scenario timed before the previous one ended or reusing a generation, a body of 1-byte chunks completed in 21 s, an owned abort short of the first chunk, between chunks, or after more chunks than its time allows, and a press handled up to 7 ms after the pause's provable end with the owned records 111 ms early, where an earlier correlator worked from an empty offset interval. Each of these passed the 99bde16 correlator and fails now: owned records 115.5 ms early (1,400 µs of drift needed over 9.69 s, 969 µs allowed); a `pause` next to a first chunk of the whole body; and, each removed or moved on its own with the rest of the run left valid, the replaced foreground's notice missing, doubled, with another reason, before `replace` or after the new foreground started, `server_count` before `digest`, `link_check` before `server_count`, the worker or the new foreground stopped early, the raise `digest` before its final bytes, its count before the digest, its clock before the count, its worker started before the raiser or stopped before the clock, a `replace` in it, the owner's notice after the next clock, the owned count before the reclaim, the owned worker before the owner, a worker stop before badboot's reclaim and a server count in badboot. The clock tests compare the correlator with an independent oracle, Bellman-Ford over the same constraints as difference constraints in exact arithmetic: the same verdict and the same earliest badge time on 400 random constraint sets, the same verdict for owned shifts in 0.1 ms steps across both edges of the test run (−115.0/−115.1 ms and +105.6/+105.7 ms), and the pause's provable end equal to the oracle's earliest badge time, with a press handled at it passing and 1 µs later failing. Chunk sizes of the whole body, one byte short of it, half of it and just under half pass or fail as the write loop allows, with the complete timed to its limit. The `replace` scenario with the real worker, clock and button package sources under CPython, the network service on its callback path and CPython TLS against the P06 fixture on loopback. The correlator refuses that host run, for exactly the host's reasons (host image, synthetic press, no badge checks, verdict or metrics), and passes everything it checks against the real fixture's log. The host run logs the runtime's notices into the timeline as the badge does, including the replaced clock's. A worker stopped mid-transfer releases its transfer and handle, and a late completion reaches nobody. The passing traces hold every notice the firmware writes, and removing any one system-loop record fails that scenario's lifecycle. Each of these passed the cd397df correlator and fails now: the owned clock's `fg_started` after the worker reclaim and the server count, re-sorted or left in file order; a `raised` stop of that clock at the end of `owned`; a `replace` after `home`'s last clock, before or after the run's end stop; that end stop missing or with another reason; a foreground or worker after it; `home_taken` twice; `badboot` restarting or stopping the clock; `home` stopping another generation or none; `raise` or `owned` stopping the wrong incoming foreground; `replace`'s worker left running; an `fg_failed`; and a stray `started` notice. Both orders the supervisor allows in `owned` pass, and so does a run without provisioning, where `badboot` launches its own clock. |
| `network-service-tests` | The P07 suite plus the callback path: completions replace events and merge, close cancels the handle and drops a queued completion, a stale handle ends the transfer silently, refusals and injected faults (`MemoryError` in the ring, the ID allocator and the list, other exceptions) leave no handle, root or transfer |
| `paced-fixture` | The P06 suite, plus every record carrying its log's `session` with times in file order |
| `runtime-host-abi`, `supervisor-tests` | Home through the C ABI and through the Rust operations, with a long callback and a full queue |
| `runtime-host-loader` | P05's fixture code with P08's prefix and packages, leaving earlier `/p05-*` and `/p08-*` directories alone. `test_op_open.py`: `after()` and `listen()` with `MemoryError` raised while converting the handle, by injection and from a full heap, with small handles and with handles above `0x3fffffff`; no entry, root or timer is left and the entry is reused ([instance loader](instance-loader.md#operations-and-late-completions)) |
| `lifecycle-tests` (bench) | `bench.sh` against a stand-in for `mpremote` over a local directory: the owner's provisioning back byte for byte, only bench files and directories named by a capture deleted, an unnamed new directory left and the restore stopped, a failed or corrupted backup, install or restore stopping with the private directory kept, `finish` refused until a verified restore, and no secret in any output. A failed `/main.py` backup or two backup copies that differ leave no complete record: `install` and `restore` refuse, and `record` runs again. A second `restore` that fails after a verified one, on a provisioning upload, read-back or run directory, makes `finish` refuse and keeps the owner's copies. An `install` that stopped on either file is undone by `restore` with no capture, on a fresh badge and on one with its own provisioning. `record`, `install`, a verified `restore`, then `restore missing.log` and `finish` exit 0, 0, 0, 1, 1 and keep the backups (cd397df: 0, 0, 0, 1, 0, with the backups deleted); a `restore` with the right capture and `finish` then succeed. An `install` stopped by a missing bench file, a missing original or an open directory, and a `restore` stopped by an open directory, each make `finish` refuse until a `restore` succeeds again. So does an `install` or `restore` with `DEV` unset or empty, which keeps the backups (6412b67 checked `DEV` first and let `finish` delete them). |

## Open hardware gates

All of P08's acceptance is a hardware gate. It stays pending until an authorized run records, with `CORRELATE PASS` on three soft runs and one cold run:

1. The `replace` timeline in order on one monotonic clock, with a physical press, one server request, the manifest digest, unchanged worker identity and the service's link counters unchanged.
2. The `raise`, `owned`, `badboot` and `home` controls, including the fixture's `aborted` for the owned transfer.
3. Display, buttons and radio together in one image: PIO1 base 16 for the display with CYW43 on its own block, TE behavior and button handling during transfers.
4. Service poll gaps under foreground callbacks, collections and TLS handshakes, from the `RADIO` lines.
5. SRAM and PSRAM use under the combined load from the `MEM` lines, with the cold run for arena growth.

Two questions stay open even after a passing bench run, because this instrument cannot answer them (the `LIMIT` lines): how long the CYW43 driver itself goes unserviced, and whether association stayed up between service polls. Answering either needs driver-level instrumentation, which P08 does not add.
