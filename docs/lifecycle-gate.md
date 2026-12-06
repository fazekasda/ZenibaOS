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

The candidate prepared for the first bench run is `zenibaos-p08-lifecycle.uf2` with SHA-256 `5a02c67046b95100344a2af9c230327eeaa1c9f0fec0600f7f1ffcd3606fa4e0` (1,488,384 bytes of firmware at `0x10000000`, plus the 256-byte RP2350-E10 block). The image does not depend on `docs/`, so this page can name its own candidate. Rebuild and compare before flashing. Any change under `experiment/` or `firmware/` produces a new digest, which the evidence PR must record.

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
| `stats()` | Display, input and RTC counters, static SRAM, malloc's live bytes now, the largest malloc arena seen since power-on, the SRAM heap region, PSRAM size, claimed DMA and PIO resources, and `inits`: `init()` calls since power-on, 1 on the first run after a cold boot |
| `mem()` | `(malloc_live, malloc_arena)` from one `mallinfo()`. Cheap enough for the system loop to sample every 100 ms. |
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
| `BEGIN`, `END` | First and last line of a run, with the same run ID. `BEGIN` also has `power_on_run` (1 after a cold boot, one more per soft reset) and `os.uname()`. `END` prints even when the run raises. |
| `IMAGE`, `CLOCK`, `BOARD init` | `os.uname()` release and version, system clock, init statuses, PCF85063A time, what happened to the always-on timer |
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
| `runtime_gc_used_max` | The runtime's own maximum of used GC heap, sampled at dispatch | since `init()`, sampled |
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

The badge may already hold a `/zeniba-net.json` or `/zeniba-ca.der` from earlier work. The procedure records what was there, puts it back afterwards and deletes only files the bench created, on the normal path and after a failure alike. Everything that holds a secret lives in one private directory outside the checkout:

```sh
umask 077
export BENCH=$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/zeniba-p08.XXXXXX")
export DEV=/dev/ttyACM0
mp() { nix shell nixpkgs#mpremote -c mpremote connect "$DEV" "$@"; }
```

