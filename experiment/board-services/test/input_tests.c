// SPDX-License-Identifier: Apache-2.0
//
// Host tests of the GPIO adapter in src/input.c. The file is compiled in here
// against the mock SDK headers in test/mock, which model the pin levels and
// the per-pin FALL and RISE edge latches of IO_BANK0. Every mock register
// access is a numbered step, so a test can make edges happen at any point of
// zb_input_poll: between latch reads, acknowledges, the pin read and the time
// read. The board-services-tests flake check builds and runs this file.
#include <stdio.h>
#include <string.h>

#include "../src/input.c"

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

#define CHECKF(cond, ...)                                                             \
    do {                                                                              \
        checks++;                                                                     \
        if (!(cond)) {                                                                \
            failures++;                                                               \
            fprintf(stderr, "%s:%d: check failed: %s: ", __FILE__, __LINE__, #cond);  \
            fprintf(stderr, __VA_ARGS__);                                             \
            fputc('\n', stderr);                                                      \
        }                                                                             \
    } while (0)

// Index of HOME in the ZB_BUTTON_* layout.
enum { IDX_HOME = 5 };

// ---- simulated hardware ----

typedef struct {
    uint32_t t;
    bool high;
} pin_edge_t;

static struct {
    uint32_t now;
    uint32_t levels;           // 1 = high, all pull-ups high at reset
    uint32_t latch[32];        // GPIO_IRQ_EDGE_* per pin
    uint32_t enabled[32];      // enabled edge events per pin
    bool masked;               // interrupts disabled on this core
    irq_handler_t handler;
    // Edge injection: at access number inject_step the edges are applied
    // before that access reads anything, then the clock reads inject_after.
    unsigned steps;
    unsigned inject_step;
    const pin_edge_t *inject;
    unsigned inject_count;
    uint32_t inject_after;
    uint8_t inject_pin;
    bool injected;
} hw;

static void set_pin(uint pin, bool high) {
    uint32_t bit = 1u << pin;
    if (!!(hw.levels & bit) == high) {
        return;
    }
    hw.levels = high ? (hw.levels | bit) : (hw.levels & ~bit);
    hw.latch[pin] |= (high ? GPIO_IRQ_EDGE_RISE : GPIO_IRQ_EDGE_FALL) & hw.enabled[pin];
}

static void apply_injection(void) {
    for (unsigned k = 0; k < hw.inject_count; k++) {
        hw.now = hw.inject[k].t;
        set_pin(hw.inject_pin, hw.inject[k].high);
    }
    hw.now = hw.inject_after;
    hw.injected = true;
}

static void access(void) {
    hw.steps++;
    if (hw.inject && !hw.injected && hw.steps == hw.inject_step) {
        apply_injection();
    }
}

// ---- shared handler table ----
//
// Models the SDK's shared IO_IRQ_BANK0 handlers: each registration carries an
// order priority and higher priorities run first. test_shared_dispatch_keeps_tap
// uses shared_dispatch to run them in the SDK's order.

#define SHARED_HANDLER_MAX 4

typedef struct {
    irq_handler_t handler;
    uint8_t order_priority;
    unsigned seq;  // Registration order, earliest first.
} shared_handler_t;

static shared_handler_t shared_handlers[SHARED_HANDLER_MAX];
static unsigned shared_handler_count;
static unsigned shared_handler_seq;

static void shared_register(irq_handler_t handler, uint8_t order_priority) {
    CHECK(shared_handler_count < SHARED_HANDLER_MAX);
    shared_handlers[shared_handler_count++] =
        (shared_handler_t){.handler = handler,
                           .order_priority = order_priority,
                           .seq = shared_handler_seq++};
}

void gpio_init(uint pin) { (void)pin; }
void gpio_set_dir(uint pin, bool out) { (void)pin; (void)out; }
void gpio_pull_up(uint pin) { (void)pin; }
void busy_wait_us_32(uint32_t us) { hw.now += us; }
void irq_set_enabled(unsigned num, bool enabled) { (void)num; (void)enabled; }
void gpio_add_raw_irq_handler_masked(uint32_t mask, irq_handler_t handler) {
    (void)mask;
    shared_register(handler, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
    hw.handler = handler;
}
void gpio_add_raw_irq_handler_with_order_priority_masked(uint32_t mask, irq_handler_t handler,
                                                         uint8_t order_priority) {
    (void)mask;
    shared_register(handler, order_priority);
    hw.handler = handler;
}

// Runs every registered handler in descending order priority. Among equals the
// newest registration runs first: the pinned SDK's irq_add_shared_handler()
// inserts a handler ahead of those with the same priority.
static void shared_dispatch(void) {
    shared_handler_t order[SHARED_HANDLER_MAX];
    unsigned n = shared_handler_count;
    memcpy(order, shared_handlers, n * sizeof order[0]);
    for (unsigned a = 0; a < n; a++) {
        unsigned best = a;
        for (unsigned b = a + 1; b < n; b++) {
            if (order[b].order_priority > order[best].order_priority ||
                (order[b].order_priority == order[best].order_priority &&
                 order[b].seq > order[best].seq)) {
                best = b;
            }
        }
        if (best != a) {
            shared_handler_t swap = order[a];
            order[a] = order[best];
            order[best] = swap;
        }
    }
    for (unsigned k = 0; k < n; k++) {
        order[k].handler();
    }
}

// Models ports/rp2/machine_pin.c: a shared handler at the default order
// priority that acknowledges every pin's pending edges, including pins it
// has no IRQ object for.
static void micropython_gpio_irq(void) {
    for (unsigned i = 0; i < 32; i++) {
        hw.latch[i] = 0;
    }
}
void gpio_set_irq_enabled(uint pin, uint32_t events, bool enabled) {
    hw.enabled[pin] = enabled ? (hw.enabled[pin] | events) : (hw.enabled[pin] & ~events);
}

bool gpio_get(uint pin) {
    access();
    return (hw.levels >> pin) & 1u;
}
uint32_t gpio_get_all(void) {
    access();
    return hw.levels;
}
uint32_t gpio_get_irq_event_mask(uint pin) {
    access();
    return hw.latch[pin];
}
void gpio_acknowledge_irq(uint pin, uint32_t events) {
    access();
    hw.latch[pin] &= ~events;
}
uint32_t time_us_32(void) {
    access();
    return hw.now;
}
uint32_t save_and_disable_interrupts(void) {
    uint32_t was = hw.masked;
    hw.masked = true;
    return was;
}
void restore_interrupts(uint32_t status) { hw.masked = status != 0; }

static bool latch_pending(void) {
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (hw.latch[button_pins[i]] & hw.enabled[button_pins[i]]) {
            return true;
        }
    }
    return false;
}

// The bank interrupt runs whenever a latch is set and interrupts are on.
static void run_pending_irq(void) {
    if (!hw.masked && latch_pending()) {
        CHECK(hw.handler == input_gpio_irq);
        hw.handler();
        CHECK(!latch_pending());
    }
}

// One transition with its interrupt taken at once.
static void edge_irq(uint pin, bool high, uint32_t t) {
    hw.now = t;
    set_pin(pin, high);
    run_pending_irq();
}

// ---- adapter state ----

static void reset_state(void) {
    memset(&hw, 0, sizeof hw);
    hw.levels = UINT32_MAX;
    memset(&debounce, 0, sizeof debounce);
    memset(&stats, 0, sizeof stats);
    last_poll_us = 0;
    initialized = false;
    shared_handler_count = 0;
    shared_handler_seq = 0;
}

static void reset(void) {
    reset_state();
    zb_input_init();
    CHECK(initialized);
    CHECK(!latch_pending());
}

// reset(), but with the MicroPython model handler registered at the default
// priority first, as it is on the badge, before zb_input_init() runs.
static void reset_with_foreign(void) {
    reset_state();
    shared_register(micropython_gpio_irq, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
    zb_input_init();
    CHECK(initialized);
    CHECK(!latch_pending());
}

// Everything the polls of one scenario reported for HOME.
typedef struct {
    unsigned presses, releases;
    uint32_t press_edge[4], release_edge[4];
    uint32_t press_poll[4], release_poll[4];
    bool held;
} log_t;

static void record(log_t *log, const zb_input_event_t *ev) {
    const zb_buttons_t *b = &ev->buttons;
    unsigned i = IDX_HOME;
    // A poll reports a release before a new press, and a press before its
    // tap release when both are present with held clear.
    bool pressed = b->pressed & ZB_BUTTON_HOME;
    bool released = b->released & ZB_BUTTON_HOME;
    if (pressed && released && (b->held & ZB_BUTTON_HOME)) {
        if (log->releases < 4) {
            log->release_edge[log->releases] = b->release_edge_us[i];
            log->release_poll[log->releases] = ev->now_us;
        }
        log->releases++;
        released = false;
    }
    if (pressed) {
        if (log->presses < 4) {
            log->press_edge[log->presses] = b->press_edge_us[i];
            log->press_poll[log->presses] = ev->now_us;
        }
        log->presses++;
        CHECK(ev->first_edge_us == b->press_edge_us[i]);
    }
    if (released) {
        if (log->releases < 4) {
            log->release_edge[log->releases] = b->release_edge_us[i];
            log->release_poll[log->releases] = ev->now_us;
        }
        log->releases++;
    }
    log->held = (b->held & ZB_BUTTON_HOME) != 0;
}

// Polls at time t. If edges is set, they happen during the poll, before mock
// access number step (counted from the start of the poll); a step past the
// end of the poll applies them right after it. The interrupt then takes any
// latch left set, as it would once the poll restores interrupts.
static zb_input_event_t poll_at(log_t *log, uint32_t t, unsigned step, const pin_edge_t *edges,
                                unsigned count, uint32_t after) {
    hw.now = t;
    hw.steps = 0;
    hw.inject_step = step;
    hw.inject = edges;
    hw.inject_count = count;
    hw.inject_after = after;
    hw.inject_pin = PIN_HOME;
    hw.injected = false;
    zb_input_event_t ev = zb_input_poll();
    CHECK(!hw.masked);
    if (edges && !hw.injected) {
        apply_injection();
    }
    hw.inject = NULL;
    CHECKF((int32_t)(ev.now_us - t) >= 0, "poll time %u before %u", ev.now_us, t);
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (ev.buttons.pressed & zb_button_bit(i)) {
            CHECKF((int32_t)(ev.now_us - ev.buttons.press_edge_us[i]) >= 0,
                   "press edge %u after poll %u", ev.buttons.press_edge_us[i], ev.now_us);
        }
    }
    if (log) {
        record(log, &ev);
    }
    run_pending_irq();
    return ev;
}

// Runs the interrupt handler at time t, as the bank interrupt would for a
// pending latch, with edges injected before mock access number step of the
// handler (or right after it if step is past its end). Any latch the handler
// leaves set raises the interrupt again.
static void irq_at(uint32_t t, unsigned step, const pin_edge_t *edges, unsigned count,
                   uint32_t after) {
    CHECK(!hw.masked && latch_pending());
    hw.now = t;
    hw.steps = 0;
    hw.inject_step = step;
    hw.inject = edges;
    hw.inject_count = count;
    hw.inject_after = after;
    hw.inject_pin = PIN_HOME;
    hw.injected = false;
    hw.masked = true;
    hw.handler();
    hw.masked = false;
    if (edges && !hw.injected) {
        apply_injection();
    }
    hw.inject = NULL;
    run_pending_irq();
}

static zb_input_event_t poll_plain(log_t *log, uint32_t t) {
    return poll_at(log, t, 0, NULL, 0, t);
}

static unsigned steps_of_quiet_poll(void) {
    hw.steps = 0;
    hw.inject = NULL;
    (void)zb_input_poll();
    return hw.steps;
}

// ---- tests ----

// The review case through the adapter: HOME down at 1000 with its interrupt,
// then a poll at 2998 finds no latch, HOME goes up at 2999 and down at 3001
// while the poll reads the pins, and the pins read at 3002 show HOME down as
// recorded. The down level lasted 1999 us, so this is no press, now or later.
static void test_review_race(void) {
    reset();
    log_t log = {0};
    edge_irq(PIN_HOME, false, 1000);
    CHECK(hw.latch[PIN_HOME] == 0);

    // Steps of a poll with no latch pending: one latch read per pin, then the
    // gpio_get_all read. Inject just before that read.
    static const pin_edge_t glitch[] = {{2999, true}, {3001, false}};
    const unsigned pin_read_step = ZB_BUTTON_COUNT + 1;
    zb_input_event_t ev = poll_at(&log, 2998, pin_read_step, glitch, 2, 3002);
    CHECK(ev.now_us == 3002);
    CHECK(!(ev.buttons.pressed & ZB_BUTTON_HOME));
    CHECK(!(ev.buttons.held & ZB_BUTTON_HOME));
    CHECK(ev.first_edge_us == 0);
    // The poll took both latches itself, after reading the time.
    CHECK(hw.latch[PIN_HOME] == 0);
    CHECK(stats.coalesced == 1);
    CHECK(stats.resyncs == 1);

    edge_irq(PIN_HOME, true, 3100);
    for (uint32_t t = 3200; t < 12000; t += 700) {
        poll_plain(&log, t);
    }
    CHECK(log.presses == 0);
    CHECK(log.releases == 0);
    CHECK(!log.held);
    CHECK(stats.presses == 0);
}

// The same 1999 us down level, with the up-down pair landing before every
// mock register access of the poll in turn, and once after it. With a FALL
// latch still pending at the start (its interrupt held off by the poll) the
// pair also lands between reading that latch and acknowledging it.
static void test_glitch_every_step(void) {
    static const pin_edge_t glitch[] = {{2999, true}, {3001, false}};
    for (int pending = 0; pending < 2; pending++) {
        reset();
        unsigned quiet = steps_of_quiet_poll();
        unsigned limit = quiet + 12;
        for (unsigned step = 1; step <= limit; step++) {
            reset();
            log_t log = {0};
            hw.now = 1000;
            set_pin(PIN_HOME, false);
            if (!pending) {
                run_pending_irq();
            }
            poll_at(&log, 2998, step, glitch, 2, 3002);
            CHECK(!latch_pending());
            edge_irq(PIN_HOME, true, 3100);
            for (uint32_t t = 3200; t < 12000; t += 700) {
                poll_plain(&log, t);
            }
            CHECKF(log.presses == 0 && log.releases == 0, "pending=%d step=%u presses=%u",
                   pending, step, log.presses);
            CHECK(!log.held);
        }
    }
}

// A level that lasted: HOME down from 1000, with a 2 us bounce up at 4001
// landing anywhere in the poll at 4000, released at 20000. Exactly one press
// and one release. The press keeps its time of 1000 if an observation before
// the bounce saw it settle, otherwise it counts from an observation after the
// bounce. No reported time is earlier than the transition it reports.
static void test_bounce_every_step(void) {
    static const pin_edge_t bounce[] = {{4001, true}, {4003, false}};
    reset();
    unsigned limit = steps_of_quiet_poll() + 12;
    for (unsigned step = 1; step <= limit; step++) {
        reset();
        log_t log = {0};
        edge_irq(PIN_HOME, false, 1000);
        poll_at(&log, 4000, step, bounce, 2, 4004);
        for (uint32_t t = 4500; t < 20000; t += 900) {
            poll_plain(&log, t);
        }
        CHECK(log.held);
        edge_irq(PIN_HOME, true, 20000);
        for (uint32_t t = 20100; t < 30000; t += 900) {
            poll_plain(&log, t);
        }
        CHECKF(log.presses == 1 && log.releases == 1, "step=%u presses=%u releases=%u", step,
               log.presses, log.releases);
        CHECKF(log.press_edge[0] == 1000 || (int32_t)(log.press_edge[0] - 4003) >= 0,
               "step=%u press edge %u", step, log.press_edge[0]);
        CHECK(log.release_edge[0] == 20000);
        CHECK(!log.held);
    }
}

// One clean press landing anywhere in a poll: reported once, timed no earlier
// than the edge and no later than the observation that took its latch.
static void test_single_edge_every_step(void) {
    static const pin_edge_t fall[] = {{3001, false}};
    reset();
    unsigned limit = steps_of_quiet_poll() + 12;
    for (unsigned step = 1; step <= limit; step++) {
        reset();
        log_t log = {0};
        zb_input_event_t ev = poll_at(&log, 3000, step, fall, 1, 3002);
        CHECK(!(ev.buttons.pressed & ZB_BUTTON_HOME));
        for (uint32_t t = 3500; t < 10000; t += 500) {
            poll_plain(&log, t);
        }
        CHECKF(log.presses == 1, "step=%u presses=%u", step, log.presses);
        CHECKF((int32_t)(log.press_edge[0] - 3001) >= 0 && (int32_t)(3002 - log.press_edge[0]) >= 0,
               "step=%u press edge %u", step, log.press_edge[0]);
        CHECK(log.press_poll[0] - log.press_edge[0] >= ZB_BUTTON_SETTLE_US);
        CHECK(log.held);
    }
}

// Edges between a latch read and its acknowledge. HOME down at 1000 with its
// interrupt, up at 2998 with its RISE latch pending. The service reads RISE,
// then HOME goes down at 2999 and up at 3000 before the acknowledge. The
// acknowledge clears the RISE set again at 3000 together with the one it read
// and leaves FALL. The pin reads high at 3002, which agrees with RISE, but the
// down level ended at 2998 after 1998 us and must not become a press. The
// latch read after the time shows the extra transitions.
enum { PATH_POLL, PATH_IRQ };

static void home_down_then_rise_pending(void) {
    edge_irq(PIN_HOME, false, 1000);
    hw.masked = true;
    hw.now = 2998;
    set_pin(PIN_HOME, true);
    hw.masked = false;
}

static void service_at(log_t *log, int path, uint32_t t, unsigned step, const pin_edge_t *edges,
                       unsigned count, uint32_t after) {
    if (path == PATH_POLL) {
        poll_at(log, t, step, edges, count, after);
    } else {
        irq_at(t, step, edges, count, after);
    }
}

static void test_ack_race(void) {
    // Steps of the HOME service in either path: five empty latch reads for
    // the other pins, then the HOME latch read, and the acknowledge.
    const unsigned ack_step = ZB_BUTTON_COUNT + 1;
    static const pin_edge_t pair[] = {{2999, false}, {3000, true}};
    for (int path = PATH_POLL; path <= PATH_IRQ; path++) {
        reset();
        log_t log = {0};
        home_down_then_rise_pending();
        service_at(&log, path, 2998, ack_step, pair, 2, 3002);
        CHECKF(!latch_pending(), "path=%d", path);
        CHECKF(stats.late == 1, "path=%d late=%u", path, stats.late);
        CHECKF(stats.coalesced == 0, "path=%d", path);
        // The late resync, then the left FALL disagreeing with the high pin.
        CHECKF(debounce.resyncs == 2, "path=%d resyncs=%u", path, debounce.resyncs);
        for (uint32_t t = 3200; t < 12000; t += 700) {
            poll_plain(&log, t);
        }
        CHECKF(log.presses == 0 && log.releases == 0, "path=%d presses=%u", path, log.presses);
        CHECK(!log.held);
        CHECK(stats.presses == 0);
    }
}

// The same setup with edge bursts landing before every mock access of the
// service and once after it, through the poll and through the interrupt.
// Bursts that end high leave the 1998 us down level as the only down level:
// never a press. A burst that ends low starts a real press, held until 20000:
// exactly one press, timed no earlier than its fall and no later than the
// observation after it, and one release at 20000.
static void test_ack_race_every_step(void) {
    static const pin_edge_t pair[] = {{2999, false}, {3000, true}};
    // Same polarity latched twice before the acknowledge.
    static const pin_edge_t twice[] = {{2999, false}, {3000, true}, {3001, false}, {3002, true}};
    static const pin_edge_t fall[] = {{2999, false}};
    static const struct {
        const pin_edge_t *edges;
        unsigned count;
        bool ends_down;
    } bursts[] = {{pair, 2, false}, {twice, 4, false}, {fall, 1, true}};
    const uint32_t after = 3004;
    for (int path = PATH_POLL; path <= PATH_IRQ; path++) {
        for (unsigned b = 0; b < sizeof bursts / sizeof bursts[0]; b++) {
            for (unsigned step = 1; step <= 24; step++) {
                reset();
                log_t log = {0};
                home_down_then_rise_pending();
                service_at(&log, path, 2998, step, bursts[b].edges, bursts[b].count, after);
                CHECK(!latch_pending());
                for (uint32_t t = 3200; t < 20000; t += 700) {
                    poll_plain(&log, t);
                }
                if (bursts[b].ends_down) {
                    edge_irq(PIN_HOME, true, 20000);
                }
                for (uint32_t t = 20100; t < 30000; t += 700) {
                    poll_plain(&log, t);
                }
                CHECK(!log.held);
                if (!bursts[b].ends_down) {
                    CHECKF(log.presses == 0 && log.releases == 0,
                           "path=%d burst=%u step=%u presses=%u", path, b, step, log.presses);
                    continue;
                }
                CHECKF(log.presses == 1 && log.releases == 1,
                       "path=%d burst=%u step=%u presses=%u releases=%u", path, b, step,
                       log.presses, log.releases);
                CHECKF((int32_t)(log.press_edge[0] - 2999) >= 0 &&
                           (int32_t)(after - log.press_edge[0]) >= 0,
                       "path=%d step=%u press edge %u", path, step, log.press_edge[0]);
                CHECK(log.release_edge[0] == 20000);
            }
        }
    }
}

// A genuine press a poll saw settle, whose release bounces while the
// interrupt or a poll services the release latch: one press at 1000, one
// release timed from the release edge or from an observation after the
// bounce, never lost.
static void test_release_bounce_every_step(void) {
    static const pin_edge_t bounce[] = {{20001, false}, {20002, true}};
    const uint32_t after = 20004;
    for (int path = PATH_POLL; path <= PATH_IRQ; path++) {
        for (unsigned step = 1; step <= 24; step++) {
            reset();
            log_t log = {0};
            edge_irq(PIN_HOME, false, 1000);
            poll_plain(&log, 3500);
            CHECK(log.presses == 1 && log.held);
            hw.masked = true;
            hw.now = 20000;
            set_pin(PIN_HOME, true);
            hw.masked = false;
            service_at(&log, path, 20000, step, bounce, 2, after);
            CHECK(!latch_pending());
            for (uint32_t t = 20500; t < 30000; t += 700) {
                poll_plain(&log, t);
            }
            CHECKF(log.presses == 1 && log.releases == 1, "path=%d step=%u releases=%u", path,
                   step, log.releases);
            CHECK(log.press_edge[0] == 1000);
            CHECKF((int32_t)(log.release_edge[0] - 20000) >= 0 &&
                       (int32_t)(after - log.release_edge[0]) >= 0,
                   "path=%d step=%u release edge %u", path, step, log.release_edge[0]);
            CHECK(!log.held);
        }
    }
}

// Stable HOME press and release with one interrupt per edge and quiet polls:
// the times are the interrupt times and the poll reports the latency.
static void test_stable_home(void) {
    reset();
    log_t log = {0};
    edge_irq(PIN_HOME, false, 1000);
    zb_input_event_t ev = poll_plain(&log, 2500);
    CHECK(ev.buttons.pressed == 0);
    CHECK(ev.now_us == 2500);
    ev = poll_plain(&log, 3500);
    CHECK(ev.buttons.pressed == ZB_BUTTON_HOME);
    CHECK(ev.buttons.held == ZB_BUTTON_HOME);
    CHECK(ev.buttons.press_edge_us[IDX_HOME] == 1000);
    CHECK(ev.first_edge_us == 1000);
    CHECK(ev.now_us == 3500);
    CHECK(stats.last_latency_us == 2500);
    CHECK(stats.max_latency_us == 2500);
    CHECK(stats.presses == 1);
    CHECK(stats.resyncs == 0);
    CHECK(stats.coalesced == 0);
    CHECK(stats.edges == 1);

    edge_irq(PIN_HOME, true, 10000);
    ev = poll_plain(&log, 11000);
    CHECK(ev.buttons.released == 0);
    ev = poll_plain(&log, 12500);
    CHECK(ev.buttons.released == ZB_BUTTON_HOME);
    CHECK(ev.buttons.release_edge_us[IDX_HOME] == 10000);
    CHECK(ev.buttons.held == 0);
    CHECK(stats.edges == 2);
    CHECK(stats.resyncs == 0);
    CHECK(stats.polls == 4);
    CHECK(stats.max_poll_gap_us == 7500);
    CHECK(log.presses == 1 && log.releases == 1);

    // A tap between two polls, both edges with their own interrupt.
    edge_irq(PIN_HOME, false, 20000);
    edge_irq(PIN_HOME, true, 25000);
    ev = poll_plain(&log, 27500);
    CHECK(ev.buttons.pressed == ZB_BUTTON_HOME);
    CHECK(ev.buttons.released == ZB_BUTTON_HOME);
    CHECK(ev.buttons.held == 0);
    CHECK(ev.buttons.press_edge_us[IDX_HOME] == 20000);
    CHECK(ev.buttons.release_edge_us[IDX_HOME] == 25000);
}

// A press whose interrupt the poll's masked section holds off: the poll takes
// the latch itself, before reading the pins.
static void test_latch_taken_by_poll(void) {
    reset();
    log_t log = {0};
    hw.masked = true;
    hw.now = 1000;
    set_pin(PIN_HOME, false);
    hw.masked = false;
    zb_input_event_t ev = poll_plain(&log, 1500);
    CHECK(ev.buttons.pressed == 0);
    CHECK(!latch_pending());
    ev = poll_plain(&log, 3600);
    CHECK(ev.buttons.pressed == ZB_BUTTON_HOME);
    // Timed when the poll serviced the latch, not when the pin fell.
    CHECK(ev.buttons.press_edge_us[IDX_HOME] == 1500);
}

// HF1: MicroPython's machine_pin handler runs on the same bank interrupt and
// acknowledges every pin's edges. A 40 ms tap of A, delivered only through the
// edge latches with no poll in between, must still be reported once the
// handlers run in the SDK's order.
static void test_shared_dispatch_keeps_tap(void) {
    reset_with_foreign();
    // The button handler must be registered ahead of the default priority.
    bool found = false;
    for (unsigned k = 0; k < shared_handler_count; k++) {
        if (shared_handlers[k].handler == input_gpio_irq) {
            found = true;
            CHECKF(shared_handlers[k].order_priority == PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY,
                   "button handler priority 0x%02x", shared_handlers[k].order_priority);
        }
    }
    CHECK(found);
    CHECKF(shared_handler_count == 2, "shared handlers %u", shared_handler_count);

    uint32_t t0 = hw.now;
    uint32_t presses_before = stats.presses;
    // Tap: press at t0, release 40 ms later, both through the shared dispatch
    // only. The press level outlasts ZB_BUTTON_SETTLE_US (2 ms).
    hw.now = t0;
    set_pin(PIN_A, false);
    shared_dispatch();
    hw.now = t0 + 40000;
    set_pin(PIN_A, true);
    shared_dispatch();

    zb_input_event_t ev = zb_input_poll();
    CHECK(ev.buttons.pressed & ZB_BUTTON_A);
    CHECKF(stats.presses == presses_before + 1, "presses %u", stats.presses);
}

// HF1: the button handler acknowledges only the button pins' edges, so a
// pending edge on some other pin -- one MicroPython (or the display TE
// interrupt) has an IRQ object for -- survives input_gpio_irq() untouched.
static void test_button_irq_leaves_other_pins(void) {
    reset_with_foreign();
    // Pin 8 is not a button pin (buttons are 6,7,9,10,11,22). Give it an
    // enabled IRQ object and a pending falling edge, as set_pin() would for
    // any pin with edges armed.
    const uint other = 8;
    gpio_set_irq_enabled(other, BUTTON_EDGES, true);
    set_pin(other, false);
    uint32_t latched = hw.latch[other];
    CHECK(latched != 0);
    // Run only the button handler, not the shared dispatch that would also
    // run MicroPython's handler.
    input_gpio_irq();
    CHECK(hw.latch[other] == latched);
}

// What a MicroPython soft reset does to the bank: machine_pin_deinit()
// disables every pin's edge interrupts and removes its own handler, then
// machine_pin_init() adds that handler again. Static data, the button handler
// and its registration survive.
static void soft_reset(void) {
    unsigned kept = 0;
    for (unsigned k = 0; k < shared_handler_count; k++) {
        if (shared_handlers[k].handler != micropython_gpio_irq) {
            shared_handlers[kept++] = shared_handlers[k];
        }
    }
    shared_handler_count = kept;
    for (uint pin = 0; pin < 32; pin++) {
        gpio_set_irq_enabled(pin, GPIO_IRQ_EDGE_FALL | GPIO_IRQ_EDGE_RISE, false);
    }
    shared_register(micropython_gpio_irq, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
}

// HF5: after a soft reset the next init arms the edges again, so a tap that no
// poll sees still arrives, without registering the handler a second time or
// losing the counters. This needs HF1 too: MicroPython's handler is now the
// newest registration and would run first at an equal priority.
static void test_init_after_soft_reset_rearms(void) {
    reset_with_foreign();
    log_t log = {0};
    edge_irq(PIN_HOME, false, 1000);
    edge_irq(PIN_HOME, true, 41000);
    poll_plain(&log, 50000);
    CHECK(log.presses == 1 && stats.presses == 1);

    soft_reset();
    zb_input_init();
    CHECKF(shared_handler_count == 2, "shared handlers %u", shared_handler_count);
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        CHECKF(hw.enabled[button_pins[i]] == BUTTON_EDGES, "pin %u enabled 0x%x", button_pins[i],
               (unsigned)hw.enabled[button_pins[i]]);
    }
    hw.now = 100000;
    set_pin(PIN_HOME, false);
    shared_dispatch();
    hw.now = 140000;
    set_pin(PIN_HOME, true);
    shared_dispatch();
    zb_input_event_t ev = poll_plain(&log, 150000);
    CHECK(ev.buttons.pressed == ZB_BUTTON_HOME);
    CHECK(ev.buttons.press_edge_us[IDX_HOME] == 100000);
    CHECKF(stats.presses == 2, "presses %u", stats.presses);
    CHECK(stats.lost_taps == 0);
}

// A button that goes down while the edges are off, between the soft reset and
// the init, is found by its level at the next polls.
static void test_press_during_soft_reset_is_resynchronized(void) {
    reset_with_foreign();
    log_t log = {0};
    poll_plain(&log, 1000);
    soft_reset();
    hw.now = 2000;
    set_pin(PIN_A, false);
    zb_input_init();
    CHECK(!latch_pending());
    unsigned pressed = 0;
    for (uint32_t t = 3000; t < 10000; t += 1000) {
        hw.now = t;
        pressed += zb_input_poll().buttons.pressed == ZB_BUTTON_A;
    }
    CHECKF(pressed == 1, "pressed %u", pressed);
    CHECK(stats.resyncs == 1);
}

int main(void) {
    test_init_after_soft_reset_rearms();
    test_press_during_soft_reset_is_resynchronized();
    test_shared_dispatch_keeps_tap();
    test_button_irq_leaves_other_pins();
    test_stable_home();
    test_latch_taken_by_poll();
    test_review_race();
    test_glitch_every_step();
    test_bounce_every_step();
    test_single_edge_every_step();
    test_ack_race();
    test_ack_race_every_step();
    test_release_bounce_every_step();
    printf("board-services input adapter tests: %d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
