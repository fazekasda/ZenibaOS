# Hardware bench session session-1

| Item | Value |
| --- | --- |
| Created | 2026-12-10T12:02:28Z |
| Repository commit | 9d47e1e88fe42ede42d8e39bd6ab9328e0f19dca |
| Board | serial_path=/dev/serial/by-id/usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_49a88fae7ca2f00b-if00, stock_gc_free=8160288, stock_machine=Pimoroni Tufty 2350 with RP2350, stock_uname=['rp2', 'rp2', '1.29.0', 'bw-1.29.0-gc,   on 2026-09-23 (GNU 13.3.1 MinSizeRel)', 'Pimoroni Tufty 2350 with RP2350'], usb_serial=49a88fae7ca2f00b |
| Images | boardtest c9858f2f07999ed731990ce5abb443db5ef5d671de595d7039faa5d9fdd91e91<br>candidate 608c9f1802d48602e79f89ded791aae4b9502dd3b17959ffbc1af4cc957ab138<br>p08 1a85531d21455f3eaaac845a2d8d22a38a8716f6c060b94013aad91ca59acf66<br>stock f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc<br>stock-fs b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b |

## Summary

51 steps recorded: 44 passed, 2 failed, 5 skipped, 0 informational.

## H0

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H0.01 | Build the images and check their digests | PASS |  |  |
| H0.02 | Build the image audits and keep their reports | PASS |  |  |
| H0.03 | Run the host test checks | PASS |  |  |
| H0.04 | Fixture certificates for zeniba-fixture.test and the manifest | PASS |  |  |
| H0.05 | The trust anchor for https://example.com/ | PASS |  | U01 TLS with /system/ca.der |
| H0.06 | Wi-Fi file and P08 provisioning in BENCH | PASS |  |  |
| H0.07 | 2.4 GHz hotspot with the fixture name in its DNS | PASS |  |  |
| H0.08 | Fixture serving the good variant on the hotspot | PASS |  |  |

`H0.01` data:
```json
{
  "images": {
    "boardtest": "c9858f2f07999ed731990ce5abb443db5ef5d671de595d7039faa5d9fdd91e91",
    "candidate": "608c9f1802d48602e79f89ded791aae4b9502dd3b17959ffbc1af4cc957ab138",
    "p08": "1a85531d21455f3eaaac845a2d8d22a38a8716f6c060b94013aad91ca59acf66",
    "stock": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
    "stock-fs": "b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b"
  }
}
```

`H0.02` data:
```json
{
  "audits": {
    "boardtest/uf2-layout.txt": "1226743b252bb80f80fa6dc7bf153d41e17f325e8c7c386f6ad1f5b2a691e1ee",
    "candidate/apps.txt": "db61919cd41465d86c60cba4d191e38ca9b6eedbab8ae8fa4cdd0422b5419dea",
    "candidate/memory.txt": "e1a6333d9bd69844f0f2f1d17e525a393d09efd9ae5d0669a96ad6159c6ae821",
    "p08/memory.txt": "25c7eb67ca26cc99d5d8ba1f86e3deaeae9f8bf6f751c447d3243e4a9efef639",
    "p08/uf2-layout.txt": "63b299bd03fe695da89bfa3bb9cf26c75ca8dc533b7c891efeffc966e4246b8f"
  }
}
```

`H0.03` data:
```json
{
  "host_checks": [
    "candidate-host-tests",
    "lifecycle-tests",
    "paced-fixture",
    "hwbench"
  ]
}
```

`H0.04` data:
```json
{
  "fixture_ca_sha256": "3958aedde4fac1c7f401d97fa582dab88d2aa4902d5a115162ef150b7cf2c6ca",
  "manifest_sha256": "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
}
```

`H0.05` data:
```json
{
  "example_root": "subject=C=US, O=SSL Corporation, CN=SSL.com TLS ECC Root CA 2022 notAfter=Aug 19 16:33:47 2046 GMT",
  "example_root_bytes": 574,
  "example_root_sha256": "c32ffd9f46f936d16c3673990959434b9ad60aafbb9e7cf33654f144cc1ba143"
}
```

