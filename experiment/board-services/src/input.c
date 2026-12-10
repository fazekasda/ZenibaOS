// SPDX-License-Identifier: Apache-2.0
//
// Button service for Tufty 2350. Pins and bit layout follow the vendor board
// header and input module at tufty2350 v3.1.1: all six buttons are active low
// with the RP2350 pull-up.
#include "zb_input.h"

#include "hardware/gpio.h"
#include "hardware/irq.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "pico/platform.h"

#include <assert.h>

#define PIN_DOWN 6u
#define PIN_A 7u
#define PIN_B 9u
#define PIN_C 10u
#define PIN_UP 11u
#define PIN_HOME 22u

// Indexed by ZB_BUTTON_* bit number.
static const uint8_t button_pins[ZB_BUTTON_COUNT] = {
    PIN_DOWN, PIN_UP, PIN_C, PIN_B, PIN_A, PIN_HOME,
};

#define BUTTON_GPIO_MASK                                                                     \
    ((1u << PIN_DOWN) | (1u << PIN_A) | (1u << PIN_B) | (1u << PIN_C) | (1u << PIN_UP) | \
     (1u << PIN_HOME))
#define BUTTON_EDGES (GPIO_IRQ_EDGE_FALL | GPIO_IRQ_EDGE_RISE)

// Shared with the interrupt handler. zb_input_poll touches it only with
// interrupts disabled on this core.
static zb_debounce_t debounce;
static zb_input_stats_t stats;
static uint32_t last_poll_us;
static bool initialized;

static_assert(ZB_GPIO_EDGE_FALL == GPIO_IRQ_EDGE_FALL, "debouncer latch bits");
static_assert(ZB_GPIO_EDGE_RISE == GPIO_IRQ_EDGE_RISE, "debouncer latch bits");

// Services the edge latches of button i: read them, acknowledge the bits
// read, read the level, read the time, read the latches again, then pass the
// result to the debouncer. The interrupt and both poll passes come through
// here. Five register accesses at most, no retry.
//
// The acknowledge is write-1-to-clear on the bits read, so a latch of the
// same polarity set again between the read and the acknowledge is cleared
// with it. A single latch is still trustworthy for this reason:
//
// - Only one latch read, X, means exactly one transition since the previous
//   acknowledge, because transitions alternate. The pin was on the X side at
//   the read.
// - Any transition after the read sets a latch that survives until the second
//   read. Between the read and the acknowledge the first such transition is
//   the opposite of X, whose latch the acknowledge leaves alone. After the
//   acknowledge nothing clears a latch.
//
// So a second read that finds nothing proves the one transition was the only
// one from the previous acknowledge until after the time read, and the level
// and time describe it. A second read that finds a latch proves at least one
// more transition somewhere in that window, possibly invisible in the level
// read (down, then up again before the pin read). The debouncer then gets
// both latch bits and resynchronizes to the level read instead of timing a
// single transition. The latch found stays set, and the interrupt or the
// poll's second pass takes it next, with a later time.
static void service_pin(unsigned i) {
    uint pin = button_pins[i];
    uint32_t events = gpio_get_irq_event_mask(pin) & BUTTON_EDGES;
    if (!events) {
        return;
    }
    gpio_acknowledge_irq(pin, events);
    bool high = gpio_get(pin);
    uint32_t now = time_us_32();
    uint32_t again = gpio_get_irq_event_mask(pin) & BUTTON_EDGES;
    zb_debounce_latched(&debounce, i, again ? BUTTON_EDGES : events, high, now);
    stats.edges++;
    if (events == BUTTON_EDGES) {
        stats.coalesced++;
    } else if (again) {
        stats.late++;
    }
}

static void __isr input_gpio_irq(void) {
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        service_pin(i);
    }
}

uint8_t zb_input_raw(void) {
    uint32_t levels = (uint32_t)gpio_get_all();
    uint8_t pressed = 0;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (!(levels & (1u << button_pins[i]))) {
            pressed |= zb_button_bit(i);
        }
    }
    return pressed;
}

