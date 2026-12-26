# Fixes for the V1 hardware findings

[Session 1](evidence/v1-hw-session-1.md) found four firmware defects on a retail Tufty 2350 that the host fixtures could not show. This page is the work list for fixing them. All four are implemented and on `main`: HF1 in PR #28, HF2 in PR #30, HF3 in PR #31 and HF4 in PR #29, each with host tests and an independent review. Session 2 found three more. HF5 and HF6 are state that a MicroPython soft reset takes away from board services, and HF5 is the other half of what HF1 set out to fix. HF7 is a wrong measurement in the network service. HF8 to HF13 were found on the candidate. HF8 is an app stopped for a callback it does not have, and HF9 a counter that missed refusals; both are fixed. HF10 recorded power draw above the original ten-hour budget. The shell now runs the backlight at 128 (PR #44), and the maintainer left the other options open. HF11 was a Wi-Fi link that never came back after an outage, fixed in PR #43. HF12 collected small things on the launcher's screens, fixed in PR #42. HF13 was a Home hook that took seven times its budget. PR #40 removed a collection that was not the cost, session 3 found the hook still slow, and PR #59 fixes it again. Session 3 also found HF14: the runtime walked the whole 8 MB heap every 50 ms and at every `stats()` call. It is fixed in PR #60. HF15, also from session 3, lost boot lines that the badge printed before the host reopened the USB console after a reset. It is fixed in PR #61. [Session 3](evidence/v1-hw-session-3.md) records the hardware checks. V1 has no battery runtime requirement. HF16 came later, from the CTF work: a boot that froze a badge with the CTF image, in code that V1 shares. Its cause was found and fixed in the emulator.

Each task below follows the shape of the [implementation plan](v1-implementation-plan.md): one reviewable PR, host tests that fail before the change and pass after it, and the hardware steps that must pass again on the rebuilt image. HF1 to HF3 block hardware gates; HF4 is legibility. They touch different files and can land in any order.

## HF1 · Button edges survive MicroPython's GPIO handler

**Correction after session 2.** The change is right and needed, but the defect is not what session 1 thought, and the change alone did not fix it. The pinned SDK's `irq_add_shared_handler()` runs the newest of several equal priorities first. After a hard reset that is the button handler, so session 1's image catches every tap. A soft reset registers MicroPython's handler again, which puts it first, and also disables the edge interrupts ([HF5](#hf5--button-edges-survive-a-soft-reset)). Session 1's tap test and its P08 run both followed a soft reset. With only one of the two fixes, taps are still lost there.

**Defect.** `ports/rp2/machine_pin.c` in the pinned MicroPython (`gpio_irq`, added with `irq_add_shared_handler(IO_IRQ_BANK0, gpio_irq, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY)`) reads `iobank0_hw->intr` and acknowledges every pin's pending edges, including pins it has no IRQ object for. `experiment/board-services/src/input.c:121` registers the button handler with `gpio_add_raw_irq_handler_masked()`, whose order priority is also `PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY` (0x80). The SDK calls handlers of equal priority in undefined order. On the badge MicroPython's ran first, so `service_pin()` found no latch and the debouncer saw only what `zb_input_poll()` sampled. A tap that starts and ends between two polls leaves no trace: no press, no `resyncs`, no `lost_taps`.

**Change.** Register the button handler ahead of MicroPython's:

```c
gpio_add_raw_irq_handler_with_order_priority_masked(BUTTON_GPIO_MASK, input_gpio_irq,
                                                    PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY);
```

`service_pin()` acknowledges only the button pins' bits, so MicroPython's handler still serves every other pin. The pure-C board test image has no MicroPython handler and behaves the same before and after. Do not patch the vendor handler: the order fix keeps the vendor tree unchanged and survives a MicroPython update.

**Host tests.** The board-services mocks (`experiment/board-services/test/mock/pico`) model `gpio_add_raw_irq_handler_masked`. Add the priority variant to the mock, record the order priority each handler registers with, and add a test that a second shared handler at the default priority which acknowledges every latch runs after `input_gpio_irq`: a press and release delivered through the shared dispatch while no poll runs must still produce a press event. The test fails on the current registration.

**Image impact.** `input.c` is linked into the P08 image and into every image from S02 on, including the candidate. Their UF2 digests change. The candidate audit compares function sizes with U01 (`experiment/candidate/audit.py`, "no function changed size"), so the rebuilt U01 baseline and the candidate must change together, or the audit's allowlist must name `zb_input_init`.

**Hardware re-check.**

1. At a REPL on the P08 image, the busy-loop tap test from session 1 (`IRQTEST`, in the session-1 attachments as `h3-irq-latch-test.txt`): one short tap of A during a loop that never polls must come back from `board.poll()` as a press, with `presses` up by one.
2. P08 soft runs 1 to 3 and the cold run (H3.04 to H3.08), with `home-taken`, `home-latched-during-callback` and `home-preempts-queue` passing and `CORRELATE PASS`.
3. `latency_us` of the `replace` press in the low milliseconds, as on the board test, instead of 99 ms.

## HF2 · Set the TLS clock from the PCF85063A

