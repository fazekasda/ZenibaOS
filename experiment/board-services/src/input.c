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

static const struct {
    uint8_t pin;
    uint8_t bit;
} buttons[ZB_BUTTON_COUNT] = {
    {PIN_DOWN, ZB_BUTTON_DOWN}, {PIN_UP, ZB_BUTTON_UP}, {PIN_C, ZB_BUTTON_C},
    {PIN_B, ZB_BUTTON_B},       {PIN_A, ZB_BUTTON_A},   {PIN_HOME, ZB_BUTTON_HOME},
};

#define BUTTON_GPIO_MASK                                                                     \
    ((1u << PIN_DOWN) | (1u << PIN_A) | (1u << PIN_B) | (1u << PIN_C) | (1u << PIN_UP) | \
     (1u << PIN_HOME))

static zb_debounce_t debounce;
static volatile uint8_t latched_edges;
static volatile uint32_t edge_us[ZB_BUTTON_COUNT];  // first edge per button since the last poll
static uint8_t tracked;                              // buttons with a press edge not yet reported
static uint32_t tracked_us[ZB_BUTTON_COUNT];
static zb_input_stats_t stats;
static uint32_t last_poll_us;
static bool initialized;

static void __isr input_gpio_irq(void) {
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint pin = buttons[i].pin;
        if (gpio_get_irq_event_mask(pin) & GPIO_IRQ_EDGE_FALL) {
            gpio_acknowledge_irq(pin, GPIO_IRQ_EDGE_FALL);
            if (!(latched_edges & buttons[i].bit)) {
                edge_us[i] = time_us_32();
            }
            latched_edges |= buttons[i].bit;
            stats.edges++;
        }
    }
}

uint8_t zb_input_raw(void) {
    uint32_t levels = (uint32_t)gpio_get_all();
    uint8_t pressed = 0;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        if (!(levels & (1u << buttons[i].pin))) {
            pressed |= buttons[i].bit;
        }
    }
    return pressed;
}

void zb_input_init(void) {
    if (initialized) {
        return;
    }
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint pin = buttons[i].pin;
        gpio_init(pin);
        gpio_set_dir(pin, GPIO_IN);
        gpio_pull_up(pin);
    }
    // Let the pull-ups settle before the first read.
    busy_wait_us_32(50);
    uint32_t now = time_us_32();
    zb_debounce_init(&debounce, zb_input_raw(), now);
    last_poll_us = now;
    stats.gpio_mask = BUTTON_GPIO_MASK;

    gpio_add_raw_irq_handler_masked(BUTTON_GPIO_MASK, input_gpio_irq);
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        gpio_acknowledge_irq(buttons[i].pin, GPIO_IRQ_EDGE_FALL);
        gpio_set_irq_enabled(buttons[i].pin, GPIO_IRQ_EDGE_FALL, true);
    }
    irq_set_enabled(IO_IRQ_BANK0, true);
    initialized = true;
}

zb_input_event_t zb_input_poll(void) {
    uint32_t edge_copy[ZB_BUTTON_COUNT];
    uint32_t save = save_and_disable_interrupts();
    uint8_t edges = latched_edges;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        edge_copy[i] = edge_us[i];
    }
    latched_edges = 0;
    restore_interrupts(save);

    zb_input_event_t ev = {.now_us = time_us_32()};
    uint8_t was_stable = debounce.stable;
    ev.buttons = zb_debounce_step(&debounce, zb_input_raw(), edges, ev.now_us, ZB_BUTTON_SETTLE_US);

    uint32_t gap = ev.now_us - last_poll_us;
    if (gap > stats.max_poll_gap_us) {
        stats.max_poll_gap_us = gap;
    }
    last_poll_us = ev.now_us;
    stats.polls++;

    bool have_first = false;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = buttons[i].bit;
        // Only an edge on a released button starts a press. Edges on a held
        // button are release bounce.
        if ((edges & bit) && !(was_stable & bit) && !(tracked & bit)) {
            tracked |= bit;
            tracked_us[i] = edge_copy[i];
        }
        if (ev.buttons.pressed & bit) {
            stats.presses++;
            if (tracked & bit) {
                uint32_t latency = ev.now_us - tracked_us[i];
                stats.last_latency_us = latency;
                if (latency > stats.max_latency_us) {
                    stats.max_latency_us = latency;
                }
                if (!have_first || (int32_t)(tracked_us[i] - ev.first_edge_us) < 0) {
                    ev.first_edge_us = tracked_us[i];
                    have_first = true;
                }
            }
            tracked &= (uint8_t)~bit;
        } else if ((tracked & bit) && !(debounce.pending & bit) && !(debounce.raw & bit)) {
            // The edge was noise that never became a press.
            tracked &= (uint8_t)~bit;
        }
    }
    return ev;
}

void zb_input_get_stats(zb_input_stats_t *out) {
    uint32_t save = save_and_disable_interrupts();
    *out = stats;
    restore_interrupts(save);
}
