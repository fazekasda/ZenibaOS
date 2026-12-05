# Badgeware hardware reference

Snapshot of 4 December 2026. Covers Tufty 2350 in depth and Badger 2350 and Blinky 2350 where they differ.

## How to read this document

This review did not locate a public Pimoroni schematic, netlist or BOM for the three retail boards. A forum request for a Badger 2350 and Tufty 2350 schematic from April 2026 had no answer, and a January to May 2026 thread on Tufty documentation still says "Still no schematic though" ([schematic request](https://forums.pimoroni.com/t/schematic-for-badger2350/28834), [Tufty documentation thread](https://forums.pimoroni.com/t/tufty-2350-documentation/28645)). The [Tufty retail specifications](https://shop.pimoroni.com/products/tufty-2350) identify the MCU package, radio, charger and protector. The board sources below establish the firmware pin assignments.

The notes distinguish direct source evidence from design inferences and open bench questions.

| Label | Meaning |
| --- | --- |
| Verified | Stated directly in Pimoroni's own source, docs or pin files. |
| Inferred | Follows from verified code plus standard RP2350 or CYW43439 behavior. Probe before depending on it. |
| Unknown | No primary source answers it. Needs a multimeter, a scope or a Pimoroni reply. |

Sources, all read at the commit shown (default branch, 4 December 2026).

| Repo | Commit | Used for |
| --- | --- | --- |
| [pimoroni/tufty2350](https://github.com/pimoroni/tufty2350) | `ee84772`, 2026-09-22 | Board header, `pins.csv`, MicroPython config, flash layout, display and power modules |
| [pimoroni/badger2350](https://github.com/pimoroni/badger2350) | `7f2fa36`, 2026-09-22 | Badger board header and pins |
| [pimoroni/blinky2350](https://github.com/pimoroni/blinky2350) | `aee31bd`, 2026-09-22 | Blinky board header and pins |
| [pimoroni/badgeware-cpp](https://github.com/pimoroni/badgeware-cpp) | `7d1ef08`, 2026-07-18 | Bare Pico SDK drivers for all three boards, PSRAM bring-up, power manager |
| [pimoroni/badgeware-docs](https://github.com/pimoroni/badgeware-docs) | `1fb181c`, 2026-08-26 | Filesystem and hardware prose |
| [pimoroni/badgeware-debug](https://github.com/pimoroni/badgeware-debug) | `7c2aef5`, 2026-11-25 | IDE-preview storage model |
| [adafruit/circuitpython Badger 2350 board](https://github.com/adafruit/circuitpython/tree/main/ports/raspberrypi/boards/pimoroni_badger2350) | main | Independent Badger pin and flash-part cross-check |

Latest stable firmware is [3.1.1](https://github.com/pimoroni/tufty2350/releases/tag/v3.1.1) (2026-09-23). The pre-release `v4.0.0-ide.4` line (2026-11-26) changes the storage model, covered under storage below.

## The family at a glance

| | Tufty 2350 | Badger 2350 | Blinky 2350 |
| --- | --- | --- | --- |
| Display | 2.8 in IPS LCD, 320 x 240, colour, ST7789 over 8-bit parallel | 2.7 in e-paper, 264 x 176, SSD1680 over SPI | 872 white LEDs, 39 x 26, shift registers driven by PIO and DMA |
| MCU package | RP2350B, 48 GPIOs | RP2350A, 30 GPIOs | RP2350A, 30 GPIOs |
| Flash | 16 MB QSPI | 16 MB QSPI | 16 MB QSPI |
| PSRAM | 8 MB, chip select GPIO8 | 8 MB, chip select GPIO8 | 8 MB, chip select GPIO8 |
| Radio | RM2 module, 2.4 GHz Wi-Fi and Bluetooth | same | same |
| Battery | 1000 mAh LiPo, USB-C charging | same | same |
| RTC | PCF85063A, I2C address 0x51 | same | same |
| Light sensor | Phototransistor on GPIO43 | none | none |
| Rear lights | 4 white LEDs, GPIO0 to 3 | same | same |
| USB VID:PID in stock firmware | 2e8a:1101 | not checked | not checked |

Package evidence. Tufty verified as B by `NUM_GPIOS 48` in `mpconfigboard.cmake`, the missing `PICO_RP2350A` define, the display on GPIO32 to 39, and the docs line "Raspberry Pi RP2350B ... 250MHz with 520KB of SRAM" ([meet your badge](https://github.com/pimoroni/badgeware-docs/blob/main/introduction/meet-your-badge.md)). Badger and Blinky verified as A by `#define PICO_RP2350A 1` in both board headers and `CHIP_PACKAGE = A` in CircuitPython. The docs page [The three badges](https://github.com/pimoroni/badgeware-docs/blob/main/guides/badge-differences.md) says all three share "the same processor", which is loosely true of the family and wrong about the package. Board-specific images allow the correct pin map and display driver to be selected at build time. GPIO count alone cannot distinguish Badger from Blinky.

Retailer sources disagree about the MCU. Micro Center lists an RP2350A for Tufty, and Pimoroni's own collection page lists a 200 MHz clock. The firmware sources above outrank both.

The Tufty STEM bundle adds a Qw/ST Pad, Multi-Sensor Stick and two cables to the same badge. [Pimoroni bundle contents](https://shop.pimoroni.com/products/tufty-2350)

## Tufty 2350 pin map

Verified from [`board/pins.csv`](https://github.com/pimoroni/tufty2350/blob/main/board/pins.csv) and [`pimoroni_tufty2350.h`](https://github.com/pimoroni/tufty2350/blob/main/board/pimoroni_tufty2350.h), except where noted.

| GPIO | Name | Notes |
| --- | --- | --- |
| 0 to 3 | CL0 to CL3 | Rear white LEDs. PWM capable. The stock sweep order is 1, 2, 3, 0. |
| 4, 5 | I2C0 SDA, SCL | RTC and the Qw/ST connector share this bus. |
| 6 | BUTTON_DOWN | Active low, internal pull-up |
| 7 | BUTTON_A | Active low |
| 8 | PSRAM CS | QMI chip select 1 |
| 9, 10 | BUTTON_B, BUTTON_C | Active low |
| 11 | BUTTON_UP | Active low |
| 12 | VBUS_DETECT | High when USB power is present. Header comment says "no pull, active high?" |
| 13 | RTC_ALARM | PCF85063A interrupt, active low |
| 14 | BUTTON_RESET | Reads the power button. Header comment says "no pull, active high?" The code sets a pull-up and treats low as pressed. |
| 15 | BUTTON_INT | Shared interrupt line for the five user buttons, active low |
| 21 | Display TE | Tearing-effect input. Not in `pins.csv`. Verified only in `modules/c/st7789/st7789.hpp` (`vsync = 21`) and `badgeware-cpp`. |
| 22 | BUTTON_HOME | Also the BOOT button |
| 23 | WL_ON | Radio power and reset |
| 24 | WL_D | Radio gSPI data, shared with the radio interrupt |
| 25 | WL_CS | Radio chip select |
| 26 | LCD_BACKLIGHT | PWM |
| 27 | LCD_CS | |
| 28 | LCD_RS (DC) | |
| 29 | WL_CLK | Radio gSPI clock |
| 30 | LCD_WR | Write strobe, PIO side-set |
| 31 | LCD_RD | Held high by the driver, never read |
| 32 to 39 | LCD_DB0 to DB7 | Eight contiguous data pins |
| 40 | VBAT_SENSE | ADC channel 0 on RP2350B |
| 41 | POWER_EN | Switched peripheral rail, high enables |
| 42 | SENSE_1V1 | ADC channel 2. Used as a reference reading. |
| 43 | LIGHT_SENSE | ADC channel 3 |
| CYW43 GPIO0 | LED | The only on-board status LED sits on the radio chip. |
| CYW43 GPIO2 | CHARGE_STAT | Active low when charging |
| 44 to 47 | not named | Unassigned in every Pimoroni file. Unknown whether they are routed. |

GPIO1 to 3 plus GPIO0 on Badger and Blinky are the same four lights, so rear lighting code ports unchanged.

Badger differs from Tufty at GPIO16 to 21 (e-paper BUSY, CS, SCLK, MOSI, DC, RES on SPI0) and moves the analog and power pins down to VBAT_SENSE GPIO26, POWER_EN GPIO27, SENSE_1V1 GPIO28. Blinky uses GPIO16 to 21 for its LED driver (column clock, data, latch, blank, row data, row clock) and the same 26 to 28 power pins. Sources are the two `pins.csv` files and the CircuitPython `pins.c` for Badger.

## Memory

| Memory | Size | Notes |
| --- | --- | --- |
| SRAM | 520 KB | Verified in the Tufty docs. The stock firmware comment says Tufty's SRAM is "nearly full (framebuffer + PicoVector)". |
| Flash | 16 MB | QSPI, execute in place. Part number for Tufty Unknown. CircuitPython names a Winbond W25Q128JV for Badger (Verified for Badger only). |
| PSRAM | 8 MB | Memory mapped at 0x11000000 through QMI chip select 1. |

### Consequences for firmware

**The stock runtime puts all of MicroPython's heap in PSRAM.** `MICROPY_GC_SPLIT_HEAP (0)`, an 8 KiB C heap, and a build comment that says "the MicroPython heap is in PSRAM" (Verified). It also sets `MICROPY_GC_NO_SCAN` and 32-byte GC blocks, tuned for PSRAM. ZenibaOS must choose the memory region for each guest allocator. Any other runtime that wants SRAM-speed heaps has 520 KB minus framebuffers and radio buffers to work with.

**The stock framebuffer is RGBA8888, not RGB565.** `badgeware-cpp` allocates `uint32_t fb[320 * 240]`, which reserves 300 KiB even when the default 160 x 120 LORES mode uses just the first 75 KiB (Verified). The driver converts to RGB565 per pixel while it transposes. A native firmware that holds RGB565 directly uses 150 KiB for one full-resolution buffer. Two such buffers leave 220 KiB, as the [project brief](project-brief.md) already estimates.

**PSRAM and flash share the QMI.** Flash is on chip select 0 and PSRAM on chip select 1, behind one controller and the same QSPI pins (Inferred from the RP2350 design). Pimoroni's own Blinky driver comment says DMA reads from PSRAM contend with USB and XIP on the QSPI bus and "throttle the whole system", so the refresh buffer is forced into SRAM (Verified). Treat bulk PSRAM traffic as costing flash and instruction-fetch bandwidth. During any flash erase or program, XIP stalls, and PSRAM is likely unreachable too because QMI direct mode is held by the flash routine (Inferred). Guest heaps in PSRAM must be quiescent during flash writes. This is the main design constraint for USB mass storage writes. Measure it first.

**PSRAM bring-up needs code running from RAM.** `psram_init` enters QMI direct mode, which suspends XIP, so the function and its literals must sit in SRAM or the core faults (Verified, comment in [`lib/psram.c`](https://github.com/pimoroni/badgeware-cpp/blob/main/lib/psram.c)). It resets the part with 0xF5, reads the JEDEC ID with 0x9F, and requires the known-good-die byte 0x5D. That byte is the APS6404 marker, so the part is an APS6404-family 8 MB device (Inferred, exact part Unknown). It then enters quad mode with 0x35, programs read 0xEB with six quad-width dummy clock cycles (24 bits) and write 0x38, a 1024-byte page break, and sets `XIP_CTRL_WRITABLE_M1`. The driver caps the PSRAM clock near 133 MHz by choosing a QMI divisor, adds RX delay above 100 MHz, and limits chip-select-low time to 8 us. Pimoroni's Tufty header says 266 MHz system clock is the "absolute maximum before a drop in PSRAM freq".

**Rust note.** Do not take PSRAM timing from a generic RP2350 crate default. The numbers above are APS6404-specific and depend on system clock. The clock divider must be recomputed when the system clock changes.

## Clocks and voltage

| System clock | Core voltage | Status per the Tufty header |
| --- | --- | --- |
| 200 MHz | 1.10 V | "Most of our testing was done at 200MHz" |
| 250 MHz | 1.20 V | Enabled by default. "Working, but not tested on enough boards to fully verify." |
| 266 MHz | 1.20 V | "Absolute maximum before a drop in PSRAM freq" |
| 399 MHz | 1.30 V | Commented out, with a "GO BRRRRRR" note |

Verified. The firmware default is 250 MHz, and the public documentation disagrees with itself. [badgewa.re](https://badgewa.re) and Pimoroni's collection page say 200 MHz, the Tufty docs and Adafruit say 250 MHz. Pimoroni also patches the Pico SDK startup code to raise the ring oscillator to about 48 MHz during zero-init, to fix "intermittent early startup hang affecting some boards" (commit `ee84772`, [`ci/pico-sdk-crt0-startup-rosc.patch`](https://github.com/pimoroni/tufty2350/blob/main/ci/pico-sdk-crt0-startup-rosc.patch)). The cause is not documented. Expect some boards to boot unreliably with a plain SDK startup. Plan for it in the Rust boot path and test on more than one unit.

## Display

### Tufty (ST7789, 8080 parallel)

Verified from [`st7789.cpp`](https://github.com/pimoroni/tufty2350/blob/main/modules/c/st7789/st7789.cpp) and the `badgeware-cpp` rewrite.

- Eight data pins GPIO32 to 39, write strobe GPIO30, read strobe GPIO31, chip select GPIO27, data/command GPIO28, backlight GPIO26, tearing effect GPIO21.
- A two-instruction PIO program (`out pins, 8` side-set 0, then `nop` side-set 1) shifts one byte per two PIO cycles with autopull at 8 bits. The driver caps the PIO clock at 44 MHz, so the peak is 22 MB/s. One full 320 x 240 RGB565 frame is 153,600 bytes, or about 7 ms at that peak. The real limit is the CPU conversion loop.
- The panel is mounted rotated. GRAM is 240 wide by 320 tall (`CASET` 0 to 239, `RASET` 0 to 319, `MADCTL = ROW_ORDER | SCAN_ORDER`). The driver therefore reads the landscape framebuffer column by column with a stride of 320 pixels and sends 240-pixel columns. That strided read is what the CPU pays for, and it is why a PSRAM-resident framebuffer is slow.
- Pixel format is 16 bpp (`COLMOD 0x05`), big-endian RGB565, colour inversion on, frame-sync enabled with `TEON`.
- LORES mode doubles every pixel 2 x 2 during transmission.
- Backlight PWM runs at wrap 65535 with gamma 2.8. The official module adds a floor, `backlight_min = 8192`, because "the backlight driver does not light below roughly 11% duty" and the threshold "varies between boards". The default is 230 of 255.
- The first command after reset waits 150 ms, then `SLPOUT` waits another 100 ms.
- GPIO31 is held high and never read, so the panel ID cannot be read back through this driver. Whether the read line is usable electrically is Unknown.
- The stock module defaults `use_vsync = true`. With it on, `update()` spins on GPIO21 until it goes high before every frame.

The exact ST7789 variant and the tearing-effect polarity are Unknown. The init sequence matches Pimoroni's earlier ST7789 boards.

**Resource consequences.** The display claims PIO1, one state machine, one DMA channel, one PWM slice (GPIO26) and sets PIO1's GPIO base to 16 so it can address GPIO32 to 39 (Verified, `pio_set_gpio_base(pio, 16)`). A PIO block has one GPIO base, so every other state machine on PIO1 can only reach GPIO16 to 47. The radio pins GPIO23, 24, 25 and 29 all fall within the overlap of the two GPIO windows. Pin numbers alone permit base 16. Assign the radio a separate PIO block for first bring-up, then check driver assumptions, instruction space and state machines before sharing a block.

### Badger (SSD1680 e-paper)

264 x 176, SPI0 at 12 MHz in the C++ driver, pins GPIO16 BUSY, 17 CS, 18 SCK, 19 MOSI, 20 DC, 21 RES (Verified). It refreshes only on demand, and the docs tell apps to draw once and sleep. Refresh waveform tables and timings are in `ssd1680.cpp` and the C modules. The panel IC is SSD1680 by the driver name.

### Blinky (LED matrix)

39 x 26 pixels, 14 brightness modulation subframes per row, 31 row slots (26 plus 5 blanking) and a 48-byte frame per column set. A PIO program streams a precomputed bitstream by DMA, forever (Verified, [`blinky.hpp`](https://github.com/pimoroni/badgeware-cpp/blob/main/board/blinky/blinky.hpp)). The bitstream is 31 x 14 x 48 = 20,832 bytes and must live in SRAM. The display never stops refreshing, so it takes a permanent DMA channel and PIO block and a steady SRAM share.

## Radio

Verified.

- Raspberry Pi RM2 module on gSPI over PIO. Pins are GPIO23 WL_ON, GPIO24 data and interrupt (one wire), GPIO25 chip select, GPIO29 clock. All are fixed (`CYW43_PIN_WL_DYNAMIC 0`).
- Board header lineage is "Pico 2 W" with three wireless-chip GPIOs (`CYW43_WL_GPIO_COUNT 3`).
- PIO clock divider is 3 at 250 MHz, with a comment about supporting 250 MHz overclock. The Badger CircuitPython build uses divider 2.
- MicroPython enables Wi-Fi, lwIP, and Bluetooth through BTstack with central mode on.
- Pimoroni patches the CYW43 driver to retry association after a spurious failure. The comment says the firmware "not-uncommonly" fails the first join with correct credentials ([patch](https://github.com/pimoroni/tufty2350/blob/main/ci/cyw43-driver-bounded-auth-retry.patch)). Four retries.
- The on-board test code checks the MAC prefix `28:CD:C1`, which is a Raspberry Pi OUI, and has a test code for a radio that fails to start (E17) ([`hardware_test.py`](https://github.com/pimoroni/tufty2350/blob/main/modules/python/hardware_test.py)).

Inferred and Unknown.

- Pimoroni identifies the RM2 chip as the CYW43439. Raspberry Pi specifies single-band 2.4 GHz Wi-Fi and Bluetooth 5.2. [Tufty specifications](https://shop.pimoroni.com/products/tufty-2350) · [RM2 datasheet](https://pip-assets.raspberrypi.com/categories/1216-raspberry-pi-radio-module-2/documents/RP-008943-DS-7-Radio%20Module%202%20Datasheet.pdf)
- Bluetooth version is stated as 5.2 by the [GitHub README](https://github.com/pimoroni/tufty2350), Adafruit and Pimoroni's repository specs, and as "Bluetooth 5" on Pimoroni's collection page and docs home. Treat 5.2 as the chip capability and the 5 text as marketing.
- The CYW43439 needs a firmware blob loaded over gSPI at every power-on. The SDK blob is on the order of a few hundred KB (general SDK knowledge, not checked here). Budget flash for it and decide where it lives for a Rust build. The stock image links it into firmware.
- **Charge status needs the radio chip.** `CHARGE_STAT` is wireless-chip GPIO2, not an RP2350 pin (`EXT_GPIO2` in `pins.csv`). Reading it requires the radio powered through WL_ON and the driver running (Inferred). A firmware that wants a charge indicator while Wi-Fi is off must either wake the radio briefly or accept no reading. Stock `badge.is_charging()` reads the pin only if USB is present.
- The antenna is on the RM2 module. Range, case losses and the effect of the polycarbonate shell and battery are Unknown.
- Whether Wi-Fi and Bluetooth can both run at Pimoroni's configured 250 MHz while the PIO display refreshes is untested in any source I read. The brief already lists this as an item to measure.

## Storage

Stock 3.x layout, Verified from [`filesystem.cmake`](https://github.com/pimoroni/tufty2350/blob/main/board/filesystem.cmake) and [`mpconfigboard.cmake`](https://github.com/pimoroni/tufty2350/blob/main/board/mpconfigboard.cmake).

| Region | Size | Contents |
| --- | --- | --- |
| Firmware | 2 MB (512 sectors) | MicroPython image |
| ROMFS | 1 MB (256 sectors) | Read-only, mounted at `/rom`, fonts |
| FAT, label `TUFTY` | 12 MB (3072 sectors) | Mounted at `/system`. Host-writable in disk mode, read-only to the device program. |
| LittleFS | 1 MB | Mounted at `/`. The only volume app code can write. |

Docs and code agree. The docs state the LittleFS root as "a 1MB LittleFS filesystem", note 4 KB blocks and "around 256 blocks in total", so a 10-byte file costs 4 KB ([filesystem guide](https://github.com/pimoroni/badgeware-docs/blob/main/guides/filesystem.md)).

Consequences.

- Disk mode gives the host exclusive access to FAT. Its 12 MiB volume sits inside a 13 MiB logical unit in the reviewed fork. Raw writes can therefore reach the 1 MiB LittleFS tail. ZenibaOS should bound the exported block device itself to its public partition. [USB capacity callback](https://github.com/pimoroni/micropython/blob/41d1e00/ports/rp2/msc_disk.c) · [Stock mount layout](https://github.com/pimoroni/tufty2350/blob/ee84772/modules/common/_boot_fat.py)
- Stock apps install by copying a folder into `apps` on the `Tufty2350` drive and ejecting. Reflash steps use the BOOT then RESET sequence and a drive called `RP2350`. A "firmware only" UF2 leaves the filesystem alone and a "with-filesystem" UF2 wipes it ([README](https://github.com/pimoroni/tufty2350#updatingreflashing-firmware)).
- The 4.0 IDE preview moves to LittleFS-only through a second USB CDC interface and drops mass storage ([badgeware-debug runtime](https://github.com/pimoroni/badgeware-debug/blob/main/docs/runtime.md), [release notes](https://github.com/pimoroni/tufty2350/releases/tag/v4.0.0-ide.2)). It also reports the board through `badge.model`. A USB mass storage firmware for ZenibaOS follows the 3.x model, as the brief says.

## Power and sleep

Verified from [`powman.c`](https://github.com/pimoroni/badgeware-cpp/blob/main/lib/powman.c) and the stock module.

- **The power button is the chip's RUN pin.** Pressing it resets the RP2350. The firmware detects that the reset came from a button (`POWMAN_CHIP_RESET_HAD_RUN_LOW`, no watchdog), arms a one-second double-tap flag in the always-on domain, and if GPIO14 is still low runs a rear-LED sweep. If the button is still held when the sweep ends, it powers off. Up and Down both held at that moment selects "shipping mode" instead of sleep.
- **"Off" is the RP2350 POWMAN off state.** The firmware sets the always-on state to everything powered down and switched-core plus XIP cache as the wake state, parks every GPIO as a pulled-down input (PSRAM CS pulled up, a few pins floating), moves the system clock to the 48 MHz USB PLL, and stops the system PLL. Wake sources are the RTC alarm on GPIO13 and the button interrupt on GPIO15, both falling edge.
- A reset during the one-second window counts as a double tap and boots with a wake-with-double-tap flag. The "double RESET" gesture also enters disk mode on stock firmware.
- Switched rail. GPIO41 `POWER_EN` powers the display and the I2C devices, and must be high before the RTC answers on I2C (the `rtc_enable` function sets it, waits 10 ms, then starts I2C at 400 kHz). Which loads sit behind this rail beyond "panel + backlight" and "I2C power for talking to RTC" is Unknown. Battery current with it off is Unknown.
- **Battery voltage** is `VBAT_SENSE` (GPIO40) read through a divider that halves it, corrected against `SENSE_1V1` (GPIO42, treated as 1.1 V) to cancel supply drift. The stock formula is `v = adc(VBAT) * 3.3/65536 * 2 / (adc(SENSE_1V1) * 3.3/65536) * 1.1`, then a logistic fit to percentage. The factory test accepts 3.6 to 4.2 V. Whether `VBAT_SENSE` reads the cell directly or through the charger path is Unknown. A forum user reported on Badger that it did not read VSYS with the battery unplugged.
- `VBUS_DETECT` on GPIO12 is high with USB. Pimoroni lists an MCP73831 charger configured for 455 mA, an XB6096I2S battery protector and a 1000 mAh LiPo. [Tufty specifications](https://shop.pimoroni.com/products/tufty-2350)
- Idle draw claims. The docs say Badger "idles for up to 100 days", Verified as marketing only. A forum user measured about 150 uA in RP2350 POWMAN sleep on their own tests and 37.5 uA on a competitor board, and said the result depends on the electronics, so no board-level figure exists (Unknown).
- RP2350 silicon. `PICO_RP2350_A2_SUPPORTED 1` is set. The stock firmware's GPIO parking code toggles `gpio_set_input_enabled` heavily. RP2350 A2 has a documented GPIO pull-down erratum, so check which stepping the badges ship with (general chip knowledge, not stated in these sources).

## Inputs and sensors

- Five user buttons plus HOME and the power button. All user buttons read low when pressed, with the RP2350 internal pull-up. BUTTON_INT (GPIO15) goes low when any of the five user buttons changes, and is the only way to wake from POWMAN sleep on a user button.
- The stock input code samples twice 200 us apart in `badgeware-cpp` and ANDs the result, a cheap debounce (Verified).
- The phototransistor is analog on GPIO43. The factory test accepts a bounded range. Calibration for lux is Unknown.
- The Qw/ST connector and RTC share I2C0 on GPIO4 and 5. Connector power gating remains unverified.
- An SWD header sits next to the Qw/ST connector for debugging (docs, Verified).
- The USB-C port goes straight to the RP2350 USB device with PID `0x1101` on Tufty and a MicroPython mass storage descriptor.

## Bring-up checklist

Order matters because of the power and PIO coupling above.

1. Start from a known-good state. Flash a stock 3.1.1 UF2 first and confirm the hardware works.
2. Boot with BOOT held and RESET tapped to reach `RP2350` drive mode. Keep this path available in every build.
3. On boot, check the RUN-low reset cause and the long-press path before anything else, so the firmware preserves the expected power-button gestures.
4. Set GPIO41 high, wait 50 ms, and bring up I2C0. Read the RTC at 0x51 to confirm the rail.
5. Bring up PSRAM from RAM. Check for kgd 0x5D and size. Run a pattern test across the 8 MB.
6. Bring up the display on PIO1 with base 16, backlight off, with the init sequence above and a black GRAM clear. Then enable the backlight.
7. Poll the five buttons and BUTTON_INT.
8. Then radio. Power WL_ON, load the CYW43 blob, scan, and verify association to the test network.
9. ADC reads of VBAT_SENSE, SENSE_1V1 and LIGHT_SENSE, with a bench supply and a known battery.
10. Flash write, then the PSRAM test again, to measure the XIP and QMI interaction.
11. Disk mode and sleep last.

## Porting to Badger and Blinky

What changes.

- GPIO count and ADC pins. Badger and Blinky are 30-GPIO parts. VBAT_SENSE, POWER_EN and SENSE_1V1 are GPIO26 to 28 there. Any code that names Tufty's GPIO40 to 43 breaks.
- POWER_EN is on a different GPIO, 27 instead of 41, and its load differs. Do not assume equivalent behavior.
- There is no light sensor.
- Radio pins (23, 24, 25, 29), PSRAM (8), buttons, LEDs, RTC and power-button pins are identical across all three. The board-specific part is the display and the pins from 16 up.
- Update model. Badger holds an image between wakes and restarts the program from the top on every wake, so state must be saved and the runtime must support "draw once then sleep". Blinky and Tufty redraw continuously.
- Resolution as a first-class value. Stock apps get 160 x 120 or 320 x 240 on Tufty, 264 x 176 on Badger and 39 x 26 on Blinky and anything drawn outside the screen is dropped.

Reusable across all three. PSRAM bring-up, POWMAN sleep, RTC, buttons, rear lights, radio, battery sensing (after the pin remap) and filesystem layout. The `badgeware-cpp` repository already builds one codebase for all three boards by changing the board header and one display driver ([README](https://github.com/pimoroni/badgeware-cpp#readme)), which supports a board-support-per-image design with one shared core.

Older Pimoroni badges (Tufty 2040, Badger 2040 and 2040 W) are RP2040 boards with different pins and no PSRAM. They are not part of this family and are not in scope.

CircuitPython supports Badger 2350 only ([board directory](https://github.com/adafruit/circuitpython/tree/main/ports/raspberrypi/boards)). It has no Tufty or Blinky board definition. Its Badger definition is the best independent cross-check of the shared pins, and it reserves 1.5 MiB for firmware, so CircuitPython and Badgeware MicroPython are not storage-compatible.

## Discrepancies

| Item | Conflict | Taking |
| --- | --- | --- |
| Tufty CPU clock | 200 MHz (badgewa.re home, Pimoroni collection page) vs 250 MHz (Tufty docs, Adafruit, board header default) | 250 MHz default in the header, 200 MHz most tested. Verify per board. |
| Tufty MCU package | RP2350A (Micro Center) vs RP2350B (docs, header) | RP2350B |
| Bluetooth | 5 (Pimoroni pages) vs 5.2 (GitHub README, Adafruit) | Chip supports 5.2. Not tested. |
| TE pin | `pins.csv` omits it, `st7789.hpp` uses GPIO21 | GPIO21 used by shipping code, but undocumented in the pin file. |
| Display pixel format | Brief assumes RGB565 framebuffer | Stock stack uses RGBA8888 in SRAM. A native design can choose. |
| Docs filesystem sizes | 2 + 1 + 12 + 1 = 16 MB, but `MICROPY_HW_FLASH_STORAGE_BYTES` = 14 MB minus ROMFS | Consistent, since 13 MB of storage splits into 12 MB FAT and 1 MB LittleFS. |
| Badger power-sense | Forum says VBAT_SENSE did not read VSYS without a battery | Unresolved. Schematic needed. |

## Unknowns that need a bench or a reply

1. Full schematic, BOM and netlist. Ask Pimoroni on the forum or publish a measured net map.
2. Flash part number, exact PSRAM ordering code, regulator and what POWER_EN gates.
3. GPIO44 to 47 routing on Tufty.
4. TE pin polarity and exact ST7789 variant. Whether panel read-back works.
5. Real battery runtime in sleep and active, with and without radio.
6. Whether charge status can be read without powering the radio.
7. Behavior of flash writes with PSRAM resident guest heaps.
8. Radio and display coexistence at 250 MHz, with PIO and DMA allocation recorded.
9. Why some boards hang early in startup, and what the ROSC change fixes.
10. Whether the RP2350 silicon on shipped badges is A2 or later stepping.
11. USB VID:PID of Badger and Blinky stock firmware, if ZenibaOS wants to match them.
