# Hardware bench session session-2

| Item | Value |
| --- | --- |
| Created | 2026-12-10T22:28:45Z |
| Repository commit | e81310fa2daf2cb0f7eb0d266f4a48454b9523bd |
| Board | usb_serial=49a88fae7ca2f00b |
| Images | boardtest cb83890442892f1b5bdae520a299b2efc23512794b267f5210a06b024d05c807<br>candidate b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526<br>p08 e7004cc1033337e6ad71cd5f873798105cfb1df402c50fba5062f17a58a7df37<br>stock f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc<br>stock-fs b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b |

## Summary

75 steps recorded: 73 passed, 1 failed, 1 skipped, 0 informational.

## H0

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H0.01 | Build the images and check their digests | PASS (earlier: PASS) |  |  |
| H0.02 | Build the image audits and keep their reports | PASS (earlier: FAIL, FAIL, PASS) |  |  |
| H0.03 | Run the host test checks | PASS |  |  |
| H0.04 | Fixture certificates for zeniba-fixture.test and the manifest | PASS (earlier: PASS) |  |  |
| H0.05 | The trust anchor for https://example.com/ | PASS (earlier: PASS) |  | U01 TLS with /system/ca.der |
| H0.06 | Wi-Fi file and P08 provisioning in BENCH | PASS (earlier: PASS) |  |  |
| H0.07 | 2.4 GHz hotspot with the fixture name in its DNS | PASS (earlier: PASS) |  |  |
| H0.08 | Fixture serving the good variant on the hotspot | PASS (earlier: PASS) |  |  |

Earlier attempts:

- `H0.01` attempt 1, PASS: no note
- `H0.02` attempt 1, FAIL: nix exited 1:<br>this derivation will be built:<br>  /nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv<br>building '/nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv'...<br>error: Cannot build '/nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv'.<br>       Reason: builder failed with exit code 1.<br>       Output paths:<br>         /nix/store/7vyran2vvrd35hn7365qh7anmgm3rqkr-check-tufty2350-boardtest<br>       Last 1 log lines:<br>       > board-services audit failed: missing symbols: ['gpio_add_raw_irq_handler_masked']<br>       For full logs, run:<br>         nix log /nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv
- `H0.02` attempt 2, FAIL: nix exited 1:<br>this derivation will be built:<br>  /nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv<br>building '/nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv'...<br>error: Cannot build '/nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv'.<br>       Reason: builder failed with exit code 1.<br>       Output paths:<br>         /nix/store/7vyran2vvrd35hn7365qh7anmgm3rqkr-check-tufty2350-boardtest<br>       Last 1 log lines:<br>       > board-services audit failed: missing symbols: ['gpio_add_raw_irq_handler_masked']<br>       For full logs, run:<br>         nix log /nix/store/gzblmbczp8c6adwry6p70z3p0vjgmifa-check-tufty2350-boardtest.drv
- `H0.02` attempt 3, PASS: no note
- `H0.04` attempt 1, PASS: no note
- `H0.05` attempt 1, PASS: no note
- `H0.06` attempt 1, PASS: no note
- `H0.07` attempt 1, PASS: no note
- `H0.08` attempt 1, PASS: no note

`H0.01` data:
```json
{
  "images": {
    "boardtest": "cb83890442892f1b5bdae520a299b2efc23512794b267f5210a06b024d05c807",
    "candidate": "b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526",
    "p08": "e7004cc1033337e6ad71cd5f873798105cfb1df402c50fba5062f17a58a7df37",
    "stock": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
    "stock-fs": "b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b"
  }
}
```

`H0.02` data:
```json
{
  "audits": {
    "boardtest/uf2-layout.txt": "91cc35f04c3b2e3ace33df99d74650788e8b2d603cd0d8e82268299d0f7651f0",
    "candidate/apps.txt": "db61919cd41465d86c60cba4d191e38ca9b6eedbab8ae8fa4cdd0422b5419dea",
    "candidate/memory.txt": "31ba0c8eda5a7dad2ecacbd99100fb46a75b030439d24f734eec3902c69f8b8a",
    "p08/memory.txt": "0cd2090bcdf322151f74c0a0d0aac451b728cc816cf8c37d96b61f3568d81518",
    "p08/uf2-layout.txt": "9be71b6216355e1c3e1913cc97388d880a532479075ecfa0e573d4b8bf228216"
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

## H2

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H2.01 | Flash the board test image | PASS |  |  |
| H2.02 | Board test report (diag, psram) | PASS |  | P02 PSRAM, P02 clock, P02 claims |
| H2.03 | Set the board test clock | PASS |  | P02 RTC set |
| H2.04 | Screen, doubling and RTC drawn | PASS | Camera: ZENIBA BOARD TEST, 2026-12-10, time advancing (22:29:08 UTC, matches the host), RTC OK in white, boxes H A B C U D, square doubled pixels, no tearing | P02 display, P02 RTC drawn |
| H2.05 | Buttons during transfers | PASS | About 60 s of holds and taps on all six buttons; every press lit its box (maintainer). Recorded by hand from the attached lines, because the presses came before the step's log mark. | P02 buttons during transfer, P02 latency, P02 frame timing, P02 TE, P02 memory |
| H2.06 | Button-to-pixel on the board test | SKIP | Button-to-pixel is a U05 gate on the candidate; measured there in H7.01 | U05 button-to-pixel |

- `H2.02` checks: `ok psram: [psram] available=1 size=8388608 qmi_m0_timing=0x60007203 qmi_m1_timing=0x603e4302`; `ok psram test: [psram-test] offset=0x000000 length=8388608 errors=0 first_error=0x000000 write_us=186143 read_us=238749 write_kib_s=44009 read_kib_s=34312`; `ok clock: [clock] sys_hz=250000000 peri_hz=250000000 vreg_mv=1200 chip_rev=3 core=0 now_us=2197537`; `ok claims: [claims] dma=0x0001 pio0_sm=0x0 pio1_sm=0x1 pio2_sm=0x0 pio_gpio_base=0,16,0 irq_dma0=0 irq_dma1=1 irq_bank0=1`; `ok display hw: [display-hw] pio=1 sm=0 offset=30 gpio_base=16 clkdiv_x256=1536 dma=0 dma_irq=1 irq_core=0 te_gpio=21 te_irq=IO_IRQ_BANK0 backlight_pwm_slice=5 sys_hz_at_init=250000000`
- `H2.03` checks: `ok rtc set: [console] rtc set status=ok`
- `H2.04` checks: `ok operator: Camera: ZENIBA BOARD TEST, 2026-12-10, time advancing (22:29:08 UTC, matches the host), RTC OK in white, boxes H A B C U D, square doubled pixels, no tearing`

`H2.01` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 1.4,
  "image": "boardtest",
  "sha256": "cb83890442892f1b5bdae520a299b2efc23512794b267f5210a06b024d05c807",
  "uf2": "zenibaos-boardtest.uf2"
}
```

`H2.05` data:
```json
{
  "frame_us_max": "7661",
  "frame_us_min": "7389",
  "latency_us_max": "2257",
  "latency_us_median": "2004",
  "latency_us_min": "2000",
  "lost_taps": "0",
  "presses": "72",
  "presses_during_transfer": "32",
  "te_timeouts": "0"
}
```

