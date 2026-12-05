// SPDX-License-Identifier: Apache-2.0
//
// Host tests for the device-independent board-services code. The
// board-services-tests flake check builds and runs them. See
// docs/board-services.md for the equivalent local command.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zb_buttons.h"
#include "zb_clockface.h"
#include "zb_frame.h"
#include "zb_time.h"

static int failures;
static int checks;

#define CHECK(cond)                                                                   \
    do {                                                                              \
        checks++;                                                                     \
        if (!(cond)) {                                                                \
            failures++;                                                               \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                             \
    } while (0)

static uint32_t rng = 0x2350u;
static uint32_t next_rand(void) {
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng;
}

static uint16_t be_to_native(uint16_t wire) {
    return (uint16_t)((wire << 8) | (wire >> 8));
}

// Emulates the panel: the stream fills GRAM 240 pixels per panel column, left
// to right. Returns the landscape image the wearer sees.
static void emulate_panel(const uint16_t *stream_pixels, size_t count, uint16_t *panel) {
    for (size_t k = 0; k < count; k++) {
        size_t px = k / ZB_PANEL_HEIGHT;
        size_t py = k % ZB_PANEL_HEIGHT;
        panel[py * ZB_PANEL_WIDTH + px] = be_to_native(stream_pixels[k]);
    }
}

static void test_convert_column(void) {
    static uint16_t fb[ZB_LORES_PIXELS];
    static uint16_t chunk[ZB_CHUNK_PIXELS] __attribute__((aligned(4)));
    for (unsigned i = 0; i < ZB_LORES_PIXELS; i++) {
        fb[i] = (uint16_t)next_rand();
    }
    for (unsigned x = 0; x < ZB_LORES_WIDTH; x += 37) {
        memset(chunk, 0xa5, sizeof chunk);
        zb_convert_column(fb, x, chunk);
        for (unsigned y = 0; y < ZB_LORES_HEIGHT; y++) {
            uint16_t want = fb[y * ZB_LORES_WIDTH + x];
            CHECK(be_to_native(chunk[2 * y]) == want);
            CHECK(be_to_native(chunk[2 * y + 1]) == want);
            CHECK(be_to_native(chunk[ZB_PANEL_HEIGHT + 2 * y]) == want);
            CHECK(be_to_native(chunk[ZB_PANEL_HEIGHT + 2 * y + 1]) == want);
        }
    }
    CHECK(ZB_CHUNK_BYTES == 960);
    CHECK(ZB_CHUNKS_PER_FRAME * ZB_CHUNK_BYTES == ZB_PANEL_WIDTH * ZB_PANEL_HEIGHT * 2);
}

// Drives the stream exactly as the DMA interrupt does and checks that the
// panel shows every source pixel doubled 2 x 2, and that a refill never
// writes the buffer the DMA engine is reading.
static void test_stream_frame(void) {
    static uint16_t fb[ZB_LORES_PIXELS];
    static uint16_t a[ZB_CHUNK_PIXELS] __attribute__((aligned(4)));
    static uint16_t b[ZB_CHUNK_PIXELS] __attribute__((aligned(4)));
    static uint16_t wire[ZB_PANEL_WIDTH * ZB_PANEL_HEIGHT];
    static uint16_t panel[ZB_PANEL_WIDTH * ZB_PANEL_HEIGHT];
    for (unsigned i = 0; i < ZB_LORES_PIXELS; i++) {
        fb[i] = (uint16_t)next_rand();
    }

    zb_stream_t s;
    zb_stream_begin(&s, fb, a, b);
    size_t sent = 0;
    unsigned chunks = 0;
    const uint16_t *p = zb_stream_next(&s);
    while (p) {
        CHECK(p == a || p == b);
        // The "DMA" copies the chunk out. Meanwhile the CPU refills the other buffer.
        static uint16_t snapshot[ZB_CHUNK_PIXELS];
        memcpy(snapshot, p, sizeof snapshot);
        zb_stream_refill(&s);
        CHECK(memcmp(snapshot, p, sizeof snapshot) == 0);
        CHECK(!zb_stream_done(&s));
        memcpy(wire + sent, p, ZB_CHUNK_BYTES);
        sent += ZB_CHUNK_PIXELS;
        chunks++;
        p = zb_stream_next(&s);
    }
    CHECK(chunks == ZB_CHUNKS_PER_FRAME);
    CHECK(zb_stream_done(&s));
    CHECK(zb_stream_next(&s) == NULL);
    zb_stream_refill(&s);  // harmless after the end

    emulate_panel(wire, sent, panel);
    unsigned mismatches = 0;
    for (unsigned y = 0; y < ZB_PANEL_HEIGHT; y++) {
        for (unsigned x = 0; x < ZB_PANEL_WIDTH; x++) {
            if (panel[y * ZB_PANEL_WIDTH + x] != fb[(y / 2) * ZB_LORES_WIDTH + x / 2]) {
                mismatches++;
            }
        }
    }
    CHECK(mismatches == 0);
}

static void test_debounce(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    // A clean press is accepted after the settle time, then held, then released.
    zb_debounce_init(&d, 0, 1000);
    r = zb_debounce_step(&d, ZB_BUTTON_A, ZB_BUTTON_A, 1100, settle);
    CHECK(r.pressed == 0 && r.held == 0);
    r = zb_debounce_step(&d, ZB_BUTTON_A, 0, 1100 + settle, settle);
    CHECK(r.pressed == ZB_BUTTON_A && r.held == ZB_BUTTON_A && r.released == 0);
    r = zb_debounce_step(&d, ZB_BUTTON_A, 0, 1100 + 5 * settle, settle);
    CHECK(r.pressed == 0 && r.held == ZB_BUTTON_A);
    r = zb_debounce_step(&d, 0, 0, 20000, settle);
    CHECK(r.released == 0 && r.held == ZB_BUTTON_A);
    r = zb_debounce_step(&d, 0, 0, 20000 + settle, settle);
    CHECK(r.released == ZB_BUTTON_A && r.held == 0 && r.pressed == 0);

    // Contact bounce on press produces one press, not several.
    zb_debounce_init(&d, 0, 0);
    unsigned presses = 0;
    uint32_t t = 100;
    for (int i = 0; i < 6; i++) {
        r = zb_debounce_step(&d, (i & 1) ? 0 : ZB_BUTTON_B, ZB_BUTTON_B, t, settle);
        presses += __builtin_popcount(r.pressed);
        t += 300;
    }
    for (int i = 0; i < 10; i++) {
        r = zb_debounce_step(&d, ZB_BUTTON_B, 0, t, settle);
        presses += __builtin_popcount(r.pressed);
        t += 500;
    }
    CHECK(presses == 1);
    CHECK(d.stable == ZB_BUTTON_B && d.pending == 0);

    // A tap shorter than one poll interval is caught by the interrupt latch:
    // the poll never saw the button down.
    zb_debounce_init(&d, 0, 0);
    r = zb_debounce_step(&d, 0, ZB_BUTTON_HOME, 50000, settle);
    CHECK(r.pressed == ZB_BUTTON_HOME && r.released == ZB_BUTTON_HOME && r.held == 0);
    r = zb_debounce_step(&d, 0, 0, 60000, settle);
    CHECK(r.pressed == 0 && r.released == 0);

    // A tap whose release has not settled yet is reported once it has.
    zb_debounce_init(&d, 0, 0);
    r = zb_debounce_step(&d, ZB_BUTTON_C, ZB_BUTTON_C, 10000, settle);
    CHECK(r.pressed == 0);
    r = zb_debounce_step(&d, 0, 0, 10500, settle);
    CHECK(r.pressed == 0);
    r = zb_debounce_step(&d, 0, 0, 10500 + settle, settle);
    CHECK(r.pressed == ZB_BUTTON_C && r.released == ZB_BUTTON_C);

    // Buttons held at start are held without a press event.
    zb_debounce_init(&d, ZB_BUTTON_UP | 0xc0, 0);
    r = zb_debounce_step(&d, ZB_BUTTON_UP, 0, 10 * settle, settle);
    CHECK(r.held == ZB_BUTTON_UP && r.pressed == 0);

    // Two buttons change independently.
    zb_debounce_init(&d, 0, 0);
    zb_debounce_step(&d, ZB_BUTTON_A, 0, 1000, settle);
    zb_debounce_step(&d, ZB_BUTTON_A | ZB_BUTTON_DOWN, 0, 1000 + settle / 2, settle);
    r = zb_debounce_step(&d, ZB_BUTTON_A | ZB_BUTTON_DOWN, 0, 1000 + settle, settle);
    CHECK(r.pressed == ZB_BUTTON_A && r.held == ZB_BUTTON_A);
    r = zb_debounce_step(&d, ZB_BUTTON_A | ZB_BUTTON_DOWN, 0, 1000 + settle / 2 + settle, settle);
    CHECK(r.pressed == ZB_BUTTON_DOWN && r.held == (ZB_BUTTON_A | ZB_BUTTON_DOWN));

    // The microsecond timer wraps after about 71 minutes.
    zb_debounce_init(&d, 0, 0xffffff00u);
    zb_debounce_step(&d, ZB_BUTTON_A, 0, 0xffffff00u, settle);
    r = zb_debounce_step(&d, ZB_BUTTON_A, 0, 0xffffff00u + settle, settle);
    CHECK(r.pressed == ZB_BUTTON_A);
}

static void test_time(void) {
    zb_time_t t;
    // 2026-12-05 13:45:09, Saturday, oscillator running.
    const uint8_t regs[7] = {0x09, 0x45, 0x13, 0x05, 0x06, 0x12, 0x26};
    CHECK(zb_rtc_decode(regs, &t) == ZB_RTC_OK);
    CHECK(t.year == 2026 && t.month == 12 && t.day == 5 && t.weekday == 6);
    CHECK(t.hour == 13 && t.minute == 45 && t.second == 9);
    CHECK(zb_weekday(2026, 12, 5) == 6);
    CHECK(zb_weekday(2000, 1, 1) == 6);
    CHECK(zb_weekday(2024, 2, 29) == 4);

    uint8_t enc[7];
    zb_rtc_encode(&t, enc);
    CHECK(memcmp(enc, regs, sizeof enc) == 0);

    // Oscillator-stop flag: value decoded, status says it is not trustworthy.
    uint8_t stopped[7];
    memcpy(stopped, regs, sizeof stopped);
    stopped[0] |= 0x80;
    CHECK(zb_rtc_decode(stopped, &t) == ZB_RTC_UNSET);
    CHECK(t.second == 9);
    // Encoding always clears the flag, so a set clears ZB_RTC_UNSET.
    zb_rtc_encode(&t, enc);
    CHECK((enc[0] & 0x80) == 0);

    // Power-on reset value of a PCF85063A: 2000-01-01 00:00:00 with OS set.
    const uint8_t por[7] = {0x80, 0x00, 0x00, 0x01, 0x06, 0x01, 0x00};
    CHECK(zb_rtc_decode(por, &t) == ZB_RTC_UNSET);
    CHECK(t.year == 2000 && t.month == 1 && t.day == 1);

    // Invalid BCD and impossible dates are rejected without touching *out.
    zb_time_t keep = t;
    const uint8_t bad_bcd[7] = {0x0a, 0x45, 0x13, 0x05, 0x06, 0x12, 0x26};
    CHECK(zb_rtc_decode(bad_bcd, &t) == ZB_RTC_INVALID);
    const uint8_t bad_date[7] = {0x00, 0x00, 0x00, 0x30, 0x00, 0x02, 0x26};
    CHECK(zb_rtc_decode(bad_date, &t) == ZB_RTC_INVALID);
    const uint8_t bad_hour[7] = {0x00, 0x00, 0x24, 0x01, 0x00, 0x01, 0x26};
    CHECK(zb_rtc_decode(bad_hour, &t) == ZB_RTC_INVALID);
    const uint8_t all_ff[7] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    CHECK(zb_rtc_decode(all_ff, &t) == ZB_RTC_INVALID);
    CHECK(memcmp(&keep, &t, sizeof t) == 0);
    const uint8_t leap_day[7] = {0x00, 0x00, 0x00, 0x29, 0x04, 0x02, 0x24};
    CHECK(zb_rtc_decode(leap_day, &t) == ZB_RTC_OK);

    // Text form.
    CHECK(zb_time_parse("2026-12-05 13:45:09", &t));
    CHECK(t.weekday == 6 && t.hour == 13);
    CHECK(zb_time_parse("2026-12-05T13:45:09\r", &t));
    char buf[20];
    CHECK(zb_time_format(&t, buf, sizeof buf));
    CHECK(strcmp(buf, "2026-12-05 13:45:09") == 0);
    CHECK(!zb_time_format(&t, buf, 19));
    CHECK(!zb_time_parse("2026-02-29 00:00:00", &t));
    CHECK(!zb_time_parse("2100-01-01 00:00:00", &t));
    CHECK(!zb_time_parse("2026-13-01 00:00:00", &t));
    CHECK(!zb_time_parse("2026-12-05 24:00:00", &t));
    CHECK(!zb_time_parse("2026-12-05 13:45:0", &t));
    CHECK(!zb_time_parse("2026-12-05 13:45:09x", &t));
    CHECK(strcmp(zb_rtc_status_name(ZB_RTC_UNSET), "unset") == 0);
}

static unsigned count_color(const uint16_t *fb, int x, int y, int w, int h, uint16_t color) {
    unsigned n = 0;
    for (int row = y; row < y + h; row++) {
        for (int col = x; col < x + w; col++) {
            n += fb[row * (int)ZB_LORES_WIDTH + col] == color;
        }
    }
    return n;
}

static void test_clockface(void) {
    // Guard words around the framebuffer catch out-of-bounds writes.
    static uint16_t mem[ZB_LORES_PIXELS + 64];
    uint16_t *fb = mem + 32;
    for (unsigned i = 0; i < 32; i++) {
        mem[i] = 0x5a5a;
        mem[ZB_LORES_PIXELS + 32 + i] = 0x5a5a;
    }
    const uint16_t white = zb_rgb565(255, 255, 255);
    const uint16_t green = zb_rgb565(0, 200, 0);
    const uint16_t red = zb_rgb565(255, 0, 0);

    zb_clockface_t s = {0};
    s.rtc = ZB_RTC_OK;
    CHECK(zb_time_parse("2026-12-05 13:45:09", &s.time));
    s.presses = 4294967295u;
    s.presses_busy = 4294967295u;
    s.frames = 4294967295u;
    zb_clockface_render(fb, &s);

    // The time is drawn at scale 3 in white and fits on screen.
    int w = zb_text_width("13:45:09", 3);
    CHECK(w == 141);
    unsigned time_px = count_color(fb, 0, 28, (int)ZB_LORES_WIDTH, 21, white);
    CHECK(time_px > 300);
    CHECK(count_color(fb, 0, 70, (int)ZB_LORES_WIDTH, 15, green) == 0);

    // A different time changes the time area only.
    static uint16_t other[ZB_LORES_PIXELS];
    zb_clockface_t s2 = s;
    s2.time.second = 10;
    zb_clockface_render(other, &s2);
    unsigned diff_inside = 0, diff_outside = 0;
    for (unsigned y = 0; y < ZB_LORES_HEIGHT; y++) {
        for (unsigned x = 0; x < ZB_LORES_WIDTH; x++) {
            if (fb[y * ZB_LORES_WIDTH + x] != other[y * ZB_LORES_WIDTH + x]) {
                (y >= 28 && y < 49 ? &diff_inside : &diff_outside)[0]++;
            }
        }
    }
    CHECK(diff_inside > 0 && diff_outside == 0);

    // A held button fills its box.
    s.buttons_held = ZB_BUTTON_HOME;
    zb_clockface_render(fb, &s);
    CHECK(count_color(fb, 0, 70, (int)ZB_LORES_WIDTH, 15, green) > 200);

    // An RTC failure shows dashes in red.
    s.rtc = ZB_RTC_IO_ERROR;
    zb_clockface_render(fb, &s);
    CHECK(count_color(fb, 0, 28, (int)ZB_LORES_WIDTH, 21, red) > 100);

    // Clipping: text and rectangles partly or fully off screen.
    zb_draw_text(fb, -20, -5, "88888888888888888888888888888888", 4, white);
    zb_fill_rect(fb, 150, 110, 100, 100, white);
    zb_fill_rect(fb, -100, -100, 50, 50, white);
    for (unsigned i = 0; i < 32; i++) {
        CHECK(mem[i] == 0x5a5a);
        CHECK(mem[ZB_LORES_PIXELS + 32 + i] == 0x5a5a);
    }
}

int main(void) {
    test_convert_column();
    test_stream_frame();
    test_debounce();
    test_time();
    test_clockface();
    printf("board-services host tests: %d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
