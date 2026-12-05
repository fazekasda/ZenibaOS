// SPDX-License-Identifier: Apache-2.0
//
// Tufty 2350 button service: HOME, A, B, C, UP and DOWN. The interrupt handler
// timestamps both edges of every button, and zb_buttons.h judges each level by
// its duration, so a debounced press and release between two polls is not
// lost while the caller is busy, and a glitch under 2 ms is never reported.
//
// Threading: call zb_input_init and zb_input_poll from one core. The edge
// interrupt runs on that core through a raw IO_IRQ_BANK0 handler that only
// touches the six button pins.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "zb_buttons.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    zb_buttons_t buttons;
    // Edge time of the earliest press reported in this poll, or 0.
    // now - first_edge_us is the press-to-handling latency.
    uint32_t first_edge_us;
    uint32_t now_us;
} zb_input_event_t;

typedef struct {
    uint32_t presses;
    uint32_t edges;              // button interrupts handled, both directions, bounces included
    uint32_t coalesced;          // interrupts that found both edge latches set
    uint32_t last_latency_us;
    uint32_t max_latency_us;
    uint32_t polls;
    uint32_t max_poll_gap_us;    // longest time between two polls
    uint32_t gpio_mask;          // the pins this service owns
} zb_input_stats_t;

void zb_input_init(void);
// Raw pressed mask, ZB_BUTTON_* bits, without debouncing.
uint8_t zb_input_raw(void);
zb_input_event_t zb_input_poll(void);
void zb_input_get_stats(zb_input_stats_t *out);

#ifdef __cplusplus
}
#endif