`$BENCH` is mode 700. Never put the provisioning file, the LittleFS backup or the Wi-Fi key under the repository, and never attach them to an issue or PR. The badge's log and the fixture's log hold no credentials: the badge prints only the fixture host and port, and the fixture records the peer's LAN address.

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
3. Back up the badge on stock firmware as in the [board services procedure](board-services.md#1-back-up-the-badge): copy the whole `TUFTY` drive in disk mode to `$BENCH/tufty-drive/`, then LittleFS with `mp cp -r :/ "$BENCH/tufty-littlefs-backup/"`. The backup can contain the owner's own provisioning, so it stays in `$BENCH`.
4. Still on stock firmware, record the root listing and keep any provisioning file that is already there:
   ```sh
   mp exec "import os; print(sorted(os.listdir('/')))" > "$BENCH/root-before.txt"
   for f in zeniba-net.json zeniba-ca.der; do
     if grep -q "'$f'" "$BENCH/root-before.txt"; then mp cp ":/$f" "$BENCH/original-$f"; fi
   done
   ls -l "$BENCH"
   ```
   Check that every name `root-before.txt` lists for those two files now has an `original-` copy. If a copy failed, stop here: nothing has been changed yet.
5. Write the provisioning file as `$BENCH/zeniba-net.json` (mode 600 through the `umask`), copy the fixture's `ca.der` to `$BENCH/zeniba-ca.der` and check it against `ca_sha256` in `certs.json`. Install both:
   ```sh
   mp cp "$BENCH/zeniba-net.json" :/zeniba-net.json + cp "$BENCH/zeniba-ca.der" :/zeniba-ca.der
   ```
   From here on, finish with step 11 whatever happens.
6. Set both clocks with `fixture.py rtc` ([Setting the Tufty clocks](paced-transfer-fixture.md#setting-the-tufty-clocks)) and confirm with `fixture.py rtc --check`.
7. Hold HOME (BOOT), press RESET and copy `result/zenibaos-p08-lifecycle.uf2` to the `RP2350` drive.
8. Capture one run per file:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect "$DEV" repl --capture p08-run1.log
   ```
   Press Ctrl-D for a soft reset. When the log says `ACTION press A` and the screen shows `PRESS A`, press A once. When it says `ACTION press HOME`, press HOME once while the badge is busy. The run ends with `RESULT` and `END`. Leave the REPL with Ctrl-X so the next run goes to a new file.
9. Repeat step 8 twice with Ctrl-D (`p08-run2.log`, `p08-run3.log`), then once after a cold boot (unplug, replug, `p08-run4.log`). A capture that holds two runs, or part of one, fails `run-bounded`.
10. Correlate each run once the fixture has logged the end of its `owned` transfer. That record, `aborted`, arrives about 120 s after the `owned` scenario's first chunk, which is after the badge prints `END`. Wait for it, then correlate:
    ```sh
    RUN=$(sed -n 's/.* BEGIN run=\(p8[0-9a-f]*\) .*/\1/p' p08-run1.log)
    grep "\"$RUN-owned\"" p08-good.jsonl | grep -q '"aborted"' && \
      python3 experiment/lifecycle/correlate.py --badge p08-run1.log --fixture p08-good.jsonl --out p08-run1-merged.txt
    ```
    Stop the fixture only after the last run's `aborted` record is in the log.
11. Restore the badge. This step also ends a failed or abandoned session, from any point after step 5. If the P08 image does not reach its REPL, hold HOME and press RESET to get the `RP2350` drive.
    1. Flash the stock firmware: `tufty2350-reference.uf2` or the published `tufty-v3.1.1-micropython.uf2`.
    2. Put back what was there and delete only what the bench added:
       ```sh
       for f in zeniba-net.json zeniba-ca.der; do
         if [ -f "$BENCH/original-$f" ]; then mp cp -f "$BENCH/original-$f" ":/$f"
         elif grep -q "'$f'" "$BENCH/root-before.txt"; then echo "KEEP $f: no copy was made, left as it is"
         else mp rm ":/$f"; fi
       done
       mp exec "import os; print(sorted(os.listdir('/')))" > "$BENCH/root-after.txt"
       diff "$BENCH/root-before.txt" "$BENCH/root-after.txt"
       ```
    3. A run that was cut off can leave its `/p08-<8 hex digits>` directory behind. Remove only such names that the diff shows as new, one at a time with `mp rm -r :/p08-xxxxxxxx`. Leave every other difference alone and compare it with the backup from step 3. Restore from the backup if anything the owner had is missing.
    4. Check that `root-after.txt` matches `root-before.txt`, then delete `$BENCH`, which holds the Wi-Fi key: `rm -rf "$BENCH"`.

## Expected observations

| Step | Expected | Where |
| --- | --- | --- |
| Boot | `BEGIN run=p8... power_on_run=1 ... version=bw-1.29.0-gc-zenibaos-p08 ...` on the cold run and 2 or more on soft runs, `BOARD init rtc=0 display=0`, `CLOCK always-on timer kept` or `copied-from-pcf85063a`, utc year 2025 or later | log |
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

**Identities.** `timeline-typed`: every event matches the schema. `input-physical-all`: there was at least one press, and every A press and HOME press is physical. The `replace-*` checks recompute the badge's own, including `replace-original-foreground` (the replaced generation started as the clock, before the worker), `replace-replacement-foreground` (the buttons app, with a newer generation) and `replace-events-unique` (one each of the worker's events, the replacement, the server count and both link events, two foreground starts). `raise-identity` and `owned-identity` check that the worker's generation and token stay the same across `open`, `first_bytes` and, for `raise`, `final_bytes` and `digest`; that `open` carries the run's request ID and an operation handle; the stopped notice of the raiser (`raised`, between first and final bytes) or of the owned child (`owner-stopped`, after the replacement of its owner); that the owned child never reaches its final bytes; that a newer worker reclaims the slot; and the badge's server count of 1. `badboot-identity` checks the `start-failed` notice and the newer worker. `home-identity` checks that Home took the `long` foreground's generation after a physical press.

**One fixture session.** `fixture-session`: every record has a `session`, the run's records all come from one session, and that session starts with one `listening` record for the `good` variant. `fixture-monotonic`: the session's times never go backwards in file order. `run-requests`: the run's ID prefix appears on exactly the three expected request IDs, once each, in all the logs given.

**Each transfer** (`replace`, `raise`, `owned`): `server-request`, one `request` with count 1, `repeat` false, no `repeat_detected`, and the size, seed, pause and interval the `RUN` line asked for. `server-first-chunk`, one first chunk of exactly one chunk, no smaller than the badge's first read. `server-pause`, one pause of the requested length. `server-terminal`, exactly one terminal record: `complete` with count 1, the full size and the manifest's digest, equal to the worker's, and final bytes of the full size on the badge; for `owned`, `aborted` with count 1 and fewer bytes than the body, and no final bytes or digest on the badge. `server-order`, request, first chunk, pause and terminal in that order, the terminal at least the pause length after the pause.

**One clock offset.** The badge and the fixture keep independent clocks, and the correlator never assumes a fixed latency between them. Causality bounds the offset that maps fixture time onto badge time for each transfer:

- the fixture logs `request` after the worker called `open()`, so offset ≥ `open` − `request`,
- the worker reads the first chunk after the fixture wrote it, so offset ≤ `first_bytes` − `first_chunk`,
- the worker reads the last byte after the fixture wrote it, so offset ≤ `final_bytes` − `complete`,
- for `owned`, the fixture noticed the abort after the badge replaced the owner, so offset ≥ `replace` − `aborted`.

`<scenario>-causal-order` fails when one transfer's interval is empty, allowing 5 ms for the fixture stamping just after each write. `fixture-common-offset` intersects the three intervals: one offset must satisfy all of them, allowing 5 ms plus 100 ppm of the time between the transfers for crystal drift. Records shifted or taken from another clock fail here even when each transfer looks consistent alone. `replace-server-paused-across-input` must then hold at both ends of the common interval: the fixture's pause started before `replace`, and the pause ended after `input_handled`. The lower bound trails the true offset by the DNS lookup, TCP connect and TLS handshake, so press A within the first 15 s of the 20 s pause. A later press can fail this check on a good run.

The merged timeline places fixture events at the upper bound of the common offset.

## Host evidence

`nix flake check` runs these checks without a badge:

| Check | What it covers |
| --- | --- |
| `tufty2350-p08-lifecycle` | Audit of the image against P07: UF2 layout and digest, soft-float flags, the board services and Home entry points linked, no vendor `ST7789` symbols, only the binding calls the drivers, only the adapter calls the Home functions, the framebuffer in `.bss`, frozen modules, and every runtime, loader and network function identical to P07 after normalization. Two qstr loads whose encoding depends on the qstr number (`__path__` in `zeniba_import`, `__del__` in `finalise_pending`) are compared by name. |
| `lifecycle-tests` | The schema, the replace checks and the correlator against one complete passing run and its fixture log, and a mutation of it for each way the gate fails: a replace-only capture with `RESULT PASS`, two runs in one capture, scenarios spliced in from another run, fixture records from two sessions or without one, output outside the run, the wrong image, a failed, skipped, missing or extra check, a verdict that does not count the checks, missing metrics or limits, synthetic presses, broken generations and tokens, a request with count 2, a `complete` of 1 byte, reversed timestamps, a missing `complete` or `aborted`, an owned transfer that completed or was unpaced, owned records shifted by 2 s, a request timed against causality, a pause that ended before the press, and wrong request parameters. The `replace` scenario with the real worker, clock and button package sources under CPython, the network service on its callback path and CPython TLS against the P06 fixture on loopback. The correlator refuses that host run, for exactly the host's reasons (host image, synthetic press, no badge checks, verdict or metrics), and passes everything it checks against the real fixture's log. A worker stopped mid-transfer releases its transfer and handle, and a late completion reaches nobody. |
| `network-service-tests` | The P07 suite plus the callback path: completions replace events and merge, close cancels the handle and drops a queued completion, a stale handle ends the transfer silently, refusals and injected faults (`MemoryError` in the ring, the ID allocator and the list, other exceptions) leave no handle, root or transfer |
| `paced-fixture` | The P06 suite, plus every record carrying its log's `session` with times in file order |
| `runtime-host-abi`, `supervisor-tests` | Home through the C ABI and through the Rust operations, with a long callback and a full queue |
| `runtime-host-loader` | P05's fixture code with P08's prefix and packages, leaving earlier `/p05-*` and `/p08-*` directories alone |

## Open hardware gates

All of P08's acceptance is a hardware gate. It stays pending until an authorized run records, with `CORRELATE PASS` on three soft runs and one cold run:

1. The `replace` timeline in order on one monotonic clock, with a physical press, one server request, the manifest digest, unchanged worker identity and the service's link counters unchanged.
2. The `raise`, `owned`, `badboot` and `home` controls, including the fixture's `aborted` for the owned transfer.
3. Display, buttons and radio together in one image: PIO1 base 16 for the display with CYW43 on its own block, TE behavior and button handling during transfers.
4. Service poll gaps under foreground callbacks, collections and TLS handshakes, from the `RADIO` lines.
5. SRAM and PSRAM use under the combined load from the `MEM` lines, with the cold run for arena growth.

Two questions stay open even after a passing bench run, because this instrument cannot answer them (the `LIMIT` lines): how long the CYW43 driver itself goes unserviced, and whether association stayed up between service polls. Answering either needs driver-level instrumentation, which P08 does not add.