**Defect.** mbedTLS and the network service read the RP2350 always-on timer (`machine.RTC`, `time.time()`), which a hard reset restarts at 2021-01-01. The candidate never copies the PCF85063A into it, so every worker request after a hard reset ends with `ERR_CLOCK` (`zeniba_net.MIN_UTC_YEAR = 2025`). `_zeniba_board.rtc_set()` (`experiment/lifecycle/c/modzeniba_board.c:204`, calling `zb_rtc_set()` in `experiment/board-services/src/rtc.cpp:93`) writes only the PCF85063A, so Set clock (U03, `experiment/setup/zeniba_prefs.py:213`) does not help either. P08 avoids the problem with its own `sync_clock()` in `experiment/lifecycle/zeniba_p08.py`.

**Change.** Two parts, both in board services so that P08, the shell and every app see one rule:

1. `zb_rtc_set()` or its MicroPython binding sets the always-on timer to the same UTC time after the PCF85063A write verifies, with `aon_timer_set_time()`. `rtc_set()` then means "set the badge's clock", as `settings-files.md` already says.
2. `board.init()` (called by `Shell.init_board()`, `experiment/launcher/zeniba_shell.py:556`) copies a valid PCF85063A time (status 0, year 2025 or later) into the always-on timer when the timer reads a year before 2025, and reports which it did, as P08's `sync_clock()` does (`kept`, `copied-from-pcf85063a`, `unset`). The shell logs that result on the console. P08 keeps its own call, which then finds the timer kept.

Doing the copy in Python in `zeniba_shell.py` would also work, but it leaves `rtc_set()` writing one clock, and every future image would have to repeat the copy.

**Host tests.** In the board-services host tests, `rtc_set()` must leave both the PCF85063A register file and the always-on timer at the target, and `init()` must copy, keep or refuse exactly as `sync_clock()` does for each case (timer 2021 with a valid chip, timer already valid, chip unset or stopped). In the candidate fixture, boot with the timer at 2021 and a valid chip: the minutely worker's first request must not end with `ERR_CLOCK`.

