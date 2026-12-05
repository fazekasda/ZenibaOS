// SPDX-License-Identifier: Apache-2.0
//
// Board-services bench image for Tufty 2350. Brings up the RTC, display,
// buttons and PSRAM with the board-services drivers, draws the RTC time at
// 160 x 120 with pixel doubling, presents frames back to back so button
// presses land while a transfer is active, records what the display was doing
// while each press was handled, and prints diagnostics on the USB serial port. Core 1 stays idle. docs/board-services.md has the bench steps.
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "hardware/gpio.h"
#include "pico/stdlib.h"
#include "zb_buttons.h"
#include "zb_clockface.h"
#include "zb_diag.h"
#include "zb_display.h"
#include "zb_input.h"
#include "zb_rtc.h"

#include "hardware/clocks.h"

// Timing results are only comparable with the stock image at its clock. The
// vendor board header selects 250 MHz; runtime init applies it before main.
_Static_assert(SYS_CLK_HZ == 250000000, "bench timings assume the vendor 250 MHz system clock");

#ifndef ZENIBA_BOARDTEST_VERSION
#define ZENIBA_BOARDTEST_VERSION "dev"
#endif

#define HEARTBEAT_LED_PIN 0u          // rear LED CL0, as in the LED bring-up image
#define RTC_POLL_US 100000u
#define REPORT_PERIOD_US 10000000u
#define PSRAM_BOOT_TEST_BYTES (8u * 1024u * 1024u)

// The vendor board header routes the SDK's panic() here, the name MicroPython
// provides in the stock image.
void __attribute__((noreturn)) mp_pico_panic(const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    printf("\n[panic] ");
    vprintf(fmt, args);
    printf("\n");
    va_end(args);
    for (;;) {
        gpio_put(HEARTBEAT_LED_PIN, 1);
        sleep_ms(100);
        gpio_put(HEARTBEAT_LED_PIN, 0);
        sleep_ms(100);
    }
}

static zb_clockface_t face;

static void report(void) {
    zb_diag_snapshot_t snap;
    zb_diag_collect(&snap);
    zb_diag_print(&snap);
    printf("[app] presses=%lu presses_streaming=%lu presses_wait_te=%lu presses_idle=%lu "
           "presses_mixed=%lu presses_unconfirmed=%lu presses_display_off=%lu rtc=%s\n",
           (unsigned long)face.presses,
           (unsigned long)face.presses_by_context[ZB_PRESS_STREAMING],
           (unsigned long)face.presses_by_context[ZB_PRESS_WAIT_TE],
           (unsigned long)face.presses_by_context[ZB_PRESS_IDLE],
           (unsigned long)face.presses_by_context[ZB_PRESS_MIXED],
           (unsigned long)face.presses_by_context[ZB_PRESS_UNCONFIRMED],
           (unsigned long)face.presses_by_context[ZB_PRESS_DISPLAY_OFF],
           zb_rtc_status_name(face.rtc));
}

static void psram_test(uint32_t seed) {
    zb_psram_test_t t;
    if (zb_diag_psram_test(0, PSRAM_BOOT_TEST_BYTES, seed, &t)) {
        zb_diag_print_psram(&t);
    } else {
        printf("[psram-test] skipped: PSRAM not available\n");
    }
}

static void handle_line(char *line) {
    zb_time_t t;
    if (strncmp(line, "time ", 5) == 0) {
        if (!zb_time_parse(line + 5, &t)) {
            printf("[console] bad time, expected: time YYYY-MM-DD HH:MM:SS\n");
            return;
        }
        zb_rtc_status_t status = zb_rtc_set(&t);
        printf("[console] rtc set status=%s\n", zb_rtc_status_name(status));
    } else if (strcmp(line, "diag") == 0) {
        report();
    } else if (strcmp(line, "psram") == 0) {
        psram_test(time_us_32());
    } else if (strcmp(line, "reset-stats") == 0) {
        zb_display_reset_stats();
        printf("[console] display stats reset\n");
    } else if (line[0] != '\0') {
        printf("[console] commands: time YYYY-MM-DD HH:MM:SS | diag | psram | reset-stats\n");
    }
}