## H3

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H3.00 | Back to stock firmware for bench install | PASS (earlier: PASS) |  |  |
| H3.01 | Record the LittleFS root and install the P08 provisioning (bench record, install) | PASS (earlier: PASS) |  |  |
| H3.02 | Fixture serving with its own log for P08 | PASS (earlier: PASS) |  |  |
| H3.03 | Flash the P08 image | PASS (earlier: PASS) |  |  |
| H3.10 | HF1: a tap that no poll sees still arrives | PASS (earlier: PASS) | One tap of A, 312 ms, came back as one press; none lost. The maintainer first answered that the screen had not changed, then that it had shown DONE since that tap. The camera photo of DONE was taken after the agent had sent the frame again. | HF1 button edges, P08 controls |
| H3.11 | HF5, HF6: taps made at the pin and the backlight after a soft reset | PASS (earlier: PASS, PASS) |  | HF5 buttons, HF6 backlight |
| H3.04 | Soft run 1 | PASS (earlier: PASS) | Both buttons pressed on the sound cues. | P08 replace, P08 controls |
| H3.05 | Soft run 2 | PASS (earlier: PASS) | The console shows both presses after the sound cues. |  |
| H3.06 | Soft run 3 | PASS (earlier: FAIL, FAIL, FAIL, PASS) | The console shows both presses after the sound cues. |  |
| H3.07 | Cold run | PASS (earlier: FAIL, FAIL, PASS) | Both power sources out for 39 s (kernel log: USB disconnect 10:51:27, reconnect 10:52:06; LiPo disconnected). The RTC came back unset. The agent set it, reset the board and the maintainer started the run with A. An earlier try had not cut the power and was not counted. | P08 memory cold run |
| H3.08 | Correlate the four runs | PASS (earlier: FAIL, FAIL) |  | P08 one timeline, P08 radio gaps, P08 memory |
| H3.09 | Back to stock and restore the LittleFS (bench restore) | PASS (earlier: PASS) |  |  |

Earlier attempts:

- `H3.00` attempt 1, PASS: no note
- `H3.01` attempt 1, PASS: no note
- `H3.02` attempt 1, PASS: no note
- `H3.03` attempt 1, PASS: no note
- `H3.10` attempt 1, PASS: One short tap of A; the screen changed to DONE (maintainer)
- `H3.11` attempt 1, PASS: no note
- `H3.11` attempt 2, PASS: no note
- `H3.04` attempt 1, PASS: A pressed 1 s after PRESS A, HOME pressed 2 s after the prompt while the clock was frozen; panel lit throughout (maintainer)
- `H3.05` attempt 1, PASS: Pressed on the cues; RESULT PASS 55/55
- `H3.06` attempt 1, FAIL: Pressed on the cues result: not seen: /P08 .* RESULT PASS/; failure line: P08   67228 ms RESULT FAIL 37/38 checks passed failed: replace-events-present
- `H3.06` attempt 2, FAIL: Operator timing, not firmware: A was pressed 9.7 s before BEGIN and again 33 s after the prompt, so no press fell into the pause of replace. The badge stamped both presses (TL -9708791 and 40214522), lost_taps=0. All other checks passed, home-* included. The note of the previous record, 'Pressed on the cues', was written before this was checked and is wrong. Run repeated.
- `H3.06` attempt 3, FAIL: No A press: the operator heard no cue for A, only the one for HOME (the cue was too short). Not firmware: presses went up by one, the HOME press; lost_taps=0. All other checks passed. Run repeated. operator: No A press: the operator heard no cue for A, only the one for HOME (the cue was too short). Not firmware: presses went up by one, the HOME press; lost_taps=0. All other checks passed. Run repeated.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   67058 ms RESULT FAIL 37/38 checks passed failed: replace-events-present
- `H3.06` attempt 4, PASS: A pressed 1 s after the cue, HOME 3 s after its cue
- `H3.07` attempt 1, FAIL: Not a lifecycle failure: with LiPo and USB both out for 17 s the PCF85063A lost its time (status 1, unset; correctly flagged). TLS refuses to run without a valid clock, so the run skipped replace, raise and owned. badboot and home passed. Procedure fault: the cold run needs a set clock. Repeated below. operator: Not a lifecycle failure: with LiPo and USB both out for 17 s the PCF85063A lost its time (status 1, unset; correctly flagged). TLS refuses to run without a valid clock, so the run skipped replace, raise and owned. badboot and home passed. Procedure fault: the cold run needs a set clock. Repeated below.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   41767 ms RESULT FAIL 17/19 checks passed failed: board-init manifest
- `H3.07` attempt 2, FAIL: Procedure, not lifecycle: USB out for 8 s without a LiPo. The PCF85063A kept counting registers (22:56:36) but its oscillator-stop flag was set, so the time counts as unset and TLS refuses to run; replace, raise and owned were skipped. badboot and home passed. A badge without a battery cannot make a cold start with a valid clock. operator: Procedure, not lifecycle: USB out for 8 s without a LiPo. The PCF85063A kept counting registers (22:56:36) but its oscillator-stop flag was set, so the time counts as unset and TLS refuses to run; replace, raise and owned were skipped. badboot and home passed. A badge without a battery cannot make a cold start with a valid clock.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   19529 ms RESULT FAIL 17/19 checks passed failed: board-init manifest
- `H3.07` attempt 3, PASS: Power-cycled twice without the LiPo (runs before this one), clock set through rtc_set(), then machine.reset(): COLD BOOT, power_on_run=1. All cues followed (maintainer). The PCF85063A cannot keep a valid time without a battery, so a run straight after a power cut cannot pass.
- `H3.08` attempt 1, FAIL: the fixture never logged the aborted transfer of p817a04fa0
- `H3.08` attempt 2, FAIL: correlation failed: {'p08-run1': True, 'p08-run2': True, 'p08-run3': True, 'p08-run4': False}
- `H3.09` attempt 1, PASS: no note

- `H3.10` checks: `ok operator: One tap of A, 312 ms, came back as one press; none lost. The maintainer first answered that the screen had not changed, then that it had shown DONE since that tap. The camera photo of DONE was taken after the agent had sent the frame again.`
- `H3.04` checks: `ok operator: Both buttons pressed on the sound cues.`; `ok result: P08   70988 ms RESULT PASS 55/55 checks passed`; `ok end: P08   70988 ms END run=p82df4f451`
- `H3.05` checks: `ok operator: The console shows both presses after the sound cues.`; `ok result: P08   81883 ms RESULT PASS 55/55 checks passed`; `ok end: P08   81883 ms END run=p875dace9a`
- `H3.06` checks: `ok operator: The console shows both presses after the sound cues.`; `ok result: P08   67779 ms RESULT PASS 55/55 checks passed`; `ok end: P08   67780 ms END run=p80d5c45a9`
- `H3.07` checks: `ok operator: Both power sources out for 39 s (kernel log: USB disconnect 10:51:27, reconnect 10:52:06; LiPo disconnected). The RTC came back unset. The agent set it, reset the board and the maintainer started the run with A. An earlier try had not cut the power and was not counted.`; `ok cold: P08   32270 ms BEGIN run=p8ca71eedd power_on_run=1 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)`; `ok result: P08  108200 ms RESULT PASS 55/55 checks passed`; `ok end: P08  108201 ms END run=p8ca71eedd`

`H3.00` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 30.2,
  "image": "stock",
  "sha256": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
  "uf2": "tufty2350-reference.uf2"
}
```

`H3.01` data:
```json
{
  "bench": [
    "bench: recorded 0 root entries; nothing on the badge changed",
    "bench: installed zeniba-net.json zeniba-ca.der"
  ]
}
```

`H3.03` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 25.6,
  "image": "p08",
  "sha256": "e7004cc1033337e6ad71cd5f873798105cfb1df402c50fba5062f17a58a7df37",
  "uf2": "zenibaos-p08-lifecycle.uf2"
}
```

`H3.10` data:
```json
{
  "events": [
    [
      16,
      16,
      0,
      2380003541,
      2380816061,
      0,
      0
    ]
  ],
  "lost": 0,
  "ok": true,
  "presses": 1,
  "script_offset": 475932,
  "tap_ms": 311.9
}
```

`H3.11` data:
```json
{
  "backlight": 1,
  "inits": 3,
  "inte": 12,
  "lost": 0,
  "ok": true,
  "presses": 10,
  "seen": 10,
  "taps": 10
}
```

`H3.04` data:
```json
{
  "capture": "p08-run1.log",
  "lines": 227
}
```