`H0.06` data:
```json
{
  "provisioning": "wifi.json, zeniba-net.json in BENCH",
  "wifi_json_bytes": 121
}
```

`H0.07` data:
```json
{
  "addr": "10.42.0.1",
  "example_dns": [
    "172.66.147.243",
    "104.20.23.154"
  ],
  "fixture_dns": [
    "10.42.0.1"
  ],
  "hotspot": "zeniba-bench"
}
```

`H0.08` data:
```json
{
  "host_fetch": "}"
}
```

## H1

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H1.01 | Badge on stock firmware with a REPL | PASS | Plugged in through the inline USB meter; stock BadgeOS launcher on screen (maintainer) |  |
| H1.02 | Identify the board | PASS |  |  |
| H1.03 | Stock disk mode | PASS | Stock disk-mode screen after a double tap of RESET (maintainer) |  |
| H1.04 | Back up the TUFTY drive | PASS |  |  |
| H1.05 | Back to the stock launcher | PASS | Badge restarted into the stock BadgeOS launcher after the eject (camera h1-05-check) |  |
| H1.06 | Back up the LittleFS root (bench record) | PASS |  |  |
| H1.07 | Set both clocks to UTC and check them | PASS |  | P02 RTC |
| H1.08 | Stock Wi-Fi: scan and join the hotspot | PASS |  | P02 Wi-Fi |
| H1.09 | Stock button read | PASS | Pins configured as inputs with pull-ups (unconfigured Pin.board objects read 1 throughout, see first attempts). A low 2.19 s with BUTTON_INT low, B low 0.23 s with BUTTON_INT low, HOME low 0.21 s with BUTTON_INT high; all others stayed high. | P02 buttons |

- `H1.01` checks: `ok operator: Plugged in through the inline USB meter; stock BadgeOS launcher on screen (maintainer)`
- `H1.03` checks: `ok operator: Stock disk-mode screen after a double tap of RESET (maintainer)`
- `H1.05` checks: `ok operator: Badge restarted into the stock BadgeOS launcher after the eject (camera h1-05-check)`

`H1.02` data:
```json
{
  "serial_path": "/dev/serial/by-id/usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_49a88fae7ca2f00b-if00",
  "stock_gc_free": 8160288,
  "stock_machine": "Pimoroni Tufty 2350 with RP2350",
  "stock_uname": [
    "rp2",
    "rp2",
    "1.29.0",
    "bw-1.29.0-gc,   on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
    "Pimoroni Tufty 2350 with RP2350"
  ],
  "usb_serial": "49a88fae7ca2f00b"
}
```

`H1.04` data:
```json
{
  "files": 193,
  "listing": "h1-tufty-drive-listing-2.txt"
}
```

`H1.06` data:
```json
{
  "bench": "bench: recorded 3 root entries; nothing on the badge changed",
  "littlefs_root_entries": 3
}
```

`H1.07` data:
```json
{
  "rtc_ok": "RTC_OK machine.RTC=2026-12-10T12:44:36Z PCF85063A=2026-12-10T12:44:36Z",
  "rtc_state": "{\n  \"machine_rtc\": \"2026-12-10T12:44:36Z\",\n  \"pcf85063a\": \"2026-12-10T12:44:36Z\",\n  \"skew_s\": 0,\n  \"os_flag\": 0,\n  \"control_1\": 0,\n  \"machine_rtc_offset_s\": 1.5,\n  \"pcf85063a_offset_s\": 1.5,\n  \"stopped\": false,\n  \"trusted\": true\n}"
}
```

`H1.08` data:
```json
{
  "badge_ip": "10.42.0.153",
  "join_ms": 7937,
  "scan_networks": 9
}
```

`H1.09` data:
```json
{
  "a_low_ms": "2189",
  "b_low_ms": "232",
  "home_low_ms": "212"
}
```

