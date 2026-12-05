// SPDX-License-Identifier: Apache-2.0
#include "zb_buttons.h"

void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us, uint32_t settle_us) {
    *d = (zb_debounce_t){0};
    raw &= ZB_BUTTON_ALL;
    d->settle_us = settle_us;
    d->stable = raw;
    d->level = raw;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        d->since[i] = now_us;
    }
}

static uint8_t saturating_inc(uint8_t n) {
    return n == UINT8_MAX ? n : (uint8_t)(n + 1u);
}

// The current raw level of button i has lasted until now_us. Accept it if it
// lasted settle_us and differs from the debounced level.
static void judge(zb_debounce_t *d, unsigned i, uint32_t now_us) {
    uint8_t bit = zb_button_bit(i);
    // Unsigned subtraction handles timer wraparound.
    if ((uint32_t)(now_us - d->since[i]) < d->settle_us || !((d->level ^ d->stable) & bit)) {
        return;
    }
    if (d->level & bit) {
        d->stable |= bit;
        if (d->presses[i] == 0) {
            d->press_edge_us[i] = d->since[i];
        }
        d->last_press_edge_us[i] = d->since[i];
        d->presses[i] = saturating_inc(d->presses[i]);
    } else {
        d->stable &= (uint8_t)~bit;
        d->releases[i] = saturating_inc(d->releases[i]);
    }
}

void zb_debounce_edge(zb_debounce_t *d, unsigned index, bool down, uint32_t now_us) {
    if (index >= ZB_BUTTON_COUNT) {
        return;
    }
    uint8_t bit = zb_button_bit(index);
    judge(d, index, now_us);
    d->level = (uint8_t)(down ? (d->level | bit) : (d->level & ~bit));
    d->since[index] = now_us;
}

zb_buttons_t zb_debounce_poll(zb_debounce_t *d, uint8_t raw, uint32_t now_us) {
    zb_buttons_t out = {0};
    raw &= ZB_BUTTON_ALL;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = zb_button_bit(i);
        if ((raw ^ d->level) & bit) {
            // An edge the interrupt has not reported yet, or missed.
            zb_debounce_edge(d, i, (raw & bit) != 0, now_us);
        }
        judge(d, i, now_us);
        if (d->presses[i]) {
            out.pressed |= bit;
            out.press_edge_us[i] = d->press_edge_us[i];
            d->presses[i]--;
            d->press_edge_us[i] = d->last_press_edge_us[i];
        }
        if (d->releases[i]) {
            out.released |= bit;
            d->releases[i]--;
        }
    }
    out.held = d->stable;
    return out;
}
