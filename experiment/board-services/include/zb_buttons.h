// SPDX-License-Identifier: Apache-2.0
//
// Device-independent button debouncing. The bit layout matches the vendor
// input module (tufty2350 v3.1.1 modules/c/input/input.cpp).
#pragma once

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

// Default settle time. A level must hold this long before it is accepted.
#define ZB_BUTTON_SETTLE_US 2000u

typedef struct {
    uint8_t held;      // debounced level after this step
    uint8_t pressed;   // accepted presses in this step
    uint8_t released;  // accepted releases in this step
} zb_buttons_t;

typedef struct {
    uint8_t stable;    // debounced level
    uint8_t raw;       // last raw level seen
    uint8_t pending;   // edge seen by the interrupt but not yet reported
    uint32_t since[ZB_BUTTON_COUNT];  // time the raw level of each bit last changed
} zb_debounce_t;

void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us);

// raw: current pressed mask (1 = pressed). edges: presses latched by the
// interrupt handler since the previous step. A press is accepted once raw has
// been pressed for settle_us. A latched press whose button is already released
// again, and has stayed released for settle_us, is reported as a tap: pressed
// and released in the same step. This keeps short presses that fall between
// two polls, for example while the CPU is busy with a display transfer.
zb_buttons_t zb_debounce_step(zb_debounce_t *d, uint8_t raw, uint8_t edges, uint32_t now_us,
                              uint32_t settle_us);

#ifdef __cplusplus
}
#endif