## H2

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H2.01 | Flash the board test image | PASS | Flashed through machine.bootloader() in 1.4 s, UF2 sha256 c9858f2f...e91. The earlier FAIL only missed the boot report: the board test enumerates as usb-Raspberry_Pi_Pico_49A88FAE7CA2F00B (upper-case serial), which the mux glob did not match. Its report checks moved to H2.02. |  |
| H2.02 | Board test report (diag, psram) | PASS |  | P02 PSRAM, P02 clock, P02 claims |
| H2.03 | Set the board test clock | PASS |  | P02 RTC set |
| H2.04 | Screen, doubling and RTC drawn | PASS | Camera: ZENIBA BOARD TEST, 2026-12-10, time advancing 14:48:28 -> 14:48:32 in 4 s, RTC OK, boxes H A B C U D, frame counter rising. Maintainer up close: square doubled pixels, white on black, no tearing. | P02 display, P02 RTC drawn |
| H2.05 | Buttons during transfers | PASS | Re-recorded: the FAIL came from the bench's regex, which expected during_transfer=1 right after context=streaming; the board prints other fields between them. 203 [event] lines show context=streaming with during_transfer=1 and dma_busy or dma_chunks set. 244 presses, lost_taps=0, latency_us_max=2431, presses_streaming=98, te_timeouts=0. frame_us_min=7386 is 14 us under the documented 7,400. | P02 buttons during transfer, P02 latency, P02 frame timing, P02 TE, P02 memory |
| H2.06 | Button-to-pixel on the board test | SKIP | Button-to-pixel is a U05 gate on the candidate; measured in H7.01. | U05 button-to-pixel |

- `H2.02` checks: `ok psram: [psram] available=1 size=8388608 qmi_m0_timing=0x60007203 qmi_m1_timing=0x603e4302`; `ok psram test: [psram-test] offset=0x000000 length=8388608 errors=0 first_error=0x000000 write_us=187299 read_us=238749 write_kib_s=43737 read_kib_s=34312`; `ok clock: [clock] sys_hz=250000000 peri_hz=250000000 vreg_mv=1200 chip_rev=3 core=0 now_us=121931076`; `ok claims: [claims] dma=0x0001 pio0_sm=0x0 pio1_sm=0x1 pio2_sm=0x0 pio_gpio_base=0,16,0 irq_dma0=0 irq_dma1=1 irq_bank0=1`; `ok display hw: [display-hw] pio=1 sm=0 offset=30 gpio_base=16 clkdiv_x256=1536 dma=0 dma_irq=1 irq_core=0 te_gpio=21 te_irq=IO_IRQ_BANK0 backlight_pwm_slice=5 sys_hz_at_init=250000000`
- `H2.03` checks: `ok rtc set: [console] rtc set status=ok`
- `H2.04` checks: `ok operator: Camera: ZENIBA BOARD TEST, 2026-12-10, time advancing 14:48:28 -> 14:48:32 in 4 s, RTC OK, boxes H A B C U D, frame counter rising. Maintainer up close: square doubled pixels, white on black, no tearing.`

`H2.01` data:
```json
{
  "sha256": "c9858f2f07999ed731990ce5abb443db5ef5d671de595d7039faa5d9fdd91e91"
}
```

`H2.05` data:
```json
{
  "during_transfer_events": "203",
  "frame_us_min": "7386",
  "latency_us_max": "2431",
  "presses": "244"
}
```

