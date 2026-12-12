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
#include "zb_rtc_io.h"
#include "zb_stack.h"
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

// Indices into the ZB_BUTTON_* layout.
enum { IDX_DOWN = 0, IDX_UP = 1, IDX_C = 2, IDX_B = 3, IDX_A = 4, IDX_HOME = 5 };

// The tests drive the debouncer through the same call the interrupt handler
// makes: the acknowledged latch bits, the pin level read after them (active
// low) and the time read after that.
static zb_latch_result_t irq(zb_debounce_t *d, unsigned i, uint32_t latches, bool down, uint32_t t) {
    return zb_debounce_latched(d, i, latches, !down, t);
}
// One clean transition seen by its own interrupt.
static zb_latch_result_t edge(zb_debounce_t *d, unsigned i, bool down, uint32_t t) {
    return irq(d, i, down ? ZB_GPIO_EDGE_FALL : ZB_GPIO_EDGE_RISE, down, t);
}
// Both latches set when the interrupt ran: two or more transitions.
static zb_latch_result_t coalesced(zb_debounce_t *d, unsigned i, bool down, uint32_t t) {
    return irq(d, i, ZB_GPIO_EDGE_FALL | ZB_GPIO_EDGE_RISE, down, t);
}

static zb_buttons_t poll_at(zb_debounce_t *d, uint8_t raw, uint32_t t) {
    return zb_debounce_poll(d, raw, 0, t);
}

static void test_debounce_basic(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    // A clean press held across polls is accepted exactly settle_us after its
    // edge, then held, then released settle_us after the release edge.
    zb_debounce_init(&d, 0, 0, settle);
    CHECK(edge(&d, IDX_A, true, 1000) == ZB_LATCH_EDGE);
    r = poll_at(&d, ZB_BUTTON_A, 1500);
    CHECK(r.pressed == 0 && r.held == 0);
    r = poll_at(&d, ZB_BUTTON_A, 1000 + settle - 1);
    CHECK(r.pressed == 0 && r.held == 0);
    r = poll_at(&d, ZB_BUTTON_A, 1000 + settle);
    CHECK(r.pressed == ZB_BUTTON_A && r.held == ZB_BUTTON_A && r.released == 0);
    CHECK(r.press_edge_us[IDX_A] == 1000 && r.queued == 0 && r.lost == 0);
    r = poll_at(&d, ZB_BUTTON_A, 10000);
    CHECK(r.pressed == 0 && r.held == ZB_BUTTON_A);
    edge(&d, IDX_A, false, 20000);
    r = poll_at(&d, 0, 20000 + settle - 1);
    CHECK(r.released == 0 && r.held == ZB_BUTTON_A);
    r = poll_at(&d, 0, 20000 + settle);
    CHECK(r.released == ZB_BUTTON_A && r.held == 0 && r.pressed == 0);
    CHECK(r.release_edge_us[IDX_A] == 20000);

    // Buttons held at start are held without a press event.
    zb_debounce_init(&d, ZB_BUTTON_UP | 0xc0, 0, settle);
    r = poll_at(&d, ZB_BUTTON_UP, 10 * settle);
    CHECK(r.held == ZB_BUTTON_UP && r.pressed == 0);

    // Two buttons change independently.
    zb_debounce_init(&d, 0, 0, settle);
    edge(&d, IDX_A, true, 1000);
    edge(&d, IDX_DOWN, true, 1000 + settle / 2);
    r = poll_at(&d, ZB_BUTTON_A | ZB_BUTTON_DOWN, 1000 + settle);
    CHECK(r.pressed == ZB_BUTTON_A && r.held == ZB_BUTTON_A);
    r = poll_at(&d, ZB_BUTTON_A | ZB_BUTTON_DOWN, 1000 + settle / 2 + settle);
    CHECK(r.pressed == ZB_BUTTON_DOWN && r.held == (ZB_BUTTON_A | ZB_BUTTON_DOWN));

    // A level change no latch has reported yet is a resynchronization at the
    // poll: timed from that poll, never from an earlier observation.
    zb_debounce_init(&d, 0, 0, settle);
    r = poll_at(&d, ZB_BUTTON_B, 5000);
    CHECK(r.pressed == 0 && d.resyncs == 1);
    r = poll_at(&d, ZB_BUTTON_B, 5000 + settle);
    CHECK(r.pressed == ZB_BUTTON_B && r.press_edge_us[IDX_B] == 5000);
    // Its latch, serviced afterwards, is recognized as already seen.
    CHECK(edge(&d, IDX_B, true, 7500) == ZB_LATCH_SEEN);
    r = poll_at(&d, ZB_BUTTON_B, 20000);
    CHECK(r.pressed == 0 && r.released == 0 && r.held == ZB_BUTTON_B);

    // An unsure button (latch set during the poll's sampling window) is
    // neither judged nor resynchronized from the raw level, but its queued
    // events are still handed out. The review case: down at 1000, a poll at
    // 3002 whose pins read down but whose latch check found both latches.
    zb_debounce_init(&d, 0, 0, settle);
    edge(&d, IDX_HOME, true, 1000);
    r = zb_debounce_poll(&d, ZB_BUTTON_HOME, ZB_BUTTON_HOME, 3002);
    CHECK(r.pressed == 0 && r.held == 0 && d.resyncs == 0 && d.since[IDX_HOME] == 1000);
    CHECK(coalesced(&d, IDX_HOME, true, 3003) == ZB_LATCH_RESYNC);
    r = poll_at(&d, ZB_BUTTON_HOME, 3003 + settle - 1);
    CHECK(r.pressed == 0);
    // A differing raw level of an unsure button does not resynchronize.
    r = zb_debounce_poll(&d, 0, ZB_BUTTON_HOME, 4000);
    CHECK(d.resyncs == 1 && (d.level & ZB_BUTTON_HOME));
    // Queued events go out whatever the mask says.
    zb_debounce_init(&d, 0, 0, settle);
    edge(&d, IDX_C, true, 1000);
    edge(&d, IDX_C, false, 4000);
    r = zb_debounce_poll(&d, 0, ZB_BUTTON_C, 7000);
    CHECK(r.pressed == ZB_BUTTON_C && r.press_edge_us[IDX_C] == 1000 && r.released == 0);
    CHECK(r.queued == 0 && r.held == ZB_BUTTON_C);
    r = poll_at(&d, 0, 7000);
    CHECK(r.released == ZB_BUTTON_C && r.release_edge_us[IDX_C] == 4000);

    // The microsecond timer wraps after about 71 minutes.
    zb_debounce_init(&d, 0, 0xffffff00u, settle);
    edge(&d, IDX_A, true, 0xffffff80u);
    r = poll_at(&d, ZB_BUTTON_A, 0xffffff80u + settle);
    CHECK(r.pressed == ZB_BUTTON_A && r.press_edge_us[IDX_A] == 0xffffff80u);

    // Out-of-range indices and empty latch masks are ignored.
    CHECK(edge(&d, ZB_BUTTON_COUNT, true, 0) == ZB_LATCH_NONE);
    CHECK(irq(&d, IDX_B, 0, true, 0) == ZB_LATCH_NONE);
    CHECK(irq(&d, IDX_B, 0x3u, true, 0) == ZB_LATCH_NONE);  // level-sensitive bits
    CHECK(d.level == ZB_BUTTON_A);
}