`H3.05` data:
```json
{
  "capture": "p08-run2.log",
  "lines": 227
}
```

`H3.06` data:
```json
{
  "capture": "p08-run3.log",
  "lines": 227
}
```

`H3.07` data:
```json
{
  "capture": "p08-run4.log",
  "lines": 233
}
```

`H3.08` data:
```json
{
  "correlate": {
    "p08-run1": true,
    "p08-run2": true,
    "p08-run3": true,
    "p08-run4": true
  },
  "metrics": {
    "p08-run1": [
      "BEGIN run=p82df4f451 power_on_run=5 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T09:41:35 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7436",
      "BOARD frame_us_min=7392",
      "BOARD frames=23",
      "BOARD inits=5",
      "BOARD latency_us_max=2231337546",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=2351649297",
      "BOARD presses=26",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=13",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=315",
      "BOARD rtc_reads=17",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2820",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222172",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=655 gap_us_max=1586255 gap_active_us_max=123905 gaps_over_20ms=654 gaps_over_50ms=634 gaps_over_100ms=14 poll_us_max=644726 join_ms=2845",
      "RADIO dispatch callback0_us_max=1500370 callback1_us_max=576998 gc_stopped0_us_max=26159 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=5 samples=333 sample_ms=100 static=222172 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2820 arena_end=2820 arena_max_since_power_on=2820 heap_region=2048 stack0_watermark=4744",
      "MEM psram size=8388608 samples=655 gc_heap=8259072 gc_used_begin=77856 gc_used_max=8093920 gc_used_end=8093920 gc_used_after_collect=60288 runtime_gc_used_max=8070720 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run2": [
      "BEGIN run=p875dace9a power_on_run=6 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T09:43:10 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7453",
      "BOARD frame_us_min=7392",
      "BOARD frames=39",
      "BOARD inits=6",
      "BOARD latency_us_max=2231337546",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=2351649297",
      "BOARD presses=28",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=10",
      "BOARD resyncs=13",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=315",
      "BOARD rtc_reads=32",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2820",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222172",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=710 gap_us_max=1590815 gap_active_us_max=123140 gaps_over_20ms=709 gaps_over_50ms=686 gaps_over_100ms=18 poll_us_max=578155 join_ms=2886",
      "RADIO dispatch callback0_us_max=1500520 callback1_us_max=483093 gc_stopped0_us_max=26314 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=6 samples=365 sample_ms=100 static=222172 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2820 arena_end=2820 arena_max_since_power_on=2820 heap_region=2048 stack0_watermark=4488",
      "MEM psram size=8388608 samples=710 gc_heap=8259072 gc_used_begin=77856 gc_used_max=6283328 gc_used_end=5781184 gc_used_after_collect=60288 runtime_gc_used_max=6283264 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run3": [
      "BEGIN run=p80d5c45a9 power_on_run=7 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T09:44:42 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7453",
      "BOARD frame_us_min=7392",
      "BOARD frames=51",
      "BOARD inits=7",
      "BOARD latency_us_max=2231337546",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=2351649297",
      "BOARD presses=30",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=10",
      "BOARD resyncs=14",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=315",
      "BOARD rtc_reads=43",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2820",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222172",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=644 gap_us_max=1584495 gap_active_us_max=119850 gaps_over_20ms=643 gaps_over_50ms=620 gaps_over_100ms=11 poll_us_max=537408 join_ms=2873",
      "RADIO dispatch callback0_us_max=1500442 callback1_us_max=481010 gc_stopped0_us_max=26306 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=7 samples=326 sample_ms=100 static=222172 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2820 arena_end=2820 arena_max_since_power_on=2820 heap_region=2048 stack0_watermark=4680",
      "MEM psram size=8388608 samples=644 gc_heap=8259072 gc_used_begin=77664 gc_used_max=6397024 gc_used_end=3416672 gc_used_after_collect=60320 runtime_gc_used_max=6396960 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run4": [
      "BEGIN run=p8ca71eedd power_on_run=1 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T09:52:46 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7438",
      "BOARD frame_us_min=7399",
      "BOARD frames=13",
      "BOARD inits=1",
      "BOARD latency_us_max=1503674",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1602093",
      "BOARD presses=3",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=289",
      "BOARD rtc_reads=12",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2820",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222172",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=716 gap_us_max=1589989 gap_active_us_max=118903 gaps_over_20ms=715 gaps_over_50ms=669 gaps_over_100ms=14 poll_us_max=533936 join_ms=8660",
      "RADIO dispatch callback0_us_max=1500495 callback1_us_max=480727 gc_stopped0_us_max=26332 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=1 samples=364 sample_ms=100 static=222172 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2820 arena_end=2820 arena_max_since_power_on=2820 heap_region=2048 stack0_watermark=4864",
      "MEM psram size=8388608 samples=716 gc_heap=8259072 gc_used_begin=77728 gc_used_max=6403552 gc_used_end=583168 gc_used_after_collect=60192 runtime_gc_used_max=6403488 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ]
  }
}
```

`H3.09` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 30.3,
  "image": "stock",
  "restore": "verified",
  "sha256": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
  "uf2": "tufty2350-reference.uf2"
}
```

## H4

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H4.01 | Flash the candidate | PASS |  | U01 frozen shell on rp2, S02 boot mount on stock LittleFS |
| H4.02 | Format settings volume from recovery | PASS | Confirmation names the settings volume and counts 0/3 (photo). After three presses of B the maintainer saw a menu or the app list. | S03 format private, U01 confirmation |
| H4.03 | Recovery gesture: C held at reset | PASS | The maintainer held C at reset and saw RECOVERY with 'C was held at start'. | U01 GPIO 10 at reset, U01 recovery |
| H4.07 | Put the stock files back on the public volume | PASS |  | S05 copy throughput |
| H4.04 | Double-tap RESET into USB disk mode | PASS | The maintainer double-tapped RESET and saw USB DISK MODE. | S05 double-tap, S05 eject status, S05 desktop mount |
| H4.05 | HOME + RESET still reaches the boot ROM | PASS | HOME held at RESET: the maintainer saw a dark screen. | S05 BOOTSEL |
| H4.06 | HF4: punctuation in the launcher and in recovery | PASS | The maintainer saw no solid blocks, in the launcher with iss_tracker selected and in the recovery menu. | HF4 glyphs, U01 legibility |

- `H4.01` checks: `ok private unmounted: ZenibaOS: boot selection foreground=None worker=None (default, private volume not mounted)`; `ok launcher: ZenibaOS: launcher: 20 packages (scanned)`
- `H4.02` checks: `ok operator: Confirmation names the settings volume and counts 0/3 (photo). After three presses of B the maintainer saw a menu or the app list.`
- `H4.03` checks: `ok operator: The maintainer held C at reset and saw RECOVERY with 'C was held at start'.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H4.04` checks: `ok operator: The maintainer double-tapped RESET and saw USB DISK MODE.`
- `H4.05` checks: `ok operator: HOME held at RESET: the maintainer saw a dark screen.`
- `H4.06` checks: `ok operator: The maintainer saw no solid blocks, in the launcher with iss_tracker selected and in the recovery menu.`

`H4.01` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 26.8,
  "image": "candidate",
  "sha256": "b07fa13c5916308928062b75d7ee1e07cd4ae9d487ca254d4c49eb478fed8526",
  "uf2": "zenibaos-v1-candidate.uf2"
}
```

`H4.02` data:
```json
{
  "private_state": "('formatted', 'format_private')",
  "root": "['rom', 'system']"
}
```

