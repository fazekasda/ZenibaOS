# Board services for the Tufty experiment

Task P02 of the [V1 plan](v1-implementation-plan.md). This page covers the display, input, RTC and diagnostics drivers that the lifecycle experiment uses on Tufty 2350, the bench image that exercises them, and the hardware tests that are still open. The code lives in [`experiment/board-services`](../experiment/board-services). The LED bring-up image is still the default package, and the reference build from P01 is unchanged.

No badge has run this code yet. Everything below about behavior on hardware is a prediction until the bench steps at the end produce evidence.

## Scope and boundary with P04

P02 owns the drivers and their C interfaces. P04 owns MicroPython startup, the threaded VM, core 1 dispatch and the experiment image's build and Nix integration. The board services therefore build as a separate bench image, `zenibaos-boardtest`, with its own CMake project. They do not touch `firmware/`, the MicroPython build or core 1.

| Path | Contents |
| --- | --- |
| `include/zb_display.h`, `src/display.c` | ST7789 display with present-ready signalling |
| `include/zb_input.h`, `src/input.c` | Six buttons, both edges timestamped in the interrupt |
| `include/zb_rtc.h`, `src/rtc.cpp` | PCF85063A RTC on the vendor bus object |
| `include/zb_rtc_io.h`, `src/rtc_io.c` | Bounded RTC register transfers over an abstract bus, device independent |
| `include/zb_diag.h`, `src/diag.c` | Clock, SRAM, PSRAM, claim and interrupt report, PSRAM pattern test |
| `include/zb_frame.h`, `src/frame.c` | Pixel doubling and column streaming, device independent |
| `include/zb_buttons.h`, `src/buttons.c` | Debouncing from edge timestamps, device independent |
| `include/zb_stack.h`, `src/stack.c` | Stack watermark scan with guard words, device independent |
| `include/zb_time.h`, `src/time.c` | RTC register decoding and time text, device independent |
| `include/zb_clockface.h`, `src/clockface.c` | 5 × 7 font and clock screen, device independent |
| `include/zb_power.h`, `src/power.c` | USB presence, battery voltage, ambient light, rear lights (SET04) |
| `src/power_calc.c` | Battery millivolts and percentage, ADC scaling, light duty, device independent |
| `board_services.cmake` | `zeniba_board_services` Pico SDK INTERFACE library |
| `boardtest/` | Bench image: clock, buttons and diagnostics over USB serial |
| `test/host_tests.c` | Host tests of the device-independent files |
| `test/input_tests.c`, `test/mock/` | Host tests of `src/input.c` against mocked GPIO latch and pin registers |
| `test/power_tests.c`, `test/mock_power/` | Host tests of `src/power.c` against mocked ADC, GPIO and PWM, and of `src/power_calc.c` against the vendor formulas |
| `check.py` | Artifact audit of the bench image |

## Commands

```sh
nix build .#tufty2350-boardtest                          # bench image: .uf2, .elf, .elf.map, .dis
nix build .#checks.x86_64-linux.board-services-tests     # host tests, -O0 and -O2, ASan and UBSan
nix build .#checks.x86_64-linux.tufty2350-boardtest      # artifact audit, reports in result/
nix flake check
```

To run the host tests outside Nix:

```sh
cd experiment/board-services
gcc -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -Iinclude \
  src/frame.c src/buttons.c src/time.c src/rtc_io.c src/stack.c src/clockface.c \
  test/host_tests.c -o /tmp/zb-host-tests
/tmp/zb-host-tests
gcc -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -Iinclude -Itest/mock \
  src/buttons.c test/input_tests.c -o /tmp/zb-input-tests
/tmp/zb-input-tests
gcc -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -Iinclude -Itest/mock_power \
  src/power_calc.c test/power_tests.c -lm -o /tmp/zb-power-tests
/tmp/zb-power-tests
```

## Build configuration

The bench image uses the same build inputs as the reference image from P01, taken from `reference.buildRoot`. That means Pico SDK 2.3.0 with Pimoroni's crt0 patch, the vendor board header `pimoroni_tufty2350.h`, MicroPython's TinyUSB, the pimoroni-pico drivers and Arm GCC 13.3.rel1. The drivers are therefore compiled the way they will be when P04 links them into MicroPython.