static void test_debounce_bounce(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    // Contact bounce on press, with polls landing inside it, gives one press
    // timed from the last edge.
    zb_debounce_init(&d, 0, 0, settle);
    unsigned presses = 0, releases = 0;
    uint32_t t = 100;
    for (int i = 0; i < 5; i++) {
        bool down = (i & 1) == 0;
        edge(&d, IDX_B, down, t);
        r = poll_at(&d, down ? ZB_BUTTON_B : 0, t + 50);
        presses += (unsigned)__builtin_popcount(r.pressed);
        releases += (unsigned)__builtin_popcount(r.released);
        t += 300;
    }
    // The last edge, down at 1300, stays.
    for (uint32_t now = 1400; now < 20000; now += 500) {
        r = poll_at(&d, ZB_BUTTON_B, now);
        presses += (unsigned)__builtin_popcount(r.pressed);
        releases += (unsigned)__builtin_popcount(r.released);
        if (r.pressed) {
            CHECK(r.press_edge_us[IDX_B] == 1300);
            CHECK(now >= 1300 + settle);
        }
    }
    CHECK(presses == 1 && releases == 0);
    CHECK(d.stable == ZB_BUTTON_B);

    // Release bounce: a short up level while held is not a release.
    edge(&d, IDX_B, false, 50000);
    edge(&d, IDX_B, true, 50500);
    r = poll_at(&d, ZB_BUTTON_B, 60000);
    CHECK(r.released == 0 && r.pressed == 0 && r.held == ZB_BUTTON_B);
    // Then a bouncy real release: one release once up has lasted settle_us.
    edge(&d, IDX_B, false, 70000);
    edge(&d, IDX_B, true, 70200);
    edge(&d, IDX_B, false, 70400);
    r = poll_at(&d, 0, 70400 + settle - 1);
    CHECK(r.released == 0 && r.held == ZB_BUTTON_B);
    r = poll_at(&d, 0, 70400 + settle);
    CHECK(r.released == ZB_BUTTON_B && r.pressed == 0 && r.held == 0);
    r = poll_at(&d, 0, 90000);
    CHECK(r.released == 0 && r.pressed == 0);
}

