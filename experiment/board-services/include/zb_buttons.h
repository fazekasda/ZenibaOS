// SPDX-License-Identifier: Apache-2.0
//
// Device-independent button debouncing. The bit layout matches the vendor
// input module (tufty2350 v3.1.1 modules/c/input/input.cpp).
//
// Debouncing works on the duration of each raw level. A down level that
// lasted settle_us is a press, an up level that lasted settle_us is a release.
//
// The debouncer sees the pins through observations. An interrupt passes the
// pin's edge latches and its level read after acknowledging them
// (zb_debounce_latched). A poll passes the raw levels (zb_debounce_poll).
// Each observation is timestamped after the pin was read, so the time is never
// earlier than the transitions it reports.
//
// A level is judged only over an interval in which the observations rule out
// any transition:
//
// - Exactly one latch set, pointing away from the recorded level, with the
//   level read after it agreeing, and no latch set again by the time the
//   caller read the time: one transition, timed at the interrupt. The caller
//   checks the last part by reading the latches once more after the time and
//   passes both latch bits if it finds one (zb_debounce_latched). The
//   level it ended lasted from its own observation to this one. Both times
//   are interrupt times, so the measured duration differs from the real one
//   by the difference of the two interrupt latencies. settle_us is therefore
//   a threshold on observation times, not on the pin: a level up to the
//   worst interrupt latency shorter than settle_us can be accepted, and one
//   that much longer can be resynchronized away.
// - A poll that finds the recorded level still in place: no transition since
//   the last observation, as long as the caller serviced every latch before
//   reading the pins and found none set again after reading the time. A
//   button with a latch set in between is not judged by that poll (the unsure
//   mask of zb_debounce_poll).
// - Anything else (both latches set, a latch set again after the time read, a
//   latch and level that disagree, or a poll level that differs from the
//   recorded one) means one or more
//   transitions at unknown times. The debouncer resynchronizes: the old level
//   is not judged, the level read becomes the recorded level, and its
//   duration counts from this observation. The debounced level is unchanged,
//   so a new level needs settle_us after the resynchronization to be
//   accepted. A glitch hidden by coalesced latches can therefore never become
//   a press, and a press whose release was coalesced is still reported if a
//   poll saw the press settle before it ended.
//
// Accepted transitions go into a per-button queue of ZB_BUTTON_QUEUE entries,
// each with the time of the observation that started its level. Polls hand
// them out in order. If the queue is full, the oldest complete tap (a press
// and the release after it) is dropped and counted as lost, so every event
// that is reported carries its own edge time.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ZB_BUTTON_DOWN 0x01u
#define ZB_BUTTON_UP 0x02u
#define ZB_BUTTON_C 0x04u
#define ZB_BUTTON_B 0x08u
#define ZB_BUTTON_A 0x10u
#define ZB_BUTTON_HOME 0x20u
#define ZB_BUTTON_COUNT 6u
#define ZB_BUTTON_ALL 0x3fu

// Default settle time. A level must last this long before it is accepted.
#define ZB_BUTTON_SETTLE_US 2000u

// Accepted transitions held per button between polls. Even, so a full queue
// always holds a complete tap to drop.
#define ZB_BUTTON_QUEUE 8u

// GPIO edge latch bits, the same values as the Pico SDK's GPIO_IRQ_EDGE_FALL
// and GPIO_IRQ_EDGE_RISE. The buttons are active low: a fall is a press.
#define ZB_GPIO_EDGE_FALL 0x4u
#define ZB_GPIO_EDGE_RISE 0x8u

typedef struct {
    uint8_t held;      // level after the events reported so far
    uint8_t pressed;   // presses reported by this poll
    uint8_t released;  // releases reported by this poll
    uint8_t queued;    // buttons with more events waiting for later polls
    uint8_t lost;      // buttons that dropped taps since the previous poll
    // For each bit in pressed or released: time of the observation that
    // started the accepted level. now - press_edge_us is the press-to-handling
    // latency.
    uint32_t press_edge_us[ZB_BUTTON_COUNT];
    uint32_t release_edge_us[ZB_BUTTON_COUNT];
} zb_buttons_t;

typedef struct {
    uint32_t edge_us;  // start of the accepted level
    bool down;         // true for a press
} zb_button_event_t;

typedef struct {
    uint32_t settle_us;
    uint8_t stable;    // debounced level, including queued events
    uint8_t reported;  // level after the events handed out so far
    uint8_t level;     // recorded raw level, 1 = down
    uint8_t lost_mask; // buttons that dropped taps since the previous poll
    uint32_t since[ZB_BUTTON_COUNT];  // observation that started the recorded level
    uint8_t count[ZB_BUTTON_COUNT];
    zb_button_event_t queue[ZB_BUTTON_COUNT][ZB_BUTTON_QUEUE];
    uint32_t lost_taps;  // taps dropped from full queues, all buttons
    uint32_t resyncs;    // observations that could not be timed
} zb_debounce_t;

typedef enum {
    ZB_LATCH_NONE,    // no latch set, nothing changed
    ZB_LATCH_EDGE,    // one transition, timed
    ZB_LATCH_SEEN,    // a transition a poll already resynchronized to
    ZB_LATCH_RESYNC,  // transitions at unknown times, resynchronized
} zb_latch_result_t;

// Bit index in the ZB_BUTTON_* layout, 0..5.
static inline uint8_t zb_button_bit(unsigned index) {
    return (uint8_t)(1u << index);
}

// Buttons already down at start count as held, without a press event.
void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us, uint32_t settle_us);

// One interrupt on button index (0..5). latches: the ZB_GPIO_EDGE_* bits the
// handler acknowledged, or both bits if it found a latch set again after
// reading now_us, which means further transitions at unknown times that a
// single bit would hide. pin_high: the pin read after acknowledging. now_us:
// read after the pin.
zb_latch_result_t zb_debounce_latched(zb_debounce_t *d, unsigned index, uint32_t latches,
                                      bool pin_high, uint32_t now_us);

// raw: current pressed mask (1 = pressed), read after every pending latch was
// passed to zb_debounce_latched. now_us: read after raw. unsure: buttons with
// a latch set when the latches were checked again after now_us was read. A
// transition happened somewhere in the sampling window, so their raw bits are
// ignored: no judgment, no resynchronization. The caller passes those latches
// to zb_debounce_latched after this call, timestamped later than now_us.
// For every other button, judges the level still in place or resynchronizes
// if the raw level differs from the recorded one. Then hands out the oldest
// queued event of each button. If that event is followed by the opposite one,
// both are handed out: pressed and released together with held clear is a
// tap, with held set a release and a new press.
zb_buttons_t zb_debounce_poll(zb_debounce_t *d, uint8_t raw, uint8_t unsure, uint32_t now_us);

#ifdef __cplusplus
}
#endif