`H4.07` data:
```json
{
  "copied_bytes": 107753,
  "copied_files": 12,
  "copy_s": 5.9,
  "removed": 10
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
| H5.02 | Boot apps: clock and minutely | PASS | The maintainer chose FG clock and WK minutely and saw the Saved message. | U03 boot selectors |
| H5.03 | Reset: the defaults start | PASS |  | U01 boot order, U01 join after foreground, S06 boot reader |
| H5.04 | The clock draws the time; the worker fetches | PASS | The maintainer saw every second counted and the minutes agree with a phone. The photo shows 10:04:49, the host's UTC second. | U04 HTTPS with ca.der, U03 RTC |
| H5.05 | HOME opens the launcher with the clock held | PASS | The maintainer pressed HOME once and saw the launcher with W:Minutely in its first line. | U02 Home, U02 Home hook |
| H5.06 | Processes stops the worker | PASS | The maintainer opened Processes, stopped the worker with B and saw W:- in the launcher. The photo shows 'Worker: Minutely stopped' and 'FG clock #1; WK -'. No photo of the Processes screen itself: the badge was in the maintainer's hand. | U02 Processes, U02 stop times |
| H5.07 | Files deletes the minutely package | PASS | The maintainer deleted the package from Files and saw 'Deleted minutely' (photo). The question screen was not photographed. The launcher kept its list position, so the row below Files (Screen off) is selected afterwards. | U03 delete, U03 real-size delete |
| H5.08 | Reset: the clock alone | PASS |  | U03 selection survives reset |
| H5.09 | Break the clock with a half copy | PASS (earlier: FAIL) |  |  |
| H5.10 | The broken clock returns to the launcher | PASS | Photo: 'clock failed to start: AttributeError' above the app list. The maintainer found 'Storage and recovery' and 'USB disk mode' in the list. | U01 broken foreground |
| H5.11 | C held at start: nothing starts | PASS | The maintainer held C at reset and saw RECOVERY with 'C was held at start'; no app started. | U01 recovery with broken app |
| H5.12 | Repair the clock over USB | PASS |  | U05 repair, S05 repair |
| H5.13 | The repaired clock is the default | PASS | Read by the agent from two camera photos 2 s apart: 10:14:40 and 10:14:42, with the date. The saved default started the repaired clock after the eject. | U05 integrated workflow |
| H5.14 | HF2: Set clock sets both clocks | PASS | The maintainer moved the hour up by one and saw 'Clock set to ...'. | HF2 rtc_set, U03 rtc_set |

Earlier attempts:

- `H5.09` attempt 1, FAIL: failure: not seen: /^ZenibaOS: foreground clock (failed to start\|raised)/

- `H5.01` checks: `ok launcher scan: ZenibaOS: launcher: 20 packages (scanned)`
- `H5.02` checks: `ok operator: The maintainer chose FG clock and WK minutely and saw the Saved message.`; `ok saved pair: ZenibaOS: boot apps saved foreground='clock' worker='minutely'`
- `H5.03` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker='minutely' (saved)`; `ok worker first: ZenibaOS: worker Minutely spawned as instance 1`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`; `ok join after fg: ZenibaOS: Wi-Fi join started`; `ok in this order: lines [5, 7, 8, 9]`
- `H5.04` checks: `ok operator: The maintainer saw every second counted and the minutes agree with a phone. The photo shows 10:04:49, the host's UTC second.`
- `H5.05` checks: `ok operator: The maintainer pressed HOME once and saw the launcher with W:Minutely in its first line.`; `ok home hook: ZenibaOS: procman: Home gen=1 queued=0 free=8183072 alloc=76000`
- `H5.06` checks: `ok operator: The maintainer opened Processes, stopped the worker with B and saw W:- in the launcher. The photo shows 'Worker: Minutely stopped' and 'FG clock #1; WK -'. No photo of the Processes screen itself: the badge was in the maintainer's hand.`; `ok stop: ZenibaOS: worker Minutely stopped`
- `H5.07` checks: `ok operator: The maintainer deleted the package from Files and saw 'Deleted minutely' (photo). The question screen was not photographed. The launcher kept its list position, so the row below Files (Screen off) is selected afterwards.`
- `H5.08` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker=None (saved)`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`
- `H5.09` checks: `ok failure: ZenibaOS: foreground clock failed to start: AttributeError`
- `H5.10` checks: `ok operator: Photo: 'clock failed to start: AttributeError' above the app list. The maintainer found 'Storage and recovery' and 'USB disk mode' in the list.`
- `H5.11` checks: `ok operator: The maintainer held C at reset and saw RECOVERY with 'C was held at start'; no app started.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H5.12` checks: `ok clock back: ZenibaOS: foreground clock launched as instance 1`
- `H5.13` checks: `ok operator: Read by the agent from two camera photos 2 s apart: 10:14:40 and 10:14:42, with the date. The saved default started the repaired clock after the eject.`
- `H5.14` checks: `ok operator: The maintainer moved the hour up by one and saw 'Clock set to ...'.`; `ok set: ZenibaOS: clock set to 2026-12-11 11:17:13`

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
    "clock (12 files)"
  ],
  "verified_on_badge": 4
}
```

`H5.04` data:
```json
{
  "clock_offset_s": "0",
  "clocks": {
    "aon": "2026-12-11 10:06:14",
    "aon_minus_rtc_s": 0,
    "rtc": "2026-12-11 10:06:14",
    "rtc_offset_s": -1.8,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "dns_queries_example.com": 1,
  "worker_latest": {
    "body_digest": "d1f208c2",
    "seq": 2,
    "status": 0,
    "t_mono": 67385
  },
  "worker_starts_ms": [
    1985,
    65980
  ]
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

`H5.14` data:
```json
{
  "after_restore": {
    "aon": "2026-12-11 10:17:45",
    "aon_minus_rtc_s": 0,
    "rtc": "2026-12-11 10:17:45",
    "rtc_offset_s": -0.5,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "after_set": {
    "aon": "2026-12-11 11:17:28",
    "aon_minus_rtc_s": -1,
    "rtc": "2026-12-11 11:17:29",
    "rtc_offset_s": 3583.8,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "set_by_wearer": "2026-12-11 11:17:13"
}
```

## H6

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H6.01 | P08 on the candidate: record its private volume and install the provisioning | PASS |  |  |
| H6.02 | Recovery boot before the gate | PASS (earlier: PASS) | The maintainer saw RECOVERY after holding C at reset. |  |
| H6.03 | P08 on the candidate, run 1 | PASS (earlier: FAIL) | The console shows both presses after the sound cues. | U05 P08 repeat, U05 callback duration, U05 radio gaps |
| H6.04 | P08 on the candidate, run 2 | PASS | The console shows both presses after the sound cues. | U05 P08 repeat |
| H6.05 | P08 on the candidate, run 3 | PASS | The console shows both presses after the sound cues. | U05 P08 repeat |
| H6.06 | Cold boot into recovery | PASS (earlier: PASS) | unplugged 11:32:44;plugged in 11:32:54 after 10 s; LiPo out. The agent set the clock, which had come back unset; then the maintainer held C at RESET and saw RECOVERY. |  |
| H6.07 | P08 on the candidate, cold run | PASS (earlier: FAIL) | The console shows both presses after the sound cues. Power off for 10 s before the recovery boot, LiPo out. | U05 P08 repeat, U05 memory peaks |
| H6.08 | Correlate the four runs on the candidate | PASS |  | U05 P08 repeat, U05 radio gaps, U05 memory peaks |
| H6.09 | S02: saves under load, correlated with the fixture | PASS |  | U05 flash stalls, S02 stalls, S02 DMA guard |
| H6.10 | Put the candidate's private volume back (bench restore) | PASS |  |  |
| H6.11 | Install the IPC bench packages | PASS |  |  |
| H6.12 | S01: IPC across a stop, a restart and Home | PASS | The maintainer pressed HOME once and saw the app list for about 5 s, then the app again. | S01, U02 queued IPC, U05 queued IPC |
| H6.13 | Put clock and minutely back as the defaults | PASS |  |  |
| H6.14 | Scan time and heap with 5, 30 and 64 packages | PASS |  | S04 scan time, U01 scan time |

Earlier attempts:

- `H6.02` attempt 1, PASS: The maintainer saw RECOVERY after holding C at reset.
- `H6.03` attempt 1, FAIL: Not a firmware result: the agent started the run before the maintainer was ready, so neither button was pressed (presses=0). The four failed checks are the ones that need a press. Repeated. operator: Not a firmware result: the agent started the run before the maintainer was ready, so neither button was pressed (presses=0). The four failed checks are the ones that need a press. Repeated.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   88512 ms RESULT FAIL 34/38 checks passed failed: replace-events-present home-taken home-latched-during-callback home-preempts-queue
- `H6.06` attempt 1, PASS: unplugged 11:28:21;plugged in 11:28:26 after 5 s; LiPo out. The maintainer saw RECOVERY with C held while plugging in.
- `H6.07` attempt 1, FAIL: 54/55, board-init: the agent set the clock after the power cut without restarting the badge, so init() still reported the clock as unset from power-on (docs/lifecycle-gate.md asks for a reset after the set). Repeated with the reset. operator: 54/55, board-init: the agent set the clock after the power cut without restarting the badge, so init() still reported the clock as unset from power-on (docs/lifecycle-gate.md asks for a reset after the set). Repeated with the reset.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   80470 ms RESULT FAIL 54/55 checks passed failed: board-init

- `H6.02` checks: `ok operator: The maintainer saw RECOVERY after holding C at reset.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H6.03` checks: `ok operator: The console shows both presses after the sound cues.`; `ok result: P08   69308 ms RESULT PASS 55/55 checks passed`; `ok end: P08   69308 ms END run=p876ace602`
- `H6.04` checks: `ok operator: The console shows both presses after the sound cues.`; `ok result: P08   66417 ms RESULT PASS 55/55 checks passed`; `ok end: P08   66417 ms END run=p89e166e0a`
- `H6.05` checks: `ok operator: The console shows both presses after the sound cues.`; `ok result: P08   68417 ms RESULT PASS 55/55 checks passed`; `ok end: P08   68418 ms END run=p851217802`
- `H6.06` checks: `ok operator: unplugged 11:32:44;plugged in 11:32:54 after 10 s; LiPo out. The agent set the clock, which had come back unset; then the maintainer held C at RESET and saw RECOVERY.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H6.07` checks: `ok operator: The console shows both presses after the sound cues. Power off for 10 s before the recovery boot, LiPo out.`; `ok result: P08   82966 ms RESULT PASS 55/55 checks passed`; `ok end: P08   82966 ms END run=p81f94de7e`
- `H6.12` checks: `ok operator: The maintainer pressed HOME once and saw the app list for about 5 s, then the app again.`
- `H6.13` checks: `ok defaults: ZenibaOS: foreground clock launched as instance 1`

`H6.01` data:
```json
{
  "bench": [
    "bench: recorded 1 root entries; nothing on the badge changed",
    "bench: installed zeniba-net.json zeniba-ca.der"
  ]
}
```

`H6.03` data:
```json
{
  "capture": "p08-cand1.log",
  "lines": 232,
  "started": "after the recovery boot"
}
```

`H6.04` data:
```json
{
  "capture": "p08-cand2.log",
  "lines": 231,
  "started": "on a fresh interpreter"
}
```

`H6.05` data:
```json
{
  "capture": "p08-cand3.log",
  "lines": 231,
  "started": "on a fresh interpreter"
}
```

`H6.07` data:
```json
{
  "capture": "p08-cand4.log",
  "lines": 232,
  "started": "after the recovery boot"
}
```

`H6.08` data:
```json
{
  "correlate": {
    "p08-cand1": true,
    "p08-cand2": true,
    "p08-cand3": true,
    "p08-cand4": true
  },
  "metrics": {
    "p08-cand1": [
      "BEGIN run=p876ace602 power_on_run=2 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T10:21:31 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7442",
      "BOARD frame_us_min=7398",
      "BOARD frames=15",
      "BOARD inits=2",
      "BOARD latency_us_max=231820",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1747318",
      "BOARD presses=2",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=288",
      "BOARD rtc_reads=14",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=3220",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=229964",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=666 gap_us_max=1580582 gap_active_us_max=149296 gaps_over_20ms=665 gaps_over_50ms=644 gaps_over_100ms=13 poll_us_max=555960 join_ms=2876",
      "RADIO dispatch callback0_us_max=1500381 callback1_us_max=475534 gc_stopped0_us_max=26610 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=2 samples=339 sample_ms=100 static=229964 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=3220 arena_end=3220 arena_max_since_power_on=3220 heap_region=2048 stack0_watermark=4680",
      "MEM psram size=8388608 samples=666 gc_heap=8259072 gc_used_begin=103456 gc_used_max=5842528 gc_used_end=5842528 gc_used_after_collect=76832 runtime_gc_used_max=5819520 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand2": [
      "BEGIN run=p89e166e0a power_on_run=3 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T10:22:57 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7442",
      "BOARD frame_us_min=7398",
      "BOARD frames=27",
      "BOARD inits=3",
      "BOARD latency_us_max=308502",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=18383907",
      "BOARD presses=4",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=288",
      "BOARD rtc_reads=25",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=3220",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=229964",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=644 gap_us_max=1581151 gap_active_us_max=119945 gaps_over_20ms=643 gaps_over_50ms=621 gaps_over_100ms=12 poll_us_max=541791 join_ms=2834",
      "RADIO dispatch callback0_us_max=1500218 callback1_us_max=473745 gc_stopped0_us_max=26453 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=3 samples=328 sample_ms=100 static=229964 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=3220 arena_end=3220 arena_max_since_power_on=3220 heap_region=2048 stack0_watermark=4840",
      "MEM psram size=8388608 samples=644 gc_heap=8259072 gc_used_begin=89952 gc_used_max=5598208 gc_used_end=5598208 gc_used_after_collect=69152 runtime_gc_used_max=5575168 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand3": [
      "BEGIN run=p851217802 power_on_run=4 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T10:24:15 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7442",
      "BOARD frame_us_min=7398",
      "BOARD frames=39",
      "BOARD inits=4",
      "BOARD latency_us_max=308502",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=18383907",
      "BOARD presses=6",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=291",
      "BOARD rtc_reads=36",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=3220",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=229964",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=647 gap_us_max=1586780 gap_active_us_max=118781 gaps_over_20ms=646 gaps_over_50ms=628 gaps_over_100ms=13 poll_us_max=556211 join_ms=2882",
      "RADIO dispatch callback0_us_max=1500480 callback1_us_max=382255 gc_stopped0_us_max=26430 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=4 samples=330 sample_ms=100 static=229964 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=3220 arena_end=3220 arena_max_since_power_on=3220 heap_region=2048 stack0_watermark=4840",
      "MEM psram size=8388608 samples=647 gc_heap=8259072 gc_used_begin=89760 gc_used_max=5820544 gc_used_end=2236544 gc_used_after_collect=66368 runtime_gc_used_max=5820480 stack1_watermark=2088",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand4": [
      "BEGIN run=p81f94de7e power_on_run=2 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-11T10:33:40 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7441",
      "BOARD frame_us_min=7398",
      "BOARD frames=13",
      "BOARD inits=2",
      "BOARD latency_us_max=1361547",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1759580",
      "BOARD presses=2",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=3",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=286",
      "BOARD rtc_reads=12",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=3220",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=229964",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=722 gap_us_max=1588943 gap_active_us_max=119665 gaps_over_20ms=721 gaps_over_50ms=687 gaps_over_100ms=19 poll_us_max=553949 join_ms=8545",
      "RADIO dispatch callback0_us_max=1500591 callback1_us_max=475795 gc_stopped0_us_max=26701 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=2 samples=368 sample_ms=100 static=229964 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=3220 arena_end=3220 arena_max_since_power_on=3220 heap_region=2048 stack0_watermark=4544",
      "MEM psram size=8388608 samples=722 gc_heap=8259072 gc_used_begin=103456 gc_used_max=8131136 gc_used_end=1119712 gc_used_after_collect=71328 runtime_gc_used_max=8131072 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ]
  }
}
```

`H6.09` data:
```json
{
  "correlate": "S02 CORRELATE RESULT PASS 3 of 53 counted windows proven to overlap the transfer",
  "flash": [
    "S02 FLASH calls=1118 critical_sections=3302 dma_guarded=1 dma_last_offender=0 dma_rechecks=0 dma_refused_busy=0 dma_refused_chained=0 dma_refused_reprogram=0 dma_refused_unguarded=0 dma_wait_max_us=0 dma_waits=0 erased_sectors=222 err_EBUSY=0 err_ECLIENT=0 err_ECONTEXT=0 err_EINVAL=0 err_ERANGE=0 err_EROFS=0 err_EVERIFY=0 last_error=0 park_max_us=4121 parks_skipped=0 programmed_pages=3080 qmi_repairs=0 stack_peak_bytes=656 staged_bytes=788480 stall_last_us=641 stall_max_us=58695 stall_total_us=13352800"
  ],
  "load": [
    "S02 LOAD core1_loops=195946 core1_collections=979 core1_gap_max_us=63012 frame_us_max=11998 download_bytes=393216 windows=53 local_overlap=53 core1_idle_windows=0 gc_windows=49"
  ],
  "result": "S02 RESULT INCONCLUSIVE saves=50 long_saves=3 failures=0 worst_save_ms=2739 stall_max_us=58695 problems: local checks passed; whether the transfer overlapped a save needs correlate_s02.py and the fixture log"
}
```

`H6.10` data:
```json
{
  "restore": "verified"
}
```

`H6.11` data:
```json
{
  "copied": {
    "apps/ipcfg/main.py": "3213554f8cbe633699047199959babdcf2d41d75fd0cb4392649c93b2f8f7e87",
    "apps/ipcsrv/app.json": "e9733107441788105000370bf34ca606388d6b1da6ffa18fda47aa4766f7b979",
    "apps/ipcsrv/worker.py": "8986056b216156361e18b728a40ce8dfb60cc629026b09b38b97857f0de3419e"
  }
}
```

`H6.12` data:
```json
{
  "after_stop": [
    -5,
    -5,
    -5,
    -5,
    -1,
    -1,
    -1,
    -1
  ],
  "alloc": {
    "answering": 71872,
    "held": 79840,
    "restarted": 69920,
    "resumed": 79776,
    "stopped": 68832,
    "waited": 79872
  },
  "checks": [
    "PEER_GONE for each parked request",
    "answered after the restart",
    "answered before the stop",
    "each MISSING counted once (HF9)",
    "four endings after the resume",
    "held by HOME",
    "no ending while held",
    "no timeout or stale reply",
    "records_max at most 8",
    "then MISSING"
  ],
  "ipc": {
    "busy": 0,
    "delivered": 104,
    "limit": 0,
    "message_max": 27,
    "missing": 4,
    "orphaned": 0,
    "peer_gone": 4,
    "queue_max": 4,
    "records_max": 4,
    "registrations": 2,
    "replies": 100,
    "requests": 108,
    "stale": 0,
    "taken": 108,
    "timeouts": 0,
    "unregistrations": 1
  },
  "log": "h6-ipc.txt",
  "queued_while_held": 5,
  "refused": 4,
  "script_offset": 996336
}
```

`H6.13` data:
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
    "clock (1 files)"
  ],
  "verified_on_badge": 4
}
```

`H6.14` data:
```json
{
  "scan": {
    "30": {
      "garbage_max": 91008,
      "held_max": 8992,
      "ms_max": 224.2,
      "ms_median": 224.0,
      "ms_min": 223.8,
      "ok": 30,
      "packages": 30,
      "runs": 5,
      "state": "scanned"
    },
    "5": {
      "garbage_max": 14912,
      "held_max": 448,
      "ms_max": 35.8,
      "ms_median": 35.6,
      "ms_min": 35.6,
      "ok": 5,
      "packages": 5,
      "runs": 5,
      "state": "scanned"
    },
    "64": {
      "garbage_max": 192928,
      "held_max": 22048,
      "ms_max": 498.2,
      "ms_median": 497.7,
      "ms_min": 497.0,
      "ok": 64,
      "packages": 64,
      "runs": 5,
      "state": "scanned"
    }
  }
}
```

## H7

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H7.03 | Screen off across a fetch | PASS | Dark for 140 s by the console. The worker started two fetches in that time, 44 s and 104 s after the screen went off; all three since boot ended with status 0. The maintainer saw a dark screen, pressed B and saw the clock. | U04 backlight off fetch |
| H7.04 | Sleep and wake | PASS | Asleep for 87 s by the console. wake_ms is from the shell's wake line to 'foreground clock launched as instance 2', on the host's clock; the press and the first pixel are not in it. The worker started again as instance 2. The maintainer saw the clock come back quickly. | U04 sleep and wake, U04 wake latency |
| H7.07 | Home to the launcher's frame, on the badge's clock | PASS |  | U02 Home to launcher |
| H7.08 | A foreground held for ten minutes | PASS |  | U02 held memory |
| H7.09 | 200 DOWN presses at the pin to the launcher's frame | PASS |  | U05 button-to-pixel, P02 buttons |
| H7.06 | Wi-Fi leave and rejoin | FAIL | Firmware defect. Hotspot off for 60 s: the service went to 'lost' and the worker's fetches ended with code 2 (ERR_LINK). After the hotspot was back the radio had joined again by itself within 8 s (DHCP log, WLAN.status() 3), but the service stayed 'lost' and the next three fetches, up to 186 s later, failed as well. Second try, hotspot off for 81 s: the radio gave up (status -2) and did not join in the 160 s after the hotspot was back; nothing in the firmware tries again. Only a restart or Sleep and wake reconnects. | U04 rejoin, U01 join |
| H7.02 | Per-minute requests for one hour | PASS | Counted by the worker itself (STARTS, LATEST), not by DNS queries, because the badge caches DNS answers. 59 requests started in the 60.8 min from the first to the last, 59 finished, the last one with status 0. Gaps 60.0 s at least, 65.0 s median and maximum: the worker looks every 5 s whether a minute has passed. | U04 one request per minute, U04 ticks_ms limiter |
| H7.05 | Current draw | PASS | USB meter, LiPo out. Energy counters: clock in front at backlight 230, 781 mWh in 60 min (0.78 W); screen off with the worker fetching, 73 mWh in 10 min (0.44 W); asleep, 40 mWh in 10 min (0.24 W). fetch_peak_ma is the highest reading the meter showed over three fetches, at two photos a second; it averages too slowly for the real peak. Screen off and Sleep were started through the functions behind their launcher rows. | U04 current, U05 power inputs |

- `H7.03` checks: `ok operator: Dark for 140 s by the console. The worker started two fetches in that time, 44 s and 104 s after the screen went off; all three since boot ended with status 0. The maintainer saw a dark screen, pressed B and saw the clock.`
- `H7.04` checks: `ok operator: Asleep for 87 s by the console. wake_ms is from the shell's wake line to 'foreground clock launched as instance 2', on the host's clock; the press and the first pixel are not in it. The worker started again as instance 2. The maintainer saw the clock come back quickly.`
- `H7.06` checks: `MISS operator: Firmware defect. Hotspot off for 60 s: the service went to 'lost' and the worker's fetches ended with code 2 (ERR_LINK). After the hotspot was back the radio had joined again by itself within 8 s (DHCP log, WLAN.status() 3), but the service stayed 'lost' and the next three fetches, up to 186 s later, failed as well. Second try, hotspot off for 81 s: the radio gave up (status -2) and did not join in the 160 s after the hotspot was back; nothing in the firmware tries again. Only a restart or Sleep and wake reconnects.`
- `H7.02` checks: `ok operator: Counted by the worker itself (STARTS, LATEST), not by DNS queries, because the badge caches DNS answers. 59 requests started in the 60.8 min from the first to the last, 59 finished, the last one with status 0. Gaps 60.0 s at least, 65.0 s median and maximum: the worker looks every 5 s whether a minute has passed.`
- `H7.05` checks: `ok operator: USB meter, LiPo out. Energy counters: clock in front at backlight 230, 781 mWh in 60 min (0.78 W); screen off with the worker fetching, 73 mWh in 10 min (0.44 W); asleep, 40 mWh in 10 min (0.24 W). fetch_peak_ma is the highest reading the meter showed over three fetches, at two photos a second; it averages too slowly for the real peak. Screen off and Sleep were started through the functions behind their launcher rows.`