static void test_debounce_glitch(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = zb_button_bit(i);
        // A down glitch of settle_us - 1 entirely between two polls is not a
        // press. This is the case an edge latch without timing accepted.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 10000);
        edge(&d, i, false, 10000 + settle - 1);
        r = poll_at(&d, 0, 50000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // The same glitch with a poll inside it.
        edge(&d, i, true, 60000);
        r = poll_at(&d, bit, 61000);
        CHECK(r.pressed == 0 && r.held == 0);
        edge(&d, i, false, 61500);
        r = poll_at(&d, 0, 70000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // A train of short pulses that adds up to more than settle_us is
        // still no press: no single down level lasted settle_us.
        uint32_t t = 80000;
        for (int k = 0; k < 10; k++) {
            edge(&d, i, true, t);
            edge(&d, i, false, t + 1500);
            t += 1600;
        }
        r = poll_at(&d, 0, t + 10000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // Both latches set in one interrupt with the level back up: a pulse at
        // an unknown time, resynchronized, nothing reported.
        CHECK(coalesced(&d, i, false, 200000) == ZB_LATCH_RESYNC);
        r = poll_at(&d, 0, 210000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);
    }

    // Both latches set while held, level still down: a release glitch, the
    // button stays held with no events.
    zb_debounce_init(&d, ZB_BUTTON_HOME, 0, settle);
    CHECK(coalesced(&d, IDX_HOME, true, 5000) == ZB_LATCH_RESYNC);
    r = poll_at(&d, ZB_BUTTON_HOME, 9000);
    CHECK(r.pressed == 0 && r.released == 0 && r.held == ZB_BUTTON_HOME);
}

// Coalesced latches hide when the transitions happened, so the level before
// them must not be judged by the interrupt's time.
static void test_debounce_coalesced(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = zb_button_bit(i);
        // Review regression: down at 1000, up at 2999, down at 3001, with the
        // middle two edges coalesced into one interrupt observed at 3002,
        // then up at 3100. No down level lasted 2 ms, so nothing is reported.
        // The previous debouncer measured the first down level as 1000 to
        // 3002 and reported a press.
        zb_debounce_init(&d, 0, 0, settle);
        CHECK(edge(&d, i, true, 1000) == ZB_LATCH_EDGE);
        CHECK(coalesced(&d, i, true, 3002) == ZB_LATCH_RESYNC);
        CHECK(edge(&d, i, false, 3100) == ZB_LATCH_EDGE);
        for (uint32_t now = 3200; now < 20000; now += 700) {
            r = poll_at(&d, 0, now);
            CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);
        }
        CHECK(d.stable == 0 && d.resyncs == 1);

        // The same with polls between the edges.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 1000);
        r = poll_at(&d, bit, 2500);
        CHECK(r.pressed == 0);
        coalesced(&d, i, true, 3002);
        r = poll_at(&d, bit, 3050);
        CHECK(r.pressed == 0);
        edge(&d, i, false, 3100);
        r = poll_at(&d, 0, 30000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // The release at 2999 found by a poll before its interrupt ran: the
        // poll resynchronizes, the late interrupt finds it already seen.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 1000);
        r = poll_at(&d, 0, 3002);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);
        CHECK(edge(&d, i, false, 3003) == ZB_LATCH_SEEN);
        r = poll_at(&d, 0, 30000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // A latch that disagrees with the level read after it: a further
        // transition after the acknowledge. Resynchronize to the level, and
        // the follow-up interrupt for that transition is already seen.
        zb_debounce_init(&d, 0, 0, settle);
        CHECK(irq(&d, i, ZB_GPIO_EDGE_FALL, false, 1000) == ZB_LATCH_RESYNC);
        CHECK(edge(&d, i, false, 1001) == ZB_LATCH_SEEN);
        r = poll_at(&d, 0, 30000);
        CHECK(r.pressed == 0 && r.released == 0 && r.held == 0);

        // A new level after a resynchronization counts from it: down
        // coalesced at 3002 and still down is a press at 3002 + settle_us,
        // timed from 3002.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 1000);
        coalesced(&d, i, true, 3002);
        r = poll_at(&d, bit, 3002 + settle - 1);
        CHECK(r.pressed == 0);
        r = poll_at(&d, bit, 3002 + settle);
        CHECK(r.pressed == bit && r.press_edge_us[i] == 3002 && r.held == bit);

        // A settled tap whose release bounce is coalesced is kept: a poll saw
        // the press settle, and the release counts from the interrupt.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 1000);
        r = poll_at(&d, bit, 3500);
        CHECK(r.pressed == bit && r.press_edge_us[i] == 1000);
        coalesced(&d, i, false, 50000);
        r = poll_at(&d, 0, 50000 + settle - 1);
        CHECK(r.released == 0 && r.held == bit);
        r = poll_at(&d, 0, 50000 + settle);
        CHECK(r.released == bit && r.release_edge_us[i] == 50000 && r.held == 0);

        // A settled tap with clean single edges between two polls is kept.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 1000);
        edge(&d, i, false, 4000);
        r = poll_at(&d, 0, 7000);
        CHECK(r.pressed == bit && r.released == bit && r.held == 0);
        CHECK(r.press_edge_us[i] == 1000 && r.release_edge_us[i] == 4000);
    }
}

static void test_debounce_between_polls(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = zb_button_bit(i);
        // A press of exactly settle_us and its settled release, both between
        // two polls, are reported together by the next poll.
        zb_debounce_init(&d, 0, 0, settle);
        edge(&d, i, true, 10000);
        edge(&d, i, false, 10000 + settle);
        r = poll_at(&d, 0, 10000 + 2 * settle);
        CHECK(r.pressed == bit && r.released == bit && r.held == 0);
        CHECK(r.press_edge_us[i] == 10000);
        r = poll_at(&d, 0, 40000);
        CHECK(r.pressed == 0 && r.released == 0);

        // The same with bounce on both edges and a long poll gap.
        edge(&d, i, true, 100000);
        edge(&d, i, false, 100200);
        edge(&d, i, true, 100400);
        edge(&d, i, false, 140000);
        edge(&d, i, true, 140150);
        edge(&d, i, false, 140300);
        r = poll_at(&d, 0, 300000);
        CHECK(r.pressed == bit && r.released == bit && r.held == 0);
        CHECK(r.press_edge_us[i] == 100400 && r.release_edge_us[i] == 140300);
        r = poll_at(&d, 0, 300001);
        CHECK(r.pressed == 0 && r.released == 0);

        // The release has not settled at the poll: the press is reported now,
        // the release on a later poll.
        edge(&d, i, true, 400000);
        edge(&d, i, false, 403000);
        r = poll_at(&d, 0, 404000);
        CHECK(r.pressed == bit && r.released == 0 && r.held == bit);
        r = poll_at(&d, 0, 403000 + settle);
        CHECK(r.pressed == 0 && r.released == bit && r.held == 0);
    }

    // Released and pressed again between polls while held: both events, and
    // the button is still held.
    zb_debounce_init(&d, ZB_BUTTON_A, 0, settle);
    edge(&d, IDX_A, false, 100000);
    edge(&d, IDX_A, true, 103000);
    r = poll_at(&d, ZB_BUTTON_A, 106000);
    CHECK(r.pressed == ZB_BUTTON_A && r.released == ZB_BUTTON_A && r.held == ZB_BUTTON_A);
    CHECK(r.release_edge_us[IDX_A] == 100000 && r.press_edge_us[IDX_A] == 103000);
}

