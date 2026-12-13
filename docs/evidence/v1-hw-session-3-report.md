# Hardware bench session session-3

| Item | Value |
| --- | --- |
| Created | 2026-12-13T19:12:09Z |
| Repository commit | cd66cc28a50f2f2cd6852c657856a0abb787cca0 |
| Board | usb_serial=49a88fae7ca2f00b |
| Images | boardtest caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f<br>candidate 316c8dbded73c383d4c804100c5f8bd7bba6a70f05500ecd0f30d7ae0b7e68a1<br>p08 6c6cc65d87e225192a57c1bbc4a6683dca3104785355a04d5e10e101ee477509<br>stock f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc<br>stock-fs b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b |

## Summary

53 steps recorded: 52 passed, 1 failed, 0 skipped, 0 informational.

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
    "boardtest": "caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f",
    "candidate": "316c8dbded73c383d4c804100c5f8bd7bba6a70f05500ecd0f30d7ae0b7e68a1",
    "p08": "6c6cc65d87e225192a57c1bbc4a6683dca3104785355a04d5e10e101ee477509",
    "stock": "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc",
    "stock-fs": "b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b"
  }
}
```

`H0.02` data:
```json
{
  "audits": {
    "boardtest/uf2-layout.txt": "903ec73a0fd5c2ccb8cf8b58c97598c95abc5d02aa3bbb39fb7b5e3ec189cae9",
    "candidate/apps.txt": "53f2fb88470fb277a7c18574800d66472099ffc6349df840905e441eaeeb4384",
    "candidate/memory.txt": "46a2f0ed327175c2512d5c45ceebab8f713db1ac58aaebbdbb3ec572abd6271d",
    "p08/memory.txt": "b001858f0effb759d9902d8936affb18e28498a866fca5daace3cfc5e8136175",
    "p08/uf2-layout.txt": "c562534c7ab6721a5215c3543b515da655cba3630d7a8d392281d14e4f51ab6a"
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
    "104.20.23.154",
    "172.66.147.243"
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
| H2.04 | Screen, doubling and RTC drawn | PASS | The maintainer checked the screen: ZENIBA BOARD TEST, the date, the time advancing each second with RTC OK, six button boxes, square pixels, no tearing. Photo: 2026-12-13 19:23:18, RTC OK, boxes H A B C U D, IN 0 DMA 0, FRAME 35558. | P02 display, P02 RTC drawn |
| H2.05 | Buttons during transfers | PASS | The maintainer pressed A, B, C, UP, DOWN and HOME short and long, then tapped each five times as briefly as possible, for at least 60 s; every box turned green when pressed. Log: presses per button DOWN 11, UP 10, C 13, B 11, A 10, HOME 11; lost_taps=0, latency_us_max=2243, all during_transfer=1. | P02 buttons during transfer, P02 latency, P02 frame timing, P02 TE, P02 memory |

- `H2.02` checks: `ok psram: [psram] available=1 size=8388608 qmi_m0_timing=0x60007203 qmi_m1_timing=0x603e4302`; `ok psram test: [psram-test] offset=0x000000 length=8388608 errors=0 first_error=0x000000 write_us=187306 read_us=238749 write_kib_s=43735 read_kib_s=34312`; `ok clock: [clock] sys_hz=250000000 peri_hz=250000000 vreg_mv=1200 chip_rev=3 core=0 now_us=3899858`; `ok claims: [claims] dma=0x0001 pio0_sm=0x0 pio1_sm=0x1 pio2_sm=0x0 pio_gpio_base=0,16,0 irq_dma0=0 irq_dma1=1 irq_bank0=1`; `ok display hw: [display-hw] pio=1 sm=0 offset=30 gpio_base=16 clkdiv_x256=1536 dma=0 dma_irq=1 irq_core=0 te_gpio=21 te_irq=IO_IRQ_BANK0 backlight_pwm_slice=5 sys_hz_at_init=250000000`
- `H2.03` checks: `ok rtc set: [console] rtc set status=ok`
- `H2.04` checks: `ok operator: The maintainer checked the screen: ZENIBA BOARD TEST, the date, the time advancing each second with RTC OK, six button boxes, square pixels, no tearing. Photo: 2026-12-13 19:23:18, RTC OK, boxes H A B C U D, IN 0 DMA 0, FRAME 35558.`
- `H2.05` checks: `ok operator: The maintainer pressed A, B, C, UP, DOWN and HOME short and long, then tapped each five times as briefly as possible, for at least 60 s; every box turned green when pressed. Log: presses per button DOWN 11, UP 10, C 13, B 11, A 10, HOME 11; lost_taps=0, latency_us_max=2243, all during_transfer=1.`; `ok streaming press: [event] t_us=655960259 pressed=0x00 released=0x10 held=0x00 queued=0x00 lost=0x00 context=streaming display_before=streaming display_after=streaming frame_seq=38235 dma_busy_before=1 dma_busy_after=1 dma_chunks=0 during_transfer=1 latency_us=0`; `ok 10 s report: [input] gpio_mask=0x00400ec0 irq=IO_IRQ_BANK0 presses=0 edges=0 coalesced=0 late=0 resyncs=0 lost_taps=0 latency_us_last=0 latency_us_max=0 polls=91001319 poll_gap_us_max=1926816 raw=0x00`; `ok display report: [display] frames=36844 frame_us_last=7632 frame_us_min=7388 frame_us_max=7646 frame_us_avg=7632 irq_refill_us_max=11 irq_refill_us_per_frame=1087 te_waits=36844 te_wait_us_max=12506 te_timeouts=0 busy_rejections=0`; `ok memory: [sram] data_start=0x20000110 bss_end=0x2000becc static_bytes=48844 heap_limit=0x20080000 heap_used=0 stack=0x20081800-0x20082000 stack_status=ok stack_peak=1384`

`H2.01` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 1.4,
  "image": "boardtest",
  "sha256": "caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f",
  "uf2": "zenibaos-boardtest.uf2"
}
```

## H3

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H3.00 | Back to stock firmware for bench install | PASS |  |  |
| H3.01 | Record the LittleFS root and install the P08 provisioning (bench record, install) | PASS |  |  |
| H3.02 | Fixture serving with its own log for P08 | PASS |  |  |
| H3.03 | Flash the P08 image | PASS |  |  |
| H3.10 | HF1: a tap that no poll sees still arrives | PASS | The maintainer tapped A once on TAP A ONCE and saw DONE. Log: IRQTEST tap_us=170343, one event mask 0x10, end presses=1 resyncs=0 lost=0. | HF1 button edges, P08 controls |
| H3.11 | HF5, HF6: taps made at the pin and the backlight after a soft reset | PASS |  | HF5 buttons, HF6 backlight |
| H3.04 | Soft run 1 | PASS | Run p820886e08: RESULT PASS 55/55; A latency 50.6 ms; HOME latched during the callback and preempted the queue (2 of 8 queued). The run took 56 s (66-72 s on the pre-HF14 image). | P08 replace, P08 controls |
| H3.05 | Soft run 2 | PASS | Run p884cedde8: RESULT PASS 55/55; A latency 52.6 ms; HOME latched during the callback and preempted the queue (2 of 8 queued). |  |
| H3.06 | Soft run 3 | PASS | Run p896a021db: RESULT PASS 55/55; A latency 20.9 ms; HOME latched during the callback and preempted the queue (2 of 8 queued). |  |
| H3.07 | Cold run | PASS | Run p84fa28c26: power_on_run=1 after USB out 13 s with the LiPo out (kernel: disconnect 20:34:50, device back 20:35:03; RTC sync 'unset', clock set by the bench), then one hard reset. RESULT PASS 55/55; A latency 23.7 ms; HOME latched during the callback and preempted the queue (1 of 8 queued). | P08 memory cold run |
| H3.08 | Correlate the four runs | PASS |  | P08 one timeline, P08 radio gaps, P08 memory |
| H3.09 | Back to stock and restore the LittleFS (bench restore) | PASS |  |  |

- `H3.10` checks: `ok operator: The maintainer tapped A once on TAP A ONCE and saw DONE. Log: IRQTEST tap_us=170343, one event mask 0x10, end presses=1 resyncs=0 lost=0.`
- `H3.04` checks: `ok operator: Run p820886e08: RESULT PASS 55/55; A latency 50.6 ms; HOME latched during the callback and preempted the queue (2 of 8 queued). The run took 56 s (66-72 s on the pre-HF14 image).`; `ok result: P08   56107 ms RESULT PASS 55/55 checks passed`; `ok end: P08   56107 ms END run=p820886e08`
- `H3.05` checks: `ok operator: Run p884cedde8: RESULT PASS 55/55; A latency 52.6 ms; HOME latched during the callback and preempted the queue (2 of 8 queued).`; `ok result: P08   55939 ms RESULT PASS 55/55 checks passed`; `ok end: P08   55939 ms END run=p884cedde8`
- `H3.06` checks: `ok operator: Run p896a021db: RESULT PASS 55/55; A latency 20.9 ms; HOME latched during the callback and preempted the queue (2 of 8 queued).`; `ok result: P08   54744 ms RESULT PASS 55/55 checks passed`; `ok end: P08   54744 ms END run=p896a021db`
- `H3.07` checks: `ok operator: Run p84fa28c26: power_on_run=1 after USB out 13 s with the LiPo out (kernel: disconnect 20:34:50, device back 20:35:03; RTC sync 'unset', clock set by the bench), then one hard reset. RESULT PASS 55/55; A latency 23.7 ms; HOME latched during the callback and preempted the queue (1 of 8 queued).`; `ok cold: P08   28913 ms BEGIN run=p84fa28c26 power_on_run=1 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)`; `ok result: P08   85471 ms RESULT PASS 55/55 checks passed`; `ok end: P08   85472 ms END run=p84fa28c26`

`H3.00` data:
```json
{
  "entered_boot_rom": "already in the boot ROM",
  "flash_s": 30.1,
  "image": "stock",
  "operator": "The maintainer held HOME, pressed and released RESET and released HOME; the host saw the RP2350 boot device (2e8a:000f).",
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
  "flash_s": 25.7,
  "image": "p08",
  "sha256": "6c6cc65d87e225192a57c1bbc4a6683dca3104785355a04d5e10e101ee477509",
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
      28203159,
      28874163,
      0,
      0
    ]
  ],
  "lost": 0,
  "ok": true,
  "presses": 1,
  "script_offset": 204699,
  "tap_ms": 170.3
}
```

`H3.11` data:
```json
{
  "backlight": 1,
  "inits": 2,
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
  "lines": 228
}
```

`H3.05` data:
```json
{
  "capture": "p08-run2.log",
  "lines": 228
}
```

`H3.06` data:
```json
{
  "capture": "p08-run3.log",
  "lines": 228
}
```

`H3.07` data:
```json
{
  "capture": "p08-run4.log",
  "lines": 222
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
      "BEGIN run=p820886e08 power_on_run=3 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T19:28:05 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7513",
      "BOARD frame_us_min=7395",
      "BOARD frames=22",
      "BOARD inits=3",
      "BOARD latency_us_max=1187490",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=26810152",
      "BOARD presses=13",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=10",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=577",
      "BOARD rtc_reads=18",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2116",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222876",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=911 gap_us_max=1581048 gap_active_us_max=94149 gaps_over_20ms=910 gaps_over_50ms=700 gaps_over_100ms=2 poll_us_max=547856 join_ms=0",
      "RADIO dispatch callback0_us_max=1500572 callback1_us_max=261088 gc_stopped0_us_max=26235 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=3 samples=453 sample_ms=100 static=222876 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2116 arena_end=2116 arena_max_since_power_on=2116 heap_region=2048 stack0_watermark=4776",
      "MEM psram size=8388608 samples=911 gc_heap=8259072 gc_used_begin=79520 gc_used_max=5677600 gc_used_end=2032864 gc_used_after_collect=62048 runtime_gc_used_max=5677536 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run2": [
      "BEGIN run=p884cedde8 power_on_run=4 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T19:30:13 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7513",
      "BOARD frame_us_min=7395",
      "BOARD frames=33",
      "BOARD inits=4",
      "BOARD latency_us_max=1187490",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=72874504",
      "BOARD presses=15",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=66",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=577",
      "BOARD rtc_reads=28",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2116",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222876",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=909 gap_us_max=1580736 gap_active_us_max=92909 gaps_over_20ms=908 gaps_over_50ms=581 gaps_over_100ms=2 poll_us_max=568776 join_ms=7520",
      "RADIO dispatch callback0_us_max=1500522 callback1_us_max=301837 gc_stopped0_us_max=26360 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=4 samples=439 sample_ms=100 static=222876 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2116 arena_end=2116 arena_max_since_power_on=2116 heap_region=2048 stack0_watermark=4456",
      "MEM psram size=8388608 samples=909 gc_heap=8259072 gc_used_begin=79520 gc_used_max=6013696 gc_used_end=2676448 gc_used_after_collect=62016 runtime_gc_used_max=6013632 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run3": [
      "BEGIN run=p896a021db power_on_run=5 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T19:31:34 status=0 utc_year=2026",
      "BOARD busy=2",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7513",
      "BOARD frame_us_min=7395",
      "BOARD frames=44",
      "BOARD inits=5",
      "BOARD latency_us_max=1187490",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=72874504",
      "BOARD presses=17",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=66",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=577",
      "BOARD rtc_reads=38",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2116",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222876",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=885 gap_us_max=1580335 gap_active_us_max=93489 gaps_over_20ms=884 gaps_over_50ms=541 gaps_over_100ms=2 poll_us_max=579147 join_ms=6078",
      "RADIO dispatch callback0_us_max=1500309 callback1_us_max=261234 gc_stopped0_us_max=26361 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=5 samples=429 sample_ms=100 static=222876 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2116 arena_end=2116 arena_max_since_power_on=2116 heap_region=2048 stack0_watermark=4776",
      "MEM psram size=8388608 samples=885 gc_heap=8259072 gc_used_begin=79520 gc_used_max=6089856 gc_used_end=2805824 gc_used_after_collect=62016 runtime_gc_used_max=6089792 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-run4": [
      "BEGIN run=p84fa28c26 power_on_run=1 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08 on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T19:35:46 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7526",
      "BOARD frame_us_min=7399",
      "BOARD frames=12",
      "BOARD inits=1",
      "BOARD latency_us_max=336038",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1627433",
      "BOARD presses=3",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=62",
      "BOARD resyncs=1",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=326",
      "BOARD rtc_reads=11",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2116",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=222876",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=932 gap_us_max=1580424 gap_active_us_max=94214 gaps_over_20ms=931 gaps_over_50ms=555 gaps_over_100ms=2 poll_us_max=574986 join_ms=8621",
      "RADIO dispatch callback0_us_max=1500058 callback1_us_max=302010 gc_stopped0_us_max=26327 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=1 samples=447 sample_ms=100 static=222876 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2116 arena_end=2116 arena_max_since_power_on=2116 heap_region=2048 stack0_watermark=4808",
      "MEM psram size=8388608 samples=932 gc_heap=8259072 gc_used_begin=79456 gc_used_max=6092192 gc_used_end=6092192 gc_used_after_collect=62016 runtime_gc_used_max=6040992 stack1_watermark=2016",
      "RESULT PASS 55/55 checks passed"
    ]
  }
}
```

`H3.09` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 30.5,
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
| H4.02 | Format settings volume from recovery | PASS | Launcher > Storage and recovery > Format settings volume. Photo at 2/3: 'ERASE? SETTINGS. This erases every file on the settings volume (boot apps, device preferences). Press B three times to erase. A, C, UP or DOWN cancels.' After the third B the maintainer read 'Boot apps and preferences erased. Apps kept.' | S03 format private, U01 confirmation |
| H4.07 | Put the stock files back on the public volume | PASS |  | S05 copy throughput |
| H4.06 | HF4: punctuation in the launcher and in recovery | PASS | Maintainer: no solid blocks in the launcher (iss_tracker selected, invalid tag with colon, parentheses, underscores, periods) or in Storage and recovery (App volume: mounted, Settings: mounted). Photos agree. | HF4 glyphs, U01 legibility |

- `H4.01` checks: `ok private unmounted: ZenibaOS: boot selection foreground=None worker=None (default, private volume not mounted)`; `ok launcher: ZenibaOS: launcher: 18 packages (scanned)`
- `H4.02` checks: `ok operator: Launcher > Storage and recovery > Format settings volume. Photo at 2/3: 'ERASE? SETTINGS. This erases every file on the settings volume (boot apps, device preferences). Press B three times to erase. A, C, UP or DOWN cancels.' After the third B the maintainer read 'Boot apps and preferences erased. Apps kept.'`
- `H4.06` checks: `ok operator: Maintainer: no solid blocks in the launcher (iss_tracker selected, invalid tag with colon, parentheses, underscores, periods) or in Storage and recovery (App volume: mounted, Settings: mounted). Photos agree.`

`H4.01` data:
```json
{
  "entered_boot_rom": "machine.bootloader()",
  "flash_s": 28.5,
  "image": "candidate",
  "sha256": "316c8dbded73c383d4c804100c5f8bd7bba6a70f05500ecd0f30d7ae0b7e68a1",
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
  "copy_s": 7.0,
  "removed": 5
}
```

## H5

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H5.01 | Install clock and minutely over USB, eject | PASS |  | U04 real USB copy, S05 copy and eject, U01 disk screen |
| H5.02 | Boot apps: clock and minutely | PASS | Maintainer saved FG clock, WK minutely before the step was started (bench operator error; line at t=1797191347). A repeat save said 'Unchanged; nothing written.' (photo h502-bootapps.jpg). Within the step: worker set to none and saved, then back to minutely and saved; page shows Saved FG: clock, Saved WK: minutely (photo h502-bootapps-1.jpg). | U03 boot selectors |
| H5.03 | Reset: the defaults start | FAIL (earlier: FAIL) |  | U01 boot order, U01 join after foreground, S06 boot reader |
| H5.04 | The clock draws the time; the worker fetches | PASS | Maintainer: HH:MM, seconds advancing, date shown. Photo: 19:59 :52 Sun 2026-12-13 UTC+00:00, taken between 19:59:51.8 and 19:59:53.8 host UTC; offset 0 +/- 1 s. | U04 HTTPS with ca.der, U03 RTC |
| H5.05 | HOME opens the launcher with the clock held | PASS | Maintainer: launcher opened, worker minutely under the title bar. Photo: Worker: Minutely, Net: up, clock tagged FG. HF13/HF14 re-check: no slow-hook line after the Home hook (session 3a logged 136 ms). | U02 Home, U02 Home hook |
| H5.06 | Processes stops the worker | PASS | Maintainer: Processes showed FG clock held and WK minutely; after DOWN and B the worker slot is free. Photo (after B): FG clock held, instance #1; WK - free; 'Stopped #1'. No photo was taken before the stop. | U02 Processes, U02 stop times |
| H5.07 | Files deletes the minutely package | PASS | Maintainer: question first, then the launcher saying Deleted minutely with Files still selected. Photo: 'Deleted minutely', 'Worker: Minutely stopped', row 20/24 Files selected (HF12 re-check: selection stays on Files, not Screen off). Log: deleted package minutely; 17 packages. | U03 delete, U03 real-size delete |
| H5.08 | Reset: the clock alone | PASS |  | U03 selection survives reset |
| H5.09 | Break the clock with a half copy | PASS |  |  |
| H5.10 | The broken clock returns to the launcher | PASS | Maintainer: launcher with 'clock failed to start' and a reason; USB disk mode and Storage and recovery listed. Photo: 'clock failed to start: AttributeError', rows Files, Screen off, Sleep, USB disk mode, Storage and recovery (selected, 24/24). | U01 broken foreground |
| H5.11 | C held at start: nothing starts | PASS | Maintainer: recovery shown, no app started. Photo: RECOVERY 'C was held at start: saved apps were not started.', App volume: mounted, Settings: mounted. Log: recovery gesture (C held): saved apps not started. | U01 recovery with broken app |
| H5.12 | Repair the clock over USB | PASS |  | U05 repair, S05 repair |
| H5.13 | The repaired clock is the default | PASS | Maintainer: clock shown, seconds advancing. Photo: 20:08 :36 Sun 2026-12-13, taken between 20:08:35 and 20:08:37 host UTC. | U05 integrated workflow |
| H5.14 | HF2: Set clock sets both clocks | PASS | Maintainer: SET CLOCK, then 'Clock set to ...'. Path on this image: Settings > Date & time > Set manually (the bench text still says Set clock; same SET CLOCK screen and keys). Photo: 'Clock set to 2026-12-13 21:09:33.' (hour +1 from 20:09). | HF2 rtc_set, U03 rtc_set |

Earlier attempts:

- `H5.03` attempt 1, FAIL: worker first: not seen: /^ZenibaOS: worker [Mm]inutely spawned as instance \d+/; foreground: not seen: /^ZenibaOS: foreground clock launched as instance \d+/

- `H5.01` checks: `ok launcher scan: ZenibaOS: launcher: 18 packages (scanned)`
- `H5.02` checks: `ok operator: Maintainer saved FG clock, WK minutely before the step was started (bench operator error; line at t=1797191347). A repeat save said 'Unchanged; nothing written.' (photo h502-bootapps.jpg). Within the step: worker set to none and saved, then back to minutely and saved; page shows Saved FG: clock, Saved WK: minutely (photo h502-bootapps-1.jpg).`; `ok saved pair: ZenibaOS: boot apps saved foreground='clock' worker='minutely'`
- `H5.03` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker='minutely' (saved)`; `MISS worker first: not seen: /^ZenibaOS: worker [Mm]inutely spawned as instance \d+/`; `MISS foreground: not seen: /^ZenibaOS: foreground clock launched as instance \d+/`; `ok join after fg: ZenibaOS: Wi-Fi join started`
- `H5.04` checks: `ok operator: Maintainer: HH:MM, seconds advancing, date shown. Photo: 19:59 :52 Sun 2026-12-13 UTC+00:00, taken between 19:59:51.8 and 19:59:53.8 host UTC; offset 0 +/- 1 s.`
- `H5.05` checks: `ok operator: Maintainer: launcher opened, worker minutely under the title bar. Photo: Worker: Minutely, Net: up, clock tagged FG. HF13/HF14 re-check: no slow-hook line after the Home hook (session 3a logged 136 ms).`; `ok home hook: ZenibaOS: procman: Home gen=1 queued=0 free=3879040 alloc=4380032`
- `H5.06` checks: `ok operator: Maintainer: Processes showed FG clock held and WK minutely; after DOWN and B the worker slot is free. Photo (after B): FG clock held, instance #1; WK - free; 'Stopped #1'. No photo was taken before the stop.`; `ok stop: ZenibaOS: worker Minutely stopped`
- `H5.07` checks: `ok operator: Maintainer: question first, then the launcher saying Deleted minutely with Files still selected. Photo: 'Deleted minutely', 'Worker: Minutely stopped', row 20/24 Files selected (HF12 re-check: selection stays on Files, not Screen off). Log: deleted package minutely; 17 packages.`
- `H5.08` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker=None (saved)`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`
- `H5.09` checks: `ok failure: ZenibaOS: foreground clock failed to start: AttributeError`
- `H5.10` checks: `ok operator: Maintainer: launcher with 'clock failed to start' and a reason; USB disk mode and Storage and recovery listed. Photo: 'clock failed to start: AttributeError', rows Files, Screen off, Sleep, USB disk mode, Storage and recovery (selected, 24/24).`
- `H5.11` checks: `ok operator: Maintainer: recovery shown, no app started. Photo: RECOVERY 'C was held at start: saved apps were not started.', App volume: mounted, Settings: mounted. Log: recovery gesture (C held): saved apps not started.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H5.12` checks: `ok clock back: ZenibaOS: foreground clock launched as instance 1`
- `H5.13` checks: `ok operator: Maintainer: clock shown, seconds advancing. Photo: 20:08 :36 Sun 2026-12-13, taken between 20:08:35 and 20:08:37 host UTC.`
- `H5.14` checks: `ok operator: Maintainer: SET CLOCK, then 'Clock set to ...'. Path on this image: Settings > Date & time > Set manually (the bench text still says Set clock; same SET CLOCK screen and keys). Photo: 'Clock set to 2026-12-13 21:09:33.' (hour +1 from 20:09).`; `ok set: ZenibaOS: clock set to 2026-12-13 21:09:33 UTC`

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
    "aon": "2026-12-13 20:00:00",
    "aon_minus_rtc_s": 0,
    "rtc": "2026-12-13 20:00:00",
    "rtc_offset_s": -0.5,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "dns_queries_example.com": 0,
  "worker_latest": {
    "body_digest": "d1f208c2",
    "seq": 6,
    "status": 0,
    "t_mono": 317372
  },
  "worker_starts_ms": [
    1947,
    65978,
    125979,
    190978,
    250979,
    315979
  ]
}
```

`H5.09` data:
```json
{
  "of": 2712,
  "truncated_bytes": 1356
}
```

`H5.12` data:
```json
{
  "clock_sha256": "864b73ff46dcbc98c56ce2b0b8a05a9154012730b5ed51545343383cf6bcef20"
}
```

`H5.14` data:
```json
{
  "after_restore": {
    "aon": "2026-12-13 20:10:12",
    "aon_minus_rtc_s": 0,
    "rtc": "2026-12-13 20:10:12",
    "rtc_offset_s": -0.4,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "after_set": {
    "aon": "2026-12-13 21:09:51",
    "aon_minus_rtc_s": -1,
    "rtc": "2026-12-13 21:09:52",
    "rtc_offset_s": 3579.9,
    "status": 0,
    "sync": "copied-from-pcf85063a"
  },
  "set_by_wearer": "2026-12-13 21:09:33 UTC"
}
```

## H6

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H6.01 | P08 on the candidate: record its private volume and install the provisioning | PASS |  |  |
| H6.02 | Recovery boot before the gate | PASS | Maintainer: recovery screen with 'C was held at start'. |  |
| H6.03 | P08 on the candidate, run 1 | PASS | Run p8e0dd262a: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps. | U05 P08 repeat, U05 callback duration, U05 radio gaps |
| H6.04 | P08 on the candidate, run 2 | PASS | Run p840d496b9: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps. | U05 P08 repeat |
| H6.05 | P08 on the candidate, run 3 | PASS | Run p84c94bc5f: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps. | U05 P08 repeat |
| H6.06 | Cold boot into recovery | PASS (earlier: PASS) | Retry after HOME timing miss. USB absent 22:18:21–22:18:39 (18 s), RTC set within 0.3 s of host. Operator confirmed recovery after tones and C-held reset at 22:18:55. |  |
| H6.07 | P08 on the candidate, cold run | PASS (earlier: FAIL) | Cold retry p84bdc85f4 passed 55/55. A and HOME registered on cue. | U05 P08 repeat, U05 memory peaks |
| H6.08 | Correlate the four runs on the candidate | PASS |  | U05 P08 repeat, U05 radio gaps, U05 memory peaks |
| H6.10 | Put the candidate's private volume back (bench restore) | PASS |  |  |
| H6.13 | Put clock and minutely back as the defaults | PASS |  |  |

Earlier attempts:

- `H6.06` attempt 1, PASS: Kernel USB disconnect 22:11:53 to reconnect 22:12:07 (14 s). Webcam showed clock not set after power-up. Host set RTC (offset -0.3 s), then operator held C through RESET and confirmed recovery.
- `H6.07` attempt 1, FAIL: p873b4206b 54/55. HOME press at 64330807 us, 20244 us after callback ended at 64310563 us. Outside the required window. operator: p873b4206b 54/55. HOME press at 64330807 us, 20244 us after callback ended at 64310563 us. Outside the required window.; result: not seen: /P08 .* RESULT PASS/; failure line: P08   65364 ms RESULT FAIL 54/55 checks passed failed: home-latched-during-callback

- `H6.02` checks: `ok operator: Maintainer: recovery screen with 'C was held at start'.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H6.03` checks: `ok operator: Run p8e0dd262a: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps.`; `ok result: P08   56081 ms RESULT PASS 55/55 checks passed`; `ok end: P08   56082 ms END run=p8e0dd262a`
- `H6.04` checks: `ok operator: Run p840d496b9: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps.`; `ok result: P08   52448 ms RESULT PASS 55/55 checks passed`; `ok end: P08   52448 ms END run=p840d496b9`
- `H6.05` checks: `ok operator: Run p84c94bc5f: RESULT PASS 55/55. Maintainer pressed A at the long tone and HOME at the three beeps.`; `ok result: P08   52347 ms RESULT PASS 55/55 checks passed`; `ok end: P08   52348 ms END run=p84c94bc5f`
- `H6.06` checks: `ok operator: Retry after HOME timing miss. USB absent 22:18:21–22:18:39 (18 s), RTC set within 0.3 s of host. Operator confirmed recovery after tones and C-held reset at 22:18:55.`; `ok gesture: ZenibaOS: recovery gesture (C held): saved apps not started`
- `H6.07` checks: `ok operator: Cold retry p84bdc85f4 passed 55/55. A and HOME registered on cue.`; `ok result: P08   56102 ms RESULT PASS 55/55 checks passed`; `ok end: P08   56102 ms END run=p84bdc85f4`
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
  "lines": 233,
  "started": "after the recovery boot"
}
```

`H6.04` data:
```json
{
  "capture": "p08-cand2.log",
  "lines": 232,
  "started": "on a fresh interpreter"
}
```

`H6.05` data:
```json
{
  "capture": "p08-cand3.log",
  "lines": 232,
  "started": "on a fresh interpreter"
}
```

`H6.07` data:
```json
{
  "capture": "p08-cand4.log",
  "lines": 233,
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
      "BEGIN run=p8e0dd262a power_on_run=2 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T20:12:01 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7583",
      "BOARD frame_us_min=7400",
      "BOARD frames=12",
      "BOARD inits=2",
      "BOARD latency_us_max=412963",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1760639",
      "BOARD presses=2",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=293",
      "BOARD rtc_reads=11",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2516",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=230668",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=930 gap_us_max=1541206 gap_active_us_max=94848 gaps_over_20ms=929 gaps_over_50ms=420 gaps_over_100ms=2 poll_us_max=531560 join_ms=8650",
      "RADIO dispatch callback0_us_max=1500557 callback1_us_max=259196 gc_stopped0_us_max=26864 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=2 samples=438 sample_ms=100 static=230668 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2516 arena_end=2516 arena_max_since_power_on=2516 heap_region=2048 stack0_watermark=4752",
      "MEM psram size=8388608 samples=930 gc_heap=8259072 gc_used_begin=107744 gc_used_max=6259744 gc_used_end=6259744 gc_used_after_collect=80512 runtime_gc_used_max=6212512 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand2": [
      "BEGIN run=p840d496b9 power_on_run=3 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T20:13:50 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7583",
      "BOARD frame_us_min=7400",
      "BOARD frames=23",
      "BOARD inits=3",
      "BOARD latency_us_max=489711",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=53788959",
      "BOARD presses=4",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=9",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=293",
      "BOARD rtc_reads=21",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2516",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=230668",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=877 gap_us_max=1541615 gap_active_us_max=94660 gaps_over_20ms=876 gaps_over_50ms=410 gaps_over_100ms=2 poll_us_max=550013 join_ms=5927",
      "RADIO dispatch callback0_us_max=1500430 callback1_us_max=247841 gc_stopped0_us_max=26618 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=3 samples=415 sample_ms=100 static=230668 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2516 arena_end=2516 arena_max_since_power_on=2516 heap_region=2048 stack0_watermark=4784",
      "MEM psram size=8388608 samples=877 gc_heap=8259072 gc_used_begin=91936 gc_used_max=6198688 gc_used_end=6198688 gc_used_after_collect=68288 runtime_gc_used_max=6151840 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand3": [
      "BEGIN run=p84c94bc5f power_on_run=4 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T20:15:42 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7583",
      "BOARD frame_us_min=7400",
      "BOARD frames=34",
      "BOARD inits=4",
      "BOARD latency_us_max=534072",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=60907439",
      "BOARD presses=6",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=10",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=293",
      "BOARD rtc_reads=31",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2516",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=230668",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=877 gap_us_max=1541668 gap_active_us_max=90891 gaps_over_20ms=876 gaps_over_50ms=431 gaps_over_100ms=2 poll_us_max=511856 join_ms=5874",
      "RADIO dispatch callback0_us_max=1500570 callback1_us_max=302107 gc_stopped0_us_max=26594 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=4 samples=414 sample_ms=100 static=230668 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2516 arena_end=2516 arena_max_since_power_on=2516 heap_region=2048 stack0_watermark=4656",
      "MEM psram size=8388608 samples=877 gc_heap=8259072 gc_used_begin=91936 gc_used_max=6274816 gc_used_end=6274816 gc_used_after_collect=68288 runtime_gc_used_max=6227968 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ],
    "p08-cand4": [
      "BEGIN run=p84bdc85f4 power_on_run=2 release=1.29.0 version=bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23 (GNU 13.3.1 MinSizeRel)",
      "BOARD init rtc=0 display=0 rtc_now=2026-12-13T21:19:20 status=0 utc_year=2026",
      "BOARD busy=0",
      "BOARD dma_claimed=7",
      "BOARD frame_us_max=7569",
      "BOARD frame_us_min=7400",
      "BOARD frames=12",
      "BOARD inits=2",
      "BOARD latency_us_max=772487",
      "BOARD lost_taps=0",
      "BOARD pio1_base=16",
      "BOARD pio1_sm=1",
      "BOARD poll_gap_us_max=1749646",
      "BOARD presses=2",
      "BOARD psram_size=8388608",
      "BOARD refill_us_max=11",
      "BOARD resyncs=0",
      "BOARD rtc_errors=0",
      "BOARD rtc_read_us_max=588",
      "BOARD rtc_reads=11",
      "BOARD sram_heap_limit=2048",
      "BOARD sram_malloc_peak=2516",
      "BOARD sram_malloc_used=1100",
      "BOARD sram_static=230668",
      "BOARD sys_hz=250000000",
      "BOARD te_timeouts=0",
      "BOARD vreg_mv=1200",
      "RADIO service polls=929 gap_us_max=1541058 gap_active_us_max=105725 gaps_over_20ms=928 gaps_over_50ms=422 gaps_over_100ms=2 poll_us_max=550024 join_ms=8563",
      "RADIO dispatch callback0_us_max=1500396 callback1_us_max=246694 gc_stopped0_us_max=26883 gc_stopped1_us_max=0",
      "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, not CYW43 driver servicing",
      "LIMIT association sampled: the link is read at each service poll, a drop shorter than gap_active_us_max can go unseen",
      "MEM sram power_on_run=2 samples=435 sample_ms=100 static=230668 malloc_live_begin=1100 malloc_live_max=1100 malloc_live_end=1100 arena_begin=2516 arena_end=2516 arena_max_since_power_on=2516 heap_region=2048 stack0_watermark=4840",
      "MEM psram size=8388608 samples=929 gc_heap=8259072 gc_used_begin=107744 gc_used_max=6250880 gc_used_end=6250880 gc_used_after_collect=80512 runtime_gc_used_max=6202880 stack1_watermark=2024",
      "RESULT PASS 55/55 checks passed"
    ]
  }
}
```

`H6.10` data:
```json
{
  "restore": "verified"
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

## Attachments

- `h204-boardtest-1.jpg` (5d4a00572c5fde841150913b5ee56c8840677f2d343a7c3e540170b626116b27, 74394 bytes) - H2.04
- `H2-04.jpg` (da62fc0bd5c20abd904fd3706fcb161ee0aeb172a08272e53e592e8d1d8172cb, 75280 bytes) - H2.04
- `h402-confirm-1.jpg` (098cd011d51c20e2cbf2ce30b6d03c61ec9976f1945d28298db4f0857458c41c, 79458 bytes) - H4.02
- `H4-02.jpg` (26702bdaab6a86d9dca8af8132498f2e48ac0c22eaf73f5e67c0ec81407a26d4, 81922 bytes) - H4.02
- `h406-launcher-1.jpg` (ad2c02d44c9dd45bf79a45b698a75a15c89f52c01f091042a32428773dc8e902, 67906 bytes) - H4.06
- `h406-recovery-1.jpg` (e4f0a17a63fd73c72c56077c6c9fdc2af35dd3466dbc353db3d6dc42bf82b907, 73037 bytes) - H4.06
- `H4-06.jpg` (c64d9c17f79a1c2f1d8fde22209413267c47146224d22edc35500b1fd83b1612, 70694 bytes) - H4.06
- `h502-bootapps-1-1.jpg` (92d47302796779057088d6dffdeae9e25fe09b300cd0fcf70332b316db868772, 93329 bytes) - H5.02
- `h502-bootapps-2.jpg` (24b5819d46ad707f0d54a0f6c30aa428cd1ed3f90591fb624d0ba8c1335c43a5, 79951 bytes) - H5.02
- `H5-02.jpg` (02351c3c8404b60f019e771cdfd8633726c9f35cbb24d1c60781111414ddb31d, 89314 bytes) - H5.02
- `h504-clock-1.jpg` (58caebd4d8462b96976a2d226ca2c462228845d8c366b8422eefe8407955de4f, 80307 bytes) - H5.04
- `H5-04.jpg` (b2087da049b5034e05a33859c1e6e66fec57de06693503741807f556f27ec78e, 80278 bytes) - H5.04
- `h505-launcher-1.jpg` (4c6443e587be9b61f70af9783b8be1a267d8865b790fff26d3d42cff94310bd8, 94115 bytes) - H5.05
- `H5-05.jpg` (170d152b798315227839c557ac18e478faa1adb00425b88005c466760b6a670f, 98509 bytes) - H5.05
- `h506-processes-1.jpg` (51438cb90cc72110b4eedc18cfae03f9d7b0e178ded1b42064d21f3844f7949e, 85546 bytes) - H5.06
- `H5-06.jpg` (dfe9acf2c6de6efbea2ceffdc8a93b6c8293cb5b7c6d45b42e346f1d18f4cfab, 85565 bytes) - H5.06
- `h507-deleted-1.jpg` (0e22c77a1426cd2a45a8feae4684941a3bfff803ca6f7dfae62c6549c535dcb5, 94832 bytes) - H5.07
- `H5-07.jpg` (367834796eab65691f10a1c79a4e47aef4751941150a6ba0717c0e8eb60e9edd, 90091 bytes) - H5.07
- `h510-broken-1.jpg` (77751968ce130325ec8697eef40e561efa9ccfe9e765d5be47259ea7a4b2b175, 89068 bytes) - H5.10
- `H5-10.jpg` (9f4d84f758fd24a0df0d85736e1245e510d5f8e95a404b69341630a39048aa78, 90711 bytes) - H5.10
- `h511-recovery-1.jpg` (6b6011fbea54478cd34214cbb02b54bcb3cc5a1707a4323271ec3cd3b313e77f, 83924 bytes) - H5.11
- `H5-11.jpg` (47ad497d1b94f4a211497116cbaabbff458733ee289dd4f690087b0c84196397, 80257 bytes) - H5.11
- `h513-clock-1.jpg` (0eff387485111c80268a4edf324379170e6354e94bb7dae06c9940d74c639d1e, 80361 bytes) - H5.13
- `H5-13.jpg` (878733e3f35941fe58ffb22af88d9d93e5cad3758b2b20ba4a359181d663f0ec, 81052 bytes) - H5.13
- `h514-clockset-1.jpg` (a175c47b6daff016bc0e36ac2fd6473badfaff5d4d9da83f90496af4fea150de, 89943 bytes) - H5.14
- `H5-14.jpg` (c3513b95c2963de4dcc5d96441f4fe9cf511d1dae20cadd123038a8ef810c12a, 85110 bytes) - H5.14
