// SPDX-License-Identifier: Apache-2.0
//
// Device-independent button debouncing. The bit layout matches the vendor
// input module (tufty2350 v3.1.1 modules/c/input/input.cpp).
//
// Debouncing works on the duration of each raw level, measured from edge
// timestamps. The interrupt handler reports every edge, falling and rising,
// with zb_debounce_edge. A level counts once it has lasted settle_us: a down
// level that lasted that long is a press, an up level that lasted that long
// is a release. The duration of a level is known either when the next edge
// ends it or when a poll finds it still in place. So a press and release that
// both happen between two polls are still seen, and a glitch shorter than
// settle_us is never reported, whether or not a poll lands inside it.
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

typedef struct {
    uint8_t held;      // debounced level after this poll
    uint8_t pressed;   // presses reported by this poll
    uint8_t released;  // releases reported by this poll
    // For each bit in pressed: time of the edge that started the accepted
    // down level. now - press_edge_us is the press-to-handling latency.
    uint32_t press_edge_us[ZB_BUTTON_COUNT];
} zb_buttons_t;

typedef struct {
    uint32_t settle_us;
    uint8_t stable;    // debounced level
    uint8_t level;     // raw level after the last edge or poll, 1 = down
    uint32_t since[ZB_BUTTON_COUNT];          // time the current raw level began
    // Accepted transitions not reported yet, saturating at 255.
    uint8_t presses[ZB_BUTTON_COUNT];
    uint8_t releases[ZB_BUTTON_COUNT];
    uint32_t press_edge_us[ZB_BUTTON_COUNT];  // start of the next press to report
    uint32_t last_press_edge_us[ZB_BUTTON_COUNT];
} zb_debounce_t;

// Bit index in the ZB_BUTTON_* layout, 0..5.
static inline uint8_t zb_button_bit(unsigned index) {
    return (uint8_t)(1u << index);
}

// Buttons already down at start count as held, without a press event.
void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us, uint32_t settle_us);

// One edge on button index (0..5), with the level read after it. Call from
// the interrupt handler, once per handled interrupt even if both the rising
// and falling latch were set. The level that ended at now_us is judged by its
// duration. When both latches were set, the pulse between them lasted no
// longer than the interrupt waited, so it is treated as a glitch. That holds
// as long as interrupts on the input core are never masked for settle_us or
// more. zb_input_stats_t counts these interrupts as coalesced.
void zb_debounce_edge(zb_debounce_t *d, unsigned index, bool down, uint32_t now_us);

// raw: current pressed mask (1 = pressed). Judges each level still in place,
// treats a raw level that differs from the last edge as an edge at now_us,
// then reports at most one press and one release per button. Further
// transitions stay queued for the next poll. A button with both pressed and
// released set was tapped if held is clear, and released and pressed again if
// held is set.
zb_buttons_t zb_debounce_poll(zb_debounce_t *d, uint8_t raw, uint32_t now_us);

#ifdef __cplusplus
}
#endif
