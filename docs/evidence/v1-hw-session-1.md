# V1 hardware session 1 (10 December 2026)

The first retail run of the [V1 hardware validation plan](../v1-hardware-validation.md). It covered phases H0 to H5: host preflight, backup and clocks on stock firmware, the board test image, the first P08 run, candidate bring-up and the 13-step wearer workflow. The step-by-step record, with every check and value, is in [the session report](v1-hw-session-1-report.md). The serial log, photos and correlator output stay in the session directory outside the repository.

| Item | Value |
| --- | --- |
| Board | Retail Tufty 2350, USB serial `49a88fae7ca2f00b`, stock 3.1.1 (`bw-1.29.0-gc, on 2026-09-23`, the published 3.1.1 build) |
| Candidate | `tufty2350-v1-candidate`, UF2 sha256 `608c9f18…ab138`, built from `main` at `9b4b603` |
| Other images | P08 `1a85531d…9acf66`, board test `c9858f2f…91e91`, stock `f122e00d…e6bc` |
| Bench | Linux host, 2.4 GHz NetworkManager hotspot with dnsmasq (fixture name and query log), inline USB meter, webcam on the badge |
| Bench code | `tools/hwbench` on `v1/hw-validation`, started at `9d47e1e` (the commit in the report) and fixed during the session up to `c04d304` |
| Result | 51 steps: 44 passed, 2 failed, 5 skipped or deferred. This counts the last record of each step |

Thirteen steps have at least one earlier record marked failed. Eight passed when they ran again, after a fix to the bench, its procedure or its private directory: H0.04, H1.04, H1.06, H1.09, H2.02, H3.01, H5.01 and H5.12. Five were recorded again from the same run, because the bench had missed or misread the badge's output: H2.01, H2.05, H4.01, H5.03 and H5.06. The report lists only the last record of each step, and the notes of these five say what was misread. Commits `4202e92` to `c04d304` are the bench fixes.

A review after the session found that the console check of H5.09 was too loose: it accepted `foreground clock launched as instance 1`, which a working clock prints too, so that check shows nothing. The result itself rests on H5.10, where the console printed `foreground clock failed to start: AttributeError` and the launcher showed the same reason. The check now matches only the failure line.

## Findings

### 1. Button taps between two polls are lost in every MicroPython image (high)