// Taps queued between polls keep their own edge times, and a full queue
// drops whole taps instead of reporting one with another's time.
static void test_debounce_queue(void) {
    const uint32_t settle = ZB_BUTTON_SETTLE_US;
    zb_debounce_t d;
    zb_buttons_t r;

    // Review regression: three taps at 1000, 7000 and 13000, each down for
    // 3 ms, all before the next poll. The previous debouncer reported
    // 1000, 13000, 13000.
    zb_debounce_init(&d, 0, 0, settle);
    for (uint32_t t = 1000; t <= 13000; t += 6000) {
        edge(&d, IDX_HOME, true, t);
        edge(&d, IDX_HOME, false, t + 3000);
    }
    const uint32_t want[3] = {1000, 7000, 13000};
    for (unsigned k = 0; k < 3; k++) {
        r = poll_at(&d, 0, 30000 + k);
        CHECK(r.pressed == ZB_BUTTON_HOME && r.released == ZB_BUTTON_HOME && r.held == 0);
        CHECK(r.press_edge_us[IDX_HOME] == want[k]);
        CHECK(r.release_edge_us[IDX_HOME] == want[k] + 3000);
        CHECK(r.queued == (k < 2 ? ZB_BUTTON_HOME : 0) && r.lost == 0);
    }
    r = poll_at(&d, 0, 30010);
    CHECK(r.pressed == 0 && r.released == 0 && r.queued == 0);

    // Exactly ZB_BUTTON_QUEUE / 2 taps fit without loss.
    const unsigned fit = ZB_BUTTON_QUEUE / 2;
    zb_debounce_init(&d, 0, 0, settle);
    for (unsigned k = 0; k < fit; k++) {
        edge(&d, IDX_A, true, 1000 + 6000 * k);
        edge(&d, IDX_A, false, 4000 + 6000 * k);
    }
    for (unsigned k = 0; k < fit; k++) {
        r = poll_at(&d, 0, 100000 + k);
        CHECK(r.pressed == ZB_BUTTON_A && r.press_edge_us[IDX_A] == 1000 + 6000 * k);
        CHECK(r.lost == 0);
    }
    CHECK(d.lost_taps == 0);

    // Ten taps against a queue of four: the six oldest are dropped whole and
    // counted. The four reported carry their own times.
    zb_debounce_init(&d, 0, 0, settle);
    for (unsigned k = 0; k < 10; k++) {
        edge(&d, IDX_B, true, 1000 + 6000 * k);
        edge(&d, IDX_B, false, 4000 + 6000 * k);
    }
    for (unsigned k = 0; k < fit; k++) {
        r = poll_at(&d, 0, 100000 + k);
        uint32_t start = 1000 + 6000 * (10 - fit + k);
        CHECK(r.pressed == ZB_BUTTON_B && r.released == ZB_BUTTON_B && r.held == 0);
        CHECK(r.press_edge_us[IDX_B] == start && r.release_edge_us[IDX_B] == start + 3000);
        CHECK(r.lost == (k == 0 ? ZB_BUTTON_B : 0));
    }
    r = poll_at(&d, 0, 100010);
    CHECK(r.pressed == 0 && r.released == 0 && r.queued == 0 && r.lost == 0);
    CHECK(d.lost_taps == 10 - fit);

    // Overflow while the button starts held: the queue begins with a release.
    // Dropping whole taps keeps release and press paired, so the reported
    // level never jumps and every press still has its own time.
    zb_debounce_init(&d, ZB_BUTTON_C, 0, settle);
    edge(&d, IDX_C, false, 1000);  // release at 1000, then taps
    for (unsigned k = 0; k < 6; k++) {
        edge(&d, IDX_C, true, 4000 + 6000 * k);
        edge(&d, IDX_C, false, 7000 + 6000 * k);
    }
    r = poll_at(&d, 0, 100000);
    CHECK(r.released == ZB_BUTTON_C && r.release_edge_us[IDX_C] == 1000);
    CHECK(r.pressed == ZB_BUTTON_C && r.lost == ZB_BUTTON_C);
    uint32_t prev = r.press_edge_us[IDX_C];
    CHECK(r.held == ZB_BUTTON_C);
    unsigned more = 0;
    for (;;) {
        r = poll_at(&d, 0, 100001 + more);
        if (!r.pressed && !r.released) {
            break;
        }
        more++;
        if (r.released) {
            CHECK(r.release_edge_us[IDX_C] == prev + 3000);
        }
        if (r.pressed) {
            CHECK(r.press_edge_us[IDX_C] == prev + 6000);
            prev = r.press_edge_us[IDX_C];
        }
    }
    CHECK(r.held == 0 && prev == 4000 + 6000 * 5);
    CHECK(d.lost_taps == 3);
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
    s.presses_by_context[ZB_PRESS_STREAMING] = 4294967295u;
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

static unsigned glyph_pixel_count(uint16_t *fb, uint16_t color) {
    unsigned n = 0;
    for (int y = 0; y < ZB_GLYPH_H; y++) {
        for (int x = 0; x < ZB_GLYPH_W; x++) {
            n += fb[y * ZB_LORES_WIDTH + x] == color;
        }
    }
    return n;
}

// Draws one character at (0, 0) on a cleared framebuffer and counts the
// pixels set in its 5x7 cell.
static unsigned draw_cell(uint16_t *fb, char c, uint16_t color) {
    for (unsigned i = 0; i < ZB_LORES_PIXELS; i++) {
        fb[i] = 0;
    }
    char s[2] = {c, '\0'};
    zb_draw_text(fb, 0, 0, s, 1, color);
    return glyph_pixel_count(fb, color);
}

static void test_font_covers_printable_ascii(void) {
    static uint16_t fb[ZB_LORES_PIXELS];
    const uint16_t white = zb_rgb565(255, 255, 255);

    // Every printable ASCII character has a glyph: no cell may be the
    // solid block unknown_glyph draws (all 35 pixels), except that the
    // space must be empty.
    for (int c = 0x20; c <= 0x7e; c++) {
        unsigned n = draw_cell(fb, (char)c, white);
        if (c == ' ') {
            CHECK(n == 0);
        } else {
            CHECK(n > 0 && n < 35);
        }
    }

    // Every printable character draws its own pattern, so a typed key or a
    // name never reads as another character. In particular each lower case
    // letter is its own glyph: it differs from its capital in at least four
    // pixels, and the x-height letters leave the top row empty, which every
    // capital uses.
    static uint8_t cells[0x7f - 0x20][ZB_GLYPH_W * ZB_GLYPH_H];
    for (int c = 0x20; c <= 0x7e; c++) {
        unsigned k = 0;
        draw_cell(fb, (char)c, white);
        for (int y = 0; y < ZB_GLYPH_H; y++) {
            for (int x = 0; x < ZB_GLYPH_W; x++) {
                cells[c - 0x20][k++] = fb[y * ZB_LORES_WIDTH + x] == white;
            }
        }
    }
    for (int a = 0; a < 0x7f - 0x20; a++) {
        for (int b = a + 1; b < 0x7f - 0x20; b++) {
            CHECK(memcmp(cells[a], cells[b], sizeof cells[a]) != 0);
        }
    }
    for (char c = 'a'; c <= 'z'; c++) {
        const uint8_t *lower = cells[c - 0x20];
        const uint8_t *upper = cells[c - 'a' + 'A' - 0x20];
        unsigned differ = 0, lower_top = 0, upper_top = 0;
        for (int i = 0; i < ZB_GLYPH_W * ZB_GLYPH_H; i++) {
            differ += lower[i] != upper[i];
        }
        for (int x = 0; x < ZB_GLYPH_W; x++) {
            lower_top += lower[x];
            upper_top += upper[x];
        }
        CHECK(differ >= 4);
        CHECK(upper_top > 0);
        if (!strchr("bdfhijklt", c)) {
            CHECK(lower_top == 0);
        }
    }

    // A character with no glyph draws the solid block, so the check above
    // really detects a missing glyph.
    CHECK(draw_cell(fb, (char)0x7f, white) == 35);
    CHECK(draw_cell(fb, (char)0x80, white) == 35);
}

// zb_convert_column needs only uint16_t alignment. With the 32-bit stores it
// used to have, UBSan's alignment check fails on this call.
static void test_convert_column_alignment(void) {
    static uint16_t fb[ZB_LORES_PIXELS];
    // A uint16_t array, so every access below uses the object's own type.
    // One element past a 4-byte aligned start is 2-byte aligned and never
    // 4-byte aligned.
    static uint16_t base[ZB_CHUNK_PIXELS + 2u] __attribute__((aligned(4)));
    uint16_t *out = base + 1;
    CHECK(((uintptr_t)out & 3u) == 2u);
    for (unsigned i = 0; i < ZB_LORES_PIXELS; i++) {
        fb[i] = (uint16_t)next_rand();
    }
    base[0] = 0x5a5a;
    base[ZB_CHUNK_PIXELS + 1u] = 0x5a5a;
    zb_convert_column(fb, 159, out);
    for (unsigned y = 0; y < ZB_LORES_HEIGHT; y++) {
        uint16_t want = fb[y * ZB_LORES_WIDTH + 159];
        CHECK(be_to_native(out[2 * y]) == want);
        CHECK(be_to_native(out[2 * y + 1]) == want);
        CHECK(be_to_native(out[ZB_PANEL_HEIGHT + 2 * y]) == want);
        CHECK(be_to_native(out[ZB_PANEL_HEIGHT + 2 * y + 1]) == want);
    }
    CHECK(base[0] == 0x5a5a);
    CHECK(base[ZB_CHUNK_PIXELS + 1u] == 0x5a5a);
}

static void test_stack_watermark(void) {
    enum { WORDS = 64 };
    static uint32_t stack[WORDS];
    zb_stack_watermark_t w;
    for (unsigned i = 0; i < WORDS; i++) {
        stack[i] = ZB_STACK_PATTERN;
    }

    // Painted and untouched: a valid zero, told apart from "unpainted".
    w = zb_stack_scan(stack, stack + WORDS, true);
    CHECK(w.status == ZB_STACK_OK && w.peak == 0 && w.size == WORDS * 4);
    w = zb_stack_scan(stack, stack + WORDS, false);
    CHECK(w.status == ZB_STACK_UNPAINTED && w.peak == 0);

    // Low use: the top 24 words were written.
    for (unsigned i = 40; i < WORDS; i++) {
        stack[i] = i;
    }
    w = zb_stack_scan(stack, stack + WORDS, true);
    CHECK(w.status == ZB_STACK_OK && w.peak == 24 * 4);

    // Deepest use just above the guard words is still a valid measurement.
    stack[ZB_STACK_GUARD_WORDS] = 0;
    w = zb_stack_scan(stack, stack + WORDS, true);
    CHECK(w.status == ZB_STACK_OK && w.peak == (WORDS - ZB_STACK_GUARD_WORDS) * 4);

    // Any guard word overwritten: exhausted, never reported as low use. The
    // old scanner returned 0 here, the same value as an idle stack.
    for (unsigned g = 0; g < ZB_STACK_GUARD_WORDS; g++) {
        for (unsigned i = 0; i < WORDS; i++) {
            stack[i] = ZB_STACK_PATTERN;
        }
        stack[g] = 0;
        w = zb_stack_scan(stack, stack + WORDS, true);
        CHECK(w.status == ZB_STACK_EXHAUSTED && w.peak == WORDS * 4);
    }

    // A range too small for the guard, or empty, gives no measurement.
    w = zb_stack_scan(stack, stack + ZB_STACK_GUARD_WORDS - 1, true);
    CHECK(w.status == ZB_STACK_UNPAINTED);
    w = zb_stack_scan(stack, stack, true);
    CHECK(w.status == ZB_STACK_UNPAINTED && w.size == 0);

    CHECK(strcmp(zb_stack_status_name(ZB_STACK_OK), "ok") == 0);
    CHECK(strcmp(zb_stack_status_name(ZB_STACK_EXHAUSTED), "exhausted") == 0);
    CHECK(strcmp(zb_stack_status_name(ZB_STACK_UNPAINTED), "unpainted") == 0);
}

// A PCF85063A on a fake bus. Each transfer can be made to fail or come up
// short, and the device can be made to ignore writes.
typedef struct {
    uint8_t regs[ZB_RTC_TIME_REGS];
    uint8_t pointer;
    bool ignore_writes;      // acknowledges, stores nothing
    int time_write_rc;       // 0: normal, otherwise returned for the 8-byte write
    int pointer_write_rc;    // 0: normal, otherwise returned for the 1-byte write
    int read_rc;             // 0: normal, otherwise returned for the read
    int advance_s;           // seconds the clock moves between the write and the read
    unsigned writes, reads;
    size_t last_write_len;
} fake_rtc_t;

static int fake_write(void *ctx, const uint8_t *src, size_t len, bool nostop) {
    fake_rtc_t *f = ctx;
    f->writes++;
    f->last_write_len = len;
    if (len == 1) {
        CHECK(nostop);
        if (f->pointer_write_rc) {
            return f->pointer_write_rc;
        }
        f->pointer = src[0];
        return 1;
    }
    CHECK(!nostop);
    if (f->time_write_rc) {
        return f->time_write_rc;
    }
    CHECK(len == 1 + ZB_RTC_TIME_REGS && src[0] == ZB_RTC_REG_SECONDS);
    if (!f->ignore_writes) {
        memcpy(f->regs, src + 1, ZB_RTC_TIME_REGS);
    }
    return (int)len;
}

static int fake_read(void *ctx, uint8_t *dst, size_t len) {
    fake_rtc_t *f = ctx;
    f->reads++;
    if (f->read_rc) {
        return f->read_rc;
    }
    CHECK(f->pointer == ZB_RTC_REG_SECONDS && len == ZB_RTC_TIME_REGS);
    uint8_t regs[ZB_RTC_TIME_REGS];
    memcpy(regs, f->regs, sizeof regs);
    if (f->advance_s) {
        zb_time_t t;
        if (zb_rtc_decode(regs, &t) == ZB_RTC_OK && t.second + f->advance_s >= 0 &&
            t.second + f->advance_s <= 59) {
            uint8_t os = regs[0] & 0x80u;
            t.second = (uint8_t)(t.second + f->advance_s);
            zb_rtc_encode(&t, regs);
            regs[0] |= os;
        }
    }
    memcpy(dst, regs, len);
    return (int)len;
}

// The badge's always-on timer, the one time.time(), machine.RTC and mbedTLS
// read. After a hard reset it reads 2021-01-01; set() starts a stopped timer.
typedef struct {
    uint32_t now;
    bool running;
    bool refuse;  // set(): the timer refuses, and keeps its time
    unsigned sets;
} fake_aon_t;

static bool fake_aon_get(void *ctx, uint32_t *unix_s) {
    fake_aon_t *a = ctx;
    if (!a->running) {
        return false;
    }
    *unix_s = a->now;
    return true;
}

static bool fake_aon_set(void *ctx, uint32_t unix_s) {
    fake_aon_t *a = ctx;
    a->sets++;
    if (a->refuse) {
        return false;
    }
    a->now = unix_s;
    a->running = true;
    return true;
}

static void test_rtc_bus(void) {
    // The device holds a valid, running, but wrong time.
    const uint8_t stale[7] = {0x00, 0x00, 0x09, 0x01, 0x04, 0x01, 0x26};  // 2026-01-01 09:00:00
    zb_time_t want, got;
    CHECK(zb_time_parse("2026-12-05 13:45:09", &want));
    fake_rtc_t f;
    zb_rtc_bus_t bus = {&f, fake_write, fake_read};
#define FAKE_RESET()                              \
    do {                                          \
        memset(&f, 0, sizeof f);                  \
        memcpy(f.regs, stale, sizeof stale);      \
    } while (0)

    // A good set writes all 8 bytes in one transfer and verifies them.
    FAKE_RESET();
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_OK);
    uint8_t enc[7];
    zb_rtc_encode(&want, enc);
    CHECK(memcmp(f.regs, enc, sizeof enc) == 0);
    CHECK(f.reads == 1);
    CHECK(zb_rtc_bus_read(&bus, &got) == ZB_RTC_OK);
    CHECK(memcmp(&got, &want, sizeof got) == 0);

    // A failed or short write returns IO_ERROR and is not followed by a read,
    // so the stale but valid time cannot turn it into OK.
    const int bad_rcs[] = {-1, -2, 0x7fffffff, 1, 3, 7};
    for (unsigned k = 0; k < sizeof bad_rcs / sizeof bad_rcs[0]; k++) {
        FAKE_RESET();
        f.time_write_rc = bad_rcs[k];
        CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
        CHECK(f.reads == 0 && f.writes == 1 && f.last_write_len == 8);
        CHECK(zb_rtc_bus_read(&bus, &got) == ZB_RTC_OK);  // the stale time is still readable
    }

    // A device that acknowledges but keeps the old time fails verification.
    FAKE_RESET();
    f.ignore_writes = true;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
    CHECK(f.reads == 1);

    // Read-back within the slack passes. Outside it, or earlier, fails.
    FAKE_RESET();
    f.advance_s = (int)ZB_RTC_VERIFY_SLACK_S;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_OK);
    FAKE_RESET();
    f.advance_s = (int)ZB_RTC_VERIFY_SLACK_S + 1;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
    FAKE_RESET();
    f.advance_s = -1;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);

    // The write went through but the read-back fails or comes up short.
    FAKE_RESET();
    f.read_rc = -2;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
    FAKE_RESET();
    f.read_rc = 6;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
    FAKE_RESET();
    f.pointer_write_rc = -1;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_IO_ERROR);
    CHECK(zb_rtc_bus_read(&bus, &got) == ZB_RTC_IO_ERROR);
    f.pointer_write_rc = 0;
    f.read_rc = 6;
    CHECK(zb_rtc_bus_read(&bus, &got) == ZB_RTC_IO_ERROR);

    // The oscillator-stop flag still set after the write: UNSET, not OK.
    FAKE_RESET();
    f.ignore_writes = true;
    zb_rtc_encode(&want, f.regs);
    f.regs[0] |= 0x80u;
    CHECK(zb_rtc_bus_set(&bus, &want) == ZB_RTC_UNSET);

    // Invalid times are rejected before any transfer.
    FAKE_RESET();
    zb_time_t bad = want;
    bad.day = 31;
    bad.month = 11;
    CHECK(zb_rtc_bus_set(&bus, &bad) == ZB_RTC_INVALID);
    CHECK(f.writes == 0 && f.reads == 0);
