// SPDX-License-Identifier: Apache-2.0
//
// K16: the hold and worker timing with a fake clock, and the record of the
// last-resort reboot on simulated registers. Prints "case <name>: ok".
#include <setjmp.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "znc_fake_hw.h"

znc_fake_watchdog_t znc_fake_watchdog;
znc_fake_powman_t znc_fake_powman;
static jmp_buf reset;

static void save_and_disable_interrupts(void) {
}
static void watchdog_disable(void) {
    watchdog_hw->ctrl &= ~WATCHDOG_CTRL_ENABLE_BITS;
}
static void __dsb(void) {
}
static void watchdog_reboot(uint32_t pc, uint32_t sp, uint32_t delay_ms) {
    (void)pc, (void)sp, (void)delay_ms;
    watchdog_hw->scratch[4] = 0;
    watchdog_hw->reason = WATCHDOG_REASON_FORCE_BITS;
    longjmp(reset, 1);
}
static void tight_loop_contents(void) {
}

#define ZENIBA_PANIC_FAKE_HW
#include "zeniba_stuck_rp2.c"

#include "zeniba_stuck.h"

static const char *name;
static bool failed;
#define CHECK(x) \
    do { \
        if (!(x)) { \
            printf("FAIL %s: line %d: %s\n", name, __LINE__, #x); \
            failed = true; \
            return; \
        } \
    } while (0)

#define MS 1000u

// Samples every ZHS_SAMPLE_MS from start to end (ms). seq_of(t) and home_of(t)
// say what the badge does. Returns the times of the actions.
typedef struct {
    uint32_t at[8];
    zhs_action_t what[8];
    unsigned n;
} trace_t;

static trace_t run(uint32_t base, uint32_t end_ms, uint32_t (*seq_of)(uint32_t), bool (*home_of)(uint32_t)) {
    zhs_hold_t h = {0};
    trace_t t = {0};
    for (uint32_t ms = 0; ms <= end_ms; ms += ZHS_SAMPLE_MS) {
        zhs_action_t a = zhs_hold(&h, home_of(ms), seq_of(ms), base + ms * MS);
        if (a != ZHS_NONE && t.n < 8) {
            t.at[t.n] = ms;
            t.what[t.n++] = a;
        }
    }
    return t;
}

static uint32_t one(uint32_t ms) { (void)ms; return 1; }
static uint32_t short_callbacks(uint32_t ms) { return 1 + ms / 100; }
static uint32_t idle(uint32_t ms) { (void)ms; return 0; }
static uint32_t returns_at_3s(uint32_t ms) { return ms < 3000 ? 1 : 0; }
static uint32_t returns_at_11s(uint32_t ms) { return ms < 11000 ? 1 : 0; }
static bool held(uint32_t ms) { (void)ms; return true; }
static bool released_at_1900(uint32_t ms) { return ms < 1900; }
static bool released_at_2500(uint32_t ms) { return ms < 2500; }
static bool released_at_12s(uint32_t ms) { return ms < 12000; }
static uint32_t next_at_11s(uint32_t ms) { return ms < 11000 ? 1 : 2; }
static bool released_at_11s(uint32_t ms) { return ms < 11000; }
static bool bounce_at_11s(uint32_t ms) { return ms != 11000; }
static bool tapping(uint32_t ms) { return ms % 1500 < 1400; }

static void case_stuck_and_caught(void) {
    // An app that catches the KeyboardInterrupt stays in the same callback.
    trace_t t = run(0, 6000, one, held);
    CHECK(t.n == 2 && t.what[0] == ZHS_INTERRUPT && t.at[0] == 2000);
    CHECK(t.what[1] == ZHS_ABORT && t.at[1] == 4000);
}

static void case_responsive_long_press(void) {
    CHECK(run(0, 30000, short_callbacks, held).n == 0);
    CHECK(run(0, 30000, idle, held).n == 0);
}

static void case_release(void) {
    CHECK(run(0, 8000, one, released_at_1900).n == 0);
    CHECK(run(0, 30000, one, tapping).n == 0);
    trace_t t = run(0, 8000, one, released_at_2500);
    CHECK(t.n == 1 && t.what[0] == ZHS_INTERRUPT);
    t = run(0, 8000, returns_at_3s, held);
    CHECK(t.n == 1 && t.what[0] == ZHS_INTERRUPT);
}

static void case_native_reboot(void) {
    // Nothing is delivered: the reboot waits for the release after 10 s.
    CHECK(run(0, 11900, one, held).n == 2);
    trace_t t = run(0, 13000, one, released_at_12s);
    CHECK(t.n == 3 && t.what[2] == ZHS_REBOOT && t.at[2] == 12050);
    t = run(0, 13000, returns_at_11s, released_at_12s);
    CHECK(t.n == 2);
    // The next callback starts as HOME is released: nothing of the old one.
    CHECK(run(0, 13000, next_at_11s, released_at_11s).n == 2);
    // A single released sample is a bounce, not a release.
    CHECK(run(0, 13000, one, bounce_at_11s).n == 2);
}

// The badge's calls, as zsr_enter() and zsr_leave() make them.
static void case_spans(void) {
    zhs_hold_t h = {0};
    zhs_span_t s = {0};
    uint32_t running = 0, now = 0;
    unsigned actions = 0;
    // A chain of short scheduled callbacks with HOME held never adds up.
    for (int i = 0; i < 200; i++) {
        running = zhs_enter(&s);
        for (int k = 0; k < 3; k++, now += ZHS_SAMPLE_MS * MS) {
            actions += zhs_hold(&h, true, running, now) != ZHS_NONE;
        }
        CHECK(zhs_leave(&s));
    }
    CHECK(actions == 0 && s.depth == 0);
    // A foreground callback stuck while short callbacks nest in it: they
    // neither restart its time nor end it.
    running = zhs_enter(&s);
    uint32_t start = now;
    uint32_t at = 0;
    for (int i = 0; i < 100 && !at; i++, now += ZHS_SAMPLE_MS * MS) {
        CHECK(zhs_enter(&s) == running);
        CHECK(!zhs_leave(&s));
        if (zhs_hold(&h, true, running, now) == ZHS_INTERRUPT) {
            at = now - start;
        }
    }
    CHECK(at == ZHS_INTERRUPT_US);
    CHECK(zhs_leave(&s) && s.depth == 0);
    // One leave too many does not underflow.
    CHECK(!zhs_leave(&s) && s.depth == 0);
    CHECK(zhs_enter(&s) != running);
}

static void case_timer_wrap(void) {
    trace_t t = run(UINT32_MAX - 1000 * MS, 6000, one, held);
    CHECK(t.n == 2 && t.at[0] == 2000 && t.at[1] == 4000);
}

static void case_worker(void) {
    zhs_worker_t w = {0};
    uint32_t at[8];
    zhs_action_t what[8];
    unsigned n = 0;
    for (uint32_t ms = 0; ms <= 60000; ms += 5) {
        zhs_action_t a = zhs_worker(&w, 7, ms * MS);
        if (a != ZHS_NONE && n < 8) {
            at[n] = ms;
            what[n++] = a;
        }
    }
    CHECK(n == 4);
    CHECK(what[0] == ZHS_INTERRUPT && what[1] == ZHS_INTERRUPT && what[2] == ZHS_INTERRUPT);
    CHECK(what[3] == ZHS_OFFER && at[0] == 3000 && at[1] == 3500 && at[3] == 4500);
    // A worker that stops in time gets nothing; the next one starts over.
    CHECK(zhs_worker(&w, 0, 61000 * MS) == ZHS_NONE);
    for (uint32_t ms = 0; ms < 2900; ms += 5) {
        CHECK(zhs_worker(&w, 8, (62000 + ms) * MS) == ZHS_NONE);
    }
    CHECK(zhs_worker(&w, 0, 65000 * MS) == ZHS_NONE);
    CHECK(zhs_worker(&w, 9, 70000 * MS) == ZHS_NONE);
    CHECK(zhs_worker(&w, 9, 72000 * MS) == ZHS_NONE);
}

static void case_record(void) {
    watchdog_hw->scratch[0] = 0x5a3c0001u; // the shutdown cover
    zsr_boot();
    CHECK(!zsr_rebooted());
    watchdog_hw->ctrl = WATCHDOG_CTRL_ENABLE_BITS;
    if (setjmp(reset) == 0) {
        zsr_reboot();
    }
    CHECK((watchdog_hw->ctrl & WATCHDOG_CTRL_ENABLE_BITS) == 0);
    // K11's reader must not take it for a panic.
    CHECK((watchdog_hw->scratch[5] & 0xfffe0000u) != 0x7d280000u);
    captured = false;
    powman_hw->chip_reset = POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
    zsr_boot();
    CHECK(zsr_rebooted());
    CHECK(watchdog_hw->scratch[0] == 0x5a3c0001u && watchdog_hw->scratch[5] == 0);
    CHECK((powman_hw->chip_reset & POWMAN_CHIP_RESET_DOUBLE_TAP_BITS) == 0);
    captured = false;
    rebooted = false;
    zsr_boot();
    CHECK(!zsr_rebooted());
}

int main(void) {
    static const struct {
        const char *name;
        void (*fn)(void);
    } cases[] = {
        {"stuck_and_caught", case_stuck_and_caught},
        {"responsive_long_press", case_responsive_long_press},
        {"release", case_release},
        {"native_reboot", case_native_reboot},
        {"spans", case_spans},
        {"timer_wrap", case_timer_wrap},
        {"worker", case_worker},
        {"record", case_record},
    };
    bool any = false;
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        name = cases[i].name;
        failed = false;
        cases[i].fn();
        if (!failed) {
            printf("case %s: ok\n", name);
        }
        any |= failed;
    }
    return any;
}
