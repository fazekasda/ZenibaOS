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

The candidate prepared for the first bench run is `zenibaos-p08-lifecycle.uf2` with SHA-256 `e09ff0bf7add89bd2a28ded1c63b01a35341554e6318df211f0e99b3d41296db` (1,485,312 bytes of firmware at `0x10000000`, plus the 256-byte RP2350-E10 block). The image does not depend on `docs/`, so this page can name its own candidate. Rebuild and compare before flashing. Any change under `experiment/` or `firmware/` produces a new digest, which the evidence PR must record.

Like the earlier experiment images, the UF2 writes only the firmware range below `0x10200000` plus the RP2350-E10 block at `0x10ffff00`. ROMFS, the FAT volume and LittleFS stay as they are.

One runtime change lands with P08: the supervisor's Home latch was not reachable from C. `zeniba_sv_press_home()` and `zeniba_sv_take_home()` expose it, and `_zeniba.press_home()` and `_zeniba.take_home()` bind them for system code. Every image built from the shared runtime gains the two functions. The P04, P05 and P07 audits still pass.

## Interfaces

### `_zeniba_board`

Every call runs on core 0 only and raises `RuntimeError` elsewhere, so the foreground may draw and the worker may not. The framebuffer is static SRAM and never reaches Python.

| Call | Result |
| --- | --- |
| `init()` | `(rtc_status, display_status)`. RTC first (it raises POWER_EN), then display, then buttons. Call before the radio starts. Later calls return the first result. |
| `fill(x, y, w, h, color)`, `text(x, y, s, scale, color)` | Draw into the 160 × 120 RGB565 framebuffer. Each waits for the previous frame to leave the DMA engine and raises `OSError(ETIMEDOUT)` after 200 ms. |
| `present(vsync=False)` | 0, or 1 while a frame is still pending or on the wire |
| `poll()` | `None` or `(pressed, released, held, first_edge_us, now_us, lost, queued)`. Runs the TE fallback too. |
| `rtc()`, `rtc_set("YYYY-MM-DD HH:MM:SS")` | PCF85063A status (0 ok, 1 unset, 2 invalid, 3 I/O error, 4 not initialised) and time |
| `stats()` | Display, input and RTC counters, static SRAM, the C heap now and at its peak, PSRAM size, claimed DMA and PIO resources |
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

### Handing the service to a worker

The loader shows an instance only its module cache, built-in modules and its own package files, not frozen modules. System code therefore puts a `NetFacade` into the worker's module cache as `zeniba_net` after the worker's `start()` has returned and before its first event, and the worker imports it inside that event. The facade offers `open(url, callback)`, the URL and the request ID, nothing else. This is a P08 bench mechanism. S01's service discovery replaces it.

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
| `replace` | Replace foreground during download | First bytes before the replacement, a physical press after the replacement that the new foreground handles before the final bytes, same worker generation and token, 65,536 bytes with the manifest digest and the header digest, one server request, no rejoin and no link loss. Collections every 500 ms and a garbage-allocating tick every 20 ms run throughout. |
| `raise` | Foreground raises an ordinary exception | Stopped notice with reason `raised` and class `ValueError` while the transfer is between its first and final bytes, the independent worker completes with the right digest and one request, a new foreground starts |
| `owned` | Replace the owner of a spawned worker | The child stops with reason `owner-stopped`, its transfer ends `stopped` with socket, TLS and DNS released, its operation handles and roots are gone, a late `signal()` on its handle is dropped and counted, a post to its generation is `STALE`, a new worker claims the slot and hears nothing of the old transfer, the server saw one request |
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

| Line | Contents |
| --- | --- |
| `IMAGE`, `CLOCK`, `BOARD init` | `os.uname()` release and version, system clock, init statuses, PCF85063A time, what happened to the always-on timer |
| `RUN` | Run ID, fixture host and port, body size, pause, synthetic mode. Nothing from the Wi-Fi settings. |
| `P08 TL ...` | The timeline |
| `CHECK PASS` or `CHECK FAIL` | One line per check |
| `STAT`, `BOARD` | Adapter, network, DNS, display, input and RTC counters |
| `RADIO` | Longest gap between two service polls, the same while a transfer is open, the longest poll, the join time, the longest guest callback and the longest stopped-world collection |
| `MEM` | SRAM and PSRAM separately: static SRAM, the C heap now and at its peak, core 0's stack peak, then the GC heap size and peak, the largest sampled allocation, core 1's stack peak (its stack is a GC heap block in PSRAM) and free heap |
| `RESULT` | `PASS`, `FAIL` with the failed checks, or `INCOMPLETE` with the reason |