> Corrected after session 2: the observations below are right, the cause is not. Both tests followed a soft reset, which disables the edge interrupts of every pin, and ZenibaOS did not enable them again ([HF5](../v1-hardware-fixes.md#hf5--button-edges-survive-a-soft-reset)). After a hard reset the same image catches every tap, whatever order the two handlers run in.

MicroPython's rp2 GPIO interrupt handler (`ports/rp2/machine_pin.c`, `gpio_irq`) acknowledges the pending edge latches of every pin, whether or not MicroPython has an IRQ object for it. The board-services button handler (`experiment/board-services/src/input.c`) registers on the same shared `IO_IRQ_BANK0` at the same order priority, 0x80, and the SDK calls handlers of equal priority in undefined order. On the badge MicroPython's handler ran first, so the board-services latches were already clear and buttons were only seen by polls.

Evidence: at the P08 REPL a 289 ms tap of A, visible on the SIO pin level during a busy loop that never polled the input service, produced no input event and changed neither `presses` nor `resyncs`. In P08 run 1 the HOME press during the `long` callbacks never reached the input service (`BOARD presses=1 lost_taps=0`), and the three `home-*` checks failed. The A press in `replace` arrived 99 ms after its edge (`latency_us=99392`), where the board test, which has no MicroPython handler, measured 2.0 to 2.4 ms.

Effect: P08's Home control, U02's latch during a long callback, and any tap shorter than an app callback. Proposed fix: register the board-services handler with `gpio_add_raw_irq_handler_with_order_priority_masked(..., PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY)` so it services the button latches first, and repeat the REPL tap test and P08.

### 2. HTTPS fails after every hard reset: the TLS clock is never set (high)

TLS and the network service read the RP2350 always-on timer (`machine.RTC`), which a hard reset restarts at 2021-01-01. The candidate never copies the PCF85063A into it, and `_zeniba_board.rtc_set()`, used by Set clock (U03), writes only the PCF85063A (`zb_rtc_set` in `rtc.cpp`). P08 does the copy itself (`sync_clock`, logged as `copied-from-pcf85063a`).

Evidence: with clock and minutely saved, the worker made four requests one minute apart and each ended with code 1, `ERR_CLOCK`, before any DNS query. At the REPL the always-on timer read `2021-01-01 00:03:55` while the PCF85063A read `2026-12-10 15:34:33`, status 0. The clock app, which reads the PCF85063A, showed the right UTC time throughout.

Effect: no worker HTTPS on the candidate after a reset; the U03 gate "TLS after setting the clock" fails. Proposed fix: at shell boot copy the PCF85063A into the always-on timer when it holds a year of 2025 or later and the timer does not, as P08 does, and make `rtc_set()` set both clocks.

### 3. The reference worker's server answers with chunked framing (high)

`apps/minutely/worker.py` fetches `https://example.com/`. Behind Cloudflare it now answers the service's exact request (`GET / HTTP/1.1`, `Connection: close`) with `Transfer-Encoding: chunked` and no `Content-Length`. The P07 service accepts only `Content-Length` framing, so every fetch ends with code 10, `ERR_PROTOCOL`.

Evidence: with the always-on timer set by hand at the REPL and a soft reset, the badge resolved `example.com` through the hotspot, completed the TLS handshake against `/system/ca.der` (SSL.com TLS ECC Root CA 2022, 574 bytes, P-384 root over a P-256 leaf) and then ended with code 10. Replaying the same request from the host shows the chunked response.

Effect: the reference worker cannot succeed against its documented server. Proposed fix: either decode chunked bodies in the network service, keeping its bounded streaming, or point the reference worker at an endpoint that sends `Content-Length`. Decoding chunked framing is the durable fix, since many servers send it.

### 4. The launcher font has no punctuation (medium)

`experiment/board-services/src/clockface.c` defines only space, `- : . / =`, the digits and A to Z. Every other character draws as a solid block on the panel: the `!` tag of unusable packages, underscores in the stock app names (`ISS■TRACKER`), parentheses (`PUBLIC VOLUME ■/SYSTEM■`), apostrophes and commas in reasons. Host tests compare strings, so only the panel shows this. Proposed fix: add the ASCII punctuation the shell's strings use, with a test that every character of the frozen shell strings has a glyph.

### 5. Smaller findings

- `bench.sh record` stopped on a stock 3.1.1 badge: the root listing includes the ROMFS mount `/rom` and the FAT mount `/system`. Fixed in `c412d93`: mount points reported by `vfs.mount()` are left out.
- The P02 stock button check `Pin.board.BUTTON_A.value()` reads 1 throughout a press after Ctrl-C stops the stock launcher. With the pins configured as pulled-up inputs every button reads correctly. Fixed in the doc and the bench.
- Board test `frame_us_min` was 7,386 µs against the documented "at least 7,400". TE timeouts stayed 0 and TE waits equalled frames.
- The P08 run's single A press came 23 s after the prompt, past the fixture's 20 s pause, so the correlator failed `replace-server-paused-across-input`. That is the operator procedure, not the firmware: the press must follow the PRESS A screen at once.

## What passed on the badge

| Area | Evidence |
| --- | --- |
| Board (P02) | Picture, colours and 2 × 2 doubling; RTC drawn and set; 8 MiB PSRAM test with 0 errors (43.7 MB/s write, 34.3 MB/s read); clock 250 MHz at 1.2 V; PIO1 base 16, one state machine, one DMA channel; 244 presses, 98 of them while a frame was streaming, 0 lost taps, latency 2.0 to 2.4 ms; TE timeouts 0 |
| P08 `replace` | Every badge check: replacement before the press, press handled before final bytes, one server request, matching digest, unchanged worker identity, link counters unchanged. Correlator: causal order and one common clock across the three transfers. `raise`, `owned` and `badboot` passed |
| Network (P07, U01) | Association with the hotspot, DNS through the badge's resolver, and the TLS handshake of a request opened by a core-1 worker through the facade, with an ECDSA P-256/P-384 chain validated against `/system/ca.der`. No worker fetch completed (findings 2 and 3); P08's transfers from the fixture did |
| Storage and boot (S02, S03, S05) | Stock LittleFS left unmounted and untouched; Format settings volume through the three-press confirmation; selection saved and read across resets; double-tap RESET into disk mode; 12 MiB drive mounted on Linux with all 193 stock files byte-identical; eject resets into a normal boot; HOME + RESET still reaches the boot ROM |
| Shell (U01 to U04) | Frozen shell on the rp2 port with every extension attached; C at reset opens recovery and starts nothing; boot order worker, foreground, then Wi-Fi join (0.9 s later); Boot apps saves the pair; HOME opens the launcher with the clock held (`procman: Home gen=1 queued=0 free=8187552 alloc=71520`); Processes stops the worker; Files deletes minutely and clears the saved worker; a half-copied clock fails with `AttributeError` and returns to the launcher; a USB copy repairs it; the minutely limiter starts one request per minute |
| Packages (S04) | 17 stock packages with host-written underscore names scanned and reported unusable with a reason; the reference apps install byte-identical over USB |

## Still open

Everything in the plan's H6 to H9, and the P08 runs 2 to 4, which the maintainer deferred until finding 1 is fixed. After findings 1 to 3 are fixed the candidate changes, so its new digest must be recorded and P08, H5.04 and the network steps run again on it.
