# Hardware bench session session-3-hf15

| Item | Value |
| --- | --- |
| Created | 2026-12-13T21:23:13Z |
| Repository commit | a962037f74f1811a5c234ce99cdf42eefc9ba80a (dirty tree) |
| Board | usb_serial=49a88fae7ca2f00b |
| Images | boardtest caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f<br>candidate 26ea7b5e77d4c20dcb8dffdab852c3295ed2c8f5e2f370c77fdfe04f9a7e041a<br>p08 783b05ba89e52ac522cd64e57f051bdb85dcbca99eeaada7dcfb5d322ffecfb4<br>stock f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc<br>stock-fs b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b |

## Summary

13 steps recorded: 13 passed, 0 failed, 0 skipped, 0 informational.

## H0

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H0.01 | Build the images and check their digests | PASS |  |  |
| H0.02 | Build the image audits and keep their reports | PASS |  |  |

`H0.01` data:
```json
{
  "images": {
    "boardtest": "caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f",
    "candidate": "26ea7b5e77d4c20dcb8dffdab852c3295ed2c8f5e2f370c77fdfe04f9a7e041a",
    "p08": "783b05ba89e52ac522cd64e57f051bdb85dcbca99eeaada7dcfb5d322ffecfb4",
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
    "candidate/memory.txt": "e937e30d91c28cd0da8ed99d55f87a28990043be70ae6bad307d9c0ab8d8a1ea",
    "p08/memory.txt": "bfb818a0e6f89e262a5ca3289473573513521ba28a29f6dcb6f48b60595caf99",
    "p08/uf2-layout.txt": "9895b4d37b177de6e0ee79622f2a0464e38cf5b738e3e5662bd7c47d72345623"
  }
}
```

## H5

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H5.08 | Reset: the clock alone | PASS |  | U03 selection survives reset |
| H5.09 | Break the clock with a half copy | PASS |  |  |
| H5.12 | Repair the clock over USB | PASS |  | U05 repair, S05 repair |
| H5.02 | Boot apps: clock and minutely | PASS | Operator confirmed saved clock and minutely. | U03 boot selectors |
| H5.03 | Reset: the defaults start | PASS |  | U01 boot order, U01 join after foreground, S06 boot reader |

- `H5.08` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker=None (saved)`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`
- `H5.09` checks: `ok failure: ZenibaOS: foreground clock failed to start: AttributeError`
- `H5.12` checks: `ok clock back: ZenibaOS: foreground clock launched as instance 1`
- `H5.02` checks: `ok operator: Operator confirmed saved clock and minutely.`; `ok saved pair: ZenibaOS: boot apps saved foreground='clock' worker='minutely'`
- `H5.03` checks: `ok boot log: ZenibaOS: boot selection foreground='clock' worker='minutely' (saved)`; `ok worker first: ZenibaOS: worker Minutely spawned as instance 1`; `ok foreground: ZenibaOS: foreground clock launched as instance 1`; `ok join after fg: ZenibaOS: Wi-Fi join started`; `ok in this order: lines [20, 22, 23, 24]`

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

## H6

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H6.13 | Put clock and minutely back as the defaults | PASS |  |  |