// Enables both edges of every button and drops what was latched before.
static void arm_edges(void) {
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        gpio_acknowledge_irq(button_pins[i], BUTTON_EDGES);
        gpio_set_irq_enabled(button_pins[i], BUTTON_EDGES, true);
    }
    irq_set_enabled(IO_IRQ_BANK0, true);
}

void zb_input_init(void) {
    if (initialized) {
        // A MicroPython soft reset disables the edge interrupts of every pin
        // (machine_pin_deinit in ports/rp2/machine_pin.c). The handler stays
        // registered and the debouncer keeps its state: a level that changed
        // meanwhile is resynchronized by the next poll.
        arm_edges();
        return;
    }
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint pin = button_pins[i];
        gpio_init(pin);
        gpio_set_dir(pin, GPIO_IN);
        gpio_pull_up(pin);
    }
    // Let the pull-ups settle before the first read.
    busy_wait_us_32(50);
    uint32_t now = time_us_32();
    zb_debounce_init(&debounce, zb_input_raw(), now, ZB_BUTTON_SETTLE_US);
    last_poll_us = now;
    stats.gpio_mask = BUTTON_GPIO_MASK;

    // MicroPython's machine_pin handler shares IO_IRQ_BANK0 at the default
    // order priority and acknowledges every pin's pending edges, so this
    // handler must run ahead of it. service_pin() acknowledges only the
    // button bits, so the other handler still sees every other pin.
    gpio_add_raw_irq_handler_with_order_priority_masked(BUTTON_GPIO_MASK, input_gpio_irq,
                                                        PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY);
    arm_edges();
    initialized = true;
}

zb_input_event_t zb_input_poll(void) {
    zb_input_event_t ev = {0};
    uint32_t save = save_and_disable_interrupts();
    // A level the poll finds in place proves that nothing happened since its
    // last observation only if no latch was set from that observation until
    // the time the poll uses. So: take pending latches, read the pins, read
    // the time, then check the latches again. A latch found by the check was
    // set at an unknown point of that window, by an edge during the first
    // pass, the pin read or the time read. The poll ignores that button's
    // level and the second pass hands the latch to the debouncer with a time
    // read after now_us. A latch that service_pin finds set again after its
    // own time read stays set, so this check sees it too. Each pass services
    // every pin once, and an edge after a pass leaves its latch for the
    // interrupt, so nothing here retries.
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        service_pin(i);
    }
    uint8_t raw = zb_input_raw();
    ev.now_us = time_us_32();
    uint8_t unsure = 0;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (gpio_get_irq_event_mask(button_pins[i]) & BUTTON_EDGES) {
            unsure |= zb_button_bit(i);
        }
    }
    ev.buttons = zb_debounce_poll(&debounce, raw, unsure, ev.now_us);
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        service_pin(i);
    }
    stats.resyncs = debounce.resyncs;
    stats.lost_taps = debounce.lost_taps;

    uint32_t gap = ev.now_us - last_poll_us;
    if (gap > stats.max_poll_gap_us) {
        stats.max_poll_gap_us = gap;
    }
    last_poll_us = ev.now_us;
    stats.polls++;

    bool have_first = false;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (!(ev.buttons.pressed & zb_button_bit(i))) {
            continue;
        }
        uint32_t edge = ev.buttons.press_edge_us[i];
        uint32_t latency = ev.now_us - edge;
        stats.presses++;
        stats.last_latency_us = latency;
        if (latency > stats.max_latency_us) {
            stats.max_latency_us = latency;
        }
        if (!have_first || (int32_t)(edge - ev.first_edge_us) < 0) {
            ev.first_edge_us = edge;
            have_first = true;
        }
    }
    restore_interrupts(save);
    return ev;
}

void zb_input_get_stats(zb_input_stats_t *out) {
    uint32_t save = save_and_disable_interrupts();
    *out = stats;
    restore_interrupts(save);
}