## H3

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H3.00 | Back to stock firmware for bench install | PASS |  |  |
| H3.01 | Install the P08 provisioning on stock firmware (bench install) | PASS |  |  |
| H3.02 | Fixture serving with its own log for P08 | PASS |  |  |
| H3.03 | Flash the P08 image | PASS |  |  |
| H3.04 | Soft run 1 | FAIL | RESULT FAIL 52/55: home-taken, home-latched-during-callback, home-preempts-queue. Maintainer pressed HOME while the clock was frozen; the input service never saw it (BOARD presses=1, resyncs=2, lost_taps=0). Cause shown at the REPL: a 289 ms tap of A, visible on the SIO pin level during a busy loop, produced no event and no counter change. MicroPython's shared IO_IRQ_BANK0 handler (ports/rp2/machine_pin.c gpio_irq, order 0x80) acknowledges every pin's latches; the board-services raw handler shares order 0x80, so button edges are only seen by polls. Every replace, raise, owned and badboot check passed. | P08 replace, P08 controls |
| H3.05 | Soft run 2 | SKIP | Deferred by the maintainer until the button IRQ latch fix: on this image every run fails the home checks the same way as run 1 (H3.04). |  |
| H3.06 | Soft run 3 | SKIP | Deferred by the maintainer until the button IRQ latch fix: on this image every run fails the home checks the same way as run 1 (H3.04). |  |
| H3.07 | Cold run | SKIP | Deferred by the maintainer until the button IRQ latch fix: on this image every run fails the home checks the same way as run 1 (H3.04). | P08 memory cold run |
| H3.08 | Correlate the four runs | SKIP | Deferred by the maintainer until the button IRQ latch fix: on this image every run fails the home checks the same way as run 1 (H3.04). | P08 one timeline, P08 radio gaps, P08 memory |
| H3.09 | Back to stock and restore the LittleFS (bench restore) | PASS |  |  |

- `H3.04` checks: `MISS operator: RESULT FAIL 52/55: home-taken, home-latched-during-callback, home-preempts-queue. Maintainer pressed HOME while the clock was frozen; the input service never saw it (BOARD presses=1, resyncs=2, lost_taps=0). Cause shown at the REPL: a 289 ms tap of A, visible on the SIO pin level during a busy loop, produced no event and no counter change. MicroPython's shared IO_IRQ_BANK0 handler (ports/rp2/machine_pin.c gpio_irq, order 0x80) acknowledges every pin's latches; the board-services raw handler shares order 0x80, so button edges are only seen by polls. Every replace, raise, owned and badboot check passed.`; `MISS result: not seen: /P08 .* RESULT PASS/`; `ok end: P08   87493 ms END run=p8b7e550f7`; `MISS failure line: P08   87492 ms RESULT FAIL 52/55 checks passed failed: home-taken home-latched-during-callback home-preempts-queue`

`H3.00` data:
```json
{
  "entered_boot_rom": "already in the boot ROM",
  "flash_s": 29.3,
  "image": "stock",
  "operator": "HOME held, RESET tapped (maintainer); screen dark",
  "sha256": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
  "uf2": "tufty2350-reference.uf2"
}
```

`H3.01` data:
```json
{
  "bench": "bench: installed zeniba-net.json zeniba-ca.der"
}
```

`H3.03` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 24.7,
  "image": "p08",
  "sha256": "1a85531d21455f3eaaac845a2d8d22a38a8716f6c060b94013aad91ca59acf66",
  "uf2": "zenibaos-p08-lifecycle.uf2"
}
```

`H3.04` data:
```json
{
  "capture": "p08-run1.log",
  "lines": 302
}
```

`H3.09` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 29.4,
  "image": "stock",
  "restore": "verified",
  "sha256": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
  "uf2": "tufty2350-reference.uf2"
}
```

## H4

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H4.01 | Flash the candidate | PASS | Flashed through machine.bootloader(); the candidate enumerates as usb-Pimoroni_Pimoroni_Tufty_2350__ZenibaOS_V1_candida_49a88fae7ca2f00b. The mux reopened mid-boot, so the S02 recovery paragraph was not captured; the shell logged the extensions attached, 'boot selection foreground=None worker=None (default, private volume not mounted)', 'Wi-Fi settings absent', 'launcher: 17 packages (scanned)'. Panel: launcher with 'NO DEFAULT APP IS CHOSEN YET.' and the 17 stock apps marked unusable. FINDING: the launcher font (clockface.c) has only space - : . / = 0-9 A-Z, so the ! tag, underscores in stock app names and parentheses draw as solid blocks. | U01 frozen shell on rp2, S02 boot mount on stock LittleFS |
| H4.02 | Format settings volume from recovery | PASS | The format ran from the recovery menu: the console printed the format_private warning, the launcher reopened, and recovery then showed 'PRIVATE VOLUME (/): FORMATTED' with 'FORMAT_PRIVATE: FORMATTED'. Once the volume mounted, the 'Format settings volume' item was gone (designed), which the maintainer reported as 'no such option'. The bench should tell the operator the item disappears. | S03 format private, U01 confirmation |
| H4.03 | Recovery gesture: C held at reset | PASS | C held through RESET: recovery screen saying C was held at start (maintainer). | U01 GPIO 10 at reset, U01 recovery |
| H4.04 | Double-tap RESET into USB disk mode | PASS | Double tap of RESET: USB DISK MODE screen (maintainer). | S05 double-tap, S05 eject status, S05 desktop mount |
| H4.05 | HOME + RESET still reaches the boot ROM | PASS | HOME held through RESET: dark screen (maintainer). | S05 BOOTSEL |

