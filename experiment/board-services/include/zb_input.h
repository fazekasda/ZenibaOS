// SPDX-License-Identifier: Apache-2.0
//
// Tufty 2350 button service: HOME, A, B, C, UP and DOWN. The interrupt handler
// passes both edge latches of every button to zb_buttons.h, which judges each
// level by its duration, so a debounced press and release between two polls is
// not lost while the caller is busy, and a glitch under 2 ms between the
// observations of its edges is never reported. Observations are timestamped
// when the handler or the poll runs, so the threshold on the pin itself is
// 2 ms give or take the interrupt latency. Coalesced latches, a latch set
// again while its own service reads the level and the time, and latches set
// while a poll samples the pins resynchronize instead of being timed (see
// zb_buttons.h and service_pin in src/input.c).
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
    uint32_t edges;              // latch sets serviced, by the interrupt or a poll
    uint32_t coalesced;          // services that found both edge latches set
    uint32_t late;               // services that found one latch, then a latch
                                 // set again by the time they read the time
    uint32_t resyncs;            // observations with transitions at unknown times
    uint32_t lost_taps;          // taps dropped because a button's queue was full
    uint32_t last_latency_us;
    uint32_t max_latency_us;
    uint32_t polls;
    uint32_t max_poll_gap_us;    // longest time between two polls
    uint32_t gpio_mask;          // the pins this service owns
} zb_input_stats_t;

// The first call sets the pins and the handler up. Later calls only enable the
// edge interrupts again, which a MicroPython soft reset disables; call it once
// after every soft reset.
void zb_input_init(void);
// Raw pressed mask, ZB_BUTTON_* bits, without debouncing.
uint8_t zb_input_raw(void);
zb_input_event_t zb_input_poll(void);
void zb_input_get_stats(zb_input_stats_t *out);

#ifdef __cplusplus
}
#endif