`H7.04` data:
```json
{
  "wake_ms": "241"
}
```

`H7.07` data:
```json
{
  "drawn": {
    "max_ms": 306.2,
    "median_ms": 304.6,
    "min_ms": 304.3
  },
  "presses": 10,
  "sent": {
    "max_ms": 306.3,
    "median_ms": 304.7,
    "min_ms": 304.3
  }
}
```

`H7.08` data:
```json
{
  "alloc_first": 70752,
  "alloc_growth": 3520,
  "alloc_last": 74272,
  "alloc_max": 77408,
  "free_last": 8184800,
  "growth_per_min": 351,
  "log": "h7-held.txt",
  "minutes": 10.0,
  "queued_max": 1,
  "resumed": true
}
```

`H7.09` data:
```json
{
  "counted": 200,
  "drawn": {
    "max_ms": 60.5,
    "median_ms": 15.2,
    "min_ms": 14.1,
    "p95_ms": 59.6
  },
  "log": "h7-down.txt",
  "lost_taps": 0,
  "made": 200,
  "moved_one": 200,
  "ok": true,
  "sent": {
    "max_ms": 67.5,
    "median_ms": 22.2,
    "min_ms": 21.1,
    "p95_ms": 66.6
  }
}
```

`H7.02` data:
```json
{
  "minutes": "60.8",
  "requests": "59"
}
```