- `H4.02` checks: `ok operator: The format ran from the recovery menu: the console printed the format_private warning, the launcher reopened, and recovery then showed 'PRIVATE VOLUME (/): FORMATTED' with 'FORMAT_PRIVATE: FORMATTED'. Once the volume mounted, the 'Format settings volume' item was gone (designed), which the maintainer reported as 'no such option'. The bench should tell the operator the item disappears.`
- `H4.03` checks: `ok operator: C held through RESET: recovery screen saying C was held at start (maintainer).`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H4.04` checks: `ok operator: Double tap of RESET: USB DISK MODE screen (maintainer).`
- `H4.05` checks: `ok operator: HOME held through RESET: dark screen (maintainer).`

`H4.02` data:
```json
{
  "private_state": "('formatted', 'format_private')",
  "root": "['rom', 'system']"
}
```

`H4.04` data:
```json
{
  "files_checked": 193,
  "size_bytes": 12582912
}
```

`H4.05` data:
```json
{
  "boot_rom_drive": "/dev/sdb1"
}
```

## H5

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H5.01 | Install clock and minutely over USB, eject | PASS |  | U04 real USB copy, S05 copy and eject, U01 disk screen |
| H5.02 | Boot apps: clock and minutely | PASS | Boot apps: FG clock, WK minutely, Save confirmed on screen (maintainer). | U03 boot selectors |
| H5.03 | Reset: the defaults start | PASS | Reset through the REPL. Boot log in order: boot selection foreground='clock' worker='minutely' (saved); Wi-Fi settings ok; worker Minutely spawned as instance 1; foreground clock launched as instance 1; Wi-Fi join started (0.89 s later); netapi: zeniba_net handed to worker 1. The earlier FAIL was the bench regex expecting 'minutely' in lower case; the shell logs the app.json label 'Minutely'. | U01 boot order, U01 join after foreground, S06 boot reader |
| H5.04 | The clock draws the time; the worker fetches | FAIL | Clock draws the right UTC time (15:31:33, THU 2026-12-10, 0 s off the host). The worker never fetched: 4 starts one minute apart (STARTS 1978, 65942, 125943, 190942 ms, so the limiter works), every one ending status 1 = ERR_CLOCK with 0 bytes, and no DNS query from the badge. REPL: machine.RTC (the always-on timer that TLS reads) = 2021-01-01 00:03:55, PCF85063A = 2026-12-10 15:34:33 status 0. FINDING: the candidate never copies the PCF85063A into the always-on timer after a hard reset, and _zeniba_board.rtc_set() (Set clock, U03) writes only the PCF85063A, so HTTPS fails after every hard reset. | U04 HTTPS with ca.der, U03 RTC |
| H5.05 | HOME opens the launcher with the clock held | PASS | One HOME press opened the launcher (maintainer); camera photo attached. | U02 Home, U02 Home hook |
| H5.06 | Processes stops the worker | PASS | Processes listed FG clock held and WK minutely; B on the worker slot stopped it ('ZenibaOS: worker Minutely stopped'); slot free, clock still held, no error screen (maintainer). The earlier FAIL was the bench regex, which expected the delete path's 'stopping ... minutely' wording. | U02 Processes, U02 stop times |
| H5.07 | Files deletes the minutely package | PASS | Files: apps, minutely, B asked first; after the confirm the launcher said Deleted minutely (maintainer). | U03 delete, U03 real-size delete |
| H5.08 | Reset: the clock alone | PASS |  | U03 selection survives reset |
| H5.09 | Break the clock with a half copy | PASS |  |  |
| H5.10 | The broken clock returns to the launcher | PASS | Camera: launcher 'ZENIBAOS W:- N:UP' with 'CLOCK FAILED TO START: ATTRIBUTEERROR' in yellow; console 'foreground clock failed to start: AttributeError'. The USB disk mode and Storage and recovery rows are below the five visible rows, so the photo does not show them. | U01 broken foreground |
| H5.11 | C held at start: nothing starts | PASS | C held through RESET with the broken clock saved: recovery screen (maintainer). | U01 recovery with broken app |
| H5.12 | Repair the clock over USB | PASS |  | U05 repair, S05 repair |
| H5.13 | The repaired clock is the default | PASS | Camera: the repaired clock boots as the default and draws 15:52:10 THU 2026-12-10 (UTC, matches the host). Repaired main.py sha256 a378fa3d...5070, the digest pinned in v1-qualification.md. | U05 integrated workflow |

- `H5.01` checks: `ok two packages: ZenibaOS: launcher: 18 packages (scanned)`
- `H5.02` checks: `ok operator: Boot apps: FG clock, WK minutely, Save confirmed on screen (maintainer).`; `ok saved pair: ZenibaOS: boot apps saved foreground='clock' worker='minutely'`
- `H5.04` checks: `MISS operator: Clock draws the right UTC time (15:31:33, THU 2026-12-10, 0 s off the host). The worker never fetched: 4 starts one minute apart (STARTS 1978, 65942, 125943, 190942 ms, so the limiter works), every one ending status 1 = ERR_CLOCK with 0 bytes, and no DNS query from the badge. REPL: machine.RTC (the always-on timer that TLS reads) = 2021-01-01 00:03:55, PCF85063A = 2026-12-10 15:34:33 status 0. FINDING: the candidate never copies the PCF85063A into the always-on timer after a hard reset, and _zeniba_board.rtc_set() (Set clock, U03) writes only the PCF85063A, so HTTPS fails after every hard reset.`; `MISS host check: no DNS query for example.com from the badge since the step began`
- `H5.05` checks: `ok operator: One HOME press opened the launcher (maintainer); camera photo attached.`; `ok home hook: ZenibaOS: procman: Home gen=1 queued=0 free=8187552 alloc=71520`
- `H5.07` checks: `ok operator: Files: apps, minutely, B asked first; after the confirm the launcher said Deleted minutely (maintainer).`
- `H5.08` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker=None (saved)`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`
- `H5.09` checks: `ok failure: ZenibaOS: foreground clock launched as instance 1`
- `H5.10` checks: `ok operator: Camera: launcher 'ZENIBAOS W:- N:UP' with 'CLOCK FAILED TO START: ATTRIBUTEERROR' in yellow; console 'foreground clock failed to start: AttributeError'. The USB disk mode and Storage and recovery rows are below the five visible rows, so the photo does not show them.`
- `H5.11` checks: `ok operator: C held through RESET with the broken clock saved: recovery screen (maintainer).`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H5.12` checks: `ok clock back: ZenibaOS: foreground clock launched as instance 1`
- `H5.13` checks: `ok operator: Camera: the repaired clock boots as the default and draws 15:52:10 THU 2026-12-10 (UTC, matches the host). Repaired main.py sha256 a378fa3d...5070, the digest pinned in v1-qualification.md.`

