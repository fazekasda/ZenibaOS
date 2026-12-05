# Rust vs Zig for ZenibaOS firmware on Tufty 2350

Research date: 2026-12-04. Target: Pimoroni Badgeware Tufty 2350 (RP2350B, 16 MB flash, 8 MB PSRAM, RM2 radio, 320x240 ST7789 on an 8-bit PIO parallel bus).

## Decision

The project owner selected Rust for the firmware on 5 December 2026. Embassy is the recommended stack to evaluate on Tufty. Its RP2350B, PSRAM, multicore, USB and CYW43439 components cover more of this project's first release in one ecosystem. Keep a Pico SDK radio implementation as a comparison if station-mode reliability proves inadequate on retail Tufty. An [open Embassy issue](https://github.com/embassy-rs/embassy/issues/7081) reports failures under combined load on related boards.

Zig has stronger display evidence than a generic RP2350 example. Snouty's maintainer reports a working native Zig display, buttons and core-1 cartridges on the Supabase Tufty edition. MicroZig's native CYW43 driver still lacks Bluetooth support in the source reviewed. A Zig application linked to Pico SDK radio and USB code remains a credible architecture. This review found no published demonstration of the whole proposed system on a retail Tufty in either language. [Snouty on Tufty](https://github.com/antithesishq/snouty-badge-tufty) · [Tested hardware](https://github.com/antithesishq/snouty-badge-tufty/blob/main/docs/DEPLOY.md)

## How to read the evidence

Three levels, kept apart on purpose.

- Board proof: someone ran it on a Tufty 2350 and the result is visible in source or logs.
- Chip or sibling-board proof: it runs on RP2350 or Pico 2 W or another RP2350B board, same radio or same peripheral, but not on a Tufty.
- Component claim: the crate or driver says it supports the thing, and nothing shows it running.

## Board facts (verified)

| Fact | Source | Level |
| --- | --- | --- |
| RP2350B, 16 MB QSPI flash, 8 MB PSRAM, RM2 module (CYW43439), SWD debug connector, 250 MHz, 520 KB SRAM | [Pimoroni retail specifications](https://shop.pimoroni.com/products/tufty-2350) | vendor listing |
| PSRAM chip select on GPIO8, QMI CS1 | [board header `pimoroni_tufty2350.h`](https://github.com/pimoroni/tufty2350/blob/main/board/pimoroni_tufty2350.h) | board proof (ships in firmware) |
| CYW43 on the Pico W pin map: REG_ON 23, DATA/IRQ/DIN 24, CS 25, CLK 29 | same header | board proof |
| Display: ST7789, 8-bit parallel on GPIO32-39, WR 30, RD 31, CS 27, RS 28, backlight 26 | [`pins.csv`](https://github.com/pimoroni/tufty2350/blob/main/board/pins.csv), [`st7789_parallel.pio`](https://github.com/pimoroni/tufty2350/blob/main/modules/c/st7789/st7789_parallel.pio) | board proof |
| Pimoroni runs the PIO clock for the radio at a divider of 3 when the system clock is 250 MHz | `CYW43_PIO_CLOCK_DIV_INT 3` in the same header | board proof |
| Firmware release v3.1.1 (2026-09-23), MicroPython only | [pimoroni/tufty2350](https://github.com/pimoroni/tufty2350) | board proof |

Two things to note. The Bluetooth version is inconsistent across sources (README says 5.2, [badgewa.re](https://badgewa.re/) says 5.0). It is a CYW43439 either way, so treat the controller as the 43439 and ignore the marketing number. The 250 MHz clock is labeled "working, but not tested on enough boards" in Pimoroni's header, and the same header says 266 MHz is the maximum before PSRAM frequency drops. Pimoroni did most testing at 200 MHz.

The two-pin-window fact matters for PIO: the display data pins sit on GPIO32-39, which a PIO block only reaches with GPIOBASE set to 16 (RP2350B feature). The radio pins 23-29 are reachable in either window. Use separate PIO blocks for display and radio.

## Radio: Wi-Fi and BLE, including coexistence

### What the hardware does

CYW43439 carries Wi-Fi and Bluetooth on one 2.4 GHz radio. On Pico-class boards both travel over the same 3-pin gSPI bus, which is why a driver bug on the bus takes both radios down. This is stated in the [Zephyr RFC #111811](https://github.com/zephyrproject-rtos/zephyr/issues/111811) and visible in the pin map (one DATA pin, no separate BT UART). I did not find the Infineon datasheet's own coexistence section. Treat radio-level coex behavior (airtime sharing, BLE throughput under load) as unmeasured.

### Rust

- Driver: [`cyw43` 0.7.0 in the Embassy repo](https://github.com/embassy-rs/embassy/tree/main/cyw43). README lists Pico 2 W (RP2350A), Pimoroni Pico Plus 2 W (RP2350B) and "any board with RM2" as working. It lists "Concurrent operation with WiFi" for Bluetooth and implements the `bt-hci` traits.
- Host stack: [TrouBLE](https://github.com/embassy-rs/trouble) lists Pico W via cyw43 as a supported controller. Examples exist for `rp-pico-2-w` (peripheral and central). They use the `rp235xa` feature and ignore the Wi-Fi device (`_net_device`), so they do not exercise Wi-Fi and BLE together.
- Embassy's `cyw43-pio` ships `RM2_CLOCK_DIVIDER = 3 << 8`, which matches Pimoroni's divider independently.
- Open bug: [embassy-rs/embassy#7081](https://github.com/embassy-rs/embassy/issues/7081), "cyw43 panic and deadlocks", opened 2026-09-24, still open on 2026-12-03. Reports from three people on Pico 2 W and a RedBoard RP2350: with Wi-Fi and BLE running together, both radios stop, every backplane read returns the same stale word, and only a power cycle recovers. One reporter logged 17 wedges in 27 days. The reproducer in the thread ties the latch to a Bluetooth ring read that crosses a 4 KiB boundary while a Wi-Fi frame is pending. Candidate fix [PR #7689](https://github.com/embassy-rs/embassy/pull/7689) (split backplane transfers at 4 KiB) is open and unmerged. One reporter ran a port of it for 73 hours with no wedge, against 6 wedges in the prior 168 hours. That is one unit and one workload. One reporter gave up on the Pico and switched to an ESP32-C6.
- I verified in pico-sdk source that the C Bluetooth shared-bus layer already splits reads and writes at 0x1000 boundaries (`cybt_mem_read` in [`cybt_shared_bus_driver.c`](https://github.com/raspberrypi/pico-sdk/blob/master/src/rp2_common/pico_cyw43_driver/cybt_shared_bus/cybt_shared_bus_driver.c)). So the C stack has the mitigation and Embassy main does not.

### Zig

- [MicroZig `rp2xxx`](https://github.com/ZigEmbeddedGroup/microzig) has `cyw43.zig`, `cyw43_pio_spi.zig` and examples for blinky, scan, connect, UDP and TCP. The `cyw43.zig` wrapper hardcodes the Pico 2 W pin map, which is the same as Tufty's.
- Bluetooth is not implemented. `drivers/src/wireless/cyw43/runner.zig` has `// TODO - bluetooth interrupts` and `// TODO: bluetooth setup`. There is no HCI layer and no BLE host stack in the tree.
- So for Zig, BLE means porting the cyw43 BT shared-bus logic (ring buffers, firmware download, coex quirks) and then linking BTstack or writing a host, or linking the C pico-sdk stack.

### Board-level proof for radio

- Wi-Fi: Pimoroni's firmware ships Wi-Fi (cyw43-driver plus lwIP in MicroPython, with the auth-retry patch in `ci/cyw43-driver-bounded-auth-retry.patch`). Board proof, C only.
- BLE: the same firmware enables BTstack over cyw43 (`MICROPY_PY_BLUETOOTH_CYW43`). Community apps use BLE on the board (for example [carlopug/tufty2350-apps](https://github.com/carlopug/tufty2350-apps)). Board proof, C stack only.
- Wi-Fi plus BLE running together on the Tufty: I found no logs. [Zephyr RFC #111811](https://github.com/zephyrproject-rtos/zephyr/issues/111811) reports a 2-hour clean soak on a Pico 2 W (71,021 BLE notifications, 0 faults) after adding a bus lock and a TX buffer reserve. That is one author's unreviewed proposal on a sibling board. Their notes are worth stealing: the stock Murata NVRAM ships BT coexistence disabled (`btc_mode=0`), which left BLE almost undiscoverable at -92 dBm until set to `btc_mode=1`, `muxenab=0x100` (-67 dBm). Check what NVRAM each stack uses on the Tufty's RM2.
- [TinyGo's Tufty page](https://tinygo.org/docs/reference/microcontrollers/boards/tufty2350/) marks Wi-Fi and Bluetooth "YES". That table is board-definition metadata, not a test log. Component claim.
- Older reports: [arduino-pico#1837](https://github.com/earlephilhower/arduino-pico/issues/1837) shows BT dropping when Wi-Fi connects. That is a 2023 report on a different stack.

For v1, both ecosystems have station-mode Wi-Fi support to evaluate. Combined Wi-Fi and BLE reliability becomes a decision criterion when Bluetooth enters scope.

## Display and PSRAM

- Display: C on retail Tufty and Zig on the Supabase Tufty edition. Pimoroni's driver drives an 8-bit parallel bus with a two-instruction PIO program (`out pins, 8 side 0; nop side 1`) fed by DMA (`st7789.cpp`). The boilerplate by Pimoroni's maintainer ([Gadgetoid/tufty2350-boilerplate](https://github.com/Gadgetoid/tufty2350-boilerplate), C, Feb 2026) puts a 320x240x4 framebuffer in PSRAM and links `pico_multicore`.
- PSRAM, C: init is in RAM with interrupts disabled (`__no_inline_not_in_flash_func`, QMI direct mode, timing from system clock). This is the pattern Rust and Zig must reproduce.
- PSRAM, Rust: [`embassy_rp::psram`](https://github.com/embassy-rs/embassy/blob/main/embassy-rp/src/psram.rs) handles APS6404L over QMI CS1. `qmi_cs1.rs` lists GPIO0, 8, 19, 47 as valid CS1 pins, so GPIO8 is covered. The shipped example wires CS to GPIO0, not 8. Config default is 125 MHz, so the 250 MHz and 266 MHz limits Pimoroni documents need tuning (`max_mem_freq`). Chip-level proof on other RP2350 boards (the module's credit line names Altaflux gb-rp2350). Component support, not board proof.
- PSRAM, Zig: MicroZig has `QMI_CS1` pin-function entries only. No driver. I found no PSRAM code in `rp2xxx`. You write QMI setup yourself from the pico-sdk or SparkFun reference.
- PIO parallel display: no Rust crate or MicroZig driver that matches this bus. MicroZig's ST7789 example uses SPI (GPIO9-13), which is a different wiring. The Zephyr port describes "PIO-MIPI-DBI" for this panel, but states "No Real Hardware Testing Yet" in its README (a compile plus native_sim claim). Rust can reuse the vendor transfer design. Zig can also draw on the Snouty display implementation. Embassy has PIO, DMA, and RP2350B GPIOBASE handling (see its CHANGELOG). MicroZig's PIO reads `GPIOBASE` (`get_gpio_base`); I did not confirm that it can write it, which a 32-39 pin map needs.
- Rust on this board: the only attempt I found ([Pimoroni forum, 2026-02-14](https://forums.pimoroni.com/t/rust-apps-for-tufty-2350/28696)) reports not getting the screen to show anything natively, then reuses Pimoroni's MicroPython drivers. The resulting template is [martiansoup/tufty2350-rust-krabby](https://github.com/martiansoup/tufty2350-rust-krabby): Rust built as a static library, called from a C MicroPython module. Useful as SDK interop evidence, weak as evidence that native Rust drives the panel.

## Multicore

- Rust: `embassy_rp::multicore::spawn_core1`, with a two-executor example in `examples/rp235x/src/bin/multicore.rs`. Changelog entries for RP235x cover atomics across cores, the SIO spinlock stuck-after-reset workaround, and core1 reset when core0 resets. Chip-level proof.
- Zig: `rp2xxx/src/hal/multicore.zig` (215 lines) and `mutex.zig` exist. I did not run or audit them.
- Board proof: Pimoroni runs picovector rasterise and blur on core1 (`PV_DUAL_CORE ON`, `board/usermodules.cmake`).
- Interaction worth testing: XIP flash writes while core1 executes from flash or PSRAM, and radio driver IRQs plus core1 display DMA.

## USB mass storage

- What the board does today: double-tap RESET and a disk named "Tufty2350" appears. That is the firmware's own MSC (`rp2.enable_msc()` in `modules/python/_msc.py`) over a FAT filesystem in flash at 0x10300000, 12 MiB FAT inside a 13 MiB logical unit that also spans the 1 MiB LittleFS tail in the reviewed fork. A 1 MiB ROMFS precedes that unit (`mpconfigboard.cmake`). BOOT plus RESET gives the ROM bootloader drive. Native firmware must reimplement the first one. The ROM drive is free.
- Rust: `embassy-usb` has a `msc` class module. The only RP235x example (`usb_msc_sdcard.rs`) serves a microSD card on a Waveshare RP2350 board. Embassy also provides an [RP2040 flash-backed MSC example](https://github.com/embassy-rs/embassy/blob/b9fd6a33493d57471c21df27a3ff57492137fb1f/examples/rp/src/bin/usb_msc_flash.rs) with a 512-byte to 4 KiB sector cache. Tufty still needs partition bounds and flash coordination verified on RP2350B.
- Zig: MicroZig USB has CDC and HID drivers (`core/src/core/usb/drivers/`). No MSC.
- Hard part in both languages: flash writes stall XIP, so the host-visible block device needs RAM-resident code, cache handling, and agreement with core1 and PSRAM access. Neither language removes that work.

## SDK interop

- Rust: Embassy is independent of pico-sdk and links nothing from it. Rust can also call C: Krabby shows a Rust staticlib inside a C firmware. Calling pico-sdk C from Rust needs `bindgen` or `cc` plumbing that I did not test.
- Zig: MicroZig's rp2xxx port uses pico-sdk 2.1.1 only to read SVD register definitions (`pico_sdk.path("src/rp2350/...svd")` in its `build.zig`). It does not link pico-sdk code. One approach uses a small C wrapper built by the SDK and matching Zig extern declarations. Pin the Zig and MicroZig versions together and verify the ABI, linker script and startup ownership.
- Either way, a C radio fallback is a real option because pico-sdk's CMake builds cleanly for this board using Pimoroni's own header (`PICO_BOARD pimoroni_tufty2350`, shown in the boilerplate).

## Debug

- Rust: probe-rs has an `RP235x` target ([`RP235x.yaml`](https://github.com/probe-rs/probe-rs)), and Embassy's RP235x examples run through `probe-rs run --chip RP235x` with defmt over RTT. Chip-level proof. Board: the Tufty lists an SWD connector. I did not find its pinout or connector type, so budget for a cable.
- Zig: standard GDB or OpenOCD against DWARF output. No defmt-style deferred logging in MicroZig that I found. Plain `std.log` over UART or USB CDC.
- Caveat from the Embassy bug thread: debugger attach was not the cause (the reporter disconnected SWD and still saw wedges), but a reporter who switched chips also said the debugger "basically told me nothing" when the board froze. Expect radio wedges to be hard to debug with a probe in either language, so capture the last backplane reads in a ring buffer.

## Risk table

| Area | Rust | Zig | Board-proven in any language |
| --- | --- | --- | --- |
| Wi-Fi | Component and sibling-board support (Pico 2 W, Pico Plus 2 W) | Component support, Pico 2 W pin map | C and MicroPython, yes |
| BLE | Component support. TrouBLE examples on Pico 2 W | None (TODO in driver) | C, yes |
| Wi-Fi plus BLE | Known open wedge bug, fix not merged | N/A | Unknown on Tufty |
| PSRAM | Driver exists, needs 250 MHz tuning | No driver | C, yes |
| PIO parallel LCD | Port 2 instructions plus DMA | Working Zig display on a Tufty conference variant | C, yes. Zephyr compile-only |
| Multicore | Mature | Present, unaudited | C picovector uses core1 |
| USB MSC on flash | RP2040 flash example and RP235x SD example | No class | MicroPython, yes |
| SDK interop | Independent. C call-in is plumbing | C ABI wrapper or header translation | n/a |
| Debug | probe-rs, defmt | GDB, OpenOCD | n/a |

## Spikes that can change the decision

1. Bring up the display, PSRAM and buttons on retail Tufty at the MCU's nominal 150 MHz. Choose the render format and frame-time target for the actual app. Record input latency and memory use with the second core active.
2. For v1, join an existing Wi-Fi network, resolve an internet hostname and exchange application data while the foreground UI runs. Disconnect and reconnect, recording UI responsiveness and worker recovery. Compare the Pico SDK if the candidate stack stalls. Defer combined Wi-Fi and Bluetooth testing until Bluetooth enters scope.
3. Exercise an exclusive flash-backed USB disk mode. Copy and hash an app and asset, safely eject, boot it, then repeat with an interrupted copy. Concurrent rendering or wireless during edits is a separate experiment if the owner requires it.
4. Verify the SWD cable and use RTT or serial logs to capture the most recent radio and queue events across a failure.
5. If the radio profile favors the SDK or the team prefers Zig, compare a Zig build linked to the SDK against Rust using the same display and radio workload. Record which code is board-specific and the effort to maintain both builds.

## What I did not verify

- The Infineon CYW43439 datasheet coexistence section and any official Raspberry Pi coex statement. No measured BLE throughput with Wi-Fi active.
- Whether MicroZig's PIO can write `GPIOBASE`, and whether `multicore.zig` and `usb.zig` work on RP2350B.
- The Tufty's SWD connector pinout and whether the pads are populated on current units.
- Anything about RP2350 silicon errata beyond what Embassy's changelog mentions (for example the DMA abort fix, RP2350-E5).
- No code was built or flashed. All "works" claims come from source reading and issue threads.
- Infineon CYW43 firmware blobs are proprietary. Embassy examples download them at build time, and Pimoroni ships them in its binary. Check redistribution terms before a public image.

## Sources

Primary or near-primary source code and issues, all read on 2026-12-04:

- [pimoroni/tufty2350](https://github.com/pimoroni/tufty2350) (board header, pins, mpconfigboard, st7789 PIO, MSC)
- [Gadgetoid/tufty2350-boilerplate](https://github.com/Gadgetoid/tufty2350-boilerplate) (C, PSRAM, framebuffer, multicore)
- [beriberikix/tufty2350-zephyr](https://github.com/beriberikix/tufty2350-zephyr) (compile-only, README says no hardware testing)
- [martiansoup/tufty2350-rust-krabby](https://github.com/martiansoup/tufty2350-rust-krabby) and the [forum thread](https://forums.pimoroni.com/t/rust-apps-for-tufty-2350/28696)
- [embassy-rs/embassy](https://github.com/embassy-rs/embassy): `cyw43`, `cyw43-pio`, `embassy-rp` (`psram.rs`, `qmi_cs1.rs`, `pio`), `examples/rp235x`, issue [#7081](https://github.com/embassy-rs/embassy/issues/7081), PR [#7689](https://github.com/embassy-rs/embassy/pull/7689)
- [embassy-rs/trouble](https://github.com/embassy-rs/trouble)
- [ZigEmbeddedGroup/microzig](https://github.com/ZigEmbeddedGroup/microzig) (`port/raspberrypi/rp2xxx`, `drivers/src/wireless/cyw43`)
- [probe-rs](https://github.com/probe-rs/probe-rs) (`RP235x.yaml`)
- [raspberrypi/pico-sdk](https://github.com/raspberrypi/pico-sdk) (`cybt_shared_bus_driver.c`)
- [Zephyr RFC #111811](https://github.com/zephyrproject-rtos/zephyr/issues/111811), [arduino-pico#1837](https://github.com/earlephilhower/arduino-pico/issues/1837)
- [Adafruit Tufty page](https://www.adafruit.com/product/6462), [badgewa.re](https://badgewa.re/), [TinyGo Tufty page](https://tinygo.org/docs/reference/microcontrollers/boards/tufty2350/), [Zig download index](https://ziglang.org/download/index.json)