`H7.05` data:
```json
{
  "asleep_ma": "48",
  "awake_ma": "153",
  "fetch_peak_ma": "154",
  "screen_off_ma": "86",
  "usb_v": "5.1"
}
```

## H8

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H8.01 | Power cut during selection saves, ten times | PASS |  | S03 power loss, S06 power loss |
| H8.02 | USB pulled during a host copy | PASS | USB pulled during the 14th 64 KiB file of a copy (host error ENODEV). After the boot the public volume was mounted, 13 files were complete (compared on the host), the saved selection was kept, the clock ran (CLOCK NOT SET, as the RTC had no power) and the unfinished worker was refused: 'worker entry worker.py is missing'. Copying the package again over USB repaired it; the worker started. Linux logged 'not properly unmounted' at the next mount. | S05 interrupted copy |
| H8.05 | RTC across a battery removal | PASS | On the LiPo alone for 128 s the badge kept running (the maintainer saw the clock count) and the RTC kept the time: offset against the host 0.193 s before, 0.199 s after. With both supplies out the RTC came back with status 1, unset, and the clock app showed CLOCK NOT SET. | P02 RTC battery |
| H8.04 | Non-ASCII and mixed-case names | PASS | Written by Linux (vfat, utf8). 'CLOCK' started as the saved default 'clock'. 'Café' reached the firmware as the bytes Caf\x82 and is listed as incompatible with the request to rename it; A answers 'Rename this folder'. Read by the agent from the console and the camera; the buttons were driven at the pins. Cosmetic: the launcher draws the é as two solid blocks. | S04 names, U03 names |
| H8.06 | Malformed wifi.json | PASS | Four malformed files over USB: cut-off JSON, wrong types, not UTF-8, empty. Each boot logged why, kept Wi-Fi off and started the clock and the worker. With the first one Files, Processes, Boot apps, Set clock and recovery opened and closed (buttons driven at the pins, read by the agent). | S06 malformed |
| H8.03 | Host format of the public volume | PASS | mkfs.fat -S 4096 over UDisks2 on the 12 MB drive in disk mode: FAT12, 4,096-byte sectors. After the eject the public volume was mounted with apps/ and assets/ created again and the selection clock/minutely kept. The shell said that both packages are missing and opened the launcher. A copy after it hashed correctly on the badge and the defaults started. | S05 host format |