- `H6.13` checks: `ok defaults: ZenibaOS: foreground clock launched as instance 1`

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
    "clock (1 files)",
    "minutely (2 files)"
  ],
  "verified_on_badge": 4
}
```

## H7

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H7.06 | Wi-Fi leave and rejoin: 60 s and 180 s outages, and a boot with the hotspot off | PASS |  | U04 rejoin, U01 join |
| H7.07 | Home to the launcher's frame, on the badge's clock | PASS |  | U02 Home to launcher |
| H7.08 | A foreground held for ten minutes | PASS |  | U02 held memory |
| H7.09 | 200 DOWN presses at the pin to the launcher's frame | PASS |  | U05 button-to-pixel, P02 buttons |

`H7.06` data:
```json
{
  "a": {
    "failed": [],
    "fetch_after_on_s": 63.5,
    "hotspot_off_t": 1797197195.872,
    "hotspot_on_t": 1797197256.261,
    "joins": 4,
    "last_status": 0,
    "log": "h7-rejoin-a.txt",
    "notes": [
      "up",
      "lost",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "up"
    ],
    "off_s": 60.4,
    "ok": true,
    "retries": 3,
    "starts": 8,
    "up_after_on_s": 3.7,
    "wlan": [
      3,
      1,
      -2,
      1,
      -2,
      1,
      3
    ]
  },
  "b": {
    "failed": [],
    "fetch_after_on_s": 8.5,
    "hotspot_off_t": 1797197647.589,
    "hotspot_on_t": 1797197828.069,
    "joins": 6,
    "last_status": 0,
    "log": "h7-rejoin-b.txt",
    "notes": [
      "lost",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "up"
    ],
    "off_s": 180.5,
    "ok": true,
    "retries": 5,
    "starts": 10,
    "up_after_on_s": 5.7,
    "wlan": [
      1,
      -2,
      1,
      -2,
      1,
      -2,
      1,
      -2,
      1,
      2,
      3
    ]
  },
  "c": {
    "failed": [],
    "fetch_after_on_s": 45.6,
    "hotspot_off_t": 1797198215.625,
    "hotspot_on_t": 1797198297.941,
    "joins": 5,
    "last_status": 0,
    "log": "h7-rejoin-c.txt",
    "notes": [
      "up",
      "lost",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "failed",
      "joining",
      "up"
    ],
    "off_s": 82.3,
    "ok": true,
    "retries": 4,
    "starts": 6,
    "up_after_on_s": 41.6,
    "wlan": [
      3,
      -2,
      1,
      -2,
      1,
      -2,
      1,
      -2,
      1,
      2,
      3
    ]
  }
}
```

`H7.07` data:
```json
{
  "drawn": {
    "max_ms": 164.7,
    "median_ms": 123.5,
    "min_ms": 123.5
  },
  "presses": 10,
  "sent": {
    "max_ms": 164.7,
    "median_ms": 124.8,
    "min_ms": 124.4
  }
}
```

`H7.08` data:
```json
{
  "alloc_first": 115904,
  "alloc_first_median": 119296,
  "alloc_growth": 32,
  "alloc_last": 119328,
  "alloc_last_median": 119328,
  "alloc_max": 143968,
  "bounded": true,
  "free_last": 8139744,
  "growth_per_min": 3,
  "log": "h7-held.txt",
  "minutes": 10.0,
  "queued_max": 1,
  "resumed": true,
  "samples": 11
}
```

`H7.09` data:
```json
{
  "counted": 200,
  "drawn": {
    "max_ms": 30.4,
    "median_ms": 28.7,
    "min_ms": 24.4,
    "p95_ms": 30.2
  },
  "log": "h7-down.txt",
  "lost_taps": 0,
  "made": 200,
  "moved_one": 200,
  "ok": true,
  "sent": {
    "max_ms": 36.1,
    "median_ms": 34.4,
    "min_ms": 30.2,
    "p95_ms": 35.9
  }
}
```

## H8

| Step | Title | Verdict | Observed | Gates |
| --- | --- | --- | --- | --- |
| H8.04 | Non-ASCII and mixed-case names | PASS | Linux wrote CLOCK and Café. CLOCK ran as saved clock. The console decoded Caf\\x82 as Café, incompatible. Webcam showed Caf? with one question mark. A at the pin returned Rename this folder. Restored lowercase clock, removed the test folder and verified both default apps started. | S04 names, U03 names |

- `H8.04` checks: `ok operator: Linux wrote CLOCK and Café. CLOCK ran as saved clock. The console decoded Caf\\x82 as Café, incompatible. Webcam showed Caf? with one question mark. A at the pin returned Rename this folder. Restored lowercase clock, removed the test folder and verified both default apps started.`

## Attachments

- `H5-02.jpg` (c9f34841d8ca8353dadccf9996e495d32e1566ef80d408503e4d832df1065b00, 41369 bytes) - H5.02