`H5.01` data:
```json
{
  "copied": [
    "apps/clock/main.py",
    "apps/minutely/app.json",
    "apps/minutely/worker.py",
    "ca.der",
    "wifi.json"
  ],
  "removed_stock": [
    "clock (1 files)",
    "minutely (2 files)"
  ],
  "verified_on_badge": 4
}
```

`H5.04` data:
```json
{
  "clock_offset_s": "0",
  "worker_starts_ms": "1978,65942,125943,190942",
  "worker_status": "1"
}
```

`H5.09` data:
```json
{
  "of": 978,
  "truncated_bytes": 489
}
```

`H5.12` data:
```json
{
  "clock_sha256": "a378fa3dd43935f4b81d04ac3ba978a7e07672d5dd936b667e566d3743095970"
}
```

## Attachments

- `H1-01.jpg` (985a0346aa14df44585b0a69860001cc5c44938548e1ac42c98b31b9e1078422, 77055 bytes) - H1.01
- `h1-09-button-log.txt` (89d720f2c9fd58b6d14683bf4e8fa28ca3db11080b348b16956effa8731e81ed, 349 bytes) - H1.09
- `h2-04-a-1.jpg` (548d9f782573736bf77d309e78d468a9a8f3d885e4d45d8870e1fc631b1f089f, 80033 bytes) - H2.04
- `h2-04-b-1.jpg` (1a87879c7a088c60cd74a7d4547b755d26d3d35bdb98da786cebbfe7d184b40b, 79325 bytes) - H2.04
- `H2-04.jpg` (564befb249cd3c7be0023cf48ce67ea31f9e6d405b4ef3167c47c0f8d48039d7, 79279 bytes) - H2.04
- `h2-05-console.txt` (8f858d9538b073ad1c7ad86c4a833c57610d385b1b6fb4c85ebffa2f5061d7c5, 178611 bytes) - H2.05
- `h3-irq-latch-test-1.txt` (d3326651ab75e308bc5319e4de54c3db155598410e145957417241bf3a8d434c, 148 bytes) - H3.04
- `h4-01-after-flash-1.jpg` (a489e655d03dc2768197b18de492c070bb92c9469bfb867bc785bea04560609b, 76280 bytes) - H4.01
- `h4-02-recovery-1.jpg` (c68fb2b0f9ddc24e0d445d7c07dfc36e9615464adee90d69642c63a1af36b83f, 81569 bytes) - H4.02
- `H4-02.jpg` (f5d99409f3d9585ab3a2c917c32c5843b8b8c800917d018b7e23ee15080bb008, 74010 bytes) - H4.02
- `H4-03.jpg` (9db39bcb1f0d9279730abae32ad19fe49256e1b8a4af207fc4fce6d9aacddfd4, 39939 bytes) - H4.03
- `H4-04.jpg` (d38141e33e59c6cf11af2b0e181200de7153449515c3a634dec29b31d342d952, 55732 bytes) - H4.04
- `H5-02.jpg` (8928562635903189c4d5889bbb31e2715c7b40b6555b25ccfa790330dea2b9c2, 55774 bytes) - H5.02
- `h5-04-clock-a-1.jpg` (5376ac0067140971279e4b237f8360bffb9cd71332024796b14f505c2daea0e9, 69285 bytes) - H5.04
- `H5-04.jpg` (6c02bb9820bb12a9027d4397e9e06fc1e3d01ca56c76e3936402552420c82baf, 65974 bytes) - H5.04
- `H5-05.jpg` (db51db6627453197949ab81c074cdb8b87055ae6880424078a6966fab32e3597, 55756 bytes) - H5.05
- `H5-06-1.jpg` (9dff72a64220ecd4943b457de610cb709fad76a942270d5de6c3ceb171c22e7d, 40130 bytes) - H5.06
- `H5-07.jpg` (8cd48f70481c2aa90e4f51940014db1b6ddab05bd24008de3e1b5b95ff74457f, 39992 bytes) - H5.07
- `h5-10-broken-clock-b-1.jpg` (179d26c40f7d31430791b799a8bf4cdedf999d09aee894a6508c239d2f31f2eb, 77045 bytes) - H5.10
- `H5-10.jpg` (20c11bab78ff9173c2ed5a7fd1cb5434bbe1e4189f7f59aa8ca7f7d5eac4f05f, 77334 bytes) - H5.10
- `H5-11.jpg` (4363dd0e70c86dfe6bd99404be530e7f8442117a6e24f8567dd0d3cd6eea7159, 56227 bytes) - H5.11
- `H5-13.jpg` (14be304f94764acf2fabfe2b1c88454c5c5a485c118abe397fae1d0b4ea58f8f, 61333 bytes) - H5.13