The radio gap is the time core 0 spends away from the network service, inside a foreground callback, a collection or the rest of the loop. CYW43 interrupts are serviced separately and are not in that number.

## Provisioning

Credentials and the trust anchor stay on the badge and out of the repository and the image. The experiment reads the [P07 provisioning file](network-service.md#test-provisioning) and an optional `p08` block:

```json
{"ssid": "...", "key": "...", "host": "zeniba-fixture.test",
 "ports": {"good": 8443}, "ca": "/zeniba-ca.der",
 "p08": {"first_pause_ms": 20000, "size": 65536, "control_pause_ms": 4000,
         "long_callback_ms": 1500, "synthetic_input": false}}
```

`first_pause_ms` is how long the fixture holds the main download after its first chunk. Twenty seconds leave time to see `PRESS A` and press it. `synthetic_input: true` posts a synthetic press and Home when nobody presses within the window. Those runs show that the plumbing works, mark the physical checks skipped and end with `INCOMPLETE`, never `PASS`.

TLS reads the RP2350 always-on timer, which a hard reset sets to 2021. The stock `boot.py` copies the PCF85063A into it through badgeware. This image does not import badgeware, so the experiment copies the PCF85063A into the always-on timer itself when the timer is unset and the PCF85063A holds a valid 2025 or later time. It never writes the PCF85063A.

The run writes nothing to the badge except its own fixture directory, which it removes. Earlier `/p05-*` and `/p08-*` directories and every user file stay.

## Bench procedure

Flashing a badge needs the maintainer's explicit approval for that badge. The steps below are for that run. Use a retail Tufty 2350 on stock 3.1.1, a USB data cable, a Linux host with this repository and a 2.4 GHz test network shared by both.

1. Build the image and the audit, and record the digests:
   ```sh
   nix build .#tufty2350-p08-lifecycle
   sha256sum result/zenibaos-p08-lifecycle.uf2
   nix build .#checks.x86_64-linux.tufty2350-p08-lifecycle -o p08-audit
   cat p08-audit/uf2-layout.txt p08-audit/memory.txt
   ```
2. On the host, inside `nix develop`, create certificates for the fixture name and serve the good variant:
   ```sh
   python3 tools/paced-fixture/fixture.py certs --hostname zeniba-fixture.test
   python3 tools/paced-fixture/fixture.py serve --variant good --port 8443 --log p08-good.jsonl
   python3 tools/paced-fixture/fixture.py manifest --size 65536
   ```
   The manifest digest for the default body is `ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f`.
3. Back up the badge on stock firmware as in the [board services procedure](board-services.md#1-back-up-the-badge): copy the whole `TUFTY` drive in disk mode, then `mpremote connect /dev/ttyACM0 cp -r :/ ./tufty-littlefs-backup/` for LittleFS.
4. Copy the provisioning file to `/zeniba-net.json` and the fixture's `ca.der` to `/zeniba-ca.der` on the badge's LittleFS root, for example with `mpremote cp`. Check the CA against `ca_sha256` in `certs.json`.
5. Set both clocks with `fixture.py rtc` ([Setting the Tufty clocks](paced-transfer-fixture.md#setting-the-tufty-clocks)) and confirm with `fixture.py rtc --check`.
6. Hold HOME (BOOT), press RESET and copy `result/zenibaos-p08-lifecycle.uf2` to the `RP2350` drive.
7. Capture the console:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture p08-run1.log
   ```
   Press Ctrl-D for a soft reset. When the log says `ACTION press A` and the screen shows `PRESS A`, press A once. When it says `ACTION press HOME`, press HOME once while the badge is busy. The run ends with `RESULT`.
8. Repeat step 7 twice with Ctrl-D, then once after a cold boot (unplug, replug, reopen the capture).
9. Correlate each run with the fixture log:
   ```sh
   python3 experiment/lifecycle/correlate.py --badge p08-run1.log --fixture p08-good.jsonl --out p08-run1-merged.txt
   ```
10. Delete `/zeniba-net.json` and `/zeniba-ca.der`, then restore the stock firmware by flashing `tufty2350-reference.uf2` or the published `tufty-v3.1.1-micropython.uf2`, and restore the backups if anything is missing.

## Expected observations

| Step | Expected | Where |
| --- | --- | --- |
| Boot | `IMAGE ... version=...zenibaos-p08`, `BOARD init rtc=0 display=0`, `CLOCK always-on timer kept` or `copied-from-pcf85063a`, utc year 2025 or later | log |
| Screen | `CLOCK <gen>` with the time advancing each second, white text on black, 2 × 2 pixels | photo |
| Join | `CHECK PASS join`, `MANIFEST` with the digest above | log |
| `replace` | Clock, then `PRESS A` while the download pauses. After the press `GOT 10` and `input 1 handled`. The `replace-*` checks pass, the timeline reads `first_bytes`, `replace`, `fg_started`, `input_handled`, `final_bytes`, `digest` in that order, with `press` after `replace` and before `input_handled`. | log, screen |
| `raise`, `owned`, `badboot` | Their checks pass | log |
| `home` | The badge stops redrawing for up to 12 s while `long` runs. One HOME press brings back the clock after the current callback. `home-*` checks pass. | log, screen |
| End | `RESULT PASS n/n checks passed`, `CLEANUP removed the fixture under /p08-...` with nothing left | log |
| Correlation | `CORRELATE PASS`: the badge's `RESULT PASS`, every run request ID once in `p08-good.jsonl`, no `repeat_detected`, the `complete` digest equal to the worker's, no `complete` for the `owned` request, `causal-order` and `server-paused-across-input` passing | `correlate.py` |

Record for each run: board revision if visible, firmware commit, UF2 SHA-256, soft or cold boot, the full log, the fixture log, the correlator output, a photo or video of the screen during `replace`, and the `RADIO` and `MEM` lines. Remove the Wi-Fi name from anything shared. The log never prints it.

### Correlating the traces

The badge and the fixture keep independent clocks, and `correlate.py` never assumes a fixed latency between them. Causality bounds the offset that maps fixture time onto badge time:

- the fixture logs `request` after the worker called `open()`, so offset ≥ `open` − `request`,
- the worker reads the first chunk after the fixture wrote it, so offset ≤ `first_bytes` − `first_chunk`,
- the worker reads the last byte after the fixture wrote it, so offset ≤ `final_bytes` − `complete`.

`causal-order` fails when that interval is empty, allowing 5 ms for the fixture stamping just after each write and for crystal drift. For the `replace` request, `server-paused-across-input` must hold at both ends of the interval: the fixture's pause started before `replace`, and the pause ended after `input_handled`. The lower bound trails the true offset by the DNS lookup, TCP connect and TLS handshake, so press A within the first 15 s of the 20 s pause. A later press can fail this check on a good run.

The tool also fails when the fixture saw a run's request ID more than once, saw an ID of the run that the badge never opened, reports a digest other than the worker's, reports the `owned` body complete, or when the badge's own verdict is anything but `RESULT PASS`. The merged timeline places fixture events at the upper bound of the offset.

## Host evidence

`nix flake check` runs these checks without a badge:

| Check | What it covers |
| --- | --- |
| `tufty2350-p08-lifecycle` | Audit of the image against P07: UF2 layout and digest, soft-float flags, the board services and Home entry points linked, no vendor `ST7789` symbols, only the binding calls the drivers, only the adapter calls the Home functions, the framebuffer in `.bss`, frozen modules, and every runtime, loader and network function identical to P07 after normalization. Two qstr loads whose encoding depends on the qstr number (`__path__` in `zeniba_import`, `__del__` in `finalise_pending`) are compared by name. |
| `lifecycle-tests` | The timeline checks and the correlator against good and broken traces: press before the replacement, clocks that contradict causality, a pause that ended before the press, an owned transfer the server completed, a badge verdict other than `PASS`. The `replace` scenario with the real worker, clock and button package sources under CPython, the network service on its callback path and CPython TLS against the P06 fixture on loopback. Its trace passes every check except `input-physical` and the correlator's `badge-result`, because the host press is synthetic. A worker stopped mid-transfer releases its transfer and handle, and a late completion reaches nobody. |
| `network-service-tests` | The P07 suite plus the callback path: completions replace events and merge, close cancels the handle and drops a queued completion, a stale handle ends the transfer silently, refusals leave no handle |
| `runtime-host-abi`, `supervisor-tests` | Home through the C ABI and through the Rust operations, with a long callback and a full queue |
| `runtime-host-loader` | P05's fixture code with P08's prefix and packages, leaving earlier `/p05-*` and `/p08-*` directories alone |

## Open hardware gates

All of P08's acceptance is a hardware gate. It stays pending until an authorized run records:

1. The `replace` timeline in order on one monotonic clock, with a physical press, one server request, the manifest digest, unchanged worker identity and continuous association.
2. The `raise`, `owned`, `badboot` and `home` controls.
3. Display, buttons and radio together in one image: PIO1 base 16 for the display with CYW43 on its own block, TE behavior and button handling during transfers.
4. Radio servicing gaps under foreground callbacks, collections and TLS handshakes.
5. SRAM and PSRAM peaks under the combined load.