#undef FAKE_RESET

    // Seconds since 2000 for the verification.
    zb_time_t t;
    CHECK(zb_time_parse("2000-01-01 00:00:00", &t) && zb_time_to_seconds(&t) == 0);
    CHECK(zb_time_parse("2000-03-01 00:00:01", &t) && zb_time_to_seconds(&t) == 60u * 86400u + 1u);
    CHECK(zb_time_parse("2099-12-31 23:59:59", &t) && zb_time_to_seconds(&t) == 36525u * 86400u - 1u);
}

static void test_rtc_clock_sync(void) {
    // 2026-03-04 05:06:07 UTC, computed once with
    // date -u -d '2026-03-04 05:06:07' +%s.
    const uint32_t target_unix = 1772600767u;
    const uint32_t year2021 = 1609459200u;  // 2021-01-01, where a hard reset leaves the timer
    zb_time_t want;
    CHECK(zb_time_parse("2026-03-04 05:06:07", &want));

    fake_rtc_t f;
    fake_aon_t a;
    zb_rtc_bus_t bus = {&f, fake_write, fake_read};
    zb_aon_t aon = {&a, fake_aon_get, fake_aon_set};
#define FAKE_RESET()                              \
    do {                                          \
        memset(&f, 0, sizeof f);                  \
        memset(&a, 0, sizeof a);                  \
        a.now = year2021;                         \
        a.running = true;                         \
        zb_rtc_encode(&want, f.regs);             \
    } while (0)

    // zb_rtc_bus_set_clocks: both clocks land on the target.
    FAKE_RESET();
    CHECK(zb_rtc_bus_set_clocks(&bus, &aon, &want) == ZB_RTC_OK);
    zb_time_t chip;
    CHECK(zb_rtc_bus_read(&bus, &chip) == ZB_RTC_OK);
    CHECK(memcmp(&chip, &want, sizeof chip) == 0);
    CHECK(zb_time_to_seconds(&chip) + ZB_UNIX_2000_S == target_unix);
    CHECK(a.now == target_unix && a.sets == 1);

    // The chip write fails: IO_ERROR, the timer is untouched.
    FAKE_RESET();
    f.time_write_rc = -1;
    CHECK(zb_rtc_bus_set_clocks(&bus, &aon, &want) == ZB_RTC_IO_ERROR);
    CHECK(a.now == year2021 && a.sets == 0);

    // An invalid time: INVALID, nothing moves.
    FAKE_RESET();
    zb_time_t bad = want;
    bad.month = 11;
    bad.day = 31;
    CHECK(zb_rtc_bus_set_clocks(&bus, &aon, &bad) == ZB_RTC_INVALID);
    CHECK(a.now == year2021 && a.sets == 0 && f.writes == 0 && f.reads == 0);

    // The timer refuses the set: IO_ERROR, but the chip is written.
    FAKE_RESET();
    a.refuse = true;
    CHECK(zb_rtc_bus_set_clocks(&bus, &aon, &want) == ZB_RTC_IO_ERROR);
    CHECK(zb_rtc_bus_read(&bus, &chip) == ZB_RTC_OK && memcmp(&chip, &want, sizeof chip) == 0);
#undef FAKE_RESET

    // zb_rtc_sync_aon.
    // (a) Timer at 2021, valid 2026 chip: COPIED, timer equals the chip time,
    // the chip is only read, never written.
    fake_rtc_t g;
    zb_rtc_bus_t gbus = {&g, fake_write, fake_read};
    zb_rtc_encode(&want, g.regs);
    a = (fake_aon_t){year2021, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_COPIED);
    CHECK(a.now == target_unix);
    // One read transaction: a 1-byte pointer write and a read, no 8-byte write.
    CHECK(g.reads == 1 && g.writes == 1 && g.last_write_len == 1);

    // (b) Timer already valid: KEPT, timer unchanged and no bus transfer.
    a = (fake_aon_t){target_unix, true, false, 0};
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&want, g.regs);
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_KEPT);
    CHECK(a.now == target_unix && a.sets == 0);
    CHECK(g.writes == 0 && g.reads == 0);

    // (c) Timer at 2021, the chip's oscillator-stop flag set: UNSET, timer
    // unchanged.
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&want, g.regs);
    g.regs[0] |= 0x80u;
    a = (fake_aon_t){year2021, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_UNSET);
    CHECK(a.now == year2021 && a.sets == 0);

    // (d) Timer at 2021, a valid chip time in 2024: UNSET.
    zb_time_t y2024;
    CHECK(zb_time_parse("2024-06-01 12:00:00", &y2024));
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&y2024, g.regs);
    a = (fake_aon_t){year2021, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_UNSET);
    CHECK(a.now == year2021 && a.sets == 0);

    // (e) Timer at 2021, the chip read fails: UNSET.
    memset(&g, 0, sizeof g);
    g.read_rc = -1;
    a = (fake_aon_t){year2021, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_UNSET);
    CHECK(a.now == year2021 && a.sets == 0);

    // (f) The timer is not running, the chip valid: COPIED, set() starts it.
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&want, g.regs);
    a = (fake_aon_t){0, false, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_COPIED);
    CHECK(a.now == target_unix && a.running);

    // (g) Timer at 2021, valid chip, the timer refuses: UNSET, the chip's
    // registers are unchanged (reads only).
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&want, g.regs);
    uint8_t before[ZB_RTC_TIME_REGS];
    memcpy(before, g.regs, sizeof before);
    a = (fake_aon_t){year2021, true, true, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_UNSET);
    CHECK(memcmp(before, g.regs, sizeof before) == 0 && g.last_write_len == 1);
    // The fake refuses before touching the timer, so it still holds 2021
    // and runs; this pins the fake's contract that case (g) relies on.
    CHECK(a.now == year2021 && a.running);

    // (h) Boundary: exactly ZB_CLOCK_MIN_UNIX_S is KEPT, one second less is
    // COPIED from a valid chip.
    memset(&g, 0, sizeof g);
    zb_rtc_encode(&want, g.regs);
    a = (fake_aon_t){ZB_CLOCK_MIN_UNIX_S, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_KEPT);
    CHECK(g.writes == 0 && g.reads == 0 && g.last_write_len == 0);
    a = (fake_aon_t){ZB_CLOCK_MIN_UNIX_S - 1u, true, false, 0};
    CHECK(zb_rtc_sync_aon(&gbus, &aon) == ZB_CLOCK_COPIED);
    CHECK(a.now == target_unix);

    CHECK(strcmp(zb_clock_sync_name(ZB_CLOCK_KEPT), "kept") == 0);
    CHECK(strcmp(zb_clock_sync_name(ZB_CLOCK_COPIED), "copied-from-pcf85063a") == 0);
    CHECK(strcmp(zb_clock_sync_name(ZB_CLOCK_UNSET), "unset") == 0);
}