- System clock: 250 MHz at 1.20 V, from the vendor board header. `boardtest/main.c` fails to compile if the header selects another clock, because the timing results only compare with the stock image at its clock.
- Calling convention: soft-float ABI, ELF flags `0x5000200`, the same as the reference image. The LED build and its Rust library use the hard-float ABI. [Reference build notes](reference-build.md#compiler-and-abi) describe that open choice for P04.
- PSRAM: brought up by the SDK's `runtime_init_setup_psram` after the clocks, using the board header's chip select (GPIO8) and 8 MiB size.
- The vendor header names `mp_pico_panic` as the panic function. The bench image defines it to print the message and flash the rear LED.

## Interfaces

All interfaces are C and need no heap. Each service is used from one core, the one that called its `init`. That core also takes the service's interrupts.

### Display and present-ready

```c
zb_display_status_t zb_display_init(void);
uint16_t *zb_display_framebuffer(void);                 /* 160 x 120 RGB565, row major */
bool zb_display_ready(void);                             /* present-ready: framebuffer free */
zb_display_state_t zb_display_state(uint32_t *frame_seq); /* OFF, IDLE, WAIT_TE, STREAMING */
void zb_display_sample(zb_display_sample_t *out);        /* state, frame, DMA chunks, DMA busy */
zb_display_status_t zb_display_present(zb_present_mode_t mode);  /* NOW or VSYNC */
void zb_display_poll(void);                              /* TE timeout fallback */
void zb_display_wait(void);
void zb_display_set_backlight(uint8_t brightness);
```

The application draws into a 160 × 120 native-endian RGB565 framebuffer of 38,400 bytes. `zb_display_present` returns at once. The DMA completion interrupt converts the frame one source column at a time into two 960-byte line buffers: it byte-swaps each pixel, doubles it vertically and sends the column twice for horizontal doubling. This produces the 320 × 240 column-major stream that the vendor driver sends in LORES mode. `zb_display_ready()` turns true again when the last byte has left the DMA engine. Until then the interrupt still reads the framebuffer and the caller must not draw. A second `present` call during a transfer returns `ZB_DISPLAY_BUSY` and is counted.

`zb_display_ready()` only says whether the framebuffer may be drawn. It is also false while a VSYNC present waits for TE, when nothing is on the wire yet, and when `zb_display_init` failed. `zb_display_state()` tells these apart: `OFF` (not initialized or init failed), `IDLE`, `WAIT_TE` and `STREAMING`, which runs from the RAMWR command to the DMA completion of the last chunk. It also returns the number of frames started, so two samples with the same number that both read `STREAMING` lie inside one transfer.

`STREAMING` is still a software flag. `zb_display_sample()` adds what the DMA engine reports, read in the same interrupt-masked section: the number of chunk completions so far (the completion interrupt counts them) and whether the display channel is busy. The bench image samples before the input poll and after the press is counted. `zb_press_context()` returns `streaming` only when both samples are `STREAMING` in the same frame and the DMA confirms it: the channel was busy at both samples, or at least one chunk completed in between. A same-frame `STREAMING` pair without that evidence is `unconfirmed`. That covers the short gap before the completion interrupt restarts the channel, and a transfer that stalled. It does not count as a press during a transfer.

The column conversion stores 16-bit values only, so a line buffer needs just the 2-byte alignment of `uint16_t`. A host test converts into a buffer at an odd 16-bit offset under UBSan. In the bench image GCC still merges each pixel pair into one 32-bit `str`, which the Cortex-M33 permits at any alignment in SRAM, so the loop does as many stores as before.

`ZB_PRESENT_VSYNC` waits for a rising edge on the tearing-effect pin before starting. The polarity of TE on this panel is not known yet. If no edge arrives within 50 ms the frame starts anyway and `te_timeouts` counts it, so a wrong guess costs time rather than a hang.

Reused from the vendor driver, `tufty2350` v3.1.1 `modules/c/st7789`: the PIO program (assembled from the pinned `.pio` file, not copied), pins, PIO block and GPIO base, the 44 MHz PIO clock cap with half-integer dividers, the DMA and PIO stall handshake, the full init sequence, GRAM orientation, the LORES pixel packing and the backlight curve with its 8192 minimum. Changed: RGB565 source instead of RGBA8888, conversion in the DMA interrupt instead of a blocking loop, and no MicroPython event pump.

### Input

```c
void zb_input_init(void);
zb_input_event_t zb_input_poll(void);    /* held, pressed, released, first edge time */
uint8_t zb_input_raw(void);
```

Buttons use the vendor bit layout: HOME `0x20`, A `0x10`, B `0x08`, C `0x04`, UP `0x02`, DOWN `0x01`. Every button is active low with the internal pull-up, as in the vendor header. The interrupt handler takes both the falling and the rising edge of every button. For each pin with a latch set it acknowledges the latches it read, reads the level, reads the timer, then reads that pin's latches again, and passes the result to `zb_debounce_latched`. The acknowledge is write-1-to-clear on the bits read, so it also clears a latch of the same polarity set again in between. A single latch still proves exactly one transition: one polarity since the previous acknowledge means one transition, and after the read the first transition is the opposite one, whose latch the acknowledge leaves set. If the second read finds any latch, more transitions happened somewhere between the first read and the time read, maybe hidden from the level read, so the service passes both latch bits and the debouncer resynchronizes. That latch stays set for the next service, which times it later. `zb_input_poll` runs with interrupts masked. It services pending latches the same way, reads the pins, reads the time, then reads every latch again. A latch found by that last check was set at an unknown point while the poll sampled, so the poll ignores that button's level (it neither judges nor resynchronizes it) and hands the latch to `zb_debounce_latched` right after, with a later time. Each step reads each pin once. An edge after the last step leaves its latch for the interrupt, so the poll never retries. The debouncer judges each level by how long it lasted between two observations: a down level of at least 2 ms is a press, an up level of at least 2 ms is a release. It judges a level only across an interval in which the observations rule out any other transition:

- One latch set, leading away from the recorded level, with the level read after it agreeing and no latch set again by the time read: exactly one transition, timed at the interrupt. The level it ended lasted from its own observation to this one. Both ends are interrupt times, so the duration is off by the difference of two interrupt latencies, never by an unseen transition.
- A poll that finds the recorded level still in place: no transition since the last observation. The poll serviced every pending latch before reading the pins and found none set again after reading the time, so no edge happened between that observation and the time the poll uses.
- Anything else is a resynchronization: both latches set in one interrupt, a latch set again before the time read, a latch that disagrees with the level read after it, or a poll level that differs from the recorded one. Transitions happened at unknown times, so the old level is not judged. The level read becomes the recorded level and counts from this observation, and the debounced level stays as it was. `[input] coalesced=` counts services that found both latches set, `late=` services that found one latch and then another set again, and `resyncs=` counts all resynchronizations.

So:

- a press and release that both happen between two polls with one interrupt per edge, HOME included, are reported by the next poll, as pressed and released together if the release has settled, or the press now and the release later;
- a glitch shorter than 2 ms, measured between the observations of its edges, is never reported, whether or not a poll lands inside it, and contact bounce on either edge gives one press and one release. Coalesced latches cannot turn a short pulse into a press. Down at 1000 µs, up at 2999, down at 3001 with those two edges coalesced into one interrupt at 3002, and up at 3100 reports nothing. So does the same pulse when the up and down edges fall inside a poll, after it took the latches and before it read the pins at 3002. Down at 1000, up at 2998 with its latch pending, then down at 2999 and up at 3000 between the service's latch read and its acknowledge, also reports nothing, through the interrupt or the poll: the acknowledge clears both rises, the fall stays latched, and the second latch read sees it;
- a press that a poll saw settle is kept even if its release bounce is coalesced or lands inside the release's service. The release then counts from that service. A tap that starts and ends between two polls with its release coalesced is not reported, because no observation shows how long it was down;
- accepted transitions wait in a queue of 8 per button, each with its own start time. A poll hands out the oldest event of each button, together with the next one if it is the opposite (a tap, or a release and a new press). `held` is the level after the events handed out so far, and `queued` marks buttons with more to come. When a queue is full the oldest complete tap is dropped whole, `lost` marks the button on the next poll and `[input] lost_taps=` counts it. No reported event ever carries another event's time.

The event carries the start time of each reported press and release, which gives the press-to-handling latency.

The 2 ms threshold applies to observation times, not to the pin. An interrupt observation is timestamped when the handler runs, which is later than the edge by the interrupt latency: the time interrupts stay masked (a `zb_input_poll` or `zb_display_sample` call, other masked sections), plus higher or equal priority handlers such as the display DMA refill, plus entry time. A level timed between two interrupts is off by the difference of the two latencies, in either direction. So a down level up to the worst latency shorter than 2 ms can be reported as a press, and one that much longer than 2 ms can be measured as shorter and not reported. A latch the poll services had its interrupt held off by a masked section, and the poll's time is later than the edge by up to that section's length. The bench image does not measure interrupt latency. The press latency in `[input] latency_us_*` is from the observation, not from the edge.

### RTC

```c
zb_rtc_status_t zb_rtc_init(void);       /* POWER_EN high, 10 ms, I2C0 at 400 kHz, probe */
zb_rtc_status_t zb_rtc_read(zb_time_t *out);
zb_rtc_status_t zb_rtc_set(const zb_time_t *t);
zb_clock_sync_t zb_rtc_sync_clock(void);
```

Statuses are `OK`, `UNSET` (oscillator-stop flag set: the time is decoded but must not be trusted, for example by TLS), `INVALID` (non-BCD or impossible date), `IO_ERROR` and `NOT_INITIALIZED`. The service builds on `pimoroni::I2C` and `pimoroni::PCF85063A` from the pinned pimoroni-pico. Both directions use the SDK's timeout variants on the vendor bus object, at most 5 ms per transfer, through `zb_rtc_io`. The vendor `get_datetime` and `set_datetime` are not linked, and the audit fails if they are: both use the blocking calls, which wait forever if SCL is held low, and drop the I2C result, and `get_datetime` also masks the oscillator-stop flag.

`zb_rtc_set` writes the register address and all seven time registers in one 8-byte transaction with the flag clear. A negative result or fewer than 8 bytes returns `IO_ERROR` at once, with no read-back, because the old time may still read as valid. After a complete write it reads the time back. It returns that read's status (`UNSET` if the flag did not clear), and `IO_ERROR` if a valid read-back is earlier than the written time or more than 2 s later. Once the chip write verifies it sets the RP2350 always-on timer, the clock `time.time()`, `machine.RTC` and mbedTLS read, to the same UTC time; `IO_ERROR` if the chip verified but the timer refused the set. `[rtc] sets= set_errors=` count the results. Host tests run this against a fake bus that fails, shortens or ignores each transfer.

`zb_rtc_sync_clock()` applies P08's `sync_clock()` rule to the badge and never writes the chip. It returns `ZB_CLOCK_KEPT` when the timer already reads a year of 2025 or later; otherwise, if the chip read returns `OK` with year 2025 or later, it sets the timer to that time and returns `ZB_CLOCK_COPIED`; any other case returns `ZB_CLOCK_UNSET` and leaves the timer alone. `ZB_CLOCK_MIN_YEAR` (2025) is `zeniba_net.MIN_UTC_YEAR`: a clock earlier than it fails TLS with `ERR_CLOCK`. `ZB_CLOCK_UNSET` also comes back before `zb_rtc_init`. The sync reads the chip through `zb_rtc_sync_aon`, not `zb_rtc_read`, so the `[rtc] reads=` and `errors=` counters count only `zb_rtc_read` calls and the boot sync's chip read is not included.

### Diagnostics

`zb_diag_collect` and `zb_diag_print` report one `[topic] key=value` line per topic: `clock`, `sram`, `psram`, `claims`, `display-hw`, `display`, `input` and `rtc`. `zb_diag_psram_test` writes and verifies a PSRAM range through the uncached alias at `0x15000000` and reports throughput. It destroys the range, so an integrated image may only run it on PSRAM nothing else uses. `zb_diag_paint_stack` fills the unused core 0 stack so `stack_peak` reports the deepest use. `[sram] stack_status=` says whether that number is a measurement: `ok`, `unpainted` (painting never ran, no measurement) or `exhausted` (one of the 8 guard words at the bottom of the stack was overwritten, so the stack reached its limit and may have overflowed). Only `ok` is a valid peak.

### Power sensing and rear lights

Task SET04 adds USB presence, battery voltage, the ambient light reading and the four rear white LEDs. It provides the mechanism only: automatic lighting, power screens and policy are SET07 ([power settings](power-settings.md)). Like every other service here, these calls belong to core 0.

```c
bool zb_power_usb(void);                               /* VBUS_DETECT, GPIO12 */
zb_sense_status_t zb_power_light(uint16_t *out);       /* 0..65535, read_u16() scale */
zb_sense_status_t zb_power_battery(zb_battery_t *out); /* mV, percent, both raw means */
void zb_lights_set(const uint8_t level[4]);            /* CL0..CL3, 0..255 */
void zb_lights_get(uint8_t level[4]);
void zb_lights_reset(void);                            /* init() after a soft reset */
```

`_zeniba_board` binds them as `usb()`, `battery()`, `light()` and `lights()` ([lifecycle gate](lifecycle-gate.md#_zeniba_board)). `light()` and `battery()` raise `OSError(EBUSY)` for `ZB_SENSE_BUSY` and `OSError(EIO)` for `ZB_SENSE_ERROR`.

Sources: the vendor board header and `pins.csv`, `modules/common/badgeware/badge.py`, `modules/c/powman/powman.c` and `modules/python/hardware_test.py`, all tufty2350 v3.1.1.

| Quantity | Pin | How it is read | Vendor equivalent |
| --- | --- | --- | --- |
| USB power | GPIO12 VBUS_DETECT | `gpio_get`. High while USB supplies power. If the pin has another function, the service first restores the vendor configuration: SIO input with no pull. | `badge.usb_connected()` |
| Battery voltage | GPIO40 VBAT_SENSE (ADC 0), GPIO42 SENSE_1V1 (ADC 2) | mV = 2 × 1100 × mean(VBAT) / mean(1V1), rounded. The divider halves the cell voltage, and the ratio to the 1.1 V reference cancels supply drift. | `badge.battery_voltage()`, the same formula on `read_u16()` means; host tests agree within 1.5 mV |
| Battery percentage | | `round(123 − 123 / (1 + (v / 3.2)^80)^0.165)` clamped to 0 to 100, from a 10 mV table with interpolation, within 1 of the formula | `badge.battery_level()` |
| Ambient light | GPIO43 LIGHT_SENSE (ADC 3) | Mean of 8 conversions, scaled like `read_u16()`: `raw << 4 \| raw >> 8` | `badge.light_level()`. The factory test accepts 100 to 2000 |
| Rear lights | GPIO0 to 3, CL0 to CL3 | PWM slice 0 A/B and slice 1 A/B, divider 1, wrap 65535 (about 3.8 kHz at 250 MHz), compare level = level² × 65535 / 255² | `badge.caselights()`: 500 Hz, gamma 2.2 on a 0.0 to 1.0 value |

ADC sharing. The ADC has one multiplexer, and MicroPython's `machine.ADC` selects and converts without a lock, from either core. Each reading enables the block only if nobody has (as `machine.ADC` does), configures its pin with `adc_gpio_init`, discards the first conversion after switching the multiplexer, and averages the next 8. Each select and conversion takes about 2 µs at the 48 MHz ADC clock and runs with core 0's interrupts masked. After each conversion the service checks that the multiplexer still holds its channel. If a `machine.ADC` call on core 1 changed it, the reading fails with `ZB_SENSE_BUSY` instead of returning another channel's value. The reading also refuses to start while the ADC is free running, in round robin or feeding its FIFO. It puts the previously selected channel back. The service never touches the temperature sensor, the clock divider or the FIFO.

Rear lights and boot. The vendor powman constructor runs before `main()` on every reset. It leaves CL0 to CL3 as SIO outputs driven low and VBUS_DETECT as a pull-less input. The service touches neither pin group until it is called, so boot behavior is unchanged and the lights stay off. Any non-zero level gives all four pins to PWM. When all four levels are 0, the pins return to SIO outputs driven low, and only then do both slices stop. A MicroPython soft reset stops every PWM slice, which would freeze each light at its last output, so each `init()` calls `zb_lights_reset()`. It turns the lights off if this service or anything else left a light pin on PWM, and does nothing on a cold boot. A watchdog reset, the USB disk-mode reboot and the vendor long-press power-off all reset the chip, and the constructor (or `disable_caselight_pwm()` in the power-off path) drives the lights low again.

Sleep, power and other owners:

- V1 sleep is software only (U04). The panel goes dark, but the MCU keeps running, so lit rear lights stay lit. SET07's policy turns them off with the panel ([rear lights](power-settings.md#rear-lights)). The lights draw an unmeasured current on top of the 10-hour budget.
- The backlight is PWM slice 5 (GPIO26). No other pin the images drive maps to slices 0 and 1: the display pins are SIO or PIO, and GPIO16 to 19 are unused. CYW43 uses PIO on GPIO23 to 25 and 29, and none of those is an ADC input on RP2350B. These calls do not touch the radio. Charge status (CYW43 GPIO2, CHARGE_STAT) is therefore not offered, because reading it needs the radio.
- Apps must not use `machine.PWM` or `machine.Pin` on GPIO0 to 3, or `machine.ADC` on GPIO40, 42 and 43. A `machine.ADC` read on core 1 can make a reading here fail with `EBUSY`. It cannot make one wrong.
- Foreground apps reach these calls through `_zeniba_board` like the rest of the module. The rear lights are meant for the system, and the author guide does not list them.

Limitations: no reading has been taken on a retail badge. `SENSE_1V1` is treated as exactly 1.1 V, as the vendor does. The divider ratio, the reference's tolerance and whether `VBAT_SENSE` reads the cell or the charger path are unverified ([hardware study](hardware.md#power-and-sleep)). While USB charges the cell, the voltage and percentage read high. The vendor curve reaches 100% at 3.64 V and 0% at 3.05 V, ignores load, temperature and age, and resolves little of a LiPo's upper range, so it can drive a gauge but not a runtime estimate. The light value is raw: its direction (brighter is larger) and any lux scale are unknown. The rear lights' PWM frequency and gamma differ from the vendor's.

## Hardware ownership

The display and input services take only what the vendor display and input code take, plus button edge interrupts. They share interrupt lines through the SDK's shared and raw handler APIs, the way CYW43 shares `IO_IRQ_BANK0` for GPIO24.

| Resource | Owner | How claimed |
| --- | --- | --- |
| PIO1, GPIO base 16 | Display | `pio_set_gpio_base(pio1, 16)`. Fails if another owner already set PIO1 to base 0. |
| One PIO1 state machine, 2 instructions | Display | `pio_claim_unused_sm`, `pio_add_program`. The number is chosen at run time and reported as `display-hw sm=`. |
| One DMA channel | Display | `dma_claim_unused_channel`, reported as `display-hw dma=` |
| `DMA_IRQ_1` | Display | `irq_add_shared_handler`. The handler acknowledges only its own channel. |
| `IO_IRQ_BANK0`, GPIO21 rising edge | Display (TE) | Registered as the button handler below, for the same reason. The edge is enabled only while a VSYNC present waits. |
| `IO_IRQ_BANK0`, GPIO6, 7, 9, 10, 11, 22 falling and rising edges | Input | `gpio_add_raw_irq_handler_with_order_priority_masked` at `PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY`. MicroPython's machine_pin handler shares the bank interrupt at the default order priority and acknowledges every pin's edges, so this handler must run ahead of it. The pinned SDK runs the newest of equal priorities first, which is MicroPython's after every soft reset. A MicroPython soft reset disables the edge interrupts of every pin the board does not reserve, these six included; a later `zb_input_init()` enables the six again, and `_zeniba_board.init()` calls it every time. |
| PWM slice 5 channel A (GPIO26) | Display backlight | A MicroPython soft reset stops every slice; a later `zb_display_init()` starts this one again at the boot level, and `_zeniba_board.init()` calls it every time. |
| GPIO27, 28, 30, 31, 32 to 39 | Display | CS, DC, WR, RD, D0 to D7 |
| I2C0 on GPIO4/5 at 400 kHz, GPIO41 | RTC | GPIO41 also powers the panel |
| GPIO12 VBUS_DETECT | Power (read only) | Configured by the vendor powman constructor. Restored to an SIO input with no pull if found with another function. |
| ADC, GPIO40, 42, 43 (channels 0, 2, 3) | Power | Shared block, see [power sensing](#power-sensing-and-rear-lights). Enabled on first use if nobody has. |
| PWM slices 0 and 1, GPIO0 to 3 | Rear lights | Taken on the first non-zero level, released when all four are 0 and by `init()` after a soft reset. The bench image keeps its heartbeat on GPIO0 and does not call the lights. |
| Core 1 | Not used | P04 |
| GPIO24 (CYW43 data and host wake) | Not touched | P07 |
| GPIO0 | Bench image only | Heartbeat on rear LED CL0. The `_zeniba_board` images give GPIO0 to 3 to the rear lights instead |

CYW43 takes the first PIO block whose window covers GPIO23 to 29 and has a free state machine and program space ([peripheral table](reference-build.md#peripheral-allocation)). Initialize the display before the radio so PIO1 gets base 16 before anything else loads a program there.

## Memory

From the audit of the bench image (`result/memory.txt`):

| Item | Bench image | Reference image |
| --- | --- | --- |
| Framebuffer | 38,400 bytes, 160 × 120 RGB565 | 307,200 bytes, 320 × 240 RGBA8888 |
| Line buffers | 1,920 bytes | 1,920 bytes |
| Static SRAM, data and bss | 48,680 bytes, including USB stdio and the test app | 486,720 bytes |
| Core 0 stack | 2 KiB reserved by the SDK default | 12 KiB |

The audit fails if the framebuffer or line buffers change size or static SRAM exceeds 64 KiB. Stack and heap peaks need hardware. The `[sram]` line reports them, with `stack_status` saying whether the stack peak is valid.

## Timing expected at 250 MHz

These are calculations from the code, not measurements.

| Quantity | Expected | Reported as |
| --- | --- | --- |
| PIO clock | 250 MHz / 6 = 41.7 MHz, 2 cycles per byte, 20.8 MB/s | `display-hw clkdiv_x256=1536` |
| Frame on the wire | 153,600 bytes at 12 system clocks each, 7,372.8 µs at least | `display frame_us_*` |
| Column conversion in the interrupt | 120 pixels, a few microseconds, 158 times per frame | `display irq_refill_us_*` |
| Panel refresh with `FRCTRL2 0x0F` | about 60 Hz per the vendor table | `display te_wait_us_max` |
| RTC read | 9 bytes at 400 kHz, about 0.25 ms | `rtc read_us_*` |
| Button settle | 2 ms after the observation of the edge that starts the down level, plus the interrupt latency before it | `input latency_us_*` |

## Integration interface for P04

P04 decides how the experiment image is built. To link the board services into it:

1. Pass the pinned trees that the reference build already places in its build root: `-DZENIBA_TUFTY2350_DIR=<root>/tufty2350` and `-DPIMORONI_PICO_PATH=<root>/pimoroni-pico`. Then `include(experiment/board-services/board_services.cmake)` and link `zeniba_board_services`. The file reuses the `pimoroni_i2c` and `pcf85063a` targets if the MicroPython user modules already define them.
2. Remove `include(modules/c/st7789/micropython)` from the board's user modules. The vendor module claims the same PIO1 state machine slot, DMA channel and pins, reserves the 300 KiB RGBA framebuffer and blocks in `update()`.
3. Call `zb_rtc_init` (it raises POWER_EN), then `zb_display_init`, then `zb_input_init` on core 0 before the radio starts. Keep calling `zb_input_poll` and `zb_display_poll` from core 0's dispatch loop between callbacks.
4. Choose the ABI. The board services build either way. Only the Rust library constrains it.
5. Do not call `zb_diag_psram_test` on PSRAM that holds the MicroPython heap.

The vendor stock apps expect the `_input` module and the `st7789` bindings. The P08 lifecycle image follows these steps and binds the services as `_zeniba_board` ([lifecycle gate](lifecycle-gate.md#_zeniba_board)).

## Bench procedure

Flashing a badge needs a separate, explicit request. These steps are for that run. Record for each: board (revision if visible), firmware commit and image SHA-256, clock, what was expected and what was observed, and the serial log with any credentials removed.

### 1. Back up the badge

1. On the stock firmware, double-press RESET to enter disk mode. Copy the whole `TUFTY` drive to the host and eject.
2. Back up the LittleFS root, which disk mode does not export: `mpremote connect /dev/ttyACM0 cp -r :/ ./tufty-littlefs-backup/`.
3. Record the stock version shown by `mpremote connect /dev/ttyACM0 exec "import os; print(os.uname())"`.

### 2. Verify the reference image

Build `nix build .#tufty2350-reference` and flash `result/tufty2350-reference.uf2` (firmware and ROMFS only, the FAT and LittleFS regions stay): hold HOME/BOOT, tap RESET, copy the file to the `RP2350` drive. Then check:

| Function | Step | Pass |
| --- | --- | --- |
| Display | Stock launcher appears | Readable image, correct colors and orientation |
| Buttons | `mpremote exec "from machine import Pin; a = Pin(Pin.board.BUTTON_A, Pin.IN, Pin.PULL_UP); h = Pin(Pin.board.BUTTON_HOME, Pin.IN, Pin.PULL_UP); print([a.value(), h.value()])"` while holding A | `[0, 1]`. Configure the pins as inputs first: after Ctrl-C stops the stock launcher, `Pin.board.BUTTON_A.value()` alone read 1 throughout every press on the retail badge (10 December 2026) |
| RTC | `mpremote exec "from machine import I2C; from pcf85063a import PCF85063A; print(PCF85063A(I2C()).datetime())"` twice, 5 s apart | Seconds advance |
| PSRAM | `mpremote exec "import gc; print(gc.mem_free())"` | Several MB free, since the GC heap is in PSRAM |
| Wi-Fi | `mpremote exec "import network; w=network.WLAN(network.STA_IF); w.active(True); print(w.scan())"`, then connect to the test network | Networks listed, `w.isconnected()` true |

### 3. Run the board-services image

1. `nix build .#tufty2350-boardtest` and record `sha256sum result/zenibaos-boardtest.uf2`.
2. Check what the file writes before copying it. `nix build .#checks.x86_64-linux.tufty2350-boardtest` writes `result/uf2-layout.txt`, one line per contiguous flash range in the UF2, read from the block headers. The audit fails unless the file holds exactly one RP2350 ARM Secure range starting at `0x10000000` and ending at or below the ROMFS partition at `0x10200000`, plus the 256-byte RP2350-E10 block at `0x10ffff00` that the stock image also carries. So ROMFS and the FAT volume are not written. `picotool info -a result/zenibaos-boardtest.uf2` reports the code end as `binary end`. The UF2 range ends at that address rounded up to a 256-byte block. Record the range with the image hash.
3. Hold HOME/BOOT, tap RESET and copy `zenibaos-boardtest.uf2` to `RP2350`.
4. Open the serial port within 1.5 s to catch the boot report: `picocom -b 115200 /dev/ttyACM0`, or reconnect and type `diag`.
5. Set the clock: `time 2026-12-05 13:45:00` (any current UTC time). Expect `[console] rtc set status=ok`. Any other status means the time was not written and verified.
6. Run through the checks below. Leave it running for at least 60 s so the 10 s reports accumulate.
7. To return to stock firmware, flash `tufty2350-reference.uf2` or the published `tufty-v3.1.1-micropython.uf2` the same way, then restore the backups if anything is missing.

| Check | What to do | Pass | Log lines |
| --- | --- | --- | --- |
| Image and doubling | Look at the screen | "ZENIBA BOARD TEST", date, large time, six button boxes, counters. Square 2 × 2 pixels, no tearing diagonal, white text on black | photo |
| RTC drawn | Watch for 10 s | Time advances once per second. After `time ...` it is white with `RTC OK`, and `set_errors=0` | `[rtc]` |
| RTC unset | Before step 5 on a fresh or battery-removed badge | Amber time and `RTC UNSET - SET OVER USB` | `[boot] ... rtc=unset` |
| Button during transfer | Press each button a few times, short and long, HOME included | A box turns green while held. Some `[event]` lines show `context=streaming during_transfer=1` together with `dma_busy_before=1 dma_busy_after=1` or `dma_chunks` above 0, and `[app] presses_streaming` is above 0. Lines with `context=wait-te`, `idle`, `mixed`, `unconfirmed` or `display-off` do not count as handled during a transfer. Record `presses_unconfirmed` | `[event]`, `[input]`, `[app]` |
| Short taps | Tap each button as briefly as possible | One press and one release per tap. No press without a matching release. Record `coalesced`, `late`, `resyncs` and `lost_taps` | `[event]`, `[input]` |
| Latency | Same | `latency_us` about 2,000 to 3,000 predicted. Record the value | `[input] latency_us_max` |
| Frame timing | Read a 10 s report | `frame_us_min` at least 7,372. `te_timeouts=0` | `[display]` |
| TE | Same | `te_waits` grows with `frames`, `te_wait_us_max` below about 17,000 | `[display]` |
| PSRAM | Boot report, and `psram` | `[psram] available=1 size=8388608`, `[psram-test] ... errors=0` | `[psram]`, `[psram-test]` |
| Clock | Boot report | `[clock] sys_hz=250000000 vreg_mv=1200` | `[clock]` |
| Claims | Boot report | `pio1_sm` has one bit, `pio_gpio_base=0,16,0`, one DMA bit, `irq_dma1=1 irq_bank0=1` | `[claims]`, `[display-hw]` |
| Memory | After 60 s | `stack_status=ok`, `stack_peak` recorded, `heap_used` small. `exhausted` or `unpainted` fails the check | `[sram]` |

If `te_timeouts` grows with every frame, the TE edge never arrives. Record that, since it settles the polarity question, and note that the frames still present.

### 4. Power sensing and rear lights (SET04)

These steps run on any image with `_zeniba_board`, such as the V1 candidate. Stop the shell with Ctrl-C over `mpremote`. Then run `import _zeniba_board as b; b.init()` and use the calls below. Record the multimeter readings next to the badge's values.

| Check | What to do | Pass |
| --- | --- | --- |
| Boot state | Power on and watch the rear lights through boot, the launcher and a soft reset | Lights stay dark. `b.lights()` is `(0, 0, 0, 0)` |
| USB | `b.usb()` on USB, then on battery only (log over a USB isolator, or show the value on screen) | `True`, then `False` |
| Battery voltage | `b.battery()` five times on battery, and measure the cell at its connector | Within 50 mV of the meter. Record the readings, their spread and the meter value |
| Charging offset | `b.battery()` on USB with a partly charged cell | Record how far it reads above the battery-only value |
| Light | `b.light()` covered, in room light and under a lamp | Record the three values. Check whether brighter reads larger and the room value falls within the factory 100 to 2000 |
| Lights | `b.lights(255)`, `b.lights(16)`, `b.lights(255, 0, 0, 0)`, each `(0, 255, 0, 0)` in turn, then `b.lights(0)` | Each LED lights alone in CL0 to CL3 order, with no visible flicker at 16. `lights(0)` turns all off |
| Soft reset | `b.lights(255)`, then Ctrl-D, then `b.init()` | Lights off after `init()` |
| Coexistence | With the lights at 255, draw a frame, change `b.backlight()` and fetch over Wi-Fi | Backlight and lights independent, display and transfer unaffected |
| ADC sharing | `import machine; machine.ADC(machine.ADC.CORE_TEMP).read_u16()`, then `b.battery()` | The battery reading is unchanged |

## Open hardware gates

These stay pending until an authorized run on a retail Tufty records them.

1. Reference image on a backed-up badge: display, buttons, RTC, PSRAM and Wi-Fi association.
2. Board-services image shows a correct picture: byte order, color inversion, orientation, 2 × 2 doubling.
3. TE polarity and whether edge-triggered VSYNC avoids tearing.
4. Frame time, interrupt conversion cost and TE wait at 250 MHz.
5. A button press handled while a frame transfer is active (`context=streaming` with DMA busy or chunks completing), with its latency, and short taps on every button including HOME. The image times edges when the interrupt or poll observes them and does not measure interrupt latency, so a tap close to 2 ms can land either way and the recorded latency starts at the observation, not at the pin.
6. RTC read and verified set, and the oscillator-stop flag after battery removal.
7. PSRAM size, pattern test errors and uncached throughput.
8. The run-time PIO state machine, DMA channel and interrupt core.
9. Core 0 stack peak with `stack_status=ok`, and heap peak.
10. Display and radio together. This image does not start CYW43, so P04 or P07 records coexistence once both run in one image.
11. SET04: VBUS_DETECT level on and off USB; battery millivolts against a meter on battery and on USB; light readings in three lighting conditions, with their direction; each rear light alone and dimmed without flicker; lights dark through boot and off after a soft reset; lights and backlight independent while Wi-Fi transfers.
