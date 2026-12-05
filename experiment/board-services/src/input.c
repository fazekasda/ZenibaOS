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

static void __isr input_gpio_irq(void) {
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint pin = button_pins[i];
        uint32_t events = gpio_get_irq_event_mask(pin) & BUTTON_EDGES;
        if (!events) {
            continue;
        }
        gpio_acknowledge_irq(pin, events);
        // Read the level after acknowledging, so an edge in between raises the
        // interrupt again instead of being lost.
        bool down = !gpio_get(pin);
        zb_debounce_edge(&debounce, i, down, time_us_32());
        stats.edges++;
        if (events == BUTTON_EDGES) {
            stats.coalesced++;
        }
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

void zb_input_init(void) {
    if (initialized) {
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

    gpio_add_raw_irq_handler_masked(BUTTON_GPIO_MASK, input_gpio_irq);
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        gpio_acknowledge_irq(button_pins[i], BUTTON_EDGES);
        gpio_set_irq_enabled(button_pins[i], BUTTON_EDGES, true);
    }
    irq_set_enabled(IO_IRQ_BANK0, true);
    initialized = true;
}

zb_input_event_t zb_input_poll(void) {
    zb_input_event_t ev = {0};
    uint32_t save = save_and_disable_interrupts();
    ev.now_us = time_us_32();
    ev.buttons = zb_debounce_poll(&debounce, zb_input_raw(), ev.now_us);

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