- `H8.02` checks: `ok operator: USB pulled during the 14th 64 KiB file of a copy (host error ENODEV). After the boot the public volume was mounted, 13 files were complete (compared on the host), the saved selection was kept, the clock ran (CLOCK NOT SET, as the RTC had no power) and the unfinished worker was refused: 'worker entry worker.py is missing'. Copying the package again over USB repaired it; the worker started. Linux logged 'not properly unmounted' at the next mount.`
- `H8.05` checks: `ok operator: On the LiPo alone for 128 s the badge kept running (the maintainer saw the clock count) and the RTC kept the time: offset against the host 0.193 s before, 0.199 s after. With both supplies out the RTC came back with status 1, unset, and the clock app showed CLOCK NOT SET.`
- `H8.04` checks: `ok operator: Written by Linux (vfat, utf8). 'CLOCK' started as the saved default 'clock'. 'Café' reached the firmware as the bytes Caf\x82 and is listed as incompatible with the request to rename it; A answers 'Rename this folder'. Read by the agent from the console and the camera; the buttons were driven at the pins. Cosmetic: the launcher draws the é as two solid blocks.`
- `H8.06` checks: `ok operator: Four malformed files over USB: cut-off JSON, wrong types, not UTF-8, empty. Each boot logged why, kept Wi-Fi off and started the clock and the worker. With the first one Files, Processes, Boot apps, Set clock and recovery opened and closed (buttons driven at the pins, read by the agent).`
- `H8.03` checks: `ok operator: mkfs.fat -S 4096 over UDisks2 on the 12 MB drive in disk mode: FAT12, 4,096-byte sectors. After the eject the public volume was mounted with apps/ and assets/ created again and the selection clock/minutely kept. The shell said that both packages are missing and opened the launcher. A copy after it hashed correctly on the badge and the defaults started.`

`H8.01` data:
```json
{
  "cuts": [
    {
      "found_pair": 1,
      "in_flight": false,
      "last_saved_pair": 1,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 131,
      "why": "ok"
    },
    {
      "found_pair": 2,
      "in_flight": false,
      "last_saved_pair": 2,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 123,
      "why": "ok"
    },
    {
      "found_pair": 1,
      "in_flight": true,
      "last_saved_pair": 0,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 103,
      "why": "ok"
    },
    {
      "found_pair": 2,
      "in_flight": false,
      "last_saved_pair": 2,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 105,
      "why": "ok"
    },
    {
      "found_pair": 1,
      "in_flight": false,
      "last_saved_pair": 1,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 104,
      "why": "ok"
    },
    {
      "found_pair": 1,
      "in_flight": false,
      "last_saved_pair": 1,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 104,
      "why": "ok"
    },
    {
      "found_pair": 2,
      "in_flight": false,
      "last_saved_pair": 2,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 111,
      "why": "ok"
    },
    {
      "found_pair": 0,
      "in_flight": false,
      "last_saved_pair": 0,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 109,
      "why": "ok"
    },
    {
      "found_pair": 2,
      "in_flight": false,
      "last_saved_pair": 2,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 111,
      "why": "ok"
    },
    {
      "found_pair": 2,
      "in_flight": false,
      "last_saved_pair": 2,
      "ok": true,
      "private": "('mounted', '')",
      "saves": 99,
      "why": "ok"
    }
  ],
  "save_ms": {
    "max": 133.2,
    "median": 8.6
  },
  "summary": {
    "cuts": 10,
    "failed": [],
    "in_flight": 1,
    "ok": 10,
    "saves": 1100
  }
}
```

## Attachments