static void poll_console(void) {
    static char line[48];
    static size_t len;
    int c = getchar_timeout_us(0);
    while (c != PICO_ERROR_TIMEOUT) {
        if (c == '\r' || c == '\n') {
            line[len] = '\0';
            handle_line(line);
            len = 0;
        } else if (len < sizeof line - 1) {
            line[len++] = (char)c;
        }
        c = getchar_timeout_us(0);
    }
}

static uint8_t lowest_bit(uint8_t mask) {
    return (uint8_t)(mask & (uint8_t)-mask);
}

int main(void) {
    zb_diag_paint_stack();
    gpio_init(HEARTBEAT_LED_PIN);
    gpio_set_dir(HEARTBEAT_LED_PIN, GPIO_OUT);
    stdio_init_all();

    face.rtc = zb_rtc_init();
    zb_display_status_t display = zb_display_init();
    zb_input_init();

    // Give a host a moment to open the serial port before the boot report.
    sleep_ms(1500);
    printf("\n[boot] zenibaos-boardtest %s display=%d rtc=%s\n", ZENIBA_BOARDTEST_VERSION,
           display, zb_rtc_status_name(face.rtc));
    psram_test(0x2350u);
    report();

    uint32_t last_rtc = time_us_32() - RTC_POLL_US;
    uint32_t last_report = time_us_32();
    uint32_t last_beat = time_us_32();
    bool led = false;

    for (;;) {
        uint32_t now = time_us_32();
        // Sample the display around the poll and the handling. A press counts
        // as handled during a transfer only if both samples are STREAMING in
        // the same frame and the DMA engine confirms it: the channel was busy
        // at both samples or chunks completed in between. zb_display_ready()
        // answers a different question, whether the framebuffer may be drawn,
        // and is false while waiting for TE and when the display failed to
        // start.
        zb_display_sample_t before, after;
        zb_display_sample(&before);
        zb_input_event_t ev = zb_input_poll();
        if (ev.buttons.pressed) {
            face.last_pressed = lowest_bit(ev.buttons.pressed);
        }
        zb_display_sample(&after);
        zb_press_context_t context = zb_press_context(&before, &after);
        zb_clockface_count_presses(&face, ev.buttons.pressed, context);
        if (ev.buttons.pressed || ev.buttons.released || ev.buttons.lost) {
            printf("[event] t_us=%lu pressed=0x%02x released=0x%02x held=0x%02x queued=0x%02x lost=0x%02x context=%s "
                   "display_before=%s display_after=%s frame_seq=%lu dma_busy_before=%d "
                   "dma_busy_after=%d dma_chunks=%lu during_transfer=%d latency_us=%lu\n",
                   (unsigned long)ev.now_us, ev.buttons.pressed, ev.buttons.released,
                   ev.buttons.held, ev.buttons.queued, ev.buttons.lost, zb_press_context_name(context),
                   zb_display_state_name(before.state), zb_display_state_name(after.state),
                   (unsigned long)after.frame_seq, before.dma_busy, after.dma_busy,
                   (unsigned long)(after.chunks_done - before.chunks_done),
                   context == ZB_PRESS_STREAMING,
                   (unsigned long)(ev.buttons.pressed ? ev.now_us - ev.first_edge_us : 0u));
        }
        face.buttons_held = ev.buttons.held;

        if (now - last_rtc >= RTC_POLL_US) {
            last_rtc = now;
            face.rtc = zb_rtc_read(&face.time);
        }

        zb_display_poll();
        if (display == ZB_DISPLAY_OK && zb_display_ready()) {
            zb_display_stats_t stats;
            zb_display_get_stats(&stats);
            face.frames = stats.frames;
            zb_clockface_render(zb_display_framebuffer(), &face);
            zb_display_present(ZB_PRESENT_VSYNC);
        }

        poll_console();

        if (now - last_report >= REPORT_PERIOD_US) {
            last_report = now;
            report();
        }
        if (now - last_beat >= 500000u) {
            last_beat = now;
            led = !led;
            gpio_put(HEARTBEAT_LED_PIN, led);
        }
    }
}