static void test_press_context(void) {
    const zb_display_state_t S = ZB_DISPLAY_STATE_STREAMING;
#define CTX(s0, q0, c0, b0, s1, q1, c1, b1)                          \
    zb_press_context(&(zb_display_sample_t){(s0), (q0), (c0), (b0)}, \
                     &(zb_display_sample_t){(s1), (q1), (c1), (b1)})
    // One transfer with DMA evidence: busy at both samples, or chunks
    // completed in between.
    CHECK(CTX(S, 7, 40, true, S, 7, 40, true) == ZB_PRESS_STREAMING);
    CHECK(CTX(S, 7, 40, false, S, 7, 41, false) == ZB_PRESS_STREAMING);
    CHECK(CTX(S, 7, 40, true, S, 7, 42, false) == ZB_PRESS_STREAMING);
    // Streaming by state, but the DMA engine was idle at a sample and no
    // chunk completed: not counted as a transfer.
    CHECK(CTX(S, 7, 40, false, S, 7, 40, false) == ZB_PRESS_UNCONFIRMED);
    CHECK(CTX(S, 7, 40, true, S, 7, 40, false) == ZB_PRESS_UNCONFIRMED);
    CHECK(CTX(S, 7, 40, false, S, 7, 40, true) == ZB_PRESS_UNCONFIRMED);
    // Two different transfers, or a transfer that started or ended during the
    // handling, are not "during one transfer", whatever the DMA did.
    CHECK(CTX(S, 7, 40, true, S, 8, 45, true) == ZB_PRESS_MIXED);
    CHECK(CTX(ZB_DISPLAY_STATE_WAIT_TE, 7, 40, false, S, 8, 40, true) == ZB_PRESS_MIXED);
    CHECK(CTX(S, 7, 40, true, ZB_DISPLAY_STATE_IDLE, 7, 41, false) == ZB_PRESS_MIXED);
    // Not streaming: waiting for TE, idle and a display that never started
    // are each their own context. zb_display_ready() is false for the first
    // and the last, which used to count them as transfers. A busy DMA flag
    // does not turn them into transfers.
    CHECK(CTX(ZB_DISPLAY_STATE_WAIT_TE, 7, 40, true, ZB_DISPLAY_STATE_WAIT_TE, 7, 40, true) ==
          ZB_PRESS_WAIT_TE);
    CHECK(CTX(ZB_DISPLAY_STATE_IDLE, 7, 40, false, ZB_DISPLAY_STATE_IDLE, 7, 40, false) ==
          ZB_PRESS_IDLE);
    CHECK(CTX(ZB_DISPLAY_STATE_OFF, 0, 0, false, ZB_DISPLAY_STATE_OFF, 0, 0, false) ==
          ZB_PRESS_DISPLAY_OFF);
#undef CTX

    zb_clockface_t s = {0};
    zb_clockface_count_presses(&s, ZB_BUTTON_A | ZB_BUTTON_HOME, ZB_PRESS_STREAMING);
    zb_clockface_count_presses(&s, ZB_BUTTON_B, ZB_PRESS_WAIT_TE);
    zb_clockface_count_presses(&s, ZB_BUTTON_C, ZB_PRESS_DISPLAY_OFF);
    zb_clockface_count_presses(&s, 0, ZB_PRESS_IDLE);
    zb_clockface_count_presses(&s, ZB_BUTTON_UP, ZB_PRESS_CONTEXTS);
    CHECK(s.presses == 4);
    CHECK(s.presses_by_context[ZB_PRESS_STREAMING] == 2);
    CHECK(s.presses_by_context[ZB_PRESS_WAIT_TE] == 1);
    CHECK(s.presses_by_context[ZB_PRESS_DISPLAY_OFF] == 1);
    CHECK(s.presses_by_context[ZB_PRESS_IDLE] == 0);

    CHECK(strcmp(zb_press_context_name(ZB_PRESS_STREAMING), "streaming") == 0);
    CHECK(strcmp(zb_press_context_name(ZB_PRESS_WAIT_TE), "wait-te") == 0);
    CHECK(strcmp(zb_press_context_name(ZB_PRESS_UNCONFIRMED), "unconfirmed") == 0);
    CHECK(strcmp(zb_display_state_name(ZB_DISPLAY_STATE_OFF), "off") == 0);
    CHECK(strcmp(zb_display_state_name(S), "streaming") == 0);
}

int main(void) {
    test_convert_column();
    test_convert_column_alignment();
    test_stream_frame();
    test_debounce_basic();
    test_debounce_bounce();
    test_debounce_glitch();
    test_debounce_coalesced();
    test_debounce_between_polls();
    test_debounce_queue();
    test_time();
    test_rtc_bus();
    test_rtc_clock_sync();
    test_stack_watermark();
    test_press_context();
    test_clockface();
    test_font_covers_printable_ascii();
    printf("board-services host tests: %d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