- `H2-04.jpg` (5c10f19ba4e1ed5ae013f375743205a69e83c2ec566f7a029800da1501cd4dda, 72174 bytes) - H2.04
- `h2-05-events.txt` (2a8ebb332557f13dcfd9148c1fbf87a180b7dba8717885a2262929ab15c305c5, 35446 bytes) - H2.05
- `h4-02-confirm-2-1.jpg` (c6042f90d64d563477a64c3f5f7d167faa7cc618854dbbef50794fb80951fedc, 67989 bytes) - H4.02
- `H4-02.jpg` (94335a019217e19b59159149dc66e41f1db6a3d8f88b061c09bd37ecd9398708, 65905 bytes) - H4.02
- `h4-03-recovery-1.jpg` (05138e969c4e92d639d713f599a735ef018385d36b0a07289d4c7ec9ae4c67b6, 72479 bytes) - H4.03
- `H4-03.jpg` (a39c1acec39e3dd6ab7a2afe2bf14c956add1340fa7dfc3c47fe21d34b4279e5, 71516 bytes) - H4.03
- `h4-04-disk-1.jpg` (a79510fe2ac792ac2a33e7f93478f5d0ebc24495f882760ade847ceda5ae5cbd, 70114 bytes) - H4.04
- `H4-04.jpg` (1d660b49fdb2f9bbeb5f65bdc3bb9aa5700e4d3f3b17ef7a5d6c181114ce672e, 73132 bytes) - H4.04
- `h4-06-launcher-1.jpg` (2803114f022303b790c4892620c4b68afd3070f0dd6680690d174d4980ffc7cf, 73144 bytes) - H4.06
- `h4-06-recovery-1.jpg` (a0220d3e29fe800c0da654120ef91461ad73b42b918396991eefc82deeb6da49, 64490 bytes) - H4.06
- `H4-06.jpg` (814376da70e1c2afd1100a2a597d17114d919485f249504fb07af4122c291480, 68073 bytes) - H4.06
- `h5-02-boot-apps-1.jpg` (eac531ba26b3b3f48240192f7432611bc612e4babb5b363af8dad871ce10f681, 59053 bytes) - H5.02
- `H5-02.jpg` (d2c4e7209851aabe311141e13d59c0f0372e6f516ebf84ce82eb0af3fdaa9a33, 66630 bytes) - H5.02
- `h5-04-clock-1.jpg` (a58641a20e5d5010bbbe22780ec5739ad1fbbd0cbfc5dc0d7b1224c162cb274c, 57373 bytes) - H5.04
- `H5-04.jpg` (96ab5f4963fdde29f7dd1fffa59a9a6a60244a6d2c261818aad86ee6edd7c647, 58868 bytes) - H5.04
- `h5-05-home-1.jpg` (8a9ee0c4bb24ca1cde4970c660cdcd4d1ca3ba669be7deb0a77869fcb034f058, 66947 bytes) - H5.05
- `H5-05.jpg` (1c2dbab0ebd9865a53e0d4d4c59e923f9bc5a8a7e23892e5c5d6b4f344a37eca, 67205 bytes) - H5.05
- `h5-06-after-stop.jpg` (78b4e04070c4ea74356e2d3cdfa5d4dbdb4e43de7711f6ff48da099d7dd32c26, 89043 bytes) - H5.06
- `H5-06.jpg` (c2f3ae63c9157dabf0987ecb8c5d314e183f35faee9b616152ef1bd5c60ec358, 58423 bytes) - H5.06
- `h5-07-deleted.jpg` (2f14bcb7455d9e264bea427bb357c28e6a0d0b7c16ef322013855edf6df60e0e, 93182 bytes) - H5.07
- `H5-07.jpg` (89dcf1e497c4e744e1676022853b441377026e5e4f5dc76db6bd948432be4bb8, 59210 bytes) - H5.07
- `h5-10-broken-2-1.jpg` (514a655784f83b9769f3dc5680ae05f43d9c111d1b569e5003302298c39985cb, 67663 bytes) - H5.10
- `H5-10.jpg` (b14862d93ac27f6999ab5937214e7d3f8e09fa08a493f4ff86e706852dec5e81, 61800 bytes) - H5.10
- `h5-11-recovery-1.jpg` (19444bace8e6b16ba5d9dc077181534b8ada6fead06c55f7b031a1089a72e03f, 66802 bytes) - H5.11
- `H5-11.jpg` (895fbb2773c8fdf143495636710227d8b372f10044c4e2c85f55bab74a8a67cc, 67662 bytes) - H5.11
- `h5-13-clock-1-1.jpg` (d68d65317fb56fbd16285bef80188a779076a30900859bc8d5410b82319cefea, 56599 bytes) - H5.13
- `h5-13-clock-2-1.jpg` (d05b35ce5ee457dd65606399b2d632b1e4b21c782c2dd8502cd5f7125f74e67e, 55164 bytes) - H5.13
- `H5-13.jpg` (03f69145afdf635abaec0f38ae5f60150b7d47d5ab8538bc011591605317787c, 56011 bytes) - H5.13
- `h5-14-set-1.jpg` (57d0109b6c8712bffeb936a7779c137640712567a446e3b953a83a7906502fca, 65937 bytes) - H5.14
- `H5-14.jpg` (ebfd708a82f07303b4c5e2969f9693be76d29c6d307a954e1121a90d23298b07, 56594 bytes) - H5.14
- `H7-03.jpg` (4cceb19ee90c5a020fb7442de183596d1959710b05293ea981785b46090149ab, 54804 bytes) - H7.03
- `H7-04.jpg` (045a01f5f5ec1c69e96b70f1ddb0501933c7ba0351699f29c36e260fd61e23df, 59852 bytes) - H7.04
- `h8-02-log.txt` (d8fafe2c83cb83bc713b94071b0088520455d42a19176115ef9ecb746fcdb148, 309 bytes) - H8.02
- `h8-02-after-cut-1.jpg` (f2d5541219495978ddf2443836d11bb3f627bc59bdfc9ad47c51461c064650a1, 52476 bytes) - H8.02
- `h8-05-log.txt` (5ea14697c557bd7b091feeaa35993d9c696fe85467eae55e519fc1b1c16085a8, 434 bytes) - H8.05
- `h8-05-unset-1.jpg` (4edaa54d3c2a979fcf0aa4477c3dc6aac3d872f64b7ad7877c7d5ef76264648a, 56692 bytes) - H8.05
- `h8-04-log.txt` (5a4f1ec645e1c8f14821e75bc9a1812b9a62429ecee3c96567ef450b46f53a0b, 1006 bytes) - H8.04
- `h8-04-cafe-a-1.jpg` (57fa0f0846fcd2ac12a8f08c1f8103a16f151da39c289a6425d325931ac22257, 66364 bytes) - H8.04
- `h8-06-log.txt` (202f6177f790f2485af955419354a58637ffcfa4b6f3289ad8e4e1899f8b667e, 1659 bytes) - H8.06
- `h8-06-files-1.jpg` (28d8d982c69bda9b77b97dd73fdb73779c97b8079aeedcea093434b98e7f3ec9, 59253 bytes) - H8.06
- `h8-03-log.txt` (2ef4a51931772fbecca6edbe4c72482c37f0966fa200fb2bb6dcf1168215e4ab, 1483 bytes) - H8.03
- `h8-03-empty-1.jpg` (3b1e915b867e6aa0073a1c6f8e849ecd155286ffeff4bb8ca9e8b570f5e30df8, 67425 bytes) - H8.03
- `h7-06-all.txt` (d23bf5959521c1222b64861ab2d5c1543c7b5dcb9d9f393295a16df46e180d8d, 1195 bytes) - H7.06
- `h7-hour.jsonl` (d8d8a3b74f0f3c02eceec8af376e77c67ac07883b1bed5dfe1a7c726077dedaa, 1576 bytes) - H7.02
- `h7-05-meter.png` (305332fc3bd2537e8ce32047b0992323342024457aa3e448c64df7dda99745b7, 7085457 bytes) - H7.05