**Hardware re-check.** After a hard reset with clock and minutely saved, the console shows the copy, `time.localtime()` at the REPL reads the PCF85063A's time, and the worker's first request reaches DNS (the hotspot's query log). After Set clock, both clocks read the new time.

## HF3 · Accept chunked responses, or give the worker a length-framed server

**Defect.** `https://example.com/`, the reference worker's URL (`apps/minutely/worker.py:14`), is served by Cloudflare. To the service's exact request it answers `HTTP/1.1 200 OK` with `Transfer-Encoding: chunked` and no `Content-Length`. `Service._parse_head()` in `experiment/network-service/zeniba_net.py` refuses any `Transfer-Encoding` ("Content-Length is the only framing the service accepts"), so every fetch ends with `ERR_PROTOCOL`, detail 6, after a successful TLS handshake.

**Change, preferred.** Decode `Transfer-Encoding: chunked` in the service, keeping its bounded streaming and backpressure:

- Accept `chunked` as the only transfer coding, and refuse a response that has both it and `Content-Length` (RFC 9112 section 6.3), as well as any other coding.
- Parse each chunk-size line as hex digits with optional `;` extensions, ending at CRLF, with a fixed line limit (64 bytes) and a fixed total size limit. Hand the owner only chunk data, through the same ring and `readinto()`.
- The terminating `0` chunk and its trailer section, up to a fixed size, end the transfer with `OK` and the byte count. EOF before it is `ERR_TRUNCATED`; a malformed size line or a missing CRLF after a chunk is `ERR_PROTOCOL` with a new detail.
- `docs/network-service.md` and the author guide then name both framings.

**Change, smaller.** Point the reference worker at a URL that sends `Content-Length`, for example a static file from a server under the project's control, and record its trust anchor in the U04 docs. That fixes the reference app but leaves any wearer's worker unable to fetch from most CDNs, so it is the stopgap, not the fix.

**Host tests.** Add a `chunked` framing option to the paced fixture (`tools/paced-fixture/fixture.py serve`), so the same pacing, pause and digest checks run over chunked bodies, including a chunk boundary inside the pause and chunks smaller than the service's read size. Network-service host tests: a body split into many chunks arrives byte-identical with the manifest digest; extensions are ignored; a bad hex size, an oversize size line, `chunked` together with `Content-Length`, a missing final chunk and an oversize trailer each end with the stated code once.

**Hardware re-check.** With HF2 in place: minutely's `LATEST` status 0 with a body digest, one request a minute for an hour (H7.02), and the P08 runs still `CORRELATE PASS` with the `Content-Length` fixture.

## HF4 · Glyphs for the shell's punctuation

**Defect.** The font in `experiment/board-services/src/clockface.c` has space, `- : . / =`, the digits and A to Z. Every other character draws as a solid block (`unknown_glyph`). On the badge this hit the launcher's `!` tag, underscores in package names, parentheses in the recovery screen and apostrophes and commas in reasons.

**Change.** Add 5 × 7 glyphs for the printable ASCII punctuation: at least `! " # % & ' ( ) * + , ; < > ? @ [ ] _` and the backslash. Keep lower case mapped to upper case. (SET02 later gave lower case its own glyphs, see the [keyboard notes](keyboard.md#the-font).)

**Host test.** The candidate audit already extracts every string constant of the frozen shell and extension modules. Add a check that every character of those constants, and of the package labels the S04 fixtures use, is either a letter, a digit or a glyph in the font table. It fails today on `!`, `_` and `(`.

**Hardware re-check.** Photograph the launcher with the stock packages listed and the recovery screen: no solid blocks.

## HF5 · Button edges survive a soft reset

**Defect.** Found in session 2, when the first soft run of P08 on the HF1 image saw no button at all. A MicroPython soft reset calls `machine_pin_deinit()` (`ports/rp2/machine_pin.c`), which disables the edge interrupts of every GPIO except the reserved CYW43 pin. Board services stay initialised across a soft reset, so the next `_zeniba_board.init()` skipped `zb_input_init()`, and `zb_input_init()` itself returned early. From then until the next hard reset a button was seen only when a poll happened to find it down.

Measured at the REPL: `PROC0_INTE` for GPIO6, 7, 9, 10, 11 and 22 reads `0xc` (both edges) after a hard reset and `0x0` after a soft reset. With A's pin pulled low for 40 ms ten times and no poll in between, the presses that arrived were:

| P08 image | After a hard reset | After a soft reset | After a soft reset, edges enabled by hand |
| --- | --- | --- | --- |
| `1a85531d…9acf66`, without HF1 and HF5 | 10 of 10 | 0 of 10 | 0 of 10 |
| `1bc5595c…3faae8`, with HF1 | 10 of 10 | 0 of 10 | 10 of 10 |
| `e5cc64e3…aadf3d`, with HF1 and HF5 | 10 of 10 | 10 of 10 | not needed |

The last column shows that the handler order of HF1 matters as well.

**Effect.** The three soft runs of P08 start with Ctrl-D, so their HOME press during a long callback could not arrive. On the candidate, only a soft reset from the console leads there. RESET, power-on and the restart after USB disk mode are hard resets.

**Change.** `zb_input_init()` enables the edges again when it is called a second time, and `_zeniba_board.init()` calls it every time. The handler stays registered, the counters are kept, and a level that changed while the edges were off is resynchronized by the next poll. A tap that starts and ends between the soft reset and that `init()` is lost and not counted.

**Host test.** `test_init_after_soft_reset_rearms` in `experiment/board-services/test/input_tests.c` models the soft reset: every edge off, MicroPython's handler removed and added again, the newest of equal priorities first. A tap that no poll sees must then arrive after the second `zb_input_init()`, with the handler registered once. It fails without this change, with all six pins at `0x0`, and it fails without HF1.

**Hardware re-check.** P08 soft runs 1 to 3 with the `home-*` checks and `CORRELATE PASS`, and the tap test after a soft reset (H3.11).

## HF6 · The backlight survives a soft reset

**Defect.** Found by the review of HF5 and confirmed on the badge in session 2. A soft reset also calls `machine_pwm_deinit_all()` (`ports/rp2/machine_pwm.c`), which stops every PWM slice. The backlight is slice 5, and nothing started it again. The counter stops where it is, so the pin stays high or low: full brightness, or a dark panel in about one soft reset out of five at the boot level. After such a reset the badge showed a dark panel, `CH5_CSR` read 0 and the counter stood at `0xf7fa`, above the compare level `0xc7ca`. Until the next hard reset the brightness can only switch the panel fully on or off: with the counter standing still, a level is either above it or below it.

The display's TE interrupt also had the order problem of HF1: after a soft reset MicroPython's handler would clear its latch first, and a synchronized frame would wait for the 50 ms fallback. The shell and P08 do not use synchronized frames, but apps can.

**Change.** `zb_display_init()` starts the slice again and sets the boot level when it is called a second time, and `_zeniba_board.init()` calls it every time. The TE handler registers at the highest order priority, as the button handler does.

**Host test.** `experiment/board-services/test/display_tests.c` runs `src/display.c` against mocked registers: after a soft reset the next init must light the panel at the boot level, even if an app had switched it off, and a synchronized frame must start from the TE edge. It fails on the old code at the slice, the level and the priority.

**Hardware re-check.** The panel stays lit through the three soft runs of P08, and H3.11 reads the slice's enable bit after a soft reset.

## HF7 · The Wi-Fi join time is measured

**Defect.** Found in session 2. `Service._poll_link()` in `experiment/network-service/zeniba_net.py` set the link up and then computed `join_ms` from `link_since`, which setting the link had just restarted. The join time was therefore always 0 ms, or -1 ms when a millisecond passed inside that poll. P08's correlator requires a non-negative value (`run-metrics`), so the cold run passed 55 of 55 checks on the badge and then failed the correlation with 64 of 65.

**Change.** Compute `join_ms` before `_set_link(LINK_UP)`.

**Host test.** `test_join_time_is_measured` in `experiment/network-service/test/test_service.py`: a join that takes 2,340 ms must report 2,340, also when the clock ticks inside the poll. It reported 0 before.

**Hardware re-check.** The four P08 runs report a plausible `join_ms`, and the cold run reaches `CORRELATE PASS`.

## HF8 · An app without `on_event` survives its first event

**Defect.** Found in session 2. The dispatcher in `firmware/runtime/zeniba_runtime.c` loaded `on_event` with `mp_load_method()` for every event, so an instance that does not define it raised `AttributeError` and was stopped. The shell sends events no author asked for: `EV_NET` to every worker once Wi-Fi is up, `EV_BUTTONS` to the foreground at the first press and `EV_RESUMED` after HOME. The author guide listed `on_event` among the callbacks without saying that it is required, and the example worker in [ipc.md](ipc.md) has none. On the badge the bench worker `ipcsrv`, written after that example, stopped with `worker ipcsrv raised: AttributeError` as soon as the shell handed it the network facade, and its client's four requests ended with `PEER_GONE`.

**Change.** `on_event` is optional. `zl_call_event()` in `firmware/runtime/zeniba_loader.c` loads it with `mp_load_method_protected()` and drops the event when the app has none, also when the app's own `__getattr__` raises `AttributeError` for the name. `start()` stays required. The function sits in the loader because the host tests compile that file, which they cannot do with `zeniba_runtime.c`. The author guide says that the callback is optional.

**Host test.** `test_events` in `firmware/runtime/tests/unix/test_loader.py`: a package and a class instance without `on_event` accept an event, one with it gets the arguments unchanged, an app whose `__getattr__` refuses the name counts as having none, and an `AttributeError` raised inside a callback still reaches the dispatcher. It fails on the old call.

**Hardware re-check.** The bench worker `ipcsrv` without its `on_event` keeps answering after the Wi-Fi join.

## HF9 · Refusals by service name are counted

**Defect.** Found in session 2. It affects a statistic only. `ipc_request()` in `firmware/runtime/zeniba_ipc_py.c` returned `MISSING` for an unknown name straight after `zi_lookup()`, which counts nothing. Only a stale token reached `zi_reserve()`, where the refusal is counted. On the badge `_zeniba.stats()["ipc"]` showed 0 after several refusals, while [ipc.md](ipc.md) describes the field as the `MISSING` refusals.

**Change.** `request()` finds a name with the new `zi_target()`, which counts the refusal in the same critical section. `lookup()` still counts nothing: a `None` from it is an answer, not a refusal.

**Host test.** `host_ipc` and `test_ipc.py` check that a request to an unknown name raises the counter by one and a lookup does not.

**Hardware re-check.** The counter rises by the number of refused requests in H6.11.

## HF10 · Ten hours on the battery need less power

**Status.** Found in session 2. The original ten-hour target has since been retired. On 12 December 2026 the maintainer chose option 1 below, a lower backlight level, and left the other options open: Wi-Fi power saving by default, a brightness setting for the wearer, Wi-Fi off between updates, the clock rate, idle work and a deeper Sleep.

Session 3 measured 0.530 W over 611 s at level 128, about 103 mA at 5.12 V. The maintainer deferred the remaining power tests.

Option 1 is done in PR #44: the power extension (`experiment/refapps/zeniba_power.py`) sets `BACKLIGHT_ON` = 128 in `attach()`, and the blank-screen key, wake from Sleep and the step hook's safety net restore 128 instead of 230. The board's boot level, `BACKLIGHT_DEFAULT` 230 in `experiment/board-services/src/display.c`, stays for the board test and P08, so the panel is lit at 230 from the board's init until the extensions attach, before the shell's first frame. Recovery and USB disk mode attach no extension and stay at 230. Host tests in the refapps and candidate fixtures check the level on every path. Session 3 recorded awake power with the clock in front. The timed battery run (H9) is retired.

**Measured.** The candidate `6107cc7b…`, the clock in front, the worker fetching once a minute, the LiPo unplugged. An inline USB meter counted the energy over about six minutes per row. The worker's fetches succeeded in every Wi-Fi mode.

| Wi-Fi power mode | Backlight | Power | Current at 5.12 V |
| --- | --- | --- | --- |
| `PM_NONE`, as today | 230, the boot level | 0.78 W | 152 mA |
| `PM_PERFORMANCE` | 230 | 0.74 W | 144 mA |
| `PM_POWERSAVE` | 230 | 0.73 W | 142 mA |
| `PM_PERFORMANCE` | 128 | 0.48 W | 93 mA |
| `PM_PERFORMANCE` | 64 | 0.43 W | 85 mA |
| `PM_PERFORMANCE` | 0, dark | 0.39 W | 77 mA |
| Wi-Fi off | 230 | 0.62 W | 120 mA |

Three runs of one hour on the same image, with `PM_NONE`, confirm the first row and add the launcher's `Screen off` and `Sleep`. The first hour ran the shell as it boots. For the other two the same shell was started from the REPL, which called the functions behind the two rows:

| State | Power | Current |
| --- | --- | --- |
| Clock in front, backlight 230 | 0.78 W | 153 mA |
| Screen off, the worker fetching once a minute | 0.45 W | 87 mA |
| Sleep: both apps stopped, Wi-Fi off, panel dark | 0.26 W | 50 mA |

So Sleep would empty 850 usable mAh in 17 h with a linear regulator. Waking took 335 ms until the saved apps had started and 3.2 s until Wi-Fi was back.

The earlier battery estimate is preserved in [session 2](evidence/v1-hw-session-2.md). V1 has no battery target.

**Where it goes.** The backlight is the largest part: 0.34 W at the boot level and 0.08 W at 128. Wi-Fi takes 0.12 to 0.16 W. Power saving gains only 0.04 to 0.05 W of that, although `Port.join()` in `experiment/network-service/zeniba_net_device.py` switches it off for every user, with a comment that only P08's measurement needs that. The rest, 0.27 W with a dark panel and no Wi-Fi by subtraction, is the processor, the PSRAM and the board.

**Possible changes**, by effect:

1. A lower boot level for the backlight, or a brightness setting for the wearer. The project brief plans with 50% brightness, and the image has no such setting.
2. Wi-Fi off between the worker's updates.
3. Less work while idle on both cores, or a lower clock than 250 MHz.
4. Wi-Fi power saving in the shell, `PM_NONE` only in the benches.

The first and the fourth together reach about 93 mA at level 128. With a linear regulator that is about nine hours, so ten hours need at least one of the others as well.

**Hardware re-check.** The table above, then the timed run.

## HF11 · Wi-Fi comes back after an outage

**Status.** Found in session 2 (H7.06). Fixed in PR #43: from `lost` or `failed` the service goes back to `up` when the driver rejoins by itself, and otherwise joins again after 5, 15, 30 and then every 60 s ([network service](network-service.md#association)). [Session 3](evidence/v1-hw-session-3.md) passed H7.06 with 60 s and 3 min outages and an offline boot. P08 passed on both pre-HF15 images. Before the fix, after any loss of the access point the badge stayed offline until it restarted or the wearer used `Sleep` and woke it.

**Defect.** `Service._poll_link()` in `experiment/network-service/zeniba_net.py` went from `up` to `lost` when the link dropped, and from `joining` to `failed` when a join took over 30 s. It had no way out of either state, and nothing in the shell called `join()` again. Two runs on the candidate `b07fa13c…` with the bench's hotspot:

| Hotspot off for | What the radio did | What the service did |
| --- | --- | --- |
| 60 s | Joined again by itself 8 s after the hotspot was back: a DHCP lease, `WLAN.status()` 3, `isconnected()` true | Stayed `lost`. The worker's next three fetches, up to 186 s after the hotspot was back, ended with `ERR_LINK` before any DNS query |
| 81 s | Gave up, `WLAN.status()` -2, and did not join in the 160 s after the hotspot was back | Stayed `lost` |

So the CYW43 driver retries only for about a minute, and the service ignored it when it succeeded. The [launcher](launcher.md) showed `N:lost` throughout. Leaving the range of an access point for two minutes is ordinary use for a badge, and the host fixtures had only tested a link that system code joined again.

**Change.** In `_poll_link()`: `lost` or `failed` goes to `up` as soon as the port reports the link up. While the link is `lost` or `failed` and the service is configured and was not told to leave, `poll()` starts a new join after a pause that grows, for example 5, 15, 30 and then every 60 s, and starts over after a success. `leave()`, `Sleep` and a reconnect with other settings cancel the retry. Transfers keep their rule: each ends once with `ERR_LINK` and nothing is sent twice.

Two things need a decision in the change, because `join()` was written for the first join. It sets `joining`, where a new transfer waits for the link instead of ending at once with `ERR_LINK`. During a retry that is right, and the transfer's own deadline bounds the wait. And a join that times out calls `port.leave()`, which also stops the radio from joining again by itself. A retry should therefore leave only right before it joins again, not when it gives up.

**Host test.** In `experiment/network-service/test/test_service.py`: the port's link drops and returns by itself, and the next transfer completes. The link drops and the port stays down until `join()` is called again: the service calls it after the pause, not earlier, and not at all after `leave()`. A first join that fails is tried again.

**Hardware re-check.** H7.06 with the hotspot off for 60 s and for 3 minutes, and a boot with the hotspot off that is switched on later. P08 on both images, because `zeniba_net.py` is part of them.

## HF12 · Small things on the launcher's screens

**Status.** Found in session 2. Fixed in PR #42. Session 3 passed H4.02 (the settings format message), H5.07 (Files stays selected) and H8.04 (`Café` reads `Caf?`). None of them blocks a gate.

The fix lives in the shell. `Shell.text()` draws each character outside printable ASCII (0x20-0x7E) as one `?`, so every string the shell and its extensions draw is one cell per character and the launcher's 20-character slice and tag column line up. Apps that draw text themselves through `_zeniba_board.text`, such as `apps/clock`, are not covered by this mapping. After `Format settings volume` the launcher says `Boot apps and preferences erased. Apps kept.`; the private volume holds the boot selection and the device preferences. `scan()` finds the launcher's selected row again by its package folder name or its `add_row()` registration, and falls back to the row number when that row is gone. The launcher keeps its own row number while recovery uses the selection for its menu, so leaving recovery returns to the row the wearer left.

- A letter outside ASCII draws as one solid block per UTF-8 byte: `Café` reads `CAF■■`. The launcher asks the wearer to rename such a folder, so the name should be readable. One placeholder glyph per character would do.
- After `Format settings volume` the launcher says `Formatted. Copy apps over USB disk mode.`, although only the settings were erased and the apps are still there. `confirm_key()` in `zeniba_shell.py` uses the message of the app volume for both.
- After a delete in Files the launcher keeps its row number, but its list is one row shorter. The row below Files, `Screen off`, is then selected, and one more press of A turns the panel off.

## HF13 · The Home hook keeps its budget

**Status.** Found in session 2 (H5.05, H7.07). PR #40 removed the `gc.collect()` from `measure()`, and the procman fixture checks that a HOME press collects nothing and logs no slow-hook line. The hardware re-check failed in session 3: on the candidate `cc2897c4…` H5.05 still logged `home hook of zeniba_procman took 136 ms`. The collection was not the cost. Timed at the badge's REPL with the shell stopped, `gc.collect()` took 6 to 12 ms, while each of the three other calls in `measure()` took about 45 ms: `gc.mem_free()` 45.6 ms, `gc.mem_alloc()` 45.6 ms and `_zeniba.stats()` 46.4 ms. All three walk the whole allocation table of the 8 MB PSRAM heap (`gc_info()`; `zeniba_stats()` calls `sample_heap()` in `firmware/runtime/zeniba_runtime.c`). Together that is 137 ms. The same walk costs the shell time all along; see HF14. Fixed again in PR #59 together with HF14: `measure()` walks no heap and reads the runtime's last heap sample from one `stats()` call. Session 3 passed H5.05 without a slow-hook warning, H7.07 and H7.08.

**Defect.** A shell hook may take 20 ms (`HOOK_SLOW_MS` in `experiment/launcher/zeniba_shell.py`). U02's hook takes 139 to 151 ms at every HOME press on the badge, and the shell logs `home hook of zeniba_procman took 140 ms` each time. `measure()` in `experiment/procman/zeniba_procman.py` reads the heap for its console line and its record. Session 2 blamed the `gc.collect()` it started with; session 3 showed the cost is the heap walks: `gc.mem_free()`, `gc.mem_alloc()` and `_zeniba.stats()` each walk the allocation table of the 8 MB heap, about 46 ms a call, while the collection takes 6 to 12 ms. The hook's time is nearly half of the 305 ms from HOME to the launcher's frame. The scan of the 20 packages installed then takes another 111 ms.

**Change.** The hook walks no heap: no `gc.collect()`, `gc.mem_free()` or `gc.mem_alloc()`. It calls `_zeniba.stats()` once and takes `ipc` and the runtime's last heap sample from it: `alloc` is `heap_used` and `free` is `heap_total - heap_used`. That relies on HF14, after which `stats()` returns the last periodic sample, up to about 2 s old, with the new key `heap_used`, and walks nothing itself. The record's fields and the console line keep their format, so `procman_home` in `tools/hwbench/logparse.py` still reads it. Without the runtime there is no sample, and `free` and `alloc` are 0. [process-manager.md](process-manager.md) says the heap figures are that sample and include garbage. Collecting or walking after the launcher's first frame would only move the pause to the wearer's next press. H5.05 on the bench now fails on its own when the shell logs `hook of zeniba_procman took`.

**Host test.** The procman fixture charges the badge's costs to its virtual clock, every call counted: `gc.mem_free()` and `gc.mem_alloc()` 46 ms each, and `gc.collect()` 140 ms, about the whole hook in session 2 rather than the 6 to 12 ms a collection took. A HOME press makes none of these calls, reads `stats()` once and logs no slow-hook line, and the record holds the generation, the phase, the queued events, the IPC counters and the heap figures of that `stats()`. PR #40's test charged only `collect()`, so it passed while the hook still walked the heap twice. The launcher's fake `_zeniba.stats()` now also gives `heap_total`, `heap_used` and `heap_peak_used`.

**Hardware re-check.** H5.05 without the slow-hook line, and H7.07: about 165 ms instead of 305. H7.08 still shows bounded memory.

## HF14 · The runtime walks the heap every 50 ms

**Status.** Found in session 3 (H5.05) while tracing HF13. Fixed in PR #60. H5.05, H7.07 and P08 on both images passed. The awake comparison showed no power saving. The full H7.05 matrix was deferred.

**Defect.** `zeniba_run()` in `firmware/runtime/zeniba_runtime.c`, the dispatcher the shell calls as `z.run(TICK_MS)` in every step, calls `sample_heap()` whenever 50 ms have passed since the last sample (`HEAP_SAMPLE_US`). `sample_heap()` calls `gc_info()`, which walks the allocation table of the whole heap under the GC lock to update `heap_total` and `heap_peak_used`. On the badge the heap is 8 MB of PSRAM and one walk takes about 45 ms (timed at the badge's REPL in session 3: `gc.mem_free()` and `gc.mem_alloc()` 45.6 ms each, `_zeniba.stats()` 46.4 ms, while `gc.collect()` took 6 to 12 ms). By the code, then, core 0 spends about 45 ms of every 95 ms walking the table while the shell runs. A callback, a button press or a frame can wait up to 45 ms behind a walk, and the worker on core 1 cannot allocate while the walk holds the lock. [threaded-vm.md](threaded-vm.md) calls this hold brief, which was true on the host and is not on the badge. The busy core is also part of the 0.27 W that HF10 could not place.

**Change.** The sampling rule moved into [`zeniba_heapsample.h`](../firmware/runtime/zeniba_heapsample.h), which does not depend on MicroPython. `init()` still takes one sample, so `heap_peak_used` is set before `run()` first walks. `run()` walks at most once every 2 s (`ZH_SAMPLE_US`), counted from the start of the last walk, so core 0 spends about 2 % of its time walking instead of nearly half. `stats()` no longer walks: it returns the last sample, and it now also reports that sample's used bytes as `heap_used`, next to `heap_total` and `heap_peak_used`. HF13's Home hook can read those two keys instead of calling `gc.mem_free()` and `gc.mem_alloc()`. `heap_peak_used` now misses a peak that lasts less than 2 s, and the figures of `stats()` can be up to 2 s old. P08's own `sample_memory()` still calls `gc.mem_alloc()` at every loop step (`experiment/lifecycle/zeniba_p08.py`). That walk is P08's measurement, not the runtime's, and stays.

**Host test.** `host_heapsample`, part of the `runtime-host-abi` check, drives the shell's loop on a fake clock: `run(5)` again and again, a `stats()` every 100 ms and 45 ms of fake time per walk. Over 1 to 600 s, also across the wrap of the microsecond clock, the walks stay within one per 2 s plus the one at `init()`, and `stats()` never walks. The same loop with the previous rule walks more than ten times as often and fails. The P04 audit checks the linked image: only `zeniba_init` and `zeniba_run` branch to the walk, and `zeniba_stats` does not call `gc_info`.

**Hardware re-check.** H5.05 without the slow-hook line, H7.07, P08 on both images (the runtime is part of both), and H7.05's current.

## HF15 · Boot lines survive until the host opens the USB console

**Status.** Found in session 3 at H5.03. It failed in two runs, both cut at the same byte. Fixed in PR #61 and verified in [session 3](evidence/v1-hw-session-3.md): H5.03, H5.08, H5.12 and H6.13 on the rebuilt candidate.

**Defect.** After a reset the host reopens the USB serial port about 1.0 to 1.05 s after it closed, once the badge has enumerated again. By then the candidate has printed about 1,118 bytes up to `ZenibaOS: Wi-Fi join started`, and about 1,237 through the two `handed to` lines. MicroPython's `mp_usbd_cdc_tx_strn()` (`shared/tinyusb/mp_usbd_cdc.c`) keeps writing into the CDC TX FIFO while no host is connected and relies on tinyusb to overwrite the oldest data. That FIFO is `CFG_TUD_CDC_TX_BUFSIZE`, 256 bytes at full speed (`shared/tinyusb/tusb_config.h`). Once a write would bring the waiting data to twice that depth, tinyusb's overwritable write (`tusb_fifo.c`, the "double overflowed" case) moves the write index without the read index, and the host reads the data back out of order. At H5.03 the bench received `ZenibaOS: worker MinuZenibaOS: foreground clock launched as instance 1`, and the rest of the worker line was lost.

**Change.** P04's append to the board header (`experiment/tufty2350/default.nix`) defines `CFG_TUD_CDC_TX_BUFSIZE (2048)`. `tusb_config.h` sets its default under `#ifndef` and reaches the board header first, through `py/mpconfig.h` and `mpconfigport.h`. Every MicroPython image from P04 on, P05 and the candidate included, is built from P04's derivation and inherits the define. A change to the candidate alone would have broken the audits that compare each image with the one it extends. The FIFO lives in tinyusb's `_cdcd_itf` in `.bss`, so static SRAM grows by 1,792 bytes in each image. The P04 audit reports 492,096 bytes of static SRAM and the candidate audit reports 232,472 bytes. The whole boot log now fits before the host opens the port and comes back in order. The reference image, the stock MicroPython and the board test image are unchanged.

**Host test.** The P04 audit reads the linked ELF with `nm -S` and checks that `_cdcd_itf` is 1,792 bytes larger than the reference's 604, that is, carries a 2048-byte TX FIFO. The candidate audit checks that its `_cdcd_itf` is 2,396 bytes. On `main`'s P04 image the check fails (`reference 604 bytes, experiment 604, expected 2396`); with this change it passes. The audits that compare static SRAM with the previous image of the chain still pass, since each image and its base carry the same FIFO.

**Hardware re-check.** H5.03 receives every boot line in order after the reset, without a soft reset. H5.08, H5.12 and H6.13, which wait for boot lines after a reset or an eject, also pass on the rebuilt candidate.

## HF16 · An app and a worker can load at the same time

**Status.** Found on 23 December 2026 on a badge with the CTF image, which froze with a black screen when its foreground app and its worker loaded at boot. V1 has the same code. The fault was then reproduced with the V1 candidate in the emulator, and the fix was tested there. **No badge has run this build.**

**Defect.** The pinned MicroPython fork can build parse trees in one static arena, which the vendor's boot code lends: PicoVector's 80 KiB working buffer in SRAM. It takes one parse at a time, and each parse starts at its beginning. ZenibaOS compiles on both cores, so an app and a worker that load together overwrite each other's trees. With Citizen and the CTF app in the two boot slots, the candidate `e14e78a3…` did this in the emulator:

| PSRAM delay | Result |
| --- | --- |
| 0 | Both load. |
| 10 | Core 0 halts on an instruction it does not have, at `0xd0000008`. The worker never finishes loading. |
| 15 | Citizen fails to start with `NameError at line 714`, and the worker never finishes loading. |
| 20 | Core 1 runs at a wild address, `0xbcdf4fc6`. The worker never finishes loading. |

The emulator repeats a run exactly, so more runs at one delay add nothing. The delay is a setting of the model and not a measured timing of the badge's PSRAM. The reference apps `clock` and `minutely` booted at delays 0, 5, 10, 15, 20, 30, 40, 60 and 100: they are small, and that shows nothing about larger apps.

**Change.** [`hf16-parse-arena.patch`](../experiment/candidate/patches/hf16-parse-arena.patch) makes `mp_parse_set_arena()` do nothing. It is the arena's only writer, so neither the boot code nor `micropython.parse_arena(buffer)` can set one, and every parse tree comes from the GC heap. The candidate applies it, and the native images inherit it from the candidate. Before this, they carried their own copy (CTF30). Their UF2 files did not change.

**Image impact.** The candidate's digest changes from `e14e78a3…` to `3f8092fb…`. The UF2 has the same size. Firmware use falls by 112 bytes to 1,688,356 bytes and leaves 408,796 bytes free, 15,580 above the [floor](size-budget.md). Static SRAM falls by 120 bytes to 232,352 bytes. The compiler drops the arena paths of `mp_parse`, `parser_alloc`, `build_tuple_from_stack` and `mp_parse_gc_scan_arena`; the candidate audit names these functions and the 120 bytes.

**Cost.** Loading a file now takes its parse tree from the heap in PSRAM. On the 64-bit unix port the smallest heap that compiles a file grew from 141 to 195 KiB for Citizen's `main.py`, from 211 to 294 KiB for `ctf.py` and from 163 to 245 KiB for the CTF worker. These are not badge figures: pointers there are twice as wide. The badge's GC heap is 8 MB. How much slower an app loads on a badge has not been measured.

**Host tests.** The candidate audit requires the empty function and checks that the U01 image still has a body, so the check can fail. The emulator's check `tufty2350-sim-smoke-netnative` boots [both slots with a PSRAM delay of 20](../tools/sim/README.md#both-slots-on-the-native-image) on the native image, which inherits the patch. Until 25 December 2026 the check of the V1 candidate did that; the candidate `e14e78a3…` fails it.

**Hardware re-check.** On a badge with the [current build](v1-qualification.md#current-build): with Citizen and the CTF app on the drive and both in the boot slots, five cold boots each show the name card with no freeze and no failed app. Then the runs that the new digest has not had: [V1 bench procedure](v1-bench.md#what-to-repeat-for-hf16).

## Procedure and bench fixes already made

These came out of session 1 and are already on the `v1/hw-validation` branch:

| Fix | Where |
| --- | --- |
| `bench.sh record` leaves out mount points (`/rom`, `/system`) reported by `vfs.mount()` | `experiment/lifecycle/bench.sh`, test in `experiment/lifecycle/test/test_bench.py` |
| The P02 stock button check configures the pins as pulled-up inputs first | `docs/board-services.md` |
| The bench matches the board test's and the shell's console lines as printed, waits for the reset after an eject, and stops waiting when the badge prints a failure | `tools/hwbench/phases.py`, `tools/hwbench/hwbench.py` |

One procedure point stays open for the next session:

- P08's `replace` press must follow the PRESS A screen at once. A press after the fixture's 20 s pause fails `replace-server-paused-across-input` on a good run. The operator should watch the screen, not wait for a relayed prompt.

The documented minimum for the board test's `frame_us_min` was wrong, not the frame timing. Both sessions measured just below 7,400 µs: 7,386 and 7,389. A frame is 153,600 bytes, each takes 2 cycles of a 250 MHz / 6 clock, and that is 7,372.8 µs. The 7,400 was this figure rounded up. [board-services.md](board-services.md) now asks for at least 7,372.

## After the fixes

The fixes change the candidate's UF2 digest. Before the next bench session:

1. Rebuild, record the new digests in `docs/v1-qualification.md`, `docs/v1-bench.md` and `IMAGES` in `tools/hwbench/phases.py`, and run `nix flake check`. Done on 10 and 11 December 2026: the candidate with HF1 to HF4 had UF2 sha256 `ebd3ddc0…e2dfb`, with HF5 to HF7 it was `6107cc7b…57667`, and with HF8 and HF9 it is `b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526`.
2. Repeat on the badge: H0.01, the REPL tap test, H3 (all four P08 runs), H4.01, H5.03 and H5.04, then continue with H6 to H8.
